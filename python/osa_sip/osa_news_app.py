#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA News: the day's news, the hot list and the weekend / holiday queue with the instant checks, and the news object
database's Stories / World / Calendar tabs, as a Tk window: the DEV port of osa_prod's C++ osa_news (see
osa_sip/news_app.py). Read only. Double-click an item to open the manual order window. Normally started through
automate/osa_news_gui.sh or the OSA launcher.

  ./osa_news_app.py [--data=DIR] [--day=YYYY-MM-DD] [--rating=R] [--source=API] [--session=NAME] [--ticker=SYM]
                    [--hot] [--queued] [--tab=items|stories|world|calendar] [--select=N] [--dump] [--smoke]
                    [--test-trade=ROW:long|short] [--version]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def main(argv=None) -> int:
    os.environ.setdefault('TZ', 'America/New_York')
    os.environ['TZ'] = 'America/New_York'           # the news times are shown in US Eastern (as the C++ sets it)
    import time
    time.tzset()
    p = argparse.ArgumentParser(prog='osa_news_app.py', description=__doc__.split('\n\n')[0])
    p.add_argument('--data', '--data-dir', dest='data', default=None,
                   help='OSA data root (default $OSA_DATA or ~/osa_data)')
    p.add_argument('--day', default='', help='day to show (default: today US Eastern, following the date)')
    p.add_argument('--rating', default='', help='explode, up_lot, up_little, down_little, down_lot or dumped')
    p.add_argument('--source', default='', help='only items from this news API (finviz, yahoo, sec, ...)')
    p.add_argument('--session', default='', help='Pre-market, Day, After hours or Overnight')
    p.add_argument('--ticker', default='', help='only items about tickers starting with SYM')
    p.add_argument('--hot', action='store_true', help="only the news hot list's items")
    p.add_argument('--queued', action='store_true', help='the weekend / holiday queue')
    p.add_argument('--tab', default='', choices=('', 'items', 'stories', 'world', 'calendar'),
                   help='start on items, stories, world or calendar; with --dump that tab as CSV')
    p.add_argument('--select', type=int, default=-1, help='with --tab: select row N (its detail and links shown)')
    p.add_argument('--dump', action='store_true', help='print the items (or the tab) as CSV and exit (no window)')
    p.add_argument('--smoke', action='store_true', help='open the window, draw it once and close it (start test)')
    p.add_argument('--test-trade', default='', metavar='ROW:long|short',
                   help='open the order window for that row as a double-click / Sell short would, print, exit')
    p.add_argument('--version', action='store_true')
    a = p.parse_args(argv)
    from osa_sip import news_app
    if a.version:
        print(f"{news_app.DESCRIPTION} version {news_app.VERSION}")
        return 0
    root = a.data or news_app.default_data_root()
    ticker = a.ticker.upper()
    if a.dump:
        return news_app.dump(root, a.day, a.tab, ticker, a.rating, a.source, a.session, a.hot, a.queued)
    opt = {'root': root, 'day': a.day, 'rating': a.rating, 'source': a.source, 'session': a.session,
           'ticker': ticker, 'hot_only': a.hot, 'queued': a.queued, 'tab': a.tab, 'select': a.select}
    if a.test_trade:
        return news_app.test_trade(opt, a.test_trade)
    if a.smoke:
        return news_app.smoke(opt)
    return news_app.run(opt)


if __name__ == '__main__':
    sys.exit(main())
