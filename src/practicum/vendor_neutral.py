"""Vendor-neutral 30-minute membership-load export, with explicit completeness."""
from io import BytesIO
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
from practicum.replanning_validation import operating_slots
from practicum.stage2_engine import MEM_COLS

REQUIRED=('location_id','interval_start','membership_athlete_load','source_as_of','location_timezone','coverage_start','coverage_end_exclusive')
TIMEZONE='America/New_York'

def parse_instant(values):
    text=values.astype('string')
    if not text.str.contains(r'(?:Z|[+-]\d{2}:\d{2})$',regex=True,na=False).all():
        raise ValueError('Timestamps require RFC3339 timezone offsets or Z; naive local timestamps are prohibited.')
    parsed=pd.to_datetime(text,utc=True,errors='coerce')
    if parsed.isna().any():raise ValueError('Invalid timestamp.')
    return parsed

def compile_interval_export(raw,settings,location_id,active_members,history=None):
    if not np.isfinite(active_members) or active_members<=0 or active_members!=int(active_members):
        raise ValueError('Active membership must be a positive whole number.')
    f=pd.read_csv(BytesIO(raw),dtype={'location_id':'string'})
    missing=set(REQUIRED)-set(f)
    if missing:raise ValueError('Missing fields: '+', '.join(sorted(missing)))
    f=f[f.location_id==str(location_id)].copy()
    if f.empty:raise ValueError('Selected location is absent.')
    if f.location_timezone.nunique()!=1:raise ValueError('A location needs one IANA timezone.')
    zone=str(f.location_timezone.iloc[0]);ZoneInfo(zone)
    starts=parse_instant(f.interval_start);asof=parse_instant(f.source_as_of)
    if asof.nunique()!=1:raise ValueError('Use one source-as-of instant per export.')
    if asof.iloc[0]>pd.Timestamp.now(tz='UTC'):raise ValueError('Source-as-of cannot be in the future.')
    if (starts>=asof.iloc[0]).any():raise ValueError('Historical interval exports cannot contain future service intervals.')
    local=starts.dt.tz_convert(zone).dt.tz_localize(None)
    if ((local.dt.minute%30!=0)|(local.dt.second!=0)|(local.dt.microsecond!=0)).any():raise ValueError('Intervals must begin exactly on half-hour boundaries.')
    if local.duplicated().any():raise ValueError('Duplicate or DST-ambiguous local intervals; use a reviewed location calendar.')
    load=pd.to_numeric(f.membership_athlete_load,errors='coerce')
    if not np.isfinite(load).all() or (load<0).any() or (load!=np.floor(load)).any():raise ValueError('Membership load must be a nonnegative whole number; blank is not zero.')
    if f.coverage_start.nunique()!=1 or f.coverage_end_exclusive.nunique()!=1:raise ValueError('Use one declared coverage window per export.')
    first=pd.Timestamp(f.coverage_start.iloc[0]);end=pd.Timestamp(f.coverage_end_exclusive.iloc[0])
    if first.tzinfo or end.tzinfo or first!=first.normalize() or end!=end.normalize() or first>=end:raise ValueError('Coverage bounds must be ordered local dates.')
    if end>asof.iloc[0].tz_convert(zone).tz_localize(None):raise ValueError('Coverage cannot extend past the source-as-of cutoff.')
    expected=operating_slots(settings,first,(end-first).days)
    if set(local)!=set(expected):raise ValueError('Export must contain every selected operating interval, including explicit zero loads, with no outside-hours records.')
    panel=pd.DataFrame({'block_start_dt':local.to_numpy(),'core_registrations_load':load.to_numpy()}).sort_values('block_start_dt')
    panel['month']=panel.block_start_dt.dt.to_period('M').dt.to_timestamp()
    known=pd.DataFrame(columns=['month',*MEM_COLS]) if history is None else history[['month',*MEM_COLS]].sort_values('month').drop_duplicates('month',keep='last')
    completed_before=asof.iloc[0].tz_convert(zone).tz_localize(None).to_period('M').to_timestamp()
    known=known[known.month<completed_before]
    panel=panel.merge(known,on='month',how='left',validate='many_to_one')
    missing_months=panel.loc[panel.active_members.isna(),'month'].dt.strftime('%Y-%m').unique().tolist()
    return dict(panel=panel,membership_assumption=int(active_members),source_as_of=str(asof.iloc[0]),timezone=zone,
        missing_historical_membership_months=missing_months,
        warnings=['Current membership count is a forward scenario assumption; it never fabricates historical monthly snapshots.']+
        (['Historical membership snapshots are missing for: '+', '.join(missing_months)] if missing_months else []))

