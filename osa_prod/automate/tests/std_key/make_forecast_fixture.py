#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
make_forecast_fixture.py - the closed forecast days of run_osa_std_key_forecast_tests.sh, made at test time from
made-up inputs (the live days rotate, and the days after the 11/20 install were never version 1):

    make_forecast_fixture.py OSA_FORECAST_DB FIXTURES DAY [DAY ...]

For each DAY, seeded by the day (the same bytes on every run): the cone's lines (proc/osa_forecast/DAY/forecasts.jsonl:
runs every 5 minutes over the pre, regular and post sessions, a few baselines and cut horizons) and the scorer's
lines (scores.jsonl: horizons 5 15 30 60 and the plan score), in the live files' shapes. The tickers include the
one-letter A and made-up tickers that start with it (AZQ, AZQX, ...), so A sorts first in by_ticker. OSA_FORECAST_DB
--rebuild makes the days (and their exports) in FIXTURES/gen, from a copy of the JSONL; the test reads them in the
OSA_STD_KEY_DATA layout:

    FIXTURES/proc/osa_forecast/DAY/{forecasts,scores}.jsonl   the masters (--rebuild, the writer's --once)
    FIXTURES/db/forecast/export/YYYY/MM/DD.txt                the day's export (the import checks)
    FIXTURES/var/osa_forecast/oodb.v1-old/YYYY/MM/DD/         the built day marked as the old index layout (version 1
                                                              in commit.bin and in the day head: forecast_store.h)

The marked day's indexes are the new key's bytes under the old mark; nothing reads them (every reader and the writer
refuse the day on its version), as make_realtime_fixture.py. Writes only under FIXTURES.
"""

import json
import os
import random
import shutil
import struct
import subprocess
import sys

TICKERS = ['A', 'AZQ', 'AZQX', 'AZRB', 'BLVX', 'DRVA', 'KTRA', 'MOVN', 'NEXO', 'PLXW', 'QSRN', 'TRBX', 'ZTPH',
           'HALQ', 'VYNE']
SESSIONS = [('pre', 4 * 60, 9 * 60 + 25), ('regular', 9 * 60 + 30, 15 * 60 + 55), ('post', 16 * 60, 19 * 60 + 55)]
HORIZONS = [5, 15, 30, 60]
HEAD_MAGIC, COMMIT_MAGIC = 0x4846534F, 0x4346534F     # 'OSFH' (objects.gxd static area), 'OSFC' (commit.bin)


def hm(day, m):
    return '%s %02d:%02d' % (day, m // 60, m % 60)


def lines(day, r):
    fc, sc = [], []
    c = day.replace('-', '')
    for session, a, b in SESSIONS:
        for m in range(a, b + 1, 30):
            stamp = '%s_%02d%02d05' % (c, m // 60, m % 60)
            for tk in sorted(r.sample(TICKERS, 4)):
                px = round(r.uniform(0.5, 15.0), 4)
                fid = '%s|%s|%s' % (stamp, tk, session)
                baseline = r.random() < 0.03
                last = None if baseline else r.choice([60, 60, 60, 30, 15, 5])
                win = 0 if baseline else last
                hz = {}
                for h in HORIZONS:
                    s = r.uniform(0.0004, 0.003) * (h / 5) ** 0.5
                    q = sorted(px * (1 + r.gauss(0, s * 3)) for _ in range(5))
                    hz[str(h)] = {'base': [px * (1 + (k - 2) * s / 2) for k in range(5)],
                                  'cut': bool(last is not None and h > last), 'p_up': r.random(),
                                  'q10': q[0], 'q25': q[1], 'q50': q[2], 'q75': q[3], 'q90': q[4], 'sigma': s}
                fc.append({'baseline': baseline, 'day': day, 'event_time': hm(day, m), 'horizons': hz, 'id': fid,
                           'last_horizon': last, 'levels': {'buy_start': round(px * 0.98, 4), 'stop': round(px * 0.9, 4),
                           't1': round(px * 1.03, 4), 't2': round(px * 1.07, 4), 't3': round(px * 1.12, 4)},
                           'model_version': 'forecast-made-up', 'origin_price': px, 'origin_time': hm(day, m),
                           'p_new_high': r.random(), 'p_t1_first': r.random(), 'p_up_60': r.random(), 'session': session,
                           'sigma_5m': r.uniform(0.0004, 0.003), 'stamp': stamp, 'ticker': tk, 'type': 'forecast',
                           'window_min': win, 'worst_dip_pct': r.uniform(0, 3)})
                if baseline:
                    continue
                for h in [x for x in HORIZONS if x <= last]:
                    sc.append({'base_in80': r.randint(0, 1), 'base_interval': r.uniform(50, 1500), 'baseline': False,
                               'day': day, 'event_time': hm(day, m + h), 'forecast_id': fid, 'horizon': h,
                               'id': '%s|%d' % (fid, h), 'in50': r.randint(0, 1), 'in80': r.randint(0, 1),
                               'interval': r.uniform(50, 1500), 'pinball': r.uniform(0, 70),
                               'price': round(px * (1 + r.gauss(0, 0.01)), 4), 'rank': 0, 'session': session,
                               'ticker': tk, 'type': 'score', 'z': r.gauss(0, 5)})
                p = {'baseline': False, 'day': day, 'dip_pct': r.uniform(0, 8), 'event_time': hm(day, m + win),
                     'forecast_id': fid, 'horizon': 'plan', 'id': fid + '|plan', 'new_high': r.randint(0, 1),
                     'p_new_high': r.random(), 'session': session, 'ticker': tk, 'type': 'score', 'window_min': win,
                     'worst_dip_pct': r.uniform(0, 3)}
                if r.random() < 0.75:
                    p['t1_first'], p['p_t1_first'] = r.randint(0, 1), r.random()
                sc.append(p)
    sc.sort(key=lambda s: s['event_time'])            # the scorer writes as the horizons come due
    return fc, sc


def mark_v1(day_dir):
    """version 1 in commit.bin and in the day head (the objects.gxd static area): the old index layout's mark"""
    with open(os.path.join(day_dir, 'commit.bin'), 'r+b') as h:
        magic, ver = struct.unpack('<II', h.read(8))
        if magic != COMMIT_MAGIC or ver != 2:
            raise SystemExit('%s: commit.bin is not a version 2 forecast day (magic %x, version %d)' % (day_dir, magic, ver))
        h.seek(4)
        h.write(struct.pack('<I', 1))
    with open(os.path.join(day_dir, 'objects.gxd'), 'r+b') as h:
        at = h.read(65536).find(struct.pack('<II', HEAD_MAGIC, 2))
        if at < 0:
            raise SystemExit('%s: no version 2 day head in objects.gxd' % day_dir)
        h.seek(at + 4)
        h.write(struct.pack('<I', 1))
    for f in os.listdir(day_dir):
        if f.startswith('.gxrepl_'):
            os.remove(os.path.join(day_dir, f))


def main(argv):
    if len(argv) < 4:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    binary, fixtures, days = argv[1], argv[2], sorted(argv[3:])
    gen = os.path.join(fixtures, 'gen')
    shutil.rmtree(gen, ignore_errors=True)
    for day in days:
        r = random.Random('forecast:' + day)
        fc, sc = lines(day, r)
        for root in (fixtures, os.path.join(gen, 'data')):
            d = os.path.join(root, 'proc', 'osa_forecast', day)
            os.makedirs(d, exist_ok=True)
            for name, rows in (('forecasts.jsonl', fc), ('scores.jsonl', sc)):
                with open(os.path.join(d, name), 'w') as h:
                    h.write(''.join(json.dumps(x, sort_keys=True) + '\n' for x in rows))
    env = dict(os.environ, TZ='America/New_York', OSA_DATA=os.path.join(gen, 'data'), OSAdata=os.path.join(gen, 'data'))
    r = subprocess.run([binary, '--data', os.path.join(gen, 'data'), '--var', os.path.join(gen, 'var'),
                        '--db', os.path.join(gen, 'db'), '--rebuild'], capture_output=True, text=True, env=env, timeout=900)
    if r.returncode != 0:
        print('osa_forecast_db --rebuild failed (exit %d): %s' % (r.returncode, r.stderr[-400:]), file=sys.stderr)
        return 1
    for day in days:
        p = '%s/%s/%s' % (day[:4], day[5:7], day[8:10])
        src = os.path.join(gen, 'db', 'forecast', 'export', p + '.txt')
        built = os.path.join(gen, 'var', 'osa_forecast', 'oodb', p)
        if not os.path.isfile(src) or not os.path.isfile(os.path.join(built, 'commit.bin')):
            print('%s: --rebuild made no day or no export (%s)' % (day, src), file=sys.stderr)
            return 1
        to = os.path.join(fixtures, 'db', 'forecast', 'export', p + '.txt')
        os.makedirs(os.path.dirname(to), exist_ok=True)
        shutil.copyfile(src, to)
        v1 = os.path.join(fixtures, 'var', 'osa_forecast', 'oodb.v1-old', p)
        shutil.rmtree(v1, ignore_errors=True)
        shutil.copytree(built, v1)
        mark_v1(v1)
        with open(src) as h:
            n = sum(1 for _ in h)
        print('%s: made-up forecast day (%d export lines), marked version 1 copy' % (day, n))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
