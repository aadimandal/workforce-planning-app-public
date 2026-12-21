"""Local aggregate demand and financial evidence; no personal records exported."""
from pathlib import Path
import hashlib,json
import numpy as np
import pandas as pd

from practicum.stage2_engine import Settings,read_and_validate_panel,MEM_COLS

def money(series):
    return pd.to_numeric(series.astype('string').str.replace(r'[,$\s]','',regex=True).str.replace(r'^\((.*)\)$',r'-\1',regex=True),errors='coerce')

def ids(series):return series.astype('string').str.strip().str.replace(',','',regex=False).str.replace(r'\.0$','',regex=True)

def facility_1_id(memberships):
    keys=ids(memberships.loc[memberships.Business.str.strip().str.casefold().eq('practice facility 1'),'Customer ID']).dropna().unique()
    if len(keys)!=1:raise ValueError('Facility 1 account must be uniquely identified.')
    return keys[0]

def dataset_inventory(root):
    dates=pd.read_csv(Path(root)/'data/raw/lookups/date_dim__2026-09-05.csv',usecols=['Date ID','Full Date'])
    dates['Date ID']=ids(dates['Date ID']);date_map=dates.set_index('Date ID')['Full Date']
    grain={
      'revenue_fact':'Revenue ID, transaction/product event; date/time and account foreign keys',
      'membership_revenue':'Exported payment line; Client ID/account/date/plan; no unique transaction ID',
      'hourly_pay_details':'Exported employee shift/pay line; account + staff + date + start/end',
      'churn_renewals_new':'Account/month/membership category aggregate; emails are excluded',
      'registration_fact':'Registration ID; Session ID, Client ID, Athlete ID and booking timestamp keys',
      'session_dim':'Session ID; session date/start/end foreign keys',
      'staff_dim':'Account + Staff ID; roles incomplete',
      'shift_dim':'Shift ID; date/time keys; no unique employee attribution alone',
      'staff_performance_fact':'Staff Performance ID; account/staff/shift/task bridge',
      'date_dim':'Date ID; Full Date', 'time_dim':'Time ID; Full Time',
      'attendance_dim':'Attendance ID; label', 'locations_dim':'Location ID; account',
      'resource_dim':'Resource ID; account', 'monthly_active_members':'Account/month/membership type; potential overlapping categories',
      'weekly_active_members':'Account/week aggregate', 'lessons_resource_availability':'Account/resource/date/window; short forward extract, not measured lost demand'}
    rows=[]
    for p in sorted((Path(root)/'data/raw').rglob('*.csv')):
        f=pd.read_csv(p,low_memory=False);name=p.stem.split('__')[0]
        coverage={}
        for c in ['Date','Full Date','Week Start','Month','Session Date','Session Date ID','Shift Date ID','Registration Date ID']:
            if c not in f:continue
            values=ids(f[c]).map(date_map) if c.endswith(' ID') else f[c]
            parsed=pd.to_datetime(values,errors='coerce',format='mixed')
            if parsed.notna().any():coverage[c]=dict(start=str(parsed.min()),end=str(parsed.max()),unresolved=int(parsed.isna().sum()))
        rows.append(dict(file=str(p.relative_to(root)),rows=len(f),columns=list(f),grain=grain.get(name,'Requires data-owner definition'),
                         date_coverage=coverage or 'Dimension/non-temporal export; coverage comes from the referencing fact table.',
                         sha256=hashlib.sha256(p.read_bytes()).hexdigest(),pii_columns=[c for c in f if any(x in c.lower() for x in ['email','name','birth','gender','phone','lat','lng'])]))
    return rows

