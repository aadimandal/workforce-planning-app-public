"""Non-destructive raw booking -> historical 30-minute session-load refresh.

Preserves the established transformation implemented by build_session_load.py.
Does NOT silently create a model-ready operating frame or convert future bookings
into forecast demand: operating evidence and membership must be refreshed separately.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from practicum import build_session_load as legacy

ROOT = Path(__file__).resolve().parents[2]
ROLES = {
    'sessions': ('bookings', 'session_dim'),
    'registrations': ('bookings', 'registration_fact'),
    'attendance': ('bookings', 'attendance_dim'),
    'dates': ('lookups', 'date_dim'),
    'times': ('lookups', 'time_dim'),
}


def locate_sources(raw: Path, snapshot: str | None):
    available = {}
    for role, (subdir, prefix) in ROLES.items():
        paths = {}
        for p in (raw / subdir).glob(f'{prefix}__*.csv'):
            suffix = re.fullmatch(r'\d{4}-\d{2}-\d{2}', p.stem.split('__')[-1])
            if suffix:
                paths[suffix.group(0)] = p
        available[role] = paths
    complete = set.intersection(*(set(x) for x in available.values()))
    if snapshot is None:
        if not complete:
            raise ValueError('No complete same-snapshot booking/dimension export found. Supply five matching CSVs.')
        snapshot = max(complete)
    if snapshot not in complete:
        missing = [k for k, v in available.items() if snapshot not in v]
        raise ValueError(f'Snapshot {snapshot} is incomplete; missing sources: {missing}')
    return snapshot, {role: files[snapshot] for role, files in available.items()}


def refresh(root: Path = ROOT, snapshot: str | None = None,
            through: str | None = None, from_date: str = '2025-01-01'):
    snapshot, paths = locate_sources(root / 'data/raw', snapshot)
    first = pd.Timestamp(from_date).normalize()
    snapshot_day = pd.Timestamp(snapshot)
    # The snapshot day can contain unfinished attendance/bookings, so stop
    # before it by default; users can explicitly select an earlier cutoff.
    last = pd.Timestamp(through).normalize() if through else snapshot_day - pd.Timedelta(days=1)
    if not first < last:
        raise ValueError('Historical analysis window must include more than one day.')
    if last >= snapshot_day:
        raise ValueError('Historical refresh must finish before the export snapshot date.')
    membership_path = root / 'data/interim/facility_1/monthly_active_members.csv'
    if not membership_path.exists():
        raise ValueError(f'Missing Facility 1 customer-account mapping: {membership_path}')

    sources = (
        pd.read_csv(paths['sessions'], dtype=str),
        pd.read_csv(paths['registrations'], dtype=str,
                    usecols=['Registration ID', 'Customer ID', 'Session ID', 'Attendance ID']),
        pd.read_csv(paths['attendance'], dtype=str,
                    usecols=['Attendance ID', 'Attendance Status']),
        pd.read_csv(paths['dates'], dtype=str),
        pd.read_csv(paths['times'], dtype=str),
        pd.read_csv(membership_path, dtype=str, usecols=['customer_id']),
    )
    session_rows, registrations = sources[:2]
    if session_rows['Session ID'].astype(str).duplicated().any():
        raise ValueError('Duplicate Session ID in raw export; manual reconciliation required.')
    if registrations['Registration ID'].astype(str).duplicated().any():
        raise ValueError('Duplicate Registration ID in raw export; manual reconciliation required.')
    with patch.object(legacy, 'load_sources', return_value=sources), \
         patch.object(legacy, 'ANALYSIS_START', first), \
         patch.object(legacy, 'ANALYSIS_END', last):
        sessions = legacy.build_session_table()
        if sessions.empty:
            raise ValueError('No historical Facility 1 sessions in this export/date window.')
        loads_15 = legacy.expand_to_intervals(sessions)
        loads_30 = legacy.build_30_minute_view(loads_15)

    if loads_30['block_start_dt'].duplicated().any():
        raise ValueError('Duplicate output half-hour timestamps.')
    if (loads_30[['core_registrations_load', 'long_registrations_load']] < 0).any().any():
        raise ValueError('Negative booking load in output.')
    if (loads_30['block_start_dt'].dt.minute % 30 != 0).any():
        raise ValueError('Misaligned half-hour timestamps.')
    if last >= pd.Timestamp.today().normalize():
        raise ValueError('Historical end must be before the current day.')

    # Versioned and isolated, never overwrite a previous run or legacy model source.
    tag = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    output = root / 'outputs/pipeline_refresh' / f'{snapshot}_through_{last:%Y-%m-%d}_{tag}'
    output.mkdir(parents=True, exist_ok=False)
    loads_30.to_csv(output / 'historical_session_load_30min.csv', index=False)
    summary = {
        'status': 'SESSION_LOAD_ONLY_NOT_MODEL_READY',
        'snapshot': snapshot,
        'history_start': str(first.date()),
        'history_end': str(last.date()),
        'unique_sessions': int(sessions['session_id_norm'].nunique()),
        'core_sessions': int(sessions['is_core_short_format'].sum()),
        'long_sessions': int(sessions['is_long_format'].sum()),
        'thirty_minute_load_rows': int(len(loads_30)),
        'latest_load_slot': str(loads_30['block_start_dt'].max()),
        'source_filenames': {role: p.name for role, p in paths.items()},
        'method': 'Existing project transformation: 15min setup/cleanup buffers; 15min concurrent aggregation; 30min maximum of two 15min slots',
        'not_yet_done': [
            'Confirm session status and cancellations with the business',
            'Refresh current membership states and staffing/operating evidence',
            'Rebuild validated model-ready historical operating frame',
            'Retrain and backtest forecasts using historical cutoffs',
            'Keep future reservation load separate until staffing rules are verified',
        ],
    }
    (output / 'manifest.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    return output, summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--snapshot', help='YYYY-MM-DD, latest complete common snapshot by default')
    p.add_argument('--through', help='YYYY-MM-DD historical cutoff; defaults day before snapshot')
    p.add_argument('--from-date', default='2025-01-01')
    args = p.parse_args()
    output, summary = refresh(args.root, args.snapshot, args.through, args.from_date)
    print('\n=== RAW BOOKING REFRESH: SESSION LOAD ONLY ===')
    for key, value in summary.items():
        if key not in ('not_yet_done', 'source_filenames'):
            print(f'{key}: {value}')
    print('Isolated output:', output)
    print('IMPORTANT: Not a model-ready operating frame. Existing forecasts/results unchanged.')


if __name__ == '__main__':
    main()
