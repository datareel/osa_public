# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Model "ai_trader" (the AI Trader): an AiModel decides trade_plan/1 entries from the SIP candidates; the same
executor and risk gate apply them.

The public twin makes no model call of any kind. Its models are
  RecordedModel  recorded decisions in time order (a replay: the decision written at or before now)
  StubModel      a fixed answer (tests; and every live backend a core.json may name: a stub answering no entries)
so a replay of a recorded day gives the engine's answer without an AI behind it."""
import math
import os
import re
import time
from dataclasses import dataclass, field

from osa.broker.broker import Purpose, purpose_name
from osa.calendar import market as cal
from osa.core.cnum import cround, is_num, jvalue
from osa.core.json_io import atomic_write, dumps, read_jsonl
from osa.core.types import Dir, Side, dollars, px, side_name, tick_round
from osa.settings.settings import trade_settings_json
from osa.trading import audit_hooks as audit
from osa.trading.executor import EntryPlan, Executor, Offer
from osa.trading.session import GateMode, gate_mode
from osa.trading.strategy import Strategy

from . import level2_context
from .ai_limits import ai_limit_hit, ai_limit_ok, ai_limit_why, ai_limits_on, cli_reply_limited
from .ai_memory import strict_loads
from .manual_orders import PLAN_MAX_DOLLARS, PLAN_MAX_PRICE, PLAN_MAX_SHARES
from .sip_rules import Entered, hold_minutes
from .trade_memory import TradeRecord, carried_record, entry_bucket, gap_bucket, news_flag, price_band, rvol_bucket


@dataclass
class ModelReply:
    ok: bool = False
    fresh: bool = False       # a new decision (False: nothing new since the last call)
    decision: object = None   # trade_plan/1
    cost_usd: float = 0.0
    error: str = ""
    cost_estimated: bool = False   # cost_usd is an estimate (a timed-out AI CLI call: ai.timeout_cost_usd, A143)
    limited: bool = False   # the AI login is rate limited / overloaded (ai_limits.py): the call was skipped or refused


class AiModel:
    note = ""   # what the twin says about this model (a stub standing in for a live backend)

    def __init__(self):
        self.read_paths = []

    def decide(self, prompt, context, folder, now):
        raise NotImplementedError

    def review(self, prompt, context, staging, now):
        """The daily memory review: the model may edit only notes.md and setups.json in staging. A model without a
        review (recorded replays) answers not ok, at no cost."""
        return ModelReply(error="this model has no review")

    def can_review(self):
        return False

    # A165: an asynchronous decision, so the manager's one loop never waits on a model. start() -> (started, reply):
    # True = a call is now running (poll it on later minutes); False = it finished at once (the reply: an error, a
    # gated call, or a model with no async call, which answers here through decide()). poll(now) -> (done, reply),
    # never blocks. abandon(): stop a running call (day end, the strategy replaced); no reply follows.
    def can_start(self):
        return False

    def start(self, prompt, context, folder, now):
        return False, self.decide(prompt, context, folder, now)

    def poll(self, now):
        return True, ModelReply()

    def abandon(self):
        pass

    # A181: the daily review without waiting, as start() / poll(); a model with no async review answers at once
    # through review()
    def start_review(self, prompt, context, staging, now):
        return False, self.review(prompt, context, staging, now)

    def poll_review(self, now):
        return True, ModelReply()

    def set_read_paths(self, paths):
        self.read_paths = list(paths)


class StubModel(AiModel):
    """A fixed answer, once. set_review: what its review writes to the staging folder (notes; setups "" = leave the
    staged setups.json as it is) and what it costs."""

    def __init__(self, decision):
        super().__init__()
        self.d = decision
        self.given = False
        self.rv_set = False
        self.rv_notes = self.rv_setups = ""
        self.rv_cost = 0.0
        self.reviews = 0
        self.last_review_context = None

    def decide(self, prompt, context, folder, now):
        r = ModelReply(ok=True, fresh=not self.given, decision=self.d)
        self.given = True
        return r

    def set_review(self, notes, setups_text, cost_usd=0.0):
        self.rv_notes, self.rv_setups, self.rv_cost, self.rv_set = notes, setups_text, cost_usd, True

    def can_review(self):
        return self.rv_set

    def review(self, prompt, context, staging, now):
        self.reviews += 1
        self.last_review_context = context
        if not self.rv_set:
            return ModelReply(error="the stub has no review")
        atomic_write(os.path.join(staging, "notes.md"), self.rv_notes)
        if self.rv_setups:
            atomic_write(os.path.join(staging, "setups.json"), self.rv_setups)
        return ModelReply(ok=True, cost_usd=self.rv_cost)


class RecordedModel(AiModel):
    def __init__(self, decisions):
        super().__init__()
        self.d = list(decisions)
        self.next = 0

    def decide(self, prompt, context, folder, now):
        r = ModelReply(ok=True)
        while self.next < len(self.d) and self.d[self.next].time <= now:
            r.decision = self.d[self.next].decision
            r.fresh = True
            self.next += 1
        return r


EMPTY_PLAN = {"schema": "trade_plan/1", "entries": []}
LIVE_BACKEND_NOTE = "the public twin calls no AI model: a stub answers no entries"


