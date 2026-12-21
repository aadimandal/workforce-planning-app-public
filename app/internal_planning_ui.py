"""Internal planning intake and recorded manager confirmation."""

from datetime import date, datetime, timedelta, timezone
import hashlib
from pathlib import Path
from uuid import uuid4

import streamlit as st

from practicum.facility_onboarding import profile_id, settings_for, validated_profile
from practicum.facility_testing_defaults import CLOSED, DAYS, staffing_defaults
from practicum.internal_facility_settings import (
    load_confirmed_settings,
    load_qa_settings_draft,
    require_configuration_match,
    review_booking_configuration,
    review_configuration,
    save_confirmed_settings,
    suggest_booking_configuration,
)
from practicum.provider_contract import Facility
from practicum.registration_internal import INTERNAL_PLANNING
from practicum.registration_profile import (
    CONTRACT_VERSION,
    CURRENT_SHADOW,
    MAX_ZIP_BYTES,
    PORTABLE_CONTRACT,
    REPLAY,
    manifest_preview,
    prepare_registration,
    preview_internal_registration,
)
from practicum.registration_shadow_source import json_bytes
from practicum.registration_sites import HISTORICAL_SITES
from practicum.stage2_engine import Settings
from facility_testing_ui import apply_profile, render_facility_testing_defaults
from guided_workflow import card, progress
from product_design_v201 import PROTECTION_LABELS, STRATEGIES, date_span

_GUIDE = Path(__file__).with_name("assets") / "Workforce_Internal_Facility_Data_Requirements.docx"
_CREATE_STAGES = ("Facility", "Booking data", "Staffing priority", "Generate plan")
_SOURCE_CLASSES = {"genuine": "Genuine facility history", "synthetic": "Synthetic QA data"}
_PROVIDER_FIELDS = ("source_system", "provider_customer_id", "provider_location_id")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _saved_settings(workspace, facility_id, source_class):
    try:
        return load_confirmed_settings(workspace, facility_id, source_class)
    except (OSError, ValueError):
        st.warning("Saved facility settings could not be read. Review and confirm the settings again.")
        return None


def _hours_summary(profile):
    hours = {}
    for day in DAYS:
        rule = profile["weekly_hours"][day]
        window = "Closed" if rule.get("closed") else f"{rule['open']}–{rule['close']}"
        hours.setdefault(window, []).append(day[:3])
    return " · ".join(f"{', '.join(days)} {window}" for window, days in hours.items())


def _staffing_summary(staffing):
    return (f"{staffing['min_trainers']}–{staffing['capacity']} trainers · "
            f"{staffing['athletes_per_trainer']} workload units per trainer · "
            f"${staffing['hourly_rate']:,.2f}/hour · {staffing['min_shift_hours']:g}-hour minimum shift")


def _operating_summary(site_id, setup, prefix):
    if setup:
        draft = setup["profile"]
        st.write(_hours_summary(draft))
        if draft["dated_exceptions"]:
            count = len(draft["dated_exceptions"])
            st.caption(f"{count} dated calendar override{'s' if count != 1 else ''}")
        return _staffing_summary(draft["staffing_assumptions"])
    form = prefix + "_testing_"
    filled = {}
    for day in DAYS:
        opens, closes = (st.session_state.get(form + day + suffix) for suffix in ("_open", "_close"))
        if opens == CLOSED:
            filled[day[:3]] = "Closed"
        elif opens and closes:
            filled[day[:3]] = f"{opens}–{closes}"
    if filled:
        st.write(" · ".join(f"{day} {window}" for day, window in filled.items()))
    if len(filled) < len(DAYS):
        missing = ", ".join(day for day in DAYS if day[:3] not in filled)
        st.caption(f"Hours needed for {missing}.")
    staffing = {name: st.session_state.get(form + name, default)
                for name, default in staffing_defaults(site_id).items()}
    return _staffing_summary(staffing) if all(value is not None for value in staffing.values()) else ""