def synthetic_export(settings,location_id='facility-demo',days=28):
    stamps=operating_slots(settings,days=days).tz_localize(TIMEZONE)
    load=(2+(stamps.hour%5))*2
    asof=stamps.max()+pd.Timedelta(hours=12)
    return pd.DataFrame(dict(location_id=location_id,interval_start=[t.isoformat() for t in stamps],
        membership_athlete_load=load,source_as_of=asof.isoformat(),location_timezone=TIMEZONE,
        coverage_start=settings.start,coverage_end_exclusive=str((pd.Timestamp(settings.start)+pd.Timedelta(days=days)).date())))

def data_specification():
    return dict(version='1.0',minimum_grain='One location and 30-minute open operating interval, including explicit zeros',
        primary_key=['location_id','interval_start'],timezone=TIMEZONE,
        required_fields={
          'location_id':{'type':'UTF-8 string','definition':'Stable vendor-neutral facility key; not a changing display name'},
          'interval_start':{'type':'RFC3339 timestamp with offset','definition':'Inclusive start of 30-minute interval'},
          'membership_athlete_load':{'type':'nonnegative int32','definition':'Maximum concurrent registered athletes in trainer-led membership sessions across the two 15-minute subslots; cancelled bookings excluded; excludes self-guided, camps and private services'},
          'source_as_of':{'type':'RFC3339 timestamp with offset','definition':'Extraction/vintage cutoff; constant per file'},
          'location_timezone':{'type':'IANA timezone string','definition':'Local calendar zone used for hours and weekdays'},
          'coverage_start':{'type':'ISO local date','definition':'Inclusive declared complete export window; constant per file'},
          'coverage_end_exclusive':{'type':'ISO local date','definition':'Exclusive end of declared complete export window; constant per file'}},
        membership_input={'type':'positive integer','definition':'Current active count entered separately; forward scenario assumption, not historical truth'},
        monthly_snapshots={'primary_key':['location_id','month_end'],'fields':{'month_end':'date','active_members':'int32 >=0','known_at':'RFC3339 timestamp'},
            'definition':'Archived unique active memberships under an agreed eligibility definition; known_at protects historical feature availability'},
        optional_booking_research={'primary_key':['location_id','registration_id'],'foreign_keys':['session_id','service_id','membership_id_anonymized'],
            'fields':{'registration_id':'string','session_id':'string','location_id':'string','session_start':'RFC3339','session_end':'RFC3339',
            'booking_created_at':'RFC3339','status_updated_at':'RFC3339','cancelled_at':'RFC3339 nullable','service_class':'enum membership_trainer_led/self_guided/private/camp/other',
            'booking_status':'enum confirmed/cancelled/attended/no_show','athlete_count':'int32 >=1','session_capacity':'int32 >=1','attendance_status':'enum unknown/attended/no_show',
            'resource_id':'string','membership_id_anonymized':'string nullable','credit_ledger_event_id':'string nullable'},
            'definitions':['Bookings created before as_of can concern future sessions; keep forward reservations separate from realized historical targets.',
                'Confirmed counts reserve capacity. Cancelled records release it only at cancelled_at. Attendance/no-show is known only after service.',
                'Store status-event history or as-of snapshots; a final status cannot reconstruct what was known at a prior decision.']},
        financial_research={'tables':['payments(transaction_id,location_id,occurred_at,net_amount,tax,refund_of_id,product_id)',
            'products(product_id,service_class,list_price,currency)',
            'payroll(shift_id,location_id,staff_role,start_at,end_at,paid_hours,gross_pay)',
            'credits(event_id,membership_id,issued_at,redeemed_at,expires_at,quantity,event_type)',
            'membership_events(event_id,membership_id,location_id,effective_at,known_at,event_type)'],
            'joins':'Payments link through transaction/product and facility; membership/credit linkage supports attribution research, not incremental revenue claims.'},
        mapping={'interval_start':'block_start_dt (convert to local naive after timezone validation)',
                 'membership_athlete_load':'core_registrations_load','archived snapshots':'active_members and exact 1/3/6-month changes; feature lags are applied by the existing engine'},
        validation=['unique keys','complete operating grid','explicit zero versus missing','finite integer demand','valid timezone offsets','no future realized outcomes',
            'monthly snapshots known before forecast origin','location/calendar consistency','referential integrity','status vocabulary validation','PII excluded from aggregate exports'],
        api_integration='File contract only. No booking-provider API connection or credential use is implemented.')
