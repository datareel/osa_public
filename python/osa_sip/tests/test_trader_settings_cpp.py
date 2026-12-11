# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Parity of the trade settings in C++ (cpp/osa_trader/settings.h, settings_defaults.h; cpp/bin/osa_trader_rules) with
the Python ones (osa_sip/broker/settings.py), which stay the development version and the reference:
python3 -m unittest tests.test_trader_settings_cpp (from python/osa_sip).

  defaults   settings_defaults.h is current (cpp/osa_trader/gen_settings_defaults.py writes it) and reads back as
             dataclasses.asdict(TradeSettings())
  load       random settings files (good values, every check's bad values, unknown / secret / live_ keys, broken
             JSON, other types) through load_for_mode for every mode, the shared file and the mode's own: the same
             settings, or the same TradeConfigError text; live_settings / live_rules; the folder layout
Real files: this node's trade_settings*.json and every dev core's (read only) go through load_for_mode too.
"""

from __future__ import annotations

import dataclasses
import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# the C++ twin and its generators are osa_prod's (OSA_PROD_REPO, default ~/git/osa_prod); the generators read this checkout
PROD_TRADER = Path(os.environ.get('OSA_PROD_REPO', Path.home() / 'git' / 'osa_prod')) / 'cpp' / 'osa_trader'
os.environ.setdefault('OSA_PUBLIC_REPO', str(HERE.parents[2]))
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent.parent))
sys.path.insert(0, str(PROD_TRADER))

from osa_sip.broker import settings as S  # noqa: E402
from tests.test_trader_plan_rules_cpp import BIN, jsonable, run_cpp  # noqa: E402
from tests.test_trader_risk_cpp import canon  # noqa: E402
import gen_settings_defaults  # noqa: E402

DATA = Path(os.environ.get('OSA_DATA') or Path.home() / 'osa_data')

BAD = {
    'live_night_exit': ['later', None], 'night_min_settled_cash': [-1, True, '5'], 'pre_buy_mode': ['x'],
    'resting_recheck_mode': ['soft'], 'regular_entry_ttl_away_pct': [-0.5, 'a'], 'regular_entry_ttl_hard_min': [1.5, -2, False],
    'vwap_ext_block_mode': ['none'], 'bot_toolkit': ['on'], 'similar_setups': ['on'], 'similar_days': [0, 61, 2.0],
    'cone_mode': ['maybe'], 'cone_skip_rule': ['x'], 'cone_t1_band': ['q95'], 'cone_skip_p_t1': [1.5, True], 'cone_horizon_min': [-1],
    'list_runner_pre_vwap': ['maybe', None, 1], 'explosive_runner': ['yes'], 'explosive_stop_mode': ['mid'], 'runner_size_cap': [True],
    'align_bypass': ['x'], 'low_bounce_target': ['pct'], 'low_bounce': ['x'], 'tier_sizing': ['x'],
    'price_tier_exempt': ['gainer, bogus', ',news', 'etf,'], 'price_tier_sessions': ['post'], 'big_gainer_exit': ['x'],
    'exit_trail': ['x'], 'trail_closes': [0, 1.0], 'trail_activate_r': [-1, 'x'], 'breakeven_at_r': [None],
    'regular_entry_not_before': ['9:45', '16:30', '09:29', None], 'big_day_gain_pct': [-3],
    'regular_entry_not_before_exempt': ['candle,bogus', 'plan_limit, candle'], 'entry_types_off': ['zz'],
    'entry_discipline': [' ON ', 'x'], 'entry_vwap_chase': ['Shadow', 1], 'entry_ext_max_toxicity': [101, -1],
    'entry_vwap_band_pct': [6], 'entry_vwap_hold_bars': [0, 21, 2.0], 'entry_vwap_pattern_bars': [121],
    'max_positions_per_theme': [-1, 1.5], 'missed_entry': ['skip'], 'explosive_skip': [['step2', 'bogus'], 'step2', ['DIRECTION ']],
    'explosive_sessions': [['pre', 'night'], 'pre', {'post': 1}], 'pre_buy_profiles': [[], {'bogus': {}}, {'plan_limit': []},
                                                                                    {'plan_limit': {'x': 1}},
                                                                                    {'candle': {'enabled': ['align', 'zz']}},
                                                                                    {'candle': {'weights': {'align': 'x'}}},
                                                                                    {'candle': {'threshold': True}},
                                                                                    {'night': {'switches': {'sub1': {'off': ['align']}}}},
                                                                                    {'night': {'switches': {'sub2': {}}}},
                                                                                    {'short': {'exits': []}}],
    'personal_quota_schedule': [{'10:00': 3, '09:00': 1}, [], {'10:00': -1}], 'personal_quota_force_until': ['16:00', '9:45'],
    'news_night_last_entry': ['04:00', '3:00'], 'news_night_flatten': ['23:00'], 'api': ['robinhood', 'alpaca'],
    'symbol_denylist': [' abc ', ['x', ' y'], {'k': 1}, 5], 'news_only_sessions': ['pre', ['PRE', 'night', ' post'], 7],
    'virtual_hard_to_borrow': [['abc']],
}


def a_file(r: random.Random, own: bool) -> str | None:
    x = r.random()
    if x < 0.04:
        return None                                     # no file
    if x < 0.07:
        return r.choice(['{bad', '[1, 2]', '', '"text"'])
    d = {}
    base = dataclasses.asdict(S.TradeSettings())
    for k in r.sample(sorted(base), r.randint(0, 12)):
        v = base[k]
        if isinstance(v, bool):
            d[k] = not v
        elif isinstance(v, (int, float)):
            d[k] = type(v)(v * r.choice([0, 1, 2]) if not isinstance(v, bool) else v)
        else:
            d[k] = v
    for _ in range(r.choice([0, 0, 1, 2])):
        k = r.choice(sorted(BAD))
        d[k] = r.choice(BAD[k])
    if r.random() < 0.08:
        d['bogus_setting'] = 1
    if r.random() < 0.04:
        d[r.choice(['api_key', 'Webull_Secret', 'token_dir'])] = 'x'
    if r.random() < 0.1:
        d[r.choice(['live_position_dollars', 'live_night', 'live_max_positions'])] = 50
    if r.random() < 0.1:
        d['etf_unnamed_refuse'] = False
    return json.dumps(d, allow_nan=True, indent=r.choice([None, 1]))


def py_load(fn):
    try:
        return {'settings': jsonable(dataclasses.asdict(fn()))}
    except S.TradeConfigError as e:
        return {'config_error': str(e)}
    except Exception as e:      # noqa: BLE001 - a TypeError of a bad value: the C++ loader raises too
        return {'error': repr(e)}


class SettingsParity(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        if not os.access(BIN, os.X_OK):
            raise AssertionError(f"{BIN} is not built: cmake --build cpp/build --target osa_trader_rules")

    def test_defaults_current(self):
        have = (PROD_TRADER / 'settings_defaults.h').read_text()
        self.assertEqual(have, gen_settings_defaults.text(), 'settings_defaults.h is out of date: run cpp/osa_trader/gen_settings_defaults.py')
        got = run_cpp([('settings.defaults', {})])[0]
        self.assertTrue(got['ok'])
        self.assertEqual(canon(jsonable(dataclasses.asdict(S.TradeSettings()))), canon(got['result']))

    def test_load(self):
        n = mism = 0
        rep, kinds = [], {}
        with tempfile.TemporaryDirectory() as tmp:
            cs, want = [], []
            for trial in range(2500):
                r = random.Random(trial)
                data = Path(tmp) / f'd{trial}'
                api = r.choice(['webull', 'webull', 'alpaca'])
                tp = S.TradePaths(data, api)
                tp.own.mkdir(parents=True, exist_ok=True)
                shared, own_p, own_l = a_file(r, False), a_file(r, True), a_file(r, True)
                for f, txt in ((tp.settings_file, shared), (tp.mode_settings_file('paper'), own_p if r.random() < 0.5 else None),
                               (tp.mode_settings_file('live'), own_l if r.random() < 0.5 else None)):
                    if txt is not None:
                        f.write_text(txt)
                for mode in ('paper', 'live', 'dry_run', 'virtual'):
                    want.append(py_load(lambda tp=tp, mode=mode: S.TradeSettings.load_for_mode(tp, mode)))
                    cs.append(('settings.load_for_mode', {'data_dir': str(data), 'api': api, 'mode': mode}))
                if trial % 10 == 0:
                    s = S.TradeSettings()
                    for k, v in (('min_price', r.choice([0.5, 2.0, 1])), ('live_position_dollars', r.choice([100, 75.5])),
                                 ('live_max_positions', r.choice([5, 2])), ('max_total_exposure', r.choice([1000.0, 50, 300])),
                                 ('live_night', r.random() < 0.5), ('live_night_exit', r.choice(['carry', 'flatten_by_0355'])),
                                 ('explosive_runner', r.choice(['off', 'on'])), ('low_bounce', r.choice(['off', 'shadow']))):
                        setattr(s, k, v)
                    want.append({'live_settings': jsonable(dataclasses.asdict(s.live_settings())),
                                 'live_rules': jsonable(dataclasses.asdict(s.live_rules()))})
                    cs.append(('settings.live', {'settings': jsonable(dataclasses.asdict(s))}))
                    m = r.choice(['paper', 'live', 'dry_run'])
                    want.append({'root': str(tp.root), 'own': str(tp.own), 'settings_file': str(tp.settings_file),
                                 'mode_settings_file': str(tp.mode_settings_file(m)), 'settings_source': str(tp.settings_source(m)),
                                 'kill_file': str(tp.kill_file), 'mode_kill_file': str(tp.mode_kill_file(m)), 'lock_file': str(tp.lock_file(m)),
                                 'mode_dir': str(tp.mode_dir(m)), 'ledger_file': str(tp.mode_dir(m) / '2026-11-17.jsonl'),
                                 'night_dir': str(tp.night_dir(m)), 'night_ledger_file': str(tp.night_dir(m) / '2026-11-17.jsonl'),
                                 'token_dir': str(tp.token_dir(m))})
                    cs.append(('settings.paths', {'data_dir': str(data), 'api': api, 'mode': m, 'day': '2026-11-17'}))
            # the real files on this node (read only)
            for root in [DATA] + sorted((DATA / 'cores').glob('*')):
                if (root / 'trading').is_dir():
                    for mode in ('paper', 'live', 'virtual'):
                        want.append(py_load(lambda root=root, mode=mode: S.TradeSettings.load_for_mode(S.TradePaths(root), mode)))
                        cs.append(('settings.load_for_mode', {'data_dir': str(root), 'mode': mode}))
            got = run_cpp(cs)
            for (fn, a), w, g in zip(cs, want, got):
                n += 1
                k = 'config_error' if 'config_error' in w else 'error' if 'error' in w else 'ok'
                kinds[k] = kinds.get(k, 0) + 1
                if 'error' in w:
                    if g['ok']:
                        mism += 1
                        rep.append(f"{fn} {a}: py raised {w['error']}, cpp={json.dumps(g)[:300]}")
                    continue
                if not g['ok'] or canon(w) != canon(g['result']):
                    mism += 1
                    if len(rep) < 8:
                        gw = g.get('result') or g
                        if 'settings' in w and isinstance(gw, dict) and 'settings' in gw:
                            diff = {x: (w['settings'].get(x), gw['settings'].get(x)) for x in set(w['settings']) | set(gw['settings'])
                                    if canon(w['settings'].get(x)) != canon(gw['settings'].get(x))}
                            rep.append(f"{fn} {a}: settings differ {json.dumps(diff)[:600]}")
                        else:
                            rep.append(f"{fn} {a}:\n  py={json.dumps(w)[:400]}\n  cpp={json.dumps(g)[:400]}")
        print(f"\nsettings parity: {n} loads, {mism} differences; {kinds}", file=sys.stderr)
        self.assertEqual(mism, 0, '\n'.join(rep))


if __name__ == '__main__':
    unittest.main()
