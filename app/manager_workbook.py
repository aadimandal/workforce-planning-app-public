"""Render already calculated staffing records for managers."""
from dataclasses import asdict
import json
from datetime import date, time
from io import BytesIO
import math
from types import SimpleNamespace

import pandas as pd
from openpyxl import Workbook
from openpyxl.packaging.custom import StringProperty
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break

from chart_views_v202 import calendar_cells, week_label
from gm_guidance_v18 import manager_strategy_label
from workbook_design_v24 import financial_details, print_settings, write_literal_text

SHEETS = ("Summary", "Staffing Schedule", "Trainer Shifts")
WEEK_HEADERS = ("Week starting", "Paid trainer-hours", "Estimated wages", "Uncovered trainer-hours")
SHIFT_HEADERS = ("Date", "Trainer ID", "Shift start", "Shift end", "Paid hours", "Estimated wages")
DATE = "ddd, mmm d, yyyy"
CAL_DATE = "ddd, mmm d"
TIME = "h:mm AM/PM"
HOURS = "#,##0.0"
CURRENCY = '$#,##0.00;($#,##0.00)'
GREEN = "30BE20"
PALE = "EDF7EB"
GRAY = "F0F1F2"
AMBER = "FFF2D8"
INK = "000000"
LINE = Side(style="thin", color="D9DDE0")
OPTION_PROPERTIES = ("StaffingQuantile", "SchedulingApproach")


def staffing_option_label(quantile, policy):
    return f"{manager_strategy_label(quantile)} · {policy}"


def staffing_option_identifiers(book):
    try:
        return tuple(book.custom_doc_props[name].value for name in OPTION_PROPERTIES)
    except KeyError:
        return None


def _put(ws, row, col, value, *, fmt=None, bold=False, fill=None, align=None, size=11):
    cell = ws.cell(row, col)
    if isinstance(value, str):
        write_literal_text(cell, value)
    else:
        cell.value = value
    cell.font = Font(name="Arial", color=INK, bold=bold, size=size)
    cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
    if fmt:
        cell.number_format = fmt
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    return cell


def _span(ws, row, text, end, *, start=1, fill=None, size=11, bold=False, height=23):
    ws.merge_cells(start_row=row, start_column=start, end_row=row, end_column=end)
    _put(ws, row, start, text, fill=fill, size=size, bold=bold)
    if fill:
        for col in range(start + 1, end + 1):
            ws.cell(row, col).fill = PatternFill("solid", fgColor=fill)
    ws.row_dimensions[row].height = height


def _row(ws, row, values, *, formats=(), fill=None, bold=False, align=None):
    for col, value in enumerate(values, 1):
        fmt = formats[col - 1] if col <= len(formats) else None
        _put(ws, row, col, value, fmt=fmt, fill=fill, bold=bold, align=align)
    ws.row_dimensions[row].height = 21


def _layout(ws, widths, freeze, *, repeat=None, title="Staffing plan"):
    for col, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(col)].width = width
    print_settings(ws, ws.dimensions, repeat=repeat)
    ws.sheet_properties.tabColor = GREEN
    ws.freeze_panes = freeze
    ws.oddFooter.center.text = title


def _serialize(book, quantile, policy):
    for name, value in zip(OPTION_PROPERTIES, (quantile.upper(), policy), strict=True):
        book.custom_doc_props.append(StringProperty(name=name, value=value))
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def _audit_property(book, context, settings, audit, dates):
    identity = context.get("input_payload_sha256") or context.get("parent_input_sha256")
    build = context.get("application_build") or context.get("build")
    if not identity or not build:
        return
    record = {
        "build":build, "facility":context.get("location_id"), "timezone":context.get("timezone"),
        "booking_zip_sha256":identity, "proposal_input_sha256":context.get("input_sha256"), "dates":dates,
        "model_profile":context.get("model_profile"), "purpose":context.get("purpose"),
        "effective_settings":{**(vars(settings) if isinstance(settings, SimpleNamespace) else asdict(settings)), **{key:audit[key] for key in ("quantile", "policy") if key in audit}},
        "calendar_exceptions":context.get("calendar_exceptions", context.get("operating_exceptions", {})),
        "parent_plan_id":audit.get("parent_plan_id") or context.get("parent_id"),
    }
    book.custom_doc_props.append(StringProperty(name="PlanReproduction", value=json.dumps(record, sort_keys=True)))


