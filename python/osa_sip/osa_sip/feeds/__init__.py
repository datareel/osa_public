# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Profile feeds for the C++ inputs gather (cpp/osa_sip_inputs/feeds.h; docs/automation/osa_sip_run_cpp.md, "Profile
feeds"). design rule 2026-11-04: "keep yahoo in python for a fall back and allow us to hook in other python feeds to testing
and or fall back".

A feed is a script the gather runs as a child process, one call a run:

    stdin   {"role": "fallback" | "test", "symbols": [...], "missing": {sym: [field, ...]}, "now": ISO (US Eastern),
             "now_ns", "stamp", "phase", "settings": {retries, retry_wait, request_delay, ...}, "data": the OSA data
             folder, "cache_write": bool, "time_limit": seconds}
    stdout  {"rows": {sym: {field: value}}}          (the fields asked for; a field it does not have is left out)
    stderr  log lines (the gather keeps the first 20)

Keys reach a feed only through the environment the run already has (osa_keys.sh / the EPDB); nothing goes in its
argv. The registry, $OSAvar/osa_sip_run_cpp/feeds.json (no file: REGISTRY_DEFAULT):

    {"feeds": [{"name": "yahoo", "command": "python/osa_sip/osa_sip/feeds/yahoo_profile.py", "role": "fallback",
                "fields": [...], "timeout": 6, "enabled": true, "for": "missing_rows"}]}

    role      fallback: its rows fill the fields Finviz left empty (registry order, the first feed to answer wins);
              test: run and diffed against what is published (feeds_test.json, feeds_test_report.txt), never merged
    for       missing_rows (the symbols with no Finviz row: today's Yahoo rule), missing_fields (also a Finviz row with
              an empty field), all
    command   a path in the repo (or absolute); a .py runs with the run's python

serve(profile) is the stdin / stdout wrapper for a feed script: profile(request) -> {sym: {field: value}}.
"""

from __future__ import annotations

import json
import sys

PROFILE_FIELDS = ['floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'marketCap', 'longName',
                  'shortName', 'sector', 'industry', 'earningsTimestamp', 'earningsTimestampStart']

REGISTRY_DEFAULT = {'feeds': [{'name': 'yahoo', 'command': 'python/osa_sip/osa_sip/feeds/yahoo_profile.py',
                               'role': 'fallback', 'fields': PROFILE_FIELDS, 'timeout': 6, 'enabled': True,
                               'for': 'missing_rows'}]}


def jsonable(value):
    """A feed value as JSON keeps it (numpy numbers as Python ones; anything else dropped by the caller)."""
    try:
        import numpy as np
        if isinstance(value, np.integer):
            return int(value)
        if isinstance(value, np.floating):
            return float(value)
    except Exception:                   # noqa: BLE001
        pass
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return None


def serve(profile, stdin=None, stdout=None) -> int:
    """Read the request, answer {"rows": ...}. A failure answers no rows (exit 0) and says why on stderr."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    try:
        req = json.loads(stdin.read() or '{}')
    except ValueError as error:
        print(f"feed: unreadable request: {error}", file=sys.stderr)
        req = {}
    rows = {}
    try:
        got = profile(req) or {}
        for sym, row in got.items():
            clean = {k: jsonable(v) for k, v in (row or {}).items()}
            clean = {k: v for k, v in clean.items() if v is not None}
            if clean:
                rows[str(sym)] = clean
    except Exception as error:          # noqa: BLE001 - no rows; the gather goes on
        print(f"feed failed: {type(error).__name__}: {error}", file=sys.stderr)
    stdout.write(json.dumps({'rows': rows}) + '\n')
    stdout.flush()
    return 0
