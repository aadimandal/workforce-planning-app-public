#!/usr/bin/env python3
"""Prepare and check approved, provider-independent registration packages."""

import argparse
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
from os import link
from pathlib import Path
import re
from shutil import which
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from practicum.facility_onboarding import (
    LIMIT as CERTIFICATE_LIMIT,
    approved_profile,
    decode,
    expected_calendar,
    install_certificate,
    pin_key,
    profile_id,
    settings_for,
    signed_certificate,
    validated_profile,
    verify_certificate,
)
from practicum.provider_contract import Facility, LOAD_DEFINITION
from practicum.registration_profile import (
    CALENDAR,
    CALENDAR_FIELDS,
    DATE,
    HISTORY,
    HISTORY_FIELDS,
    MANIFEST,
    MAX_ZIP_BYTES,
    MEMBER_LIMITS,
    PORTABLE_CONTRACT,
    PORTABLE_SHADOW,
    REGISTRATION_PROFILE,
    REPLAY,
    WORKLOAD_UNIT,
    inspect_registration_content,
    manifest_preview,
    prepare_registration,
)
from practicum.registration_shadow_source import (
    APPROVAL,
    APPROVAL_FIELDS,
    CHECKS,
    CURRENT_SHADOW,
    SIGNATURE,
    clock_now,
    json_bytes,
    require_issue_window,
    settings_digest,
)
from practicum.registration_sites import HISTORICAL_SITES


HASH = r"[a-f0-9]{64}"
SOURCE_MAX_BYTES = 2_000_000_000
KEY_MAX_BYTES = 64_000


def read_bytes(path, limit):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Use a readable regular input file for {path.name}.")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} exceeds its supported file size.")
    return data


def source_digest(args):
    if args.source_artifact_sha256 is not None:
        if not re.fullmatch(HASH, args.source_artifact_sha256):
            raise ValueError("Enter the exact, lowercase SHA-256 of the original source artifact.")
        return args.source_artifact_sha256

    path = args.source_artifact
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= SOURCE_MAX_BYTES:
        raise ValueError("The original source must be a nonempty regular file of at most 2 GB.")
    total = 0
    digest = sha256()
    with path.open("rb") as source:
        while data := source.read(1_048_576):
            total += len(data)
            if total > SOURCE_MAX_BYTES:
                raise ValueError("The original source exceeds 2 GB.")
            digest.update(data)
    if not total:
        raise ValueError("The original source must not be empty.")
    return digest.hexdigest()


def write_new(path, content, suffix):
    if path.suffix.casefold() != suffix:
        raise ValueError(f"Choose a new {suffix} output filename.")
    parent = path.parent.resolve(strict=True)
    target = parent / path.name
    if not parent.is_dir() or target.exists() or target.is_symlink():
        raise ValueError("Choose a clean, unused output filename in an existing directory.")
    with TemporaryDirectory(dir=parent, prefix=".workforce-output-") as directory:
        staged = Path(directory) / "output"
        staged.write_bytes(content)
        staged.chmod(0o600)
        try:
            link(staged, target)
        except FileExistsError as error:
            raise ValueError("The output filename already exists. Choose a new name.") from error
    return str(target)


def read_profile(path):
    return validated_profile(decode(read_bytes(path, CERTIFICATE_LIMIT)))


def approved_settings(profile, origin):
    if not isinstance(origin, str) or not re.fullmatch(DATE, origin):
        raise ValueError("Use a planning Monday in YYYY-MM-DD format.")
    settings = settings_for(profile, origin)
    settings.check()
    facility = Facility(profile["location_id"], profile["timezone"])
    facility.check()
    return settings, facility


def calendar_csv(profile, start, origin):
    text = StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(CALENDAR_FIELDS)
    for day, rule in expected_calendar(profile, start, origin).items():
        closed = rule.get("closed") is True
        writer.writerow((day, "true", "", "") if closed else (day, "false", rule["open"], rule["close"]))
    return text.getvalue().encode()