def _local(value, zone):
    stamp = pd.Timestamp(value)
    if pd.isna(stamp):
        raise ValueError("A staffing record is missing its date or time.")
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert(zone).tz_localize(None)
    return stamp


def _facility(context):
    location = context.get("location_id", "facility_1")
    return (context.get("facility_display_name") or context.get("facility_name") or
            context.get("label") or ("Facility 1" if location == "facility_1" else location))


def _status(context, settings, revised):
    stage = "Weekly update" if revised else "Staffing plan"
    if context.get("purpose") == "internal_planning":
        scope = " · Synthetic QA" if context.get("source_data_class") == "synthetic" else (
            " · Historical replay" if context.get("historical_replay") else "")
        return f"Internal planning recommendation · {stage}{scope}"
    if context.get("source_data_class") == "synthetic":
        return f"Synthetic QA · {stage} · For software testing"
    if context.get("dataset_kind") == "synthetic":
        return f"Synthetic demonstration · {stage} draft"
    purpose = context.get("purpose")
    if purpose == "current_shadow":
        return f"Current shadow evaluation · {stage} draft"
    if purpose == "historical_replay" or getattr(settings, "stale_data_demo_override", False):
        return f"Historical evaluation · {stage} draft"
    return f"{stage} draft · Manager review required"


def _summary_header(ws, facility, start, end, option, status, settings):
    _span(ws, 1, "Workforce Planning | Staffing summary", 4, size=17, bold=True, height=30)
    for row, label, value in ((2, "Facility", facility), (4, "Staffing option", option), (5, "Plan status", status)):
        _put(ws, row, 1, label, bold=True)
        _span(ws, row, value, 4, start=2)
    _row(ws, 3, ("Planning dates", start, "to", end), formats=(None, DATE, None, DATE))
    _row(ws, 6, ("Assumed hourly wage", float(settings.hourly_rate)), formats=(None, CURRENCY))
    _span(ws, 7, f"While open, plan for {settings.min_trainers} to {settings.capacity} trainers. "
          f"Use at most {settings.athletes_per_trainer} athletes per trainer.", 4)


def _warnings(ws, row, cells, capacity, *, protected=False):
    opened = cells[cells.status.eq("Open")]
    gaps = int(opened.required.gt(opened.scheduled).sum())
    over = int(opened.required.gt(capacity).sum())
    missing = int(cells.status.eq("Missing").sum())
    for count, text in ((gaps, "with a staffing shortage"), (over, "with a requirement above the trainer limit"),
                        (missing, "with missing staffing information")):
        if count:
            _span(ws, row, f"Review {count:,} half-hour intervals {text}.", 4, fill=AMBER)
            row += 1
    if protected:
        _span(ws, row, "Review shortages during committed dates. Their staffing stays fixed.", 4, fill=AMBER)
        row += 1
    return row


def _revision_summary(ws, row, start, lock, costs):
    added = start + pd.Timedelta(days=21)
    _span(ws, row, "Weekly update", 4, fill=PALE, bold=True)
    for offset, (label, first, last) in enumerate((
        ("Committed dates", start, lock), ("Editable dates", lock, added),
        ("Added week", added, start + pd.Timedelta(days=28)),
    ), 1):
        _row(ws, row + offset, (label, first.date(), "to", (last - pd.Timedelta(days=1)).date()),
             formats=(None, DATE, None, DATE))
    row += 4
    same_dates = costs.get("editable_overlap") or {}
    _row(ws, row, ("Same editable dates", "Original wages", "Revised wages", "Wage difference"), fill=PALE, bold=True)
    ws.row_dimensions[row].height = 28
    if same_dates and all(same_dates.get(key) is not None for key in ("retained_wages_usd", "revised_wages_usd", "wage_change_usd")):
        _row(ws, row + 1, ("Estimated wages", same_dates["retained_wages_usd"], same_dates["revised_wages_usd"],
                           same_dates["wage_change_usd"]), formats=(None, CURRENCY, CURRENCY, CURRENCY))
    else:
        _span(ws, row + 1, "A same-editable-date wage comparison is unavailable for this plan.", 4)
    _row(ws, row + 2, ("Added-week expense", costs["appended_week"]["revised_wages_usd"]), formats=(None, CURRENCY))
    return row + 3


