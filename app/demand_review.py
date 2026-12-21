"""Read-only saved-plan demand review with separate, unapproved proposal records."""
from __future__ import annotations

import csv
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
from types import FunctionType
import re
import shutil
from uuid import uuid4

import numpy as np
import pandas as pd

from practicum import stage2_engine as engine
from practicum.registration_profile import (
    CURRENT_SHADOW, INSTANT, INTERNAL_PLANNING, REGISTRATION_PROFILE, REPLAY, WORKLOAD_UNIT,
    profile_of,
)
from practicum.replanning_validation import operating_slots
from sequential_replanning_v101 import validate
import v20_planning as planning

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "workforce.demand-review/1.0"
PROPOSAL = "PROPOSAL_NOT_APPROVED"
PROPOSAL_ONLY = "Proposal only — changes to committed staffing require manager approval."
MAX_WORKLOAD = 2_147_483_647
CSV_FIELDS = ("slot_start", "expected_workload")
CSV_OPTIONAL = {"schema_version": SCHEMA, "workload_unit": WORKLOAD_UNIT}
TABLES = ("comparison", "shifts", "workforce")
STORAGE = Path("outputs/demand_review_proposals")


def _selected(run):
    ctx = run.get("location_context", {})
    if profile_of(run) != REGISTRATION_PROFILE or ctx.get("purpose") not in (REPLAY, CURRENT_SHADOW, INTERNAL_PLANNING):
        raise ValueError("Choose a saved registration-only plan for demand review.")
    if ctx.get("location_id", "facility_1") != "facility_1" and not ctx.get("profile_config_sha256"):
        raise ValueError("Next-week demand review awaits facility-specific validation.")
    selected = planning.select_saved_option(run)
    validate(selected)
    return selected


def week_choices(run):
    """The four actual saved Monday origins, each with a validated full grid."""
    parent = _selected(run)
    return tuple(pd.Timestamp(day).date().isoformat() for day in sorted(parent["weekly"].week_start))


def _selected_week(parent, week_start):
    if not isinstance(week_start, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", week_start):
        raise ValueError("Choose a complete Monday–Sunday week in the saved plan.")
    try:
        week = pd.Timestamp(week_start)
    except ValueError as exc:
        raise ValueError("Choose a valid Monday–Sunday week in the saved plan.") from exc
    if week not in set(parent["weekly"].week_start):
        raise ValueError("Choose a complete Monday–Sunday week in the saved plan.")
    return week


def _grid(parent, week):
    settings = parent["settings"]
    context = parent["location_context"]
    index = operating_slots(settings, week, 7, parent["calendar_exceptions"])
    forecast = parent["forecast"].set_index("block_start_dt").loc[index]
    covered = parent["coverage"].set_index("block_start_dt").loc[index]
    quantile = settings.quantile
    origin = pd.Timestamp(settings.start)
    lock = parent.get("audit", {}).get("lock_end_exclusive")
    already = index < pd.Timestamp(lock) if lock else np.zeros(len(index), dtype=bool)
    upcoming = (index >= origin + pd.Timedelta(days=7)) & (index < origin + pd.Timedelta(days=21))
    result = pd.DataFrame({
        "slot_start": [stamp.isoformat() for stamp in index.tz_localize(
            context["timezone"], ambiguous="raise", nonexistent="raise")],
        "forecast_workload": forecast[quantile].to_numpy(),
        "current_required": covered.required_trainers.to_numpy(),
        "current_trainers": covered.scheduled_trainers.to_numpy(),
        "committed": already | upcoming,
    })
    if context.get("profile_config_sha256"):
        fingerprints = parent.get("source_fingerprints")
        if not fingerprints or not parent.get("plan_id"):
            raise ValueError("Open a saved plan before preparing a facility-specific demand review.")
        result.attrs["template_scope"] = {
            "facility_id": context["location_id"],
            "parent_plan_id": parent["plan_id"],
            "week_start": str(week.date()),
            "parent_snapshot_sha256": sha256(_json_bytes(fingerprints)).hexdigest(),
        }
    return result


def week_grid(run, week_start):
    parent = _selected(run)
    return _grid(parent, _selected_week(parent, week_start))


def make_template(grid):
    return grid[["slot_start"]].assign(expected_workload="", **grid.attrs.get("template_scope", {})).to_csv(
        index=False, lineterminator="\n").encode()


def _workload(value):
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, (bool, np.bool_)):
        raise ValueError("Enter a whole workload count or leave the slot blank.")
    if isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"[0-9]{1,10}", text):
            raise ValueError("Enter a nonnegative whole workload count or leave the slot blank.")
        value = int(text)
    elif isinstance(value, (float, np.floating)) and np.isfinite(value) and value.is_integer():
        value = int(value)
    elif not isinstance(value, (int, np.integer)):
        raise ValueError("Enter a nonnegative whole workload count or leave the slot blank.")
    if not 0 <= value <= MAX_WORKLOAD:
        raise ValueError(f"Workload must be between 0 and {MAX_WORKLOAD:,}.")
    return int(value)


