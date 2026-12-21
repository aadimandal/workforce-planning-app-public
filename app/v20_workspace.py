"""Single-file, facility-scoped manager workspace around existing planning services."""
from collections import Counter
from dataclasses import fields,replace
from datetime import datetime,timedelta,date
from io import BytesIO
from pathlib import Path
from stat import S_IFMT, S_IFREG
from zoneinfo import ZoneInfo
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as DeflateError
import hashlib,json,math
import pandas as pd
import streamlit as st
from practicum.stage2_engine import Settings,read_and_validate_panel
from practicum.provider_contract import Facility
from practicum.facility_testing_defaults import DAYS
from practicum.registration_sites import HISTORICAL_SITES, historical_site_ready
from practicum.registration_internal import INTERNAL_PLANNING
from workbook_design_v24 import workbook_filename
from planning_ui_state import read_facility_preference, save_facility_preference
from gm_guidance_v18 import manager_strategy_label,recovery_message
from registration_evidence import (LABEL, LEGACY_LABEL, SHADOW_LABEL, historical_reference_context,
                                   render_input_evidence)
from practicum.registration_profile import (
    CURRENT_SHADOW, LEGACY_PROFILE, MANIFEST, MAX_ZIP_BYTES, MEMBER_LIMITS, REGISTRATION_PROFILE, REPLAY, profile_of,
)
ROOT=Path(__file__).resolve().parents[1]
HISTORY='Use the latest historical membership count'
MANUAL='Enter my current membership count'
_INTERNAL_DAY_CLOCKS = {f'{day}_{boundary}' for day in DAYS for boundary in ('open', 'close')}

def _persistent_form_key(key):
    """Persist editable form inputs, never download/button state or approval."""
    if key in ('v20_action','v20_demo_action','v20_demo_kind','v20_facility_demo','v20_facility_live','v20_facility_registration','v20_facility_shadow','v20_facility_internal','v20_custom_name','v20_custom_id','v20_custom_zone'):return True
    if key.startswith(('v20_registration_', 'v20_internal_')) and '_testing_' in key:
        field = key.split('_testing_', 1)[1]
        return field in (
            'capacity', 'min_trainers', 'athletes_per_trainer', 'hourly_rate', 'min_shift_hours',
            'timezone', 'source_system', 'provider_customer_id', 'provider_location_id',
            'source_version', 'calendar_version', 'configuration_version', 'exceptions', 'source_data_class',
        ) or field.endswith(('_open', '_close'))
    return key.startswith('v20_') and key.endswith(('_timezone','_capacity','_min_trainers','_athletes_per_trainer','_hourly_rate','_weekday_open','_weekday_close','_weekend_open','_weekend_close','_shift','_closed','_start','_q','_policy','_basis','_members','_choice')) and '_authority_' not in key

def _restore_ui():
    saved=st.session_state.get('v20_form_values',{})
    for key,value in list(saved.items()):
        if not _persistent_form_key(key):saved.pop(key,None)
        elif key not in st.session_state:st.session_state[key]=value

def _remember_ui():
    saved=st.session_state.setdefault('v20_form_values',{})
    for key in list(st.session_state):
        if not _persistent_form_key(key):continue
        value=st.session_state[key]
        cleared_internal_day = (value is None and key.startswith('v20_internal_')
                                and key.partition('_testing_')[2] in _INTERNAL_DAY_CLOCKS)
        if cleared_internal_day or isinstance(value,(str,int,float,bool,date)):
            saved[key]=value

def _active(run):
    st.session_state['stage2_v2_run']=run
    st.session_state.pop('v20_reviewed_option',None)
    st.session_state['wp_draft_changed']=False

def _scope(facility_id,demo,registration=False):
    mode = ('internal' if registration == INTERNAL_PLANNING else 'shadow' if registration == CURRENT_SHADOW
            else 'registration' if registration else 'demo' if demo else 'live')
    key=(mode,facility_id)
    prior=st.session_state.get('v20_scope')
    if prior!=key:
        if prior and st.session_state.get('stage2_v2_run') is not None:
            st.session_state.setdefault('v20_active_runs',{})[prior]=st.session_state['stage2_v2_run']
        st.session_state['stage2_v2_run']=st.session_state.get('v20_active_runs',{}).get(key)
        st.session_state['v20_scope']=key
        st.session_state.pop('v101_result',None)
    return 'v20_'+mode+'_'+facility_id

def _archive_info(raw):
    """Read small ZIP metadata for upload guidance only."""
    if not isinstance(raw, bytes) or len(raw) > MAX_ZIP_BYTES or not raw.startswith(b'PK'):
        return None, None
    try:
        with ZipFile(BytesIO(raw)) as archive:
            names = archive.namelist()
            if names.count(MANIFEST) == 1 and len(names) in (3, 4):
                entry = archive.getinfo(MANIFEST)
                limit = MEMBER_LIMITS[MANIFEST]
                if (entry.orig_filename == MANIFEST and entry.file_size <= limit and not entry.flag_bits & 1
                        and S_IFMT(entry.external_attr >> 16) in (0, S_IFREG)
                        and entry.compress_type in (ZIP_STORED, ZIP_DEFLATED)):
                    with archive.open(entry) as member:
                        data = member.read(limit + 1)
                    if len(data) != entry.file_size:
                        return None, None
                    meta = json.loads(data)
                    if isinstance(meta, dict):
                        value = meta.get('coverage_end_exclusive')
                        try:
                            target = date.fromisoformat(value).strftime('%b %d, %Y')
                        except (TypeError, ValueError):
                            target = None
                        purpose = meta.get('purpose')
                        return (purpose, target) if purpose in (REPLAY, CURRENT_SHADOW, INTERNAL_PLANNING) else (None, None)
            elif MANIFEST not in names and 'manifest.json' not in names and any(
                    name.lower().endswith(('.zip', '.dmg', '.docx')) for name in names):
                return 'outer_handover', None
    except (BadZipFile, DeflateError, EOFError, OSError, ValueError, RuntimeError, NotImplementedError):
        pass
    return None, None


def _booking_zip_hint(*, refreshing=False, internal=False):
    if internal and refreshing:
        return ('For a practice plan, use Weekly_Update.zip for the initial plan or Weekly_Update_2.zip '
                'for its first saved revision. Choose the matching facility folder under examples/.')
    if internal:
        return 'Upload the inner booking ZIP. To practice with the included examples, choose Try demo.'
    return ('Upload the reviewed cumulative booking ZIP for the saved plan.' if refreshing
            else 'Upload the inner reviewed booking ZIP for the selected facility and planning date.')


def _upload_reason(exc, raw, registration, *, refreshing=False, facility_id='facility_1'):
    issue = str(exc).casefold()
    purpose, proposed_date = _archive_info(raw)
    if purpose == 'outer_handover':
        if registration and registration != CURRENT_SHADOW:
            return _booking_zip_hint(refreshing=refreshing, internal=registration == INTERNAL_PLANNING)
        return 'Extract the handover archive. Upload the inner INITIAL or UPDATE provider ZIP for this step.'
    if issue.startswith('calendar_exceptions.csv line '):
        return str(exc)
    if registration and registration != CURRENT_SHADOW and '40 mb compressed' in issue:
        hint = _booking_zip_hint(refreshing=refreshing, internal=registration == INTERNAL_PLANNING)
        return f'Booking data ZIPs must be 40 MB or smaller. {hint}'
    if registration == INTERNAL_PLANNING:
        if refreshing and 'cross-profile' in issue:
            return 'Upload a readable cumulative booking ZIP for the selected facility and update week.'
        return str(exc)
    if refreshing and ('cross-profile' in issue or 'explicit zip purpose' in issue):
        return 'This ZIP does not match the saved plan’s data format. Upload the cumulative update for this plan.'
    if purpose == INTERNAL_PLANNING and registration != INTERNAL_PLANNING:
        return 'This is an internal planning ZIP. Choose Create a new plan in the normal Staffing Planner.'
    if refreshing and any(word in issue for word in ('location', 'facility', 'timezone')) and (
            'match' in issue or 'facility_1' in issue):
        return 'Upload an update for this saved plan’s facility and local timezone.'
    if 'use the ' in issue and 'model with this input package' in issue:
        if registration == CURRENT_SHADOW:
            return 'Current source blocked. Upload the signed current registration shadow ZIP for this facility.'
        if registration:
            return "Upload the registration INITIAL ZIP. The legacy intake is available in Technical Evidence."
        model = SHADOW_LABEL if purpose == CURRENT_SHADOW else LABEL
        return f"Open the matching {model} intake from Help or the planner before uploading this ZIP."
    if registration == CURRENT_SHADOW:
        if purpose == 'historical_replay':
            return 'Current source blocked. Upload the signed ZIP for this facility. Open Create a new plan to replay the historical example.'
        if 'planning monday before' in issue:
            return 'Freeze the shadow forecast on its planning Monday before the first operating interval.'
        if 'public key' in issue or 'source approval' in issue or 'signature' in issue:
            return 'Current source approval could not be verified. Ask the data team for the signed ZIP for this facility and verified public key.'
    if registration:
        if 'different facility' in issue:
            return 'Choose the facility named in this ZIP. Each plan uses its own site data.'
        if 'signed data-team review' in issue or 'signed configuration first' in issue:
            return 'Import the signed approval from your data team, then upload this ZIP again.'
        if 'configuration named' in issue:
            return 'Select the approved configuration named in this ZIP or ask your data team to align the package.'
        if 'approved daily operating calendar' in issue or 'approved local timezone' in issue:
            return 'Ask the data team to match the ZIP to the approved local calendar and timezone.'
        if 'explicit zip purpose' in issue:
            return 'Upload the historical replay ZIP here. For a signed current ZIP, open the shadow intake in Technical Evidence.'
        if 'supply cumulative history' in issue:
            if refreshing:
                return 'Upload the cumulative UPDATE ZIP through the last elapsed week for the selected parent.'
            if proposed_date:
                return f'Set the planning start to {proposed_date}, the Monday in this ZIP.'
        if 'current or unfinished' in issue:
            return 'Choose a completed historical horizon for Registration-only evaluation.'
        if 'complete approved operating grid' in issue or 'requires at least' in issue:
            if facility_id == 'facility_1':
                return 'Ask the data team for complete Facility 1 operating history through the last elapsed week.'
            return 'Ask the data team for complete operating history for this facility through the last elapsed week.'
        if facility_id != 'facility_1' and any(word in issue for word in ('location_id', 'timezone', 'selected facility')):
            return 'Upload a reviewed ZIP for this facility and its local timezone.'
        if 'facility_1' in issue and any(word in issue for word in ('location', 'facility', 'timezone')):
            return 'Select Facility 1 and use the matching Facility 1 ZIP with the approved local timezone.'
        if any(word in issue for word in ('manifest', 'approved flat files', 'hashes', 'csv')):
            return 'Upload the matching registration provider ZIP. Ask the data team to rebuild it if validation still fails.'
    return recovery_message(exc)


