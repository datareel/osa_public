# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python side of the virtual broker parity: runs a script through osa_public's broker/virtual.py (the
development version) in WORK. Run with PYTHONPATH=<osa_public>/python/osa_sip (and <osa_public>/python).
  python3 virtual_parity.py SCRIPT.json WORK
SCRIPT: {"cash", "settings": {virtual_*}, "bars": {SYM: [[naive ET iso, o, h, l, c, v], ...]}, "bars1m": {...},
"steps": [{"now": iso, "op": place|replace|cancel|update_prices|positions|short_positions|cash_balances|settled_cash|
open_order_map|order|check_lines|account_type|reopen|sip_owner, ...}], "owner": {model, core} (a hold core's account)}.
reopen opens the account again with the step's owner; sip_owner opens a fresh SIP account (WORK/sip_account.json),
then again with the step's owner. WORK gets account.json, the ledger lines and out.jsonl (one
result per step)."""
import datetime
import json
import sys
from pathlib import Path

import pandas as pd

from osa_sip.broker.base import BrokerError
from osa_sip.broker.virtual import VirtualBroker, VirtualModel


def frame(rows):
    if not rows:
        return None
    idx = pd.DatetimeIndex([pd.Timestamp(r[0]) for r in rows])
    return pd.DataFrame({'Open': [r[1] for r in rows], 'High': [r[2] for r in rows], 'Low': [r[3] for r in rows],
                         'Close': [r[4] for r in rows], 'Volume': [r[5] for r in rows]}, index=idx)


class Settings:
    def __init__(self, d):
        for k, v in d.items():
            setattr(self, k, v)


def main(script_path, work):
    script = json.loads(Path(script_path).read_text())
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    clock = {'now': datetime.datetime.fromisoformat(script['steps'][0]['now'])}
    bars = {k: frame(v) for k, v in script.get('bars', {}).items()}
    bars1m = {k: frame(v) for k, v in (script.get('bars1m') or {}).items()}
    b = VirtualBroker(work / 'account.json', script.get('cash', 100000.0), bars=lambda s: bars.get(s),
                      clock=lambda: clock['now'], model=VirtualModel.from_settings(Settings(script.get('settings', {}))),
                      ledger_dir=work, bars1m=(lambda s: bars1m.get(s)) if script.get('bars1m') is not None else None,
                      owner=script.get('owner'))
    out = []
    for step in script['steps']:
        clock['now'] = datetime.datetime.fromisoformat(step['now'])
        op = step['op']
        try:
            if op == 'place':
                r = b.place(step['orders'], step.get('combo'))
            elif op == 'replace':
                r = b.replace(step['cid'], step.get('quantity'), step.get('limit_price'), step.get('stop_price'))
            elif op == 'cancel':
                r = b.cancel(step['cid'])
            elif op == 'update_prices':
                r = b.update_prices(step['prices'])
            elif op == 'order':
                r = b.order(step['cid'])
            elif op == 'check_lines':
                r = b.check_lines('virtual')
            elif op == 'reopen':
                VirtualBroker(work / 'account.json', 1.0, clock=lambda: clock['now'], owner=step.get('owner'))
                r = 'opened'
            elif op == 'sip_owner':
                VirtualBroker(work / 'sip_account.json', 1000.0, clock=lambda: clock['now'])
                VirtualBroker(work / 'sip_account.json', 1000.0, clock=lambda: clock['now'], owner=step.get('owner'))
                r = 'opened'
            else:
                r = getattr(b, op)()
            out.append({'op': op, 'ok': r})
        except BrokerError as error:
            out.append({'op': op, 'error': str(error), 'code': error.code})
    (work / 'out.jsonl').write_text(''.join(json.dumps(o) + '\n' for o in out))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
