# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure, Qt-free logic: shell quoting, package-line parsing, byte
formatting, and the Salt formula manifest system (see the qubes-helper.json
section in README.md).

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
# convention is assumed. See the qubes-helper.json section in README.md.

FORMULA_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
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


def detect_formulas(list_cmd_prefix, list_cmd, untrusted=False):
    """Run list_cmd_prefix + list_cmd (a full argv list) and parse one
    formula name per output line. Shared shape for both the remote (qube)
    and local (/srv/salt) detection paths. untrusted=True is for the
    list a qube prints: only plain formula names are kept, so a qube
    can't offer Salt's own _grains, _modules or top.sls for copying."""
    try:
        r = subprocess.run(list_cmd_prefix + list_cmd, capture_output=True, text=True, timeout=20)
    except Exception:
        log.exception("detect_formulas(%s) failed", list_cmd)
        return [], "Timed out or failed to run - is the qube running/reachable?"
    if r.returncode != 0:
        return [], (r.stderr.strip() or f"exit code {r.returncode}")
    names = sorted({l.strip() for l in r.stdout.splitlines() if l.strip()})
    if untrusted:
        names = [n for n in names if FORMULA_NAME_RE.match(n)]
    return names, None


def build_safe_remote_tar_extract_script(qube, remote_dir, remote_name, local_dest_dir, use_sudo=False):
    """Fetches remote_dir/remote_name from qube as a tar stream and
    extracts it into local_dest_dir - but refuses to extract if the
    archive holds anything other than plain files and folders, first.

    GNU tar rejects a literal '..' in a member's own path by default, but
    CVE-2025-45582 bypasses that with a two-step trick: one archive member
    is a symlink pointing outside the destination (e.g. 'x -> ../../.ssh'),
    a later member is a path *through* that symlink (e.g. 'x/authorized_keys').
    A single archive can order its own members to pull this off without
    needing two separate extractions. qube is not assumed trustworthy here
    - it's exactly the untrusted side of this operation, so its tar
    stream is inspected before anything touches local_dest_dir.

    Hard links and special files are refused as well, since a hard link
    can point at a file local_dest_dir already has. The member types are
    captured in a variable before they are checked: under pipefail, a
    listing that fails inside an if condition would read as a clean
    archive, while here a failing tar stops the script. Extraction names remote_name, taken literally, so members
    the qube adds beside it are left out."""
    remote_cmd = f"tar czf - -C {_shquote(remote_dir)} {_shquote(remote_name)}"
    sudo = "sudo " if use_sudo else ""
    return f"""set -euo pipefail
TMP=$(mktemp /tmp/qh-tar-XXXXXX)
trap 'rm -f "$TMP"' EXIT
qvm-run --pass-io {_shquote(qube)} {_shquote(remote_cmd)} > "$TMP"
NOT_PLAIN=$(tar tvzf "$TMP" | cut -c1 | tr -d 'd\\n-')
if [ -n "$NOT_PLAIN" ]; then
    echo "[!] Refusing to extract: archive from '{qube}' contains a symlink, hard link or special file" >&2
    exit 1
fi
mkdir -p {_shquote(local_dest_dir)}
{sudo}tar xzf "$TMP" --no-unquote -C {_shquote(local_dest_dir)} -- {_shquote(remote_name)}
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
    found under CRYPTPOOL_DIR. is_open reflects whether the LUKS mapper
    device is actually active (/dev/mapper/<name>_crypt exists) - not
    whether the pool is registered with Qubes. qvm-pool --remove refuses
    to unregister a pool that any qube still has volumes in, running or
    not, so a pool with member qubes stays registered for its entire
    life; registration alone can't tell open from closed."""
    import glob
    import os

    pools = []
    for path in sorted(glob.glob(os.path.join(CRYPTPOOL_DIR, "*.img"))):
        name = os.path.splitext(os.path.basename(path))[0]
        pools.append(name)
    return [(name, os.path.exists(f"/dev/mapper/{name}_crypt")) for name in pools]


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


