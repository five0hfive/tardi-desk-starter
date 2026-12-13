"""Local MPRIS controls and a StatusNotifier tray icon."""
from concurrent.futures import ThreadPoolExecutor
import time

APP_NAME = "io.github.TardiDesk.Starter"
CONTROL_PATH = "/io/github/TardiDesk/Starter"
CONTROL_IFACE = APP_NAME + ".Control"
DBUS = "org.freedesktop.DBus"
MPRIS = "org.mpris.MediaPlayer2."
PLAYER_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = MPRIS + "Player"
PROPERTIES = DBUS + ".Properties"
WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
ITEM_PATH = "/StatusNotifierItem"

def pick_player(players, current=None):
    if not players:
        return None
    return min(players, key=lambda p: (p["status"] != "Playing", p["name"] != current, p["name"]))


def track_key(track):
    return (track["name"], track["id"], track["title"], track["artist"]) if track and track["title"] else None


def call(connection, Gio, destination, path, interface, method, params=None, timeout=220):
    return connection.call_sync(destination, path, interface, method, params, None,
                                Gio.DBusCallFlags.NO_AUTO_START, timeout, None)


def inspect_players(connection, Gio, GLib, current=None):
    reply = call(connection, Gio, DBUS, "/org/freedesktop/DBus", DBUS, "ListNames").unpack()
    names = reply[0] if isinstance(reply, tuple) and len(reply) == 1 else None
    if not isinstance(names, (list, tuple)):
        return None
    found = []
    for name in sorted(n for n in names if isinstance(n, str) and n.startswith(MPRIS)):
        try:
            reply = call(connection, Gio, name, PLAYER_PATH, PROPERTIES, "GetAll",
                         GLib.Variant("(s)", (PLAYER_IFACE,))).unpack()
        except GLib.Error:
            continue
        if not isinstance(reply, tuple) or len(reply) != 1 or not isinstance(reply[0], dict):
            continue
        values = reply[0]
        metadata = values.get("Metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        artists = metadata.get("xesam:artist")
        artist = ", ".join(a for a in artists if isinstance(a, str)) if isinstance(artists, (list, tuple)) else ""
        def string(key):
            value = metadata.get(key)
            return value if isinstance(value, str) else ""
        found.append({"name": name, "id": string("mpris:trackid"),
                      "status": (values.get("PlaybackStatus")
                                 if isinstance(values.get("PlaybackStatus"), str) else ""),
                      "title": string("xesam:title"), "artist": artist,
                      "toggle": values.get("CanControl") is True and (
                          values.get("CanPause") if values.get("PlaybackStatus") == "Playing" else values.get("CanPlay")) is True,
                      "next": values.get("CanControl") is True and values.get("CanGoNext") is True})
    return pick_player(found, current)


ITEM_XML = f"""<node><interface name='{ITEM}'>
<property name='Category' type='s' access='read'/><property name='Id' type='s' access='read'/>
<property name='Title' type='s' access='read'/><property name='Status' type='s' access='read'/>
<property name='WindowId' type='i' access='read'/><property name='IconName' type='s' access='read'/>
<property name='IconPixmap' type='a(iiay)' access='read'/><property name='IconThemePath' type='s' access='read'/>
<property name='OverlayIconName' type='s' access='read'/><property name='OverlayIconPixmap' type='a(iiay)' access='read'/>
<property name='AttentionIconName' type='s' access='read'/><property name='AttentionIconPixmap' type='a(iiay)' access='read'/>
<property name='AttentionMovieName' type='s' access='read'/>
<property name='ToolTip' type='(sa(iiay)ss)' access='read'/>
<property name='ItemIsMenu' type='b' access='read'/><property name='Menu' type='o' access='read'/>
<signal name='NewToolTip'/><method name='Activate'><arg type='i' direction='in'/><arg type='i' direction='in'/></method>
<method name='SecondaryActivate'><arg type='i' direction='in'/><arg type='i' direction='in'/></method>
<method name='ContextMenu'><arg type='i' direction='in'/><arg type='i' direction='in'/></method>
<method name='Scroll'><arg type='i' direction='in'/><arg type='s' direction='in'/></method>
</interface></node>"""
CONTROL_XML = f"""<node><interface name='{CONTROL_IFACE}'><method name='Show'/></interface></node>"""


def show_running(Gio, GLib):
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    call(connection, Gio, APP_NAME, CONTROL_PATH, CONTROL_IFACE, "Show", timeout=1000)


class ShellFeatures:
    def __init__(self, features, Gio, GLib, panel, music_window, show_pet, test=False):
        self.features, self.G, self.Gio, self.GLib = features, features.G, Gio, GLib
        self.music_window, self.show_pet = music_window, show_pet
        self.tray_requested = self.tray_ready = self.hidden = False
        self.watcher_present = self.item_registered = False
        self.generation = 0
        self.watcher_id = self.item_id = None
        self.tray_connection = self.watcher_owner = None
        self.watcher_next = 0
        self.music_pinned = False
        self.music_until = 0
        self.current = None
        self.last_track = None
        self.music_next = 0
        self.music_work = None
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tardi-desktop")
        self.test = test
        G = self.G
        self.music = G.Button(label="Now Playing")
        self.music.connect("clicked", self.open_music)
        self.hide = G.Button(label="Hide Tardi")
        self.hide.connect("clicked", self.hide_clicked)
        panel.pack_start(self.music, False, False, 0)
        panel.pack_start(self.hide, False, False, 0)

        box = G.Box(orientation=G.Orientation.VERTICAL, spacing=4)
        box.get_style_context().add_class("tardi-panel")
        music_window.add(box)
        top = G.Box(spacing=8)
        box.pack_start(top, False, False, 0)
        top.pack_start(G.Label(label="Now Playing", xalign=0), True, True, 0)
        button = G.Button(label="×")
        button.get_accessible().set_name("Close Now Playing")
        button.connect("clicked", self.close_music)
        top.pack_start(button, False, False, 0)
        self.title = G.Label(label="No local player", xalign=0, wrap=True, max_width_chars=32)
        self.artist = G.Label(xalign=0, wrap=True, max_width_chars=32)
        box.pack_start(self.title, False, False, 0)
        box.pack_start(self.artist, False, False, 0)
        row = G.Box(spacing=5)
        self.play = G.Button(label="Play")
        self.skip = G.Button(label="Next")
        for button, method in ((self.play, "PlayPause"), (self.skip, "Next")):
            button.set_sensitive(False)
            button.connect("clicked", self.control, method)
            row.pack_start(button, True, True, 0)
        box.pack_start(row, False, False, 0)
        self.connection = None
        self.control_ready = False
        try:
            if not test:
                self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                self.setup_control()
        except GLib.Error:
            pass
        self.sync()

    def setup_control(self):
        G, L = self.Gio, self.GLib
        result, = call(self.connection, G, DBUS, "/org/freedesktop/DBus", DBUS, "RequestName",
                       L.Variant("(su)", (APP_NAME, 4))).unpack()
        if result == 1:
            node = G.DBusNodeInfo.new_for_xml(CONTROL_XML)
            self.control_ready = bool(self.connection.register_object(
                CONTROL_PATH, node.interfaces[0], self.control_called, None, None))

    def control_called(self, conn, sender, path, iface, method, args, invocation):
        self.set_hidden(False)
        invocation.return_value(self.GLib.Variant("()", ()))

    def sync(self):
        for widget, enabled in ((self.music, self.features.setting("now_playing")),
                                (self.hide, self.features.setting("tray_hide"))):
            widget.set_no_show_all(not enabled)
            widget.show() if enabled else widget.hide()
        if not self.features.setting("now_playing"):
            self.close_music()
            self.last_track = self.current = None
        enabled = self.features.setting("tray_hide")
        if enabled != self.tray_requested:
            self.tray_requested = enabled
            if enabled and self.connection and self.control_ready and not self.test:
                self.start_tray()
            elif not enabled:
                self.stop_tray()
        self.update_tray_button()

    def update_tray_button(self):
        self.hide.set_sensitive(self.tray_ready)
        self.hide.set_tooltip_text(None if self.tray_ready else "A desktop tray host is required.")

    def start_tray(self):
        G = self.Gio
        try:
            # SNI registration lives as long as its bus sender. A dedicated
            # connection lets us withdraw the icon without losing --show/MPRIS.
            address = G.dbus_address_get_for_bus_sync(G.BusType.SESSION, None)
            flags = G.DBusConnectionFlags.AUTHENTICATION_CLIENT | G.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
            self.tray_connection = G.DBusConnection.new_for_address_sync(address, flags, None, None)
            self.tray_connection.set_exit_on_close(False)
            node = G.DBusNodeInfo.new_for_xml(ITEM_XML)
            self.item_id = self.tray_connection.register_object(
                ITEM_PATH, node.interfaces[0], self.item_called, self.item_property, None)
            if not self.item_id:
                self.stop_tray()
                return
            self.watcher_id = G.bus_watch_name_on_connection(
                self.tray_connection, WATCHER, G.BusNameWatcherFlags.NONE, self.watcher_arrived, self.watcher_left)
        except self.GLib.Error:
            self.stop_tray()

    def stop_tray(self):
        self.generation += 1
        self.set_ready(False)
        self.watcher_present = self.item_registered = False
        self.watcher_owner = None
        if self.watcher_id:
            self.Gio.bus_unwatch_name(self.watcher_id)
            self.watcher_id = None
        if self.tray_connection:
            if self.item_id:
                self.tray_connection.unregister_object(self.item_id)
                self.item_id = None
            try:
                self.tray_connection.close_sync(None)
            except self.GLib.Error:
                pass
            self.tray_connection = None

    def watcher_arrived(self, connection, name, owner):
        if not self.tray_requested or connection != self.tray_connection:
            return
        self.watcher_present = True
        self.watcher_owner = owner
        self.item_registered = False
        self.generation += 1
        self.register_item(time.monotonic())

    def register_item(self, now):
        L, G = self.GLib, self.Gio
        self.watcher_next = now + 5
        self.tray_connection.call(self.watcher_owner, WATCHER_PATH, WATCHER, "RegisterStatusNotifierItem",
                                  L.Variant("(s)", (ITEM_PATH,)), None, G.DBusCallFlags.NO_AUTO_START,
                                  1000, None, self.registered, self.generation)

    def watcher_left(self, connection, name):
        if connection != self.tray_connection:
            return
        self.watcher_present = self.item_registered = False
        self.watcher_owner = None
        self.generation += 1
        self.set_ready(False)

    def registered(self, connection, result, generation):
        if generation != self.generation:
            return
        try:
            connection.call_finish(result)
        except self.GLib.Error:
            self.set_ready(False)
            return
        self.item_registered = True
        self.watcher_next = time.monotonic() + 1
        self.check_host(generation)

    def check_host(self, generation):
        L, G = self.GLib, self.Gio
        self.tray_connection.call(self.watcher_owner, WATCHER_PATH, PROPERTIES, "Get",
                             L.Variant("(ss)", (WATCHER, "IsStatusNotifierHostRegistered")), None,
                             G.DBusCallFlags.NO_AUTO_START, 750, None, self.host_result, generation)

    def host_result(self, connection, result, generation):
        if generation != self.generation:
            return
        try:
            state, = connection.call_finish(result).unpack()
        except (self.GLib.Error, ValueError, TypeError):
            state = False
        self.set_ready(state is True)

    def set_ready(self, state):
        self.tray_ready = state
        self.update_tray_button()
        if not state and self.hidden:
            self.set_hidden(False)

    def item_called(self, conn, sender, path, iface, method, args, invocation):
        if method in ("Activate", "SecondaryActivate"):
            self.set_hidden(not self.hidden)
        invocation.return_value(self.GLib.Variant("()", ()))

    def item_property(self, conn, sender, path, iface, prop):
        title = "Show Tardi" if self.hidden else "Hide Tardi"
        typ, value = {
            "Category": ("s", "ApplicationStatus"), "Id": ("s", "tardi-desk-starter"),
            "Title": ("s", "Tardi Desk"), "Status": ("s", "Active"),
            "WindowId": ("i", 0), "IconName": ("s", "face-smile"),
            "IconPixmap": ("a(iiay)", []), "IconThemePath": ("s", ""),
            "OverlayIconName": ("s", ""), "OverlayIconPixmap": ("a(iiay)", []),
            "AttentionIconName": ("s", ""), "AttentionIconPixmap": ("a(iiay)", []),
            "AttentionMovieName": ("s", ""), "ToolTip": ("(sa(iiay)ss)", ("face-smile", [], title, "")),
            "ItemIsMenu": ("b", False), "Menu": ("o", "/NO_DBUSMENU"),
        }[prop]
        return self.GLib.Variant(typ, value)

    def hide_clicked(self, _):
        self.set_hidden(True)

    def set_hidden(self, value):
        if value == self.hidden or (value and not self.tray_ready):
            return
        self.hidden = value
        self.close_music()
        self.show_pet(not value)
        if self.item_id:
            try:
                self.tray_connection.emit_signal(None, ITEM_PATH, ITEM, "NewToolTip", None)
            except self.GLib.Error:
                pass

    def open_music(self, _):
        self.music_pinned = True
        self.music_next = 0
        self.features.panel_window.hide()
        self.music_window.show_all()

    def close_music(self, _=None):
        self.music_pinned, self.music_until = False, 0
        self.music_window.hide()

    def control(self, _, method):
        track = self.current
        if track and self.connection and track["name"].startswith(MPRIS):
            if method == "PlayPause":
                if not track["toggle"]:
                    return
                # Match the displayed action even when another app changed
                # playback before the next MPRIS poll.
                method = "Pause" if track["status"] == "Playing" else "Play"
            elif not track["next"]:
                return
            self.pool.submit(call, self.connection, self.Gio, track["name"], PLAYER_PATH, PLAYER_IFACE, method)

    def apply_track(self, track, now):
        key = track_key(track)
        previous = self.last_track
        self.last_track, self.current = key, track
        if (key and key != previous and track["status"] == "Playing"
                and self.features.setting("show_track_changes") and not self.hidden):
            self.music_until = now + 5
        self.title.set_text((track["title"] or "Unknown track") if track else "No local player")
        self.artist.set_text(track["artist"] if track else "")
        self.play.set_label("Pause" if track and track["status"] == "Playing" else "Play")
        self.play.set_sensitive(bool(track and track["toggle"]))
        self.skip.set_sensitive(bool(track and track["next"]))

    def tick(self, now):
        if self.watcher_present and self.tray_requested and now >= self.watcher_next:
            if self.item_registered:
                self.watcher_next = now + 2
                self.check_host(self.generation)
            else:
                self.register_item(now)
        if self.music_work and self.music_work.done():
            try:
                track = self.music_work.result()
            except self.GLib.Error:
                track = None
            self.music_work = None
            if self.features.setting("now_playing"):
                self.apply_track(track, now)
        if (self.connection and self.features.setting("now_playing") and not self.music_work
                and now >= self.music_next):
            self.music_next = now + 1.5
            self.music_work = self.pool.submit(inspect_players, self.connection, self.Gio, self.GLib,
                                               self.current and self.current["name"])
        show = not self.hidden and not self.features.panel_window.get_visible() and (self.music_pinned or now < self.music_until)
        if show and not self.music_window.get_visible():
            self.music_window.show_all()
        elif not show and self.music_window.get_visible():
            self.music_window.hide()

    def close(self):
        # The pet may already have been destroyed by the time Gtk.main returns.
        self.hidden = False
        self.stop_tray()
        self.pool.shutdown(wait=False, cancel_futures=True)
