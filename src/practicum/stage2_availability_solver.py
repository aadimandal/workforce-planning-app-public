# V93_PAID_BLOCKS
"""Availability-constrained weekly staffing optimization for Stage 2.

This optional solver is used ONLY when a trainer-availability CSV is supplied.
It never creates anonymous workers and explicitly models unmet trainer-slot demand.

Model assumptions (confirm with the operating owner before use):
- A trainer may have at most one contiguous shift per calendar day.
- Each shift lies wholly inside one supplied availability window.
- Weekly paid shift time <= max_weekly_hours (default 40).
- Shifts respect half-hour operating slots and the selected minimum length.
- Breaks, qualifications, labor law and actual payroll are NOT modeled.
"""
from __future__ import annotations

from collections import defaultdict
import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_matrix


def optimize_week_with_availability(week, q, capacity, min_shift_hours, hourly_rate,
                                    policy, availability, max_weekly_hours=40.0):
    """Return actual-ID shifts, time coverage, per-worker weekly hours.

    Objective: first minimize uncovered trainer-half-hours, then shift labor hours.
    Shortfalls are deliberately allowed and exposed rather than silently creating
    extra staff. No actual employee names or PII are required.
    """
    if week.empty:
        raise ValueError('No open operating slots for this week.')
    if availability is None:
        raise ValueError('An actual trainer availability file is required.')
    week = week.sort_values('block_start_dt').reset_index(drop=True)
    timestamps = pd.to_datetime(week['block_start_dt']).tolist()
    m = len(timestamps)
    required = week[q + '_trainers'].astype(int).to_numpy()
    slots_by_day = defaultdict(list)
    for idx, tm in enumerate(timestamps):
        slots_by_day[tm.normalize()].append(idx)

    avail = availability.copy()
    avail['available_start_dt'] = pd.to_datetime(avail['available_start_dt'])
    avail['available_end_dt'] = pd.to_datetime(avail['available_end_dt'])
    avail['trainer_id'] = avail['trainer_id'].astype(str)
    employees = sorted(avail['trainer_id'].unique().tolist())
    availability_windows = defaultdict(list)
    for entry in avail.itertuples(index=False):
        availability_windows[str(entry.trainer_id)].append(
            (pd.Timestamp(entry.available_start_dt), pd.Timestamp(entry.available_end_dt)))

    # Per-worker, per-day shifts eligible under a complete availability window.
    # Candidate shifts start and finish on actual operating half-hour boundaries.
    candidates = []  # (worker, start, end, paid_hours, covered_slot_indices, day)
    n_min = int(round(min_shift_hours * 2))
    for day, ix in sorted(slots_by_day.items()):
        # A day may have multiple disjoint operating segments (e.g. future pauses).
        segs = []
        cur = [ix[0]]
        for i in ix[1:]:
            if timestamps[i] - timestamps[cur[-1]] == pd.Timedelta(minutes=30):
                cur.append(i)
            else:
                segs.append(cur)
                cur = [i]
        segs.append(cur)
        for seg in segs:
            for a in range(len(seg)):
                for b in range(a + n_min, len(seg) + 1):
                    start = timestamps[seg[a]]
                    end = timestamps[seg[b-1]] + pd.Timedelta(minutes=30)
                    if policy == 'Peak-ready' and start.dayofweek < 5 and (16 < start.hour + start.minute / 60 < 19):
                        continue
                    hrs = 0.5 * (b-a)
                    for employee in employees:
                        if any(window_start <= start - pd.Timedelta(minutes=15) and end + pd.Timedelta(minutes=15) <= window_end
                               for window_start, window_end in availability_windows[employee]):
                            candidates.append((employee, start, end, hrs, seg[a:b], day))

    n = len(candidates)
    if n > 50000:
        raise ValueError('Too many availability-matched shift choices; simplify availability windows.')

    # Each slot has a shortage variable, allowing a safe solution even if a
    # real workforce is completely unavailable during a necessary operating slot.
    # Objective penalty is larger than any possible total weekly shift hours:
    # lexicographically prefer fewer uncovered trainer-half-hours, then fewer hours.
    shortage_penalty = max(100000., 10. * max_weekly_hours * max(1, len(employees)))
    obj = np.concatenate([np.array([cand[3] + 0.5 for cand in candidates], dtype=float),
                          np.full(m, shortage_penalty)])
    lower = np.zeros(n+m)
    upper = np.concatenate([np.ones(n), required.astype(float)])
    integrality = np.ones(n+m, dtype=int)

    # Constraints: each slot covered+shortage >= required;
    # scheduled <= maximum simultaneous staffing capacity;
    # at most one shift per real employee per day;
    # weekly paid hours <= configured cap.
    r, c, v = [], [], []
    lo, hi = [], []
    for slot in range(m):
        lo.append(float(required[slot]))
        hi.append(np.inf)
    for slot in range(m):
        lo.append(-np.inf)
        hi.append(float(capacity))
    wday_rows = {}
    emp_rows = {}
    for employee in employees:
        emp_rows[employee] = len(lo)
        lo.append(-np.inf)
        hi.append(float(max_weekly_hours))
    for employee in employees:
        for day in sorted(slots_by_day):
            wday_rows[(employee, day)] = len(lo)
            lo.append(-np.inf)
            hi.append(1.)
    for j, (worker, start, end, hrs, covered, day) in enumerate(candidates):
        for slot in covered:
            r.extend([slot, m+slot]); c.extend([j,j]); v.extend([1.,1.])
        r.extend([emp_rows[worker], wday_rows[(worker,day)]])
        c.extend([j,j]); v.extend([hrs+0.5,1.])
    for slot in range(m):
        r.append(slot); c.append(n+slot); v.append(1.)
    mat = coo_matrix((v,(r,c)), shape=(len(lo),n+m)).tocsr()

    if n == 0:
        chosen = np.empty((0,), dtype=int)
        cover = np.zeros(m,dtype=int)
    else:
        res = milp(c=obj, integrality=integrality, bounds=Bounds(lower, upper),
                   constraints=LinearConstraint(mat,np.array(lo),np.array(hi)),
                   options={'time_limit': 90, 'mip_rel_gap': 0.001})
        if res.x is None:
            raise RuntimeError('Availability-constrained optimization could not find a feasible staffing draft: '
                               + str(res.message))
        # Partial solver solutions may not satisfy the intended optimality guarantee.
        if not res.success:
            raise RuntimeError('Availability-constrained solver did not finish successfully: '+str(res.message))
        chosen = np.flatnonzero(np.rint(res.x[:n]) > 0).astype(int)
        cover = np.zeros(m, dtype=int)
        for j in chosen:
            cover[candidates[j][4]] += 1

    shortage = np.maximum(required-cover, 0)
    if (cover > capacity).any():
        raise AssertionError('Concurrent trainer limit exceeded.')
    # Validate all worker assignments, one shift/day, no weekly overload.
    rows = []
    worker_hours = defaultdict(float)
    worker_buffers = defaultdict(float)
    worker_day_count = defaultdict(int)
    for j in chosen:
        worker,start,end,hrs,covered,day = candidates[j]
        worker_hours[worker] += hrs + 0.5
        worker_buffers[worker] += 0.5
        worker_day_count[(worker,day)] += 1
        if worker_day_count[(worker,day)] > 1:
            raise AssertionError('Employee received multiple shifts on one day.')
        rows.append(dict(shift_start=start,shift_end=end,coverage_hours=hrs,paid_gap_hours=0.0,paid_buffer_hours=0.5,paid_hours=hrs+0.5,
                         scenario=q,capacity=capacity,policy=policy,
                         anonymous_worker_id='',worker_id=worker))
    if any(hrs > max_weekly_hours + 1e-6 for hrs in worker_hours.values()):
        raise AssertionError('Weekly hours limit exceeded.')
    schedules = pd.DataFrame(rows,columns=['shift_start','shift_end','coverage_hours','paid_gap_hours','paid_buffer_hours','paid_hours',
        'scenario','capacity','policy','anonymous_worker_id','worker_id'])
    workers = pd.DataFrame([dict(worker_id=worker,base_shift_hours=hrs-worker_buffers[worker],
        paid_gap_hours=0.0,paid_buffer_hours=worker_buffers[worker],total_paid_hours=hrs)
        for worker,hrs in sorted(worker_hours.items())],columns=[
        'worker_id','base_shift_hours','paid_gap_hours','paid_buffer_hours','total_paid_hours'])
    cov = week[['block_start_dt','week_start']].copy()
    cov['scenario'] = q
    cov['capacity'] = capacity
    cov['policy'] = policy
    cov['required_trainers'] = required
    cov['scheduled_trainers'] = cover
    cov['uncovered_trainers'] = shortage
    cov['extra_coverage_trainers'] = np.maximum(cover-required,0)
    return schedules,cov,workers
