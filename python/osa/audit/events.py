# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""events: the ONE audit path. Every auditable event (an order, a fill, a stop, a manual order, a config change, a
promotion, the live switch, the breaker, the kill switch, an AI decision, an AI memory version, and the hooks for
readiness, the feeds owner and the takeover) is one AuditEvent handed to the one installed sink through emit().

Rules:
  * emit() never raises and never stops trading: a sink that cannot write raises one alert and the caller goes on.
  * No sink installed (tests, replays, read-only commands): emit() does nothing.
  * quiet(): while one is open nothing is emitted (a restart replays a day it already traded). The trading code's
    own quiet (osa.trading.audit_hooks.quiet) counts too.
  * actor_scope(): events emitted inside it carry that actor (the owner's manual orders go through the same session
    as the model's: the scope says who asked).

The trading code calls osa.trading.audit_hooks; install() / install_default() connect those hooks to this module, so
the call sites stay one line each."""
import contextlib
import threading
import time as _time

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import dollars
from osa.trading import audit_hooks

# who caused the event
MANAGER = "manager"
OWNER_MANUAL = "owner-manual"
AI = "ai"
SYSTEM = "system"

ORDER_PLACED = "order_placed"
FILL = "fill"
CANCEL = "cancel"
STOP_PLACED = "stop_placed"
STOP_MOVED = "stop_moved"
STOP_FAILED = "stop_failed"
MANUAL_TRADE = "manual_trade"
MANUAL_SELL = "manual_sell"
CONFIG_APPLIED = "config_applied"
CONFIG_REFUSED = "config_refused"
PROMOTE = "promote"
DEMOTE = "demote"
LIVE_SWITCH = "live_switch"
BREAKER_TRIP = "breaker_trip"
BREAKER_RESET = "breaker_reset"
HALT = "halt"
RESUME = "resume"
AI_DECISION = "ai_decision"
AI_MEMORY_SAVED = "ai_memory_saved"
AI_MEMORY_ROLLBACK = "ai_memory_rollback"
READINESS_PASS = "readiness_pass"
READINESS_FAIL = "readiness_fail"
FEEDS_OWNER_SWITCH = "feeds_owner_switch"
TAKEOVER_STEP = "takeover_step"
AUDIT_ANCHOR = "audit_anchor"
AUTO_PAUSE_CLEARED = "auto_pause_cleared"
FEED_CHANGE = "feed_change"   # a provider enabled / disabled in etc/feeds.json (osa feeds)
READINESS_RELEASE = "readiness_release"   # A156: osa ready release (owner-manual)
DAY_SEAL = "day_seal"   # written by the default sink itself

EVENT_TYPES = (ORDER_PLACED, FILL, CANCEL, STOP_PLACED, STOP_MOVED, MANUAL_TRADE, MANUAL_SELL, CONFIG_APPLIED,
               CONFIG_REFUSED, PROMOTE, DEMOTE, LIVE_SWITCH, BREAKER_TRIP, BREAKER_RESET, HALT, RESUME, AI_DECISION,
               AI_MEMORY_SAVED, AI_MEMORY_ROLLBACK, READINESS_PASS, READINESS_FAIL, FEEDS_OWNER_SWITCH, TAKEOVER_STEP,
               AUDIT_ANCHOR, AUTO_PAUSE_CLEARED, STOP_FAILED, FEED_CHANGE, READINESS_RELEASE)


def event_types():
    return list(EVENT_TYPES)


def known_type(t):
    return t in EVENT_TYPES


class AuditEvent:
    def __init__(self, type="", epoch=0, time="", core="", actor="", payload=None):
        self.type = type
        self.epoch = epoch      # UTC seconds; 0: the sink's clock
        self.time = time        # US Eastern ISO ("" = filled from epoch)
        self.core = core
        self.actor = actor
        self.payload = {} if payload is None else payload


class AuditSink:
    """The one interface: emit(e) must not raise; tick(now) closes what is due."""

    def emit(self, e):
        raise NotImplementedError

    def tick(self, now):
        pass


_mu = threading.Lock()
_sink = None
_state_dir = ""
_seen = {}
_local = threading.local()


def _tl():
    if not hasattr(_local, "quiet"):
        _local.quiet = 0
        _local.actor = ""
        _local.core = ""
    return _local


def _hook(kind, f):
    """The trading code's hooks (osa.trading.audit_hooks) in this module's words."""
    if kind == "journal":
        journal_event(f["core"], f["ai"], f["record"], f["now"])
    elif kind == "stop":
        stop(f["core"], f["ai"], f["moved"], f["id"], f["symbol"], f["side"], f["stop"], f["qty"], f["why"], f["now"])
    elif kind == "stop_failed":
        stop_failed(f["core"], f["ai"], f["symbol"], f["side"], f["stop"], f["qty"], f["reason"], f["now"],
                    f.get("how") or "closed at the market")
    elif kind == "manual":
        manual(f["core"], f["request"], f["status"], f["reason"], f["now"])
    elif kind == "ai_decision":
        ai_decision(f["core"], f["ok"], f["fresh"], f["decision"], f["cost_usd"], f["error"], f["now"])
    elif kind == "ai_memory_version":
        ai_memory_version(f["core"], f["id"], f["source"], f["of"], f["now"])
    elif kind == "config_change":
        config_change(f["core"], f["action"], f["detail"], f["changes"], f["now"])
    elif kind == "config_pending_applied":
        config_pending_applied(f["core"], f["changes"], f["detail"], f["now"])
    elif kind == "auto_pause_cleared":
        auto_pause_cleared(f["core"], f["detail"], f["now"])


def install(sink):
    """The process's sink (None: none, emit does nothing). Connects the trading code's hooks while one is set."""
    global _sink, _state_dir, _seen
    with _mu:
        _sink = sink
        _state_dir = ""
        _seen = {}
    if sink is not None and _hook not in audit_hooks.listeners:
        audit_hooks.listeners.append(_hook)
    if sink is None and _hook in audit_hooks.listeners:
        audit_hooks.listeners.remove(_hook)


def installed():
    with _mu:
        return _sink


def install_default(prod_data):
    """The data root's default sink ($OSA_PUBLIC_DATA/audit, alerts to $OSA_PUBLIC_DATA/var/alerts.jsonl), installed."""
    global _state_dir
    if not prod_data:
        return
    from osa.audit.chain import ChainOptions, JsonlChainSink
    o = ChainOptions(prod_data + "/audit", prod_data + "/var/alerts.jsonl")
    install(JsonlChainSink(o))
    with _mu:
        _state_dir = o.dir


def is_quiet():
    return _tl().quiet > 0 or audit_hooks._quiet > 0


@contextlib.contextmanager
def quiet():
    t = _tl()
    t.quiet += 1
    try:
        yield
    finally:
        t.quiet -= 1


@contextlib.contextmanager
def actor_scope(actor, core=""):
    t = _tl()
    prev = (t.actor, t.core)
    t.actor = actor
    if core:
        t.core = core
    try:
        yield
    finally:
        t.actor, t.core = prev


def scope_actor():
    return _tl().actor


def scope_core():
    return _tl().core


def emit(e):
    """The one call. Fills time / epoch / actor and hands the event to the sink; never raises."""
    try:
        if is_quiet():
            return
        s = installed()
        if s is None:
            return
        if not e.epoch:
            e.epoch = int(_time.time())
        if not e.time:
            e.time = cal.et_iso(e.epoch)
        if not e.actor:
            e.actor = SYSTEM
        if not isinstance(e.payload, dict):
            e.payload = {"value": e.payload}
        s.emit(e)
    except Exception:   # never into the trading path
        pass


def tick(now):
    try:
        if is_quiet():
            return
        s = installed()
        if s is not None:
            s.tick(now)
    except Exception:
        pass


def _ev(type_, core, actor, payload, now):
    emit(AuditEvent(type_, now, "", core, actor, payload))


def _flow_actor(ai_core):
    a = _tl().actor
    return a if a else (AI if ai_core else MANAGER)


_JOURNAL = {"order": ORDER_PLACED, "fill": FILL, "cancel": CANCEL, "stop_level": STOP_MOVED}


def journal_event(core, ai_core, rec, now):
    """A session or hold book journal record: order, fill, cancel and the hold stop_level are audit events; every
    other record type is not. core "" = the actor scope's core."""
    try:
        if is_quiet() or installed() is None or not isinstance(rec, dict):
            return
        t = _JOURNAL.get(rec.get("type", ""))
        if t is None:
            return
        p = {k: v for k, v in rec.items() if k not in ("time", "type")}
        _ev(t, core or _tl().core, _flow_actor(ai_core), p, now)
    except Exception:
        pass


def stop(core, ai_core, moved, order_id, symbol, side, price, qty, why, now):
    if is_quiet() or installed() is None:
        return
    _ev(STOP_MOVED if moved else STOP_PLACED, core, _flow_actor(ai_core),
        {"id": order_id, "symbol": symbol, "side": side, "stop": price, "stop_dollars": dollars(price), "qty": qty,
         "why": why}, now)


def stop_failed(core, ai_core, symbol, side, price, qty, why, now, action="closed at the market"):
    if is_quiet() or installed() is None:
        return
    _ev(STOP_FAILED, core, _flow_actor(ai_core),
        {"symbol": symbol, "side": side, "stop": price, "stop_dollars": dollars(price), "qty": qty, "why": why,
         "action": action}, now)


def manual(core, request, status, reason, now):
    if is_quiet() or installed() is None:
        return
    action = request.get("action", "") if isinstance(request, dict) else ""
    _ev(MANUAL_SELL if action == "sell" else MANUAL_TRADE, core, OWNER_MANUAL,
        {"request": request, "status": status, "reason": reason}, now)


def config_change(core, action, detail, changes, now):
    _ev(CONFIG_REFUSED if action == "refused" else CONFIG_APPLIED, core, MANAGER,
        {"action": action, "detail": detail, "changes": changes, "stage": "core_host"}, now)


def config_pending_applied(core, changes, detail, now):
    _ev(CONFIG_APPLIED, core, MANAGER, {"action": "pending_applied", "detail": detail, "changes": changes,
                                        "stage": "runner"}, now)


def promote(core, record):
    t = 0
    if isinstance(record, dict) and isinstance(record.get("time"), str):
        t = cal.parse_time(record["time"]) or 0
    _ev(PROMOTE, core, OWNER_MANUAL, record, t)


def live_switch_seen(core, state, why, now=0):
    """The owner's live switch as read for a PROD core: live_switch when it differs from the last state seen (kept in
    <audit dir>/live_switch_seen.json with the default sink, else in memory)."""
    try:
        if is_quiet() or installed() is None:
            return
        with _mu:
            d = _state_dir
        res = {"from": "unknown", "changed": False}
        if not d:
            with _mu:
                res["from"] = _seen.get(core, "unknown")
                res["changed"] = _seen.get(core) != state
                _seen[core] = state
        else:
            path = d + "/live_switch_seen.json"

            def upd():
                j, _ = json_io.read_json(path)
                if not isinstance(j, dict):
                    j = {}
                res["from"] = j[core] if isinstance(j.get(core), str) else "unknown"
                if res["from"] != state:
                    res["changed"] = True
                    j[core] = state
                    json_io.atomic_write(path, json_io.dump1(j) + "\n")
            json_io.with_lock(path, upd)
        if res["changed"]:
            _ev(LIVE_SWITCH, core, SYSTEM, {"from": res["from"], "to": state, "on": state != "off", "why": why}, now)
    except Exception:
        pass


def breaker_trip(core, why, now):
    _ev(BREAKER_TRIP, core, SYSTEM, {"why": why}, now)


def halt(reason, now):
    _ev(HALT, "", OWNER_MANUAL, {"reason": reason}, now)


def resume(now):
    _ev(RESUME, "", OWNER_MANUAL, {}, now)


def ai_decision(core, ok, fresh, decision, cost_usd, error, now):
    _ev(AI_DECISION, core, AI, {"ok": ok, "fresh": fresh, "decision": decision, "cost_usd": cost_usd, "error": error},
        now)


def ai_memory_version(core, version_id, source, of, now):
    if source == "rollback":
        _ev(AI_MEMORY_ROLLBACK, core, OWNER_MANUAL, {"version": version_id, "of": of}, now)
    else:
        _ev(AI_MEMORY_SAVED, core, AI if source == "review" else OWNER_MANUAL, {"version": version_id, "source": source},
            now)


def hook_readiness(ok, detail, now):
    _ev(READINESS_PASS if ok else READINESS_FAIL, "", SYSTEM, {"detail": detail}, now)


def readiness_release(detail, now):
    """A156: osa ready release (owner-manual)"""
    _ev(READINESS_RELEASE, "", OWNER_MANUAL, {"detail": detail}, now)


def hook_feeds_owner_switch(frm, to, detail, now):
    _ev(FEEDS_OWNER_SWITCH, "", SYSTEM, {"from": frm, "to": to, "detail": detail}, now)


def feed_change(stack, name, enabled, reason, detail, now):
    """osa feeds enable|disable: detail = the entry before and after, the file, any chain left without a paid
    provider"""
    _ev(FEED_CHANGE, "", OWNER_MANUAL, {"stack": stack, "provider": name, "enabled": enabled, "reason": reason,
                                        "detail": detail}, now)


def hook_takeover_step(step, detail, now):
    _ev(TAKEOVER_STEP, "", OWNER_MANUAL, {"step": step, "detail": detail}, now)


def hook_demote(core, detail, now):
    _ev(DEMOTE, core, OWNER_MANUAL, {"detail": detail}, now)


def auto_pause_cleared(core, detail, now):
    _ev(AUTO_PAUSE_CLEARED, core, OWNER_MANUAL, {"detail": detail}, now)


def hook_breaker_reset(core, why, now):
    _ev(BREAKER_RESET, core, SYSTEM, {"why": why}, now)


def anchor_event(detail, now):
    _ev(AUDIT_ANCHOR, "", SYSTEM, detail, now)