class GatedModel(AiModel):
    """A live / api backend behind its gates (the engine's AI CLI model's gate): while the kill switch is on (the
    engine: no AI call under HALT), or while the AI login is in its shared cooldown after a rate limit or overload
    answer (ai_limits.py, shipped off), every decide and review answers not ok with the reason, at no cost; nothing is
    asked. agent: the AI login the calls go through ("" = no cooldown); clock: the wall clock in unix seconds (the
    engine's std::time).

    The login's own answer: a reply whose decision is the AI CLI's error reply ({"is_error": true, ...}: a recorded
    answer, the twin calls no AI) is an error; when it says the login is rate limited, over its usage limit or
    overloaded the login is blocked for every core (the call is not retried) and the error says until when. A normal
    answer clears the count."""

    def __init__(self, inner, blocked, what, agent="", clock=None):
        super().__init__()
        self.inner, self.blocked, self.what, self.agent = inner, blocked, what, agent
        self.clock = clock or time.time
        self.note = inner.note

    def _gated(self):
        """None, or the not-ok reply of a call that may not start now"""
        why = self.blocked() if self.blocked else ""
        limited = False
        if not why and self.agent:
            # the shared cooldown after a rate limit / overload answer: every call of the login waits
            why = ai_limit_why(self.agent, int(self.clock()))
            limited = bool(why)
        if not why:
            return None
        return ModelReply(error=why + ": no " + self.what + " call", limited=limited)

    def _answered(self, r):
        """the login's answer: an error reply is an error; a limit answer blocks the login; a normal one clears it"""
        if r is None or not self.agent:
            return r
        raw = ""
        if isinstance(r.decision, dict) and r.decision.get("is_error") is True:   # the AI CLI's error reply
            raw = dumps(r.decision)
            r.ok, r.fresh, r.decision = False, False, None
            r.error = r.error or self.what + " answered an error"
        if raw and ai_limits_on():
            hit, reset_at, what = cli_reply_limited(raw)
            if hit:
                until = ai_limit_hit(self.agent, int(self.clock()), reset_at, what)
                r.error = r.error + ": " + what + ", no " + self.what + " call until " + cal.et_iso(until) + " ET"
                r.limited = True
                return r
        if r.ok:
            ai_limit_ok(self.agent)
        return r

    def decide(self, prompt, context, folder, now):
        g = self._gated()
        if g is not None:
            return g
        return self._answered(self.inner.decide(prompt, context, folder, now))

    def review(self, prompt, context, staging, now):
        g = self._gated()
        if g is not None:
            return g
        return self._answered(self.inner.review(prompt, context, staging, now))

    # the asynchronous calls (A165 / A181): gated when they start, the answer read when they end
    def can_start(self):
        return self.inner.can_start()

    def start(self, prompt, context, folder, now):
        g = self._gated()
        if g is not None:
            return False, g
        started, r = self.inner.start(prompt, context, folder, now)
        return started, (r if started else self._answered(r))

    def poll(self, now):
        done, r = self.inner.poll(now)
        return done, (self._answered(r) if done else r)

    def abandon(self):
        self.inner.abandon()

    def start_review(self, prompt, context, staging, now):
        g = self._gated()
        if g is not None:
            return False, g
        started, r = self.inner.start_review(prompt, context, staging, now)
        return started, (r if started else self._answered(r))

    def poll_review(self, now):
        done, r = self.inner.poll_review(now)
        return done, (self._answered(r) if done else r)

    def can_review(self):
        return self.inner.can_review()

    def set_read_paths(self, paths):
        super().set_read_paths(paths)
        self.inner.set_read_paths(paths)


def ai_halt_gate(prod_data):
    """the kill switch as a model gate: "" when off, else "kill switch on (<why>)" """
    from osa.live.switches import halt_on

    def gate():
        on, why = halt_on(prod_data)
        return "kill switch on (" + (why or "HALT") + ")" if on else ""
    return gate


def make_model(cfg, recorded, blocked=None):
    """recorded: the recorded decisions; blocked: () -> "" or why no AI call may be made now (the kill switch),
    applied to the live ("AI CLI") and api ("AI API") backends, as the engine does"""
    if cfg.ai.backend == "recorded":
        return RecordedModel(recorded)
    m = StubModel(EMPTY_PLAN)
    if cfg.ai.backend != "stub":
        m.note = LIVE_BACKEND_NOTE
        if blocked is not None:
            return GatedModel(m, blocked, *login_of(cfg.ai.backend))
    return m


def login_of(backend):
    """(what, agent) of a live / api backend: its name in the texts and its AI login for the shared cooldown
    (ai_limits.py)"""
    return ("AI API", "ai_api") if backend == "api" else ("AI CLI", "ai_cli")


# ---------------- the plan check ----------------

def ticker_ok(t):
    if not isinstance(t, str) or not t or len(t) > 10 or not ("A" <= t[0] <= "Z"):
        return False
    return all("A" <= c <= "Z" or "0" <= c <= "9" or c in ".-" for c in t)


def _given(o, k):
    return k in o and o[k] is not None


def _finite(v):
    return v == v and v not in (float("inf"), float("-inf"))


