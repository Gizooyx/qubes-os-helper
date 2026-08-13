# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone entry point for the ephemeral-pool systemd service - not
imported by the GUI, and not a GUI module itself (no PyQt6 import here;
CommandRunner is a Qt-async wrapper that needs a running Qt event loop,
which doesn't exist when systemd invokes this directly).

Run as `python3 -m qubes_helper.ephemeralpool_boot create` (systemd
ExecStart) or `... destroy` (ExecStop). Reuses qubes_helper.core's
script-generation functions so the boot-time logic and the GUI tab's
buttons can never drift apart - no separate/duplicated LUKS/LVM logic
here.

`create` starts with a best-effort destroy pass (cleans up a pool left
over from an unclean previous shutdown) before creating the fresh one -
unlike the community guide this was adapted from, which hides that step
behind `ExecStartPre=-...` (the leading '-' swallows its result), this
runs as a plain, checked step in this same script, visible either way in
`journalctl -u qubes-helper-ephemeral-pool.service`.
"""
import subprocess
import sys

from qubes_helper import core


def _run(script):
    result = subprocess.run(["bash", "-c", script])
    return result.returncode


def destroy():
    members = core.qubes_in_pool(core.EPHEMERALPOOL_NAME)
    return _run(core.build_ephemeralpool_destroy_script(members))


def create_and_clone(pool_size_gb=None):
    if pool_size_gb is None:
        pool_size_gb = core.get_ephemeralpool_size_gb()

    print("[*] Pre-cleanup of any stale pool from an unclean previous shutdown...")
    destroy()  # best-effort - a fresh boot has nothing to clean up, that's fine

    print("[*] Creating pool...")
    rc = _run(core.build_ephemeralpool_create_script(pool_size_gb))
    if rc != 0:
        print("[!] Pool creation failed, aborting", file=sys.stderr)
        return rc

    selected = core.list_ephemeralpool_selected_templates()
    if not selected:
        print("[*] No templates marked ephemeral-pool-selected - pool created empty")
        return 0

    pairs = [(name, core.ephemeralpool_clone_name(name)) for name in selected]
    print(f"[*] Cloning {len(pairs)} selected template(s)...")
    return _run(core.build_ephemeralpool_clone_script(pairs))


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "create":
        sys.exit(create_and_clone())
    elif action == "destroy":
        sys.exit(destroy())
    else:
        print("usage: python3 -m qubes_helper.ephemeralpool_boot {create,destroy}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
