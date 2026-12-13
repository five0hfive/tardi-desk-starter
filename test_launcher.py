"""Regression tests for the entry point, configuration and focus controls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import desktop
from extras import Timer
from render_buddy import BuddyState, read_report_receipt, report_stamp
import routines
from tardi import menu_height


class TimerTests(unittest.TestCase):
    def test_pause_uses_one_clock_read_and_never_resumes_zero(self):
        times = iter((0, .99, 1, 1, 1))
        timer = Timer(clock=lambda: next(times))
        timer.start(1)
        self.assertFalse(timer.pause())
        self.assertEqual(timer.phase, "paused")
        self.assertGreater(timer.paused_left, 0)
        timer.resume()
        self.assertEqual(timer.phase, "running")

    def test_pause_at_deadline_finishes_instead(self):
        times = iter((0, 1))
        timer = Timer(clock=lambda: next(times))
        timer.start(1)
        self.assertTrue(timer.pause())
        self.assertEqual(timer.phase, "done")
        timer.resume()
        self.assertEqual(timer.phase, "done")


class LauncherTests(unittest.TestCase):
    def test_check_config_rejects_bad_config_as_plain_error(self):
        entry = Path(__file__).with_name("tardi.py")
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.json"
            bad = [dict(actions=[{"label": "Hi", "argv": ["", "file"]}]),
                   dict(actions=[{"label": "Hi", "argv": ["open", "a\0b"]}]),
                   dict(actions=[{"label": "Hi", "open": "a\0b"}]),
                   dict(title="\ud800")]
            for options in bad:
                with self.subTest(options=options):
                    config.write_text(json.dumps(options), encoding="utf-8")
                    result = subprocess.run([sys.executable, str(entry), "--config", str(config), "--check-config"],
                                            text=True, capture_output=True)
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stderr.startswith("Tardi Desk:"))
                    self.assertNotIn("Traceback", result.stderr)
            config.write_text(json.dumps({"actions": [{"label": "Open README", "open": "README.md"}]}))
            result = subprocess.run([sys.executable, str(entry), "--config", str(config), "--check-config"],
                                    text=True, capture_output=True, check=True)
            self.assertEqual(result.stdout.strip(), "Config OK: 1 shortcuts.")

    def test_menu_space_subtracts_companion_and_badge(self):
        self.assertEqual(menu_height(720, 22 + 256 + 8 + 28), 398)
        self.assertEqual(menu_height(300, 400), 1)


class DownloadTests(unittest.TestCase):
    def test_missing_and_alias_downloads_fall_back(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            home.mkdir()
            alias = Path(temp) / "home-alias"
            alias.symlink_to(home)
            custom = Path(temp) / "transfer"
            custom.mkdir()
            with patch.object(Path, "home", return_value=home), patch.object(routines.shutil, "which", return_value="/usr/bin/xdg-user-dir"):
                fallback = home / "Downloads"
                for value in (home, alias, "relative", custom / "not-mounted", ""):
                    with self.subTest(value=value), patch.object(
                            routines.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, str(value), "")):
                        self.assertEqual(routines.downloads(), fallback)
                with patch.object(routines.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, str(custom), "")):
                    self.assertEqual(routines.downloads(), custom)
                for error in (subprocess.TimeoutExpired("xdg-user-dir", 5), OSError("not executable")):
                    with patch.object(routines.subprocess, "run", side_effect=error):
                        self.assertEqual(routines.downloads(), fallback)

    def test_relative_xdg_values_are_ignored(self):
        with patch.dict(os.environ, XDG_STATE_HOME="relative"), patch.object(Path, "home", return_value=Path("/home/test-user")):
            self.assertEqual(routines.xdg_directory("XDG_STATE_HOME", ".local/state"), Path("/home/test-user/.local/state"))
        with patch.dict(os.environ, XDG_STATE_HOME="/state"):
            self.assertEqual(routines.xdg_directory("XDG_STATE_HOME", ".local/state"), Path("/state"))

class DesktopAuditTests(unittest.TestCase):
    def test_bad_player_reply_does_not_stop_discovery(self):
        names = ["org.mpris.MediaPlayer2.Bad", "org.mpris.MediaPlayer2.Good"]
        answers = [(names,), ("not a property map",), ({"PlaybackStatus": "Playing",
                    "CanControl": True, "CanPause": True, "Metadata": {"xesam:title": "Good"}},)]
        glib = SimpleNamespace(Variant=lambda *args: args, Error=OSError)
        with patch.object(desktop, "call", side_effect=[SimpleNamespace(unpack=lambda value=a: value) for a in answers]):
            self.assertEqual(desktop.inspect_players(None, None, glib)["name"], names[1])

    def test_controls_match_the_button_label_and_capabilities(self):
        service = desktop.ShellFeatures.__new__(desktop.ShellFeatures)
        methods = []
        service.pool = SimpleNamespace(submit=lambda *args: methods.append(args[-1]))
        service.connection, service.Gio = object(), None
        service.current = dict(name="org.mpris.MediaPlayer2.Mock", status="Paused", toggle=True, next=False)
        service.control(None, "PlayPause")
        service.current["status"] = "Playing"
        service.control(None, "PlayPause")
        service.control(None, "Next")
        service.current["next"] = True
        service.control(None, "Next")
        self.assertEqual(methods, ["Play", "Pause", "Next"])


class ReportReceiptTests(unittest.TestCase):
    def test_cli_receipt_is_not_valid_for_the_next_run(self):
        entry = Path(__file__).with_name("routines.py")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            env = dict(os.environ, XDG_STATE_HOME=str(path / "state"))
            job = [sys.executable, str(entry), "clutter", "--root", str(path), "--receipt"]
            first = subprocess.run(job, env=env, text=True, capture_output=True, check=True)
            data = path / "state" / "tardi-desk-starter"
            report = data / "clutter.txt"
            summary, stamp1 = read_report_receipt(first.stdout)
            self.assertIn("Report: ", summary)
            self.assertNotIn("TARDI_REPORT", summary)
            self.assertEqual(stamp1, report_stamp(report))
            second = subprocess.run(job, env=env, text=True, capture_output=True, check=True)
            _, stamp2 = read_report_receipt(second.stdout)
            self.assertEqual(stamp2, report_stamp(report))
            self.assertNotEqual(stamp1, stamp2)
            buddy = BuddyState(data)
            buddy.started("clutter", "Clutter")
            buddy.finished("clutter", report, True, expected_stamp=stamp1)
            self.assertIsNone(buddy.result(buddy.last))
            buddy.started("clutter", "Clutter")
            buddy.finished("clutter", report, True, expected_stamp=stamp2)
            self.assertEqual(buddy.result(buddy.last), report)

    def test_failed_cli_receipt_is_for_the_new_error_report(self):
        entry = Path(__file__).with_name("routines.py")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            env = dict(os.environ, XDG_STATE_HOME=str(path / "state"))
            result = subprocess.run(
                [sys.executable, str(entry), "clutter", "--root", str(path / "missing"), "--receipt"],
                env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1)
            _, stamp = read_report_receipt(result.stderr)
            expected = path / "state" / "tardi-desk-starter" / "clutter.txt"
            self.assertIsNotNone(stamp)
            self.assertEqual(stamp, report_stamp(expected))
