# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure, Qt-free logic: shell quoting, package-line parsing, byte
formatting, and the Salt formula manifest system (see docs/MANIFEST.md).

Deliberately has zero PyQt6 import anywhere in this module - it's the
part of the codebase that can be unit-tested without a display, a Qt
installation, or dom0 itself. Everything here is either a pure function
or a subprocess call to a system tool (qvm-ls); no GUI state.
"""

import hashlib
import json
import logging
import re
import subprocess

log = logging.getLogger("qubes_helper")


def _shquote(s):
    """Minimal shell-quoting for paths (wraps in single quotes)."""
    return "'" + s.replace("'", "'\\''") + "'"


def format_bytes(value):
    """Format a raw byte count (int or numeric string) as a human-readable
    size, e.g. 1105954078 -> '1.0 GB'. Falls back to returning the input
    unchanged if it isn't a plain number."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} PB"


def extract_pkg_name(line):
    """Best-effort pull of a bare package name out of one line of output
    from dpkg -l, rpm -qa, apt-cache search or dnf search, so clicking a
    result in Software Inventory can feed straight into install/uninstall."""
    line = line.strip()
    if not line:
        return None
    if re.match(r"^(ii|rc|un|hi|pn)\s", line):
        parts = line.split()
        if len(parts) >= 2:
            return parts[1].split(":")[0]  # drop dpkg multiarch suffix like ':amd64'
    if " - " in line:
        return line.split(" - ", 1)[0].strip()
    if " : " in line:
        left = line.split(" : ", 1)[0].strip()
        return re.sub(r"\.(x86_64|noarch|i686|aarch64)$", "", left)
    m = re.match(r"^(.+)-[^-]+-[^-]+\.(x86_64|noarch|i686|aarch64)$", line)
    if m:
        return m.group(1)
    return line.split()[0]


# A formula folder can carry a qubes-helper.json describing which Salt
# states to run and where; without one, the legacy clone/repo/create
# convention is assumed. See docs/MANIFEST.md.

FORMULA_STATE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
FORMULA_TARGET_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def validate_formula_step(formula_name, state, target):
    """Reject a manifest step whose state isn't namespaced under the
    formula's own name, or has invalid characters. Returns an error
    string, or None if fine - stops a manifest from pointing at some
    unrelated state elsewhere in /srv/salt."""
    if not state or not FORMULA_STATE_RE.match(state):
        return f"invalid state name: {state!r}"
    if not (state == formula_name or state.startswith(formula_name + ".")):
        return f"state '{state}' is not namespaced under formula '{formula_name}' - refusing"
    if target not in ("dom0", "template") and not FORMULA_TARGET_RE.match(target):
        return f"invalid target: {target!r}"
    return None


def build_formula_commands(formula_name, manifest, test=False):
    """Turn a manifest's 'steps' into the sudo qubesctl command sequence,
    resolving 'target': 'template' to this formula's own template-<name>.
    Returns (commands, None), or (None, error) if a step is invalid.

    Inserts 'qvm-shutdown --wait' after the last step touching a template,
    before a later step that targets something else - a qube created
    right after its template changed can otherwise pick up a stale
    volume. Skipped in test mode, which shouldn't shut anything down."""
    commands = []
    suffix = " test=True" if test else ""
    last_template_target = None
    for step in manifest.get("steps", []):
        state = step.get("state", "")
        target = step.get("target", "dom0")
        err = validate_formula_step(formula_name, state, target)
        if err:
            return None, err
        real_target = f"template-{formula_name}" if target == "template" else target

        if not test and last_template_target and real_target != last_template_target:
            commands.append(f"qvm-shutdown --wait {_shquote(last_template_target)}")
            last_template_target = None

        if real_target == "dom0":
            commands.append(f"sudo qubesctl state.apply {_shquote(state)}{suffix}")
        else:
            commands.append(
                f"sudo qubesctl --skip-dom0 --targets={_shquote(real_target)} "
                f"state.apply {_shquote(state)}{suffix}"
            )

        if real_target.startswith("template-"):
            last_template_target = real_target
    return commands, None


def formula_fingerprint(manifest, sls_preview):
    """Hash of the manifest plus the actual .sls source, so a re-copied/
    changed formula invalidates the test-gate instead of reusing an old
    pass for different content."""
    payload = json.dumps(manifest, sort_keys=True) + "\n---\n" + sls_preview
    return hashlib.sha256(payload.encode()).hexdigest()


def formula_scan_snippet(base_dir):
    """Shell one-liner: list subfolders of base_dir that look like a
    formula (qubes-helper.json, or legacy clone.top/create.top). Ends
    with ';true' so an empty/no-match scan still exits 0."""
    return (
        f'for d in {base_dir}/*/; do n=$(basename "$d"); '
        f'[ -f "$d/qubes-helper.json" -o -f "$d/clone.top" -o -f "$d/create.top" ] '
        f'&& echo "$n"; done; true'
    )


