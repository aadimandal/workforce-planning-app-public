#!/usr/bin/env python3
"""V10.1: existing native plan, weekly rolling horizon, headcount-first export.
Run from the application repository with its virtual environment active. No automatic approval.
"""
from pathlib import Path
from dataclasses import replace, asdict
from datetime import date, datetime, timezone
from io import BytesIO
from collections import Counter
import ast, hashlib, json, os, subprocess, sys, uuid
from practicum.replanning_validation import (operating_slots, normalize_exceptions,
    exceptions_from_csv, validate_refreshed_history, forecast_with_exceptions, history_digest,knowledge_snapshot,
    registration_history_digest, registration_knowledge_snapshot)
ROOT=Path(__file__).resolve().parents[1] if Path(__file__).parent.name=='app' else Path.cwd()
KEYS=('forecast','schedules','coverage','weekly','workforce','quality')
MARK='# V10_1_SEQUENTIAL_REPLANNING'

def check(ok,msg):
    if not ok: raise ValueError(msg)

def archived_staffing_record(context, columns=()):
    return (context.get("private_staffing_mode") not in (None, "shared")
            or "private_reserved" in columns or "proposed_private_reserved" in columns)


def require_pooled_staffing(context, columns=()):
    if archived_staffing_record(context, columns):
        raise ValueError("This saved record requires the previous application version. Its original files are preserved.")


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def roots(root):return (root/'outputs/stage2_runs',root/'outputs/v101_drafts')
def plans(root=ROOT):
    return sorted([p for b in roots(root) if b.is_dir() for p in b.iterdir() if p.is_dir() and not p.name.startswith('.') and not p.is_symlink() and (p/'notes.json').is_file() and all((p/(k+'.csv')).is_file() for k in KEYS)],key=lambda p:p.name,reverse=True)
def load(folder,root=ROOT):
    import pandas as pd
    from practicum.stage2_engine import Settings
    check(folder in plans(root),'Select a complete native saved plan.')
    files=[folder/'notes.json',*[folder/(k+'.csv') for k in KEYS]]; check(all(not p.is_symlink() for p in files),'Linked plan files not supported.')
    audit_path=folder/'audit.json'
    check(not audit_path.is_symlink(),'Linked audit files not supported.')
    is_revision=folder.parent==roots(root)[1]
    if is_revision:
        check(audit_path.is_file(),'Saved revision is missing its integrity audit manifest.')
    audit=json.loads(audit_path.read_text()) if audit_path.is_file() else {}
    if is_revision or audit:
        check(isinstance(audit,dict) and audit.get('schema_version')==1 and isinstance(audit.get('artifact_sha256'),dict) and set([k+'.csv' for k in KEYS]+['notes.json','revision.xlsx']).issubset(audit['artifact_sha256']),'Saved revision audit manifest is incomplete or unsupported.')
        check(all(Path(name).name==name and not (folder/name).is_symlink() and (folder/name).is_file() and sha(folder/name)==digest for name,digest in audit['artifact_sha256'].items()),'Saved revision failed integrity verification.')
        files.append(audit_path)
    h={p.name:sha(p) for p in files};meta=json.loads(files[0].read_text());s=meta['settings'];s['closed_dates']=tuple(s.get('closed_dates',()))
    initial_audit = meta.get('audit') or {}
    if not is_revision and 'initial_artifact_sha256' in initial_audit:
        recorded = initial_audit['initial_artifact_sha256']
        check(recorded == {key+'.csv': h[key+'.csv'] for key in KEYS},
              'Saved initial plan failed integrity verification. Preserve it and ask support to review the original.')
    if meta.get('historical_or_demo') and not (meta.get('location_context') or {}).get('profile_config_sha256'):
        s['stale_data_demo_override']=True
    r={k:pd.read_csv(folder/(k+'.csv'),low_memory=False) for k in KEYS}
    require_pooled_staffing(meta.get('location_context') or {}, r['coverage'].columns)
    for f in r.values():
        for c in ('week_start','block_start_dt','shift_start','shift_end','slot_date','membership_feature_source_month'):
            if c in f:f[c]=pd.to_datetime(f[c],errors='raise')
    check(h=={p.name:sha(p) for p in files},'Source plan changed while loading.')
    return dict(r,settings=Settings(**s),warnings=meta.get('warnings',[]),
                calendar_exceptions=normalize_exceptions(meta.get('calendar_exceptions')),
                audit=audit or meta.get('audit',{}),location_context=meta.get('location_context',{}), source_fingerprints=h, plan_id=folder.name),h

def select(r,q,p):
    out=dict(r);out['settings']=replace(r['settings'],quantile=q,policy=p,compare_all_quantiles=False,compare_policies=False)
    for k in ('coverage','schedules','weekly','workforce'):
        out[k]=r[k][(r[k].scenario==q)&(r[k].policy==p)].copy().reset_index(drop=True);check(not out[k].empty,'Missing scenario '+k)
    return out