def _settings_summary(profile, *, details=False):
    st.write(_hours_summary(profile))
    st.caption(_staffing_summary(profile["staffing_assumptions"]))
    if profile["dated_exceptions"]:
        st.dataframe(
            [{"Date": day, "Local operating hours": "Closed" if rule.get("closed")
              else f"{rule['open']}–{rule['close']}"}
             for day, rule in sorted(profile["dated_exceptions"].items())],
            hide_index=True,
        )
    if details:
        st.caption(f"{profile['timezone']} · {profile['source_system']} · "
                   f"Customer {profile['provider_customer_id']} · Location {profile['provider_location_id']}")


def _advanced_configuration(facility_id, source_class, prefix, profile, raw, workspace):
    st.caption("Use a configuration file only when your data team needs to reconcile this facility’s settings.")
    if profile:
        st.download_button(
            "Download facility configuration (JSON .json)",
            json_bytes({"profile": profile, "configuration_sha256": profile_id(profile)}),
            file_name=f"Workforce_{facility_id}_internal_configuration.json",
            mime="application/json", on_click="ignore", key=prefix + "_configuration",
        )
        if st.button("Save facility settings", key=prefix + "_confirm_settings"):
            try:
                save_confirmed_settings(workspace, profile, _now())
            except (OSError, ValueError):
                st.error("Could not save these facility settings locally. Check storage access and try again.")
            else:
                st.success("Facility settings saved on this computer.")
    config = st.file_uploader(
        "Facility configuration (JSON .json)", type=["json"], key=prefix + "_settings_json", max_upload_size=1,
    )
    if config is None:
        return
    try:
        checked = review_configuration(config.getvalue(), facility_id)
        proposed = checked["profile"]
        if proposed["source_data_class"] != source_class:
            raise ValueError("Select the data type that matches this configuration.")
        if raw is not None:
            require_configuration_match(checked, raw)
            st.success("These settings match the uploaded ZIP.")
        _settings_summary(proposed, details=True)
        st.button("Load into the editor for review", key=prefix + "_load_settings",
                  on_click=apply_profile, args=(proposed, prefix), kwargs={"include_source_class": False})
    except (OSError, ValueError) as err:
        st.error(str(err))


def _planning_options(site_id, prefix):
    q = st.radio("Staffing strategy", ["q80", "q90", "q95"], index=1,
                 format_func=PROTECTION_LABELS.__getitem__, horizontal=True, key=prefix + "_staffing_strategy",
                 captions=[option[2] for option in STRATEGIES.values()])
    policies = ["Cost-efficient", "Peak-ready"] if site_id == "facility_1" else ["Cost-efficient"]
    policy = st.selectbox("Scheduling approach", policies, key=prefix + "_scheduling_approach")
    return q, policy


def _settings_requirement(draft, issue, prefix):
    if draft is None:
        form = prefix + "_testing_"
        missing = []
        for day in DAYS:
            opens = st.session_state.get(form + day + "_open")
            closes = st.session_state.get(form + day + "_close")
            if opens != CLOSED and (not opens or not closes):
                missing.append(day)
        if missing:
            return "Set hours or mark these days closed in Edit facility settings: " + ", ".join(missing) + "."
        return "Correct the hours, staffing limits or dated exceptions shown in Edit facility settings."
    if any(not draft[field] for field in _PROVIDER_FIELDS):
        return ("Ask your data team to verify the booking provider and facility IDs. They can review them in "
                "Help & Documentation → Technical Evidence → Facility data and testing.")
    if issue and all(draft[key] for key in (
            "timezone", "source_version", "calendar_version", "configuration_version")):
        return f"Review the reported setting with your data team. {issue}"
    return ("This ZIP does not match the reviewed facility settings. Check the hours and staffing above. "
            "Ask your data team to reconcile the ZIP or review its configuration in Technical Evidence.")


def show_validation(prepared, *, details_label="View data details"):
    ctx = prepared["context"]
    st.success(f"Booking history validated · {len(prepared['history']):,} complete operating half-hours")
    if ctx["source_data_class"] == "synthetic":
        st.warning("Synthetic QA data · Software testing only")
    if ctx["historical_replay"]:
        st.caption("Historical replay · The planning period has already ended.")
    with st.expander(details_label):
        st.write(f"History starts {ctx['coverage_start']}")
        st.write(f"History ends before {ctx['coverage_end_exclusive']}")
        st.write(f"Source export cutoff {ctx['source_cutoff']}")
        st.write(f"Provider {ctx['source_system']} · Local timezone {ctx['timezone']}")


