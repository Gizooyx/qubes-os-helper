# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Text / Clipboard tab: send or fetch plain text between dom0 and a qube
via Qubes' own global clipboard file."""

from PyQt6 import QtWidgets

from qubes_helper.core import _shquote
from qubes_helper.widgets import CommandRunner, LogView, qube_combo_refresh

CLIPBOARD_BIN = "/var/run/qubes/qubes-clipboard.bin"
CLIPBOARD_SOURCE = "/var/run/qubes/qubes-clipboard.bin.source"


class ClipboardTab(QtWidgets.QWidget):
    """Send/fetch plain text via Qubes' global clipboard file - the same
    buffer Ctrl+Shift+C/V use. No extra packages needed, same trust model
    as the native shortcut. The field stays editable, so text can be
    fetched, tweaked, and sent on to another qube."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._fetch_buffer = ""
        self._build_ui()

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        direction_box = QtWidgets.QGroupBox("Direction")
        direction_layout = QtWidgets.QHBoxLayout(direction_box)
        self.radio_send = QtWidgets.QRadioButton("dom0 -> Qube (send)")
        self.radio_fetch = QtWidgets.QRadioButton("Qube -> dom0 (fetch)")
        self.radio_send.setChecked(True)
        direction_layout.addWidget(self.radio_send)
        direction_layout.addWidget(self.radio_fetch)
        self.radio_send.toggled.connect(self._update_mode)
        layout.addWidget(direction_box)

        qube_layout = QtWidgets.QHBoxLayout()
        qube_layout.addWidget(QtWidgets.QLabel("Qube:"))
        self.qube_combo = QtWidgets.QComboBox()
        qube_combo_refresh(self.qube_combo)
        qube_layout.addWidget(self.qube_combo, stretch=1)
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.clicked.connect(lambda: qube_combo_refresh(self.qube_combo))
        qube_layout.addWidget(refresh_btn)
        layout.addLayout(qube_layout)

        self.text_edit = QtWidgets.QPlainTextEdit()
        self.text_edit.setPlaceholderText("Text here...")
        layout.addWidget(self.text_edit, stretch=1)

        self.hint_label = QtWidgets.QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: gray; font-style: italic;")
        layout.addWidget(self.hint_label)

        self.action_btn = QtWidgets.QPushButton()
        self.action_btn.clicked.connect(self._run)
        layout.addWidget(self.action_btn)

        layout.addWidget(QtWidgets.QLabel("Log:"))
        self.log = LogView()
        self.log.setMaximumBlockCount(200)
        layout.addWidget(self.log)

        self._update_mode()

    def _update_mode(self):
        send = self.radio_send.isChecked()
        self.action_btn.setText("Send to qube" if send else "Fetch from qube")
        if send:
            self.hint_label.setText(
                "Writes this text into Qubes' global clipboard, as dom0. Afterwards, switch "
                "to the target qube's window and press Ctrl+Shift+V there to paste it."
            )
        else:
            self.hint_label.setText(
                "First switch to the source qube's window and press Ctrl+Shift+C there to copy. "
                "Then click Fetch to read that text into the field above (also shown: which qube it came from)."
            )

    def _run(self):
        qube = self.qube_combo.currentData()
        if not qube:
            QtWidgets.QMessageBox.warning(self, "No qube", "Please select a qube.")
            return

        if self.radio_send.isChecked():
            text = self.text_edit.toPlainText()
            if not text:
                QtWidgets.QMessageBox.warning(self, "No text", "Please enter some text to send.")
                return
            cmd = f"cat > {CLIPBOARD_BIN} && printf '%s' {_shquote('dom0')} > {CLIPBOARD_SOURCE}"
            self.log.clear()
            self.action_btn.setEnabled(False)
            self.runner = CommandRunner([cmd], stdin_inputs=[text.encode()])
            self.runner.output.connect(self.log.append_text)
            self.runner.meta.connect(self.log.append_text)
            self.runner.finished.connect(self._on_send_finished)
            self.runner.start()
        else:
            marker = "---QH-CLIPBOARD-SOURCE---"
            cmd = f"cat {CLIPBOARD_BIN}; printf '\\n{marker}\\n'; cat {CLIPBOARD_SOURCE} 2>/dev/null"
            self.log.clear()
            self._fetch_buffer = ""
            self.action_btn.setEnabled(False)
            self.runner = CommandRunner([cmd])
            self.runner.output.connect(self._on_fetch_output)
            self.runner.finished.connect(self._on_fetch_finished)
            self.runner.start()

    def _on_send_finished(self, success):
        self.action_btn.setEnabled(True)
        if success:
            self.log.append_text("\n=== Sent. Now press Ctrl+Shift+V in the target qube's window. ===\n")
        else:
            self.log.append_text("\n=== Failed - see output above. ===\n")

    def _on_fetch_output(self, text):
        self._fetch_buffer += text

    def _on_fetch_finished(self, success):
        self.action_btn.setEnabled(True)
        marker = "---QH-CLIPBOARD-SOURCE---"
        joined = self._fetch_buffer
        if marker in joined:
            content, _, source = joined.partition(marker)
        else:
            content, source = joined, ""
        content = content.rstrip("\n")
        source = source.strip()
        self.text_edit.setPlainText(content)
        if success:
            note = f"Fetched ({len(content)} chars)"
            if source:
                note += f", copied from: {source}"
            self.log.append_text(f"\n=== {note} ===\n")
        else:
            self.log.append_text("\n=== Failed - see output above. ===\n")