def validate(r):
    import pandas as pd
    import numpy as np
    from practicum.provider_contract import Facility
    from practicum.location_planning import validate_facility_settings
    ctx=r.get('location_context') or {}
    require_pooled_staffing(ctx, r['coverage'].columns)
    validate_facility_settings(r['settings'],Facility(ctx.get('location_id','facility_1'),ctx.get('timezone','America/New_York'),'synthetic_test' if ctx.get('dataset_kind')=='synthetic' and ctx.get('location_validation')=='synthetic_test' else 'historical_reference'),hypothetical=True,exceptions=r.get('calendar_exceptions'))
    for key in ('forecast','schedules','coverage','weekly','workforce'):
        if 'location_id' in r[key]:check(r[key].location_id.eq(ctx.get('location_id','facility_1')).all(),'Saved plan mixes or mislabels facility records.')
    s=r['settings'];s.check();c=r['coverage'];f=r['forecast'];w=r['weekly'];sh=r['schedules'];workers=r['workforce'];start=pd.Timestamp(s.start);weeks=set(pd.date_range(start,periods=4,freq='7D'));slots=[]
    slots=list(operating_slots(s, exceptions=r.get('calendar_exceptions')))
    check(len(w)==4 and set(w.week_start)==weeks,'Four nonempty weeks required.')
    for x in (c,f):
        check(list(x.block_start_dt.sort_values())==slots,'Operating calendar mismatch or duplicate slots.')
        t=x.block_start_dt;check((x.week_start==t.dt.normalize()-pd.to_timedelta(t.dt.dayofweek,unit='D')).all(),'Incorrect week labels.')
    check(set(sh.availability_status)=={'ANONYMOUS_UNVERIFIED'},'Named-worker/availability-constrained plans are not supported.')
    for k in ('coverage','schedules','weekly','workforce'):
        x=r[k];check(set(x.scenario)=={s.quantile} and set(x.policy)=={s.policy} and set(x.week_start)==weeks,'Scenario/week mismatch in '+k)
        if 'capacity' in x:check((x.capacity==s.capacity).all(),'Capacity mismatch.')
    counts=c.set_index('block_start_dt').scheduled_trainers.sort_index();need=c.set_index('block_start_dt').required_trainers.sort_index()
    check(np.isfinite(counts).all() and (counts==counts.astype(int)).all() and counts.between(s.min_trainers,s.capacity).all(),'Invalid headcount.')
    check(np.isfinite(need).all() and (need==need.astype(int)).all() and (need>=s.min_trainers).all() and np.array_equal(need,f.set_index('block_start_dt')[s.quantile+'_trainers'].sort_index()),'Forecast coverage mismatch.')
    check(np.array_equal(c.uncovered_trainers,np.maximum(c.required_trainers-c.scheduled_trainers,0)) and np.array_equal(c.extra_coverage_trainers,np.maximum(c.scheduled_trainers-c.required_trainers,0)),'Coverage gap mismatch.')
    lock=r.get('audit',{}).get('lock_end_exclusive')
    if lock:
        editable=c[c.block_start_dt>=pd.Timestamp(lock)]
        check((editable.scheduled_trainers>=np.minimum(editable.required_trainers,s.capacity)).all(),'Editable intervals violate the forecast coverage floor.')
    rebuilt=Counter()
    for row in sh.itertuples(index=False):
        a,b=row.shift_start,row.shift_end;check(a<b and a.normalize()==(b-pd.Timedelta(seconds=1)).normalize() and a.minute%30==b.minute%30==a.second==b.second==0 and a>=row.week_start and b<=row.week_start+pd.Timedelta(days=7),'Invalid shift interval.')
        check((b-a).total_seconds()/3600>=s.min_shift_hours and abs(row.estimated_shift_cost_usd-row.paid_hours*s.hourly_rate)<1e-6,'Invalid shift duration/cost.')
        if s.policy=='Peak-ready':check(not(a.dayofweek<5 and 16<a.hour+a.minute/60<19),'Peak-ready constraint violated.')
        for t in pd.date_range(a,b-pd.Timedelta(minutes=30),freq='30min'):
            check(t in counts.index,'Shift covers closed slot.');rebuilt[t]+=1
    check(all(rebuilt[t]==n for t,n in counts.items()),'Shift-derived coverage mismatch.')
    for (wk,worker),g in sh.groupby(['week_start','worker_id']):
        prev=None;total=0.
        for row in g.sort_values('shift_start').itertuples(index=False):
            gap=(row.shift_start-prev).total_seconds()/3600 if prev is not None else None;check(gap is None or gap>=0,'Anonymous shifts overlap.')
            same=gap is not None and row.shift_start.date()==prev.date() and gap<1
            check(abs(row.paid_hours-((row.shift_end-row.shift_start).total_seconds()/3600+(gap if same else .5)))<1e-6,'Paid block mismatch.');total+=row.paid_hours;prev=row.shift_end
        ww=workers[(workers.week_start==wk)&(workers.worker_id==worker)];check(total<=40+1e-6 and len(ww)==1 and abs(ww.total_paid_hours.iloc[0]-total)<1e-6,'Worker totals mismatch.')
    check(set(zip(workers.week_start,workers.worker_id))==set(zip(sh.week_start,sh.worker_id)),'Unexpected worker totals.')
    for row in w.itertuples(index=False):
        a=c[c.week_start==row.week_start];b=sh[sh.week_start==row.week_start]
        check(all(abs(x-y)<1e-6 for x,y in [(row.required_trainer_hours,a.required_trainers.sum()*.5),(row.scheduled_trainer_hours,a.scheduled_trainers.sum()*.5),(row.uncovered_trainer_hours,a.uncovered_trainers.sum()*.5),(row.modeled_paid_hours,b.paid_hours.sum()),(row.estimated_labor_cost_usd,b.estimated_shift_cost_usd.sum()),(row.workers_used,b.worker_id.nunique())]),'Weekly totals mismatch.')

