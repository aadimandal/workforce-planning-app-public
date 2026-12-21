"""Aggregate-only membership feasibility; never manufacture subscription outcomes."""
from pathlib import Path
import json
import numpy as np
import pandas as pd
from practicum.v12_business import ids,money,facility_1_id

ADDITIONAL_TABLES={
 'identifier_crosswalk':{'grain':'One source-system entity to stable-key mapping','key':['location_id','source_system','entity_kind','source_key'],'fields':['stable_key','effective_at','recorded_at'],'entity_kinds':['location','paying_account','subscription','episode','athlete','staff']},
 'membership_snapshot':{'grain':'One archived location/month active-count snapshot','key':['location_id','month_end'],'fields':['active_members','recorded_at','definition_version']},
 'membership_episode':{'grain':'One subscription episode','key':['location_id','subscription_id','episode_id'],'fields':['paying_account_key','start_at','end_at','plan_key','recorded_at'],'nullable':['end_at']},
 'membership_status_event':{'grain':'One effective membership status change','key':['location_id','event_id'],'fields':['subscription_id','episode_id','effective_at','recorded_at','status','reason','transfer_group_id'],'statuses':['active','frozen','cancel_scheduled','terminated','reactivated','transferred_out','transferred_in']},
 'booking_event':{'grain':'One booking status event','key':['location_id','booking_event_id'],'fields':['booking_id','subscription_id','athlete_key','session_start','session_end','created_at','effective_at','recorded_at','status','service_class'],'statuses':['confirmed','cancelled','attended','no_show'],'service_classes':['membership_trainer_led','self_guided','private','camp','other','legacy_core_proxy']},
 'attendance':{'grain':'One attendance outcome per booking','key':['location_id','booking_id'],'fields':['attended_at','status','recorded_at'],'statuses':['attended','no_show','unknown']},
 'credit_ledger':{'grain':'One signed credit movement','key':['location_id','credit_event_id'],'fields':['subscription_id','effective_at','recorded_at','quantity','event_type'],'statuses':['issued','redeemed','expired','reversed']},
 'availability_or_denial_event':{'grain':'One recorded capacity/access request','key':['location_id','request_id'],'fields':['requested_at','service_at','recorded_at','status','requested_athletes'],'statuses':['fulfilled','denied_capacity','denied_other','unknown']},
 'payment_fact':{'grain':'One posted/reversed payment line','key':['location_id','payment_line_id'],'fields':['subscription_id','posted_at','recorded_at','net_amount','currency','status','reversal_of_id'],'statuses':['posted','failed','reversed','refunded']},
 'paid_shift_fact':{'grain':'One paid duty interval or explicitly referenced adjustment','key':['location_id','payroll_line_id'],'fields':['staff_key','start_at','end_at','recorded_at','duty_role','paid_hours','gross_pay','status','reversal_of_id'],'statuses':['posted','reversed','corrected'],'amount_definition':'gross_pay is signed; negative adjustments require reversed/corrected status and reference. Paid hours are nonnegative interval hours; do not sum reversal lines as additional work.'}}

def churn_feasibility(available):
    required={'membership_episode','membership_status_event'}
    if not required<=set(available):return dict(verdict='Descriptive retention analysis only',predictive_churn_feasible=False,
        missing=sorted(required-set(available)),reason='No authoritative subscription episodes and effective/recorded status history. Aggregate churn events, payment clients and booking athletes cannot define active eligible subscriptions or true termination labels.')
    return dict(verdict='Requires outcome and known-at audit',predictive_churn_feasible=False,missing=[],reason='Presence alone is insufficient: validate subscription grain, freeze/transfer/reactivation logic, known-at timestamps and right-censored 30-day outcomes before fitting any model.')

