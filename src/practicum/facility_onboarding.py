"""Facility-scoped approved configuration and exact-package review receipts."""

from base64 import b64decode, b64encode
from datetime import date, timedelta
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from practicum.facility_testing_defaults import DAYS, weekly_rules
from practicum.registration_shadow_source import json_bytes
from practicum.registration_sites import HISTORICAL_SITES
from practicum.replanning_validation import normalize_exceptions
from practicum.stage2_engine import Settings


ROOT = Path(__file__).resolve().parents[2]
LIMIT = 200_000
LOG = logging.getLogger(__name__)
HEX = r"[a-f0-9]{64}"
TOKEN = r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}"
PROFILE = {
    "location_id", "timezone", "source_system", "source_version", "provider_customer_id",
    "provider_location_id", "configuration_version", "calendar_version", "weekly_hours",
    "dated_exceptions", "staffing_assumptions", "source_data_class",
}
PAYLOAD = {"profile", "package_sha256", "review_reference", "historical_evaluation_reference"}
STAFF = {"capacity", "min_trainers", "athletes_per_trainer", "hourly_rate", "min_shift_hours"}


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Approval JSON contains a duplicate field.")
    return result


def decode(data):
    if not isinstance(data, bytes) or len(data) > LIMIT:
        raise ValueError("Facility approval file must be a small JSON document.")
    try:
        result = json.loads(data, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as err:
        raise ValueError("Facility approval JSON is invalid.") from err
    if not isinstance(result, dict):
        raise ValueError("Facility approval must contain a JSON object.")
    return result


def _text(value, pattern=TOKEN):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def validated_profile(profile):
    if not isinstance(profile, dict) or set(profile) != PROFILE:
        raise ValueError("Facility configuration has missing or unsupported fields.")
    site = profile["location_id"]
    zone = profile["timezone"]
    if not isinstance(site, str) or site not in HISTORICAL_SITES or not isinstance(zone, str) or len(zone) > 80:
        raise ValueError("Choose a supported facility and its verified local timezone.")
    try:
        ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError) as err:
        raise ValueError("Use the verified IANA timezone for this facility.") from err
    if site == "facility_1" and zone != HISTORICAL_SITES[site].timezone:
        raise ValueError("Facility 1 keeps its verified reference timezone.")
    for name in ("source_version", "configuration_version", "calendar_version"):
        if not _text(profile[name]):
            raise ValueError("Enter a stable source, calendar and staffing configuration version.")
    if not _text(profile["source_system"], r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}"):
        raise ValueError("Enter a supported form of booking provider name.")
    if not all(_text(profile[key]) for key in ("provider_customer_id", "provider_location_id")):
        raise ValueError("Enter verified provider customer and location identifiers.")
    if profile["source_data_class"] not in ("genuine", "synthetic"):
        raise ValueError("Identify the configuration as genuine or synthetic QA data.")
    staffing = profile["staffing_assumptions"]
    if not isinstance(staffing, dict) or set(staffing) != STAFF:
        raise ValueError("Complete all five supported staffing assumptions.")
    if any(type(staffing[x]) is not int for x in ("capacity", "min_trainers", "athletes_per_trainer")):
        raise ValueError("Trainer limits and workload ratio must be whole numbers.")
    if any(type(staffing[x]) not in (float, int) for x in ("hourly_rate", "min_shift_hours")):
        raise ValueError("Wage and active shift duration must be numeric.")
    model_settings = settings_for(profile, "2000-01-03")
    model_settings.check()
    if site == "facility_1":
        from practicum.sponsor_policy import validate_sponsor_settings
        validate_sponsor_settings(model_settings)
    weekly = profile["weekly_hours"]
    if not isinstance(weekly, dict) or set(weekly) != set(DAYS):
        raise ValueError("The approved calendar needs one rule for each day of the week.")
    hours = []
    for day in DAYS:
        rule = weekly[day]
        if rule == {"closed": True} and rule.get("closed") is True:
            hours.append(("Closed", None))
        elif isinstance(rule, dict) and set(rule) == {"open", "close"}:
            hours.append((rule["open"], rule["close"]))
        else:
            raise ValueError("Each day needs opening and closing times or a closure.")
    if weekly_rules(hours, staffing["min_shift_hours"]) != weekly:
        raise ValueError("The weekly calendar must use exact half-hour clocks.")
    dated = profile["dated_exceptions"]
    if (not isinstance(dated, dict) or len(dated) > 3660
            or any(not _text(day, r"\d{4}-\d{2}-\d{2}") for day in dated)):
        raise ValueError("Dated exceptions must use local ISO dates.")
    if normalize_exceptions(dated) != dated:
        raise ValueError("Dated exceptions must use complete and normalized operating rules.")
    for rule in dated.values():
        if not rule.get("closed"):
            weekly_rules([(rule["open"], rule["close"])] * 7, staffing["min_shift_hours"])
    return profile


