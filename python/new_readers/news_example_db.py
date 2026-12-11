#!/usr/bin/env python3
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team
# File Creation Date: 10/31/2026
# Date Last Modified: 10/31/2026
# Copyright (c) 2026 DataReel Software Development
# -----------------------------------------------------------
# ------------- Program Description and Details -------------
# -----------------------------------------------------------
#
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# NOTICE: Any program included in this distribution is only for data
# analysis. Output data should never be interpreted as any kind of
# financial advice. By using this software you are assuming the entire
# risk of interpreting the output data and agree that any financial loss
# or gain you incur is exclusively based on your interpretation and
# implementation. You agree the authors of this open source code cannot
# be held accountable for your financial loss or be given credit for
# your financial gain. Before making any financial decisions please
# consult a professional financial advisor, broker, or other licensed
# financial professional.

# Example: reading the OSA news database the way SIP, TAM and FAM do (osa_news.reader):
# a symbol's news (news_for: since, kinds), its summary (count, tags, sources, latest,
# age), the news hot list (osa_news.hot.read_hot: explode / up_lot / down_lot / dumped
# items with their instant check), and the news manager's coverage. Read only.
#
#   ./news_example_db.py [--symbols AAPL,XRX] [--since HOURS] [--kinds news,filing] [--hot] [--json]

# -----------------------------------------------------------
import json
import sys

from news_example_common import et, parser, show

if __name__ == '__main__':
    p = parser('Read the news database (what SIP, TAM and FAM read)')
    p.add_argument('--kinds', default='', help='news, filing, press_release, analyst, halt')
    p.add_argument('--hot', action='store_true', help='the news hot list instead')
    args = p.parse_args()
    from osa_news import paths, reader
    from osa_news.hot import read_hot
    print(f"News database: {paths.news_root()}")
    if args.hot:
        entries = read_hot(max_age_min=args.since * 60)
        if args.json:
            print(json.dumps(entries, indent=1))
            sys.exit(0)
        print(f"Hot list: {len(entries)} items in {args.since:g} hours")
        for e in entries[:args.limit * 3]:
            check = e.get('check') or {}
            print(f"  {et(e['published'])}  {e['symbol']:<6} {e['rating']:<10} -> {check.get('rating_after', '?'):<10} "
                  f"{e['title'][:80]}")
        sys.exit(0)
    cov = reader.Coverage()
    print(f"News manager: {'running and polling' if cov.fresh else 'not running (SIP fetches by itself)'}")
    symbols = [s.strip().upper() for s in args.symbols.split(',') if s.strip()]
    found = []
    for s in symbols:
        items = reader.news_for(s, days=args.since / 24, kinds=[k for k in args.kinds.split(',') if k] or None)
        info = reader.summarize(items)
        found += items
        if not args.json:
            if info['latest']:
                line = (f"\n{s}: {info['count']} items, tags {info['tags'] or '-'}, sources "
                        f"{', '.join(info['apis']) or '-'}, newest {info['age_min']:.0f} min ago")
            else:
                line = f"\n{s}: no news in the database"
            print(line + ('' if cov.covered(s) else ' (the news manager does not cover it now)'))
    show(found, args, symbols)
    sys.exit(0)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