def local_audit(root,folder):
    root=Path(root);folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    raw=root/'data/raw'
    pay=pd.read_csv(raw/'financial_exports/membership_revenue.csv',usecols=['Customer ID','Business','Client ID','Date','Membership','Revenue'],dtype='string')
    account=facility_1_id(pay);pay['Customer ID']=ids(pay['Customer ID']);pay['Client ID']=ids(pay['Client ID']);pay=pay[pay['Customer ID']==account].copy()
    reg=pd.read_csv(raw/'bookings/registration_fact__2026-09-05.csv',usecols=['Customer ID','Client ID','Athlete ID','Registration ID','Session ID','Attendance ID','Status ID','Registration Date ID'],dtype='string')
    for c in reg:reg[c]=ids(reg[c])
    reg=reg[reg['Customer ID']==account].copy()
    clients=set(pay['Client ID'].dropna());regclients=set(reg['Client ID'].dropna());valid=reg.dropna(subset=['Client ID','Athlete ID'])
    pairs=valid[['Client ID','Athlete ID']].drop_duplicates();family=pairs.groupby('Client ID')['Athlete ID'].nunique()
    reverse=pairs.groupby('Athlete ID')['Client ID'].nunique()
    entity=dict(payment_clients=len(clients),registration_clients=len(regclients),registration_athletes=reg['Athlete ID'].nunique(),
        payment_clients_linking_registration_clients=len(clients&regclients),registration_rows_linking_payment_client=int(reg['Client ID'].isin(clients).sum()),
        clients_linked_to_multiple_athletes=int((family>1).sum()),athletes_linked_to_multiple_clients=int((reverse>1).sum()),
        duplicate_registration_keys=int(reg.duplicated(['Registration ID']).sum()),subscription_ids_available=False,
        subscription_episodes_available=False,membership_known_at_available=False,cancellation_status_dictionary_available=False,
        note='These are warehouse client/athlete relationships, not proven membership-subscription ownership or active-at-date eligibility.')
    monthly=pd.read_csv(root/'data/interim/integration/monthly_membership_demand_panel.csv',parse_dates=['month'])
    monthly=monthly[monthly.location.str.casefold().isin(['facility_1','facility 2','facility 2','f2'])].copy()
    monthly[['location','month','active_members','membership_change_1m','membership_change_3m','membership_change_6m']].to_csv(folder/'monthly_membership_trends.csv',index=False)
    churn=pd.read_csv(raw/'financial_exports/churn_renewals_new.csv',usecols=['Customer ID','Date','Membership','Membership Category','Total Renewals','Total Purchases','Total Churn','Churn Rate'],dtype='string')
    churn['Customer ID']=ids(churn['Customer ID']);churn=churn[churn['Customer ID']==account].copy()
    churn['month']=pd.to_datetime(churn.Date,errors='coerce',format='mixed').dt.to_period('M').dt.to_timestamp()
    cutoff=pd.Timestamp('2026-10-01');excluded=int((churn.month>=cutoff).sum()+churn.month.isna().sum());churn=churn[churn.month<cutoff]
    for c in ['Total Renewals','Total Purchases','Total Churn']:churn[c]=money(churn[c])
    flows=churn.groupby('month')[['Total Renewals','Total Purchases','Total Churn']].sum(min_count=1).rename(columns={'Total Renewals':'reported_renewal_events','Total Purchases':'reported_purchase_events','Total Churn':'reported_churn_events'})
    west=monthly[monthly.location.str.casefold()=='facility_1'][['month','active_members']].sort_values('month').copy()
    west['previous_snapshot_count']=west.active_members.shift();west['snapshot_net_change']=west.active_members.diff()
    card=west.merge(flows,on='month',how='left');card['unreconciled_snapshot_vs_purchase_minus_churn']=card.snapshot_net_change-(card.reported_purchase_events-card.reported_churn_events)
    card['verified_churn_rate']=np.nan;card['interpretation']='Snapshot and reported product-event grains differ; residual is a diagnostic, not unexplained company churn.'
    card['location_id']='facility_1';card.to_csv(folder/'membership_scorecard.csv',index=False)
    counts=reg.groupby('Client ID').size()
    segments=pd.cut(counts,bins=[0,1,5,20,np.inf],labels=['1 registration','2–5 registrations','6–20 registrations','21+ registrations']).value_counts(sort=False).rename_axis('all_history_booking_account_activity').reset_index(name='accounts')
    segments['location_id']='facility_1';segments['limitation']='All extracted dates/services; not active-member engagement, visit frequency, recency or churn risk.';segments.to_csv(folder/'booking_account_segments.csv',index=False)
    dates=pd.read_csv(raw/'lookups/date_dim__2026-09-05.csv',usecols=['Date ID','Full Date'],dtype='string');dates['Date ID']=ids(dates['Date ID'])
    sessions=pd.read_csv(raw/'bookings/session_dim__2026-09-05.csv',usecols=['Session ID','Session Date ID'],dtype='string')
    for c in sessions:sessions[c]=ids(sessions[c])
    sessions=sessions.merge(dates,left_on='Session Date ID',right_on='Date ID',validate='many_to_one')
    attendance=pd.read_csv(raw/'bookings/attendance_dim__2026-09-05.csv',dtype='string');attendance['Attendance ID']=ids(attendance['Attendance ID'])
    activity=reg.merge(sessions,on='Session ID',validate='many_to_one').merge(attendance,on='Attendance ID',how='left',validate='many_to_one')
    activity['service_date']=pd.to_datetime(activity['Full Date'],errors='coerce');asof=pd.Timestamp('2026-09-01')
    activity=activity[activity.service_date<asof].copy();activity['month']=activity.service_date.dt.to_period('M').dt.to_timestamp()
    activity['checked_in']=activity['Attendance Status'].eq('Checked In');activity['no_show']=activity['Attendance Status'].eq('No Show')
    attendance_month=activity.groupby('month').agg(registrations=('Registration ID','size'),checked_in_registrations=('checked_in','sum'),no_show_registrations=('no_show','sum'))
    attendance_month['location_id']='facility_1';attendance_month['interpretation']='All-service registration outcomes; not member retention or credit utilization.'
    attendance_month.to_csv(folder/'monthly_registration_attendance.csv')
    pay['date']=pd.to_datetime(pay.Date,errors='coerce',format='mixed');pay['amount']=money(pay.Revenue)
    paid_accounts=set(pay.loc[(pay.date>=pd.Timestamp('2026-08-01'))&(pay.date<asof)&(pay.amount>0),'Client ID'].dropna())
    last=activity.loc[activity.checked_in].groupby('Client ID').service_date.max()
    recent=pd.Series({key:(asof-last[key]).days if key in last else np.nan for key in paid_accounts},dtype=float)
    labels=pd.cut(recent,bins=[-1,7,30,90,np.inf],labels=['1–7 days','8–30 days','31–90 days','91+ days']).astype('string').fillna('No recorded checked-in history')
    engagement=labels.value_counts().rename_axis('days_since_last_checked_in_registration').reset_index(name='positive_august_payment_accounts')
    engagement['location_id']='facility_1';engagement['interpretation']='Retrospective all-service family/account activity among positive-paying clients, not active subscriptions, unique athlete visits or churn risk.'
    engagement.to_csv(folder/'retrospective_account_engagement.csv',index=False)
    report=dict(churn_feasibility([]),location_id='facility_1',entity_audit=entity,aggregate_flow_future_or_incomplete_rows_excluded=excluded,
        reported_product_event_duplicate_keys=int(churn.duplicated(['Customer ID','month','Membership','Membership Category']).sum()),
        available_descriptive=['Authoritative prepared monthly active-count trends','Reported aggregate purchase/renewal/churn events under unconfirmed product definitions','Booking account-to-athlete cardinalities','All-service registration attendance and retrospective positive-paying-account recency'],
        unavailable=['Confirmed company churn denominator','Cohort retention heatmap','Subscription tenure','Reactivations and transfers','Credit issuance/redemption/utilization','Denied bookings','As-of member engagement','Validated predictive risk'],
        model_training_performed=False,payment_inactivity_used_as_churn=False,personal_records_exported=False,
        additional_request=ADDITIONAL_TABLES,
        facility_2='Prepared monthly membership series exists; no validated Facility 2 operating frame or approved hours/service crosswalk is available. No cross-location forecast deployment claim.')
    (folder/'feasibility.json').write_text(json.dumps(report,indent=2));return report

def retention_economics(member_months,contribution,intervention_cost,eligible_members=None,duration=1):
    v=np.array([member_months,contribution,intervention_cost,duration],float)
    if not np.isfinite(v).all() or (v[:3]<0).any() or duration<=0:raise ValueError('Use finite nonnegative assumptions and positive duration.')
    if eligible_members is not None and (not np.isfinite(eligible_members) or eligible_members<=0):raise ValueError('Eligible memberships must be positive.')
    break_even=None if contribution==0 else intervention_cost/contribution
    return dict(conditional_net_benefit=member_months*contribution-intervention_cost,
        break_even_incremental_member_months=break_even,maximum_intervention_expenditure=member_months*contribution,
        required_incremental_retention_share=None if break_even is None or eligible_members is None else break_even/(eligible_members*duration),
        interpretation='Assumptions only: incremental retained months are not predicted risk or causal intervention success. Contribution already excludes its stated variable costs; do not subtract those costs again.')
