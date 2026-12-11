# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's persistent fast pass worker (trader manager setting fast_worker; on for paper by default).

Started by the trader manager as `osa_trader.sh fast-worker --mode MODE [--api API]` (the same wrapper, so
the same environment and broker keys as a `fast` process), it keeps the imports and the broker API client
between passes instead of starting a new Python process every 30 seconds. The manager drives it over a pipe:

    manager -> worker   one JSON line a pass:   {"id": 7}
    worker -> manager   one JSON line a reply:  {"id": 7, "rc": 0, "out": "<what the pass printed>", "cpu": 0.21}

Each pass is exactly `osa_sip_trader.py fast --mode MODE`: broker/cli.main with the same arguments, so the
trading profile, the kill switch, the trader lock and the ledger are read again from disk every pass (cycles
and flattens still run as their own processes and append to the same ledger); only the SDK client is reused
(the broker around it, with its caches and counters, is new each pass). What the pass prints goes to the
worker's stderr (the manager's log, as before) and back to the manager, which makes the same summary of it
as of a `fast` process's output. The node gate is asked by the manager before it sends a pass, as it does
before starting a command (OSA_NODE_GATED=1, as for its children).

The worker ends when its input closes (the manager stopped or died). The manager restarts it each new day,
when the repository's HEAD changes (a code update), after any pass that did not exit 0, and after a pass that
ran over its time limit (it is killed).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import time
import traceback


def run_pass(argv: list, client_cache: dict, main=None) -> tuple:
    """(rc, printed text) of one fast pass."""
    if main is None:
        from .cli import main
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            rc = main(argv, client_cache=client_cache)
        except SystemExit as error:        # argparse
            rc = error.code if isinstance(error.code, int) else 2
        except Exception as error:         # noqa: BLE001 - reported, and the manager restarts the worker
            traceback.print_exc(file=sys.stderr)
            print(f"fast worker: {type(error).__name__}: {error}")
            rc = 1
    return rc, buf.getvalue()


def serve(argv: list, stdin=None, reply_fd: int | None = None, main=None) -> int:
    """Answer pass requests until stdin closes. argv: the fast command's arguments (after 'fast')."""
    stdin = stdin or sys.stdin
    if reply_fd is None:
        # the replies keep the real stdout; anything else printed to fd 1 goes to stderr (the manager's log)
        reply_fd = os.dup(1)
        os.dup2(2, 1)
    cache: dict = {}
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            req = {}
        cpu = time.process_time()
        rc, text = run_pass(['fast'] + list(argv), cache, main)
        if text:
            sys.stderr.write(text if text.endswith('\n') else text + '\n')
            sys.stderr.flush()
        reply = {'id': req.get('id'), 'rc': rc, 'out': text[-4000:], 'cpu': round(time.process_time() - cpu, 3)}
        os.write(reply_fd, (json.dumps(reply) + '\n').encode())
    return 0


def main(argv=None) -> int:
    """osa_sip_trader.py fast-worker --mode MODE [--api API] ...: serve fast passes on stdin."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'fast-worker':
        argv = argv[1:]
    return serve(argv)
