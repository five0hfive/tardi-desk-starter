"""Pure checks for progress, job transitions, report safety."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from render_buddy import BuddyState, verified_report


class RenderBuddyTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.root = self.parent / "reports"
        self.root.mkdir()
        self.good = self.root / "scan.txt"
        self.good.write_text("Test output")
        self.jobs = BuddyState(self.root)

    def test_running_spinner_no_invented_progress(self):
        self.assertFalse(self.jobs.active)
        self.jobs.started("scan", "Scan")
        self.assertTrue(self.jobs.active)
        self.assertIsNone(self.jobs.current.progress)
        for completed, total in ((4, 0), (6, 5), (True, 5), (float("nan"), 5), (1, float("inf"))):
            self.assertFalse(self.jobs.progress("scan", completed, total))
        self.assertIsNone(self.jobs.current.progress)
        self.assertTrue(self.jobs.progress("scan", 2, 5))
        self.assertEqual(self.jobs.current.progress, 0.4)

    def test_completed_and_cancelled(self):
        self.jobs.started("scan", "Scan")
        self.jobs.started("export", "Export")
        self.jobs.finished("export", None, False, detail="Something went wrong.")
        self.assertTrue(self.jobs.active)
        self.assertEqual(self.jobs.current.label, "Scan")
        self.assertEqual(self.jobs.last.detail, "Something went wrong.")
        self.jobs.finished("scan", self.good, True, detail="Detections reported")
        self.assertFalse(self.jobs.active)
        self.assertEqual(self.jobs.current.report, self.good)
        self.assertEqual(self.jobs.current.detail, "Detections reported")
        self.jobs.started("scan", "Scan")
        self.jobs.cancelled("scan")
        self.assertEqual(self.jobs.current.state, "cancelled")
        self.assertIsNone(self.jobs.current.report)

    def test_report_safety(self):
        outside = self.parent / "private.txt"
        outside.write_text("private")
        linked = self.root / "link.txt"
        linked.symlink_to(outside)
        local_link = self.root / "local-link.txt"
        local_link.symlink_to(self.good)
        directory = self.root / "directory.txt"
        directory.mkdir()
        bad_type = self.root / "file.desktop"
        bad_type.write_text("plain")
        self.assertEqual(verified_report(self.root, self.good), self.good)
        self.assertEqual(verified_report(self.root, self.good.name), self.good)
        for item in (outside, linked, local_link, directory, bad_type, "../private.txt",
                     "not-written.txt", "/etc/passwd"):
            self.assertIsNone(verified_report(self.root, item))
        self.good.unlink()
        self.assertIsNone(verified_report(self.root, "scan.txt"))

    def test_completed_job_cannot_open_another_runs_report(self):
        self.jobs.started("scan", "Scan")
        self.jobs.finished("scan", self.good, True)
        old = self.jobs.current
        self.assertEqual(self.jobs.result(old), self.good)
        newer = self.root / "replacement.txt"
        newer.write_text("Another run")
        newer.replace(self.good)
        self.assertIsNone(self.jobs.result(old))
        self.jobs.started("scan", "Scan")
        self.jobs.finished("scan", self.good, True)
        self.assertEqual(self.jobs.result(self.jobs.current), self.good)

if __name__ == "__main__":
    unittest.main()
