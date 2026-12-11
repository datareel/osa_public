#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A stand-in for cpp/bin/osa_news_hot worker (the news manager's hot list worker, JSON lines on stdin / stdout) for
run_osa_news_hang_tests.sh: every op answers ok with nothing in it; FAKE_HOT_INIT_SLEEP=<sec> makes the init answer
that late (a worker busy reading a big hot list on a loaded box)."""
import json
import os
import sys
import time

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    op = json.loads(line).get('op')
    ans = {'ok': True, 'log': []}
    if op == 'init':
        time.sleep(float(os.environ.get('FAKE_HOT_INIT_SLEEP') or 0))
        ans['pid'] = os.getpid()
    elif op == 'watch':
        ans.update(watch={}, named={})
    sys.stdout.write(json.dumps(ans) + '\n')
    sys.stdout.flush()
    if op == 'quit':
        break
