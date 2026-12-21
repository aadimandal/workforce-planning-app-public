"""Optional manager workflow for turning validated booking history into a gated candidate."""
from __future__ import annotations
from pathlib import Path
import hashlib
import json

import streamlit as st

from practicum.booking_bridge_v97 import prepare


def _fingerprint(snapshot, files):
    names=sorted((role, record['sha256']) for role,record in files.items())
    return hashlib.sha256(json.dumps([snapshot,names]).encode()).hexdigest()


def render_bridge(root, snapshot, files):
    """Render only after five raw uploads have passed existing V7 validation."""
    fp=_fingerprint(snapshot,files)
    last=st.session_state.get('wp_v97_prepared_upload')
    if not isinstance(last,dict) or last.get('fingerprint') != fp:
        return
    folder=Path(last['folder'])
    manifest=folder/'manifest.json'
    source=folder/'historical_session_load_30min.csv'
    if not source.is_file() or not manifest.is_file():
        return
    try:
        meta=json.loads(manifest.read_text(encoding='utf-8'))
        if meta.get('status')!='SESSION_LOAD_ONLY_NOT_MODEL_READY':
            st.warning('Clean booking report is not in the expected format.')
            return
    except (OSError, ValueError):
        st.warning('Booking preparation report could not be read.')
        return
    st.markdown('**Forecast input check**')
    if st.button('Check forecast-data readiness',key='v97_prepare_candidate'):
        st.session_state.pop('v97_business_approval', None)
        try:
            with st.spinner('Checking historical membership and staffing records...'):
                result_folder, report=prepare(root,source,meta['history_end'],meta['history_start'])
            st.session_state['wp_v97_latest_candidate']={
                'input_fingerprint':fp,
                'folder':str(result_folder),
                'report':report,
            }
        except (ValueError,KeyError,OSError) as exc:
            st.error('Could not complete the forecast-data check: '+str(exc))
            return

    result=st.session_state.get('wp_v97_latest_candidate')
    if not isinstance(result,dict) or result.get('input_fingerprint')!=fp:
        return
    report=result['report']
    candidate_dir=Path(result['folder'])
    if report['status']!='CANDIDATE_REQUIRES_BUSINESS_APPROVAL':
        blockers=report.get('blockers',[])
        st.info('Bookings were prepared, but the forecast cannot be updated from them yet.')
        for reason in blockers[:6]:
            st.caption('• '+reason)
        return
    file=candidate_dir/report.get('candidate_file','')
    if not file.is_file():
        st.warning('Prepared historical file is missing. Please rerun the check.')
        return
    st.success(f'Prepared history available: {int(report["candidate_rows"]):,} rows.')
    raw=file.read_bytes()
    st.download_button('Download prepared history (CSV .csv)', raw,
                       file_name='prepared_historical_operating_frame.csv',
                       mime='text/csv', key='v97_download_candidate')
    st.caption('This dataset passed structural checks. Service rules and operating evidence still require business approval.')
    approved=st.checkbox('I have verified the session-service rules and operating evidence for these dates.',
                         key='v97_business_approval')
    existing=st.session_state.get('v2_frame')
    if existing is not None:
        st.caption('Remove the currently selected prepared CSV above before applying this one.')
    if st.button('Use for next staffing forecast', key='v97_use_candidate',
                 disabled=(not approved or existing is not None)):
        if len(raw)>25_000_000:
            st.error('The prepared CSV exceeds the application upload cache limit. Download it and upload it manually above.')
            return
        from planning_ui_state import UPLOAD_KEY
        st.session_state.setdefault(UPLOAD_KEY,{})['v2_frame']={
            'name':'prepared_historical_operating_frame.csv',
            'content':raw,
        }
        st.session_state.pop('v4_preflight',None)
        st.success('Prepared history selected. Check readiness again, then generate a new draft plan.')
        st.rerun()
