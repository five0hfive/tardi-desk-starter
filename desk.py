"""Optional persistent file pins and silent local reminders."""
from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
import time
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from routines import save


def local_file(uri):
    url = urlsplit(uri)
    if url.scheme != "file" or url.netloc not in ("", "localhost") or url.query or url.fragment:
        raise ValueError("Drop a local file.")
    path = Path(unquote(url.path))
    if not path.is_absolute() or "\0" in str(path) or not path.is_file():
        raise ValueError("Drop a local file.")
    return path


def local_deadline(day, hour):
    local = datetime.strptime(f"{day.strip()} {hour.strip()}", "%Y-%m-%d %H:%M")
    stamp = local.timestamp()
    if datetime.fromtimestamp(stamp) != local:
        raise ValueError("That local time doesn't exist. Choose another time.")
    return stamp


class DeskState:
    def __init__(self, path):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {"pins": [], "notes": []}
        def valid_note(n):
            return (isinstance(n, dict) and isinstance(n.get("id"), str)
                    and isinstance(n.get("text"), str)
                    and type(n.get("due")) in (int, float) and math.isfinite(n["due"])
                    and -62135596800 < n["due"] < 253402214400)

        if (not isinstance(self.data, dict)
                or not all(isinstance(self.data.get(k), list) for k in ("pins", "notes"))
                or not all(isinstance(pin, str) for pin in self.data["pins"])
                or not all(valid_note(n) for n in self.data["notes"])):
            raise ValueError("Desk data is invalid.")

    def update(self, key, values):
        result = dict(self.data, **{key: values})
        save(self.path, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
        self.data = result

    def pin(self, uris):
        pins = self.data["pins"].copy()
        for uri in uris:
            try:
                path = str(local_file(uri))
            except (ValueError, OSError):
                continue
            if path not in pins:
                pins.append(path)
        if pins == self.data["pins"]:
            return False
        self.update("pins", pins)
        return True

    def unpin(self, path):
        self.update("pins", [pin for pin in self.data["pins"] if pin != path])

    def add(self, text, day, hour):
        text = text.strip()
        if not text:
            raise ValueError("Write a note first.")
        stamp = local_deadline(day, hour)
        if stamp <= time.time():
            raise ValueError("Choose a time in the future.")
        note = {"id": uuid4().hex, "text": text, "due": stamp}
        self.update("notes", self.data["notes"] + [note])

    def due(self, now):
        return [n for n in self.data["notes"] if n["due"] <= now]

    def remove(self, note_id):
        self.update("notes", [n for n in self.data["notes"] if n["id"] != note_id])


class Desk:
    def __init__(self, features, Gdk, panel, menu, pet_button, envelope, path):
        self.features, self.G, self.Gdk = features, features.G, Gdk
        self.menu, self.pet_button, self.envelope = menu, pet_button, envelope
        G = self.G
        self.last = None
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
            if success:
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
        except OSError as error:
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

    def tick(self):
        if not self.state:
            return False
        due = self.state.due(time.time()) if self.features.setting("timed_notes") else []
        ids = tuple(n["id"] for n in due)
        if self.last != ids:
            self.last = ids
            self.refresh(set(ids))
        visible = bool(ids) and not self.menu.get_visible()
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
