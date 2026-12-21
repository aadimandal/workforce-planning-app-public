"""Clock and source-authorization checks for the registration shadow contract."""
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory

import pandas as pd

CURRENT_SHADOW = "current_shadow"
SHADOW_CONTRACT = "workforce.registration-shadow/1.0"
APPROVAL = "source_approval.json"
SIGNATURE = "source_approval.sig"
CHECKS = ("authoritative_complete_grid", "source_semantics_confirmed",
          "settings_and_commitment_policy_approved")
APPROVAL_FIELDS = {"manifest_sha256", "settings_sha256", "approved_at", "approval_reference", *CHECKS}


def digest(raw):
    return sha256(raw).hexdigest()


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode() + b"\n"


def settings_digest(settings):
    values = asdict(settings)
    for field in ("quantile", "policy", "compare_all_quantiles", "compare_policies"):
        del values[field]
    for field in ("hourly_rate", "min_shift_hours"):
        values[field] = float(values[field])
    values["closed_dates"] = sorted(set(values["closed_dates"]))
    return digest(json_bytes(values))


def clock_now():
    return pd.Timestamp.now(tz="UTC")


def require_issue_window(settings, first_slot, timezone, now):
    local = now.tz_convert(timezone)
    first = pd.Timestamp(first_slot).tz_localize(timezone)
    if local.date() != pd.Timestamp(settings.start).date() or local >= first:
        raise ValueError("Issue the current shadow forecast on the planning Monday before the first operating interval.")


def validate_source_approval(files, manifest, settings, cutoff, now, trusted_key, *,
                             unique_fields, instant_pattern, reference_pattern):
    if trusted_key is None or not Path(trusted_key).is_file() or Path(trusted_key).is_symlink():
        raise ValueError("Install the independently verified source-approval public key in this evaluation profile.")
    if settings.stale_data_demo_override or settings.closed_dates:
        raise ValueError("Current shadow planning requires source-certified calendar exceptions and reference settings.")
    try:
        raw_key = Path(trusted_key).read_bytes()
        approval = json.loads(files[APPROVAL], object_pairs_hook=unique_fields)
    except (OSError, ValueError) as error:
        raise ValueError("Source approval or its configured public key is unreadable.") from error
    if (not isinstance(approval, dict) or set(approval) != APPROVAL_FIELDS
            or not all(approval[field] is True for field in CHECKS)
            or approval["manifest_sha256"] != digest(manifest)
            or approval["settings_sha256"] != settings_digest(settings)):
        raise ValueError("Source approval must certify the exact history, calendar, workload and staffing rules.")
    if any(not isinstance(approval[name], str) or not re.fullmatch(pattern, approval[name])
           for name, pattern in (("approved_at", instant_pattern), ("approval_reference", reference_pattern))):
        raise ValueError("Source approval requires an actual offset-bearing timestamp and stable reference.")
    approved_at = pd.Timestamp(approval["approved_at"])
    if not cutoff <= approved_at <= now or now - cutoff > pd.Timedelta(hours=24):
        raise ValueError("Source approval must follow the export cutoff and the source must be at most 24 hours old.")
    openssl = which("openssl")
    if not openssl or not raw_key.startswith(b"-----BEGIN PUBLIC KEY-----") or len(raw_key) > 8_000:
        raise ValueError("A valid configured public key and OpenSSL signature verification are required.")
    with TemporaryDirectory(prefix="workforce-source-approval-") as out:
        target = Path(out)
        key = target / "key.pem"
        statement = target / APPROVAL
        signature = target / SIGNATURE
        key.write_bytes(raw_key)
        statement.write_bytes(files[APPROVAL])
        signature.write_bytes(files[SIGNATURE])
        try:
            verified = subprocess.run(
                [openssl, "dgst", "-sha256", "-verify", str(key), "-signature", str(signature), str(statement)],
                capture_output=True, timeout=10, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError("Source approval signature verification could not complete.") from error
    if verified.returncode != 0:
        raise ValueError("Source approval signature does not match the configured public key.")
    return {
        "approval_reference": approval["approval_reference"],
        "approved_at": approved_at.isoformat(),
        "statement_sha256": digest(files[APPROVAL]),
        "signature_sha256": digest(files[SIGNATURE]),
        "trusted_key_sha256": digest(raw_key),
        "settings_sha256": approval["settings_sha256"],
    }
