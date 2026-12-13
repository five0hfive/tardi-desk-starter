import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from desk import DeskState, local_deadline


class DeskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "state" / "desk.json"

    def test_pins_are_local_persistent_and_do_not_modify_the_file(self):
        original = self.root / "A résumé with spaces.pdf"
        original.write_bytes(b"untouched")
        model = DeskState(self.path)
        self.assertTrue(model.pin([original.as_uri(), self.root.as_uri(),
                                   "file://example.org/etc/passwd", "https://example.org/file",
                                   "file:///test%00file"]))
        self.assertFalse(model.pin([original.as_uri()]))
        restarted = DeskState(self.path)
        self.assertEqual(restarted.data["pins"], [str(original)])
        restarted.unpin(str(original))
        self.assertEqual(DeskState(self.path).data["pins"], [])
        self.assertEqual(original.read_bytes(), b"untouched")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_overdue_reminders_survive_restart_until_dismissed(self):
        target = datetime.now().replace(second=0, microsecond=0) + timedelta(days=1)
        model = DeskState(self.path)
        model.add("One\ntwo", target.strftime("%Y-%m-%d"), target.strftime("%H:%M"))
        restarted = DeskState(self.path)
        self.assertEqual(restarted.due(target.timestamp() - 0.1), [])
        note, = restarted.due(target.timestamp())
        self.assertEqual(note["text"], "One\ntwo")
        self.assertEqual(DeskState(self.path).due(target.timestamp()), [note])
        restarted.remove(note["id"])
        self.assertEqual(DeskState(self.path).due(target.timestamp()), [])

    def test_blank_or_past_notes_are_not_written(self):
        model = DeskState(self.path)
        with self.assertRaises(ValueError):
            model.add(" ", "2000-01-01", "00:00")
        with self.assertRaises(ValueError):
            model.add("past", "2000-01-01", "00:00")
        self.assertFalse(self.path.exists())

    def test_nonexistent_lisbon_local_time_is_rejected(self):
        try:
            with patch.dict(os.environ, {"TZ": "Europe/Lisbon"}):
                time.tzset()
                with self.assertRaises(ValueError):
                    local_deadline("2027-03-28", "01:30")
                self.assertIsInstance(local_deadline("2027-03-28", "02:30"), float)
        finally:
            time.tzset()


if __name__ == "__main__":
    unittest.main()
