# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Run progress for the SIP process manager (osa_sip/manager.py). When the manager launches a run it
sets OSA_SIP_PROGRESS_FILE, and the run reports each stage there as one small JSON object:

  {"stage": "analyze", "done": 12, "total": 60, "ticker": "AMC", "pid": 1234, "time": 1761226200.0}

Stages, in order: start, universe, gainers, analyze, bars, timing, charts, reports, (upload - written
by automate/osa_sip_screener.sh), done. Without the variable every call does nothing, so a run started
by hand or by cron is unchanged. A progress write never fails the run.
"""

import json
import os
import time

ENV = 'OSA_SIP_PROGRESS_FILE'


def report(stage, done=None, total=None, ticker=None):
    path = os.environ.get(ENV)
    if not path:
        return
    state = {'stage': stage, 'pid': os.getpid(), 'time': time.time()}
    if total is not None:
        state.update(done=done or 0, total=total)
    if ticker:
        state['ticker'] = ticker
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(state, handle)
        os.replace(tmp, path)
    except OSError:
        pass