def _canonical_stamp(value):
    if not re.fullmatch(INSTANT, value):
        raise ValueError("Use the template's ISO local timestamps with their UTC offsets.")
    try:
        return pd.Timestamp(value).isoformat()
    except ValueError as exc:
        raise ValueError("Use the template's valid local half-hour timestamps.") from exc


def parse_template(payload, grid):
    """Validate every expected key, including rows with a deliberately blank count."""
    if not isinstance(payload, bytes) or not payload or len(payload) > 1_000_000:
        raise ValueError("Choose a valid UTF-8 CSV under 1 MB using the downloaded template.")
    try:
        rows = csv.reader(StringIO(payload.decode("utf-8-sig"), newline=""), strict=True)
        header = next(rows, [])
        scope = grid.attrs.get("template_scope", {})
        fields = {**CSV_OPTIONAL, **scope}
        if scope and not scope.keys() <= set(header):
            raise ValueError("Download the template for this exact facility, saved plan and week.")
        if (tuple(header[:2]) != CSV_FIELDS or len(set(header)) != len(header)
                or set(header[2:]) - fields.keys()):
            raise ValueError("Use slot_start and expected_workload from the downloaded CSV template.")
        keys = set(grid.slot_start)
        imported = {}
        for row in rows:
            if len(row) != len(header):
                raise ValueError("Keep exactly one CSV row per slot, with all template columns.")
            stamp = _canonical_stamp(row[0])
            if stamp in imported:
                raise ValueError("The CSV repeats a slot. Keep one row per template slot.")
            if stamp not in keys:
                raise ValueError("A CSV timestamp is outside this week or uses the wrong local offset.")
            if any(row[i] != fields[column] for i, column in enumerate(header[2:], start=2)):
                raise ValueError("The CSV belongs to another facility, saved plan or week." if scope
                                 else "The CSV declares a different schema or workload unit.")
            imported[stamp] = _workload(row[1])
        if imported.keys() != keys:
            raise ValueError("The CSV is missing slots. Keep all template rows, even when workload is blank.")
        return imported
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("Choose a readable UTF-8 CSV using the downloaded template.") from exc


def _allowance(value):
    try:
        allowance = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Enter a finite, nonnegative demand allowance.") from exc
    if not allowance.is_finite() or not 0 <= allowance <= MAX_WORKLOAD:
        raise ValueError("Enter a finite, nonnegative demand allowance within the supported range.")
    return allowance


def _workload_rows(grid, overrides, allowance, settings):
    if set(overrides).difference(grid.slot_start):
        raise ValueError("Input includes a slot outside this saved plan's selected week.")
    entered = [_workload(overrides.get(stamp)) for stamp in grid.slot_start]
    effective = grid.forecast_workload.to_numpy(dtype=float, copy=True)
    proposed = grid.current_required.to_numpy(copy=True)
    replaced = np.array([entry is not None for entry in entered])
    for offset, entry in enumerate(entered):
        if entry is not None:
            changed = Decimal(entry) * (1 + allowance / 100)
            if changed > MAX_WORKLOAD:
                raise ValueError("Allowance puts an entered workload above the supported count. Lower the allowance or entry.")
            effective[offset] = float(changed)
    # Exact saved registration conversion. Frozen signed-model code remains unchanged.
    need = np.ceil(effective[replaced] / settings.athletes_per_trainer)
    proposed[replaced] = np.maximum(settings.min_trainers, need).astype(int)
    return grid.assign(expected_workload=entered, effective_workload=effective,
                       provenance=np.where(replaced, "Entered workload", "Retained forecast"),
                       proposed_required=proposed)


def _week_part(frame, week):
    return frame.loc[frame.week_start.eq(week)].copy()


