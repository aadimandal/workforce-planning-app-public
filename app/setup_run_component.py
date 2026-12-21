"""Client-focused Setup & Run screen for the local Streamlit application.

Only supported, standardized operating frames are accepted for modeling.
A completed run is a *planning draft*, never a verified employee roster.
"""
from __future__ import annotations

from dataclasses import asdict
import datetime as dt
import hashlib
import json

import pandas as pd
import streamlit as st

from gm_guidance_v18 import welcome, settings_summary, manager_strategy_label, recovery_message

from manager_plan_export import manager_excel_bytes, available_choices  # WP_V95_MANAGER_FINISH
from manager_download_preview import render_selected_download  # STAFFING_PLANNER_V96_MINIMAL

from planning_ui_state import (
    restore_form, remember_form,
    on_upload_change, effective_upload_bytes,
    retained_upload_name,
)

from practicum.stage2_engine import (
    Settings, QCOLS, MEM_COLS,
    read_and_validate_panel, read_membership_updates, read_availability,
    run_pipeline, save_run, excel_bytes,
)


def input_fingerprint(settings: Settings, frame_bytes, membership_bytes, availability_bytes, context=None) -> str:
    """A visible form edit must not silently relabel the previous run as current."""
    inputs = {
        "settings": asdict(settings),
        "files": [hashlib.sha256(value).hexdigest() if value is not None else None
                  for value in (frame_bytes, membership_bytes, availability_bytes)],
        "location_and_scenario":context,
    }
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()


def assess_inputs(frame_bytes, membership_bytes, availability_bytes, planning_start):
    """Read-only preflight. No forecasts, models, or source files are changed."""
    history, quality = read_and_validate_panel(frame_bytes)
    updates = read_membership_updates(membership_bytes)
    availability = read_availability(availability_bytes)
    origin = pd.Timestamp(planning_start).normalize()
    origin_month = origin.to_period("M").to_timestamp()
    previous_month = origin_month - pd.DateOffset(months=1)
    newest_history = pd.Timestamp(history["block_start_dt"].max())
    age = int((origin - newest_history.normalize()).days)

    months = history[["month", "active_members"]].drop_duplicates("month", keep="last")
    if updates is not None:
        # Complete future-month aggregates cannot be safely used at this origin.
        months = pd.concat([months, updates[["month", "active_members"]]], ignore_index=True)
        months = months.drop_duplicates("month", keep="last")
    eligible = months.loc[(months["month"] < origin_month) & months["active_members"].notna()]
    latest_members = pd.Timestamp(eligible["month"].max()) if not eligible.empty else None
    new_months = [] if updates is None else [
        str(pd.Timestamp(m).date()) for m in updates.loc[updates["month"] >= origin_month, "month"]
    ]

    overlap = None
    if availability is not None:
        end = origin + pd.Timedelta(days=28)
        overlap = bool(((availability["available_start_dt"] < end) &
                        (availability["available_end_dt"] > origin)).any())

    issues = []
    if age <= 0:
        issues.append("Planning must start after the final historical observation.")
    if age > 14:
        issues.append(f"Historical operating data ends {newest_history:%b %d, %Y} ({age} days before the plan).")
    if latest_members is None:
        issues.append("No completed membership month available before the plan starts.")
    elif latest_members < previous_month:
        issues.append(f"Membership information is older than {previous_month:%b %Y} (latest: {latest_members:%b %Y}).")
    if new_months:
        issues.append("Membership update contains current/future months, which won't be used as known-at-start data: " + ", ".join(new_months))
    if overlap is False:
        issues.append("Uploaded trainer availability has no windows overlapping these four weeks.")
    return {
        "quality": quality,
        "history_rows": len(history),
        "history_last": newest_history,
        "history_age": age,
        "latest_member_month": latest_members,
        "previous_member_month": previous_month,
        "availability_count": 0 if availability is None else int(availability["trainer_id"].nunique()),
        "availability_overlap": overlap,
        "future_member_upload_months": new_months,
        "issues": issues,
    }


def _as_bytes(upload):
    return upload.getvalue() if upload is not None else None


