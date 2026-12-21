"""Presentation of existing plan outputs. No forecasting, allocation or plan writes."""
from __future__ import annotations
from dataclasses import asdict
import json
import math
import re
import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.formatting.rule import CellIsRule
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.page import PageMargins
from chart_views_v202 import calendar_cells

GREEN='30BE20'
DARK='246C1D'
INK='171C20'
MUTED='505961'
PALE='EFF9EC'
NEUTRAL='EEF0F2'
AMBER='FFF5DF'
WEEK_SHEETS=[f'Week {n}' for n in range(1,5)]

def safe_text(value):
    text=str(value)
    return "'"+text if text.lstrip().startswith(('=','+','-','@')) else text

def write_literal_text(cell, value):
    """Write an Excel text cell without reinterpreting its content."""
    cell.value = str(value)
    cell.data_type = 's'

def workbook_filename(run,q,policy,revision=False):
    """Download name only; saved-plan names and storage remain untouched."""
    ctx=run.get('location_context') or {}
    facility=ctx.get('location_id','facility')
    start=pd.Timestamp(run['settings'].start)
    pieces=['Workforce',facility,start.strftime('%Y-%m-%d'),(start+pd.Timedelta(days=27)).strftime('%Y-%m-%d'),q.upper(),policy]
    if revision or run.get('audit',{}).get('revision_id'):
        pieces+=['revision',str(run.get('audit',{}).get('revision_id','draft'))[:12]]
    return '_'.join(re.sub(r'[^A-Za-z0-9-]+','-',str(x)).strip('-') or 'plan' for x in pieces)+'.xlsx'

def financial_details(run,q,policy):
    """Read the native paid components; never infer unrecorded gaps/buffers."""
    selected=lambda key:run[key].loc[lambda x:(x.scenario==q)&(x.policy==policy)].copy()
    shifts=selected('schedules');coverage=selected('coverage');weekly=selected('weekly').sort_values('week_start')
    shifts['week_start']=pd.to_datetime(shifts.week_start)
    coverage['week_start']=pd.to_datetime(coverage.week_start)
    details=[]
    for row in weekly.itertuples():
        week=pd.Timestamp(row.week_start);s=shifts[shifts.week_start==week];c=coverage[coverage.week_start==week]
        active=float(((pd.to_datetime(s.shift_end)-pd.to_datetime(s.shift_start)).dt.total_seconds()/3600).sum())
        expected=float(c.scheduled_trainers.sum())*.5
        if not math.isclose(active,expected,abs_tol=.015):raise ValueError('Active work blocks and interval headcounts disagree.')
        prep=float(s.paid_buffer_hours.sum()) if 'paid_buffer_hours' in s and s.paid_buffer_hours.notna().all() else None
        gap=float(s.paid_gap_hours.sum()) if 'paid_gap_hours' in s and s.paid_gap_hours.notna().all() else None
        if prep is not None and gap is not None and not math.isclose(active+prep+gap,float(row.modeled_paid_hours),abs_tol=.015):
            raise ValueError('Active time, preparation/cleanup and paid gaps do not reconcile.')
        details.append(dict(week=week,required=float(row.required_trainer_hours),active=active,prep=prep,gap=gap,
            paid=float(row.modeled_paid_hours),wages=float(row.estimated_labor_cost_usd),uncovered=float(row.uncovered_trainer_hours)))
    return details

def print_settings(ws,area,repeat=None):
    ws.sheet_view.showGridLines=False
    ws.page_setup.orientation='landscape'
    ws.page_setup.paperSize=ws.PAPERSIZE_LETTER
    ws.page_setup.fitToWidth=1
    ws.page_setup.fitToHeight=0
    ws.sheet_properties.pageSetUpPr.fitToPage=True
    ws.page_margins=PageMargins(left=.3,right=.3,top=.3,bottom=.3,header=.12,footer=.12)
    ws.print_area=area
    if repeat:ws.print_title_rows=repeat
    ws.oddFooter.center.text='Staffing draft'
    ws.oddFooter.right.text='Page &P of &N'
    for section in (ws.oddFooter.center,ws.oddFooter.right):section.size=9;section.font='Arial'

