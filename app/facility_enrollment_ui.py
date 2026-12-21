"""Use independently signed enrollment in the manager's local workspace."""

from datetime import date
import json
from pathlib import Path

import pandas as pd
import streamlit as st

from practicum.facility_onboarding import (
    LIMIT, approved_profile, install_certificate, profile_choices, settings_for,
)
from practicum.provider_contract import Facility
from practicum.registration_profile import CALENDAR_FIELDS, HISTORY_FIELDS, PORTABLE_CONTRACT, PORTABLE_SHADOW, manifest_preview


def approved_configurations(workspace, facility_id, *, current=False):
    found = {}
    for ident, profile in profile_choices(workspace, facility_id):
        if current:
            try:
                approved_profile(workspace, facility_id, ident, current=True)
            except ValueError:
                continue
        found[ident] = profile
    return found


def render_data_request(facility_id, prefix, setup):
    st.subheader("3. Request your data")
    st.write("Send the guide and your facility configuration to your data team. They’ll prepare the signed approval and booking-data ZIP for this facility.")
    guide = Path(__file__).with_name("assets") / "Workforce_Universal_Facility_Data_Requirements_and_Onboarding_Guide.docx"
    st.download_button("Universal data requirements guide (Word .docx)", guide.read_bytes(), file_name=guide.name,
                       mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                       on_click="ignore", key=prefix + "_guide")
    st.download_button("Download facility configuration (JSON .json)",
                       (json.dumps(setup, indent=2) + "\n").encode() if setup else b"",
                       file_name=f"Workforce_{facility_id}_provisional_facility_configuration.json",
                       mime="application/json", on_click="ignore", key=prefix + "_testing_download",
                       disabled=setup is None)
    if setup is None:
        st.caption("Complete the operating hours and staffing settings in step 2 to download your configuration.")
    with st.expander("Data-team preparation templates"):
        st.download_button("Calendar exceptions template (CSV .csv)", (",".join(CALENDAR_FIELDS) + "\n").encode(),
                           file_name=f"Workforce_{facility_id}_calendar_exceptions_template.csv",
                           mime="text/csv", on_click="ignore", key=prefix + "_calendar_template")
        st.download_button("Booking history template (CSV .csv)", (",".join(HISTORY_FIELDS) + "\n").encode(),
                           file_name=f"Workforce_{facility_id}_booking_history_template.csv",
                           mime="text/csv", on_click="ignore", key=prefix + "_history_template")
        st.caption("The data team uses these CSV templates to prepare the ZIP in step 5.")


def import_approval(workspace, facility_id, key, *, weekly=False):
    if weekly:
        st.caption("Verify the signed approval for this cumulative ZIP before uploading it if the approval has not already been imported.")
    label = "Historical update approval (JSON .json)" if weekly else "Facility approval (JSON .json)"
    upload = st.file_uploader(label, type=["json"], max_upload_size=1, key=key + "_approval_file")
    st.caption(f"Signed JSON envelope limit {LIMIT:,} bytes. The authorized data team installs the trusted public key (PEM .pem) separately.")
    if upload is not None and st.button("Verify and keep this approval", key=key + "_accept_approval"):
        if upload.size > LIMIT:
            st.error("The approval file exceeds the allowed size. Ask your data team for the signed JSON.")
            return
        try:
            install_certificate(workspace, facility_id, upload.getvalue())
        except (ValueError, OSError) as err:
            st.error(str(err) if isinstance(err, ValueError) else "Approval could not be saved. Check this profile's storage.")
            return
        st.session_state[key + "_approval_notice"] = True
        st.rerun()


def use_configuration(config, prefix, choices, *, allow_reference):
    names = [None] + list(choices) if allow_reference else list(choices)
    if not choices:
        return config
    ident = st.selectbox(
        "Approved operating configuration", names, key=prefix + "_profile_configuration",
        format_func=lambda item: "Facility 1 reference" if item is None else
        f"{choices[item]['configuration_version']} · {choices[item]['source_system']} "
        f"· {choices[item]['calendar_version']} · {item[:8]}",
    )
    if ident is None:
        return config
    profile = choices[ident]
    return {**config, "approved_profile": profile, "profile_config_sha256": ident, "timezone": profile["timezone"]}


def approved_planning_settings(config, prefix, raw):
    from gm_guidance_v18 import manager_strategy_label
    from product_design_v201 import date_span

    profile = config["approved_profile"]
    context = f"{profile['source_system']} · {profile['timezone']} · {profile['configuration_version']}"
    st.caption(context)
    if profile["source_data_class"] == "synthetic":
        st.warning("Synthetic QA data · For software testing only")
    st.subheader("Planning dates and options")
    proposed = None
    if raw:
        draft = manifest_preview(raw)
        if draft.get("location_id") and draft["location_id"] != config["id"]:
            return None, None, "This ZIP is for a different facility. Choose the facility named in the file."
        if draft.get("schema_version") not in (PORTABLE_CONTRACT, PORTABLE_SHADOW):
            return None, None, "Ask your data team for the facility's current-format registration ZIP."
        if draft.get("configuration_sha256") != config["profile_config_sha256"]:
            return None, None, "Select the approved configuration for this ZIP."
        try:
            proposed = date.fromisoformat(draft["coverage_end_exclusive"])
        except (KeyError, ValueError, TypeError):
            return None, None, "Ask your data team to correct the planning date in the ZIP."
    start = st.date_input("Planning start (Monday)", value=proposed,
                          key=prefix + "_approved_start_" + str(proposed))
    strategy_key = prefix + "_approved_q"
    st.session_state.setdefault(strategy_key, "q90")
    q = st.radio("Staffing strategy", ["q80", "q90", "q95"],
                 format_func=manager_strategy_label, key=strategy_key)
    policy = st.selectbox("Scheduling approach", ["Cost-efficient", "Peak-ready"] if config["id"] == "facility_1"
                          else ["Cost-efficient"], key=prefix + "_approved_policy")
    if start is None:
        return None, None, "Upload the data ZIP or choose its Monday planning date."
    st.caption(date_span(start, pd.Timestamp(start) + pd.Timedelta(days=27)))
    settings = settings_for(profile, start.isoformat(), q, policy)
    try:
        settings.check()
    except ValueError as err:
        return None, None, str(err)
    return settings, Facility(config["id"], config["timezone"], "historical_reference"), None