def build_cryptpool_open_script(pool_name, member_qubes):
    """Unlocks an already-created pool, registers it with Qubes if it
    isn't already (closing no longer unregisters a pool that has member
    qubes, so a re-open often finds it still registered), and clears
    the 'internal' feature closing set on each member - otherwise a
    qube stays hidden from menus forever after its first close, even
    once its pool is open again. Expects the passphrase written to
    stdin once."""
    pool_img = f"{CRYPTPOOL_DIR}/{pool_name}.img"
    vg_name = f"{pool_name}_vg"
    lv_name = f"{pool_name}_thin"
    mapper_name = f"{pool_name}_crypt"
    lines = [f"""set -euo pipefail
LOOP_DEV=$(losetup -f --show {_shquote(pool_img)})
cryptsetup open "$LOOP_DEV" {_shquote(mapper_name)}
vgchange -ay {_shquote(vg_name)}
if ! qvm-pool --list | awk '{{print $1}}' | grep -qx {_shquote(pool_name)}; then
    qvm-pool --add {_shquote(pool_name)} lvm_thin -o volume_group={_shquote(vg_name)},thin_pool={_shquote(lv_name)},revisions_to_keep=2
fi"""]
    for vm in member_qubes:
        lines.append(f"qvm-features {_shquote(vm)} internal '' 2>/dev/null || true")
        lines.append(f'sudo -u "$SUDO_USER" qvm-appmenus --update {_shquote(vm)} || true')
    return "\n".join(lines) + "\n"


def build_cryptpool_close_script(pool_name, member_qubes):
    """Shuts down and re-hides member_qubes (an already-discovered list -
    see qubes_in_pool), deactivates LVM, closes LUKS (wipes the key from
    kernel memory), detaches the loop device. Does not unregister the
    pool from Qubes - qvm-pool --remove refuses that while any qube
    still has volumes in it, running or not, so it would fail on every
    pool that actually has qubes in it (found live: "Storage pool is in
    use"). The pool stays registered for its whole life; is_open is
    read from the LUKS mapper's own state instead - see
    list_cryptpools()."""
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


# Ephemeral DVM pool: no passphrase, no persistence. Random key in
# /dev/shm, destroyed with the pool at every shutdown; a fresh pool and
# key at every boot. Singleton, unlike the cryptpools above - "which
# ephemeral pool" isn't a meaningful question the way "which encrypted
# pool" is, so it's not user-named.
#
# Selected DVM templates are remembered via a qvm-features flag on the
# template itself (EPHEMERALPOOL_SELECT_FEATURE), reusing the same
# mechanism template_for_dispvms already relies on instead of a new
# config file.

EPHEMERALPOOL_NAME = "ephemeral_pool"
EPHEMERALPOOL_VG = "ephemeral_pool_vg"
EPHEMERALPOOL_LUKS_NAME = "ephemeral_pool_crypt"
EPHEMERALPOOL_KEY_FILE = "/dev/shm/ephemeral_pool.key"
EPHEMERALPOOL_MOUNT_BASE = "/var/tmp/ephemeral_pool"
EPHEMERALPOOL_IMG_FILE = f"{EPHEMERALPOOL_MOUNT_BASE}/pool.img"
EPHEMERALPOOL_SUFFIX = "-ephemeral"
EPHEMERALPOOL_SELECT_FEATURE = "ephemeral-pool-selected"
# Same qvm-features mechanism as EPHEMERALPOOL_SELECT_FEATURE, set on
# dom0 itself since size isn't per-template - lets the boot service
# (no GUI, no config file) recreate the pool at the last chosen size.
EPHEMERALPOOL_SIZE_FEATURE = "ephemeral-pool-size-gb"
EPHEMERALPOOL_SERVICE_NAME = "qubes-helper-ephemeral-pool.service"
EPHEMERALPOOL_UNIT_PATH = f"/etc/systemd/system/{EPHEMERALPOOL_SERVICE_NAME}"
EPHEMERALPOOL_DEFAULT_SIZE_GB = 6  # fallback when EPHEMERALPOOL_SIZE_FEATURE was never saved

MAX_VM_NAME_LEN = 31  # confirmed via qubes-core-admin's validate_name()


