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

from routines import LABELS, STATE

HERE = Path(__file__).resolve().parent
USER_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "tardi-desk-starter/config.json"


def read_config(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("The config must be a JSON object.")
    actions = data.get("actions", [])
    if not isinstance(actions, list):
        raise ValueError("actions must be a list.")
    for action in actions:
        if not isinstance(action, dict) or not isinstance(action.get("label"), str) or not action["label"].strip():
            raise ValueError("Each action needs a non-empty label.")
        kinds = [k for k in ("open", "argv") if k in action]
        if len(kinds) != 1:
            raise ValueError("Each action must have exactly one of open or argv.")
        if "open" in action and (not isinstance(action["open"], str) or not action["open"].strip()):
            raise ValueError("open must be a non-empty URL or path.")
        if "argv" in action and (not isinstance(action["argv"], list) or not action["argv"]
                                 or not all(isinstance(s, str) and s for s in action["argv"])):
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
        if key in data and (not isinstance(data[key], str) or not data[key].strip()):
            raise ValueError(f"{key} must be non-empty text.")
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
        return float(point["x"]), float(point["y"])
    except (OSError, ValueError, TypeError, KeyError):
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

def run(cfg, base, test=False):
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell as Layer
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
    menu.add(panel)
    panel.pack_start(Gtk.Label(label=title, xalign=0), False, False, 0)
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
        row = Gtk.Button(label=action["label"])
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

        def run_routine(_, name):
            dialog = Gtk.MessageDialog(transient_for=menu, modal=True,
                                       buttons=Gtk.ButtonsType.CANCEL, text=LABELS[name])
            dialog.format_secondary_text("Running… No files will be deleted.")
            dialog.show_all()
            log = tempfile.TemporaryFile()
            try:
                child = subprocess.Popen([sys.executable, str(HERE / "routines.py"), name],
                                         stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as exc:
                log.close()
                dialog.format_secondary_text(str(exc))
                dialog.add_button("Close", Gtk.ResponseType.CLOSE)
                dialog.connect("response", lambda *args: dialog.destroy())
                return

            def refresh():
                if child.poll() is None:
                    return True
                log.seek(0)
                output = log.read(8192).decode(errors="replace").strip()
                log.close()
                dialog.format_secondary_text(output or "Finished.")
                dialog.add_button("Close", Gtk.ResponseType.CLOSE)
                if child.returncode == 0:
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
                elif not log.closed:
                    GLib.source_remove(watch)
                    log.close()
                if response == Gtk.ResponseType.APPLY:
                    report = STATE / f"{name}.txt"
                    if report.is_file():
                        subprocess.Popen(["xdg-open", str(report)], start_new_session=True)
                dialog.destroy()
            dialog.connect("response", done)

        for name in cfg.get("routines", list(LABELS)):
            row = Gtk.Button(label=LABELS[name])
            row.connect("clicked", run_routine, name)
            routine_box.pack_start(row, False, False, 0)
    panel.pack_start(status, False, False, 0)

    idle, gazes = load_sprite(cfg, base, size, GdkPixbuf)
    layout = cfg.get("sprite_layout", "static" if "sprite" in cfg else "tardi-atlas")
    image = Gtk.Image.new_from_pixbuf(idle[0])
    started = time.monotonic()
    previous = None
    last_motion = started
    last_frame = None

    def animate():
        nonlocal previous, last_motion, last_frame
        now = time.monotonic()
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
        else:
            if layout == "tardi-atlas":
                i = frame % (fps * 5 + len(idle))
                frame = i if i < len(idle) else 0
            else:
                frame %= len(idle)
            key, pixels = ("idle", frame), idle[frame]
        if key != last_frame:
            image.set_from_pixbuf(pixels)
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
            menu.show_all()
    button.connect("clicked", toggle)
    pet.add(button)
    pet.show_all()
    if len(idle) > 1 or gazes:
        GLib.timeout_add(max(30, 1000 // cfg.get("sprite_fps", 7)), animate)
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
        button.clicked()
        assert not menu.get_visible()
        GLib.timeout_add(200, lambda: (Gtk.main_quit(), False)[1])
    Gtk.main()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="Test the popup without running any shortcuts.")
    args = parser.parse_args()
    path = (args.config or (USER_CONFIG if USER_CONFIG.is_file() else HERE / "config.example.json")).expanduser().resolve()
    try:
        cfg = read_config(path)
        for action in cfg.get("actions", []):
            action_args(action, path.parent)
        if args.check_config:
            print(f"Config OK: {len(cfg.get('actions', []))} shortcuts.")
        else:
            run(cfg, path.parent, args.smoke)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        parser.exit(1, f"Tardi Desk: {exc}\n")