def registration_revision_review(old, new, decision, lock, previous_end):
    """Separate like-date costs and identify projected gaps against frozen commitments."""
    import pandas as pd

    def paid_section(start, end, comparable=True):
        revised = new["weekly"].loc[new["weekly"].week_start.ge(start) & new["weekly"].week_start.lt(end)]
        original = old["weekly"].loc[old["weekly"].week_start.ge(start) & old["weekly"].week_start.lt(end)]
        result = {
            "start": str(start.date()),
            "end_exclusive": str(end.date()),
            "retained_paid_hours": float(original.modeled_paid_hours.sum()) if comparable else None,
            "revised_paid_hours": float(revised.modeled_paid_hours.sum()),
            "retained_wages_usd": float(original.estimated_labor_cost_usd.sum()) if comparable else None,
            "revised_wages_usd": float(revised.estimated_labor_cost_usd.sum()),
            "wage_change_usd": None,
        }
        if comparable:
            result["wage_change_usd"] = result["revised_wages_usd"] - result["retained_wages_usd"]
        return result

    committed = paid_section(decision, lock)
    check(committed["retained_paid_hours"] == committed["revised_paid_hours"]
          and committed["wage_change_usd"] == 0, "Protected paid hours or estimated wages changed.")
    cost = {
        "comparison_basis": "Retain the same registration-only parent on the same overlapping dates.",
        "committed": committed,
        "editable_overlap": paid_section(lock, previous_end),
        "appended_week": paid_section(previous_end, decision + pd.Timedelta(days=28), comparable=False),
        "revision_five_percent_status": "NOT ESTABLISHED",
        "revision_five_percent_reason": "No native reference with identical protected commitments and matching editable dates was issued.",
    }
    def protected_gaps(plan):
        rows = plan["coverage"]
        relevant = rows.loc[rows.block_start_dt.ge(decision) & rows.block_start_dt.lt(lock)]
        return relevant.set_index("block_start_dt").uncovered_trainers.sort_index()

    original_gap, revised_gap = protected_gaps(old), protected_gaps(new)
    check(original_gap.index.equals(revised_gap.index), "Protected risk is missing a committed interval.")
    increased = (revised_gap - original_gap).clip(lower=0)
    risk = {
        "protected_intervals_with_projected_shortfall": int(revised_gap.gt(0).sum()),
        "protected_projected_uncovered_trainer_hours": float(revised_gap.sum() / 2),
        "protected_intervals_with_new_or_increased_risk": int(increased.gt(0).sum()),
        "new_or_increased_protected_gap_trainer_hours": float(increased.sum() / 2),
        "warning": None,
    }
    if risk["protected_intervals_with_new_or_increased_risk"]:
        risk["warning"] = (
            f"The refreshed forecast shows new or increased staffing risk in "
            f"{risk['protected_intervals_with_new_or_increased_risk']} protected intervals "
            f"({risk['new_or_increased_protected_gap_trainer_hours']:g} additional projected uncovered trainer-hours). "
            "Protected headcounts, shifts and paid time are unchanged. Review the affected dates with the manager."
        )
    return cost, risk


