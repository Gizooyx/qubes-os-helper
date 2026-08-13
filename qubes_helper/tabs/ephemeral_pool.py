# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ephemeral Pool tab: no passphrase, no persistence by design - a fresh
pool with a random key is created on every boot and destroyed on every
shutdown, automatically, via a systemd service. A deliberately different
category of feature from every other tab in this tool - everything else
only runs while you're actively using it; this one keeps running
unattended once set up. See the warning label built in _build_ui.

Nested under EncryptedPoolsTab (qubes_helper/tabs/encrypted_pool.py),
next to LUKS Pool, one level below the main tab bar."""

import logging

from PyQt6 import QtCore, QtWidgets

from qubes_helper.core import (
    _shquote,
    build_ephemeralpool_clone_script,
    build_ephemeralpool_create_script,
    build_ephemeralpool_destroy_script,
    build_ephemeralpool_install_service_script,
    build_ephemeralpool_save_selection_script,
    build_ephemeralpool_save_size_script,
    build_ephemeralpool_systemd_unit,
    build_ephemeralpool_uninstall_service_script,
    dom0_free_gb,
    ephemeralpool_clone_name,
    EPHEMERALPOOL_DEFAULT_SIZE_GB,
    EPHEMERALPOOL_NAME,
    get_ephemeralpool_size_gb,
    list_dvm_templates,
    list_ephemeralpool_selected_templates,
    list_pool_names,
    qubes_in_pool,
)
from qubes_helper.widgets import CommandRunner, Dom0ResizeHelper, LogView

log = logging.getLogger("qubes_helper")


class EphemeralPoolTab(QtWidgets.QWidget):
    """Fresh key every boot, destroyed every shutdown - deliberately not
    persistent, unlike LUKS Pool. Once "Set up automatic ephemeral
    pool" is used, a systemd service keeps this running unattended,
    forever, until "Uninstall everything" is clicked - see the warning
    label built in _build_ui.

    Which DVM templates get cloned in on each boot is remembered via a
    qvm-features flag set directly on the template
    (core.EPHEMERALPOOL_SELECT_FEATURE) rather than a new config file -
    reuses the same persistence mechanism Qubes' own
    template_for_dispvms already relies on."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runner = None
        self._previously_selected = set()
        self._build_ui()
        self._resize_helper = Dom0ResizeHelper(self, self.log)
        # Nothing loaded here or on tab-open, on purpose - only "Refresh
        # DVM template list" queries anything. An earlier auto-refresh-
        # on-open version was reverted at the user's request.

    @staticmethod
    def _as_root(script):
        """Same wrapping as EncryptedPoolTab._as_root - a multi-line
        script runs as one 'sudo bash -c' invocation, not per-line sudo."""
        return f"sudo bash -c {_shquote(script)}"

    def _build_ui(self):
        layout = QtWidgets.QVBoxLayout(self)

        warning = QtWidgets.QLabel(
            "Different from LUKS Pool: no passphrase, no persistence by "
            "design. A fresh encrypted pool with a random key is created on "
            "every boot and destroyed on every shutdown."
        )
        warning.setWordWrap(True)
        warning.setStyleSheet("color: #b35900;")
        layout.addWidget(warning)

        size_row = QtWidgets.QHBoxLayout()
        size_row.addWidget(QtWidgets.QLabel("Pool size (GB):"))
        self.size_spin = QtWidgets.QSpinBox()
        self.size_spin.setRange(1, 2000)
        self.size_spin.setValue(EPHEMERALPOOL_DEFAULT_SIZE_GB)
        size_row.addWidget(self.size_spin)
        size_row.addStretch(1)
        layout.addLayout(size_row)

        templates_box = QtWidgets.QGroupBox("DVM templates to include")
        templates_layout = QtWidgets.QVBoxLayout(templates_box)
        refresh_btn = QtWidgets.QPushButton("Refresh DVM template list")
        refresh_btn.clicked.connect(self._on_refresh_templates)
        templates_layout.addWidget(refresh_btn)
        self.template_list = QtWidgets.QListWidget()
        templates_layout.addWidget(self.template_list)
        layout.addWidget(templates_box)

        self.setup_btn = QtWidgets.QPushButton(
            "Set up automatic ephemeral pool (save selection + install boot service)"
        )
        self.setup_btn.clicked.connect(self._on_setup_automatic)
        layout.addWidget(self.setup_btn)

        self.uninstall_everything_btn = QtWidgets.QPushButton(
            "Uninstall everything (boot service + pool + saved selection)"
        )
        self.uninstall_everything_btn.setStyleSheet("color: #cc0000;")
        self.uninstall_everything_btn.clicked.connect(self._on_uninstall_everything)
        layout.addWidget(self.uninstall_everything_btn)

        self.advanced_toggle_btn = QtWidgets.QPushButton("▸ Show advanced/manual controls")
        self.advanced_toggle_btn.setCheckable(True)
        self.advanced_toggle_btn.toggled.connect(self._on_toggle_advanced)
        layout.addWidget(self.advanced_toggle_btn)

        self.advanced_container = QtWidgets.QWidget()
        advanced_layout = QtWidgets.QVBoxLayout(self.advanced_container)
        advanced_layout.setContentsMargins(0, 0, 0, 0)

        pool_row = QtWidgets.QHBoxLayout()
        self.create_pool_btn = QtWidgets.QPushButton("Create pool now (manual)")
        self.create_pool_btn.clicked.connect(self._on_create_pool)
        pool_row.addWidget(self.create_pool_btn)
        self.remove_pool_btn = QtWidgets.QPushButton("Remove pool now (manual)")
        self.remove_pool_btn.clicked.connect(self._on_remove_pool)
        pool_row.addWidget(self.remove_pool_btn)
        advanced_layout.addLayout(pool_row)

        clone_row = QtWidgets.QHBoxLayout()
        self.clone_btn = QtWidgets.QPushButton("Clone selected into pool")
        self.clone_btn.clicked.connect(self._on_clone)
        clone_row.addWidget(self.clone_btn)
        self.list_contents_btn = QtWidgets.QPushButton("List pool contents")
        self.list_contents_btn.clicked.connect(self._on_list_contents)
        clone_row.addWidget(self.list_contents_btn)
        advanced_layout.addLayout(clone_row)

        self.save_selection_btn = QtWidgets.QPushButton("Save selection only (qvm-features flag)")
        self.save_selection_btn.clicked.connect(self._on_save_selection)
        advanced_layout.addWidget(self.save_selection_btn)

        service_row = QtWidgets.QHBoxLayout()
        self.install_service_btn = QtWidgets.QPushButton("Install boot service only")
        self.install_service_btn.clicked.connect(self._on_install_service)
        service_row.addWidget(self.install_service_btn)
        self.uninstall_service_btn = QtWidgets.QPushButton("Uninstall boot service only")
        self.uninstall_service_btn.clicked.connect(self._on_uninstall_service)
        service_row.addWidget(self.uninstall_service_btn)
        advanced_layout.addLayout(service_row)

        self.advanced_container.setVisible(False)
        layout.addWidget(self.advanced_container)

        layout.addWidget(QtWidgets.QLabel("Output:"))
        self.log = LogView()
        layout.addWidget(self.log, stretch=1)

    def _on_toggle_advanced(self, checked):
        self.advanced_container.setVisible(checked)
        self.advanced_toggle_btn.setText(
            "▾ Hide advanced/manual controls" if checked else "▸ Show advanced/manual controls"
        )

    # --- template list / selection ---

    def _on_refresh_templates(self):
        try:
            templates = list_dvm_templates()
            already_selected = set(list_ephemeralpool_selected_templates())
        except Exception as exc:
            log.exception("EphemeralPoolTab: refresh failed")
            self.log.setPlainText(f"Failed to list DVM templates: {exc}")
            return
        self._previously_selected = already_selected
        self.template_list.clear()
        if not templates:
            self.log.setPlainText(
                "No DVM templates found (no qube has template_for_dispvms=True)."
            )
            return
        for name in templates:
            item = QtWidgets.QListWidgetItem(name)
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                QtCore.Qt.CheckState.Checked
                if name in already_selected
                else QtCore.Qt.CheckState.Unchecked
            )
            self.template_list.addItem(item)
        try:
            self.size_spin.setValue(get_ephemeralpool_size_gb())
        except Exception:
            log.debug("EphemeralPoolTab: reading saved pool size failed", exc_info=True)
        self.log.setPlainText(
            f"Found {len(templates)} DVM template(s), "
            f"{len(already_selected)} already saved as selected."
        )

    def _checked_templates(self):
        result = []
        for i in range(self.template_list.count()):
            item = self.template_list.item(i)
            if item.checkState() == QtCore.Qt.CheckState.Checked:
                result.append(item.text())
        return result

    def _selection_diff(self):
        """Only the real changes since the last Refresh - not every
        checked/unchecked item in the list. Without this, saving would
        emit a 'removed' line for every template that was never selected
        in the first place, burying the one real change under no-op
        noise."""
        currently_checked = set(self._checked_templates())
        newly_selected = [n for n in currently_checked if n not in self._previously_selected]
        newly_deselected = [n for n in self._previously_selected if n not in currently_checked]
        return newly_selected, newly_deselected

    def _vm_pairs(self):
        return [(name, ephemeralpool_clone_name(name)) for name in self._checked_templates()]

    @staticmethod
    def _service_unit():
        exec_start = "python3 -m qubes_helper.ephemeralpool_boot create"
        exec_stop = "python3 -m qubes_helper.ephemeralpool_boot destroy"
        return build_ephemeralpool_systemd_unit(exec_start, exec_stop)

    def _has_enough_free_space(self, size_gb):
        """Same root filesystem as LUKS Pool's own image files
        (dom0_free_gb() measures '/'), so both features compete for the
        same free space - offers the same resize flow (Dom0ResizeHelper,
        shared with LUKS Pool) rather than just pointing elsewhere."""
        free_gb = dom0_free_gb()
        if free_gb >= size_gb:
            return True
        self._resize_helper.offer(free_gb, size_gb, buttons=(
            self.setup_btn, self.uninstall_everything_btn, self.create_pool_btn,
            self.remove_pool_btn, self.clone_btn, self.list_contents_btn,
            self.save_selection_btn, self.install_service_btn, self.uninstall_service_btn,
        ))
        return False

    # --- setup / uninstall everything (recommended path) ---

    def _on_setup_automatic(self):
        if not self._has_enough_free_space(self.size_spin.value()):
            return

        if not self._checked_templates():
            reply = QtWidgets.QMessageBox.warning(
                self, "No DVM templates selected",
                "No DVM template is currently checked. The automatic boot "
                "service would still be installed and would create and "
                "destroy an empty encrypted pool on every boot and "
                "shutdown, forever - with nothing cloned into it.\n\n"
                "Continue anyway?",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No,
            )
            if reply != QtWidgets.QMessageBox.StandardButton.Yes:
                return

        newly_selected, newly_deselected = self._selection_diff()
        reply = QtWidgets.QMessageBox.question(
            self, "Set up automatic ephemeral pool?",
            "This saves your template selection and installs a systemd service "
            "that creates a fresh encrypted pool on every boot and destroys it "
            "on every shutdown - automatically, from now on, even when this "
            "tool isn't open. Continue?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        commands = [self._as_root(build_ephemeralpool_save_size_script(self.size_spin.value()))]
        if newly_selected or newly_deselected:
            commands.append(
                self._as_root(build_ephemeralpool_save_selection_script(newly_selected, newly_deselected))
            )
        commands.append(self._as_root(build_ephemeralpool_install_service_script(self._service_unit())))

        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_setup_finished)
        self.runner.start()

    def _on_setup_finished(self, success):
        self._set_all_buttons_enabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self._previously_selected = set(self._checked_templates())

    def _on_uninstall_everything(self):
        try:
            pool_names = list_pool_names(default_first=False)
        except Exception:
            pool_names = []
        pool_exists = EPHEMERALPOOL_NAME in pool_names
        try:
            members = qubes_in_pool(EPHEMERALPOOL_NAME) if pool_exists else []
        except Exception:
            members = []
        preview = "\n".join(f"  - {m}" for m in members) if members else "  (none found)"

        reply = QtWidgets.QMessageBox.question(
            self, "Uninstall everything?",
            "This disables and removes the boot service, destroys the ephemeral "
            "pool if one currently exists, and clears every saved template "
            "selection - back to the state before this feature was ever used. "
            "Safe even if some of these were never actually set up.\n\n"
            f"Qubes currently in the pool:\n{preview}\n\nContinue?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return

        commands = [self._as_root(build_ephemeralpool_uninstall_service_script())]
        if pool_exists:
            commands.append(self._as_root(build_ephemeralpool_destroy_script(members)))

        try:
            previously_selected = list_ephemeralpool_selected_templates()
        except Exception:
            previously_selected = []
        if previously_selected:
            commands.append(
                self._as_root(build_ephemeralpool_save_selection_script(selected=[], deselected=previously_selected))
            )

        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner(commands, stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_uninstall_everything_finished)
        self.runner.start()

    def _on_uninstall_everything_finished(self, success):
        self._set_all_buttons_enabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self._previously_selected = set()

    def _set_all_buttons_enabled(self, enabled):
        for b in (
            self.setup_btn, self.uninstall_everything_btn, self.create_pool_btn,
            self.remove_pool_btn, self.clone_btn, self.list_contents_btn,
            self.save_selection_btn, self.install_service_btn, self.uninstall_service_btn,
        ):
            b.setEnabled(enabled)

    # --- advanced/manual: pool create/remove ---

    def _on_create_pool(self):
        size_gb = self.size_spin.value()
        if not self._has_enough_free_space(size_gb):
            return
        reply = QtWidgets.QMessageBox.question(
            self, "Create pool now?",
            f"Create a {size_gb}GB ephemeral pool right now, "
            "for testing? (This is separate from the automatic boot service - use "
            "'Set up automatic ephemeral pool' above for normal use.)",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        script = self._as_root(build_ephemeralpool_create_script(size_gb))
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_generic_finished)
        self.runner.start()

    def _on_remove_pool(self):
        try:
            members = qubes_in_pool(EPHEMERALPOOL_NAME)
        except Exception:
            members = []
        preview = "\n".join(f"  - {m}" for m in members) if members else "  (none found)"
        reply = QtWidgets.QMessageBox.question(
            self, "Remove pool now?",
            f"This destroys the ephemeral pool and every qube stored in it:\n\n"
            f"{preview}\n\nContinue?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No,
        )
        if reply != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        script = self._as_root(build_ephemeralpool_destroy_script(members))
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_generic_finished)
        self.runner.start()

    # --- advanced/manual: clone / list contents ---

    def _on_clone(self):
        pairs = self._vm_pairs()
        if not pairs:
            self.log.setPlainText("No templates selected - tick at least one above.")
            return
        script = self._as_root(build_ephemeralpool_clone_script(pairs))
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_generic_finished)
        self.runner.start()

    def _on_list_contents(self):
        try:
            pool_names = list_pool_names(default_first=False)
        except Exception as exc:
            self.log.setPlainText(f"Failed to list pools: {exc}")
            return
        if EPHEMERALPOOL_NAME not in pool_names:
            self.log.setPlainText(
                f"Pool '{EPHEMERALPOOL_NAME}' does not exist - click 'Create pool now' first."
            )
            return
        members = qubes_in_pool(EPHEMERALPOOL_NAME)
        if not members:
            self.log.setPlainText(f"Pool '{EPHEMERALPOOL_NAME}' exists but has no qubes in it.")
        else:
            self.log.setPlainText(f"Qubes in '{EPHEMERALPOOL_NAME}':\n" + "\n".join(members))

    # --- advanced/manual: save selection only ---

    def _on_save_selection(self):
        newly_selected, newly_deselected = self._selection_diff()
        if not newly_selected and not newly_deselected:
            self.log.setPlainText("No change since the last refresh - nothing to save.")
            return
        script = self._as_root(build_ephemeralpool_save_selection_script(newly_selected, newly_deselected))
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_save_selection_finished)
        self.runner.start()

    def _on_save_selection_finished(self, success):
        self._set_all_buttons_enabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
        self._previously_selected = set(self._checked_templates())

    # --- advanced/manual: boot service only ---

    def _on_install_service(self):
        script = self._as_root(build_ephemeralpool_install_service_script(self._service_unit()))
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=True)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_generic_finished)
        self.runner.start()

    def _on_uninstall_service(self):
        script = self._as_root(build_ephemeralpool_uninstall_service_script())
        self.log.clear()
        self._set_all_buttons_enabled(False)
        self.runner = CommandRunner([script], stop_on_failure=False)
        self.runner.output.connect(self.log.append_text)
        self.runner.meta.connect(self.log.append_text)
        self.runner.finished.connect(self._on_generic_finished)
        self.runner.start()

    def _on_generic_finished(self, success):
        self._set_all_buttons_enabled(True)
        self.log.append_text("\n=== Done (success) ===\n" if success else "\n=== Done (with errors) ===\n")