def _error(exc, message=None):
    st.error(message or recovery_message(exc))
    with st.expander('Details for technical support'):
        st.code(str(exc))


def _clear_upload(prefix):
    st.session_state.pop(prefix+'_payload',None)
    st.session_state.pop(prefix+'_filename',None)
    st.session_state.pop(prefix+'_last_signature',None)


def _upload_changed(prefix, file_key):
    if st.session_state.get(file_key) is None:
        _clear_upload(prefix)


def _uploader(prefix,label,registration=False,*,disabled=False):
    types = ['zip'] if registration else ['csv','zip']
    limit = {'max_upload_size': 40} if registration else {}
    version = st.session_state.get(prefix+'_file_version', 0)
    file_key = prefix+'_file' + (f'_{version}' if version else '')
    upload=st.file_uploader(label,type=types,key=file_key,
                            on_change=_upload_changed,args=(prefix,file_key),disabled=disabled,**limit)
    if disabled:
        return None
    if upload is not None:
        st.session_state[prefix+'_payload']=upload.getvalue()
        st.session_state[prefix+'_filename']=upload.name
    raw=st.session_state.get(prefix+'_payload')
    if raw and upload is None:
        st.caption('Using the file retained for this facility in this session: '+st.session_state.get(prefix+'_filename','data file'))
        st.button('Clear uploaded file',key=prefix+'_clear_file',on_click=_clear_upload,args=(prefix,))
    return raw

def _show_optional_validation(context):
    tables = context.get('optional_tables') or {}
    if tables:
        names = ', '.join(name.replace('_', ' ') for name in tables)
        st.caption(f'Validated reference tables: {names}. Estimates use the staffing plan and your pay assumptions.')
    for warning in context.get('optional_warnings', []):
        st.warning(warning)


def _remember_facility_selection(key, mode, options):
    chosen = st.session_state.get(key)
    if chosen not in options:
        return
    st.session_state.setdefault('v20_form_values', {})[key] = chosen
    _scope(chosen, False, True if mode == 'historical' else CURRENT_SHADOW)
    try:
        save_facility_preference(ROOT, mode, chosen)
    except (OSError, UnicodeError):
        st.session_state['v20_facility_preference_warning'] = True


def _registration_facility_picker(key, mode, options, label):
    if key not in st.session_state:
        try:
            remembered = read_facility_preference(ROOT, mode)
        except (OSError, UnicodeError):
            remembered = None
            st.session_state['v20_facility_preference_warning'] = True
        if remembered:
            st.session_state[key] = remembered
    if key in st.session_state and st.session_state[key] not in options:
        st.session_state[key] = None
    chosen = st.selectbox('Facility', options, format_func=label, key=key,
                          on_change=_remember_facility_selection, args=(key, mode, tuple(options)))
    if st.session_state.pop('v20_facility_preference_warning', False):
        st.warning('This workspace could not retain the facility choice across restarts.')
    if chosen is None:
        st.info('Choose a facility with approved settings for this planning mode.')
    return chosen


def _configuration(demo,registration=False):
    import v20_planning as service
    configs=service.profiles()
    ids=([x for x,v in configs.items() if v.get('synthetic') or x=='facility_1'] if demo else [x for x,v in configs.items() if not v.get('synthetic')])
    options=ids+([] if demo else ['__new__'])
    historical = registration is True
    enrollments = {}
    if historical or registration == CURRENT_SHADOW:
        from facility_enrollment_ui import approved_configurations

        for site_id in HISTORICAL_SITES:
            try:
                enrollments[site_id] = approved_configurations(ROOT, site_id, current=registration == CURRENT_SHADOW)
            except (OSError, ValueError):
                enrollments[site_id] = {}
    if registration == CURRENT_SHADOW:
        options = ['facility_1'] + [site for site in HISTORICAL_SITES if site != 'facility_1' and enrollments.get(site)]
    elif historical:
        options = list(HISTORICAL_SITES)

    def facility_label(facility_id):
        if historical or registration == CURRENT_SHADOW:
            # Streamlit sends the displayed label back when restoring a widget.
            # Do not change that label when enrollment or source readiness changes.
            return HISTORICAL_SITES[facility_id].label
        return 'Configure another facility' if facility_id == '__new__' else configs[facility_id]['label']

    if historical:
        st.subheader('1. Select your facility')
    else:
        st.markdown('## Facility')
    facility_key = 'v20_facility_shadow' if registration == CURRENT_SHADOW else ('v20_facility_registration' if registration else 'v20_facility_demo' if demo else 'v20_facility_live')
    if historical or registration == CURRENT_SHADOW:
        mode = 'historical' if historical else 'shadow'
        chosen = _registration_facility_picker(facility_key, mode, options, facility_label)
        if chosen is None:
            return None, None
    else:
        chosen = st.selectbox('Facility', options, format_func=facility_label, key=facility_key)
    if (historical or registration == CURRENT_SHADOW) and chosen != 'facility_1':
        site = HISTORICAL_SITES[chosen]
        cfg = dict(id=chosen, label=site.label, timezone=site.timezone, historical_approval=site.approval)
    elif chosen=='__new__':
        st.info('Set up this facility using its provider code, timezone and approved operating rules. Facility 1 rules will not be copied.')
        label=st.text_input('Facility name',key='v20_custom_name')
        with st.expander('Provider and facility settings',expanded=True):
            code=st.text_input('Provider facility code',key='v20_custom_id',help='Use the facility code supplied with your standardized data file.')
            tz=st.text_input('Timezone',key='v20_custom_zone',placeholder='For example America/Chicago')
        cfg=dict(id=code,label=label or 'New facility',timezone=tz,settings=None,validation_status='unvalidated',approved=False,synthetic=False)
    else:cfg=dict(configs[chosen])
    prefix=_scope(cfg['id'],demo,registration)
    if historical:
        cfg['enrollments'] = enrollments.get(chosen, {})
    elif enrollments.get(chosen):
        from facility_enrollment_ui import use_configuration

        cfg = use_configuration(cfg, prefix, enrollments[chosen], allow_reference=chosen == 'facility_1')
    return cfg,prefix

def _reviewed_historical_settings(cfg, prefix):
    from product_design_v201 import date_span, facility_summary

    approval = cfg['historical_approval']
    values = dict(approval.planning_rules)
    facility_summary(values)
    st.subheader('Planning dates and options')
    start = st.date_input('Planning start (Monday)', value=None, key=prefix+'_start',
                          help='Use the Monday listed in the reviewed historical data ZIP.')
    if pd.notna(start):
        st.caption(date_span(start, pd.Timestamp(start)+pd.Timedelta(days=27)))
    q = st.radio('Staffing strategy', ['q80', 'q90', 'q95'], index=1,
                 format_func=manager_strategy_label, key=prefix+'_q')
    st.caption('Cost-efficient scheduling · Reviewed local operating rules')
    if pd.isna(start):
        return None, None, 'Choose the Monday that starts the four-week plan.'
    settings = Settings(start=str(start), quantile=q, compare_policies=False, **values)
    facility = Facility(cfg['id'], cfg['timezone'], 'historical_reference')
    try:
        settings.check()
        facility.check()
    except ValueError as error:
        return None, None, str(error)
    return settings, facility, None