def _boundary_days(forecast, week):
    """Preserve whole paid days where preparation/cleanup can cross Monday midnight."""
    stamps = forecast.block_start_dt
    exclusive = week + pd.Timedelta(days=7)
    boundary = stamps.eq(week) | (stamps + pd.Timedelta(minutes=30)).eq(exclusive)
    return set(stamps[boundary].dt.normalize())


def _json_bytes(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                       default=lambda x: x.isoformat()) + "\n").encode()


def _table_bytes(frame):
    clean = frame.astype(object).where(frame.notna(), None)
    return _json_bytes({"columns": list(frame.columns), "rows": clean.to_numpy().tolist()})


def _immutable_inventory(parent, week):
    return {key: {
        "rows": int((~parent[key].week_start.eq(week)).sum()),
        "sha256": sha256(_table_bytes(parent[key].loc[~parent[key].week_start.eq(week)])).hexdigest(),
    } for key in ("forecast", "coverage", "schedules", "weekly", "workforce")}


def _iso_shift_rows(frame, zone):
    result = frame.copy()
    for key in ("shift_start", "shift_end"):
        result[key] = [stamp.isoformat() for stamp in result[key].dt.tz_localize(zone)]
    result["week_start"] = result.week_start.dt.date.astype(str)
    return result


def _optimize_with_status(forecast, settings):
    """Observe the frozen formulation without modifying its shared solver or code."""
    outcome = None

    def observe(**formulation):
        nonlocal outcome
        outcome = engine.milp(**formulation)
        solution = outcome.x
        if solution is None:
            return outcome
        if not np.isfinite(solution).all():
            raise ValueError("The optimizer did not return finite shift quantities.")
        rounded = np.rint(solution)
        bounds, limits = formulation["bounds"], formulation["constraints"]
        covered = limits.A @ rounded
        if (not np.allclose(solution, rounded, rtol=0, atol=1e-6)
                or (rounded < bounds.lb).any() or (rounded > bounds.ub).any()
                or (covered < limits.lb).any() or (covered > limits.ub).any()):
            raise ValueError("The optimizer returned a solution outside staffing bounds or the coverage floor.")
        if outcome.status == 1 and "time limit" in str(outcome.message).lower():
            from scipy.optimize import OptimizeResult

            # The ordinary wrapper refuses a limit. This isolated call alone
            # can consume a validated incumbent, while retaining the real status.
            validated = OptimizeResult(outcome)
            validated.success = True
            return validated
        return outcome

    frozen = engine.optimize_week
    optimizer = FunctionType(frozen.__code__, dict(frozen.__globals__, milp=observe),
                             frozen.__name__, frozen.__defaults__, frozen.__closure__)
    try:
        shifts, coverage = optimizer(forecast, settings.quantile, settings.capacity,
                                     settings.min_shift_hours, settings.hourly_rate, settings.policy)
    except (RuntimeError, AssertionError) as exc:
        prefix = f"Solver status {outcome.status}. " if outcome is not None else ""
        raise ValueError("No feasible proposal was verified. " + prefix + str(exc)) from exc
    gap = getattr(outcome, "mip_gap", None)
    gap = float(gap) if gap is not None and np.isfinite(gap) else None
    status = ("feasible_time_limit" if outcome.status == 1 else
              "proven_optimal" if outcome.status == 0 and gap == 0 else "within_mip_tolerance")
    return shifts, coverage, {"status": status, "code": int(outcome.status),
                               "relative_gap": gap, "message": str(outcome.message)}


def _preserve_boundary_days(assigned, workers, locked, original_workers):
    """Keep exact locked paid records, without merging their anonymous pay blocks."""
    fixed_ids = set(locked.worker_id)
    occupied = fixed_ids | set(workers.worker_id)
    replacement = {}
    label = 1
    for worker in sorted(fixed_ids & set(workers.worker_id)):
        while f"T{label:02d}" in occupied:
            label += 1
        replacement[worker] = f"T{label:02d}"
        occupied.add(replacement[worker])
    for key in ("worker_id", "anonymous_worker_id"):
        assigned[key] = assigned[key].replace(replacement)
    workers["worker_id"] = workers.worker_id.replace(replacement)
    frozen = locked.groupby("worker_id", as_index=False).agg(
        base_shift_hours=("coverage_hours", "sum"), paid_gap_hours=("paid_gap_hours", "sum"),
        paid_buffer_hours=("paid_buffer_hours", "sum"), total_paid_hours=("paid_hours", "sum"),
    )
    for key in ("week_start", "scenario", "policy", "location_id"):
        if key in original_workers:
            frozen[key] = original_workers[key].iloc[0]
    return pd.concat([assigned, locked], ignore_index=True), pd.concat([workers, frozen], ignore_index=True)