def ephemeralpool_clone_name(template_name):
    """Builds the "-ephemeral" clone name, never exceeding Qubes' 31-char
    VM name limit.

    Found live: a 25-char template name + "-ephemeral" (10 chars) = 35
    chars, rejected by qvm-clone with "VM name must be shorter than 32
    characters" - a real bug in the community guide this was adapted
    from too (same naming pattern), not specific to this tool.

    The "-ephemeral" suffix is never shortened - it's truncated to some
    "-eph" abbreviation in an earlier version, but a clone with a
    non-obvious name is worse than a clone with a truncated template
    name, since "-ephemeral" is the one visual cue that this VM gets
    wiped on every shutdown. The template name is truncated instead,
    from the right, whenever the full suffix wouldn't otherwise fit."""
    full = f"{template_name}{EPHEMERALPOOL_SUFFIX}"
    if len(full) <= MAX_VM_NAME_LEN:
        return full
    max_base_len = MAX_VM_NAME_LEN - len(EPHEMERALPOOL_SUFFIX)
    return f"{template_name[:max_base_len]}{EPHEMERALPOOL_SUFFIX}"


def list_dvm_templates():
    """Qubes with template_for_dispvms=True - the candidate pool for
    ephemeral-pool selection (only real DVM templates are eligible)."""
    result = []
    for name, _state, _klass in list_qubes():
        try:
            r = subprocess.run(
                ["qvm-prefs", name, "template_for_dispvms"],
                capture_output=True, text=True, timeout=15,
            )
        except Exception:
            log.debug("list_dvm_templates(): qvm-prefs %s failed", name, exc_info=True)
            continue
        if r.stdout.strip() == "True":
            result.append(name)
    return result


def list_ephemeralpool_selected_templates():
    """Templates with the EPHEMERALPOOL_SELECT_FEATURE flag set - the
    persistent record of what to re-clone on the next boot."""
    result = []
    for name, _state, _klass in list_qubes():
        try:
            r = subprocess.run(
                ["qvm-features", name, EPHEMERALPOOL_SELECT_FEATURE],
                capture_output=True, text=True, timeout=15,
            )
        except Exception:
            log.debug("list_ephemeralpool_selected_templates(): qvm-features %s failed", name, exc_info=True)
            continue
        if r.stdout.strip():
            result.append(name)
    return result


