# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""File Transfer tab: copy files/folders between dom0 and a qube, either
direction, including a remote file/folder browser for picking a path
inside a qube, and a screenshot capture shortcut for the dom0 -> Qube
direction."""

import logging
import os
import subprocess
import tempfile

from PyQt6 import QtCore, QtGui, QtWidgets

from qubes_helper.core import (
    _shquote,
    build_safe_remote_tar_extract_script,
    generate_screenshot_filename,
    parse_xdotool_geometry,
    save_clean_png,
    verify_png_is_clean,
)
from qubes_helper.dialogs import RegionSelectDialog, RemoteBrowseDialog
from qubes_helper.widgets import CommandRunner, LogView, qube_combo_refresh

log = logging.getLogger("qubes_helper")


def _grab_full_screen_pixmap():
    return QtWidgets.QApplication.primaryScreen().grabWindow(0)


def _pixmap_to_rgba_bytes(pixmap):
    """Qt may pad each scanline to a stride wider than width*4 for
    alignment; save_clean_png()/Pillow assume tightly packed rows, so a
    padded stride has to be stripped here rather than passed through."""
    image = pixmap.toImage().convertToFormat(QtGui.QImage.Format.Format_RGBA8888)
    width, height = image.width(), image.height()
    bytes_per_line = image.bytesPerLine()
    ptr = image.constBits()
    ptr.setsize(image.sizeInBytes())
    raw = bytes(ptr)
    if bytes_per_line == width * 4:
        return width, height, raw
    row_width = width * 4
    rows = [raw[i * bytes_per_line : i * bytes_per_line + row_width] for i in range(height)]
    return width, height, b"".join(rows)


def _select_window_geometry():
    """Runs `xdotool selectwindow` (blocks until the user clicks a
    window), then reads that window's exact bounds. Returns
    (rect, window_id, error)."""
    try:
        result = subprocess.run(["xdotool", "selectwindow"], capture_output=True, text=True, timeout=60)
    except Exception:
        return None, None, "xdotool selectwindow failed to run"
    window_id = result.stdout.strip()
    if result.returncode != 0 or not window_id:
        return None, None, "No window selected"

    try:
        geo_result = subprocess.run(
            ["xdotool", "getwindowgeometry", "--shell", window_id],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        return None, None, "xdotool getwindowgeometry failed to run"
    if geo_result.returncode != 0:
        return None, None, "Could not read window geometry"

    try:
        geo = parse_xdotool_geometry(geo_result.stdout)
    except ValueError as exc:
        return None, None, str(exc)
    rect = QtCore.QRect(geo["X"], geo["Y"], geo["WIDTH"], geo["HEIGHT"])
    return rect, window_id, None


def _raise_window(window_id):
    """Brings the selected window to the front before the actual grab -
    without this, a full-screen-grab-then-crop approach captures
    whatever is visually on top at that pixel, which can be a different
    window if the selected one was partially obscured. Best-effort; a
    failure here still lets capture proceed (just possibly still
    occluded)."""
    try:
        subprocess.run(["xdotool", "windowactivate", window_id], timeout=10)
    except Exception:
        pass


class FileTransferTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._pending_screenshot_path = None
        self._build_ui()
        # A tab embedded in QTabWidget never gets its own closeEvent
        # when the main window closes - confirmed live, only a genuine
        # top-level window does. aboutToQuit fires regardless of widget
        # hierarchy, whenever the application as a whole is closing.
        QtWidgets.QApplication.instance().aboutToQuit.connect(self._discard_pending_screenshot)

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        direction_box = QtWidgets.QGroupBox("Direction")
        direction_layout = QtWidgets.QHBoxLayout(direction_box)
        self.radio_to_qube = QtWidgets.QRadioButton("dom0 -> Qube")
        self.radio_from_qube = QtWidgets.QRadioButton("Qube -> dom0")
        self.radio_to_qube.setChecked(True)
        direction_layout.addWidget(self.radio_to_qube)
        direction_layout.addWidget(self.radio_from_qube)
        self.radio_to_qube.toggled.connect(self._update_mode)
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

        self.to_qube_box = QtWidgets.QGroupBox("dom0 -> Qube")
        to_form = QtWidgets.QFormLayout(self.to_qube_box)

        src_row = QtWidgets.QHBoxLayout()
        self.dom0_path_edit = QtWidgets.QLineEdit()
        src_row.addWidget(self.dom0_path_edit, stretch=1)
        pick_file_btn = QtWidgets.QPushButton("Choose file...")
        pick_file_btn.clicked.connect(self._pick_dom0_file)
        src_row.addWidget(pick_file_btn)
        pick_dir_btn = QtWidgets.QPushButton("Choose folder...")
        pick_dir_btn.clicked.connect(self._pick_dom0_dir)
        src_row.addWidget(pick_dir_btn)
        to_form.addRow("Source in dom0:", src_row)

        screenshot_row = QtWidgets.QHBoxLayout()
        screenshot_region_btn = QtWidgets.QPushButton("Screenshot (region)...")
        screenshot_region_btn.clicked.connect(self._capture_region)
        screenshot_row.addWidget(screenshot_region_btn)
        screenshot_window_btn = QtWidgets.QPushButton("Screenshot (window)...")
        screenshot_window_btn.clicked.connect(self._capture_window)
        screenshot_row.addWidget(screenshot_window_btn)
        to_form.addRow("Or capture:", screenshot_row)

        self.screenshot_preview_label = QtWidgets.QLabel()
        self.screenshot_preview_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.screenshot_preview_label.setStyleSheet("border: 1px solid gray;")
        self.screenshot_preview_label.setFixedHeight(160)
        self.screenshot_preview_label.setVisible(False)
        to_form.addRow("", self.screenshot_preview_label)

        self.screenshot_verify_label = QtWidgets.QLabel()
        self.screenshot_verify_label.setVisible(False)
        to_form.addRow("", self.screenshot_verify_label)

        self.to_qube_mode_quick = QtWidgets.QRadioButton(
            "Quick send (qvm-copy-to-vm - lands in ~/QubesIncoming/dom0/)"
        )
        self.to_qube_mode_packed = QtWidgets.QRadioButton(
            "Send to a specific path (packed as archive, unpacked automatically at a destination you choose)"
        )
        self.to_qube_mode_quick.setChecked(True)
        self.to_qube_mode_quick.toggled.connect(self._update_to_qube_dest_visibility)
        to_form.addRow(self.to_qube_mode_quick)
        to_form.addRow(self.to_qube_mode_packed)

        self.to_qube_dest_edit = QtWidgets.QLineEdit()
        self.to_qube_dest_edit.setPlaceholderText("e.g. /home/user/incoming (created if missing)")
        self.to_qube_dest_row = QtWidgets.QWidget()
        dest_row = QtWidgets.QHBoxLayout(self.to_qube_dest_row)
        dest_row.setContentsMargins(0, 0, 0, 0)
        dest_row.addWidget(self.to_qube_dest_edit, stretch=1)
        browse_dest_btn = QtWidgets.QPushButton("Browse...")
        browse_dest_btn.clicked.connect(self._browse_to_qube_dest)
        dest_row.addWidget(browse_dest_btn)
        self.to_qube_dest_label = QtWidgets.QLabel("Destination path in the qube:")
        to_form.addRow(self.to_qube_dest_label, self.to_qube_dest_row)

        layout.addWidget(self.to_qube_box)

        self.from_qube_box = QtWidgets.QGroupBox("Qube -> dom0")
        from_layout = QtWidgets.QFormLayout(self.from_qube_box)
        src_row = QtWidgets.QHBoxLayout()
        self.qube_src_edit = QtWidgets.QLineEdit()
        self.qube_src_edit.setPlaceholderText("e.g. /home/user/project or ~/file.txt")
        src_row.addWidget(self.qube_src_edit, stretch=1)
        browse_qube_btn = QtWidgets.QPushButton("Browse...")
        browse_qube_btn.clicked.connect(self._browse_qube_src)
        src_row.addWidget(browse_qube_btn)
        from_layout.addRow("Path in the qube:", src_row)

        dest_row = QtWidgets.QHBoxLayout()
        self.dom0_dest_edit = QtWidgets.QLineEdit(os.path.expanduser("~"))
        dest_row.addWidget(self.dom0_dest_edit, stretch=1)
        pick_dest_btn = QtWidgets.QPushButton("Choose destination folder...")
        pick_dest_btn.clicked.connect(self._pick_dom0_dest)
        dest_row.addWidget(pick_dest_btn)
        from_layout.addRow("Destination folder in dom0:", dest_row)
        layout.addWidget(self.from_qube_box)

        self.action_btn = QtWidgets.QPushButton("Send")
        self.action_btn.clicked.connect(self._run_transfer)
        layout.addWidget(self.action_btn)

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

        self._update_mode()
        self._update_to_qube_dest_visibility()

    def _update_mode(self):
        to_qube = self.radio_to_qube.isChecked()
        self.to_qube_box.setVisible(to_qube)
        self.from_qube_box.setVisible(not to_qube)
        self.action_btn.setText("Send" if to_qube else "Fetch")

    def _update_to_qube_dest_visibility(self):
        packed = self.to_qube_mode_packed.isChecked()
        self.to_qube_dest_row.setVisible(packed)
        self.to_qube_dest_label.setVisible(packed)

    def _pick_dom0_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Choose file")
        if path:
            self.dom0_path_edit.setText(path)

    def _pick_dom0_dir(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose folder")
        if path:
            self.dom0_path_edit.setText(path)

    def _pick_dom0_dest(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose destination folder")
        if path:
            self.dom0_dest_edit.setText(path)

    def _discard_pending_screenshot(self):
        """Removes a captured-but-not-yet-sent screenshot still on disk
        - called before starting a new capture (an earlier one that was
        never sent would otherwise sit there indefinitely), on window
        close, and after a send finishes (success or not). Also used
        for a file that failed metadata verification - refusing to fill
        the source field isn't enough on its own, the file itself
        shouldn't remain either. Also resets the preview and verify
        labels - without this a stale "Verified clean" from an earlier
        screenshot would keep showing after that screenshot was gone,
        misleadingly suggesting the current send was checked too."""
        self.screenshot_preview_label.clear()
        self.screenshot_preview_label.setVisible(False)
        self.screenshot_verify_label.clear()
        self.screenshot_verify_label.setVisible(False)
        if not self._pending_screenshot_path:
            return
        try:
            os.remove(self._pending_screenshot_path)
            os.rmdir(os.path.dirname(self._pending_screenshot_path))
        except OSError:
            pass
        self._pending_screenshot_path = None

    def _capture_region(self):
        self.window().hide()
        QtCore.QTimer.singleShot(150, self._do_capture_region)

    def _do_capture_region(self):
        full = _grab_full_screen_pixmap()
        dialog = RegionSelectDialog(full, parent=self)
        result = dialog.exec()
        self.window().show()
        if result != QtWidgets.QDialog.DialogCode.Accepted or not dialog.selected_rect:
            self.log.appendPlainText("Region capture cancelled.")
            return
        self._finish_screenshot_capture(full.copy(dialog.selected_rect))

    def _capture_window(self):
        self.window().hide()
        QtCore.QTimer.singleShot(150, self._do_capture_window)

    def _do_capture_window(self):
        rect, window_id, err = _select_window_geometry()
        if err or rect is None:
            self.window().show()
            self.log.appendPlainText(f"Window capture failed: {err}")
            return
        _raise_window(window_id)
        QtCore.QTimer.singleShot(200, lambda: self._finish_window_capture(rect))

    def _finish_window_capture(self, rect):
        full = _grab_full_screen_pixmap()
        self.window().show()
        self._finish_screenshot_capture(full.copy(rect))

    def _finish_screenshot_capture(self, pixmap):
        self._discard_pending_screenshot()
        width, height, rgba = _pixmap_to_rgba_bytes(pixmap)
        tmp_dir = tempfile.mkdtemp(prefix="qh-screenshot-")
        path = os.path.join(tmp_dir, generate_screenshot_filename())
        try:
            save_clean_png(width, height, rgba, path)
        except Exception as exc:
            self.log.appendPlainText(f"Failed to save screenshot: {exc}")
            return

        ok, chunks = verify_png_is_clean(path)
        if not ok:
            self._pending_screenshot_path = path
            self._discard_pending_screenshot()
            self.screenshot_verify_label.setText(f"REFUSING TO OFFER SEND - unexpected PNG chunks: {chunks}")
            self.screenshot_verify_label.setStyleSheet("color: red; font-weight: bold;")
            self.screenshot_verify_label.setVisible(True)
            self.log.appendPlainText(f"Metadata verification FAILED, discarded: {chunks}")
            return

        self._pending_screenshot_path = path
        self.dom0_path_edit.setText(path)
        self.screenshot_preview_label.setPixmap(
            pixmap.scaled(
                self.screenshot_preview_label.width() or 400, 160,
                QtCore.Qt.AspectRatioMode.KeepAspectRatio, QtCore.Qt.TransformationMode.SmoothTransformation,
            )
        )
        self.screenshot_preview_label.setVisible(True)
        self.screenshot_verify_label.setText(f"Verified clean - only chunks: {', '.join(chunks)}")
        self.screenshot_verify_label.setStyleSheet("color: green;")
        self.screenshot_verify_label.setVisible(True)
        self.log.appendPlainText(f"Captured {width}x{height} screenshot, verified clean ({', '.join(chunks)}).")

    def _current_qube(self):
        return self.qube_combo.currentData()

    def _browse_qube_src(self):
        qube = self._current_qube()
        if not qube:
            QtWidgets.QMessageBox.warning(self, "No qube", "Please select a qube.")
            return
        path = RemoteBrowseDialog.get_path(self, qube)
        if path:
            self.qube_src_edit.setText(path)

    def _browse_to_qube_dest(self):
        qube = self._current_qube()
        if not qube:
            QtWidgets.QMessageBox.warning(self, "No qube", "Please select a qube.")
            return
        start = self.to_qube_dest_edit.text().strip() or None
        path = RemoteBrowseDialog.get_path(self, qube, start_path=start)
        if path:
            self.to_qube_dest_edit.setText(path)

    def _run_transfer(self):
        qube = self._current_qube()
        if not qube:
            QtWidgets.QMessageBox.warning(self, "No qube", "Please select a qube.")
            return

        if self.radio_to_qube.isChecked():
            src = self.dom0_path_edit.text().strip()
            if not src:
                QtWidgets.QMessageBox.warning(self, "No path", "Please choose a file or folder.")
                return

            if self.to_qube_mode_quick.isChecked():
                cmd = f"qvm-copy-to-vm {_shquote(qube)} {_shquote(src)}"
            else:
                dest_dir = self.to_qube_dest_edit.text().strip()
                if not dest_dir:
                    QtWidgets.QMessageBox.warning(
                        self, "Missing destination", "Please enter a destination path in the qube."
                    )
                    return
                src_clean = src.rstrip("/")
                src_dir = os.path.dirname(src_clean) or "/"
                src_name = os.path.basename(src_clean)
                dest_check = dest_dir.rstrip("/") + "/" + src_name
                if self._remote_path_exists(qube, dest_check):
                    reply = QtWidgets.QMessageBox.question(
                        self, "Overwrite?",
                        f"'{dest_check}' already exists in '{qube}' - continue and possibly overwrite it?",
                        QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                    )
                    if reply != QtWidgets.QMessageBox.StandardButton.Yes:
                        return
                cmd = (
                    f"tar czf - -C {_shquote(src_dir)} {_shquote(src_name)} | "
                    f"qvm-run --pass-io {_shquote(qube)} "
                    f"'mkdir -p {_shquote(dest_dir)} && tar xzf - -C {_shquote(dest_dir)}'"
                )
            commands = [cmd]
        else:
            src = self.qube_src_edit.text().strip()
            dest_dir = self.dom0_dest_edit.text().strip()
            if not src or not dest_dir:
                QtWidgets.QMessageBox.warning(
                    self, "Missing input", "Please provide both a source path and a destination folder."
                )
                return
            src_clean = src.rstrip("/")
            src_dir = os.path.dirname(src_clean) or "/"
            src_name = os.path.basename(src_clean)
            local_check = os.path.join(dest_dir, src_name)
            if os.path.exists(local_check):
                reply = QtWidgets.QMessageBox.question(
                    self, "Overwrite?",
                    f"'{local_check}' already exists in dom0 - continue and possibly overwrite it?",
                    QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                )
                if reply != QtWidgets.QMessageBox.StandardButton.Yes:
                    return
            cmd = build_safe_remote_tar_extract_script(qube, src_dir, src_name, dest_dir, use_sudo=False)
            commands = [cmd]

        self._start_runner(commands)

    def _remote_path_exists(self, qube, path):
        cmd = f"qvm-run -p {_shquote(qube)} 'test -e {_shquote(path)}'"
        try:
            r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=15)
            return r.returncode == 0
        except Exception:
            log.debug("_remote_path_exists(%s, %s) failed, assuming absent", qube, path, exc_info=True)
            return False

    def _start_runner(self, commands):
        self.log.clear()
        self.action_btn.setEnabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_finished)
        self.runner.start()

    def _on_finished(self, success):
        self.action_btn.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self._discard_pending_screenshot()
