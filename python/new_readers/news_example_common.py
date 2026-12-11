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

# Shared code of the OSA news API examples (news_example_*.py): the import path to
# python/osa_news, the command line (--symbols, --since, --limit, --json), the keys and
# the output. Not run on its own.
#
# Keys are loaded the way the OSA news stack loads them in production: the encrypted
# secrets database first (automate/drsecrets.sh, group news: source it in a bash
# subprocess, only the news variables are taken), else the environment. A plaintext key
# file is refused (osa_news.secrets). A key is never printed.

# -----------------------------------------------------------
import argparse
import datetime
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PYTHON = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(PYTHON, 'osa_news'))

from osa_news import apis                      # noqa: E402  the OSA news API stack
from osa_news.items import _et, parse_iso      # noqa: E402
from osa_news.keys import VARIABLES            # noqa: E402  every news key name

DEFAULT_SYMBOLS = 'AAPL,XRX,RDDT'


def load_store_keys():
    """The news keys from the encrypted secrets database (drsecrets.sh news), when it is set up here. Only the news
    variables are taken, and only those not set already; nothing is printed."""
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.dirname(PYTHON)
    script = os.path.join(repo, 'automate', 'drsecrets.sh')
    conf = os.path.join(os.environ.get('DRSECRETS_DIR') or os.path.expanduser('~/.drsecrets'), 'drsecrets.conf')
    if not (os.path.exists(script) and os.path.exists(conf)):
        return 0
    try:
        out = subprocess.run(['bash', '-c', 'source "$1" news > /dev/null 2>&1 && env -0', '_', script],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    n = 0
    for pair in out.split(b'\0'):
        name, _, value = pair.decode('utf-8', 'replace').partition('=')
        if name in VARIABLES and value and not os.environ.get(name):
            os.environ[name] = value
            n += 1
    return n


def parser(description, symbols=True):
    p = argparse.ArgumentParser(description=description)
    if symbols:
        p.add_argument('--symbols', default=DEFAULT_SYMBOLS, help=f'comma separated (default {DEFAULT_SYMBOLS})')
    else:
        p.add_argument('--symbols', default='', help='market wide: show only the items of these symbols (default all)')
    p.add_argument('--since', type=float, default=72, help='hours back (default 72)')
    p.add_argument('--limit', type=int, default=10, help='headlines shown per symbol (default 10)')
    p.add_argument('--json', action='store_true', help='print the items as JSON')
    return p


def et(iso_time):
    ts = parse_iso(iso_time)
    return ts.astimezone(_et()).strftime('%m/%d %H:%M ET') if ts else '?'


def show(items, args, symbols=None):
    """Print the items newest first (per symbol when symbols are given), or JSON."""
    items = sorted(items, key=lambda i: i['time'], reverse=True)
    if args.json:
        print(json.dumps(items, indent=1))
        return
    groups = [(s, [i for i in items if s in i['symbols']]) for s in symbols] if symbols else [('', items)]
    for sym, mine in groups:
        if sym:
            print(f"\n{sym}: {len(mine)} items")
        for i in mine[:args.limit]:
            print(f"  {et(i['time'])}  [{i.get('rating', '')}]  {i['title'][:110]}")
            print(f"  {'':15}{i.get('publisher') or '-'} ({', '.join(i.get('symbols') or [])})  {i.get('url', '')}")


def run(name, description):
    """The example of one API of the stack: read the arguments, check the API can be used, fetch, print."""
    api_cls = apis.api_class(name)
    p = parser(description, symbols=api_cls.KIND != 'market_wide')
    args = p.parse_args()
    loaded = load_store_keys()
    api = apis.get(name)
    print(f"{api.TITLE} ({api.KIND}); keys from the encrypted store: {loaded}; settings: {api.describe()['settings_file']}")
    why = api.available()
    if why:
        print(f"Not usable here: {why}")
        return 2
    since = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=args.since)
    symbols = [s.strip().upper() for s in getattr(args, 'symbols', '').split(',') if s.strip()]
    t0 = datetime.datetime.now()
    try:
        res = api.fetch(symbols if api.KIND != 'market_wide' else (), since)
    except Exception as error:      # noqa: BLE001 - shown with its keys redacted
        print(f"FAILED: {api.redact(error)}")
        return 1
    secs = (datetime.datetime.now() - t0).total_seconds()
    print(f"{len(res.items)} items, {res.requests} requests, {secs:.1f} s, {len(res.errors)} partial errors")
    for what, err in res.errors[:3]:
        print(f"  error {what}: {err[:150]}")
    if api.KIND == 'market_wide' and symbols:      # a market wide feed: only the symbols asked for
        res.items = [i for i in res.items if set(i['symbols']) & set(symbols)]
    show(res.items, args, symbols or None)
    return 0

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
