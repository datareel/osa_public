# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The hold trader beside the TAM and FAM runs (docs/automation/osa_hold_trader.md): with no trader configured, and
with a trader configured and run on the same root, a TAM / FAM run writes exactly the files today's run writes (byte
for byte, logs aside); the trader's own files live only under trading/.

  python3 -m unittest tests.test_hold_cores        (from python/osa_tam)

Brought back from the retired open_stock hold-cores-h1 branch (its equivalence rule), fitted to today's hold cores.
"""

import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.abspath(os.path.join(HERE, '..', '..'))
for sub in ('osa_tam', 'osa_fam', 'osa_hold', 'osa_sip', os.path.join('osa_hold', 'tests')):
    if os.path.join(PY, sub) not in sys.path:
        sys.path.insert(0, os.path.join(PY, sub))

import pandas as pd  # noqa: E402

import hold_fakes as F  # noqa: E402
from osa_fam import longhold_cli  # noqa: E402
from osa_sip.broker import hold  # noqa: E402
from osa_tam import swing_cli  # noqa: E402

for _name in ('FINVIZ_AUTH_TOKEN', 'OSA_UPLOAD_KEY', 'OSA_HOLD_PARAMS', 'OSA_TAM_CORE', 'OSA_FAM_CORE'):
    os.environ.pop(_name, None)

MONDAY = datetime.date(2026, 10, 26)           # the trading day after F.NOW (Friday 10/23 17:00)


def tree(root: Path, skip=('logs', 'trading')) -> dict:
    """{relative path: bytes} of every file under root; logs/ (each run's log names its folder), the trader's own
    trading/ and its website status files (proc/admin/osa_hold_trader) left out."""
    out = {}
    for p in sorted(root.rglob('*')):
        rel = p.relative_to(root)
        if p.is_file() and rel.parts[0] not in skip and p.name != 'seed.txt' and \
                rel.parts[:3] != ('proc', 'admin', 'osa_hold_trader') and \
                rel.parts[:3] != ('var', 'osa_fam', 'fundamentals'):     # a download cache stamped with the clock
            out[str(rel)] = p.read_bytes()
    return out


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        seed = self.tmp / 'seed.txt'
        seed.write_text(' '.join(t for t in F.STOCKS if t != 'SPY'))
        import osa_hold.universe as U
        self._seed = (U.SEED_FILE, U.seed_table.__defaults__)
        U.SEED_FILE = seed
        U.seed_table.__defaults__ = (seed,)

    def tearDown(self):
        import osa_hold.universe as U
        U.SEED_FILE, U.seed_table.__defaults__ = self._seed
        shutil.rmtree(self.tmp, ignore_errors=True)

    def root(self, name):
        r = self.tmp / name
        wl = r / 'profiles' / 'openstock' / 'watchlists'
        wl.mkdir(parents=True)
        (wl / 'tech.txt').write_text('# NAME:Tech Stocks\nAAPL NVDA INTC\n')
        return r

    @staticmethod
    def run_tam(root, *args, now=F.NOW):
        return swing_cli.main(['--data-dir', str(root), '--log-level', 'ERROR', '--pool-source', 'seed', *args],
                              provider=F.HoldProvider(now=now), now=now)

    @staticmethod
    def run_fam(root, *args, now=F.NOW):
        return longhold_cli.main(['--data-dir', str(root), '--log-level', 'ERROR', '--pool-source', 'seed', *args],
                                 provider=F.HoldProvider(now=now), now=now)

    def trade(self, root, model):
        """The hold trader configured on the root and run over the model's fresh plan book (virtual): Monday's
        cycles on flat bars at each plan's entry, so it places, fills and holds."""
        (root / 'trading').mkdir(exist_ok=True)
        (root / 'trading' / f'hold_settings_{model}.json').write_text(json.dumps({'start_day': '2026-10-01'}))
        book = json.loads((root / 'screeners' / model / 'reports' / f'{model}_plans.json').read_text())
        price = {p['product']: float(p['entry_high']) for p in book['active'].values()}
        self.assertTrue(price, 'the run issued no plans to trade')
        clock = [datetime.datetime.combine(MONDAY, datetime.time(9, 35, 20))]

        def bars(symbol):
            px = price.get(symbol)
            if px is None:
                return pd.DataFrame()
            idx = pd.date_range(datetime.datetime.combine(MONDAY, datetime.time(9, 30)), periods=78, freq='5min')
            frame = pd.DataFrame({'Open': px, 'High': px * 1.002, 'Low': px * 0.998, 'Close': px, 'Volume': 1e6},
                                 index=idx)
            return frame[frame.index < clock[0]]
        for hhmm in ('09:35:20', '10:05:20', '10:35:20'):
            clock[0] = datetime.datetime.combine(MONDAY, datetime.time.fromisoformat(hhmm))
            out = io.StringIO()
            code = hold.main(['cycle', '--model', model, '--mode', 'virtual', '--data-dir', str(root)], env={},
                             bars=bars, clock=lambda: clock[0], out=out)
            self.assertEqual(code, 0, out.getvalue())
        trader_book = json.loads((root / 'trading' / 'webull' / 'virtual' / f'hold_{model}' / 'book.json').read_text())
        self.assertTrue(trader_book['positions'])
        self.assertTrue((root / 'trading' / 'webull' / f'virtual_{model}' / 'account.json').exists())

    def check_same(self, run, model):
        a, b = self.root('a'), self.root('b')
        later = F.NOW + pd.Timedelta(hours=2)
        self.assertEqual(run(a), run(b))
        self.trade(b, model)                    # the trader between the full run and the follow run
        self.assertEqual(run(a, '--follow', now=later), run(b, '--follow', now=later))
        ta, tb = tree(a), tree(b)
        self.assertTrue(ta)
        self.assertEqual(sorted(ta), sorted(tb))
        for k in ta:
            self.assertEqual(ta[k], tb[k], k)
        self.assertFalse((a / 'trading').exists())          # nothing of the trader without it
        self.assertFalse((a / 'proc' / 'admin' / 'osa_hold_trader').exists())
        self.assertTrue((b / 'proc' / 'admin' / 'osa_hold_trader' / f'{model}_main_virtual.json').exists())
        self.assertEqual(sorted(p.name for p in (b / 'trading').iterdir()), ['hold_settings_' + model + '.json',
                                                                              'webull'])

    EVENTS = {'schema_version': 1, 'events': [
        {'id': '2026-10-22/CPI', 'date': '2026-10-22', 'event': 'CPI', 'kind': 'cpi', 'time_et': '08:30',
         'group': 'CPI', 'enabled': True, 'status': 'released', 'surprise': 1, 'label': 'hot inflation',
         'surprise_basis': 'reaction'},
        {'id': '2026-10-28/FOMC', 'date': '2026-10-28', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None}]}
    FAR = {'schema_version': 1, 'events': [           # nothing within the line's 7 days of F.NOW: no line
        {'id': '2026-12-09/FOMC', 'date': '2026-12-09', 'event': 'FOMC', 'kind': 'fomc', 'time_et': '14:00',
         'group': 'FOMC', 'enabled': True, 'status': 'upcoming', 'surprise': None}]}
    LINE = 'Macro: FOMC 10/28 14:00 (in 5 days); last CPI 10/22 hot inflation (+1, reaction)'

    @staticmethod
    def without_macro(rel: str, data: bytes, line: str) -> bytes:
        """A page or levels CSV with the macro line taken out: the card paragraph, or the last Macro column (each
        must be there exactly as run.py writes it)."""
        text = data.decode('utf-8')
        if rel.endswith('.html'):
            return text.replace(f'<p class="osa-small osa-hp-macro">{line}</p>\n', '').encode('utf-8')
        cell = '"' + line.replace('"', '""') + '"' if any(c in line for c in ',"\n') else line
        lines = text.split('\n')
        assert lines[0].endswith(',Macro') and lines[-1] == '', rel
        out = [lines[0][:-len(',Macro')]]
        for x in lines[1:-1]:
            assert x.endswith(',' + cell), (rel, x)
            out.append(x[:-len(cell) - 1])
        return ('\n'.join(out) + '\n').encode('utf-8')

    def check_macro(self, run, model):
        """The macro block (osa_macro/hold.py): disabled, the files are today's byte for byte; enabled with no
        events.json, or with no event within the line's days, the pages and CSV files are today's too (only the
        summary gains its 'macro' entry, with an empty line); shadow and on, the summary gains its 'macro' entry (the
        line and the tilts) and the line goes on every card (top 10, still open, watch lists) and in a last Macro
        column of the levels CSV files (top 10, archive, watch lists, the internal twins): with those taken out the
        files are today's byte for byte."""
        a, b, c, d, e, f = (self.root(x) for x in 'abcdef')
        for r, block, events in ((b, {'enabled': False}, self.EVENTS), (c, {'enabled': True}, self.EVENTS),
                                 (d, {'enabled': True, 'mode': 'on', 'score_tilt': {'small_caps': {'hot': -5}}},
                                  self.EVENTS),
                                 (e, {'enabled': True}, None), (f, {'enabled': True}, self.FAR)):
            (r / 'trading').mkdir()
            (r / 'trading' / f'hold_settings_{model}.json').write_text(json.dumps({'macro': block}))
            if events is not None:
                (r / 'proc' / 'macro').mkdir(parents=True)
                (r / 'proc' / 'macro' / 'events.json').write_text(json.dumps(events))
        saved = os.environ.get('OSA_CORE_MAIN_DATA')
        try:
            for r in (a, b, c, d, e, f):
                os.environ['OSA_CORE_MAIN_DATA'] = str(r)
                self.assertIn(run(r), (0, 2))
        finally:
            if saved is None:
                os.environ.pop('OSA_CORE_MAIN_DATA', None)
            else:
                os.environ['OSA_CORE_MAIN_DATA'] = saved
        summary = f'screeners/{model}/reports/{model}_summary.json'
        ta, tb, tc, te, tf = (tree(r, skip=('logs', 'trading', 'proc')) for r in (a, b, c, e, f))
        self.assertEqual(ta, tb)                                  # disabled: today's files
        sa = json.loads(ta[summary])
        self.assertNotIn('macro', sa)
        for t in (te, tf):                                        # no events.json / nothing near: today's pages, CSV
            self.assertEqual(sorted(ta), sorted(t))
            for k in ta:
                if k != summary:
                    self.assertEqual(ta[k], t[k], k)
            s = json.loads(t[summary])
            self.assertEqual(s.pop('macro'), {'mode': 'shadow', 'line': '', 'tilts': {}})
            self.assertEqual(sa, s)
        self.assertEqual(sorted(ta), sorted(tc))
        sc = json.loads(tc[summary])
        self.assertEqual(sc['macro']['line'], self.LINE)
        self.assertEqual(sc.pop('macro')['mode'], 'shadow')
        self.assertEqual(sa, sc)
        changed = sorted(k for k in ta if k != summary and ta[k] != tc[k])
        for k in changed:                                         # shadow: the line added, nothing else
            self.assertEqual(self.without_macro(k, tc[k], self.LINE), ta[k], k)
        top = f'screeners/{model}/reports/{model}_top10'
        wl = f'profiles/openstock/reports/{model}/tech'
        for k in (f'{top}.html', f'{top}.inc.html', f'{top}.csv', f'{wl}.html', f'{wl}.csv',
                  f'var/internal/{top}.csv'):
            self.assertIn(k, changed)
        cards = tc[f'{top}.inc.html'].decode().count('<div class="osa-card osa-dt osa-hp"')
        self.assertTrue(cards)
        self.assertEqual(tc[f'{top}.inc.html'].decode().count(f'<p class="osa-small osa-hp-macro">{self.LINE}</p>'),
                         cards)
        self.assertFalse(any('_candidates' in k or k.endswith('_public.inc.html') for k in changed), changed)
        sd = json.loads((d / summary).read_text())
        self.assertEqual(sd['macro']['mode'], 'on')
        self.assertIn(self.LINE, (d / f'{top}.html').read_text())
        self.assertTrue((d / f'{top}.csv').read_text().split('\n')[0].endswith(',Macro'))

    def test_tam_macro(self):
        self.check_macro(self.run_tam, 'tam')

    def test_fam_macro(self):
        self.check_macro(self.run_fam, 'fam')

    def test_tam_identical(self):
        self.check_same(self.run_tam, 'tam')

    def test_fam_identical(self):
        self.check_same(self.run_fam, 'fam')


if __name__ == '__main__':
    unittest.main()
