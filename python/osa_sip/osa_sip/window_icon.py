# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The OSA icon (the ocacore.com site style tile) on the title bar and task bar of the Tk windows (settings, manual trades)."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path

STATIC = Path(__file__).resolve().parent / 'static'
SIZES = (128, 64, 32)


def set_window_icon(win: tk.Tk) -> None:
    """Sets the OSA icon on win and every window it opens; a missing file or an old Tk is ignored"""
    try:
        images = [tk.PhotoImage(master=win, file=str(STATIC / f'osa_icon_{size}.png')) for size in SIZES]
        win.iconphoto(True, *images)
        win._osa_icons = images   # Tk drops an image nobody holds
    except (tk.TclError, OSError):
        pass