def validate_trade_plan(d):
    """"" when d is a well-formed trade_plan/1, else the first reason. A plan that fails is rejected whole."""
    if not isinstance(d, dict):
        return "not a JSON object"
    if d.get("schema") != "trade_plan/1" or not isinstance(d.get("schema"), str):
        return "schema is not trade_plan/1"
    for k in ("cancel", "exit"):
        if not _given(d, k):
            continue
        if not isinstance(d[k], list):
            return k + " is not a list"
        for t in d[k]:
            if not ticker_ok(t):
                return "%s: %s is not a ticker" % (k, dumps(t))
    if _given(d, "cancel_all") and not isinstance(d["cancel_all"], bool):
        return "cancel_all is not true / false"
    if _given(d, "side") and d["side"] not in ("long", "short", "both"):
        return "side is not long / short / both"
    if not _given(d, "entries"):
        return ""
    if not isinstance(d["entries"], list):
        return "entries is not a list"
    for i, e in enumerate(d["entries"]):
        at = "entries[%d]" % i
        if not isinstance(e, dict):
            return at + " is not an object"
        if not ticker_ok(e.get("ticker")):
            return at + ": no valid ticker"
        at += " " + e["ticker"]
        if _given(e, "side") and e["side"] not in ("long", "short"):
            return at + ": side is not long / short"
        if _given(e, "entry") and e["entry"] not in ("limit", "marketable"):
            return at + ": entry is not limit / marketable"
        marketable = _given(e, "entry") and e["entry"] == "marketable"
        for k in ("buy", "stop", "target", "shares", "dollars"):
            if not _given(e, k):
                continue
            if not is_num(e[k]) or not _finite(float(e[k])) or e[k] < 0:
                return "%s: %s is not a number >= 0" % (at, k)
            # sane maxima (A141): a huge number would overflow the price / share conversions (px, the share count)
            cap = PLAN_MAX_SHARES if k == "shares" else PLAN_MAX_DOLLARS if k == "dollars" else PLAN_MAX_PRICE
            if float(e[k]) > cap:
                return "%s: %s is over %s" % (at, k, dumps(cap))
        if not marketable and (not _given(e, "buy") or e["buy"] <= 0):
            return at + ': no buy price (or "entry": "marketable")'
        for k in ("setup", "reason"):
            if _given(e, k) and not isinstance(e[k], str):
                return "%s: %s is not text" % (at, k)
    return ""


def setup_of(e):
    """The setup a plan entry names: its "setup", else the first [tag] of its reason, else "untagged"."""
    s = e["setup"] if isinstance(e.get("setup"), str) else ""
    if not s:
        r = e["reason"] if isinstance(e.get("reason"), str) else ""
        a = r.find("[")
        b = -1 if a < 0 else r.find("]", a)
        if b >= 0 and b > a + 1 and b - a <= 60:
            s = r[a + 1:b]
    s = s.encode("utf-8", "surrogateescape")[:60].decode("utf-8", "surrogateescape") if len(s.encode(
        "utf-8", "surrogateescape")) > 60 else s
    return s or "untagged"


# ---------------- the daily memory review ----------------

@dataclass
class MemoryReviewInput:
    core: str = ""
    day: str = ""
    now: int = 0
    realized_today: float = 0.0
    proposals: int = 0          # entries / plans the AI proposed today
    cost_today: float = 0.0     # the day's AI cost before the review
    day_folder: str = ""        # the core's day folder (decisions.jsonl, journal.jsonl) for the day's context (A29)
    # A490: the day of a core without a day folder (the hold AI): its decisions, refused entries and fill records
    decisions: list = field(default_factory=list)
    refused: list = field(default_factory=list)
    fills: list = field(default_factory=list)
    again: bool = False         # A490: a second review of a day reviewed before
    holding: list = field(default_factory=list)   # A281 (H19): what the core still holds: [{symbol, side, qty, avg}]


@dataclass
class MemoryReviewResult:
    already: bool = False
    result: str = ""
    why: str = ""
    version: str = ""
    cost_usd: float = 0.0


@dataclass
class MemoryReviewJob:
    """A181: the review in two halves (begin_memory_review / end_memory_review), so the manager's loop never waits."""
    rec: dict = field(default_factory=dict)
    day: str = ""
    now: int = 0
    out: MemoryReviewResult = field(default_factory=MemoryReviewResult)
    done: bool = False


def _jget(r, k, d):
    try:
        return jvalue(r, k, d)
    except TypeError:
        return d


def _jtext(r, k, d=""):
    v = r.get(k) if isinstance(r, dict) else None
    return v if isinstance(v, str) else d


def _finish_review(mem, job, result, why):
    """the review's log record and result (A181: shared by the blocking and the asynchronous review)"""
    job.rec["result"] = result
    job.rec["why"] = why
    mem.log_review(job.rec)
    job.out.result = result
    job.out.why = why
    job.out.cost_usd = float(job.rec["cost_usd"])
    if "version" in job.rec:
        job.out.version = job.rec["version"]
    job.done = True
    return job.out


HOLDING_NOTE = ("fills_today: every fill of the day (BUY, SELL, SHORT, COVER); holding_now: the positions still open "
                "at this review (carried to the next session)")
EARLIER_REVIEW = ("This day was reviewed before, from a context that lacked some of the day's calls, fills or "
                  "positions. This context replaces that one: correct what the current notes say about the day where "
                  "it is wrong.")


