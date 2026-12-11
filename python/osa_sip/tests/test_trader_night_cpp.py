# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the overnight news trader in C++ (cpp/osa_trader/night.h; cpp/bin/osa_trader_rules 'night.run') with the
Python one (osa_sip/broker/night.py NightTrader), which stays the development version and the reference:
python3 -m unittest tests.test_trader_night_cpp (from python/osa_sip).

Random nights (Sunday to Thursday evenings, a Friday evening and a holiday morning too) from 19:55 to the next morning's
open, passes every 1 to 10 minutes, on the same fake overnight broker on both sides (tests/fake_night_broker.py: the
dry run broker with Webull's overnight answers from a market file): a news hot list with up / down items, subjects,
fresh_at refreshes and stale ones; quotes walking, some stale (old trade times) or missing; overnight support yes / no /
unknown / failing; refused and no-overnight symbols; the overnight list (Session_Day, Tech_Pass, Sell_Target_1);
night/eligible.txt and a learned ineligible list; random news_night_* settings, the kill switch. Each pass's summary,
the night ledgers (the grid's 'ms' masked), the night folder's files and the broker state are compared.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(HERE.parents[1] / 'osa_news'))

from osa_sip import mtf_matrix, tox_flags  # noqa: E402
from osa_sip.broker import night, risk, settings as S  # noqa: E402
from osa_sip.var_paths import sip_night  # noqa: E402
from tests.fake_night_broker import FakeNightBroker  # noqa: E402
from tests.test_trader_cycle_cpp import files_of, no_network  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable  # noqa: E402

REAL = Path(os.environ.get('OSA_NIGHT_REAL_DATA', Path.home() / 'osa_data'))
TRIALS = int(os.environ.get('OSA_NIGHT_TRIALS', '40'))
TICKERS = ['NITE', 'AMZN', 'BKYI', 'CLRO', 'XTIA', 'GME', 'SOUN', 'ABCD']


def utc(dt: datetime.datetime) -> str:
    from zoneinfo import ZoneInfo
    return dt.replace(tzinfo=ZoneInfo('America/New_York')).astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def ts(dt: datetime.datetime) -> float:
    from zoneinfo import ZoneInfo
    return dt.replace(tzinfo=ZoneInfo('America/New_York')).timestamp()


def scenario(seed: int):
    r = random.Random(seed)
    evening = datetime.date(2026, 10, 18) + datetime.timedelta(days=r.randrange(0, 28))
    if r.random() < 0.85:                   # mostly nights the overnight session runs (Sunday to Thursday)
        while evening.weekday() in (4, 5):
            evening += datetime.timedelta(days=1)
    start = datetime.datetime.combine(evening, datetime.time(19, r.choice([55, 58])))
    end = datetime.datetime.combine(evening + datetime.timedelta(days=1), datetime.time(r.choice([4, 9, 10]), r.choice([5, 35, 45])))
    level = {t: round(r.uniform(0.6, 40.0), 2) for t in TICKERS}
    news, files, k = [], {}, 0
    for t in r.sample(TICKERS, r.randint(2, 7)):
        pub = start + datetime.timedelta(minutes=r.randint(-120, 240))
        item = {'key': f"n{k}:{t}", 'id': f"n{k}", 'symbol': t if r.random() < 0.95 else t.lower(),
                'rating': r.choice(['explode', 'up_lot', 'up_lot', 'explode', 'down_lot', 'up_little']),
                'published': utc(pub), 'title': f"{t} wins FDA approval" if r.random() < 0.8 else f"{t} prices offering at the market"}
        if r.random() < 0.3:
            item['rating_after'] = r.choice(['explode', 'up_lot', 'dumped'])
        if r.random() < 0.2:
            item['fresh_at'] = utc(start + datetime.timedelta(minutes=r.randint(0, 90)))
        news.append(item)
        subjects = [t] if r.random() < 0.85 else ['OTHER']
        files[f"news/by_symbol/{t}.json"] = json.dumps({'items': [{'id': item['id'] if r.random() < 0.95 else 'zz', 'subjects': subjects}]})
        k += 1
    files['news/hot/hot_list.json'] = json.dumps({'items': news}) if r.random() < 0.95 else '{torn'
    sess = (evening + datetime.timedelta(days=1))
    while sess.weekday() >= 5:
        sess += datetime.timedelta(days=1)
    rows = ['Ticker,Session_Day,Tech_Pass,Tech_Refusal,Sell_Target_1']
    for t in TICKERS:
        if r.random() < 0.7:
            day = sess.isoformat() if r.random() < 0.9 else evening.isoformat()
            rows.append(f"{t},{day},{r.choice(['True', 'True', 'False', ''])},{r.choice(['', 'below VWAP'])},"
                        f"{r.choice(['', round(level[t] * r.uniform(0.98, 1.08), 2), 'x'])}")
    files['@night_list'] = '\n'.join(rows) + '\n'
    if r.random() < 0.25:
        files['@night/eligible.txt'] = '\n'.join(r.sample(TICKERS, 4) + ['# a note']) + '\n'
    if r.random() < 0.25:
        bad = {t: {'time': (start - datetime.timedelta(days=r.choice([1, 20]))).isoformat(timespec='seconds'), 'why': 'refused'}
               for t in r.sample(TICKERS, 2)}
        files['@night/ineligible.json'] = json.dumps(bad, indent=1)
    ops, t = [], start
    supported = {x: r.choice([True, True, True, False]) for x in TICKERS if r.random() < 0.7}
    refuse = [x for x in TICKERS if r.random() < 0.08]
    no_night = [x for x in TICKERS if r.random() < 0.08]
    while t < end and len(ops) < 240:
        for x in level:
            level[x] = round(max(0.05, level[x] * r.uniform(0.95, 1.06)), 4)
        quote = {x: level[x] for x in TICKERS if r.random() < 0.9}
        age = {x: (r.choice([0, 30, 600, 2400, 'none']) if r.random() < 0.3 else 0) for x in quote}
        market = {'now_ts': ts(t), 'quote': quote, 'age': age, 'supported': supported, 'refuse': refuse, 'no_night': no_night,
                  'ovn_fail': r.random() < 0.05, 'quotes_fail': r.random() < 0.03, 'cash_fail': r.random() < 0.03}
        ops.append({'op': 'market', 'market': market})
        ops.append({'op': 'update_prices', 'prices': quote, 'now': t.isoformat()})
        ops.append({'op': 'night', 'now': t.replace(second=2).isoformat()})
        t += datetime.timedelta(minutes=r.choice([1, 1, 5, 5, 5, 10, 60 if t.hour in (4, 5, 6, 7, 8) else 5]))
    st = {'news_overnight': r.random() < 0.95, 'night_quote_feed': '', 'news_min_price': r.choice([0.5, 1.0, 3.0]),
          'news_night_max_positions': r.choice([1, 2, 3]), 'news_night_max_age_min': r.choice([120, 360, 600]),
          'news_night_last_entry': r.choice(['03:00', '01:00']), 'news_night_flatten': r.choice(['03:40', '03:50']),
          'news_night_size_factor': r.choice([0.25, 0.5, 1.0]), 'news_night_entry_pad_pct': r.choice([0.5, 1.0]),
          'news_night_entry_ttl_min': r.choice([10, 30]), 'news_night_stop_pct': r.choice([3.0, 6.0]),
          'news_night_trail_from_pct': r.choice([2.0, 5.0]), 'news_night_trail_pct': r.choice([2.0, 4.0]),
          'news_night_stop_confirm': r.choice([1, 2, 3]), 'news_night_max_loss': r.choice([50.0, 300.0, 5000.0]),
          'news_night_reject_trip': r.choice([2, 5]), 'night_quote_max_age_min': r.choice([5.0, 15.0]),
          'night_take_profit_from_list': r.random() < 0.7, 'night_take_profit_pct': r.choice([2.0, 3.0]),
          'night_min_settled_cash': r.choice([0, 0, 1000.0, 50000.0]), 'tech_gate': r.random() < 0.4,
          'toxicity_day_only': r.random() < 0.4, 'toxicity_hard_flags': r.random() < 0.3,
          'news_max_position_dollars': r.choice([1000.0, 4000.0]), 'max_orders_per_day': r.choice([3, 30])}
    kill = r.random() < 0.06
    holidays = [(evening + datetime.timedelta(days=1)).isoformat()] if r.random() < 0.05 else []
    return dict(ops=ops, settings=st, files=files, kill=kill, holidays=holidays, seed=seed)


class NightParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def place_files(self, root: Path, files: dict, paths) -> None:
        for name, text in files.items():
            if name == '@night_list':
                p = sip_night(root) / 'sip_daytrade_top10_night_full.csv'
            elif name.startswith('@night/'):
                p = paths.night_dir('paper') / name[len('@night/'):]
            else:
                p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)

    def test_nights(self):
        try:
            base = S.TradeSettings.load_for_mode(S.TradePaths(REAL), 'paper')
        except Exception:                   # noqa: BLE001
            base = S.TradeSettings()
        bad, n_pass, kinds, events = [], 0, {}, {}
        saved = {k: os.environ.get(k) for k in ('OSA_DATA', 'OSAdata', 'OSAvar', 'OSA_CORE', 'OSA_CORE_MAIN_DATA', 'TZ')}
        patches = [(mtf_matrix, '_bars_many', lambda timeout: no_network)]
        try:
            import osa_news.bars as B
            patches += [(B, 'alpaca_bars_many', no_network), (B, 'alpaca_bars', no_network)]
        except Exception:                   # noqa: BLE001
            pass
        old = [(m, k, getattr(m, k)) for m, k, _ in patches]
        for m, k, v in patches:
            setattr(m, k, v)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                for i in range(TRIALS):
                    sc = scenario(i)
                    st = dataclasses.replace(base, **sc['settings'])
                    roots = {s: Path(tmp) / f"{i}_{s}" for s in ('py', 'cpp')}
                    for s, root in roots.items():
                        paths = S.TradePaths(root)
                        paths.create('paper')
                        self.place_files(root, sc['files'], paths)
                        if sc['kill']:
                            (paths.root / 'KILL_NEWS_paper').write_text(json.dumps({'reason': 'by hand', 'time': '2026-10-01T09:00:00'}))
                    want = self.run_python(roots['py'], st, sc)
                    got = self.run_cpp(roots['cpp'], st, sc)
                    n_pass += sum(1 for o in sc['ops'] if o['op'] == 'night')
                    for o, w, g in zip(sc['ops'], want, got):
                        if o['op'] == 'night':
                            tag = str(w.get('result') or w.get('error') or '')[:24]
                            kinds[tag] = kinds.get(tag, 0) + 1
                        if w != g:
                            bad.append({'trial': i, 'op': o, 'py': w, 'cpp': g})
                            break
                    for f in (roots['py'] / 'trading').rglob('night/*.jsonl'):
                        for line in f.read_text().splitlines():
                            try:
                                ev = json.loads(line).get('event')
                            except ValueError:
                                continue
                            events[ev] = events.get(ev, 0) + 1
                    fp, fc = files_of(roots['py']), files_of(roots['cpp'])
                    for name in sorted(set(fp) | set(fc)):
                        if name.endswith('events.jsonl') or 'market.json' in name or name.endswith('.lock'):
                            continue
                        if fp.get(name) != fc.get(name):
                            a, b = (fp.get(name) or b'').decode('utf-8', 'replace'), (fc.get(name) or b'').decode('utf-8', 'replace')
                            k = next((j for j, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
                            bad.append({'trial': i, 'file': name, 'py': a[max(0, k - 300):k + 300], 'cpp': b[max(0, k - 300):k + 300]})
        finally:
            for m, k, v in old:
                setattr(m, k, v)
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        top = dict(sorted(kinds.items(), key=lambda kv: -kv[1])[:10])
        print(f"\nnight trader parity: {TRIALS} nights, {n_pass} passes, {len(bad)} differences; {top}; ledger events {events}", file=sys.stderr)
        self.assertEqual(len(bad), 0, json.dumps(bad[:2], default=str)[:6000])

    def env_for(self, root: Path) -> dict:
        env = dict(os.environ)
        env.update({'OSA_DATA': str(root), 'OSAdata': str(root), 'OSAvar': str(root / 'var'), 'OSA_CORE': 'main', 'TZ': 'America/New_York'})
        env.pop('OSA_CORE_MAIN_DATA', None)
        env.pop('OSA_TRADING_DISABLED', None)
        return env

    def run_python(self, root: Path, st, sc) -> list:
        os.environ.update(self.env_for(root))
        os.environ.pop('OSA_CORE_MAIN_DATA', None)
        os.environ.pop('OSA_TRADING_DISABLED', None)
        mtf_matrix._MEMO.clear()
        paths = S.TradePaths(root)
        broker = FakeNightBroker(paths.mode_dir('paper') / 'night_state.json', root / 'market.json')
        out = []
        for o in sc['ops']:
            try:
                if o['op'] == 'market':
                    (root / 'market.json').write_text(json.dumps(o['market']))
                    out.append({'ok': True, 'result': None})
                elif o['op'] == 'update_prices':
                    broker.update_prices(o['prices'], datetime.datetime.fromisoformat(o['now']))
                    out.append({'ok': True, 'result': None})
                else:
                    now = datetime.datetime.fromisoformat(o['now'])
                    kill = risk.KillSwitch(paths.mode_kill_file('paper'), env={}, also=[paths.kill_file])
                    nt = night.NightTrader('paper', st, paths, broker, root / 'plan.csv', holidays=sc['holidays'], clock=lambda now=now: now,
                                           kill=kill, sleep=lambda s: None, alert=lambda m, s, t: None)
                    nt.tox_checker = tox_flags.Checker(root / 'news', sources={})
                    out.append({'ok': True, 'result': nt.night_cycle()})
            except Exception as error:      # noqa: BLE001
                out.append({'ok': False, 'error': f"RAISED {type(error).__name__}: {error}"})
        return out

    def run_cpp(self, root: Path, st, sc) -> list:
        paths = S.TradePaths(root)
        argv = [sys.executable, '-m', 'tests.fake_night_broker', '--state', str(paths.mode_dir('paper') / 'night_state.json'),
                '--market', str(root / 'market.json')]
        req = {'fn': 'night.run', 'args': jsonable({
            'mode': 'paper', 'settings': dataclasses.asdict(st), 'data_dir': str(root), 'plan_file': str(root / 'plan.csv'),
            'bridge': {'argv': argv, 'pythonpath': str(HERE.parent), 'timeout': 60}, 'market_file': str(root / 'market.json'),
            'holidays': sc['holidays'], 'ops': sc['ops']})}
        r = subprocess.run([str(BIN)], input=json.dumps(req, allow_nan=True) + '\n', capture_output=True, text=True, timeout=1800,
                           env=self.env_for(root))
        if r.returncode != 0:
            raise AssertionError(f"osa_trader_rules exited {r.returncode}: {r.stderr[-800:]}")
        g = json.loads(r.stdout.splitlines()[0])
        if not g.get('ok'):
            raise AssertionError(f"night.run failed: {g}")
        return [x if x.get('ok') else {'ok': False, 'error': x.get('error')} for x in g['result']]


if __name__ == '__main__':
    unittest.main()
