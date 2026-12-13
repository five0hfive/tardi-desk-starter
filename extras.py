"""Optional Tardi animations, a focus timer, and local Markdown notes."""
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import time

from routines import STATE, save

DEFAULTS = {
    "sleep_idle": False, "petting": True, "quiet_mode": False,
    "focus_timer": False, "focus_animation": True, "focus_minutes": 25,
    "quick_notes": False, "notes_folder": "",
    "desk_tray": False, "timed_notes": False,
    "now_playing": False, "show_track_changes": False,
    "tray_hide": False, "render_buddy": False,
}


def validate(config):
    for key, default in DEFAULTS.items():
        value = config.get(key, default)
        if type(value) is not type(default):
            raise ValueError(f"{key} must have type {type(default).__name__}.")
        if key == "focus_minutes" and not 1 <= value <= 180:
            raise ValueError("focus_minutes must be between 1 and 180.")
        if isinstance(default, str) and "\0" in value:
            raise ValueError(f"{key} contains an invalid character.")


def write_preferences(path, cfg, values):
    current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else dict(cfg)
    if not isinstance(current, dict):
        raise ValueError("The config must be a JSON object.")
    current.update(values)
    validate(current)
    save(path, json.dumps(current, indent=2, ensure_ascii=False) + "\n")


def note_folder(value, base):
    if not value.strip():
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        return STATE
    folder = Path(value.strip()).expanduser()
    return folder if folder.is_absolute() else base / folder


def append_note(folder, text, when=None):
    text = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    if not text or len(text) > 4000 or "\0" in text:
        raise ValueError("Enter a note between 1 and 4,000 characters.")
    if not folder.is_dir():
        raise ValueError("Choose an existing notes folder.")
    date = (when or datetime.now().astimezone()).strftime("%Y-%m-%d %H:%M")
    lines = text.split("\n")
    entry = "\n- " + date + " · " + lines[0] + "".join("\n  " + ln for ln in lines[1:]) + "\n"
    path = folder / "Tardi-notes.md"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "a", encoding="utf-8") as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError("Notes must be saved to a regular file.")
        fcntl.flock(file, fcntl.LOCK_EX)
        file.write(entry)
        file.flush()
    return path


class Timer:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.cancel()

    def start(self, seconds):
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("Use a positive focus duration.")
        self.phase, self.deadline = "running", self.clock() + seconds

    def cancel(self):
        self.phase, self.deadline, self.paused_left = "idle", 0, 0

    def pause(self):
        if self.phase != "running":
            return False
        # Sample once: the deadline can pass between two clock reads.
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            self.phase = "done"
            return True
        self.paused_left = remaining
        self.phase = "paused"
        return False

    def resume(self):
        if self.phase == "paused":
            self.start(self.paused_left)

    def tick(self):
        if self.phase == "running" and self.clock() >= self.deadline:
            self.phase = "done"
            return True
        return False

    def left(self):
        if self.phase == "running":
            return math.ceil(max(0, self.deadline - self.clock()))
        return math.ceil(self.paused_left) if self.phase == "paused" else 0


def breathe(elapsed, count=5):
    return round((count-1) * (1-math.cos(math.tau * (elapsed % 3.6) / 3.6)) / 2)


def jump(elapsed):
    if 0 <= elapsed < .72:
        return math.sin(math.pi * elapsed / .72)
    if .77 <= elapsed < 1.26:
        return .52 * math.sin(math.pi * (elapsed - .77) / .49)
    return 0


def atlas_extras(path, size, P):
    atlas = P.Pixbuf.new_from_file(str(path))
    if (atlas.get_width(), atlas.get_height()) != (1536, 2288):
        raise ValueError("A Tardi atlas must be 1536 by 2288 pixels.")
    def crop(row, col):
        return atlas.new_subpixbuf(col*192, row*208+32, 192, 145)
    sleep = crop(5, 5)
    sleeping = [sleep.scale_simple(size, max(1, round((145+i)*size/192)), P.InterpType.NEAREST)
                for i in range(5)]
    hops = [crop(6, i).scale_simple(size, max(1, round(size*145/192)), P.InterpType.NEAREST)
            for i in (1, 2)]
    return sleeping, hops


