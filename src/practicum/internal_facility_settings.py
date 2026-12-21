"""Profile-local manager settings and read-only package configuration review."""

from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
from stat import S_ISREG
from tempfile import TemporaryDirectory

from practicum.facility_onboarding import LIMIT, decode, profile_id, validated_profile
from practicum.provider_contract import LOAD_DEFINITION
from practicum.registration_internal import INTERNAL_CONTRACT, INTERNAL_PLANNING, OWNER_FIELD
from practicum.registration_profile import (
    CALENDAR, DATE, HEX, HISTORY, INSTANT, MANIFEST, MANIFEST_FIELDS, MAX_HISTORY_DAYS,
    PORTABLE_FIELDS, REGISTRATION_PROFILE, VERSION_TOKEN, WORKLOAD_UNIT, _read_package, _unique, digest,
)
from practicum.registration_shadow_source import json_bytes
from practicum.registration_sites import HISTORICAL_SITES


_REVIEW_FIELDS = {"profile", "configuration_sha256"}
_RECORD_FIELDS = _REVIEW_FIELDS | {"settings_confirmed_at"}
_DATA_CLASSES = ("genuine", "synthetic")
DEFAULT_CONFIGURATION_VERSION = "internal-v1"
_BOOKING_METADATA = (
    "timezone", "source_system", "source_version",
    "provider_customer_id", "provider_location_id", "calendar_version",
)
_ZIP_FIELDS = ("location_id", *_BOOKING_METADATA, "configuration_sha256")


def _require_facility(facility_id):
    if not isinstance(facility_id, str) or facility_id not in HISTORICAL_SITES:
        raise ValueError("Choose a supported facility.")


def _review(document, facility_id=None):
    if not isinstance(document, dict) or set(document) != _REVIEW_FIELDS:
        raise ValueError("Use the facility configuration JSON exported by internal planning.")
    profile = validated_profile(document["profile"])
    if facility_id is not None and profile["location_id"] != facility_id:
        raise ValueError("This configuration belongs to a different facility.")
    if document["configuration_sha256"] != profile_id(profile):
        raise ValueError("This configuration does not match its recorded fingerprint.")
    return document


def review_configuration(data, facility_id):
    """Read the exact exported configuration envelope without saving or confirming it."""
    _require_facility(facility_id)
    try:
        document = decode(data)
    except ValueError as err:
        raise ValueError("Choose a valid facility configuration JSON file with unique fields.") from err
    return _review(document, facility_id)


def review_booking_configuration(data, facility_id):
    """Inspect structure and file integrity, without authorizing a booking package."""
    _require_facility(facility_id)
    files = _read_package(data, INTERNAL_PLANNING)
    try:
        manifest = json.loads(files[MANIFEST], object_pairs_hook=_unique)
    except (ValueError, RecursionError) as err:
        raise ValueError("Registration manifest must be valid JSON with unique field names.") from err
    if not isinstance(manifest, dict):
        raise ValueError("Registration manifest must contain one JSON object.")
    if manifest.get("schema_version") != INTERNAL_CONTRACT or manifest.get("purpose") != INTERNAL_PLANNING:
        raise ValueError("Choose an internal planning booking ZIP for this workflow.")
    if manifest.get("location_id") != facility_id:
        raise ValueError("This booking ZIP belongs to a different facility.")
    if set(manifest) != MANIFEST_FIELDS | PORTABLE_FIELDS | {OWNER_FIELD}:
        raise ValueError("This booking ZIP is missing required manifest information or contains unsupported fields.")
    if (manifest["model_profile"], manifest["target_version"], manifest["workload_unit"]) != (
        REGISTRATION_PROFILE, LOAD_DEFINITION, WORKLOAD_UNIT
    ):
        raise ValueError("Ask the data team for the supported registration workload format.")
    patterns = {
        "timezone": r"[A-Za-z0-9_+./-]{1,80}",
        "source_system": r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}",
        "source_version": VERSION_TOKEN,
        "provider_customer_id": VERSION_TOKEN,
        "provider_location_id": VERSION_TOKEN,
        "calendar_version": VERSION_TOKEN,
        "configuration_sha256": HEX,
        "source_artifact_sha256": HEX,
        "coverage_start": DATE,
        "coverage_end_exclusive": DATE,
        "source_export_cutoff": INSTANT,
    }
    if any(not isinstance(manifest[key], str) or not re.fullmatch(pattern, manifest[key])
           for key, pattern in patterns.items()):
        raise ValueError("Ask the data team to correct the dates and source identifiers in the booking ZIP.")
    try:
        first = date.fromisoformat(manifest["coverage_start"])
        end = date.fromisoformat(manifest["coverage_end_exclusive"])
    except ValueError as err:
        raise ValueError("Ask the data team to correct the coverage dates in the booking ZIP.") from err
    if not 0 < (end - first).days <= MAX_HISTORY_DAYS or end.weekday() != 0:
        raise ValueError("Ask the data team for a supported history range ending before a planning Monday.")
    if manifest["files_sha256"] != {name: digest(files[name]) for name in (HISTORY, CALENDAR)}:
        raise ValueError("The booking ZIP failed its file integrity check. Request a fresh ZIP from your data team.")
    return {key: manifest[key] for key in (*_ZIP_FIELDS, "coverage_start", "coverage_end_exclusive")}