def detect_formulas(list_cmd_prefix, list_cmd):
    """Run list_cmd_prefix + list_cmd (a full argv list) and parse one
    formula name per output line. Shared shape for both the remote (qube)
    and local (/srv/salt) detection paths."""
    try:
        r = subprocess.run(list_cmd_prefix + list_cmd, capture_output=True, text=True, timeout=20)
    except Exception:
        log.exception("detect_formulas(%s) failed", list_cmd)
        return [], "Timed out or failed to run - is the qube running/reachable?"
    if r.returncode != 0:
        return [], (r.stderr.strip() or f"exit code {r.returncode}")
    names = sorted({l.strip() for l in r.stdout.splitlines() if l.strip()})
    return names, None


def build_safe_remote_tar_extract_script(qube, remote_dir, remote_name, local_dest_dir, use_sudo=False):
    """Fetches remote_dir/remote_name from qube as a tar stream and
    extracts it into local_dest_dir - but refuses to extract if the
    archive contains a symlink member, first.

    GNU tar rejects a literal '..' in a member's own path by default, but
    CVE-2025-45582 bypasses that with a two-step trick: one archive member
    is a symlink pointing outside the destination (e.g. 'x -> ../../.ssh'),
    a later member is a path *through* that symlink (e.g. 'x/authorized_keys').
    A single archive can order its own members to pull this off without
    needing two separate extractions. qube is not assumed trustworthy here
    - it's exactly the untrusted side of this operation, so its tar
    stream is inspected before anything touches local_dest_dir."""
    remote_cmd = f"tar czf - -C {_shquote(remote_dir)} {_shquote(remote_name)}"
    sudo = "sudo " if use_sudo else ""
    return f"""set -euo pipefail
TMP=$(mktemp /tmp/qh-tar-XXXXXX)
trap 'rm -f "$TMP"' EXIT
qvm-run --pass-io {_shquote(qube)} {_shquote(remote_cmd)} > "$TMP"
if tar tvzf "$TMP" | cut -c1 | grep -q '^l'; then
    echo "[!] Refusing to extract: archive from '{qube}' contains a symlink - possible path-traversal attempt (CVE-2025-45582)" >&2
    exit 1
fi
mkdir -p {_shquote(local_dest_dir)}
{sudo}tar xzf "$TMP" -C {_shquote(local_dest_dir)}
"""


LABEL_COLORS = {
    "red": "#cc0000",
    "orange": "#f57900",
    "yellow": "#edd400",
    "green": "#73d216",
    "gray": "#555753",
    "blue": "#3465a4",
    "purple": "#75507b",
    "black": "#2e3436",
}


def list_qubes():
    """Return list of (name, state, class) for all qubes except dom0."""
    try:
        result = subprocess.run(
            ["qvm-ls", "--raw-data", "-O", "NAME,STATE,CLASS"],
            capture_output=True, text=True, check=True, timeout=15,
        )
    except Exception:
        log.exception("list_qubes(): qvm-ls failed")
        return []
    qubes = []
    for line in result.stdout.strip().splitlines():
        parts = line.split("|")
        if len(parts) >= 3 and parts[2] != "AdminVM":
            qubes.append((parts[0], parts[1], parts[2]))
    return sorted(qubes)


# Encrypted storage pools (LUKS + LVM-thin, registered with Qubes as an
# lvm_thin pool). One dom0-root-backed image file per pool, named
# <pool>.img under CRYPTPOOL_DIR - that file's existence is how a pool is
# recognized as "one of ours" versus some unrelated custom pool. The
# volume group/thin-LV/LUKS mapper are all named <pool>_vg / <pool>_thin /
# <pool>_crypt.
#
# Never call these "vault" by default: QubesOS itself ships a default
# AppVM named "vault" on a stock install, and a pool sharing that name is
# a real, demonstrated foot-gun - any check that matches qube volumes
# against the pool name would also match that unrelated qube's own
# volume IDs. CRYPTPOOL_NAME_RE additionally blocks picking a pool name
# that collides with an existing qube or pool (checked separately, live,
# since that requires a subprocess call).

CRYPTPOOL_DIR = "/var/lib/qubes/pools"
CRYPTPOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def validate_cryptpool_name(name, existing_pool_names=(), existing_qube_names=()):
    """Reject an empty/invalid pool name, or one colliding with an
    existing pool or qube name. Returns an error string, or None if fine."""
    if not name or not CRYPTPOOL_NAME_RE.match(name):
        return "Pool name must be 1-32 characters: letters, digits, '-' or '_' only."
    if name in existing_pool_names:
        return f"A pool named '{name}' already exists."
    if name in existing_qube_names:
        return f"A qube named '{name}' already exists - pick a different pool name to avoid confusion."
    return None


