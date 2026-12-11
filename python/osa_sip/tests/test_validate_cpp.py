# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The C++ validation (cpp/bin/osa_sip_validate) against pipeline.run_validation + run_confidence, which stay the
reference: python3 -m unittest tests.test_validate_cpp (from python/osa_sip). Skipped when the binary is not built
(cmake --build cpp/build --target osa_sip_validate).

  synthetic   seeded data folders (blended lists before / after the open in archive and archive/history, the current
              list, short lists, an old learning database with NaN values, News_Tags records, the same day's records,
              blank and bad lines; the internal twin folder) and recorded day bars (errors, empty answers, missing
              symbols): the analyzer with the switch at python and at cpp, --trader-replay off, every file byte for byte
  replay      the same with a trader replay (a canned ReplayResult: Python in process, the C++'s child a stand-in
              script): the trader CSV, the Trader_* columns, the trader section of the reports. osa_prod's binary
              runs the replay as `osa_trader replay` (OSA_TRADER_BIN, since osa_prod b22c6e5 11/18/2026; its
              --python no longer names the replay child), so the stand-in is OSA_TRADER_BIN: it answers `replay` with the canned
              result and hands any other command (fills) to the real osa_trader. Then the real replays: Python's
              validate.replay_trader against osa_prod's osa_trader replay on the same day, every file byte for byte
  recorded    $OSA_VALIDATE_RECORDINGS/<case>/{base,rec,args.json[,live]}: real days, the real trader replay child
  switch      engine(); the analyzer with cpp and a missing / failing / slow binary runs the Python validation
              (one engine line each); exit 10 = the analyzer's 1, 130 = stopped
