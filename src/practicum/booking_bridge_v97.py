"""Guarded five-export -> candidate 30-minute operating frame.

Never changes original data, historical models, prior schedules or app files.
CANDIDATE status still requires operating/service-type and workforce validation.
"""
from __future__ import annotations
from pathlib import Path
from contextlib import ExitStack
from unittest.mock import patch
from datetime import datetime, timezone
import hashlib
import json

import pandas as pd

MANDATORY_MEMBERSHIP = ('location', 'month', 'active_members',
                        'membership_change_1m', 'membership_change_3m',
                        'membership_change_6m')
MANDATORY_STAFFING = ('shift_date', 'hour', 'minute',
                      'all_shift_capacity', 'staff_only_capacity')


def _safe_path(root: Path, relative: str) -> Path:
    return root / relative


def sha256(path: Path):
    h=hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def evaluate_inputs(root: Path, session_file: Path, through: str,
                    start: str='2025-01-01', membership_file: Path|None=None,
                    staffing_file: Path|None=None):
    """Read input evidence and return (blockers, DataFrames), never alter files."""
    start_ts=pd.Timestamp(start).normalize()
    end_ts=pd.Timestamp(through).normalize()
    if end_ts < start_ts:
        raise ValueError('Historical end is earlier than historical start.')
    if end_ts >= pd.Timestamp.now().normalize():
        raise ValueError('Cannot use a current or future date as completed history.')
    members_path=membership_file or _safe_path(root,'data/interim/integration/monthly_membership_demand_panel.csv')
    staff_path=staffing_file or _safe_path(root,'data/interim/integration/facility_1_provisional_staffed_slot_calendar_2025_2026.csv')
    blockers=[]
    if not session_file.is_file():
        raise ValueError('Validated session-load CSV not found.')
    session=pd.read_csv(session_file,parse_dates=['block_start_dt','slot_date'])
    needed={'block_start_dt','slot_date','core_registrations_load'}
    if not needed.issubset(session.columns) or session.empty:
        raise ValueError('Validated session-load file lacks necessary historical columns/rows.')
    stamps=session['block_start_dt']
    if stamps.isna().any() or stamps.duplicated().any() or (stamps.dt.minute%30!=0).any():
        raise ValueError('Invalid or duplicate half-hour session records.')
    if (stamps < start_ts).any() or (stamps >= end_ts+pd.Timedelta(days=1)).any():
        raise ValueError('Session-load dates outside supported historical period.')
    if not members_path.is_file():
        blockers.append('Membership history is missing. Supply a verified complete monthly membership panel.')
        members=None
    else:
        members=pd.read_csv(members_path)
        if not set(MANDATORY_MEMBERSHIP).issubset(members.columns):
            blockers.append('Membership history lacks required columns: ' + ', '.join(sorted(set(MANDATORY_MEMBERSHIP)-set(members.columns))))
        else:
            west=members.loc[members['location'].astype(str).str.casefold().eq('facility_1')].copy()
            west['month']=pd.to_datetime(west['month'],errors='coerce').dt.to_period('M').dt.to_timestamp()
            required_months=pd.date_range(start_ts.to_period('M').to_timestamp(),end_ts.to_period('M').to_timestamp(),freq='MS')
            if west.empty or west['month'].isna().any() or west['month'].duplicated().any():
                blockers.append('Membership months are missing, invalid or duplicated.')
            else:
                missing=required_months.difference(pd.DatetimeIndex(west['month']))
                if len(missing):
                    blockers.append('Missing verified membership months: ' + ', '.join(missing.strftime('%Y-%m')))
                for col in MANDATORY_MEMBERSHIP[2:]:
                    vals=pd.to_numeric(west[col],errors='coerce')
                    missing_vals=west['month'].isin(required_months) & vals.isna()
                    if missing_vals.any():
                        blockers.append(f'Membership feature {col} is missing in {int(missing_vals.sum())} required month(s).')
                    if col=='active_members' and (vals < 0).any():
                        blockers.append('Negative membership counts found.')
    if not staff_path.is_file():
        blockers.append('Historical staffed-slot calendar is missing. Supply reconciled staffing evidence.')
        staffing=None
    else:
        staffing=pd.read_csv(staff_path)
        if not set(MANDATORY_STAFFING).issubset(staffing.columns):
            blockers.append('Historical staffing data lacks required columns.')
        else:
            staff_dates=pd.to_datetime(staffing['shift_date'].astype(str).str[:10],errors='coerce')
            if staff_dates.isna().any():
                blockers.append('Historical staffing records contain invalid dates.')
            elif staff_dates.max().normalize() < end_ts:
                blockers.append(f'Staffing evidence ends {staff_dates.max():%Y-%m-%d}; bookings continue through {end_ts:%Y-%m-%d}.')
            numeric_columns=['hour','minute','all_shift_capacity','staff_only_capacity']
            for col in numeric_columns:
                if pd.to_numeric(staffing[col],errors='coerce').isna().any():
                    blockers.append(f'Invalid staffing evidence in {col}.')
            if not blockers and staffing.duplicated(subset=['shift_date','hour','minute']).any():
                blockers.append('Historical staffing evidence has duplicate date/time slots.')
    return blockers, (session,members,staffing,members_path,staff_path)


