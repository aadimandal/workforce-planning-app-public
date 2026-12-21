"""Readiness and decision evidence for the staged registration-only profile."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st


PROFILE = "registration_hgb_v1"
LABEL = "Registration-only evaluation"
LEGACY_LABEL = "Standard V25"
SHADOW_LABEL = "Current registration shadow"


def registration_plan(run):
    return (run.get("location_context") or {}).get("model_profile") == PROFILE


def historical_reference_context(context):
    """A facility selection, a synthetic replay and a live issue are not research authority."""
    return (context.get('location_id') == 'facility_1'
            and context.get('dataset_kind') == 'historical_actual'
            and context.get('source_data_class') in (None, 'genuine')
            and context.get('purpose') in (None, 'historical_replay'))


def historical_evidence():
    with st.expander("Historical evaluation results"):
        st.info("This faculty edition contains synthetic examples. Client results are held separately.")


def render_input_evidence(settings, facility, prepared, error=None, *, shadow=False, compact=False):
    """Present verified source coverage and keep the existing issuance checks."""
    if prepared is not None and not error:
        context = prepared["context"]
        status = "Current source approval verified" if shadow else "Registration history and calendar checks passed"
        if context.get("source_data_class") == "synthetic":
            st.warning("Synthetic QA data · For software testing only")
        from product_design_v201 import date_span
        first, last = context["coverage_start"], prepared["history"]["block_start_dt"].iloc[-1]
        st.success(f"{status} · {date_span(first,last)}")
        verification = []
        if not shadow:
            settings_version = context.get('configuration_version') or 'Facility 1 reference'
            verification = [
                f"{context.get('facility_display_name', facility.location_id)} · Provider mapping verified · {context['source_system']}",
                f"{len(prepared['history']):,} accepted operating half-hours · 0 missing intervals · Calendar and ZIP checksums verified",
                f"Historical approval verified · Operating settings {settings_version} · {facility.timezone}",
            ]
        if not compact:
            for item in verification:
                st.caption(item)
        with st.expander("View data details" if compact else "Input details"):
            if compact:
                for item in verification:
                    st.caption(item)
            local = "Facility 1 local time" if facility.location_id == "facility_1" else f"Local time · {facility.timezone}"
            st.write(f"{prepared['summary'][1]} · {local}")
            st.write(f"Coverage starts {context['coverage_start']}")
            st.write(f"Source export cutoff {context['export_cutoff']}")
            st.write("Workload counts overlapping registrations for eligible training sessions, "
                     "including 15 minutes before and after each session.")
    if shadow:
        return error or ("Current source blocked. Upload the facility's signed ZIP approved through the last elapsed operating day."
                         if prepared is None else None)
    if settings is None or facility is None:
        return None
    today = datetime.now(ZoneInfo(facility.timezone)).date()
    if pd.Timestamp(settings.start).date() >= today:
        return "Historical evaluation requires a completed planning horizon. Choose the Monday in the historical ZIP."
    return None