def _calculate_week(parent, week, comparison):
    """Isolate the existing independent weekly solver and preserve any paid boundary day."""
    settings = parent["settings"]
    quantile, policy = settings.quantile, settings.policy
    forecast = _week_part(parent["forecast"], week).sort_values("block_start_dt")
    current_shifts = _week_part(parent["schedules"], week)
    current_workers = _week_part(parent["workforce"], week)
    same_demand = np.array_equal(comparison.forecast_workload, comparison.effective_workload)
    same_need = np.array_equal(comparison.current_required, comparison.proposed_required)
    boundary_days = _boundary_days(forecast, week)
    fixed_slots = forecast.block_start_dt.dt.normalize().isin(boundary_days).to_numpy()
    no_solve = {"code": None, "relative_gap": None, "message": "Saved staffing and paid records retained."}
    counts = comparison.current_trainers.to_numpy(copy=True)
    if same_demand:
        return current_shifts, current_workers, counts, dict(no_solve,status="no_demand_changes"), boundary_days
    if same_need:
        return current_shifts, current_workers, counts, dict(no_solve,status="same_requirement"), boundary_days
    if fixed_slots.all() or np.array_equal(
            comparison.loc[~fixed_slots,"current_required"], comparison.loc[~fixed_slots,"proposed_required"]):
        return current_shifts, current_workers, counts, dict(no_solve,status="boundary_staffing_retained"), boundary_days
    for name in (quantile, quantile + "_trainers"):
        column = "effective_workload" if name == quantile else "proposed_required"
        forecast[name] = comparison[column].to_numpy()
    shifts, coverage, solver = _optimize_with_status(forecast.loc[~fixed_slots], settings)
    locked = current_shifts.loc[current_shifts.shift_start.dt.normalize().isin(boundary_days)]
    try:
        assigned, workers = engine.assign_week(shifts)
    except RuntimeError as exc:
        raise ValueError("A feasible paid-time assignment could not be verified. " + str(exc)) from exc
    assigned["week_start"] = week
    assigned["estimated_shift_cost_usd"] = assigned.paid_hours * settings.hourly_rate
    assigned["availability_status"] = "ANONYMOUS_UNVERIFIED"
    assigned["location_id"] = parent["location_context"]["location_id"]
    workers = workers.assign(week_start=week, scenario=quantile, policy=policy, location_id=assigned.location_id.iloc[0])
    counts[~fixed_slots] = coverage.scheduled_trainers.to_numpy()
    if len(locked):
        assigned, workers = _preserve_boundary_days(assigned, workers, locked, current_workers)
    coverage = _week_part(parent["coverage"], week).sort_values("block_start_dt").assign(
        required_trainers=comparison.proposed_required.to_numpy(), scheduled_trainers=counts)
    coverage["uncovered_trainers"] = (coverage.required_trainers-coverage.scheduled_trainers).clip(lower=0)
    coverage["extra_coverage_trainers"] = (coverage.scheduled_trainers-coverage.required_trainers).clip(lower=0)
    weekly = _week_part(parent["weekly"], week)
    for k, v in {
        "required_trainer_hours": coverage.required_trainers.sum() * .5,
        "scheduled_trainer_hours": coverage.scheduled_trainers.sum() * .5,
        "uncovered_trainer_hours": coverage.uncovered_trainers.sum() * .5,
        "modeled_paid_hours": assigned.paid_hours.sum(),
        "estimated_labor_cost_usd": assigned.estimated_shift_cost_usd.sum(),
        "workers_used": workers.worker_id.nunique(),
    }.items():
        weekly[k] = v

    # Validate the entire existing coverage, shift and pay context. The ordinary
    # revision's forecast floor does not apply to an unapproved review of a
    # preserved payroll boundary day. Recheck our changed allocation above.
    changed = {"forecast": forecast, "schedules": assigned, "coverage": coverage,
               "weekly": weekly, "workforce": workers}
    effective = dict(parent, audit={})
    for key, table in changed.items():
        old = parent[key]
        effective[key] = pd.concat([old.loc[~old.week_start.eq(week)], table[old.columns]], ignore_index=True)
    try:
        validate(effective)
    except ValueError as exc:
        if len(locked):
            raise ValueError("This review could not preserve a paid block spanning a locked boundary day.") from exc
        raise
    for key in changed:
        pd.testing.assert_frame_equal(
            parent[key].loc[~parent[key].week_start.eq(week)].reset_index(drop=True),
            effective[key].loc[~effective[key].week_start.eq(week)].reset_index(drop=True),
            check_dtype=False, check_exact=True,
        )
    return assigned, workers, counts, solver, boundary_days