def settings_for(profile, origin, quantile="q90", policy="Cost-efficient", *, compare=True):
    return Settings(start=origin, quantile=quantile, policy=policy,
                    compare_all_quantiles=compare,
                    compare_policies=compare and profile["location_id"] == "facility_1",
                    **profile["staffing_assumptions"])


def profile_id(profile):
    return sha256(json_bytes(profile)).hexdigest()


def expected_calendar(profile, first, end_exclusive):
    start = date.fromisoformat(first)
    end = date.fromisoformat(end_exclusive) + timedelta(days=28)
    if not 0 < (end-start).days <= 20*366+28:
        raise ValueError("The approved calendar exceeds the supported history range.")
    result = {}
    for offset in range((end-start).days):
        day = start + timedelta(days=offset)
        key = day.isoformat()
        result[key] = profile["dated_exceptions"].get(key, profile["weekly_hours"][DAYS[day.weekday()]])
    return result


def _folder(workspace, site):
    if not isinstance(site, str) or site not in HISTORICAL_SITES:
        raise ValueError("Choose a supported facility.")
    root = Path(workspace).resolve()
    directory = root / "outputs" / "facility_onboarding" / site
    if any(p.is_symlink() for p in (directory, directory.parent, directory.parent.parent)):
        raise ValueError("The facility approval directory cannot contain linked folders.")
    return directory


def _leaf(folder, name):
    path = folder / name
    if folder.is_symlink() or path.is_symlink():
        raise ValueError("Linked facility approvals are unsupported.")
    return path


def _read(path, max_bytes=LIMIT):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > max_bytes:
        raise ValueError("The required local facility approval is missing or unreadable.")
    return path.read_bytes()


def public_key(workspace, site):
    key = _leaf(_folder(workspace, site), "trusted_public.pem")
    raw = _read(key, 8000)
    if not raw.startswith(b"-----BEGIN PUBLIC KEY-----"):
        raise ValueError("An independently verified public key is required for this facility.")
    return key


def _write_new(path, raw):
    from os import link

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(dir=path.parent, prefix=".approval-") as directory:
        tmp = Path(directory) / "new"
        tmp.write_bytes(raw)
        tmp.chmod(0o600)
        try:
            link(tmp, path)
        except FileExistsError:
            return False
    return True


def pin_key(workspace, site, pem, fingerprint):
    if (not isinstance(pem, bytes) or len(pem) > 8000 or not pem.startswith(b"-----BEGIN PUBLIC KEY-----")
            or sha256(pem).hexdigest() != fingerprint):
        raise ValueError("The supplied public key does not match its independently verified SHA-256.")
    path = _leaf(_folder(workspace, site), "trusted_public.pem")
    openssl = which("openssl")
    if not openssl:
        raise ValueError("OpenSSL is required to verify the facility signing key.")
    parsed = subprocess.run([openssl, "pkey", "-pubin", "-noout"], input=pem,
                            capture_output=True, timeout=10, check=False)
    if parsed.returncode != 0:
        raise ValueError("The supplied PEM public key is invalid.")
    if not _write_new(path, pem) and _read(path, 8000) != pem:
        raise ValueError("This facility already has a different trusted key. Contact the trust administrator.")
    return path


def _openssl(arguments):
    binary = which("openssl")
    if not binary:
        raise ValueError("OpenSSL is required for facility approval signatures.")
    try:
        return subprocess.run([binary, *arguments], timeout=10, capture_output=True, check=False)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise ValueError("Facility approval signature verification could not complete.") from err


def _payload(value):
    if not isinstance(value, dict) or set(value) != PAYLOAD:
        raise ValueError("Facility approval has missing or unsupported fields.")
    validated_profile(value["profile"])
    if not _text(value["review_reference"]):
        raise ValueError("Facility approval needs a stable review reference.")
    if value["package_sha256"] is not None and not _text(value["package_sha256"], HEX):
        raise ValueError("A historical review must bind the exact ZIP SHA-256.")
    if value["historical_evaluation_reference"] is not None and not _text(value["historical_evaluation_reference"]):
        raise ValueError("Current shadow needs an independently approved historical evaluation reference.")
    return value