def dom0_free_gb():
    """Free space on dom0's own root filesystem, in whole GB (rounded down)."""
    import shutil

    return shutil.disk_usage("/").free // (1024**3)


def default_pool_name():
    """Qubes' own global default storage pool (qubes-prefs default_pool),
    or None if it can't be determined."""
    try:
        r = subprocess.run(
            ["qubes-prefs", "default_pool"], capture_output=True, text=True, timeout=10
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:
        log.debug("default_pool_name(): qubes-prefs failed", exc_info=True)
    return None


def list_pool_names(default_first=True):
    """All registered storage pool names (qvm-pool --list), with the
    global default pool sorted first if default_first is set."""
    try:
        r = subprocess.run(
            ["qvm-pool", "--list"], capture_output=True, text=True, check=True, timeout=15
        )
    except Exception:
        log.exception("list_pool_names(): qvm-pool --list failed")
        return []
    names = [line.split()[0] for line in r.stdout.strip().splitlines()[1:] if line.strip()]
    if default_first:
        default = default_pool_name()
        if default in names:
            names = [default] + sorted(n for n in names if n != default)
        else:
            names.sort()
    else:
        names.sort()
    return names


def list_cryptpools():
    """Every pool this tool created: (name, is_open) for each <name>.img
    found under CRYPTPOOL_DIR. is_open reflects whether the pool is
    currently registered with Qubes (qvm-pool --list) - closing a
    cryptpool unregisters it, so absence means locked, not just unknown."""
    import glob
    import os

    pools = []
    for path in sorted(glob.glob(os.path.join(CRYPTPOOL_DIR, "*.img"))):
        name = os.path.splitext(os.path.basename(path))[0]
        pools.append(name)
    open_names = set(list_pool_names(default_first=False))
    return [(name, name in open_names) for name in pools]


def qubes_in_pool(pool_name):
    """Names of qubes with at least one volume in pool_name. Matches only
    the POOL:VOLUME column's pool part (anchored at line start) - a plain
    substring search would also match on a qube's own name or on LVM
    volume names like 'vm-<qube>-private' for any qube whose name happens
    to contain the pool name, regardless of which pool it's actually
    stored in. (This exact mistake briefly marked an unrelated qube named
    'vault' as part of a pool also named 'vault' - hence the anchor.)"""
    prefix_re = re.compile(r"^" + re.escape(pool_name) + r":")
    members = []
    for name, _state, _klass in list_qubes():
        try:
            r = subprocess.run(
                ["qvm-volume", "list", name], capture_output=True, text=True, timeout=15
            )
        except Exception:
            log.debug("qubes_in_pool(%s): qvm-volume list %s failed", pool_name, name, exc_info=True)
            continue
        if any(prefix_re.match(line) for line in r.stdout.splitlines()):
            members.append(name)
    return members


def build_cryptpool_create_script(pool_name, size_gb):
    """Combined shell script: allocate the image, LUKS-format it
    (--batch-mode - no 'Are you sure?' prompt, the GUI's own confirm step
    already covers that), open it, build LVM on top, register with Qubes
    (needed momentarily so 'qvm-pool --add' can validate the VG/thin-pool
    exist), then lock and unregister it again - closed means gone from
    'qvm-pool --list', same as build_cryptpool_close_script, so status
    detection stays consistent right after creation too. Expects the
    passphrase written to stdin twice (once for luksFormat, once for the
    immediate open right after) - cryptsetup reads a passphrase from
    stdin up to the first newline, same as it would from an interactive
    Enter keypress, so this is exactly the non-interactive equivalent of
    typing it twice."""
    pool_img = f"{CRYPTPOOL_DIR}/{pool_name}.img"
    vg_name = f"{pool_name}_vg"
    lv_name = f"{pool_name}_thin"
    mapper_name = f"{pool_name}_crypt"
    return f"""set -euo pipefail
mkdir -p {_shquote(CRYPTPOOL_DIR)}
truncate -s {_shquote(str(size_gb) + "G")} {_shquote(pool_img)}
LOOP_DEV=$(losetup -f --show {_shquote(pool_img)})
cryptsetup luksFormat --batch-mode "$LOOP_DEV"
cryptsetup open "$LOOP_DEV" {_shquote(mapper_name)}
pvcreate /dev/mapper/{_shquote(mapper_name)}
vgcreate {_shquote(vg_name)} /dev/mapper/{_shquote(mapper_name)}
lvcreate -T -n {_shquote(lv_name)} -l +100%FREE {_shquote(vg_name)}
qvm-pool --add {_shquote(pool_name)} lvm_thin -o volume_group={_shquote(vg_name)},thin_pool={_shquote(lv_name)},revisions_to_keep=2
vgchange -an {_shquote(vg_name)}
cryptsetup close {_shquote(mapper_name)}
losetup -d "$LOOP_DEV"
qvm-pool --remove {_shquote(pool_name)}
"""


def build_cryptpool_open_script(pool_name):
    """Unlocks an already-created pool and re-registers it with Qubes.
    Expects the passphrase written to stdin once."""
    pool_img = f"{CRYPTPOOL_DIR}/{pool_name}.img"
    vg_name = f"{pool_name}_vg"
    lv_name = f"{pool_name}_thin"
    mapper_name = f"{pool_name}_crypt"
    return f"""set -euo pipefail
LOOP_DEV=$(losetup -f --show {_shquote(pool_img)})
cryptsetup open "$LOOP_DEV" {_shquote(mapper_name)}
vgchange -ay {_shquote(vg_name)}
qvm-pool --add {_shquote(pool_name)} lvm_thin -o volume_group={_shquote(vg_name)},thin_pool={_shquote(lv_name)},revisions_to_keep=2
"""


def build_cryptpool_close_script(pool_name, member_qubes):
    """Shuts down and re-hides member_qubes (an already-discovered list -
    see qubes_in_pool), deactivates LVM, closes LUKS (wipes the key from
    kernel memory), detaches the loop device, and unregisters the pool
    from Qubes - closed means gone from 'qvm-pool --list', not just
    locked-but-still-listed."""
    pool_img = f"{CRYPTPOOL_DIR}/{pool_name}.img"
    vg_name = f"{pool_name}_vg"
    mapper_name = f"{pool_name}_crypt"
    lines = ["set -euo pipefail"]
    for vm in member_qubes:
        lines.append(f"qvm-shutdown --wait {_shquote(vm)} 2>/dev/null || true")
        lines.append(f"qvm-features {_shquote(vm)} internal 1 2>/dev/null || true")
    lines += [
        f"vgchange -an {_shquote(vg_name)} || true",
        f"cryptsetup close {_shquote(mapper_name)} || true",
        f'LOOP_DEV=$(losetup -j {_shquote(pool_img)} 2>/dev/null | head -1 | cut -d: -f1)',
        'if [ -n "$LOOP_DEV" ]; then losetup -d "$LOOP_DEV"; fi',
        f"qvm-pool --remove {_shquote(pool_name)} 2>/dev/null || true",
    ]
    return "\n".join(lines) + "\n"


def build_cryptpool_remove_script(pool_name, member_qubes):
    """Permanently destroys the pool: kills+removes member_qubes (an
    already-discovered list - see qubes_in_pool), then tears down
    LVM/LUKS/loop-device and deletes the image file. Irreversible."""
    pool_dir = CRYPTPOOL_DIR
    pool_img = f"{pool_dir}/{pool_name}.img"
    vg_name = f"{pool_name}_vg"
    lv_name = f"{pool_name}_thin"
    mapper_name = f"{pool_name}_crypt"
    lines = ["set -euo pipefail"]
    for vm in member_qubes:
        lines.append(f"qvm-kill {_shquote(vm)} 2>/dev/null || true")
        lines.append(f"qvm-remove --force {_shquote(vm)} 2>/dev/null || true")
    lines += [
        f"qvm-pool --remove {_shquote(pool_name)} 2>/dev/null || true",
        f"lvchange -an {_shquote(vg_name)}/{_shquote(lv_name)} 2>/dev/null || true",
        f"vgchange -an {_shquote(vg_name)} 2>/dev/null || true",
        f"cryptsetup close {_shquote(mapper_name)} 2>/dev/null || true",
        f'LOOP_DEV=$(losetup -j {_shquote(pool_img)} 2>/dev/null | head -1 | cut -d: -f1)',
        'if [ -n "$LOOP_DEV" ]; then losetup -d "$LOOP_DEV" 2>/dev/null || true; fi',
        f"vgremove -y {_shquote(vg_name)} 2>/dev/null || true",
        f"rm -f {_shquote(pool_img)}",
        f'rmdir {_shquote(pool_dir)} 2>/dev/null || true',
    ]
    return "\n".join(lines) + "\n"


def build_dom0_resize_script(add_gb):
    """Grows dom0's own root LV by add_gb, relative to its current size
    (-L +Ng), then the filesystem to match. Deliberately never uses
    lvresize's absolute --size form - given the wrong current size, that
    would silently *shrink* the LV instead of growing it."""
    return (
        f"sudo lvresize -L +{int(add_gb)}G /dev/mapper/qubes_dom0-root && "
        f"sudo resize2fs /dev/mapper/qubes_dom0-root"
    )
