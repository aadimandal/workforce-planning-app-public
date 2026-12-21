"""Freeze registration-only forecasts privately, with a verifiable weekly lineage."""
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from hashlib import file_digest
from inspect import getsource
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
from tempfile import TemporaryDirectory

import pandas as pd
import sklearn

import sequential_replanning_v101 as seq
from manager_plan_export import available_choices, manager_excel_bytes
from practicum.provider_contract import Facility
from practicum.registration_profile import (
    CURRENT_SHADOW, REPLAY, REGISTRATION_PROFILE, FEATURE_SET,
    build_registration_forecast, demand_feature_frames, prepare_registration, profile_of,
)
from practicum.registration_shadow_source import clock_now, digest, json_bytes, require_issue_window
from practicum.registration_sites import HISTORICAL_SITES
from practicum.replanning_validation import operating_slots

ROOT = Path(__file__).resolve().parents[1]
RECORD = "issue.json"
ID = re.compile(r"(?:(?P<facility>[a-z0-9_]+)--)?(?P<mode>current|retrospective)-(?P<date>\d{4}-\d{2}-\d{2})")
SCOPED_CONTRACTS = {
    "current": "workforce.registration-shadow/2.0",
    "retrospective": "workforce.registration-planning/2.0",
}
SOURCE_IDENTITY = (
    "source_system", "provider_customer_id", "provider_location_id",
    "profile_config_sha256", "source_data_class",
)
OPTIONS = {(q, "Cost-efficient") for q in ("q80", "q90", "q95")}


def trusted_key(root=ROOT, facility_id="facility_1"):
    """Return the legacy key path. Scoped approval loads its configured site key."""
    if facility_id not in HISTORICAL_SITES:
        raise ValueError("Select a registered facility.")
    return Path(root) / "registration_shadow_trust.pem" if facility_id == "facility_1" else None


def model_identity():
    source = ROOT / "src/practicum"
    config = {
        "profile": REGISTRATION_PROFILE,
        "features": FEATURE_SET,
        "calibration": "none",
        "scikit_learn": sklearn.__version__,
        "forecast_functions_sha256": {
            fn.__name__: digest(getsource(fn).encode())
            for fn in (demand_feature_frames, build_registration_forecast)
        },
        "frozen_dependencies_sha256": {
            name: digest((source / name).read_bytes())
            for name in ("backtest_athlete_load.py", "backtest_athlete_quantile_load.py", "stage2_engine.py")
        },
    }
    return {**config, "model_sha256": digest(json_bytes(config))}


def _namespace(root, mode, facility_id=None):
    base = Path(root) / "outputs" / "registration_shadow_issues"
    return base / "facilities" / facility_id / mode if facility_id else base / mode


def _issue_identity(record_id):
    match = ID.fullmatch(record_id) if isinstance(record_id, str) else None
    if match is None:
        raise ValueError("Use a valid registration shadow issue identifier.")
    facility, mode, origin = match.group("facility", "mode", "date")
    if facility is not None and facility not in HISTORICAL_SITES:
        raise ValueError("Use an issue identifier for a registered facility.")
    try:
        date.fromisoformat(origin)
    except ValueError:
        raise ValueError("Use a valid registration shadow issue date.") from None
    return facility, mode, origin


def _record_id(facility_id, mode, origin):
    prefix = facility_id + "--" if facility_id else ""
    return f"{prefix}{mode}-{origin}"


def issue_folder(root, record_id):
    facility, mode, _ = _issue_identity(record_id)
    return _namespace(root, mode, facility) / "outputs/stage2_runs" / record_id


def _check_workspace_path(root, folder):
    root = Path(root)
    for parent in (folder, *folder.parents):
        if parent.is_symlink():
            raise ValueError("Linked issue records or ledger directories are not supported.")
        if parent == root:
            return
    raise ValueError("Select an issue from this workspace.")