def review(reference, week_start, overrides, allowance, root=ROOT, *, input_source="Manager entry", input_sha256=None):
    """Generate an unapproved scenario from the selected immutable saved plan."""
    entered_at = datetime.now(timezone.utc).isoformat()
    parent = _selected(planning.load_saved_plan(reference, Path(root)))
    week = _selected_week(parent, week_start)
    settings = parent["settings"]
    context = parent["location_context"]
    percentage = _allowance(allowance)
    comparison = _workload_rows(_grid(parent, week), overrides, percentage, settings)
    shifts, workers, counts, solver, boundary_days = _calculate_week(parent, week, comparison)
    comparison = comparison.assign(proposed_trainers=counts)
    comparison["uncovered_trainers"] = (comparison.proposed_required-counts).clip(lower=0)
    comparison["above_limit"] = (comparison.proposed_required-settings.capacity).clip(lower=0)
    original = _week_part(parent["schedules"], week)
    original_paid = float(original.paid_hours.sum())
    proposed_paid = float(shifts.paid_hours.sum())
    original_wages = float(original.estimated_shift_cost_usd.sum())
    proposed_wages = float(shifts.estimated_shift_cost_usd.sum())
    parent_files = parent.get("source_fingerprints", {})
    if not parent_files:
        raise ValueError("This plan has no verified source fingerprints. Reopen a complete saved plan.")
    manifest = ROOT / "runtime_payload.json"
    app_build = json.loads(manifest.read_text()).get("application_build") if manifest.is_file() else None
    recorded_audit = parent.get("audit", {})
    metadata = {
        "schema_version": SCHEMA,
        "proposal_id": f"proposal-{uuid4().hex}",
        "status": PROPOSAL,
        "warning": PROPOSAL_ONLY,
        "parent_id": reference.folder.name,
        "parent_artifact_sha256": dict(parent_files),
        "parent_snapshot_sha256": sha256(_json_bytes(parent_files)).hexdigest(),
        "parent_horizon_start": settings.start,
        "parent_horizon_end_exclusive": str((pd.Timestamp(settings.start)+pd.Timedelta(days=28)).date()),
        "week_start": week_start,
        "week_end_exclusive": str((week+pd.Timedelta(days=7)).date()),
        "location_id": context["location_id"],
        "timezone": context["timezone"],
        "purpose": context["purpose"],
        "model_profile": context["model_profile"],
        "parent_input_contract": context.get("input_contract"),
        "parent_input_sha256": context.get("adapter_input_sha256"),
        "parent_recorded_engine_sha256": recorded_audit.get("engine_sha256"),
        "model_and_optimizer_sha256": {
            name: sha256((ROOT/name).read_bytes()).hexdigest() for name in
            ("src/practicum/registration_profile.py", "src/practicum/stage2_engine.py")
        },
        "build": app_build,
        "workload_unit": WORKLOAD_UNIT,
        "input_source": input_source,
        "input_sha256": input_sha256,
        "entered_utc": entered_at,
        "allowance_pct": float(percentage),
        "settings": dict(asdict(settings), closed_dates=list(settings.closed_dates)),
        "operating_exceptions": parent.get("calendar_exceptions", {}),
        "no_change": solver["status"] == "no_demand_changes",
        "retained_paid_boundary_dates": [day.date().isoformat() for day in sorted(boundary_days)],
        "solver": solver,
        "unchanged_surrounding_records": _immutable_inventory(parent, week),
        "totals": {
            "original_paid_hours": original_paid, "proposed_paid_hours": proposed_paid,
            "original_wages": original_wages, "proposed_wages": proposed_wages,
            "wage_difference": proposed_wages-original_wages,
            "uncovered_trainer_hours": float(comparison.uncovered_trainers.sum()*.5),
            "above_capacity_trainer_hours": float(comparison.above_limit.sum()*.5),
            "changed_workload_slots": int((comparison.forecast_workload != comparison.effective_workload).sum()),
            "entered_slots": int(comparison.expected_workload.notna().sum()),
            "changed_committed_slots": int((comparison.committed &
                                            (comparison.proposed_trainers != comparison.current_trainers)).sum()),
        },
    }
    if context.get("profile_config_sha256"):
        metadata.update(profile_config_sha256=context["profile_config_sha256"],
                        source_data_class=context["source_data_class"])
    if context.get("purpose") == INTERNAL_PLANNING:
        metadata.update(trust_mode=context["trust_mode"], historical_replay=context["historical_replay"])
    workers = workers.assign(week_start=workers.week_start.dt.date.astype(str))
    return dict(metadata=metadata, comparison=comparison, shifts=_iso_shift_rows(shifts, context["timezone"]),
                workforce=workers)


