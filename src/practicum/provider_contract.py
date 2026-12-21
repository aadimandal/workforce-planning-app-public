"""Strict provider CSV boundary. The legacy forecasting/optimization engines stay intact."""
from dataclasses import dataclass,replace
from io import BytesIO
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
import json,zipfile,hashlib
import numpy as np
import pandas as pd
from practicum.stage2_engine import MEM_COLS,read_and_validate_panel
from practicum.replanning_validation import operating_slots,normalize_exceptions
from practicum.vendor_neutral import parse_instant

VERSION='workforce.operating-history/1.0'
LOAD_DEFINITION='legacy_buffered_core_registrations_v1'
FIELDS=('location_id','block_start_dt','core_registrations_load',*MEM_COLS,
        'location_timezone','export_cutoff','coverage_start','coverage_end_exclusive','schema_version','load_definition')

@dataclass(frozen=True)
class Facility:
    location_id:str='facility_1'
    timezone:str='America/New_York'
    validation_status:str='historical_reference'
    def check(self):
        if not self.location_id or len(self.location_id)>80 or any(x in self.location_id for x in '\\/=\n\r'):raise ValueError('Use a stable nonempty location identifier.')
        try:ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Use a valid IANA location timezone.') from None

def _single(f,col):
    if f[col].isna().any() or f[col].nunique()!=1:raise ValueError(f'{col} must be constant and nonblank in one location export.')
    return str(f[col].iloc[0])

def _number(values,name,integer=False,nullable=False):
    v=pd.to_numeric(values,errors='coerce')
    supplied=values.astype('string').str.strip().fillna('').ne('')
    if (supplied&v.isna()).any() or (not nullable and v.isna().any()) or not np.isfinite(v.dropna()).all():raise ValueError(f'{name}: invalid or missing numeric values.')
    if integer and ((v.dropna()<0)|(v.dropna()>np.iinfo(np.int32).max)|(v.dropna()!=np.floor(v.dropna()))).any():raise ValueError(f'{name} requires nonnegative int32 whole numbers.')
    return v

def validate_membership(f,cutoff):
    """Counts are completed-month actuals; changes use exact calendar offsets."""
    f=f.copy();f['month']=f.block_start_dt.dt.to_period('M').dt.to_timestamp()
    for col in MEM_COLS:f[col]=_number(f[col],col,integer=col=='active_members',nullable=True)
    if (f[MEM_COLS[1:]]<-1).any(axis=None):raise ValueError('Fractional membership changes cannot be below -1.')
    for _,g in f.groupby('month'):
        for c in MEM_COLS:
            if g[c].nunique(dropna=False)>1:raise ValueError(f'{c} must be one consistent state per location/month; partial blanks are not allowed.')
    states=f[['month',*MEM_COLS]].drop_duplicates('month').set_index('month').sort_index()
    completed=cutoff.to_period('M').to_timestamp()
    if states.loc[states.index>=completed,MEM_COLS].notna().any(axis=None):raise ValueError('Current/incomplete-month membership state must be blank; a manual count is a separate forward assumption.')
    if states.loc[states.index<completed,'active_members'].isna().any():raise ValueError('Completed historical months require actual active membership counts.')
    for month,row in states.iterrows():
        if month>=completed:continue
        for offset in (1,3,6):
            prior=month-pd.DateOffset(months=offset);col=f'membership_change_{offset}m'
            if prior not in states.index:continue # provider backfill warmup; never invent preceding counts
            denominator=states.loc[prior,'active_members']
            if denominator==0:
                if pd.notna(row[col]):raise ValueError(f'{col} must be blank for a zero denominator.')
            elif pd.notna(denominator):
                expected=row.active_members/denominator-1
                if pd.isna(row[col]) or not np.isclose(row[col],expected,atol=1e-8,rtol=1e-7):raise ValueError(f'{col} does not reconcile: expected fractional count/current-to-exact-prior-month growth, not percent points.')
    last=states.loc[states.index<completed]
    if last.empty or last.iloc[-1][MEM_COLS].isna().any():raise ValueError('Newest completed month needs all historical membership features; request at least six earlier monthly snapshots.')
    return f

