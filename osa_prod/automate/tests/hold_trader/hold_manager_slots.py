# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python side of hold_manager_slots_test (cpp/osa_hold/tests/hold_manager_slots_test.cpp): osa_public's hold
manager (python/osa_hold/osa_hold/manager.py) day slots with the hold trader off and on, the same lines.
  PYTHONPATH=<osa_public>/python/osa_hold:<osa_public>/python/osa_sip python3 hold_manager_slots.py DIR"""
import datetime
import os
import sys

from osa_hold import manager as M


def main(d):
    os.environ.update(OSA_DATA=d, OSAvar=os.path.join(d, 'var'))
    configs = ['{}', '{"trader_mode": "virtual"}', '{"trader_mode": "dry_run", "trader_stops": ["10:00"]}',
               '{"trader_mode": "paper"}', '{"trader_mode": "virtual", "trader_stops": [], "agent_points": [["entry_review", "09:15"], ["pick_review", "20:45"]]}', '{"agent_points": [["nope", "09:15"]]}', '{"trader_mode": "virtual", "trader_cycle": ["9:7x"]}']
    for model in ('tam', 'fam'):
        for n, c in enumerate(configs):
            path = os.path.join(d, f"py{n}.json")
            with open(path, 'w') as f:
                f.write(c)
            try:
                cfg = M.load_config(model, path)
            except M.ConfigError as error:
                print(f"{model} {c}: refused: {error}")
                continue
            print(f"{model} {c}: mode {cfg['trader_mode']}")
            for day in ('2026-11-23', '2026-11-27'):
                slots = M.day_slots(cfg, datetime.date.fromisoformat(day))
                print(f"  {day}:" + ''.join(f" {k}@{t}" for k, t in slots))
        for k in ('full', 'follow', 'cycle', 'stops', 'agent:entry_review'):
            print(f"{model} {k}: {M.catch_up_key(k)} {M.timeout_key(k)}")


if __name__ == '__main__':
    main(sys.argv[1])
