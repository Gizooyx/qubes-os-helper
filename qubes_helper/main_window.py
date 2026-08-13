# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The main window: wires all tabs together."""

from PyQt6 import QtWidgets

from qubes_helper.tabs.about import AboutTab
from qubes_helper.tabs.backup import BackupTab
from qubes_helper.tabs.clipboard import ClipboardTab
from qubes_helper.tabs.create_qube import QubeWizardTab
from qubes_helper.tabs.encrypted_pool import EncryptedPoolsTab
from qubes_helper.tabs.file_transfer import FileTransferTab
from qubes_helper.tabs.salt_formulas import SaltFormulaTab
from qubes_helper.tabs.software_inventory import SoftwareInventoryTab
from qubes_helper.tabs.template_overview import TemplateOverviewTab


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("QubesOS Helper")

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(FileTransferTab(), "File Transfer")
        tabs.addTab(ClipboardTab(), "Text / Clipboard")
        tabs.addTab(SaltFormulaTab(), "Salt Formulas")
        tabs.addTab(TemplateOverviewTab(), "Overview")
        tabs.addTab(SoftwareInventoryTab(), "Software Inventory")
        tabs.addTab(QubeWizardTab(), "Create Qube")
        tabs.addTab(EncryptedPoolsTab(), "Encrypted Pools")
        tabs.addTab(BackupTab(), "Backup")
        tabs.addTab(AboutTab(), "About")
        self.setCentralWidget(tabs)

        # Tab bar's own width, not QTabWidget.sizeHint() (reflects
        # whichever page is visible). +2 covers the tab bar's border.
        tab_bar_width = tabs.tabBar().sizeHint().width() + 2
        target_height = max(580, self.sizeHint().height())
        # Fixed size disables drag-resize; window-manager Maximize still works.
        self.setFixedSize(tab_bar_width, target_height)
