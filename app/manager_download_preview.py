"""Read the actual selected Excel workbook to preview exactly what a manager downloads."""
from __future__ import annotations
from io import BytesIO
from contextlib import closing
from datetime import datetime, time
import math
import pandas as pd
from openpyxl import load_workbook
from gm_guidance_v18 import manager_strategy_label
from manager_plan_export import SHIFT_COUNT_LABEL, manager_download_bytes, available_choices
from manager_workbook import SHEETS, SHIFT_HEADERS, WEEK_HEADERS, staffing_option_identifiers

LEGACY_EXPECTED = ['Start Here', 'Weekly Totals', 'Trainer Shifts', 'Coverage Check', 'Review Notes']

EXPECTED = ['Headcount by interval'] + LEGACY_EXPECTED
CALENDAR_EXPECTED = ['Start Here','Week 1','Week 2','Week 3','Week 4','Headcount by interval'] + LEGACY_EXPECTED[1:]
AUDITED_CALENDAR = CALENDAR_EXPECTED + ['Technical Evidence']
REVISION_SHEETS = ['Update Summary', 'Common slot changes']

def _simple_preview(book):
    summary, schedule, shifts = (book[name] for name in SHEETS)
    weekly = pd.DataFrame(list(summary.iter_rows(min_row=9, max_row=12, values_only=True)), columns=WEEK_HEADERS)
    if weekly["Week starting"].isna().any():
        raise ValueError("Workbook is missing its four-week summary.")
    shift_rows = [row for row in shifts.iter_rows(min_row=3, values_only=True) if isinstance(row[0], datetime)]
    shift_rows = pd.DataFrame(shift_rows, columns=SHIFT_HEADERS)
    hours, cost, uncovered = (float(summary.cell(13, col).value) for col in range(2, 5))
    checks = ((hours, weekly[WEEK_HEADERS[1]].sum()), (hours, shift_rows[SHIFT_HEADERS[4]].sum()),
              (cost, weekly[WEEK_HEADERS[2]].sum()), (cost, shift_rows[SHIFT_HEADERS[5]].sum()),
              (uncovered, weekly[WEEK_HEADERS[3]].sum()))
    if not all(math.isclose(total, detail, abs_tol=.015) for total, detail in checks):
        raise ValueError("Workbook preview and staffing totals disagree.")
    intervals = []
    days = ()
    for row in schedule.iter_rows(min_row=4, values_only=True):
        if row[0] == "Local time":
            days = row[1:8]
        elif isinstance(row[0], time):
            for day, count in zip(days, row[1:8]):
                if count != "Closed":
                    intervals.append((datetime.combine(day.date(), row[0]), count))
    headcount = pd.DataFrame(sorted(intervals), columns=["Date and time", "Recommended headcount"])
    if headcount.empty:
        raise ValueError("Workbook is missing its four-week schedule.")
    identifiers = staffing_option_identifiers(book)
    scenario, policy = identifiers if identifiers is not None else summary["B4"].value.split(" ", 1)
    return {"headcount": headcount, "scenario": scenario, "policy": policy,
            "start": str(summary["B3"].value.date()), "weeks": len(weekly), "paid_hours": hours,
            "cost": cost, "shifts": len(shift_rows), "uncovered_hours": uncovered, "weekly": weekly,
            "sample_shifts": shift_rows.head(7), "coverage_rows": int(headcount["Recommended headcount"].map(lambda value: isinstance(value, int)).sum())}


