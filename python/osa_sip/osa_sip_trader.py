#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA SIP trader: turns the day trade top 10 into Webull orders. A separate process from the screener.

  ./osa_sip_trader.py check   --mode paper     credentials, token, account, settled cash; places nothing
  ./osa_sip_trader.py cycle   --mode dry_run   one 5 minute cycle (cron), no API calls
  ./osa_sip_trader.py cycle   --mode paper     one 5 minute cycle on the Webull sandbox
  ./osa_sip_trader.py flatten --mode paper     cancel our orders and sell what we hold (15:55 ET)
  ./osa_sip_trader.py status  --mode paper     our orders, positions, day P&L, kill switch
  ./osa_sip_trader.py report  --mode paper     the trader page from the ledgers (screeners/sip/trader); no broker call
  ./osa_sip_trader.py kill [--flatten] --mode paper --reason TEXT
  ./osa_sip_trader.py unkill

The default mode is off. Live trading is not enabled in this version. Credentials come from the
environment only (WEBULL_PAPER_APP_KEY, WEBULL_PAPER_APP_SECRET); see docs/sip_trader_design.md.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if __name__ == '__main__':
    if sys.argv[1:2] == ['fast-worker']:     # the trader manager's persistent fast pass worker (broker/fast_worker.py)
        from osa_sip.broker.fast_worker import main as worker_main
        sys.exit(worker_main())
    if sys.argv[1:2] == ['hold']:            # the TAM / FAM hold trader (broker/hold.py, automate/osa_hold_trader.sh)
        from osa_sip.broker.hold import main as hold_main
        sys.exit(hold_main(sys.argv[2:]))
    from osa_sip.broker.cli import main  # noqa: E402
    sys.exit(main())
