# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Command line of osa_tam_swing_trades.py (the shared plan engine's command line with the TAM settings)."""

from __future__ import annotations

from . import __version__
from .swing import TamModel, TamSettings

ABOUT = ('OSA TAM swing trades: the best 10 stock swing trades (days to months) with an entry, average-down levels, '
         'sell points with dates and sell warnings, followed hour by hour; plus the same for every watch list under '
         'profiles/<user>, kept under that profile.')


def main(argv=None, provider=None, now=None) -> int:
    from osa_hold.cli import main as hold_main
    return hold_main(TamModel, TamSettings, 'osa_tam_swing_trades.py', ABOUT, f'OSA TAM swing trades {__version__}',
                     argv, provider, now, log_name='osa_tam_swing')
