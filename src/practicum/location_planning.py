"""Location-aware orchestration around unchanged HGB and MILP implementations."""
from dataclasses import asdict
import json
import numpy as np
import pandas as pd
from practicum import stage2_engine as engine
from practicum.provider_contract import Facility
from practicum.commercial_package import accept_source
from practicum.replanning_validation import history_digest,knowledge_snapshot

def membership_forecast(history,settings,members=None,active_members=None):
    forecast,warnings=engine.build_forecast(history,settings,members)
    if active_members is None:return forecast,warnings
    if not np.isfinite(active_members) or active_members<=0 or int(active_members)!=active_members:raise ValueError('Active membership assumption must be a positive whole number.')
    if members is not None:raise ValueError('Use either the provider historical snapshots with a forward count, or the legacy monthly update path; do not combine ambiguous membership inputs.')
    from practicum.v12_forecasting import feature_frames
    from practicum.backtest_athlete_load import FEATURES,TARGET
    from practicum.backtest_athlete_quantile_load import build_quantile_model
    _,train,future=feature_frames(history,settings,member_scenario=active_members)
    lo,hi=train.lag1_active_members.min(),train.lag1_active_members.max()
    if not lo<=active_members<=hi:warnings.append(f'OUTSIDE TRAINING MEMBERSHIP RANGE: entered {int(active_members)}, historical feature range {lo:g}–{hi:g}. Flat tree extrapolation does not establish growth capacity.')
    latest=history[history.month<pd.Timestamp(settings.start).to_period('M').to_timestamp()].sort_values('month').active_members.iloc[-1]
    if int(active_members)!=latest:
        pred=np.sort(np.column_stack([build_quantile_model(q).fit(train[FEATURES],train[TARGET]).predict(future[FEATURES]) for q in (.8,.9,.95)]),axis=1)
        for i,q in enumerate(engine.QCOLS):
            forecast[q]=np.maximum(pred[:,i],0)
            forecast[q+'_trainers']=np.maximum(settings.min_trainers,np.ceil(forecast[q]/settings.athletes_per_trainer)).astype(int)
        warnings.append('FORWARD MEMBERSHIP SCENARIO: current count replaces only the future lagged membership feature; historical snapshots and historical growth features remain unchanged. This sensitivity is not a causal demand forecast.')
    return forecast,warnings

def validate_facility_settings(settings,facility,hypothetical=False,*,exceptions=None):
    settings.check()
    facility.check()
    from practicum.replanning_validation import operating_slots
    starts=operating_slots(settings,exceptions=exceptions)
    boundaries=starts.union(starts+pd.Timedelta(minutes=30))
    try:
        boundaries.tz_localize(facility.timezone,ambiguous='raise',nonexistent='raise')
    except Exception as error:
        raise ValueError('The planning calendar intersects ambiguous/nonexistent local DST times; use a reviewed location calendar before planning.') from error
    if facility.location_id.casefold()=='facility_1':
        from practicum.sponsor_policy import validate_sponsor_settings
        validate_sponsor_settings(settings,hypothetical=hypothetical)
    else:
        if settings.min_trainers>settings.capacity:raise ValueError('Location minimum staffing exceeds capacity.')
        if (settings.policy=='Peak-ready' or settings.compare_policies) and facility.validation_status!='synthetic_test':raise ValueError('Peak-ready uses a Facility 1 reference start rule. Other facilities must use Cost-efficient only, with both-policy comparison disabled, until their local peak policy is approved.')