def begin_memory_review(model, mem, shared, prompt, ai, inp, job):
    """A181: True = the model's review is running (poll model.poll_review() on later minutes, then
    end_memory_review() with its reply); False = done at once (job.out holds the result: already, skipped, error...)."""
    job.__init__()
    out = job.out
    day = inp.day
    job.day = day
    job.now = inp.now
    # a restart rebuilding the day: the review already ran (its cost counts again toward the cap, it is not rerun)
    through = 0
    for r in mem.reviews():
        if _jtext(r, "day") == day and inp.again:
            continue   # A490: the day's trades count as new again
        if _jtext(r, "day") == day:
            out.already = True
            out.cost_usd = _jget(r, "cost_usd", 0.0)
            out.result = _jtext(r, "result")
            job.done = True
            return False
        through = max(through, _jget(r, "through", 0))
    job.rec = {"day": day, "time": cal.et_iso(inp.now), "through": inp.now, "cost_usd": 0.0}

    def finish(result, why):
        _finish_review(mem, job, result, why)
        return False
    if not model.can_review():
        return finish("skipped", "this model has no review (a recorded or stub replay)")
    if ai.max_cost_usd_per_day > 0 and inp.cost_today >= ai.max_cost_usd_per_day:
        return finish("skipped", "max_cost_usd_per_day reached")
    fresh, today = [], []
    for t in mem.trades():
        if t.closed > through:
            fresh.append(t.to_json())
        if t.day == day:
            today.append(t.to_json())
    # A29: the review runs every trading day, also a day with no trade and no entry: the day's decisions and refused
    # entries are in its context
    today_dec, today_ref, counts, today_fills, fills = [], [], {}, [], []
    n_dec = n_ref = 0
    keep = 200   # the newest 200 of each in the context
    if inp.day_folder:
        allr = []
        for r in read_jsonl(os.path.join(inp.day_folder, "decisions.jsonl"))[0]:
            if _jget(r, "action", "") == "memory_review":
                continue
            res = _jget(r, "result", "") if isinstance(r, dict) and "result" in r else _jget(r, "action", "")
            if res:
                counts[res] = counts.get(res, 0) + 1
            allr.append(r)
        n_dec = len(allr)
        today_dec = allr[max(0, len(allr) - keep):]
        refs = []
        for r in read_jsonl(os.path.join(inp.day_folder, "journal.jsonl"))[0]:
            if _jget(r, "type", "") == "refused":
                refs.append(r)
            if _jget(r, "type", "") == "fill":
                fills.append(r)   # A281 (H19): what it bought and sold today
        n_ref = len(refs)
        today_ref = refs[max(0, len(refs) - keep):]
        today_fills = fills[max(0, len(fills) - keep):]
    else:   # A490: a hold core's calls and fills of the day, from its book's own files
        for r in inp.decisions:
            k = _jtext(r, "result")
            counts[k] = counts.get(k, 0) + 1
        n_dec = len(inp.decisions)
        n_ref = len(inp.refused)
        fills = list(inp.fills)
        today_dec = list(inp.decisions[max(0, len(inp.decisions) - keep):])
        today_ref = list(inp.refused[max(0, len(inp.refused) - keep):])
        today_fills = list(inp.fills[max(0, len(inp.fills) - keep):])
    staging, why = mem.stage()
    if not staging:
        return finish("error", why)
    cap = mem.caps()
    mc = mem.read_context(ai.memory_trades_in_context)
    rc = {"schema": "review_context/1", "core": inp.core, "day": day, "now": cal.et_iso(inp.now),
          "results": {"trades_since_last_review": fresh, "trades_today": today, "realized_today": inp.realized_today,
                      "entries_proposed_today": inp.proposals,
                      # A281 (H19): the review was told only closed trades, so a buy still held read as "never filled"
                      "fills_today": today_fills, "fills_today_total": len(fills), "holding_now": list(inp.holding),
                      "holding_note": HOLDING_NOTE},
          "today": {"decisions": today_dec, "decisions_total": n_dec, "decision_counts": counts,
                    "refused_entries": today_ref, "refused_total": n_ref,
                    "note": "the newest 200 decisions and refused entries of the day (the risk gate's refusals; a "
                            "refused or not placed AI entry is also a decision with its result and why)"},
          "memory": mc,
          "staging": {"folder": staging, "notes": os.path.join(staging, "notes.md"),
                      "setups": os.path.join(staging, "setups.json")},
          "caps": {"max_notes_bytes": cap.max_notes_bytes, "max_setups_bytes": cap.max_setups_bytes,
                   "notes_full": mc["notes_bytes"] * 10 >= cap.max_notes_bytes * 8,
                   "setups_full": mc["setups_bytes"] * 10 >= cap.max_setups_bytes * 8},
          "ai_cost_today_usd": inp.cost_today, "max_cost_usd_per_day": ai.max_cost_usd_per_day}
    if inp.again:
        rc["earlier_review"] = EARLIER_REVIEW
    if shared:
        rc["shared_memory"] = [m.read_context(0) for m in shared]
    # A181: the model's review is started, not waited on, where the model can: the manager polls it
    started, r = model.start_review(prompt, rc, staging, inp.now)
    if started:
        return True
    end_memory_review(mem, job, r)
    return False


def end_memory_review(mem, job, r):
    """The review's second half: the model's reply checked and the staged notes / setups saved as a new version."""
    day = job.day
    job.rec["cost_usd"] = float(r.cost_usd)

    def finish(result, why):
        return _finish_review(mem, job, result, why)
    if not r.ok:
        return finish("error", r.error)
    ok, notes, setups, why = mem.read_stage()
    if not ok:
        return finish("refused", why)
    cur = mem.setups()
    same = False
    try:
        nxt = None if not setups else strict_loads(setups)
        same = nxt == cur
    except ValueError:
        pass
    if notes == mem.notes() and same:
        return finish("unchanged", "the review kept the notes and setups as they were")
    ok, vid, why = mem.write_notes_version(day, notes, setups, "review", job.now)
    if not ok:
        return finish("refused", why + " (the previous version is kept)")
    job.rec["version"] = vid
    return finish("saved", "new version " + vid)


def run_memory_review(model, mem, shared, prompt, ai, inp):
    """The daily memory review, one place for every AI core (begin + wait + end). A day already in the review log is
    not run again (already, its logged cost returned) unless inp.again (A490). Otherwise it is logged with its
    result: skipped, error, refused, unchanged or saved (version = the new version)."""
    job = MemoryReviewJob()
    if not begin_memory_review(model, mem, shared, prompt, ai, inp, job):
        return job.out
    while True:
        done, r = model.poll_review(inp.now)
        if done:
            break
        time.sleep(0.2)
    return end_memory_review(mem, job, r)


