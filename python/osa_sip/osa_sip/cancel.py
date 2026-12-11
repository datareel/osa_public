# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Cooperative cancel for the long SIP jobs (design rule 11/03: a stop waited 300 s on osa_sip_validate.sh).

install() (osa_sip.cli does it for SIP runs, validation and session scores) turns the first SIGINT / SIGTERM into a
flag instead of an exception in the middle of whatever line runs: the run checks it at safe points - between
tickers, between stages, between the bulk download chunks of its worker threads (SIGINT never reaches those) - and
raises Cancelled there, BEFORE anything of the run is written, so a stop takes seconds and leaves no partial
outputs. A second signal interrupts at once (the old behaviour). Once a run has started writing its outputs it
finishes them (no check after that point).

A flag file works too: $OSA_CANCEL_FILE (set by a caller; osa_update.sh signals instead).
"""

import os
import signal
import threading

_EVENT = threading.Event()


class Cancelled(Exception):
    """The run was asked to stop; nothing of it was written."""


def request(*_):
    """Set the flag (a signal handler, or a test)."""
    _EVENT.set()


def clear():
    _EVENT.clear()


def requested() -> bool:
    if _EVENT.is_set():
        return True
    path = os.environ.get('OSA_CANCEL_FILE')
    return bool(path) and os.path.exists(path)


def check(where: str = '') -> None:
    """Raise Cancelled when a stop was asked for."""
    if requested():
        raise Cancelled(f"stop requested{(' (' + where + ')') if where else ''}")


def install() -> None:
    """The first SIGINT / SIGTERM sets the flag; a second one interrupts at once. Main thread only."""
    if threading.current_thread() is not threading.main_thread():
        return

    def handler(signum, frame):
        if _EVENT.is_set():
            raise KeyboardInterrupt
        request()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass
