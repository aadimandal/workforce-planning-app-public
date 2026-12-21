"""Calendar and as-of validation around the existing forecasting engine."""
from dataclasses import replace
from io import BytesIO
import math
import hashlib

import numpy as np
import pandas as pd

HISTORY_VALUES=('core_registrations_load','active_members','membership_change_1m',
                'membership_change_3m','membership_change_6m')


def history_digest(history, cutoff):
    """Hash normalized model inputs without placing client records in metadata."""
    frame=history.loc[history.block_start_dt<pd.Timestamp(cutoff),['block_start_dt',*HISTORY_VALUES]].copy()
    frame=frame.sort_values('block_start_dt').reset_index(drop=True)
    for col in HISTORY_VALUES:frame[col]=frame[col].astype(float)
    return hashlib.sha256(frame.to_csv(index=False,float_format='%.12g',date_format='%Y-%m-%d %H:%M:%S').encode()).hexdigest()


def knowledge_snapshot(history,cutoff,asof=None,protected_end=None):
    """Freeze observed demand and only membership months completed at the origin."""
    origin=pd.Timestamp(cutoff);known_at=min(pd.Timestamp(asof) if asof is not None else origin,origin)
    end=min(pd.Timestamp(protected_end) if protected_end is not None else history.block_start_dt.max()+pd.Timedelta(minutes=30),origin)
    if end>known_at:raise ValueError('Observed history extends beyond its knowledge cutoff.')
    month=known_at.to_period('M').to_timestamp()
    past=history[history.block_start_dt<end].sort_values('block_start_dt').copy()
    target=past[['block_start_dt','core_registrations_load']].copy()
    target['core_registrations_load']=target.core_registrations_load.astype(float)
    observed=hashlib.sha256(target.to_csv(index=False,float_format='%.12g',date_format='%Y-%m-%d %H:%M:%S').encode()).hexdigest()
    known=past[past.block_start_dt.dt.to_period('M').dt.to_timestamp()<month]
    return dict(schema_version=2,planning_origin=str(origin),knowledge_asof=str(known_at),end_exclusive=str(end),known_membership_before=str(month),
        observed_sha256=observed,known_membership_sha256=history_digest(known,end))


def registration_history_digest(history, cutoff):
    """Hash only the observed workload used by the registration model."""
    fields = ["block_start_dt", "core_registrations_load"]
    frame = history.loc[history.block_start_dt < pd.Timestamp(cutoff), fields].sort_values("block_start_dt")
    frame = frame.astype({"core_registrations_load": float})
    encoded = frame.to_csv(index=False, float_format="%.17g", date_format="%Y-%m-%d %H:%M:%S")
    return hashlib.sha256(encoded.encode()).hexdigest()


def registration_knowledge_snapshot(history, cutoff, asof=None, protected_end=None):
    """Freeze observed time and demand boundaries without membership placeholders."""
    origin = pd.Timestamp(cutoff)
    known_at = min(pd.Timestamp(asof) if asof is not None else origin, origin)
    last_complete = history.block_start_dt.max() + pd.Timedelta(minutes=30)
    end = min(pd.Timestamp(protected_end) if protected_end is not None else last_complete, origin)
    if end > known_at:
        raise ValueError("Observed history extends beyond its knowledge cutoff.")
    return {
        "schema_version": 3,
        "data_scope": "registration_workload_only",
        "planning_origin": str(origin),
        "knowledge_asof": str(known_at),
        "end_exclusive": str(end),
        "observed_sha256": registration_history_digest(history, end),
    }