def replan(old,panel,member=None,*,approved=False,source='selected plan',exceptions=None,planner=None,active_members=None,trusted_key=None,workspace=ROOT,manager_confirmation=None,now=None):
    import pandas as pd
    from practicum.stage2_engine import read_and_validate_panel,read_membership_updates,build_forecast,optimize_week,assign_week
    check(approved and panel,'Confirm plan, commitment policy and refreshed data.');validate(old)
    s=old['settings'];o=pd.Timestamp(s.start);d=o+pd.Timedelta(days=7);lock=d+pd.Timedelta(days=14);end=o+pd.Timedelta(days=28);q,p=s.quantile,s.policy
    ns=replace(s,start=str(d.date()),compare_all_quantiles=False,compare_policies=False,stale_data_demo_override=False)
    from practicum.provider_contract import Facility
    from practicum.commercial_package import accept_source
    from practicum.location_planning import validate_facility_settings
    from practicum.registration_profile import (
        CURRENT_SHADOW, INTERNAL_PLANNING, REPLAY, LEGACY_PROFILE, REGISTRATION_PROFILE,
        build_registration_forecast, prepare_registration, profile_of, require_same_configuration,
    )
    ctx=old.get('location_context') or {}
    profile = profile_of(old)
    check(profile in (LEGACY_PROFILE, REGISTRATION_PROFILE), "The saved plan has an unsupported forecasting profile.")
    registration_only = profile == REGISTRATION_PROFILE
    purpose = ctx.get("purpose", REPLAY) if registration_only else None
    shadow = purpose == CURRENT_SHADOW
    internal = purpose == INTERNAL_PLANNING
    if manager_confirmation is not None and not internal:
        raise ValueError("Internal confirmations cannot authorize a signed or legacy update.")
    facility=Facility(ctx.get('location_id','facility_1'),ctx.get('timezone','America/New_York'),'synthetic_test' if ctx.get('dataset_kind')=='synthetic' and ctx.get('location_validation')=='synthetic_test' else 'historical_reference')
    additional_replay = registration_only and not shadow and (
        facility.location_id != "facility_1" or ctx.get("profile_config_sha256"))
    prior_rules=old.get('calendar_exceptions',{})
    if shadow or additional_replay:
        confirmation = (dict(internal_profile=ctx.get("internal_profile"),
                             manager_confirmation=manager_confirmation, now=now) if internal else {})
        prepared = prepare_registration(panel, ns, facility, expected_purpose=purpose, trusted_key=trusted_key,
                                        workspace=workspace, **confirmation)
        calendar_error = ("Current shadow calendar changes require a newly signed source package." if shadow
                          else "Use the calendar included in this facility's reviewed update ZIP." if internal
                          else "Use the calendar included in this facility's reviewed historical update ZIP.")
        check(not exceptions or normalize_exceptions(exceptions)==prepared["exceptions"], calendar_error)
        rules={**prepared["context"]["historical_calendar"], **prepared["exceptions"]}
        changed={k for k in set(prior_rules)|set(rules) if prior_rules.get(k)!=rules.get(k) and pd.Timestamp(k)>=d}
    else:
        rules=normalize_exceptions(dict(prior_rules, **(exceptions or {})))
        changed={k for k in rules if rules.get(k)!=prior_rules.get(k)}
    check(all(o<=pd.Timestamp(k)<d+pd.Timedelta(days=28) for k in changed),'Changed exceptions must fall within the elapsed week or revised horizon.')
    locked_old=set(old['coverage'].loc[(old['coverage'].week_start>=d)&(old['coverage'].week_start<lock),'block_start_dt'])
    check(locked_old==set(operating_slots(ns, d, 14, rules)),'Calendar changes inside the two-week commitment window are prohibited.')
    validate_facility_settings(ns,facility,hypothetical=True,exceptions=rules)
    if registration_only:
        check(member is None and active_members is None, "Membership assumptions are unavailable for this registration-only revision.")
        if not (shadow or additional_replay):
            from v20_planning import prepare_upload
            prepared = prepare_upload(panel, ns, facility, workspace=workspace)
        check(profile_of({"location_context": prepared["context"]}) == profile,
              "The refreshed input must use the saved plan's forecasting profile. Cross-profile revisions are prohibited.")
        check(prepared["context"].get("purpose") == purpose,
              "The refreshed ZIP must use the same registration purpose as its parent.")
        require_same_configuration(ctx, prepared["context"])
        check(prepared["availability_bytes"] is None, "Availability-constrained revisions are unsupported.")
        hist = prepared["history"]
        quality = prepared["quality"]
        panel = prepared["panel_bytes"]
        history_audit = validate_refreshed_history(hist, old, d, rules, registration_only=True)
        forecast, warnings = build_registration_forecast(hist, ns, exceptions=rules)
        if shadow:
            warnings[0] = "CURRENT SHADOW FORECAST. Continue existing operations during evaluation."
        if internal:
            warnings[0] = "INTERNAL RECOMMENDATION. Manager and data-owner confirmations are recorded."
    else:
        prepared=accept_source(panel,ns,facility,exceptions=rules)
        panel=prepared['panel_bytes']
        hist,quality=read_and_validate_panel(panel)
        history_audit=validate_refreshed_history(hist,old,d,rules)
        members=read_membership_updates(member)
        if members is not None:check((members.month<d.to_period('M').to_timestamp()).all(),'Current or future membership totals prohibited.')
        forecaster=None
        if active_members is not None:
            from practicum.location_planning import membership_forecast
            forecaster=lambda history,settings,updates:membership_forecast(history,settings,updates,active_members)
        forecast,warnings=forecast_with_exceptions(hist,ns,members,rules,forecaster=forecaster);check((forecast.membership_feature_source_month==d.to_period('M').to_timestamp()-pd.DateOffset(months=1)).all(),'Previous completed month membership missing.')
    last=hist.block_start_dt.max()
    def frozen(x):return x[(x.week_start>=d)&(x.week_start<lock)].copy()
    def shared(x):return x[(x.week_start>=d)&(x.week_start<end)].copy()
    parts={k:[frozen(old[k])] for k in ('coverage','schedules','weekly','workforce')};fc=frozen(forecast);c=parts['coverage'][0]
    check(set(c.block_start_dt)==set(fc.block_start_dt),'Committed calendar changed.')
    c=c.drop(columns=['required_trainers','uncovered_trainers','extra_coverage_trainers']).merge(fc[['block_start_dt',q+'_trainers']].rename(columns={q+'_trainers':'required_trainers'}),on='block_start_dt',validate='one_to_one');c['uncovered_trainers']=(c.required_trainers-c.scheduled_trainers).clip(lower=0);c['extra_coverage_trainers']=(c.scheduled_trainers-c.required_trainers).clip(lower=0);parts['coverage'][0]=c
    w=parts['weekly'][0].copy()
    for i,row in w.iterrows():
        cw=c[c.week_start==row.week_start]
        for a,b in [('required_trainer_hours','required_trainers'),('scheduled_trainer_hours','scheduled_trainers'),('uncovered_trainer_hours','uncovered_trainers')]:w.loc[i,a]=cw[b].sum()*.5
    parts['weekly'][0]=w
    for wk,week in forecast[forecast.week_start>=lock].groupby('week_start'):
        if planner is None:
            shifts,cov=optimize_week(week,q,ns.capacity,ns.min_shift_hours,ns.hourly_rate,policy=p)
            assigned,workers=assign_week(shifts,None)
        else:
            proposed=planner(week.copy(),ns)
            assigned,cov,workers=(proposed[k].copy() for k in ('shifts','coverage','workforce'))
        paid=float(workers.total_paid_hours.sum());assigned['week_start']=wk;assigned['estimated_shift_cost_usd']=assigned.paid_hours*ns.hourly_rate;assigned['availability_status']='ANONYMOUS_UNVERIFIED';workers['week_start']=wk;workers['scenario']=q;workers['policy']=p
        summary=pd.DataFrame([dict(week_start=wk,scenario=q,policy=p,capacity=ns.capacity,required_trainer_hours=cov.required_trainers.sum()*.5,scheduled_trainer_hours=cov.scheduled_trainers.sum()*.5,uncovered_trainer_hours=cov.uncovered_trainers.sum()*.5,modeled_paid_hours=paid,estimated_labor_cost_usd=paid*ns.hourly_rate,workers_used=len(workers),status='DRAFT_UNVERIFIED')])
        for k,x in [('schedules',assigned),('coverage',cov),('weekly',summary),('workforce',workers)]:parts[k].append(x)
    facility_1=ctx.get('location_id','facility_1').casefold()=='facility_1'
    if internal:
        mode = prepared["context"]
        demo = bool(mode["historical_replay"] or mode.get("source_data_class") == "synthetic")
    else:
        demo=bool(s.stale_data_demo_override or d.date()!=date.today() or (s.capacity>8 and facility_1) or not facility_1)
    new=dict(settings=ns,forecast=forecast,quality=quality,warnings=list(warnings)+['Sequential headcount draft; no verified employee assignments or actual payroll savings.','Shared weeks scored against same updated forecast, not realized demand.','Manager must verify commitment policy, holiday and wage assumptions.']+(['HYPOTHETICAL EXPANSION: exceeds the reference capacity. Verify operating capacity independently.'] if s.capacity>8 and facility_1 else [])+(['Historical/demo only; not a live staffing recommendation.'] if demo else []))
    new['calendar_exceptions']=rules
    new['location_context']=dict(ctx,**{k:v for k,v in prepared['context'].items() if k not in ('input_kind',)})
    new['location_context']['active_members_assumption']=active_members
    if ctx.get('active_members_assumption') is not None and active_members is None:
        new['warnings'].append('The prior forward membership sensitivity is not automatically carried into the refreshed historical forecast. Review a new scenario separately; committed headcounts remain protected.')
        new['location_context']['active_members_assumption']=None
    source_asof = (pd.Timestamp(prepared['context']['export_cutoff']).tz_convert(
        ctx.get('timezone', 'America/New_York')).tz_localize(None)
        if prepared['context'].get('export_cutoff') else None)
    prefix_digest = registration_history_digest if registration_only else history_digest
    snapshot = registration_knowledge_snapshot if registration_only else knowledge_snapshot
    new['audit']=dict(schema_version=1, revision_id=uuid.uuid4().hex,
        created_utc=datetime.now(timezone.utc).isoformat(),
        parent_plan_id=old.get('plan_id',source),
        parent_revision_id=old.get('audit',{}).get('revision_id'),
        root_plan_id=old.get('audit',{}).get('root_plan_id',old.get('plan_id',source)),
        parent_artifact_sha256=old.get('source_fingerprints',{}),
        panel_sha256=hashlib.sha256(panel).hexdigest(),
        membership_sha256=hashlib.sha256(member).hexdigest() if member else None,
        engine_sha256=sha(ROOT/'src/practicum/stage2_engine.py'),
        code_sha256={str(p.relative_to(ROOT)):sha(p) for p in [
            ROOT/'app/sequential_replanning_v101.py',ROOT/'src/practicum/replanning_validation.py',
            ROOT/'src/practicum/provider_contract.py',ROOT/'src/practicum/commercial_package.py',ROOT/'src/practicum/location_planning.py',
            ROOT/'src/practicum/backtest_athlete_load.py',ROOT/'src/practicum/backtest_athlete_quantile_load.py']},
        scenario=q, policy=p, decision=str(d.date()), lock_end_exclusive=str(lock.date()),
        planning_method=getattr(planner,'method','MILP'),
        calendar_exceptions=rules, history_validation=history_audit,
        history_snapshot=dict(end_exclusive=str(d),sha256=prefix_digest(hist,d)),
        knowledge_snapshot=snapshot(hist,d,source_asof),
        approval_status='DRAFT_NOT_APPROVED')
    for k,x in parts.items():new[k]=pd.concat(x,ignore_index=True)
    for key in ('forecast','schedules','coverage','weekly','workforce'):new[key]['location_id']=ctx.get('location_id','facility_1')
    for key in ("schedules", "workforce"):
        equality = {"check_exact": True} if registration_only else {}
        pd.testing.assert_frame_equal(frozen(old[key]).reset_index(drop=True),
                                      frozen(new[key])[old[key].columns].reset_index(drop=True),
                                      check_dtype=False, **equality)
    validate(new)
    a=shared(old['coverage'])[['block_start_dt','scheduled_trainers']].rename(columns={'scheduled_trainers':'previous_headcount'});b=shared(new['coverage'])[['block_start_dt','scheduled_trainers','required_trainers']].rename(columns={'scheduled_trainers':'revised_headcount'});delta=a.merge(b,on='block_start_dt',how='outer',validate='one_to_one',indicator=True);delta=delta.drop(columns='_merge').fillna({'previous_headcount':0,'revised_headcount':0,'required_trainers':0}).sort_values('block_start_dt');delta['headcount_change']=delta.revised_headcount-delta.previous_headcount;delta['previous_gap']=(delta.required_trainers-delta.previous_headcount).clip(lower=0);delta['revised_gap']=(delta.required_trainers-delta.revised_headcount).clip(lower=0)
    check((delta.loc[delta.block_start_dt<lock,'headcount_change']==0).all(),'Committed headcount changed.')
    def pat(r):return Counter(shared(r['schedules'])[['shift_start','shift_end']].itertuples(index=False,name=None))
    x,y=pat(old),pat(new);m=dict(previous_cost=float(shared(old['weekly']).estimated_labor_cost_usd.sum()),revised_cost=float(shared(new['weekly']).estimated_labor_cost_usd.sum()),previous_gap=float(delta.previous_gap.sum()*.5),revised_gap=float(delta.revised_gap.sum()*.5),changed_slots=int((delta.headcount_change!=0).sum()),added=sum((y-x).values()),removed=sum((x-y).values()),compared_slots=len(delta))
    weekly=new['weekly'].sort_values('week_start').copy();weekly['treatment']=['Committed','Committed','Re-optimized','New week']
    result = dict(run=new,metrics=m,changes=delta,weekly=weekly,decision=str(d.date()),source=source,latest=str(last),demo=demo)
    if registration_only:
        costs, risk = registration_revision_review(old, new, d, lock, end)
        context = new["location_context"]
        model_code = "src/practicum/registration_profile.py"
        new["audit"]["code_sha256"][model_code] = sha(ROOT / model_code)
        new["audit"].update(model_profile=profile, input_contract=context["input_contract"],
                            source_input_sha256=context["adapter_input_sha256"],
                            source_cutoff=context["source_cutoff"], training_cutoff=context["training_cutoff"],
                            calibration=context["calibration"],
                            like_date_cost=costs, protected_risk=risk)
        if risk["warning"]:
            new["warnings"].append(risk["warning"])
        result.update(like_date_cost=costs, protected_risk=risk)
    return result

