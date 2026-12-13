"""Optional persistent file pins and silent local reminders."""
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import time
from urllib.parse import unquote_to_bytes, urlsplit
from uuid import uuid4

from routines import save


def local_file(uri):
    url = urlsplit(uri)
    if url.scheme != "file" or url.netloc not in ("", "localhost") or url.query or url.fragment:
        raise ValueError("Drop a local file.")
    path = Path(unquote_to_bytes(url.path).decode("utf-8", "strict"))
    if not path.is_absolute() or "\0" in str(path) or not path.is_file():
        raise ValueError("Drop a local file.")
    return path


def local_deadline(day, hour):
    local = datetime.strptime(f"{day.strip()} {hour.strip()}", "%Y-%m-%d %H:%M")
    candidates = {local.replace(fold=fold).timestamp() for fold in (0, 1)}
    valid = {stamp for stamp in candidates if datetime.fromtimestamp(stamp) == local}
    if not valid:
        raise ValueError("That local time doesn't exist. Choose another time.")
    if len(valid) != 1:
        raise ValueError("That local time occurs twice when clocks change. Choose another time.")
    return valid.pop()


def signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class DeskState:
    def __init__(self, path):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        self.data, self.stamp = self.read()

    def read(self):
        try:
            with self.path.open(encoding="utf-8") as stream:
                data = json.load(stream)
                stamp = signature(os.fstat(stream.fileno()))
        except FileNotFoundError:
            return {"pins": [], "notes": []}, None

        def plain_text(value):
            if not isinstance(value, str) or "\0" in value:
                return False
            try:
                value.encode("utf-8", "strict")
            except UnicodeError:
                return False
            return True

        def valid_note(n):
            return (isinstance(n, dict) and plain_text(n.get("id"))
                    and plain_text(n.get("text"))
                    and type(n.get("due")) in (int, float)
                    and -62135596800 < n["due"] < 253402214400
                    and math.isfinite(n["due"]))

        if (not isinstance(data, dict)
                or not all(isinstance(data.get(k), list) for k in ("pins", "notes"))
                or not all(plain_text(pin) and Path(pin).is_absolute() for pin in data["pins"])
                or not all(valid_note(n) for n in data["notes"])):
            raise ValueError("Desk data is invalid.")
        return data, stamp

    def reload(self):
        try:
            current = signature(self.path.stat())
        except FileNotFoundError:
            current = None
        if current == self.stamp:
            return False
        self.data, self.stamp = self.read()
        return True

    def edit(self, key, change):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Desk state lock is not a regular file.")
            fcntl.flock(fd, fcntl.LOCK_EX)
            latest, stamp = self.read()
            values = change(latest[key])
            changed = values != latest[key]
            if changed:
                latest[key] = values
                save(self.path, json.dumps(latest, indent=2, ensure_ascii=False) + "\n")
                stamp = signature(self.path.stat())
            self.data, self.stamp = latest, stamp
            return changed
        finally:
            os.close(fd)

    def update(self, key, values):
        return self.edit(key, lambda _: values)

    def pin(self, uris):
        additions = []
        for uri in uris:
            try:
                additions.append(str(local_file(uri)))
            except (ValueError, OSError):
                continue
        if not additions:
            return False
        return self.edit("pins", lambda pins: list(dict.fromkeys(pins + additions)))

    def unpin(self, path):
        self.edit("pins", lambda pins: [pin for pin in pins if pin != path])

    def add(self, text, day, hour):
        text = text.strip()
        if not text:
            raise ValueError("Write a note first.")
        stamp = local_deadline(day, hour)
        if stamp <= time.time():
            raise ValueError("Choose a time in the future.")
        note = {"id": uuid4().hex, "text": text, "due": stamp}
        self.edit("notes", lambda notes: notes + [note])

    def due(self, now):
        return [n for n in self.data["notes"] if n["due"] <= now]

    def remove(self, note_id):
        self.edit("notes", lambda notes: [n for n in notes if n["id"] != note_id])