"""

import datetime
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osa_sip import validate_cpp as vc  # noqa: E402

BIN = vc.CPP_BINARY
TRADER = BIN.parent / 'osa_trader'      # osa_prod's trader: osa_sip_validate's replay and fills child
built = unittest.skipUnless(os.access(BIN, os.X_OK), f"{BIN} not built")
ANALYZER = HERE.parent / 'osa_sip_analyzer.py'
ENV = dict(os.environ, TZ='America/New_York', OSA_UPLOAD='0')
for k in ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY', 'OSA_CORE', 'OSA_CANCEL_FILE'):
    ENV.pop(k, None)


def analyzer(base, args, engine):
    env = dict(ENV, OSA_SIP_VALIDATE=engine, OSA_DATA=str(base))
    return subprocess.run([sys.executable, str(ANALYZER), '--data-dir', str(base)] + [str(a) for a in args], env=env,
                          capture_output=True, text=True, timeout=900)


def et_ts(day, minute):
    import zoneinfo
    return int(datetime.datetime.combine(day, datetime.time(minute // 60, minute % 60),
                                         zoneinfo.ZoneInfo('America/New_York')).timestamp())


def fmt(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ''
    if isinstance(v, str) and (',' in v or '"' in v):
        return '"' + v.replace('"', '""') + '"'
    return str(v)


LIST_COLS = ['DT_Rank', 'Session_Day', 'Ticker', 'Company', 'Day_Trade_Score', 'Sessions', 'Collapse_Risk', 'Reference_Price',
             'Buy_Start', 'Add_Price', 'Buy_Average_Down', 'Stop_Exit', 'Sell_Target_1', 'Sell_Target_2', 'Sell_Target_3',
             'Sell_Target_4', 'Gain_To_Peak_Pct', 'Reward_Risk', 'Warnings', 'Earnings_Timing', 'AH_Change', 'PM_Change',
             'RVOL', 'ATR_Pct', 'Runup_P70', 'Regression_Adj', 'Peak_Broken', 'Gainer_Slot']
SHORT_COLS = ['ST_Rank', 'Session_Day', 'Ticker', 'Short_Score', 'Squeeze_Risk', 'Reference_Price', 'Close', 'Short_Entry',
              'Short_Add', 'Stop_Cover', 'Cover_Target_1', 'Cover_Target_2', 'Cover_Target_3', 'Cover_Target_4', 'RVOL',
              'ATR_Pct', 'Reward_Risk']


def write_csv(path: Path, cols, rows, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(','.join(cols) + '\n' + ''.join(','.join(fmt(r.get(c)) for c in cols) + '\n' for r in rows))
    if mtime:
        os.utime(path, (mtime, mtime))


def pick_rows(rng, day, tickers, short=False):
    rows = []
    for i, t in enumerate(tickers, 1):
        ref = round(rng.uniform(1, 120), 2)
        dip = rng.choice([0.0, 0.01, 0.03, 0.06])
        if short:
            entry = round(ref * (1 + dip), 2)
            r = dict(ST_Rank=i, Session_Day=day.isoformat(), Ticker=t, Short_Score=round(rng.uniform(20, 90), 1),
                     Squeeze_Risk=rng.choice(['High', 'Low', None]), Reference_Price=rng.choice([ref, ref, None]), Close=ref,
                     Short_Entry=entry, Short_Add=round(entry * 1.03, 2), Stop_Cover=round(entry * 1.08, 2),
                     RVOL=round(rng.uniform(1, 30), 3), ATR_Pct=round(rng.uniform(0.02, 0.4), 4), Reward_Risk=1.5)
            for k in range(1, 5):
                r[f'Cover_Target_{k}'] = round(entry * (1 - 0.02 * k), 2)
        else:
            buy = round(ref * (1 - dip), 2)
            r = dict(DT_Rank=i, Session_Day=day.isoformat(), Ticker=t, Company=rng.choice(['A, Inc.', 'B "Co"', 'Plain']),
                     Day_Trade_Score=round(rng.uniform(10, 95), 1), Sessions=rng.choice(['Pre-market', 'Market hours', 'After hours; Market hours', None]),
                     Collapse_Risk=rng.choice(['High', 'Moderate', 'Low', None]), Reference_Price=ref, Buy_Start=buy,
                     Add_Price=rng.choice([round(buy * 0.97, 2), None, 0.0]), Buy_Average_Down=round(buy * 0.96, 2),
                     Stop_Exit=rng.choice([round(buy * 0.92, 2), round(buy * 0.98, 2)]),
                     Gain_To_Peak_Pct=round(rng.uniform(0, 1), 4), Reward_Risk=round(rng.uniform(0.5, 3), 2),
                     Warnings=rng.choice([None, 'one', 'one; two;three']), Earnings_Timing=rng.choice([None, 'yesterday after close']),
                     AH_Change=rng.choice([None, round(rng.uniform(-0.1, 0.3), 4)]), PM_Change=round(rng.uniform(-0.1, 1), 4),
                     RVOL=round(rng.uniform(1, 90), 3), ATR_Pct=round(rng.uniform(0.02, 1), 4), Runup_P70=0.05,
                     Regression_Adj=rng.choice([None, 4.0, -2.1]), Peak_Broken=rng.choice([True, False]))
            for k in range(1, 5):
                r[f'Sell_Target_{k}'] = round(buy * (1 + 0.025 * k), 2) if rng.random() > 0.05 else None
        rows.append(r)
    return rows


def synthetic_case(seed, base: Path, rec: Path, day: datetime.date, with_shorts=False):
    rng = random.Random(seed)
    arch = base / 'screeners' / 'sip' / 'reports' / 'archive'
    names = [f"T{i:02d}" for i in range(14)] + ['NA', 'BRK.B']
    stamp = lambda d, hh: f"{d.strftime('%Y%m%d')}_{hh}"   # noqa: E731
    prev = day - datetime.timedelta(days=1 if day.weekday() else 3)
    lists = {}
    for d, hh, folder in ((prev, '200000', arch / 'history'), (day, '070000', arch / 'history'), (day, '091500', arch),
                          (day, '100500', arch), (prev, '160000', arch)):
        tick = rng.sample(names, 10)
        rows = pick_rows(rng, day if d == day or rng.random() < 0.6 else prev, tick)
        name = f"sip_daytrade_top10_{stamp(d, hh)}.csv"
        write_csv(folder / name, LIST_COLS if rng.random() > 0.2 else LIST_COLS[:-3], rows)
        lists[name] = rows
    if rng.random() < 0.3:
        (arch / f"sip_daytrade_top10_{stamp(day, '080000')}.csv").write_text('')       # unreadable: skipped
    if with_shorts:
        write_csv(arch / f"sip_daytrade_short_top10_{stamp(day, '090000')}.csv", SHORT_COLS,
                  pick_rows(rng, day, rng.sample(names, 5), short=True))
    write_csv(base / 'screeners' / 'sip' / 'reports' / 'sip_daytrade_top10.csv', LIST_COLS, pick_rows(rng, day, names[:4]))
    val = base / 'screeners' / 'sip' / 'validation'
    (val / 'archive').mkdir(parents=True, exist_ok=True)
    for k in range(rng.choice([0, 3, 61])):                                  # old runs: prune moves the oldest
        (val / 'archive' / f"sip_validation_2026-10-01_202610{k // 30 + 1:02d}_{k % 30:02d}0000.csv").write_text('x\n')
    old = []
    for k in range(30):
        d = (day - datetime.timedelta(days=rng.randint(0, 9))).isoformat()
        r = dict(session_day=d, ticker=f"O{k}", rank=k, features={
            'Day_Trade_Score': rng.choice([55.5, float('nan')]), 'Collapse_Risk': rng.choice(['High', 'Low', float('nan'), None]),
            'Sessions': rng.choice(['Pre-market', 'Market hours', None]), 'Warning_Count': rng.choice([0, 2]),
            'Earnings_Timing': rng.choice([float('nan'), None, 'today'])},
            outcome='Win', net_pct=rng.choice([0.031, -0.02, 0.0, None, 0.0015]), net_dollars=rng.choice([12.5, -40.0, 0.0]),
            targets_hit=1, stopped=False, entered=rng.random() > 0.2, why='x', predicted_score=rng.choice([20.0, 45.0, 60.0, 80.0, None]),
            shares=1000)
        if rng.random() < 0.1:
            r['features']['News_Tags'] = 'Earnings'
        old.append(json.dumps(r))
    old.insert(5, '')
    old.insert(9, 'not json')
    (val / 'learning.jsonl').write_text('\n'.join(old) + '\n')
    if with_shorts:
        (val / 'learning_short.jsonl').write_text(json.dumps(dict(session_day='2026-10-01', ticker='Q', side='short',
                                                                   entered=True, net_pct=0.01, net_dollars=5.0)) + '\n')
    (base / 'var' / 'internal' / 'screeners' / 'sip' / 'validation').mkdir(parents=True, exist_ok=True)
    # recorded day bars for every ticker the lists can name (some errors, some empty, some never recorded)
    rec.mkdir(parents=True)
    lines = []
    for t in names:
        r = rng.random()
        if r < 0.08:
            lines.append({'s': t, 'error': 'DataError: no bars'})
            continue
        if r < 0.14:
            lines.append({'s': t, 'empty': True})
            continue
        if r < 0.18:
            continue
        px = rng.uniform(1, 120)
        for m in range(240, 1200, 5):
            if 570 <= m < 960 or rng.random() < 0.5:
                o = round(px, 4)
                px = max(0.05, px * (1 + rng.gauss(0, 0.012)))
                c = round(px, 4)
                lines.append({'s': t, 'ts': et_ts(day, m), 'o': o, 'h': round(max(o, c) * (1 + abs(rng.gauss(0, 0.008))), 4),
                              'l': round(min(o, c) * (1 - abs(rng.gauss(0, 0.008))), 4), 'c': c, 'v': rng.randint(0, 9000)})
    (rec / 'bars_day.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines))
    (rec / 'meta.json').write_text('{}')


def compare(test, base: Path, args: list, label: str, py_runner=None, cpp_runner=None):
    with tempfile.TemporaryDirectory() as tmp:
        py, cp = Path(tmp) / 'py', Path(tmp) / 'cpp'
        shutil.copytree(base, py, symlinks=True)
        shutil.copytree(base, cp, symlinks=True)
        a = py_runner(py) if py_runner else analyzer(py, args, 'python')
        b = cpp_runner(cp) if cpp_runner else analyzer(cp, args, 'cpp')
        test.assertIn(a.returncode, (0, 1), f"{label} python: {a.stderr[-3000:]}")
        test.assertEqual(a.returncode, b.returncode, f"{label}: exit {a.returncode} / {b.returncode}\n{b.stderr[-3000:]}")
        if not cpp_runner:
            line = json.loads((cp / 'var' / 'osa_sip_run_cpp' / 'validate_engine.jsonl').read_text().splitlines()[-1])
            test.assertEqual(line['published'], 'cpp', f"{label}: {line}\n{b.stderr[-3000:]}")
        oa, ob = vc.outputs(py), vc.outputs(cp)
        bad = vc.diff_outputs(oa, ob)
        test.assertEqual(bad, [], f"{label}:\n" + '\n'.join(bad[:6]))
        moved = sorted(p.name for p in (py / 'screeners/sip/validation/archive/history').glob('*')) \
            if (py / 'screeners/sip/validation/archive/history').is_dir() else []
        moved_c = sorted(p.name for p in (cp / 'screeners/sip/validation/archive/history').glob('*')) \
            if (cp / 'screeners/sip/validation/archive/history').is_dir() else []
        test.assertEqual(moved, moved_c, label)
        return len(oa)


@built
class Synthetic(unittest.TestCase):
    SEEDS = int(os.environ.get('OSA_VALIDATE_SEEDS', '16'))

    def test_validation(self):
        files = 0
        for seed in range(self.SEEDS):
            day = datetime.date(2026, 11, 2) + datetime.timedelta(days=seed % 5)
            with tempfile.TemporaryDirectory() as tmp:
                base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
                synthetic_case(seed, base, rec, day, with_shorts=seed % 3 == 1)
                now = f"{(day + datetime.timedelta(days=1)).isoformat()}T05:32:0{seed % 10}.{seed:06d}"
                args = ['--validate', day.isoformat(), '--inputs', rec, '--trader-replay', 'off', '--now-for-tests', now]
                if seed % 4 == 3:
                    args += ['--shares', '750', '--confidence-lookback', '3']
                files += compare(self, base, args, f"seed {seed}")
        self.assertGreater(files, self.SEEDS * 5)

    def test_fill_check(self):
        """11/10: the day's paper and live ledgers: the Fill check section and the trader/fills CSVs, both engines."""
        day = datetime.date(2026, 11, 4)
        for seed in (2, 9):
            with tempfile.TemporaryDirectory() as tmp:
                base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
                synthetic_case(seed, base, rec, day)
                add_ledgers(base, rec, day)
                compare(self, base, ['--validate', day.isoformat(), '--inputs', rec, '--trader-replay', 'off',
                                     '--now-for-tests', '2026-11-05T05:32:00'], f"fills seed {seed}")
                # the comparison is not of two empty sections: run the C++ once more and look
                r = analyzer(base, ['--validate', day.isoformat(), '--inputs', rec, '--trader-replay', 'off',
                                    '--now-for-tests', '2026-11-05T05:32:00'], 'cpp')
                self.assertIn(r.returncode, (0, 1), r.stderr[-3000:])
                html = (base / 'screeners/sip/validation/sip_validation_2026-11-04.inc.html').read_text()
                self.assertIn('<h2>Fill check</h2>', html)
                self.assertIn('<h3>Paper fills: 4 checked, ', html)
                self.assertIn('<h3>Live fills: 1 checked, 0 suspect', html)
                self.assertLess(html.index('Paper fills'), html.index('Live fills'))
                self.assertIn('under the bars&#x27; range', html)
                self.assertIn('under the sell limit', html)
                self.assertIn('no bars', (base / 'screeners/sip/trader/fills/paper_2026-11-04.csv').read_text())
                pub = base / 'screeners/sip/validation/sip_validation_2026-11-04_public.inc.html'
                if pub.exists():
                    self.assertNotIn('Fill check', pub.read_text())

    def test_no_list_and_public_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
            synthetic_case(3, base, rec, datetime.date(2026, 11, 4))
            compare(self, base, ['--validate', '2026-10-20', '--inputs', rec, '--trader-replay', 'off',
                                 '--now-for-tests', '2026-10-21T05:32:00'], 'no list')
            with mock.patch.dict(ENV, {'OSA_PUBLIC_FRAGMENTS': 'off'}):
                compare(self, base, ['--validate', '2026-11-04', '--inputs', rec, '--trader-replay', 'off',
                                     '--now-for-tests', '2026-11-05T05:32:00'], 'public off')