def excel(result):
    from manager_plan_export import manager_excel_bytes

    run = result['run']
    settings = run['settings']
    return manager_excel_bytes(run, settings.quantile, settings.policy)


def revision_evidence_bytes(result):
    import pandas as pd
    from manager_plan_export import plan_evidence_bytes
    from openpyxl import load_workbook
    from openpyxl.styles import Font,PatternFill
    from workbook_design_v24 import finish_workbook, write_literal_text
    r=result['run'];s=r['settings'];m=result['metrics'];wb=load_workbook(BytesIO(plan_evidence_bytes(r,s.quantile,s.policy)));ws=wb['Headcount by interval'];d=pd.Timestamp(result['decision']);lock=d+pd.Timedelta(days=14);end=lock+pd.Timedelta(days=7)
    for row in ws.iter_rows(min_row=2):
        t=pd.Timestamp(row[0].value);row[5].value='Committed' if t<lock else ('Re-optimized' if t<end else 'New week')
    ws = wb.create_sheet('Update Summary', 1)
    ws.append(['Metric', 'Value'])
    ws.append(['Source'])
    write_literal_text(ws['B2'], result['source'])
    ws.append(['Decision', result['decision']])
    ws.append(['Latest observation', result['latest']])
    internal = r["location_context"].get("purpose") == "internal_planning"
    ws.append(['Mode', 'Internal recommendation · Recorded confirmations' if internal
               else 'Historical/demo' if result['demo'] else 'Proposed draft'])
    ws.append(['Basis', 'Same three overlapping weeks and updated forecast; appended week excluded.'])
    ws.append(['Note', 'Not actual savings or approved roster.'])
    comparison_metrics = (
        ('previous_cost', 'Previous estimated wages ($)'),
        ('revised_cost', 'Updated estimated wages ($)'),
        ('previous_gap', 'Previous forecast gap (trainer-hours)'),
        ('revised_gap', 'Updated forecast gap (trainer-hours)'),
        ('changed_slots', 'Intervals with a headcount change'),
        ('added', 'Additional anonymous shift patterns'),
        ('removed', 'Removed anonymous shift patterns'),
        ('compared_slots', 'Half-hour intervals compared'),
    )
    for key, label in comparison_metrics:
        ws.append([label, m[key]])
    if "like_date_cost" in result:
        costs = result["like_date_cost"]
        ws.append(["Period", "Retained modeled wages ($)", "Revised modeled wages ($)", "Same-date difference ($)"])
        for key, label in (("committed", "Committed dates"), ("editable_overlap", "Editable shared dates"),
                           ("appended_week", "Appended week, no parent comparison")):
            section = costs[key]
            ws.append([label, section["retained_wages_usd"], section["revised_wages_usd"], section["wage_change_usd"]])
            for cell in ws[ws.max_row][1:]:
                cell.number_format = "$#,##0.00"
        ws.append(["Revision 5% allowance", costs["revision_five_percent_status"]])
        ws.append(["Revision budget basis", costs["revision_five_percent_reason"]])
        if result["protected_risk"]["warning"]:
            ws.append(["Protected staffing risk", result["protected_risk"]["warning"]])
    ws.append(['Change in estimated wages ($)', m['revised_cost']-m['previous_cost']])
    ws.append(['Change in forecast gap (trainer-hours)', m['revised_gap']-m['previous_gap']])
    ws=wb.create_sheet('Common slot changes',2);ws.append(list(result['changes'].columns))
    for row in result['changes'].itertuples(index=False,name=None):ws.append([row[0].to_pydatetime(),*row[1:]]);ws.cell(ws.max_row,1).number_format='yyyy-mm-dd hh:mm'
    for ws in [wb[name] for name in ('Headcount by interval','Update Summary','Common slot changes')]:
        ws.freeze_panes='A2';ws.auto_filter.ref=ws.dimensions
        for cell in ws[1]:cell.fill=PatternFill('solid',fgColor='30BE20');cell.font=Font(bold=True,color='000000');ws.column_dimensions[cell.column_letter].width=26
    wb['Update Summary'].column_dimensions['B'].width=85
    summary = wb['Update Summary']
    summary.append(['First editable date', str(lock.date())])
    summary.append(['Audit details', 'See Technical Evidence for saved-plan lineage and assumptions.'])
    finish_workbook(wb,r,s.quantile,s.policy,revision=result)
    wb.active=0;buf=BytesIO();wb.save(buf);wb.close();return buf.getvalue()

