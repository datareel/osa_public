#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
make_realtime_fixture.py - the closed old-layout realtime days of run_osa_std_key_realtime_tests.sh, made at test time
(the live days were all rebuilt to the standard key on 11/21, so copying them gives no old layout any more):

    make_realtime_fixture.py OSA_INGEST FIXTURES DAY [DAY ...]

For each DAY: a made-up news store day (data/news/store/DAY/news.jsonl, 400 items of made-up tickers over every
rating and several APIs, seeded by the day: the same bytes on every run) and made-up hot list events
(data/news/hot/events.jsonl), ingested by OSA_INGEST --once --now DAYT21:00:00Z into FIXTURES/gen (one writer root for all the days); then the
day is marked as the old index layout (version 1 in commit.bin, the field every reader and writer checks:
osa_ingest.cpp day_version) and copied to FIXTURES/realtime/DAY, with the writer's sources.json as
FIXTURES/realtime/sources.json. The indexes inside are the new key's bytes under the old mark; nothing reads them
before the rebuild (the readers refuse the day on its version), and OLD_BIN, when given, still compares against a
day the old binary made itself. Writes only under FIXTURES.
"""

import json
import os
import random
import shutil
import struct
import subprocess
import sys

SYMS = ['ACMR', 'ZTPH', 'QSRN', 'BLVX', 'KTRA', 'MOVN', 'PLXW', 'DRVA', 'NEXO', 'TRBX']
RATINGS = ['explode', 'up_lot', 'up_little', 'down_little', 'down_lot', 'dumped']
APIS = ['finviz', 'alpaca', 'benzinga', 'sec', 'globenewswire', 'nasdaq']
COMMIT_MAGIC_AT, VERSION_AT = 0, 4


def inputs(data, day):
    r = random.Random(day)
    store = os.path.join(data, 'news', 'store', day, 'news.jsonl')
    hot = os.path.join(data, 'news', 'hot', 'events.jsonl')
    os.makedirs(os.path.dirname(store), exist_ok=True)
    os.makedirs(os.path.dirname(hot), exist_ok=True)
    with open(store, 'w') as h:
        for k in range(1, 401):
            s = r.sample(SYMS, r.choice([1, 1, 1, 2, 3]))
            hh, mm, ss = r.randint(8, 20), r.randint(0, 59), r.randint(0, 59)
            h.write(json.dumps({'id': f"{r.getrandbits(64):016x}", 'symbols': s, 'subjects': s[:1],
                                'time': f"{day}T{hh:02d}:{mm:02d}:{ss:02d}Z", 'fetched': f"{day}T{hh:02d}:{mm:02d}:59Z",
                                'title': f"Made-up item {k} for {s[0]}", 'rating': r.choice(RATINGS),
                                'apis': r.sample(APIS, r.choice([1, 1, 2])), 'kind': 'news'}) + '\n')
    with open(hot, 'a') as h:
        for k in range(12):
            sym = r.choice(SYMS)
            hh, mm = r.randint(12, 19), r.randint(0, 50)
            key = f"{r.getrandbits(64):016x}:{sym}"
            h.write(json.dumps({'event': 'hot', 'key': key, 'symbol': sym, 'rating': 'up_lot', 'rule': 'big contract',
                                'published': f"{day}T{hh:02d}:{mm:02d}:00Z", 'seen': f"{day}T{hh:02d}:{mm + 1:02d}:00Z",
                                'rated': f"{day}T{hh:02d}:{mm + 1:02d}:00Z"}) + '\n')
            h.write(json.dumps({'event': 'checked', 'key': key, 'symbol': sym, 'rating': 'up_lot',
                                'verdict': r.choice(['confirm', 'downgrade']), 'rating_after': 'up_little',
                                'checked': f"{day}T{hh:02d}:{mm + 2:02d}:00Z"}) + '\n')


def main(argv):
    if len(argv) < 4:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    binary, fixtures, days = argv[1], argv[2], argv[3:]
    out = os.path.join(fixtures, 'realtime')
    os.makedirs(out, exist_ok=True)
    env = dict(os.environ, TZ='America/New_York')
    gen = os.path.join(fixtures, 'gen')     # one writer root for every day: one sources.json for them all
    shutil.rmtree(gen, ignore_errors=True)
    data, var, db = (os.path.join(gen, x) for x in ('data', 'var', 'db'))
    for day in sorted(days):
        inputs(data, day)
        r = subprocess.run([binary, '--once', '--now', f"{day}T21:00:00Z", '--data', data, '--var', var, '--db', db,
                            '--no-publish', '--late-days', '0'], capture_output=True, text=True, env=env, timeout=600)
        made = os.path.join(var, 'osa_monitor', 'realtime', day)
        if r.returncode != 0 or not os.path.isfile(os.path.join(made, 'commit.bin')):
            print(f"{day}: osa_ingest --once failed (exit {r.returncode}): {r.stderr[-400:]}", file=sys.stderr)
            return 1
        jnl = os.path.join(made, 'news.jnl')
        if os.path.exists(jnl):
            os.remove(jnl)          # committed: the closed day's files are the truth
        with open(os.path.join(made, 'commit.bin'), 'r+b') as h:
            magic, ver = struct.unpack('<II', h.read(8))
            if ver != 2:
                print(f"{day}: the writer made index layout version {ver}, not 2", file=sys.stderr)
                return 1
            h.seek(VERSION_AT)
            h.write(struct.pack('<I', 1))
        shutil.rmtree(os.path.join(out, day), ignore_errors=True)
        shutil.copytree(made, os.path.join(out, day))
        print(f"{day}: made-up old-layout day ({r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ''})")
    shutil.copy(os.path.join(var, 'osa_monitor', 'realtime', 'sources.json'), os.path.join(out, 'sources.json'))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