def get_ephemeralpool_size_gb():
    """Reads the pool size last saved via EPHEMERALPOOL_SIZE_FEATURE on
    dom0. Falls back to EPHEMERALPOOL_DEFAULT_SIZE_GB if never saved, or
    if the stored value is somehow not a positive integer - a boot-time
    caller must always get back a usable size, never an exception."""
    try:
        r = subprocess.run(
            ["qvm-features", "dom0", EPHEMERALPOOL_SIZE_FEATURE],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        log.debug("get_ephemeralpool_size_gb(): qvm-features dom0 failed", exc_info=True)
        return EPHEMERALPOOL_DEFAULT_SIZE_GB
    value = r.stdout.strip()
    try:
        size = int(value)
    except ValueError:
        return EPHEMERALPOOL_DEFAULT_SIZE_GB
    return size if size > 0 else EPHEMERALPOOL_DEFAULT_SIZE_GB


def build_ephemeralpool_save_size_script(size_gb):
    """Persists the chosen pool size the same way selection is persisted
    - see get_ephemeralpool_size_gb()."""
    feature = _shquote(EPHEMERALPOOL_SIZE_FEATURE)
    value = _shquote(str(int(size_gb)))
    msg = _shquote(f"Ephemeral pool size saved: {int(size_gb)} GB")
    return f"""set -uo pipefail
qvm-features dom0 {feature} {value} && echo {msg}
"""


def build_ephemeralpool_save_selection_script(selected, deselected):
    """Sets the selection feature on `selected`, clears it on
    `deselected` - both explicit lists, the caller computes the diff
    against the previous state so this doesn't have to guess.

    qvm-features is silent on success (verified live) - each call gets
    its own echo, otherwise a successful run looks identical to a
    stuck/frozen one in the log view."""
    lines = ["set -uo pipefail", ""]
    for vm in selected:
        q_vm = _shquote(vm)
        msg = _shquote(f"{vm}: selection added")
        lines.append(f"qvm-features {q_vm} {EPHEMERALPOOL_SELECT_FEATURE} 1 && echo {msg}")
    for vm in deselected:
        q_vm = _shquote(vm)
        msg = _shquote(f"{vm}: selection removed")
        lines.append(f"qvm-features {q_vm} {EPHEMERALPOOL_SELECT_FEATURE} '' && echo {msg}")
    return "\n".join(lines) + "\n"


def build_ephemeralpool_create_script(pool_size_gb):
    """Fresh random key (RAM-only, /dev/shm - never written to disk),
    LUKS-formats a loop-backed file, builds LVM-thin on top, registers
    with Qubes. Skips entirely if dom0 itself is already running
    amnesiac (root is an overlay or /dev/zram0) - a fresh pool would be
    redundant when dom0 already discards everything on shutdown.

    set -e means a failed pvcreate/vgcreate/lvcreate/cryptsetup step
    aborts here instead of continuing to register a broken pool - the
    explicit post-registration check below is a second line of defense
    for the one thing set -e can't catch: qvm-pool --add silently
    "succeeding" without the pool actually being usable.

    Refuses outright if the pool is already registered: cryptsetup
    luksFormat runs before qvm-pool --add, so without this check a
    second create would reformat (and destroy) an existing pool's
    container before the ensuing --add failure (name taken) ever
    surfaced - a broken half-teardown instead of a clean no-op."""
    return f"""set -euo pipefail
if qvm-pool --list | awk '{{print $1}}' | grep -qx {_shquote(EPHEMERALPOOL_NAME)}; then
    echo "[!] Pool {EPHEMERALPOOL_NAME} already exists - remove it first" >&2
    exit 1
fi

ROOT_DEV=$(findmnt -n -o SOURCE / 2>/dev/null || echo "")
if echo "$ROOT_DEV" | grep -qE "(overlay|/dev/zram0)"; then
    echo "[*] dom0 already running amnesiac ($ROOT_DEV) - skipping ephemeral pool creation"
    exit 0
fi

mkdir -p {_shquote(EPHEMERALPOOL_MOUNT_BASE)}
install -m600 /dev/null {_shquote(EPHEMERALPOOL_KEY_FILE)}
dd if=/dev/urandom bs=1 count=4096 of={_shquote(EPHEMERALPOOL_KEY_FILE)} iflag=fullblock status=none
truncate -s {_shquote(str(int(pool_size_gb)) + "G")} {_shquote(EPHEMERALPOOL_IMG_FILE)}
LOOP_DEV=$(losetup -f --show {_shquote(EPHEMERALPOOL_IMG_FILE)})
cryptsetup luksFormat -q --key-file {_shquote(EPHEMERALPOOL_KEY_FILE)} "$LOOP_DEV"
cryptsetup open --key-file {_shquote(EPHEMERALPOOL_KEY_FILE)} "$LOOP_DEV" {_shquote(EPHEMERALPOOL_LUKS_NAME)}
pvcreate /dev/mapper/{_shquote(EPHEMERALPOOL_LUKS_NAME)}
vgcreate {_shquote(EPHEMERALPOOL_VG)} /dev/mapper/{_shquote(EPHEMERALPOOL_LUKS_NAME)}
lvcreate -T -n thin_pool -l +100%FREE {_shquote(EPHEMERALPOOL_VG)}
losetup -d "$LOOP_DEV"

# --add + single comma-list -o, matching build_cryptpool_create_script -
# bareword "add" with repeated -o drops thin_pool on at least one real
# qubesd version ("missing required driver options: thin_pool").
qvm-pool --add {_shquote(EPHEMERALPOOL_NAME)} lvm_thin -o volume_group={_shquote(EPHEMERALPOOL_VG)},thin_pool=thin_pool

if ! qvm-pool --list | awk '{{print $1}}' | grep -qx {_shquote(EPHEMERALPOOL_NAME)}; then
    echo "[!] Pool registration failed - aborting, nothing was cloned" >&2
    exit 1
fi
echo "[+] Pool {EPHEMERALPOOL_NAME} ready"
"""


def build_ephemeralpool_clone_script(vm_pairs):
    """Clones each (source, ephemeral_clone_name) pair into the pool.
    Tracks failures explicitly and exits non-zero if any clone failed -
    a silent failure here would leave the pool looking "ready" with
    fewer templates in it than the saved selection promised."""
    lines = ["set -uo pipefail", "", "failures=0", ""]
    for vm, clone_name in vm_pairs:
        q_vm, q_clone = _shquote(vm), _shquote(clone_name)
        lines.append(f"echo '[*] Cloning {vm} -> {clone_name}'")
        lines.append(f"if qvm-clone -P {_shquote(EPHEMERALPOOL_NAME)} {q_vm} {q_clone}; then")
        lines.append(f"    qvm-prefs {q_clone} template_for_dispvms True")
        lines.append(f"    qvm-prefs {q_clone} autostart False")
        lines.append("    echo '    [+] OK'")
        lines.append("else")
        lines.append("    echo '    [!] ERROR'")
        lines.append("    failures=$((failures+1))")
        lines.append("fi")
    lines += [
        "",
        'if [ "$failures" -gt 0 ]; then',
        '    echo "[!] $failures clone(s) failed" >&2',
        "    exit 1",
        "fi",
        'echo "[+] All clones OK"',
    ]
    return "\n".join(lines) + "\n"


def build_ephemeralpool_destroy_script(member_qubes):
    """Tears the pool down: kills+removes member_qubes (an already-
    discovered list, same pattern as build_cryptpool_remove_script),
    deactivates/removes LVM, closes LUKS, deletes the key and image
    file. A failed qvm-remove is surfaced as a visible warning rather
    than silently swallowed - teardown of the rest still proceeds,
    since this also runs unattended on shutdown.

    member_qubes comes from qubes_in_pool(), which only looks at where
    a qube's storage actually lives - it has no idea whether this tool
    put it there. ephemeral_pool is a plain, selectable storage pool
    like any other (e.g. from this tool's own Create Qube tab), so
    anything could in principle end up with a volume in it. Refuses to
    run at all if member_qubes contains a name this tool wouldn't have
    created itself (missing the "-ephemeral" suffix every clone gets) -
    the alternative is either qvm-remove --force on an unrelated qube,
    or tearing down the LVM/LUKS container under one that was never
    removed, both unattended and both worse than refusing."""
    unexpected = [vm for vm in member_qubes if not vm.endswith(EPHEMERALPOOL_SUFFIX)]
    if unexpected:
        names = ", ".join(unexpected)
        return f"""set -uo pipefail
echo {_shquote(f"[!] Refusing to tear down {EPHEMERALPOOL_NAME}: found qube(s) this tool didn't create: {names}")} >&2
echo "[!] Move them out of this pool manually, then retry" >&2
exit 1
"""
    lines = ["set -uo pipefail", ""]
    for vm in member_qubes:
        q_vm = _shquote(vm)
        lines.append(f"qvm-kill {q_vm} 2>/dev/null || true")
        lines.append(
            f"qvm-remove --force {q_vm} "
            f"|| echo '[!] Failed to remove {vm}, continuing teardown' >&2"
        )
    lines += [
        f"qvm-pool --remove {_shquote(EPHEMERALPOOL_NAME)} 2>/dev/null || true",
        f"vgchange -an {_shquote(EPHEMERALPOOL_VG)} 2>/dev/null || true",
        f"vgremove -f {_shquote(EPHEMERALPOOL_VG)} 2>/dev/null || true",
        f"cryptsetup close {_shquote(EPHEMERALPOOL_LUKS_NAME)} 2>/dev/null || true",
        f"rm -f {_shquote(EPHEMERALPOOL_KEY_FILE)} {_shquote(EPHEMERALPOOL_IMG_FILE)}",
    ]
    return "\n".join(lines) + "\n"


def build_ephemeralpool_systemd_unit(exec_start, exec_stop):
    """exec_start/exec_stop are full, already-quoted command lines, not
    bare paths - a real command line has a program plus arguments,
    which can't be expressed as a single shell-quoted token.

    No ExecStartPre - the boot entry point's own create action does its
    pre-cleanup as a plain, checked step, not hidden behind systemd's
    `ExecStartPre=-...` (leading '-' swallows a failed pre-cleanup).

    WorkingDirectory is set to wherever this package actually lives on
    disk (derived from __file__, not hardcoded) - `python3 -m
    qubes_helper...` only resolves the module relative to some
    directory containing qubes_helper/. Running the GUI already has
    that implicitly (its own launch directory); a systemd service
    starts with neither a matching cwd nor PYTHONPATH, so ExecStart
    fails with "No module named 'qubes_helper'" without this - found
    live, the module wasn't found at boot even though the GUI itself
    ran fine."""
    import os

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return f"""[Unit]
Description=QubesOS Helper - Ephemeral DVM pool (fresh key every boot, destroyed every shutdown)
After=local-fs.target qubesd.service
Requires=qubesd.service
Before=qubes-vm@sys-net.service qubes-vm@sys-firewall.service

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory={repo_root}
ExecStart={exec_start}
ExecStop={exec_stop}

[Install]
WantedBy=multi-user.target
"""


def build_ephemeralpool_install_service_script(unit_content):
    """Writes the unit file and enables it - does NOT start it
    immediately, so it doesn't collide with whatever pool state exists
    from the current session; takes effect on the next boot/shutdown."""
    heredoc_marker = "QH_EPHEMERALPOOL_UNIT_EOF"
    return f"""set -euo pipefail
tee {_shquote(EPHEMERALPOOL_UNIT_PATH)} > /dev/null << '{heredoc_marker}'
{unit_content}{heredoc_marker}
systemctl daemon-reload
systemctl enable {_shquote(EPHEMERALPOOL_SERVICE_NAME)}
echo "[+] {EPHEMERALPOOL_SERVICE_NAME} installed and enabled - takes effect next boot/shutdown, not now"
"""


def build_ephemeralpool_uninstall_service_script():
    """Reverses build_ephemeralpool_install_service_script - disables
    and removes the unit file. Does not touch a currently-existing pool
    - that's a separate, explicit action."""
    return f"""set -uo pipefail
systemctl disable {_shquote(EPHEMERALPOOL_SERVICE_NAME)} 2>/dev/null || true
rm -f {_shquote(EPHEMERALPOOL_UNIT_PATH)}
systemctl daemon-reload
echo "[+] {EPHEMERALPOOL_SERVICE_NAME} disabled and removed"
"""


# Screenshot capture (File Transfer tab): metadata-free PNG construction
# and a strict verification pass over the raw chunk stream, so nothing
# beyond the structurally required chunks can reach a qube. The GUI
# layer hands over raw RGBA bytes, not a file - there's nothing to
# "strip" because nothing is ever built from an existing file.

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SCREENSHOT_ALLOWED_CHUNK_TYPES = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"}


def save_clean_png(width, height, rgba_bytes, path):
    """Builds a PNG directly from raw RGBA pixel bytes - never opens or
    copies an existing file, so there's no metadata to strip because
    none was ever able to get in. Pillow's default Image.save("PNG")
    with no pnginfo=/exif= embeds nothing beyond the structurally
    required chunks."""
    from PIL import Image

    if len(rgba_bytes) != width * height * 4:
        raise ValueError(
            f"rgba_bytes length {len(rgba_bytes)} doesn't match "
            f"{width}x{height}x4 = {width * height * 4}"
        )
    img = Image.frombytes("RGBA", (width, height), bytes(rgba_bytes))
    img.save(path, "PNG")


def verify_png_is_clean(path):
    """Parses the raw PNG chunk stream and checks every chunk type
    against SCREENSHOT_ALLOWED_CHUNK_TYPES - not "no known EXIF", but
    "nothing beyond what's structurally necessary", so an unknown or
    future chunk type can't slip through undetected.

    Returns (is_clean, chunk_types_found) - chunk_types_found is always
    returned so a caller can show exactly what was rejected."""
    import struct

    with open(path, "rb") as f:
        data = f.read()

    if data[:8] != PNG_SIGNATURE:
        return False, []

    pos = 8
    found = []
    while pos < len(data):
        if pos + 8 > len(data):
            return False, [c.decode("ascii", errors="replace") for c in found] + ["<truncated>"]
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        found.append(chunk_type)
        if chunk_type not in SCREENSHOT_ALLOWED_CHUNK_TYPES:
            return False, [c.decode("ascii", errors="replace") for c in found]
        pos += 8 + length + 4  # length field + type + data + CRC

    return True, [c.decode("ascii", errors="replace") for c in found]


def generate_screenshot_filename():
    """Generic, content-free filename - no timestamp, hostname, or qube
    name. Those would themselves be a metadata leak via the filename,
    independent of anything embedded in the file itself."""
    import secrets

    return f"screenshot-{secrets.token_hex(4)}.png"


def parse_xdotool_geometry(output):
    """Parses `xdotool getwindowgeometry --shell <id>` stdout (KEY=VALUE
    lines: X, Y, WIDTH, HEIGHT, SCREEN) into a dict of ints. Kept
    separate from the actual xdotool subprocess call so it's testable
    without xdotool installed."""
    result = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().upper()
        value = value.strip()
        if key in ("X", "Y", "WIDTH", "HEIGHT", "SCREEN"):
            try:
                result[key] = int(value)
            except ValueError:
                continue
    missing = {"X", "Y", "WIDTH", "HEIGHT"} - result.keys()
    if missing:
        raise ValueError(f"xdotool geometry output missing fields: {sorted(missing)}")
    return result