def compose(P, sprite, size, effect="", elapsed=0, lift=0):
    canvas = P.Pixbuf.new(P.Colorspace.RGB, True, 8, size, size)
    canvas.fill(0)
    w, h = sprite.get_width(), sprite.get_height()
    if effect == "focus" and h > .84*size:
        shrink = .84*size/h
        w, h = max(1, round(w*shrink)), max(1, round(h*shrink))
        sprite = sprite.scale_simple(w, h, P.InterpType.NEAREST)
    x, y = (size-w)//2, max(0, size-h-round(lift))
    sprite.composite(canvas, x, y, w, h, x, y, 1, 1, P.InterpType.NEAREST, 255)
    def square(x, y, n, color, alpha=255):
        if 0 <= x <= size-n and 0 <= y <= size-n:
            px = P.Pixbuf.new(P.Colorspace.RGB, True, 8, n, n)
            px.fill(color << 8 | alpha)
            px.composite(canvas, x, y, n, n, x, y, 1, 1, P.InterpType.NEAREST, 255)
    if effect == "heart":
        shape = ("0110110", "1111111", "1111111", "0111110", "0011100", "0001000")
        for i, (side, delay) in enumerate(((.30,0),(.67,.13),(.49,.24))):
            u = (elapsed-delay)/.86
            if 0 <= u < 1:
                n = max(1, round(size/(40 if i == 0 else 52)))
                for a, row in enumerate(shape):
                    for b, bit in enumerate(row):
                        if bit == "1":
                            square(round(size*side+(b-3)*n),round(size*(.36-.30*u)+a*n),
                                   n,(0xF9A2C0,0xF87CA5,0xFFD4DC)[i],round(255*min(1,(1-u)*3)))
    if effect == "focus" and .08 < elapsed < 1.68:
        u = (elapsed-.08)/1.6
        for i,(dx,dy) in enumerate(((-23,-17),(-13,-26),(2,-30),(15,-24),(26,-14),(24,5),(-25,6))):
            x = round(size*(.51+dx/100*(.55+1.15*u)))
            y = round(size*(.48+dy/100*(.66+u)+.24*u*u))
            n = max(1,round(size/60*(1.4-u)))
            square(x, y, n, (0x80F4CB,0xF8C460,0x54D9FB)[i%3])
    return canvas