def _settings(cfg,prefix,demo):
    if cfg.get('historical_approval') is not None:
        return _reviewed_historical_settings(cfg, prefix)
    values=dict(cfg.get('settings') or {})
    unknown=not values
    with st.expander('Edit facility settings',expanded=unknown):
        st.caption('Changes are planning assumptions that require management review. Other facilities need their own rules.')
        tz=st.text_input('Timezone',value=cfg.get('timezone',''),key=prefix+'_timezone',help='Filled from facility configuration. Technical support can correct this if the provider file uses another timezone.')
        cfg['timezone']=tz
        a,b=st.columns(2)
        def integer(col,label,key,low,high):
            return col.number_input(label,min_value=low,max_value=high,value=values.get(key),step=1,key=prefix+'_'+key)
        cap=integer(a,'Maximum trainers working at once','capacity',2,12)
        minimum=integer(b,'Minimum trainers while open','min_trainers',1,12)
        ratio=integer(a,'Maximum athletes per trainer','athletes_per_trainer',1,15)
        wage=b.number_input('Estimated hourly trainer cost ($)',min_value=0.,max_value=500.,value=float(values['hourly_rate']) if 'hourly_rate' in values else None,step=.5,key=prefix+'_hourly_rate',help='Modeled expense assumption; not actual payroll.')
        wo=integer(a,'Weekday opening hour','weekday_open',0,23);wc=integer(b,'Weekday closing hour','weekday_close',1,24)
        eo=integer(a,'Weekend opening hour','weekend_open',0,23);ec=integer(b,'Weekend closing hour','weekend_close',1,24)
        shift=st.selectbox('Minimum active training block (hours)',[1.,1.5,2.,3.,4.],index=[1.,1.5,2.,3.,4.].index(float(values.get('min_shift_hours',2))),key=prefix+'_shift',help='Two active hours remains the default. One active hour plus 15m prep and 15m cleanup is 1.5 paid hours; it differs from a one-hour total clock-in rule.')
        st.caption(f'{shift:g} active hours + 30 minutes paid preparation/cleanup per continuous block. Changes apply to new drafts; saved commitments retain their rules.')
        closed=st.text_area('Full-day closures — one date per line',value='\n'.join(values.get('closed_dates',())),key=prefix+'_closed',placeholder='2026-12-25')
        st.caption('Different holiday hours can be included in the optional calendar table inside your ZIP. Dates use YYYY-MM-DD.')
    approved=bool(cfg.get('approved')) or demo
    if not approved:
        approved=st.checkbox('I have confirmed this facility’s own hours, staffing and pay rules',key=prefix+'_confirmed')
        st.warning('Forecast performance for this facility is not independently validated. Current use remains a clearly labeled historical research demonstration.')
    try:today=datetime.now(ZoneInfo(cfg.get('timezone') or 'America/New_York')).date()
    except (ValueError,KeyError):today=datetime.now(ZoneInfo('America/New_York')).date()
    shadow = prefix.startswith('v20_shadow_')
    monday=today+timedelta(days=(7-today.weekday())%7 or (0 if shadow else 7))
    st.subheader('Planning dates and options')
    start=st.date_input('Start the four-week plan on',value=pd.Timestamp('2026-11-02').date() if demo else monday,key=prefix+'_start',disabled=demo)
    from product_design_v201 import date_span, facility_summary
    if pd.notna(start):
        st.caption(date_span(start,pd.Timestamp(start)+pd.Timedelta(days=27)))
    required=[cap,minimum,ratio,wage,wo,wc,eo,ec]
    if values and all(value is not None for value in required):
        facility_summary({**values, 'min_trainers': minimum, 'capacity': cap,
                          'athletes_per_trainer': ratio, 'hourly_rate': wage,
                          'weekday_open': wo, 'weekday_close': wc, 'weekend_open': eo, 'weekend_close': ec})
    q=st.radio('Staffing strategy',['q80','q90','q95'],index=1,format_func=manager_strategy_label,key=prefix+'_q')
    allow_peak=cfg['id']=='facility_1' or (demo and cfg.get('validation_status')=='synthetic_test')
    policy=st.selectbox('Scheduling approach',['Cost-efficient','Peak-ready'] if allow_peak else ['Cost-efficient'],key=prefix+'_policy')
    if pd.isna(start):return None,None,'Choose the Monday that starts the four-week plan.'
    if any(x is None for x in required):return None,None,'Enter all facility operating settings before continuing.'
    if not approved:return None,None,'Confirm the facility’s own operating rules before continuing.'
    try:
        settings=Settings(start=str(start),quantile=q,policy=policy,capacity=int(cap),min_trainers=int(minimum),athletes_per_trainer=int(ratio),hourly_rate=float(wage),min_shift_hours=float(shift),weekday_open=int(wo),weekday_close=int(wc),weekend_open=int(eo),weekend_close=int(ec),closed_dates=tuple(x.strip() for x in closed.splitlines() if x.strip()),compare_all_quantiles=True,compare_policies=allow_peak,stale_data_demo_override=demo or cfg['id']!='facility_1')
        settings.check();facility=Facility(cfg['id'],cfg['timezone'],cfg.get('validation_status','unvalidated'));facility.check()
        if not demo and cfg['id']!='facility_1':
            if st.button('Save these facility settings',key=prefix+'_save_config'):
                from dataclasses import asdict
                import v20_planning as service
                values=asdict(settings)
                for key in ['start','quantile','policy','compare_all_quantiles','compare_policies','stale_data_demo_override']:values.pop(key,None)
                service.save_profile(dict(cfg,settings=values));st.success('Saved a separate facility configuration. Forecast validation and operational acceptance remain pending.')
        return settings,facility,None
    except (ValueError,TypeError) as exc:
        return None,None,'Check facility hours, staffing limits, timezone and planning date: '+str(exc)

def _membership(prefix,prepared,retain=None):
    choices=(["Retain the prior plan’s membership basis"] if retain is not None else [])+[HISTORY,MANUAL]
    basis=st.radio('Membership basis',choices,key=prefix+'_basis')
    info=prepared.get('effective_history') if prepared else None
    if basis.startswith('Retain'):
        old=(retain.get('location_context') or {}).get('effective_membership') or {}
        count=(retain.get('location_context') or {}).get('active_members_assumption')
        if count is not None:
            st.caption(f'Retaining the prior entered forward count: {int(count):,}. Historical growth features remain unchanged.')
            return 'retain',int(count),None
        st.caption('Retaining historical membership basis; refreshed completed-month history will be used.')
        return 'retain',None,None
    if basis==MANUAL:
        count=st.number_input('Current active membership count',min_value=1,value=None,step=1,key=prefix+'_members',help='Enter the agreed count for this facility. It affects forward planning only; historical membership and growth are preserved.')
        if count is None:return 'manual',None,'Enter your current membership count or choose completed-month history.'
        st.caption(f'Effective forward membership assumption: {int(count):,} (entered by you).')
        return 'manual',int(count),None
    if info:
        st.caption(f"Effective membership basis: {int(info['count']):,} from completed-month history ({pd.Timestamp(info['source_month']):%B %Y}).")
    else:st.caption('Upload valid operating history to see the completed-month membership count and date.')
    return 'history',None,None

def _plan_identity(run):
    return run.get('workspace_plan_id') or run.get('plan_id')


def reviewed_run(run):
    if run is None:
        return None
    selected = st.session_state.get('v20_reviewed_option')
    settings = run['settings']
    saved = (settings.quantile, settings.policy)
    if not selected or selected[0] != _plan_identity(run) or selected[1] == saved:
        return run
    q, policy = selected[1]
    return dict(run, settings=replace(settings,quantile=q,policy=policy), workspace_option_preview=True)


def _review_selection(identity,key):
    st.session_state['v20_reviewed_option'] = (identity,st.session_state[key])


def review_option_picker(run, choices, label, key):
    settings = reviewed_run(run)['settings']
    selected = (settings.quantile, settings.policy)
    if key in st.session_state and st.session_state[key] != selected:
        st.session_state[key] = selected
    return st.selectbox(label, choices, index=choices.index(selected) if selected in choices else 0,
                        format_func=lambda pair: manager_strategy_label(pair[0])+' · '+pair[1], key=key,
                        on_change=_review_selection, args=(_plan_identity(run),key))


def save_preview_option(run, settings, key):
    import v20_planning as service

    context = run.get('location_context') or {}
    if context.get('purpose') == CURRENT_SHADOW:
        st.caption('Preview only. Return to the recorded staffing option before updating the frozen plan.')
        return None
    if not st.button('Save this staffing option',key=key):
        return None
    draft = dict(run,settings=settings,location_context=dict(context))
    try:
        _record_registration_build(draft)
        folder = service.save_plan(draft,demo=context.get('dataset_kind')=='synthetic')
    except (OSError,ValueError) as exc:
        _error(exc)
        return None
    _log_registration_save(draft)
    draft['workspace_plan_id'] = folder.name
    _active(draft)
    return folder


