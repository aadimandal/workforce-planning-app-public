"""Separate registration-only evaluation contract and frozen HGB forecast path."""
from __future__ import annotations

import csv
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from io import BytesIO, TextIOWrapper
import json
import re
from stat import S_IFMT, S_IFREG
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as DeflateError

import numpy as np
import pandas as pd

from practicum.backtest_athlete_load import FEATURES, TARGET, add_calendar_features, add_historical_slot_features
from practicum.backtest_athlete_quantile_load import QUANTILES, build_quantile_model
from practicum.provider_contract import Facility, LOAD_DEFINITION
from practicum.replanning_validation import normalize_exceptions, operating_slots
from practicum.registration_internal import (
    INTERNAL_CONTRACT, INTERNAL_NOTICE, INTERNAL_PLANNING, OWNER_FIELD, TRUST_MODE,
    validate_manager_confirmation, validate_owner_confirmation,
)
from practicum.registration_sites import require_historical_approval
from practicum.registration_shadow_source import (
    APPROVAL, SIGNATURE, CURRENT_SHADOW, SHADOW_CONTRACT, clock_now, require_issue_window, validate_source_approval,
)
from practicum.stage2_engine import QCOLS, MEM_COLS
from practicum.vendor_neutral import parse_instant

REGISTRATION_PROFILE = "registration_hgb_v1"
LEGACY_PROFILE = "legacy_v25_hgb"
CONTRACT_VERSION = "workforce.registration-planning/1.0"
PORTABLE_CONTRACT = "workforce.registration-planning/2.0"
PORTABLE_SHADOW = "workforce.registration-shadow/2.0"
PORTABLE_FIELDS = {"provider_customer_id", "provider_location_id", "configuration_sha256"}
WORKSPACE = Path(__file__).resolve().parents[2]
MANIFEST = "registration_manifest.json"
HISTORY = "registration_history.csv"
CALENDAR = "calendar_exceptions.csv"
HISTORY_FIELDS = ("location_id", "block_start_dt", TARGET)
CALENDAR_FIELDS = ("date", "closed", "open", "close")
MANIFEST_FIELDS = {
    "schema_version", "model_profile", "target_version", "workload_unit", "location_id", "timezone",
    "purpose", "source_system", "source_version", "source_export_cutoff", "coverage_start",
    "coverage_end_exclusive", "calendar_version", "source_artifact_sha256", "files_sha256",
}
TIMESTAMP, ZONE = "block_start_dt", "America/New_York"
WORKLOAD_UNIT = "buffered_registration_count"
SOURCE_SYSTEM, REPLAY = "Registration export", "historical_replay"
FEATURE_SET = [name for name in FEATURES if name not in {"lag1_" + member for member in MEM_COLS}]
SLOT_FEATURES = ["slot_mean_prior", "slot_mean_4_prior", "slot_mean_8_prior", "slot_std_8_prior"]
DATE = r"\d{4}-\d{2}-\d{2}"
INSTANT = rf"{DATE}T\d{{2}}:\d{{2}}:\d{{2}}(?:\.\d{{1,9}})?(?:Z|[+-]\d{{2}}:\d{{2}})"
HEX = r"[a-f0-9]{64}"
VERSION_TOKEN = r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}"
PACKAGE_NAMES = {MANIFEST, HISTORY, CALENDAR}
MAX_ZIP_BYTES = 40_000_000
MAX_EXPANDED_BYTES = 80_000_000
MEMBER_LIMITS = {MANIFEST: 20_000, HISTORY: 40_000_000, CALENDAR: 200_000, APPROVAL: 16_000, SIGNATURE: 16_000}
# Leave ample room for cumulative history while bounding complete-grid validation.
MAX_HISTORY_DAYS = 20 * 366
HALF_HOURS_PER_DAY = 48
PLANNING_DAYS = 28


def digest(value):
    return sha256(value).hexdigest()


def profile_of(run):
    context = run.get("location_context") or {}
    return context.get("model_profile", LEGACY_PROFILE)


def is_registration_package(raw):
    """Use the exclusive marker, so a malformed candidate cannot fall back."""
    if not isinstance(raw, bytes) or not raw.startswith(b"PK"):
        return False
    _check_zip_size(raw)
    try:
        with ZipFile(BytesIO(raw)) as archive:
            return MANIFEST in archive.namelist()
    except BadZipFile:
        return False


def _unique(items):
    out = dict(items)
    if len(items) != len(out):
        raise ValueError("Registration manifest repeats a JSON field.")
    return out