def save(result,root=ROOT):
    """Publish a complete new revision atomically; never overwrite a source plan."""
    import shutil
    r=result['run'];validate(r)
    base=roots(root)[1];base.mkdir(parents=True,exist_ok=True)
    revision_id=r.get('audit',{}).get('revision_id',uuid.uuid4().hex)
    stamp=datetime.fromisoformat(r.get('audit',{}).get('created_utc',datetime.now(timezone.utc).isoformat())).strftime('%Y%m%d_%H%M%S')
    folder=base/(stamp+'_'+revision_id)
    pending=base/('.pending_'+uuid.uuid4().hex);pending.mkdir()
    try:
        for k in KEYS:r[k].to_csv(pending/(k+'.csv'),index=False)
        meta=dict(settings=asdict(r['settings']),warnings=r['warnings'],
                  historical_or_demo=result['demo'],approval_status='DRAFT_NOT_APPROVED',
                  source=result['source'],calendar_exceptions=r.get('calendar_exceptions',{}),location_context=r.get('location_context',{}))
        (pending/'notes.json').write_text(json.dumps(meta,indent=2))
        (pending/'revision.xlsx').write_bytes(excel(result))
        audit=dict(r.get('audit',{}),revision_id=revision_id,metrics=result['metrics'])
        audit['artifact_sha256']={p.name:sha(p) for p in pending.iterdir() if p.is_file()}
        (pending/'audit.json').write_text(json.dumps(audit,indent=2))
        check(not folder.exists(),'This revision was already saved; the existing draft was preserved.')
        pending.rename(folder)
    except BaseException:
        shutil.rmtree(pending);raise
    return folder


def compatible_choices(raw):
    valid=[];issues={}
    for pair in sorted(set(zip(raw['weekly'].scenario,raw['weekly'].policy))):
        try:validate(select(raw,*pair));valid.append(pair)
        except (ValueError,KeyError,TypeError,AttributeError) as e:issues[pair]=str(e)
    return valid,issues


