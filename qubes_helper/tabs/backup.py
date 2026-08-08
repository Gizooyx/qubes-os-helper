# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backup tab: graphical wrapper around qvm-backup."""

from PyQt6 import QtCore, QtWidgets

from qubes_helper.core import _shquote, list_qubes
from qubes_helper.icons import state_dot_icon
from qubes_helper.widgets import CommandRunner, LogView


class BackupTab(QtWidgets.QWidget):
    """Graphical wrapper around qvm-backup. Passphrase is sent via stdin,
    never placed on the command line (which would be visible to other
    processes on the system via `ps`)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._build_ui()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        layout.addWidget(QtWidgets.QLabel("Select qubes to include (none checked = use each qube's own 'include in backups' setting):"))
        self.qube_list = QtWidgets.QListWidget()
        self._populate_qube_list()
        layout.addWidget(self.qube_list, stretch=1)

        refresh_btn = QtWidgets.QPushButton("Refresh qube list")
        refresh_btn.clicked.connect(self._populate_qube_list)
        layout.addWidget(refresh_btn)

        form = QtWidgets.QFormLayout()

        dest_row = QtWidgets.QHBoxLayout()
        self.dest_edit = QtWidgets.QLineEdit()
        dest_row.addWidget(self.dest_edit, stretch=1)
        pick_dest_btn = QtWidgets.QPushButton("Choose folder...")
        pick_dest_btn.clicked.connect(self._pick_dest)
        dest_row.addWidget(pick_dest_btn)
        form.addRow("Destination folder (in dom0):", dest_row)

        self.passphrase_edit = QtWidgets.QLineEdit()
        self.passphrase_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        form.addRow("Passphrase:", self.passphrase_edit)

        layout.addLayout(form)

        note = QtWidgets.QLabel(
            "Backups are always encrypted by qvm-backup. The passphrase is sent to the "
            "command via stdin, not as a command-line argument, so it never shows up in "
            "the process list."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: gray; font-style: italic;")
        layout.addWidget(note)

        run_btn = QtWidgets.QPushButton("Run backup")
        run_btn.setStyleSheet("font-weight: bold;")
        run_btn.clicked.connect(self._run_backup)
        layout.addWidget(run_btn)
        self.run_btn = run_btn

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

    def _populate_qube_list(self):
        self.qube_list.clear()
        for name, state, klass in list_qubes():
            if klass == "AdminVM":
                continue
            item = QtWidgets.QListWidgetItem(state_dot_icon(state), f"{name}  ({klass})")
            item.setData(QtCore.Qt.ItemDataRole.UserRole, name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.CheckState.Unchecked)
            self.qube_list.addItem(item)

    def _pick_dest(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose destination folder")
        if path:
            self.dest_edit.setText(path)

    def _run_backup(self):
        dest = self.dest_edit.text().strip()
        passphrase = self.passphrase_edit.text()

        if not dest:
            QtWidgets.QMessageBox.warning(self, "No destination", "Please choose a destination folder.")
            return
        if not passphrase:
            QtWidgets.QMessageBox.warning(self, "No passphrase", "Please enter a passphrase.")
            return

        selected = []
        for i in range(self.qube_list.count()):
            item = self.qube_list.item(i)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                selected.append(item.data(QtCore.Qt.ItemDataRole.UserRole))

        reply = QtWidgets.QMessageBox.question(
            self,
            "Start backup?",
            f"Back up {'the selected ' + str(len(selected)) + ' qube(s)' if selected else 'all qubes marked include-in-backups'} "
            f"to {dest}?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        parts = ["qvm-backup", "--yes", "--passphrase-file", "-", _shquote(dest)]
        parts.extend(_shquote(q) for q in selected)
        cmd = " ".join(parts)

        self.log.clear()
        self.run_btn.setEnabled(False)
        self.runner = CommandRunner(
            [cmd], stop_on_failure=True, stdin_inputs=[(passphrase + "\n").encode()]
        )
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_finished)
        self.runner.start()
        # Clear the passphrase from the field once handed off to the process.
        self.passphrase_edit.clear()

    def _on_finished(self, success):
        self.run_btn.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