def normalize_exceptions(exceptions=None):
    """date -> {closed: True} or {open: HH:MM, close: HH:MM}."""
    out = {}
    for value, rule in (exceptions or {}).items():
        day = pd.Timestamp(value)
        if pd.isna(day):
            raise ValueError('Enter a date for each holiday exception.')
        if day.tzinfo is not None or day != day.normalize():
            raise ValueError('Exception dates must be local calendar dates.')
        if str(day.date()) in out:
            raise ValueError('Duplicate exception dates after normalization.')
        if not isinstance(rule, dict) or set(rule) - {'closed', 'open', 'close'}:
            raise ValueError('An exception needs closed, or open and close.')
        if rule.get('closed') is True:
            if 'open' in rule or 'close' in rule:
                raise ValueError('Closed dates cannot also have opening hours.')
            out[str(day.date())] = {'closed': True}
            continue
        def minute(x):
            try:
                h, m = map(int, str(x).split(':'))
            except (ValueError, TypeError):
                raise ValueError('Exception hours must use HH:MM.') from None
            if not (0 <= h <= 24 and m in (0, 30) and (h < 24 or m == 0)):
                raise ValueError('Exception hours must be half-hours within 00:00–24:00.')
            return h * 60 + m
        a, b = minute(rule.get('open')), minute(rule.get('close'))
        if a >= b:
            raise ValueError('Exception closing time must follow opening time.')
        out[str(day.date())] = {'open': f'{a//60:02}:{a%60:02}', 'close': f'{b//60:02}:{b%60:02}'}
    return out


def exceptions_from_csv(raw):
    frame = pd.read_csv(BytesIO(raw), dtype=str).fillna('')
    if not {'date', 'closed', 'open', 'close'}.issubset(frame):
        raise ValueError('Exception CSV requires date, closed, open, close.')
    if frame.date.duplicated().any():
        raise ValueError('Use one exception per date.')
    rules = {}
    for row in frame.itertuples(index=False):
        if row.closed.lower() not in ('true', 'false', '1', '0', ''):
            raise ValueError('closed must be true or false.')
        rules[row.date] = {'closed': True} if row.closed.lower() in ('true', '1') else {'open': row.open, 'close': row.close}
    return normalize_exceptions(rules)


def operating_slots(settings, start=None, days=28, exceptions=None):
    rules = normalize_exceptions(exceptions)
    closed = {str(pd.Timestamp(x).date()) for x in settings.closed_dates}
    slots = []
    for day in pd.date_range(start or settings.start, periods=days):
        key = str(day.date())
        rule = rules.get(key)
        if rule and rule.get('closed') or rule is None and key in closed:
            continue
        if rule:
            a, b = [int(x[:2])*60+int(x[3:]) for x in (rule['open'], rule['close'])]
        else:
            a, b = (settings.weekday_open*60, settings.weekday_close*60) if day.dayofweek < 5 else (settings.weekend_open*60, settings.weekend_close*60)
        if (b-a)/60 < settings.min_shift_hours:
            raise ValueError(f'Operating window on {key} is shorter than the minimum shift.')
        slots.extend(day+pd.Timedelta(minutes=i) for i in range(a, b, 30))
    return pd.DatetimeIndex(slots)


