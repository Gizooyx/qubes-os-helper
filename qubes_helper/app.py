# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Application entry point."""

import logging
import os
import sys

from PyQt6 import QtWidgets

from qubes_helper.main_window import MainWindow


def main():
    level = logging.DEBUG if os.environ.get("QUBES_HELPER_DEBUG") else logging.WARNING
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    app = QtWidgets.QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