def manager_confirmation(prepared, prefix, scope, *, ready, weekly=False):
    """Return consent only for the displayed facility, settings and ZIP."""
    binding = prefix + "_manager_binding"
    previous = st.session_state.get(binding)
    if previous is None or previous[0] != scope:
        previous = (scope, uuid4().hex)
        st.session_state[binding] = previous
    suffix = previous[1]
    if not (ready or weekly):
        return None
    if prepared and ready:
        owner = prepared["context"]["data_owner_confirmation"]
        if weekly:
            st.write(f"Data-owner confirmation from {owner['confirmed_by']} · Reference {owner['reference']}")
            st.caption(f"Recorded {owner['confirmed_at']} · The data owner confirmed coverage, workload, staffing assumptions and commitment policy.")
        else:
            st.caption(f"Data owner: {owner['confirmed_by']}")
    if weekly:
        st.caption("The app records names and dates. Digital verification applies only in signed planning modes. The business must approve this trust process before operational use.")
    name = st.text_input("Manager name", max_chars=128, key=prefix + "_manager_name_" + suffix, disabled=not ready).strip()
    label = (("I confirm the refreshed source is complete and the operating assumptions and commitments apply")
             if weekly else "I confirm the facility settings and supplied data assumptions")
    confirmed = st.checkbox(label, key=prefix + "_manager_confirm_" + suffix, disabled=not ready)
    return name if ready and confirmed and name.isprintable() else None


def confirmation_receipt(name, settings_confirmation, raw):
    return {
        **settings_confirmation,
        "confirmed_by": name,
        "confirmed_at": _now(),
        "package_sha256": hashlib.sha256(raw).hexdigest(),
    }


def _prepare_booking(raw, site_id, q, policy, draft, profile, profile_issue, prefix):
    if raw is None:
        return None, None, None, None, "Upload the booking ZIP to continue."
    try:
        hints = review_booking_configuration(raw, site_id)
    except (OSError, ValueError) as err:
        return None, None, None, None, str(err)
    start = date.fromisoformat(hints["coverage_end_exclusive"])
    if profile is None or profile_id(profile) != hints["configuration_sha256"]:
        # Reuse the manifest only for an already known or explicitly reviewed provider mapping.
        # suggest_booking_configuration requires an exact match of the entire local settings fingerprint.
        profile = (suggest_booking_configuration(draft, hints)
                   if draft is not None and all(draft[field] for field in _PROVIDER_FIELDS) else None)
        if profile is None:
            return None, None, None, None, _settings_requirement(draft, profile_issue, prefix)
    try:
        settings = settings_for(profile, start.isoformat(), q, policy)
        facility = Facility(site_id, profile["timezone"], "historical_reference")
        prepared = preview_internal_registration(raw, settings, facility, profile)
    except (OSError, ValueError) as err:
        return None, None, None, None, str(err)
    show_validation(prepared)
    return prepared, settings, facility, profile, None


def _facility_1_replay_manifest(raw, site_id, source_class, fingerprint):
    if not raw:
        return None
    manifest = manifest_preview(raw)
    schema, purpose = manifest.get("schema_version"), manifest.get("purpose")
    if purpose == CURRENT_SHADOW or (schema, purpose) == (PORTABLE_CONTRACT, REPLAY):
        raise ValueError("This ZIP requires its signed workflow in Technical Evidence.")
    if (schema, purpose) != (CONTRACT_VERSION, REPLAY):
        return None
    if manifest.get("location_id") != "facility_1":
        raise ValueError("This historical ZIP requires its facility-specific workflow in Technical Evidence.")
    if site_id != "facility_1":
        raise ValueError("This historical ZIP belongs to Facility 1. Select Facility 1 to use it.")
    if source_class != "genuine":
        raise ValueError("This ZIP contains genuine Facility 1 history. Return to ordinary planning to use it.")
    raise ValueError("The faculty edition supplies synthetic practice packages. Client historical reference files are excluded.")


