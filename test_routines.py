"""Defensive status and file-integrity checks for local Tardi routines."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import routines


class RoutineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "input folder"
        self.root.mkdir()
        self.state = self.root.parent / "reports"
        self.fixture = self.root / "Résumé [private].txt"
        self.fixture.write_text("unchanged", encoding="utf-8")

    def cli(self, name):
        with patch.object(routines, "STATE", self.state), patch.object(sys, "argv",
                ["routines.py", name, "--root", str(self.root)]):
            try:
                return routines.main()
            except SystemExit as error:
                return error.code

    def test_scanner_status_and_report(self):
        report = self.state / "scan.txt"
        with patch.object(routines.shutil, "which", return_value="/usr/bin/clamscan"):
            for code, expected, message in (
                    (0, 0, "No detections reported"),
                    (1, 0, "Detections reported"),
                    (2, 1, "Scan did not complete successfully")):
                def fake_scanner(argv, stdout, stderr):
                    self.assertEqual(argv[-2:], ["--", str(self.root)])
                    self.assertFalse(any(arg.startswith("--remove") for arg in argv))
                    stdout.write(b"Synthetic scanner result\n")
                    return subprocess.CompletedProcess(argv, code)
                with patch.object(routines.subprocess, "run", side_effect=fake_scanner):
                    self.assertEqual(self.cli("scan"), expected)
                    self.assertIn(message, report.read_text())
                    self.assertIn("Synthetic scanner result", report.read_text())
        self.assertEqual(self.fixture.read_text(), "unchanged")
        self.assertEqual(report.stat().st_mode & 0o777, 0o600)

    def test_missing_scanner_fails_and_keeps_fresh_actionable_report(self):
        report = self.state / "scan.txt"
        routines.save(report, "old successful report")
        with patch.object(routines.shutil, "which", return_value=None):
            self.assertEqual(self.cli("scan"), 1)
        self.assertIn("Install ClamAV", report.read_text())
        self.assertNotIn("old successful report", report.read_text())

    def test_clutter_status_with_explicit_root_needs_no_xdg_lookup(self):
        report = self.state / "clutter.txt"
        with patch.object(routines, "downloads", side_effect=AssertionError):
            self.assertEqual(self.cli("clutter"), 0)
        self.assertIn("No matching review candidates", report.read_text())

    def test_disk_damaged_baseline_fails_without_replacing_it(self):
        baseline = self.state / "ssd-baseline.json"
        routines.save(baseline, "[]")
        self.assertEqual(self.cli("ssd"), 1)
        self.assertEqual(json.loads(baseline.read_text()), [])
        self.assertIn("was not replaced", (self.state / "ssd.txt").read_text())

    def test_failed_or_partial_disk_scan_preserves_previous_baseline(self):
        baseline = self.state / "ssd-baseline.json"
        routines.save(baseline, "previous")
        partial = f"4096\t{self.root}\0".encode()
        with patch.object(routines.subprocess, "run", return_value=subprocess.CompletedProcess(
                "du", 1, partial, b"one unreadable directory")):
            self.assertEqual(self.cli("ssd"), 1)
        self.assertEqual(baseline.read_text(), "previous")
        self.assertIn("one unreadable directory", (self.state / "ssd.txt").read_text())

    def test_disk_baseline_records_change_after_successful_run(self):
        self.assertEqual(self.cli("ssd"), 0)
        self.assertIn("First run", (self.state / "ssd.txt").read_text())
        self.assertEqual(self.cli("ssd"), 0)
        self.assertIn("Free space change", (self.state / "ssd.txt").read_text())


if __name__ == "__main__":
    unittest.main()