def _result(run,prefix, *, guided=False):
    from manager_plan_export import available_choices,manager_download_bytes
    from visual_design_v202 import context_line, plan_notice, render_plan_metrics

    choices = sorted(available_choices(run))
    identity = _plan_identity(run)
    key = f'{prefix}_download_choice_{identity}'
    q,p = review_option_picker(run,choices,'Staffing option to review',key)
    viewed = reviewed_run(run)
    context_line(viewed,q,p)
    render_plan_metrics(viewed,q,p)
    plan_notice(viewed,q,p)
    context = run.get('location_context') or {}
    if viewed.get('workspace_option_preview'):
        if context.get('purpose') != CURRENT_SHADOW:
            st.caption('Save this staffing option to use it as the starting point for next week.')
        if folder := save_preview_option(run,viewed['settings'],prefix+'_save_reviewed_option'):
            st.session_state[prefix+'_saved'] = folder
            st.session_state[prefix+'_option_saved'] = True
            st.rerun()
    if st.session_state.pop(prefix+'_option_saved',False):
        st.success('Staffing option saved as a separate plan.')
    if context.get('purpose') == CURRENT_SHADOW:
        from registration_shadow_workflow import issue_folder, verify_issue
        record_id = _plan_identity(run) or f"current-{pd.Timestamp(run['settings'].start).date()}"
        verify_issue(ROOT, record_id)
        frozen = (issue_folder(ROOT, record_id) / f"{q}-{p.lower()}-headcount.xlsx").read_bytes()
        workbook = manager_download_bytes(dict(viewed, saved_revision_workbook=((q,p),frozen)),q,p)
        st.caption(f"Frozen at {context.get('shadow_issued_at', 'the recorded issue time')}")
    else:
        workbook = manager_download_bytes(viewed,q,p)
    st.download_button('Download headcount schedule (Excel .xlsx)',workbook,file_name=workbook_filename(run,q,p),mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key=prefix+'_excel',type='primary')
    if guided:
        destinations = (
            ('Staffing schedule', 'Schedule Calendar', ':material/calendar_today:'),
            ('Staffing coverage', 'Booking Review', ':material/monitoring:'),
            ('Business Insights', 'Business Impact', ':material/insights:'),
        )
        for column, (label, page, icon) in zip(st.columns(len(destinations)), destinations, strict=True):
            column.button(label, key=f'{prefix}_result_{page}', icon=icon,
                          on_click=st.session_state.update, kwargs={'v2_nav': page})
        with st.expander('Compare other staffing options'):
            st.button('Compare all calculated plans', key=prefix+'_compare',
                      on_click=st.session_state.update, kwargs={'v2_nav': 'Compare Plans'})
        return
    a,b=st.columns(2)
    a.button('Review the calendar',key=prefix+'_calendar',on_click=lambda:st.session_state.update(v2_nav='Schedule Calendar'))
    b.button('Compare all calculated plans',key=prefix+'_compare',on_click=lambda:st.session_state.update(v2_nav='Compare Plans'))

def _prepare_for_profile(service, raw, settings, facility, registration):
    from practicum.registration_profile import is_registration_package, prepare_registration
    registration_input = is_registration_package(raw)
    if registration_input != bool(registration):
        choice = LABEL if registration_input else LEGACY_LABEL
        raise ValueError(f'Use the {choice} model with this input package.')
    if registration == CURRENT_SHADOW:
        from registration_shadow_workflow import trusted_key
        return prepare_registration(raw, settings, facility, expected_purpose=CURRENT_SHADOW,
                                    trusted_key=trusted_key(ROOT, facility.location_id), workspace=ROOT)
    return service.prepare_upload(raw, settings, facility, workspace=ROOT)


def open_support_intake(intake):
    st.session_state.update(v2_nav='Setup & Run', v201_help=False, v20_action='Create a new plan',
                            v20_open_only=False, v20_intake=intake)


def _leave_workspace_action():
    st.session_state.pop('v20_open_only', None)
    st.session_state.pop('v20_intake', None)
    if st.session_state.get('v20_action') == 'Try demo':
        _use_supplied_demo_files()


def _use_supplied_demo_files():
    st.session_state.update(v20_demo_kind='Supplied files', v20_facility_internal='facility_1')


def _historical_onboarding(cfg, prefix):
    from facility_enrollment_ui import import_approval, render_data_request, use_configuration
    from facility_testing_ui import render_facility_testing_defaults

    site = HISTORICAL_SITES[cfg['id']]
    enrollments = cfg['enrollments']
    reference_ready = historical_site_ready(cfg['id'])
    ready = reference_ready or bool(enrollments)
    status = st.empty()
    st.subheader('2. Configure your facility')
    if enrollments:
        cfg = use_configuration(cfg, prefix, enrollments, allow_reference=reference_ready)
        profile = cfg.get('approved_profile')
        if profile:
            staffing = profile['staffing_assumptions']
            st.caption(f"Approved settings · {staffing['min_trainers']}–{staffing['capacity']} concurrent trainers")
    elif reference_ready:
        st.caption('The approved Facility 1 reference settings are available for historical planning.')
    if not ready:
        st.caption('Open the provisional defaults to review or enter operating hours and staffing settings.')
    setup = render_facility_testing_defaults(cfg['id'], prefix)

    draft_timezone = (setup or {}).get('profile', {}).get('timezone')
    timezone = cfg.get('timezone') or draft_timezone or 'Timezone to be confirmed'
    summary = f"{site.label} · {site.studios} studios · {timezone}"
    with status.container():
        if cfg.get('approved_profile'):
            st.caption(summary + ' · Approved settings')
        elif reference_ready:
            st.caption(summary + ' · Historical evaluation ready')
        else:
            st.info(summary + ' · Concurrent trainer limit awaits approval.')
            st.warning(f'Historical evaluation pending. {site.pending or "Ask your data team to review operating history and staffing rules."}')

    render_data_request(cfg['id'], prefix, setup)
    st.subheader('4. Import facility approval')
    if cfg.get('approved_profile'):
        st.success('Facility approval verified for the selected operating configuration.')
    elif reference_ready:
        st.caption('The approved Facility 1 reference already has its operating settings. Import a signed approval to add a different configuration.')
    else:
        st.write('Upload the signed facility approval from your authorized data team. Booking history unlocks after verification.')
    if st.session_state.pop(prefix + '_approval_notice', False):
        st.success('Facility approval saved in this workspace.')
    import_approval(ROOT, cfg['id'], prefix)
    return cfg, ready


