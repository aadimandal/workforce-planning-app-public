"""Bounded, in-memory ZIP ingestion with optional analytics isolated from staffing."""
from io import BytesIO
from pathlib import PurePosixPath
import json,zipfile,hashlib
import numpy as np
import pandas as pd
from practicum.membership_intelligence import ADDITIONAL_TABLES
from practicum.provider_contract import Facility,accept_csv
from practicum.vendor_neutral import parse_instant

VERSION='workforce.commercial-package/1.0'

def validate_table(raw,name,facility,cutoff):
    spec=ADDITIONAL_TABLES[name];f=pd.read_csv(BytesIO(raw),dtype='string',keep_default_na=False)
    if any(any(word in c.casefold() for word in ['email','full_name','birthdate','phone','card_number']) for c in f):raise ValueError('Personal/contact fields are not accepted in analytical tables.')
    required=set(spec['key'])|set(spec['fields'])
    if required-set(f):raise ValueError('Missing fields: '+', '.join(sorted(required-set(f))))
    if not f.location_id.eq(facility.location_id).all():raise ValueError('Optional table contains a different facility.')
    if f[list(spec['key'])].eq('').any(axis=None) or f.duplicated(spec['key']).any():raise ValueError('Missing or duplicate primary keys.')
    if name=='identifier_crosswalk' and not f.entity_kind.isin(spec['entity_kinds']).all():raise ValueError('Unsupported crosswalk entity kind.')
    for c in f:
        if c.endswith('_at') or c in ('session_start','session_end'):
            nonempty=f[c].ne('')
            if c not in spec.get('nullable',[]) and not nonempty.all() and c in ('recorded_at','effective_at','start_at'):raise ValueError(f'{c} is required.')
            if nonempty.any():
                stamps=parse_instant(f.loc[nonempty,c])
                if c=='recorded_at' and (stamps>cutoff).any():raise ValueError('Recorded-at exceeds export cutoff.')
        if c in ('quantity','net_amount','paid_hours','gross_pay','requested_athletes','active_members'):
            v=pd.to_numeric(f[c],errors='coerce')
            if not np.isfinite(v).all():raise ValueError(f'{c} must be finite numeric.')
            if c in ('paid_hours','requested_athletes','active_members') and (v<0).any():raise ValueError(f'{c} cannot be negative.')
            if c in ('requested_athletes','active_members') and (v!=np.floor(v)).any():raise ValueError(f'{c} must be whole numbers.')
    status='event_type' if name=='credit_ledger' else 'status'
    if 'statuses' in spec and (status not in f or not f[status].isin(spec['statuses']).all()):raise ValueError('Unsupported status definitions.')
    if name=='booking_event' and not f.service_class.isin(spec['service_classes']).all():raise ValueError('Unsupported service classification.')
    if name=='paid_shift_fact':
        negative=pd.to_numeric(f.gross_pay)<0
        if (negative&(~f.status.isin(['reversed','corrected'])|f.reversal_of_id.eq(''))).any():raise ValueError('Negative payroll adjustments need explicit correction/reversal evidence.')
    return f

def accept_source(raw,settings,facility=Facility(),*,exceptions=None,now=None):
    if not raw or not raw.startswith(b'PK'):return accept_csv(raw,settings,facility,exceptions=exceptions,now=now)
    if len(raw)>40_000_000:raise ValueError('Package exceeds 40 MB compressed.')
    try:z=zipfile.ZipFile(BytesIO(raw))
    except zipfile.BadZipFile:raise ValueError('Invalid ZIP package.') from None
    allowed={'manifest.json','operating_history.csv'}|{x+'.csv' for x in ADDITIONAL_TABLES}
    entries=z.infolist();names=[x.filename for x in entries]
    if len(names)!=len(set(names)) or any(PurePosixPath(n).name!=n or n not in allowed for n in names):raise ValueError('Package must contain unique approved flat file names; paths and unknown files are prohibited.')
    if sum(x.file_size for x in entries)>80_000_000 or any(x.file_size>40_000_000 or x.flag_bits&1 or (x.external_attr>>16)&0o170000==0o120000 for x in entries):raise ValueError('Package size, encryption or linked entries are unsupported.')
    if not {'manifest.json','operating_history.csv'}<=set(names):raise ValueError('Package requires manifest.json and operating_history.csv.')
    if z.getinfo('manifest.json').file_size>20000:raise ValueError('Package manifest is too large.')
    try:meta=json.loads(z.read('manifest.json'))
    except (ValueError,UnicodeDecodeError):raise ValueError('Invalid package manifest JSON.') from None
    if meta.get('schema_version')!=VERSION or meta.get('location_id')!=facility.location_id or meta.get('timezone')!=facility.timezone:raise ValueError('Unsupported package version or location/timezone mismatch.')
    cutoff=parse_instant(pd.Series([meta.get('export_cutoff','')])).iloc[0]
    result=accept_csv(z.read('operating_history.csv'),settings,facility,exceptions=exceptions,now=now)
    if pd.Timestamp(result['context'].get('export_cutoff'))!=cutoff:raise ValueError('Package and staffing table export cutoffs disagree.')
    if meta.get('dataset_kind')!=result['context'].get('dataset_kind'):raise ValueError('Package and staffing table actual/synthetic labels disagree.')
    tables={};warnings=[]
    for name in ADDITIONAL_TABLES:
        if name+'.csv' not in names:continue
        try:tables[name]=validate_table(z.read(name+'.csv'),name,facility,cutoff)
        except (ValueError,KeyError,TypeError,UnicodeDecodeError) as error:warnings.append(f'{name} disabled: {error}')
    episodes=tables.get('membership_episode')
    if episodes is not None:
        subscriptions=set(episodes.subscription_id)
        for name in list(tables):
            f=tables[name]
            if name!='membership_episode' and 'subscription_id' in f and not f.subscription_id.isin(subscriptions).all():
                warnings.append(name+' disabled: subscription foreign keys do not match the supplied facility episodes.');del tables[name]
        if 'membership_status_event' in tables:
            pairs=set(zip(episodes.subscription_id,episodes.episode_id));events=tables['membership_status_event']
            if any(pair not in pairs for pair in zip(events.subscription_id,events.episode_id)):
                warnings.append('membership_status_event disabled: subscription/episode foreign keys do not match.');del tables['membership_status_event']
    if 'attendance' in tables and 'booking_event' in tables and not tables['attendance'].booking_id.isin(tables['booking_event'].booking_id).all():
        warnings.append('attendance disabled: booking foreign keys do not match.');del tables['attendance']
    result['context'].update(package_version=VERSION,input_payload_sha256=hashlib.sha256(raw).hexdigest(),optional_tables={k:len(v) for k,v in tables.items()},optional_warnings=warnings,
        modules=dict(staffing=True,membership_descriptive='membership_episode' in tables,credits='credit_ledger' in tables,predictive_churn=False))
    result['optional_tables']=tables
    return result