def _schedule(ws, calendars, capacity, zone, *, proposal=False):
    _span(ws, 1, "Staffing schedule", 8, bold=True, size=17, height=30)
    _span(ws, 2, "Read the recommended trainers for each half-hour. A cell can also show how many more are needed.", 8)
    commitment_legend = " * marks committed staffing." if proposal else ""
    _span(ws, 3, f"Over is the requirement above {capacity} trainers. Times use {zone}.{commitment_legend}", 8)
    row = 4
    large_requirements = []
    for index, (week, cells, labels) in enumerate(calendars, 1):
        if index > 1:
            ws.row_breaks.append(Break(id=row - 1))
        days = list(pd.date_range(week, periods=7))
        _span(ws, row, "Selected week · Unapproved proposal" if proposal else f"Week {index}", 8, fill=PALE, bold=True)
        _row(ws, row + 1, ("Local time", *(day.date() for day in days)), formats=(None, *(CAL_DATE,) * 7),
             fill=PALE, bold=True, align="center")
        _row(ws, row + 2, ("30-minute start", *(labels.get(day.date(), "") for day in days)), align="center")
        row += 3
        active = cells[cells.status.ne("Closed")]
        minutes = [0] if active.empty else range(int(active.minute.min()), int(active.minute.max()) + 1, 30)
        lookup = cells.set_index(["date", "minute"])
        for minute in minutes:
            _put(ws, row, 1, time(minute // 60, minute % 60), fmt=TIME, align="center")
            for col, day in enumerate(days, 2):
                item = lookup.loc[(str(day.date()), minute)]
                if item.status != "Open":
                    _put(ws, row, col, item.status, fill=GRAY if item.status == "Closed" else AMBER, align="center")
                    continue
                scheduled, required = int(item.scheduled), int(item.required)
                gap, over = max(0, required - scheduled), max(0, required - capacity)
                notes = []
                if gap:
                    notes.append(f"+{gap} need")
                if over:
                    notes.append(f"{over} over")
                suffix = ", ".join(notes)
                commitment_mark = " *" if proposal and item.committed else ""
                if len(f"{scheduled} {suffix}{commitment_mark}") > 21:
                    large_requirements.append((day.date(), time(minute // 60, minute % 60), gap, over))
                    suffix = "see details"
                suffix = (f" {suffix}" if suffix else "") + commitment_mark
                fmt = f'0"{suffix}"' if suffix else "0"
                _put(ws, row, col, scheduled, fmt=fmt, fill=AMBER if notes else None, bold=bool(notes), align="center")
            ws.row_dimensions[row].height = 17
            row += 1
    if large_requirements:
        _span(ws, row, "Large staffing shortages", 8, fill=PALE, bold=True)
        _row(ws, row + 1, ("Date", "Local time", "Additional trainers", "Above trainer limit"), fill=PALE, bold=True)
        for offset, detail in enumerate(large_requirements, row + 2):
            _row(ws, offset, detail, formats=(DATE, TIME, "#,##0", "#,##0"))
    _layout(ws, (19, *(23,) * 7), "B4", repeat="1:3",
            title="Workforce Planning | Unapproved proposal" if proposal else "Staffing plan")


def _shifts(ws, data, zone, *, proposal=False):
    _span(ws, 1, "The manager assigns employees. Times show active work. Paid hours can also include preparation, cleanup and gaps.",
          6, height=32)
    _row(ws, 2, SHIFT_HEADERS, fill=PALE, bold=True)
    shifts = data.copy()
    for key in ("shift_start", "shift_end"):
        shifts[key] = shifts[key].map(lambda value: _local(value, zone))
    if shifts.shift_end.le(shifts.shift_start).any():
        raise ValueError("Shift end must be after shift start.")
    shifts = shifts.sort_values(["shift_start", "worker_id", "shift_end"], kind="stable")
    ids = {}
    previous_day = previous_week = None
    row = 3
    for shift in shifts.itertuples(index=False):
        day = shift.shift_start.date()
        week = _local(shift.week_start, zone).date()
        if week != previous_week:
            _row(ws, row, ("Week starting", week), formats=(None, DATE), fill=PALE, bold=True)
            row += 1
            previous_week = week
        worker = ids.setdefault(shift.worker_id, f"T{len(ids) + 1:02}")
        _row(ws, row, (day, worker, shift.shift_start.time(), shift.shift_end.time(),
                       float(shift.paid_hours), float(shift.estimated_shift_cost_usd)),
             formats=(DATE, None, TIME, TIME, HOURS, CURRENCY))
        if day != previous_day:
            for col in range(1, 7):
                ws.cell(row, col).border = Border(top=LINE)
            previous_day = day
        row += 1
    _layout(ws, (24, 23, 17, 17, 16, 22), "A3", repeat="1:2",
            title="Workforce Planning | Unapproved proposal" if proposal else "Staffing plan")


def _select(run, key, q, policy):
    frame = run[key]
    return frame.loc[frame.scenario.eq(q) & frame.policy.eq(policy)]


def _check_amounts(paid, wages, shifts):
    if not (math.isclose(paid, shifts.paid_hours.sum(), abs_tol=.015) and
            math.isclose(wages, shifts.estimated_shift_cost_usd.sum(), abs_tol=.015)):
        raise ValueError("Shift hours or wages disagree with the staffing summary.")


def plan_workbook(run, q, policy):
    from sequential_replanning_v101 import require_pooled_staffing

    require_pooled_staffing(run.get("location_context") or {}, run["coverage"].columns)
    settings = run["settings"]
    context = run.get("location_context") or {}
    zone = context.get("timezone", "America/New_York")
    start = _local(settings.start, zone)
    if start.dayofweek != 0 or start != start.normalize():
        raise ValueError("The plan must start on a Monday.")
    audit = run.get("audit") or {}
    lock_value = audit.get("lock_end_exclusive")
    lock = _local(lock_value, zone) if lock_value else None
    shifts = _select(run, "schedules", q, policy)
    weekly = financial_details(run, q, policy)
    expected_weeks = list(pd.date_range(start, periods=4, freq="7D"))
    if [detail["week"] for detail in weekly] != expected_weeks:
        raise ValueError("The selected plan must contain four consecutive weeks.")
    coverage = _select(run, "coverage", q, policy)
    if coverage.empty or shifts.empty:
        raise ValueError("The selected plan has no coverage or shifts.")
    totals = {key: sum(detail[key] for detail in weekly) for key in ("paid", "wages", "uncovered")}
    shift_weeks = pd.to_datetime(shifts.week_start)
    coverage_weeks = pd.to_datetime(coverage.week_start)
    if not (shift_weeks.isin(expected_weeks).all() and coverage_weeks.isin(expected_weeks).all()):
        raise ValueError("A staffing record falls outside the four-week plan.")
    book = Workbook()
    summary = book.active
    summary.title = SHEETS[0]
    _summary_header(summary, _facility(context), start.date(), (start + pd.Timedelta(days=27)).date(),
                    staffing_option_label(q, policy), _status(context, settings, lock is not None), settings)
    _row(summary, 8, WEEK_HEADERS, fill=PALE, bold=True)
    summary.row_dimensions[8].height = 34
    formats = (DATE, HOURS, CURRENCY, HOURS)
    calendars = []
    for row, detail in enumerate(weekly, 9):
        week = detail["week"]
        _check_amounts(detail["paid"], detail["wages"], shifts.loc[shift_weeks.eq(week)])
        uncovered = .5 * coverage.loc[coverage_weeks.eq(week), "uncovered_trainers"].sum()
        if not math.isclose(detail["uncovered"], uncovered, abs_tol=.015):
            raise ValueError("Uncovered hours disagree with the half-hour coverage.")
        _row(summary, row, (week.date(), detail["paid"], detail["wages"], detail["uncovered"]), formats=formats)
        cells = calendar_cells(run, week, q, policy)
        labels = {day.date(): week_label(run, day) or "Draft" for day in pd.date_range(week, periods=7)}
        calendars.append((week, cells, labels))
    _row(summary, 13, ("Four-week total", totals["paid"], totals["wages"], totals["uncovered"]),
         formats=formats, fill=PALE, bold=True)
    row = 14
    if lock is not None:
        costs = audit.get("like_date_cost") or {}
        if (audit.get("scenario", q), audit.get("policy", policy)) != (q, policy):
            costs = {}
        if "appended_week" not in costs:
            costs = dict(costs, appended_week={"revised_wages_usd": weekly[-1]["wages"]})
        row = _revision_summary(summary, row, start, lock, costs)
    all_cells = pd.concat([cells for _, cells, _ in calendars], ignore_index=True)
    protected = lock is not None and bool((all_cells.timestamp.lt(lock) & all_cells.required.gt(all_cells.scheduled)).any())
    row = _warnings(summary, row, all_cells, settings.capacity, protected=protected)
    if settings.capacity > 8 and context.get("location_id", "facility_1") == "facility_1":
        _span(summary, row, "This scenario exceeds the reference capacity. Verify operating capacity independently.", 4, fill=AMBER)
        row += 1
    _span(summary, row, "Confirm opening hours and staffing before use. Estimated wages use the hourly wage assumption.", 4, height=29)
    _layout(summary, (29, 23, 24, 26), "A9")
    _schedule(book.create_sheet(SHEETS[1]), calendars, settings.capacity, zone)
    _shifts(book.create_sheet(SHEETS[2]), shifts, zone)
    _audit_property(book, dict(context, calendar_exceptions=run.get('calendar_exceptions', {})), settings,
                    {**audit, 'quantile':q, 'policy':policy}, [str(start.date()), str((start+pd.Timedelta(days=27)).date())])
    return _serialize(book, q, policy)


def proposal_workbook(result):
    from sequential_replanning_v101 import require_pooled_staffing

    require_pooled_staffing(result["metadata"], result["comparison"].columns)
    meta = result["metadata"]
    settings = SimpleNamespace(**meta["settings"])
    zone = meta["timezone"]
    week = _local(meta["week_start"], zone)
    end = _local(meta["week_end_exclusive"], zone) - pd.Timedelta(days=1)
    totals = meta["totals"]
    comparison = result["comparison"].copy()
    comparison["block_start_dt"] = comparison.slot_start.map(lambda value: _local(value, zone))
    comparison["scenario"], comparison["policy"] = settings.quantile, settings.policy
    comparison = comparison.rename(columns={"proposed_required": "required_trainers",
                                            "proposed_trainers": "scheduled_trainers"})
    run = {"settings": settings, "location_context": {"timezone": zone}, "coverage": comparison,
           "calendar_exceptions": meta["operating_exceptions"]}
    cells = calendar_cells(run, week)
    committed = comparison.set_index("block_start_dt").committed
    cells["committed"] = cells.timestamp.map(committed).eq(True)
    shifts = result["shifts"]
    _check_amounts(totals["proposed_paid_hours"], totals["proposed_wages"], shifts)
    if not math.isclose(totals["uncovered_trainer_hours"], .5 * comparison.uncovered_trainers.sum(), abs_tol=.015):
        raise ValueError("Uncovered hours disagree with the proposal coverage.")
    book = Workbook()
    summary = book.active
    summary.title = SHEETS[0]
    status = "Unapproved proposal"
    if meta["purpose"] == "historical_replay":
        status += " · Historical evaluation"
    if meta["purpose"] == "internal_planning":
        status += " · Internal planning recommendation"
    _summary_header(summary, _facility(meta), week.date(), end.date(),
                    staffing_option_label(settings.quantile, settings.policy), status, settings)
    _row(summary, 8, ("Selected week", "Original", "Proposed", "Difference"), fill=PALE, bold=True)
    _row(summary, 9, ("Paid trainer-hours", totals["original_paid_hours"], totals["proposed_paid_hours"]),
         formats=(None, HOURS, HOURS))
    _row(summary, 10, ("Estimated wages", totals["original_wages"], totals["proposed_wages"], totals["wage_difference"]),
         formats=(None, CURRENCY, CURRENCY, CURRENCY))
    _row(summary, 11, ("Uncovered trainer-hours", None, totals["uncovered_trainer_hours"]), formats=(None, None, HOURS))
    _row(summary, 12, ("Above-limit trainer-hours", None, totals["above_capacity_trainer_hours"]), formats=(None, None, HOURS))
    row = _warnings(summary, 13, cells, settings.capacity)
    if totals["changed_committed_slots"]:
        _span(summary, row, "This proposal changes staffing on committed dates. Keep the saved commitments.", 4, fill=AMBER, height=32)
        row += 1
    _span(summary, row, "This proposal is unapproved. The saved plan stays in effect.", 4)
    _layout(summary, (29, 23, 24, 26), "A9", title="Workforce Planning | Unapproved proposal")
    schedule = book.create_sheet(SHEETS[1])
    labels = {}
    for day, section in cells.groupby("date"):
        opened = section.loc[section.status.ne("Closed"), "committed"]
        if opened.any():
            labels[date.fromisoformat(day)] = "Committed" if opened.all() else "* Committed"
    _schedule(schedule, [(week, cells, labels)], settings.capacity, zone, proposal=True)
    _shifts(book.create_sheet(SHEETS[2]), shifts, zone, proposal=True)
    _audit_property(book, meta, settings, {}, [str(week.date()), str(end.date())])
    return _serialize(book, settings.quantile, settings.policy)