def _proposal_parent(result, root):
    meta = result["metadata"]
    reference = next((candidate for candidate in planning.saved_plan_choices(root)
                      if (candidate.folder.name, candidate.facility_id, candidate.model_profile, candidate.purpose)
                      == (meta["parent_id"], meta["location_id"], meta["model_profile"], meta["purpose"])), None)
    if reference is None:
        raise ValueError("The saved parent is unavailable. Reopen the parent before saving another proposal.")
    actual = planning.load_saved_plan(reference, root).get("source_fingerprints", {})
    if actual != meta["parent_artifact_sha256"]:
        raise ValueError("The saved parent changed since this review. Reopen the parent and generate again.")


def _storage(root, facility_id=None):
    base = Path(root) / STORAGE
    if base.is_symlink() or base.parent.is_symlink():
        raise ValueError("Linked demand-review storage is unsupported.")
    if facility_id is not None:
        from practicum.registration_sites import HISTORICAL_SITES
        if facility_id not in HISTORICAL_SITES:
            raise ValueError("Choose a supported proposal facility.")
        base = base / facility_id
        if base.is_symlink():
            raise ValueError("Linked demand-review storage is unsupported.")
    return base


def save_proposal(result, root=ROOT):
    """Write proposal-only files atomically to a namespace invisible to normal updates."""
    root = Path(root)
    metadata = result["metadata"]
    identifier = metadata.get("proposal_id", "")
    if metadata.get("status") != PROPOSAL or not re.fullmatch(r"proposal-[a-f0-9]{32}", identifier):
        raise ValueError("Only an unapproved demand-review proposal can be saved here.")
    _proposal_parent(result, root)
    base = _storage(root, metadata["location_id"] if metadata.get("profile_config_sha256") else None)
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = base/identifier
    if target.exists() or target.is_symlink():
        raise ValueError("This proposal is already saved. Reopen it from saved demand reviews.")
    temporary = base/f".pending-{uuid4().hex}"
    temporary.mkdir(mode=0o700)
    try:
        items = {"metadata.json": _json_bytes(metadata)}
        items.update({f"{key}.json": _table_bytes(result[key]) for key in TABLES})
        for name, value in items.items():
            (temporary/name).write_bytes(value)
        seal = {key: sha256(value).hexdigest() for key, value in items.items()}
        (temporary/"integrity.json").write_bytes(_json_bytes(seal))
        # Existing immutable IDs are nonempty directories so rename cannot replace them.
        temporary.rename(target)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return target


def list_proposals(root=ROOT):
    base = _storage(root)
    if not base.is_dir():
        return []
    from practicum.registration_sites import HISTORICAL_SITES

    roots = [base] + [_storage(root, name) for name in HISTORICAL_SITES if (base/name).is_dir() and not (base/name).is_symlink()]
    paths = [p for folder in roots for p in folder.iterdir() if p.is_dir() and not p.is_symlink()
             and re.fullmatch(r"proposal-[a-f0-9]{32}", p.name)]
    return sorted(paths, key=lambda path: path.stat().st_mtime_ns, reverse=True)