def demand_intelligence(root,folder):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    h,_=read_and_validate_panel();t=h.block_start_dt.dt
    current=h[((t.dayofweek<5)&t.hour.between(14,19))|((t.dayofweek>=5)&t.hour.between(10,15))].copy()
    current['weekday_num']=current.block_start_dt.dt.dayofweek;current['time']=current.block_start_dt.dt.strftime('%H:%M')
    current['trainer_need_proxy']=np.maximum(2,np.ceil(current.core_registrations_load/4))
    heat=current.groupby(['weekday_num','time']).agg(observed_intervals=('core_registrations_load','size'),mean_athletes=('core_registrations_load','mean'),
        q90_athletes=('core_registrations_load',lambda x:x.quantile(.9)),mean_trainer_need=('trainer_need_proxy','mean'),
        q90_trainer_need=('trainer_need_proxy',lambda x:x.quantile(.9)),std_athletes=('core_registrations_load','std'),
        mean_core_sessions=('core_active_sessions','mean')).reset_index()
    heat.to_csv(folder/'time_of_week.csv',index=False)
    current['month']=current.block_start_dt.dt.to_period('M').astype(str)
    monthly=current.groupby('month').agg(observed_intervals=('core_registrations_load','size'),athlete_half_hours=('core_registrations_load','sum'),
        mean_athletes=('core_registrations_load','mean'),mean_members=('active_members','mean'),
        trainer_hours_proxy=('trainer_need_proxy',lambda x:x.sum()*.5)).reset_index()
    monthly.to_csv(folder/'monthly_demand.csv',index=False)
    comparisons=[]
    for daytype,start,end in [('weekday',16,19),('weekend',10,13)]:
        g=current[(current.weekday_num<5) if daytype=='weekday' else (current.weekday_num>=5)]
        peak=g.block_start_dt.dt.hour.between(start,end-1)
        paired=[]
        for day,dayframe in g.groupby(g.block_start_dt.dt.normalize()):
            if len(dayframe)!=12:continue
            mask=dayframe.block_start_dt.dt.hour.between(start,end-1)
            paired.append(dict(week=day-pd.Timedelta(days=day.dayofweek),difference=dayframe.loc[mask,'core_registrations_load'].mean()-dayframe.loc[~mask,'core_registrations_load'].mean()))
        weekly=pd.DataFrame(paired).groupby('week').difference.mean().to_numpy();rng=np.random.default_rng(42);samples=[]
        for _ in range(2000):
            starts=rng.integers(len(weekly),size=int(np.ceil(len(weekly)/4)))
            indices=np.concatenate([(s+np.arange(4))%len(weekly) for s in starts])[:len(weekly)];samples.append(weekly[indices].mean())
        low,high=np.quantile(samples,[.025,.975])
        comparisons.append(dict(day_type=daytype,proposed_peak=f'{start:02}:00–{end:02}:00',peak_mean=float(g.loc[peak,'core_registrations_load'].mean()),
            other_mean=float(g.loc[~peak,'core_registrations_load'].mean()),peak_observations=int(peak.sum()),other_observations=int((~peak).sum()),
            complete_day_week_clusters=len(weekly),paired_peak_difference=float(weekly.mean()),block_bootstrap_95_low=float(low),block_bootstrap_95_high=float(high)))
    pd.DataFrame(comparisons).to_csv(folder/'peak_hypotheses.csv',index=False)
    top=heat.sort_values(['q90_trainer_need','std_athletes'],ascending=False).head(12)
    top.to_csv(folder/'priority_intervals.csv',index=False)
    bookings=pd.read_csv(Path(root)/'data/raw/bookings/registration_fact__2026-09-05.csv',low_memory=False)
    memberships=pd.read_csv(Path(root)/'data/raw/financial_exports/membership_revenue.csv',low_memory=False)
    bookings=bookings[ids(bookings['Customer ID'])==facility_1_id(memberships)]
    labels=pd.read_csv(Path(root)/'data/raw/bookings/attendance_dim__2026-09-05.csv')
    bookings['Attendance ID']=ids(bookings['Attendance ID']);labels['Attendance ID']=ids(labels['Attendance ID'])
    att=bookings.merge(labels,on='Attendance ID',how='left',validate='many_to_one').groupby('Attendance Status',dropna=False).size().rename('registration_records').reset_index()
    att.to_csv(folder/'attendance_all_services.csv',index=False)
    dates=pd.read_csv(Path(root)/'data/raw/lookups/date_dim__2026-09-05.csv',usecols=['Date ID','Full Date'])
    dates['Date ID']=ids(dates['Date ID']);date_map=dates.set_index('Date ID')['Full Date'];sessions=pd.read_csv(Path(root)/'data/raw/bookings/session_dim__2026-09-05.csv')
    bookings['Session ID']=ids(bookings['Session ID']);sessions['Session ID']=ids(sessions['Session ID'])
    b=bookings.merge(sessions[['Session ID','Session Date ID']],on='Session ID',how='left',validate='many_to_one')
    booked=pd.to_datetime(ids(b['Registration Date ID']).map(date_map),errors='coerce');service=pd.to_datetime(ids(b['Session Date ID']).map(date_map),errors='coerce')
    lead=(service-booked).dt.days;valid=lead[lead>=0]
    info=dict(history_start=str(current.block_start_dt.min()),history_end=str(current.block_start_dt.max()),operating_intervals=len(current),
        member_min=float(current.active_members.min()),member_max=float(current.active_members.max()),
        slots_demand_at_32=int((current.core_registrations_load>=32).sum()),
        slots_core_sessions_at_eight=int((current.core_active_sessions>=8).sum()),
        booking_lead_days_median=float(valid.median()),booking_lead_days_p90=float(valid.quantile(.9)),
        booking_share_at_least_60_days=float((valid>=60).mean()),invalid_or_missing_booking_leads=int(len(lead)-len(valid)),
        credit_utilization='Unavailable: no reliable issued/redeemed credit ledger or expiry denominator.',
        trainer_utilization='Unavailable: historical trainer-only on-duty headcount is not verified.',
        cancellation_rate='Unavailable: registration Status ID lacks an authoritative cancellation mapping.',
        location_scope='Facility 1 operating panel; cross-location financial totals do not establish comparable session demand.',
        censored_demand='At/above capacity signals possible censoring; turned-away customers are unobserved.',
        measures='Half-hour athlete loads are exposure measures, not unique visits. Attendance table counts registrations across all services.')
    (folder/'summary.json').write_text(json.dumps(info,indent=2));return info

