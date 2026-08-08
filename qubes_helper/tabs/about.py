# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""About tab: static text, defined in ABOUT_HTML below."""

from PyQt6 import QtCore, QtWidgets

ABOUT_HTML = """
<h3>QubesOS Helper</h3>
<p>Version 1.2</p>
<p>A dom0 GUI for everyday qube-management tasks.</p>
<p>By Gizooyx &#8212; <a href="https://github.com/Gizooyx">github.com/Gizooyx</a></p>
<p>Licensed under GPL-3.0-or-later</p>
"""


class AboutTab(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        label = QtWidgets.QLabel(ABOUT_HTML)
        label.setTextFormat(QtCore.Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        label.setContentsMargins(12, 12, 12, 12)
        # dom0 has no browser of its own - Qubes routes an opened URL to
        # qubes.OpenURL, which launches it in a disposable qube instead.
        label.setOpenExternalLinks(True)
        layout.addWidget(label)
        layout.addStretch(1)