def add_ledgers(base: Path, rec: Path, day: datetime.date):
    """Paper and live ledgers for the day (fills inside, through and outside the bars, a ticker without bars, a
    replaced price) and the history answers the fill check reads (bars_replay.jsonl: the recorded day bars)."""
    lines = [json.loads(x) for x in (rec / 'bars_day.jsonl').read_text().splitlines()]
    with_bars = sorted({x['s'] for x in lines if 'ts' in x})
    t1, t2 = with_bars[0], with_bars[1]
    d = day.isoformat()

    def bar(t, hhmm):
        ts = et_ts(day, int(hhmm[:2]) * 60 + int(hhmm[3:]))
        return next(x for x in lines if x.get('s') == t and x.get('ts') == ts)

    def order(cid, t, side, kind, placed, limit=None, stop=None, qty=100):
        return {'time': f"{d}T{placed}", 'event': 'placed',
                'intent': {'ticker': t, 'leg': 'b1' if side == 'BUY' else 'xs', 'side': side, 'order_type': kind,
                           'quantity': qty, 'client_order_id': cid, 'limit_price': limit, 'stop_price': stop,
                           'purpose': 'entry' if side == 'BUY' else 'exit', 'session': 'ALL'}}

    def status(cid, t, seen, qty, price):
        return {'time': f"{d}T{seen}", 'event': 'status', 'client_order_id': cid, 'ticker': t, 'status': 'FILLED',
                'filled_qty': qty, 'filled_price': price}

    b = bar(t1, '10:00')
    paper = [order('p1', t1, 'BUY', 'LIMIT', '10:00:08', limit=round(b['h'], 2)),
             status('p1', t1, '10:10:09', 60.0, round(b['l'] * 0.5, 4)),            # under the bars' range
             status('p1', t1, '10:15:09', 100.0, round(b['c'], 4)),                  # the rest, a second fill
             order('p2', t2, 'SELL', 'LIMIT', '11:00:05', limit=round(bar(t2, '11:00')['h'] * 1.05, 2)),
             {'time': f"{d}T11:20:00", 'event': 'replaced', 'client_order_id': 'p2', 'ticker': t2,
              'limit_price': round(bar(t2, '11:00')['l'], 2)},
             status('p2', t2, '13:30:01', 100.0, round(bar(t2, '11:00')['l'] * 0.9, 4)),   # under its limit, late
             order('p3', 'NOBARS', 'BUY', 'STOP_LOSS', '09:31:00', stop=5.0),
             status('p3', 'NOBARS', '09:41:00', 10.0, 5.1)]
    live = [order('l1', t2, 'BUY', 'LIMIT', '09:35:00', limit=round(bar(t2, '09:35')['c'], 2), qty=7),
            status('l1', t2, '09:40:10', 7.0, round(bar(t2, '09:35')['c'], 2))]
    for mode, recs in (('paper', paper), ('live', live)):
        f = base / 'trading' / 'webull' / mode / f"{d}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(''.join(json.dumps(r) + '\n' for r in recs))
    (rec / 'bars_replay.jsonl').write_text((rec / 'bars_day.jsonl').read_text())


