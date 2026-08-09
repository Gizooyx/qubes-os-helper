#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Backwards-compat shim - lets `python3 qubes_helper.py` keep working;
see qubes_helper/__main__.py for the actual entry point."""

from qubes_helper.app import main

if __name__ == "__main__":
    main()