def render():
    import streamlit as st
    import pandas as pd
    with st.expander('Recalculate an existing staffing plan · V10.1',expanded=False):
        st.caption('Return here each week with refreshed history. The next 14 days keep their staffing; later weeks are recalculated and one new week is added. This commitment policy is provisional pending operational acceptance. Original plans remain separate.')
        pp=plans()
        if not pp:st.info('Generate and save a native four-week plan first.');return
        folder=st.selectbox('Saved original plan',pp,format_func=lambda x:f'{x.parent.name}/{x.name}',key='v101_folder')
        try:
            raw,hashes=load(folder);pairs,issues=compatible_choices(raw)
            if not pairs:
                st.warning('This saved plan uses an unsupported assignment or paid-hours format. It is preserved. Create a new native headcount plan to replan safely.')
                with st.expander('Compatibility details'):st.write(list(set(issues.values())))
                return
            pair=st.selectbox('Approved scenario / policy',pairs,key='v101_pair');old=select(raw,*pair);d=pd.Timestamp(old['settings'].start)+pd.Timedelta(days=7);st.caption(f'Original {old["settings"].start} · Update {d.date()} · Lock through {(d+pd.Timedelta(days=13)).date()}')
            st.caption('Facility: '+(old.get('location_context') or {}).get('location_id','facility_1')+' · '+(old.get('location_context') or {}).get('timezone','America/New_York'))
            if old['settings'].stale_data_demo_override or d.date()!=date.today():st.warning('Historical/non-current or demo source; recommendation is demonstration only.')
        except Exception as e:
            from gm_guidance_v18 import recovery_message
            st.error(recovery_message(e))
            with st.expander('Technical error for support'):st.code(str(e))
            return
        panel=st.file_uploader('Cumulative provider operating history (CSV .csv or ZIP .zip)',type=['csv','zip'],key='v101_frame');member=st.file_uploader('Completed-month member counts (CSV .csv optional)',type=['csv'],key='v101_members')
        revision_members=st.number_input('Optional forward active-membership assumption for this revision (0 uses historical state)',min_value=0,value=0,step=1,key='v14_revision_members')
        exception_upload=st.file_uploader('Calendar exceptions (CSV .csv optional)',type=['csv'],key='v101_exceptions')
        st.caption('Changes are allowed in the elapsed week and editable future weeks. The next two committed weeks cannot change. Times use HH:MM in 30-minute increments.')
        eb=exception_upload.getvalue() if exception_upload else None
        try:rules=exceptions_from_csv(eb) if eb else {}
        except ValueError as e:st.error(str(e));return
        pb=panel.getvalue() if panel else None;mb=member.getvalue() if member else None
        input_id=(str(folder),pair,tuple(sorted(hashes.items())),hashlib.sha256(pb or b'').hexdigest(),hashlib.sha256(mb or b'').hexdigest(),hashlib.sha256(eb or b'').hexdigest(),revision_members)
        approval_key='v101_approve_'+hashlib.sha256(repr(input_id).encode()).hexdigest()[:20]
        yes=st.checkbox('I am authorized to use this approved original plan and confirm the scenario, 14-day protection, operating hours, holidays including the new week, and wage assumptions.',key=approval_key)
        token=(*input_id,yes)
        if st.button('Generate proposed update',key='v101_run',disabled=not(yes and pb)):
            st.session_state.pop('v101_result',None);st.session_state.pop('v101_saved',None)
            progress=st.status('Preparing the proposed staffing revision…',expanded=True)
            try:
                with progress:
                    st.write('Checking the full history and protecting the next two weeks. Forecasting and optimizing editable weeks…')
                    out=replan(old,pb,mb,approved=yes,source=f'{folder.parent.name}/{folder.name}',exceptions=rules,active_members=revision_members or None)
                    st.write('Reconciling interval headcounts and preparing the revised Excel workbook…')
                    book=excel(out);check(load(folder)[1]==hashes,'Original changed during update.')
                progress.update(label='Proposed headcount revision ready',state='complete',expanded=False)
                st.session_state['v101_result']=(token,out,book)
            except Exception as e:
                progress.update(label='Revision stopped; the original plan is preserved',state='error',expanded=False)
                from gm_guidance_v18 import recovery_message
                st.error(recovery_message(e))
                with st.expander('Technical error for support'):st.code(str(e))
        state=st.session_state.get('v101_result')
        if not state or state[0]!=token:return
        _,out,book=state;m=out['metrics'];st.caption('Same three shared weeks and updated forecast; fourth week excluded.')
        a,b=st.columns(2);a.metric('Original modeled wages',f'${m["previous_cost"]:,.2f}');b.metric('Revised modeled wages',f'${m["revised_cost"]:,.2f}',f'${m["revised_cost"]-m["previous_cost"]:+,.2f}',delta_color='inverse');a,b=st.columns(2);a.metric('Original forecast gap',f'{m["previous_gap"]:.1f} h');b.metric('Revised forecast gap',f'{m["revised_gap"]:.1f} h',f'{m["revised_gap"]-m["previous_gap"]:+.1f} h',delta_color='inverse');st.caption(f'{m["changed_slots"]} changed intervals; +{m["added"]}/−{m["removed"]} anonymous shift patterns. Locked headcount preserved.')
        st.info('Review the protected weeks, changed intervals, forecast gaps and estimated expense below before downloading or saving. Saving creates an unapproved draft; it does not issue a roster.')
        st.caption('The completed week leaves the horizon; the next two weeks are protected, the following week is editable and the final week is newly added.')
        from workbook_design_v24 import workbook_filename
        st.dataframe(out['weekly'],hide_index=True);st.dataframe(out['run']['coverage'][['block_start_dt','scheduled_trainers','required_trainers','uncovered_trainers']],hide_index=True);st.dataframe(out['changes'],hide_index=True);st.download_button('Download revised staffing schedule (Excel .xlsx)',book,file_name=workbook_filename(out['run'],out['run']['settings'].quantile,out['run']['settings'].policy,revision=True),mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',key='v101_download')
        if st.button('Save new unapproved draft for next weekly update',key='v101_save',disabled=st.session_state.get('v101_saved')==token):
            try:check(load(folder)[1]==hashes,'Original changed; regenerate.');path=save(out);st.session_state['v101_saved']=token;st.success('Saved '+path.name)
            except Exception as e:st.error(str(e))
        st.caption('Not observed shortage, real payroll savings, or verified employee roster.')

def self_test():
    import tempfile
    import pandas as pd
    from practicum.stage2_engine import Settings,read_and_validate_panel,run_pipeline
    from openpyxl import load_workbook
    h,_=read_and_validate_panel();o=pd.Timestamp('2026-04-06');d=o+pd.Timedelta(days=7)
    def frame(t):return h[h.block_start_dt<t].to_csv(index=False).encode()
    s=Settings(start=str(o.date()),compare_all_quantiles=False,compare_policies=False);old=run_pipeline(s,panel_source=frame(o));before={k:old[k].copy(deep=True) for k in KEYS};r=replan(old,frame(d),approved=True,source='historical test');check(r['metrics']['compared_slots']==252,'Unexpected shared slots.')
    for k in KEYS:pd.testing.assert_frame_equal(before[k],old[k])
    for bb,ok in [(frame(o),True),(frame(d+pd.Timedelta(days=1)),True),(frame(d),False)]:
        try:replan(old,bb,approved=ok)
        except ValueError:pass
        else:raise AssertionError('Invalid input accepted.')
    wb=load_workbook(BytesIO(revision_evidence_bytes(r)),read_only=True,data_only=True);check(wb.sheetnames[0]=='Start Here' and wb['Headcount by interval'].max_row==337 and wb['Common slot changes'].max_row==253,'Excel mismatch.');wb.close()
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp);folder=save(r,root);loaded,hashes=load(folder,root);second=replan(select(loaded,s.quantile,s.policy),frame(d+pd.Timedelta(days=7)),approved=True);check(second['decision']=='2026-04-20' and second['metrics']['compared_slots']==252,'Second update failed.');check(load(folder,root)[1]==hashes,'Saved draft changed.')
    print('PASS: historical two-cycle update, locked commitments, original immutability, rejected inputs, Excel, saved draft reload.',flush=True);print('First shared-period forecast metrics:',r['metrics'],flush=True)