def build_zip(members):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, content in members.items():
            info = ZipInfo(name)
            info.external_attr = 0o100600 << 16
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def check_private_key(path):
    key = read_bytes(path, KEY_MAX_BYTES)
    if not key.startswith((b"-----BEGIN PRIVATE KEY-----", b"-----BEGIN RSA PRIVATE KEY-----",
                           b"-----BEGIN EC PRIVATE KEY-----", b"-----BEGIN DSA PRIVATE KEY-----")):
        raise ValueError("Supply an externally held, readable private PEM key.")


def sign_statement(raw, private_key):
    binary = which("openssl")
    if not binary:
        raise ValueError("Install OpenSSL to sign or verify facility approvals.")
    with TemporaryDirectory(prefix="workforce-current-approval-") as directory:
        statement = Path(directory) / APPROVAL
        statement.write_bytes(raw)
        try:
            signing = subprocess.run(
                [binary, "dgst", "-sha256", "-sign", str(private_key.absolute()), str(statement)],
                input=b"", capture_output=True, timeout=10, check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise ValueError("Source approval signing timed out.") from error
    if signing.returncode != 0 or not 0 < len(signing.stdout) <= MEMBER_LIMITS[SIGNATURE]:
        raise ValueError("Could not sign current source approval with the supplied private key.")
    return signing.stdout


def command_pin(args):
    path = pin_key(args.workspace, args.facility, read_bytes(args.public_key, 8_000), args.fingerprint)
    return {"facility": args.facility, "public_key": str(path), "sha256": args.fingerprint}


def command_build(args):
    profile = read_profile(args.profile)
    settings, facility = approved_settings(profile, args.origin)
    site = facility.location_id
    purpose = CURRENT_SHADOW if args.current else REPLAY
    current_options = (args.workspace, args.private_key, args.approval_reference, args.confirm_source_approval)
    if args.current and not all(current_options):
        raise ValueError("Current preparation requires a workspace, private key, review reference, and explicit source attestation.")
    if not args.current and any(current_options):
        raise ValueError("Use current approval options only with --current.")

    history = read_bytes(args.history, MEMBER_LIMITS[HISTORY])
    calendar = calendar_csv(profile, args.coverage_start, args.origin)
    ident = profile_id(profile)
    manifest = {
        "schema_version": PORTABLE_SHADOW if args.current else PORTABLE_CONTRACT,
        "model_profile": REGISTRATION_PROFILE,
        "target_version": LOAD_DEFINITION,
        "workload_unit": WORKLOAD_UNIT,
        "purpose": purpose,
        **{key: profile[key] for key in ("location_id", "timezone", "source_system", "source_version",
                                        "provider_customer_id", "provider_location_id", "calendar_version")},
        "configuration_sha256": ident,
        "source_artifact_sha256": source_digest(args),
        "source_export_cutoff": args.source_export_cutoff,
        "coverage_start": args.coverage_start,
        "coverage_end_exclusive": args.origin,
        "files_sha256": {HISTORY: sha256(history).hexdigest(), CALENDAR: sha256(calendar).hexdigest()},
    }
    manifest_bytes = json_bytes(manifest)
    members = {MANIFEST: manifest_bytes, HISTORY: history, CALENDAR: calendar}
    if args.current:
        previous = approved_profile(args.workspace, site, ident, current=True)
        if previous["profile"] != profile:
            raise ValueError("The current source requires this exact approved historical configuration.")
        check_private_key(args.private_key)
        # These members have no authority until the exact manifest and settings are signed.
        preview = build_zip({**members, APPROVAL: b"", SIGNATURE: b""})
        *_, coverage = inspect_registration_content(preview, settings, facility, purpose, None, profile)
        approved_at = clock_now()
        require_issue_window(settings, coverage[0], facility.timezone, approved_at)
        approval = {
            "manifest_sha256": sha256(manifest_bytes).hexdigest(),
            "settings_sha256": settings_digest(settings),
            "approved_at": approved_at.isoformat(),
            "approval_reference": args.approval_reference,
            **dict.fromkeys(CHECKS, True),
        }
        assert set(approval) == APPROVAL_FIELDS
        statement = json_bytes(approval)
        members.update({APPROVAL: statement, SIGNATURE: sign_statement(statement, args.private_key)})
        raw = build_zip(members)
        prepared = prepare_registration(raw, settings, facility, expected_purpose=purpose, workspace=args.workspace)
        count = len(prepared["history"])
    else:
        raw = build_zip(members)
        *_, checked_history, _ = inspect_registration_content(raw, settings, facility, purpose, None, profile)
        count = len(checked_history)
    return {
        "output": write_new(args.output, raw, ".zip"),
        "sha256": sha256(raw).hexdigest(),
        "facility": site,
        "purpose": purpose,
        "history_half_hours": count,
        "status": "approved_current_source" if args.current else "validated_structure_awaiting_signed_historical_review",
    }


def command_certify(args):
    profile = read_profile(args.profile)
    key = args.private_key
    check_private_key(key)
    package_hash = None
    if args.package is not None:
        raw = read_bytes(args.package, MAX_ZIP_BYTES)
        meta = manifest_preview(raw)
        if meta.get("schema_version") != PORTABLE_CONTRACT or meta.get("purpose") != REPLAY:
            raise ValueError("Certification with --package requires a normalized version 2 historical ZIP.")
        settings, facility = approved_settings(profile, meta.get("coverage_end_exclusive"))
        inspect_registration_content(raw, settings, facility, REPLAY, None, profile)
        package_hash = sha256(raw).hexdigest()

    payload = {
        "profile": profile,
        "package_sha256": package_hash,
        "review_reference": args.review_reference,
        "historical_evaluation_reference": args.historical_evaluation_reference,
    }
    certificate = signed_certificate(payload, key.absolute())
    verify_certificate(args.workspace, profile["location_id"], certificate)
    return {
        "output": write_new(args.output, certificate, ".json"),
        "facility": profile["location_id"],
        "configuration_sha256": profile_id(profile),
        "package_sha256": package_hash,
    }


def command_install(args):
    receipt = install_certificate(args.workspace, args.facility, read_bytes(args.certificate, CERTIFICATE_LIMIT))
    return {
        "facility": args.facility,
        "configuration_sha256": profile_id(receipt["profile"]),
        "package_sha256": receipt["package_sha256"],
        "historical_evaluation_reference": receipt["historical_evaluation_reference"],
    }


def command_check(args):
    raw = read_bytes(args.package, MAX_ZIP_BYTES)
    meta = manifest_preview(raw)
    required = {"historical_replay": PORTABLE_CONTRACT, "current_shadow": PORTABLE_SHADOW}
    purpose, site = meta.get("purpose"), meta.get("location_id")
    if (not isinstance(site, str) or site not in HISTORICAL_SITES or not isinstance(purpose, str)
            or purpose not in required or meta.get("schema_version") != required[purpose]):
        raise ValueError("Choose a supported version 2 facility registration ZIP.")
    if args.facility is not None and args.facility != site:
        raise ValueError("The selected facility does not match the ZIP.")
    selected = approved_profile(args.workspace, site, meta.get("configuration_sha256"), current=purpose == CURRENT_SHADOW)
    profile = selected["profile"]
    settings, facility = approved_settings(profile, meta.get("coverage_end_exclusive"))
    prepared = prepare_registration(raw, settings, facility, expected_purpose=purpose, workspace=args.workspace)
    return {
        "validation": "PASS",
        "facility": site,
        "purpose": purpose,
        "source_data_class": profile["source_data_class"],
        "coverage_start": prepared["context"]["coverage_start"],
        "coverage_end_exclusive": prepared["context"]["coverage_end_exclusive"],
        "history_half_hours": len(prepared["history"]),
        "sha256": sha256(raw).hexdigest(),
    }


def cli_parser():
    parser = argparse.ArgumentParser(
        description="Prepare and verify a facility-scoped registration ZIP from already normalized booking history.",
        epilog="Keep original source artifacts and private keys outside the application and ZIP. Missing rows always fail. "
               "Use the actual operating calendar, explicit confirmed zeros and source owner approval.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sites = tuple(HISTORICAL_SITES)
    pin = sub.add_parser("pin-key", help="Pin an independently verified facility signing public key.")
    pin.add_argument("--workspace", type=Path, required=True, help="Application's workspace directory")
    pin.add_argument("--facility", choices=sites, required=True)
    pin.add_argument("--public-key", type=Path, required=True)
    pin.add_argument("--fingerprint", required=True, help="Exact PEM SHA-256 received independently")
    pin.set_defaults(action=command_pin)

    build = sub.add_parser("build", help="Validate normalized inputs and create a new version 2 ZIP.")
    build.add_argument("--profile", type=Path, required=True)
    build.add_argument("--history", type=Path, required=True, help=f"CSV with exactly {', '.join(HISTORY_FIELDS)}")
    build.add_argument("--coverage-start", required=True, help="First local history day, YYYY-MM-DD")
    build.add_argument("--origin", required=True, help="Planning Monday, also the exclusive history end, YYYY-MM-DD")
    build.add_argument("--source-export-cutoff", required=True, help="Actual source cutoff timestamp with UTC offset")
    source = build.add_mutually_exclusive_group(required=True)
    source.add_argument("--source-artifact", type=Path, help="Original source artifact to hash without packaging")
    source.add_argument("--source-artifact-sha256", help="Externally verified original artifact SHA-256")
    build.add_argument("--output", type=Path, required=True, help="New ZIP path in an existing directory")
    build.add_argument("--current", action="store_true", help="Create current shadow approval using the real clock")
    build.add_argument("--workspace", type=Path, help="Current only: workspace with preapproved historical evaluation")
    build.add_argument("--private-key", type=Path, help="Current only: external signing key PEM")
    build.add_argument("--approval-reference", help="Current only: source-owner approval reference")
    build.add_argument("--confirm-source-approval", action="store_true", help="Current only: attest completeness, source semantics and operating rules")
    build.set_defaults(action=command_build)

    certify = sub.add_parser("certify", help="Sign an actual facility review, optionally binding an exact historical ZIP.")
    certify.add_argument("--workspace", type=Path, required=True, help="Workspace with the independently pinned key")
    certify.add_argument("--profile", type=Path, required=True)
    certify.add_argument("--private-key", type=Path, required=True)
    certify.add_argument("--review-reference", required=True, help="Completed source and configuration review reference")
    certify.add_argument("--package", type=Path, help="Validated version 2 historical ZIP")
    certify.add_argument("--historical-evaluation-reference", help="Completed independent historical evaluation reference")
    certify.add_argument("--output", type=Path, required=True, help="New signed JSON path in an existing directory")
    certify.set_defaults(action=command_certify)

    install = sub.add_parser("install", help="Install a trusted, immutable facility review certificate.")
    install.add_argument("--workspace", type=Path, required=True)
    install.add_argument("--facility", choices=sites, required=True)
    install.add_argument("--certificate", type=Path, required=True)
    install.set_defaults(action=command_install)

    check = sub.add_parser("check", help="Run the application intake validator without producing a plan.")
    check.add_argument("--workspace", type=Path, required=True)
    check.add_argument("--package", type=Path, required=True)
    check.add_argument("--facility", choices=sites, help="Verify the ZIP matches an explicitly selected facility")
    check.set_defaults(action=command_check)
    return parser


def main():
    parser = cli_parser()
    args = parser.parse_args()
    try:
        result = args.action(args)
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
