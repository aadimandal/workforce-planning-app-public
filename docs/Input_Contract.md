# Prepare an internal planning ZIP

This guide describes the bundled practice workflow. The [generator](../scripts/generate_practice.py) is the complete reference for producing its CSV and JSON files. Practice workload comes from a deterministic date-and-slot formula. The examples contain no underlying registration records or client documents.

## Prepare the operating history

1. Identify one facility, its local IANA time zone and the operating calendar. Use the profile under `examples/<facility>/Facility.json` for the exercise. Review effective hours and exceptions along with the staffing floor, capacity, workload ratio, hourly wage and minimum shift length.
2. Set the intended Monday. Keep history from the original coverage start through the last complete operating half-hour before that Monday. An update retains that exact history prefix and appends one fully observed week. The shipped series uses January 6, 2025 as the start and one synthetic all-day closure.
3. At the source, establish the eligible session and registration definitions, join registrations to the correct facility and session without multiplying rows, and resolve duplicate and cancellation states under the approved definition. Produce the same pooled buffered count for every supported half-hour. Exclude noneligible bookings. Record real zero counts only where the source supports them. Unknown intervals require correction before import. Practice inputs generate the already aggregated target directly. Preparation from real source exports requires a separately agreed source mapping and operating approval.
4. Confirm at least 1,000 complete open half-hours and correct local UTC offsets, including daylight saving. One missing, duplicated or ambiguous local half-hour can invalidate the grid. Keep closed times out of the history. Include the history and the entire four-week planning horizon in the calendar supplied with the examples.

## Files and field checks

| Root member | Contract |
| --- | --- |
| `registration_history.csv` | Columns `location_id,block_start_dt,core_registrations_load`. Exact facility key. Offset-bearing local ISO timestamp at :00 or :30 with the applicable time zone offset. Nonnegative whole workload. Exactly one row per completed open half-hour. |
| `calendar_exceptions.csv` | Columns `date,closed,open,close`. Local ISO date `YYYY-MM-DD`. At most one rule per date. A closure uses `true` and two empty bounds. Open dates use `false` and valid local half-hour bounds. Practice ZIPs enumerate every date. |
| `registration_manifest.json` | Start from the matching example with its exact keys. `schema_version` is `workforce.registration-internal/1.0` and `purpose` is `internal_planning`. Match the profile's location, time zone, provider/source versions and configuration hash. Use the model and workload keys from the example. |

The manifest's `coverage_start` is inclusive and `coverage_end_exclusive` is the first planning Monday. The offset-bearing source export cutoff follows completed coverage. The data-owner confirmation records who confirmed completeness, workload semantics, settings and commitment policy, and when. Keep dates and offsets consistent. The manager confirmation is collected by the app and binds the reviewed settings to the exact ZIP.

Compute SHA-256 on the final CSV bytes without reopening them in a spreadsheet. Record each digest in `files_sha256`. The configuration digest comes from the canonical profile serialization in [facility_onboarding.py](../src/practicum/facility_onboarding.py), rather than the bytes of the formatted `Facility.json` wrapper. The examples use the generated history CSV as their source artifact, so its SHA-256 is also the source artifact fingerprint. For an authorized real export, fingerprint the actual source artifact used. Put the three files at the ZIP root with no outer directory or extra members.

## Reproduce the examples

From the activated environment in the project root, run:

```sh
PYTHONPATH=src python scripts/generate_practice.py
git diff --exit-code -- examples/
```

This regenerates the profile and all three ZIPs for each facility. The project supplies the generated copies. For the planned test environment the command leaves those tracked bytes identical. Use the filename and the manifest planning start to identify each update. File validation and local manager confirmation do not establish operating approval.