def _prepare_facility_1_replay(workspace, config, manifest, raw, q, policy):
    start = date.fromisoformat(manifest["coverage_end_exclusive"])
    settings = Settings(start=start.isoformat(), quantile=q, policy=policy, **config["settings"])
    facility = Facility("facility_1", config["timezone"], "historical_reference")
    prepared = prepare_registration(raw, settings, facility, expected_purpose=REPLAY, workspace=workspace)
    st.success(f"Historical Facility 1 booking data validated · {date_span(start, start + timedelta(days=27))}")
    return prepared, settings, facility


def _reference_settings_summary(values):
    def hours(day):
        return f"{values[f'{day}_open']:02d}:00–{values[f'{day}_close']:02d}:00"

    st.write(f"Mon–Fri {hours('weekday')} · Sat–Sun {hours('weekend')}")
    st.caption(_staffing_summary(values))
    st.caption("This historical example uses the reviewed Facility 1 settings.")


def _load_practice_demo(prefix, profile, archive):
    apply_profile(profile, prefix, include_source_class=False)
    st.session_state.update({
        prefix + "_payload": archive.read_bytes(),
        prefix + "_filename": archive.name,
    })
    st.session_state.pop(prefix + "_file", None)
    st.session_state[prefix + "_file_version"] = st.session_state.get(prefix + "_file_version", 0) + 1


def _open_planner(site_id, source_class):
    from v20_workspace import open_support_intake

    st.session_state["v20_facility_internal"] = site_id
    st.session_state["v20_technical_test_facility"] = site_id if source_class == "synthetic" else ""
    open_support_intake(INTERNAL_PLANNING)


def _settings_editor(workspace, site_id, prefix, source_class, *, qa_draft=None, technical=False):
    saved = _saved_settings(workspace, site_id, source_class)
    loaded_key = prefix + "_editor_initialized"
    if not st.session_state.get(loaded_key):
        initial = saved or qa_draft
        if initial:
            apply_profile(initial["profile"], prefix, include_source_class=False)
        st.session_state[loaded_key] = True
    setup = render_facility_testing_defaults(
        site_id, prefix, internal=True, source_class=source_class, show_source_details=technical,
    )
    draft = setup["profile"] if setup else None
    profile = None
    issue = None
    if draft is not None:
        try:
            profile = validated_profile(draft)
        except ValueError as err:
            issue = str(err)
    return saved, setup, draft, profile, issue


def render_facility_support():
    import v20_workspace as workspace

    workspace._restore_ui()
    st.subheader("Facility data and testing")
    st.caption("For data teams and authorized support. Review provider mapping before using genuine booking data.")
    facilities = list(HISTORICAL_SITES)
    selected = st.session_state.get("v20_facility_internal", facilities[0])
    site_id = st.selectbox("Facility to support", facilities, index=facilities.index(selected),
                           format_func=lambda key: HISTORICAL_SITES[key].label, key="v20_support_facility")
    source_class = st.selectbox("Source data class", list(_SOURCE_CLASSES), format_func=_SOURCE_CLASSES.__getitem__,
                                key="v20_support_source_class")
    base_prefix = f"v20_internal_{site_id}"
    prefix = base_prefix + ("_qa" if source_class == "synthetic" else "")
    _, _, _, profile, _ = _settings_editor(workspace.ROOT, site_id, prefix, source_class, technical=True)
    with st.expander("Facility configuration file"):
        _advanced_configuration(site_id, source_class, prefix, profile,
                                st.session_state.get(prefix + "_payload"), workspace.ROOT)
    if source_class == "synthetic":
        st.caption("Use only software-test fixtures. Synthetic plans are labeled and saved separately.")
    st.button("Open synthetic QA planner" if source_class == "synthetic" else "Return to Staffing Planner",
              key="v20_support_open_internal", on_click=_open_planner, args=(site_id, source_class))
    workspace._remember_ui()


