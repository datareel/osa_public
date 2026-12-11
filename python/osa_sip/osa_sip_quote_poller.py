#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP quote poller: a lightweight, separate process from the SIP screener.

Every 5 minutes (from cron) it downloads a narrowed Finviz Elite snapshot that still contains the
current day trade top 10 and appends one price tick per ticker to ~/osa_data/screeners/sip/quotes/
<date>.csv. Those ticks are the home-grown intraday OHLC source used when bars_source is 'auto'
(Finviz as a hot backup for Yahoo) or 'finviz' (Finviz only). See osa_sip/quotes.py.

  ./osa_sip_quote_poller.py                  poll the current top 10 (needs FINVIZ_AUTH_TOKEN)
  ./osa_sip_quote_poller.py --data-dir DIR   use another data directory

NOTICE: Output is a rules based estimate from subscription data. It is not financial advice.
"""

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from osa_sip import logsetup, quotes  # noqa: E402
from osa_sip.config import FILE_STAMP_FORMAT, Paths, Settings, default_data_dir  # noqa: E402


def main(argv=None):
    p = argparse.ArgumentParser(description='Poll Finviz for the day trade top 10 intraday quotes')
    p.add_argument('--data-dir', type=lambda s: __import__('pathlib').Path(s).expanduser(),
                   default=None, help='OSA data directory (default: $OSA_DATA or ~/osa_data)')
    p.add_argument('--log-level', default='INFO', choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'])
    args = p.parse_args(argv)

    paths = Paths(args.data_dir or default_data_dir())
    paths.create()
    now = datetime.datetime.now()
    logsetup.setup_logging(paths.logs, 'quote_' + now.strftime(FILE_STAMP_FORMAT), console_level=args.log_level)
    settings = Settings(finviz_auth=os.environ.get('FINVIZ_AUTH_TOKEN', ''))
    quotes.poll(paths, settings, now)
    return 0


if __name__ == '__main__':
    sys.exit(main())