class Desk:
    def __init__(self, features, Gdk, panel, menu, pet_button, envelope, path):
        self.features, self.G, self.Gdk = features, features.G, Gdk
        self.menu, self.pet_button, self.envelope = menu, pet_button, envelope
        G = self.G
        self.last = None
        self.next_reload = 0
        self.tray, tray_box = features.group("Desk Tray", panel)
        tray_box.pack_start(G.Label(label="Drop a file onto Tardi to pin it.", xalign=0), False, False, 0)
        self.pins = self.list_in(tray_box)
        self.notes, notes_box = features.group("Leave Myself a Note", panel)
        self.editor = G.TextView(wrap_mode=G.WrapMode.WORD_CHAR)
        self.editor.get_accessible().set_name("Reminder text")
        scroll = G.ScrolledWindow()
        scroll.set_min_content_height(60)
        scroll.add(self.editor)
        notes_box.pack_start(scroll, False, False, 0)
        self.day = G.Entry(placeholder_text="YYYY-MM-DD", width_chars=11)
        self.hour = G.Entry(placeholder_text="HH:MM", width_chars=6)
        self.day.set_text(datetime.now().strftime("%Y-%m-%d"))
        for label, field in (("Date", self.day), ("Time", self.hour)):
            field.get_accessible().set_name(label)
            features.pair(notes_box, label, field)
        self.button(notes_box, "Set note", self.add)
        self.items = self.list_in(notes_box)
        self.badge = G.Button()
        self.badge.get_style_context().add_class("note-badge")
        self.badge.connect("clicked", self.reveal)
        envelope.add(self.badge)
        try:
            self.state = DeskState(path)
        except (OSError, ValueError) as error:
            self.state = None
            self.report(f"Desk data could not be opened: {error}")
        pet_button.connect("drag-data-received", self.receive)
        self.enabled = None
        self.sync()

    def list_in(self, parent):
        G = self.G
        scroll = G.ScrolledWindow()
        scroll.set_policy(G.PolicyType.NEVER, G.PolicyType.AUTOMATIC)
        scroll.set_max_content_height(230)
        scroll.set_propagate_natural_height(True)
        box = G.Box(orientation=G.Orientation.VERTICAL, spacing=3)
        scroll.add(box)
        parent.pack_start(scroll, False, False, 0)
        return box

    def report(self, text):
        self.features.status.set_text(text)

    def sync(self):
        G = self.G
        enabled = bool(self.state and self.features.setting("desk_tray"))
        if self.enabled != enabled:
            if enabled:
                self.pet_button.drag_dest_set(G.DestDefaults.ALL, [G.TargetEntry.new("text/uri-list", 0, 0)], self.Gdk.DragAction.COPY)
            else:
                self.pet_button.drag_dest_unset()
            self.enabled = enabled
        for widget, flag in ((self.tray, "desk_tray"), (self.notes, "timed_notes")):
            visible = bool(self.state and self.features.setting(flag))
            widget.set_no_show_all(not visible)
            widget.show_all() if visible else widget.hide()
        self.tick()

    def button(self, row, label, fn, *args):
        b = self.G.Button(label=label)
        b.connect("clicked", fn, *args)
        row.pack_start(b, False, False, 0)
        return b

    def receive(self, _, context, x, y, data, info, stamp):
        success = False
        try:
            success = self.enabled and self.state.pin(data.get_uris() or [])
            self.changed()
            self.report("File pinned." if success else "No new local files to pin.")
        except (OSError, ValueError) as error:
            self.report(str(error))
        self.G.drag_finish(context, success, False, stamp)

    def open(self, _, value):
        try:
            path = Path(value)
            if not path.is_absolute() or not path.is_file():
                raise ValueError("This file is missing or its drive is disconnected.")
            subprocess.Popen(["xdg-open", str(path)], start_new_session=True)
        except (OSError, ValueError) as error:
            self.report(str(error))

    def remove(self, _, fn, value):
        try:
            fn(value)
            self.changed()
            self.report("")
        except (OSError, ValueError) as error:
            self.report(str(error))

    def add(self, _):
        buffer = self.editor.get_buffer()
        try:
            self.state.add(buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True),
                           self.day.get_text(), self.hour.get_text())
            buffer.set_text("")
            self.changed()
            self.report("Reminder saved.")
        except (OSError, ValueError, OverflowError) as error:
            self.report(f"Reminder not saved: {error}")

    def changed(self):
        self.last = None
        self.tick()

    def tick(self, hidden=False):
        if not self.state:
            return False
        wall = time.time()
        now = time.monotonic()
        if now >= self.next_reload and (self.features.setting("desk_tray") or self.features.setting("timed_notes")):
            self.next_reload = now + 1
            try:
                if self.state.reload():
                    self.last = None
            except (OSError, ValueError) as error:
                self.report(f"Desk data could not be refreshed: {error}")
        due = self.state.due(wall) if self.features.setting("timed_notes") else []
        ids = tuple(n["id"] for n in due)
        if self.last != ids:
            self.last = ids
            self.refresh(set(ids))
        visible = bool(ids) and not hidden and not self.menu.get_visible()
        if visible:
            count = len(ids)
            title = f"✉ {count} {'note' if count == 1 else 'notes'}"
            if self.badge.get_label() != title:
                self.badge.set_label(title)
            if not self.envelope.get_visible():
                self.envelope.show_all()
        elif self.envelope.get_visible():
            self.envelope.hide()
        return visible

    def reveal(self, _):
        self.menu.show_all()
        self.notes.set_expanded(True)
        self.tick()

    def refresh(self, due):
        G = self.G
        for box in self.pins, self.items:
            for child in box.get_children():
                box.remove(child)
        for value in self.state.data["pins"]:
            row = G.Box(spacing=4)
            self.pins.pack_start(row, False, False, 0)
            label = G.Label(label=Path(value).name, xalign=0, max_width_chars=24, wrap=True)
            label.set_tooltip_text(value)
            row.pack_start(label, True, True, 0)
            self.button(row, "Open", self.open, value)
            b = self.button(row, "Unpin", self.remove, self.state.unpin, value)
            b.get_accessible().set_name(f"Unpin {Path(value).name}")
        for note in sorted(self.state.data["notes"], key=lambda n: n["due"]):
            line = G.Box(orientation=G.Orientation.VERTICAL, spacing=2)
            self.items.pack_start(line, False, False, 0)
            when = datetime.fromtimestamp(note["due"]).strftime("%Y-%m-%d %H:%M")
            label = G.Label(label=f"{'Due · ' if note['id'] in due else ''}{when}", xalign=0)
            line.pack_start(label, False, False, 0)
            line.pack_start(G.Label(label=note["text"], xalign=0, max_width_chars=36, wrap=True), False, False, 0)
            self.button(line, "Dismiss" if note["id"] in due else "Cancel reminder", self.remove, self.state.remove, note["id"])
        self.pins.show_all()
        self.items.show_all()
