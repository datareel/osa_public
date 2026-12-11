#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
make_newsdb_fixture.py - the closed news and news learning days of run_osa_std_key_newsdb_tests.sh, made at test time
from made-up inputs (the live exports rotate and the newest days are often a weekend without a learning export, so
copying them failed "no export fixture"):

    make_newsdb_fixture.py OSA_NEWS_DB OSA_NEWS_LEARN_DB OSA_INGEST FIXTURES DAY [DAY ...]

For each DAY, seeded by the day (the same bytes on every run): a news store day of 300 made-up items (made-up
tickers, every rating, several APIs, stories of related headlines, market-wide items on SPY / QQQ, a few late
versions of an item), the hot list's events, and a news learning folder (runners, dumps, signals, misses, false
alarms, closed items, outcomes, surges, checks, actions, phrases, the priors). OSA_INGEST --once makes the day's
realtime store (where a rebuild reads the hot list's events), then OSA_NEWS_DB --backfill and
OSA_NEWS_LEARN_DB --backfill build the days in FIXTURES/gen, then --export writes the fixture layout the test reads:
FIXTURES/news_export/YYYY/MM/DD.txt.gz, FIXTURES/learn_export/YYYY/MM/DD.txt.gz, FIXTURES/store/DAY/news.jsonl.
Writes only under FIXTURES.
"""

import datetime
import json
import os
import random
import shutil
import subprocess
import sys

SYMS = ['ACMR', 'ZTPH', 'QSRN', 'BLVX', 'KTRA', 'MOVN', 'PLXW', 'DRVA', 'NEXO', 'TRBX', 'HALQ', 'VYNE']
NAMES = {s: n for s, n in zip(SYMS, ['Acmerobo', 'Zetapharm', 'Quasaron', 'Bluvex', 'Kentrabio', 'Movano Labs',
                                    'Plexwave', 'Driva Motors', 'Nexorion', 'Turbox', 'Halquist', 'Vynergy'])}
RATINGS = ['explode', 'up_lot', 'up_little', 'up_little', 'down_little', 'down_lot', 'dumped']
APIS = ['finviz', 'alpaca', 'yahoo', 'nasdaq', 'sec', 'globenewswire']
STORIES = ['phase 3 trial meets primary endpoint', 'wins a $40 million contract', 'names new chief financial officer',
           'prices $25 million public offering', 'beats third quarter estimates and raises guidance',
           'receives FDA approval', 'announces 1-for-10 reverse split', 'signs a supply deal with a major automaker']
WORLD = ['Fed cuts rates by 25 basis points, Powell signals more', 'Stocks rally as Wall Street closes at a record',
         'Oil jumps on supply worries', 'Tariffs on chips from China hit the sector']


def ts(day, hh, mm, ss=0):
    return f"{day}T{hh:02d}:{mm:02d}:{ss:02d}Z"


def news_rows(day, r):
    rows = []
    for k in range(300):
        hh, mm = r.randint(9, 23), r.randint(0, 58)
        if k % 25 == 0:
            title, syms, subjects = r.choice(WORLD), ['SPY', 'QQQ'][:r.choice([1, 2])], []
        else:
            s = r.choice(SYMS)
            title = f"{NAMES[s]} {r.choice(STORIES)}"
            syms = [s] + (r.sample([x for x in SYMS if x != s], 1) if r.random() < 0.2 else [])
            subjects = [s]
        apis = r.sample(APIS, r.choice([1, 1, 2]))
        it = {'id': f"{r.getrandbits(64):016x}", 'title': title, 'summary': 'made up', 'url': f"https://example.com/{day}/{k}",
              'publisher': 'Example Wire', 'publishers': ['Example Wire'], 'api': apis[0], 'apis': apis, 'kind': 'news',
              'tags': ['contract'] if 'contract' in title else [], 'symbols': syms, 'subjects': subjects,
              'time': ts(day, hh, mm), 'fetched': ts(day, hh, mm + 1), 'rating': r.choice(RATINGS),
              'rating_rule': 'made-up rule', 'rating_conf': round(r.uniform(0.3, 0.9), 2)}
        rows.append(it)
        if k % 40 == 7:                     # a later version of the item
            rows.append(dict(it, summary='made up, updated', fetched=ts(day, hh, mm + 1, 30), apis=apis + ['yahoo']))
    return rows


def hot_rows(day, items, r):
    out = []
    for it in [x for x in items if x['rating'] in ('explode', 'up_lot') and x['subjects']][:15]:
        key = f"{it['id']}:{it['subjects'][0]}"
        out.append({'event': 'hot', 'key': key, 'symbol': it['subjects'][0], 'rating': it['rating'],
                    'rule': it['rating_rule'], 'published': it['time'], 'seen': it['fetched'], 'rated': it['fetched']})
        out.append({'event': 'checked', 'key': key, 'symbol': it['subjects'][0], 'rating': it['rating'],
                    'verdict': r.choice(['confirm', 'downgrade']), 'rating_after': 'up_little', 'checked': it['fetched']})
    return out


def learn_rows(day, items, r):
    rows, phrases = [], []
    for i, s in enumerate(SYMS[:8]):
        session = ['pre', 'regular', 'post'][i % 3]
        typ = 'dump' if i % 4 == 3 else 'runner'
        pct = -25.0 if typ == 'dump' else round(r.uniform(20, 140), 1)
        rk = f"{typ}:{s}:{session}"
        rows.append({'type': typ, 'key': rk, 'day': day, 'symbol': s, 'session': session, 'label': f"{session}_{typ}",
                     'extreme_pct': pct, 'peak_pct': pct - 1, 'dollars': 5.2e6, 'volume': 1.9e6, 'ref': 3.2,
                     'first5': ts(day, 12 + i, 10), 'first5_et': f"{7 + i:02d}:10", 'peak_et': f"{8 + i:02d}:02",
                     'caught': i % 2 == 0, 'caught_by': 'hot' if i % 2 == 0 else None, 'lead_min': 12.0,
                     'm15': {'hot': False, 'accel': 1.5}, 'tags': ['a', 'b'], 'empty': []})
        mine = [x for x in items if s in x['subjects']][:2]
        for it in mine:
            rows.append({'type': 'signal', 'key': f"signal:{s}:{session}:{it['id']}", 'day': day, 'symbol': s,
                         'session': session, 'item': it['id'], 'published': it['time'], 'title': it['title'],
                         'publisher': 'Example Wire', 'rating': it['rating'], 'rule': 'made-up rule',
                         'minutes_before_first5': 12.0, 'runner_key': rk, 'conf': 0.7})
            rows.append({'type': 'news', 'key': f"news:{it['id']}:{s}", 'day': day, 'symbol': s, 'item': it['id'],
                         'published': it['time'], 'rating': it['rating'], 'rule': 'made-up rule', 'f_ret_5': 2.5,
                         'maxup_30': 9.1, 'f_rvol_5': 6.2})
            rows.append({'type': 'check', 'key': f"check:{it['id']}:{s}:{it['fetched']}", 'day': day, 'symbol': s,
                         'time': it['fetched'], 'source': 'alpaca_sip', 'ran': True, 'options': {'call_volume': 62.0}})
            rows.append({'type': 'action', 'key': f"action:hot:sim:{it['id']}:{s}", 'day': day, 'symbol': s,
                         'kind': 'hot', 'item': it['id'], 'rating': it['rating'], 'rule': 'made-up rule',
                         'queued': False, 'ran': True, 'time': it['fetched']})
            phrases.append({'type': 'phrase_item', 'key': f"ph:{it['id']}:{s}", 'day': day, 'item': it['id'],
                            'phrases': it['title'].lower().split()[1:4], 'f_r5': 2.5, 'up': 1, 'down': 0})
        rows.append({'type': 'miss', 'key': f"miss:{s}:{session}", 'day': day, 'symbol': s, 'session': session,
                     'reason': 'wrong_rating', 'detail': 'up_little/good words', 'stage': 'detect', 'peak_pct': 41.0,
                     'runner_key': rk, 'first5': ts(day, 12 + i, 10)})
        rows.append({'type': 'surge', 'key': f"surge:{s}:{session}", 'day': day, 'symbol': s, 'session': session,
                     's5_up': 5.1, 's5_et': f"{7 + i:02d}:10", 'has_news': 1})
    for it in items[:6]:
        if it['subjects']:
            s = it['subjects'][0]
            rows.append({'type': 'false_alarm', 'key': f"false_alarm:live_hot:{it['id']}:{s}", 'day': day, 'symbol': s,
                         'source': 'live_hot', 'rating': 'up_lot', 'rule': 'beat and raise', 'time': it['time'],
                         'title': '', 'max_up_60': 0.8, 'max_up_close': None, 'queued': True})
            rows.append({'type': 'closed_item', 'key': f"closed:{it['id']}:{s}", 'day': day, 'symbol': s,
                         'item': it['id'], 'published': it['time'], 'rating': it['rating'], 'pub_slot': 'evening',
                         'gap_pct': 0.97, 'pre_high_pct': 4.6, 'pre_low_pct': -2.2, 'pre_dollars': 153075977, 'ran': 0,
                         'dumped': 0, 'moved': 0, 'close_pct': 5.33, 'offering': False})
    return rows, phrases


def write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'a') as h:
        for x in rows:
            h.write(json.dumps(x) + '\n')


def run(binary, args, env):
    r = subprocess.run([binary, *args], capture_output=True, text=True, env=env, timeout=900)
    if r.returncode != 0:
        raise SystemExit(f"{os.path.basename(binary)} {' '.join(args[:2])}: exit {r.returncode}: {(r.stderr or r.stdout)[-600:]}")
    return r


def main(argv):
    if len(argv) < 6:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    news_bin, learn_bin, ingest_bin, fixtures, days = argv[1], argv[2], argv[3], argv[4], argv[5:]
    gen = os.path.join(fixtures, 'gen')
    shutil.rmtree(gen, ignore_errors=True)
    data, var = os.path.join(gen, 'data'), os.path.join(gen, 'var')
    env = dict(os.environ, TZ='America/New_York', OSA_NEWS_DB_TEST_EXPORTS=fixtures, OSA_DATA=data, OSAdata=data,
               OSAvar=var, OSAdb=os.path.join(data, 'db'))
    env.pop('OSA_CORE_MAIN_DATA', None)
    for day in sorted(days):
        r = random.Random(f"newsdb {day}")
        items = news_rows(day, r)
        store = os.path.join(data, 'db', 'news', 'store', day, 'news.jsonl')
        write(store, items)
        write(os.path.join(data, 'news', 'hot', 'events.jsonl'), hot_rows(day, items, r))
        learn = os.path.join(data, 'learn')
        lrows, phrases = learn_rows(day, items, r)
        write(os.path.join(learn, 'runners', f"{day}.jsonl"), lrows)
        write(os.path.join(learn, 'phrases', 'items', f"{day}.jsonl"), phrases)
        counts = {}
        for ph in phrases:
            for w in ph['phrases']:
                c = counts.setdefault(w, {'n': 0, 'up': 0, 'down': 0, 'sum_move': 0.0})
                c['n'] += 1; c['up'] += ph['up']; c['down'] += ph['down']; c['sum_move'] += ph['f_r5']
        with open(os.path.join(learn, 'phrases', f"phrase_delta_{day}.json"), 'w') as h:
            json.dump({'day': day, 'items': len(phrases), 'phrases': counts}, h)
        os.makedirs(os.path.join(learn, 'priors'), exist_ok=True)
        with open(os.path.join(learn, 'priors', 'priors.json'), 'w') as h:
            json.dump({'updated': f"{day}T09:31:00Z", 'items': 6553, 'nights': 14, 'prior_weight': 20.0,
                       'base': {'ran': 0.0168, 'moved': 0.1166, 'dumped': 0.028},
                       'ran': {'float': {'5-20M': {'n': 130, 'k': 12, 'p': 0.0822, 'raw': 0.0923, 'lift': 4.88,
                                                   'ci': [0.04, 0.15]}}}, 'moved': {}, 'dumped': {},
                       'backtest': {'nights': [{'night': day, 'ran': 4}], 'ran': 4}}, h)
        at = datetime.datetime.fromisoformat(f"{day}T14:31:00+00:00").timestamp()
        for f in (os.path.join(learn, 'priors', 'priors.json'), os.path.join(learn, 'phrases', f"phrase_delta_{day}.json")):
            os.utime(f, (at, at))           # the objects' times are the files' times: the same bytes on every run
        env['OSA_NEWS_DB_TEST_NOW_US'] = str(int((at + 2 * 86400) * 1e6))     # the reaction fill's clock
        rt = os.path.join(gen, 'rtvar')
        run(ingest_bin, ['--once', '--now', f"{day}T23:59:00Z", '--data', data, '--var', rt, '--db', os.path.join(data, 'db'),
                         '--no-publish', '--late-days', '0'], env)
        nopts = ['--data', data, '--db', os.path.join(data, 'db'), '--var', var, '--out', os.path.join(gen, 'news'),
                 '--root', os.path.join(rt, 'osa_monitor', 'realtime')]
        lopts = ['--data', data, '--db', os.path.join(data, 'db'), '--var', var, '--out', os.path.join(gen, 'learn_out'),
                 '--learn', learn, '--news', os.path.join(gen, 'news')]
        run(learn_bin, ['--backfill', day, *lopts], env)
        run(news_bin, ['--backfill', day, *nopts], env)
        p = f"{day[:4]}/{day[5:7]}/{day[8:10]}.txt.gz"
        for kind, binary, opts in (('news', news_bin, nopts), ('learn', learn_bin, lopts)):
            out = os.path.join(fixtures, f"{kind}_export", p)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            run(binary, ['--export', day, '--to', out, *opts], env)
            if not os.path.isfile(out):
                raise SystemExit(f"{kind} {day}: --export wrote no {out}")
        os.makedirs(os.path.join(fixtures, 'store', day), exist_ok=True)
        shutil.copy(store, os.path.join(fixtures, 'store', day, 'news.jsonl'))
        print(f"{day}: made-up news day ({len(items)} lines) and news learning day ({len(lrows)} rows)")
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
