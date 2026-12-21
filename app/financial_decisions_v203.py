"""Financial decision support over immutable generated plans and explicit assumptions."""
from dataclasses import dataclass
import hashlib,math
import pandas as pd


def _number(value,label,positive=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0 or (positive and value==0):
        raise ValueError(label+' must be a finite '+('positive' if positive else 'nonnegative')+' number.')
    return float(value)


def plan_totals(run,scenario=None,policy=None):
    s=run['settings'];q=scenario or s.quantile;p=policy or s.policy
    w=run['weekly'];w=w[(w.scenario==q)&(w.policy==p)].copy()
    if len(w)!=4 or pd.to_datetime(w.week_start).nunique()!=4:raise ValueError('A comparable option must contain four unique weeks.')
    expected=pd.date_range(s.start,periods=4,freq='7D')
    if set(pd.to_datetime(w.week_start))!=set(expected):raise ValueError('Option planning dates do not match the active horizon.')
    for col in ('estimated_labor_cost_usd','modeled_paid_hours','uncovered_trainer_hours'):
        values=pd.to_numeric(w[col],errors='coerce')
        if values.isna().any() or values.lt(0).any() or not values.map(math.isfinite).all():raise ValueError('Financial totals contain missing, invalid or negative values.')
    wages=_number(float(w.estimated_labor_cost_usd.sum()),'Plan wages');hours=_number(float(w.modeled_paid_hours.sum()),'Plan paid hours')
    if not math.isclose(wages,hours*s.hourly_rate,abs_tol=.015):raise ValueError('Plan wages and paid-hour accounting do not reconcile.')
    c=run['coverage'];c=c[(c.scenario==q)&(c.policy==p)].copy()
    from chart_views_v202 import local_times
    from practicum.replanning_validation import operating_slots
    ctx=run.get('location_context') or {};fid=ctx.get('location_id','facility_1')
    c['block_start_dt']=local_times(c.block_start_dt,ctx.get('timezone','America/New_York'))
    for table in (w,c):
        if 'location_id' in table and set(table.location_id)!={fid}:raise ValueError('Financial option contains another facility.')
    if set(c.block_start_dt)!=set(operating_slots(s,exceptions=run.get('calendar_exceptions'))):raise ValueError('Financial option calendar is incomplete or incompatible with the active plan.')
    if c.empty or c.block_start_dt.duplicated().any():raise ValueError('A comparable option requires unique coverage intervals.')
    for column in ('required_trainers', 'scheduled_trainers'):
        counts = pd.to_numeric(c[column], errors='coerce')
        if counts.isna().any() or not counts.map(math.isfinite).all() or counts.lt(0).any() or counts.mod(1).ne(0).any():
            raise ValueError('Coverage requires finite, nonnegative whole trainer counts.')
        c[column] = counts
    if c.scheduled_trainers.gt(s.capacity).any():
        raise ValueError('Scheduled trainer count exceeds the plan capacity.')
    gap=float((c.required_trainers-c.scheduled_trainers).clip(lower=0).sum()*.5)
    if not math.isclose(gap,float(w.uncovered_trainer_hours.sum()),abs_tol=1e-6):raise ValueError('Uncapped coverage gap and weekly totals disagree.')
    return dict(scenario=q,policy=p,wages=wages,paid_hours=hours,uncovered_hours=gap,peak=int(c.scheduled_trainers.max()),uncapped_required_hours=float(c.required_trainers.sum()*.5),capacity_limited_hours=float((c.required_trainers-s.capacity).clip(lower=0).sum()*.5),facility=(run.get('location_context') or {}).get('location_id','facility_1'),start=str(pd.Timestamp(s.start).date()),end=str((pd.Timestamp(s.start)+pd.Timedelta(days=27)).date()),hourly_wage=float(s.hourly_rate))


def alternative_comparison(run,scenario=None,policy=None):
    selected=plan_totals(run,scenario,policy);other='Peak-ready' if selected['policy']=='Cost-efficient' else 'Cost-efficient'
    pairs=set(zip(run['weekly'].scenario,run['weekly'].policy))
    if (selected['scenario'],other) not in pairs:return None
    baseline=plan_totals(run,selected['scenario'],other)
    # Same run, scenario, dates and exact calendar are required; policy is the only change.
    def slots(p):return set(pd.to_datetime(run['coverage'].loc[lambda c:(c.scenario==selected['scenario'])&(c.policy==p),'block_start_dt']))
    if slots(other)!=slots(selected['policy']):raise ValueError('Policy calendars differ; a like-for-like comparison is unavailable.')
    c=run['coverage'];selected_demand=c[(c.scenario==selected['scenario'])&(c.policy==selected['policy'])].set_index('block_start_dt').required_trainers.sort_index();baseline_demand=c[(c.scenario==selected['scenario'])&(c.policy==other)].set_index('block_start_dt').required_trainers.sort_index()
    if not selected_demand.equals(baseline_demand):raise ValueError('Policy workloads differ; an equivalent-demand comparison is unavailable.')
    result=dict(selected=selected,baseline=baseline,wage_difference=baseline['wages']-selected['wages'],paid_hour_difference=baseline['paid_hours']-selected['paid_hours'],uncovered_hour_change=selected['uncovered_hours']-baseline['uncovered_hours'])
    result['expense_difference_pct']=100*result['wage_difference']/baseline['wages'] if baseline['wages']>0 else None
    result['financial_advantage']=result['wage_difference']>1e-6 and result['uncovered_hour_change']<=1e-6
    return result


@dataclass(frozen=True)
class ComparableBaseline:
    facility:str
    start:str
    end:str
    hourly_wage:float
    confirmed_scope:bool=False
    service_scope:str='membership_training'
    paid_definition:str='same_paid_work_blocks'
    paid_hours:float|None=None
    wage_expense:float|None=None


def baseline_comparison(run,baseline):
    plan=plan_totals(run)
    if not baseline.confirmed_scope:raise ValueError('Confirm matching facility, duties, calendar, wage basis and paid preparation/cleanup.')
    if baseline.facility!=plan['facility']:raise ValueError('Baseline facility does not match this plan.')
    if str(pd.Timestamp(baseline.start).date())!=plan['start'] or str(pd.Timestamp(baseline.end).date())!=plan['end']:raise ValueError('Baseline must match the exact four-week planning period.')
    if baseline.service_scope!='membership_training' or baseline.paid_definition!='same_paid_work_blocks':raise ValueError('Service duties or paid-hour definitions are incompatible.')
    rate=_number(baseline.hourly_wage,'Baseline hourly wage',True)
    if not math.isclose(rate,plan['hourly_wage'],abs_tol=1e-6):raise ValueError('Hourly wages differ. Restate the comparable baseline at the plan wage; do not label a wage-rate change as staffing efficiency.')
    hours=None if baseline.paid_hours is None else _number(baseline.paid_hours,'Baseline paid hours')
    expense=None if baseline.wage_expense is None else _number(baseline.wage_expense,'Baseline wages')
    if expense is None and hours is None:raise ValueError('Enter comparable paid hours or wage expense.')
    if expense is None:expense=hours*rate
    elif hours is not None and not math.isclose(expense,hours*rate,abs_tol=.015):raise ValueError('Baseline wages and paid hours do not reconcile at the entered wage.')
    return dict(baseline_expense=expense,plan_expense=plan['wages'],expense_difference=expense-plan['wages'],paid_hour_difference=None if hours is None else hours-plan['paid_hours'],expense_difference_pct=None if expense==0 else 100*(expense-plan['wages'])/expense,model_uncovered_hours=plan['uncovered_hours'],baseline_service_quality_verified=False,classification='Manager-entered hypothetical comparison; not verified actual payroll savings')


def growth_inputs(run,raw):
    from practicum.registration_profile import REGISTRATION_PROFILE,profile_of
    if profile_of(run)==REGISTRATION_PROFILE:
        raise ValueError('Membership sensitivity requires Standard V25 and validated membership inputs.')
    if (run.get('audit') or {}).get('lock_end_exclusive'):raise ValueError('This is a committed revision. Use the protected update workflow; an unconstrained growth scenario cannot replace it.')
    from practicum.provider_contract import Facility
    from practicum.stage2_engine import read_and_validate_panel
    from practicum.v12_forecasting import feature_frames
    import v20_planning as service
    ctx=run.get('location_context') or {};fid=ctx.get('location_id','facility_1');facility=Facility(fid,ctx.get('timezone','America/New_York'),ctx.get('location_validation','historical_reference'))
    prepared=service.prepare_upload(raw,run['settings'],facility);h,_=read_and_validate_panel(prepared['panel_bytes'])
    _,train,_=feature_frames(h,run['settings'])
    low=float(train.lag1_active_members.min());high=float(train.lag1_active_members.max())
    if not math.isfinite(low) or not math.isfinite(high):raise ValueError('Historical membership support is unavailable.')
    return facility,low,high


def evaluate_membership(run,raw,count):
    import v20_planning as service
    facility,low,high=growth_inputs(run,raw);n=_number(count,'Scenario membership',True)
    if int(n)!=n or not low<=n<=high:raise ValueError('Scenario membership must be a whole number within the historical training-feature range.')
    before=hashlib.sha256(raw).hexdigest()
    candidate=service.generate(run['settings'],raw,facility,membership_basis='manual',active_members=int(n),exceptions=run.get('calendar_exceptions'))
    if hashlib.sha256(raw).hexdigest()!=before:raise AssertionError('Scenario changed input bytes.')
    return candidate
