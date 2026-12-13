#!/usr/bin/env python3
"""Editable, local desktop launcher for Wayland layer-shell."""
import argparse
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

from routines import LABELS, STATE, xdg_directory
from desk import Desk
from desktop import ShellFeatures, show_running
from render_buddy import RenderBuddy, read_report_receipt, report_stamp, verified_report
from extras import Features, validate, atlas_extras, breathe, jump, compose

HERE = Path(__file__).resolve().parent
USER_CONFIG = xdg_directory("XDG_CONFIG_HOME", ".config") / "tardi-desk-starter/config.json"


def valid_text(value):
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeError:
        return False
    return True


def menu_height(work_height, bottom):
    """Leave a small gap above the menu even when several sections are open."""
    return max(1, work_height - bottom - 8)


def read_config(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("The config must be a JSON object.")
    actions = data.get("actions", [])
    if not isinstance(actions, list):
        raise ValueError("actions must be a list.")
    for action in actions:
        if not isinstance(action, dict) or not valid_text(action.get("label")) or not action["label"].strip():
            raise ValueError("Each action needs a non-empty label.")
        kinds = [k for k in ("open", "argv") if k in action]
        if len(kinds) != 1:
            raise ValueError("Each action must have exactly one of open or argv.")
        if "open" in action and (not valid_text(action["open"]) or not action["open"].strip()):
            raise ValueError("open must be a non-empty URL or path.")
        if "argv" in action and (not isinstance(action["argv"], list) or not action["argv"]
                                 or not all(valid_text(s) for s in action["argv"]) or not action["argv"][0].strip()):
            raise ValueError("argv must be a non-empty list of strings.")
    routines = data.get("routines", list(LABELS))
    if (not isinstance(routines, list) or not all(isinstance(i, str) and i in LABELS for i in routines)
            or len(set(routines)) != len(routines)):
        raise ValueError("routines must be a list of unique names from: " + ", ".join(LABELS))
    for key, default, low, high in (("size", 88, 24, 256), ("margin", 22, 0, 256)):
        value = data.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}.")
    if data.get("side", "right") not in ("left", "right"):
        raise ValueError("side must be left or right.")
    layout = data.get("sprite_layout", "static" if "sprite" in data else "tardi-atlas")
    if layout not in ("static", "strip", "tardi-atlas"):
        raise ValueError("sprite_layout must be static, strip or tardi-atlas.")
    for key, default, low, high in (("sprite_frames", 6, 1, 60), ("sprite_fps", 7, 1, 30)):
        value = data.get(key, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}.")
    for key in ("title", "sprite"):
        if key in data and (not valid_text(data[key]) or not data[key].strip()):
            raise ValueError(f"{key} must be non-empty text.")
    validate(data)
    return data


def action_args(action, base):
    if "argv" in action:
        return action["argv"]
    from urllib.parse import urlsplit
    target = action["open"]
    scheme = urlsplit(target).scheme.lower()
    if scheme in ("https", "http"):
        if not urlsplit(target).hostname:
            raise ValueError("Web links must include a hostname.")
        return ["xdg-open", target]
    if scheme:
        raise ValueError("Only local paths and HTTP(S) links are supported.")
    path = Path(target).expanduser()
    return ["xdg-open", str(base / path if not path.is_absolute() else path)]



def cursor_position():
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not signature or not runtime:
        return None
    address = Path(runtime) / "hypr" / signature / ".socket.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(0.035)
            conn.connect(str(address))
            conn.sendall(b"j/cursorpos")
            chunks = []
            while block := conn.recv(512):
                chunks.append(block)
                if sum(map(len, chunks)) > 4096:
                    return None
        point = json.loads(b"".join(chunks))
        coords = float(point["x"]), float(point["y"])
        return coords if all(math.isfinite(value) for value in coords) else None
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return None


def direction(dx, dy):
    if math.hypot(dx, dy) < 28:
        return None
    return int(math.floor((math.degrees(math.atan2(dx, -dy)) + 11.25) / 22.5)) % 16


