"""Render Buddy: routine status and opt-in report opening."""
from dataclasses import dataclass
import math
import json
import os
from pathlib import Path
import stat
import subprocess

from routines import file_stamp


@dataclass
class Work:
    label: str
    state: str = "running"
    progress: float | None = None
    report: Path | None = None
    report_stamp: tuple | None = None
    detail: str = ""


def verified_report(root, value):
    """Allow only direct, readable, regular text reports in the routine state directory."""
    if value is None:
        return None
    root = Path(root)
    try:
        path = Path(value)
        if not path.is_absolute():
            if path.parent != Path("."):
                return None
            path = root / path
        if path.suffix.lower() not in {".txt", ".log", ".md"}:
            return None
        # The report filename itself must never be a symlink.
        if path.parent.resolve(strict=True) != root.resolve(strict=True):
            return None
        path = root.resolve(strict=True) / path.name
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
        finally:
            os.close(fd)
        return path
    except (OSError, RuntimeError, TypeError, ValueError):
        return None


def report_stamp(path):
    if path is not None:
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                return file_stamp(info)
        except OSError:
            pass
    return None


def read_report_receipt(output):
    """Separate the subprocess's receipt from its human-readable output."""
    prefix = "TARDI_REPORT: "
    body, sep, tail = output.rstrip().rpartition("\n")
    if not sep or not tail.startswith(prefix):
        return output, None
    try:
        stamp = json.loads(tail[len(prefix):])
    except ValueError:
        return body, None
    if not isinstance(stamp, list) or len(stamp) != 5 or any(type(v) is not int for v in stamp):
        return body, None
    return body, tuple(stamp)


class BuddyState:
    """GTK-independent tracker, including multiple jobs and truthful progress."""

    def __init__(self, report_dir):
        self.report_dir = Path(report_dir)
        self.running = {}
        self.last = None

    @property
    def active(self):
        return bool(self.running)

    @property
    def current(self):
        if self.running:
            return next(reversed(self.running.values()))
        return self.last

    def started(self, name, label):
        self.running.pop(name, None)
        self.running[name] = Work(str(label))

    def progress(self, name, completed, total):
        work = self.running.get(name)
        if work is None or any(isinstance(v, bool) or not isinstance(v, (int, float))
                               for v in (completed, total)):
            return False
        # Bounds are intentional: invalid measurements are not imputed or clamped.
        try:
            if not (math.isfinite(completed) and math.isfinite(total) and 0 <= completed <= total and total > 0):
                return False
        except OverflowError:
            return False
        work.progress = completed / total
        return True

    def finished(self, name, report, ok, detail="", expected_stamp=None):
        work = self.running.pop(name, None)
        if work is not None:
            work.state = "finished" if ok else "failed"
            work.report = verified_report(self.report_dir, report)
            work.report_stamp = expected_stamp if expected_stamp is not None else report_stamp(work.report)
            work.detail = " ".join(str(detail or "").split())[:240]
            self.last = work

    def result(self, work):
        path = verified_report(self.report_dir, work.report)
        if work.report_stamp is not None and report_stamp(path) == work.report_stamp:
            return path
        return None

    def cancelled(self, name):
        work = self.running.pop(name, None)
        if work is not None:
            work.state = "cancelled"
            self.last = work


class RenderBuddy:
    """GTK 3 view. Add it to the menu, feed routine lifecycle events, and call sync on show."""

    def __init__(self, Gtk, panel, cfg):
        from routines import STATE
        self.cfg = cfg
        self.state = BuddyState(STATE)
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.box.get_style_context().add_class("render-buddy")
        # No 'show_all' resurrection: sync is the single source of visibility.
        self.box.set_no_show_all(True)
        heading = Gtk.Label(label="Render Buddy", xalign=0)
        heading.get_style_context().add_class("heading")
        heading.get_accessible().set_name("Render Buddy")
        self.box.pack_start(heading, False, False, 0)
        heading.show()
        status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.spinner = Gtk.Spinner()
        self.spinner.set_no_show_all(True)
        self.text = Gtk.Label(xalign=0)
        self.text.set_line_wrap(True)
        self.text.set_selectable(False)
        status.pack_start(self.spinner, False, False, 0)
        status.pack_start(self.text, True, True, 0)
        self.box.pack_start(status, False, False, 0)
        self.bar = Gtk.ProgressBar()
        self.bar.set_no_show_all(True)
        self.bar.set_show_text(True)
        self.box.pack_start(self.bar, False, False, 0)
        self.open = Gtk.Button(label="Open result")
        self.open.set_no_show_all(True)
        self.open.connect("clicked", self._open_result)
        self.box.pack_start(self.open, False, False, 0)
        panel.pack_start(self.box, False, False, 0)
        self.text.show()
        status.show()
        panel.connect("show", lambda *_: self.sync())
        self.sync()

    @property
    def enabled(self):
        return bool(self.cfg.get("render_buddy", False))

    @property
    def active(self):
        return bool(self.enabled and self.state.active)

    def started(self, name, label):
        self.state.started(name, label)
        self.sync()

    def progress(self, name, completed, total):
        if self.state.progress(name, completed, total):
            self.sync()

    def finished(self, name, report, ok, detail="", expected_stamp=None):
        self.state.finished(name, report, ok, detail, expected_stamp)
        self.sync()

    def cancelled(self, name):
        self.state.cancelled(name)
        self.sync()

    def sync(self):
        work = self.state.current
        if not self.enabled or work is None:
            self.spinner.stop()
            self.box.hide()
            return
        count = len(self.state.running)
        text = {
            "running": "Running…",
            "finished": "Finished",
            "failed": "Didn’t finish",
            "cancelled": "Cancelled",
        }[work.state]
        if count > 1:
            text += f"  ·  {count - 1} more running"
        if work.detail and work.state != "running":
            text += "\n" + work.detail
        self.text.set_text(f"{work.label}\n{text}")
        self.box.show()
        indeterminate = work.state == "running" and work.progress is None
        if indeterminate:
            self.spinner.show()
            self.spinner.start()
        else:
            self.spinner.stop()
            self.spinner.hide()
        if work.state == "running" and work.progress is not None:
            self.bar.set_fraction(work.progress)
            self.bar.set_text(f"{math.floor(work.progress * 100)}%")
            self.bar.show()
        else:
            self.bar.hide()
        button = work.state != "running" and self.state.result(work) is not None
        self.open.set_visible(button)

    def _open_result(self, _):
        work = self.state.current
        if not self.enabled or work is None or work.state == "running":
            return
        path = self.state.result(work)
        if path is None:
            self.sync()
            self.text.set_text(f"{work.label}\nThe result is no longer available.")
            return
        try:
            subprocess.Popen(["xdg-open", str(path)], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            self.text.set_text(f"{work.label}\nCould not open the result. It is still saved.")
