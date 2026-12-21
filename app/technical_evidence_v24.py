"""On-demand evidence views over unchanged plan data and existing research tools."""
from contextlib import closing
from io import BytesIO

import pandas as pd
import streamlit as st


TOPICS = [
    'Plan validation & assumptions',
    'Anonymous work blocks',
    'Revision audit',
    'Financial methods & retention calculator',
    'Membership, capacity & source evidence',
    'Forecast and staffing research',
    'Calibration and provider evidence',
    'Staff relationships & service research',
    'Archived business research',
    'Provider & runtime information',
    'Facility data and testing',
]


def _historical_reference_allowed(run):
    from registration_evidence import historical_reference_context
    from v20_workspace import _evidence_context

    if not historical_reference_context(_evidence_context()):
        return False
    return run is None or historical_reference_context(run.get('location_context') or {})


def _require_plan(run):
    if run is None:
        st.info('Create or reopen a saved plan in Staffing Planner to view its evidence.')
        return False
    return True


def _selected_option(run):
    from manager_plan_export import available_choices
    from gm_guidance_v18 import scenario_label
    pairs = sorted(available_choices(run))
    active = (run['settings'].quantile, run['settings'].policy)
    return st.selectbox('Staffing option for evidence', pairs, index=pairs.index(active) if active in pairs else 0,
                        format_func=lambda pair: scenario_label(pair[0])+' · '+pair[1], key='v24_evidence_pair')


def technical_workbook_bytes(run):
    """Make the analytical tables literal before handing the workbook to managers."""
    from openpyxl import load_workbook
    from practicum.stage2_engine import excel_bytes

    output = BytesIO()
    with closing(load_workbook(BytesIO(excel_bytes(run)))) as workbook:
        # The analytical workbook contains data and labels rather than authored formulas.
        for sheet in workbook:
            for row in sheet.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str):
                        cell.data_type = 's'
        workbook.save(output)
    return output.getvalue()


def _evidence_filename(run, label):
    from workbook_design_v24 import workbook_filename

    settings = run['settings']
    plan = workbook_filename(run, settings.quantile, settings.policy)
    return f"{plan.removesuffix('.xlsx')}_{label}.xlsx"


def _plan_validation(run):
    if not _require_plan(run):
        return
    st.header('Validation and source context')
    st.dataframe(run['quality'].astype(str), hide_index=True, width='stretch')
    context = dict(run.get('location_context') or {})
    # Older plans store capability flags for the archived analytical contract.
    context.pop('modules', None)
    if context.get('optional_tables'):
        st.caption('Reference tables passed validation. The financial comparison uses modeled staffing and pay assumptions.')
    st.json(context)
    st.header('Operating assumptions')
    st.json(vars(run['settings']))
    if run.get('calendar_exceptions'):
        st.write('Calendar exceptions')
        st.json(run['calendar_exceptions'])
    st.header('Warnings and limitations')
    warnings = list(dict.fromkeys(str(value) for value in run.get('warnings', [])))
    if not warnings:
        st.caption('No additional model warnings were recorded. This does not establish operational approval.')
    for warning in warnings:
        st.warning(warning)
    st.download_button('Download technical workbook (Excel .xlsx)', technical_workbook_bytes(run), file_name=_evidence_filename(run, 'technical-details'),
                       mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key='v24_technical_excel')
    from manager_plan_export import plan_evidence_bytes

    settings = run['settings']
    st.download_button('Download selected plan evidence (Excel .xlsx)', plan_evidence_bytes(run, settings.quantile, settings.policy),
                       file_name=_evidence_filename(run, 'plan-evidence'),
                       mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key='v24_plan_evidence_excel')


def _work_blocks(run):
    if not _require_plan(run):
        return
    scenario, policy = _selected_option(run)
    st.header('Anonymous work blocks')
    st.caption('Internal feasibility evidence. Worker identifiers are anonymous patterns, not assigned employees. Paid totals include preparation and cleanup.')
    for key, title in [('schedules', 'Scheduled work blocks'), ('workforce', 'Weekly worker-hour checks')]:
        frame = run.get(key)
        if frame is None:
            continue
        selected = frame[(frame.scenario == scenario) & (frame.policy == policy)]
        st.write(title)
        st.dataframe(selected, hide_index=True, width='stretch')


