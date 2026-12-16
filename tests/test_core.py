# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for qubes_helper.core - the Qt-free part of the codebase.

Runs anywhere with Python 3 + pytest, no PyQt6, no display, no dom0
required - that's the whole point of keeping this logic out of the GUI
modules. Run from the project root:

    pip install --user pytest
    pytest tests/ -v

These specifically guard against a regression of the command-injection bug
found in SaltFormulaTab (formula name interpolated unquoted into a
`sudo qubesctl ...` string) - _shquote is the single choke point all
free-text input must pass through before reaching a shell command.
"""
import os
import subprocess
import tempfile

import pytest

from qubes_helper.core import (
    MAX_VM_NAME_LEN,
    _shquote,
    build_cryptpool_close_script,
    build_cryptpool_create_script,
    build_cryptpool_open_script,
    build_cryptpool_remove_script,
    build_dom0_resize_script,
    build_ephemeralpool_clone_script,
    build_ephemeralpool_create_script,
    build_ephemeralpool_destroy_script,
    build_ephemeralpool_install_service_script,
    build_ephemeralpool_save_selection_script,
    build_ephemeralpool_save_size_script,
    build_ephemeralpool_systemd_unit,
    build_ephemeralpool_uninstall_service_script,
    build_formula_commands,
    build_safe_remote_tar_extract_script,
    detect_formulas,
    ephemeralpool_clone_name,
    extract_pkg_name,
    format_bytes,
    formula_fingerprint,
    formula_scan_snippet,
    generate_screenshot_filename,
    parse_xdotool_geometry,
    save_clean_png,
    validate_cryptpool_name,
    validate_formula_step,
    verify_png_is_clean,
)


class TestShquote:
    def test_plain_string_roundtrips(self):
        assert _shquote("hello") == "'hello'"

    def test_embedded_single_quote_escaped(self):
        result = _shquote("it's")
        assert result == "'it'\\''s'"

    def test_empty_string(self):
        assert _shquote("") == "''"

    @pytest.mark.parametrize("dangerous", [
        "a; rm -rf /",
        "a && echo pwned",
        "a`whoami`",
        "a$(whoami)",
        "a | cat /etc/shadow",
        "a > /etc/passwd",
        "$(reboot)",
        "'; reboot; '",
        "--targets=template-a; reboot",
    ])
    def test_shell_metacharacters_are_neutralized(self, dangerous):
        """The classic injection-regression test: whatever _shquote()
        produces, when actually interpreted by a real shell, must evaluate
        to exactly the original string as a single literal argument -
        never as multiple commands or an expanded substitution."""
        quoted = _shquote(dangerous)
        result = subprocess.run(
            ["bash", "-c", f"printf '%s' {quoted}"],
            capture_output=True, text=True, timeout=5,
        )
        assert result.returncode == 0
        assert result.stdout == dangerous

    def test_value_concatenated_into_larger_quoted_command_stays_literal(self):
        """Mirrors the real usage pattern: _shquote(x) embedded directly
        next to other quoted/literal text, e.g. f"...{_shquote(x)}.clone"."""
        formula = "signal; touch /tmp/pwned"
        cmd = f"echo {_shquote(formula)}.clone"
        result = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=5)
        assert result.returncode == 0
        assert result.stdout.strip() == f"{formula}.clone"


class TestFormatBytes:
    def test_bytes(self):
        assert format_bytes(500) == "500.0 B"

    def test_gigabytes(self):
        assert format_bytes(1_105_954_078) == "1.0 GB"

    def test_zero(self):
        assert format_bytes(0) == "0.0 B"

    def test_string_number(self):
        assert format_bytes("2048") == "2.0 KB"

    def test_non_numeric_passthrough(self):
        assert format_bytes("N/A") == "N/A"

    def test_none_passthrough(self):
        assert format_bytes(None) == "None"


class TestExtractPkgName:
    def test_dpkg_dash_l_line(self):
        line = "ii  vim-common  2:9.0.1378-2  amd64  Vi IMproved - Common files"
        assert extract_pkg_name(line) == "vim-common"

    def test_dpkg_multiarch_suffix_stripped(self):
        line = "ii  libc6:amd64  2.36-9  amd64  GNU C Library"
        assert extract_pkg_name(line) == "libc6"

    def test_apt_cache_search_line(self):
        line = "vim - Vi IMproved - enhanced vi editor"
        assert extract_pkg_name(line) == "vim"

    def test_dnf_search_line(self):
        line = "vim-enhanced.x86_64 : A version of the VIM editor"
        assert extract_pkg_name(line) == "vim-enhanced"

    def test_rpm_qa_nvra_line(self):
        line = "vim-enhanced-9.0.1378-1.fc38.x86_64"
        assert extract_pkg_name(line) == "vim-enhanced"

    def test_empty_line_returns_none(self):
        assert extract_pkg_name("") is None
        assert extract_pkg_name("   ") is None

    def test_plain_fallback(self):
        assert extract_pkg_name("just-a-name") == "just-a-name"


class TestFormulaScanSnippet:
    """SaltFormulaTab auto-detects formulas instead of taking a typed name -
    this checks the underlying shell snippet actually recognizes the right
    folders (has clone.top/create.top) and ignores everything else, against
    a real filesystem and a real shell, not a mock."""

    def test_detects_only_valid_formula_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("signal", "torrent", "dev"):
                os.makedirs(os.path.join(tmp, name))
            open(os.path.join(tmp, "signal", "clone.top"), "w").close()
            open(os.path.join(tmp, "signal", "repo.top"), "w").close()
            open(os.path.join(tmp, "torrent", "clone.top"), "w").close()
            open(os.path.join(tmp, "dev", "create.top"), "w").close()
            os.makedirs(os.path.join(tmp, "not-a-formula"))
            os.makedirs(os.path.join(tmp, "junk"))
            open(os.path.join(tmp, "junk", "readme.txt"), "w").close()

            inner = formula_scan_snippet(_shquote(tmp))
            result = subprocess.run(["bash", "-c", inner], capture_output=True, text=True, timeout=10)

            assert result.returncode == 0
            found = sorted(result.stdout.split())
            assert found == ["dev", "signal", "torrent"]

    def test_detects_manifest_based_formula_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "mullvad"))
            open(os.path.join(tmp, "mullvad", "qubes-helper.json"), "w").close()

            inner = formula_scan_snippet(_shquote(tmp))
            result = subprocess.run(["bash", "-c", inner], capture_output=True, text=True, timeout=10)

            assert result.returncode == 0
            assert result.stdout.strip() == "mullvad"

    def test_empty_directory_yields_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            inner = formula_scan_snippet(_shquote(tmp))
            result = subprocess.run(["bash", "-c", inner], capture_output=True, text=True, timeout=10)
            assert result.returncode == 0, (
                "must exit 0 even with no matches - otherwise an empty/nonexistent "
                "folder is reported as 'scan failed' instead of 'no formulas found'"
            )
            assert result.stdout.strip() == ""

    def test_nonexistent_directory_yields_nothing_not_an_error(self):
        inner = formula_scan_snippet(_shquote("/no/such/path/at/all"))
        result = subprocess.run(["bash", "-c", inner], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0
        assert result.stdout.strip() == ""

    def test_directory_name_with_space_and_quote_is_handled_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil = os.path.join(tmp, "it's a dir")
            os.makedirs(evil)
            open(os.path.join(evil, "clone.top"), "w").close()

            inner = formula_scan_snippet(_shquote(tmp))
            result = subprocess.run(["bash", "-c", inner], capture_output=True, text=True, timeout=10)

            assert result.returncode == 0
            assert result.stdout.strip() == "it's a dir"

    def test_list_from_a_qube_keeps_only_plain_formula_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("vpn", "_modules", "top.sls", "-rf"):
                os.makedirs(os.path.join(tmp, name))
                open(os.path.join(tmp, name, "clone.top"), "w").close()
            cmd = ["bash", "-c", formula_scan_snippet(_shquote(tmp))]

            assert detect_formulas([], cmd, untrusted=True) == (["vpn"], None)
            assert detect_formulas([], cmd) == (["-rf", "_modules", "top.sls", "vpn"], None)


class TestValidateFormulaStep:
    def test_own_state_ok(self):
        assert validate_formula_step("signal", "signal.clone", "dom0") is None

    def test_exact_name_match_ok(self):
        assert validate_formula_step("signal", "signal", "dom0") is None

    def test_template_target_ok(self):
        assert validate_formula_step("signal", "signal.repo", "template") is None

    def test_explicit_qube_target_ok(self):
        assert validate_formula_step("mullvad", "mullvad.configure", "sys-mullvad") is None

    def test_rejects_state_outside_formula_namespace(self):
        err = validate_formula_step("signal", "other_formula.dangerous_state", "dom0")
        assert err is not None
        assert "not namespaced" in err

    def test_rejects_state_that_is_only_a_prefix_match(self):
        # 'signalx.clone' must not pass just because it starts with 'signal'
        err = validate_formula_step("signal", "signalx.clone", "dom0")
        assert err is not None

    def test_rejects_shell_metacharacters_in_state(self):
        err = validate_formula_step("signal", "signal.clone; rm -rf /", "dom0")
        assert err is not None

    def test_rejects_shell_metacharacters_in_target(self):
        err = validate_formula_step("signal", "signal.clone", "dom0; rm -rf /")
        assert err is not None

    def test_rejects_empty_state(self):
        assert validate_formula_step("signal", "", "dom0") is not None


class TestBuildFormulaCommands:
    def test_matches_original_hardcoded_sequence_for_own_formulas(self):
        manifest = {
            "steps": [
                {"state": "signal.clone", "target": "dom0"},
                {"state": "signal.repo", "target": "template"},
                {"state": "signal.create", "target": "dom0"},
            ]
        }
        commands, err = build_formula_commands("signal", manifest, test=False)
        assert err is None
        assert commands == [
            "sudo qubesctl state.apply 'signal.clone'",
            "sudo qubesctl --skip-dom0 --targets='template-signal' state.apply 'signal.repo'",
            "qvm-shutdown --wait 'template-signal'",
            "sudo qubesctl state.apply 'signal.create'",
        ]

    def test_dry_run_never_inserts_shutdown(self):
        manifest = {
            "steps": [
                {"state": "signal.clone", "target": "dom0"},
                {"state": "signal.repo", "target": "template"},
                {"state": "signal.create", "target": "dom0"},
            ]
        }
        commands, err = build_formula_commands("signal", manifest, test=True)
        assert err is None
        assert not any("qvm-shutdown" in c for c in commands)
        assert all(c.endswith("test=True") for c in commands)

    def test_multi_target_formula_shuts_down_template_before_appvm_step(self):
        # A step targeting the qube itself (not the template, not dom0)
        # after the template was touched must be preceded by exactly one
        # shutdown of that template.
        manifest = {
            "steps": [
                {"state": "mullvad.clone", "target": "dom0"},
                {"state": "mullvad.repo", "target": "template"},
                {"state": "mullvad.create", "target": "dom0"},
                {"state": "mullvad.configure", "target": "sys-mullvad"},
            ]
        }
        commands, err = build_formula_commands("mullvad", manifest, test=False)
        assert err is None
        shutdown_idx = next(i for i, c in enumerate(commands) if "qvm-shutdown" in c)
        create_idx = next(i for i, c in enumerate(commands) if "mullvad.create'" in c)
        configure_idx = next(i for i, c in enumerate(commands) if "mullvad.configure" in c)
        assert shutdown_idx < create_idx < configure_idx
        assert sum("qvm-shutdown" in c for c in commands) == 1

    def test_malicious_step_blocks_all_commands(self):
        # A single invalid step must prevent the whole formula from
        # producing any commands at all, not just skip that one step.
        manifest = {
            "steps": [
                {"state": "signal.clone", "target": "dom0"},
                {"state": "other_formula.dangerous", "target": "dom0"},
            ]
        }
        commands, err = build_formula_commands("signal", manifest, test=False)
        assert commands is None
        assert err is not None

    def test_empty_steps_yields_no_commands_and_no_error(self):
        commands, err = build_formula_commands("empty", {"steps": []}, test=False)
        assert commands == []
        assert err is None


class TestFormulaFingerprint:
    """The Install test-gate compares fingerprints, not formula names, so
    that re-copying a changed formula over an already-tested one properly
    invalidates the gate instead of silently staying unlocked."""

    def test_identical_input_gives_identical_fingerprint(self):
        manifest = {"steps": [{"state": "signal.clone", "target": "dom0"}]}
        sls = "signal_clone:\n  qvm.clone:\n    - name: template-signal"
        assert formula_fingerprint(manifest, sls) == formula_fingerprint(manifest, sls)

    def test_different_sls_content_gives_different_fingerprint(self):
        manifest = {"steps": [{"state": "signal.clone", "target": "dom0"}]}
        sls_a = "signal_clone:\n  qvm.clone:\n    - name: template-signal"
        sls_b = sls_a + "\n  cmd.run:\n    - name: rm -rf /"
        assert formula_fingerprint(manifest, sls_a) != formula_fingerprint(manifest, sls_b)

    def test_different_manifest_gives_different_fingerprint(self):
        sls = "signal_clone:\n  qvm.clone:\n    - name: template-signal"
        manifest_a = {"steps": [{"state": "signal.clone", "target": "dom0"}]}
        manifest_b = {"steps": [{"state": "signal.clone", "target": "template"}]}
        assert formula_fingerprint(manifest_a, sls) != formula_fingerprint(manifest_b, sls)


class TestValidateCryptpoolName:
    def test_valid_name_ok(self):
        assert validate_cryptpool_name("mysecrets") is None

    def test_empty_name_rejected(self):
        assert validate_cryptpool_name("") is not None

    def test_shell_metacharacters_rejected(self):
        assert validate_cryptpool_name("my; rm -rf /") is not None

    def test_spaces_rejected(self):
        assert validate_cryptpool_name("my pool") is not None

    def test_collision_with_existing_pool_rejected(self):
        err = validate_cryptpool_name("mysecrets", existing_pool_names=["mysecrets"])
        assert err is not None and "pool" in err

    def test_collision_with_existing_qube_rejected(self):
        # Regression test: a pool named "vault" once collided with a stock
        # QubesOS "vault" AppVM and got matched as if it were pool content.
        err = validate_cryptpool_name("vault", existing_qube_names=["vault"])
        assert err is not None and "vault" in err


class TestCryptpoolScripts:
    """These check the generated shell is syntactically valid and free of
    unquoted interpolation - not that cryptsetup/LVM actually behave a
    certain way (no real block devices available in a unit test)."""

    def _assert_valid_bash(self, script):
        result = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    def test_create_script_is_valid_bash(self):
        self._assert_valid_bash(build_cryptpool_create_script("mysecrets", 5))

    def test_create_script_uses_batch_mode_not_interactive_confirm(self):
        # --batch-mode skips cryptsetup's own "Are you sure? (Type 'yes'...)"
        # prompt - the GUI's confirm dialog already covers that, and a
        # script that still expects an interactive "yes" would hang
        # forever waiting for input nothing ever supplies.
        script = build_cryptpool_create_script("mysecrets", 5)
        assert "--batch-mode" in script

    def test_create_script_never_uses_absolute_resize(self):
        assert "--size" not in build_dom0_resize_script(5)

    def test_create_script_unregisters_pool_at_the_end(self):
        # Regression test: create used to register the pool (qvm-pool
        # --add) but never unregister it, even though it locks the
        # underlying LUKS/LVM right after - leaving a "ghost" registration
        # that made a freshly-created, actually-locked pool look "open"
        # to anything checking qvm-pool --list (e.g. the GUI's status dot).
        script = build_cryptpool_create_script("mysecrets", 5)
        add_idx = script.index("qvm-pool --add")
        remove_idx = script.index("qvm-pool --remove 'mysecrets'")
        assert remove_idx > add_idx, "must unregister after registering, not before"
        # And it must come after the lock-down steps, not before them.
        assert script.index("cryptsetup close") < remove_idx
        assert script.index("losetup -d") < remove_idx

    def test_open_script_is_valid_bash(self):
        self._assert_valid_bash(build_cryptpool_open_script("mysecrets", ["vm1", "vm2"]))

    def test_open_script_handles_no_member_qubes(self):
        self._assert_valid_bash(build_cryptpool_open_script("mysecrets", []))

    def test_open_script_only_registers_if_not_already_registered(self):
        # Closing no longer unregisters a pool with member qubes, so a
        # re-open has to tolerate finding it already in qvm-pool --list -
        # qvm-pool --add on an already-registered name fails otherwise.
        script = build_cryptpool_open_script("mysecrets", [])
        assert "if ! qvm-pool --list" in script
        assert "grep -qx 'mysecrets'" in script

    def test_open_script_clears_internal_flag_on_members(self):
        script = build_cryptpool_open_script("mysecrets", ["mysecretvm"])
        assert "qvm-features 'mysecretvm' internal '' " in script

    def test_open_script_refreshes_appmenus_on_members(self):
        script = build_cryptpool_open_script("mysecrets", ["mysecretvm"])
        assert "qvm-appmenus --update 'mysecretvm'" in script

    def test_open_script_with_dangerous_vm_name_stays_quoted(self):
        script = build_cryptpool_open_script("mysecrets", ["a; rm -rf /"])
        self._assert_valid_bash(script)
        assert "qvm-features 'a; rm -rf /' internal ''" in script

    def test_close_script_is_valid_bash(self):
        self._assert_valid_bash(build_cryptpool_close_script("mysecrets", ["vm1", "vm2"]))

    def test_close_script_does_not_unregister_pool(self):
        # Found live: qvm-pool --remove refuses to run while any qube
        # still has volumes in the pool ("Storage pool is in use"),
        # running or not - so closing a pool that actually has qubes in
        # it would always hit that error. The pool stays registered for
        # its whole life instead; is_open comes from the LUKS mapper's
        # own state (list_cryptpools()), not from qvm-pool --list.
        script = build_cryptpool_close_script("mysecrets", ["vm1"])
        assert "qvm-pool --remove" not in script
        assert "qvm-pool" not in script

    def test_close_script_handles_no_member_qubes(self):
        self._assert_valid_bash(build_cryptpool_close_script("mysecrets", []))

    def test_remove_script_is_valid_bash(self):
        self._assert_valid_bash(build_cryptpool_remove_script("mysecrets", ["vm1", "vm2"]))

    def test_remove_script_deletes_only_named_qubes(self):
        script = build_cryptpool_remove_script("mysecrets", ["testvm"])
        assert "qvm-remove --force 'testvm'" in script

    def test_remove_script_with_dangerous_vm_name_stays_quoted(self):
        # Regression guard: a qube name is data, not trusted shell syntax,
        # even though it came from our own qubes_in_pool() detection.
        script = build_cryptpool_remove_script("mysecrets", ["a; rm -rf /"])
        self._assert_valid_bash(script)
        assert "qvm-remove --force 'a; rm -rf /'" in script

    def test_dom0_resize_script_is_relative_growth(self):
        script = build_dom0_resize_script(10)
        assert "-L +10G" in script
        assert "--size" not in script


class TestSafeRemoteTarExtractScript:
    """A qube offering formulas/files to copy is not assumed trustworthy -
    these tests build real tar archives (one benign, one carrying a
    symlink member) and run the actual generated script against them
    through a real shell, standing in for the 'qvm-run ... > file' line
    with a plain 'cat' of a local file. Guards against a regression of
    CVE-2025-45582 (tar symlink path-traversal bypass)."""

    def _run_against_local_archive(self, tmp_path, archive_path, use_sudo=False):
        script = build_safe_remote_tar_extract_script(
            "myqube", "/remote/parent", "payload", str(tmp_path / "dest"), use_sudo=use_sudo
        )
        # Swap the qvm-run fetch line for a local file read - everything
        # after that point (the validation and extraction) runs for real.
        script = script.replace(
            "qvm-run --pass-io 'myqube' 'tar czf - -C '\\''/remote/parent'\\'' '\\''payload'\\''' > \"$TMP\"",
            f'cat {archive_path} > "$TMP"',
        )
        assert 'cat ' in script, "fetch-line substitution didn't match - test is stale"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    def test_is_valid_bash(self):
        script = build_safe_remote_tar_extract_script("myqube", "/parent", "name", "/dest", use_sudo=True)
        result = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    def test_sudo_only_when_requested(self):
        assert "sudo tar xzf" in build_safe_remote_tar_extract_script("q", "p", "n", "d", use_sudo=True)
        assert "sudo tar xzf" not in build_safe_remote_tar_extract_script("q", "p", "n", "d", use_sudo=False)

    def test_dangerous_names_stay_quoted(self):
        script = build_safe_remote_tar_extract_script(
            "q; rm -rf /", "/parent'; touch /tmp/pwned; '", "name", "/dest", use_sudo=True
        )
        result = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    def test_benign_archive_extracts(self, tmp_path):
        payload_dir = tmp_path / "payload"
        payload_dir.mkdir()
        (payload_dir / "clone.sls").write_text("clone: {}")
        archive = tmp_path / "safe.tar.gz"
        subprocess.run(["tar", "czf", str(archive), "-C", str(tmp_path), "payload"], check=True)

        result = self._run_against_local_archive(tmp_path, archive)
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "dest" / "payload" / "clone.sls").exists()

    def test_archive_with_symlink_is_rejected(self, tmp_path):
        payload_dir = tmp_path / "payload"
        payload_dir.mkdir()
        (payload_dir / "evil_link").symlink_to("../../../../etc")
        archive = tmp_path / "evil.tar.gz"
        subprocess.run(["tar", "czf", str(archive), "-C", str(tmp_path), "payload"], check=True)

        result = self._run_against_local_archive(tmp_path, archive)
        assert result.returncode != 0
        assert "symlink" in result.stderr.lower()
        assert not (tmp_path / "dest").exists() or not any((tmp_path / "dest").iterdir())

    def test_member_beside_the_requested_name_is_not_extracted(self, tmp_path):
        (tmp_path / "payload").mkdir()
        (tmp_path / "payload" / "init.sls").write_text("payload: {}")
        (tmp_path / "top.sls").write_text("base: {'*': [payload]}")
        archive = tmp_path / "beside.tar.gz"
        subprocess.run(["tar", "czf", str(archive), "-C", str(tmp_path), "top.sls", "payload"], check=True)

        result = self._run_against_local_archive(tmp_path, archive)
        assert result.returncode == 0, result.stderr
        assert os.listdir(tmp_path / "dest") == ["payload"]
        assert (tmp_path / "dest" / "payload" / "init.sls").read_text() == "payload: {}"

    def test_hard_link_member_is_rejected(self, tmp_path):
        (tmp_path / "payload").mkdir()
        (tmp_path / "secret").write_text("the qube's copy")
        os.link(tmp_path / "secret", tmp_path / "payload" / "notes.txt")
        archive = tmp_path / "hardlink.tar.gz"
        subprocess.run(["tar", "czf", str(archive), "-C", str(tmp_path), "secret", "payload"], check=True)
        (tmp_path / "dest").mkdir()
        (tmp_path / "dest" / "secret").write_text("dom0's own")

        result = self._run_against_local_archive(tmp_path, archive)
        assert result.returncode != 0
        assert "hard link" in result.stderr
        assert not (tmp_path / "dest" / "payload").exists()

    def test_symlink_in_a_truncated_archive_is_not_extracted(self, tmp_path):
        (tmp_path / "payload").mkdir()
        (tmp_path / "payload" / "link").symlink_to("../../outside")
        (tmp_path / "payload" / "zz_data").write_bytes(os.urandom(256 * 1024))
        archive = tmp_path / "truncated.tar.gz"
        subprocess.run(["tar", "czf", str(archive), "--sort=name", "-C", str(tmp_path), "payload"], check=True)
        archive.write_bytes(archive.read_bytes()[: archive.stat().st_size // 2])

        result = self._run_against_local_archive(tmp_path, archive)
        assert result.returncode != 0
        assert not (tmp_path / "dest").exists()


class TestEphemeralpoolCloneName:
    """qvm-clone rejects names over 31 chars ("VM name must be shorter
    than 32 characters") - found live against a 25-char template plus
    the 10-char "-ephemeral" suffix."""

    def test_full_suffix_kept_when_it_fits(self):
        assert ephemeralpool_clone_name("mytemplate") == "mytemplate-ephemeral"

    def test_truncates_base_name_when_too_long(self):
        # the exact real case: 25 chars + "-ephemeral" (10) = 35, over
        # Qubes' 31-char limit. The template name is shortened, but the
        # "-ephemeral" suffix - the visual cue this VM gets wiped every
        # shutdown - is always kept in full, never abbreviated.
        name = ephemeralpool_clone_name("whonix-workstation-18-dvm")
        assert len(name) <= MAX_VM_NAME_LEN
        assert name == "whonix-workstation-18-ephemeral"
        assert name.endswith("-ephemeral")

    def test_never_exceeds_limit_for_a_31_char_name(self):
        longest_possible = "a" * MAX_VM_NAME_LEN
        result = ephemeralpool_clone_name(longest_possible)
        assert len(result) <= MAX_VM_NAME_LEN
        assert result.endswith("-ephemeral")

    def test_boundary_exactly_fits(self):
        # MAX_VM_NAME_LEN(31) - len("-ephemeral")(10) = 21
        boundary_name = "a" * 21
        assert ephemeralpool_clone_name(boundary_name) == boundary_name + "-ephemeral"
        one_over = "a" * 22
        result = ephemeralpool_clone_name(one_over)
        assert len(result) <= MAX_VM_NAME_LEN
        assert result == ("a" * 21) + "-ephemeral"
        assert result.endswith("-ephemeral")


class TestEphemeralpoolScripts:
    """Same approach as TestCryptpoolScripts: checks the generated shell
    is syntactically valid and free of unquoted interpolation - not that
    cryptsetup/LVM/systemd actually behave a certain way (no real block
    devices or systemd instance available in a unit test)."""

    def _assert_valid_bash(self, script):
        result = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr

    def test_create_script_is_valid_bash(self):
        self._assert_valid_bash(build_ephemeralpool_create_script(6))

    def test_create_script_has_set_dash_e(self):
        # Missing -e was a real bug class in the community guide this was
        # adapted from: a failed pvcreate/vgcreate/lvcreate/cryptsetup
        # step wouldn't abort, letting a broken pool register anyway.
        script = build_ephemeralpool_create_script(6)
        assert "set -euo pipefail" in script

    def test_create_script_uses_long_flag_add_with_comma_list(self):
        # qvm-pool add (bareword, repeated -o) is what the community
        # guide uses and silently drops thin_pool on at least one real
        # qubesd version (confirmed live: "missing required driver
        # options: thin_pool"). qvm-pool --add with a single comma-list
        # -o is the same convention build_cryptpool_create_script already
        # uses successfully - deliberately kept consistent, not re-guessed.
        script = build_ephemeralpool_create_script(6)
        assert "qvm-pool --add" in script
        assert "qvm-pool add " not in script
        assert "volume_group=" in script and ",thin_pool=thin_pool" in script

    def test_create_script_verifies_pool_registration(self):
        script = build_ephemeralpool_create_script(6)
        assert "grep -qx" in script
        assert "exit 1" in script

    def test_create_script_has_amnesiac_short_circuit(self):
        script = build_ephemeralpool_create_script(6)
        assert "findmnt" in script
        assert "overlay|/dev/zram0" in script

    def test_create_script_uses_relative_size(self):
        script = build_ephemeralpool_create_script(6)
        assert "'6G'" in script

    def test_create_script_refuses_if_pool_already_registered(self):
        # cryptsetup luksFormat runs before qvm-pool --add - without an
        # upfront existence check, a second create would reformat (and
        # destroy) an already-existing pool's container before the
        # ensuing --add failure (name taken) ever surfaced.
        script = build_ephemeralpool_create_script(6)
        already_exists_check = script.split("ROOT_DEV=")[0]
        assert "qvm-pool --list" in already_exists_check
        assert "grep -qx 'ephemeral_pool'" in already_exists_check
        assert "exit 1" in already_exists_check

    def test_clone_script_is_valid_bash(self):
        self._assert_valid_bash(
            build_ephemeralpool_clone_script([("t1", "t1-ephemeral"), ("t2", "t2-eph")])
        )

    def test_clone_script_tracks_failures(self):
        script = build_ephemeralpool_clone_script([("t1", "t1-ephemeral")])
        assert "failures=0" in script
        assert "failures=$((failures+1))" in script
        assert 'if [ "$failures" -gt 0 ]; then' in script
        assert "exit 1" in script

    def test_clone_script_with_dangerous_vm_name_stays_quoted(self):
        script = build_ephemeralpool_clone_script([("a; rm -rf /", "a-eph")])
        self._assert_valid_bash(script)
        assert "'a; rm -rf /'" in script

    def test_destroy_script_is_valid_bash(self):
        self._assert_valid_bash(build_ephemeralpool_destroy_script(["vm1-ephemeral", "vm2-ephemeral"]))

    def test_destroy_script_handles_no_member_qubes(self):
        self._assert_valid_bash(build_ephemeralpool_destroy_script([]))

    def test_destroy_script_does_not_silently_swallow_remove_failure(self):
        # Must NOT be a bare `qvm-remove --force vm1 2>/dev/null || true` -
        # a failed removal has to be visible, not swallowed, even though
        # teardown of the rest still proceeds (it also runs unattended
        # on shutdown).
        script = build_ephemeralpool_destroy_script(["vm1-ephemeral"])
        assert "qvm-remove --force 'vm1-ephemeral'" in script
        assert "Failed to remove vm1-ephemeral" in script

    def test_destroy_script_with_dangerous_vm_name_stays_quoted(self):
        script = build_ephemeralpool_destroy_script(["a; rm -rf /-ephemeral"])
        self._assert_valid_bash(script)
        assert "qvm-remove --force 'a; rm -rf /-ephemeral'" in script

    def test_destroy_script_refuses_member_without_ephemeral_suffix(self):
        # member_qubes comes from qubes_in_pool(), which only looks at
        # where a qube's storage lives - ephemeral_pool is a plain,
        # selectable pool (e.g. from Create Qube), so anything could end
        # up with a volume in it. A name this tool wouldn't have created
        # itself must refuse teardown outright, not force-remove it.
        script = build_ephemeralpool_destroy_script(["someones-vm"])
        self._assert_valid_bash(script)
        assert "qvm-remove" not in script
        assert "exit 1" in script

    def test_destroy_script_refuses_whole_batch_if_any_member_is_unexpected(self):
        # One unrelated qube in the pool must block teardown of the
        # legitimate members too - partial automated teardown of a pool
        # in an unexpected state is worse than refusing outright.
        script = build_ephemeralpool_destroy_script(["template1-ephemeral", "someones-vm"])
        assert "qvm-remove --force 'template1-ephemeral'" not in script
        assert "exit 1" in script

    def test_save_selection_script_is_valid_bash(self):
        self._assert_valid_bash(
            build_ephemeralpool_save_selection_script(selected=["a"], deselected=["b"])
        )

    def test_save_selection_script_has_visible_confirmation(self):
        # qvm-features is silent on success (verified live) - each call
        # needs its own echo, otherwise a successful run looks identical
        # to a stuck/frozen one in the log view.
        script = build_ephemeralpool_save_selection_script(selected=["a"], deselected=["b"])
        assert "ephemeral-pool-selected 1 && echo 'a: selection added'" in script
        assert "ephemeral-pool-selected '' && echo 'b: selection removed'" in script

    def test_save_selection_script_with_dangerous_vm_name_stays_quoted(self):
        script = build_ephemeralpool_save_selection_script(
            selected=["a; rm -rf /"], deselected=[]
        )
        self._assert_valid_bash(script)
        assert "'a; rm -rf /'" in script

    def test_save_size_script_is_valid_bash(self):
        self._assert_valid_bash(build_ephemeralpool_save_size_script(6))

    def test_save_size_script_targets_dom0_not_a_vm(self):
        # Size isn't per-template, so it's stored on dom0 itself, unlike
        # the selection flag which is stored per-VM.
        script = build_ephemeralpool_save_size_script(6)
        assert "qvm-features dom0 'ephemeral-pool-size-gb' '6'" in script

    def test_save_size_script_has_visible_confirmation(self):
        # Same silent-on-success reasoning as save_selection - a
        # successful run must look different from a stuck one.
        script = build_ephemeralpool_save_size_script(6)
        assert "&& echo 'Ephemeral pool size saved: 6 GB'" in script

    def test_save_size_script_coerces_to_int(self):
        # QSpinBox.value() is already an int, but this guards against a
        # stray float ever reaching the shell command unrounded.
        script = build_ephemeralpool_save_size_script(6.0)
        assert "'6'" in script
        assert "'6.0'" not in script

    def test_systemd_unit_accepts_full_command_lines(self):
        unit = build_ephemeralpool_systemd_unit(
            "python3 -m qubes_helper.ephemeralpool_boot create",
            "python3 -m qubes_helper.ephemeralpool_boot destroy",
        )
        assert "ExecStart=python3 -m qubes_helper.ephemeralpool_boot create" in unit
        assert "ExecStop=python3 -m qubes_helper.ephemeralpool_boot destroy" in unit

    def test_systemd_unit_has_no_execstartpre_swallowing_pre_cleanup_errors(self):
        unit = build_ephemeralpool_systemd_unit("create-cmd", "destroy-cmd")
        assert "ExecStartPre" not in unit

    def test_systemd_unit_sets_working_directory_to_the_real_package_location(self):
        # Found live: "python3 -m qubes_helper..." resolves fine when the
        # GUI launches it (implicit cwd/PYTHONPATH from how it was
        # started), but a systemd service starts with neither, so
        # ExecStart failed with "No module named 'qubes_helper'" at boot
        # without an explicit WorkingDirectory.
        import os
        unit = build_ephemeralpool_systemd_unit("create-cmd", "destroy-cmd")
        assert "WorkingDirectory=" in unit
        wd = next(line.split("=", 1)[1] for line in unit.splitlines() if line.startswith("WorkingDirectory="))
        assert os.path.isdir(os.path.join(wd, "qubes_helper"))

    def test_install_service_script_is_valid_bash(self):
        unit = build_ephemeralpool_systemd_unit("create-cmd", "destroy-cmd")
        self._assert_valid_bash(build_ephemeralpool_install_service_script(unit))

    def test_install_service_script_enables_but_does_not_start(self):
        unit = build_ephemeralpool_systemd_unit("create-cmd", "destroy-cmd")
        script = build_ephemeralpool_install_service_script(unit)
        assert "systemctl enable" in script
        assert "systemctl start" not in script
        assert "--now" not in script

    def test_uninstall_service_script_is_valid_bash(self):
        self._assert_valid_bash(build_ephemeralpool_uninstall_service_script())

    def test_uninstall_service_script_disables_and_removes(self):
        script = build_ephemeralpool_uninstall_service_script()
        assert "systemctl disable" in script
        assert "rm -f" in script


class TestScreenshotMetadata:
    def _make_test_rgba(self, width=16, height=12):
        return bytes([200, 50, 50, 255]) * (width * height)

    def test_save_and_verify_clean_roundtrip(self):
        width, height = 16, 12
        rgba = self._make_test_rgba(width, height)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shot.png")
            save_clean_png(width, height, rgba, path)
            assert os.path.exists(path)
            ok, chunks = verify_png_is_clean(path)
            assert ok, f"expected clean, got chunks: {chunks}"
            assert set(chunks) <= {"IHDR", "IDAT", "IEND", "PLTE", "tRNS"}

    def test_save_clean_png_rejects_mismatched_buffer_size(self):
        with pytest.raises(ValueError):
            save_clean_png(10, 10, b"\x00" * 5, "/tmp/should-not-be-created.png")

    def test_verify_rejects_a_real_pillow_file_with_text_metadata(self):
        # Proves the verifier isn't a no-op: builds a PNG the "wrong" way
        # (through Pillow with an explicit text chunk attached, the way a
        # careless save could produce one) and confirms it's flagged.
        from PIL import Image, PngImagePlugin

        width, height = 8, 8
        rgba = self._make_test_rgba(width, height)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "contaminated.png")
            img = Image.frombytes("RGBA", (width, height), rgba)
            info = PngImagePlugin.PngInfo()
            info.add_text("Comment", "made with SomeScreenshotTool 1.0")
            img.save(path, "PNG", pnginfo=info)

            ok, chunks = verify_png_is_clean(path)
            assert not ok, f"expected contamination to be caught, chunks: {chunks}"
            assert "tEXt" in chunks

    def test_verify_rejects_time_chunk(self):
        # Proves tIME is caught too, not just tEXt - and that the scanner
        # catches an extra chunk inserted mid-stream (right after IHDR),
        # not only one tacked on at the end.
        import struct
        import zlib

        from PIL import Image

        width, height = 8, 8
        rgba = self._make_test_rgba(width, height)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "with_time.png")
            img = Image.frombytes("RGBA", (width, height), rgba)
            img.save(path, "PNG")
            with open(path, "rb") as f:
                data = f.read()
            ihdr_end = data.index(b"IHDR") + 4 + 13 + 4  # type+data(13 bytes)+crc
            time_chunk_data = bytes(7)  # year(2) month day hour min sec
            crc = zlib.crc32(b"tIME" + time_chunk_data) & 0xFFFFFFFF
            fake_time_chunk = (
                struct.pack(">I", len(time_chunk_data)) + b"tIME" + time_chunk_data + struct.pack(">I", crc)
            )
            tampered = data[:ihdr_end] + fake_time_chunk + data[ihdr_end:]
            tampered_path = os.path.join(tmp, "tampered.png")
            with open(tampered_path, "wb") as f:
                f.write(tampered)

            ok, chunks = verify_png_is_clean(tampered_path)
            assert not ok
            assert "tIME" in chunks

    def test_verify_rejects_non_png_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "not_a_png.png")
            with open(path, "wb") as f:
                f.write(b"this is not a png file at all")
            ok, chunks = verify_png_is_clean(path)
            assert not ok
            assert chunks == []

    def test_filename_is_generic_and_unique(self):
        names = {generate_screenshot_filename() for _ in range(20)}
        assert len(names) == 20, "expected all filenames to be unique"
        for name in names:
            assert name.startswith("screenshot-")
            assert name.endswith(".png")

    def test_parse_xdotool_geometry_valid(self):
        output = "WINDOW=12582915\nX=100\nY=200\nWIDTH=800\nHEIGHT=600\nSCREEN=0\n"
        result = parse_xdotool_geometry(output)
        assert result == {"X": 100, "Y": 200, "WIDTH": 800, "HEIGHT": 600, "SCREEN": 0}

    def test_parse_xdotool_geometry_missing_fields_raises(self):
        with pytest.raises(ValueError):
            parse_xdotool_geometry("WINDOW=123\nX=10\n")

    def test_parse_xdotool_geometry_ignores_junk_lines(self):
        output = "Window 12582915\n  X=5\nY=6\nWIDTH=7\nHEIGHT=8\n\n"
        result = parse_xdotool_geometry(output)
        assert result == {"X": 5, "Y": 6, "WIDTH": 7, "HEIGHT": 8}