def suggest_booking_configuration(draft, hints):
    """Fill missing source details only when the complete draft exactly matches the ZIP."""
    if not draft or draft.get("location_id") != hints.get("location_id"):
        return None
    candidate = draft.copy()
    for field in _BOOKING_METADATA:
        if candidate.get(field) and candidate[field] != hints[field]:
            return None
        candidate[field] = hints[field]
    if not candidate.get("configuration_version"):
        candidate["configuration_version"] = DEFAULT_CONFIGURATION_VERSION
    try:
        validated_profile(candidate)
    except ValueError:
        return None
    return candidate if profile_id(candidate) == hints["configuration_sha256"] else None


def require_configuration_match(review, package):
    """Compare a reviewed profile to its matching ZIP manifest, leaving intake validation intact."""
    profile = _review(review)["profile"]
    hints = review_booking_configuration(package, profile["location_id"])
    if any(hints[key] != (review[key] if key == "configuration_sha256" else profile[key]) for key in _ZIP_FIELDS):
        raise ValueError("The booking ZIP and configuration JSON refer to different settings.")


def _storage(workspace):
    outputs = Path(workspace).resolve() / "outputs"
    storage = outputs / "internal_facility_settings"
    if outputs.is_symlink() or storage.is_symlink():
        raise OSError("The local facility settings location contains a linked path.")
    return storage


def _path(workspace, facility_id, data_class):
    _require_facility(facility_id)
    if data_class not in _DATA_CLASSES:
        raise ValueError("Choose genuine data or synthetic QA data.")
    facility = _storage(workspace) / facility_id
    record = facility / (data_class + ".json")
    if facility.is_symlink() or record.is_symlink():
        raise OSError("The local facility settings location contains a linked path.")
    return record


def _confirmation_time(value):
    if not isinstance(value, str) or not re.fullmatch(INSTANT, value):
        raise ValueError("Facility settings confirmation needs an actual offset-bearing timestamp.")
    if not value.endswith("Z") and int(value[-2:]) >= 60:
        raise ValueError("The facility settings confirmation timestamp is invalid.")
    try:
        confirmed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as err:
        raise ValueError("The facility settings confirmation timestamp is invalid.") from err
    if confirmed > datetime.now(timezone.utc):
        raise ValueError("Facility settings confirmation cannot be dated in the future.")
    return value


def _read_record(path):
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        if not S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Local settings must be a regular file.")
        return decode(stream.read(LIMIT + 1))


def load_confirmed_settings(workspace, facility_id, data_class):
    """Read the most recent explicit confirmation for this facility and data class."""
    try:
        document = _read_record(_path(workspace, facility_id, data_class))
        if document is None:
            return None
        if set(document) != _RECORD_FIELDS:
            raise ValueError("Local settings do not use the expected format.")
        _review({key: document[key] for key in _REVIEW_FIELDS}, facility_id)
        if document["profile"]["source_data_class"] != data_class:
            raise ValueError("Local settings use a different source data class.")
        _confirmation_time(document["settings_confirmed_at"])
    except ValueError as err:
        raise ValueError("Saved facility settings could not be verified. Review and confirm the settings again.") from err
    return document


def _write_record(destination, record, *, replace):
    path = destination()
    raw = json_bytes(record)
    if len(raw) > LIMIT:
        raise ValueError("Facility settings exceed the local configuration limit.")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=path.parent, prefix=".settings-") as directory:
        staged = Path(directory) / "settings.json"
        with staged.open("xb") as stream:
            staged.chmod(0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            staged.replace(destination())
        else:
            os.link(staged, destination())


def save_confirmed_settings(workspace, profile, settings_confirmed_at):
    """Persist the exact settings following an explicit manager confirmation."""
    profile = validated_profile(profile)
    record = {
        "profile": profile,
        "configuration_sha256": profile_id(profile),
        "settings_confirmed_at": _confirmation_time(settings_confirmed_at),
    }
    _write_record(lambda: _path(workspace, profile["location_id"], profile["source_data_class"]),
                  record, replace=True)
    return record


def _qa_path(workspace):
    path = _storage(workspace) / "qa_draft.json"
    if path.is_symlink():
        raise OSError("The local QA draft location contains a linked path.")
    return path


def _review_qa_draft(record):
    profile = _review(record)["profile"]
    if profile["source_data_class"] != "synthetic":
        raise ValueError("Only synthetic configurations can be staged as a QA draft.")
    return record


def load_qa_settings_draft(workspace):
    """Read an externally staged synthetic draft with no confirmation or approval."""
    record = _read_record(_qa_path(workspace))
    return _review_qa_draft(record) if record is not None else None


def stage_qa_settings_draft(workspace, profile):
    """Stage synthetic QA settings without changing existing configurations."""
    profile = validated_profile(profile)
    record = _review_qa_draft({"profile": profile, "configuration_sha256": profile_id(profile)})
    try:
        _write_record(lambda: _qa_path(workspace), record, replace=False)
    except FileExistsError:
        if load_qa_settings_draft(workspace) != record:
            raise ValueError("This workspace already has a different staged QA draft.") from None
    return record