def load_sprite(cfg, base, size, pixbuf):
    layout = cfg.get("sprite_layout", "static" if "sprite" in cfg else "tardi-atlas")
    path = (base / Path(cfg["sprite"]).expanduser()) if "sprite" in cfg else HERE / "tardi.png"
    if layout == "static":
        return [pixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)], []
    atlas = pixbuf.Pixbuf.new_from_file(str(path))
    def tile(x, y, width, height):
        scale = size / max(width, height)
        return atlas.new_subpixbuf(x, y, width, height).scale_simple(
            max(1, round(width * scale)), max(1, round(height * scale)), pixbuf.InterpType.NEAREST)
    if layout == "tardi-atlas":
        if (atlas.get_width(), atlas.get_height()) != (1536, 2288):
            raise ValueError("A Tardi atlas must be 1536 by 2288 pixels.")
        def frame(row, col):
            return tile(col * 192, row * 208 + 32, 192, 145)
        return [frame(0, i) for i in range(6)], [frame(9 + i//8, i % 8) for i in range(16)]
    count = cfg.get("sprite_frames", 6)
    if atlas.get_width() % count:
        raise ValueError("A sprite strip must contain equal-sized horizontal frames.")
    width = atlas.get_width() // count
    return [tile(i * width, 0, width, atlas.get_height()) for i in range(count)], []

def run(cfg, base, test=False, config_path=None):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, GtkLayerShell as Layer
    if not Gtk.init_check()[0] or not Layer.is_supported():
        raise RuntimeError("Run from a Wayland session with layer-shell support.")
    size, margin = cfg.get("size", 88), cfg.get("margin", 22)
    side = Layer.Edge.RIGHT if cfg.get("side", "right") == "right" else Layer.Edge.LEFT
    title = cfg.get("title", "Tardi Desk")
    display = Gdk.Display.get_default()
    monitor = display.get_primary_monitor() or display.get_monitor(0)
    style = Gtk.CssProvider()
    style.load_from_data(b"""
    window { background-color: transparent; }
    button.pet { background: transparent; border: 0; box-shadow: none; padding: 0; }
    .tardi-panel { background: #101b2c; padding: 12px; border-radius: 12px;
                   border: 1px solid #3b5873; color: #e4f0ff; }
    .tardi-panel button { margin-top: 3px; }
    label.focus-badge, button.note-badge { background: #14283b; border: 1px solid #347394; border-radius: 8px;
                        color: #bceefa; font-weight: bold; padding: 3px 6px; }
    """)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def surface(name, bottom, keyboard):
        win = Gtk.Window()
        win.set_decorated(False)
        win.set_app_paintable(True)
        visual = win.get_screen().get_rgba_visual()
        if visual:
            win.set_visual(visual)
        Layer.init_for_window(win)
        Layer.set_namespace(win, ("tardi-starter-test-" if test else "tardi-starter-") + name)
        Layer.set_layer(win, Layer.Layer.BOTTOM)
        if monitor is not None:
            Layer.set_monitor(win, monitor)
        Layer.set_anchor(win, side, True)
        Layer.set_anchor(win, Layer.Edge.BOTTOM, True)
        Layer.set_margin(win, side, margin)
        Layer.set_margin(win, Layer.Edge.BOTTOM, bottom)
        Layer.set_exclusive_zone(win, -1)
        Layer.set_keyboard_mode(win, keyboard)
        return win

    pet = surface("pet", margin, Layer.KeyboardMode.NONE)
    menu = surface("menu", margin + size + 8, Layer.KeyboardMode.ON_DEMAND)
    menu.set_default_size(235, -1)
    pet.connect("destroy", Gtk.main_quit)
    menu.connect("delete-event", lambda *_: (menu.hide(), True)[1])
    menu.connect("key-press-event", lambda _, event: (menu.hide(), True)[1] if event.keyval == Gdk.KEY_Escape else False)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    panel.get_style_context().add_class("tardi-panel")
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
    scroll.set_propagate_natural_height(True)
    def constrain_menu(bottom):
        if monitor is not None:
            geometry = monitor.get_geometry()
            scroll.set_max_content_height(menu_height(geometry.height, bottom))
            scroll.set_max_content_width(max(1, geometry.width - margin - 8))
            scroll.set_propagate_natural_width(True)
    constrain_menu(margin + size + 8)
    menu.add(scroll)
    scroll.add(panel)
    heading = Gtk.Label(label=title, xalign=0, wrap=True, max_width_chars=32)
    panel.pack_start(heading, False, False, 0)
    status = Gtk.Label(xalign=0)
    status.set_line_wrap(True)
    rows = []
    def launch(_, action):
        try:
            subprocess.Popen(action_args(action, base), start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (ValueError, OSError) as exc:
            status.set_text(str(exc))
        else:
            menu.hide()
    for action in cfg.get("actions", []):
        row = Gtk.Button()
        row.add(Gtk.Label(label=action["label"], wrap=True, max_width_chars=32))
        row.connect("clicked", launch, action)
        panel.pack_start(row, False, False, 0)
        rows.append(row)
    if not rows:
        panel.pack_start(Gtk.Label(label="No shortcuts configured yet.", xalign=0), False, False, 0)
    if cfg.get("routines", list(LABELS)):
        routines = Gtk.Expander(label="Routines")
        routine_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        routines.add(routine_box)
        panel.pack_start(routines, False, False, 0)

        running_names = set()

        def run_routine(_, name):
            if name in running_names:
                status.set_text(f"{LABELS[name]} is already running.")
                return
            report = STATE / f"{name}.txt"
            completed = None
            tracked = features.setting("render_buddy")
            dialog = Gtk.MessageDialog(transient_for=menu, modal=not tracked,
                                       buttons=Gtk.ButtonsType.CANCEL, text=LABELS[name])
            dialog.format_secondary_text("Running… No files will be deleted.")
            dialog.show_all()
            log = tempfile.TemporaryFile()
            if tracked:
                features.render.started(name, LABELS[name])
            try:
                child = subprocess.Popen([sys.executable, str(HERE / "routines.py"), name, "--receipt"],
                                         stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
                running_names.add(name)
            except OSError as exc:
                log.close()
                if tracked:
                    features.render.finished(name, None, False, detail=str(exc))
                dialog.format_secondary_text(str(exc))
                dialog.add_button("Close", Gtk.ResponseType.CLOSE)
                dialog.connect("response", lambda *args: dialog.destroy())
                return

            def refresh():
                nonlocal completed
                if child.poll() is None:
                    return True
                running_names.discard(name)
                log.seek(0)
                output = log.read(16384).decode(errors="replace").strip()
                log.close()
                output, receipt = read_report_receipt(output)
                dialog.format_secondary_text(output or "Finished.")
                dialog.add_button("Close", Gtk.ResponseType.CLOSE)
                fresh_report = report if receipt is not None and report_stamp(report) == receipt else None
                completed = receipt if fresh_report is not None else None
                if tracked:
                    finished = child.returncode == 0 and not output.startswith("Scan did not complete successfully")
                    features.render.finished(name, fresh_report, finished,
                                             detail=(output.splitlines() or [""])[0], expected_stamp=completed)
                if fresh_report is not None and not report.is_symlink():
                    dialog.add_button("Open report", Gtk.ResponseType.APPLY)
                return False

            watch = GLib.timeout_add(200, refresh)
            def done(_, response):
                if child.poll() is None:
                    GLib.source_remove(watch)
                    try:
                        os.killpg(child.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    log.close()
                    if tracked:
                        features.render.cancelled(name)
                    def reap():
                        if child.poll() is None:
                            return True
                        running_names.discard(name)
                        return False
                    GLib.timeout_add(200, reap)
                elif not log.closed:
                    GLib.source_remove(watch)
                    refresh()
                if response == Gtk.ResponseType.APPLY:
                    result = verified_report(STATE, report)
                    if completed is not None and report_stamp(result) == completed:
                        try:
                            subprocess.Popen(["xdg-open", str(result)], start_new_session=True)
                        except OSError:
                            status.set_text("Couldn’t open this report.")
                    else:
                        status.set_text("That run’s report has been replaced or removed.")
                dialog.destroy()
            dialog.connect("response", done)

        for name in cfg.get("routines", list(LABELS)):
            row = Gtk.Button(label=LABELS[name])
            row.connect("clicked", run_routine, name)
            routine_box.pack_start(row, False, False, 0)
    badge = surface("focus", margin + size + 3, Layer.KeyboardMode.NONE)
    badge_text = Gtk.Label()
    badge_text.get_style_context().add_class("focus-badge")
    badge.add(badge_text)

    envelope = surface("note", margin + size + 3, Layer.KeyboardMode.NONE)
    music_window = surface("music", margin + size + 8, Layer.KeyboardMode.NONE)

    def show_badge(show):
        if show and not (hasattr(features, "shell") and features.shell.hidden):
            badge.show_all()
        else:
            badge.hide()
        bottom = margin + size + 8 + (28 if show else 0)
        Layer.set_margin(menu, Layer.Edge.BOTTOM, bottom)
        constrain_menu(bottom)

    target = USER_CONFIG if config_path in (None, HERE / "config.example.json") else config_path
    features = Features(Gtk, cfg, base, target, panel, badge, badge_text, status, show_badge, test)
    features.panel_window = menu
    panel.pack_start(status, False, False, 0)

    def show_pet(visible):
        if visible:
            pet.show_all()
        else:
            for window in (menu, badge, envelope, pet):
                window.hide()

    features.shell = ShellFeatures(features, Gio, GLib, panel, music_window, show_pet, test)
    features.render = RenderBuddy(Gtk, panel, cfg)

    # A transparent surface behind Bottom-layer panels catches clicks on bare
    # wallpaper while a menu is open. It never covers an application window.
    dismiss_surfaces = {}

    def close_popups():
        menu.hide()
        features.shell.close_music()

    def desktop_click(_window, _event):
        close_popups()
        return True

    def sync_dismiss_surfaces(*_):
        open_popup = menu.get_visible() or (
            music_window.get_visible() and features.shell.music_pinned)
        if not open_popup:
            for win in dismiss_surfaces.values():
                win.hide()
            return GLib.SOURCE_REMOVE
        monitors = [display.get_monitor(i) for i in range(display.get_n_monitors())]
        for output in list(dismiss_surfaces):
            if output not in monitors:
                dismiss_surfaces.pop(output).destroy()
        for output in monitors:
            win = dismiss_surfaces.get(output)
            if win is None:
                win = surface("dismiss", 0, Layer.KeyboardMode.NONE)
                Layer.set_layer(win, Layer.Layer.BACKGROUND)
                Layer.set_monitor(win, output)
                for edge in (Layer.Edge.TOP, Layer.Edge.RIGHT, Layer.Edge.BOTTOM, Layer.Edge.LEFT):
                    Layer.set_anchor(win, edge, True)
                    Layer.set_margin(win, edge, 0)
                win.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
                win.connect("button-press-event", desktop_click)
                dismiss_surfaces[output] = win
            win.show()
        return GLib.SOURCE_REMOVE

    def popup_visibility(*_):
        GLib.idle_add(sync_dismiss_surfaces)

    def popup_unfocused(window, _event):
        def check():
            if window.get_visible() and not window.is_active() and not window.has_toplevel_focus():
                # Routine dialogs belong to the menu, not to the desktop.
                for dialog in Gtk.Window.list_toplevels():
                    if dialog.get_visible() and dialog.get_transient_for() == menu:
                        return GLib.SOURCE_REMOVE
                close_popups()
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(125, check)
        return False

    for window in (menu, music_window):
        window.connect("show", popup_visibility)
        window.connect("hide", popup_visibility)
        window.connect("focus-out-event", popup_unfocused)
    music_window.connect("show", lambda *_: Layer.set_keyboard_mode(
        music_window, Layer.KeyboardMode.ON_DEMAND if features.shell.music_pinned
        else Layer.KeyboardMode.NONE))
    music_window.connect("key-press-event", lambda _, event: (
        (features.shell.close_music(), True)[1] if event.keyval == Gdk.KEY_Escape else False))
    display.connect("monitor-added", popup_visibility)
    display.connect("monitor-removed", popup_visibility)

    idle, gazes = load_sprite(cfg, base, size, GdkPixbuf)
    layout = cfg.get("sprite_layout", "static" if "sprite" in cfg else "tardi-atlas")
    atlas_source = base / Path(cfg["sprite"]).expanduser() if "sprite" in cfg else HERE / "tardi.png"
    sleeping, hops = atlas_extras(atlas_source, size, GdkPixbuf) if layout == "tardi-atlas" else ([], [])
    image = Gtk.Image.new_from_pixbuf(compose(GdkPixbuf, idle[0], size))
    started = time.monotonic()
    previous = None
    last_motion = started
    last_frame = None
    note_badge_visible = False
    music_offset = None

    def animate():
        nonlocal previous, last_motion, last_frame, note_badge_visible, music_offset
        now = time.monotonic()
        effect, step = features.tick(now)
        features.shell.tick(now)
        note_visible = features.desk.tick(features.shell.hidden)
        if features.shell.hidden:
            return GLib.SOURCE_CONTINUE
        offset = (36 if note_visible else 0) + (28 if badge.get_visible() else 0)
        if music_offset != offset:
            music_offset = offset
            Layer.set_margin(music_window, Layer.Edge.BOTTOM, margin + size + 8 + offset)
        if note_badge_visible != note_visible:
            note_badge_visible = note_visible
            Layer.set_margin(badge, Layer.Edge.BOTTOM, margin + size + 3 + (36 if note_visible else 0))
        if effect:
            key = effect, step
            if last_frame != key:
                height = jump(step/20) * size * .14 if effect == "focus" else 0
                pose = hops[int(height > size * .05)] if height > 1 and hops else idle[0]
                image.set_from_pixbuf(compose(GdkPixbuf, pose, size, effect, step/20, height))
                last_frame = key
            return GLib.SOURCE_CONTINUE
        point = cursor_position() if gazes and monitor is not None else None
        gaze = None
        if point is not None:
            if point != previous:
                last_motion, previous = now, point
            geom = monitor.get_geometry()
            center_x = (geom.x + geom.width - margin - size/2 if side == Layer.Edge.RIGHT
                        else geom.x + margin + size/2)
            center_y = geom.y + geom.height - margin - size/2
            if now - last_motion < 8:
                gaze = direction(point[0] - center_x, point[1] - center_y)
        fps = cfg.get("sprite_fps", 7)
        frame = int((now - started) * fps)
        if gaze is not None:
            key, pixels = ("gaze", gaze), gazes[gaze]
        elif sleeping and features.setting("sleep_idle"):
            n = breathe(now-started,len(sleeping))
            key, pixels = ("sleep", n), sleeping[n]
        else:
            if layout == "tardi-atlas":
                i = frame % (fps * 5 + len(idle))
                frame = i if i < len(idle) else 0
            else:
                frame %= len(idle)
            key, pixels = ("idle", frame), idle[frame]
        if key != last_frame:
            image.set_from_pixbuf(compose(GdkPixbuf, pixels, size))
            last_frame = key
        return GLib.SOURCE_CONTINUE

    button = Gtk.Button()
    button.get_style_context().add_class("pet")
    button.set_tooltip_text(title)
    button.get_accessible().set_name(f"Open {title}")
    button.set_size_request(size, size)
    button.add(image)
    def toggle(_):
        if menu.get_visible():
            menu.hide()
        else:
            status.set_text("")
            features.shell.close_music()
            menu.show_all()
    button.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
    button.connect("button-press-event", features.pet_press)
    button.connect("clicked", toggle)
    desk_state = Path(tempfile.mkdtemp(prefix="tardi-desk-test-")) / "desk.json" if test else STATE / "desk.json"
    features.desk = Desk(features, Gdk, panel, menu, button, envelope, desk_state)
    panel.reorder_child(features.settings, len(panel.get_children()) - 1)
    panel.reorder_child(status, len(panel.get_children()) - 1)
    pet.add(button)
    pet.show_all()
    GLib.timeout_add(50, animate)
    if test:
        assert Layer.get_layer(pet) == Layer.Layer.BOTTOM
        assert len(rows) == len(cfg.get("actions", []))
        assert [direction(*v) for v in [(0,-90),(90,0),(0,90),(-90,0),(0,0)]] == [0,4,8,12,None]
        if layout == "tardi-atlas":
            assert len(idle) == 6 and len(gazes) == 16
            assert len({bytes(p.get_pixels()) for p in idle}) > 1
            assert len({bytes(p.get_pixels()) for p in gazes}) > 1
        animate()
        button.clicked()
        assert menu.get_visible()
        features.switches["focus_timer"].set_active(True)
        features.switches["quick_notes"].set_active(True)
        features.switches["desk_tray"].set_active(True)
        features.switches["timed_notes"].set_active(True)
        features.switches["focus_animation"].set_active(True)
        features.switches["quiet_mode"].set_active(False)
        features.switches["petting"].set_active(True)
        features.on_save(None)
        assert features.focus.get_visible() and features.note.get_visible()
        assert features.desk.tray.get_visible() and features.desk.notes.get_visible()
        features.desk.state.update("notes", [{"id": "test", "text": "Test reminder", "due": 0}])
        menu.hide()
        animate()
        assert envelope.get_visible()
        features.desk.badge.clicked()
        assert not envelope.get_visible() and features.desk.notes.get_expanded() and menu.get_visible()
        features.desk.remove(None, features.desk.state.remove, "test")
        for key in ("now_playing", "tray_hide", "render_buddy"):
            features.switches[key].set_active(True)
        features.on_save(None)
        assert not features.shell.hide.get_sensitive()
        features.shell.set_ready(True)
        features.shell.hide.clicked()
        assert features.shell.hidden and not pet.get_visible()
        features.shell.set_ready(False)
        assert pet.get_visible() and not features.shell.hidden
        features.shell.apply_track({"name": "org.mpris.MediaPlayer2.Test", "title": "Local song",
                                    "artist": "Artist", "id": "test", "status": "Playing",
                                    "toggle": True, "next": False}, time.monotonic())
        features.shell.music.clicked()
        assert music_window.get_visible() and features.shell.play.get_label() == "Pause"
        assert not features.shell.skip.get_sensitive()
        features.shell.close_music()
        button.clicked()
        assert menu.get_visible()
        features.render.started("smoke", "Test routine")
        animate()
        assert features.render.box.get_visible() and "Test routine" in features.render.text.get_text()
        features.render.cancelled("smoke")
        features.start.clicked()
        animate()
        assert badge.get_visible()
        features.pause.clicked()
        assert features.timer.phase == "paused"
        features.pause.clicked()
        assert features.timer.phase == "running"
        features.timer.deadline = time.monotonic()
        animate()
        assert badge_text.get_text() == "Focus done" and last_frame[0] == "focus"
        features.cancel.clicked()
        from types import SimpleNamespace
        assert features.pet_press(button, SimpleNamespace(button=3))
        animate()
        assert last_frame[0] == "heart"
        features.switches["quiet_mode"].set_active(True)
        features.on_save(None)
        animate()
        assert last_frame[0] == "quiet"
        button.clicked()
        assert not menu.get_visible()

        # Inside controls keep the menu open; the desktop catcher closes it.
        button.clicked()
        sync_dismiss_surfaces()
        assert dismiss_surfaces and all(win.get_visible() and
            Layer.get_layer(win) == Layer.Layer.BACKGROUND for win in dismiss_surfaces.values())
        features.settings.set_expanded(True)
        assert menu.get_visible()
        outside = next(iter(dismiss_surfaces.values()))
        outside.emit("button-press-event", Gdk.Event.new(Gdk.EventType.BUTTON_PRESS))
        sync_dismiss_surfaces()
        assert not menu.get_visible() and not any(w.get_visible() for w in dismiss_surfaces.values())
        button.clicked()
        features.shell.music.clicked()
        sync_dismiss_surfaces()
        assert music_window.get_visible() and outside.get_visible()
        outside.emit("button-press-event", Gdk.Event.new(Gdk.EventType.BUTTON_PRESS))
        sync_dismiss_surfaces()
        assert not music_window.get_visible() and not outside.get_visible()
        GLib.timeout_add(200, lambda: (Gtk.main_quit(), False)[1])
    try:
        Gtk.main()
    finally:
        features.shell.close()
    if test:
        desk_state.unlink(missing_ok=True)
        desk_state.with_suffix(".json.lock").unlink(missing_ok=True)
        desk_state.parent.rmdir()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--show", action="store_true", help="Show the running pet again.")
    parser.add_argument("--smoke", action="store_true", help="Test the popup without running any shortcuts.")
    args = parser.parse_args()
    if args.show:
        try:
            from gi.repository import Gio, GLib
            show_running(Gio, GLib)
        except (ImportError, RuntimeError) as exc:
            parser.exit(1, f"Tardi Desk: {exc}\n")
        except Exception as exc:
            parser.exit(1, f"Tardi Desk: no running pet could be shown ({exc}).\n")
        sys.exit(0)
    try:
        path = (args.config or (USER_CONFIG if USER_CONFIG.is_file() else HERE / "config.example.json")).expanduser().resolve()
        cfg = read_config(path)
        for action in cfg.get("actions", []):
            action_args(action, path.parent)
        if args.check_config:
            print(f"Config OK: {len(cfg.get('actions', []))} shortcuts.")
        else:
            run(cfg, path.parent, args.smoke, path)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.exit(1, f"Tardi Desk: {exc}\n")
