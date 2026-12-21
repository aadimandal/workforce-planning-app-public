# V93_PAID_BLOCKS
# WP_AVAILABILITY_CONSTRAINED_V1
"""Stage 2: conservative, local-only forecasting and staffing service.

This module doesn't overwrite or modify the original practicum scripts or outputs.
Inputs are validated 30-minute historical operating frames, not arbitrary raw POS exports.
No financial savings/profit claims are made without real operational baselines.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from collections import defaultdict
from io import BytesIO
import math
import uuid
import json
import datetime as dt

import numpy as np
import pandas as pd
from scipy.optimize import milp, Bounds, LinearConstraint
from scipy.sparse import coo_matrix

from practicum.backtest_athlete_load import (
    INPUT_FILE, TARGET, FEATURES, prepare_features, add_calendar_features,
)
from practicum.backtest_athlete_quantile_load import build_quantile_model, QUANTILES

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "outputs" / "stage2_runs"
MEM_COLS = ["active_members", "membership_change_1m", "membership_change_3m", "membership_change_6m"]
QCOLS = ["q80", "q90", "q95"]


@dataclass(frozen=True)
class Settings:
    start: str
    quantile: str = "q90"
    policy: str = "Cost-efficient"
    capacity: int = 8
    hourly_rate: float = 16.0
    athletes_per_trainer: int = 4
    min_trainers: int = 2
    min_shift_hours: float = 2.0
    weekday_open: int = 14
    weekday_close: int = 20
    weekend_open: int = 10
    weekend_close: int = 16
    closed_dates: tuple[str, ...] = ()
    compare_all_quantiles: bool = True
    compare_policies: bool = True
    stale_data_demo_override: bool = False

    def check(self):
        d = pd.Timestamp(self.start)
        if d.dayofweek != 0 or d != d.normalize():
            raise ValueError("Planning start must be a Monday (YYYY-MM-DD).")
        if self.policy not in ("Cost-efficient", "Peak-ready"):
            raise ValueError("Invalid scheduling policy.")
        if self.quantile not in QCOLS:
            raise ValueError("Scenario must be q80, q90, or q95.")
        if not (2 <= self.capacity <= 12):
            raise ValueError("Capacity must be between 2 and 12.")
        if not (1 <= self.min_trainers <= self.capacity):
            raise ValueError("Minimum trainers must be at least 1 and no more than capacity.")
        if not (1 <= self.athletes_per_trainer <= 15):
            raise ValueError("Athletes per trainer must be between 1 and 15.")
        if not (0 <= self.hourly_rate <= 500):
            raise ValueError("Invalid hourly wage.")
        if self.min_shift_hours not in (1.0, 1.5, 2.0, 3.0, 4.0):
            raise ValueError("Unsupported minimum shift length.")
        for o, c in [(self.weekday_open, self.weekday_close), (self.weekend_open, self.weekend_close)]:
            if not (0 <= o < c <= 24):
                raise ValueError("Operating hours must be within 00:00–24:00 with closing after opening.")
            if (c - o) < self.min_shift_hours:
                raise ValueError("Operating window is shorter than the minimum shift.")
        for date in self.closed_dates:
            pd.Timestamp(date)


def read_and_validate_panel(source=None):
    """Accept CSV bytes, a Path, or the existing standardized Facility 1 30-minute panel."""
    if source is None:
        source = INPUT_FILE
    if isinstance(source, bytes):
        source = BytesIO(source)
    data = pd.read_csv(source, low_memory=False)
    if "block_start_dt" not in data or TARGET not in data:
        raise ValueError(
            "Expected a standardized 30-minute operating-frame CSV with "
            "block_start_dt and core_registrations_load. Raw booking files "
            "need a separately verified transformation and cannot be used directly."
        )
    for col in MEM_COLS:
        if col not in data:
            raise ValueError("Operating frame is missing required membership feature: " + col)
    data["block_start_dt"] = pd.to_datetime(data["block_start_dt"], errors="coerce")
    if data["block_start_dt"].isna().any():
        raise ValueError("Invalid historical timestamps.")
    data = data.sort_values("block_start_dt").reset_index(drop=True)
    if data["block_start_dt"].duplicated().any():
        raise ValueError("Duplicate historical half-hour timestamps. Correct source data; duplicates were not silently removed.")
    if ((data["block_start_dt"].dt.minute % 30 != 0) |
            (data["block_start_dt"].dt.second != 0)).any():
        raise ValueError("Historical timestamps must fall on half-hour intervals.")
    data[TARGET] = pd.to_numeric(data[TARGET], errors="coerce")
    if not np.isfinite(data[TARGET]).all() or (data[TARGET] < 0).any():
        raise ValueError("Demand values must be finite, nonnegative numbers with no missing values.")
    for col in MEM_COLS:
        data[col] = pd.to_numeric(data[col], errors="coerce")
        if np.isinf(data[col]).any():
            raise ValueError(f"Membership feature {col} must be finite where supplied.")
    if data[MEM_COLS].isna().all(axis=None):
        raise ValueError("All membership-state values are missing.")
    t = data["block_start_dt"]
    data["slot_date"] = t.dt.normalize()
    data["month"] = t.dt.to_period("M").dt.to_timestamp()
    data["week_start"] = data["slot_date"] - pd.to_timedelta(t.dt.dayofweek, unit="D")
    data["weekday_num"] = t.dt.dayofweek
    data["weekday"] = t.dt.day_name()
    data["hour"] = t.dt.hour
    data["minute"] = t.dt.minute
    data["slot_time"] = t.dt.strftime("%H:%M")
    if len(data) < 1000:
        raise ValueError("Insufficient historical operating records (< 1,000 rows).")
    quality = pd.DataFrame([
        {"check": "Historical 30-minute observations", "value": len(data)},
        {"check": "First historical observation", "value": str(t.min())},
        {"check": "Last historical observation", "value": str(t.max())},
        {"check": "Missing member state cells", "value": int(data[MEM_COLS].isna().sum().sum())},
        {"check": "Duplicate timestamps", "value": 0},
        {"check": "File schema", "value": "Standardized 30-minute operating frame"},
    ])
    return data, quality


def read_membership_updates(source):
    """Expects one row per month of verified aggregate membership metrics."""
    if source is None:
        return None
    if isinstance(source, bytes):
        source = BytesIO(source)
    m = pd.read_csv(source)
    if not {"month", "active_members"}.issubset(m.columns):
        raise ValueError("Membership update CSV requires month and active_members (one row per month).")
    m["month"] = pd.to_datetime(m["month"], errors="coerce").dt.to_period("M").dt.to_timestamp()
    if m["month"].isna().any() or m["month"].duplicated().any():
        raise ValueError("Membership file must have one valid row per month; raw member-level tables cannot be substituted.")
    m["active_members"] = pd.to_numeric(m["active_members"], errors="coerce")
    if m["active_members"].isna().any() or (m["active_members"] < 0).any():
        raise ValueError("Membership counts must be nonnegative and complete.")
    # Other state fields must be supplied by data owner if a month has no historical baseline.
    for col in MEM_COLS[1:]:
        if col not in m:
            m[col] = np.nan
        m[col] = pd.to_numeric(m[col], errors="coerce")
    return m[["month"] + MEM_COLS].sort_values("month").reset_index(drop=True)


def build_forecast(history, settings, membership_updates=None):
    settings.check()
    start = pd.Timestamp(settings.start)
    cutoff = history["block_start_dt"].max()
    if start <= cutoff:
        raise ValueError("Forecast start must be after the latest historical timestamp: " + str(cutoff))
    gap_days = int((start.normalize() - cutoff.normalize()).days)
    warnings = []
    if gap_days > 14:
        warnings.append(f"Historical bookings end {cutoff.date()} ({gap_days} days before the plan). Updated operating data is recommended.")
        if not settings.stale_data_demo_override:
            raise ValueError("Historical bookings are stale (>14 days). Upload current 30-minute operating data or enable clearly labeled DEMO-ONLY override.")
    closed = {pd.Timestamp(d).normalize() for d in settings.closed_dates}
    rows = []
    for date in pd.date_range(start, periods=28, freq="D"):
        if date in closed:
            continue
        o, c = ((settings.weekday_open, settings.weekday_close) if date.dayofweek < 5
                else (settings.weekend_open, settings.weekend_close))
        for hh in range(o, c):
            for mm in (0, 30):
                block = date + pd.Timedelta(hours=hh, minutes=mm)
                rows.append({
                    "block_start_dt": block, "slot_date": date,
                    "week_start": date - pd.Timedelta(days=date.dayofweek),
                    "month": date.to_period("M").to_timestamp(),
                    "weekday": date.day_name(), "weekday_num": date.dayofweek,
                    "slot_time": block.strftime("%H:%M"), "hour": hh, "minute": mm,
                    "clock": block.strftime("%H:%M:%S"),
                })
    if not rows:
        raise ValueError("The selected four-week period has no open operating slots.")
    future = pd.DataFrame(rows).sort_values("block_start_dt").reset_index(drop=True)
    train = prepare_features(history.copy())
    if train[FEATURES].isna().all(axis=0).any():
        missing = train[FEATURES].columns[train[FEATURES].isna().all(axis=0)].tolist()
        raise ValueError("Training feature(s) entirely missing: " + ", ".join(missing))
    future = add_calendar_features(future)
    # Match historical trend definition; do not rebase future to its own first day.
    future["trend_days"] = (future["block_start_dt"] - history["block_start_dt"].min()).dt.days
    hist = history.copy()
    hist["clock"] = hist["block_start_dt"].dt.strftime("%H:%M:%S")
    slot_stats = {}
    for key, group in hist.groupby(["weekday_num", "clock"], sort=False):
        y = group.sort_values("block_start_dt")[TARGET].dropna()
        slot_stats[key] = {
            "slot_mean_prior": y.mean(),
            "slot_mean_4_prior": y.tail(4).mean() if len(y) >= 2 else np.nan,
            "slot_mean_8_prior": y.tail(8).mean() if len(y) >= 3 else np.nan,
            "slot_std_8_prior": y.tail(8).std() if len(y) >= 3 else np.nan,
        }
    for feature in ["slot_mean_prior", "slot_mean_4_prior", "slot_mean_8_prior", "slot_std_8_prior"]:
        future[feature] = [slot_stats.get((int(r.weekday_num), r.clock), {}).get(feature, np.nan)
                           for r in future.itertuples(index=False)]
    monthly = (history[["month"] + MEM_COLS].sort_values("month")
               .drop_duplicates("month", keep="last"))
    if membership_updates is not None and not membership_updates.empty:
        # Separate uploaded monthly aggregate updates from observed booking history.
        monthly = (pd.concat([monthly, membership_updates], ignore_index=True)
                   .drop_duplicates("month", keep="last").sort_values("month")).reset_index(drop=True)
        # Infer missing month-on-month changes only when the exact prior month
        # was observed in the aggregated membership table. No invented history.
        index_by_month = {pd.Timestamp(m): i for i, m in enumerate(monthly["month"])}
        derived = 0
        for i, row in monthly.iterrows():
            for months, col in [(1, "membership_change_1m"), (3, "membership_change_3m"), (6, "membership_change_6m")]:
                if pd.notna(row[col]):
                    continue
                prior_month = pd.Timestamp(row["month"]) - pd.DateOffset(months=months)
                j = index_by_month.get(pd.Timestamp(prior_month))
                if j is None:
                    continue
                previous = monthly.loc[j, "active_members"]
                if pd.notna(previous) and previous > 0:
                    monthly.at[i, col] = float(row["active_members"]) / float(previous) - 1.0
                    derived += 1
        if derived:
            warnings.append(f"Derived {derived} membership-change features from verified monthly counts and exact prior months.")
    # Freeze membership information at the planning origin.  Without this guard
    # a four-week run crossing into a new month could consume that future
    # month's membership total, which was unknown when the plan was made.
    origin_month = start.to_period("M").to_timestamp()
    if membership_updates is not None and (membership_updates["month"] >= origin_month).any():
        raise ValueError("Membership updates must contain only completed months before the planning start month; future or current-month totals cannot be used in an as-of forecast.")
    available_at_origin = monthly.loc[monthly["month"] < origin_month].copy()
    latest_sources = []
    for month in future["month"]:
        prior = available_at_origin.loc[available_at_origin["month"] < month]
        if prior.empty:
            raise ValueError("No completed membership month known before the planning start.")
        latest_sources.append(prior.iloc[-1])
    if future["month"].nunique() > 1:
        warnings.append("Four-week forecast crosses a month boundary: membership state is held at the last completed month known when planning began. No future membership totals are assumed.")
    for col in MEM_COLS:
        future["lag1_" + col] = [s[col] for s in latest_sources]
    future["membership_feature_source_month"] = [s["month"] for s in latest_sources]
    latest_member_source = pd.Timestamp(future["membership_feature_source_month"].max())
    if latest_member_source < (start.to_period("M").to_timestamp() - pd.DateOffset(months=1)):
        warnings.append(f"Membership inputs are stale; newest prior month is {latest_member_source.date()}.")
    if future[FEATURES].isna().all(axis=0).any():
        missing = future[FEATURES].columns[future[FEATURES].isna().all(axis=0)].tolist()
        raise ValueError("Future feature(s) entirely missing: " + ", ".join(missing))
    raw = {}
    for name, quantile in QUANTILES.items():
        model = build_quantile_model(quantile)
        model.fit(train[FEATURES], train[TARGET])
        raw[name] = np.maximum(0.0, model.predict(future[FEATURES]))
    ordered = np.sort(np.column_stack([raw[q] for q in QCOLS]), axis=1)
    for idx, q in enumerate(QCOLS):
        future[q] = ordered[:, idx]
        future[q + "_trainers"] = np.maximum(
            settings.min_trainers,
            np.ceil(future[q] / settings.athletes_per_trainer)
        ).astype(int)
    weekly_patterns = []
    for _, grp in future.groupby("week_start"):
        weekly_patterns.append(tuple(grp[QCOLS].round(2).to_numpy().ravel()))
    if len(weekly_patterns) >= 2 and len(set(weekly_patterns)) == 1:
        warnings.append("All forecast weeks have the same predicted pattern; additional fresh features may be required.")
    if settings.closed_dates:
        warnings.append("Closed dates were excluded; exceptions beyond those entered were not independently verified.")
    if settings.stale_data_demo_override and gap_days > 14:
        warnings.append("DEMO-ONLY: results use stale historical bookings and are not approved for live scheduling.")
    cols = ["block_start_dt", "slot_date", "week_start", "membership_feature_source_month"] + QCOLS + [q + "_trainers" for q in QCOLS]
    return future[cols].copy(), warnings


def _candidates_for_week(week, min_shift_hours):
    """Enumerate all contiguous shift intervals meeting a minimum duration."""
    cands = []
    for date, day in week.groupby(week["block_start_dt"].dt.normalize()):
        ts = day["block_start_dt"].sort_values().tolist()
        segments = []
        seg = [ts[0]]
        for t in ts[1:]:
            if t - seg[-1] != pd.Timedelta(minutes=30):
                segments.append(seg)
                seg = [t]
            else:
                seg.append(t)
        segments.append(seg)
        for seg in segments:
            for a in range(len(seg)):
                for b in range(a + int(min_shift_hours * 2), len(seg) + 1):
                    cands.append((seg[a], seg[b - 1] + pd.Timedelta(minutes=30), (b - a) * .5))
    return cands


def optimize_week(week, q, capacity, min_shift_hours=2.0, hourly_rate=16.0, policy="Cost-efficient"):
    if week.empty:
        raise ValueError("No operating slots for week.")
    week = week.sort_values("block_start_dt").reset_index(drop=True)
    required = week[q + "_trainers"].astype(int).to_numpy()
    target = np.minimum(required, capacity)
    cands = _candidates_for_week(week, min_shift_hours)
    if policy == "Peak-ready":
        # Weekdays: workers who would begin between 4:30pm and 6:30pm
        # must instead start no later than 4pm or at/after 7pm.
        # A fresh optimization enforces capacity; no unsafe manual shift expansion.
        cands = [c for c in cands if
                 not (c[0].dayofweek < 5 and
                      (16 < (c[0].hour + c[0].minute / 60.0) < 19))]
    if not cands:
        raise ValueError("No shifts possible under the selected opening hours and minimum duration.")
    timestamps = list(week["block_start_dt"])
    time_to_ix = {t: i for i, t in enumerate(timestamps)}
    rr, cc = [], []
    for j, (start, end, hrs) in enumerate(cands):
        for t in pd.date_range(start, end - pd.Timedelta(minutes=30), freq="30min"):
            rr.append(time_to_ix[t]); cc.append(j)
    A = coo_matrix((np.ones(len(rr)), (rr, cc)), shape=(len(week), len(cands))).tocsr()
    obj = np.array([x[2] + 0.5 + 1e-5 for x in cands])
    result = milp(
        c=obj, integrality=np.ones(len(cands), dtype=int),
        bounds=Bounds(np.zeros(len(cands)), np.full(len(cands), float(capacity))),
        constraints=LinearConstraint(A, target, np.full(len(week), float(capacity))),
        options={"time_limit": 90, "mip_rel_gap": 0.01},
    )
    if not result.success or result.x is None:
        raise RuntimeError("Staffing optimization did not finish successfully: " + str(result.message))
    quantities = np.rint(result.x).astype(int)
    cover = np.asarray(A @ quantities).reshape(-1).astype(int)
    if (cover < target).any() or (cover > capacity).any():
        raise AssertionError("Solver returned invalid trainer coverage.")
    shifts = []
    for (start, end, hours), count in zip(cands, quantities):
        for _ in range(count):
            shifts.append({"shift_start": start, "shift_end": end,
                           "paid_hours": hours, "scenario": q, "capacity": capacity, "policy": policy})
    shift_df = pd.DataFrame(shifts, columns=["shift_start", "shift_end", "paid_hours", "scenario", "capacity", "policy"])
    cover_df = week[["block_start_dt", "week_start"]].copy()
    cover_df["scenario"] = q
    cover_df["capacity"] = capacity
    cover_df["policy"] = policy
    cover_df["required_trainers"] = required
    cover_df["scheduled_trainers"] = cover
    cover_df["uncovered_trainers"] = np.maximum(required - cover, 0)
    cover_df["extra_coverage_trainers"] = np.maximum(cover - required, 0)
    return shift_df, cover_df


def read_availability(source):
    if source is None:
        return None
    if isinstance(source, bytes):
        source = BytesIO(source)
    df = pd.read_csv(source)
    if not {"trainer_id", "available_start_dt", "available_end_dt"}.issubset(df.columns):
        raise ValueError("Availability CSV needs trainer_id, available_start_dt, available_end_dt.")
    if df.empty:
        raise ValueError("Availability CSV has no rows. Leave it blank to use anonymous placeholders.")
    for col in ["available_start_dt", "available_end_dt"]:
        df[col] = pd.to_datetime(df[col], errors="coerce")
    if df[["available_start_dt", "available_end_dt"]].isna().any().any():
        raise ValueError("Availability contains invalid datetimes.")
    if (df["available_end_dt"] <= df["available_start_dt"]).any():
        raise ValueError("Availability end must be after start.")
    if df["trainer_id"].isna().any() or df["trainer_id"].astype(str).str.strip().eq("").any():
        raise ValueError("Trainer IDs cannot be missing.")
    df["trainer_id"] = df["trainer_id"].astype(str)
    return df


def assign_week(shifts, availability=None, max_weekly_hours=40.0):
    """Greedy, audited worker allocation. No fabricated actual availability."""
    if shifts.empty:
        raise ValueError("Cannot assign an empty schedule.")
    shifts = shifts.sort_values(["shift_start", "shift_end"], ascending=[True, False]).copy().reset_index(drop=True)
    if availability is not None:
        workers = sorted(availability["trainer_id"].unique().tolist())
    else:
        workers = [f"T{i:02d}" for i in range(1, max(24, len(shifts) + 1))]
    assigned = defaultdict(list)

    def paid_components(intervals):
        base = gap_pay = 0.0
        blocks = 0
        prev_end = None

        for start, end in sorted(intervals):
            if end <= start or (
                prev_end is not None and start < prev_end
            ):
                return None

            base += (end - start).total_seconds() / 3600

            if prev_end is None:
                blocks += 1
            else:
                gap = (
                    start - prev_end
                ).total_seconds() / 3600

                if (
                    start.date() == prev_end.date()
                    and 0 <= gap < 1
                ):
                    gap_pay += gap
                else:
                    blocks += 1

            prev_end = end

        return base, gap_pay, blocks * 0.5

    def eligible(worker, start, end):
        if availability is None:
            return True
        part = availability[availability["trainer_id"] == worker]
        return bool(((part["available_start_dt"] <= start - pd.Timedelta(minutes=15)) &
                     (part["available_end_dt"] >= end + pd.Timedelta(minutes=15))).any())

    ids = []
    for r in shifts.itertuples(index=False):
        start, end = r.shift_start, r.shift_end
        possibilities = []
        for w in workers:
            if not eligible(w, start, end):
                continue
            intervals = assigned[w] + [(start, end)]
            pay = paid_components(intervals)
            if pay is None or sum(pay) > max_weekly_hours + 1e-8:
                continue
            prior = paid_components(assigned[w]) if assigned[w] else (0.0, 0.0, 0.0)
            # Prefer continuity and fewer paid gap hours; preserve room in a week.
            extra_gap = (pay[1] + pay[2]) - (prior[1] + prior[2])
            possibilities.append((extra_gap, 0 if assigned[w] else 1, -prior[0], w))
        if not possibilities:
            kind = "provided employee availability" if availability is not None else "anonymous workforce allocation"
            raise RuntimeError(f"Could not assign a shift ({start}–{end}) under {kind} and weekly hours. Review availability or choose different constraints.")
        w = min(possibilities)[-1]
        assigned[w].append((start, end))
        ids.append(w)
    shifts["anonymous_worker_id"] = ids if availability is None else ""
    shifts["worker_id"] = ids

    shifts["coverage_hours"] = (
        shifts["shift_end"] - shifts["shift_start"]
    ).dt.total_seconds() / 3600

    gap_alloc, buffer_alloc, last_end = [], [], {}

    for row in shifts.itertuples(index=False):
        prior = last_end.get(row.worker_id)

        gap = (
            (row.shift_start - prior).total_seconds() / 3600
            if prior is not None else None
        )

        same_block = (
            prior is not None
            and row.shift_start.date() == prior.date()
            and 0 <= gap < 1
        )

        gap_alloc.append(gap if same_block else 0.0)
        buffer_alloc.append(0.0 if same_block else 0.5)
        last_end[row.worker_id] = row.shift_end

    shifts["paid_gap_hours"] = gap_alloc
    shifts["paid_buffer_hours"] = buffer_alloc

    shifts["paid_hours"] = (
        shifts["coverage_hours"]
        + shifts["paid_gap_hours"]
        + shifts["paid_buffer_hours"]
    )

    records = []
    for w, ints in assigned.items():
        if not ints:continue
        base, gap, buffer = paid_components(ints)
        if base + gap + buffer > max_weekly_hours + 1e-8:
            raise AssertionError("Weekly paid hours exceeded configured limit.")
        records.append({
            "worker_id": w,
            "base_shift_hours": base,
            "paid_gap_hours": gap,
            "paid_buffer_hours": buffer,
            "total_paid_hours": base + gap + buffer
        })
    workers_df = pd.DataFrame(records)

    if abs(
        float(workers_df.total_paid_hours.sum())
        - float(shifts.paid_hours.sum())
    ) > 1e-7:
        raise AssertionError(
            "Worker and shift paid-hour totals must reconcile."
        )

    return shifts, workers_df


def run_pipeline(settings, panel_source=None, membership_source=None, availability_source=None):
    """Perform one fresh, isolated run. No prior outputs are changed."""
    settings.check()
    history, quality = read_and_validate_panel(panel_source)
    membership = read_membership_updates(membership_source)
    availability = read_availability(availability_source)
    forecast, warnings = build_forecast(history, settings, membership)
    if availability is None:
        warnings.append("Anonymous worker IDs are illustrative; actual trainer availability has NOT been verified.")
    else:
        warnings.append("Available trainers are jointly optimized into shifts, but breaks, qualifications and pay rules require approval.")
    warnings.append(
        "Hourly wage is a uniform assumption; modeled labor cost "
        "is not actual payroll or proven savings."
    )
    warnings.append(
        "V9.3: 15m before/after each modeled continuous work block; "
        "gaps under 1h treated as paid continuity. "
        "Historical inclusion unverified."
    )
    quantiles = QCOLS if settings.compare_all_quantiles else [settings.quantile]
    policies = ["Cost-efficient", "Peak-ready"] if settings.compare_policies else [settings.policy]
    schedule_frames = []
    coverage_frames = []
    weekly_rows = []
    workforce_frames = []
    for q in quantiles:
        for policy in policies:
            for week_id, week in forecast.groupby("week_start"):
                if availability is not None:
                    from practicum.stage2_availability_solver import optimize_week_with_availability
                    assigned, coverage, workforce = optimize_week_with_availability(
                        week, q, settings.capacity, settings.min_shift_hours,
                        settings.hourly_rate, policy, availability)
                else:
                    shifts, coverage = optimize_week(week, q, settings.capacity,
                                                     settings.min_shift_hours, settings.hourly_rate,
                                                     policy=policy)
                    assigned, workforce = assign_week(shifts, None)
                paid_hours = float(workforce["total_paid_hours"].sum())

                if abs(
                    paid_hours - float(assigned["paid_hours"].sum())
                ) > 1e-6:
                    raise AssertionError(
                        "Weekly paid hours disagree across outputs."
                    )
                coverage_frames.append(coverage)
                assigned["week_start"] = week_id
                assigned["estimated_shift_cost_usd"] = assigned["paid_hours"] * settings.hourly_rate
                assigned["availability_status"] = ("PROVIDED_WINDOWS_OPTIMIZED" if availability is not None
                                                   else "ANONYMOUS_UNVERIFIED")
                schedule_frames.append(assigned)
                workforce["week_start"] = week_id
                workforce["scenario"] = q
                workforce["policy"] = policy
                workforce_frames.append(workforce)
                weekly_rows.append({
                    "week_start": week_id, "scenario": q, "policy": policy, "capacity": settings.capacity,
                    "required_trainer_hours": float(coverage["required_trainers"].sum() * .5),
                    "scheduled_trainer_hours": float(coverage["scheduled_trainers"].sum() * .5),
                    "uncovered_trainer_hours": float(coverage["uncovered_trainers"].sum() * .5),
                    "modeled_paid_hours": paid_hours,
                    "estimated_labor_cost_usd": paid_hours * settings.hourly_rate,
                    "workers_used": len(workforce),
                    "status": ("AVAILABILITY_CONSTRAINED_DRAFT" if availability is not None else "DRAFT_UNVERIFIED"),
                })
    return {
        "settings": settings, "forecast": forecast,
        "schedules": pd.concat(schedule_frames, ignore_index=True),
        "coverage": pd.concat(coverage_frames, ignore_index=True),
        "weekly": pd.DataFrame(weekly_rows),
        "workforce": pd.concat(workforce_frames, ignore_index=True),
        "quality": quality, "warnings": warnings,
    }


def excel_bytes(run):
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as w:
        run["schedules"].to_excel(w, sheet_name="Worker Shifts", index=False)
        run["weekly"].to_excel(w, sheet_name="Scenario Comparison", index=False)
        run["coverage"].to_excel(w, sheet_name="Half Hour Coverage", index=False)
        run["forecast"].to_excel(w, sheet_name="Demand Forecast", index=False)
        run["workforce"].to_excel(w, sheet_name="Weekly Worker Hours", index=False)
        run["quality"].to_excel(w, sheet_name="Data Quality", index=False)
        pd.DataFrame({"warning": run["warnings"]}).to_excel(w, sheet_name="Limitations", index=False)
        pd.DataFrame([run["settings"].__dict__]).to_excel(w, sheet_name="Run Settings", index=False)
    return buffer.getvalue()


def save_run(run):
    """Save private outputs only inside the Git-ignored outputs folder."""
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = RUNS / (stamp + "_" + uuid.uuid4().hex[:8])
    folder.mkdir(parents=True, exist_ok=False)
    for key in ("forecast", "schedules", "coverage", "weekly", "workforce", "quality"):
        run[key].to_csv(folder / (key + ".csv"), index=False)
    with open(folder / "notes.json", "w", encoding="utf-8") as f:
        json.dump({"settings": run["settings"].__dict__, "warnings": run["warnings"]}, f, indent=2, default=str)
    return folder
