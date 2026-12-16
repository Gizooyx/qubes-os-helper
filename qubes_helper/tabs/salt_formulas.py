# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Salt Formulas tab: auto-detects formulas present in a qube (a
qubes-helper.json manifest, or the legacy clone.top/create.top convention -
see the qubes-helper.json section in README.md), copies selected ones into
/srv/salt, then tests or installs from an equally auto-detected local list."""

import json
import logging

from PyQt6 import QtWidgets

from qubes_helper.core import (
    _shquote,
    build_formula_commands,
    build_safe_remote_tar_extract_script,
    detect_formulas,
    formula_fingerprint,
    formula_scan_snippet,
)
from qubes_helper.dialogs import FormulaPreviewDialog, RemoteBrowseDialog
from qubes_helper.widgets import CommandRunner, LogView, qube_combo_refresh

log = logging.getLogger("qubes_helper")


class SaltFormulaTab(QtWidgets.QWidget):
    """Formula names are always auto-detected, never typed by hand - avoids
    a free-text field that could reach a shell unquoted. Recognized via a
    qubes-helper.json manifest or the legacy clone.top/create.top
    convention. Real installs require a Test run this session first and
    always show a preview dialog before anything executes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._tested_formulas = {}  # formula name -> (fingerprint, success) of the last test run
        self._pending_test_formula = None
        self._pending_test_fingerprint = None
        self._last_kind = None
        self._build_ui()
        self._refresh_local_formulas()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        copy_box = QtWidgets.QGroupBox("Copy formula(s) from a qube into /srv/salt")
        copy_layout = QtWidgets.QFormLayout(copy_box)

        self.copy_qube_combo = QtWidgets.QComboBox()
        qube_combo_refresh(self.copy_qube_combo)
        refresh_row = QtWidgets.QHBoxLayout()
        refresh_row.addWidget(self.copy_qube_combo, stretch=1)
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.clicked.connect(lambda: qube_combo_refresh(self.copy_qube_combo))
        refresh_row.addWidget(refresh_btn)
        copy_layout.addRow("Source qube:", refresh_row)

        self.copy_parent_edit = QtWidgets.QLineEdit("/home/user/qubes-formulas")
        parent_row = QtWidgets.QHBoxLayout()
        parent_row.addWidget(self.copy_parent_edit, stretch=1)
        browse_parent_btn = QtWidgets.QPushButton("Browse...")
        browse_parent_btn.clicked.connect(self._browse_parent)
        parent_row.addWidget(browse_parent_btn)
        copy_layout.addRow("Folder in the qube (contains the formula subfolders):", parent_row)

        detect_btn = QtWidgets.QPushButton("Detect formulas")
        detect_btn.clicked.connect(self._run_detect)
        copy_layout.addRow(detect_btn)

        self.detected_list = QtWidgets.QListWidget()
        self.detected_list.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.detected_list.setToolTip(
            "Folders under the path above that have a qubes-helper.json manifest, "
            "or (legacy) contain clone.top/create.top - not just any subfolder."
        )
        self.detected_list.setMaximumHeight(100)
        copy_layout.addRow(self.detected_list)

        self.detect_status = QtWidgets.QLabel("")
        self.detect_status.setStyleSheet("color: gray; font-style: italic;")
        copy_layout.addRow(self.detect_status)

        copy_btn = QtWidgets.QPushButton("Copy selected into /srv/salt")
        copy_btn.clicked.connect(self._run_copy)
        copy_layout.addRow(copy_btn)

        layout.addWidget(copy_box)

        run_box = QtWidgets.QGroupBox("Test or install a formula (already in /srv/salt)")
        run_layout = QtWidgets.QFormLayout(run_box)

        formula_row = QtWidgets.QHBoxLayout()
        self.run_formula_combo = QtWidgets.QComboBox()
        formula_row.addWidget(self.run_formula_combo, stretch=1)
        refresh_local_btn = QtWidgets.QPushButton("Refresh")
        refresh_local_btn.clicked.connect(self._refresh_local_formulas)
        formula_row.addWidget(refresh_local_btn)
        run_layout.addRow("Formula:", formula_row)

        btn_row = QtWidgets.QHBoxLayout()
        test_btn = QtWidgets.QPushButton("Test (dry run)")
        test_btn.clicked.connect(self._run_test)
        btn_row.addWidget(test_btn)
        install_btn = QtWidgets.QPushButton("Install")
        install_btn.setStyleSheet("font-weight: bold;")
        install_btn.clicked.connect(self._run_install)
        btn_row.addWidget(install_btn)
        run_layout.addRow(btn_row)

        note = QtWidgets.QLabel(
            "Formulas are auto-detected from /srv/salt. Install is locked until Test "
            "has run this session, and always shows a review dialog with the exact "
            "commands first. A failed Test on a brand-new formula doesn't always mean "
            "a real problem - check the output above, then confirm if you're sure."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: gray; font-style: italic;")
        run_layout.addRow(note)

        layout.addWidget(run_box)

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

        self.test_btn = test_btn
        self.install_btn = install_btn
        self.copy_btn = copy_btn
        self.detect_btn = detect_btn

    def _browse_parent(self):
        qube = self.copy_qube_combo.currentData()
        if not qube:
            QtWidgets.QMessageBox.warning(self, "No qube", "Please choose a source qube first.")
            return
        start = self.copy_parent_edit.text().strip() or None
        path = RemoteBrowseDialog.get_path(self, qube, start_path=start)
        if path:
            self.copy_parent_edit.setText(path)

    def _run_detect(self):
        qube = self.copy_qube_combo.currentData()
        parent = self.copy_parent_edit.text().strip()
        if not qube or not parent:
            QtWidgets.QMessageBox.warning(self, "Missing input", "Please choose a qube and folder first.")
            return
        self.detect_status.setText("Scanning...")
        self.detect_btn.setEnabled(False)
        QtWidgets.QApplication.processEvents()
        inner = formula_scan_snippet(_shquote(parent))
        cmd = f"qvm-run -p {_shquote(qube)} {_shquote(inner)}"
        names, err = detect_formulas([], ["bash", "-c", cmd], untrusted=True)
        self.detect_btn.setEnabled(True)
        self.detected_list.clear()
        self.detected_list.addItems(names)
        if err:
            self.detect_status.setText(f"Scan failed: {err}")
        else:
            self.detect_status.setText(
                f"{len(names)} formula(s) found" if names else "No formulas found in that folder."
            )

    def _refresh_local_formulas(self):
        current = self.run_formula_combo.currentText()
        inner = formula_scan_snippet("/srv/salt")
        names, err = detect_formulas(["sudo", "bash", "-c"], [inner])
        self.run_formula_combo.clear()
        if err:
            log.warning("_refresh_local_formulas(): %s", err)
            return
        self.run_formula_combo.addItems(names)
        idx = self.run_formula_combo.findText(current)
        if idx >= 0:
            self.run_formula_combo.setCurrentIndex(idx)

    def _run_copy(self):
        qube = self.copy_qube_combo.currentData()
        parent = self.copy_parent_edit.text().strip()
        selected = [item.text() for item in self.detected_list.selectedItems()]
        if not qube or not parent or not selected:
            QtWidgets.QMessageBox.warning(
                self, "Missing input",
                "Please choose a qube and folder, then Detect and select at least one formula.",
            )
            return
        commands = [
            build_safe_remote_tar_extract_script(qube, parent, name, "/srv/salt", use_sudo=True)
            for name in selected
        ]
        self._start_runner(commands, stop_on_failure=False, kind="copy")

    def _read_local_manifest(self, formula_name):
        """Read /srv/salt/<name>/qubes-helper.json if present; otherwise
        synthesize the legacy clone/repo/create convention, but only for
        phases whose .top file actually exists - so a formula without,
        say, a repo step doesn't get one invented."""
        import subprocess
        path = f"/srv/salt/{formula_name}/qubes-helper.json"
        try:
            r = subprocess.run(["sudo", "cat", path], capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                try:
                    data = json.loads(r.stdout)
                    if isinstance(data.get("steps"), list) and data["steps"]:
                        return data
                except (ValueError, TypeError, AttributeError):
                    log.warning(
                        "_read_local_manifest(%s): malformed qubes-helper.json, "
                        "falling back to convention", formula_name,
                    )
        except Exception:
            log.debug("_read_local_manifest(%s): reading manifest failed", formula_name, exc_info=True)

        steps = []
        for phase, target in (("clone", "dom0"), ("repo", "template"), ("create", "dom0")):
            top_path = f"/srv/salt/{formula_name}/{phase}.top"
            try:
                r = subprocess.run(["sudo", "test", "-f", top_path], timeout=10)
                if r.returncode == 0:
                    steps.append({"state": f"{formula_name}.{phase}", "target": target})
            except Exception:
                log.debug(
                    "_read_local_manifest(%s): checking %s failed", formula_name, top_path, exc_info=True
                )
        return {"name": formula_name, "steps": steps}

    def _read_state_sls_preview(self, formula_name, manifest):
        """Concatenate the .sls source behind every step, for the review
        dialog shown before a real install - especially relevant once
        formulas can come from outside this project's own repo."""
        import subprocess
        parts = []
        for step in manifest.get("steps", []):
            state = step.get("state", "")
            if "." not in state:
                continue
            _, phase = state.split(".", 1)
            path = f"/srv/salt/{formula_name}/{phase}.sls"
            try:
                r = subprocess.run(["sudo", "cat", path], capture_output=True, text=True, timeout=10)
                content = r.stdout if r.returncode == 0 else f"(could not read {path})"
            except Exception:
                content = f"(failed to read {path})"
                log.debug("_read_state_sls_preview(%s): reading %s failed", formula_name, path, exc_info=True)
            parts.append(f"# --- {path} ---\n{content}")
        return "\n\n".join(parts)

    def _run_test(self):
        formula = self.run_formula_combo.currentText().strip()
        if not formula:
            QtWidgets.QMessageBox.warning(self, "No formula", "Please detect/select a formula first.")
            return
        manifest = self._read_local_manifest(formula)
        commands, err = build_formula_commands(formula, manifest, test=True)
        if err:
            QtWidgets.QMessageBox.critical(self, "Invalid formula", err)
            return
        if not commands:
            QtWidgets.QMessageBox.warning(self, "Nothing to do", f"'{formula}' has no install steps defined.")
            return
        sls_preview = self._read_state_sls_preview(formula, manifest)
        self._pending_test_formula = formula
        self._pending_test_fingerprint = formula_fingerprint(manifest, sls_preview)
        self._start_runner(commands, stop_on_failure=False, kind="test")

    def _run_install(self):
        formula = self.run_formula_combo.currentText().strip()
        if not formula:
            QtWidgets.QMessageBox.warning(self, "No formula", "Please detect/select a formula first.")
            return
        manifest = self._read_local_manifest(formula)
        sls_preview = self._read_state_sls_preview(formula, manifest)
        current_fp = formula_fingerprint(manifest, sls_preview)
        tested = self._tested_formulas.get(formula)
        if tested is None or tested[0] != current_fp:
            QtWidgets.QMessageBox.warning(
                self, "Test first",
                f"Please (re-)run Test (dry run) for '{formula}' - it either hasn't been "
                "tested this session, or its files changed since the last test (e.g. it "
                "was re-copied). Install stays locked until Test has seen this exact content.",
            )
            return
        if not tested[1]:
            proceed = QtWidgets.QMessageBox.question(
                self, "Last test failed",
                f"The last Test (dry run) for '{formula}' reported errors.\n\n"
                "Multi-step formulas (clone -> repo -> create) can fail in dry-run mode "
                "even when a real install works fine, since a later step can't see what "
                "an earlier one 'would have' created. Check the Test output above, then "
                f"decide.\n\nInstall '{formula}' anyway?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if proceed != QtWidgets.QMessageBox.StandardButton.Yes:
                return
        commands, err = build_formula_commands(formula, manifest, test=False)
        if err:
            QtWidgets.QMessageBox.critical(self, "Invalid formula", err)
            return
        if not commands:
            QtWidgets.QMessageBox.warning(self, "Nothing to do", f"'{formula}' has no install steps defined.")
            return
        if not FormulaPreviewDialog.confirm(self, formula, commands, sls_preview):
            return
        self._start_runner(commands, stop_on_failure=True, kind="install")

    def _start_runner(self, commands, stop_on_failure=True, kind=None):
        self._last_kind = kind
        self.log.clear()
        for b in (self.test_btn, self.install_btn, self.copy_btn, self.detect_btn):
            b.setEnabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=stop_on_failure)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_finished)
        self.runner.start()

    def _on_finished(self, success):
        for b in (self.test_btn, self.install_btn, self.copy_btn, self.detect_btn):
            b.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        if self._last_kind == "test" and self._pending_test_formula:
            self._tested_formulas[self._pending_test_formula] = (self._pending_test_fingerprint, success)
            self._pending_test_formula = None
            self._pending_test_fingerprint = None
        self._refresh_local_formulas()
