"""Manager-facing 4-week Excel for ONE demand scenario and ONE staffing policy.

Does not change demand, staffing calculations or saved plans. Uses the current in-memory
run; never loads a stale run from the disk. This is a DRAFT, not an employee roster.
"""
from __future__ import annotations

from contextlib import closing
from io import BytesIO
import math
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from gm_guidance_v18 import scenario_label

ALLOWED_Q = ("q80", "q90", "q95")
ALLOWED_POLICY = ("Cost-efficient", "Peak-ready")
NAVY = "000000"
TEAL = "30BE20"
PALE = "EFF9EC"
GREY = "E7EDF2"
AMBER = "FFF5DF"
SHIFT_COUNT_LABEL = 'Anonymous shift patterns'


def available_choices(run):
    w = run['weekly']
    return {(str(q), str(p)) for q,p in zip(w['scenario'], w['policy'])}


def manager_download_bytes(run, q, policy):
    """Use a matching saved manager workbook or render the verified plan records."""
    from manager_workbook import SHEETS, staffing_option_identifiers, staffing_option_label

    saved = run.get('saved_revision_workbook')
    if saved is not None and saved[0] == (q, policy):
        with closing(load_workbook(BytesIO(saved[1]), read_only=True)) as book:
            if (tuple(book.sheetnames) in (SHEETS, SHEETS + ("Coverage by role",))
                    and staffing_option_identifiers(book) == (q.upper(), policy)
                    and (not (run.get("location_context") or {}).get("application_build")
                         or "PlanReproduction" in book.custom_doc_props.names)
                    and book[SHEETS[0]]["B4"].value == staffing_option_label(q, policy)):
                return saved[1]
    return manager_excel_bytes(run, q, policy)


def manager_excel_bytes(run, q, policy):
    """Export one option without altering the plan or its saved records."""
    from manager_workbook import plan_workbook

    if q not in ALLOWED_Q or policy not in ALLOWED_POLICY:
        raise ValueError('Unsupported demand scenario or policy.')
    if (q, policy) not in available_choices(run):
        raise ValueError(f'{q.upper()} / {policy} was not calculated in the saved plan.')
    return plan_workbook(run, q, policy)


def _str_safe(x):
    if pd.isna(x):
        return ""
    s = str(x)
    # Avoid formulas from externally supplied staff IDs or warnings.
    return "'" + s if s and s.lstrip().startswith(('=', '+', '-', '@')) else s


def _style(ws, header=1, widths=None):
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = TEAL
    ws.page_setup.orientation = 'landscape'
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = f'{header}:{header}'
    ws.freeze_panes = f'A{header+1}'
    ws.row_dimensions[header].height = 27
    for cell in ws[header]:
        cell.fill = PatternFill('solid', fgColor=TEAL)
        cell.font = Font(name='Arial', size=10, bold=True, color=NAVY)
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    for row in ws.iter_rows(min_row=header+1):
        for cell in row:
            cell.font = Font(name='Arial', size=10, color=NAVY)
            cell.alignment = Alignment(vertical='center')
            if cell.row % 2 == 0:
                cell.fill = PatternFill('solid', fgColor='F4F7FA')
    if ws.max_row > header:
        ws.auto_filter.ref = f'A{header}:{get_column_letter(ws.max_column)}{ws.max_row}'
    widths = widths or {}
    for i in range(1, ws.max_column+1):
        key = ws.cell(header,i).value
        ws.column_dimensions[get_column_letter(i)].width = widths.get(key, 19)


def _w(ws, headers, records, widths=None):
    ws.append(headers)
    for r in records:
        ws.append(list(r))
    _style(ws, widths=widths)