def _span(ws,row,text,start=1,end=8,size=10,bold=False,color=INK):
    ws.merge_cells(start_row=row,start_column=start,end_row=row,end_column=end)
    cell=ws.cell(row,start,safe_text(text));cell.font=Font(name='Arial',size=size,bold=bold,color=color)
    cell.alignment=Alignment(vertical='center',wrap_text=False)
    return cell

def _summary(book,run,q,policy,details,revision):
    ws=book['Start Here'];ctx=run.get('location_context') or {};start=pd.Timestamp(run['settings'].start)
    for merged in list(ws.merged_cells.ranges):ws.unmerge_cells(str(merged))
    for row in ws:
        for c in row:
            c.font=Font(name='Arial',size=10,color=INK)
            c.fill=PatternFill(fill_type=None)
            c.alignment=Alignment(vertical='center')
    _span(ws,1,'Workforce staffing plan',size=16,bold=True)
    facility=ws['C23'].value or ctx.get('facility_name',ctx.get('location_id','Facility'))
    _span(ws,2,f"{facility}  /  {start:%b %d} – {start+pd.Timedelta(days=27):%b %d, %Y}",size=11)
    ws.row_dimensions[1].height=26;ws.row_dimensions[2].height=22;ws.row_dimensions[3].height=7
    for col,width in {'A':26,'B':10,'C':29,'D':3,'E':19,'F':9,'G':9,'H':13}.items():ws.column_dimensions[col].width=width
    for n in range(4,16):
        if ws.cell(n,1).value is not None:
            ws.merge_cells(start_row=n,start_column=1,end_row=n,end_column=2)
            ws.merge_cells(start_row=n,start_column=3,end_row=n,end_column=4)
            ws.cell(n,1).font=Font(name='Arial',size=10,color=MUTED)
            ws.cell(n,3).font=Font(name='Arial',size=11,color=INK,bold=n in (6,10,11,12))
            ws.cell(n,3).alignment=Alignment(vertical='center',horizontal='left')
        ws.row_dimensions[n].height=23
    totals={k:sum(d[k] for d in details) if all(d[k] is not None for d in details) else 'Not recorded' for k in ('required','active','prep','gap')}
    for row,label,key in ((4,'Required active hours','required'),(5,'Recommended active hours','active'),(6,'Preparation / cleanup hours','prep'),(7,'Paid short-gap hours','gap')):
        _span(ws,row,label,start=5,end=7,color=MUTED)
        ws.cell(row,8,totals[key]);ws.cell(row,8).number_format='#,##0.0'
    _span(ws,9,'Active + preparation / cleanup + paid gaps = paid hours.',start=5,end=8,size=9,color=MUTED)
    _span(ws,11,'Estimated expense. Actual payroll savings are unverified.',start=5,end=8,size=9,color=MUTED)
    _span(ws,13,'Commitment protection',start=5,end=8,bold=True)
    _span(ws,14,'Weeks 1–2 protected. Week 3 re-planned. Week 4 added.' if revision else 'Initial draft. No commitments recorded.',start=5,end=8,size=9)
    ws['A16']=None;ws.row_dimensions[16].height=8
    _span(ws,17,str(ws['A17'].value),bold=True,color=DARK);ws.row_dimensions[17].height=19
    _span(ws,18,'Use Week 1–4 for half-hour trainer headcounts. The manager assigns named trainers.');ws.row_dimensions[18].height=20
    _span(ws,19,'Gap n means n additional trainers are needed. Review gaps before confirming the draft.');ws.row_dimensions[19].height=20
    lineage_sheet='Update Summary' if 'Update Summary' in book else 'Technical Evidence'
    _span(ws,20,'Revised '+str(revision['decision'])+'. See '+lineage_sheet+' for lineage.' if revision else 'Supporting data and assumptions follow the four weekly calendars.');ws.row_dimensions[20].height=20
    _span(ws,21,'Local timezone: '+str(ctx.get('timezone','America/New_York')),size=9,color=MUTED);ws.row_dimensions[21].height=18
    if ws['A22'].value:_span(ws,22,str(ws['A22'].value),size=9,color='80530A');ws.row_dimensions[22].height=20
    else:ws.row_dimensions[22].height=5
    # Retain established machine-read cells. Group supporting assumptions below
    # the printed summary instead of duplicating or deleting them.
    ws.row_dimensions.group(23,32,hidden=True)
    ws.sheet_properties.outlinePr.summaryBelow=False
    ws.freeze_panes=None
    ws.sheet_properties.tabColor=GREEN
    print_settings(ws,'A1:H22')
    ws.oddHeader.right.text=safe_text(str(ctx.get('location_id','facility')))

