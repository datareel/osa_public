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

# Example: the whole OSA news API stack at once, the way the news manager and SIP use it
# (osa_news.fetch.fetch_symbols): every usable API reads the symbols in parallel, the same
# headline from several APIs becomes one item (osa_news.items.merge: sources joined, the
# earliest time kept), and every item gets its rating (osa_news.rating: explode, up_lot,
# up_little, down_little, down_lot, dumped). Nothing is written (no --store) unless asked.
#
#   ./news_example_all.py [--symbols AAPL,XRX] [--apis finviz,nasdaq] [--store] [--limit N] [--json]

# -----------------------------------------------------------
import sys

from news_example_common import load_store_keys, parser, show

if __name__ == '__main__':
    p = parser('The whole news stack: merge, dedupe, rating')
    p.add_argument('--apis', default='', help='only these APIs (default: every usable one)')
    p.add_argument('--store', action='store_true', help='write the items to the news database ($OSA_DATA/news)')
    args = p.parse_args()
    load_store_keys()
    from osa_news import items as I
    from osa_news import paths
    from osa_news.fetch import fetch_symbols
    from osa_news.store import Store
    symbols = [s.strip().upper() for s in args.symbols.split(',') if s.strip()]
    out = fetch_symbols(symbols, names=[a for a in args.apis.split(',') if a] or None,
                        store=Store(paths.news_root()) if args.store else None, budget_sec=120)
    for name, rec in out['apis'].items():
        print(f"{name:13} {rec['items']:4} items {rec['requests']:3} requests {rec['seconds']:6.1f} s  "
              f"{rec.get('error') or ''}")
    merged = {}
    for item in out['items']:                  # what the store does: one item per headline and day
        old = merged.get(item['id'])
        merged[item['id']] = item if old is None else I.merge(old, item)[0]
    many = [i for i in merged.values() if len(i['apis']) > 1]
    print(f"\n{len(out['items'])} items read, {len(merged)} after merging, {len(many)} seen by 2+ APIs")
    show(list(merged.values()), args, symbols)
    sys.exit(0)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
