# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone modal dialogs: the remote file/folder picker for a qube, the
mandatory pre-install review dialog for Salt formulas, and the region-select
overlay for the screenshot feature."""

import os

from PyQt6 import QtCore, QtGui, QtWidgets

from qubes_helper.core import _shquote
from qubes_helper.widgets import LogView


class RemoteBrowseDialog(QtWidgets.QDialog):
    """Remote file/folder picker for a qube, mirrors local QFileDialog:
    double-click a folder to enter it, double-click a file to pick it, or
    hit Select to pick the current folder. Runs 'ls' in the qube via
    qvm-run for each step (auto-starts the qube if halted)."""

    def __init__(self, qube, start_path=None, parent=None):
        super().__init__(parent)
        self.qube = qube
        self.current_path = start_path or "/home/user"
        self.selected_path = None
        self.setWindowTitle(f"Browse in {qube}")
        self.resize(560, 480)
        self._build_ui()
        self._navigate(self.current_path, fetch_home_if_missing=start_path is None)

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        path_row = QtWidgets.QHBoxLayout()
        up_btn = QtWidgets.QPushButton("Up")
        up_btn.setToolTip("Up one level")
        up_btn.clicked.connect(self._go_up)
        path_row.addWidget(up_btn)
        home_btn = QtWidgets.QPushButton("Home")
        home_btn.setToolTip("Go to home directory")
        home_btn.clicked.connect(lambda: self._navigate(None, fetch_home_if_missing=True))
        path_row.addWidget(home_btn)
        self.path_edit = QtWidgets.QLineEdit()
        self.path_edit.returnPressed.connect(lambda: self._navigate(self.path_edit.text().strip()))
        path_row.addWidget(self.path_edit, stretch=1)
        go_btn = QtWidgets.QPushButton("Go")
        go_btn.clicked.connect(lambda: self._navigate(self.path_edit.text().strip()))
        path_row.addWidget(go_btn)
        layout.addLayout(path_row)

        self.list_widget = QtWidgets.QListWidget()
        self.list_widget.itemDoubleClicked.connect(self._on_double_click)
        layout.addWidget(self.list_widget, stretch=1)

        self.status_label = QtWidgets.QLabel("")
        self.status_label.setStyleSheet("color: gray; font-style: italic;")
        layout.addWidget(self.status_label)

        buttons = QtWidgets.QDialogButtonBox()
        self.select_btn = buttons.addButton("Select", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.select_btn.clicked.connect(self._on_select)
        cancel_btn = buttons.addButton(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        cancel_btn.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _run(self, remote_cmd, timeout=30):
        import subprocess
        full_cmd = f"qvm-run -p {_shquote(self.qube)} {_shquote(remote_cmd)}"
        try:
            result = subprocess.run(
                ["bash", "-c", full_cmd], capture_output=True, text=True, timeout=timeout
            )
            return result.returncode == 0, result.stdout, result.stderr
        except subprocess.TimeoutExpired:
            return False, "", "Timed out (qube may be starting up - try again in a moment)."

    def _navigate(self, path, fetch_home_if_missing=False):
        if fetch_home_if_missing and not path:
            self.status_label.setText("Looking up home directory...")
            QtWidgets.QApplication.processEvents()
            ok, out, err = self._run("echo $HOME")
            if ok and out.strip():
                path = out.strip()
            else:
                path = self.current_path

        if not path:
            return

        self.status_label.setText(f"Loading {path} ...")
        QtWidgets.QApplication.processEvents()
        ok, out, err = self._run(f"ls -1ap {_shquote(path)}")
        if not ok:
            self.status_label.setText(f"Could not open '{path}': {err.strip() or 'unknown error'}")
            return

        entries = [line for line in out.splitlines() if line not in (".", "./")]
        dirs = sorted((e for e in entries if e.endswith("/") and e != "../"), key=str.lower)
        files = sorted((e for e in entries if not e.endswith("/")), key=str.lower)

        self.current_path = path.rstrip("/") or "/"
        self.path_edit.setText(self.current_path)
        self.list_widget.clear()
        for name in dirs:
            item = QtWidgets.QListWidgetItem(name.rstrip("/"))
            item.setData(QtCore.Qt.ItemDataRole.UserRole, "dir")
            self.list_widget.addItem(item)
        for name in files:
            item = QtWidgets.QListWidgetItem(name)
            item.setData(QtCore.Qt.ItemDataRole.UserRole, "file")
            self.list_widget.addItem(item)
        self.status_label.setText(f"{len(dirs)} folder(s), {len(files)} file(s)")

    def _go_up(self):
        parent = os.path.dirname(self.current_path.rstrip("/")) or "/"
        self._navigate(parent)

    def _on_double_click(self, item):
        kind = item.data(QtCore.Qt.ItemDataRole.UserRole)
        child_path = os.path.join(self.current_path, item.text())
        if kind == "dir":
            self._navigate(child_path)
        else:
            self.selected_path = child_path
            self.accept()

    def _on_select(self):
        current_item = self.list_widget.currentItem()
        if current_item is not None:
            self.selected_path = os.path.join(self.current_path, current_item.text())
        else:
            self.selected_path = self.current_path
        self.accept()

    @staticmethod
    def get_path(parent, qube, start_path=None):
        dialog = RemoteBrowseDialog(qube, start_path=start_path, parent=parent)
        if dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            return dialog.selected_path
        return None


class FormulaPreviewDialog(QtWidgets.QDialog):
    """Mandatory review before a real (non-test) install: shows the exact
    qubesctl commands and the Salt source behind them, so nothing runs as
    root without a look first."""

    def __init__(self, formula_name, commands, sls_preview, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Review before installing '{formula_name}'")
        self.resize(720, 560)
        layout = QtWidgets.QVBoxLayout(self)

        layout.addWidget(QtWidgets.QLabel("Commands that will run, in this order:"))
        cmd_view = LogView()
        cmd_view.setMaximumHeight(110)
        cmd_view.setPlainText("\n".join(commands))
        layout.addWidget(cmd_view)

        layout.addWidget(QtWidgets.QLabel("Salt state source (what those commands actually do):"))
        sls_view = LogView()
        sls_view.setPlainText(sls_preview or "(no source available)")
        layout.addWidget(sls_view, stretch=1)

        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setText("Install")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def confirm(parent, formula_name, commands, sls_preview):
        dialog = FormulaPreviewDialog(formula_name, commands, sls_preview, parent)
        return dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted


class RegionSelectDialog(QtWidgets.QDialog):
    """Fullscreen, frameless overlay showing an already-grabbed screen
    with a dim tint; QRubberBand for the actual drag-select. Esc
    cancels. background_pixmap is grabbed by the caller beforehand -
    this dialog only handles the interactive selection."""

    def __init__(self, background_pixmap, parent=None):
        super().__init__(parent, QtCore.Qt.WindowType.FramelessWindowHint)
        self.background = background_pixmap
        self.setGeometry(0, 0, background_pixmap.width(), background_pixmap.height())
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self.origin = None
        self.selected_rect = None
        self.rubber_band = QtWidgets.QRubberBand(QtWidgets.QRubberBand.Shape.Rectangle, self)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.drawPixmap(0, 0, self.background)
        painter.fillRect(self.rect(), QtGui.QColor(0, 0, 0, 90))

    def mousePressEvent(self, event):
        self.origin = event.position().toPoint()
        self.rubber_band.setGeometry(QtCore.QRect(self.origin, QtCore.QSize()))
        self.rubber_band.show()

    def mouseMoveEvent(self, event):
        if self.origin is not None:
            self.rubber_band.setGeometry(QtCore.QRect(self.origin, event.position().toPoint()).normalized())

    def mouseReleaseEvent(self, event):
        if self.origin is not None:
            rect = QtCore.QRect(self.origin, event.position().toPoint()).normalized()
            if rect.width() > 2 and rect.height() > 2:
                self.selected_rect = rect
                self.accept()
            else:
                self.reject()

    def keyPressEvent(self, event):
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.reject()