def accept_csv(raw,settings,facility=Facility(),*,exceptions=None,now=None):
    """Return model bytes and audit context; never write inputs or silently fill gaps."""
    facility.check()
    if not raw:return dict(panel_bytes=raw,context=dict(location_id=facility.location_id,timezone=facility.timezone,input_kind='legacy_default'))
    if len(raw)>80_000_000:raise ValueError('Staffing CSV exceeds the 80 MB local upload limit.')
    f=pd.read_csv(BytesIO(raw),dtype='string',keep_default_na=False)
    if 'location_id' not in f:
        read_and_validate_panel(raw)
        return dict(panel_bytes=raw,context=dict(location_id=facility.location_id,timezone=facility.timezone,input_kind='legacy_prepared',input_payload_sha256=hashlib.sha256(raw).hexdigest(),historical_membership_verified_by_adapter=False))
    missing=set(FIELDS)-set(f)
    if missing:raise ValueError('Provider CSV missing columns: '+', '.join(sorted(missing)))
    if set(f)-set(FIELDS)-{'dataset_kind','historical_calendar_json'}:raise ValueError('Unexpected provider fields; use separate optional logical tables for member, payroll or payment data.')
    if _single(f,'location_id')!=facility.location_id:raise ValueError('Export location does not match selected facility; mixed-location files are not accepted.')
    zone=_single(f,'location_timezone')
    if zone!=facility.timezone:raise ValueError('Export timezone does not match selected facility.')
    if _single(f,'schema_version')!=VERSION:raise ValueError('Unsupported provider schema_version.')
    if _single(f,'load_definition')!=LOAD_DEFINITION:raise ValueError('Unsupported load definition: changed service, cancellation, athlete-count or session-buffer semantics require a separately reviewed training baseline.')
    cut=parse_instant(f.export_cutoff)
    if cut.nunique()!=1:raise ValueError('Use one export cutoff.')
    instant=cut.iloc[0];now=pd.Timestamp.now(tz='UTC') if now is None else pd.Timestamp(now).tz_convert('UTC')
    if instant>now:raise ValueError('Export cutoff cannot be in the future.')
    stamps=parse_instant(f.block_start_dt)
    if (stamps+pd.Timedelta(minutes=30)>instant).any():raise ValueError('Export includes incomplete or future historical intervals.')
    # Check stated offsets against the IANA timezone rather than silently accepting wrong offsets.
    expected_offsets=stamps.dt.tz_convert(zone).map(lambda t:t.utcoffset().total_seconds())
    supplied_offsets=f.block_start_dt.map(lambda t:pd.Timestamp(t).utcoffset().total_seconds())
    if not np.array_equal(expected_offsets.to_numpy(),supplied_offsets.to_numpy()):raise ValueError('Timestamp offsets disagree with the IANA location timezone.')
    local=stamps.dt.tz_convert(zone).dt.tz_localize(None)
    if local.duplicated().any():raise ValueError('Duplicate or DST-ambiguous local intervals require a reviewed location calendar.')
    if ((local.dt.minute%30!=0)|(local.dt.second!=0)|(local.dt.microsecond!=0)).any():raise ValueError('Historical intervals must start exactly on half-hours.')
    start=pd.Timestamp(_single(f,'coverage_start'));end=pd.Timestamp(_single(f,'coverage_end_exclusive'))
    if any(t.tzinfo is not None or t!=t.normalize() for t in (start,end)) or start>=end:raise ValueError('Coverage bounds require ordered local dates.')
    if end>instant.tz_convert(zone).tz_localize(None):raise ValueError('Declared coverage extends beyond export cutoff.')
    historical_rules={}
    if 'historical_calendar_json' in f and not f.historical_calendar_json.str.strip().eq('').all():
        encoded=_single(f,'historical_calendar_json')
        if len(encoded)>200000:raise ValueError('Historical calendar metadata exceeds the permitted size.')
        try:historical_rules=json.loads(encoded)
        except ValueError:raise ValueError('Historical calendar must be valid JSON.') from None
        if not isinstance(historical_rules,dict):raise ValueError('Historical calendar requires a date-to-rule object.')
        historical_rules=normalize_exceptions(historical_rules)
        if any(not start<=pd.Timestamp(day)<end for day in historical_rules):raise ValueError('Historical calendar rules must be inside the declared historical coverage; future planning exceptions require manager review.')
    rules=dict(historical_rules,**(exceptions or {}))
    # Historical observations are not constrained by the future minimum paid-shift duration.
    expected=operating_slots(replace(settings,min_shift_hours=.5),start,(end-start).days,rules)
    if set(local)!=set(expected):raise ValueError('Complete operating grid required: missing intervals are not zeros; check hours, closures and coverage bounds.')
    f['block_start_dt']=local
    f['core_registrations_load']=_number(f.core_registrations_load,'core_registrations_load',integer=True)
    f=validate_membership(f,instant.tz_convert(zone).tz_localize(None))
    out=f[['block_start_dt','core_registrations_load',*MEM_COLS]].sort_values('block_start_dt')
    prepared=out.to_csv(index=False).encode();read_and_validate_panel(prepared)
    kind=_single(f,'dataset_kind') if 'dataset_kind' in f else 'historical_actual'
    if kind not in ('historical_actual','synthetic'):raise ValueError('Unsupported dataset_kind.')
    return dict(panel_bytes=prepared,context=dict(location_id=facility.location_id,timezone=zone,input_kind='provider_csv',schema_version=VERSION,
        export_cutoff=str(instant),coverage_start=str(start.date()),coverage_end_exclusive=str(end.date()),dataset_kind=kind,
        input_payload_sha256=hashlib.sha256(raw).hexdigest(),
        historical_calendar=historical_rules,
        historical_membership_verified_by_adapter=True,membership_known_at_verified=False,load_definition=LOAD_DEFINITION,location_validation=facility.validation_status,
        real_provider_export_acceptance='pending; contract and reconstructed/synthetic fixtures are not a live provider export'))