@contextmanager
def _series_lock(folder):
    """Serialize lineage publication by facility and release the lock on process exit."""
    lock_path = folder / ".issue.lock"
    if lock_path.is_symlink():
        raise ValueError("Linked issue ledger locks are not supported.")
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as error:
        raise ValueError("Could not open the private issue ledger lock.") from error
    with os.fdopen(descriptor, "r+b") as handle:
        info = os.fstat(handle.fileno())
        if not S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("The issue ledger lock must be a private regular file.")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise ValueError("Another issue is being sealed for this facility. Try again shortly.") from error
        yield


def _hash_files(folder):
    hashes = {}
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.is_symlink():
            raise ValueError("Issue ledger contains a linked or unexpected artifact.")
        if path.name != RECORD:
            with path.open("rb") as stream:
                hashes[path.name] = file_digest(stream, "sha256").hexdigest()
    return hashes


def _scoped_record_matches(record, folder, facility):
    """Check that the receipt identity agrees with its hashed plan metadata."""
    try:
        notes = json.loads((folder / "notes.json").read_bytes())
        context = notes["location_context"]
        settings = notes["settings"]
        current = record["mode"] == "current"
        expected_prospective = current and context["source_data_class"] != "synthetic"
        model = record["model_identity"].copy()
        model_sha = model.pop("model_sha256")
        started = pd.Timestamp(record["issue_started_utc"])
        issued = pd.Timestamp(record["issued_at_utc"])
        first = pd.Timestamp(record["first_operating_interval_local"])
        cutoff = pd.Timestamp(record["source_cutoff"])
        zone = record["facility_timezone"]
        source_approval = record["source_approval"]
        if any(pd.isna(stamp) or stamp.tzinfo is None for stamp in (started, issued, first, cutoff)):
            return False
        if current and (not isinstance(source_approval, dict)
                        or not cutoff <= started <= issued < first
                        or issued - cutoff > pd.Timedelta(hours=24)
                        or str(issued.tz_convert(zone).date()) != record["origin"]):
            return False
        return (
            record["facility_id"] == facility == context["location_id"]
            and record["facility_timezone"] == context["timezone"]
            and 0 <= (first.tz_convert(zone).date() - date.fromisoformat(record["origin"])).days < 7
            and record["input_contract"] == SCOPED_CONTRACTS[record["mode"]] == context["input_contract"]
            and record["purpose"] == context["purpose"] == (CURRENT_SHADOW if current else REPLAY)
            and record["model_profile"] == context["model_profile"] == REGISTRATION_PROFILE
            and record["model_sha256"] == model_sha == digest(json_bytes(model))
            and record["input_zip_sha256"] == context["input_payload_sha256"]
            and record["source_approval"] == context.get("source_approval")
            and record["source_cutoff"] == context["source_cutoff"]
            and record["training_cutoff"] == context["training_cutoff"]
            and record["settings_sha256"] == digest(json_bytes(settings))
            and record["origin"] == settings["start"]
            and record["prospective_eligible"] is expected_prospective
            and all(record[field] == context[field] for field in SOURCE_IDENTITY)
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return False


def verify_issue(root, record_id):
    """Verify immutable issue files, dates, and each recorded parent hash."""
    first, expected, series_identity = None, None, None
    while record_id:
        facility, mode, origin = _issue_identity(record_id)
        folder = issue_folder(root, record_id)
        record = folder / RECORD
        _check_workspace_path(root, record)
        try:
            raw = record.read_bytes()
            metadata = json.loads(raw)
        except (OSError, ValueError) as error:
            raise ValueError("Issue record is missing or unreadable.") from error
        required = {"notes.json", "provider.zip", *(f"{key}.csv" for key in seq.KEYS)}
        hashes = _hash_files(folder)
        if (not isinstance(metadata, dict) or metadata.get("record_id") != record_id
                or metadata.get("schema_version") != (2 if facility else 1)
                or metadata.get("mode") != mode or metadata.get("origin") != origin
                or not required.issubset(hashes) or hashes["provider.zip"] != metadata.get("input_zip_sha256")
                or metadata.get("artifact_sha256") != hashes
                or expected is not None and digest(raw) != expected):
            raise ValueError("Issue artifact or parent receipt failed integrity verification.")
        if facility:
            if not _scoped_record_matches(metadata, folder, facility):
                raise ValueError("The sealed issue's facility or source identity is inconsistent.")
            identity = tuple(metadata[field] for field in (*SOURCE_IDENTITY, "facility_timezone", "model_sha256"))
            if series_identity is not None and identity != series_identity:
                raise ValueError("The issue and its parent use different facility, source, or model settings.")
            series_identity = identity
        first = metadata if first is None else first
        record_id = metadata.get("parent_issue_id")
        expected = metadata.get("parent_manifest_sha256")
        if record_id:
            previous = pd.Timestamp(origin) - pd.Timedelta(days=7)
            if not expected or record_id != _record_id(facility, mode, previous.date()):
                raise ValueError("Issue parent must be the preceding week for the same facility and workflow.")
        elif expected is not None:
            raise ValueError("Issue parent identity is incomplete.")
    return first


def _series_choices(root, mode, facility_id=None):
    folder = _namespace(root, mode, facility_id) / "outputs/stage2_runs"
    _check_workspace_path(root, folder)
    found = []
    for path in folder.glob(_record_id(facility_id, mode, "*")):
        try:
            _issue_identity(path.name)
        except ValueError:
            continue
        if path.is_dir() and not path.is_symlink() and (path / RECORD).is_file():
            found.append(path)
    return sorted(found, reverse=True)


def issue_choices(root=ROOT, mode="current", *, facility_id="facility_1"):
    if mode not in SCOPED_CONTRACTS or facility_id not in HISTORICAL_SITES:
        raise ValueError("Select a registered facility and issue workflow.")
    choices = _series_choices(root, mode, facility_id)
    if facility_id == "facility_1":
        choices.extend(_series_choices(root, mode))
    return sorted(choices, key=lambda path: (_issue_identity(path.name)[2], path.name), reverse=True)


def all_current_issue_choices(root=ROOT):
    """Yield facility and path pairs for saved current-shadow issues."""
    for facility_id in HISTORICAL_SITES:
        for folder in issue_choices(root, facility_id=facility_id):
            yield facility_id, folder


def open_issue(root, record_id):
    verify_issue(root, record_id)
    facility, mode, _ = _issue_identity(record_id)
    run, hashes = seq.load(issue_folder(root, record_id), _namespace(root, mode, facility))
    return run, hashes


def _check_commitments(parent, run):
    settings = run["settings"]
    previous = seq.select(parent, settings.quantile, settings.policy)
    start = pd.Timestamp(settings.start)
    stop = start + pd.Timedelta(days=14)
    for table, columns in (
        ("coverage", ["block_start_dt", "scheduled_trainers"]),
        ("schedules", list(previous["schedules"])),
        ("workforce", list(previous["workforce"])),
        ("weekly", ["week_start", "modeled_paid_hours", "estimated_labor_cost_usd"]),
    ):
        frozen = [frame.loc[frame.week_start.ge(start) & frame.week_start.lt(stop), columns].reset_index(drop=True)
                  for frame in (previous[table], run[table])]
        try:
            pd.testing.assert_frame_equal(*frozen, check_dtype=False, check_exact=True)
        except AssertionError as error:
            raise ValueError(f"The sealed revision changed protected {table} records.") from error
    return str(stop.date())


def issue(run, raw, *, root=ROOT, parent_id=None, retrospective=False):
    """Seal a full plan before outcomes, or a separately named technical replay."""
    started = clock_now()
    current = not retrospective
    purpose, mode = (CURRENT_SHADOW, "current") if current else (REPLAY, "retrospective")
    settings, context = run["settings"], run.get("location_context") or {}
    if profile_of(run) != REGISTRATION_PROFILE or context.get("purpose") != purpose:
        raise ValueError("Registration issues require the matching current or retrospective workflow.")
    facility = Facility(context.get("location_id"), context.get("timezone"), context.get("location_validation"))
    scoped = context.get("input_contract") == SCOPED_CONTRACTS[mode]
    scope = facility.location_id if scoped else None
    if not scoped and facility.location_id != "facility_1":
        raise ValueError("Use the facility-scoped reviewed source contract for this site.")
    prepared = prepare_registration(raw, settings, facility, now=started, expected_purpose=purpose,
                                    trusted_key=trusted_key(root, facility.location_id)
                                    if current and not scoped else None,
                                    **({"workspace": root} if scoped else {}))
    identity_fields = ("input_payload_sha256", "source_cutoff", "training_cutoff", "input_contract", "source_approval")
    if scoped:
        identity_fields += SOURCE_IDENTITY
        if any(not prepared["context"].get(field) for field in SOURCE_IDENTITY):
            raise ValueError("The reviewed source must identify the facility configuration and provider mapping.")
        if current and not isinstance(prepared["context"].get("source_approval"), dict):
            raise ValueError("A verified source approval is required before sealing a current issue.")
    for field in identity_fields:
        if context.get(field) != prepared["context"].get(field):
            raise ValueError("Issue input does not match the forecast's validated source identity.")
    synthetic = scoped and context.get("source_data_class") == "synthetic"
    prospective = current and not synthetic
    options = sorted(available_choices(run))
    if not options:
        raise ValueError("Select a valid staffing alternative before sealing this issue.")
    if current and not parent_id:
        if facility.location_id == "facility_1":
            if set(options) != OPTIONS | {(q, "Peak-ready") for q, _ in OPTIONS}:
                raise ValueError("An initial Facility 1 current shadow issue requires all six staffing alternatives.")
        elif set(options) != OPTIONS:
            raise ValueError("An initial current shadow issue for this setup requires all three Cost-efficient alternatives.")
    if parent_id and len(options) != 1:
        raise ValueError("Freeze one selected staffing option for the weekly revision.")
    if scoped and facility.location_id != "facility_1" and not set(options) <= OPTIONS:
        raise ValueError("This facility's current rule set supports Cost-efficient plans only.")
    if current:
        start = pd.Timestamp(settings.start)
        signed = prepared["exceptions"]
        effective = {date: rule for date, rule in run.get("calendar_exceptions", {}).items()
                     if start <= pd.Timestamp(date) < start + pd.Timedelta(days=28)}
        if effective != signed:
            raise ValueError("The issued calendar does not match the signed operating rules.")
    first = operating_slots(settings, exceptions=run.get("calendar_exceptions"))[0]
    for quantile, policy in options:
        seq.validate(seq.select(run, quantile, policy))
    origin = str(pd.Timestamp(settings.start).date())
    record_id = _record_id(scope, mode, origin)
    folder = issue_folder(root, record_id)
    _check_workspace_path(root, folder.parent)
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check_workspace_path(root, folder.parent)
    with _series_lock(folder.parent):
        if folder.exists() or folder.is_symlink():
            raise ValueError("This forecast origin already has a sealed issue.")
        prior = _series_choices(root, mode, scope)
        if prior and parent_id != prior[0].name:
            raise ValueError("Use the previous sealed issue as parent for the weekly revision.")
        parent_sha = lock = None
        model = model_identity()
        if parent_id:
            previous = pd.Timestamp(origin) - pd.Timedelta(days=7)
            if parent_id != _record_id(scope, mode, previous.date()):
                raise ValueError("Issue parent must be the preceding week for the same facility and workflow.")
            prior_receipt = verify_issue(root, parent_id)
            parent, _ = open_issue(root, parent_id)
            parent_record = issue_folder(root, parent_id) / RECORD
            if prior_receipt["model_sha256"] != model["model_sha256"]:
                raise ValueError("Weekly shadow revisions require the frozen parent model identity.")
            if scoped and any(prior_receipt[field] != context[field] for field in SOURCE_IDENTITY):
                raise ValueError("A changed facility configuration or provider needs a separately reviewed baseline.")
            if scoped and prior_receipt["facility_timezone"] != facility.timezone:
                raise ValueError("A changed facility timezone needs a separately reviewed baseline.")
            if run.get("audit", {}).get("parent_plan_id") != parent_id:
                raise ValueError("The revision must be calculated from the selected sealed parent.")
            lock = _check_commitments(parent, run)
            parent_sha = digest(parent_record.read_bytes())
        with TemporaryDirectory(prefix=".sealing-", dir=folder.parent) as scratch:
            staged = Path(scratch)
            for name in seq.KEYS:
                run[name].to_csv(staged / f"{name}.csv", index=False)
            for q, policy in options:
                path = staged / f"{q}-{policy.lower()}-headcount.xlsx"
                path.write_bytes(manager_excel_bytes(run, q, policy))
            (staged / "provider.zip").write_bytes(raw)
            (staged / "notes.json").write_text(json.dumps(dict(
                settings=asdict(settings), warnings=run["warnings"], location_context=context,
                calendar_exceptions=run.get("calendar_exceptions", {}), audit=run.get("audit", {}),
                historical_or_demo=retrospective,
                approval_status="SYNTHETIC_QA_ONLY" if synthetic else "SHADOW_EVALUATION_ONLY",
            ), default=str, sort_keys=True) + "\n")
            hashes = _hash_files(staged)
            sealed_at = clock_now()
            if sealed_at < started:
                raise ValueError("The system clock moved backwards during issue preparation.")
            if current:
                require_issue_window(settings, first, facility.timezone, sealed_at)
                cutoff = pd.Timestamp(context["source_cutoff"])
                if sealed_at - cutoff > pd.Timedelta(hours=24):
                    raise ValueError("Source exceeded its 24-hour age limit before publication.")
            metadata = dict(
                schema_version=2 if scoped else 1, record_id=record_id, origin=origin, mode=mode, purpose=purpose,
                issue_started_utc=started.isoformat(), issued_at_utc=sealed_at.isoformat(),
                first_operating_interval_local=first.tz_localize(facility.timezone).isoformat(),
                prospective_eligible=prospective,
                independent_publication=("SYNTHETIC_QA" if synthetic else "PENDING" if current else "RETROSPECTIVE_TEST"),
                source_approval=context.get("source_approval"), input_zip_sha256=digest(raw),
                source_cutoff=context["source_cutoff"], training_cutoff=context["training_cutoff"],
                input_contract=context["input_contract"], model_profile=REGISTRATION_PROFILE,
                model_sha256=model["model_sha256"], model_identity=model,
                settings_sha256=digest(json_bytes(asdict(settings))),
                parent_issue_id=parent_id, parent_manifest_sha256=parent_sha, lock_end_exclusive=lock,
                alternatives=[{"quantile": q, "policy": policy} for q, policy in options], artifact_sha256=hashes,
            )
            if scoped:
                metadata.update(facility_id=facility.location_id, facility_timezone=facility.timezone,
                                **{field: context[field] for field in SOURCE_IDENTITY})
            (staged / RECORD).write_bytes(json_bytes(metadata))
            if current:
                published_at = clock_now()
                require_issue_window(settings, first, facility.timezone, published_at)
                if published_at < sealed_at or published_at - cutoff > pd.Timedelta(hours=24):
                    raise ValueError("Recheck the system clock and fresh source before publication.")
            staged.rename(folder)
    return metadata
