# Tardi Desk Starter

A small, editable desktop pet that opens a shortcut menu. It sits at the bottom of the desktop layer, behind normal windows. The starter has the animated Tardi mascot and **no personal shortcuts** and three optional local routines. It does not collect data, use the network on its own, or start automatically.

## Run it

Requires Python 3, GTK 3, PyGObject, gtk-layer-shell and a Wayland compositor with layer-shell support, such as Hyprland. On Arch, the relevant packages are `python`, `python-gobject`, `gtk3`, `gtk-layer-shell` and `xdg-utils`. It does not work on X11.

1. Extract the release ZIP, or clone this repository.
2. Open a terminal in the folder containing `tardi.py`.
3. Run `/usr/bin/python3 tardi.py`. Click the pet to open or close the menu. Escape also closes the menu when it has focus.

## Make it yours

Copy `config.example.json` to `config.json`, edit it, and run `/usr/bin/python3 tardi.py --config config.json`. Alternatively, put that file in `~/.config/tardi-desk-starter/` to load it automatically. Set `title`, `side` (`left` or `right`), `margin` or `size`. Add a `sprite` field pointing to a PNG or SVG to replace Tardi with a static image (set `"sprite_layout": "static"` if you had specified a layout). The original placeholder is still included as `placeholder.svg`. Relative paths are resolved next to your config.

The bundled Tardi has a six-frame idle animation. On Hyprland, he also looks toward the pointer using the local compositor socket; coordinates are not stored or transmitted. Other supported Wayland compositors get the idle animation without pointer gaze. For your own animation, set `"sprite_layout": "strip"` and point `sprite` to a PNG with equal-sized frames arranged left to right. Set `sprite_frames` and optionally `sprite_fps`. For an atlas with the exact same layout as the included Tardi artwork, use `"sprite_layout": "tardi-atlas"`.

Add any of these to the `actions` list, separated by commas:

```json
[
  { "label": "Documents", "open": "~/Documents" },
  { "label": "KDE website", "open": "https://kde.org/" },
  { "label": "Open Dolphin", "argv": ["dolphin"] }
]
```

For `argv` arguments, use literal values or absolute paths: no shell or tilde expansion is applied. Only add commands you trust. To validate a config without launching the desktop UI, add `--check-config`.

Once you like it, you can optionally add an `exec-once` command for it to your Hyprland config using the absolute paths to the script and config. Nothing installs system-wide; to remove it, stop the process, remove any startup line you added, and delete your copy.

## Default routines

- **Run Clutter Check** flags top-level Downloads files at least 1 GB, and old installer files. It never deletes anything.
- **Deep Malware Scan** runs the system's ClamAV against readable files in your home folder on the same filesystem. Install ClamAV and keep its definitions current separately. Nothing is downloaded by the tool, quarantined or removed. This is not a whole-machine or memory scan, and engine limits may skip files.
- **What Ate My SSD?** compares the top-level folders under your home directory on the same filesystem, using GNU `du`. The first run saves a baseline. Later runs report changes. It never changes or deletes what it measures.

Reports stay in your local state folder, usually `~/.local/state/tardi-desk-starter/`. To hide any built-in routine, remove its name from the config's `routines` list, or use `[]` to hide the whole section. No distro-specific package-update commands are included.

This starter is intentionally simpler than the original. It does not include personal notes, shortcuts, or desktop-specific maintenance hooks.
