# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""What the macro rule (defaults, macro_mode on) would have changed in the paper ledgers 10/26-11/10 (copies).
Approximation: a round trip whose first buy was placed inside a blackout is removed; one placed before it and filled
inside it is removed (the working-buy cancel); one placed after the blackout in the same session is scaled by the
size factor (P&L x 0.5). Exits unchanged (macro_stop_mode hold)."""
import os
import datetime as dt
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'osa_sip'))
from osa_sip.broker import report  # noqa: E402
from osa_sip.broker.ledger import Ledger  # noqa: E402
from osa_sip.broker.settings import TradeSettings  # noqa: E402
from osa_sip.broker import macro_gate as mg  # noqa: E402
from osa_macro import calendar_db as cdb  # noqa: E402

HERE = Path(os.environ.get('MACRO_STUDY_DIR', '.')).resolve()
CAL = json.loads(cdb.TEMPLATE.read_text())


def session(t):
    m = t.hour * 60 + t.minute
    return 'pre' if m < 570 else 'regular' if m < 960 else 'post'


def run(types='true', extra=None):
    s = TradeSettings(macro_mode='on', macro_events_on=types, **(extra or {}))
    out = {'days': {}, 'base': 0.0, 'new': 0.0, 'blocked': [], 'resized': [], 'cancelled': []}
    for p in sorted((HERE / 'ledgers').glob('*.jsonl')):
        day = dt.date.fromisoformat(p.stem)
        led = Ledger(p)
        rows, _ = report.day_trades(day, led)
        st = led.state()
        first_fill = {}
        for r in led.records:
            if r.get('event') == 'status' and (r.get('filled_qty') or 0) > 0 and r.get('client_order_id'):
                first_fill.setdefault(r['client_order_id'], r.get('time'))
        m = mg.MacroDay(s, day, CAL, {})
        b = n = 0.0
        for row in rows:
            net = float(row.get('Net') or 0)
            tk = row['Ticker']
            buys = [(o.get('placed_at'), first_fill.get(c)) for c, o in st.orders.items()
                    if o.get('ticker') == tk and o.get('side') == 'BUY' and (o.get('filled_qty') or 0) > 0]
            buys = [(dt.datetime.fromisoformat(str(a)[:19]), dt.datetime.fromisoformat(str(f)[:19]) if f else None)
                    for a, f in buys if a]
            b += net
            if not buys or not m.windows:
                n += net
                continue
            placed, filled = min(buys)
            d = m.entry(placed, None, tk)
            cancelled = filled is not None and any(w.contains(filled) and placed < w.start for w in m.windows)
            if d.action == mg.BLOCK:
                out['blocked'].append((str(day), tk, placed.strftime('%H:%M'), round(net, 2)))
            elif cancelled:
                out['cancelled'].append((str(day), tk, placed.strftime('%H:%M'), round(net, 2)))
            elif d.action == mg.SIZE:
                out['resized'].append((str(day), tk, placed.strftime('%H:%M'), round(net, 2), d.factor))
                n += net * d.factor
            else:
                n += net
        out['days'][str(day)] = {'base': round(b, 2), 'new': round(n, 2),
                                 'events': [w.tag() for w in m.windows]}
        out['base'] += b
        out['new'] += n
    out['base'], out['new'] = round(out['base'], 2), round(out['new'], 2)
    return out


if __name__ == '__main__':
    res = {'cpi_fomc': run(), 'cpi_fomc_ppi_nfp': run('CPI,FOMC,PPI,NFP'),
           'cpi_fomc_day_scope': run(extra={'macro_size_scope': 'day'})}
    (HERE / 'replay_ledgers.json').write_text(json.dumps(res, indent=1, default=str))
    for k, v in res.items():
        print(k, 'base', v['base'], 'new', v['new'], 'delta', round(v['new'] - v['base'], 2))
        for d, x in v['days'].items():
            if x['events']:
                print('  ', d, x)
        print('   blocked', v['blocked'])
        print('   cancelled', v['cancelled'])
        print('   resized', v['resized'])