def install():
    root=Path.cwd();app=root/'app/workforce_planner.py';comp=root/'app/sequential_replanning_v101.py';payload=Path(__file__).read_bytes()
    for p in (app,root/'app/manager_plan_export.py',root/'src/practicum/stage2_engine.py',root/'data/interim/integration/facility_1_core_operating_frame_30min_2025_2026.csv'):check(p.is_file(),'Missing '+str(p))
    original=app.read_bytes();text=original.decode();prior=comp.read_bytes() if comp.exists() else None
    if MARK in text:check(prior==payload,'Existing V10.1 differs; no overwrite.');patched=text
    else:
        check(prior is None,'Existing unknown component: no overwrite.')
        if '# V10_READ_ONLY_HISTORICAL_PREVIEW' in text:anchor='        render_preview()\n';indent='        '
        elif 'render_adaptive_preview()' in text:anchor='    render_adaptive_preview()\n';indent='    '
        else:anchor='    render_setup_run(header)\n';indent='    '
        check(text.count(anchor)==1,'Setup anchor changed. No edits made.');insert=indent+MARK+'\n'+indent+'from sequential_replanning_v101 import render as render_sequential_v101\n'+indent+'render_sequential_v101()\n';patched=text.replace(anchor,anchor+insert,1);check(patched.replace(anchor+insert,anchor,1)==text,'Patch isolation failed.')
    ast.parse(patched);ast.parse(payload.decode())
    def protected():
        files={root/'data/interim/integration/facility_1_core_operating_frame_30min_2025_2026.csv'}
        for base in (root/'app',root/'src',*roots(root)):
            if base.exists():files.update(p for p in base.rglob('*') if p.is_file() and not p.is_symlink() and '__pycache__' not in p.parts and p not in (app,comp) and (base not in (root/'app',root/'src') or p.suffix=='.py'))
        return {str(p):sha(p) for p in files}
    before=protected();backup=root/'outputs/v101_backups'/datetime.now().strftime('%Y%m%d_%H%M%S_%f');backup.mkdir(parents=True);(backup/app.name).write_bytes(original)
    if prior is not None:(backup/comp.name).write_bytes(prior)
    env=dict(os.environ,PYTHONPATH=os.pathsep.join(str(root/k) for k in ('src','app','.')),PYTHONDONTWRITEBYTECODE='1')
    try:
        comp.write_bytes(payload);subprocess.run([sys.executable,'-u','-c','from sequential_replanning_v101 import self_test; self_test()'],cwd=root,env=env,check=True)
        subprocess.run([sys.executable,'-c',"from streamlit.testing.v1 import AppTest; a=AppTest.from_string('from sequential_replanning_v101 import render\\nrender()').run(); assert not a.exception, str(a.exception); print('PASS: Streamlit component startup')"],cwd=root,env=env,check=True)
        check(before==protected() and app.read_bytes()==original,'Protected files changed.');app.write_bytes(patched.encode());check(before==protected(),'Protected files changed after patch.')
    except BaseException:
        if app.read_bytes()==patched.encode():app.write_bytes(original)
        if prior is None:comp.unlink(missing_ok=True)
        else:comp.write_bytes(prior)
        print('INSTALL FAILED: source restored; backup:',backup,flush=True);raise
    print('\n=== V10.1 SEQUENTIAL REPLANNING INSTALLED ===\nPASS: Existing engines, other pages and saved plans unchanged.\nBackup:',backup);print('Setup & Run -> Recalculate an existing staffing plan. If historical V10 exists, choose Update an existing plan first.')

if __name__=='__main__':install()