def render_workspace(header):
    import v20_planning as service

    _restore_ui()
    opening = st.session_state.get('v20_open_only', False)
    action = st.session_state.get('v20_action', 'Create a new plan')
    updating = action == 'Update an existing plan'
    title = 'Open a saved plan' if opening else 'Update an existing plan' if updating else 'Staffing Planner'
    help_text = 'Choose a saved plan and upload its updated data ZIP.' if updating and not opening else ''
    header('', title, '')
    if help_text:
        st.caption(help_text)
    action=st.radio('What would you like to do?',['Create a new plan','Update an existing plan','Try demo'],
                    horizontal=True,key='v20_action',
                    format_func=lambda name:'Open a saved plan' if opening and name=='Update an existing plan' else name,
                    on_change=_leave_workspace_action)
    if action == 'Update an existing plan':
        render_update(open_only=opening)
        _remember_ui()
        return

    demo = action == 'Try demo'
    intake = st.session_state.get('v20_intake', INTERNAL_PLANNING)
    if demo:
        from internal_planning_ui import render_internal_planning

        st.subheader('Synthetic practice')
        render_internal_planning(practice=True)
        return
    if not demo and intake == INTERNAL_PLANNING:
        from internal_planning_ui import render_internal_planning

        render_internal_planning()
        return
    if not demo:
        st.button('Back to internal planning', key='v20_choose_internal_planning',
                  on_click=open_support_intake, args=(INTERNAL_PLANNING,))
    registration = False if demo or intake == LEGACY_PROFILE else CURRENT_SHADOW if intake == CURRENT_SHADOW else True
    if demo:
        st.markdown('<span class="wp-pill">Demo data · sample plan</span>', unsafe_allow_html=True)
    elif intake == CURRENT_SHADOW:
        st.caption('Current shadow evaluation · Continue your existing staffing operations.')
    elif intake == LEGACY_PROFILE:
        st.caption('Legacy provider intake')
    else:
        st.caption('Historical evaluation · Registration workload')
    shadow = registration == CURRENT_SHADOW
    left = st.container()
    with left:
        cfg, prefix = _configuration(demo, registration)
    if cfg is None:
        _remember_ui()
        return
    historical = registration is True
    ready = True
    if historical:
        with left:
            cfg, ready = _historical_onboarding(cfg, prefix)
    if demo:
        with left:demo_action=st.radio('Practice workflow',['Create a demo plan','Update a saved demo plan'],horizontal=True,key='v20_demo_action')
        if demo_action=='Update a saved demo plan':
            render_update(cfg,True);_remember_ui();return
    with left:
        if historical:
            st.subheader('5. Upload booking history')
            st.write('Upload the complete data ZIP prepared by your data team. Keep the files inside the ZIP.')
            st.caption('Limit 40 MB compressed and 80 MB uncompressed.')
            if not ready:
                st.info('Booking history is locked until the facility approval in step 4 is verified.')
        else:
            st.markdown('## Operating history')

        raw=None
        if demo:
            try:raw=service.demo_payload(cfg['id'],update=0);st.caption('Sample history · November 2, 2026 start')
            except (OSError,ValueError,KeyError) as exc:_error(exc)
        else:
            label = ('Certified current booking data (ZIP .zip)' if shadow else
                     'Historical booking data (ZIP .zip)' if historical else 'Legacy operating history (CSV .csv or ZIP .zip)')
            if shadow:
                st.caption('Upload the approved ZIP from your data team as received.')
            raw=_uploader(prefix,label,registration,disabled=not ready)
        if not historical:
            data_feedback=st.container()
        membership_slot=st.container()
    with st.container():
        if historical:
            st.subheader('6. Review validation')
            if not raw:
                st.caption('The app checks the facility, provider mapping, calendar, complete half-hours and ZIP integrity after the approved data is uploaded.')
        if not ready:
            settings, facility, error = None, None, 'Verify the signed facility approval in step 4 to unlock booking history.'
        elif cfg.get('approved_profile'):
            from facility_enrollment_ui import approved_planning_settings

            settings, facility, error = approved_planning_settings(cfg, prefix, raw)
        else:
            settings,facility,error=_settings(cfg,prefix,demo)
        if historical:
            data_feedback=st.container()
    prepared=None
    upload_error=None
    if raw and settings:
        with data_feedback:
            try:
                if registration:
                    from practicum.registration_profile import manifest_preview

                    declared = manifest_preview(raw)
                    if declared.get('location_id') and declared['location_id'] != facility.location_id:
                        raise ValueError('This registration ZIP belongs to a different facility.')
                    if declared.get('configuration_sha256') != cfg.get('profile_config_sha256'):
                        raise ValueError('Select the approved configuration named in this ZIP.')
                prepared=_prepare_for_profile(service,raw,settings,facility,registration)
                if not registration:
                    st.caption('Data validated · '+prepared['summary'][2])
                    _show_optional_validation(prepared['context'])
                st.session_state['v24_input_evidence']={'facility_id':cfg['id'],'demo':demo,'summary':prepared['summary'],'export_cutoff':prepared['context'].get('export_cutoff')}
                if prepared['context'].get('dataset_kind')=='synthetic' and not demo:error='This is a synthetic practice file. Choose Try demo to use the bundled demonstration safely.'
                history=prepared['history'] if registration else read_and_validate_panel(prepared['panel_bytes'])[0]
                age=(pd.Timestamp(settings.start)-history.block_start_dt.max().normalize()).days
                if age<=0:error='Choose a planning Monday after the last historical observation.'
                elif age>14 and not settings.stale_data_demo_override:error='The operating history is more than two weeks old for this planning date. Ask the provider for a refreshed cumulative file; Try demo is available for practice.'
                if not registration and pd.Timestamp(prepared['effective_history']['source_month'])<pd.Timestamp(settings.start).to_period('M').to_timestamp()-pd.DateOffset(months=1) and not settings.stale_data_demo_override:error='The latest completed membership month is missing. Ask the provider to include updated history; a current count does not replace historical membership features.'
            except Exception as exc:
                upload_error=exc
                error=_upload_reason(exc,raw,registration,facility_id=cfg['id'])
    if registration:
        basis,count,merror='history',None,None
        with data_feedback:
            current_hold=render_input_evidence(settings,facility,prepared,error,shadow=shadow)
            if historical and raw and (error or current_hold):
                if upload_error is not None:
                    _error(upload_error, error)
                else:
                    st.warning(error or current_hold)
    else:
        with membership_slot:
            st.markdown('## Membership')
            basis,count,merror=_membership(prefix,prepared)
            if not demo:st.caption('Use an agreed membership definition. An entered count applies only to future planning.')
        current_hold=None
    st.subheader('7. Generate your staffing plan' if historical else 'Review and generate')
    instruction = ('Upload one registration-only ZIP to generate a plan.' if registration
                   else 'Upload one valid facility CSV or ZIP to generate a plan.')
    reason = error or merror or current_hold or (instruction if not raw else None)
    if not prepared and not reason:
        reason = 'Correct the file validation issues before generating.'
    inputs_ready = not reason
    if shadow and not reason:
        from registration_shadow_workflow import issue_choices
        issues = issue_choices(ROOT, facility_id=cfg['id'])
        if any(("--" in item.name) == bool(cfg.get('approved_profile')) for item in issues):
            reason = 'A current shadow series for this facility is already open. Use Update an existing plan.'
    if reason:
        if historical and raw:
            st.info('Resolve the validation issue in step 6 to generate a plan.')
        elif upload_error is not None:
            _error(upload_error,reason)
        elif shadow:
            st.warning(reason)
        else:
            st.info(reason)
    fingerprint=hashlib.sha256((str(settings)+str(basis)+str(count)+hashlib.sha256(raw or b'').hexdigest()).encode()).hexdigest()
    previous=st.session_state.get(prefix+'_last_signature')
    _remember_ui()
    generate_label = 'Freeze four-week shadow forecast' if shadow else ('Generate demo plan' if demo else 'Generate four-week plan')
    if st.button(generate_label,type='primary',disabled=bool(reason),key='v4_generate'):
        try:
            with st.status('Generating the four-week staffing plan…',expanded=False) as status:
                if shadow:
                    from registration_shadow_workflow import issue, issue_folder, trusted_key
                    run=service.generate(settings,raw,facility,membership_basis=basis,active_members=count,
                                         registration_purpose=CURRENT_SHADOW,trusted_key=trusted_key(ROOT, facility.location_id),workspace=ROOT)
                    _record_registration_build(run)
                    receipt=issue(run,raw)
                    folder=issue_folder(ROOT,receipt["record_id"])
                    run["location_context"]["shadow_issued_at"]=receipt["issued_at_utc"]
                else:
                    run=service.generate(settings,raw,facility,membership_basis=basis,active_members=count,workspace=ROOT)
                    _record_registration_build(run)
                    folder=service.save_plan(run,demo=demo,root=ROOT)
                _log_registration_save(run)
                status.update(label='Four-week headcount draft ready',state='complete',expanded=False)
            run['workspace_plan_id'] = folder.name
            _active(run);st.session_state[prefix+'_last_signature']=fingerprint
            st.session_state[prefix+'_saved']=folder
            st.session_state[prefix+'_created_notice']=True
            st.rerun()
        except Exception as exc:_error(exc)
    run=st.session_state.get('stage2_v2_run')
    saved=st.session_state.get(prefix+'_saved')
    matches = (run is not None and saved is not None and _plan_identity(run)==saved.name
               and previous==fingerprint and inputs_ready)
    if st.session_state.pop(prefix+'_created_notice',False) and matches:
        st.success('Shadow forecast frozen' if shadow else 'Proposed plan saved')
    if matches:
        _result(run,prefix)
    elif run is not None:
        st.info('Your saved plan is available in Overview. Generate a plan to review the current inputs here.')
        st.button('Go to Overview',key=prefix+'_saved_overview',
                  on_click=st.session_state.update,kwargs={'v2_nav':'Overview','v201_view':'Plan summary'})

def render_revision_costs(metrics, *, editable_only=False):
    """State expense direction explicitly; native delta arrows imply a benefit."""
    previous=metrics['previous_cost'];revised=metrics['revised_cost']
    left,right=st.columns(2)
    left.metric('Prior editable-week expense' if editable_only else 'Prior shared-week expense',f'${previous:,.2f}')
    right.metric('Proposed editable-week expense' if editable_only else 'Proposed shared-week expense',f'${revised:,.2f}')
    difference=revised-previous
    change=('No change in estimated expense' if abs(difference)<1e-7 else
            f'${abs(difference):,.2f} {"higher" if difference>0 else "lower"} estimated expense')
    scope='the same editable dates' if editable_only else 'the shared three weeks'
    st.caption(f'{change} across {scope}. Excludes the appended week. Modeled difference, not actual payroll savings.')


def _saved_plan_label(reference):
    from product_design_v201 import date_span
    from sequential_replanning_v101 import archived_staffing_record

    try:
        with (reference.folder / 'notes.json').open() as stream:
            note = json.load(stream)
        settings = note['settings']
        context = note.get('location_context') or {}
        first = pd.Timestamp(settings['start'])
        facility = context.get('facility_display_name') or reference.facility_id.replace('_', ' ').title()
        status = ('Internal planning recommendation' if reference.purpose == INTERNAL_PLANNING else
                  'Current shadow evaluation' if reference.purpose == CURRENT_SHADOW else
                  'Historical evaluation' if reference.purpose == REPLAY or note.get('historical_or_demo')
                  else 'Draft')
        if context.get('source_data_class') == 'synthetic':
            status = status + ' · Synthetic QA' if reference.purpose == INTERNAL_PLANNING else 'Synthetic QA'
        archive_label = 'Previous version required · ' if archived_staffing_record(context) else ''
        return (f"{facility} · {date_span(first, first + pd.Timedelta(days=27))} · "
                f"{manager_strategy_label(settings['quantile'])} · {settings['policy']} · {archive_label}"
                f"Update {(first + pd.Timedelta(days=7)):%b %d, %Y} · {status}")
    except (OSError, ValueError, KeyError, TypeError):
        return 'Saved plan with unreadable details'


def _versioned_plan_labels(options, label_for):
    labels = {option: label_for(option) for option in options}
    totals, seen = Counter(labels.values()), Counter()
    choices = {}
    for option, label in labels.items():
        seen[label] += 1
        choices[option] = f'{label} · Version {seen[label]}' if totals[label] > 1 else label
    return choices


