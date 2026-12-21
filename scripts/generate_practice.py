"""Generate all faculty practice ZIPs from an entirely artificial booking pattern."""

from datetime import date, datetime, time, timedelta
from hashlib import sha256
from io import BytesIO, StringIO
import csv
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo
from zoneinfo import ZoneInfo

from practicum.facility_onboarding import expected_calendar, profile_id, validated_profile
from practicum.facility_testing_defaults import DAYS, EDITOR_TIMEZONES
from practicum.registration_sites import HISTORICAL_SITES

ROOT = Path(__file__).resolve().parents[1]
FIRST = date(2025, 1, 6)
PACKAGES = (
    (date(2025, 4, 7), "Initial.zip"),
    (date(2025, 4, 14), "Weekly_Update.zip"),
    (date(2025, 4, 21), "Weekly_Update_2.zip"),
)


def csv_bytes(header, rows):
    text = StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue().encode()


def profile_for(site, number):
    zone = HISTORICAL_SITES[site].timezone or EDITOR_TIMEZONES[site]
    weekly = {
        day: {"open": "13:00" if i < 5 else "10:30",
              "close": "19:30" if i < 5 else "17:00"}
        for i, day in enumerate(DAYS)
    }
    return validated_profile({
        "location_id": site, "timezone": zone, "source_system": "Faculty synthetic",
        "source_version": "faculty-synthetic-v1",
        "provider_customer_id": "synthetic-classroom",
        "provider_location_id": f"synthetic-{number}",
        "configuration_version": "faculty-practice-v1", "calendar_version": "faculty-calendar-v1",
        "source_data_class": "synthetic", "weekly_hours": weekly,
        "dated_exceptions": {"2025-02-17": {"closed": True}},
        "staffing_assumptions": {
            "capacity": 6, "min_trainers": 2, "athletes_per_trainer": 4,
            "hourly_rate": 20.0, "min_shift_hours": 2.0,
        },
    })


def bundle(profile, origin, number):
    zone = ZoneInfo(profile["timezone"])
    calendar = expected_calendar(profile, FIRST.isoformat(), origin.isoformat())
    observations = []
    for day, bounds in calendar.items():
        if day >= origin.isoformat() or bounds.get("closed"):
            continue
        service = date.fromisoformat(day)
        start = datetime.combine(service, time.fromisoformat(bounds["open"]), zone)
        end = datetime.combine(service, time.fromisoformat(bounds["close"]), zone)
        for index in range(int((end - start).total_seconds() // 1800)):
            stamp = start + timedelta(minutes=30 * index)
            workload = 4 + (service.toordinal() * (number + 2) + index * 3) % 7 + max(0, 10 - 2 * abs(index - 6))
            observations.append((profile["location_id"], stamp.isoformat(), workload))
    assert len(observations) >= 1000
    contents = {
        "registration_history.csv": csv_bytes(
            ("location_id", "block_start_dt", "core_registrations_load"), observations),
        "calendar_exceptions.csv": csv_bytes(
            ("date", "closed", "open", "close"),
            [(day, str(bounds.get("closed", False)).lower(), bounds.get("open", ""), bounds.get("close", ""))
             for day, bounds in calendar.items()]),
    }
    cutoff = datetime.combine(origin, time(0, 5), zone)
    manifest = {
        "schema_version": "workforce.registration-internal/1.0",
        "purpose": "internal_planning", "model_profile": "registration_hgb_v1",
        "target_version": "legacy_buffered_core_registrations_v1", "workload_unit": "buffered_registration_count",
        **{key: profile[key] for key in (
            "location_id", "timezone", "source_system", "source_version",
            "provider_customer_id", "provider_location_id", "calendar_version")},
        "configuration_sha256": profile_id(profile),
        "coverage_start": FIRST.isoformat(), "coverage_end_exclusive": origin.isoformat(),
        "source_export_cutoff": cutoff.isoformat(),
        "source_artifact_sha256": sha256(contents["registration_history.csv"]).hexdigest(),
        "files_sha256": {name: sha256(data).hexdigest() for name, data in contents.items()},
        "data_owner_confirmation": {
            "confirmed_by": "Synthetic classroom scenario",
            "confirmed_at": (cutoff + timedelta(minutes=1)).isoformat(),
            "reference": f"faculty-practice-{number}-{origin}",
            "authoritative_complete_grid": True, "source_semantics_confirmed": True,
            "settings_and_commitment_policy_confirmed": True,
        },
    }
    contents["registration_manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        for name, data in sorted(contents.items()):
            entry = ZipInfo(name, (2025, 4, 1, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            archive.writestr(entry, data)
    return out.getvalue()


def main():
    for number, site in enumerate(HISTORICAL_SITES, 1):
        profile = profile_for(site, number)
        folder = ROOT / "examples" / site
        folder.mkdir(exist_ok=True)
        configuration = {"profile": profile, "configuration_sha256": profile_id(profile)}
        (folder / "Facility.json").write_text(json.dumps(configuration, indent=2) + "\n")
        for origin, name in PACKAGES:
            (folder / name).write_bytes(bundle(profile, origin, number))


if __name__ == "__main__":
    main()
