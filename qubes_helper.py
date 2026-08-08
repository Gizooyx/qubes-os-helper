#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Gizooyx
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Thin backward-compatible launcher: keeps `python3 qubes_helper.py`
working exactly as before, now that the actual code lives in the
qubes_helper/ package. Equivalent to `python3 -m qubes_helper`.
"""

from qubes_helper.app import main

if __name__ == "__main__":
    main()