def load_proposal(path, root=ROOT):
    """Verify and reopen the original saved figures without loading or rerunning the parent."""
    path = Path(path)
    if path not in list_proposals(root):
        raise ValueError("Choose a saved proposal in this workspace.")
    names = {"metadata.json", *(f"{key}.json" for key in TABLES)}
    try:
        files = {p.name: p for p in path.iterdir()}
        if set(files) != names | {"integrity.json"} or any(p.is_symlink() for p in files.values()):
            raise ValueError("Saved proposal files are incomplete or contain links.")
        values = {name: files[name].read_bytes() for name in names}
        seal = json.loads(files["integrity.json"].read_bytes())
        if seal != {key: sha256(value).hexdigest() for key, value in values.items()}:
            raise ValueError("Saved proposal integrity check failed.")
        metadata = json.loads(values["metadata.json"])
        if (metadata["status"], metadata["schema_version"], metadata["proposal_id"]) != (PROPOSAL, SCHEMA, path.name):
            raise ValueError("Saved proposal identity or type is invalid.")
        expected_storage = _storage(root, metadata["location_id"] if metadata.get("profile_config_sha256") else None)
        if path.parent != expected_storage:
            raise ValueError("Saved proposal belongs to another facility.")
        result = {"metadata": metadata}
        for key in TABLES:
            stored = json.loads(values[f"{key}.json"])
            result[key] = pd.DataFrame(stored["rows"], columns=stored["columns"])
        from sequential_replanning_v101 import require_pooled_staffing

        require_pooled_staffing(metadata, result["comparison"].columns)
        return result
    except (KeyError, TypeError, OSError) as exc:
        raise ValueError("The saved demand review could not be verified.") from exc


def export_review(result):
    from manager_workbook import proposal_workbook

    return proposal_workbook(result)


