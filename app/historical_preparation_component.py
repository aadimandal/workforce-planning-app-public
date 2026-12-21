
"""Safe local booking preparation; never promotes data into a model."""
# WP_V6_BOOKING_PREPARATION
from pathlib import Path
import json

import pandas as pd
import streamlit as st

from practicum.refresh_booking_history import (
    locate_sources, refresh
)

ROOT = Path(__file__).resolve().parents[1]


def latest_report(directory, required_status):
    paths = sorted(
        directory.glob("*/manifest.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True
    )

    for path in paths:
        try:
            report = json.loads(path.read_text())
            if report.get("status") == required_status:
                return report
        except (ValueError, OSError):
            continue

    return None


def readiness(root=ROOT):
    result = {
        "snapshot": None,
        "through": None,
        "source_error": None,
        "membership_month": None,
        "booking_report": None,
        "staffing_report": None,
    }

    try:
        snapshot, _ = locate_sources(
            root / "data/raw", None
        )
        result["snapshot"] = snapshot
        result["through"] = str(
            (
                pd.Timestamp(snapshot)
                - pd.Timedelta(days=1)
            ).date()
        )
    except (ValueError, OSError) as exc:
        result["source_error"] = str(exc)

    panel = (
        root / "data/interim/integration"
        / "monthly_membership_demand_panel.csv"
    )

    if panel.is_file():
        try:
            frame = pd.read_csv(
                panel, usecols=["location", "month"]
            )

            months = pd.to_datetime(
                frame.loc[
                    frame["location"].astype(str)
                    .str.casefold().eq("facility_1"),
                    "month"
                ],
                errors="coerce"
            )

            latest = months.max()
            if pd.notna(latest):
                result["membership_month"] = (
                    latest.strftime("%Y-%m")
                )
        except (ValueError, KeyError, OSError):
            pass

    base = root / "outputs/pipeline_refresh"

    result["booking_report"] = latest_report(
        base,
        "SESSION_LOAD_ONLY_NOT_MODEL_READY"
    )

    result["staffing_report"] = latest_report(
        base / "staffing_updates",
        "PROVISIONAL_NOT_MODEL_READY"
    )

    return result


def render_historical_preparation():
    from raw_upload_preparation_component import render_uploaded_booking_preparation
    render_uploaded_booking_preparation()
    with st.expander(
        "Clean & Validate local booking exports",
        expanded=False
    ):
        st.caption("Checks saved booking exports; does not update the forecasting dataset.")

        info = readiness()

        if info["source_error"]:
            if not (ROOT / "data/raw").exists():
                st.info("Local legacy booking exports are not installed. Use the provider CSV/ZIP upload above, or supply the five booking exports in the optional preparation section.")
                return
            st.error(
                "Booking exports are incomplete: "
                + info["source_error"]
            )
            return

        st.success(
            "Five matching booking exports found. "
            f"Snapshot: {info['snapshot']}"
        )

        st.caption(
            "Historical processing ends "
            f"{info['through']}, excluding the "
            "potentially incomplete snapshot date."
        )

        latest_month = info["membership_month"]
        required_month = info["through"][:7]

        if latest_month is None:
            st.warning(
                "Monthly membership information "
                "cannot be verified."
            )
        elif latest_month < required_month:
            st.warning(
                f"Membership ends {latest_month}, but "
                f"booking history reaches {required_month}. "
                "September is NOT model-ready."
            )
        else:
            st.info(
                "Membership dates cover this history. "
                "Staffing evidence still requires review."
            )

        previous = info["booking_report"]

        if previous:
            st.caption(
                "Last prepared booking load: "
                f"{previous.get('unique_sessions', 0):,} "
                "sessions; "
                f"{previous.get('thirty_minute_load_rows', 0):,} "
                "half-hour rows."
            )

        staffing = info["staffing_report"]

        if staffing:
            differences = staffing.get(
                "historical_raw_parity_discrepancies", 0
            )

            st.warning(
                "Staffing remains provisional. "
                f"Historical parity discrepancies: "
                f"{differences}."
            )
        else:
            st.warning(
                "No validated updated staffing "
                "refresh report was found."
            )

        if st.button(
            "Clean & validate historical bookings",
            key="wp_v6_prepare"
        ):
            try:
                with st.spinner(
                    "Preparing historical booking load..."
                ):
                    folder, report = refresh(
                        root=ROOT,
                        snapshot=info["snapshot"],
                        through=info["through"]
                    )

                st.success(
                    "Booking preparation completed: "
                    f"{report['unique_sessions']:,} sessions, "
                    f"{report['thirty_minute_load_rows']:,} "
                    "half-hour rows."
                )

                st.caption(
                    "Isolated output saved in: "
                    + str(folder)
                )

                st.warning(
                    "SESSION LOAD ONLY — NOT MODEL READY. "
                    "Resolve membership and staffing "
                    "limitations before rebuilding forecasts."
                )

            except Exception as exc:
                st.error(
                    "Booking preparation failed. "
                    "Existing plans were not changed. "
                    + str(exc)
                )