def _check_zip_size(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_ZIP_BYTES:
        raise ValueError("Registration ZIP must use a standard ZIP and be at most 40 MB compressed.")


def _read_member(archive, info):
    data = bytearray()
    limit = MEMBER_LIMITS[info.filename]
    with archive.open(info) as member:
        while chunk := member.read(min(65_536, limit - len(data) + 1)):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Registration ZIP member exceeds its expanded size limit.")
    if len(data) != info.file_size:
        raise ValueError("Registration ZIP member size disagrees with the archive directory.")
    return bytes(data)


def _read_package(raw, expected_purpose):
    _check_zip_size(raw)
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            expected = PACKAGE_NAMES | ({APPROVAL, SIGNATURE} if expected_purpose == CURRENT_SHADOW else set())
            if 'private_session_history.csv' in names:
                raise ValueError('Ask your data team for a standard booking ZIP. This file uses a previous planning format.')
            if len(names) != len(expected) or set(names) != expected:
                if expected_purpose == CURRENT_SHADOW:
                    raise ValueError("Current shadow requires its five approved flat files, including signed source approval.")
                raise ValueError("Registration ZIP requires the three unique, approved flat files. Additional members are unsupported.")
            if (sum(info.file_size for info in entries) > MAX_EXPANDED_BYTES or
                    any(info.orig_filename != info.filename or info.file_size > MEMBER_LIMITS[info.filename]
                        or info.flag_bits & 1 or S_IFMT(info.external_attr >> 16) not in (0, S_IFREG)
                        for info in entries)):
                raise ValueError("Registration ZIP contains an oversized, encrypted or unsupported member.")
            if any(info.compress_type not in (ZIP_STORED, ZIP_DEFLATED) for info in entries):
                raise ValueError("Use standard ZIP storage or Deflate compression for registration packages.")
            return {info.filename: _read_member(archive, info) for info in entries}
    except (BadZipFile, DeflateError, EOFError, RuntimeError, NotImplementedError, OSError) as error:
        raise ValueError("Registration ZIP is unreadable or one of its member checksums is invalid.") from error


def _decode_table(data, fields, name, row_limit, field_limits, *, line_numbers=False):
    rows = []
    lines = []
    try:
        with TextIOWrapper(BytesIO(data), encoding="utf-8-sig", newline="") as text:
            reader = csv.reader(text, strict=True)
            if tuple(next((row for row in reader if row), ())) != fields:
                raise ValueError(f"{name} must contain exactly these columns in order: {', '.join(fields)}.")
            next_line = reader.line_num + 1
            for row in reader:
                line, next_line = next_line, reader.line_num + 1
                if not row:
                    continue
                if len(row) != len(fields):
                    raise ValueError(f"{name} must contain the same columns on every row.")
                if len(rows) == row_limit:
                    raise ValueError(f"{name} has more rows than its declared date coverage allows.")
                if any(len(value) > limit for value, limit in zip(row, field_limits)):
                    raise ValueError(f"{name} contains a field that exceeds its supported length.")
                rows.append(row)
                if line_numbers:
                    lines.append(line)
    except (csv.Error, UnicodeDecodeError) as error:
        raise ValueError(f"{name} must be readable UTF-8 CSV.") from error
    return pd.DataFrame(rows, columns=fields, dtype="string", index=lines if line_numbers else None)


def facility_1_demo_bytes(*, update=False):
    name = "Facility_1_Verified_Update.zip" if update else "Facility_1_Verified_Initial.zip"
    archive = WORKSPACE / "samples" / name
    return archive.read_bytes() if archive.is_file() else None


def manifest_preview(raw):
    """Read limited metadata to select the workflow, without granting trust."""
    _check_zip_size(raw)
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entries = [entry for entry in archive.infolist() if entry.filename == MANIFEST]
            if len(entries) != 1:
                return {}
            entry = entries[0]
            if (entry.orig_filename != MANIFEST or entry.file_size > MEMBER_LIMITS[MANIFEST]
                    or entry.flag_bits & 1 or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
                return {}
            meta = json.loads(_read_member(archive, entry), object_pairs_hook=_unique)
    except (BadZipFile, DeflateError, EOFError, RuntimeError, NotImplementedError, OSError, ValueError, RecursionError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _metadata(files, settings, facility, now, expected_purpose, approved_profile=None):
    try:
        meta = json.loads(files[MANIFEST], object_pairs_hook=_unique)
    except (ValueError, RecursionError) as error:
        raise ValueError("Registration manifest must be valid JSON with unique field names.") from error
    fields = MANIFEST_FIELDS | PORTABLE_FIELDS if approved_profile is not None else MANIFEST_FIELDS
    internal = expected_purpose == INTERNAL_PLANNING
    if internal:
        if approved_profile is None:
            raise ValueError("Select the confirmed facility settings for this internal ZIP.")
        fields = fields | {OWNER_FIELD}
    if not isinstance(meta, dict) or set(meta) != fields:
        raise ValueError("Registration manifest does not match the versioned registration-only schema.")
    if meta["purpose"] != expected_purpose:
        raise ValueError("Choose the registration workflow matching the explicit ZIP purpose.")
    shadow = expected_purpose == CURRENT_SHADOW
    contract = SHADOW_CONTRACT if shadow else CONTRACT_VERSION
    reference_site = approved_profile is None and (shadow or facility.location_id == "facility_1")
    location_id, zone = ("facility_1", ZONE) if reference_site else (facility.location_id, facility.timezone)
    identities = (
        ("schema_version", contract), ("model_profile", REGISTRATION_PROFILE),
        ("target_version", LOAD_DEFINITION), ("workload_unit", WORKLOAD_UNIT),
        ("location_id", location_id), ("timezone", zone),
        ("source_system", SOURCE_SYSTEM if approved_profile is None else approved_profile["source_system"]),
    )
    if approved_profile is not None:
        from practicum.facility_onboarding import profile_id

        contract = PORTABLE_SHADOW if shadow else PORTABLE_CONTRACT
        if internal:
            contract = INTERNAL_CONTRACT
        identities = (("schema_version", contract), *identities[1:]) + (
            ("configuration_sha256", profile_id(approved_profile)),
            *((name, approved_profile[name]) for name in
              ("provider_customer_id", "provider_location_id", "source_version", "calendar_version")),
        )
    for field, expected in identities:
        if meta[field] != expected:
            raise ValueError(f"Registration manifest {field} must equal {expected}.")
    if reference_site and (facility.location_id, facility.timezone) != ("facility_1", ZONE):
        raise ValueError("The registration-only candidate supports Facility 1 in the reference timezone.")
    typed_fields = (("coverage_start", DATE), ("coverage_end_exclusive", DATE), ("source_export_cutoff", INSTANT),
                    ("source_version", VERSION_TOKEN), ("calendar_version", VERSION_TOKEN),
                    ("source_artifact_sha256", HEX))
    if any(not isinstance(meta[key], str) or not re.fullmatch(pattern, meta[key]) for key, pattern in typed_fields):
        raise ValueError("Registration manifest dates, versions, source hash or offset-bearing cutoff are malformed.")
    if meta["files_sha256"] != {name: digest(files[name]) for name in (HISTORY, CALENDAR)}:
        raise ValueError("Registration ZIP CSV hashes do not match the manifest. Rebuild from its source.")
    start, end = pd.Timestamp(meta["coverage_start"]), pd.Timestamp(meta["coverage_end_exclusive"])
    origin = pd.Timestamp(settings.start)
    cutoff = pd.Timestamp(meta["source_export_cutoff"])
    clock = pd.Timestamp.now(tz=zone) if now is None else pd.Timestamp(now)
    if clock.tzinfo is None:
        raise ValueError("The evaluation clock must include an offset or timezone.")
    clock = clock.tz_convert(zone)
    if not start < end or end != origin:
        raise ValueError("Supply cumulative history through the last elapsed day before the selected planning Monday.")
    if (end.date() - start.date()).days > MAX_HISTORY_DAYS:
        raise ValueError(f"Registration coverage cannot span more than {MAX_HISTORY_DAYS:,} days.")
    if end.tz_localize(zone) > cutoff or cutoff > clock:
        raise ValueError("Source export cutoff must follow complete observed coverage and cannot be in the future.")
    if expected_purpose == REPLAY and origin + pd.Timedelta(days=PLANNING_DAYS) > clock.tz_localize(None).normalize():
        site = "Facility 1 " if location_id == "facility_1" else ""
        raise ValueError(f"Current or unfinished {site}horizons are blocked pending source verification. Choose a completed historical date.")
    return meta, start, end, cutoff, clock


def _calendar(data, start, end):
    calendar = _decode_table(
        data, CALENDAR_FIELDS, CALENDAR, (end - start).days + PLANNING_DAYS, (10, 5, 32, 32), line_numbers=True,
    )
    if (not calendar.closed.isin(["true", "false"]).all() or
            not calendar.loc[calendar.closed.eq("true"), ["open", "close"]].eq("").all(axis=None)):
        raise ValueError("Calendar exceptions require local ISO dates, true/false closure and blank hours on closures.")
    if calendar.loc[calendar.closed.eq("false"), ["open", "close"]].eq("").any(axis=None):
        raise ValueError("Open calendar exceptions need both half-hour bounds.")
    if calendar.date.duplicated().any():
        raise ValueError("Use one exception per date.")
    calendar_rules = {}
    for line, value, closed, opens, closes in calendar.itertuples():
        try:
            if not re.fullmatch(DATE, value):
                raise ValueError("Invalid date format.")
            pd.Timestamp(value)
        except ValueError as error:
            raise ValueError(f"{CALENDAR} line {line} has an invalid date. Ask the data team to correct it to a valid local date (YYYY-MM-DD).") from error
        calendar_rules[value] = {"closed": True} if closed == "true" else {"open": opens, "close": closes}
    rules = normalize_exceptions(calendar_rules)
    if any(not start <= pd.Timestamp(day) < end + pd.Timedelta(days=PLANNING_DAYS) for day in rules):
        raise ValueError("Calendar exceptions must fall inside historical coverage or the four-week planning window.")
    return rules


def _load_history(data, settings, start, end, cutoff, rules, *, location_id, zone):
    days = (end - start).days
    site = "Facility 1" if location_id == "facility_1" else location_id
    frame = _decode_table(data, HISTORY_FIELDS, HISTORY, days * HALF_HOURS_PER_DAY, (max(9, len(location_id)), 35, 10))
    if len(frame) < 1000:
        raise ValueError("Registration-only history requires at least 1,000 supported half-hours.")
    if not frame.location_id.eq(location_id).all() or not frame[TIMESTAMP].str.fullmatch(INSTANT).all():
        raise ValueError(f"History must identify {site} and use offset-bearing ISO interval timestamps.")
    stamps = parse_instant(frame[TIMESTAMP])
    local = stamps.dt.tz_convert(zone)
    supplied_offset = frame[TIMESTAMP].str.replace("Z$", "+00:00", regex=True).str[-6:].str.replace(":", "")
    if not local.dt.strftime("%z").eq(supplied_offset).all():
        raise ValueError(f"Historical timestamp offsets disagree with the {site} timezone or daylight saving time.")
    plain = local.dt.tz_localize(None)
    if plain.duplicated().any() or not plain.dt.floor("30min").eq(plain).all():
        raise ValueError(f"Historical intervals must be unique, unambiguous {site} half-hours.")
    if (stamps + pd.Timedelta(minutes=30) > cutoff).any():
        raise ValueError("Source cutoff precedes at least one complete historical interval.")
    expected = operating_slots(replace(settings, min_shift_hours=.5), start, days, rules)
    edges = expected.union(expected + pd.Timedelta(minutes=30))
    try:
        edges.tz_localize(zone, ambiguous="raise", nonexistent="raise")
    except Exception as error:
        raise ValueError("Historical calendar intersects ambiguous or nonexistent local times.") from error
    if not pd.DatetimeIndex(plain.sort_values()).equals(expected):
        raise ValueError("History must supply a complete approved operating grid. Missing intervals are not zero demand.")
    loads = frame[TARGET]
    if not loads.str.fullmatch(r"[0-9]{1,10}").all() or (loads.astype("int64") > np.iinfo(np.int32).max).any():
        raise ValueError("Workload requires explicit nonnegative whole registration counts. Blank or unsupported intervals cannot be filled.")
    return pd.DataFrame({TIMESTAMP: plain, TARGET: loads.astype("int64")}).sort_values(TIMESTAMP).reset_index(drop=True)


def _scope_registration(raw, facility, settings, purpose, workspace):
    from practicum.facility_onboarding import approved_history, approved_profile, public_key, require_profile_settings

    meta = manifest_preview(raw)
    if meta.get("schema_version") == INTERNAL_CONTRACT or meta.get("purpose") == INTERNAL_PLANNING:
        raise ValueError("Open Internal planning for a ZIP with human confirmations.")
    if meta.get("schema_version") not in (PORTABLE_CONTRACT, PORTABLE_SHADOW):
        return None, None
    if meta.get("location_id") != facility.location_id:
        raise ValueError("This registration ZIP belongs to a different facility.")
    shadow = purpose == CURRENT_SHADOW
    if meta.get("purpose") != purpose or meta.get("schema_version") != (PORTABLE_SHADOW if shadow else PORTABLE_CONTRACT):
        raise ValueError("Choose the registration workflow matching the explicit ZIP purpose.")
    ident = meta.get("configuration_sha256")
    review = (approved_profile(workspace, facility.location_id, ident, current=True) if shadow
              else approved_history(workspace, facility.location_id, digest(raw), ident))
    profile = review["profile"]
    if profile["timezone"] != facility.timezone:
        raise ValueError("The ZIP and selected facility must use the approved local timezone.")
    require_profile_settings(profile, settings)
    return review, public_key(workspace, facility.location_id) if shadow else None


def inspect_registration_content(raw, settings, facility, purpose, now, approved_profile=None):
    """Verify bytes and the complete grid. The planning entry point separately requires trust."""
    files = _read_package(raw, purpose)
    meta, start, end, cutoff, clock = _metadata(files, settings, facility, now, purpose, approved_profile)
    calendar = _calendar(files[CALENDAR], start, end)
    if approved_profile is not None:
        from practicum.facility_onboarding import expected_calendar

        expected = expected_calendar(approved_profile, meta["coverage_start"], meta["coverage_end_exclusive"])
        if calendar != expected:
            raise ValueError("The package calendar does not match the approved daily operating calendar.")
    historical = {key: val for key, val in calendar.items() if pd.Timestamp(key) < end}
    future = {key: val for key, val in calendar.items() if pd.Timestamp(key) >= end}
    history = _load_history(files[HISTORY], settings, start, end, cutoff, historical,
                            location_id=facility.location_id, zone=facility.timezone)
    coverage = operating_slots(settings, exceptions=future)
    if len(coverage.normalize().to_period("W-SUN").unique()) != 4:
        raise ValueError("The registration calendar must provide operating intervals in each of the four weeks.")
    try:
        coverage.union(coverage + pd.Timedelta(minutes=30)).tz_localize(
            facility.timezone, ambiguous="raise", nonexistent="raise")
    except Exception as error:
        raise ValueError("Future operating calendar intersects ambiguous or nonexistent local times.") from error
    return files, meta, cutoff, clock, historical, future, history, coverage


def require_same_configuration(previous, updated):
    if INTERNAL_PLANNING in (previous.get("purpose"), updated.get("purpose")):
        if (previous.get("purpose") != updated.get("purpose")
                or previous.get("historical_replay") != updated.get("historical_replay")):
            raise ValueError("The update must continue the saved parent's internal planning workflow.")
    for field in ("profile_config_sha256", "source_system", "provider_customer_id", "provider_location_id"):
        if (previous.get("profile_config_sha256") or updated.get("profile_config_sha256")) and previous.get(field) != updated.get(field):
            raise ValueError("The update requires the saved parent's approved source and calendar configuration.")


def prepare_registration(raw, settings, facility=Facility(), *, now=None, expected_purpose=REPLAY,
                         trusted_key=None, workspace=WORKSPACE, internal_profile=None, manager_confirmation=None):
    """Validate and authorize the registration package before it enters forecasting."""
    internal = expected_purpose == INTERNAL_PLANNING
    if internal:
        if trusted_key is not None:
            raise ValueError("Use the signed workflow for digitally approved packages.")
        if manager_confirmation is None:
            raise ValueError("Confirm the facility settings and exact internal ZIP before generating a plan.")
    elif internal_profile is not None or manager_confirmation is not None:
        raise ValueError("Human confirmations are available only in the internal planning workflow.")
    return _prepare_registration(raw, settings, facility, now, expected_purpose, trusted_key, workspace,
                                 internal_profile, manager_confirmation)


def preview_internal_registration(raw, settings, facility, internal_profile, *, now=None):
    """Check the archive and owner statement without granting manager confirmation."""
    return _prepare_registration(raw, settings, facility, now, INTERNAL_PLANNING, None, WORKSPACE,
                                 internal_profile, None)


def _prepare_registration(raw, settings, facility, now, expected_purpose, trusted_key, workspace,
                          internal_profile, manager_confirmation):
    settings.check()
    facility.check()
    if expected_purpose not in (REPLAY, CURRENT_SHADOW, INTERNAL_PLANNING):
        raise ValueError("Unsupported registration planning purpose.")
    _check_zip_size(raw)
    internal = expected_purpose == INTERNAL_PLANNING
    scoped, scoped_key = None, None
    historical_approval = None
    if internal:
        from practicum.facility_onboarding import require_profile_settings, validated_profile

        approved = validated_profile(internal_profile)
        if (approved["location_id"], approved["timezone"]) != (facility.location_id, facility.timezone):
            raise ValueError("The confirmed settings must match the selected facility and local timezone.")
        require_profile_settings(approved, settings)
    else:
        scoped, scoped_key = _scope_registration(raw, facility, settings, expected_purpose, workspace)
        if scoped is None and expected_purpose == REPLAY and facility.location_id != "facility_1":
            historical_approval = require_historical_approval(facility, settings, digest(raw))
        approved = scoped["profile"] if scoped else None
    if (scoped or internal) and now is None:
        now = clock_now()
    files, meta, cutoff, clock, historical, future, history, coverage = inspect_registration_content(
        raw, settings, facility, expected_purpose, now, approved)
    shadow = expected_purpose == CURRENT_SHADOW
    zone = facility.timezone
    approval = None
    if shadow:
        from practicum.location_planning import validate_facility_settings
        validate_facility_settings(settings, facility, exceptions=future)
        require_issue_window(settings, coverage[0], zone, clock)
        try:
            approval = validate_source_approval(
                files, files[MANIFEST], settings, cutoff, clock, scoped_key if scoped else trusted_key,
                unique_fields=_unique, instant_pattern=INSTANT, reference_pattern=VERSION_TOKEN,
            )
        except RecursionError as error:
            raise ValueError("Source approval JSON is too deeply nested.") from error
    last = history[TIMESTAMP].iloc[-1]
    summary = ["Registration-only operating history validated", f"{len(history):,} historical half-hours",
               f"History ends {last:%b %d, %Y}",
               "Current shadow source approval verified. Membership is unused." if shadow
               else "Historical evaluation only. Membership is unused."]
    context = {
        "location_id": facility.location_id, "timezone": facility.timezone, "location_validation": facility.validation_status,
        "dataset_kind": "historical_actual", "purpose": expected_purpose, "input_kind": "registration_provider",
        "model_profile": REGISTRATION_PROFILE, "schema_version": meta["schema_version"], "input_contract": meta["schema_version"],
        "load_definition": LOAD_DEFINITION, "workload_unit": WORKLOAD_UNIT, "calibration": "none",
        "export_cutoff": cutoff.isoformat(), "source_cutoff": cutoff.isoformat(),
        "training_cutoff": last.tz_localize(zone).isoformat(), "source_system": SOURCE_SYSTEM,
        "source_version": meta["source_version"], "source_artifact_sha256": meta["source_artifact_sha256"],
        "calendar_version": meta["calendar_version"], "coverage_start": meta["coverage_start"],
        "coverage_end_exclusive": meta["coverage_end_exclusive"], "historical_calendar": historical,
        "input_payload_sha256": digest(raw), "adapter_input_sha256": digest(raw),
        "membership_sensitivity_available": False, "historical_known_at_verified": False,
        "modules": {"staffing": True, "membership_descriptive": False, "credits": False, "predictive_churn": False},
    }
    if shadow:
        context["source_approval"] = approval
    if historical_approval is not None:
        context["historical_source_review"] = historical_approval.evidence_reference
    if scoped:
        context.update(source_system=meta["source_system"], provider_customer_id=meta["provider_customer_id"],
                       provider_location_id=meta["provider_location_id"], profile_config_sha256=meta["configuration_sha256"],
                       configuration_version=approved["configuration_version"], source_data_class=approved["source_data_class"],
                       historical_source_review=scoped["review_reference"],
                       historical_evaluation_reference=scoped["historical_evaluation_reference"])
        if approved["source_data_class"] == "synthetic":
            summary[-1] = "Synthetic QA data. Use for software evaluation only."
    if internal:
        origin = pd.Timestamp(settings.start)
        if (origin - last.normalize()).days > 14:
            raise ValueError("The operating history is more than two weeks old for this planning date.")
        historical_replay = origin + pd.Timedelta(days=PLANNING_DAYS) <= clock.tz_localize(None).normalize()
        if not historical_replay:
            try:
                require_issue_window(settings, coverage[0], zone, clock)
            except ValueError as error:
                raise ValueError(
                    "Issue the upcoming internal plan on the local planning Monday before the first operating interval."
                ) from error
            if clock - cutoff > pd.Timedelta(hours=24):
                raise ValueError("Upcoming internal planning requires source data at most 24 hours old.")
        owner = validate_owner_confirmation(meta[OWNER_FIELD], cutoff, clock)
        context.update(
            source_system=meta["source_system"], provider_customer_id=meta["provider_customer_id"],
            provider_location_id=meta["provider_location_id"], profile_config_sha256=meta["configuration_sha256"],
            configuration_version=approved["configuration_version"], source_data_class=approved["source_data_class"],
            internal_profile=approved, historical_replay=bool(historical_replay), data_owner_confirmation=owner,
        )
        if manager_confirmation is None:
            summary[-1] = "Internal ZIP validated. Manager confirmation pending."
        else:
            context.update(
                trust_mode=TRUST_MODE,
                internal_confirmation=validate_manager_confirmation(
                    manager_confirmation, owner, meta["configuration_sha256"], context["input_payload_sha256"], clock,
                ),
            )
            summary[-1] = INTERNAL_NOTICE
        if approved["source_data_class"] == "synthetic":
            summary.append("Synthetic QA data. Use for software evaluation only.")
    quality = pd.DataFrame([
        {"check": "Supported operating history", "value": len(history)},
        {"check": "First historical observation", "value": str(history[TIMESTAMP].iloc[0])},
        {"check": "Last historical observation", "value": str(last)},
        {"check": "Model profile", "value": REGISTRATION_PROFILE},
        {"check": "Membership sensitivity", "value": "Unavailable in registration-only model"},
    ])
    return dict(history=history, panel_bytes=history.to_csv(index=False).encode(), raw_for_pipeline=raw,
                availability_bytes=None, exceptions=future, summary=summary, context=context,
                quality=quality, effective_history=None)


def demand_feature_frames(history, settings, exceptions=None):
    settings.check()
    if tuple(history.columns) != (TIMESTAMP, TARGET) or len(history) < 1000:
        raise ValueError("Registration HGB needs 1,000 or more timestamp/load rows with no membership inputs.")
    hist = history.sort_values(TIMESTAMP).reset_index(drop=True)
    stamps = hist[TIMESTAMP]
    origin = pd.Timestamp(settings.start)
    if stamps.isna().any() or stamps.duplicated().any() or stamps.dt.tz is not None or not stamps.lt(origin).all():
        raise ValueError("Registration HGB requires unique, pre-origin local-time history.")
    if (origin - stamps.max().normalize()).days > 14:
        raise ValueError("Registration HGB cannot use stale operating history.")
    if not np.isfinite(hist[TARGET]).all() or hist[TARGET].lt(0).any():
        raise ValueError("Registration HGB requires supported nonnegative workload values.")
    hist["weekday_num"] = stamps.dt.dayofweek
    hist["slot_time"] = stamps.dt.strftime("%H:%M")
    hist["hour"], hist["minute"] = stamps.dt.hour, stamps.dt.minute
    train = add_historical_slot_features(add_calendar_features(hist))
    axis = operating_slots(settings, exceptions=exceptions)
    future = pd.DataFrame({
        TIMESTAMP: axis, "slot_date": axis.normalize(),
        "week_start": axis.normalize() - pd.to_timedelta(axis.dayofweek, unit="D"),
        "weekday_num": axis.dayofweek, "hour": axis.hour, "minute": axis.minute,
        "slot_time": axis.strftime("%H:%M"),
    })
    future = add_calendar_features(future)
    future["trend_days"] = (future[TIMESTAMP] - stamps.min()).dt.days
    stats = {}
    for key, group in hist.groupby(["weekday_num", "slot_time"]):
        values = group[TARGET]
        stats[key] = (values.mean(), values.tail(4).mean() if len(values) >= 2 else np.nan,
                      values.tail(8).mean() if len(values) >= 3 else np.nan,
                      values.tail(8).std() if len(values) >= 3 else np.nan)
    future[SLOT_FEATURES] = [
        stats.get((row.weekday_num, row.slot_time), (np.nan,) * len(SLOT_FEATURES))
        for row in future.itertuples(index=False)
    ]
    if train[FEATURE_SET].isna().all(axis=0).any() or future[FEATURE_SET].isna().all(axis=0).any():
        raise ValueError("Registration HGB requires a supported training value for each retained feature.")
    return train, future


def build_registration_forecast(history, settings, exceptions=None):
    train, future = demand_feature_frames(history, settings, exceptions=exceptions)
    result = future[[TIMESTAMP, "slot_date", "week_start"]].copy()
    raw = {
        name: np.maximum(0, build_quantile_model(q).fit(train[FEATURE_SET], train[TARGET]).predict(future[FEATURE_SET]))
        for name, q in {"point": .5, **QUANTILES}.items()
    }
    result["point"] = raw["point"]
    result[QCOLS] = np.sort(np.column_stack([raw[q] for q in QCOLS]), axis=1)
    for q in QCOLS:
        result[q + "_trainers"] = np.maximum(
            settings.min_trainers, np.ceil(result[q] / settings.athletes_per_trainer)
        ).astype(int)
    warnings = ["REGISTRATION-ONLY HISTORICAL EVALUATION. Operational approval remains unavailable.",
                "Membership sensitivity is unavailable for the registration-only model."]
    return result, warnings


def generate_registration_plan(prepared, settings, facility=Facility(), exceptions=None, *, workspace=WORKSPACE):
    """Use the unchanged native MILP and paid shift assignment for all selected options."""
    from practicum.location_planning import validate_facility_settings
    from practicum.replanning_validation import registration_history_digest, registration_knowledge_snapshot
    from practicum.stage2_engine import assign_week, optimize_week

    rules = normalize_exceptions({**prepared["exceptions"], **(exceptions or {})})
    context = prepared["context"]
    if context["purpose"] == CURRENT_SHADOW and rules != prepared["exceptions"]:
        raise ValueError("Current shadow calendar changes require a newly signed source package.")
    if context["purpose"] == INTERNAL_PLANNING:
        if context.get("trust_mode") != TRUST_MODE:
            raise ValueError("Confirm the facility settings and exact internal ZIP before generating a plan.")
        prepared = prepare_registration(
            prepared["raw_for_pipeline"], settings, facility, expected_purpose=INTERNAL_PLANNING, workspace=workspace,
            internal_profile=context["internal_profile"], manager_confirmation=context["internal_confirmation"],
        )
        context = prepared["context"]
        if rules != prepared["exceptions"]:
            raise ValueError("Use the calendar included in this facility's confirmed internal ZIP.")
    elif context.get("profile_config_sha256"):
        if (context["location_id"], context["timezone"]) != (facility.location_id, facility.timezone):
            raise ValueError("Registration history must match the selected facility and planning workflow.")
        review, _ = _scope_registration(prepared["raw_for_pipeline"], facility, settings, context["purpose"], workspace)
        from practicum.facility_onboarding import profile_id
        if not review or profile_id(review["profile"]) != context["profile_config_sha256"]:
            raise ValueError("The plan must use the approved configuration for the validated source ZIP.")
        if rules != prepared["exceptions"]:
            raise ValueError("Use the calendar included in this facility's reviewed ZIP.")
    elif facility.location_id != "facility_1" or context["location_id"] != "facility_1":
        if context["purpose"] != REPLAY or (context["location_id"], context["timezone"]) != (facility.location_id, facility.timezone):
            raise ValueError("Registration history must match the selected facility and historical workflow.")
        require_historical_approval(facility, settings, context["input_payload_sha256"])
        if rules != prepared["exceptions"]:
            raise ValueError("Use the calendar included in this facility's reviewed historical ZIP.")
    validate_facility_settings(settings, facility, exceptions=rules)
    history = prepared["history"]
    forecast, warnings = build_registration_forecast(history, settings, rules)
    if context["purpose"] == INTERNAL_PLANNING:
        warnings[0] = INTERNAL_NOTICE
    elif context["purpose"] == CURRENT_SHADOW:
        warnings[0] = "CURRENT SHADOW FORECAST. Continue existing operations during evaluation."
    if context.get("source_data_class") == "synthetic":
        synthetic_warning = "SYNTHETIC QA DATA. Never use this forecast to schedule real staffing."
        if context["purpose"] == INTERNAL_PLANNING:
            warnings.insert(1, synthetic_warning)
        else:
            warnings[0] = synthetic_warning
    quantiles = QCOLS if settings.compare_all_quantiles else [settings.quantile]
    policies = ("Cost-efficient", "Peak-ready") if settings.compare_policies else (settings.policy,)
    frames = {key: [] for key in ("schedules", "coverage", "weekly", "workforce")}
    for q in quantiles:
        for policy in policies:
            for week_id, week in forecast.groupby("week_start"):
                shifts, coverage = optimize_week(week, q, settings.capacity, settings.min_shift_hours, settings.hourly_rate, policy)
                assigned, workforce = assign_week(shifts)
                paid = float(workforce.total_paid_hours.sum())
                if abs(paid - assigned.paid_hours.sum()) > 1e-6:
                    raise AssertionError("Registration-only weekly paid hours disagree across outputs.")
                frames["schedules"].append(assigned.assign(
                    week_start=week_id, estimated_shift_cost_usd=assigned.paid_hours * settings.hourly_rate,
                    availability_status="ANONYMOUS_UNVERIFIED",
                ))
                frames["coverage"].append(coverage)
                frames["workforce"].append(workforce.assign(week_start=week_id, scenario=q, policy=policy))
                frames["weekly"].append(dict(
                    week_start=week_id, scenario=q, policy=policy, capacity=settings.capacity,
                    required_trainer_hours=coverage.required_trainers.sum()*.5,
                    scheduled_trainer_hours=coverage.scheduled_trainers.sum()*.5,
                    uncovered_trainer_hours=coverage.uncovered_trainers.sum()*.5,
                    modeled_paid_hours=paid, estimated_labor_cost_usd=paid * settings.hourly_rate,
                    workers_used=len(workforce), status="DRAFT_UNVERIFIED",
                ))
    weekly = pd.DataFrame(frames.pop("weekly"))
    tables = {key: pd.concat(items, ignore_index=True) for key, items in frames.items()}
    tables.update(forecast=forecast, weekly=weekly)
    context = dict(prepared["context"])
    asof = pd.Timestamp(context["export_cutoff"]).tz_convert(facility.timezone).tz_localize(None)
    return dict(
        **{key: frame.assign(location_id=facility.location_id) for key, frame in tables.items()},
        settings=settings, quality=prepared["quality"], location_context=context, calendar_exceptions=rules,
        warnings=warnings + ["Modeled trainer wages are assumptions, not actual payroll.",
                             "15 minutes preparation and cleanup per continuous paid block.",
                             "Anonymous workers require manager review."],
        audit={
            "history_snapshot": dict(end_exclusive=settings.start, sha256=registration_history_digest(history, settings.start)),
            "knowledge_snapshot": registration_knowledge_snapshot(history, settings.start, asof),
        },
    )