def prepare(root: Path, session_file: Path, through: str, start: str='2025-01-01',
            membership_file: Path|None=None, staffing_file: Path|None=None,
            parent_output:Path|None=None):
    """Always preserve an audit report; create candidate only after required data gates.

    This is a structural/temporal gate, not a claim of independent business approval.
    """
    from practicum import build_backtest_panel as bp
    from practicum import build_operating_frame as op
    from practicum.stage2_engine import read_and_validate_panel
    root=Path(root).resolve()
    session_file=Path(session_file).resolve()
    if membership_file:
        membership_file=Path(membership_file).resolve()
    if staffing_file:
        staffing_file=Path(staffing_file).resolve()
    blockers, (session,members,staffing,members_path,staff_path)=evaluate_inputs(
        root,session_file,through,start,membership_file,staffing_file)
    base=parent_output or root/'outputs/pipeline_refresh/bridge_runs'
    base.mkdir(parents=True,exist_ok=True)
    folder=base / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(exist_ok=False)
    report={
        'status':'BLOCKED_INCOMPLETE_EVIDENCE' if blockers else 'CANDIDATE_REQUIRES_BUSINESS_APPROVAL',
        'history_start':str(pd.Timestamp(start).date()), 'history_end':str(pd.Timestamp(through).date()),
        'source_rows':int(len(session)),
        'blockers':blockers,
        'provisional_conditions':[
            'Training service classification, self-guided capacity, and concurrent trainer-sharing rules require managerial confirmation.',
            'Observed bookings cannot identify unrecorded lost demand.',
            'Staffing calendar is provisional evidence, not independently audited employee clock hours.',
            'Validate forecast calibration and worker assignments before live scheduling.',
        ],
        'sources':{'session_load_sha256':sha256(session_file),
                   'membership_sha256':sha256(members_path) if members_path.exists() else None,
                   'staffing_sha256':sha256(staff_path) if staff_path.exists() else None},
        'raw_customer_rows_saved':False,
        'original_models_or_schedules_modified':False,
    }
    if not blockers:
        first=pd.Timestamp(start).normalize()
        last=pd.Timestamp(through).normalize()+pd.Timedelta(hours=23,minutes=30)
        # Reuse the EXACT established transformations; do not fake booked or available zero-load slots.
        with ExitStack() as stack:
            stack.enter_context(patch.object(bp,'ANALYSIS_START',first))
            stack.enter_context(patch.object(bp,'ANALYSIS_END',last))
            members_copy=members.copy()
            members_copy['month']=pd.to_datetime(members_copy['month'], errors='coerce').dt.to_period('M').dt.to_timestamp()
            if members_copy['month'].isna().any():
                raise ValueError('Membership records have invalid month dates.')
            stack.enter_context(patch.object(bp,'load_inputs',return_value=(session.copy(),members_copy)))
            dense=bp.build_panel()
        if dense['active_members'].isna().any():
            report['blockers'].append('Membership inputs did not match every historical calendar interval.')
        else:
            with patch.object(op,'load_inputs',return_value=(dense,staffing.copy())):
                _, frame=op.build_operating_frame()
            if frame.empty:
                report['blockers'].append('No historical periods with validated operating evidence.')
            else:
                try:
                    checked,_=read_and_validate_panel(frame.to_csv(index=False).encode())
                    if checked['block_start_dt'].min()<first or checked['block_start_dt'].max()>last:
                        raise ValueError('Historical dates outside requested window.')
                    if checked['block_start_dt'].duplicated().any():
                        raise ValueError('Duplicate operating observations.')
                    if checked[['active_members','membership_change_1m','membership_change_3m','membership_change_6m']].isna().any().any():
                        raise ValueError('Membership features are incomplete in model observation rows.')
                    path=folder/'candidate_operating_frame_30min.csv'
                    frame.to_csv(path,index=False)
                    report.update({'candidate_file':path.name,'candidate_rows':int(len(frame)),
                                   'latest_observation':str(checked['block_start_dt'].max()),
                                   'dense_rows':int(len(dense))})
                except (ValueError, KeyError) as exc:
                    report['blockers'].append('Operating-frame structural check failed: '+str(exc))
    if report['blockers']:
        report['status']='BLOCKED_INCOMPLETE_EVIDENCE'
    (folder/'readiness.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print('\n=== BOOKING TO FORECAST HISTORY CHECK ===')
    print('Status:',report['status'])
    print('Booking load rows:',len(session))
    if report.get('candidate_rows'):
        print('Prepared history rows:',report['candidate_rows'])
        print('Candidate:',folder/report['candidate_file'])
    if report['blockers']:
        for blocker in report['blockers']:
            print('NEEDS DATA:',blocker)
    print('Readiness report:',folder/'readiness.json')
    print('No models, forecasts or previously saved plans modified.')
    return folder,report