@dataclass
class AiMarket:
    """A476: the whole market for a day AI core (files it may read, its own list of stocks); A472: the learning
    tables and the settings it suggests. Given by the manager on a live day only; a replay has neither.
    table() -> the context's "market_table"; screen(t, picks, why) -> ok (or (ok, why)); learning() -> dict or None;
    suggest(t, lst) -> ok (or (ok, why))."""
    folder: str = ""
    table: object = None
    screen: object = None
    learning_folder: str = ""
    learning: object = None
    suggest: object = None


def _ok(res):
    return bool(res[0]) if isinstance(res, tuple) else bool(res)


# ---------------- the AI Trader ----------------

class AiTraderStrategy(Strategy):
    def __init__(self, model, prompt, folder):
        self.model = model
        self.prompt = prompt
        self.folder = folder
        self.ex = Executor()
        self.candidates = {}
        self.last_run = 0
        self.cost = 0.0
        self.cap_noted = False
        self.mem = None
        self.shared = []
        self.review_prompt = ""
        self.reviewed = False
        self.proposals = 0
        self.entered = {}
        self.closed_seen = 0
        self.recorded = 0
        self.last_review = ""
        self.model_noted = False
        self.wake = ""            # A250b: a strong news item not yet decided on (the next decision is its)
        self.pending = False      # A165: a started model call not yet answered
        self.pending_since = 0
        self.reviewing = False    # A181: the day's review is running (started, polled each minute)
        self.review_job = MemoryReviewJob()
        self.market = AiMarket()

    def name(self):
        return "ai_trader"

    def executor(self):
        return self.ex

    def cost_today(self):
        return self.cost

    def memory(self):
        return self.mem

    def on_plan(self, ctx, row):
        self.candidates[row.symbol] = row

    def on_news_wake(self, ctx, detail):
        self.wake = detail   # A250b

    def on_list(self, ctx, rows):
        """A258: the candidates shown to the model are the list's (a row that left it is no longer one; a symbol with a
        working entry stays, so "cancel all" still reaches it); each takes the list's newest row."""
        nxt = {}
        for r in rows:
            nxt[r.symbol] = r
        for sym, r in self.candidates.items():
            if sym not in nxt and self.ex.working(sym):
                nxt[sym] = r
        self.candidates = nxt

    def on_bar(self, ctx, symbol, bar):
        self.ex.on_bar(ctx, symbol, bar)

    def on_disable(self, ctx):
        self.ex.cancel_all_entries(ctx, "core disabled")

    def waiting(self):
        """A165/A181: a model call or the review is running (this core waits; no other core does)."""
        return self.pending or self.reviewing

    def on_day_end(self, ctx):
        if self.reviewing:   # A181: a review still running at the day end is stopped and logged as an error
            self.model.abandon()
            self.reviewing = False
            r = ModelReply(error="the review was still running at the day end: stopped")
            self.review_done(ctx, end_memory_review(self.mem, self.review_job, r))
        if self.pending:     # A165: a call still running at the day end gets no answer (its plan is for a closed day)
            self.model.abandon()
            self.pending = False
            ctx.decide({"model": "ai_trader", "result": "error",
                        "why": "the model call was still running at the day end: stopped"})
        self.record_closed(ctx)

    def set_memory(self, own, shared, review_prompt):
        """The core's own memory (read in each decision's context, its closed trades recorded, reviewed once a day)
        and the memories shared with it (read only)."""
        self.mem = own
        self.shared = list(shared)
        self.review_prompt = review_prompt
        self.give_read_paths()

    def set_market(self, m):
        """A476: the market table, its folder, the AI's own list of stocks; A472: the learning tables."""
        self.market = m
        self.give_read_paths()

    def give_read_paths(self):
        read = []
        if self.mem is not None and self.mem.folder():
            read.append(self.mem.folder())
        read += [m.folder() for m in self.shared if m.folder()]
        if self.market.folder:
            read.append(self.market.folder)
        if self.market.learning_folder:
            read.append(self.market.learning_folder)
        self.model.set_read_paths(read)

    def context(self, ctx):
        """What the model decides from."""
        cands = []
        for sym in sorted(self.candidates):
            r = self.candidates[sym]
            cj = {"ticker": r.symbol, "buy": dollars(r.buy), "stop": dollars(r.stop), "t1": dollars(r.t1),
                  "t2": dollars(r.t2), "last": dollars(ctx.last(r.symbol)), "direction": r.direction,
                  "options_lean": ctx.options_lean(r.symbol).to_json()}
            # H21: the screener's read of the row (what the rules cores see), when known (NaN: left out)
            for k, v, mul in (("score", r.score, 1), ("change_pct", r.change, 100), ("rvol", r.rvol, 1),
                              ("news_points", r.catalyst, 1), ("reward_risk", r.reward_risk, 1)):
                if math.isfinite(v):
                    cj[k] = cround(v * mul * 100) / 100
            es = getattr(r, "entry_state", "")
            if es:
                cj["entry_state"] = es
            # H21: the session so far from the minute bars: volume, high, low, VWAP, the last 30 minutes' move
            day0 = cal.from_et(ctx.day_date(), 0)
            vol = pv = 0.0
            hi = lo = c30 = last = 0
            for b in ctx.market().bars(r.symbol):
                if b.t < day0 or b.t > ctx.now():
                    continue
                vol += float(b.v)
                pv += float(b.v) * dollars((b.h + b.l + b.c) // 3)
                hi = max(hi, b.h)
                lo = b.l if lo == 0 else min(lo, b.l)
                if b.t <= ctx.now() - 30 * 60:
                    c30 = b.c
                last = b.c
            if vol > 0:
                sj = {"volume": int(vol), "high": dollars(hi), "low": dollars(lo),
                      "vwap": cround(pv / vol * 10000) / 10000}
                if c30 > 0:
                    sj["move_30m_pct"] = cround((dollars(last) / dollars(c30) - 1) * 10000) / 100
                sj["above_vwap"] = dollars(last) >= pv / vol
                cj["session"] = sj
            cands.append(cj)
        pos = {}
        for k, p in ctx.day().positions.items():
            if p.qty > 0:
                pos[k] = {"shares": p.qty, "avg": dollars(p.avg())}
        for k, p in ctx.day().shorts.items():
            if p.qty > 0:
                pos[k] = {"shares": -p.qty, "avg": dollars(p.avg()), "side": "short"}
        orders = [{"ticker": o.in_.symbol, "side": side_name(o.in_.side), "purpose": purpose_name(o.in_.purpose),
                   "limit": dollars(o.in_.limit), "stop": dollars(o.in_.stop), "qty": o.in_.qty}
                  for o in ctx.open_orders()]
        d = ctx.day_date()
        c = {"schema": "context/1", "day": cal.iso(d), "now": cal.et_iso(ctx.now()),
             "phase": cal.session_name(cal.session_at(ctx.now())),
             # A492: the day's real hours, a fact for the AI (13:00 and 17:00 on an early close day)
             "hours": {"regular_open": "09:30", "regular_close": cal.hhmm(cal.close_minute(d)),
                       "day_end": cal.hhmm(cal.session_end_minute(d, cal.Session.Post)),
                       "early_close": cal.is_early_close(d)},
             "candidates": cands, "positions": pos,
             "orders": orders, "realized": dollars(ctx.day().realized), "allow_short": ctx.settings().allow_short}
        if self.market.table:
            c["market_table"] = self.market.table()   # A476
        if self.market.learning:   # A472
            lj = self.market.learning()
            if lj is not None:
                c["learning"] = lj
        if not ctx.owner().none():
            c["owner_controls"] = ctx.owner().to_json()   # A485: what the owner holds back by hand now
        # Level 2 as data (docs/level2.md "The AI cores"): the book of each candidate, position and order; no rule
        l2 = []
        for t in [x["ticker"] for x in cands] + sorted(pos) + [o["ticker"] for o in orders]:
            if t and t not in l2:
                l2.append(t)
        c["level2"] = level2_context.context_for(l2)
        if self.wake:
            c["news_now"] = self.wake   # H21 / A250b: the strong news item that woke this decision
        ai = ctx.config().ai
        if gate_mode(ctx.config()) == GateMode.AiVirtualFree:
            spendable = ctx.day().cash
            for o in ctx.open_orders():
                if o.in_.purpose == Purpose.Entry and o.in_.side == Side.Buy:
                    spendable -= o.in_.limit * o.in_.qty
            c["risk"] = {"mode": "own", "cash": dollars(ctx.day().cash), "buying_power": dollars(max(spendable, 0)),
                         "default_size_dollars": ctx.settings().max_position_dollars, "ai_cost_today_usd": self.cost,
                         "max_cost_usd_per_day": ai.max_cost_usd_per_day, "stop_required": False,
                         "entry_time_limit_min": 0,
                         "flatten": "none: positions are held until you exit them, overnight too (carried into the "
                                    "next session)"}
        else:
            c["risk"] = {"mode": "rules"}
            c["limits"] = trade_settings_json(ctx.settings())
        if self.mem is not None:
            c["memory"] = self.mem.read_context(ai.memory_trades_in_context)
            if self.shared:
                c["shared_memory"] = [m.read_context(0) for m in self.shared]
        return c

    def on_fill(self, ctx, f):
        self.ex.on_fill(ctx, f)
        # a short sale opens its round trip as a buy does
        if f.side in (Side.Buy, Side.Short) and f.symbol in self.entered:
            e = self.entered[f.symbol]
            if e.bought == 0:
                e.q.entered = f.t
            e.bought += f.qty
        self.record_closed(ctx)

    def record_closed(self, ctx):
        """New round trips -> the core's own trade records (memory only; once each by id)."""
        cl = ctx.day().closed
        while self.closed_seen < len(cl):
            c = cl[self.closed_seen]
            self.closed_seen += 1
            if self.mem is None:
                continue
            e = self.entered.get(c.symbol)
            if e is not None:
                r = TradeRecord(**vars(e.q))
            else:
                r = TradeRecord(model=self.name(), symbol=c.symbol, setup="unknown", entry_bucket="unknown",
                                price_band="unknown", gap_bucket="unknown", rvol_bucket="unknown", news="unknown")
            r.core = ctx.config().name
            r.day = cal.iso(ctx.day_date())
            r.closed = c.closed
            if (not r.regime or r.regime == "unknown") and self.day_regime():
                r.regime = self.day_regime()
            r.hold_min = hold_minutes(r.entered, c.closed)
            r.pnl = dollars(c.pnl)
            if e is not None and e.risk > 0 and e.bought > 0:
                r.r_mult = r.pnl / (e.risk * float(e.bought))
            r.source = "osa"
            ok, why = self.mem.add_trade(r)
            if ok:
                self.recorded += 1
            elif why:
                ctx.decide({"model": "ai_trader", "result": "error", "why": "memory: " + why})
            self.entered.pop(c.symbol, None)

    def carry_info(self, symbol):
        info = self.ex.carry_info(symbol)
        info = dict(info) if isinstance(info, dict) else {}
        e = self.entered.get(symbol)
        if e is not None:
            info["memory"] = {"record": e.q.to_json(), "risk": float(e.risk), "bought": e.bought}
        return info

    def on_carried_exit(self, ctx, c):
        self._take_carried_record(ctx, c)

    def _take_carried_record(self, ctx, c):
        """the entry facts kept in the carry's plan"""
        if isinstance(c.plan, dict) and isinstance(c.plan.get("memory"), dict):
            m = c.plan["memory"]
            q, why = carried_record(m.get("record"), c.from_day)   # A262: an empty day no longer drops it
            if q is not None:
                risk = m.get("risk")
                bought = m.get("bought")
                self.entered[c.symbol] = Entered(q, float(risk) if is_num(risk) else 0.0,
                                                 int(bought) if is_num(bought) else 0)
            else:
                ctx.decide({"symbol": c.symbol, "model": "ai_trader", "result": "error", "why": "memory: " + why})

    def on_carry_in(self, ctx, c):
        self.ex.adopt(ctx, c.symbol, c.plan)
        self._take_carried_record(ctx, c)
        ctx.decide({"symbol": c.symbol, "model": "ai_trader", "action": "carried_in", "qty": c.qty,
                    "from_day": c.from_day,
                    "why": "held overnight in virtual (D47): its stop and target are placed again"})
        return True

    def status(self):
        if self.mem is None:
            return None
        return {"ai_memory": {"version": self.mem.current_version(), "recorded": self.recorded,
                              "review": self.last_review, "cost_usd": cround(self.cost * 10000) / 10000}}

    def apply(self, ctx, d):
        """Apply one trade_plan/1 decision."""
        bad = validate_trade_plan(d)
        if bad:
            ctx.decide({"model": "ai_trader", "result": "rejected", "why": "malformed trade_plan/1: " + bad})
            return
        if d.get("cancel_all") is True:
            for sym in sorted(self.candidates):
                self.ex.cancel_entry(ctx, sym, "the model cancelled all")
            for o in ctx.open_orders():
                if o.in_.purpose == Purpose.Entry:
                    self.ex.cancel_entry(ctx, o.in_.symbol, "the model cancelled all")
        if isinstance(d.get("cancel"), list):
            for t in d["cancel"]:
                if isinstance(t, str):
                    self.ex.cancel_entry(ctx, t, "the model cancelled it")
        if isinstance(d.get("exit"), list):
            for t in d["exit"]:
                if isinstance(t, str) and not self.ex.exit_position(ctx, t, "the model exited it"):
                    ctx.decide({"symbol": t, "model": "ai_trader", "result": "ignored", "why": "exit: nothing held"})
        if "settings" in d:
            ctx.decide({"model": "ai_trader", "result": "ignored", "why": "settings changes are not in osa_prod yet"})
        if not isinstance(d.get("entries"), list):
            return
        ai = ctx.config().ai
        plan_side = d.get("side") if isinstance(d.get("side"), str) else "long"
        for e in d["entries"]:
            sym = e["ticker"]
            short = (e["side"] if isinstance(e.get("side"), str) else plan_side) == "short"
            if short and not ctx.settings().allow_short:
                ctx.decide({"symbol": sym, "model": "ai_trader", "result": "refused", "why": "allow_short is off"})
                continue

            def num(k):
                return float(e[k]) if is_num(e.get(k)) else 0.0
            p = EntryPlan(symbol=sym)
            if short:
                p.side = Dir.Short
            buy = num("buy")
            if e.get("entry") == "marketable":
                last = ctx.last(sym)
                if last > 0:
                    buy = dollars(last) * (1.0 + (-1.0 if short else 1.0) * ai.marketable_pct / 100.0)
            p.buy = tick_round(px(buy))
            p.stop = px(num("stop"))
            p.t1 = p.t2 = px(num("target"))
            p.ttl_min = ai.entry_ttl_min
            p.source = "ai"
            p.own_risk = True
            if num("shares") > 0:
                p.shares = int(num("shares"))
            elif num("dollars") > 0 and p.buy > 0:
                p.shares = px(num("dollars")) // p.buy
            self.proposals += 1
            r = self.ex.offer(ctx, p)
            if r.status == Offer.Placed and self.mem is not None:
                cr = self.candidates.get(sym)
                q = TradeRecord(core=ctx.config().name, model=self.name(), symbol=sym, setup=setup_of(e),
                                entry_bucket=entry_bucket(ctx.now()), price_band=price_band(dollars(p.buy)),
                                gap_bucket=gap_bucket(cr.change) if cr is not None else "unknown",
                                rvol_bucket=rvol_bucket(cr.rvol) if cr is not None else "unknown",
                                news=news_flag(cr.catalyst) if cr is not None else "unknown",
                                options_lean=ctx.options_lean(sym).lean, entered=ctx.now(),
                                day=cal.iso(ctx.day_date()),   # A262: so a carry's record reads back
                                # a short's record says so, with its risk over the sale (records made before 12/25
                                # stay as they were kept)
                                side="short" if short else "long")
                self.entered[sym] = Entered(q, dollars(p.stop - p.buy if short else p.buy - p.stop)
                                            if p.stop > 0 else 0.0)
            ctx.decide({"symbol": sym, "model": "ai_trader",
                        "result": "placed" if r.status == Offer.Placed else
                        "not now" if r.status == Offer.Retry else "refused",
                        "why": r.reason, "reason": e["reason"] if isinstance(e.get("reason"), str) else ""})

    def review(self, ctx):
        """The daily review now (on_minute runs it at ai.review_at)."""
        self.reviewed = True
        self.record_closed(ctx)
        holding = []   # A281 (H19)
        for k in sorted(ctx.day().positions):
            p = ctx.day().positions[k]
            if p.qty > 0:
                holding.append({"symbol": k, "side": "long", "qty": p.qty, "avg": dollars(p.avg())})
        for k in sorted(ctx.day().shorts):
            p = ctx.day().shorts[k]
            if p.qty > 0:
                holding.append({"symbol": k, "side": "short", "qty": p.qty, "avg": dollars(p.avg())})
        inp = MemoryReviewInput(core=ctx.config().name, day=cal.iso(ctx.day_date()), now=ctx.now(),
                                realized_today=dollars(ctx.day().realized), proposals=self.proposals,
                                cost_today=self.cost, day_folder=ctx.day_folder(), holding=holding)
        if begin_memory_review(self.model, self.mem, self.shared, self.review_prompt, ctx.config().ai, inp,
                               self.review_job):
            self.reviewing = True   # A181: polled on the next minutes (on_minute), never waited on
            return
        self.review_done(ctx, self.review_job.out)

    def review_done(self, ctx, r):
        """A181: count and log a finished review."""
        self.cost += r.cost_usd
        self.last_review = r.result
        if r.already:
            return
        d = {"model": "ai_trader", "action": "memory_review", "result": r.result, "why": r.why,
             "cost_usd": float(r.cost_usd)}
        if r.version:
            d["version"] = r.version
        ctx.decide(d)

    def take_reply(self, ctx, r):
        """record, count and apply one model reply"""
        audit.ai_decision(ctx.config().name, r.ok, r.fresh, r.decision, r.cost_usd, r.error, ctx.now())
        self.cost += r.cost_usd
        if not r.ok:
            e = {"model": "ai_trader", "result": "error", "why": r.error}
            if r.cost_usd > 0:
                e["cost_usd"] = r.cost_usd   # a timed-out call: the estimate counted toward the cap (A143)
            if r.cost_estimated:
                e["cost_estimated"] = True
            ctx.decide(e)
            return
        if not r.fresh:
            return
        d = r.decision
        if (self.market.screen and isinstance(d, dict) and isinstance(d.get("screen"), list)
                and not _ok(self.market.screen(ctx.now(), d["screen"], _jtext(d, "screen_why")))):   # A476
            ctx.decide({"model": "ai_trader", "result": "error", "why": "its list of stocks could not be kept"})
        if (self.market.suggest and isinstance(d, dict) and isinstance(d.get("suggest"), list)
                and not _ok(self.market.suggest(ctx.now(), d["suggest"]))):   # A472: written down, never applied
            ctx.decide({"model": "ai_trader", "result": "error", "why": "its suggested settings could not be kept"})
        # A141: a plan that throws while it is applied is journaled as rejected (the rest of the day goes on)
        try:
            self.apply(ctx, d)
        except Exception as ex:   # noqa: BLE001 (the engine catches every std::exception here)
            ctx.decide({"model": "ai_trader", "result": "rejected",
                        "why": "the trade plan could not be applied: " + str(ex)})

    def on_minute(self, ctx):
        ai = ctx.config().ai
        et = cal.to_et(ctx.now())
        self.record_closed(ctx)
        # A165: a running call is only polled (never waited on): its plan is applied at the first minute after it ends
        if self.pending:
            done, r = self.model.poll(ctx.now())
            if not done:
                return
            self.pending = False
            self.take_reply(ctx, r)
            return
        if self.reviewing:   # A181: the day's review runs as a decision call does: polled, never waited on
            done, r = self.model.poll_review(ctx.now())
            if not done:
                return
            self.reviewing = False
            self.review_done(ctx, end_memory_review(self.mem, self.review_job, r))
            return
        if self.mem is not None and ai.memory and not self.reviewed and et.minute >= ai.review_at:
            self.review(ctx)
            if self.reviewing:
                return   # A181: running; no decision call starts while it does (one AI call at a time)
        ses = cal.session_at(ctx.now())
        if ses == cal.Session.Closed or et.minute < ai.window_start or et.minute >= ai.window_end:
            return
        every = 1 if ai.backend == "recorded" else (ai.every_min if ses == cal.Session.Regular else ai.every_min_ext)
        # A250b: strong news decides at once, at most every wake_gap_min
        woken = (bool(self.wake) and ai.wake_gap_min > 0 and bool(self.last_run)
                 and ctx.now() - self.last_run >= ai.wake_gap_min * 60)
        if self.last_run and ctx.now() - self.last_run < every * 60 and not woken:
            return
        if ai.max_cost_usd_per_day > 0 and self.cost >= ai.max_cost_usd_per_day:
            if not self.cap_noted:
                ctx.decide({"model": "ai_trader", "result": "stopped",
                            "why": "max_cost_usd_per_day reached: no more AI calls today", "cost_usd": self.cost})
            self.cap_noted = True
            return
        if self.model.note and not self.model_noted:
            self.model_noted = True
            ctx.decide({"model": "ai_trader", "result": "stub", "why": self.model.note})
        self.last_run = ctx.now()
        if woken:
            ctx.decide({"model": "ai_trader", "result": "woken", "why": self.wake})
        self.wake = ""   # this decision sees the news
        if self.model.can_start():
            started, r = self.model.start(self.prompt, self.context(ctx), self.folder, ctx.now())
            if started:
                self.pending = True
                self.pending_since = ctx.now()
                return
        else:
            r = self.model.decide(self.prompt, self.context(ctx), self.folder, ctx.now())
        self.take_reply(ctx, r)