def export_review_evidence(result):
    """Export the detailed proposal tables and saved-plan provenance."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    def append_values(sheet, values):
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"

    meta = result["metadata"]
    totals = meta["totals"]
    solver = meta["solver"]
    workbook = Workbook()
    overview = workbook.active
    overview.title = "Proposal summary"
    weekdays = {
        "Week starts": pd.Timestamp(meta["week_start"]).to_pydatetime(),
        "Week ends": (pd.Timestamp(meta["week_end_exclusive"]) - pd.Timedelta(days=1)).to_pydatetime(),
    }
    currency = '$#,##0.00;[Red]($#,##0.00)'
    approval = ("Unapproved internal planning recommendation" if meta["purpose"] == INTERNAL_PLANNING
                else "Unapproved manager scenario")
    rows = [
        ("Review next week's demand", "PROPOSAL ONLY"),
        (PROPOSAL_ONLY,), ("Approval", approval),
        ("Facility", "Facility 1" if meta["location_id"] == "facility_1" else meta["location_id"]),
        *weekdays.items(),
        ("Original forecast option", meta["settings"]["quantile"].upper()),
        ("Scheduling approach", meta["settings"]["policy"]),
        ("Workload units", "Overlapping training registrations per half-hour, including 15 minutes before and after each eligible session"),
        ("Input origin", meta["input_source"]),
        ("Manager allowance", meta["allowance_pct"], '0.##"%"'),
        ("Estimated hourly wage", meta["settings"]["hourly_rate"], currency),
        ("Current modeled paid hours", totals["original_paid_hours"]),
        ("Proposed modeled paid hours", totals["proposed_paid_hours"]),
        ("Current estimated wages", totals["original_wages"], currency),
        ("Proposed estimated wages", totals["proposed_wages"], currency),
        ("Same-week modeled wage change", totals["wage_difference"], currency),
        ("Uncovered trainer-hours", totals["uncovered_trainer_hours"]),
        ("Above-limit trainer-hours", totals["above_capacity_trainer_hours"]),
        ("Result", "No demand changes entered" if meta["no_change"] else "Unapproved modeled review"),
        ("Configured staffing limit", meta["settings"]["capacity"]),
        ("Minimum trainers", meta["settings"]["min_trainers"]),
        ("Workload per trainer", meta["settings"]["athletes_per_trainer"]),
        ("Minimum active shift (hours)", meta["settings"]["min_shift_hours"]),
    ]
    caveat = {
        "within_mip_tolerance": "The schedule meets staffing rules. It may be slightly above the lowest modeled cost.",
        "feasible_time_limit": "A schedule meeting staffing rules was found within the time limit. The lowest modeled cost was not confirmed.",
        "same_requirement": "The staffing requirement stayed the same. The proposal retains the saved schedule.",
        "boundary_staffing_retained": "The proposal retains the saved staffing needed for paid work spanning the week boundary.",
    }.get(solver["status"])
    if caveat:
        rows.append(("Calculation note", caveat))
    rows.append(("Audit details", "See Technical Evidence for saved-plan provenance and calculation diagnostics."))
    for row in rows:
        append_values(overview, row[:2])
        if len(row) == 3:
            overview.cell(overview.max_row, 2).number_format = row[2]
        if row[0] in weekdays:
            overview.cell(overview.max_row, 2).number_format = "ddd, mmm d, yyyy"
        overview.cell(overview.max_row, 2).alignment = Alignment(wrap_text=True, vertical="center")
        if len(row) == 2 and isinstance(row[1], str) and len(row[1]) > 72:
            overview.row_dimensions[overview.max_row].height = 30
    overview.column_dimensions["A"].width = 43
    overview.merge_cells("A2:B2")
    overview["A2"].alignment = Alignment(wrap_text=True)
    overview.row_dimensions[2].height = 29
    overview.column_dimensions["B"].width = 75

    column_labels = {
        "slot_start": "Local interval start", "forecast_workload": "Forecast workload",
        "current_required": "Forecast requirement", "current_trainers": "Saved planned trainers",
        "committed": "Committed staffing", "expected_workload": "Expected workload",
        "effective_workload": "Workload used for proposal", "provenance": "Workload source",
        "proposed_required": "Proposed staffing requirement", "proposed_trainers": "Proposed trainers",
        "uncovered_trainers": "Uncovered trainer requirement", "above_limit": "Requirement above staffing limit",
        "shift_start": "Local shift start", "shift_end": "Local shift end", "paid_hours": "Paid hours",
        "scenario": "Staffing protection", "capacity": "Staffing limit", "policy": "Scheduling approach",
        "anonymous_worker_id": "Original anonymous worker ID", "worker_id": "Proposal anonymous worker ID",
        "coverage_hours": "Active trainer-hours", "base_shift_hours": "Active trainer-hours",
        "paid_gap_hours": "Paid short-gap hours", "paid_buffer_hours": "Paid preparation and cleanup hours",
        "week_start": "Week starting", "estimated_shift_cost_usd": "Estimated shift wages ($)",
        "availability_status": "Availability review status", "location_id": "Facility ID",
        "total_paid_hours": "Total paid trainer-hours",
    }
    for key, title in (("comparison","Headcount by interval"),("shifts","Proposed paid shifts"),
                       ("workforce","Paid hours by worker")):
        sheet = workbook.create_sheet(title)
        frame = result[key].astype(object).where(result[key].notna(), None)
        append_values(sheet, [column_labels.get(name, name.replace("_", " ").capitalize()) for name in frame.columns])
        for row in frame.itertuples(index=False, name=None):
            append_values(sheet, row)
        for column in sheet[1]:
            sheet.column_dimensions[get_column_letter(column.column)].width = max(13,len(str(column.value))+3)
        if key == "comparison":
            sheet.column_dimensions["A"].width = 30
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions

    technical = workbook.create_sheet("Technical Evidence")
    technical.column_dimensions["A"].width = 35
    technical.column_dimensions["B"].width = 105
    technical.freeze_panes = "A2"
    for row in (
        ("Evidence", "Value"),
        ("Proposal ID", meta["proposal_id"]), ("Parent ID", meta["parent_id"]),
        ("Parent snapshot SHA-256", meta["parent_snapshot_sha256"]),
        ("Location ID", meta["location_id"]), ("Timezone", meta["timezone"]),
        ("Week start", meta["week_start"]), ("Week end (exclusive)", meta["week_end_exclusive"]),
        ("Workload units", meta["workload_unit"]), ("Entry timestamp (UTC)", meta["entered_utc"]),
        ("Solver status", solver["status"]), ("Solver message", solver["message"]),
        ("Solver MIP gap", solver["relative_gap"]),
        ("Application build", meta["build"]), ("Parent model profile", meta["model_profile"]),
        ("Parent input contract", meta["parent_input_contract"]), ("Parent input SHA-256", meta["parent_input_sha256"]),
        ("Review CSV SHA-256", meta["input_sha256"]),
    ):
        append_values(technical, row)
        technical.cell(technical.max_row, 2).alignment = Alignment(wrap_text=True, vertical="center")
    for sheet in workbook:
        for cell in sheet[1]:
            cell.font = Font(bold=True,color="FFFFFF")
            cell.fill = PatternFill("solid",fgColor="195D14")
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