def provider_fixture(panel,settings,facility=Facility(),*,cutoff,kind='synthetic'):
    """Create a fixture from explicitly supplied complete model observations."""
    f=panel[['block_start_dt','core_registrations_load',*MEM_COLS]].copy()
    f['block_start_dt']=pd.to_datetime(f.block_start_dt)
    f['location_id']=facility.location_id;f['location_timezone']=facility.timezone
    f['export_cutoff']=cutoff;f['coverage_start']=str(f.block_start_dt.min().date())
    f['coverage_end_exclusive']=str((f.block_start_dt.max().normalize()+pd.Timedelta(days=1)).date())
    f['schema_version']=VERSION;f['dataset_kind']=kind;f['load_definition']=LOAD_DEFINITION
    completed=pd.Timestamp(cutoff).tz_convert(facility.timezone).tz_localize(None).to_period('M').to_timestamp()
    f.loc[f.block_start_dt>=completed,MEM_COLS]=np.nan
    f['block_start_dt']=f.block_start_dt.dt.tz_localize(facility.timezone,ambiguous='raise',nonexistent='raise').map(lambda t:t.isoformat())
    return f[[*FIELDS,'dataset_kind']]

def specification():
    types={'location_id':'string','block_start_dt':'RFC3339 timestamp with local offset','core_registrations_load':'int32 >=0',
        'active_members':'int32 >=0 or blank in incomplete month',**{f'membership_change_{n}m':'finite decimal fractional growth or justified warmup/zero-denominator blank' for n in (1,3,6)},
        'location_timezone':'IANA string','export_cutoff':'RFC3339 instant','coverage_start':'ISO local date','coverage_end_exclusive':'ISO local date','schema_version':VERSION,'load_definition':LOAD_DEFINITION}
    return dict(version=VERSION,filename='practice_operating_history.csv',grain='One location and open 30-minute interval, including explicit zero load',
        primary_key=['location_id','block_start_dt'],required_columns=list(FIELDS),types=types,optional_fields={'dataset_kind':'historical_actual or synthetic','historical_calendar_json':'Constant JSON date-to-closed/open/close rules, restricted to historical coverage; blank uses confirmed reference hours. Does not change future planning hours.'},
        membership_changes='active_members[m] / active_members[m-offset] - 1; exact calendar months, no forward filling; 300/250-1=0.20',
        history='At least 1000 complete operating rows and six earlier completed monthly counts for growth; recommend 18–24 months of history plus six-month membership warmup.',
        load='Compatibility target: count Registration ID rows per session, restrict session duration to <=60min, extend session15min before/after, sum concurrent registration counts on15min subslots, take maximum within each30min block. The legacy source does not use Session Athlete Count or globally distinct athletes. This is a provisional buffered registration workload proxy, not verified membership-trainer duties.',
        statuses='Legacy target counts registration rows without an authoritative cancellation-status exclusion; attendance labels Booked/Checked In/No Show do not reconstruct cancellation vintages. Preserve this target for parity. A new approved trainer-led/athlete/cancellation definition needs backfill, a new target namespace and separate model validation; never mix it silently with v1.',
        calendar='Declared full completed-day window and approved facility hours/closures; never infer zero from missing records. Ambiguous local DST intervals rejected because the legacy engine uses naive local time.',
        continuity='Preserve legacy and new-system history; crosswalk stable facility, subscription, account and athlete keys separately. Reconcile overlapping cutover counts; never add duplicate migrated records.',
        revisions='Weekly cumulative full-history export; prior observed loads and already-known completed-month membership facts are immutable. Newly completed monthly snapshots may fill previously unknown state under the knowledge-scope audit. Legacy full-prefix audits remain strict. Corrections require a separately reviewed baseline; never overwrite historical schedules.',
        provider_acceptance='A true provider sample acceptance test is pending; no API connection is claimed.')
