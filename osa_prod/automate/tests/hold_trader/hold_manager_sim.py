# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The Python side of hold_manager_sim_test (cpp/osa_hold/tests/hold_manager_sim_test.cpp): osa_public's hold manager
(python/osa_hold/osa_hold/manager.py) on the same script of ticks, fake clock and fake children, the same lines.
  PYTHONPATH=<osa_public>/python/osa_hold:<osa_public>/python/osa_sip python3 hold_manager_sim.py SCRIPT.json DIR"""
import datetime
import json
import logging
import os
import sys
import time


def main(script, d):
    os.environ.update(TZ='America/New_York', OSA_DATA=d, OSAdata=d, OSAvar=os.path.join(d, 'var'),
                      OSAetc=os.path.join(d, 'etc'), OSAlogs=os.path.join(d, 'logs'), OSA_UPLOAD='1')
    for k in ('OSA_MARKET_CLOSED', 'OSA_HOLD_MANAGER_CONFIG'):
        os.environ.pop(k, None)
    time.tzset()
    logging.disable(logging.CRITICAL)
    from osa_hold import manager as M
    from osa_sip import manager as sipm
    sc = json.loads(open(script).read())
    model = sc['model']
    for rel, doc in sc['files'].items():
        path = os.path.join(d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            json.dump(doc, f)
    cfg = os.path.join(d, 'etc', 'osa_hold_manager', f'{model}.json')
    os.makedirs(os.path.dirname(cfg), exist_ok=True)
    with open(cfg, 'w') as f:
        json.dump(dict(sc['config'], gate=''), f)

    def ts(s):
        return time.mktime(datetime.datetime.strptime(s, '%Y-%m-%d %H:%M:%S').timetuple())
    now = [ts(sc['steps'][0]['at'])]
    lock = [False]
    started = []

    class Proc:
        n = 1000

        def __init__(self):
            Proc.n += 1
            self.pid, self.rc = Proc.n, None

        def poll(self):
            return self.rc

        def send_signal(self, sig):
            pass

    def launcher(argv, out, env):
        p = Proc()
        started.append((argv, p))
        return p
    files = sipm.Files(os.path.join(d, 'var', 'osa_hold_manager', model))
    m = M.HoldManager(files, model, cfg, repo='/repo', clock=lambda: now[0], launcher=launcher,
                      sip_lock=lambda: lock[0])
    assert m.acquire()
    seen = 0
    for st in sc['steps']:
        now[0] = ts(st['at'])
        if 'lock' in st:
            lock[0] = st['lock']
        for which, rc in (st.get('finish') or {}).items():
            c = m.child if which == 'child' else m.light
            if c:
                c['proc'].rc = rc
        m.tick(now[0])
        line = st['at'][11:] + ' |'
        for argv, _ in started[seen:]:
            line += ' start ' + ' '.join(argv) + ' |'
        seen = len(started)
        state = json.loads(open(files.state).read())

        def kind(v):
            return f"{v['kind']}@{v['core']}" if isinstance(v, dict) else '-'
        line += (f" child {kind(state.get('child'))} light {kind(state.get('light'))} queue "
                 f"{json.dumps(state.get('agent_queue', []))} | {m.reason}")
        print(line)
    for h in sipm.read_history(files.history, 500):
        print(f"history {h['kind']} {h['at']} {h['core']} {h['result']} {h['why']}")


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