CANNED = dict(ok=True, lists=4, cycles=190, missing=[], trades=[
    dict(Day='2026-11-04', Ticker='T01', Session='Day', Entry='full', Exit_Mode='target1', Result='Win', Net=98.26, Net_Pct=0.09827,
         Shares=578, Cost=999.94, Avg_Buy=1.73, Avg_Sell=1.9, Exits='T1'),
    dict(Day='2026-11-04', Ticker='T03', Session='Pre-market', Entry='scale', Exit_Mode='', Result='Open (marked at the last price)',
         Net=-12.0, Net_Pct=None, Shares=100, Cost=0.0, Avg_Buy=4.5, Avg_Sell=None, Exits='')],
    total=dict(Day='2026-11-04', Trades=2, Wins=1, Win_Rate=1.0, Net=86.26, Goal=25.0, Goal_Pct=3.4504, Orders=7,
               Note='kill switch: news <limit>; flattened'),
    refused={'T05': 'step2 score 20 < 50: align -30', 'T07': 'pre-market list row'}, unfilled=['T09'])


@built
class WithReplay(unittest.TestCase):
    def test_trader_section(self):
        from osa_sip import cli
        from osa_sip.broker.replay import ReplayResult
        day = datetime.date(2026, 11, 4)
        for seed in (1, 2, 5):
            with tempfile.TemporaryDirectory() as tmp:
                base, rec, fake = Path(tmp) / 'base', Path(tmp) / 'rec', Path(tmp) / 'fakepy'
                synthetic_case(seed, base, rec, day, with_shorts=seed == 1)
                canned = json.loads(json.dumps(CANNED))
                (Path(tmp) / 'canned.json').write_text(json.dumps(canned))
                # the C++'s child (osa_trader replay, OSA_TRADER_BIN): a stand-in that writes the canned result where
                # --out says; any other command goes to the real osa_trader
                fake.write_text(f"#!/bin/sh\n[ \"$1\" = replay ] || exec {TRADER} \"$@\"\n"
                                f"while [ $# -gt 0 ]; do if [ \"$1\" = --out ]; then cp {tmp}/canned.json \"$2\"; fi; shift; done\n")
                fake.chmod(0o755)
                args = ['--validate', day.isoformat(), '--inputs', str(rec), '--now-for-tests', '2026-11-04T16:35:02']

                def py_runner(root):
                    r = ReplayResult(day=day, trades=canned['trades'], total=canned['total'], refused=canned['refused'],
                                     unfilled=set(canned['unfilled']), lists=4, cycles=190)
                    with mock.patch('osa_sip.validate.replay_trader', lambda *a, **k: r), \
                            mock.patch.dict(os.environ, dict(ENV, OSA_SIP_VALIDATE='python', OSA_DATA=str(root)), clear=True):
                        rc = cli.main(['--data-dir', str(root)] + args)
                    return subprocess.CompletedProcess([], rc, '', '')

                def cpp_runner(root):
                    return subprocess.run([str(BIN), '--data', str(root), '--day', day.isoformat(), '--now', '2026-11-04T16:35:02',
                                           '--inputs', str(rec)], env=dict(ENV, OSA_TRADER_BIN=str(fake)),
                                          capture_output=True, text=True)

                import logging
                compare(self, base, args, f"replay seed {seed}", py_runner, lambda r: _rc10(cpp_runner(r)))
                logging.getLogger().handlers.clear()

    @unittest.skipUnless(os.access(TRADER, os.X_OK), f"{TRADER} not built")
    def test_real_replay(self):
        """No canned result: Python's own trader replay against osa_prod's osa_trader replay (the lists, the refusals
        and the trades of the synthetic days)."""
        from osa_sip import cli
        day = datetime.date(2026, 11, 4)
        for seed in (1, 2, 5):
            with tempfile.TemporaryDirectory() as tmp:
                base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
                synthetic_case(seed, base, rec, day, with_shorts=seed == 1)
                args = ['--validate', day.isoformat(), '--inputs', str(rec), '--now-for-tests', '2026-11-04T16:35:02']
                seen = []

                def py_runner(root):
                    with mock.patch.dict(os.environ, dict(ENV, OSA_SIP_VALIDATE='python', OSA_DATA=str(root)), clear=True):
                        rc = cli.main(['--data-dir', str(root)] + args)
                    latest = root / 'screeners' / 'sip' / 'validation' / 'sip_validation_latest.html'
                    seen.append(latest.exists() and '<h2>Trader replay</h2>' in latest.read_text())
                    return subprocess.CompletedProcess([], rc, '', '')

                def cpp_runner(root):
                    return subprocess.run([str(BIN), '--data', str(root), '--day', day.isoformat(), '--now', '2026-11-04T16:35:02',
                                           '--inputs', str(rec)], env=dict(ENV, OSA_TRADER_BIN=str(TRADER)),
                                          capture_output=True, text=True)

                import logging
                compare(self, base, args, f"real replay seed {seed}", py_runner, lambda r: _rc10(cpp_runner(r)))
                logging.getLogger().handlers.clear()
                self.assertTrue(seen and all(seen), f"seed {seed}: no trader replay section")