class Features:
    def __init__(self, Gtk, cfg, base, target, panel, badge, badge_text, status, badge_visibility, test=False):
        self.G, self.cfg, self.base, self.target = Gtk, cfg, base, target
        self.badge, self.badge_text, self.status = badge, badge_text, status
        self.badge_visibility, self.test = badge_visibility, test
        self.timer, self.finish_time, self.pet_time = Timer(), None, None
        G = Gtk
        self.focus, focus_box = self.group("Focus Timer", panel)
        self.minutes = G.SpinButton.new_with_range(1,180,1)
        self.minutes.set_value(self.setting("focus_minutes"))
        self.pair(focus_box,"Minutes",self.minutes)
        controls = G.Box(orientation=G.Orientation.HORIZONTAL,spacing=4)
        self.start, self.pause, self.cancel = [G.Button(label=x) for x in ("Start","Pause","Cancel")]
        for b, fn in ((self.start,self.on_start),(self.pause,self.on_pause),(self.cancel,self.on_cancel)):
            b.connect("clicked",fn)
            controls.pack_start(b,True,True,0)
        focus_box.pack_start(controls,False,False,0)
        self.note, note_box = self.group("Quick Note", panel)
        self.editor = G.TextView(wrap_mode=G.WrapMode.WORD_CHAR)
        self.editor.get_accessible().set_name("Quick note")
        scroll = G.ScrolledWindow()
        scroll.set_min_content_height(75)
        scroll.add(self.editor)
        note_box.pack_start(scroll,False,False,0)
        add = G.Button(label="Add note")
        add.connect("clicked",self.on_note)
        note_box.pack_start(add,False,False,0)

        self.settings, sb = self.group("Settings", panel)
        groups = {name: self.group(name,sb) for name in ("Pet","Focus","Notes","Desk","Music","Desktop tray","Render Buddy")}
        for section,_ in groups.values():
            section.connect("notify::expanded",self.accordion,[t[0] for t in groups.values()])
        self.switches = {}
        for group,key,name in (("Pet","sleep_idle","Sleeping idle"),("Pet","petting","Petting hearts"),
                               ("Pet","quiet_mode","Quiet mode"),("Focus","focus_timer","Focus timer"),
                               ("Focus","focus_animation","Finish animation"),("Notes","quick_notes","Quick Note"),
                               ("Notes","timed_notes","Timed notes"),("Desk","desk_tray","Desk Tray"),
                               ("Music","now_playing","Now Playing"),
                               ("Music","show_track_changes","Show track changes"),
                               ("Desktop tray","tray_hide","Tray hide/show"),("Render Buddy","render_buddy","Render Buddy")):
            switch=G.Switch(active=self.setting(key),valign=G.Align.CENTER)
            switch.get_accessible().set_name(name)
            self.switches[key]=switch
            self.pair(groups[group][1],name,switch)
        self.length = G.SpinButton.new_with_range(1,180,1)
        self.length.set_value(self.setting("focus_minutes"))
        self.pair(groups["Focus"][1],"Default minutes",self.length)
        self.folder = G.Entry(placeholder_text="Default: Tardi’s local data folder")
        self.folder.set_text(self.setting("notes_folder"))
        self.folder.get_accessible().set_name("Notes folder")
        groups["Notes"][1].pack_start(G.Label(label="Notes folder",xalign=0),False,False,0)
        groups["Notes"][1].pack_start(self.folder,False,False,0)
        b = G.Button(label="Save",halign=G.Align.END)
        b.connect("clicked",self.on_save)
        sb.pack_start(b,False,False,0)
        self.sync()

    def group(self, name, parent):
        G=self.G
        section=G.Expander(label=name)
        box=G.Box(orientation=G.Orientation.VERTICAL,spacing=5,margin_top=4,margin_start=6)
        section.add(box)
        parent.pack_start(section,False,False,0)
        return section,box

    def pair(self, parent, label, widget):
        G=self.G
        row=G.Box(orientation=G.Orientation.HORIZONTAL,spacing=8)
        row.pack_start(G.Label(label=label,xalign=0),True,True,0)
        row.pack_end(widget,False,False,0)
        parent.pack_start(row,False,False,0)

    @staticmethod
    def accordion(section,_,others):
        if section.get_expanded():
            for other in others:
                if other is not section:
                    other.set_expanded(False)

    def setting(self, key):
        return self.cfg.get(key, DEFAULTS[key])

    def sync(self):
        for widget,key in ((self.focus,"focus_timer"),(self.note,"quick_notes")):
            visible=self.setting(key)
            widget.set_no_show_all(not visible)
            if visible:
                widget.show_all()
            else:
                widget.hide()
        active=self.timer.phase in ("running","paused")
        self.start.set_sensitive(not active)
        self.minutes.set_sensitive(not active)
        self.pause.set_sensitive(active)
        self.pause.set_label("Resume" if self.timer.phase=="paused" else "Pause")
        self.cancel.set_sensitive(active or self.timer.phase=="done")

    def on_save(self, _):
        values={k:w.get_active() for k,w in self.switches.items()}
        values.update(focus_minutes=self.length.get_value_as_int(),notes_folder=self.folder.get_text().strip())
        try:
            if not self.test:
                write_preferences(self.target,self.cfg,values)
        except (OSError,ValueError) as err:
            self.status.set_text(f"Settings not saved: {err}")
            return
        self.cfg.update(values)
        if not self.setting("focus_timer"):
            self.timer.cancel()
            self.finish_time=None
        if not self.setting("petting") or self.setting("quiet_mode"):
            self.pet_time=None
        if self.timer.phase not in ("running","paused"):
            self.minutes.set_value(values["focus_minutes"])
        self.sync()
        if hasattr(self, "desk"):
            self.desk.sync()
        if hasattr(self, "shell"):
            self.shell.sync()
        if hasattr(self, "render"):
            self.render.sync()
        self.status.set_text("Settings saved.")

    def on_start(self, _):
        self.finish_time=None
        self.timer.start(self.minutes.get_value_as_int()*60)
        self.sync()

    def on_pause(self, _):
        if self.timer.phase=="paused":
            self.timer.resume()
        elif self.timer.pause():
            self.finish_time=time.monotonic()
        self.sync()

    def on_cancel(self, _):
        self.finish_time=None
        self.timer.cancel()
        self.sync()

    def on_note(self, _):
        buf=self.editor.get_buffer()
        value=buf.get_text(buf.get_start_iter(),buf.get_end_iter(),True)
        try:
            path=append_note(note_folder(self.setting("notes_folder"),self.base),value)
        except (OSError,ValueError) as err:
            self.status.set_text(f"Note not saved: {err}")
            return
        buf.set_text("")
        self.status.set_text(f"Added to {path.name}.")

    def pet_press(self, _, event):
        if event.button != 3 or not self.setting("petting") or self.setting("quiet_mode"):
            return False
        self.pet_time=time.monotonic()
        return True

    def tick(self, now):
        if self.timer.tick():
            self.finish_time=now
            self.sync()
        caption=""
        if self.setting("focus_timer"):
            if self.timer.phase in ("running","paused"):
                m,s=divmod(self.timer.left(),60)
                caption=f"{'Paused' if self.timer.phase=='paused' else 'Focus'} {m:02}:{s:02}"
            elif self.finish_time is not None and now-self.finish_time<3:
                caption="Focus done"
        if caption and self.badge_text.get_text()!=caption:
            self.badge_text.set_text(caption)
        if bool(caption)!=self.badge.get_visible():
            self.badge_visibility(bool(caption))
        if self.setting("quiet_mode"):
            return "quiet",0
        if self.finish_time is not None and now-self.finish_time<1.7 and self.setting("focus_animation"):
            return "focus",int((now-self.finish_time)*20)
        if self.pet_time is not None and now-self.pet_time<1.15:
            return "heart",int((now-self.pet_time)*20)
        return "",0