def signed_certificate(payload, private_key):
    payload = _payload(payload)
    with TemporaryDirectory(prefix="workforce-facility-sign-") as directory:
        statement = Path(directory) / "statement.json"
        statement.write_bytes(json_bytes(payload))
        result = _openssl(["dgst", "-sha256", "-sign", str(private_key), str(statement)])
    if result.returncode != 0:
        raise ValueError("Could not sign the facility approval with the supplied private key.")
    return json_bytes({"payload": payload, "signature": b64encode(result.stdout).decode("ascii")})


def verify_certificate(workspace, site, raw):
    document = decode(raw)
    if set(document) != {"payload", "signature"} or not isinstance(document["signature"], str):
        raise ValueError("Use the signed facility approval from the data team.")
    # Check the signature before using any uploaded configuration to control planning.
    key = public_key(workspace, site)
    try:
        signature = b64decode(document["signature"], validate=True)
        statement = json_bytes(document["payload"])
    except (ValueError, TypeError, RecursionError) as err:
        raise ValueError("The facility approval signature or statement is malformed.") from err
    if not 0 < len(signature) <= 16000:
        raise ValueError("The facility approval signature is malformed.")
    with TemporaryDirectory(prefix="workforce-facility-verify-") as directory:
        root = Path(directory)
        sig_file, payload_file = root / "signature", root / "payload"
        sig_file.write_bytes(signature)
        payload_file.write_bytes(statement)
        result = _openssl(["dgst", "-sha256", "-verify", str(key), "-signature", str(sig_file), str(payload_file)])
    if result.returncode != 0:
        raise ValueError("Facility approval signature does not match this facility's trusted key.")
    payload = _payload(document["payload"])
    if payload["profile"]["location_id"] != site:
        raise ValueError("The facility approval is for a different site.")
    return payload


def _record(workspace, site, kind, identity):
    if not _text(identity, HEX):
        raise ValueError("Use a valid immutable approval fingerprint.")
    return _leaf(_folder(workspace, site) / kind, identity + ".json")


def install_certificate(workspace, site, raw):
    approval = verify_certificate(workspace, site, raw)
    ident = profile_id(approval["profile"])
    # Publish the configuration last so it is not offered as selectable when
    # a package binding conflicts with an existing historical review.
    targets = []
    if approval["package_sha256"]:
        targets.append(("historical", approval["package_sha256"]))
    if approval["historical_evaluation_reference"]:
        targets.append(("evaluations", ident))
    targets.append(("profiles", ident))
    paths = [_record(workspace, site, kind, identifier) for kind, identifier in targets]

    def require_compatible(path):
        previous = verify_certificate(workspace, site, _read(path))
        if profile_id(previous["profile"]) != ident:
            raise ValueError("This exact ZIP is already reviewed under a different configuration.")

    for path in paths:
        if path.exists():
            require_compatible(path)
    for path in paths:
        if not _write_new(path, raw):
            require_compatible(path)
    return approval


def approved_profile(workspace, site, ident, *, current=False):
    kind = "evaluations" if current else "profiles"
    path = _record(workspace, site, kind, ident)
    if not path.exists():
        raise ValueError("Import approved historical evaluation evidence for this configuration."
                         if current else "Import this facility's signed configuration first.")
    approval = verify_certificate(workspace, site, _read(path))
    if profile_id(approval["profile"]) != ident or (current and not approval["historical_evaluation_reference"]):
        raise ValueError("Local configuration or historical evaluation does not match the approved version.")
    return approval


def approved_history(workspace, site, raw_sha, ident):
    path = _record(workspace, site, "historical", raw_sha)
    if not path.exists():
        raise ValueError("Import the signed data-team review for this exact historical ZIP.")
    approval = verify_certificate(workspace, site, _read(path))
    if approval["package_sha256"] != raw_sha or profile_id(approval["profile"]) != ident:
        raise ValueError("Historical review does not match this ZIP and approved configuration.")
    registered = approved_profile(workspace, site, ident)["profile"]
    assert registered == approval["profile"]
    return approval


def profile_choices(workspace, site):
    folder = _folder(workspace, site) / "profiles"
    if folder.is_symlink():
        raise ValueError("The facility approval directory cannot contain linked folders.")
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            profile = approved_profile(workspace, site, path.stem)["profile"]
        except (OSError, ValueError) as error:
            LOG.warning("Unable to read one local approval for %s (%s).", site, type(error).__name__)
            continue
        yield path.stem, profile


def require_profile_settings(profile, settings):
    if (any(getattr(settings, key) != value for key, value in profile["staffing_assumptions"].items())
            or settings.stale_data_demo_override or settings.closed_dates
            or (profile["location_id"] != "facility_1" and
                (settings.policy != "Cost-efficient" or settings.compare_policies))):
        raise ValueError("Use the staffing settings approved for this facility and configuration.")
