#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_public's macro command line (python -m osa_macro.cli) on a fixed clock, for run_osa_macro_tests.sh: OSA_MACRO_NOW
(YYYY-MM-DDTHH:MM:SS, the C++ program's test option) becomes datetime.now() / date.today() inside osa_macro, so both
sides write the same 'updated' and 'generated' stamps; OSA_MACRO_BARS=FILE gives react its bars.

    OSA_MACRO_NOW=2026-12-10T09:00:00 python3 dev_cli.py DEV_REPO list --days 10
"""

import datetime as real_dt
import json
import os
import sys
import types
from pathlib import Path

DEV = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(DEV / 'python' / 'osa_macro'))

from osa_macro import calendar_db, cli, published  # noqa: E402

FIXED = real_dt.datetime.fromisoformat(os.environ['OSA_MACRO_NOW'])


class FixedDateTime(real_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED


class FixedDate(real_dt.date):
    @classmethod
    def today(cls):
        return FIXED.date()


fake = types.SimpleNamespace(**{k: getattr(real_dt, k) for k in dir(real_dt) if not k.startswith('__')})
fake.datetime, fake.date = FixedDateTime, FixedDate
for mod in (calendar_db, cli, published):
    mod.dt = fake

if os.environ.get('OSA_MACRO_BARS'):          # react's bars from a file (the C++ program's test option)
    cli.fetch_rows = lambda symbols, day: json.loads(Path(os.environ['OSA_MACRO_BARS']).read_text())

sys.exit(cli.main(sys.argv[2:]))
