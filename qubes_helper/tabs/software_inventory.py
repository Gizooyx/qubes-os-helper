# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Software Inventory tab: list installed packages or search available
ones in dom0 or any qube, install/uninstall by clicking results, plus a
one-click "Common extras" section for what a freshly-created minimal
template usually lacks."""

import logging
import re

from PyQt6 import QtGui, QtWidgets

from qubes_helper.core import _shquote, extract_pkg_name, list_qubes
from qubes_helper.widgets import CommandRunner, LogView, qube_combo_refresh

log = logging.getLogger("qubes_helper")

# Commonly missing on a fresh minimal template: passwordless sudo (this
# tool itself installs via 'qvm-run -u root', so it works either way -
# this is for using sudo directly in the qube's own terminal afterwards),
# audio, USB passthrough, file manager, browser, terminal, a text editor,
# a password manager. Package names below are Debian-style; only the
# browser really differs from Fedora (firefox-esr vs firefox).
QUBES_EXTRAS = [
    ("Passwordless sudo (qubes-core-agent-passwordless-root)", ["qubes-core-agent-passwordless-root"]),
    ("Audio (pipewire-qubes)", ["pipewire-qubes"]),
    ("USB devices (qubes-usb-proxy)", ["qubes-usb-proxy"]),
    ("File manager (Thunar)", ["thunar", "qubes-core-agent-thunar"]),
    ("Browser (Firefox ESR)", ["firefox-esr"]),
    ("Terminal (xfce4-terminal)", ["xfce4-terminal"]),
    ("Text editor (Mousepad)", ["mousepad"]),
    ("Password manager (KeePassXC)", ["keepassxc"]),
]


class SoftwareInventoryTab(QtWidgets.QWidget):
    """Lists installed packages for dom0 or a chosen qube, with a live search filter."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.query_runner = None
        self.install_runner = None
        self.all_lines = []
        self._build_ui()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        top_row = QtWidgets.QHBoxLayout()
        top_row.addWidget(QtWidgets.QLabel("Target:"))
        self.target_combo = QtWidgets.QComboBox()
        qube_combo_refresh(self.target_combo)
        self.target_combo.insertItem(0, "dom0", "dom0")
        self.target_combo.setCurrentIndex(0)
        top_row.addWidget(self.target_combo, stretch=1)
        refresh_qubes_btn = QtWidgets.QPushButton("Refresh qube list")
        refresh_qubes_btn.clicked.connect(self._refresh_targets)
        top_row.addWidget(refresh_qubes_btn)
        list_btn = QtWidgets.QPushButton("List installed packages")
        list_btn.clicked.connect(self._run_list)
        top_row.addWidget(list_btn)
        layout.addLayout(top_row)

        extras_box = QtWidgets.QGroupBox("Common qube/template extras (one click)")
        extras_layout = QtWidgets.QVBoxLayout(extras_box)

        self.extras_checks = []
        extras_grid = QtWidgets.QGridLayout()
        columns = 2
        for i, (label, pkgs) in enumerate(QUBES_EXTRAS):
            cb = QtWidgets.QCheckBox(label)
            cb.setToolTip(label)
            extras_grid.addWidget(cb, i // columns, i % columns)
            self.extras_checks.append((cb, pkgs))
        extras_layout.addLayout(extras_grid)

        extras_install_btn = QtWidgets.QPushButton("Install checked")
        extras_install_btn.clicked.connect(self._run_extras_install)
        extras_layout.addWidget(extras_install_btn)
        self.extras_install_btn = extras_install_btn

        layout.addWidget(extras_box)

        search_row = QtWidgets.QHBoxLayout()
        search_row.addWidget(QtWidgets.QLabel("Search available packages:"))
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("keyword (not just installed - looks at the package repos)")
        search_row.addWidget(self.search_edit, stretch=1)
        search_btn = QtWidgets.QPushButton("Search")
        search_btn.clicked.connect(self._run_search)
        search_row.addWidget(search_btn)
        layout.addLayout(search_row)

        self.filter_edit = QtWidgets.QLineEdit()
        self.filter_edit.setPlaceholderText("Filter (type to search)...")
        self.filter_edit.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_edit)

        self.result_list = QtWidgets.QListWidget()
        mono = QtGui.QFont("Monospace")
        mono.setStyleHint(QtGui.QFont.StyleHint.TypeWriter)
        self.result_list.setFont(mono)
        self.result_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result_list.setToolTip(
            "Ctrl/Shift-click to select one or more packages here, then use Install/Uninstall below - "
            "no need to type the name manually."
        )
        layout.addWidget(self.result_list, stretch=1)

        self.status_label = QtWidgets.QLabel("")
        layout.addWidget(self.status_label)

        install_box = QtWidgets.QGroupBox("Install / Uninstall")
        install_layout = QtWidgets.QFormLayout(install_box)

        self.pkg_edit = QtWidgets.QLineEdit()
        self.pkg_edit.setPlaceholderText(
            "only needed if nothing is selected above - space/comma separated for several"
        )
        install_layout.addRow("Package name(s):", self.pkg_edit)

        install_btn_row = QtWidgets.QHBoxLayout()
        install_pkg_btn = QtWidgets.QPushButton("Install")
        install_pkg_btn.clicked.connect(self._run_install)
        install_btn_row.addWidget(install_pkg_btn)
        uninstall_pkg_btn = QtWidgets.QPushButton("Uninstall")
        uninstall_pkg_btn.clicked.connect(self._run_uninstall)
        install_btn_row.addWidget(uninstall_pkg_btn)
        install_layout.addRow(install_btn_row)

        note = QtWidgets.QLabel(
            "Click one or more results above (Ctrl/Shift-click for several) and hit Install/"
            "Uninstall directly - the field is only a manual fallback. dom0 always installs via "
            "'sudo qubes-dom0-update' (the only supported way - dom0 has no direct network access) "
            "and removes via 'sudo dnf remove'. For a qube, if you pick an AppVM/DispVM instead of "
            "its template, you'll be offered to install into the template instead - anything "
            "installed directly into a non-template qube is lost on its next restart."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: gray; font-style: italic;")
        install_layout.addRow(note)

        layout.addWidget(install_box)

        self.install_log = LogView()
        self.install_log.setMaximumBlockCount(200)
        self.install_log.setFixedHeight(90)
        layout.addWidget(self.install_log)

        self.list_btn = list_btn
        self.search_btn = search_btn
        self.install_pkg_btn = install_pkg_btn
        self.uninstall_pkg_btn = uninstall_pkg_btn

    def _refresh_targets(self):
        current = self.target_combo.currentData()
        qube_combo_refresh(self.target_combo)
        self.target_combo.insertItem(0, "dom0", "dom0")
        idx = self.target_combo.findData(current)
        self.target_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _run_list(self):
        target = self.target_combo.currentData()
        if not target:
            return
        if target == "dom0":
            cmd = "rpm -qa | sort"
        else:
            # Try Debian-style first, fall back to Fedora-style, so this
            # works regardless of the qube's base distribution.
            cmd = f"qvm-run -p {_shquote(target)} 'dpkg -l 2>/dev/null | tail -n +6 || rpm -qa 2>/dev/null | sort'"
        self._run_query(cmd)

    def _run_search(self):
        target = self.target_combo.currentData()
        term = self.search_edit.text().strip()
        if not target or not term:
            QtWidgets.QMessageBox.warning(self, "No search term", "Please enter a keyword to search for.")
            return
        term_q = _shquote(term)
        if target == "dom0":
            # Untested whether --action=search is supported by your
            # qubes-dom0-update version - if this fails, use Install
            # below with the exact package name instead.
            cmd = f"sudo qubes-dom0-update --action=search {term_q}"
        else:
            cmd = f"qvm-run -p {_shquote(target)} 'apt-cache search {term_q} 2>/dev/null || dnf search {term_q} 2>/dev/null'"
        self._run_query(cmd)

    def _run_query(self, cmd):
        self.status_label.setText("Running...")
        self.list_btn.setEnabled(False)
        self.search_btn.setEnabled(False)
        self.all_lines = []
        self.result_list.clear()

        self.query_runner = CommandRunner([cmd], stop_on_failure=False)
        self.query_runner.output.connect(self._on_output)
        self.query_runner.finished.connect(self._on_finished)
        self.query_runner.start()

    def _on_output(self, text):
        for line in text.splitlines():
            if line.strip():
                self.all_lines.append(line)

    def _on_finished(self, success):
        self.list_btn.setEnabled(True)
        self.search_btn.setEnabled(True)
        self.status_label.setText(
            f"{len(self.all_lines)} lines - {'done' if success else 'finished with errors, see lines above'}"
        )
        self._apply_filter()

    def _apply_filter(self):
        needle = self.filter_edit.text().strip().lower()
        matches = [l for l in self.all_lines if not needle or needle in l.lower()]
        self.result_list.setUpdatesEnabled(False)
        self.result_list.clear()
        self.result_list.addItems(matches)
        self.result_list.setUpdatesEnabled(True)

    def _target_class(self, name):
        for n, state, klass in list_qubes():
            if n == name:
                return klass
        return None

    def _get_template_of(self, name):
        import subprocess
        try:
            r = subprocess.run(
                ["qvm-prefs", name, "template"], capture_output=True, text=True, timeout=10
            )
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()
        except Exception:
            log.debug("_get_template_of(%s) failed", name, exc_info=True)
        return None

    def _resolve_install_target(self, target):
        """If target is an AppVM/DispVM (not a template), offer to redirect
        onto its template instead - packages installed directly into a
        non-template qube don't survive its next restart. Returns the
        target to actually use, or None if the user cancelled."""
        if target == "dom0":
            return target
        klass = self._target_class(target)
        if not klass or klass == "TemplateVM":
            return target
        template = self._get_template_of(target)
        if not template:
            return target
        reply = QtWidgets.QMessageBox.question(
            self,
            "Install into the template instead?",
            f"'{target}' is a {klass}, not a template - anything installed directly there "
            f"is lost the next time it restarts.\n\n"
            f"Install into its template '{template}' instead, so it persists?",
            QtWidgets.QMessageBox.StandardButton.Yes
            | QtWidgets.QMessageBox.StandardButton.No
            | QtWidgets.QMessageBox.StandardButton.Cancel,
        )
        if reply == QtWidgets.QMessageBox.StandardButton.Cancel:
            return None
        if reply == QtWidgets.QMessageBox.StandardButton.Yes:
            return template
        return target

    def _selected_packages(self):
        """Package names to act on: whatever's selected in the results list
        takes priority, falling back to the manually-typed field."""
        items = self.result_list.selectedItems()
        if items:
            names = []
            for it in items:
                name = extract_pkg_name(it.text())
                if name and name not in names:
                    names.append(name)
            return names
        text = self.pkg_edit.text().strip()
        if not text:
            return []
        names = []
        for part in re.split(r"[\s,]+", text):
            if part and part not in names:
                names.append(part)
        return names

    def _confirm_package_action(self, verb, pkg_list, target):
        if target == "dom0":
            box = QtWidgets.QMessageBox(self)
            box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            box.setWindowTitle(f"{verb} in dom0?")
            box.setText(
                f"{verb} {pkg_list} in dom0 itself.\n\n"
                "This is your admin domain, not a disposable qube - an unrelated or "
                "load-bearing package removed (or a broken install) here can affect your "
                "whole system. Only continue if you're sure this is the right package name."
            )
            box.setStandardButtons(
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No
            )
            box.setDefaultButton(QtWidgets.QMessageBox.StandardButton.No)
            return box.exec() == QtWidgets.QMessageBox.StandardButton.Yes
        reply = QtWidgets.QMessageBox.question(
            self, f"{verb}?", f"{verb} {pkg_list} in '{target}' now?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        return reply == QtWidgets.QMessageBox.StandardButton.Yes

    def _run_extras_install(self):
        target = self.target_combo.currentData()
        if not target:
            QtWidgets.QMessageBox.warning(self, "No target", "Please select a target first.")
            return
        pkgs = []
        for cb, pkg_list in self.extras_checks:
            if cb.isChecked():
                for p in pkg_list:
                    if p not in pkgs:
                        pkgs.append(p)
        if not pkgs:
            QtWidgets.QMessageBox.warning(self, "Nothing checked", "Please check at least one extra to install.")
            return
        target = self._resolve_install_target(target)
        if not target:
            return
        pkg_list_str = ", ".join(pkgs)
        if not self._confirm_package_action("Install", pkg_list_str, target):
            return
        pkg_q = " ".join(_shquote(p) for p in pkgs)
        if target == "dom0":
            cmd = f"sudo qubes-dom0-update -y {pkg_q}"
        else:
            cmd = f"qvm-run -u root -p {_shquote(target)} 'apt-get install -y {pkg_q} 2>/dev/null || dnf install -y {pkg_q}'"
        self._run_install_cmd(cmd)

    def _run_install(self):
        target = self.target_combo.currentData()
        pkgs = self._selected_packages()
        if not target or not pkgs:
            QtWidgets.QMessageBox.warning(
                self, "Missing input",
                "Please choose a target, then either select package(s) above or type name(s) below.",
            )
            return
        target = self._resolve_install_target(target)
        if not target:
            return
        pkg_list = ", ".join(pkgs)
        if not self._confirm_package_action("Install", pkg_list, target):
            return
        pkg_q = " ".join(_shquote(p) for p in pkgs)
        if target == "dom0":
            cmd = f"sudo qubes-dom0-update -y {pkg_q}"
        else:
            cmd = f"qvm-run -u root -p {_shquote(target)} 'apt-get install -y {pkg_q} 2>/dev/null || dnf install -y {pkg_q}'"
        self._run_install_cmd(cmd)

    def _run_uninstall(self):
        target = self.target_combo.currentData()
        pkgs = self._selected_packages()
        if not target or not pkgs:
            QtWidgets.QMessageBox.warning(
                self, "Missing input",
                "Please choose a target, then either select package(s) above or type name(s) below.",
            )
            return
        target = self._resolve_install_target(target)
        if not target:
            return
        pkg_list = ", ".join(pkgs)
        if not self._confirm_package_action("Uninstall", pkg_list, target):
            return
        pkg_q = " ".join(_shquote(p) for p in pkgs)
        if target == "dom0":
            cmd = f"sudo dnf remove -y {pkg_q}"
        else:
            cmd = f"qvm-run -u root -p {_shquote(target)} 'apt-get remove -y {pkg_q} 2>/dev/null || dnf remove -y {pkg_q}'"
        self._run_install_cmd(cmd)

    def _run_install_cmd(self, cmd):
        self.install_log.clear()
        self.install_pkg_btn.setEnabled(False)
        self.uninstall_pkg_btn.setEnabled(False)
        self.extras_install_btn.setEnabled(False)
        self.install_runner = CommandRunner([cmd], stop_on_failure=True)
        self.install_runner.output.connect(self.install_log.append_text)
        self.install_runner.meta.connect(self.install_log.append_text)
        self.install_runner.finished.connect(self._on_install_finished)
        self.install_runner.start()

    def _on_install_finished(self, success):
        self.install_pkg_btn.setEnabled(True)
        self.uninstall_pkg_btn.setEnabled(True)
        self.extras_install_btn.setEnabled(True)
        self.install_log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