def _weekly_calendars(book,run,q,policy,details,revision):
    ctx=run.get('location_context') or {};settings=run['settings']
    for name in WEEK_SHEETS:
        if name in book:del book[name]
    for index,detail in enumerate(details,1):
        week=detail['week'];ws=book.create_sheet(f'Week {index}',index)
        for col in 'ABCDEFGH':ws.column_dimensions[col].width=13
        ws.column_dimensions['A'].width=14
        _span(ws,1,f'Week {index}  /  {week:%b %d} – {week+pd.Timedelta(days=6):%b %d, %Y}',size=14,bold=True)
        facility=(book['Start Here']['C23'].value if 'Start Here' in book else None) or ctx.get('facility_name',ctx.get('location_id','Facility'))
        _span(ws,2,str(facility)+'  /  '+str(ctx.get('timezone','America/New_York')),size=10)
        status='Protected commitments' if revision and index<=2 else 'Re-planned future week' if revision and index==3 else 'Newly added week' if revision else 'Initial draft'
        demo='Synthetic demonstration' if ctx.get('dataset_kind')=='synthetic' else 'Historical demonstration' if settings.stale_data_demo_override else 'Proposed draft'
        _span(ws,3,f'{q.upper()}  /  {policy}  /  {status}  /  {demo}',size=10,color=DARK)
        _span(ws,4,f"Active {detail['active']:,.1f} h    Paid {detail['paid']:,.1f} h    Estimated wages ${detail['wages']:,.2f}    Uncovered {detail['uncovered']:,.1f} h",size=10,bold=True)
        _span(ws,5,'Numbers = trainers per half-hour. Gap n = additional trainers needed. Closed / Missing are not zero.',size=9,color=MUTED)
        for row,height in ((1,24),(2,18),(3,18),(4,20),(5,17),(6,5),(7,28),(8,18)):ws.row_dimensions[row].height=height
        ws.cell(7,1,'Local time');ws.cell(8,1,'30-minute start')
        days=pd.date_range(week,periods=7)
        for col,day in enumerate(days,2):
            ws.cell(7,col,day.to_pydatetime()).number_format='ddd, mmm d'
            ws.cell(8,col,'Protected' if revision and index<=2 else 'Re-plan' if revision and index==3 else 'New week' if revision else 'Draft')
        for row in ws.iter_rows(min_row=7,max_row=8,max_col=8):
            for cell in row:
                cell.font=Font(name='Arial',size=10,bold=cell.row==7,color=INK if cell.row==7 else DARK)
                cell.fill=PatternFill('solid',fgColor=GREEN if cell.row==7 else PALE)
                cell.alignment=Alignment(horizontal='center',vertical='center')
        cells=calendar_cells(run,week,q,policy);opened=cells[cells.status!='Closed']
        # Include closed cells between the earliest/latest operating interval,
        # never convert an absent expected observation to zero.
        minutes=list(range(int(opened.minute.min()),int(opened.minute.max())+1,30)) if len(opened) else [0]
        lookup=cells.set_index(['date','minute']);gap_count=missing_count=0
        for row,minute in enumerate(minutes,9):
            ws.cell(row,1,(pd.Timestamp('2000-01-01')+pd.Timedelta(minutes=minute)).to_pydatetime()).number_format='h:mm AM/PM'
            ws.row_dimensions[row].height=15.5
            for col,day in enumerate(days,2):
                item=lookup.loc[(str(day.date()),minute)];cell=ws.cell(row,col)
                cell.font=Font(name='Arial',size=10,color=INK)
                cell.alignment=Alignment(horizontal='center',vertical='center')
                if item.status=='Closed':
                    cell.value='Closed';cell.fill=PatternFill('solid',fgColor=NEUTRAL);cell.font=Font(name='Arial',size=9,color=MUTED)
                elif item.status=='Missing':
                    cell.value='Missing';cell.fill=PatternFill('solid',fgColor=AMBER);missing_count+=1
                else:
                    cell.value=int(item.scheduled);cell.number_format='0'
                    gap=max(0,int(item.required-item.scheduled))
                    if gap:
                        gap_count+=1;cell.number_format=f'0"  Gap {gap}"';cell.fill=PatternFill('solid',fgColor=AMBER);cell.font=Font(name='Arial',size=10,bold=True,color='80530A')
                    else:
                        ws.conditional_formatting.add(cell.coordinate,CellIsRule(operator='greaterThan',formula=['0'],fill=PatternFill('solid',fgColor=PALE)))
            ws.cell(row,1).font=Font(name='Arial',size=10,color=MUTED)
        end=8+len(minutes)
        _span(ws,end+1,f'{gap_count} intervals with a staffing gap. {missing_count} missing intervals. Trainer limit: {settings.capacity}.',size=9,color=MUTED)
        ws.row_dimensions[end+1].height=18
        # Explicit continuation pages for long opening windows; headers repeat.
        for boundary in range(33,end,24):ws.row_breaks.append(Break(id=boundary))
        ws.freeze_panes='B9';ws.sheet_properties.tabColor=GREEN
        ws.sheet_view.zoomScale=100
        print_settings(ws,f'A1:H{end+1}',repeat='1:8')
        ws.oddHeader.left.text=safe_text(str(ctx.get('location_id','facility'))+'  '+week.strftime('%b %d, %Y'))

