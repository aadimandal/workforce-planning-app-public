"""Record attributable human confirmations for the internal planning workflow."""

import re

import pandas as pd

INTERNAL_PLANNING = "internal_planning"
INTERNAL_CONTRACT = "workforce.registration-internal/1.0"
TRUST_MODE = "manager_confirmed_internal"
INTERNAL_NOTICE = "Internal planning recommendation · Human confirmations · Operational approval pending"
OWNER_FIELD = "data_owner_confirmation"
OWNER_CHECKS = (
    "authoritative_complete_grid",
    "source_semantics_confirmed",
    "settings_and_commitment_policy_confirmed",
)
OWNER_FIELDS = {"confirmed_by", "confirmed_at", "reference", *OWNER_CHECKS}
MANAGER_FIELDS = {
    "confirmed_by", "settings_confirmed_at", "confirmed_at", "configuration_sha256", "package_sha256",
}


def _confirmed_by(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 128 or value != value.strip() or not value.isprintable():
        raise ValueError("Enter the confirmer's name or staff identifier (1–128 printable characters).")
    return value


def _instant(value):
    from practicum.registration_profile import INSTANT

    if not isinstance(value, str) or not re.fullmatch(INSTANT, value):
        raise ValueError("Confirmation timestamps must use actual ISO 8601 date and time with a UTC offset.")
    return pd.Timestamp(value)


def validate_owner_confirmation(record, cutoff, now):
    from practicum.facility_onboarding import TOKEN

    if not isinstance(record, dict) or set(record) != OWNER_FIELDS:
        raise ValueError("This internal package requires a complete data-owner confirmation.")
    _confirmed_by(record["confirmed_by"])
    if not isinstance(record["reference"], str) or not re.fullmatch(TOKEN, record["reference"]):
        raise ValueError("Provide a stable data-owner confirmation reference.")
    if not all(record[field] is True for field in OWNER_CHECKS):
        raise ValueError("The data owner must confirm completeness, workload semantics and operating assumptions.")
    if not cutoff <= _instant(record["confirmed_at"]) <= now:
        raise ValueError("Data-owner confirmation must follow the source cutoff and cannot be in the future.")
    return dict(record)


def validate_manager_confirmation(record, owner, configuration_sha, package_sha, now):
    if not isinstance(record, dict) or set(record) != MANAGER_FIELDS:
        raise ValueError("The manager must confirm the exact facility settings and validated internal ZIP.")
    _confirmed_by(record["confirmed_by"])
    if record["configuration_sha256"] != configuration_sha or record["package_sha256"] != package_sha:
        raise ValueError("Repeat manager confirmation for the exact facility settings and this ZIP.")
    confirmed = _instant(record["confirmed_at"])
    if not max(_instant(record["settings_confirmed_at"]), _instant(owner["confirmed_at"])) <= confirmed <= now:
        raise ValueError("Manager acceptance must follow settings and data-owner confirmation and cannot be in the future.")
    return dict(record)
