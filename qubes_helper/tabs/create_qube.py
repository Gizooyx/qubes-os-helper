# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Create Qube tab: optionally clone a template first, pick which apps from
a template should show up in the new AppVM's menu, then create it."""

import logging

from PyQt6 import QtCore, QtWidgets

from qubes_helper.core import _shquote, default_pool_name, list_pool_names, list_qubes
from qubes_helper.icons import state_dot_icon
from qubes_helper.widgets import CommandRunner, LogView

log = logging.getLogger("qubes_helper")


class QubeWizardTab(QtWidgets.QWidget):
    """Wizard: optionally clone a template (its own button, runs right
    away), pick template/label/netvm and which of that template's apps
    show up in the new AppVM's menu, then create it."""

    LABELS = ["red", "orange", "yellow", "green", "gray", "blue", "purple", "black"]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.clone_runner = None
        self.runner = None
        self.apps_runner = None
        self._apps_buffer = ""
        self._build_ui()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        clone_box = QtWidgets.QGroupBox("Clone a template (optional)")
        clone_form = QtWidgets.QFormLayout(clone_box)

        source_row = QtWidgets.QHBoxLayout()
        self.clone_source_combo = QtWidgets.QComboBox()
        source_row.addWidget(self.clone_source_combo, stretch=1)
        refresh_src_btn = QtWidgets.QPushButton("Refresh")
        refresh_src_btn.clicked.connect(self._refresh_templates)
        source_row.addWidget(refresh_src_btn)
        clone_form.addRow("Clone from:", source_row)

        self.clone_name_edit = QtWidgets.QLineEdit()
        self.clone_name_edit.setPlaceholderText("e.g. template-myproject")
        clone_form.addRow("New template name:", self.clone_name_edit)

        self.clone_btn = QtWidgets.QPushButton("Clone template")
        self.clone_btn.clicked.connect(self._run_clone_template)
        clone_form.addRow(self.clone_btn)

        layout.addWidget(clone_box)

        form = QtWidgets.QFormLayout()

        self.name_edit = QtWidgets.QLineEdit()
        self.name_edit.setPlaceholderText("e.g. my-new-qube")
        form.addRow("Name:", self.name_edit)

        template_row = QtWidgets.QHBoxLayout()
        self.template_combo = QtWidgets.QComboBox()
        self.template_combo.currentTextChanged.connect(self._clear_apps_list)
        template_row.addWidget(self.template_combo, stretch=1)
        refresh_tpl_btn = QtWidgets.QPushButton("Refresh")
        refresh_tpl_btn.clicked.connect(self._refresh_templates)
        template_row.addWidget(refresh_tpl_btn)
        form.addRow("Template:", template_row)

        self.label_combo = QtWidgets.QComboBox()
        self.label_combo.addItems(self.LABELS)
        form.addRow("Label:", self.label_combo)

        netvm_row = QtWidgets.QHBoxLayout()
        self.netvm_combo = QtWidgets.QComboBox()
        netvm_row.addWidget(self.netvm_combo, stretch=1)
        refresh_net_btn = QtWidgets.QPushButton("Refresh")
        refresh_net_btn.clicked.connect(self._refresh_netvms)
        netvm_row.addWidget(refresh_net_btn)
        form.addRow("NetVM:", netvm_row)

        pool_row = QtWidgets.QHBoxLayout()
        self.pool_combo = QtWidgets.QComboBox()
        pool_row.addWidget(self.pool_combo, stretch=1)
        refresh_pool_btn = QtWidgets.QPushButton("Refresh")
        refresh_pool_btn.clicked.connect(self._refresh_pools)
        pool_row.addWidget(refresh_pool_btn)
        form.addRow("Storage pool:", pool_row)

        layout.addLayout(form)

        apps_box = QtWidgets.QGroupBox("Apps to show in this qube's menu (optional)")
        apps_layout = QtWidgets.QVBoxLayout(apps_box)
        apps_top_row = QtWidgets.QHBoxLayout()
        self.load_apps_btn = QtWidgets.QPushButton("Load apps from template")
        self.load_apps_btn.clicked.connect(self._run_load_apps)
        apps_top_row.addWidget(self.load_apps_btn)
        self.apps_status = QtWidgets.QLabel("")
        self.apps_status.setStyleSheet("color: gray; font-style: italic;")
        apps_top_row.addWidget(self.apps_status, stretch=1)
        apps_layout.addLayout(apps_top_row)

        self.apps_list = QtWidgets.QListWidget()
        self.apps_list.setMaximumHeight(120)
        self.apps_list.setToolTip(
            "Check the apps that should appear in this qube's menu. Leave nothing checked "
            "for the template's own default set."
        )
        apps_layout.addWidget(self.apps_list)
        layout.addWidget(apps_box)

        create_btn = QtWidgets.QPushButton("Create qube")
        create_btn.setStyleSheet("font-weight: bold;")
        create_btn.clicked.connect(self._run_create)
        layout.addWidget(create_btn)
        self.create_btn = create_btn

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

        self._refresh_templates()
        self._refresh_netvms()
        self._refresh_pools()

    def _refresh_templates(self):
        import subprocess
        current = self.template_combo.currentText()
        current_src = self.clone_source_combo.currentText()
        self.template_combo.clear()
        self.clone_source_combo.clear()
        try:
            result = subprocess.run(
                ["qvm-ls", "--raw-data", "-O", "NAME,CLASS"],
                capture_output=True, text=True, check=True, timeout=15,
            )
            for line in result.stdout.strip().splitlines():
                parts = line.split("|")
                if len(parts) >= 2 and parts[1] == "TemplateVM":
                    self.template_combo.addItem(parts[0])
                    self.clone_source_combo.addItem(parts[0])
        except Exception:
            log.exception("_refresh_templates(): qvm-ls failed")
        if current:
            idx = self.template_combo.findText(current)
            if idx >= 0:
                self.template_combo.setCurrentIndex(idx)
        if current_src:
            idx = self.clone_source_combo.findText(current_src)
            if idx >= 0:
                self.clone_source_combo.setCurrentIndex(idx)

    def _refresh_netvms(self):
        self.netvm_combo.clear()
        self.netvm_combo.addItem("(default)", userData=None)
        self.netvm_combo.addItem("(none)", userData="none")
        for name, state, klass in list_qubes():
            if klass in ("AppVM", "StandaloneVM", "DispVM"):
                self.netvm_combo.addItem(state_dot_icon(state), name, userData=name)

    def _refresh_pools(self):
        current = self.pool_combo.currentData()
        self.pool_combo.clear()
        default = default_pool_name()
        for name in list_pool_names(default_first=True):
            label = f"{name} (default)" if name == default else name
            self.pool_combo.addItem(label, userData=name)
        idx = self.pool_combo.findData(current)
        self.pool_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _run_clone_template(self):
        source = self.clone_source_combo.currentText().strip()
        new_name = self.clone_name_edit.text().strip()
        if not source or not new_name:
            QtWidgets.QMessageBox.warning(
                self, "Missing input", "Please pick a source template and a name for the new one."
            )
            return
        reply = QtWidgets.QMessageBox.question(
            self, "Clone template?", f"Clone '{source}' as new template '{new_name}'?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        self.log.clear()
        self.clone_btn.setEnabled(False)
        self.clone_runner = CommandRunner(
            [f"qvm-clone {_shquote(source)} {_shquote(new_name)}"], stop_on_failure=True
        )
        self.clone_runner.output.connect(self.log.append_text)
        self.clone_runner.meta.connect(self.log.append_text)
        self.clone_runner.finished.connect(self._on_clone_finished)
        self.clone_runner.start()

    def _on_clone_finished(self, success):
        self.clone_btn.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        if success:
            new_name = self.clone_name_edit.text().strip()
            self._refresh_templates()
            idx = self.template_combo.findText(new_name)
            if idx >= 0:
                self.template_combo.setCurrentIndex(idx)

    def _clear_apps_list(self):
        self.apps_list.clear()
        self.apps_status.setText("")

    def _run_load_apps(self):
        template = self.template_combo.currentText().strip()
        if not template:
            QtWidgets.QMessageBox.warning(self, "No template", "Please pick a template first.")
            return
        self.apps_status.setText("Loading...")
        self.load_apps_btn.setEnabled(False)
        QtWidgets.QApplication.processEvents()
        remote_cmd = (
            'for f in /usr/share/applications/*.desktop /usr/local/share/applications/*.desktop; '
            'do [ -f "$f" ] && basename "$f"; done'
        )
        cmd = f"qvm-run -p {_shquote(template)} {_shquote(remote_cmd)}"
        self._apps_buffer = ""
        self.apps_runner = CommandRunner([cmd], stop_on_failure=False)
        self.apps_runner.output.connect(self._on_apps_output)
        self.apps_runner.finished.connect(self._on_apps_finished)
        self.apps_runner.start()

    def _on_apps_output(self, text):
        self._apps_buffer += text

    def _on_apps_finished(self, success):
        self.load_apps_btn.setEnabled(True)
        names = sorted({l.strip() for l in self._apps_buffer.splitlines() if l.strip().endswith(".desktop")})
        self.apps_list.clear()
        for name in names:
            item = QtWidgets.QListWidgetItem(name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Unchecked)
            self.apps_list.addItem(item)
        self.apps_status.setText(
            f"{len(names)} app(s) found" if success else "Failed to load apps - see Output below"
        )

    def _selected_apps(self):
        selected = []
        for i in range(self.apps_list.count()):
            item = self.apps_list.item(i)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                selected.append(item.text())
        return selected

    def _run_create(self):
        name = self.name_edit.text().strip()
        template = self.template_combo.currentText().strip()
        label = self.label_combo.currentText().strip()
        netvm = self.netvm_combo.currentData()

        if not name or not template or not label:
            QtWidgets.QMessageBox.warning(
                self, "Missing input", "Please provide a name, template, and label."
            )
            return

        reply = QtWidgets.QMessageBox.question(
            self, "Create qube?",
            f"Create AppVM '{name}' from template '{template}' (label: {label})?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        pool = self.pool_combo.currentData()
        create_cmd = (
            f"qvm-create --class AppVM --template {_shquote(template)} "
            f"--label {_shquote(label)}"
        )
        if pool and pool != default_pool_name():
            create_cmd += f" --pool {_shquote(pool)}"
        create_cmd += f" {_shquote(name)}"
        commands = [create_cmd]
        if netvm is not None:
            commands.append(f"qvm-prefs {_shquote(name)} netvm {_shquote(netvm)}")

        apps = self._selected_apps()
        if apps:
            menu_items = " ".join(apps)
            commands.append(f"qvm-features {_shquote(name)} menu-items {_shquote(menu_items)}")

        self.log.clear()
        self.create_btn.setEnabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_finished)
        self.runner.start()

    def _on_finished(self, success):
        self.create_btn.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
