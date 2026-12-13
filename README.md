# Tardi Desk Starter

An animated desktop pet with a configurable shortcut menu and three built-in local routines. Tardi sits behind normal windows, in either bottom corner.

## Run it

Requires Python 3, GTK 3, PyGObject, gtk-layer-shell and a Wayland compositor with layer-shell support, such as Hyprland. On Arch, the relevant packages are `python`, `python-gobject`, `gtk3`, `gtk-layer-shell` and `xdg-utils`. It does not work on X11.

1. Extract the release ZIP, or clone this repository.
2. Open a terminal in the folder containing `tardi.py`.
3. Run `/usr/bin/python3 tardi.py`. Click the pet to open or close the menu. Click the bare desktop outside it or press Escape while it has focus to dismiss it. Scroll the menu if it is taller than the available space.

## Make it yours

Copy `config.example.json` to `config.json`, edit it, and run `/usr/bin/python3 tardi.py --config config.json`. Alternatively, put that file in `~/.config/tardi-desk-starter/` to load it automatically. Set `title`, `side` (`left` or `right`), `margin` or `size`. Add a `sprite` field pointing to a PNG or SVG to replace Tardi with a static image (set `"sprite_layout": "static"` if you had specified a layout). The original placeholder is still included as `placeholder.svg`. Relative paths are resolved next to your config.

The bundled Tardi has a six-frame idle animation. On Hyprland, his eyes follow the pointer using the local compositor socket, but he stays in his configured corner. Pointer coordinates are not stored or transmitted. Other supported Wayland compositors get the idle animation without pointer gaze. For your own animation, set `"sprite_layout": "strip"` and point `sprite` to a PNG with equal-sized frames arranged left to right. Set `sprite_frames` and optionally `sprite_fps`. For an atlas with the exact same layout as the included Tardi artwork, use `"sprite_layout": "tardi-atlas"`.

Add any of these to the `actions` list, separated by commas:

```json
[
  { "label": "Documents", "open": "~/Documents" },
  { "label": "KDE website", "open": "https://kde.org/" },
  { "label": "Open Dolphin", "argv": ["dolphin"] }
]
```

For `argv` arguments, use literal values or absolute paths: no shell or tilde expansion is applied. Only add commands you trust. To validate a config without launching the desktop UI, add `--check-config`.

To launch Tardi at login on Hyprland, add an `exec-once` entry using the absolute paths to the script and config. To uninstall, stop Tardi, remove that entry if you added it, and delete the extracted folder.

## Default routines

- **Run Clutter Check** flags top-level Downloads files at least 1 GB, and old installer files. It never deletes anything.
- **Deep Malware Scan** runs the system's ClamAV against readable files in your home folder on the same filesystem. Install ClamAV and keep its definitions current separately. Nothing is downloaded by the tool, quarantined or removed. This is not a whole-machine or memory scan, and engine limits may skip files.
- **What Ate My SSD?** compares the top-level folders under your home directory on the same filesystem, using GNU `du`. The first run saves a baseline. Later runs report changes. It never changes or deletes what it measures.

Reports stay in your local state folder, usually `~/.local/state/tardi-desk-starter/`. To hide any built-in routine, remove its name from the config's `routines` list, or use `[]` to hide the whole section.

## Settings

Open **Settings** from Tardi’s menu and expand one group at a time:

- **Pet:** Toggle the sleeping idle animation, right-click hearts, or quiet mode. Quiet mode keeps the sprite still and turns off gaze and celebrations without stopping a running timer. The sleeping pose is available for the built-in Tardi atlas.
- **Focus:** Enable the focus timer, set the default length, and choose whether Tardi celebrates when it ends. Start, pause, resume, and cancel from the Focus Timer menu.
- **Desk:** Enable Desk Tray to pin local files.
- **Notes:** Enable Quick Note or timed notes, and choose a folder for Quick Note. Notes append to `Tardi-notes.md`. Leave the folder blank to use Tardi’s local state directory, or choose a folder in an Obsidian vault.

Select **Save** to apply changes. Sleeping idle, Focus Timer, Quick Note, Desk Tray, and timed notes are off by default. Settings saves to the config passed with `--config`, or to `~/.config/tardi-desk-starter/config.json` when using the example. Custom sprites and shortcuts are still configured in JSON.

## Desk Tray and timed notes

Drag a file onto Tardi to pin it. **Desk Tray** lists the pinned files.
**Open** opens the original with its default app. **Unpin** removes only
the shortcut; it does not move or delete the file.

In **Leave Myself a Note**, enter your note and a local date and time, then
select **Set note**. When the time arrives, an envelope appears above Tardi.
Select the envelope to show the note, then **Dismiss** to remove it. There
is no sound or desktop notification. If Tardi was closed, any overdue notes
appear when it starts again. Pending reminders can be canceled from the
same menu.

Pins and timed notes live in `desk.json` in Tardi’s local state directory.
Disabling either feature hides it without clearing its stored data.

## Now Playing and desktop tray

Both are optional. Open **Settings**, expand a group, and select **Save**.

- **Music:** **Now Playing** lists the current track from a local MPRIS
  player. Use **Play** / **Pause** or **Next** if the player exposes those
  controls. **Show track changes** briefly opens the bubble for about five
  seconds. There is no media-service login, subscription or internet
  requirement added by Tardi. A local player must provide MPRIS.
- **Desktop tray:** **Tray hide/show** adds a tray icon when a desktop
  StatusNotifier host is available. Click **Hide Tardi** or activate the tray
  icon to hide the widget; activate the icon again to bring it back. Focus
  timers and timed notes keep running. If the host disappears, Tardi comes
  back automatically. You can also run `python3 tardi.py --show` in the
  same desktop session. Tardi stays visible on launch and cannot be hidden
  through this feature when it cannot verify a working tray host.

### Render Buddy

Enable **Render Buddy** in Settings to show a status panel for routines
launched from Tardi. When the routine doesn't report
measurable progress, the **Render Buddy** section shows a spinner rather
than a percentage. It shows the outcome when the run ends and offers
**Open result** if it produced a new, verified local report. This does not
watch other apps or system processes.