def validate_refreshed_history(history, old, decision, exceptions=None, *, registration_only=False):
    """Require every elapsed operating interval; never impute absent bookings."""
    start = pd.Timestamp(old['settings'].start)
    stamps = pd.DatetimeIndex(history.block_start_dt)
    history_values = ("core_registrations_load",) if registration_only else HISTORY_VALUES
    if registration_only and history.core_registrations_load.isna().any():
        raise ValueError("Refreshed registration history requires supported workload in every supplied interval.")
    for col in history_values:
        values=history[col].dropna().to_numpy(dtype=float)
        if not np.isfinite(values).all():
            raise ValueError(f'History contains nonfinite values in {col}.')
    if stamps.tz is not None or stamps.max() >= decision:
        raise ValueError('History must contain only local observations before update Monday.')
    previous=old.get('audit',{}).get('history_snapshot')
    knowledge=old.get('audit',{}).get('knowledge_snapshot')
    if registration_only and not knowledge:
        raise ValueError("Saved registration-only plan is missing its observed-history snapshot. Preserve the plan and create a reviewed baseline.")
    if knowledge:
        expected_version = 3 if registration_only else 2
        if knowledge.get('schema_version')!=expected_version:raise ValueError('Unsupported knowledge-snapshot version; preserve this plan and create a reviewed baseline.')
        quality=old.get('quality',pd.DataFrame());facts=dict(zip(quality['check'],quality['value'])) if {'check','value'}.issubset(quality) else {}
        if facts.get('Last historical observation'):
            original_end=min(pd.Timestamp(facts['Last historical observation'])+pd.Timedelta(minutes=30),pd.Timestamp(old['settings'].start))
            if pd.Timestamp(knowledge['end_exclusive'])!=original_end:raise ValueError('Saved observation boundary does not match its source quality evidence.')
        snapshot = registration_knowledge_snapshot if registration_only else knowledge_snapshot
        expected=snapshot(history,old['settings'].start,knowledge['knowledge_asof'],knowledge['end_exclusive'])
        if knowledge!=expected:
            if registration_only:
                raise ValueError("Earlier registration workload changed. Create a separately reviewed baseline for corrections.")
            raise ValueError('Earlier history changed: observed demand or previously known completed-month membership differs. Create a separately reviewed baseline for corrections.')
    elif previous and history_digest(history,previous['end_exclusive'])!=previous['sha256']:
        raise ValueError('Earlier history changed within this revision chain. Create a separately reviewed baseline for historical corrections. Legacy audits cannot verify newly revealed month-end state; use a reviewed new baseline or separate verified monthly updates.')
    expected = operating_slots(old['settings'], start, 7, exceptions)
    missing = expected.difference(stamps)
    if len(missing):
        raise ValueError(f'Refreshed history is incomplete: {len(missing)} elapsed operating intervals missing; first {missing[0]}. Supply actual observations, not fabricated zeros.')
    quality = old.get('quality', pd.DataFrame())
    if {'check', 'value'}.issubset(quality):
        checks = dict(zip(quality['check'], quality['value']))
        first = checks.get('First historical observation')
        if first and stamps.min() > pd.Timestamp(first):
            raise ValueError('Upload the full operating history; its starting date was truncated.')
        count = checks.get('Supported operating history' if registration_only else 'Historical 30-minute observations')
        if count is not None and len(history) < int(count) + len(expected):
            raise ValueError('Upload the full operating history; earlier observations were removed.')
    audit = {'expected_elapsed_slots': len(expected), 'missing_elapsed_slots': 0,
             'historical_prefix_verified': bool(previous or knowledge),
             'history_rows': len(history), 'history_start': str(stamps.min()),
             'history_end': str(stamps.max()), 'as_of_exclusive': str(decision)}
    if registration_only:
        audit["knowledge_policy"] = "Observed registration workload before the parent origin is immutable."
    else:
        audit["membership_knowledge_policy"] = ('Completed months known at the previous origin are immutable; newly completed monthly snapshots may become available.'
                                                  if knowledge else 'Legacy full-prefix audit retained')
    return audit


def forecast_with_exceptions(history, settings, members=None, exceptions=None,forecaster=None):
    """Forecast a superset with the unchanged engine, then select approved slots."""
    from practicum.stage2_engine import build_forecast
    rules = normalize_exceptions(exceptions)
    wanted = operating_slots(settings, exceptions=rules)
    weeks = wanted.normalize()-pd.to_timedelta(wanted.dayofweek, unit='D')
    if len(set(weeks)) != 4:
        raise ValueError('Each planning week needs operating intervals; entirely closed weeks are not supported.')
    updates = {}
    for prefix, weekdays in [('weekday', range(5)), ('weekend', range(5, 7))]:
        subset = wanted[wanted.dayofweek.isin(weekdays)]
        if len(subset):
            minutes = subset.hour*60+subset.minute
            updates[prefix+'_open'] = min(getattr(settings, prefix+'_open'), int(minutes.min())//60)
            updates[prefix+'_close'] = max(getattr(settings, prefix+'_close'), math.ceil((int(minutes.max())+30)/60))
    updates['closed_dates'] = tuple(x for x in settings.closed_dates if str(pd.Timestamp(x).date()) not in rules)
    forecast, warnings = (forecaster or build_forecast)(history, replace(settings, **updates), members)
    forecast = forecast[forecast.block_start_dt.isin(wanted)].copy().reset_index(drop=True)
    if not pd.DatetimeIndex(forecast.block_start_dt).equals(wanted):
        raise ValueError('Forecast does not match the approved exception calendar.')
    return forecast, warnings
