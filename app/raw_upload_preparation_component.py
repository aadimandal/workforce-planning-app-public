
"""Prepare uploaded booking exports without changing model inputs."""
# WP_V7_UPLOAD_PREPARATION
from datetime import date, timedelta, datetime, timezone
from pathlib import Path
from io import BytesIO, TextIOWrapper
import csv
import hashlib
import json
import re
import shutil
import tempfile
import uuid

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]

ROLES = {
    "session_dim": (
        "bookings",
        ("Session ID", "Session Date ID",
         "Session Start Time ID", "Session End Time ID",
         "Session Status", "Athlete Count")
    ),
    "registration_fact": (
        "bookings",
        ("Registration ID", "Session ID",
         "Customer ID", "Attendance ID")
    ),
    "attendance_dim": (
        "bookings",
        ("Attendance ID", "Attendance Status")
    ),
    "date_dim": (
        "lookups",
        ("Date ID", "Full Date")
    ),
    "time_dim": (
        "lookups",
        ("Time ID", "Hour", "Minute", "Second")
    ),
}

PATTERN = re.compile(
    r"^(session_dim|registration_fact|attendance_dim|"
    r"date_dim|time_dim)__(\d{4}-\d{2}-\d{2})\.csv$"
)


def validate_five_exports(uploaded):
    if len(uploaded) != 5:
        raise ValueError(
            "Select exactly five CSVs: sessions, "
            "registrations, attendance, dates, times."
        )

    found = {}
    snapshots = set()
    cumulative_size = 0

    for item in uploaded:
        name = item.name

        if (
            not isinstance(name, str)
            or "/" in name or "\\" in name
        ):
            raise ValueError(
                "Invalid filename. Use original export names."
            )

        match = PATTERN.fullmatch(name)
        if match is None:
            raise ValueError(
                "Unexpected filename. Expected files named "
                "session_dim__YYYY-MM-DD.csv, etc."
            )

        role, stamp = match.groups()

        if role in found:
            raise ValueError(
                f"Duplicate export role: {role}"
            )

        try:
            snapshot = date.fromisoformat(stamp)
        except ValueError:
            raise ValueError(
                "Invalid snapshot date."
            ) from None

        if snapshot > date.today():
            raise ValueError(
                "An export has a future snapshot date."
            )

        raw = item.getvalue()
        cumulative_size += len(raw)

        if (
            not raw
            or len(raw) > 60_000_000
            or cumulative_size > 150_000_000
        ):
            raise ValueError(
                "An export is empty or exceeds the "
                "supported upload size."
            )

        try:
            reader = csv.reader(
                TextIOWrapper(
                    BytesIO(raw),
                    encoding="utf-8-sig",
                    newline=""
                )
            )
            columns = next(reader)
        except (
            UnicodeError, csv.Error, StopIteration
        ) as exc:
            raise ValueError(
                f"Cannot read CSV header for {role}."
            ) from exc

        missing = [
            col for col in ROLES[role][1]
            if col not in columns
        ]

        if missing:
            raise ValueError(
                f"{role} missing: {', '.join(missing)}"
            )

        snapshots.add(stamp)
        found[role] = {
            "name": name,
            "data": raw,
            "sha256": hashlib.sha256(raw).hexdigest()
        }

    if len(snapshots) != 1 or len(found) != 5:
        raise ValueError(
            "All five exports must have the same "
            "snapshot date."
        )

    return next(iter(snapshots)), found


def prepare_uploaded_exports(
    snapshot, files, root=ROOT
):
    from practicum.refresh_booking_history import refresh
    import pandas as pd

    mapping = (
        root / "data/interim/facility_1"
        / "monthly_active_members.csv"
    )

    if not mapping.is_file():
        raise ValueError(
            "Local membership mapping is missing."
        )

    cutoff = (
        date.fromisoformat(snapshot)
        - timedelta(days=1)
    )

    with tempfile.TemporaryDirectory(
        prefix="workforce_booking_upload_"
    ) as tempdir:

        staged = Path(tempdir)

        for role, record in files.items():
            folder = (
                staged / "data/raw"
                / ROLES[role][0]
            )
            folder.mkdir(
                parents=True, exist_ok=True
            )
            (folder / record["name"]).write_bytes(
                record["data"]
            )

        mapping_dst = (
            staged / "data/interim/facility_1"
            / "monthly_active_members.csv"
        )
        mapping_dst.parent.mkdir(
            parents=True, exist_ok=True
        )

        pd.read_csv(
            mapping,
            dtype=str,
            usecols=["customer_id"]
        ).to_csv(mapping_dst, index=False)

        output, report = refresh(
            root=staged,
            snapshot=snapshot,
            through=str(cutoff)
        )

        if (
            report.get("status")
            != "SESSION_LOAD_ONLY_NOT_MODEL_READY"
        ):
            raise ValueError(
                "Unexpected processing status."
            )

        if report.get(
            "thirty_minute_load_rows", 0
        ) <= 0:
            raise ValueError(
                "No historical booking load generated."
            )

        destination_root = (
            root / "outputs/pipeline_refresh"
        )
        destination_root.mkdir(
            parents=True, exist_ok=True
        )

        tag = datetime.now(
            timezone.utc
        ).strftime("%Y%m%dT%H%M%S%fZ")

        name = (
            f"upload_{snapshot}_through_{cutoff}_"
            f"{tag}_{uuid.uuid4().hex[:8]}"
        )

        final = destination_root / name
        pending = destination_root / (
            "." + name + ".pending"
        )

        try:
            shutil.copytree(output, pending)

            manifest = pending / "manifest.json"
            info = json.loads(
                manifest.read_text()
            )

            info["preparation_source"] = (
                "five_uploaded_csvs_staged_temporarily"
            )
            info["raw_files_retained"] = False
            info["upload_sha256"] = {
                role: record["sha256"]
                for role, record in files.items()
            }

            manifest.write_text(
                json.dumps(info, indent=2) + "\n"
            )

            pending.rename(final)
        finally:
            if pending.exists():
                shutil.rmtree(pending)

    return final, report


