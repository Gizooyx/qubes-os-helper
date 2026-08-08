# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Qt-dependent icon helpers: small hand-drawn status dots/swatches. Split
from core.py specifically because these touch QtGui/QtCore and so need a
real Qt environment to import at all - core.py stays importable (and
testable) without PyQt6 installed."""

import functools

from PyQt6 import QtCore, QtGui

from qubes_helper.core import LABEL_COLORS


def state_dot_color(state):
    """Map a qvm-ls STATE value to a status-dot color."""
    s = (state or "").strip().lower()
    if s == "running":
        return QtGui.QColor("#2ecc71")  # green
    if s in ("transient", "paused", "suspended"):
        return QtGui.QColor("#f39c12")  # amber - starting/stopping/paused
    return QtGui.QColor("#95a5a6")  # gray - halted


@functools.lru_cache(maxsize=None)
def state_dot_icon(state, size=12):
    """Small filled circle reflecting a qube's running state, so lists and
    dropdowns show it at a glance. Cached - called once per qube on
    every refresh, but only a handful of distinct states exist."""
    pixmap = QtGui.QPixmap(size, size)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.setBrush(state_dot_color(state))
    painter.setPen(QtCore.Qt.PenStyle.NoPen)
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QtGui.QIcon(pixmap)


@functools.lru_cache(maxsize=None)
def label_swatch_icon(label, size=14):
    """Small filled square in a qube's label color, so it's recognizable
    at a glance instead of just text. Cached - only 8 labels exist."""
    color = QtGui.QColor(LABEL_COLORS.get((label or "").strip().lower(), "#95a5a6"))
    pixmap = QtGui.QPixmap(size, size)
    pixmap.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(pixmap)
    painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    painter.setBrush(color)
    painter.setPen(QtGui.QPen(QtGui.QColor(0, 0, 0, 60)))
    painter.drawRoundedRect(1, 1, size - 2, size - 2, 3, 3)
    painter.end()
    return QtGui.QIcon(pixmap)
