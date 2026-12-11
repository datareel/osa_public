#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""replay.py - replay a real news day file through the news store, merge batching off or on (an opt-in tool, run
by hand before changing the store; never part of a suite). It only reads DAYFILE and writes OUTDATA (refused under
~/osa_data); copy the day file somewhere first if the live one is being written.

  replay.py DAYFILE OUTDATA py  BATCH_SEC [--sec DIR]             osa_public's Python Store (OSA_NEWS_PY=<osa_public>/python/osa_news)
  replay.py DAYFILE OUTDATA cpp BATCH_SEC SELFTEST [--sec DIR]    cpp/bin/osa_news_items_selftest

DAYFILE's lines, in order, are the store's appends: each line is given back as an incoming item (a merge of the
same id adds what the line added). A store call ends where a new poll's first new item starts (its fetched
differs: a merge line keeps its item's first fetched); a call's clock is the newest fetched seen so far, so the
merge times are approximate. --sec DIR: a db/news/sec folder (company_tickers.json) for the subjects.
The store goes to OUTDATA/db/news/store/<day>/news.jsonl and OUTDATA/db/news/by_symbol."""
import datetime, json, os, shutil, subprocess, sys, time

args = sys.argv[1:]
sec = None
if '--sec' in args:
    i = args.index('--sec'); sec = args[i + 1]; del args[i:i + 2]
if len(args) < 4 or args[2] not in ('py', 'cpp') or (args[2] == 'cpp' and len(args) < 5):
    sys.exit(__doc__)
day_file, out, impl, batch = args[0], os.path.abspath(args[1]), args[2], float(args[3])
live = os.path.realpath(os.path.expanduser('~/osa_data'))
if os.path.realpath(out).startswith(live + os.sep) or os.path.realpath(out) == live:
    sys.exit('refused: OUTDATA is under ~/osa_data')
shutil.rmtree(out, ignore_errors=True)
os.makedirs(os.path.join(out, 'db', 'news'))
os.makedirs(os.path.join(out, 'news'))
if sec:
    shutil.copytree(sec, os.path.join(out, 'db', 'news', 'sec'))


def ts(s):
    return datetime.datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc).timestamp()


groups, cur, clock, gf, seen = [], [], 0.0, None, set()
with open(day_file, encoding='utf-8') as handle:
    for line in handle:
        j = json.loads(line)
        first = j['id'] not in seen
        seen.add(j['id'])
        f = j.get('fetched') or ''
        if cur and first and f != gf:
            groups.append((clock, cur))
            cur = []
        if first:
            gf = f
            clock = max(clock, ts(f)) if f else clock
        for k in ('subjects', 'symbol_ratings'):
            j.pop(k, None)
        cur.append(j)
if cur:
    groups.append((clock, cur))
root = os.path.join(out, 'news')
t0 = time.time()
if impl == 'py':
    sys.path.insert(0, os.environ['OSA_NEWS_PY'])
    from osa_news.store import Store
    now = [0.0]
    st = Store(root, keep_days=36500, clock=lambda: datetime.datetime.fromtimestamp(now[0], datetime.timezone.utc))
    st.merge_batch_sec = batch
    for c, items in groups:
        now[0] = c
        st.add(items)
        st.flush()
    st.flush(force=True)
else:
    p = subprocess.Popen([args[4]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                         env=dict(os.environ, TZ='America/New_York'))

    def ask(req):
        p.stdin.write(json.dumps(req) + '\n')
        p.stdin.flush()
        return json.loads(p.stdout.readline())
    for c, items in groups:
        ask({'op': 'set_now', 'now': c})
        a = ask({'op': 'store_add', 'news_root': root, 'keep_days': 36500, 'merge_batch_sec': batch, 'items': items})
        if 'error' in a:
            sys.exit('C++: ' + a['error'])
        ask({'op': 'store_flush', 'news_root': root, 'force': False})
    ask({'op': 'store_flush', 'news_root': root, 'force': True})
    p.stdin.close()
    p.wait()
print(f"{impl} batch {batch:g}: {len(groups)} store calls in {time.time() - t0:.0f} s -> {out}")