def extract_workbook_preview(workbook_bytes: bytes) -> dict:
    """Pure function. No saved-plan, model or disk modification."""
    with closing(load_workbook(BytesIO(workbook_bytes), data_only=True, read_only=True)) as wb:
        if tuple(wb.sheetnames) == SHEETS:
            return _simple_preview(wb)
        if wb.sheetnames not in (EXPECTED, LEGACY_EXPECTED, CALENDAR_EXPECTED, AUDITED_CALENDAR,
                                 CALENDAR_EXPECTED + REVISION_SHEETS, AUDITED_CALENDAR + REVISION_SHEETS):
            raise ValueError('The selected file does not have the expected staffing worksheets.')
        config = {str(r[0]): r[2] for r in wb['Start Here'].iter_rows(min_row=4, max_row=15, values_only=True) if r[0] is not None}
        required = {'Demand estimate', 'Scheduling approach', 'First planning Monday', 'Weeks', 'Estimated paid trainer-hours', 'Estimated labor cost ($)', 'Modeled uncovered trainer-hours'}
        shift_count = config.get(SHIFT_COUNT_LABEL, config.get('Shift assignments'))
        if not required.issubset(config) or shift_count is None:
            raise ValueError('Workbook summary is incomplete.')
        def rows(sheet):
            iterator = wb[sheet].iter_rows(values_only=True)
            header = next(iterator)
            return pd.DataFrame(list(iterator), columns=header)
        weekly = rows('Weekly Totals')
        shifts = rows('Trainer Shifts')
        coverage = rows('Coverage Check')
        if weekly.shape[0] != 4 or shifts.empty or coverage.empty:
            raise ValueError('Workbook is missing its four-week schedule or coverage results.')
        hours = float(pd.to_numeric(weekly['Paid trainer-hours'], errors='raise').sum())
        cost = float(pd.to_numeric(weekly['Estimated wages ($)'], errors='raise').sum())
        if not math.isclose(hours, float(config['Estimated paid trainer-hours']), abs_tol=0.015):
            raise ValueError('Workbook preview and paid-hour totals disagree.')
        if not math.isclose(cost, float(config['Estimated labor cost ($)']), abs_tol=0.015):
            raise ValueError('Workbook preview and modeled costs disagree.')
        if len(shifts) != int(shift_count):
            raise ValueError('Workbook preview and shift counts disagree.')
        headcount = rows('Headcount by interval') if 'Headcount by interval' in wb.sheetnames else pd.DataFrame()
        if not headcount.empty:
            if len(headcount)!=len(coverage) or not (headcount['Recommended headcount'].to_numpy()==coverage['Trainers scheduled'].to_numpy()).all():
                raise ValueError('Headcount worksheet and supporting coverage disagree.')
        return {'headcount':headcount,'scenario': str(config['Demand estimate']), 'policy': str(config['Scheduling approach']),
                'start': str(config['First planning Monday']), 'weeks': int(config['Weeks']),
                'paid_hours': hours, 'cost': cost, 'shifts': len(shifts),
                'uncovered_hours': float(config['Modeled uncovered trainer-hours']),
                'weekly': weekly, 'sample_shifts': shifts.head(7), 'coverage_rows': len(coverage)}


def render_selected_download(run, scenario: str, policy: str, key: str, show_shifts: bool = True):
    """Only exposes downloadable bytes when the Excel has been generated and reconciled."""
    import streamlit as st
    if (scenario, policy) not in available_choices(run):
        st.info('This option was not calculated. Enable all demand options and both approaches in Setup & Run, then generate a new plan.')
        return
    try:
        payload = manager_download_bytes(run, scenario, policy)
        view = extract_workbook_preview(payload)
    except (ValueError, TypeError, KeyError, OSError) as error:
        st.error('Unable to prepare a matching Excel file: ' + str(error))
        return
    st.markdown(f'**{manager_strategy_label(scenario)} · {policy} · four weeks from {view["start"]}**')
    a,b,c,d=st.columns(4)
    a.metric('Estimated wages', f'${view["cost"]:,.0f}')
    b.metric('Paid hours', f'{view["paid_hours"]:,.1f}')
    c.metric('30-minute intervals', f'{view["coverage_rows"]:,}')
    d.metric('Forecast gap (hours)', f'{view["uncovered_hours"]:,.1f}')
    st.dataframe(view['weekly'], width='stretch', hide_index=True)
    if not view['headcount'].empty:
        st.dataframe(view['headcount'].head(12),width='stretch',hide_index=True)
    if show_shifts:
        with st.expander('Supporting evidence: sample anonymous assignments'):
            st.dataframe(view['sample_shifts'], width='stretch', hide_index=True)
    st.caption('Only this selected option is included. Worker IDs may be placeholders; costs are estimates.')
    from workbook_design_v24 import workbook_filename
    st.download_button(
        'Download four-week headcount schedule (Excel .xlsx)', payload,
        file_name=workbook_filename(run,scenario,policy),
        mime='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        key=f'minimal_download_{key}_{scenario}_{policy}', type='primary', width='stretch')