def finish_workbook(book,run,q,policy,revision=None):
    audit=run.get('audit') or {}
    if revision is None and audit.get('lock_end_exclusive'):
        revision={'decision':audit.get('decision',run['settings'].start)}
    if revision:
        decision=pd.Timestamp(revision['decision']);lock=decision+pd.Timedelta(days=14)
        for row in book['Headcount by interval'].iter_rows(min_row=2):
            stamp=pd.Timestamp(row[0].value)
            row[5].value='Committed' if stamp<lock else 'Re-optimized' if stamp<lock+pd.Timedelta(days=7) else 'New week'
    details=financial_details(run,q,policy)
    # Keep original table names/columns/row counts; append native financial detail.
    weekly=book['Weekly Totals']
    for col,label in enumerate(('Recommended active hours','Preparation / cleanup hours','Paid short-gap hours'),7):
        weekly.cell(1,col,label)
        weekly.column_dimensions[chr(64+col)].width=25
        for row,detail in enumerate(details,2):weekly.cell(row,col,detail[('active','prep','gap')[col-7]] if detail[('active','prep','gap')[col-7]] is not None else 'Not recorded')
    for row in weekly.iter_rows(min_row=2):
        for cell in row[1:]:cell.number_format='$#,##0.00' if cell.column==4 else '#,##0.0' if cell.column!=6 else '#,##0'
    for cell in weekly[1]:cell.font=Font(name='Arial',size=10,bold=True,color=INK);cell.fill=PatternFill('solid',fgColor=GREEN);cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
    weekly.row_dimensions[1].height=32
    notes=book['Review Notes']
    context=run.get('location_context') or {}
    registration=context.get('model_profile')=='registration_hgb_v1'
    # Called again by the revision wrapper: avoid duplicating metadata.
    for row in notes.iter_rows():
        if row[0].value=='Plan metadata':
            notes.delete_rows(row[0].row,notes.max_row-row[0].row+1);break
    metadata_sheet = notes
    separate_evidence=bool(revision or registration)
    if separate_evidence:
        if 'Technical Evidence' in book:
            del book['Technical Evidence']
        metadata_sheet = book.create_sheet('Technical Evidence')
        metadata_sheet.column_dimensions['A'].width = 34
        metadata_sheet.column_dimensions['B'].width = 100
        metadata_sheet.append(['Audit field', 'Recorded value'])
        if registration:
            for label, value in (
                ('Forecast profile', 'Registration-only histogram gradient boosting ('+context['model_profile']+')'),
                ('Input contract', context.get('input_contract','Unavailable')),
                ('Input SHA-256', context.get('adapter_input_sha256') or context.get('input_payload_sha256','Unavailable')),
                ('Source export cutoff', context.get('export_cutoff','Unavailable')),
                ('Training cutoff', context.get('training_cutoff','Unavailable')),
                ('Calibration', context.get('calibration','none')),
            ):
                metadata_sheet.append([label])
                if value is not None:
                    write_literal_text(metadata_sheet.cell(metadata_sheet.max_row,2), value)
    else:
        metadata_sheet.append(['Plan metadata'])
    metadata={'Plan ID':run.get('plan_id','Not recorded'),'Facility context':run.get('location_context',{}),'Operating settings':asdict(run['settings']),'Calendar exceptions':run.get('calendar_exceptions',{}),'Revision audit':run.get('audit',{})}
    for key,value in metadata.items():
        text=json.dumps(value,sort_keys=True,default=str) if isinstance(value,dict) else str(value)
        # Preserve complete evidence without Excel's per-cell character limit.
        for offset in range(0,max(1,len(text)),500):
            metadata_sheet.append([key if offset==0 else key+' (continued)'])
            r = metadata_sheet.max_row
            if not separate_evidence:
                metadata_sheet.merge_cells(start_row=r,start_column=2,end_row=r,end_column=4)
            cell = metadata_sheet.cell(r, 2)
            write_literal_text(cell, text[offset:offset+500])
            cell.alignment = Alignment(wrap_text=True, vertical='top')
            metadata_sheet.row_dimensions[r].height = 90
    # Reset tab order only on this newly generated in-memory workbook.
    book.move_sheet('Start Here',offset=-book.index(book['Start Here']))
    _weekly_calendars(book,run,q,policy,details,revision)
    _summary(book,run,q,policy,details,revision)
    order=['Start Here',*WEEK_SHEETS,'Headcount by interval','Weekly Totals','Trainer Shifts','Coverage Check','Review Notes','Technical Evidence','Update Summary','Common slot changes']
    for target,name in enumerate(name for name in order if name in book):
        book.move_sheet(name,offset=target-book.index(book[name]))
    for ws in book.worksheets[5:]:
        ws.sheet_properties.tabColor=None
        print_settings(ws,ws.dimensions,repeat='1:1')
        ws.freeze_panes='B2'
        for row in ws:
            for cell in row:
                if cell.value is not None:
                    cell.font=Font(name='Arial',size=10,color=INK,bold=cell.font.bold,italic=cell.font.italic)
        if ws.title=='Update Summary':
            for row in ws.iter_rows(min_row=2):
                for cell in row:cell.alignment=Alignment(wrap_text=True,vertical='center')
                ws.row_dimensions[row[0].row].height=60 if len(str(row[1].value or ''))>170 else 30
                if str(row[0].value or '').endswith('wages ($)') and row[1].data_type=='n':
                    row[1].number_format='$#,##0.00;[Red]($#,##0.00)'
    book.active=0