def _choose_saved_plan(options):
    choices = _versioned_plan_labels(options, _saved_plan_label)
    state = st.session_state
    key = 'v20_saved_plan'
    queued_folder = state.pop('v20_next_saved_folder', None)
    requested = next((ref for ref in options if ref.folder == queued_folder), None)
    if state.pop('v20_pick_active_parent', False) or key not in state and 'v20_remembered_saved_plan' not in state:
        active = state.get('stage2_v2_run') or {}
        ctx = active.get('location_context') or {}
        saved_id = active.get('workspace_plan_id') or active.get('plan_id')
        selected = [ref for ref in options if ref.folder.name == saved_id
                    and ref.model_profile == profile_of(active)
                    and ref.facility_id == ctx.get('location_id', 'facility_1')
                    and (ref.purpose == INTERNAL_PLANNING) == (ctx.get('purpose') == INTERNAL_PLANNING)]
        if len(selected) == 1 and requested is None:
            requested = selected[0]
    if requested is not None or state.get(key) not in options:
        fallback = state.get('v20_remembered_saved_plan')
        state[key] = requested or (fallback if fallback in options else options[0])
    reference = st.selectbox('Saved plan', options, format_func=choices.__getitem__, key=key)
    state['v20_remembered_saved_plan'] = reference
    return reference


def _choose_demo_parent(options, prefix, label_for):
    """Keep the saved folder identity independent of the picker’s display labels."""
    state = st.session_state
    parent_key = prefix + '_selected_parent'
    unavailable_key = prefix + '_unavailable_parent'
    queued = state.pop(prefix + '_next_plan', None)
    remembered = queued if queued is not None else state.get(parent_key, options[0] if options else None)
    labels = _versioned_plan_labels(options, label_for)

    unavailable = remembered is not None and remembered not in labels
    if unavailable:
        state[parent_key] = None
        state[unavailable_key] = True
        remembered = None
    if unavailable or state.get(unavailable_key):
        st.warning('The selected practice plan is unavailable. Choose another saved practice plan.')
    elif not options:
        st.info('Create a practice plan first.')

    if not labels:
        state.pop('v20_demo_update_consent', None)
        return None

    # Streamlit transports formatted labels. Remount if their mapping changes so
    # a queued event with an old label cannot select a different saved folder.
    version = hashlib.sha256(json.dumps([(str(folder), label) for folder, label in labels.items()]).encode()).hexdigest()
    widget_key = prefix + '_plan_' + version[:12]
    if widget_key not in state or queued is not None:
        state[widget_key] = remembered
    folder = st.selectbox('Saved plan', options, index=None, placeholder='Choose a saved practice plan',
                          format_func=labels.__getitem__, key=widget_key)

    if folder in labels:
        state[parent_key] = folder
        state.pop(unavailable_key, None)
        return folder
    state[parent_key] = None
    state.pop('v20_demo_update_consent', None)
    return None


def _demo_update_confirmation(label, prefix, token, ready):
    """Remember confirmation for only the current validated draft in this session."""
    state = st.session_state
    key = prefix + '_authority_' + token[:12]
    consent_key = 'v20_demo_update_consent'
    previous = state.get(consent_key)
    if not ready or previous is None or previous[0] != token:
        state[key] = False
    elif key not in state:
        state[key] = previous[1]
    approved = st.checkbox(label, key=key, disabled=not ready)
    state[consent_key] = (token, approved) if ready else None
    return ready and approved


def _plan_details(run):

    ctx = run.get('location_context') or {}
    audit = run.get('audit') or {}
    settings = run['settings']
    with st.expander('Plan details'):
        for key, label in (('parent_plan_id', 'Parent plan'), ('root_plan_id', 'Root plan')):
            if value := audit.get(key):
                st.write(f"{label}: {value}")
        if ctx.get('configuration_version'):
            st.caption(f"{ctx['source_system']} · Configuration {ctx['configuration_version']} · {ctx['timezone']}")
        if issued := ctx.get('shadow_issued_at'):
            st.write(f"Frozen shadow issue: {issued}")
        if ctx.get('purpose') == INTERNAL_PLANNING:
            manager = ctx.get('internal_confirmation') or {}
            owner = ctx.get('data_owner_confirmation') or {}
            st.caption('Internal planning recommendation · Recorded confirmations')
            if manager:
                st.write(f"Manager confirmation by {manager['confirmed_by']} · {manager['confirmed_at']}")
            if owner:
                st.write(f"Data-owner confirmation by {owner['confirmed_by']} · Reference {owner['reference']}")
        st.caption(f"{settings.min_trainers}–{settings.capacity} trainers · max {settings.athletes_per_trainer} athletes/trainer · "
                   f"${settings.hourly_rate:g}/hour · {settings.min_shift_hours:g}-hour active shifts")


def _record_registration_build(run):
    manifest = ROOT / 'runtime_payload.json'
    if profile_of(run) == REGISTRATION_PROFILE and manifest.is_file():
        run['location_context']['application_build'] = json.loads(manifest.read_text())['application_build']


def _log_registration_save(run):
    if profile_of(run) != REGISTRATION_PROFILE:
        return
    context = run['location_context']
    evidence = {
        name: context.get(name)
        for name in ('model_profile', 'input_contract', 'load_definition', 'application_build')
    }
    print('Saved registration plan audit ' + json.dumps(evidence, sort_keys=True), flush=True)