def plan_evidence_bytes(run, q, policy):
    """Export detailed coverage, assumptions and plan provenance for technical review."""
    if q not in ALLOWED_Q or policy not in ALLOWED_POLICY:
        raise ValueError('Unsupported demand scenario or policy.')
    if (q, policy) not in available_choices(run):
        raise ValueError(f'{q.upper()} / {policy} was not calculated in the saved plan. Generate all demand scenarios first.')
    df = {}
    for key in ('weekly','schedules','coverage'):
        if key not in run or run[key].empty:
            raise ValueError(f'Missing {key} output in current plan.')
        raw = run[key]
        if not {'scenario','policy'}.issubset(raw.columns):
            raise ValueError(f'Missing scenario/policy fields in {key}.')
        df[key] = raw.loc[(raw['scenario']==q)&(raw['policy']==policy)].copy()
        if df[key].empty:
            raise ValueError(f'No matching {q}/{policy} rows in {key}.')
    w,s,c = df['weekly'], df['schedules'], df['coverage']
    if w['week_start'].nunique() != 4:
        raise ValueError('Selected plan must contain exactly four weeks.')
    if not {'worker_id','shift_start','shift_end','paid_hours','estimated_shift_cost_usd','week_start'}.issubset(s):
        raise ValueError('Missing shift details required for manager workbook.')
    if not {'block_start_dt','required_trainers','scheduled_trainers','uncovered_trainers'}.issubset(c):
        raise ValueError('Missing half-hour coverage data.')
    w = w.sort_values('week_start')
    s['shift_start'] = pd.to_datetime(s['shift_start'], errors='coerce')
    s['shift_end'] = pd.to_datetime(s['shift_end'], errors='coerce')
    c['block_start_dt'] = pd.to_datetime(c['block_start_dt'], errors='coerce')
    if s[['shift_start','shift_end']].isna().any().any() or c['block_start_dt'].isna().any():
        raise ValueError('Invalid time fields in schedule.')
    if (s['shift_end'] <= s['shift_start']).any():
        raise ValueError('Shifts have invalid start/end times.')
    s = s.sort_values(['shift_start','worker_id'])
    c = c.sort_values('block_start_dt')
    paid = float(pd.to_numeric(w['modeled_paid_hours']).sum())
    cost = float(pd.to_numeric(w['estimated_labor_cost_usd']).sum())
    shift_hours = float(pd.to_numeric(s['paid_hours']).sum())
    shift_cost = float(pd.to_numeric(s['estimated_shift_cost_usd']).sum())
    required = float(pd.to_numeric(w['required_trainer_hours']).sum())
    uncovered = float(pd.to_numeric(w['uncovered_trainer_hours']).sum())
    coverage_gap = float(pd.to_numeric(c['uncovered_trainers']).sum())*.5
    if not math.isclose(paid,shift_hours,abs_tol=.015) or not math.isclose(cost,shift_cost,abs_tol=.015):
        raise ValueError('Selected-shift paid hours/cost do not reconcile to weekly summary.')
    if not math.isclose(uncovered,coverage_gap,abs_tol=.015):
        raise ValueError('Uncovered hours do not reconcile with half-hour coverage.')
    settings = run.get('settings')
    warnings = list(run.get('warnings',[]))
    if not settings:
        raise ValueError('Run settings missing.')
    book = Workbook()
    cover = book.active;cover.title = 'Start Here'
    cover.sheet_view.showGridLines = False
    cover.merge_cells('A1:F2');cell=cover['A1'];cell.value='WORKFORCE PLANNING | FOUR-WEEK HEADCOUNT DRAFT'
    cell.fill=PatternFill('solid',fgColor=NAVY);cell.font=Font(name='Arial Black',size=17,bold=True,color='FFFFFF');cell.alignment=Alignment(vertical='center',indent=1)
    for row, label, value in [
        (4,'Plan type','Draft · manager review'),(5,'Demand estimate',q.upper()+' — '+scenario_label(q)),
        (6,'Scheduling approach',policy), (7,'First planning Monday',str(settings.start)),
        (8,'Weeks',4), (10,'Estimated paid trainer-hours',paid), (11,'Estimated labor cost ($)',cost),
        (12,'Modeled uncovered trainer-hours',uncovered), (13,SHIFT_COUNT_LABEL,len(s)),
        (14,'Assumed hourly pay ($)',float(settings.hourly_rate)),
        (15,'Forecasted demand covered',round(100*(1-uncovered/required),1) if required>0 else 100.0),
    ]:
        cover.cell(row,1,label);cover.cell(row,3,value)
        cover.cell(row,1).font=Font(name='Arial',bold=True,color=NAVY,size=11)
        cover.cell(row,3).font=Font(name='Arial',bold=True,color=TEAL,size=12)
    cover['A17']='DRAFT SCHEDULE';cover['A17'].font=Font(name='Arial',bold=True,color='8A510E')
    cover['A18']='Primary deliverable: recommended trainers by 30-minute interval. Assignment sheets are supporting evidence.'
    cover['A19']='Estimated costs are not actual payroll or profit.'
    cover['A20']='Only the selected scheduling option is included.'
    location=run.get('location_context') or {}
    location_id=location.get('location_id','facility_1')
    synthetic=location.get('dataset_kind')=='synthetic'
    registration=location.get('model_profile')=='registration_hgb_v1'
    if synthetic:
        cover['A1']='WORKFORCE PLANNING | SYNTHETIC HEADCOUNT DEMONSTRATION'
        cover['A17']='SYNTHETIC DEMONSTRATION'
    elif location.get('purpose')=='current_shadow':cover['A17']='CURRENT SHADOW EVALUATION'
    elif location.get('purpose')=='internal_planning':
        cover['A17']='INTERNAL PLANNING RECOMMENDATION'
        cover['C4']='Recorded manager and data-owner confirmations'
    elif registration:cover['A17']='REGISTRATION-ONLY HISTORICAL EVALUATION'
    elif settings.stale_data_demo_override:cover['A17']='HISTORICAL DEMONSTRATION'
    cover['A21']='Facility: '+_str_safe(location_id)+' | Timezone: '+_str_safe(location.get('timezone','America/New_York'))
    # Manager context is explicit; legacy saved plans may not record the applied count.
    effective = location.get('effective_membership') or {}
    if not isinstance(effective, dict):
        effective = {'count': effective}
    assumption = effective.get('count', location.get('active_members_assumption'))
    basis = effective.get('basis', location.get('membership_basis'))
    if basis is None:
        basis = 'manual' if location.get('active_members_assumption') is not None else 'history'
    basis_label = {'history': 'Latest completed-month history', 'manual': 'Current membership count',
                   'retain': 'Prior plan membership basis'}.get(basis, str(basis))
    source_month = effective.get('source_month')
    if source_month is None and 'membership_feature_source_month' in run.get('forecast', pd.DataFrame()):
        source_month = str(pd.to_datetime(run['forecast'].membership_feature_source_month).max().date())
    for row, label, value in [
        (23, 'Facility name', location.get('facility_display_name', location.get('facility_name', location.get('label', 'Facility 1' if location_id == 'facility_1' else location_id)))),
        (24, 'Planning timezone', location.get('timezone', 'America/New_York' if location_id == 'facility_1' else 'Not recorded')),
        (25, 'Membership basis', 'Unused in registration-only model' if registration else basis_label),
        (26, 'Effective membership count', 'Unused' if registration else (int(assumption) if assumption is not None else 'Not recorded in this saved plan')),
        (27, 'Historical membership month', 'Unused' if registration else (str(source_month) if source_month is not None else 'Not recorded')),
        (28, 'Staffing protection', scenario_label(q)),
        (29, 'Maximum simultaneous trainers', int(settings.capacity)),
        (30, 'Minimum trainers while open', int(settings.min_trainers)),
        (31, 'Maximum athletes per trainer', int(settings.athletes_per_trainer)),
        (32, 'Minimum active shift (hours)', float(settings.min_shift_hours)),
    ]:
        cover.cell(row, 1, label).font = Font(name='Arial', bold=True, color=NAVY, size=10)
        cover.cell(row, 3, _str_safe(value) if isinstance(value, str) else value)
        cover.cell(row, 3).alignment = Alignment(wrap_text=True, vertical='center')
        cover.row_dimensions[row].height = 29
    cover.column_dimensions['C'].width = 43
    if settings.capacity>8 and location_id.casefold()=='facility_1':
        cover['A22']='HYPOTHETICAL EXPANSION: exceeds the reference capacity. Verify operating capacity independently.'
        cover['A22'].font=Font(name='Arial',bold=True,color='8A510E');cover['A22'].alignment=Alignment(wrap_text=True)
        cover.row_dimensions[22].height=42
    for row in (18,19,20):cover.cell(row,1).alignment=Alignment(wrap_text=True)
    for i in 'ABCDEF':cover.column_dimensions[i].width=19
    cover.column_dimensions['A'].width=35;cover.column_dimensions['B'].width=15;cover.column_dimensions['C'].width=43
    cover.row_dimensions[18].height=26
    for row in range(10,16):cover.row_dimensions[row].height=23
    for row in (11,14):cover.cell(row,3).number_format='$#,##0.00'
    for row in (10,12):cover.cell(row,3).number_format='0.0'
    cover['C15'].number_format='0.0"%"'
    ws=book.create_sheet('Weekly Totals')
    _w(ws,['Week starting','Trainers needed (hours)','Paid trainer-hours','Estimated wages ($)','Uncovered need (hours)','Workers assigned'],[
        (str(pd.Timestamp(r.week_start).date()),float(r.required_trainer_hours),float(r.modeled_paid_hours),float(r.estimated_labor_cost_usd),float(r.uncovered_trainer_hours),int(r.workers_used)) for r in w.itertuples(index=False)], widths={'Week starting':18,'Trainers needed (hours)':25,'Paid trainer-hours':20,'Estimated wages ($)':21,'Uncovered need (hours)':24,'Workers assigned':20})
    for cells in ws.iter_rows(min_row=2):cells[3].number_format='$#,##0.00'
    ws=book.create_sheet('Trainer Shifts')
    _w(ws,['Date','Trainer ID','Start','End','Paid hours','Estimated pay ($)','Review status'],[
       (r.shift_start.strftime('%a %b %d, %Y'),_str_safe(r.worker_id),r.shift_start.strftime('%I:%M %p').lstrip('0'),r.shift_end.strftime('%I:%M %p').lstrip('0'),float(r.paid_hours),float(r.estimated_shift_cost_usd),_str_safe({'ANONYMOUS_UNVERIFIED':'Assignment pending','PROVIDED_WINDOWS_CHECKED':'Availability checked','PROVIDED_WINDOWS_OPTIMIZED':'Availability checked'}.get(getattr(r,'availability_status',''), 'Review needed')))
       for r in s.itertuples(index=False)], widths={'Date':23,'Trainer ID':15,'Start':15,'End':15,'Paid hours':15,'Estimated pay ($)':21,'Review status':27})
    for cells in ws.iter_rows(min_row=2):cells[5].number_format='$#,##0.00'
    ws=book.create_sheet('Coverage Check')
    _w(ws,['Date','Time','Trainers needed','Trainers scheduled','Potential shortage'],[
       (r.block_start_dt.strftime('%a %b %d, %Y'),r.block_start_dt.strftime('%I:%M %p').lstrip('0'),int(r.required_trainers),int(r.scheduled_trainers),int(r.uncovered_trainers)) for r in c.itertuples(index=False)], widths={'Date':23,'Time':16,'Trainers needed':22,'Trainers scheduled':24,'Potential shortage':22})
    for row in ws.iter_rows(min_row=2):
        if row[4].value and row[4].value>0:row[4].fill=PatternFill('solid',fgColor=AMBER)
    ws=book.create_sheet('Review Notes')
    note_rows = [('What to check','Why it matters'),
      ('Trainer availability','Placeholder worker IDs require real employee availability before assignment.'),
      ('Holiday hours','Confirm special hours or closures, including Thanksgiving.'),
      ('Pay and breaks','Costs use assumed wages and modeled continuous paid work blocks.'),
      ('Business impact','This workbook does not estimate profit or incremental membership revenue.'),
      ('Demand accuracy','Forecasted demand and modeled coverage can differ from real bookings.')]
    _w(ws,note_rows[0],note_rows[1:],widths={'What to check':30,'Why it matters':105})
    for line in warnings:
        val=_str_safe(line)
        ws.append(['Model warning',val])
    for row in ws.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True,vertical='center')
        ws.row_dimensions[row[0].row].height=32
    ws.auto_filter.ref=f'A1:B{ws.max_row}'
    # Keep explanatory notes readable while the daily table uses ordinary numeric columns.
    for note_row in range(1, ws.max_row+1):
        ws.merge_cells(start_row=note_row, start_column=2, end_row=note_row, end_column=4)
        ws.cell(note_row, 2).alignment = Alignment(wrap_text=True, vertical='center')
        if note_row > 1:
            text = str(ws.cell(note_row, 2).value or '')
            ws.row_dimensions[note_row].height = max(32, min(84, (len(text)//95+1)*15))
    ws.column_dimensions['B'].width = 27
    # Daily totals are supporting financial detail, separate from interval headcount.
    daily = s.assign(
        scheduled_date=s.shift_start.dt.normalize(),
        active_hours=(s.shift_end-s.shift_start).dt.total_seconds()/3600,
    ).groupby('scheduled_date', sort=True).agg(
        active_hours=('active_hours', 'sum'), paid_hours=('paid_hours', 'sum'),
        modeled_cost=('estimated_shift_cost_usd', 'sum'),
    )
    if not math.isclose(float(daily.paid_hours.sum()), paid, abs_tol=.015) or not math.isclose(float(daily.modeled_cost.sum()), cost, abs_tol=.015):
        raise ValueError('Daily paid-hour/expense totals do not reconcile.')
    ws.append([])
    ws.append(['Daily paid hours and estimated expense'])
    ws.append(['Scheduled date', 'Active trainer-hours', 'Paid trainer-hours', 'Estimated expense ($)'])
    daily_header = ws.max_row
    for cell in ws[daily_header]:
        cell.fill = PatternFill('solid', fgColor=TEAL)
        cell.font = Font(name='Arial', bold=True, color=NAVY)
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    for date, row in daily.iterrows():
        ws.append([date.to_pydatetime(), float(row.active_hours), float(row.paid_hours), float(row.modeled_cost)])
        ws.cell(ws.max_row, 1).number_format = 'mm/dd/yy'
        for col in (2, 3): ws.cell(ws.max_row, col).number_format = '0.0'
        ws.cell(ws.max_row, 4).number_format = '$#,##0.00'
    ws.append(['Paid hours include modeled block preparation/cleanup and paid short gaps. Closed dates have no scheduled row.'])
    ws.column_dimensions['C'].width = 23
    ws.column_dimensions['D'].width = 25
    ws=book.create_sheet('Headcount by interval',0)
    _w(ws,['Date and time','Recommended headcount','Forecast need','Potential shortage','Potential surplus','Treatment'],[
        (r.block_start_dt.to_pydatetime(),int(r.scheduled_trainers),int(r.required_trainers),int(r.uncovered_trainers),max(0,int(r.scheduled_trainers-r.required_trainers)),'Synthetic demonstration' if synthetic else 'Historical demonstration' if settings.stale_data_demo_override else 'Research location' if location_id.casefold()!='facility_1' else 'Hypothetical expansion' if settings.capacity>8 else 'Proposed')
        for r in c.itertuples(index=False)],widths={'Date and time':25,'Recommended headcount':26,'Forecast need':20,'Potential shortage':22,'Potential surplus':22,'Treatment':22})
    for row in ws.iter_rows(min_row=2):
        row[0].number_format='yyyy-mm-dd hh:mm'
        if row[3].value:row[3].fill=PatternFill('solid',fgColor=AMBER)
    ws.cell(1,7,'Location ID')
    ws.cell(1,7).fill = PatternFill('solid', fgColor=TEAL)
    ws.cell(1,7).font = Font(name='Arial', size=10, bold=True, color=NAVY)
    ws.cell(1,7).alignment = Alignment(wrap_text=True, vertical='center')
    for row in range(2,ws.max_row+1):ws.cell(row,7,_str_safe(location_id))
    ws.column_dimensions['G'].width=22
    from workbook_design_v24 import finish_workbook
    finish_workbook(book,run,q,policy)
    book.active=0
    buffer=BytesIO();book.save(buffer)
    return buffer.getvalue()
