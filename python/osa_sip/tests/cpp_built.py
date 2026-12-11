# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ programs a parity test file compares against. osa_public is Python (osa_prod docs/DEVELOPMENT_MODEL.md): it
builds only the DataReel store programs in its own cpp/bin; every other C++ program is osa_prod's, found read only in
$OSA_PROD_REPO/cpp/bin (default ~/git/osa_prod/cpp/bin, osa_sip.prod_bin). A file that runs them calls require() from
its setUpModule: when osa_prod is not built the whole file is skipped with one message saying what is missing.
"""

import unittest
from pathlib import Path

from osa_sip import prod_bin

REPO = Path(__file__).resolve().parents[3]
BIN = REPO / 'cpp' / 'bin'          # public's own build: the DataReel store programs only
PROD_BIN = prod_bin.prod_bin_dir()  # osa_prod's build: every other C++ program

SIP_RUN = ('osa_sip_run',)


def require(programs) -> None:
    """unittest.SkipTest naming the osa_prod programs that are not built (none missing: returns)."""
    missing = [p for p in programs if not prod_bin.built(p)]
    if missing:
        raise unittest.SkipTest(f"osa_prod not built ({PROD_BIN}: missing {', '.join(missing)}); build osa_prod's "
                                f"cpp/ to run the parity checks")

