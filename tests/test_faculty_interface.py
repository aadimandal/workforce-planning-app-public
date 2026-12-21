"""Check the faculty demo from the normal Streamlit manager screen."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
import v20_workspace

ROOT = Path(__file__).resolve().parents[1]


class FacultyInterfaceTests(unittest.TestCase):
    def test_practice_through_the_normal_manager_screen(self):
        app = AppTest.from_file(str(ROOT / "app/workforce_planner.py"), default_timeout=45).run()
        with TemporaryDirectory() as directory, patch.object(v20_workspace, "ROOT", Path(directory)):
            app.button(key="nav_Setup & Run").click().run()
            app.radio(key="v20_action").set_value("Try demo").run()
            next(b for b in app.button if b.label == "Load synthetic booking data").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertTrue(any("complete operating half-hours" in s.value for s in app.success))
            generate = next(b for b in app.button if b.label == "Generate staffing plan")
            self.assertTrue(generate.disabled)
            next(x for x in app.text_input if x.label == "Manager name").set_value("Faculty practice").run()
            next(x for x in app.checkbox if "supplied data assumptions" in x.label).check().run()
            next(b for b in app.button if b.label == "Generate staffing plan").click().run()
            self.assertFalse(app.exception, [x.value for x in app.exception])
            self.assertFalse(app.error, [x.value for x in app.error])
            self.assertIsNotNone(app.session_state["stage2_v2_run"])
            self.assertTrue(any(node.proto.label == "Download headcount schedule (Excel .xlsx)"
                                for node in app.get("download_button")))
            self.assertTrue(list(Path(directory).glob("outputs/registration_internal_plans/*/outputs/stage2_runs/*")))


if __name__ == "__main__":
    unittest.main()