def financial_intelligence(root,folder):
    root=Path(root);folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);base=root/'data/raw/financial_exports'
    member=pd.read_csv(base/'membership_revenue.csv',low_memory=False);key=facility_1_id(member)
    pay=pd.read_csv(base/'hourly_pay_details.csv',low_memory=False);rev=pd.read_csv(base/'revenue_fact.csv',low_memory=False)
    member=member[ids(member['Customer ID'])==key].copy();pay=pay[ids(pay['Customer ID'])==key].copy();rev=rev[ids(rev['Customer ID'])==key].copy()
    if rev['Revenue ID'].duplicated().any():raise ValueError('Revenue IDs are duplicated; financial reconciliation stopped.')
    date=pd.read_csv(root/'data/raw/lookups/date_dim__2026-09-05.csv',usecols=['Date ID','Full Date']);date['Date ID']=ids(date['Date ID']);rev['Date ID']=ids(rev['Date ID']);rev=rev.merge(date,on='Date ID',how='left',validate='many_to_one')
    for frame,col in [(member,'Date'),(pay,'Date'),(rev,'Full Date')]:frame['date']=pd.to_datetime(frame[col],errors='coerce')
    complete_end=min(member.date.max(),pay.date.max(),rev.date.max()).to_period('M').to_timestamp()
    # Latest observed month is conservatively incomplete, even if an export happens on its last day.
    for f in (member,pay,rev):
        f.drop(f[f.date>=complete_end].index,inplace=True);f['month']=f.date.dt.to_period('M').astype(str)
    staff=pd.read_csv(root/'data/raw/staffing/staff_dim__2026-09-05.csv',low_memory=False)
    staff=staff[ids(staff['Customer ID'])==key][['Staff ID','Staff Role']].copy();staff['Staff ID']=ids(staff['Staff ID'])
    if staff['Staff ID'].duplicated().any():raise ValueError('Ambiguous staff role lookup.')
    pay['Staff ID']=ids(pay['Staff ID']);pay=pay.merge(staff,on='Staff ID',how='left',validate='many_to_one')
    pay['pay']=money(pay['Amount Earned']);pay['hours']=money(pay['Shift Duration'])
    pay['verified_trainer']=pay['Staff Role'].fillna('').str.casefold().eq('instructor')
    pay['known_excluded']=pay['Staff Type'].fillna('').str.casefold().eq('admin')|pay['Staff Role'].fillna('').str.casefold().eq('manager')
    pay['unclassified']=~pay.verified_trainer&~pay.known_excluded
    rev['amount']=money(rev['Total Without Tax']);member['amount']=money(member['Revenue'])
    quality={label:dict(invalid_amount_rows=int(f[col].isna().sum()),affected_months=sorted(f.loc[f[col].isna(),'month'].dropna().unique().tolist())) for label,f,col in [('payroll',pay,'pay'),('transactions',rev,'amount'),('membership',member,'amount')]}
    monthly=rev.groupby('month').agg(transaction_amount_ex_tax=('amount','sum'),transaction_records=('amount','size'),negative_transaction_amount=('amount',lambda x:x[x<0].sum())).reset_index()
    p=pay.groupby('month').agg(all_staff_export_pay=('pay','sum'),all_staff_export_hours=('hours','sum')).reset_index();monthly=monthly.merge(p,on='month',how='outer',validate='one_to_one')
    for label,mask in [('verified_trainer',pay.verified_trainer),('known_excluded',pay.known_excluded),('unclassified_staff',pay.unclassified)]:
        monthly=monthly.merge(pay[mask].groupby('month')['pay'].sum().rename(label+'_pay'),on='month',how='left',validate='one_to_one')
    monthly=monthly.merge(member.groupby('month')['amount'].sum().rename('membership_payment_amount'),on='month',how='outer',validate='one_to_one')
    monthly['all_staff_pay_to_transactions']=monthly.all_staff_export_pay/monthly.transaction_amount_ex_tax.replace(0,np.nan)
    monthly['transaction_amount_per_all_staff_hour']=monthly.transaction_amount_ex_tax/monthly.all_staff_export_hours.replace(0,np.nan)
    for label in quality:
        monthly[label+'_incomplete_amounts']=monthly.month.isin(quality[label]['affected_months'])
    invalid=monthly.payroll_incomplete_amounts|monthly.transactions_incomplete_amounts
    monthly.loc[invalid,['all_staff_pay_to_transactions','transaction_amount_per_all_staff_hour']]=np.nan
    monthly.sort_values('month').to_csv(folder/'observed_monthly_financials.csv',index=False)
    mf=member[member['Membership Payment Frequency'].astype(str).str.casefold().eq('monthly')]
    clientmonths=mf.groupby(['month','Client ID'])['amount'].sum();positive=clientmonths[clientmonths>0]
    recent_start=complete_end-pd.DateOffset(months=3);recent=mf[mf.date>=recent_start]
    recent_clients=recent.groupby(['month','Client ID'])['amount'].sum();recent_positive=recent_clients[recent_clients>0]
    pricing=mf.groupby(['Membership','Membership Payment Frequency']).agg(payment_records=('amount','size'),median_observed_payment=('amount','median'),net_payment_amount=('amount','sum')).reset_index()
    pricing.to_csv(folder/'observed_plan_payments.csv',index=False)
    duplicates=pay.duplicated(['Staff ID','date','Shift Start Time','Shift End Time']).sum()
    churn=pd.read_csv(base/'churn_renewals_new.csv',low_memory=False);churn=churn[ids(churn['Customer ID'])==key].copy()
    churn['date']=pd.to_datetime(churn.Date,errors='coerce');future_churn=int((churn.date>=complete_end).sum())
    churn=churn[churn.date<complete_end];churn['month']=churn.date.dt.to_period('M').astype(str)
    for c in ['Total Renewals','Total Purchases','Total Churn']:churn[c]=money(churn[c])
    churn.groupby('month')[['Total Renewals','Total Purchases','Total Churn']].sum(min_count=1).to_csv(folder/'reported_membership_events.csv')
    summary=dict(complete_period_end_exclusive=str(complete_end.date()),amount_quality=quality,excluded_future_or_incomplete_churn_rows=future_churn,
        monthly_payment_proxy=float(recent.amount.sum()/len(recent_positive)) if len(recent_positive) and not quality['membership']['invalid_amount_rows'] else None,
        monthly_payment_proxy_period=[str(recent_start.date()),str(complete_end.date())],
        all_history_monthly_payment_proxy=float(mf.amount.sum()/len(positive)) if len(positive) else None,
        positive_paying_client_months=len(positive),trainer_role_verified_rows=int(pay.verified_trainer.sum()),payroll_rows=len(pay),
        unclassified_staff_rows=int(pay.unclassified.sum()),duplicate_shift_keys=int(duplicates),
        trainer_labor_cost_ratio=None,revenue_per_trainer_hour=None,actual_vs_modeled_trainer_savings=None,
        definitions=['Amounts are known-value export subtotals; missing-value counts and affected months are reported. Ratios are unavailable in affected months.',
            'Transaction amount excluding tax is an export measure; accounting revenue recognition is unverified.',
            'Membership payments overlap transaction exports and must not be added to transaction amounts.',
            'Observed plan payments include discounts, partial payments and timing; they are not verified list prices.',
            'Only explicit Instructor roles qualify for the verified trainer subset; role missingness prevents a total trainer-payroll estimate.',
            'All-staff ratios are separate broad proxies and include staff outside the trainer model.',
            'No incremental contribution, retention causality or session-level subscription attribution is identified.'],
        blockers=['Trainer/front-desk role mapping incomplete','No reliable credit issuance/redemption ledger','Product dimension missing for paid/private-service revenue classification','Contribution margins and causal retention effects unverified'])
    (folder/'summary.json').write_text(json.dumps(summary,indent=2));return summary

def pareto_frontier(frame,cost='modeled_cost_usd',shortage='shortage_trainer_hours'):
    out=frame.copy();flags=[]
    for _,r in frame.iterrows():flags.append(bool(((frame[cost]<=r[cost])&(frame[shortage]<=r[shortage])&((frame[cost]<r[cost])|(frame[shortage]<r[shortage]))).any()))
    out['dominated']=flags;return out

def break_even(extra_cost,booking_contribution,member_contribution,retained_months):
    if extra_cost<0:raise ValueError('Use a nonnegative additional cost.')
    if booking_contribution<=0 or member_contribution<=0 or retained_months<=0:raise ValueError('Positive incremental contribution and months are required.')
    return dict(incremental_paid_bookings=int(np.ceil(extra_cost/booking_contribution)),
                incremental_retained_members=int(np.ceil(extra_cost/(member_contribution*retained_months))))
