"""Plain-language guidance; no forecasting or optimization changes."""
from pathlib import Path
import json
# Historical workbook text is part of the existing export contract.
SCENARIOS={'q80':'Control labor costs','q90':'Balance cost and availability','q95':'Prioritize availability'}
def scenario_label(q):return SCENARIOS[q]


STAFFING_STRATEGY_LABELS = {
    'q80': 'Control labor cost',
    'q90': 'Balanced',
    'q95': 'Prioritize availability',
}


def manager_strategy_label(quantile):
    return STAFFING_STRATEGY_LABELS[quantile]


def recovery_message(error):
    text=str(error).casefold()
    if 'supplied trainer availability permits no shifts' in text:
        return 'Check that trainer availability covers the planning dates, minimum shift length and paid preparation and cleanup. Correct the availability file and generate the plan again.'
    if 'daylight-saving' in text or 'ambiguous/nonexistent local dst' in text:
        return 'Review the operating hours around the daylight-saving change. Use hours that avoid the repeated or skipped local times.'
    if 'nonfinite' in text or 'must be finite' in text:
        return 'Ask the provider to correct invalid numeric values in the operating history and resend the file.'
    if any(x in text for x in ('timezone','iana','zoneinfo')):return 'Check the facility timezone. Use an IANA name such as America/New_York; ask technical support if unsure.'
    if any(x in text for x in ('facility','location','customer')):return 'Check that the selected facility matches the file. Ask the provider for a single-facility export; keep other facilities separate.'
    if any(x in text for x in ('duplicate','duplicated')):return 'Ask the provider to correct repeated operating intervals and resend the file. Do not delete rows or add repeated amounts yourself.'
    if any(x in text for x in ('column','schema','field')):return 'Ask the provider for the standardized staffing CSV with all required fields. The synthetic example shows the format; individual raw tables are not the staffing upload.'
    if any(x in text for x in ('history','stale','fresh','observation')):return 'Obtain cumulative operating history through the latest completed week. Use the supplied Facility 1 example for an explicitly historical plan.'
    if any(x in text for x in ('membership','member','month')):return 'Check the completed-month membership counts with the provider. A typed forward assumption does not repair missing historical months.'
    if any(x in text for x in ('committed','commitment','locked','calendar')):return 'Review protected dates and approved hours with the manager. A correction affecting committed staffing needs a separately reviewed new baseline.'
    if any(x in text for x in ('saved','integrity','compatible','native')):return 'Choose a complete compatible saved plan. Keep the original folder intact; ask support to review its audit files before retrying.'
    if any(x in text for x in ('date','monday','timestamp')):return 'Choose a Monday after the uploaded historical observations. Ask the provider to correct invalid dates instead of guessing them.'
    return 'Keep the last completed plan. Check the selected facility, file and settings, then retry; provide technical support the error text if the problem continues.'

def welcome():
    import streamlit as st
    with st.expander('New here? Start with this guide',expanded=True):
        st.write('This planner recommends how many trainers you need in each 30-minute interval for four weeks. Your manager assigns people and approves the schedule.')
        st.markdown('1. Confirm your facility and upload one standardized operating-history CSV.\n2. Enter current active membership and choose whether to apply it to future planning.\n3. Check hours, staffing limits, wage and the first planning Monday.\n4. Choose staffing protection, check readiness and generate a draft.\n5. Review headcount, warnings and estimated expense; download Excel.\n6. Return next week with refreshed history to update the saved plan.')
        st.caption('Higher protection generally adds staffing for uncertain demand and can increase estimated expense. Balanced is the starting choice. Actual demand may exceed any forecast. Named worker blocks are supporting feasibility evidence.')
    sample=Path(__file__).resolve().parents[1]/'outputs/final_release_v14/20261116T152357Z/client_handoff/samples/practice_operating_history.csv'
    if not sample.is_file():sample=Path(__file__).resolve().parents[1]/'samples/practice_operating_history.csv'
    if sample.is_file():st.download_button('Download synthetic operating history (CSV .csv)',sample.read_bytes(),file_name='SYNTHETIC_operating_history.csv',mime='text/csv',key='v18_example')
    with st.expander('Help with planning decisions'):
        st.write('Four weeks gives you a forward view; weekly updates incorporate new history. The next 14 days remain protected under the current provisional commitment policy. Two trainers remain the Facility 1 minimum; demand above eight is reported as a gap, not silently scheduled.')
        st.write('Paid preparation and cleanup add 15 minutes at each end of a continuous paid block. Estimated expense uses your wage assumption and can differ from payroll. Anonymous work blocks are not an approved employee roster.')
        st.write('Changing an advanced rule changes a business assumption. Keep current settings unless the responsible manager has approved the change. Membership intelligence is optional and may be unavailable without complete source history.')

def settings_summary(facility,members,apply_members,settings):
    import streamlit as st
    st.caption(f'Facility entered: {facility.location_id} · Timezone entered: {facility.timezone} · Protection: {manager_strategy_label(settings.quantile)}. Values are current form entries, restored from this session or initial reference defaults; they are not an independent approval record.')
    st.caption(f'Membership basis: {str(members)+" entered for forward sensitivity" if apply_members else "loaded completed-month history; entered count not applied"}. Rules shown in this form must be confirmed for this facility. Review closures in Advanced rules.')

def membership_panel():
    import streamlit as st
    root=Path(__file__).resolve().parents[1]
    run=st.session_state.get('stage2_v2_run') or {};location=(run.get('location_context') or {}).get('location_id','facility_1')
    st.subheader('Membership engagement')
    if location.casefold()!='facility_1':
        st.info('Historical Facility 1 evidence is not shown for this facility. Upload an authorized facility-specific optional package; configuration alone does not validate its membership metrics.');return
    paths=sorted((root/'outputs/v18_research_and_product_readiness').glob('*/membership/engagement_summary.json'),key=lambda p:p.stat().st_mtime,reverse=True)
    try:
        if not paths:raise FileNotFoundError
        p=paths[0];info=json.loads(p.read_text())
        if info.get('location_id')!='facility_1':raise ValueError
        st.caption(f"Historical reference · {info['history_start']} to before {info['observation_end_exclusive']}. Refreshed: {info['source_refresh']}. Not current active-plan actuals.")
        a,b=st.columns(2);a.metric('Observed checked-in registration records',f"{info['checked_in_registration_rows']:,}");b.metric('Verified active subscriptions','Unavailable')
        with st.expander('Review engagement and its limits'):
            import pandas as pd
            st.dataframe(pd.read_csv(p.parent/'monthly_engagement.csv'),hide_index=True,width='stretch')
            st.caption('Checked-in registration records are not distinct visits or subscriptions. Booked and No Show statuses remain separate. Current credit balances are snapshots, not monthly utilization; missing rates are unavailable, not zero.')
    except (OSError,ValueError,KeyError):st.info('Membership intelligence is unavailable in this installation. Staffing remains available; ask support for an authorized aggregate evidence package.')
