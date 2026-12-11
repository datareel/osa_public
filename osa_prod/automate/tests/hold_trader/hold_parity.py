# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python side of the hold trader parity: a script through osa_public's broker/hold.py (the development version)
in WORK. Run with PYTHONPATH=<osa_public>/python/osa_sip.
  python3 hold_parity.py SCRIPT.json WORK
SCRIPT: {"model", "mode": virtual | dry_run, "core", "production", "settings": {hold settings}, "plans": [plan book
plans], "bars": {SYM: [[ISO ET, o, h, l, c, v], ...]}, "steps": [{"now": ISO, "op": cycle | stops | status |
results | write_status}], "agent_files": [{"path" (under the data root), "text", "mtime" (naive local ISO)}] (a Claude_AI hold
core's canned decisions: production false and the settings' agent enabled), "events": {macro events.json}}. WORK gets the core's data root (WORK/data: trading/...) and out.jsonl (one result per step); the C++ side
is cpp/bin/osa_hold_trader script SCRIPT WORK."""
import datetime
import json
import os
import sys
import time
from pathlib import Path

from osa_sip.broker import hold
from osa_sip.broker.hold_replay import rows_frame


def main(script_path, work):
    sc = json.loads(Path(script_path).read_text())
    work = Path(work)
    model, mode = sc['model'], sc.get('mode', 'virtual')
    core, production = sc.get('core', 'main'), sc.get('production', True)
    root = work / 'data'
    # OSA_DEV_DATA: osa_public keeps a DEV core's agent files under its own data root since 12/04/2026; the case's
    # scratch root stands for it, so the Python side writes the same layout as the C++ (as run_osa_core_tests.sh)
    os.environ['OSA_DEV_DATA'] = str(root)
    (root / 'trading').mkdir(parents=True, exist_ok=True)
    (root / 'trading' / f'hold_settings_{model}.json').write_text(json.dumps(sc.get('settings') or {}))
    if sc.get('events') is not None:        # the macro events (osa_macro/hold.py reads OSA_CORE_MAIN_DATA's)
        (root / 'proc' / 'macro').mkdir(parents=True, exist_ok=True)
        (root / 'proc' / 'macro' / 'events.json').write_text(json.dumps(sc['events']))
        os.environ['OSA_CORE_MAIN_DATA'] = str(root)
    paths = hold.HoldPaths(root, model, mode, 'webull', production)
    settings = hold.HoldSettings.load(paths.settings)
    frames = {k: rows_frame(v) for k, v in (sc.get('bars') or {}).items()}
    clock = [datetime.datetime.fromisoformat(sc['steps'][0]['now'])]

    def bars_until(symbol):
        import pandas as pd
        b = frames.get(symbol)
        if b is None:
            return pd.DataFrame()
        return b.iloc[:b.index.searchsorted(clock[0])]
    plans = sc['plans']
    broker = hold.make_broker(mode, paths, settings, core, bars=bars_until, clock=lambda: clock[0])
    agent = None
    if (settings.agent or {}).get('enabled') and not production:
        from osa_sip.cores import hold_agent
        cfg = hold_agent.agent_config(settings.agent)

        def agent(now, plans_now, book):
            return hold_agent.controls(root, model, now, cfg, hold_agent.limits_for(plans_now, book))
    plans_fn = lambda: plans                                    # noqa: E731
    if (settings.agent or {}).get('own_trades') and not production:
        from osa_sip.cores import hold_agent
        own_cfg = hold_agent.agent_config(settings.agent)

        def plans_fn():         # an ai_trader hold core (11/24): its agent's own plans
            return hold_agent.own_plans(root, model, clock[0], own_cfg)
    trader = hold.HoldTrader(model, paths, settings, broker, bars=bars_until, clock=lambda: clock[0], core=core,
                             plans=plans_fn, agent=agent)
    for af in sc.get('agent_files') or []:
        path = root / af['path']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(af['text'])
        ts = time.mktime(datetime.datetime.fromisoformat(af['mtime']).timetuple())
        os.utime(path, (ts, ts))
    out = []
    for step in sc['steps']:
        clock[0] = datetime.datetime.fromisoformat(step['now'])
        trader._bars.clear()
        if hasattr(broker, '_bars'):
            broker._bars.clear()
        op = step['op']
        if op == 'cycle':
            r = trader.cycle(clock[0])
        elif op == 'stops':
            r = trader.stops(clock[0])
        elif op == 'status':
            r = trader.status()
        elif op == 'results':
            r = trader.results(now=clock[0])
        elif op == 'write_status':
            r = str(hold.write_status(trader, root, settings.owner, clock[0]))
        else:
            raise SystemExit(f"unknown op {op}")
        out.append({'op': op, 'ok': r})
    (work / 'out.jsonl').write_text(''.join(json.dumps(o, default=str) + '\n' for o in out))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
