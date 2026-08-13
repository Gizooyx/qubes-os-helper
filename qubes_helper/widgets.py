# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Small shared Qt building blocks used by every tab: the async shell
command runner, the read-only log view, the qube-picker combo box
refresh helper, and the dom0 resize offer."""

from PyQt6 import QtCore, QtGui, QtWidgets

from qubes_helper.core import build_dom0_resize_script, dom0_free_gb, list_qubes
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


class Dom0ResizeHelper(QtCore.QObject):
    """'Not enough space' -> offer to grow dom0's own root filesystem,
    shared by every tab whose pool lives on it (LUKS Pool, Ephemeral
    Pool). Triple-gated (question, GB input, warning, typed 'GROW')
    since this resizes the admin domain itself, not a disposable qube -
    kept in one place so a future safety change doesn't need to be
    copied into every tab that offers it.

    Does not chain into re-creating the pool afterward - the log tells
    the user to retry manually, same as before this was shared."""

    finished = QtCore.pyqtSignal(bool)  # True = resize ran and succeeded

    def __init__(self, parent_widget, log_view):
        super().__init__(parent_widget)
        self.parent_widget = parent_widget
        self.log = log_view
        self.runner = None
        self._buttons = ()

    def offer(self, free_gb, needed_gb, buttons=()):
        self._buttons = buttons
        for b in buttons:
            b.setEnabled(False)

        reply = QtWidgets.QMessageBox.question(
            self.parent_widget, "Not enough space",
            f"dom0 only has {free_gb}GB free, but this needs {needed_gb}GB.\n\n"
            "Grow dom0's own root filesystem first? This resizes dom0 itself, at your "
            "own risk - do this only if you understand what it does.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return self._finish(False)

        add_gb, ok = QtWidgets.QInputDialog.getInt(
            self.parent_widget, "Grow dom0", "Grow dom0's root filesystem by how many GB?",
            value=max(needed_gb - free_gb, 1), min=1, max=2000,
        )
        if not ok:
            return self._finish(False)

        confirm1 = QtWidgets.QMessageBox.warning(
            self.parent_widget, "Confirm dom0 resize (1/2)",
            f"This runs 'lvresize -L +{add_gb}G' and 'resize2fs' on dom0's own root "
            "filesystem. This is your admin domain, not a disposable qube. Continue?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if confirm1 != QtWidgets.QMessageBox.StandardButton.Yes:
            return self._finish(False)

        typed, ok = QtWidgets.QInputDialog.getText(
            self.parent_widget, "Confirm dom0 resize (2/2)",
            f"Type GROW to confirm resizing dom0's root filesystem by {add_gb}GB:",
        )
        if not ok or typed.strip() != "GROW":
            QtWidgets.QMessageBox.warning(
                self.parent_widget, "Not confirmed", "Resize cancelled - typed confirmation didn't match."
            )
            return self._finish(False)

        script = build_dom0_resize_script(add_gb)
        self.log.clear()
        self.runner = CommandRunner([script], stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_run_finished)
        self.runner.start()

    def _on_run_finished(self, success):
        if success:
            self.log.append_text(
                f"\n=== dom0 resized ({dom0_free_gb()}GB now free) - try again to continue. ===\n"
            )
        else:
            self.log.append_text("\n=== Resize failed - see output above. ===\n")
        self._finish(success)

    def _finish(self, success):
        for b in self._buttons:
            b.setEnabled(True)
        self.finished.emit(success)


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
