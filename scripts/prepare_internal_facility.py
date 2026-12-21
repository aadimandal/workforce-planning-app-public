#!/usr/bin/env python3
"""Build or check the portable ZIP for the business's human-confirmed internal planning mode."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from prepare_facility import approved_settings, build_zip, calendar_csv, read_bytes, source_digest, write_new
from practicum.facility_onboarding import LIMIT, decode, profile_id, validated_profile
from practicum.provider_contract import LOAD_DEFINITION
from practicum.registration_internal import INTERNAL_CONTRACT, INTERNAL_PLANNING, OWNER_CHECKS, OWNER_FIELD
from practicum.registration_profile import (
    CALENDAR, HISTORY, HISTORY_FIELDS, MANIFEST, MAX_ZIP_BYTES, MEMBER_LIMITS, REGISTRATION_PROFILE,
    WORKLOAD_UNIT, manifest_preview, preview_internal_registration,
)
from practicum.registration_shadow_source import clock_now, json_bytes


def _profile(path):
    supplied = decode(read_bytes(path, LIMIT))
    return validated_profile(supplied.get("profile", supplied))


def _report(raw, prepared):
    context = prepared["context"]
    return {
        "validation": "PASS",
        "status": "validated_internal_zip_awaiting_manager_confirmation",
        "facility": context["location_id"],
        "purpose": context["purpose"],
        "coverage_start": context["coverage_start"],
        "coverage_end_exclusive": context["coverage_end_exclusive"],
        "history_half_hours": len(prepared["history"]),
        "sha256": sha256(raw).hexdigest(),
    }


def command_build(args):
    profile = _profile(args.profile)
    settings, facility = approved_settings(profile, args.origin)
    if not (args.confirm_complete and args.confirm_workload and args.confirm_assumptions):
        raise ValueError("Supply all three data-owner confirmations after verifying the source and operating rules.")
    history = read_bytes(args.history, MEMBER_LIMITS[HISTORY])
    calendar = calendar_csv(profile, args.coverage_start, args.origin)
    now = clock_now()
    manifest = {
        "schema_version": INTERNAL_CONTRACT,
        "purpose": INTERNAL_PLANNING,
        "model_profile": REGISTRATION_PROFILE,
        "target_version": LOAD_DEFINITION,
        "workload_unit": WORKLOAD_UNIT,
        **{key: profile[key] for key in ("location_id", "timezone", "source_system", "source_version",
                                        "provider_customer_id", "provider_location_id", "calendar_version")},
        "configuration_sha256": profile_id(profile),
        "source_artifact_sha256": source_digest(args),
        "source_export_cutoff": args.source_export_cutoff,
        "coverage_start": args.coverage_start,
        "coverage_end_exclusive": args.origin,
        "files_sha256": {HISTORY: sha256(history).hexdigest(), CALENDAR: sha256(calendar).hexdigest()},
        OWNER_FIELD: {
            "confirmed_by": args.confirmed_by,
            "confirmed_at": now.isoformat(),
            "reference": args.confirmation_reference,
            **dict.fromkeys(OWNER_CHECKS, True),
        },
    }
    raw = build_zip({MANIFEST: json_bytes(manifest), HISTORY: history, CALENDAR: calendar})
    prepared = preview_internal_registration(raw, settings, facility, profile)
    return {**_report(raw, prepared), "output": write_new(args.output, raw, ".zip")}


def command_check(args):
    profile = _profile(args.profile)
    raw = read_bytes(args.package, MAX_ZIP_BYTES)
    meta = manifest_preview(raw)
    if (meta.get("schema_version"), meta.get("purpose")) != (INTERNAL_CONTRACT, INTERNAL_PLANNING):
        raise ValueError("Select a ZIP using the explicit internal planning contract.")
    settings, facility = approved_settings(profile, meta.get("coverage_end_exclusive"))
    return _report(raw, preview_internal_registration(raw, settings, facility, profile))


def cli_parser():
    parser = argparse.ArgumentParser(
        description="Optional preparation tool for the three-file internal planning ZIP.",
        epilog="Use authorized source data and explicit confirmed zeros. The app records manager confirmation at intake.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Validate normalized history and build a new internal ZIP.")
    build.add_argument("--profile", type=Path, required=True, help="Confirmed facility configuration JSON")
    build.add_argument("--history", type=Path, required=True, help=f"CSV with exactly {', '.join(HISTORY_FIELDS)}")
    build.add_argument("--coverage-start", required=True, help="First local history date, YYYY-MM-DD")
    build.add_argument("--origin", required=True, help="Planning Monday and exclusive coverage end, YYYY-MM-DD")
    build.add_argument("--source-export-cutoff", required=True, help="Actual source extract timestamp with UTC offset")
    original = build.add_mutually_exclusive_group(required=True)
    original.add_argument("--source-artifact", type=Path, help="Original upstream artifact to hash without packaging")
    original.add_argument("--source-artifact-sha256", help="Verified SHA-256 of the original upstream artifact")
    build.add_argument("--confirmed-by", required=True, help="Data owner's name or staff identifier")
    build.add_argument("--confirmation-reference", required=True, help="Stable reference to the source review")
    build.add_argument("--confirm-complete", action="store_true", help="Affirm completeness of the approved operating grid")
    build.add_argument("--confirm-workload", action="store_true", help="Affirm the registration workload and zero rules")
    build.add_argument("--confirm-assumptions", action="store_true", help="Affirm the configuration and commitments")
    build.add_argument("--output", type=Path, required=True, help="New ZIP path in an existing directory")
    build.set_defaults(action=command_build)
    check = commands.add_parser("check", help="Check a directly prepared or tool-built internal ZIP.")
    check.add_argument("--profile", type=Path, required=True)
    check.add_argument("--package", type=Path, required=True)
    check.set_defaults(action=command_check)
    return parser


def main():
    parser = cli_parser()
    args = parser.parse_args()
    try:
        result = args.action(args)
    except (ValueError, OSError) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
