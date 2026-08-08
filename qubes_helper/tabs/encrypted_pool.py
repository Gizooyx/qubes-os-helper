# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Encrypted Pool tab: create/open/close/remove a LUKS+LVM-thin storage
pool for sensitive qubes. Closed means gone from 'qvm-pool --list', not
just locked-but-listed - matches what closing actually does."""

import logging

from PyQt6 import QtWidgets

from qubes_helper.core import (
    _shquote,
    build_cryptpool_close_script,
    build_cryptpool_create_script,
    build_cryptpool_open_script,
    build_cryptpool_remove_script,
    build_dom0_resize_script,
    dom0_free_gb,
    list_cryptpools,
    list_pool_names,
    list_qubes,
    qubes_in_pool,
    validate_cryptpool_name,
)
from qubes_helper.icons import state_dot_icon
from qubes_helper.widgets import CommandRunner, LogView

log = logging.getLogger("qubes_helper")


class EncryptedPoolTab(QtWidgets.QWidget):
    """One pool at a time selected from the list below. A pool is
    recognized as ours by a <name>.img file under /var/lib/qubes/pools/ -
    see core.list_cryptpools()."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._build_ui()
        self._refresh_pools()

    @staticmethod
    def _as_root(script):
        """Every cryptpool script (losetup/cryptsetup/pvcreate/vgcreate/...)
        needs root - other tabs prefix single commands with 'sudo', but
        this is a multi-line script, so the whole thing runs as one 'sudo
        bash -c' invocation instead. stdin (the passphrase) passes through
        sudo to the inner bash/cryptsetup unchanged."""
        return f"sudo bash -c {_shquote(script)}"

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        create_box = QtWidgets.QGroupBox("Create new encrypted pool")
        create_form = QtWidgets.QFormLayout(create_box)

        self.new_name_edit = QtWidgets.QLineEdit()
        self.new_name_edit.setPlaceholderText("e.g. mysecrets - never 'vault', see tooltip")
        self.new_name_edit.setToolTip(
            "QubesOS ships a default AppVM named 'vault' on a stock install. A pool "
            "sharing that name is confusing even though it's no longer unsafe - pick "
            "something else."
        )
        create_form.addRow("Pool name:", self.new_name_edit)

        self.new_size_spin = QtWidgets.QSpinBox()
        self.new_size_spin.setRange(1, 2000)
        self.new_size_spin.setValue(5)
        self.new_size_spin.setSuffix(" GB")
        create_form.addRow("Size:", self.new_size_spin)

        create_btn = QtWidgets.QPushButton("Check space && create")
        create_btn.clicked.connect(self._run_create)
        create_form.addRow(create_btn)
        self.create_btn = create_btn

        layout.addWidget(create_box)

        pools_box = QtWidgets.QGroupBox("Encrypted pools")
        pools_layout = QtWidgets.QVBoxLayout(pools_box)

        select_row = QtWidgets.QHBoxLayout()
        select_row.addWidget(QtWidgets.QLabel("Pool:"))
        self.pool_combo = QtWidgets.QComboBox()
        self.pool_combo.currentIndexChanged.connect(self._update_status)
        select_row.addWidget(self.pool_combo, stretch=1)
        refresh_btn = QtWidgets.QPushButton("Refresh")
        refresh_btn.clicked.connect(self._refresh_pools)
        select_row.addWidget(refresh_btn)
        pools_layout.addLayout(select_row)

        status_row = QtWidgets.QHBoxLayout()
        status_row.addWidget(QtWidgets.QLabel("Status:"))
        self.status_icon_label = QtWidgets.QLabel()
        status_row.addWidget(self.status_icon_label)
        self.status_text_label = QtWidgets.QLabel("(no pools)")
        status_row.addWidget(self.status_text_label, stretch=1)
        pools_layout.addLayout(status_row)

        btn_row = QtWidgets.QHBoxLayout()
        self.open_btn = QtWidgets.QPushButton("Open")
        self.open_btn.clicked.connect(self._run_open)
        btn_row.addWidget(self.open_btn)
        self.close_btn = QtWidgets.QPushButton("Close")
        self.close_btn.clicked.connect(self._run_close)
        btn_row.addWidget(self.close_btn)
        self.remove_btn = QtWidgets.QPushButton("Remove")
        self.remove_btn.setStyleSheet("color: #cc0000;")
        self.remove_btn.clicked.connect(self._run_remove)
        btn_row.addWidget(self.remove_btn)
        pools_layout.addLayout(btn_row)

        layout.addWidget(pools_box)

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

    # --- pool list / status ---

    def _refresh_pools(self):
        current = self.pool_combo.currentText()
        self._pools = list_cryptpools()
        self.pool_combo.clear()
        self.pool_combo.addItems([name for name, _open in self._pools])
        idx = self.pool_combo.findText(current)
        self.pool_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._update_status()

    def _selected_pool_open(self):
        name = self.pool_combo.currentText()
        for pool_name, is_open in self._pools:
            if pool_name == name:
                return is_open
        return None

    def _update_status(self):
        name = self.pool_combo.currentText()
        is_open = self._selected_pool_open()
        if not name or is_open is None:
            self.status_icon_label.setPixmap(state_dot_icon("halted").pixmap(12, 12))
            self.status_text_label.setText("(no pools)")
            self.open_btn.setEnabled(False)
            self.close_btn.setEnabled(False)
            self.remove_btn.setEnabled(False)
            return
        self.status_icon_label.setPixmap(
            state_dot_icon("running" if is_open else "halted").pixmap(12, 12)
        )
        self.status_text_label.setText("Open" if is_open else "Closed (no active pool)")
        self.open_btn.setEnabled(not is_open)
        self.close_btn.setEnabled(is_open)
        self.remove_btn.setEnabled(True)

    # --- create ---

    def _run_create(self):
        name = self.new_name_edit.text().strip()
        size_gb = self.new_size_spin.value()

        # Blocks against every registered pool (not just ones we made) and
        # every existing qube name - see core.validate_cryptpool_name.
        registered_pools = list_pool_names(default_first=False)
        qube_names = [n for n, _s, _k in list_qubes()]

        err = validate_cryptpool_name(name, registered_pools, qube_names)
        if err:
            QtWidgets.QMessageBox.warning(self, "Invalid name", err)
            return

        free_gb = dom0_free_gb()
        if free_gb < size_gb:
            self._offer_resize(free_gb, size_gb)
            return

        reply = QtWidgets.QMessageBox.question(
            self, "Create pool?",
            f"Create a {size_gb}GB encrypted pool named '{name}'?\n\n"
            f"dom0 has {free_gb}GB free.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        passphrase = self._prompt_new_passphrase()
        if passphrase is None:
            return

        script = self._as_root(build_cryptpool_create_script(name, size_gb))
        stdin_payload = ((passphrase + "\n") * 2).encode()
        passphrase = None  # noqa: F841 - drop the reference now that it's encoded

        self.log.clear()
        self.create_btn.setEnabled(False)
        self.runner = CommandRunner([script], stop_on_failure=True, stdin_inputs=[stdin_payload])
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_create_finished)
        self.runner.start()

    def _on_create_finished(self, success):
        self.create_btn.setEnabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        if success:
            self.new_name_edit.clear()
        self._refresh_pools()

    def _offer_resize(self, free_gb, needed_gb):
        reply = QtWidgets.QMessageBox.question(
            self, "Not enough space",
            f"dom0 only has {free_gb}GB free, but this pool needs {needed_gb}GB.\n\n"
            "Grow dom0's own root filesystem first? This resizes dom0 itself, at your "
            "own risk - do this only if you understand what it does.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        add_gb, ok = QtWidgets.QInputDialog.getInt(
            self, "Grow dom0", "Grow dom0's root filesystem by how many GB?",
            value=max(needed_gb - free_gb, 1), min=1, max=2000,
        )
        if not ok:
            return

        confirm1 = QtWidgets.QMessageBox.warning(
            self, "Confirm dom0 resize (1/2)",
            f"This runs 'lvresize -L +{add_gb}G' and 'resize2fs' on dom0's own root "
            "filesystem. This is your admin domain, not a disposable qube. Continue?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if confirm1 != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        typed, ok = QtWidgets.QInputDialog.getText(
            self, "Confirm dom0 resize (2/2)",
            f"Type GROW to confirm resizing dom0's root filesystem by {add_gb}GB:",
        )
        if not ok or typed.strip() != "GROW":
            QtWidgets.QMessageBox.warning(self, "Not confirmed", "Resize cancelled - typed confirmation didn't match.")
            return

        script = build_dom0_resize_script(add_gb)
        self.log.clear()
        self.create_btn.setEnabled(False)
        self.runner = CommandRunner([script], stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_resize_finished)
        self.runner.start()

    def _on_resize_finished(self, success):
        self.create_btn.setEnabled(True)
        if success:
            self.log.append_text(
                f"\n=== dom0 resized ({dom0_free_gb()}GB now free). "
                "Click 'Check space && create' again to continue. ===\n"
            )
        else:
            self.log.append_text("\n=== Resize failed - see output above. ===\n")

    def _prompt_new_passphrase(self):
        pw1, ok = QtWidgets.QInputDialog.getText(
            self, "Set passphrase", "New LUKS passphrase for this pool:",
            QtWidgets.QLineEdit.EchoMode.Password,
        )
        if not ok or not pw1:
            return None
        pw2, ok = QtWidgets.QInputDialog.getText(
            self, "Confirm passphrase", "Enter the same passphrase again:",
            QtWidgets.QLineEdit.EchoMode.Password,
        )
        if not ok:
            return None
        if pw1 != pw2:
            QtWidgets.QMessageBox.warning(self, "Doesn't match", "Passphrases didn't match - nothing created.")
            return None
        return pw1

    # --- open ---

    def _run_open(self):
        name = self.pool_combo.currentText()
        if not name:
            return
        pw, ok = QtWidgets.QInputDialog.getText(
            self, "Unlock pool", f"LUKS passphrase for '{name}':",
            QtWidgets.QLineEdit.EchoMode.Password,
        )
        if not ok or not pw:
            return

        script = self._as_root(build_cryptpool_open_script(name))
        stdin_payload = (pw + "\n").encode()
        pw = None  # noqa: F841

        self.log.clear()
        self._set_pool_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=True, stdin_inputs=[stdin_payload])
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_open_close_finished)
        self.runner.start()

    # --- close ---

    def _run_close(self):
        name = self.pool_combo.currentText()
        if not name:
            return
        reply = QtWidgets.QMessageBox.question(
            self, "Close pool?",
            f"Close '{name}'? This hides its qubes from menus and wipes the "
            "encryption key from kernel memory.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        members = qubes_in_pool(name)
        script = self._as_root(build_cryptpool_close_script(name, members))

        self.log.clear()
        self._set_pool_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_open_close_finished)
        self.runner.start()

    def _on_open_close_finished(self, success):
        self._set_pool_buttons_enabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self._refresh_pools()

    def _set_pool_buttons_enabled(self, enabled):
        for b in (self.open_btn, self.close_btn, self.remove_btn):
            b.setEnabled(enabled)
        if enabled:
            self._update_status()

    # --- remove ---

    def _run_remove(self):
        name = self.pool_combo.currentText()
        if not name:
            return

        members = qubes_in_pool(name)
        preview = "\n".join(f"  - {m}" for m in members) if members else "  (none found)"
        typed, ok = QtWidgets.QInputDialog.getText(
            self, "Confirm removal",
            f"This PERMANENTLY DELETES pool '{name}' and every qube stored in it:\n\n"
            f"{preview}\n\n"
            f"Type the pool's name to confirm:",
        )
        if not ok:
            return
        if typed.strip() != name:
            QtWidgets.QMessageBox.warning(self, "Name doesn't match", "Nothing removed - typed name didn't match.")
            return

        script = self._as_root(build_cryptpool_remove_script(name, members))

        self.log.clear()
        self._set_pool_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_open_close_finished)
        self.runner.start()