def _revision_audit(run):
    if not _require_plan(run):
        return
    st.header('Active plan lineage')
    audit = run.get('audit') or {}
    if audit:
        st.json(audit)
    else:
        st.caption('This initial draft has no weekly revision audit.')
    proposed = st.session_state.get('v24_revision_evidence')
    if not isinstance(proposed, dict) or not isinstance(proposed.get('run'), dict):
        return
    context = run.get('location_context') or {}
    candidate_context = proposed['run'].get('location_context') or {}
    if not context.get('location_id') or not context.get('dataset_kind'):
        return
    keys = ('location_id', 'dataset_kind', 'source_data_class', 'purpose', 'profile_config_sha256')
    if any(context.get(key) != candidate_context.get(key) for key in keys):
        return
    proposal_audit = proposed['run'].get('audit') or {}
    plan_id = run.get('workspace_plan_id') or run.get('plan_id')
    parent_id = proposal_audit.get('parent_plan_id')
    proposed_revision_id = proposal_audit.get('revision_id')
    opened_proposal = proposed_revision_id and audit.get('revision_id') == proposed_revision_id
    if not (parent_id and parent_id == plan_id) and not opened_proposal:
        return
    st.header('Latest proposed update in this session')
    st.caption('Shared three weeks only; the newly added week is excluded from expense differences. These are modeled differences, not actual savings. Saving does not approve an employee roster.')
    st.json(proposed['run'].get('audit') or {})
    st.json(proposed.get('metrics') or {})
    from sequential_replanning_v101 import revision_evidence_bytes

    st.download_button('Download update evidence (Excel .xlsx)', revision_evidence_bytes(proposed),
                       file_name=_evidence_filename(proposed['run'], 'update-evidence'),
                       mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', key='v24_update_evidence_excel')
    for key, title in [('weekly', 'Weekly revision evidence'), ('changes', 'Interval headcount changes')]:
        if key in proposed:
            st.write(title)
            st.dataframe(proposed[key], hide_index=True, width='stretch')


def _financial_methods():
    st.header('Financial comparison methods')
    st.write('Business Insights compares the same facility, dates, workload threshold, wage basis and calendar. Wages are modeled paid hours times the assumed wage, excluding employer overhead. Equal modeled gaps do not establish equal actual customer availability.')
    st.write('Late weekday starts count native active-pattern rows beginning strictly after 4 PM and before 7 PM. Several patterns may share one paid block. This count is not unique employees or necessarily separate paid blocks; fewer late starts do not guarantee better service.')
    st.write('Manager-entered baselines must match membership-training duties, dates, wage basis and paid preparation/cleanup. Conditional membership scenarios retain historical inputs and the existing forecasting and optimization engines, stay within observed training-feature support, and never replace active or committed staffing. They do not establish a safe membership ceiling, causal growth, retention or profit.')
    st.header('Conditional retention economics')
    from v14_commercial_panels import business
    business(include_reference=False)


def render_technical_evidence(run):
    """Render one selected topic; optional evidence never becomes a planning input."""
    st.header('Technical Evidence')
    topic = st.selectbox('Evidence topic', TOPICS, key='v24_evidence_topic')
    if topic == 'Plan validation & assumptions':
        _plan_validation(run)
    elif topic == 'Anonymous work blocks':
        _work_blocks(run)
    elif topic == 'Revision audit':
        _revision_audit(run)
    elif topic == 'Financial methods & retention calculator':
        _financial_methods()
    elif topic == 'Facility data and testing':
        from internal_planning_ui import render_facility_support
        render_facility_support()
    elif topic == 'Provider & runtime information':
        st.write('Use one standardized provider operating-history CSV or supported ZIP. Provider acceptance, approved service mapping, known-at history, independent manager acceptance and deployment ownership remain separate requirements.')
        from practicum.registration_profile import CURRENT_SHADOW, LEGACY_PROFILE, REPLAY
        from v20_workspace import open_support_intake, render_build_info

        render_build_info()
        st.subheader('Separate provider intakes')
        st.caption('Signed historical and current shadow workflows retain their own approval checks. Legacy intake uses the original provider contract.')
        st.button('Open signed historical planning', key='v20_support_historical',
                  on_click=open_support_intake, args=(REPLAY,))
        st.button('Open current shadow intake', key='v20_support_shadow',
                  on_click=open_support_intake, args=(CURRENT_SHADOW,))
        st.button('Open legacy intake', key='v20_support_legacy',
                  on_click=open_support_intake, args=(LEGACY_PROFILE,))
    elif not _historical_reference_allowed(run):
        st.info('Historical reference evidence requires an explicitly scoped Facility 1 historical dataset. Synthetic demonstrations, other facilities and unknown sources do not show private Facility 1 results.')
    elif topic == 'Membership, capacity & source evidence':
        from v20_workspace import render_commercial
        render_commercial()
    elif topic == 'Forecast and staffing research':
        from registration_evidence import historical_evidence
        historical_evidence()
        from v12_evidence_panels import render_model_evidence
        render_model_evidence()
    elif topic == 'Calibration and provider evidence':
        from v14_commercial_panels import evidence
        evidence()
    elif topic == 'Staff relationships & service research':
        from v17_evidence_panels import evidence
        evidence()
    elif topic == 'Archived business research':
        st.caption('Facility 1 historical reference only; not active-plan actuals or realized savings.')
        from v12_evidence_panels import render_business
        from v14_commercial_panels import business
        from v17_evidence_panels import business as duty_business
        render_business()
        business(include_reference=True)
        duty_business()
    return topic