def render_internal_planning(*, practice=False):
    import v20_planning as service
    import v20_workspace as workspace

    progress_slot = st.container()
    facility_card = card("create", 1, "Review your facility")
    facility_key = "v20_facility_internal"
    try:
        qa_draft = load_qa_settings_draft(workspace.ROOT)
    except (OSError, ValueError):
        facility_card.warning("The staged synthetic QA configuration could not be read.")
        qa_draft = None
    qa_facility = qa_draft["profile"]["location_id"] if qa_draft else None
    facilities = list(HISTORICAL_SITES)
    site_id = facility_card.selectbox(
        "Facility", facilities, format_func=lambda key: HISTORICAL_SITES[key].label,
        index=facilities.index(qa_facility) if qa_facility and facility_key not in st.session_state else 0,
        key=facility_key,
        on_change=lambda: workspace._scope(st.session_state[facility_key], False, INTERNAL_PLANNING),
    )
    base_prefix = workspace._scope(site_id, False, INTERNAL_PLANNING)
    selected_test = st.session_state.get("v20_technical_test_facility", qa_facility)
    source_class = "synthetic" if practice or selected_test == site_id else "genuine"
    prefix = base_prefix + ("_qa" if source_class == "synthetic" else "")
    practice_files = Path(__file__).resolve().parents[1] / "examples" / site_id
    practice_config = (review_configuration((practice_files / "Facility.json").read_bytes(), site_id)
                       if practice else None)
    summary = facility_card.container()
    editor_slot = facility_card.container()
    booking_card = card("create", 2, "Upload booking data")
    upload_col, guide_col = booking_card.columns((2, 1), vertical_alignment="bottom")
    with upload_col:
        raw = workspace._uploader(prefix, "Upload booking data (ZIP .zip)", True)
        st.caption(workspace._booking_zip_hint())
        if practice:
            st.button("Load synthetic booking data", key=prefix + "_load_practice",
                      on_click=_load_practice_demo,
                      args=(prefix, practice_config["profile"], practice_files / "Initial.zip"))
    with guide_col:
        st.download_button(
            "Download data requirements (Word .docx)", _GUIDE.read_bytes(), file_name="Workforce_Data_Requirements.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            on_click="ignore", key=prefix + "_guide",
        )
    fingerprint = hashlib.sha256(raw).hexdigest() if raw else None
    manifest, routing_issue = None, None
    try:
        manifest = _facility_1_replay_manifest(raw, site_id, source_class, fingerprint)
    except (OSError, ValueError) as err:
        routing_issue = str(err)
    purpose = REPLAY if manifest is not None else INTERNAL_PLANNING

    saved_settings = profile = draft_profile = profile_issue = None
    if purpose == REPLAY:
        reference = service.profile("facility_1", workspace.ROOT)
        with summary:
            _reference_settings_summary(reference["settings"])
    else:
        draft = practice_config or (qa_draft if site_id == qa_facility and source_class == "synthetic" else None)
        with editor_slot, st.expander("Edit facility settings", type="compact"):
            saved_settings, setup, draft_profile, profile, profile_issue = _settings_editor(
                workspace.ROOT, site_id, prefix, source_class, qa_draft=draft,
            )
        with summary:
            staffing_summary = _operating_summary(site_id, setup, prefix)
            if staffing_summary:
                st.caption(staffing_summary)
            if source_class == "synthetic":
                st.warning("Synthetic QA settings · Software testing only")
                st.button("Return to genuine planning", key=prefix + "_leave_testing",
                          on_click=_open_planner, args=(site_id, "genuine"))
            elif saved_settings is not None and saved_settings["configuration_sha256"] == (profile_id(profile) if profile else None):
                st.caption("Saved settings for this facility.")
    with card("create", 3, "Choose your staffing priority"):
        q, policy = _planning_options(site_id, prefix)
    prepared = settings = facility = None
    issue = routing_issue
    with booking_card:
        if issue is None:
            if purpose == REPLAY:
                try:
                    prepared, settings, facility = _prepare_facility_1_replay(workspace.ROOT, reference, manifest, raw, q, policy)
                except (OSError, ValueError) as err:
                    issue = str(err)
            else:
                prepared, settings, facility, profile, issue = _prepare_booking(
                    raw, site_id, q, policy, draft_profile, profile, profile_issue, prefix,
                )
        if issue is not None:
            if raw is None:
                st.caption(issue)
            else:
                st.error(workspace._upload_reason(issue, raw, INTERNAL_PLANNING))
    evidence = st.session_state.get("v24_input_evidence") or {}
    if prepared:
        ctx = prepared["context"]
        st.session_state["v24_input_evidence"] = {
            "facility_id": site_id, "demo": False, "summary": prepared["summary"],
            "export_cutoff": ctx["export_cutoff"], "registration_purpose": purpose,
        }
    elif evidence.get("registration_purpose") in (INTERNAL_PLANNING, REPLAY):
        st.session_state.pop("v24_input_evidence", None)
    configuration_sha = profile_id(profile) if profile else None
    scope = (purpose, configuration_sha, fingerprint, str(settings), bool(prepared))
    generation = card("create", 4, "Generate your plan")
    with generation:
        if prepared:
            start = date.fromisoformat(settings.start)
            st.write(f"**Planning dates** · {date_span(start, start + timedelta(days=27))}")
        manager = manager_confirmation(prepared, prefix, scope, ready=bool(prepared) and purpose == INTERNAL_PLANNING)
        ready = bool(prepared) and (purpose == REPLAY or manager is not None)
        if not prepared:
            st.caption("Validate your booking ZIP to generate a plan.")
        elif not ready:
            st.caption("Enter your name and confirm the settings and data assumptions to continue.")
        workspace._remember_ui()
        if st.button("Generate staffing plan", type="primary", key=prefix + "_generate", disabled=not ready):
            try:
                with st.status("Generating the four-week recommendation…", expanded=False) as status:
                    authorization = {}
                    if purpose == INTERNAL_PLANNING:
                        if saved_settings is None or saved_settings["configuration_sha256"] != configuration_sha:
                            saved_settings = save_confirmed_settings(workspace.ROOT, profile, _now())
                        confirmation = {field: saved_settings[field] for field in ("configuration_sha256", "settings_confirmed_at")}
                        authorization = {"internal_profile": profile,
                                         "manager_confirmation": confirmation_receipt(manager, confirmation, raw)}
                    run = service.generate(
                        settings, raw, facility, registration_purpose=purpose, workspace=workspace.ROOT,
                        **authorization,
                    )
                    workspace._record_registration_build(run)
                    folder = service.save_plan(run, root=workspace.ROOT)
                    workspace._log_registration_save(run)
                    status.update(label="Staffing plan saved", state="complete", expanded=False)
                run["workspace_plan_id"] = folder.name
                workspace._active(run)
                st.session_state[prefix + "_saved"] = folder
                st.session_state[prefix + "_saved_scope"] = scope
                st.rerun()
            except (OSError, ValueError) as err:
                workspace._error(err, str(err))
    run = st.session_state.get("stage2_v2_run")
    folder = st.session_state.get(prefix + "_saved")
    saved = bool(prepared and run and folder and workspace._plan_identity(run) == folder.name
                 and st.session_state.get(prefix + "_saved_scope") == scope)
    if saved:
        with generation:
            st.success("Historical staffing plan saved." if purpose == REPLAY else "Internal staffing recommendation saved.")
            workspace._result(run, prefix, guided=True)
    elif run:
        generation.caption("The existing saved recommendation is available in Overview.")
    steps = set()
    if purpose == REPLAY or draft_profile is not None:
        steps.add(1)
    if prepared:
        steps.update((2, 3))
    if saved:
        steps.add(4)
    with progress_slot:
        progress(_CREATE_STAGES, steps, summaries={
            1: HISTORICAL_SITES[site_id].label.removeprefix("Practice · "),
            2: "Validated" if prepared else "Choose ZIP",
            3: PROTECTION_LABELS[q],
            4: "Plan saved" if saved else "Ready to generate" if ready else None,
        })
