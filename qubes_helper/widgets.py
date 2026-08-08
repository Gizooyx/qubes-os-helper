# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Small shared Qt building blocks used by every tab: the async shell
command runner, the read-only log view, and the qube-picker combo box
refresh helper."""

from PyQt6 import QtCore, QtGui, QtWidgets

from qubes_helper.core import list_qubes
from qubes_helper.icons import state_dot_icon


class CommandRunner(QtCore.QObject):
    """Runs a list of shell commands in sequence, streaming output live.
    Optional per-command stdin payloads let secrets (e.g. a backup
    passphrase) go in via stdin instead of the command line, where `ps`
    would expose them."""

    output = QtCore.pyqtSignal(str)  # raw process stdout/stderr only
    meta = QtCore.pyqtSignal(str)    # framework-generated notices ("$ cmd", errors)
    finished = QtCore.pyqtSignal(bool)

    def __init__(self, commands, stop_on_failure=True, stdin_inputs=None, parent=None):
        super().__init__(parent)
        self.commands = commands
        self.stop_on_failure = stop_on_failure
        self.stdin_inputs = stdin_inputs or [None] * len(commands)
        self.index = 0
        self.process = None
        self.success = True

    def start(self):
        self._run_next()

    def _run_next(self):
        if self.index >= len(self.commands):
            self.finished.emit(self.success)
            return
        if not self.success and self.stop_on_failure:
            self.meta.emit("\n[Aborted] Previous step failed.\n")
            self.finished.emit(False)
            return

        cmd = self.commands[self.index]
        stdin_data = self.stdin_inputs[self.index] if self.index < len(self.stdin_inputs) else None
        self.meta.emit(f"\n$ {cmd}\n")
        self.process = QtCore.QProcess(self)
        self.process.setProcessChannelMode(
            QtCore.QProcess.ProcessChannelMode.MergedChannels
        )
        self.process.readyReadStandardOutput.connect(self._on_output)
        self.process.finished.connect(self._on_finished)
        self.process.start("bash", ["-c", cmd])
        if stdin_data is not None:
            self.process.write(stdin_data)
            self.process.closeWriteChannel()

    def _on_output(self):
        chunk = bytes(self.process.readAllStandardOutput()).decode(errors="replace")
        self.output.emit(chunk)

    def _on_finished(self, exit_code, exit_status):
        crashed = exit_status != QtCore.QProcess.ExitStatus.NormalExit
        if exit_code != 0 or crashed:
            self.success = False
            if crashed:
                self.meta.emit("\n[Error] Command was killed/crashed before finishing.\n")
            else:
                self.meta.emit(f"\n[Error] Command exited with code {exit_code}\n")
        self.index += 1
        self._run_next()


class LogView(QtWidgets.QPlainTextEdit):
    """Read-only log view with a monospace font, auto-scrolls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        font = QtGui.QFont("Monospace")
        font.setStyleHint(QtGui.QFont.StyleHint.TypeWriter)
        self.setFont(font)

    def append_text(self, text):
        cursor = self.textCursor()
        cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()


def qube_combo_refresh(combo):
    """Fill a QComboBox with all current qube names, keeping whatever qube
    was previously selected (matched by name via userData, not the decorated
    display text - the text includes state and changes across refreshes)."""
    current = combo.currentData()
    combo.clear()
    for name, state, klass in list_qubes():
        label = f"{name}  ({klass}, {state})"
        combo.addItem(state_dot_icon(state), label, userData=name)
    idx = combo.findData(current)
    if idx >= 0:
        combo.setCurrentIndex(idx)
