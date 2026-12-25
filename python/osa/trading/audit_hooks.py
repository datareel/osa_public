# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The trading code's audit events (an order, a fill, a cancel; a stop placed or moved; a stop that could not be
placed). osa.audit.events.install() adds the listener that writes them to the audit trail; with no listener set
these hooks do nothing (tests set their own to see the events)."""

import contextlib

listeners = []
_quiet = 0


@contextlib.contextmanager
def quiet():
    """No events while applied again (a hold book rebuilt from its steps: they were emitted the first time)."""
    global _quiet
    _quiet += 1
    try:
        yield
    finally:
        _quiet -= 1


def _emit(kind, **fields):
    if _quiet:
        return
    for fn in list(listeners):
        fn(kind, fields)


def journal_event(core, ai, record, now):
    _emit("journal", core=core, ai=ai, record=record, now=now)


def stop(core, ai, moved, order_id, symbol, side, stop_px, qty, why, now):
    _emit("stop", core=core, ai=ai, moved=moved, id=order_id, symbol=symbol, side=side, stop=stop_px, qty=qty, why=why,
          now=now)


def stop_failed(core, ai, symbol, side, stop_px, qty, reason, now, how):
    _emit("stop_failed", core=core, ai=ai, symbol=symbol, side=side, stop=stop_px, qty=qty, reason=reason, now=now,
          how=how)


def manual(core, request, status, reason, now):
    _emit("manual", core=core, request=request, status=status, reason=reason, now=now)


def ai_decision(core, ok, fresh, decision, cost_usd, error, now):
    _emit("ai_decision", core=core, ok=ok, fresh=fresh, decision=decision, cost_usd=cost_usd, error=error, now=now)


def ai_memory_version(core, version_id, source, of, now):
    _emit("ai_memory_version", core=core, id=version_id, source=source, of=of, now=now)


def config_change(core, action, detail, changes, now):
    _emit("config_change", core=core, action=action, detail=detail, changes=changes, now=now)


def config_pending_applied(core, changes, detail, now):
    _emit("config_pending_applied", core=core, changes=changes, detail=detail, now=now)


def auto_pause_cleared(core, detail, now):
    _emit("auto_pause_cleared", core=core, detail=detail, now=now)
