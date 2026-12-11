#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA Journal: every trade by date and time with all its details, the loss reviews, notes and the Word / Claude
exports, one model (core) at a time like the cockpit (see osa_sip/journal_app.py). Read only on trading data.
Normally started through automate/osa_journal_gui.sh or the OSA launcher.

  ./osa_journal_app.py [--core NAME] [--day YYYY-MM-DD] [--data-dir DIR] [--dump] [--smoke] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='osa_journal_app.py', description=__doc__.split('\n\n')[0])
    p.add_argument('--data-dir', default=None, help='the OSA data folder (default $OSA_DATA, else ~/osa_data)')
    p.add_argument('--core', default=None, help="the model: public (production), a dev core, or all (no picker)")
    p.add_argument('--day', default=None, help='the day to open (default the latest with a ledger)')
    p.add_argument('--dump', action='store_true', help='print the summary and the first fills, no window')
    p.add_argument('--smoke', action='store_true', help='open the window once and close it (start test)')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import journal_app, journal_view
    if a.version:
        print(f"osa_journal_app version {journal_app.VERSION}")
        return 0
    from osa_sip.config import default_data_dir
    data = a.data_dir or str(default_data_dir())
    if a.dump:
        import datetime
        from pathlib import Path
        core = a.core or journal_view.ALL
        days = journal_view.ledger_days(Path(data), core)
        day = a.day or (days[-1] if days else datetime.date.today().isoformat())
        sys.stdout.write(journal_view.dump(Path(data), core, day))
        return 0
    if a.smoke:
        return journal_app.smoke(data, a.core or journal_view.ALL, a.day)
    return journal_app.run(data, a.core, a.day)


if __name__ == '__main__':
    sys.exit(main())
