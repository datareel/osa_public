# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader wrappers' names in crontab lines (11/21: DEV took PROD's names).

automate/osa_trader.sh and automate/osa_trader_manager.sh are the wrappers (osa_prod's names); the old names
osa_sip_trader.sh and osa_sip_trader_manager.sh stay as shims that run the new ones, so a crontab line with either
name is the trader's line. Since the names are now the same as PROD's, a line of an osa_prod checkout
(~/git/osa_prod*/automate/osa_trader*.sh) is PROD's own line: DEV's checks never count it (before the rename the
names told them apart).
"""

from __future__ import annotations

import re

TRADER_SH = re.compile(r'\bosa_(sip_)?trader\.sh\b')
TRADER_MANAGER_SH = re.compile(r'\bosa_(sip_)?trader_manager\.sh\b')
PROD_CHECKOUT = re.compile(r'osa_prod[\w.-]*/automate/')
# (new name, old name)
RENAMED = (('osa_trader_manager.sh', 'osa_sip_trader_manager.sh'), ('osa_trader.sh', 'osa_sip_trader.sh'))


def prod_line(line: str) -> bool:
    """True for a line that runs a script of an osa_prod checkout (PROD's line, not DEV's)."""
    return bool(PROD_CHECKOUT.search(line or ''))


def trader_line(line: str) -> bool:
    """DEV's trader wrapper (osa_trader.sh or osa_sip_trader.sh) in a crontab line."""
    return bool(TRADER_SH.search(line or '')) and not prod_line(line)


def trader_manager_line(line: str) -> bool:
    """DEV's trader manager wrapper (osa_trader_manager.sh or osa_sip_trader_manager.sh) in a crontab line."""
    return bool(TRADER_MANAGER_SH.search(line or '')) and not prod_line(line)


def needle_forms(needle: str) -> list:
    """`needle` and the same text with a renamed wrapper's old name."""
    out = [needle]
    for new, old in RENAMED:
        if new in needle:
            out.append(needle.replace(new, old))
    return out
