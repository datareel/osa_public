# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Manual orders for a virtual core. A request file <core>/manual/requests/<id>.json (schema manual_order/1, written
atomically) is taken by the manager in id order at the start of the next minute the core trades, applied through the
core's executor and the session's risk gate, journaled as a decision with source "manual", and moved to
manual/done/<id>.json with its result {status placed|done|refused|error, reason, at}.

Actions: buy (shares or dollars, a limit or none = the last price, a stop required, a target optional), short (the
same for a short sale: the stop over it, the target under it; only a core with trade.allow_short), sell (all or part of
a position the core holds, long or short, a limit or the market), cancel (the ticker's working entry orders), flatten
(every position and working entry of the core, or one ticker's, A260), levels (a held position's new stop and / or
target), and the owner's controls (A485, trading/owner_controls.py): pause / resume (session all, pre, regular or post),
block / unblock (a ticker), size (a part of the size of new entries in a ticker, or with no symbol in every stock; 1 =
full again). After a manual sell or cancel the model does not enter that ticker again today."""
import math
import os
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.cnum import is_int, is_num
from osa.core.json_io import atomic_write, dump1
from osa.broker.broker import Purpose
from osa.core.types import Dir, px, tick_round
from osa.trading import audit_hooks as audit
from osa.trading.executor import EntryPlan, ManualResult
from osa.trading.owner_controls import is_owner_control

# overflow bounds, not price rules (the engine's kPlanMaxPrice / kPlanMaxShares / kPlanMaxDollars)
PLAN_MAX_PRICE, PLAN_MAX_SHARES, PLAN_MAX_DOLLARS = 1e7, 1e7, 1e9


@dataclass
class ManualRequest:
    id: str = ""
    core: str = ""
    action: str = ""
    symbol: str = ""
    note: str = ""
    created: str = ""
    session: str = ""
    shares: int = 0
    dollars: float = 0.0
    limit: float = 0.0
    stop: float = 0.0
    target: float = 0.0
    part: float = 0.0
    created_t: int = 0


def _ticker_char(c):
    return "A" <= c <= "Z" or "0" <= c <= "9" or c in ".-"


def parse_manual_request(j):
    """(request, why): request None with why when it is not a valid manual_order/1 request (answered "error")."""
    if not isinstance(j, dict) or not isinstance(j.get("schema"), str) or j["schema"] != "manual_order/1":
        return None, "not a manual_order/1 request"
    # typed reads (A142): a text field given as null or a number is an error with its reason, never a throw
    for k in ("id", "core", "action", "symbol", "note", "created", "session"):
        if j.get(k) is not None and not isinstance(j[k], str):
            return None, k + ": must be text"
    r = ManualRequest(**{k: j.get(k) or "" for k in ("id", "core", "action", "symbol", "note", "created", "session")})
    if not r.id:
        return None, "id: missing"
    if r.action not in ("buy", "short", "sell", "flatten", "cancel", "levels") and not is_owner_control(r.action):
        return None, "action: must be buy, short, sell, flatten, cancel, levels, pause, resume, block, unblock or size"
    # A260: a flatten may name one ticker (empty: everything), a size too; a pause names none
    may_be_empty = r.action in ("flatten", "size", "pause", "resume")
    if (not may_be_empty or r.symbol) and not (r.symbol and len(r.symbol) <= 12 and all(_ticker_char(c) for c in r.symbol)):
        return None, "symbol: must be a ticker (A-Z, 0-9, . -)"
    if j.get("shares") is not None:
        if not is_int(j["shares"]) or j["shares"] < 0 or j["shares"] > PLAN_MAX_SHARES:
            return None, "shares: must be a whole number from 0 to 10,000,000"
        r.shares = j["shares"]
    for k in ("dollars", "limit", "stop", "target", "part"):
        v = j.get(k)
        if v is None:
            continue
        if not is_num(v) or not math.isfinite(v) or v < 0:
            return None, k + ": must be a number >= 0 or null"
        setattr(r, k, float(v))
    # sane maxima (A142): a huge number would overflow the price / share conversions
    if r.dollars > PLAN_MAX_DOLLARS or r.limit > PLAN_MAX_PRICE or r.stop > PLAN_MAX_PRICE or r.target > PLAN_MAX_PRICE:
        return None, "dollars or a price is over the sane maximum (dollars 1,000,000,000, a price $1,000,000)"
    if r.action in ("buy", "short"):
        if (r.shares > 0) == (r.dollars > 0):
            return None, "a " + r.action + " needs exactly one of shares or dollars"
        if r.stop <= 0:
            return None, "a " + r.action + " needs a stop"
    if r.action == "levels" and r.stop <= 0 and r.target <= 0:
        return None, "levels needs a stop or a target"
    if r.created:
        r.created_t = cal.parse_time(r.created) or 0   # US Eastern ISO without a zone
    return r, ""


def apply_manual_request(st, ctx, r, max_age_min=30):
    """Apply one request at ctx.now(); the result {status, reason, at}. An older request than max_age_min is refused
    ("stale")."""
    def out(status, reason):
        res = {"status": status, "reason": reason, "at": cal.et_iso(ctx.now())}
        rec = {"type": "manual", "source": "manual", "id": r.id, "action": r.action, "symbol": r.symbol,
               "result": status, "why": reason}
        if r.note:
            rec["note"] = r.note
        ctx.decide(rec)
        audit.manual(ctx.config().name, {"id": r.id, "action": r.action, "symbol": r.symbol, "shares": r.shares,
                                         "dollars": r.dollars, "limit": r.limit, "stop": r.stop, "target": r.target,
                                         "session": r.session, "part": r.part, "note": r.note}, status, reason, ctx.now())
        return res
    if r.created_t > 0 and ctx.now() - r.created_t > max_age_min * 60:
        return out("refused", "stale: written more than %d minutes before the core reached it" % max_age_min)
    if is_owner_control(r.action):   # A485
        ok, words = ctx.owner().apply(r.action, r.symbol, r.session, r.part)
        return out("done" if ok else "refused", words)
    ex = st.executor()
    if ex is None:
        return out("refused", "this core's model takes no manual orders")
    if r.action == "sell":
        m = ex.manual_close(ctx, r.symbol, int(r.shares), px(r.limit))
    elif r.action == "levels":
        m = ex.manual_levels(ctx, r.symbol, px(r.stop), px(r.target))
    elif r.action == "cancel":
        m = ex.manual_cancel(ctx, r.symbol)
    elif r.action == "flatten":
        # A260: a flatten that names a ticker flattens that ticker only; none: everything
        def mine(sym):
            return not r.symbol or sym == r.symbol
        syms = [k for k, v in sorted(ctx.day().positions.items()) if v.qty > 0 and mine(k)]
        syms += [k for k, v in sorted(ctx.day().shorts.items()) if v.qty > 0 and mine(k)]
        working = []
        for o in ctx.open_orders():
            if o.in_.purpose == Purpose.Entry and mine(o.in_.symbol) and o.in_.symbol not in working:
                working.append(o.in_.symbol)
        cancelled = sum(1 for w in working if ex.manual_cancel(ctx, w).status == "done")
        closed = sum(1 for s in syms if ex.manual_close(ctx, s, 0, 0).status == "placed")
        if closed == 0 and cancelled == 0:
            m = ManualResult("refused", "nothing held or working" + (" in " + r.symbol if r.symbol else ""))
        else:
            m = ManualResult("placed", "%d position(s) closing at the market, %d working entry ticker(s) cancelled%s"
                             % (closed, cancelled, " (" + r.symbol + " only)" if r.symbol else ""))
    else:
        last = ctx.last(r.symbol)
        limit = px(r.limit) if r.limit > 0 else last
        if limit <= 0:
            return out("refused", "no limit and no last price for " + r.symbol)
        p = EntryPlan(symbol=r.symbol, buy=tick_round(limit), stop=px(r.stop), t1=px(r.target) if r.target > 0 else 0,
                      source="manual")
        p.shares = r.shares if r.shares > 0 else int(px(r.dollars) // p.buy)
        if r.action == "short":
            p.side = Dir.Short
        m = ex.manual_entry(ctx, p)
    return out(m.status, m.reason)


def manual_request_files(core_dir):
    """The request files waiting for a core, in id order (temporary and hidden files skipped)."""
    d = os.path.join(core_dir, "manual", "requests")
    try:
        names = os.listdir(d)
    except OSError:
        return []
    out = []
    for n in names:
        p = os.path.join(d, n)
        if len(n) < 6 or not n.endswith(".json") or n[0] == "." or not os.path.isfile(p):
            continue
        out.append(p)
    return sorted(out)


def answer_manual_request(core_dir, file, request, result):
    """manual/done/<id>.json = the request + "result", then the request file is removed."""
    done = dict(request) if isinstance(request, dict) else {"raw": request}
    done["result"] = result
    ok, _ = atomic_write(os.path.join(core_dir, "manual", "done", os.path.basename(file)),
                         dump1(done) + "\n")
    if not ok:
        return False
    try:
        os.remove(file)
    except OSError:
        return False
    return True
