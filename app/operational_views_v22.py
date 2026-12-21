"""Read-only operational metrics and adapter eligibility, independent of Streamlit."""
from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd


def revision_context(old,now=None):
    s=old['settings'];ctx=old.get('location_context') or {};zone=ctx.get('timezone','America/New_York')
    instant=pd.Timestamp(now) if now is not None else pd.Timestamp(datetime.now(ZoneInfo(zone)))
    local=instant.tz_localize(zone) if instant.tzinfo is None else instant.tz_convert(zone)
    decision=pd.Timestamp(s.start)+pd.Timedelta(days=7)
    synthetic=ctx.get('dataset_kind')=='synthetic'
    internal=ctx.get('purpose')=='internal_planning'
    replay=synthetic or bool(s.stale_data_demo_override) or (internal and ctx.get('historical_replay') is True)
    eligible=replay or decision.date()<=local.date()
    label='Completed week' if decision.date()<=local.date() else 'Prior week at revision'
    labels=[label,'Protected week one','Protected week two','Editable future week','Newly added week']
    start=pd.Timestamp(s.start)
    rows=[{'Planning week':name,'From':(start+pd.Timedelta(days=7*i)).strftime('%b %d, %Y'),
        'Through':(start+pd.Timedelta(days=7*i+6)).strftime('%b %d, %Y')} for i,name in enumerate(labels)]
    return dict(local_date=str(local.date()),timezone=zone,decision=str(decision.date()),rows=rows,
        replay=replay,synthetic=synthetic,eligible=eligible,
        mode=('Internal planning recommendation' if internal else 'Synthetic replay' if synthetic
              else 'Historical replay' if replay else 'Operational draft'),
        reason=None if eligible else (f'An internal update is eligible on {decision:%b %d, %Y} in {zone}.'
                                      if internal else
                                      f'This is a preview. The operational revision is eligible on {decision:%b %d, %Y} in {zone}.'))


def validate_revision_context(old,prepared_context,now=None):
    before=(old.get('location_context') or {}).get('dataset_kind')=='synthetic'
    after=prepared_context.get('dataset_kind')=='synthetic'
    if before!=after:raise ValueError('Synthetic and operational histories cannot be mixed in a revision. Preserve this plan and use its original mode.')
    info=revision_context(old,now)
    if not info['eligible']:raise ValueError(info['reason'])
    cutoff=prepared_context.get('export_cutoff')
    if cutoff:
        actual=pd.Timestamp(cutoff)
        if actual.tzinfo is None:raise ValueError('Refreshed export cutoff must include its timezone.')
        boundary=pd.Timestamp(info['decision']).tz_localize(info['timezone'])
        if actual<boundary:raise ValueError('Refreshed export cutoff precedes the revision date. Upload completed cumulative history.')
    return info


def readiness_reasons(*messages):
    return list(dict.fromkeys(str(x) for x in messages if x))


def capacity_outlook(run):
    from chart_views_v202 import coverage_view
    c=coverage_view(run);valid=c.dropna(subset=['scheduled_trainers','required_trainers']);cap=run['settings'].capacity
    if valid.empty:raise ValueError('No valid staffing intervals for the capacity outlook.')
    peak=int(valid.scheduled_trainers.max());above=valid.required_trainers.gt(cap)
    return dict(peak_recommended=peak,trainer_limit=cap,staffing_headroom=cap-peak,
        above_capacity_intervals=int(above.sum()),above_capacity_hours=float(above.sum()*.5),
        above_capacity_trainer_hours=float((valid.required_trainers-cap).clip(lower=0).sum()*.5),
        peak_uncapped_requirement=int(valid.required_trainers.max()),missing_intervals=len(c)-len(valid))


def policy_timing(run,q,policy):
    frame=run.get('schedules')
    if frame is None or not {'scenario','policy','shift_start'}.issubset(frame):return None
    s=frame[(frame.scenario==q)&(frame.policy==policy)].copy()
    if s.empty:return None
    from chart_views_v202 import local_times
    t=local_times(s.shift_start,(run.get('location_context') or {}).get('timezone','America/New_York'))
    if t.isna().any():return None
    late=t.dt.dayofweek.lt(5)&(t.dt.hour+t.dt.minute/60).gt(16)&(t.dt.hour+t.dt.minute/60).lt(19)
    # Each native schedule row is one active pattern; multiple rows can share a
    # continuous paid block. This exactly matches the V21 late-start metric.
    return dict(late_weekday_active_block_starts=int(late.sum()),
        definition='Native active-pattern starts strictly after 16:00 and before 19:00 on weekdays; not unique employees or necessarily separate continuous paid blocks.')