def render_update(config=None, demo=False, *, open_only=False):
    import v20_planning as service
    from guided_workflow import card, progress
    from product_design_v201 import commitment_timeline, date_span
    from sequential_replanning_v101 import compatible_choices, select

    internal = False
    stages = ('Saved plan', 'Updated data', 'Review changes', 'Revised plan')
    summaries = {}
    if open_only:
        selection_card = st.container()
    else:
        progress_slot = st.container()
        selection_card = card('update', 1, 'Select your saved plan')
        upload_card = card('update', 2, 'Upload the updated booking ZIP')
        review_card = card('update', 3, 'Review commitments and staffing changes')
        generate_card = card('update', 4, 'Generate, save and export the revised plan')

    problem_card = selection_card
    try:
        with selection_card:
            if demo:
                cfg = config or service.profile('facility_1')
                prefix = _scope(cfg['id'], True) + '_update'
                options = service.plan_choices(cfg['id'], demo=True)
                folder = _choose_demo_parent(options, prefix, service.friendly_plan_label)
                if folder is None:
                    return
                try:
                    raw_run, _ = service.load_plan(folder, cfg['id'], demo=True)
                except (OSError, ValueError, TypeError, KeyError):
                    st.session_state.pop('v20_demo_update_consent', None)
                    st.warning('The selected practice plan could not be opened. Choose another saved practice plan.')
                    return
                pairs, _ = compatible_choices(raw_run)
                if not pairs:
                    st.session_state.pop('v20_demo_update_consent', None)
                    raise ValueError('This practice plan cannot be updated.')
                settings = raw_run['settings']
                default = (settings.quantile, settings.policy)
                pair = st.selectbox('Staffing preference', pairs, index=pairs.index(default) if default in pairs else 0,
                                    format_func=lambda pair: manager_strategy_label(pair[0])+' · '+pair[1], key=prefix+'_choice')
                old = select(raw_run, *pair)
                registration, shadow = False, False
                reference = None
            else:
                options = service.saved_plan_choices()
                if not options:
                    st.info('No saved plans in this workspace. Create a four-week plan first.')
                    return
                reference = _choose_saved_plan(options)
                folder = reference.folder
                registration = reference.model_profile == REGISTRATION_PROFILE
                shadow = reference.purpose == CURRENT_SHADOW
                internal = reference.purpose == INTERNAL_PLANNING
                mode = 'internal' if internal else 'shadow' if shadow else 'registration' if registration else 'live'
                prefix = f'v20_{mode}_{reference.facility_id}_update'
                raw_run = service.load_saved_plan(reference)
                if pd.isna(pd.Timestamp(raw_run['settings'].start)):
                    st.error('The saved plan has no planning start date. Choose another plan or ask support to review the original.')
                    return
                if open_only:
                    from demand_review_ui import saved_plan_action

                    _plan_details(raw_run)
                    saved_plan_action(reference)
                    if st.button('Open saved plan', type='primary', key=prefix+'_open'):
                        _scope(reference.facility_id, False, reference.purpose if internal or shadow else registration)
                        _active(raw_run)
                        st.session_state.update(v20_open_only=False,v2_nav='Overview',v201_view='Plan summary')
                        st.rerun()
                    return
                old = service.select_saved_option(raw_run)
                pair = (old['settings'].quantile, old['settings'].policy)
            context = old['location_context']
            summaries[1] = context.get('facility_display_name', context.get('location_id', '').replace('_', ' ').title())
            _plan_details(old)

        settings = old['settings']
        decision = pd.Timestamp(settings.start) + pd.Timedelta(days=7)
        if shadow:
            from registration_shadow_workflow import issue, issue_folder, trusted_key

            with selection_card:
                name = f"{pair[0]}-{pair[1].lower()}-headcount.xlsx"
                st.download_button('Download frozen headcount schedule (Excel .xlsx)', (folder/name).read_bytes(),
                                   file_name=workbook_filename(old,*pair), key=prefix+'_sealed_excel')

        problem_card = upload_card
        with upload_card:
            if registration and not shadow and not internal and context.get('profile_config_sha256'):
                from facility_enrollment_ui import import_approval

                with st.expander('Signed facility approval'):
                    if st.session_state.pop(prefix + "_approval_notice", False):
                        st.success("Facility approval saved in this workspace.")
                    import_approval(ROOT, reference.facility_id, prefix, weekly=True)
            if demo:
                update = (decision - pd.Timestamp('2026-11-02')).days // 7
                if update not in (1, 2):
                    st.session_state.pop('v20_demo_update_consent', None)
                    st.info('This practice series includes two updates. Create a fresh practice plan to repeat it.')
                    return
                payload = service.demo_payload(cfg['id'], update=update)
                st.caption('Practice booking data is loaded automatically.')
            else:
                label = ('Cumulative internal booking data (ZIP .zip)' if internal else
                         'Certified current booking data (ZIP .zip)' if shadow else
                         'Cumulative weekly booking data (ZIP .zip)' if registration else
                         'Updated legacy operating history (CSV .csv or ZIP .zip)')
                if shadow:
                    st.caption('Use the signed cumulative update for this shadow series.')
                payload = _uploader(prefix+'_'+folder.name, label, registration)
                if registration and not shadow:
                    st.caption(_booking_zip_hint(refreshing=True, internal=internal))
                if reference and reference.facility_id == 'facility_1' and reference.purpose == REPLAY and settings.start == '2025-04-07':
                    from practicum.registration_profile import facility_1_demo_bytes
                    original = facility_1_demo_bytes()
                    update_sample = facility_1_demo_bytes(update=True)
                    if (original is not None and update_sample is not None
                            and context.get('input_payload_sha256') == hashlib.sha256(original).hexdigest()):
                        upload_key = prefix+'_'+folder.name
                        def load_demo_update():
                            st.session_state.pop(upload_key+'_file', None)
                            version_key = upload_key+'_file_version'
                            st.session_state[version_key] = st.session_state.get(version_key, 0) + 1
                            st.session_state[upload_key+'_payload'] = update_sample
                            st.session_state[upload_key+'_filename'] = 'Updated_Data.zip'
                        st.button('Load matching Facility 1 demo update', key=upload_key+'_demo_update',
                                  on_click=load_demo_update)
            ns, facility, prepared = None, None, None
            upload_error = None
            if payload:
                try:
                    if internal:
                        prepared, ns, facility = service.revision_input(old, payload, workspace=ROOT)
                    else:
                        prepared, ns, facility = service.revision_input(
                            old, payload, **({'trusted_key': trusted_key(ROOT, reference.facility_id)} if shadow else {}))
                except Exception as exc:
                    upload_error = exc
            if prepared:
                if not registration:
                    st.caption(prepared['summary'][2])
                    _show_optional_validation(prepared['context'])
                st.session_state['v24_input_evidence']={'facility_id':prepared['context'].get('location_id', 'facility_1'),'demo':demo,'summary':prepared['summary'],'export_cutoff':prepared['context'].get('export_cutoff')}
            error = None
            if registration:
                basis,count='retain',None
                if internal:
                    from internal_planning_ui import show_validation

                    if prepared:
                        show_validation(prepared, details_label='View data details')
                else:
                    error = render_input_evidence(ns, facility, prepared, shadow=shadow, compact=True)
            if upload_error is not None:
                intake = INTERNAL_PLANNING if internal else CURRENT_SHADOW if shadow else registration
                error = _upload_reason(upload_error, payload, intake, refreshing=True,
                                       facility_id=reference.facility_id if reference else cfg['id'])
                _error(upload_error, error)
            elif error:
                st.warning(error)
            elif not payload:
                st.caption('Upload updated data for the selected plan.')
            if prepared and not error:
                summaries[2] = 'Booking data checked'

        from operational_views_v22 import revision_context

        problem_card = review_card
        chronology = revision_context(old)
        supplied_rules = None
        exception_error = None
        with review_card:
            st.markdown(f"**{date_span(decision, decision + pd.Timedelta(days=27))}**")
            commitment_timeline(chronology['rows'])
            st.caption('Choose Generate updated plan to calculate staffing automatically for the editable and added weeks.')
            weeks = old['weekly']
            shared = weeks['week_start'].ge(decision)
            previous_gap = float(weeks.loc[shared, 'uncovered_trainer_hours'].sum())
            if previous_gap > 1e-7:
                st.caption(f'The saved plan has {previous_gap:,.1f} forecast trainer-hours uncovered across the shared dates.')
            if chronology['reason']:
                st.info(chronology['reason'])
            membership_error = None
            if not registration:
                with st.expander('Saved membership assumptions'):
                    basis, count, membership_error = _membership(prefix, prepared, retain=old)
                    if membership_error:
                        st.info(membership_error)
            approved_provider_calendar = registration and not demo and (
                reference.facility_id != 'facility_1' or context.get('profile_config_sha256'))
            if prepared and (shadow or approved_provider_calendar) and prepared['exceptions']:
                from facility_testing_ui import exception_rows

                with st.expander('Special hours and closures from the ZIP'):
                    st.dataframe(exception_rows(prepared['exceptions']), hide_index=True)
            if not shadow and not approved_provider_calendar:
                from facility_testing_ui import render_calendar_exceptions

                with st.expander('Review special hours and closures'):
                    st.caption('Committed dates are locked. Use local dates for the prior week or editable weeks.')
                    protected_dates = pd.date_range(decision, periods=14).date
                    supplied_rules = render_calendar_exceptions(
                        f'{prefix}_{folder.name}_', settings.min_shift_hours,
                        protected_dates=protected_dates,
                        allowed_dates=(pd.Timestamp(settings.start).date(), (decision + pd.Timedelta(days=27)).date()),
                    )
                    if supplied_rules is None:
                        exception_error = 'Correct the special hours before generating an update.'
                # Empty versions formerly encoded as None. Keep confirmation and
                # proposal tokens unchanged when no exception is supplied.
                supplied_rules = supplied_rules or None
            parent_fingerprints = json.dumps(old.get('source_fingerprints', {}), sort_keys=True)
            rules_token = json.dumps(supplied_rules, sort_keys=True) if demo else str(supplied_rules)
            token=hashlib.sha256((str(folder)+str(pair)+hashlib.sha256(payload or b'').hexdigest()+str(basis)+str(count)+rules_token+parent_fingerprints).encode()).hexdigest()
            reason = chronology['reason'] or error or membership_error or exception_error or (
                None if payload else 'Upload updated data for the selected plan.')
            approval_label = 'I have reviewed the refreshed data, protected staffing and upcoming hours'
            if internal:
                from internal_planning_ui import manager_confirmation

                manager = manager_confirmation(prepared, prefix, (token, not reason), ready=not reason, weekly=True)
                yes = manager is not None
            elif demo:
                yes = _demo_update_confirmation(approval_label, prefix, token, ready=not reason)
            else:
                yes = st.checkbox(approval_label, key=prefix+'_authority_'+token[:12], disabled=bool(reason))
            if not reason and not yes:
                st.caption('Confirm the review to generate the update.')
            reason = reason or (None if yes else 'Confirm the review above to generate the update.')
            if not reason:
                summaries[3] = 'Commitments reviewed'
            _remember_ui()

        problem_card = generate_card
        with generate_card:
            if message := st.session_state.pop(prefix+'_saved_notice', None):
                st.success(message)
            saved_workbook = old.get('saved_revision_workbook')
            if not payload and not shadow and saved_workbook and saved_workbook[0] == pair:
                st.download_button('Download saved revision (Excel .xlsx)', saved_workbook[1],
                                   file_name=workbook_filename(old, *pair, revision=True),
                                   mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                   key=prefix + '_saved_excel')
            prior_result = st.session_state.get(prefix+'_proposed')
            current_result = not reason and prior_result is not None and prior_result[0] == token
            if st.button('Generate updated plan', type='secondary' if current_result else 'primary',
                         disabled=bool(reason), key='v101_run'):
                st.session_state.pop(prefix+'_proposed',None)
                with st.status('Updating editable weeks and preserving commitments…',expanded=False) as status:
                    revise = service.revise if demo else service.revise_saved_plan
                    selection = old if demo else reference
                    options = {'trusted_key': trusted_key(ROOT, reference.facility_id)} if shadow else {}
                    if internal:
                        from internal_planning_ui import confirmation_receipt

                        review = old['location_context']['internal_confirmation']
                        confirmed_settings = {key: review[key] for key in ('configuration_sha256', 'settings_confirmed_at')}
                        options = {'root': ROOT, 'manager_confirmation': confirmation_receipt(manager, confirmed_settings, payload)}
                    result = revise(selection, payload, membership_basis=basis, active_members=count,
                                    approved=yes, exceptions=supplied_rules, **options)
                    status.update(label='Proposed update ready for review',state='complete',expanded=False)
                st.session_state[prefix+'_proposed']=(token,result)
        saved = st.session_state.get(prefix+'_proposed')
        if reason or (saved and saved[0] != token):
            st.session_state.pop(prefix+'_proposed', None)
            return
        if not saved:
            return

        out = saved[1]
        summaries[4] = 'Ready to save or export' if not shadow else 'Ready to freeze'
        problem_card = review_card
        with review_card:
            if registration and out.get('like_date_cost'):
                cost=out['like_date_cost']
                edit=cost['editable_overlap']
                added=cost['appended_week']
                st.markdown('**Same editable dates**')
                render_revision_costs({'previous_cost':edit['retained_wages_usd'],'revised_cost':edit['revised_wages_usd']},editable_only=True)
                st.caption(f"Added week from {pd.Timestamp(added['start']):%b %d} · ${added['revised_wages_usd']:,.2f} estimated wages")
            else:
                render_revision_costs(out['metrics'])
            st.session_state['v24_revision_evidence']=out
            from chart_views_v202 import weekly_summary
            from visual_design_v202 import plan_notice, render_revision_calendar

            st.markdown('**Staffing gaps and changes**')
            plan_notice(out['run'])
            if weekly_summary(out['run']).uncovered_trainer_hours.sum() <= 1e-7:
                st.caption('No forecast staffing gaps in this revision.')
            changes=out['changes']
            changed=int(changes.headcount_change.ne(0).sum()) if 'headcount_change' in changes else 0
            st.caption(f'{changed:,} shared half-hours change. Committed headcounts stay fixed.')
            with st.expander('Preview the revised staffing schedule'):
                render_revision_calendar(out['run'])

        problem_card = generate_card
        with generate_card:
            from sequential_replanning_v101 import excel

            workbook = None if shadow else excel(out)
            if workbook is not None:
                revised_settings = out['run']['settings']
                st.download_button('Download revised headcount schedule (Excel .xlsx)', workbook,
                                   file_name=workbook_filename(out['run'], revised_settings.quantile,
                                                               revised_settings.policy, revision=True),
                                   mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                   key=prefix+'_excel')
            if st.button('Freeze weekly shadow revision' if shadow else 'Save weekly update',type='primary',key='v101_save',disabled=st.session_state.get(prefix+'_saved_token')==token):
                _record_registration_build(out['run'])
                if shadow:
                    receipt=issue(out['run'],payload,parent_id=folder.name)
                    saved_folder=issue_folder(ROOT,receipt["record_id"])
                else:
                    saved_folder=service.save_revision(out,demo=demo,parent=None if demo else reference,
                                                        **({'root': ROOT} if internal else {}))
                _log_registration_save(out['run'])
                st.session_state[prefix+'_saved_token']=token
                if demo:
                    st.session_state[prefix+'_next_plan'] = saved_folder
                else:
                    st.session_state['v20_next_saved_folder'] = saved_folder
                    _scope(reference.facility_id, False, reference.purpose if internal or shadow else registration)
                st.session_state[prefix+'_saved_notice'] = ('Updated plan saved and selected for the next update.'
                                                            if demo else 'Updated plan saved.')
                active = out['run']
                if not shadow:
                    profile_options = {'model_profile': REGISTRATION_PROFILE} if registration else {}
                    if internal:
                        profile_options.update(root=ROOT, purpose=INTERNAL_PLANNING)
                    active, _ = service.load_plan(saved_folder, active['location_context']['location_id'],
                                                  demo=demo, **profile_options)
                active['workspace_plan_id'] = saved_folder.name
                _active(active)
                st.rerun()
    except Exception as exc:
        with problem_card:
            _error(exc)
    finally:
        if not open_only:
            with progress_slot:
                progress(stages, complete=tuple(step for step in summaries if step < 4), summaries=summaries)