# WP_V9_OPTIONAL_FINANCIAL_UPLOAD

def render_uploaded_booking_preparation():
    from financial_context_v9 import (
        validate_financial_uploads,
        summarize_financial,
        save_summary
    )

    with st.expander(
        "Update booking data (financial context optional)",
        expanded=False
    ):
        st.caption("Upload five matching booking CSVs. Financial files are optional; validation does not update the forecast.")

        uploaded = st.file_uploader(
            "Five booking exports (CSV .csv required)",
            type=["csv"],
            accept_multiple_files=True,
            key="wp_v7_raw_export_uploads"
        )

        finance_uploads = st.file_uploader(
            "Three financial exports (CSV .csv optional)",
            type=["csv"],
            accept_multiple_files=True,
            key="wp_v9_financial_uploads",
            help=(
                "revenue_fact.csv, "
                "hourly_pay_details.csv, "
                "membership_revenue.csv"
            )
        )

        if not uploaded:
            st.info(
                "Select sessions, registrations, attendance, dates and times from the same export date."
            )
            return

        try:
            snapshot, files = (
                validate_five_exports(uploaded)
            )

            finance = validate_financial_uploads(
                finance_uploads
            )
        except ValueError as exc:
            st.warning(str(exc))
            return

        cutoff = (
            date.fromisoformat(snapshot)
            - timedelta(days=1)
        )

        st.success(
            f"Booking snapshot {snapshot} validated. "
            f"Historical cutoff: {cutoff}."
        )

        if finance is None:
            st.caption(
                "No financial refresh supplied."
            )
        else:
            st.info(
                "Three financial files validated. "
                "Location and accounting checks "
                "will run on Clean & Validate."
            )

        if st.button(
            "Clean & Validate uploaded exports",
            key="wp_v7_prepare_uploaded"
        ):
            try:
                with st.spinner(
                    "Preparing historical data..."
                ):
                    financial_report = (
                        summarize_financial(
                            finance,
                            files["date_dim"]["data"],
                            str(cutoff)
                        )
                        if finance is not None
                        else None
                    )

                    folder, report = (
                        prepare_uploaded_exports(
                            snapshot, files
                        )
                    )

                    if financial_report is not None:
                        save_summary(
                            folder, financial_report
                        )

                st.success(
                    f"{report['unique_sessions']:,} "
                    "sessions and "
                    f"{report['thirty_minute_load_rows']:,} "
                    "half-hour booking rows prepared."
                )

                st.caption(
                    f"Versioned output: {folder}"
                )

                import hashlib as _hashlib_v97
                import json as _json_v97
                _tags_v97 = sorted((role, record['sha256']) for role, record in files.items())
                _stamp_v97 = _hashlib_v97.sha256(_json_v97.dumps([snapshot, _tags_v97]).encode()).hexdigest()
                st.session_state['wp_v97_prepared_upload'] = {
                    'folder':str(folder), 'fingerprint':_stamp_v97
                }
                st.session_state.pop('wp_v97_latest_candidate', None)
                st.session_state.pop('v97_business_approval', None)

                if financial_report is not None:
                    st.info(
                        "Financial context: "
                        f"{financial_report['transaction_rows']:,} "
                        "location transactions and "
                        f"{financial_report['payroll_rows']:,} "
                        "payroll records. "
                        "Raw financial files not retained."
                    )

                    if financial_report[
                        "transaction_rows_after_booking_cutoff"
                    ]:
                        st.warning(
                            "Some financial transactions are newer "
                            "than the booking snapshot. "
                            "These are not used in forecasting."
                        )

                st.warning(
                    "PRELIMINARY DATA ONLY — NOT MODEL READY. "
                    "Membership, staffing and accounting "
                    "reconciliation remain necessary."
                )

            except Exception as exc:
                st.error(
                    "Update failed. Existing forecasts "
                    "and saved staffing plans were not "
                    "changed. " + str(exc)
                )

        from booking_bridge_ui_v97 import render_bridge as _render_bridge_v97
        _render_bridge_v97(ROOT, snapshot, files)
