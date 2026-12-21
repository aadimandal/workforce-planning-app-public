"""Manager workflow adapters around the unchanged forecasting and MILP engines.

One package in, explicit effective membership out. No global mutable upload cache.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass, replace
from datetime import datetime,timezone
from io import BytesIO
from pathlib import Path
from stat import S_IFMT, S_IFREG
from zlib import error as DeflateError
import hashlib,json,re,shutil,uuid,zipfile
import numpy as np
import pandas as pd
from practicum.stage2_engine import Settings,MEM_COLS,read_and_validate_panel,read_membership_updates,read_availability
from practicum.provider_contract import Facility
from practicum.commercial_package import accept_source,VERSION
from practicum.membership_intelligence import ADDITIONAL_TABLES
from practicum.replanning_validation import (normalize_exceptions, exceptions_from_csv, knowledge_snapshot,
    history_digest, operating_slots, validate_refreshed_history)
from practicum.registration_sites import HISTORICAL_SITES
from practicum.registration_profile import (LEGACY_PROFILE, REGISTRATION_PROFILE, is_registration_package,
    prepare_registration, generate_registration_plan, preview_internal_registration, profile_of,
    require_same_configuration, REPLAY, CURRENT_SHADOW, INTERNAL_PLANNING)

ROOT=Path(__file__).resolve().parents[1]
ASSETS=Path(__file__).with_name('assets')/'v20'
EXTRA_FILES={'monthly_membership.csv','trainer_availability.csv','calendar_exceptions.csv'}

def _key(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}',value):raise ValueError('Use a facility identifier containing lowercase letters, numbers, hyphens or underscores.')
    return value

def profiles(root=ROOT):
    data=json.loads((ASSETS/'facilities.json').read_text());items={x['id']:x for x in data}
    base=Path(root)/'outputs/v20_facility_configs'
    if base.is_dir():
        for folder in base.iterdir():
            if not folder.is_dir() or folder.is_symlink():continue
            for p in sorted(folder.glob('*.json'),reverse=True):
                try:
                    x=json.loads(p.read_text());_key(x['id']);Facility(x['id'],x['timezone']).check()
                    if not x.get('synthetic') and x['id']!='facility_1':items[x['id']]=x
                    break
                except (OSError,ValueError,KeyError):continue
    return items

def profile(facility_id,root=ROOT):
    try:return profiles(root)[facility_id]
    except KeyError:raise ValueError('Choose a configured facility or save its own settings.') from None

def save_profile(config,root=ROOT):
    x=dict(config);_key(x['id']);Facility(x['id'],x['timezone']).check()
    if x['id'] in ('facility_1','demo_lakeside'):raise ValueError('Facility 1 reference settings cannot be overwritten here; save a scenario or use its current rules.')
    Settings(start='2026-11-02',**x['settings']).check()
    x.update(synthetic=False,approved=False,validation_status='manager_configured',configuration_status='Manager-confirmed rules; forecasting acceptance pending')
    folder=Path(root)/'outputs/v20_facility_configs'/x['id'];folder.mkdir(parents=True,exist_ok=True)
    p=folder/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'_'+uuid.uuid4().hex[:8]+'.json');p.write_text(json.dumps(x,indent=2));return p

def demo_payload(facility_id,update=0):
    if facility_id not in ('facility_1','demo_lakeside') or update not in (0,1,2):raise ValueError('Choose a bundled demonstration and one of its two weekly updates.')
    name=['initial.csv','update_1.csv','update_2.csv'][update]
    return (ASSETS/facility_id/name).read_bytes()

def _zip_parts(raw):
    if not raw or not raw.startswith(b"PK"):
        return raw, {}, None
    if len(raw) > 40_000_000:
        raise ValueError("Package exceeds 40 MB compressed.")
    required = {"manifest.json", "operating_history.csv"}
    allowed = required | EXTRA_FILES | {name + ".csv" for name in ADDITIONAL_TABLES}
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = archive.infolist()
            names = {info.filename for info in entries}
            if len(names) != len(entries) or not required <= names <= allowed:
                raise ValueError("Package must contain unique approved flat filenames, including the manifest and operating history.")
            if sum(info.file_size for info in entries) > 80_000_000:
                raise ValueError("Package exceeds 80 MB expanded.")
            tables = {}
            for info in entries:
                limit = 20_000 if info.filename == "manifest.json" else 40_000_000
                if (info.file_size > limit or info.flag_bits & 1
                        or S_IFMT(info.external_attr >> 16) not in (0, S_IFREG)
                        or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValueError("Unsupported package member size, compression, encryption or file type.")
            for info in entries:
                with archive.open(info) as member:
                    table = member.read(info.file_size + 1)
                if len(table) != info.file_size:
                    raise ValueError("Package member size disagrees with its directory.")
                tables[info.filename] = table
    except (zipfile.BadZipFile, DeflateError, EOFError):
        raise ValueError("Invalid ZIP package.") from None
    try:
        manifest = json.loads(tables["manifest.json"])
    except (ValueError, RecursionError):
        raise ValueError("Invalid package manifest JSON.") from None
    if not isinstance(manifest, dict):
        raise ValueError("Package manifest must contain one metadata object.")
    extras = {name: tables.pop(name) for name in EXTRA_FILES if name in tables}
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as clean:
        for name, value in tables.items():
            clean.writestr(name, value)
    return buf.getvalue(), extras, tables


def _replace_history(core_raw,core_files,table):
    if core_files is None:return table
    core_files=dict(core_files);core_files['operating_history.csv']=table;buf=BytesIO()
    with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
        for n,b in core_files.items():z.writestr(n,b)
    return buf.getvalue()

def _merge_history(raw_history,updates,settings,facility,context):
    fields=set(pd.read_csv(BytesIO(updates),nrows=0).columns)
    if fields-set(['month',*MEM_COLS]):raise ValueError('Optional monthly membership accepts only month and aggregate membership state fields.')
    m=read_membership_updates(updates)
    if m is None:return raw_history
    if len(m)==0:raise ValueError('The optional monthly membership table is empty.')
    if not np.isfinite(m.active_members).all() or m.active_members.mod(1).ne(0).any():raise ValueError('Monthly membership counts must be finite whole numbers.')
    origin=pd.Timestamp(settings.start).to_period('M').to_timestamp()
    cutoff=pd.Timestamp(context['export_cutoff']).tz_convert(facility.timezone).tz_localize(None).to_period('M').to_timestamp() if context.get('export_cutoff') else origin
    if m.month.ge(min(origin,cutoff)).any():raise ValueError('Optional monthly membership must contain completed months known before both export and planning origin.')
    src=pd.read_csv(BytesIO(raw_history));stamp=pd.to_datetime(src.block_start_dt,utc=True).dt.tz_convert(facility.timezone).dt.tz_localize(None) if 'location_id' in src else pd.to_datetime(src.block_start_dt)
    months=stamp.dt.to_period('M').dt.to_timestamp();state=src[MEM_COLS].copy();state['month']=months
    state=state.groupby('month',as_index=True).last().apply(pd.to_numeric,errors='coerce')
    if not m.month.isin(state.index).all():raise ValueError('Optional monthly counts require the same months of operating history in the single file.')
    combined=state.copy()
    for row in m.itertuples(index=False):combined.loc[row.month,'active_members']=row.active_members
    for n in (1,3,6):
        col=f'membership_change_{n}m'
        for month in combined.index:
            previous=month-pd.DateOffset(months=n)
            if previous in combined.index:
                a,b=combined.loc[month,'active_members'],combined.loc[previous,'active_members']
                combined.loc[month,col]=a/b-1 if pd.notna(a) and pd.notna(b) and b else np.nan
        supplied=m[m[col].notna()]
        for row in supplied.itertuples(index=False):
            expected=combined.loc[row.month,col]
            if pd.isna(expected) or not np.isclose(getattr(row,col),expected):raise ValueError('Optional membership growth does not match exact calendar-month counts.')
    for col in MEM_COLS:src[col]=months.map(combined[col]).to_numpy()
    return src.to_csv(index=False).encode()

def prepare_upload(raw,settings,facility,*,workspace=ROOT):
    if is_registration_package(raw):
        return prepare_registration(raw, settings, facility, workspace=workspace)
    if not raw:raise ValueError('Upload one operating-history CSV or supported ZIP, or choose Try a demo.')
    core_raw,extras,core_files=_zip_parts(raw)
    prepared=accept_source(core_raw,settings,facility)
    if facility.location_id!='facility_1' and prepared['context'].get('input_kind')=='legacy_prepared':raise ValueError('Other facilities require a facility-identified provider CSV; unscoped legacy history cannot be assigned to a different facility.')
    if 'monthly_membership.csv' in extras:
        operating=core_files['operating_history.csv']
        operating=_merge_history(operating,extras['monthly_membership.csv'],settings,facility,prepared['context'])
        core_raw=_replace_history(core_raw,core_files,operating);prepared=accept_source(core_raw,settings,facility)
    availability=extras.get('trainer_availability.csv')
    if availability is not None:read_availability(availability) # explicitly validated, never silently dropped
    rules=exceptions_from_csv(extras['calendar_exceptions.csv']) if 'calendar_exceptions.csv' in extras else {}
    history,_=read_and_validate_panel(prepared['panel_bytes']);origin=pd.Timestamp(settings.start).to_period('M').to_timestamp();known=history.loc[history.month<origin,['month','active_members']].drop_duplicates('month').dropna()
    if known.empty:raise ValueError('No completed membership history before this plan. Ask the provider to include completed-month counts.')
    last=known.sort_values('month').iloc[-1];summary=['Operating history validated',f'{len(history):,} historical half-hours',f'History ends {history.block_start_dt.max():%b %d, %Y}']
    summary.extend(n.replace('.csv','').replace('_',' ').capitalize()+' loaded' for n in sorted(extras))
    summary.extend(n.replace('_',' ').capitalize()+' validated for reference' for n in prepared['context'].get('optional_tables',{}))
    summary.extend(prepared['context'].get('optional_warnings',[]))
    if not extras and not prepared['context'].get('optional_tables'):summary.append('No optional tables supplied; staffing remains available')
    return dict(panel_bytes=prepared['panel_bytes'],raw_for_pipeline=core_raw,availability_bytes=availability,exceptions=rules,summary=summary,context=prepared['context'],effective_history=dict(count=int(last.active_members),source_month=str(last.month.date())))

def _manual_count(basis,count):
    if basis not in ('history','manual'):raise ValueError('Choose completed-month history or an explicitly confirmed current count.')
    if basis=='history':return None
    if isinstance(count,(str,bool)) or count is None or not np.isfinite(count) or count<=0 or int(count)!=count:raise ValueError('Confirm a positive whole-number current membership count.')
    return int(count)

def generate(settings,raw,facility,membership_basis='history',active_members=None,exceptions=None,*,
             registration_purpose=REPLAY, trusted_key=None, workspace=ROOT,
             internal_profile=None, manager_confirmation=None):
    from practicum.location_planning import run_location_pipeline
    internal = registration_purpose == INTERNAL_PLANNING
    if not internal and (internal_profile is not None or manager_confirmation is not None):
        raise ValueError("Internal confirmations are only used in the explicit internal planning workflow.")
    if is_registration_package(raw):
        confirmation = dict(internal_profile=internal_profile, manager_confirmation=manager_confirmation) if internal else {}
        p=prepare_registration(raw,settings,facility,expected_purpose=registration_purpose,trusted_key=trusted_key,
                               workspace=workspace,**confirmation)
        if membership_basis not in ("history", "unavailable") or active_members is not None:
            raise ValueError("Membership inputs cannot be applied to the registration-only profile.")
        run = generate_registration_plan(p, settings, facility, exceptions, workspace=workspace)
        label = (profile(facility.location_id)["label"] if facility.location_id == "facility_1"
                 else HISTORICAL_SITES[facility.location_id].label)
        run["location_context"].update(loaded_capabilities=p["summary"],
            effective_membership={"basis": "unavailable"},
            facility_display_name=label)
        identity = Path(workspace) / "runtime_payload.json"
        if not identity.is_file():
            identity = ROOT / "runtime_payload.json"
        if identity.is_file():
            run["location_context"]["application_build"] = json.loads(identity.read_text())["application_build"]
        return run
    if registration_purpose == CURRENT_SHADOW:
        raise ValueError("Current shadow planning requires a certified registration-only ZIP.")
    if internal:
        raise ValueError("Internal planning requires a standardized internal registration ZIP.")
    manual=_manual_count(membership_basis,active_members);p=prepare_upload(raw,settings,facility)
    rules=normalize_exceptions(dict(p['exceptions'],**(exceptions or {})))
    run=run_location_pipeline(settings,p['raw_for_pipeline'],availability_source=p['availability_bytes'],facility=facility,active_members=manual,exceptions=rules)
    if p['availability_bytes'] is not None:
        option_columns = ['scenario', 'policy']
        displayed_options = set(run['weekly'][option_columns].itertuples(index=False, name=None))
        staffed_options = set(run['schedules'][option_columns].itertuples(index=False, name=None))
        unstaffed_options = displayed_options - staffed_options
        if unstaffed_options:
            options = ', '.join(f'{quantile.upper()} {policy}' for quantile, policy in sorted(unstaffed_options))
            raise ValueError(
                f'Supplied trainer availability permits no shifts for {options}. '
                'Check that the available windows overlap the planning dates and allow the minimum shift '
                'plus 15 minutes each for preparation and cleanup.'
            )
    run['location_context'].update(effective_membership=dict(basis=membership_basis,count=manual if manual is not None else p['effective_history']['count'],source_month=None if manual is not None else p['effective_history']['source_month']),adapter_input_sha256=hashlib.sha256(raw).hexdigest(),loaded_capabilities=p['summary'],facility_display_name=next((x['label'] for x in profiles().values() if x['id']==facility.location_id),facility.location_id))
    run['calendar_exceptions']=rules
    return run

class _LinkedRegistrationDirectory(ValueError):
    pass


def _namespace(facility_id, demo, root=ROOT, model_profile=LEGACY_PROFILE, *, purpose=REPLAY):
    if model_profile == REGISTRATION_PROFILE:
        if demo:
            raise ValueError("Registration-only historical evaluation and synthetic demonstration have separate storage.")
        output = Path(root) / 'outputs'
        namespace = 'registration_internal_plans' if purpose == INTERNAL_PLANNING else 'registration_evaluation_plans'
        facility_runs = output / namespace / _key(facility_id)
        saved = facility_runs / 'outputs'
        managed = (output, facility_runs.parent, facility_runs, saved, saved / 'stage2_runs', saved / 'v101_drafts')
        if any(folder.is_symlink() for folder in managed):
            raise _LinkedRegistrationDirectory('This facility’s saved-plan storage uses a linked directory. Ask support to restore its workspace.')
        return facility_runs
    if model_profile != LEGACY_PROFILE:
        raise ValueError("Unsupported saved plan model profile.")
    return Path(root)/'outputs/v20_plans'/('demo' if demo else 'live')/_key(facility_id)

def _is_demo(context):return context.get('dataset_kind')=='synthetic'


def _require_saved_internal_context(context):
    from practicum.facility_onboarding import profile_id, validated_profile

    profile = validated_profile(context.get("internal_profile"))
    manager = context.get("internal_confirmation")
    if (context.get("trust_mode") != "manager_confirmed_internal"
            or not isinstance(manager, dict) or not isinstance(context.get("data_owner_confirmation"), dict)
            or type(context.get("historical_replay")) is not bool
            or profile["location_id"] != context.get("location_id")
            or profile["timezone"] != context.get("timezone")
            or profile_id(profile) != context.get("profile_config_sha256")
            or manager.get("configuration_sha256") != context.get("profile_config_sha256")
            or not context.get("input_payload_sha256")
            or manager.get("package_sha256") != context["input_payload_sha256"]):
        raise ValueError("The internal plan is missing its recorded facility and package confirmations.")


def save_plan(run,demo=False,root=ROOT):
    import sequential_replanning_v101 as seq
    ctx=run.get('location_context') or {};fid=ctx.get('location_id','facility_1')
    if ctx.get("purpose") == CURRENT_SHADOW:
        raise ValueError("Freeze the current shadow forecast in the issue ledger.")
    if _is_demo(ctx)!=bool(demo):raise ValueError('Synthetic and operational plan storage must remain separate.')
    purpose = ctx.get("purpose", REPLAY)
    if purpose == INTERNAL_PLANNING:
        _require_saved_internal_context(ctx)
    base=_namespace(fid,demo,root,profile_of(run),purpose=purpose)/'outputs/stage2_runs';base.mkdir(parents=True,exist_ok=True);name=datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:12];pending=base/('.pending_'+uuid.uuid4().hex);pending.mkdir();folder=base/name
    try:
        for key in seq.KEYS:run[key].to_csv(pending/(key+'.csv'),index=False)
        audit = dict(run.get('audit', {}))
        if profile_of(run) == REGISTRATION_PROFILE:
            audit['initial_artifact_sha256'] = {name: seq.sha(pending / name) for name in (key+'.csv' for key in seq.KEYS)}
        historical_or_demo = (bool(ctx['historical_replay'] or ctx.get('source_data_class') == 'synthetic')
                              if purpose == INTERNAL_PLANNING
                              else bool(demo or run['settings'].stale_data_demo_override
                                        or profile_of(run) == REGISTRATION_PROFILE))
        meta=dict(settings=asdict(run['settings']),warnings=run['warnings'],location_context=ctx,audit=audit,calendar_exceptions=run.get('calendar_exceptions',{}),historical_or_demo=historical_or_demo,approval_status='DRAFT_NOT_APPROVED',created_utc=datetime.now(timezone.utc).isoformat())
        (pending/'notes.json').write_text(json.dumps(meta,indent=2,default=str));pending.rename(folder)
    except BaseException:
        shutil.rmtree(pending);raise
    return folder

def plan_choices(facility_id,demo=False,root=ROOT,*,model_profile=LEGACY_PROFILE,purpose=REPLAY):
    import sequential_replanning_v101 as seq
    found=[]
    try:
        namespace = _namespace(facility_id,demo,root,model_profile,purpose=purpose)
    except _LinkedRegistrationDirectory:
        return []
    search_roots = (namespace, Path(root)) if model_profile == LEGACY_PROFILE else (namespace,)
    for native_root in search_roots:
        for p in seq.plans(native_root):
            try:
                ctx=json.loads((p/'notes.json').read_text()).get('location_context') or {}
                if (ctx.get('location_id','facility_1')==facility_id and _is_demo(ctx)==bool(demo)
                        and ctx.get('model_profile', LEGACY_PROFILE) == model_profile
                        and (model_profile != REGISTRATION_PROFILE or ctx.get('purpose', REPLAY) == purpose)):
                    found.append(p)
            except (OSError,ValueError,KeyError):continue
    return sorted(set(found),key=lambda p:p.name,reverse=True)

def load_plan(folder,facility_id,demo=False,root=ROOT,*,model_profile=LEGACY_PROFILE,purpose=REPLAY):
    import sequential_replanning_v101 as seq
    folder=Path(folder)
    choices = (plan_choices(facility_id,demo,root) if model_profile == LEGACY_PROFILE
               else plan_choices(facility_id,demo,root,model_profile=model_profile,purpose=purpose))
    if folder not in choices:
        raise ValueError('Choose a complete plan for the selected facility, mode and model profile.')
    native_root=_namespace(facility_id,demo,root,model_profile,purpose=purpose)
    if folder not in seq.plans(native_root):native_root=Path(root)
    run,hashes=seq.load(folder,native_root);ctx=run.get('location_context') or {}
    if ctx.get('location_id','facility_1')!=facility_id or _is_demo(ctx)!=bool(demo) or profile_of(run)!=model_profile:
        raise ValueError('Saved plan belongs to another facility, mode or model profile.')
    if model_profile == REGISTRATION_PROFILE and ctx.get('purpose', REPLAY) != purpose:
        raise ValueError('Saved plan belongs to a different registration workflow.')
    if purpose == INTERNAL_PLANNING:
        _require_saved_internal_context(ctx)
    manifest = (run.get('audit') or {}).get('artifact_sha256', {})
    if 'audit.json' in hashes and 'revision.xlsx' in manifest:
        workbook = folder / 'revision.xlsx'
        if workbook.is_symlink() or not workbook.is_file():
            raise ValueError('Saved revision workbook failed integrity verification.')
        payload = workbook.read_bytes()
        if hashlib.sha256(payload).hexdigest() != manifest['revision.xlsx']:
            raise ValueError('Saved revision workbook failed integrity verification.')
        settings = run['settings']
        run['saved_revision_workbook'] = ((settings.quantile, settings.policy), payload)
    return run,hashes

def friendly_plan_label(folder,facility_id=None,demo=False,root=ROOT):
    from gm_guidance_v18 import manager_strategy_label
    try:
        meta=json.loads((Path(folder)/'notes.json').read_text());s=meta['settings'];ctx=meta.get('location_context') or {};start=pd.Timestamp(s['start']);label=ctx.get('facility_display_name') or profiles(root).get(ctx.get('location_id','facility_1'),{}).get('label','Facility')
        status='Synthetic demo' if _is_demo(ctx) else ('Historical demonstration' if meta.get('historical_or_demo') or s.get('stale_data_demo_override') else 'Proposed draft')
        if ctx.get("model_profile") == REGISTRATION_PROFILE:status = "Registration-only historical evaluation"
        if ctx.get("purpose") == INTERNAL_PLANNING:
            status = "Internal recommendation · Recorded confirmations"
        return f"{label} · {start:%b %d}–{start+pd.Timedelta(days=27):%b %d, %Y} · {manager_strategy_label(s['quantile'])} · {s['policy']} · {status}"
    except (OSError,ValueError,KeyError):return 'Unavailable saved plan — ask support to check its integrity'

@dataclass(frozen=True)
class SavedPlan:
    folder: Path
    facility_id: str
    model_profile: str
    purpose: str | None = None


def saved_plan_choices(root=ROOT):
    """Find local non-demo parents across their original storage namespaces."""
    import sequential_replanning_v101 as seq
    from registration_shadow_workflow import all_current_issue_choices

    root = Path(root)
    locations = set(profiles(root))
    for parent in (root / 'outputs/v20_plans/live', root / 'outputs/registration_evaluation_plans'):
        if parent.is_dir():
            locations.update(path.name for path in parent.iterdir() if path.is_dir()
                             and not path.is_symlink() and re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,79}', path.name))
    for folder in seq.plans(root):
        note = folder / 'notes.json'
        if note.is_symlink():
            continue
        try:
            ctx = json.loads(note.read_text()).get('location_context') or {}
            locations.add(_key(ctx.get('location_id', 'facility_1')))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    results = [
        SavedPlan(folder, facility, model, REPLAY if model == REGISTRATION_PROFILE else None)
        for facility in sorted(locations)
        for model in (REGISTRATION_PROFILE, LEGACY_PROFILE)
        for folder in plan_choices(facility, root=root, model_profile=model)
    ]
    results.extend(SavedPlan(folder, facility, REGISTRATION_PROFILE, INTERNAL_PLANNING)
                   for facility in HISTORICAL_SITES
                   for folder in plan_choices(facility, root=root, model_profile=REGISTRATION_PROFILE,
                                              purpose=INTERNAL_PLANNING))
    results.extend(SavedPlan(folder, site, REGISTRATION_PROFILE, CURRENT_SHADOW)
                   for site, folder in all_current_issue_choices(root=root))
    return sorted(results, key=lambda plan: (plan.folder.name, str(plan.folder)), reverse=True)


def load_saved_plan(reference, root=ROOT):
    """Resolve the recorded profile and purpose without trusting any form defaults."""
    if reference.purpose == CURRENT_SHADOW:
        from registration_shadow_workflow import issue_folder, open_issue, verify_issue

        if reference.folder != issue_folder(root, reference.folder.name):
            raise ValueError('Select a saved plan from this workspace.')
        run, _ = open_issue(root, reference.folder.name)
        issued = verify_issue(root, reference.folder.name)
        run['location_context']['shadow_issued_at'] = issued['issued_at_utc']
    else:
        mode = {"purpose": INTERNAL_PLANNING} if reference.purpose == INTERNAL_PLANNING else {}
        run, _ = load_plan(reference.folder, reference.facility_id, root=root,
                           model_profile=reference.model_profile, **mode)
    context = run.get('location_context') or {}
    if (context.get('location_id', 'facility_1') != reference.facility_id
            or profile_of(run) != reference.model_profile
            or context.get('purpose', REPLAY if reference.model_profile == REGISTRATION_PROFILE else None)
            != reference.purpose or _is_demo(context)):
        raise ValueError('The saved plan identity does not match its workspace. Ask support to review the original.')
    return run


def select_saved_option(run):
    from sequential_replanning_v101 import compatible_choices, select

    settings = run['settings']
    option = (settings.quantile, settings.policy)
    compatible, _ = compatible_choices(run)
    if option not in compatible:
        raise ValueError('The saved staffing option cannot be updated. Ask support to review the original plan.')
    return select(run, *option)


def revise_saved_plan(reference, raw, *, root=ROOT, **kwargs):
    """Reload the selected parent and retain its recorded staffing option."""
    old = select_saved_option(load_saved_plan(reference, root))
    return revise(old, raw, workspace=root, **kwargs)


def revision_input(old, raw, *, now=None, trusted_key=None, workspace=ROOT, manager_confirmation=None):
    """Use one parent-driven adapter for both review and revision execution."""
    from operational_views_v22 import validate_revision_context

    ctx = old.get('location_context') or {}
    tag = ctx.get('location_validation', 'historical_reference')
    facility = Facility(ctx.get('location_id', 'facility_1'), ctx.get('timezone', 'America/New_York'), tag)
    settings = replace(old['settings'], start=str((pd.Timestamp(old['settings'].start) + pd.Timedelta(days=7)).date()))
    model = profile_of(old)
    if model not in (LEGACY_PROFILE, REGISTRATION_PROFILE):
        raise ValueError("The saved plan has an unsupported forecasting profile.")
    registration = model == REGISTRATION_PROFILE
    if is_registration_package(raw) != registration:
        raise ValueError("The refreshed input must use the saved plan's forecasting profile. Cross-profile revisions are prohibited.")
    purpose = ctx.get('purpose', REPLAY)
    if purpose == INTERNAL_PLANNING:
        _require_saved_internal_context(ctx)
        if manager_confirmation is None:
            prepared = preview_internal_registration(raw, settings, facility, ctx["internal_profile"], now=now)
        else:
            prepared = prepare_registration(raw, settings, facility, expected_purpose=purpose, now=now,
                                            internal_profile=ctx["internal_profile"],
                                            manager_confirmation=manager_confirmation, workspace=workspace)
    else:
        if manager_confirmation is not None:
            raise ValueError("Internal confirmations cannot authorize a signed or legacy update.")
        prepared = (prepare_registration(raw, settings, facility, expected_purpose=purpose, trusted_key=trusted_key,
                                         workspace=workspace) if registration else prepare_upload(raw, settings, facility))
    if profile_of({'location_context': prepared['context']}) != model:
        raise ValueError("The refreshed input must use the saved plan's forecasting profile. Cross-profile revisions are prohibited.")
    require_same_configuration(ctx, prepared['context'])
    validate_revision_context(old, prepared['context'], now=now)
    if prepared['availability_bytes'] is not None:
        raise ValueError('Optional trainer availability is supported for new plans. This committed headcount revision requires a native anonymous plan; review roster changes separately or create an approved new baseline.')
    # For these modes the reviewed ZIP supplies all calendar rules. Check the
    # same protected slots and history prefix that execution will check.
    if registration and (purpose == CURRENT_SHADOW or facility.location_id != 'facility_1'
                         or ctx.get('profile_config_sha256')):
        decision = pd.Timestamp(settings.start)
        end = decision + pd.Timedelta(days=14)
        coverage = old['coverage']
        locked = coverage.loc[coverage.week_start.ge(decision) & coverage.week_start.lt(end), 'block_start_dt']
        rules = {**prepared['context']['historical_calendar'], **prepared['exceptions']}
        if set(locked) != set(operating_slots(settings, decision, 14, rules)):
            raise ValueError('Calendar changes inside the two-week commitment window are prohibited.')
        validate_refreshed_history(prepared['history'], old, decision, rules, registration_only=True)
    return prepared, settings, facility


def timeline(old):
    start=pd.Timestamp(old['settings'].start)
    labels=['Completed week','Protected week one','Protected week two','Editable future week','Newly added week']
    return [dict(treatment=label,start=str((start+pd.Timedelta(days=7*i)).date()),end=str((start+pd.Timedelta(days=7*i+6)).date())) for i,label in enumerate(labels)]

def revise(old,raw,membership_basis='retain',active_members=None,approved=False,exceptions=None,source='selected plan',now=None,*,trusted_key=None,workspace=ROOT,manager_confirmation=None):
    import sequential_replanning_v101 as seq
    ctx = old.get('location_context') or {}
    model_profile = profile_of(old)
    purpose = ctx.get("purpose", REPLAY)
    if purpose == INTERNAL_PLANNING and manager_confirmation is None:
        raise ValueError("Record the manager's confirmation for this cumulative internal ZIP before generating a revision.")
    review = {"manager_confirmation": manager_confirmation} if manager_confirmation is not None else {}
    p, _, _ = revision_input(old, raw, now=now, trusted_key=trusted_key, workspace=workspace, **review)
    if model_profile == REGISTRATION_PROFILE:
        if membership_basis not in ("retain", "history", "not_used") or active_members is not None:
            raise ValueError("Membership assumptions are unavailable for this registration-only revision.")
        manual, basis = None, "not_used"
    elif membership_basis=='retain':
        manual=ctx.get('active_members_assumption');basis='manual' if manual is not None else 'history'
    else:basis=membership_basis;manual=_manual_count(basis,active_members)
    rules=normalize_exceptions(dict(p['exceptions'],**(exceptions or {})))
    if purpose == INTERNAL_PLANNING:
        review["now"] = now
    if purpose == CURRENT_SHADOW:
        review["trusted_key"] = trusted_key
    result=seq.replan(old,p['raw_for_pipeline'],approved=approved,source=source,exceptions=rules,
                      active_members=manual,workspace=workspace,**review)
    # A historical research draft must remain a replay after a native revision.
    # This flag is presentation/eligibility context, not a changed staffing rule.
    if old['settings'].stale_data_demo_override:
        result['run']['settings']=replace(result['run']['settings'],stale_data_demo_override=True)
    if model_profile == REGISTRATION_PROFILE:
        result["run"]["location_context"]["effective_membership"] = {"basis": "not_used", "count": None, "source_month": None}
    else:
        result['run']['location_context']['effective_membership']=dict(basis=basis,count=int(manual) if manual is not None else p['effective_history']['count'],source_month=None if manual is not None else p['effective_history']['source_month'])
    identity = Path(workspace) / "runtime_payload.json"
    if identity.is_file():
        result["run"]["location_context"]["application_build"] = json.loads(identity.read_text())["application_build"]
    result['run']['location_context']['loaded_capabilities']=p['summary'];result['run']['warnings'].extend(p['context'].get('optional_warnings',[]));return result

def save_revision(result,demo=False,root=ROOT,*,parent=None):
    import sequential_replanning_v101 as seq
    ctx=result['run'].get('location_context') or {}
    if ctx.get("purpose") == CURRENT_SHADOW:
        raise ValueError("Freeze the current shadow revision in the issue ledger.")
    if _is_demo(ctx)!=bool(demo):raise ValueError('Synthetic and operational revisions must remain separate.')
    purpose = ctx.get("purpose", REPLAY)
    if purpose == INTERNAL_PLANNING:
        _require_saved_internal_context(ctx)
        if parent is None:
            raise ValueError("Choose the original saved internal plan before saving its revision.")
    if parent is not None:
        current = load_saved_plan(parent, root)
        audit = result["run"].get("audit", {})
        fingerprints = audit.get("parent_artifact_sha256")
        if ((purpose == INTERNAL_PLANNING) != (parent.purpose == INTERNAL_PLANNING)
                or not fingerprints or current.get("source_fingerprints") != fingerprints
                or current.get("plan_id") != audit.get("parent_plan_id")
                or current["settings"].quantile != result["run"]["settings"].quantile
                or current["settings"].policy != result["run"]["settings"].policy):
            raise ValueError("The saved parent changed. Reopen it and regenerate the proposed update before saving.")
    return seq.save(result,_namespace(ctx.get('location_id','facility_1'),demo,root,profile_of(result['run']),
                                      purpose=purpose))
