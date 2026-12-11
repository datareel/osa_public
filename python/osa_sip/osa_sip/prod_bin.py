# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Where the parity tools find osa_prod's C++ programs (docs/DEVELOPMENT_MODEL.md in osa_prod: public is Python, the C++
ports live in osa_prod). osa_public builds only the DataReel store programs (cpp/: osa_ingest, osa_learn_db,
osa_news_db, osa_market, osa_forecast_db); every other C++ program a parity check or a dev tool compares against is
osa_prod's, read only, from $OSA_PROD_REPO/cpp/bin (default ~/git/osa_prod/cpp/bin). Nothing here is on a runtime
path: a missing prod build only makes the parity tools skip.
"""

import os
import unittest
from pathlib import Path


def prod_repo() -> Path:
    return Path(os.environ.get('OSA_PROD_REPO') or (Path.home() / 'git' / 'osa_prod')).expanduser()


def prod_bin_dir() -> Path:
    return prod_repo() / 'cpp' / 'bin'


def prod_bin(name: str) -> Path:
    """$OSA_PROD_REPO/cpp/bin/<name> (it may not exist: see built())."""
    return prod_bin_dir() / name


def built(name: str) -> bool:
    p = prod_bin(name)
    return p.is_file() and os.access(p, os.X_OK)


def skip_unless_built(*names):
    """unittest decorator: skip when osa_prod's build of any of these programs is not there."""
    missing = [n for n in names if not built(n)]
    return unittest.skipIf(bool(missing), f"osa_prod not built ({prod_bin_dir()}: missing {', '.join(missing)})")
