"""Exercise the shipped synthetic data through the pooled application entry points."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from openpyxl import load_workbook
import pandas as pd

from demand_review import export_review, load_proposal, review, save_proposal
from manager_plan_export import manager_excel_bytes
from manager_workbook import staffing_option_identifiers
from practicum.facility_onboarding import profile_id, settings_for
from practicum.provider_contract import Facility
from practicum.registration_profile import INTERNAL_PLANNING, REGISTRATION_PROFILE
from practicum.registration_sites import HISTORICAL_SITES
import v20_planning as service

ROOT = Path(__file__).resolve().parents[1]
QUANTILES = ("q80", "q90", "q95")
ORIGINS = {
    "Initial.zip": date(2025, 4, 7),
    "Weekly_Update.zip": date(2025, 4, 14),
    "Weekly_Update_2.zip": date(2025, 4, 21),
}
TREATMENTS = ["Committed", "Committed", "Re-optimized", "New week"]


def confirmation(data, profile):
    with ZipFile(BytesIO(data)) as archive:
        owner = json.loads(archive.read("registration_manifest.json"))["data_owner_confirmation"]
    confirmed_at = (datetime.fromisoformat(owner["confirmed_at"]) + timedelta(minutes=5)).isoformat()
    return {
        "confirmed_by": "Faculty synthetic workflow",
        "settings_confirmed_at": confirmed_at,
        "confirmed_at": confirmed_at,
        "configuration_sha256": profile_id(profile),
        "package_sha256": sha256(data).hexdigest(),
    }


def fixture(site):
    folder = ROOT / "examples" / site
    profile = json.loads((folder / "Facility.json").read_text())["profile"]
    facility = Facility(site, profile["timezone"], "historical_reference")
    return profile, facility, {name: (folder / name).read_bytes() for name in ORIGINS}


def snapshot(folder):
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}


class FacultyWorkflowTests(unittest.TestCase):
    def check_workbook(self, data, *, run=None, option=None):
        with ZipFile(BytesIO(data)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertFalse(any("externallink" in member.casefold() for member in archive.namelist()))
        book = load_workbook(BytesIO(data), read_only=True, data_only=False)
        try:
            self.assertEqual(book.sheetnames, ["Summary", "Staffing Schedule", "Trainer Shifts"])
            schedule = list(book["Staffing Schedule"].values)
            self.assertGreater(len(schedule), 2)
            summary = book["Summary"]
            if run is None:
                self.assertIn("Unapproved", str(summary["B5"].value))
                return
            self.assertEqual(staffing_option_identifiers(book), (option[0].upper(), option[1]))
            self.assertEqual(summary["B3"].value.date(), date.fromisoformat(run["settings"].start))
            self.assertEqual(summary["D3"].value.date(), summary["B3"].value.date() + timedelta(days=27))
            self.assertEqual(summary["B6"].value, run["settings"].hourly_rate)
            self.assertEqual([r[0] for r in schedule if isinstance(r[0], str) and r[0].startswith("Week ")],
                             ["Week 1", "Week 2", "Week 3", "Week 4"])

            scenario, policy = option
            weekly = run["weekly"].query("scenario == @scenario and policy == @policy").sort_values("week_start")
            coverage = run["coverage"].query("scenario == @scenario and policy == @policy")
            shifts = run["schedules"].query("scenario == @scenario and policy == @policy")
            self.assertEqual(len(weekly), 4)
            for row, week in enumerate(weekly.itertuples(), start=9):
                self.assertEqual(summary[f"A{row}"].value.date(), week.week_start.date())
                self.assertAlmostEqual(summary[f"B{row}"].value, week.modeled_paid_hours)
                self.assertAlmostEqual(summary[f"C{row}"].value, week.estimated_labor_cost_usd)
                self.assertAlmostEqual(summary[f"D{row}"].value, week.uncovered_trainer_hours)
            self.assertAlmostEqual(summary["B13"].value, shifts.paid_hours.sum())
            self.assertAlmostEqual(summary["C13"].value, shifts.paid_hours.sum() * summary["B6"].value)
            self.assertAlmostEqual(summary["D13"].value, coverage.uncovered_trainers.sum() / 2)
        finally:
            book.close()

    def assert_protected(self, previous, revised, start):
        end = start + timedelta(days=14)

        for table, columns, order in (
            ("coverage", ["block_start_dt", "scheduled_trainers"], ["block_start_dt"]),
            ("schedules", ["shift_start", "shift_end", "worker_id", "paid_hours",
                           "paid_gap_hours", "paid_buffer_hours"], ["shift_start", "shift_end", "worker_id"]),
            ("workforce", ["week_start", "worker_id", "total_paid_hours"], ["week_start", "worker_id"]),
            ("weekly", ["week_start", "modeled_paid_hours", "estimated_labor_cost_usd"], ["week_start"]),
        ):
            frames = []
            for run in (previous, revised):
                source = run[table]
                inside = source.week_start.between(start, end, inclusive="left")
                self.assertEqual(source.loc[inside, "week_start"].nunique(), 2)
                frames.append(source.loc[inside, columns].sort_values(order).reset_index(drop=True))
            pd.testing.assert_frame_equal(*frames, check_exact=True, check_dtype=False)

    def test_facility_matrix_and_two_updates(self):
        for site in HISTORICAL_SITES:
            with self.subTest(facility=site), TemporaryDirectory() as directory:
                root = Path(directory)
                profile, facility, inputs = fixture(site)
                initial = inputs["Initial.zip"]
                settings = settings_for(profile, ORIGINS["Initial.zip"].isoformat())
                run = service.generate(
                    settings, initial, facility, registration_purpose=INTERNAL_PLANNING,
                    workspace=root, internal_profile=profile, manager_confirmation=confirmation(initial, profile),
                )
                self.assertEqual(run["location_context"]["source_data_class"], "synthetic")
                self.assertEqual(run["forecast"].week_start.nunique(), 4)
                self.assertTrue(run["coverage"].scheduled_trainers.between(settings.min_trainers, settings.capacity).all())
                self.assertTrue((run["forecast"].q80 <= run["forecast"].q90).all())
                self.assertTrue((run["forecast"].q90 <= run["forecast"].q95).all())
                self.assertTrue(run["workforce"].total_paid_hours.le(40).all())
                if site == "facility_1":
                    peak = run["schedules"].query("policy == 'Peak-ready'").shift_start.dt
                    minutes = peak.hour * 60 + peak.minute
                    self.assertFalse(((peak.dayofweek < 5) & minutes.between(960, 1140, inclusive="neither")).any())

                policies = ("Cost-efficient", "Peak-ready") if site == "facility_1" else ("Cost-efficient",)
                options = set(product(QUANTILES, policies))
                self.assertEqual(set(run["weekly"][["scenario", "policy"]].itertuples(index=False, name=None)), options)
                for option in sorted(options):
                    with self.subTest(option=option):
                        self.check_workbook(manager_excel_bytes(run, *option), run=run, option=option)
                        self.check_revision_chain(root, site, profile, inputs, run, option)

    def check_revision_chain(self, root, site, profile, inputs, run, option):
        quantile, policy = option
        selected = {**run, "settings": replace(run["settings"], quantile=quantile, policy=policy)}
        initial = service.save_plan(selected, root=root)
        initial_parent = service.SavedPlan(initial, site, REGISTRATION_PROFILE, INTERNAL_PLANNING)
        parent = initial_parent
        originals = {initial: snapshot(initial)}

        for filename in ("Weekly_Update.zip", "Weekly_Update_2.zip"):
            previous = service.load_saved_plan(parent, root)
            payload = inputs[filename]
            revision = service.revise_saved_plan(
                parent, payload, root=root, approved=True, manager_confirmation=confirmation(payload, profile),
            )
            self.assertEqual(revision["weekly"].treatment.tolist(), TREATMENTS)
            folder = service.save_revision(revision, root=root, parent=parent)
            self.assertEqual(revision["run"]["audit"]["parent_plan_id"], previous["plan_id"])
            parent = service.SavedPlan(folder, site, REGISTRATION_PROFILE, INTERNAL_PLANNING)
            reopened = service.load_saved_plan(parent, root)
            self.assertEqual(reopened["location_context"]["location_id"], site)
            self.assertEqual(reopened["settings"].start, ORIGINS[filename].isoformat())
            self.assertEqual((reopened["settings"].quantile, reopened["settings"].policy), option)
            self.assertEqual(reopened["audit"]["root_plan_id"], initial.name)
            self.assert_protected(service.select_saved_option(previous), reopened, pd.Timestamp(ORIGINS[filename]))
            self.check_workbook(manager_excel_bytes(reopened, *option), run=reopened, option=option)
            originals[folder] = snapshot(folder)
        self.assertIn(parent, service.saved_plan_choices(root=root))

        if option == ("q90", "Cost-efficient"):
            proposal = review(initial_parent, ORIGINS["Initial.zip"].isoformat(), {}, 0, root=root)
            proposal_file = save_proposal(proposal, root=root)
            self.check_workbook(export_review(load_proposal(proposal_file, root=root)))
        self.assertEqual({folder: snapshot(folder) for folder in originals}, originals)

    def test_recover_after_invalid_update_inputs(self):
        site = "facility_1"
        profile, facility, inputs = fixture(site)
        initial = inputs["Initial.zip"]
        update = inputs["Weekly_Update.zip"]
        second = inputs["Weekly_Update_2.zip"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            settings = replace(settings_for(profile, ORIGINS["Initial.zip"].isoformat()),
                               compare_all_quantiles=False, compare_policies=False)
            run = service.generate(settings, initial, facility, registration_purpose=INTERNAL_PLANNING,
                                   workspace=root, internal_profile=profile,
                                   manager_confirmation=confirmation(initial, profile))
            folder = service.save_plan(run, root=root)
            parent = service.SavedPlan(folder, site, REGISTRATION_PROFILE, INTERNAL_PLANNING)
            before = snapshot(folder)
            foreign = (ROOT / "examples/facility_2/Weekly_Update.zip").read_bytes()
            for malformed in (b"not a ZIP", foreign, initial, second):
                with self.subTest(package=sha256(malformed).hexdigest()[:8]), self.assertRaises(ValueError):
                    service.revise_saved_plan(parent, malformed, root=root, approved=True,
                                             manager_confirmation=confirmation(update, profile))
                self.assertEqual(snapshot(folder), before)
            revision = service.revise_saved_plan(parent, update, root=root, approved=True,
                                                 manager_confirmation=confirmation(update, profile))
            self.assertEqual(revision["decision"], ORIGINS["Weekly_Update.zip"].isoformat())
            self.assertEqual(snapshot(folder), before)


if __name__ == "__main__":
    unittest.main()
