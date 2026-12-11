#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The development side of run_osa_macro_tests.sh: the same cases as cpp/bin/osa_macro_parity, through osa_public's
python/osa_macro (calendar_db, scale, published, reaction, hold) and python/osa_sip (broker/macro_gate.py and the
Trader's _macro_* methods on a stand-in trader). One JSON line per case, byte-equal to the C++ output.

    python3 dev_macro.py DEV_REPO CASES.json WORK_DIR > out.jsonl

Each case's calendar and readings are written to WORK_DIR/<case>/ and named by OSA_MACRO_CALENDAR /
OSA_MACRO_READINGS (the C++ side does the same), so the calls that read the default files read the case's.
"""

import dataclasses
import datetime as dt
import json
import os
import sys
import types
from pathlib import Path

DEV = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(DEV / 'python' / 'osa_macro'))
sys.path.insert(0, str(DEV / 'python' / 'osa_sip'))

from osa_macro import calendar_db as cdb, hold, published, reaction, scale  # noqa: E402
from osa_sip.broker import macro_gate  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker.trader import Trader  # noqa: E402


def when(s):
    return dt.datetime.fromisoformat(s)


def reading_j(r):
    return {'event': r.event, 'kind': r.kind, 'step': r.step, 'basis': r.basis, 'confidence': r.confidence,
            'data_step': r.data_step, 'reaction_step': r.reaction_step, 'reaction_score': r.reaction_score,
            'label': r.label, 'name': r.name, 'text': r.text()}


def window_j(w):
    return {'group': w.group, 'start': w.start.isoformat(timespec='seconds'), 'end': w.end.isoformat(timespec='seconds'),
            'first': w.first.isoformat(timespec='seconds'), 'last': w.last.isoformat(timespec='seconds'), 'tag': w.tag(),
            'events': [e.id for e in w.events]}


def settings_of(over):
    return TradeSettings(**(over or {}))


class StandIn:
    """The trader's macro methods on a stand-in: the real Ledger, stand-in order actions that only write ledger lines
    (the C++ parity program's Host does the same)."""
    _macro_mode = Trader._macro_mode
    _macro = Trader._macro
    _macro_log = Trader._macro_log
    _macro_entry = Trader._macro_entry
    _macro_pass = Trader._macro_pass
    _macro_exit = Trader._macro_exit

    def __init__(self, settings, day, mode, mode_dir, ledger_path):
        self.settings, self.day, self.mode = settings, day, mode
        self.now = None
        self.extended = False
        self.entries = []
        self.paths = types.SimpleNamespace(mode_dir=lambda m: Path(mode_dir))
        self.ledger = Ledger(Path(ledger_path), clock=lambda: self.now)
        self.ledger.state = lambda: types.SimpleNamespace(open_orders=lambda ticker=None, purpose=None: list(self.entries))

    def _guard(self, ticker, fn, *args, **kw):
        fn(*args, **kw)
        return True

    def _cancel(self, o, why):
        self.ledger.append('stub_cancel', ticker=o['ticker'], client_order_id=o['client_order_id'], reason=why)

    def _market_ref(self, ticker, last, bars=None):
        return last

    def _raise_ok(self, ticker, level, market, kept, source):
        ok = market is not None and level < market
        self.ledger.append('stub_raise_ok', ticker=ticker, level=level, last=market, stop=kept, ok=ok)
        return ok

    def _stop_out(self, ticker, open_exits, last, why, stop=None, shares=None):
        self.ledger.append('stub_stop_out', ticker=ticker, last=last, why=why)

    def _replace(self, o, **change):
        self.ledger.append('stub_replace', client_order_id=o['client_order_id'], **change)
        return True


@dataclasses.dataclass
class Intent:                   # an order intent's fields the macro rule reads
    ticker: str
    quantity: int


def intent(ticker, q):
    return Intent(ticker, q)


def run_case(c, work):
    op = c['op']
    cal, rd = c.get('cal', {}), c.get('readings', {})
    if op == 'scale':
        return {'cpi': [scale.cpi_step(x[0], x[1]) for x in c['cpi']],
                'fomc': [scale.fomc_step(x[0], x[1], 5.0, 15.0, tone=x[2] if len(x) > 2 else None) for x in c['fomc']],
                'reaction': [list(scale.reaction_step(m)) for m in c['reaction']],
                'names': [scale.step_from_name(n) for n in c['names']]}
    if op == 'reading':
        return reading_j(cdb.reading(dt.date.fromisoformat(c['day']), c['event'], rd, cal))
    if op == 'windows':
        return [window_j(w) for w in cdb.windows(dt.date.fromisoformat(c['day']), c['types'], c['before'], c['after'],
                                                 {'FOMC': c['fomc_after']}, cal)]
    if op == 'for_run':
        return cdb.for_run(when(c['now']), c['types'], cal, rd)
    if op == 'run_record':
        from osa_sip import pipeline
        st = types.SimpleNamespace(macro_list_events=c['list_events'], macro_pre_score_factor=c['pre_score_factor'])
        return pipeline.macro_record(st, when(c['now']))
    if op == 'validate':
        errors, warns = cdb.validate(c['doc'])
        return {'errors': errors, 'warnings': warns,
                'events': [{'id': e.id, 'time': e.time, 'group': e.group, 'kind': e.kind, 'enabled': e.enabled}
                           for e in cdb.all_events(c['doc'])] if isinstance(c['doc'], dict) else None}
    if op == 'build':
        return published.build(when(c['now']), cal, rd, since_days=400)
    if op == 'reaction':
        return reaction.reaction_of(c['rows'], when(c['at']))
    if op == 'gate_validate':
        return [macro_gate.validate(settings_of(o), 'f: ') for o in c['cases']]
    if op in ('gate_entry', 'gate_exit'):
        md = macro_gate.MacroDay(settings_of(c['settings']), dt.date.fromisoformat(c['day']), cal, rd)
        out = {'error': md.error, 'windows': [window_j(w) for w in md.windows], 'results': []}
        for q in c['queries']:
            now = when(q['now'])
            if op == 'gate_entry':
                d = md.entry(now, q.get('row'), q.get('ticker', ''))
                w = md.cancel_due(now)
                out['results'].append({'now': q['now'], 'record': d.record(q.get('ticker', ''), q.get('mode', 'on')),
                                       'cancel': w.group if w else None})
            else:
                x = md.exit(now, float(q['cost']), q.get('stop'), q.get('last'))
                out['results'].append(list(x) if x else None)
        return out
    if op == 'trader':
        d = Path(work) / c['name']
        mode_dir = d / 'trading' / 'alpaca' / c['mode']
        ledger_path = mode_dir / f"{c['day']}.jsonl"
        t = StandIn(settings_of(c['settings']), dt.date.fromisoformat(c['day']), c['mode'], mode_dir, ledger_path)
        results = []
        for st in c['steps']:
            t.now = when(st['now'])
            t.extended = bool(st.get('extended'))
            if 'entries' in st:
                t.entries = st['entries']
            if st['call'] == 'entry':
                got, why = [intent(st['ticker'], q) for q in st['quantities']], ''
                if t._macro_mode() != 'off':        # the trader calls it only then
                    got, why = t._macro_entry(st['ticker'], st['row'], got)
                results.append([[i.quantity for i in got], why])
            elif st['call'] == 'pass':
                t._macro_pass()
                results.append(None)
            else:
                stop, sold = t._macro_exit(st['ticker'], types.SimpleNamespace(avg_cost=st['cost']), st.get('stop'),
                                           st.get('last'), st.get('open_exits', []))
                results.append([stop, sold])
        sh = macro_gate.shadow_path(mode_dir, t.day)
        return {'results': results, 'ledger': ledger_path.read_text() if ledger_path.exists() else '',
                'shadow': sh.read_text() if sh.exists() else ''}
    if op == 'hold':
        doc = c['doc']
        cfgs = []
        for m in c['configs']:
            try:
                cfgs.append(hold.config(m))
            except hold.MacroConfigError as error:
                cfgs.append(f"ERROR {error}")
        res = []
        for q in c['queries']:
            cfg = hold.config(q['manifest'])
            now = when(q['now'])
            row = q.get('row', {})
            res.append({'active': hold.active(cfg),
                        'entry': hold.entry_advice(cfg, dt.date.fromisoformat(q['buy_by']), now, row, doc),
                        'hold': hold.hold_advice(cfg, now, row, doc), 'tilt': hold.score_tilt(cfg, now, row, doc),
                        'line': hold.macro_line(now, doc), 'groups': sorted(hold.groups_of(row))})
        return {'configs': cfgs, 'queries': res}
    raise ValueError(f"unknown op {op}")


def main():
    doc = json.loads(Path(sys.argv[2]).read_text())
    work = Path(sys.argv[3])
    for c in doc['cases']:
        for k in ('cal', 'doc'):
            if isinstance(c.get(k), str) and c[k].startswith('@'):
                c[k] = doc['calendars'][c[k][1:]]
        d = work / 'files' / c['name']
        d.mkdir(parents=True, exist_ok=True)
        (d / 'cal.json').write_text(json.dumps(c.get('cal', {})))
        (d / 'readings.json').write_text(json.dumps({'schema_version': 1, 'readings': c.get('readings', {})}))
        os.environ['OSA_MACRO_CALENDAR'] = str(d / 'cal.json')
        os.environ['OSA_MACRO_READINGS'] = str(d / 'readings.json')
        try:
            out = run_case(c, work / 'py')
        except Exception as error:      # noqa: BLE001
            out = f"EXCEPTION {type(error).__name__}: {error}"
        print(json.dumps({'case': c['name'], 'out': out}))


if __name__ == '__main__':
    main()