def run_location_pipeline(settings,panel_source=None,membership_source=None,availability_source=None,*,facility=Facility(),active_members=None,hypothetical=False,exceptions=None):
    validate_facility_settings(settings,facility,hypothetical,exceptions=exceptions)
    prepared=accept_source(panel_source,settings,facility,exceptions=exceptions)
    context=prepared['context']
    if facility.validation_status=='synthetic_test' and context.get('dataset_kind')!='synthetic':raise ValueError('The synthetic test policy cannot be used for actual facility data.')
    if context.get('dataset_kind')=='synthetic' and not settings.stale_data_demo_override:raise ValueError('Synthetic provider inputs require demonstration mode.')
    if facility.location_id.casefold()!='facility_1' and not settings.stale_data_demo_override:raise ValueError('This location needs independent forecasting validation; use a clearly labeled research demonstration.')
    # Keep the established pathway exactly when no forward scenario is requested.
    if active_members is None and not exceptions:
        run=engine.run_pipeline(settings,prepared['panel_bytes'],membership_source,availability_source)
        history=engine.read_and_validate_panel(prepared['panel_bytes'])[0]
    else:
        history,quality=engine.read_and_validate_panel(prepared['panel_bytes'])
        members=engine.read_membership_updates(membership_source);availability=engine.read_availability(availability_source)
        if exceptions:
            from practicum.replanning_validation import forecast_with_exceptions
            forecast,warnings=forecast_with_exceptions(history,settings,members,exceptions,forecaster=lambda h,s,m:membership_forecast(h,s,m,active_members))
        else:
            forecast,warnings=membership_forecast(history,settings,members,active_members)
        frames={k:[] for k in ('schedules','coverage','weekly','workforce')}
        for q in engine.QCOLS if settings.compare_all_quantiles else [settings.quantile]:
            for policy in ['Cost-efficient','Peak-ready'] if settings.compare_policies else [settings.policy]:
                for week_id,week in forecast.groupby('week_start'):
                    if availability is None:
                        shifts,coverage=engine.optimize_week(week,q,settings.capacity,settings.min_shift_hours,settings.hourly_rate,policy)
                        assigned,workforce=engine.assign_week(shifts,None)
                    else:
                        from practicum.stage2_availability_solver import optimize_week_with_availability
                        assigned,coverage,workforce=optimize_week_with_availability(week,q,settings.capacity,settings.min_shift_hours,settings.hourly_rate,policy,availability)
                    paid=float(workforce.total_paid_hours.sum())
                    if abs(paid-assigned.paid_hours.sum())>1e-6:raise AssertionError('Paid hours disagree across outputs.')
                    assigned=assigned.assign(week_start=week_id,estimated_shift_cost_usd=assigned.paid_hours*settings.hourly_rate,availability_status='ANONYMOUS_UNVERIFIED' if availability is None else 'PROVIDED_WINDOWS_OPTIMIZED')
                    workforce=workforce.assign(week_start=week_id,scenario=q,policy=policy)
                    frames['schedules'].append(assigned);frames['coverage'].append(coverage);frames['workforce'].append(workforce)
                    frames['weekly'].append(pd.DataFrame([dict(week_start=week_id,scenario=q,policy=policy,capacity=settings.capacity,
                        required_trainer_hours=coverage.required_trainers.sum()*.5,scheduled_trainer_hours=coverage.scheduled_trainers.sum()*.5,
                        uncovered_trainer_hours=coverage.uncovered_trainers.sum()*.5,modeled_paid_hours=paid,estimated_labor_cost_usd=paid*settings.hourly_rate,
                        workers_used=len(workforce),status='DRAFT_UNVERIFIED' if availability is None else 'AVAILABILITY_CONSTRAINED_DRAFT')]))
        run=dict(settings=settings,forecast=forecast,quality=quality,warnings=warnings+['Modeled trainer wages are assumptions, not actual payroll savings.','15m preparation and cleanup per continuous paid block.','Anonymous worker IDs are unverified.' if availability is None else 'Provided availability requires manager approval.'],
            **{k:pd.concat(v,ignore_index=True) for k,v in frames.items()})
    run['location_context']=dict(context,active_members_assumption=active_members)
    if exceptions:
        from practicum.replanning_validation import normalize_exceptions
        run['calendar_exceptions']=normalize_exceptions(exceptions)
    run['warnings'].extend(context.get('optional_warnings',[]))
    for key in ('forecast','schedules','coverage','weekly','workforce'):
        run[key]=run[key].assign(location_id=facility.location_id)
    asof=pd.Timestamp(context['export_cutoff']).tz_convert(facility.timezone).tz_localize(None) if context.get('export_cutoff') else None
    run['audit']=dict(history_snapshot=dict(end_exclusive=settings.start,sha256=history_digest(history,settings.start)),knowledge_snapshot=knowledge_snapshot(history,settings.start,asof))
    if facility.location_id.casefold()!='facility_1':run['warnings'].append('RESEARCH LOCATION: Facility 1 validation does not establish accuracy for this facility.')
    if context.get('dataset_kind')=='synthetic':run['warnings'].append('SYNTHETIC DEMONSTRATION: not observed business results or a live schedule.')
    if context.get('input_kind')=='provider_csv':run['warnings'].append('Provider schema validation does not establish real-export semantic parity or historical known-at evidence. Data-owner and manager acceptance are required before live use.')
    if active_members is not None:run['warnings'].append(f'Forward active-membership assumption: {int(active_members)}. Historical snapshots were preserved.')
    return run

def save_location_run(run):
    folder=engine.save_run(run)
    p=folder/'notes.json';meta=json.loads(p.read_text())
    meta.update(location_context=run.get('location_context'),audit=run.get('audit',{}))
    p.write_text(json.dumps(meta,indent=2,default=str))
    return folder