def _rc10(r):
    """The binary's 10 (nothing validated) is the analyzer's 1."""
    return subprocess.CompletedProcess(r.args, 1 if r.returncode == 10 else r.returncode, r.stdout, r.stderr)


@built
class Recorded(unittest.TestCase):
    def test_recordings(self):
        top = os.environ.get('OSA_VALIDATE_RECORDINGS')
        if not top or not Path(top).is_dir():
            self.skipTest('OSA_VALIDATE_RECORDINGS not set')
        n = 0
        for case in sorted(Path(top).iterdir()):
            if (case / 'args.json').exists():
                args = json.loads((case / 'args.json').read_text())
                compare(self, case / 'base', ['--validate'] + args + ['--inputs', case / 'rec'], case.name)
                n += 1
        self.assertGreater(n, 0)


class Switch(unittest.TestCase):
    def test_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(vc.engine(tmp, {}), ('python', 'default'))
            f = Path(tmp) / 'var' / 'osa_sip_run_cpp' / 'validate.public'
            f.parent.mkdir(parents=True)
            f.write_text('cpp\n')
            self.assertEqual(vc.engine(tmp, {}), ('python', 'default'))     # 11/23/2026: the switch file is not read
            self.assertEqual(vc.engine(tmp, {'OSA_SIP_VALIDATE': 'cpp'})[0], 'cpp')      # the parity hook
            self.assertEqual(vc.engine(tmp, {'OSA_SIP_VALIDATE': 'python'}), ('python', 'OSA_SIP_VALIDATE'))
            f.write_text('maybe')
            self.assertEqual(vc.engine(tmp, {}), ('python', 'default'))

    def _dispatch(self, root, binary, env=None):
        from osa_sip.config import Paths
        with mock.patch.dict(os.environ, dict(OSA_SIP_VALIDATE='cpp', **(env or {}))), mock.patch.object(vc, 'CPP_BINARY', Path(binary)):
            rc = vc.dispatch(Paths(Path(root)), datetime.date(2026, 11, 4), 1000, datetime.datetime(2026, 11, 5, 5, 32), 'paper',
                             None, 0, 2.0)
        line = json.loads((Path(root) / 'var' / 'osa_sip_run_cpp' / 'validate_engine.jsonl').read_text().splitlines()[-1])
        return rc, line

    def test_fallbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc, line = self._dispatch(root, root / 'none')
            self.assertEqual((rc, line['published']), (None, 'python'))
            self.assertIn('no binary', line['error'])
            for code, want in ((1, None), (2, None), (0, 0), (10, 1), (130, 130)):
                s = root / f'exit{code}.sh'
                s.write_text(f'#!/bin/sh\necho "$@" > "{root}/args{code}"\nexit {code}\n')
                s.chmod(0o755)
                rc, line = self._dispatch(root, s)
                self.assertEqual(rc, want, code)
                self.assertEqual(line['published'], 'python' if want is None else 'cpp')
            args = (root / 'args0').read_text().split()
            self.assertEqual(args[:4], ['--data', str(root), '--day', '2026-11-04'])
            self.assertIn('--trader-replay', args)
            slow = root / 'slow.sh'
            slow.write_text('#!/bin/sh\nsleep 5\n')
            slow.chmod(0o755)
            rc, line = self._dispatch(root, slow, {'OSA_SIP_VALIDATE_TIMEOUT': '0.5'})
            self.assertEqual(rc, None)
            self.assertIn('timeout', line['error'])
            with mock.patch.dict(os.environ, {'OSA_SIP_VALIDATE': 'python'}):
                from osa_sip.config import Paths
                self.assertIsNone(vc.dispatch(Paths(root), datetime.date(2026, 11, 4), 1000, datetime.datetime.now(), None, None, 0, 2.0))

    @built
    def test_analyzer_falls_back_to_python(self):
        """The analyzer with cpp and a failing binary: the Python validation writes the files (equal to a python run)."""
        day = datetime.date(2026, 11, 3)
        with tempfile.TemporaryDirectory() as tmp:
            base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
            synthetic_case(7, base, rec, day)
            bad = Path(tmp) / 'bad.sh'
            bad.write_text('#!/bin/sh\nexit 3\n')
            bad.chmod(0o755)
            args = ['--validate', day.isoformat(), '--inputs', rec, '--trader-replay', 'off', '--now-for-tests', '2026-11-04T05:32:00']

            def via_bad(root):
                code = ("import sys, runpy; from pathlib import Path; sys.argv = sys.argv[1:]; "
                        "import osa_sip.validate_cpp as v; v.CPP_BINARY = Path(%r); "
                        "runpy.run_path(sys.argv[0], run_name='__main__')" % str(bad))
                env = dict(ENV, OSA_SIP_VALIDATE='cpp', OSA_DATA=str(root), PYTHONPATH=str(HERE.parent))
                return subprocess.run([sys.executable, '-c', code, str(ANALYZER), '--data-dir', str(root)] + [str(a) for a in args],
                                      env=env, capture_output=True, text=True)
            with tempfile.TemporaryDirectory() as t2:
                fb = Path(t2) / 'fb'
                shutil.copytree(base, fb)
                r = via_bad(fb)
                self.assertIn('FALLBACK', r.stderr)
                line = json.loads((fb / 'var' / 'osa_sip_run_cpp' / 'validate_engine.jsonl').read_text().splitlines()[-1])
                self.assertEqual((line['published'], line['error']), ('python', 'exit 3'))
                py = Path(t2) / 'py'
                shutil.copytree(base, py)
                self.assertEqual(analyzer(py, args, 'python').returncode, r.returncode)
                self.assertEqual(vc.diff_outputs(vc.outputs(py), vc.outputs(fb)), [])

    @built
    def test_cancel_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, rec = Path(tmp) / 'base', Path(tmp) / 'rec'
            synthetic_case(4, base, rec, datetime.date(2026, 11, 5))
            stop = Path(tmp) / 'stop'
            stop.write_text('')
            before = vc.outputs(base)
            r = subprocess.run([str(BIN), '--data', str(base), '--day', '2026-11-05', '--inputs', str(rec), '--trader-replay', 'off'],
                               env=dict(ENV, OSA_CANCEL_FILE=str(stop)), capture_output=True, text=True)
            self.assertEqual(r.returncode, 130)
            self.assertEqual(vc.outputs(base), before)
            self.assertEqual(subprocess.run([str(BIN), '--day', 'x'], capture_output=True).returncode, 2)


if __name__ == '__main__':
    unittest.main()