def _uploaded(key):
    on_upload_change(st.session_state, key)


def _nav(page: str):
    st.session_state["v2_nav"] = page


def render_setup_run_support(header):
    header("STAFFING WORKSPACE", "Create a four-week staffing plan",
           "Prepare your data, choose operating rules, then review a proposed schedule.")

    welcome()

    # WP_V5_SHARED_STATE
    today = dt.date.today()
    next_monday = today + dt.timedelta(
        days=(7 - today.weekday()) % 7 or 7
    )
    restore_form(
        st.session_state,
        st.session_state.get(
            "v2_start_default", next_monday
        )
    )
    previous_run = st.session_state.get("stage2_v2_run")

    with st.container(border=True):
        st.markdown("### 1. Confirm facility, upload history and enter membership")
        st.caption("Upload one standardized provider CSV directly, or use the existing prepared operating-history format. Optional commercial data never blocks staffing.")
        location_id=st.text_input('Facility identifier',value='facility_1',key='v14_location',help='Must match the provider file, for example facility_1. Reference defaults below are for Facility 1; other locations need approved local rules.')
        location_timezone=st.text_input('Facility timezone (IANA)',value='America/New_York',key='v14_timezone')
        current_members=st.number_input('Current active membership — forward planning assumption',min_value=1,value=350,step=1,key='v14_active_members',help="Enter the current active memberships at this facility using the agreed business definition. This is a forward assumption, not a count of athletes or a repair of historical records.")
        apply_members=st.checkbox('Apply entered membership count to the forward scenario',value=False,key='v14_apply_members',help='Changes only future membership sensitivity. Historical monthly actuals and growth features remain unchanged.')
        facility_confirmed=True
        if location_id.casefold()!='facility_1':
            st.warning('New facility: supply its own settings below. Independent forecasting validation is required; current operation is research demonstration only.')
            facility_confirmed=st.checkbox("I have supplied this facility's own capacity, minimum, hours, calendar and wage",key='v14_location_confirm_'+hashlib.sha256((location_id+location_timezone).encode()).hexdigest()[:12])
        with st.expander("Raw booking files (five CSVs)"):
            st.write("Session Dim · Registration Fact · Attendance Dim · Date Dim · Time Dim. Use files from the same export date. Clean & Validate checks these files; it does not update the forecast.")
        left, right = st.columns([1.25, 1], gap="large")
        with left:
            frame_file = st.file_uploader("Provider operating history (CSV .csv or ZIP .zip)", type=["csv","zip"], key="v2_frame", on_change=_uploaded, args=("v2_frame",),
                                          help="Required columns include block_start_dt, core_registrations_load, active_members, and membership-change fields.")
            member_file = st.file_uploader("Completed-month member counts (CSV .csv optional)", type=["csv"], key="v2_members", on_change=_uploaded, args=("v2_members",),
                                           help="Use a month and aggregate active_members count; do not upload member-level personal records.")
            staff_file = st.file_uploader("Trainer availability (CSV .csv optional)", type=["csv"], key="v2_workers", on_change=_uploaded, args=("v2_workers",),
                                          help="Provide internal trainer IDs and valid availability start/end timestamps. Anonymous placeholders are used if no roster is provided.")
        with right:
            st.download_button("Download availability template (CSV .csv)", "trainer_id,available_start_dt,available_end_dt\n",
                               file_name="trainer_availability_template.csv", mime="text/csv", width="stretch")
            st.download_button("Download membership template (CSV .csv)", "month,active_members\n",
                               file_name="monthly_membership_template.csv", mime="text/csv", width="stretch")
        for key, upload in (
            ("v2_frame", frame_file),
            ("v2_members", member_file),
            ("v2_workers", staff_file)
        ):
            saved_name = retained_upload_name(
                st.session_state, key, upload
            )
            if saved_name:
                st.caption(
                    f"Retained in this session: {saved_name}. "
                    "Re-upload or clear to replace/remove."
                )

    from historical_preparation_component import render_historical_preparation
    render_historical_preparation()

    with st.container(border=True):
        st.markdown("### 2. Confirm rules, planning date and staffing preference")
        today = dt.date.today()
        next_monday = today + dt.timedelta(days=(7 - today.weekday()) % 7 or 7)
        default_start = st.session_state.get("v2_start_default", next_monday)
        a, b = st.columns(2, gap="large")
        with a:
            start = st.date_input("First planning Monday", key="v2_start", help="Choose when the next four-week plan begins. Must follow the historical data and start on a Monday.")
            q = st.selectbox("Staffing strategy", QCOLS, key="v2_q", format_func=manager_strategy_label, help="Higher protection generally adds staffing for uncertainty and can increase expense. Balanced is the starting choice. Actual demand may exceed any forecast.")
            policy = st.selectbox("Scheduling approach", ["Cost-efficient", "Peak-ready"], key="v2_policy")
        with b:
            hypothetical=st.checkbox('Evaluate hypothetical expansion or another location',key='v12_hypothetical')
            cap = st.number_input("Maximum trainers on duty at one time", min_value=2, max_value=12,
                                  step=1, key="v2_cap", help="Maximum trainers conducting training at once, not total employees. Facility 1 has eight positions; larger values are hypothetical.")
            minimum = st.number_input("Minimum trainers while open", min_value=1, max_value=12,
                                      step=1, key="v2_min")
            ratio = st.number_input("Maximum athletes per trainer", min_value=1, max_value=15,
                                    step=1, key="v2_ratio", help="Maximum athletes one trainer may supervise under the approved facility rule; this is a ceiling, not typical attendance.")
        with st.expander("Advanced rules · hours, pay, holidays and scenario comparisons", expanded=False):
            c, d = st.columns(2, gap="large")
            with c:
                wage = st.number_input("Assumed hourly trainer pay ($)", min_value=0.0, max_value=500.0,
                                       step=0.5, key="v2_wage", help="Estimated hourly trainer cost for modeled expense. It may differ from paid payroll or employer cost.")
                shift = st.selectbox("Minimum shift duration (hours)", [1., 1.5, 2., 3., 4.], key="v2_shift", help="Current reference is two hours. Earlier stakeholder documents describe about one hour per clocked-in block; clarification is pending. Changing this is a scenario, not policy approval.")
                w_open = st.number_input("Weekday opening hour (24-hour clock)", min_value=0, max_value=23, key="v2_wo")
                w_close = st.number_input("Weekday closing hour (24-hour clock)", min_value=1, max_value=24, key="v2_wc")
                e_open = st.number_input("Weekend opening hour (24-hour clock)", min_value=0, max_value=23, key="v2_eo")
                e_close = st.number_input("Weekend closing hour (24-hour clock)", min_value=1, max_value=24, key="v2_ec")
            with d:
                closed = st.text_area("Closed dates (YYYY-MM-DD, one per line)", key="v2_closed",
                                       help="Exclude full dates; verify holiday hours with the manager.")
                all_q = st.checkbox("Compare all three demand scenarios", key="v2_allq")
                all_p = st.checkbox("Compare both scheduling approaches", key="v2_allp")

    st.markdown("### 3. Check readiness and generate")
    demo = st.checkbox("Use older records for a demonstration (not a live staffing schedule)",
                       key="v2_demo")
    remember_form(st.session_state)
    try:
        settings = Settings(
            start=str(start), quantile=q, policy=policy, capacity=int(cap),
            hourly_rate=float(wage), athletes_per_trainer=int(ratio), min_trainers=int(minimum),
            min_shift_hours=float(shift), weekday_open=int(w_open), weekday_close=int(w_close),
            weekend_open=int(e_open), weekend_close=int(e_close),
            closed_dates=tuple(x.strip() for x in closed.splitlines() if x.strip()),
            compare_all_quantiles=bool(all_q), compare_policies=bool(all_p),
            stale_data_demo_override=bool(demo),
        )
        settings.check()
        if not facility_confirmed:raise ValueError("Confirm this facility's own rules; Facility 1 reference defaults must not be automatically applied.")
        from practicum.provider_contract import Facility
        from practicum.location_planning import validate_facility_settings
        facility=Facility(location_id,location_timezone,'historical_reference' if location_id.casefold()=='facility_1' else 'unvalidated')
        validate_facility_settings(settings,facility,hypothetical)
        if cap>8 and location_id.casefold()=='facility_1':st.warning('HYPOTHETICAL: nine to twelve simultaneous trainers exceed current Facility 1 physical capacity.')
        settings_error = None
    except (ValueError, TypeError) as exc:
        settings = None
        settings_error = str(exc)
        st.error(recovery_message(exc))
        with st.expander("Technical error for support"):st.code(settings_error)

    frame_bytes, member_bytes, staff_bytes = (
        effective_upload_bytes(st.session_state, "v2_frame", frame_file),
        effective_upload_bytes(st.session_state, "v2_members", member_file),
        effective_upload_bytes(st.session_state, "v2_workers", staff_file),
    )
    context=dict(location_id=location_id,timezone=location_timezone,active_members_assumption=int(current_members) if apply_members else None)
    pipeline_bytes=frame_bytes
    if settings and frame_bytes:
        try:
            from practicum.commercial_package import accept_source
            prepared=accept_source(frame_bytes,settings,facility)
            frame_bytes=prepared['panel_bytes']
            context.update(prepared['context'])
            for message in context.get('optional_warnings',[]):st.warning(message)
            if context.get('optional_tables'):st.caption('Optional validated tables: '+', '.join(context['optional_tables'])+'. These tables are retained for validation and do not feed the plan’s financial calculations.')
            if context.get('input_kind')=='provider_csv':st.caption('Provider table validated and prepared internally. No second upload is required.')
            if context.get('dataset_kind')=='synthetic' and not demo:raise ValueError('Synthetic inputs require demonstration mode.')
        except (ValueError,TypeError,KeyError,OSError) as exc:
            settings=None;st.error(recovery_message(exc))
            with st.expander('Technical error for support'):st.code(str(exc))
    if settings:
        settings_summary(facility,current_members,apply_members,settings)
    signature = input_fingerprint(settings, frame_bytes, member_bytes, staff_bytes,context) if settings else None
    old_signature = st.session_state.get("v2_run_signature")
    st.session_state["wp_draft_changed"] = bool(
        previous_run is not None
        and signature != old_signature
    )
    if previous_run is not None and signature != old_signature:
        st.info("**Inputs changed.** The previous plan remains available, but it does not reflect the settings currently shown.")

    if not frame_bytes:
        st.info("Upload one standardized operating-history CSV or ZIP to begin. You can download the synthetic example above for practice; select demonstration mode and November 2, 2026 for that example.")
    if st.button("Check data and readiness", disabled=settings is None or not frame_bytes, key="v4_check"):
        try:
            details = assess_inputs(frame_bytes, member_bytes, staff_bytes, start)
            st.session_state["v4_preflight"] = (signature, details)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            st.session_state.pop("v4_preflight", None)
            st.error(recovery_message(exc))
            with st.expander("Technical error for support"):st.code(str(exc))

    saved = st.session_state.get("v4_preflight")
    details = saved[1] if saved is not None and saved[0] == signature else None
    if details is not None:
        cols = st.columns(3)
        cols[0].metric("Historical slots", f"{details['history_rows']:,}")
        cols[1].metric("Last history", details["history_last"].strftime("%b %d, %Y"))
        cols[2].metric("Trainer IDs provided", details["availability_count"])
        member_text = (details["latest_member_month"].strftime("%b %Y")
                       if details["latest_member_month"] is not None else "None")
        st.caption(f"Latest completed membership data before the plan: **{member_text}**."
                   " Uploads are validated locally; no changes have been made to the model.")
        for issue in details["issues"]:
            st.warning(issue)
        with st.expander("Technical input checks"):
            st.dataframe(details["quality"].astype(str), hide_index=True, width="stretch")

    if demo:
        st.caption("Demo uses older records; do not publish its draft shifts.")

    if st.button("Generate four-week staffing plan" if not demo else "Generate demonstration plan",
                 type="primary", width="stretch", disabled=settings is None or not frame_bytes, key="v4_generate"):
        progress = st.status("Checking inputs and preparing the plan...", expanded=True)
        try:
            with progress:
                st.write("Validating historical demand, membership and trainer availability...")
                current = assess_inputs(frame_bytes, member_bytes, staff_bytes, start)
                if current["future_member_upload_months"]:
                    raise ValueError("Remove membership months from the planning month or later; a four-week forecast cannot know future monthly totals at its start.")
                if not demo and current["latest_member_month"] is not None and current["latest_member_month"] < current["previous_member_month"]:
                    raise ValueError("Membership data is older than the previous completed month. Upload updated membership totals or select historical demonstration mode.")
                if not demo and current["latest_member_month"] is None:
                    raise ValueError("No completed membership month found before planning begins.")
                st.write("Estimating interval headcount and checking paid work-block feasibility...")
                from practicum.location_planning import run_location_pipeline,save_location_run
                result = run_location_pipeline(settings,pipeline_bytes,member_bytes,staff_bytes,facility=facility,active_members=int(current_members) if apply_members else None,hypothetical=hypothetical)
                result['location_context'].update(context)
                if cap>8 and location_id.casefold()=='facility_1':result['warnings'].append('HYPOTHETICAL EXPANSION: capacity exceeds the reference scenario limit. Verify operating capacity independently.')
                if demo and not any("DEMO-ONLY" in str(w) for w in result["warnings"]):
                    result["warnings"].append("DEMO-ONLY: Generated for demonstration; do not publish as an employee schedule.")
                st.write("Saving an isolated copy of the results and Excel inputs...")
                folder = save_location_run(result)
            progress.update(label="Four-week draft created", state="complete", expanded=False)
            st.session_state["stage2_v2_run"] = result
            st.session_state["v2_folder"] = str(folder)
            st.session_state["v2_run_signature"] = signature
            st.session_state["wp_draft_changed"] = False
            st.session_state["v4_last_message"] = "Your four-week draft is ready. Review recommended headcount in Schedule Calendar, check warnings and estimated expense, then download Excel. A manager must approve staffing."
            st.rerun()  # Sidebar and every page now read the same active run.
        except Exception as exc:
            progress.update(label="Plan not generated", state="error", expanded=False)
            st.error(recovery_message(exc))
            with st.expander("Technical error for support"):st.code(str(exc))
            st.caption("Your previous completed plan, data files and forecasting code have not been overwritten.")

    last = st.session_state.get("stage2_v2_run")
    if last is not None:
        if (last.get('location_context') or {}).get('dataset_kind')=='synthetic':st.warning('SYNTHETIC DEMONSTRATION: these recommendations and costs use artificial inputs, not observed business results.')
        st.caption("Plan generated" if not st.session_state.get("wp_draft_changed") else "Previous plan shown; regenerate for edited settings")
        if signature != st.session_state.get("v2_run_signature"):
            st.caption("The download below belongs to the **last completed plan**, not the edited settings above.")
        buttons = st.columns(2, gap="small")
        buttons[0].button("Overview", width="stretch", on_click=_nav, args=("Overview",))
        buttons[1].button("Calendar", width="stretch", on_click=_nav, args=("Schedule Calendar",))
        choices = available_choices(last)
        available_q = [q for q in ("q80", "q90", "q95") if any(q == item[0] for item in choices)]
        available_policy = [p for p in ("Cost-efficient", "Peak-ready") if any(p == item[1] for item in choices)]
        if available_q and available_policy:
            a, b = st.columns(2)
            selected_q = a.selectbox("Excel staffing strategy", available_q, index=available_q.index(last["settings"].quantile) if last["settings"].quantile in available_q else 0, key="v96_download_q", format_func=manager_strategy_label)
            selected_policy = b.selectbox("Excel scheduling approach", available_policy, index=available_policy.index(last["settings"].policy) if last["settings"].policy in available_policy else 0, key="v96_download_policy")
            render_selected_download(last, selected_q, selected_policy, key="setup")



def render_setup_run(header):
    """Normal GM entry: exactly one selected planning workflow."""
    from v20_workspace import render_workspace
    return render_workspace(header)
