# QubesOS Helper

A dom0 GUI for the everyday qube-management tasks that don't already have a
convenient built-in Qubes interface.

## Warning

Personal tool, built for a specific dom0 setup. Read the code before you run
it as root in your admin domain. Not affiliated with the Qubes OS Project.

## What it does

QubesOS Helper is a single PyQt6 application that runs in dom0 and wraps a
handful of `qvm-*`/`qubesctl` workflows that are either tedious on the
command line or don't have a native GUI at all:

- **File Transfer** - copy files/folders between dom0 and a qube in either
  direction, including a remote file/folder browser for picking a path
  inside a qube. Also a screenshot shortcut (region or a single window,
  via `xdotool`) straight into the dom0 -> Qube source field - the
  resulting PNG is verified metadata-free before it's ever offered for
  sending.
- **Text / Clipboard** - send or fetch plain text between dom0 and a qube
  via Qubes' own global clipboard (the same buffer Ctrl+Shift+C/V use).
- **Salt Formulas** - install Salt states without memorizing `qubesctl`
  incantations, including formulas you didn't write yourself. See below.
- **Overview** - every qube at a glance: template, netvm, memory, label
  color, running state, per-template disk usage, plus
  start/restart/shutdown/terminal/remove actions on the selected row.
- **Software Inventory** - list installed packages or search available ones
  in dom0 or any qube, install/uninstall by clicking results, plus a
  one-click "common extras" section for what a fresh minimal template
  usually lacks (passwordless sudo, audio, USB passthrough, file manager,
  browser, terminal, text editor, password manager).
- **Create Qube** - optionally clone a template first, create an AppVM from
  it, pick a storage pool, and choose which of the template's installed
  apps show up in its menu.
- **Encrypted Pools** - two related storage-pool features, nested under one
  tab. **LUKS Pool** - a passphrase-protected LUKS+LVM-thin pool for
  sensitive qubes, meant to persist: create it, open it when you need it
  (passphrase prompt), close it when you're done - closing wipes the key
  from kernel memory and hides the qubes inside from menus and Qube Manager
  until you open it again. **Ephemeral Pool** - the opposite: no passphrase,
  no persistence by design. A fresh encrypted pool with a random key is
  created on every boot and destroyed on every shutdown, automatically, via
  a systemd service - for disposable-VM templates that should never leave
  anything behind.
- **Backup** - thin wrapper around `qvm-backup`, included mainly for
  convenience alongside everything else - Qubes' own Qube Manager and
  backup GUI already cover this natively.

## Installation

Only ever runs in dom0 - uses `qvm-run`/`qvm-copy-to-vm`/`qubesctl`, which
don't exist anywhere else. dom0 has no direct network access, and a qube
can't push files into dom0 on its own either - every transfer into dom0
has to be pulled from dom0's own side. PyQt6 is already a standard part
of dom0 on current Qubes OS, since the native Qube Manager and tray
tools (`qui-domains`, `qui-devices`, ...) are built on it themselves.
Pillow (used for metadata-free screenshot saving) is often present too,
but not guaranteed - `pip install --user Pillow` if `python3 -m qubes_helper`
complains about it missing. The "Screenshot (window)" capture mode
additionally needs `xdotool`; without it, "Screenshot (region)" still
works fine on its own.

1. Clone the repo into some regular (networked) qube first:
   ```sh
   git clone https://github.com/Gizooyx/qubes-os-helper.git
   ```
2. From a **dom0 terminal**, pull the folder over (replace `<source-qube>`
   with whichever qube you cloned it into):
   ```sh
   qvm-run --pass-io <source-qube> 'tar czf - -C /home/user qubes-os-helper' | tar xzf - -C ~/
   ```
3. Run it, from wherever it landed in dom0 - either form works:
   ```sh
   cd ~/qubes-os-helper
   python3 qubes_helper.py
   python3 -m qubes_helper
   ```

### Desktop menu entry

```sh
mkdir -p ~/.local/share/applications
cat > ~/.local/share/applications/qubes-helper.desktop << 'EOF'
[Desktop Entry]
Type=Application
Name=QubesOS Helper
Comment=File transfer, clipboard, Salt formulas, overview, software inventory, qube creation, encrypted pool and backup
Exec=python3 -m qubes_helper
Path=/path/to/qubes-os-helper
Icon=preferences-system
Terminal=false
Categories=System;
StartupNotify=true
EOF
```

Adjust `Path=` to wherever you cloned/copied this project.

## Salt Formulas

Point the Salt Formulas tab at a folder of Salt states - either already on
this machine or fetched from a qube - and it copies them into `/srv/salt`,
then lets you test (dry run) and install through `qubesctl` without typing
the commands by hand. Every real install shows a dialog with the exact
commands and the actual `.sls` source first, so nothing runs as root
without a look.

A formula is recognized one of two ways:

- The simple case: a folder with a `clone.top`/`repo.top`/`create.top`
  triplet, applied to `template-<name>` in that order. No configuration
  needed.
- Anything else - including a formula you didn't write yourself - needs a
  `qubes-helper.json` manifest at the top of its folder:

  ```json
  {
    "steps": [
      { "state": "myformula.clone",  "target": "dom0" },
      { "state": "myformula.repo",   "target": "template" },
      { "state": "myformula.create", "target": "dom0" }
    ]
  }
  ```

  `steps` runs in the order given. `target` is `dom0`, `template`
  (shorthand for this formula's own `template-<name>`), or the name of a
  qube an earlier step already created. Every `state` must start with the
  formula's own folder name - the tool refuses anything else outright, so
  a manifest can't be used to point at some unrelated state elsewhere on
  the system.

## Project layout

```
qubes_helper/
├── core.py                # pure logic, zero Qt dependency
├── icons.py                # Qt icon/status-dot helpers
├── widgets.py               # shared building blocks (CommandRunner, LogView, ...)
├── dialogs.py                # standalone modal dialogs
├── main_window.py             # wires all tabs together
├── app.py                      # entry point
├── __init__.py                  # package marker
├── __main__.py                   # `python -m qubes_helper` entry point
├── ephemeralpool_boot.py          # systemd boot/shutdown script for Ephemeral Pool
└── tabs/                           # one module per tab
```
<img width="898" height="890" alt="file" src="https://github.com/user-attachments/assets/3ddbb511-fe3d-4f7a-97c2-80c73a59978d" />
<img width="892" height="890" alt="text" src="https://github.com/user-attachments/assets/5b14f5cd-889b-4bcb-aa60-02642c30893e" />
<img width="892" height="890" alt="salt" src="https://github.com/user-attachments/assets/5e1628f1-3f04-43d3-931d-534bf7452750" />
<img width="892" height="890" alt="soft" src="https://github.com/user-attachments/assets/4cbdaa9d-6c31-41d8-9a52-8056381ec360" />
<img width="898" height="890" alt="luks" src="https://github.com/user-attachments/assets/7f2903e7-9b53-4473-bc26-53865e0a2b4b" />


## License

GPL-3.0-or-later, see [LICENSE](LICENSE).

## If you find this useful, please support

**BTC:** `bc1qgaaqd2qcezu69d5carhq9x0vyhgtgc0g5xqcxy`

**XMR:** `472c2Um1313hy1aXfTmVHdDMTjDfqae1J1LwhoU9S2bXBgrFVvYndwpFQVtSMrCBNBADNftKcSVKePXQmPED41oKUuwXq2A`