def render_data_review(header):
    header('DATA READINESS','Check your planning data','Review the data used by the active staffing draft. Your provider prepares the single upload.')
    run=st.session_state.get('stage2_v2_run')
    if run is None:st.info('Create or load a staffing plan in Setup & Run to review its data. Raw database-table preparation is a technical-support task.');return
    ctx = run.get('location_context') or {}
    label = ('Internal planning recommendation · Synthetic QA' if ctx.get('purpose') == INTERNAL_PLANNING
             and ctx.get('source_data_class') == 'synthetic' else
             'Internal planning recommendation' if ctx.get('purpose') == INTERNAL_PLANNING else
             'Synthetic QA' if ctx.get('source_data_class') == 'synthetic' else
             'Synthetic demonstration' if ctx.get('dataset_kind') == 'synthetic' else
             'Current shadow evaluation' if ctx.get('purpose') == CURRENT_SHADOW else
             'Historical source / proposed draft')
    st.caption(f"Facility: {ctx.get('location_id', 'unavailable')} · {label}")
    st.dataframe(run['quality'].astype(str),hide_index=True,width='stretch')
    for warning in run.get('warnings',[]):st.warning(warning)

def _commercial_evidence(path=None):
    """Optional reference evidence must fail closed without invented zero metrics."""
    try:
        info=json.loads((path or Path(__file__).parent/'assets/v20/commercial_evidence.json').read_text())
        required={'capacity':('sessions','full_pct','methodology_full_pct','weekday_peak_pct','weekday_other_pct'),
                  'acquisition':('trial_records','reported_converted','record_pct'),
                  'finance':('matching_shift_records',),
                  'membership_quality':('months_differ','months_overlap','august_original','august_revised')}
        if not isinstance(info,dict) or info.get('location_id')!='facility_1':return None
        for section,fields in required.items():
            if not isinstance(info.get(section),dict):return None
            for field in fields:
                value=info[section].get(field)
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:return None
        return info
    except (OSError,ValueError,TypeError):return None

def _evidence_context():
    context=dict((st.session_state.get('stage2_v2_run') or {}).get('location_context') or {})
    scope=st.session_state.get('v20_scope')
    if not context and scope:
        context = {'location_id': scope[1]}
    return context

def render_commercial():
    st.subheader('Historical business intelligence')
    if not historical_reference_context(_evidence_context()):
        st.info('Open an accepted Facility 1 historical plan to view its historical business evidence.')
        return
    info=_commercial_evidence()
    if info is None:st.info('Optional historical business evidence is unavailable; staffing remains fully available.');return
    st.caption('Historical reference. These figures do not describe the active plan.')
    c=info['capacity'];a,b=st.columns(2);a.metric('Reported sessions booked at capacity',f"{c['full_pct']:.2f}%");b.metric('Methodology-candidate sessions at capacity',f"{c['methodology_full_pct']:.2f}%")
    st.caption(f"{c['sessions']:,} historical session records after key/numeric checks. Methodology candidates: {c['weekday_peak_pct']:.2f}% at weekday 4–7 PM versus {c['weekday_other_pct']:.2f}% at other weekday times. Categories and reported capacity definitions remain provisional; full sessions do not establish lost bookings or trainer shortages.")
    with st.expander('Acquisition and credits'):
        engagement=info.get('engagement') or {}
        checked=engagement.get('checked_in_registration_rows') if isinstance(engagement,dict) else None
        if isinstance(checked,int) and not isinstance(checked,bool) and checked>=0:
            st.metric('Historical checked-in registration records',f"{checked:,}")
            st.caption('Registration rows may differ from unique visits or subscriptions.')
        st.caption('Cumulative credit snapshots do not measure monthly utilization. Staff assignments do not certify instruction.')
        a=info['acquisition'];st.write(f"{a['reported_converted']:,} reported conversions among {a['trial_records']:,} trial-report records ({a['record_pct']:.2f}%). Repeated trials and selection limit interpretation; this is not a distinct-member conversion probability.")
        st.caption('Credit balances describe current or accumulated snapshots. Monthly utilization requires dated credit movements.')
    with st.expander('Compensation and source quality'):
        st.write(f"{info['finance']['matching_shift_records']:,} unique shift records reconcile across overlapping source pay reports. Membership-specific compensation, employer expense and actual savings remain unverified. Do not add overlapping reports or allocate whole mixed-duty shifts.")
        quality=info['membership_quality']
        st.caption(f"{quality['months_differ']:,} of {quality['months_overlap']:,} historical monthly membership totals differ between source vintages; August reports {quality['august_original']:,} versus {quality['august_revised']:,}. Neither is established as authoritative. No consistent forecasting improvement justified replacing production history.")
    st.caption('Use this historical reference to review service capacity and request approved data definitions.')

def render_build_info():
    with st.expander('Help and technical information'):
        names=['workforce_planner.py','v20_workspace.py','v20_planning.py','product_design_v201.py','visual_design_v202.py','chart_views_v202.py','frontend_runtime_v202.py','manager_finance_panel.py','financial_decisions_v203.py','financial_ui_v203.py','operational_views_v22.py','technical_evidence_v24.py','styles.css','manager_plan_export.py','manager_download_preview.py','sequential_replanning_v101.py','workbook_design_v24.py','gm_guidance_v18.py','../src/practicum/stage2_engine.py','../src/practicum/location_planning.py']
        digest=hashlib.sha256(b''.join((Path(__file__).parent/n).read_bytes() for n in names)).hexdigest()[:12]
        manifest=ROOT/'runtime_payload.json'
        build=json.loads(manifest.read_text()).get('application_build') if manifest.is_file() else None
        if isinstance(build,str) and build.strip():
            st.caption('Application build: '+build)
        else:
            st.caption('Application build: V25 · '+digest)
        st.write('Create or update in Staffing Planner; review Staffing Schedule; download Excel. Provider acceptance, manager approval and hosting remain separate requirements.')
        with st.expander('Runtime details for support'):
            import sys
            st.code('Python: '+sys.executable+'\nEntry point: '+str(ROOT/'app/workforce_planner.py'))
