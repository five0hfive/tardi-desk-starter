"""Desktop feature logic; D-Bus tests require dbus-run-session and PyGObject."""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest

from desktop import (APP_NAME, CONTROL_IFACE, CONTROL_PATH, CONTROL_XML, DBUS, MPRIS,
                     PLAYER_IFACE, PLAYER_PATH, WATCHER, WATCHER_PATH,
                     ShellFeatures, call, inspect_players,
                     pick_player, show_running, track_key)

try:
    from gi.repository import Gio, GLib
except ImportError:
    Gio = GLib = None


class DesktopTests(unittest.TestCase):
    def test_player_preference_and_track_changes(self):
        paused = {"name":"one","status":"Paused","id":"7","title":"One","artist":"Artist"}
        playing = {"name":"two","status":"Playing","id":"8","title":"Two","artist":"Artist"}
        self.assertEqual(pick_player([paused, playing], "one"), playing)
        self.assertEqual(pick_player([paused, dict(playing, status="Paused")], "two")["name"], "two")
        self.assertNotEqual(track_key(paused), track_key(playing))
        self.assertIsNone(track_key(dict(playing, title="")))

    def test_tray_loss_returns_a_hidden_pet(self):
        tray = ShellFeatures.__new__(ShellFeatures)
        tray.hidden, tray.tray_ready = False, False
        tray.item_id = None
        visibility = []
        tray.update_tray_button = lambda: None
        tray.close_music = lambda: None
        tray.show_pet = visibility.append
        tray.set_hidden(True)
        self.assertEqual(visibility, [])
        tray.set_ready(True)
        tray.set_hidden(True)
        tray.set_ready(False)
        self.assertEqual(visibility, [False, True])


@unittest.skipUnless(Gio and os.getenv("TARDI_TEST_DBUS") == "1", "Run on isolated D-Bus with PyGObject")
class BusTests(unittest.TestCase):
    def test_status_notifier_tray_activation_host_loss_and_disconnect(self):
        from desktop import ITEM, ITEM_PATH
        address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        host = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        host.set_exit_on_close(False)
        def close_host():
            if not host.is_closed():
                host.close_sync(None)
        self.addCleanup(close_host)
        call(host, Gio, DBUS, "/org/freedesktop/DBus", DBUS, "RequestName", GLib.Variant("(su)", (WATCHER, 4)))
        xml = f"""<node><interface name="{WATCHER}">
           <method name="RegisterStatusNotifierItem"><arg type="s" direction="in"/></method>
           <property name="IsStatusNotifierHostRegistered" type="b" access="read"/>
        </interface></node>"""
        registered = []
        def register(conn, sender, path, interface, method, params, invocation):
            registered.append((sender, params.unpack()[0]))
            invocation.return_value(GLib.Variant("()", ()))
        def get(conn, sender, path, interface, key):
            return GLib.Variant("b", True)
        host.register_object(WATCHER_PATH, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0], register, get, None)
        tray = ShellFeatures.__new__(ShellFeatures)
        tray.Gio, tray.GLib = Gio, GLib
        tray.hidden = tray.tray_ready = tray.watcher_present = tray.item_registered = False
        tray.tray_requested = True
        tray.watcher_id = tray.item_id = tray.tray_connection = tray.watcher_owner = None
        tray.generation = 0
        visibility = []
        tray.update_tray_button = tray.close_music = lambda: None
        tray.show_pet = visibility.append
        tray.start_tray()
        self.addCleanup(tray.stop_tray)
        context = GLib.MainContext.default()
        def spin(condition):
            deadline = time.monotonic() + 2
            while not condition() and time.monotonic() < deadline:
                while context.pending():
                    context.iteration(False)
                time.sleep(.002)
            self.assertTrue(condition())
        spin(lambda: tray.tray_ready)
        unique = tray.tray_connection.get_unique_name()
        self.assertIn((unique, ITEM_PATH), registered)
        host.call(unique, ITEM_PATH, ITEM, "Activate", GLib.Variant("(ii)", (0, 0)),
                  None, Gio.DBusCallFlags.NONE, 1000, None, None, None)
        spin(lambda: tray.hidden)
        self.assertEqual(visibility, [False])
        lost_owner, = call(host, Gio, DBUS, "/org/freedesktop/DBus", DBUS, "ReleaseName",
                           GLib.Variant("(s)", (WATCHER,))).unpack()
        self.assertEqual(lost_owner, 1)
        spin(lambda: not tray.hidden and not tray.tray_ready)
        self.assertEqual(visibility, [False, True])
        tray.stop_tray()
        is_present, = call(host, Gio, DBUS, "/org/freedesktop/DBus", DBUS, "NameHasOwner",
                           GLib.Variant("(s)", (unique,))).unpack()
        self.assertFalse(is_present)

    def test_mpris_metadata_and_show_recovery(self):
        address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        ready = threading.Event()
        stopped = threading.Event()
        captured = []
        player_name = MPRIS + "TardiTest"
        xml = f"""<node><interface name="{PLAYER_IFACE}">
          <property name="Metadata" type="a{{sv}}" access="read"/>
          <property name="PlaybackStatus" type="s" access="read"/>
          <property name="CanControl" type="b" access="read"/>
          <property name="CanPause" type="b" access="read"/>
          <property name="CanPlay" type="b" access="read"/>
          <property name="CanGoNext" type="b" access="read"/>
          </interface></node>"""

        def service():
            context = GLib.MainContext.new()
            context.push_thread_default()
            try:
                connection = Gio.DBusConnection.new_for_address_sync(address, (
                    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION),
                    None, None)
                for name in (APP_NAME, player_name):
                    call(connection, Gio, DBUS, "/org/freedesktop/DBus", DBUS, "RequestName",
                         GLib.Variant("(su)", (name, 4)))
                def show(conn, sender, path, interface, method, params, invocation):
                    captured.append(method)
                    invocation.return_value(GLib.Variant("()", ()))
                def get(conn, sender, path, interface, key):
                    if key == "Metadata":
                        return GLib.Variant("a{sv}", {"xesam:title":GLib.Variant("s", "Test song"),
                                                     "xesam:artist":GLib.Variant("as", ["Local artist"])})
                    if key == "PlaybackStatus":
                        return GLib.Variant("s", "Playing")
                    return GLib.Variant("b", True)
                connection.register_object(CONTROL_PATH, Gio.DBusNodeInfo.new_for_xml(CONTROL_XML).interfaces[0],
                                           show, None, None)
                connection.register_object(PLAYER_PATH, Gio.DBusNodeInfo.new_for_xml(xml).interfaces[0],
                                           None, get, None)
                ready.set()
                while not stopped.is_set():
                    while context.pending():
                        context.iteration(False)
                    time.sleep(.002)
                connection.close_sync(None)
            finally:
                context.pop_thread_default()
        thread = threading.Thread(target=service, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(stopped.set)
        self.assertTrue(ready.wait(2))
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        player = inspect_players(bus, Gio, GLib)
        self.assertEqual((player["name"], player["title"], player["artist"], player["toggle"], player["next"]),
                         (player_name, "Test song", "Local artist", True, True))
        show_running(Gio, GLib)
        output = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("tardi.py")), "--show"],
                                capture_output=True, timeout=3)
        self.assertEqual(output.returncode, 0, output.stderr.decode())
        self.assertEqual(captured, ["Show", "Show"])


if __name__ == "__main__":
    unittest.main()
