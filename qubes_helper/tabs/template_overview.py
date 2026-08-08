# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Overview tab: every qube at a glance (template, netvm, memory, label
color, running state, per-template disk usage), plus start/restart/
shutdown/terminal/remove actions on the selected row."""

import logging

from PyQt6 import QtWidgets

from qubes_helper.core import _shquote, format_bytes
from qubes_helper.icons import label_swatch_icon, state_dot_icon
from qubes_helper.widgets import CommandRunner, LogView

log = logging.getLogger("qubes_helper")


class TemplateOverviewTab(QtWidgets.QWidget):
    """Every qube with class, template, netvm, memory settings, plus disk
    usage per template. Columns that depend on qvm-ls/qvm-volume details
    fail gracefully to 'N/A' instead of crashing the tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        top_row = QtWidgets.QHBoxLayout()
        top_row.addWidget(QtWidgets.QLabel("All qubes, their template, netvm and memory settings."))
        top_row.addStretch()
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        top_row.addWidget(refresh_btn)
        layout.addLayout(top_row)

        self.filter_edit = QtWidgets.QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by name...")
        self.filter_edit.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_edit)

        self.table = QtWidgets.QTableWidget()
        self.table.setColumnCount(8)
        self.table.setHorizontalHeaderLabels(
            ["Name", "Class", "State", "Label", "Template", "NetVM", "Memory (MB)", "Max Memory (MB)"]
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.itemSelectionChanged.connect(self._update_power_buttons)
        layout.addWidget(self.table, stretch=2)

        power_row = QtWidgets.QHBoxLayout()
        power_row.addWidget(QtWidgets.QLabel("Selected:"))
        self.selected_label = QtWidgets.QLabel("(none)")
        self.selected_label.setStyleSheet("font-weight: bold;")
        power_row.addWidget(self.selected_label)
        power_row.addStretch()
        self.start_btn = QtWidgets.QPushButton("Start")
        self.start_btn.clicked.connect(self._run_start)
        power_row.addWidget(self.start_btn)
        self.restart_btn = QtWidgets.QPushButton("Restart")
        self.restart_btn.clicked.connect(self._run_restart)
        power_row.addWidget(self.restart_btn)
        self.shutdown_btn = QtWidgets.QPushButton("Shutdown")
        self.shutdown_btn.clicked.connect(self._run_shutdown)
        power_row.addWidget(self.shutdown_btn)
        self.terminal_btn = QtWidgets.QPushButton("Terminal")
        self.terminal_btn.clicked.connect(self._open_terminal)
        power_row.addWidget(self.terminal_btn)
        self.remove_btn = QtWidgets.QPushButton("Remove")
        self.remove_btn.setStyleSheet("color: #cc0000;")
        self.remove_btn.clicked.connect(self._run_remove)
        power_row.addWidget(self.remove_btn)
        layout.addLayout(power_row)
        self._update_power_buttons()

        self.power_log = LogView()
        self.power_log.setMaximumBlockCount(200)
        self.power_log.setFixedHeight(90)
        layout.addWidget(self.power_log)

        layout.addWidget(QtWidgets.QLabel("Templates - root volume disk usage:"))
        self.template_table = QtWidgets.QTableWidget()
        self.template_table.setColumnCount(2)
        self.template_table.setHorizontalHeaderLabels(["Template", "Root volume usage"])
        self.template_table.horizontalHeader().setStretchLastSection(True)
        self.template_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.template_table, stretch=1)

    def refresh(self):
        self._refresh_qube_table()
        self._refresh_template_disk_table()
        self._update_power_buttons()
        self._apply_filter()

    def _apply_filter(self):
        needle = self.filter_edit.text().strip().lower()
        self.table.setUpdatesEnabled(False)
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            text = item.text().lower() if item else ""
            self.table.setRowHidden(row, bool(needle) and needle not in text)
        self.table.setUpdatesEnabled(True)

    def _selected_qube(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None, None
        row = rows[0].row()
        name_item = self.table.item(row, 0)
        state_item = self.table.item(row, 2)
        if not name_item:
            return None, None
        return name_item.text(), (state_item.text() if state_item else "")

    def _update_power_buttons(self):
        name, state = self._selected_qube()
        self.selected_label.setText(name or "(none)")
        running = (state or "").strip().lower() == "running"
        self.start_btn.setEnabled(bool(name) and not running)
        self.restart_btn.setEnabled(bool(name))
        self.shutdown_btn.setEnabled(bool(name) and running)
        self.terminal_btn.setEnabled(bool(name))
        self.remove_btn.setEnabled(bool(name))

    def _open_terminal(self):
        name, _ = self._selected_qube()
        if not name:
            return
        self._start_power_runner([f"qvm-run -a {_shquote(name)} xterm"], stop_on_failure=False)

    def _run_start(self):
        name, _ = self._selected_qube()
        if not name:
            return
        self._start_power_runner([f"qvm-start {_shquote(name)}"], stop_on_failure=True)

    def _run_shutdown(self):
        name, _ = self._selected_qube()
        if not name:
            return
        reply = QtWidgets.QMessageBox.question(
            self, "Shut down?", f"Shut down '{name}' now?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._start_power_runner([f"qvm-shutdown --wait {_shquote(name)}"], stop_on_failure=True)

    def _run_restart(self):
        name, state = self._selected_qube()
        if not name:
            return
        reply = QtWidgets.QMessageBox.question(
            self, "Restart?", f"Restart '{name}' now?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        if (state or "").strip().lower() == "running":
            commands = [f"qvm-shutdown --wait {_shquote(name)}", f"qvm-start {_shquote(name)}"]
        else:
            commands = [f"qvm-start {_shquote(name)}"]
        self._start_power_runner(commands, stop_on_failure=True)

    def _run_remove(self):
        name, state = self._selected_qube()
        if not name:
            return
        typed, ok = QtWidgets.QInputDialog.getText(
            self, "Confirm removal",
            f"This permanently deletes '{name}' and all its data - cannot be undone.\n\n"
            f"Type the qube's name to confirm:",
        )
        if not ok:
            return
        if typed.strip() != name:
            QtWidgets.QMessageBox.warning(self, "Name doesn't match", "Nothing removed - typed name didn't match.")
            return
        commands = []
        if (state or "").strip().lower() == "running":
            commands.append(f"qvm-shutdown --wait {_shquote(name)}")
        # --force: skip qvm-remove's own interactive "Are you sure? [y/N]"
        # prompt - it has no way to read an answer here (no PTY attached),
        # so it would just hang forever. The typed-name dialog above is
        # this tool's own confirmation step, doing the same job.
        commands.append(f"qvm-remove --force {_shquote(name)}")
        self._start_power_runner(commands, stop_on_failure=True)

    def _start_power_runner(self, commands, stop_on_failure):
        self.power_log.clear()
        for b in (self.start_btn, self.restart_btn, self.shutdown_btn, self.terminal_btn, self.remove_btn):
            b.setEnabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=stop_on_failure)
        self.runner.output.connect(self.power_log.append_text)
        self.runner.meta.connect(self.power_log.append_text)
        self.runner.finished.connect(self._on_power_finished)
        self.runner.start()

    def _on_power_finished(self, success):
        self.power_log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self.refresh()

    def _refresh_qube_table(self):
        import subprocess
        rows = []
        try:
            result = subprocess.run(
                ["qvm-ls", "--raw-data", "-O", "NAME,CLASS,STATE,LABEL,TEMPLATE,NETVM,MEMORY,MAXMEM"],
                capture_output=True, text=True, check=True, timeout=15,
            )
            rows = [line.split("|") for line in result.stdout.strip().splitlines()]
        except Exception:
            # MEMORY/MAXMEM might not be valid qvm-ls column names - fall back
            log.debug("_refresh_qube_table(): MEMORY/MAXMEM query failed, falling back", exc_info=True)
            try:
                result = subprocess.run(
                    ["qvm-ls", "--raw-data", "-O", "NAME,CLASS,STATE,LABEL,TEMPLATE,NETVM"],
                    capture_output=True, text=True, check=True, timeout=15,
                )
                rows = [line.split("|") + ["N/A", "N/A"] for line in result.stdout.strip().splitlines()]
            except Exception:
                log.exception("_refresh_qube_table(): fallback qvm-ls query also failed")
                rows = []

        rows = [r for r in rows if len(r) >= 6 and r[1] != "AdminVM"]
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            state = row[2] if len(row) > 2 else ""
            label = row[3] if len(row) > 3 else ""
            for j in range(8):
                val = row[j] if j < len(row) else ""
                item = QtWidgets.QTableWidgetItem(val)
                if j == 0:
                    item.setIcon(state_dot_icon(state))
                elif j == 3:
                    item.setIcon(label_swatch_icon(label))
                self.table.setItem(i, j, item)
        self.table.resizeColumnsToContents()

    def _refresh_template_disk_table(self):
        import subprocess
        try:
            result = subprocess.run(
                ["qvm-ls", "--raw-data", "-O", "NAME,CLASS"],
                capture_output=True, text=True, check=True, timeout=15,
            )
        except Exception:
            log.exception("_refresh_template_disk_table(): qvm-ls failed")
            self.template_table.setRowCount(0)
            return

        templates = []
        for line in result.stdout.strip().splitlines():
            parts = line.split("|")
            if len(parts) >= 2 and parts[1] == "TemplateVM":
                templates.append(parts[0])

        self.template_table.setRowCount(len(templates))
        for i, tmpl in enumerate(templates):
            self.template_table.setItem(i, 0, QtWidgets.QTableWidgetItem(tmpl))
            usage = "N/A"
            try:
                r = subprocess.run(
                    ["qvm-volume", "info", f"{tmpl}:root"],
                    capture_output=True, text=True, timeout=10,
                )
                for line in r.stdout.splitlines():
                    if line.strip().lower().startswith("usage"):
                        bits = line.split(None, 1)
                        usage = format_bytes(bits[1].strip()) if len(bits) > 1 else line.strip()
                        break
            except Exception:
                log.debug("_refresh_template_disk_table(): qvm-volume info failed for %s", tmpl, exc_info=True)
            self.template_table.setItem(i, 1, QtWidgets.QTableWidgetItem(usage))
        self.template_table.resizeColumnsToContents()
