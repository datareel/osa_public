# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The daily cycle of the hold cores (tam_rules / fam_rules / hold_ai). The same reload-each-cycle rule as SIP: the
core.json files are read at the start of every manager cycle (CoreHost.begin_cycle) and a hold core uses its newest
good config at its next step, never a restart.

A hold core's trading day is made of steps (A467: as the engine, not two steps a day):
  start     09:30 (04:00 with hold.extended_hours, A488: its day ends at 20:00, the times below move with it): the DAY
            orders of an earlier day expire, splits and dividends; the stops, targets and exits of the shares held work
            from the open on. It is stamped 09:30 also when it runs late (the bars missed are read)
  open      open_at (09:40): the first trading pass (HoldModel.on_open), with hold_ai's first AI call of the day
  intraday  every 5 minutes the new 5-minute bars fill the orders (stops, targets, entries, FAM's weekly close); TAM
            every 15 minutes and FAM every hour (hold_pass_times) it is a trading pass too: the plan book is read again,
            an ended or dropped plan is sold at once, new plans are bought, missing orders placed. hold_ai: a call that
            ended makes a pass (HoldCore.ai_later)
  close     the close + close_delay_min (16:40, 13:40 on an early close): the bars not read yet, or the daily bar of a
            symbol without 5-minute bars; the DAY orders are cancelled, every position is marked at its close;
            HoldModel.on_close retires and decides the next open's exits; the equity is journaled
An order works from the real time of its pass: a pass that runs late never fills on a bar already gone by.
A step's inputs (the plans, the bars, the settings) are appended to steps.jsonl BEFORE the step is applied, so the book
can always be rebuilt by applying steps.jsonl again to a fresh book (the same code, the same answer). On start,
book.json is used when it is readable and has applied every step; else the book (and journal.jsonl) is rebuilt from
steps.jsonl. A step missed by a whole day (the manager was down) is not made up later.

The public twin is virtual only and calls no AI: a hold_ai core replays recorded decisions or a stub answers no plans
(a model that can start a call without waiting, can_start(), is polled as the engine polls it).

Files (<data>/cores/<name>/hold/): steps.jsonl, book.json, journal.jsonl, status.json, decisions.jsonl"""
import contextlib
import importlib
import math
import os
import re

from osa.calendar import market as cal
from osa.core.cnum import is_int, is_num, jvalue
from osa.core.json_io import append_jsonl, atomic_write, dump1, dumps, read_json, read_jsonl, read_text
from osa.broker.fill_rules import fill_rules_at, fill_rules_json, fill_rules_path, load_fill_rules, parse_fill_rules
from osa.core.types import Bar, dollars, px, tick_round
from osa.cores.ai_memory import memory_caps, open_ai_memory
from osa.cores.ai_trader import (LIVE_BACKEND_NOTE, GatedModel, MemoryReviewInput, MemoryReviewJob, ModelReply,
                                  RecordedModel, StubModel, begin_memory_review, end_memory_review, login_of)
from osa.cores.manual_orders import PLAN_MAX_PRICE, PLAN_MAX_SHARES, answer_manual_request, manual_request_files
from osa.cores.trade_memory import TradeRecord, memory_verdict, price_band, score_band
from osa.settings.settings import hold_book_of, hold_capped, hold_settings_json, is_hold_model, load_hold_settings
from osa.trading import audit_hooks as audit
from osa.trading.owner_controls import is_owner_control, write_owner_controls

from osa.core.splits import (before_split_scale, dividend_json, parse_dividends, parse_splits, split_json,
                             split_px)

from .book import HoldBook, dividend_due, hold_check
from .facts import HOLD_NEWS_DAYS, hold_news, hold_price_facts
from .model import HOLD_RULES, HoldStep, hold_ai_plans, make_hold_model, validate_hold_plan
from .plans import (HoldPlan, HoldTarget, OsaHoldSource, hold_no_end, hold_plan_json, parse_hold_plan,
                    split_hold_plan)

EMPTY_HOLD_PLAN = {"schema": "hold_plan/1", "plans": []}


def previous_trading_day(d):
    z = cal.days_from_civil(d)
    for n in range(z - 1, z - 15, -1):
        x = cal.civil_from_days(n)
        if cal.is_trading_day(x):
            return x
    return cal.civil_from_days(z - 1)


def trading_days_after(d, n):
    """The day `n` trading days after `d` (market holidays skipped)."""
    z = cal.days_from_civil(d)
    x = d
    while n > 0:
        z += 1
        x = cal.civil_from_days(z)
        if cal.is_trading_day(x):
            n -= 1
    return x


def bar_json(b):
    return [b.t, b.o, b.h, b.l, b.c, b.v]


def bar_from(a):
    return Bar(int(a[0]), int(a[1]), int(a[2]), int(a[3]), int(a[4]), int(a[5]))


def step_plans(all_, book, now):
    """The plans a step needs: those that may still be adopted (issued by now, not closed) and those the book holds."""
    return [p for p in all_ if p.id in book.state().positions or
            (p.issued <= now and not p.closed_at(now) and now <= p.entry_by)]


def make_hold_ai_model(cfg):
    """The twin's hold AI: recorded decisions (none unless a test gives them) or a stub that answers no plans."""
    if cfg.ai.backend == "recorded":
        return RecordedModel([])
    m = StubModel(EMPTY_HOLD_PLAN)
    if cfg.ai.backend != "stub":
        m.note = LIVE_BACKEND_NOTE
        # the AI login's shared cooldown after a rate limit or overload answer (ai_limits.py, shipped off): the hold AI
        # cores' calls go through the same login as the AI Trader's
        return GatedModel(m, None, *login_of(cfg.ai.backend))
    return m


class _Optional:
    """The market table (A469), the learning tables (A472) and the borrow list (A470) of osa.cores: None where the twin
    has not got them (the hold AI's context then says so)."""
    NAMES = {"osa.cores.market_table": ("refresh_market_table", "market_table_dir", "market_table_time", "table_price",
                                        "borrow_list", "clean_screen_picks", "write_screen"),
             "osa.cores.ai_learning": ("learning_context", "learning_tables_dir", "clean_suggestions",
                                       "write_suggestions")}

    def __getattr__(self, k):
        for mod, names in self.NAMES.items():
            if k in names:
                try:
                    v = getattr(importlib.import_module(mod), k, None)
                except ImportError:
                    v = None
                setattr(self, k, v)
                return v
        raise AttributeError(k)


_mt = _Optional()


def _actor(kind, core):
    """The audit events' actor while a step or a manual order runs (audit_hooks.actor where the twin has it)."""
    f = getattr(audit, "actor", None)
    return f(kind, core) if f else contextlib.nullcontext()


def _is_step(type_):
    """A record that is a step of the book (counted: book.json names how many it has applied)."""
    return type_ in ("open", "close", "start", "intraday")


def hold_start_minute(h):
    """The core's day in minutes (ET): the regular session, or 04:00 to the end of the late one (A488)."""
    return 240 if h.extended_hours else 570


def hold_end_minute(h, d):
    return cal.session_end_minute(d, cal.Session.Post) if h.extended_hours else cal.close_minute(d)


def hold_pass_times(book, d, extended=False):
    """The trading passes of a day after the morning step (the engine's: TAM 09:50 and every 15 minutes to 15:50, FAM
    10:35 and every hour to 15:35, then 15:50), none in the last 10 minutes of an early close day."""
    out = []
    last = cal.session_end_minute(d, cal.Session.Post) - 10 if extended else min(950, cal.close_minute(d) - 10)
    every = 60 if book == "fam" else 15
    m = (635 if book == "fam" else 590) - ((360 if book == "fam" else 330) if extended else 0)
    while m <= last:
        out.append(cal.from_et(d, m, 20))
        m += every
    if not out or out[-1] < cal.from_et(d, last, 20):
        out.append(cal.from_et(d, last, 20))
    return out


def review_again_path(prod_data, core):
    """<prod_data>/cores/<core>/hold/review_again.json: taken by the manager's next cycle (A490)."""
    return os.path.join(prod_data, "cores", core, "hold", "review_again.json")


def _owner_symbol(s):
    return bool(s) and len(s) <= 12 and all("A" <= c <= "Z" or "0" <= c <= "9" or c in ".-" for c in s)


def _price_arg(q, k):
    """absent or null: 0.0; None when not a price."""
    v = q.get(k)
    if v is None:
        return 0.0
    if not is_num(v) or not math.isfinite(float(v)) or float(v) < 0 or float(v) > PLAN_MAX_PRICE:
        return None
    return float(v)


def _can_start(model):
    f = getattr(model, "can_start", None)
    return bool(f()) if f else False


class _AiWait:
    """A223: a call while it runs (its inputs as at its start: the marks the AI was shown)."""

    def __init__(self):
        self.active = False
        self.day = ""
        self.started = 0
        self.rec = None
        self.marks = {}
        self.from_ = {}


class HoldCore:
    BAR_WAIT = 90   # kBarWait: an intraday record waits this long after a bar's end for every symbol's bar

    def __init__(self, name, folder, cfg, src):
        """src: where the plans and bars come from."""
        self._name = name
        self._folder = folder
        self._cfg = cfg
        self._src = src
        self._halt_from = 0
        self._halt_why = ""
        self._book = HoldBook(cfg.hold)
        os.makedirs(folder, exist_ok=True)
        self._book.set_journal(self._path("journal.jsonl"))
        self._fallback_day = ""
        self._fallback = []
        self._no_bar, self._no_bar_day = [], ""   # A436: the last evening's symbols with no bar at all, and its day
        # hold_ai
        self._prod_data = self._prompt_dir = self._osa_data = ""
        self._ai_ext = None
        self._ai_own = None
        self._ai_own_key = ""
        self._mem = None
        self._shared = []
        self._mem_key = ""
        self._ai_wait = _AiWait()
        self._ai_started_day = ""   # the day of the last ai_start in steps.jsonl (a call cut by a restart is not repeated)
        self._ai_last = 0           # A468: when the last later call was started or passed over
        self._ai_lost_day = ""
        self._ai_used_day = self._ai_chosen_day = ""   # A488
        self._ai_used = 0
        self._ai_chosen = []
        self._ai_rec = None
        self._ai_new = []
        self._review_wait = False
        self._review_job = None
        self._review_day = self._review_started = ""
        # trade_memory
        self._tmem = None
        self._regime = None
        self._mem_day = ""
        self._mem_lookups = self._mem_poor = self._mem_recorded = 0

    def _path(self, n):
        return os.path.join(self._folder, n)

    # ---- settings ----
    def set_config(self, cfg):
        prod = self._cfg.production   # the manager's flag (set_production), not a core.json key
        self._cfg = cfg
        self._cfg.production = prod

    def set_production(self, p):
        """This core is the production core (cores/registry.json, read every cycle): a production hold_ai core is
        capped even in virtual."""
        self._cfg.production = p

    def set_source(self, src):
        self._src = src

    def config(self):
        return self._cfg

    def set_halt(self, from_, why):
        """HALT: from `from_` on, no new plan is adopted and no entry or average-down buy is placed or filled; held
        shares keep their stops, targets and exits. A step at or after `from_` records it ("halt" in steps.jsonl, so a
        rebuild gives the same book); a symbol's working buys are cancelled at its first 5-minute bar that ends after
        `from_` (a daily bar: when `from_` is before the close). 0 = no HALT."""
        self._halt_from = from_
        self._halt_why = why

    def set_ai_env(self, prod_data, prompt_dir, osa_data=""):
        """hold_ai: where its prompts and its memory are (prod_data "" = no memory); osa_data (A469): where the market
        table's inputs are ("" = no table)."""
        self._prod_data = prod_data
        self._prompt_dir = prompt_dir
        self._osa_data = osa_data

    def set_ai_model(self, m):
        """For tests: a model of its own (else the core.json ai block's backend: recorded or stub)."""
        self._ai_ext = m

    def ai_memory(self):
        return self._mem

    def set_trade_memory(self, m, regime):
        """trade_memory: a tam_rules / fam_rules core with its memory block enabled looks up each plan it adopts in the
        shared store (closed holds of EARLIER days only) and logs the verdict to hold/decisions.jsonl; SHADOW ONLY, no
        order is changed. Each closed hold that bought shares is recorded after the evening step. regime: the market
        regime of a day (None: "unknown"). m None: off."""
        self._tmem = m
        self._regime = regime

    # ---- state ----
    def book(self):
        return self._book

    def no_bar(self):
        """The symbols of the last evening step that had neither a daily nor a 5-minute bar (A436)."""
        return self._no_bar

    def no_bar_day(self):
        return self._no_bar_day

    def folder(self):
        return self._folder

    def open_done(self, d):
        return self._book.state().last_open == cal.iso(d)

    def start_done(self, d):
        return self._book.state().last_start == cal.iso(d) or self.open_done(d)

    def close_done(self, d):
        return self._book.state().last_close == cal.iso(d)

    def active(self):
        """The core has anything to look after (a disabled core with nothing held makes no step)."""
        return self._cfg.enabled or bool(self._book.state().positions)

    def ai_running(self):
        """A223: a hold_ai call or review still running (polled, never waited on)."""
        return self._ai_wait.active or self._review_wait

    def _save(self):
        atomic_write(self._path("book.json"), dump1(self._book.to_json()) + "\n")

    def _write_status(self, now):
        atomic_write(self._path("status.json"), dump1(self.status(now)) + "\n")

    def load(self, notes):
        """book.json, or a rebuild from steps.jsonl; notes say which."""
        recs, _ = read_jsonl(self._path("steps.jsonl"))
        n = 0
        started = False   # an ai_start whose answer is not read yet
        for r in recs:
            if not isinstance(r, dict):
                continue
            t = r.get("type")
            if _is_step(t):
                n += 1
            if t == "ai_start":
                self._ai_started_day = _jstr(r, "day")   # A223
                self._ai_last = max(self._ai_last, jvalue(r, "started", 0))
                self._ai_lost_day = self._ai_started_day if jvalue(r, "later", False) else ""
                self._ai_count_call(self._ai_started_day)
                started = True
            elif "ai" in r:
                self._ai_last = max(self._ai_last, jvalue(r, "now", 0))
                self._ai_lost_day = ""
                got = _jstr(r["ai"], "result") if isinstance(r["ai"], dict) else ""
                day = _jstr(r, "day")
                if not started and got not in ("skipped", "stopped", "lost"):
                    self._ai_count_call(day)
                started = False
                x = cal.parse_date(day) if day else None
                if got == "ok" and x is not None:
                    self._ai_choose_calls(x, jvalue(r, "now", 0), r["ai"].get("decision"))
        b = HoldBook(self._cfg.hold)
        j, why = read_json(self._path("book.json"))
        if j is not None:
            ok, why = b.from_json(j)
            if ok and b.state().steps == n:
                b.set_journal(self._path("journal.jsonl"))
                self._book = b
                notes.append("%s: hold book loaded (%d steps, %d positions)" % (self._name, n, len(b.state().positions)))
                return
        if n == 0:
            notes.append(self._name + ": hold book started")
            return
        if not why:
            why = "book.json has %d steps, steps.jsonl %d" % (b.state().steps, n)
        ok, w2 = self.rebuild()
        notes.append("%s: hold book rebuilt from steps.jsonl (%s)%s" % (self._name, why, "" if ok else ": " + w2))

    def rebuild(self):
        """book.json and journal.jsonl rebuilt from steps.jsonl: (ok, why)."""
        with audit.quiet():   # steps applied again: their events were emitted the first time
            all_, _ = read_jsonl(self._path("steps.jsonl"))
            recs = [r for r in all_ if isinstance(r, dict) and (_is_step(r.get("type")) or
                                                                 r.get("type") in ("manual", "ai_review"))]
            first = self._cfg.hold
            for r in recs:
                if "hold" in r:
                    s, _ = load_hold_settings(r["hold"])
                    if s is not None:
                        first = s
                    break
            jpath = self._path("journal.jsonl")
            tmp = jpath + ".rebuild"
            try:
                os.remove(tmp)
            except OSError:
                pass
            self._book = HoldBook(first)
            self._book.set_journal(tmp)
            try:
                for r in recs:
                    self.apply(r)
            except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
                self._book.set_journal(jpath)
                return False, str(e) or type(e).__name__
            try:
                os.rename(tmp, jpath)
            except OSError:
                pass
            self._book.set_journal(jpath)
            self._save()
            return True, ""

    # ---- manual orders ----
    def manual(self, request, now):
        """A manual order request (manual_order/1): recorded in steps.jsonl (with what the core allowed then:
        hold.manual_buys, the model, the run mode, whether the market was open, so a rebuild answers the same), applied,
        the result returned. buy (a ticket: tam_rules / fam_rules with hold.manual_buys, virtual only) / sell (the whole
        position) / cancel (a ticket or a plan still waiting) / flatten / levels (A485) / the owner controls."""
        with _actor("owner_manual", self._name):
            allow = {"limit_sells": True, "manual_buys": self._cfg.hold.manual_buys, "model": self._cfg.model,
                     "run_mode": self._cfg.run_mode}
            # while the market is open the next trading pass, made right after this, carries it out (A467)
            et = cal.to_et(now)
            if self.open_done(et.date) and not self.close_done(et.date) and \
                    et.minute < hold_end_minute(self._cfg.hold, et.date):
                allow["market_open"] = True
            rec = {"type": "manual", "now": now, "request": request, "allow": allow}
            append_jsonl(self._path("steps.jsonl"), rec)   # first the input, then the change
            res = self._manual_apply(rec, now)
            audit.manual(self._name, request, res.get("status", ""), res.get("reason", ""), now)
            self._save()
            if is_owner_control(_jstr(request, "action")):
                write_owner_controls(os.path.dirname(self._folder.rstrip("/")), "", self._book.state().owner)
            return res

    def _manual_buy(self, q, allow, now, out):
        """A manual buy ticket: SHARES at LIMIT, an optional stop under it and optional targets over it, a DAY limit each
        day for `days` trading days (default 5). Neither a stop nor a target: buy and hold. The next trading pass
        adopts it like a plan of the book."""
        sym = _jstr(q, "symbol")
        model = _jstr(allow, "model")
        if not jvalue(allow, "manual_buys", False):
            return out("refused", "this core takes no manual buys (hold.manual_buys is false in its core.json)")
        if model not in ("tam_rules", "fam_rules"):
            return out("refused", "manual buys are for tam_rules / fam_rules cores only")
        if _jstr(allow, "run_mode") != "virtual":
            return out("refused", "manual buys are virtual only")
        if not _owner_symbol(sym):
            return out("error", "symbol: must be a ticker (A-Z, 0-9, . -)")

        def number(k):   # absent or null: 0; None when not a number >= 0
            v = q.get(k)
            if v is None:
                return 0.0
            if not is_num(v) or not math.isfinite(v) or v < 0:
                return None
            return float(v)
        vals = [number(k) for k in ("dollars", "limit", "stop", "target")]
        if any(v is None for v in vals):
            return out("error", "dollars, limit, stop and target must be numbers >= 0 or null")
        dollars_in, limit, stop, target = vals
        if dollars_in > 0:
            return out("refused", "a hold core's manual buy is sized in shares")
        if not is_int(q.get("shares")) or q["shares"] < 1:
            return out("refused", "a hold core's manual buy needs whole shares >= 1")
        shares = q["shares"]
        if shares > PLAN_MAX_SHARES or limit > PLAN_MAX_PRICE or stop > PLAN_MAX_PRICE or target > PLAN_MAX_PRICE:
            return out("error", "shares or a price is over the sane maximum (shares 10,000,000, a price $1,000,000)")
        if limit <= 0:
            return out("refused", "a hold core's manual buy needs a limit (a DAY limit order each day)")
        if 0 < stop and stop >= limit:
            return out("refused", "the stop must be under the limit")
        tg = []
        if q.get("targets") is not None:
            if not isinstance(q["targets"], list):
                return out("error", "targets: must be a list of prices")
            for t in q["targets"]:
                if not is_num(t) or not math.isfinite(t) or t <= 0 or t > PLAN_MAX_PRICE:
                    return out("error", "targets: must be a list of prices")
                tg.append(float(t))
        if target > 0:
            tg.append(target)
        tg.sort()
        if tg and tg[0] <= limit:
            return out("refused", "targets must be over the limit")
        days = 5
        if q.get("days") is not None:
            if not is_int(q["days"]) or not 1 <= q["days"] <= 60:
                return out("error", "days: must be a whole number from 1 to 60")
            days = q["days"]
        st = self._book.state()
        # one plan per ticker: no second ticket, and no ticket for a ticker the core holds or waits to buy
        for k in sorted(st.tickets):
            if st.tickets[k].symbol == sym:
                return out("refused", sym + " already has an open manual ticket (cancel it first): one plan per ticker")
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if p.plan.symbol == sym:
                return out("refused", "%s is already %s: one plan per ticker" % (
                    sym, "held" if p.shares > 0 else "waiting for its entry"))
        # the money gate now (the trader checks it again at every DAY order)
        why = hold_check(self._book.settings(), st, self._book.working_buys(), px(limit) * shares, True)
        if why:
            return out("refused", why)
        et = cal.to_et(now)
        stamp = "%04d%02d%02d%02d%02d%02d" % (et.date.y, et.date.m, et.date.d, et.minute // 60, et.minute % 60,
                                              et.second)
        book = "fam" if model == "fam_rules" else "tam"
        t = HoldPlan(manual=True)
        t.id = "manual-%s-%s-%s" % (book, sym, stamp)
        if self._book.mine(t.id):
            return out("refused", "a ticket %s was already taken" % t.id)
        by = trading_days_after(et.date, days)
        t.model = book
        t.symbol = sym
        t.issued = now
        t.shares = shares
        t.entry_low = t.entry_high = px(limit)
        t.entry_weight = 1.0
        t.entry_by = cal.from_et(by, cal.close_minute(by))   # A276: 13:00 on an early close day
        t.stop = px(stop)
        t.stop_rule = "weekly_close" if book == "fam" else "low"
        for i, x in enumerate(tg):   # each target an equal share of what is left
            t.targets.append(HoldTarget(px(x), 1.0 if i + 1 == len(tg) else 1.0 / (len(tg) - i)))
        t.max_hold = hold_no_end()
        t.status = "WAITING"
        t.reason = "owner: manual buy"
        st.tickets[t.id] = t
        levels = "" if stop > 0 or tg else " (buy and hold: it sells only on a manual sell)"
        return out("placed", "ticket %s: buy %d %s at %.2f by %s, stop %s, targets %s%s%s" % (
            t.id, shares, sym, limit, cal.iso(by), dumps(stop) if stop > 0 else "none", dumps(tg) if tg else "none",
            levels, "; working now" if jvalue(allow, "market_open", False) else "; adopted at the next morning step"))

    def _manual_levels(self, q, now, out):
        """A485: the owner's new stop and / or target for a held position: the same change the AI cores can make
        (HoldBook.change), on any core. The stop replaces the plan's; one target replaces those not sold yet, for the
        whole position."""
        sym = _jstr(q, "symbol")
        stop, target = _price_arg(q, "stop"), _price_arg(q, "target")
        if stop is None or target is None:
            return out("error", "stop and target must be prices or null")
        if stop <= 0 and target <= 0:
            return out("refused", "no new stop or target")
        st = self._book.state()
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if p.plan.symbol != sym or p.shares <= 0:
                continue
            if p.selling_at_market():
                return out("refused", sym + " is being sold already")
            last = self._book.mark_of(sym)
            if target > 0 and last > 0 and (px(target) >= last if p.is_short() else px(target) <= last):
                return out("refused", "the target is %s the last price: %s instead" % (
                    "at or over" if p.is_short() else "at or under", "cover" if p.is_short() else "sell"))
            want = {"reason": "owner: manual levels"}
            if stop > 0:
                want["stop"] = stop
            if target > 0:
                want["targets"] = [target]
            r = self._book.change(pid, want, now)
            if "targets" in r["changed"]:
                self._book.cancel_plan_targets(pid, "the owner's new target", now)
            words = ""
            if "stop" in r["changed"]:
                words = "stop " + dumps(stop)
            if "targets" in r["changed"]:
                words += (", " if words else "") + "target " + dumps(target)
            no = "; ".join(r["not_taken"])
            if not words:
                return out("refused", no)
            return out("done", words + " set for " + sym + ("; " + no if no else "") +
                       "; the orders follow at the next trading pass")
        return out("refused", "no position in " + sym)

    def _manual_apply(self, rec, now):
        q = rec.get("request") if isinstance(rec.get("request"), dict) else {}
        allow = rec["allow"] if isinstance(rec.get("allow"), dict) else {}
        raw = rec.get("request")

        def out(status, reason):
            self._book.journal({"type": "manual", "source": "manual", "id": _jstr(q, "id"),
                                "action": _jstr(q, "action"), "symbol": _jstr(q, "symbol"), "result": status,
                                "why": reason}, now)
            return {"status": status, "reason": reason, "at": cal.et_iso(now)}
        if not isinstance(raw, dict) or raw.get("schema") != "manual_order/1":
            return out("error", "not a manual_order/1 request")
        action, sym = _jstr(q, "action"), _jstr(q, "symbol")
        flat = action == "flatten"
        all_ = flat and not sym   # A260: a flatten that names a ticker flattens that ticker only
        if action == "buy":
            return self._manual_buy(q, allow, now, out)
        st = self._book.state()
        if is_owner_control(action):   # A485: until the owner lifts it
            session = _jstr(q, "session")
            if session and session != "all":
                return out("refused", "a TAM or FAM core has no sessions: pause it whole (all)")
            if (action in ("block", "unblock") or sym) and not _owner_symbol(sym):
                return out("error", "symbol: must be a ticker (A-Z, 0-9, . -)")
            part = float(q["part"]) if is_num(q.get("part")) else 0.0
            ok, words = st.owner.apply(action, sym, session, part)
            return out("done" if ok else "refused",
                       words + ("; until you lift it" if ok and action not in ("resume", "unblock") else ""))
        if action == "levels":
            return self._manual_levels(q, now, out)
        if action not in ("sell", "cancel") and not flat:
            return out("error", "action: must be buy, sell, flatten, cancel, levels, pause, resume, block, unblock or "
                       "size")
        # no part of a hold position is sold: all of it or nothing
        if action == "sell" and is_int(q.get("shares")) and q["shares"] > 0:
            for k in sorted(st.positions):
                p = st.positions[k]
                if p.plan.symbol == sym and q["shares"] < p.shares:
                    return out("refused", "a part of a hold position cannot be sold (sell all of it)")
        limit = 0   # a record made before the limit was kept (no "limit_sells") sold at the market
        if action == "sell" and allow.get("limit_sells") is True and q.get("limit") is not None:
            v = q["limit"]
            if not is_num(v) or not math.isfinite(float(v)) or float(v) < 0 or float(v) > PLAN_MAX_PRICE:
                return out("error", "limit: must be a price or null")
            limit = tick_round(px(float(v)))
        now_open = allow.get("market_open") is True
        sold = cancelled = 0
        retire, drop = [], []
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if not all_ and p.plan.symbol != sym:
                continue
            if p.shares > 0 and (action == "sell" or flat):
                self._book.set_exit(pid, "manual sell", now,
                                    "its limit, each day until it fills" if limit > 0 else
                                    "now" if now_open else "the next open", limit)
                sold += 1
            elif p.shares <= 0 and (action == "cancel" or flat):
                retire.append(pid)
        if action == "cancel" or flat:   # the tickets not adopted yet
            drop = [k for k in sorted(st.tickets) if all_ or st.tickets[k].symbol == sym]
        for pid in retire:
            self._book.retire(pid, "manual cancel", now)
            cancelled += 1
        for k in drop:
            self._book.journal({"type": "ticket", "plan_id": k, "symbol": st.tickets[k].symbol,
                                "why": "manual cancel"}, now)
            del st.tickets[k]
            cancelled += 1
        if sold == 0 and cancelled == 0:
            return out("refused", "nothing held or waiting" if all_ else
                       "nothing held or waiting in " + sym if flat else
                       "no %s in %s" % ("position" if action == "sell" else "waiting plan or ticket", sym))
        parts = ""
        if sold:
            if limit > 0:
                parts = "%d position(s) offered at %s from %s, each day until sold; the stop stays" % (
                    sold, dumps(dollars(limit)), "now" if now_open else "the next open")
            else:
                parts = "%d%s" % (sold, " position(s) offered at the market now" if now_open else
                                  " position(s) sold at the next open")
        if sold and cancelled:
            parts += ", "
        if cancelled:
            parts += "%d waiting plan(s) or ticket(s) cancelled" % cancelled
        return out("done" if action == "cancel" else "placed", parts)

    # ---- one step record ----
    def apply(self, rec):
        """One step record applied to the book (the live steps and the rebuild both come here)."""
        type_ = rec["type"]
        now = int(rec["now"])
        st = self._book.state()
        if type_ == "manual":
            self._manual_apply(rec, now)
            return
        if type_ == "ai_review":   # hold_ai's daily review: its cost counts against the day's AI cost cap
            d = _jstr(rec, "day")
            if st.ai_day != d:
                st.ai_day, st.ai_cost = d, 0.0
            st.ai_cost += jvalue(rec, "cost_usd", 0.0)
            return
        day = cal.parse_date(rec["day"])
        s, _ = load_hold_settings(rec["hold"])
        if s is not None:
            self._book.apply_settings(s, now)
        # the step's own model (a model change in core.json applies at the next step, on the same book)
        model = make_hold_model(rec["model"], self._book.settings().book) or make_hold_model("tam_rules")
        plans = []
        for pj in rec.get("plans", []):
            p, _ = parse_hold_plan(pj)
            if p is not None:
                plans.append(p)
        for pid in rec.get("plans_same", []):   # plans of the book's own positions still open in the plan book
            if pid in st.positions:
                plans.append(st.positions[pid].plan)
        if not isinstance(rec["enabled"], bool):
            raise TypeError("enabled: not a boolean")
        plans_ok = jvalue(rec, "plans_ok", True)
        if not isinstance(plans_ok, bool):
            raise TypeError("plans_ok: not a boolean")
        step = HoldStep(now=now, day=day, enabled=rec["enabled"], plans_ok=plans_ok,
                        capped=jvalue(rec, "capped", True), rules=int(jvalue(rec, "rules", 1)))
        if isinstance(rec.get("ai"), dict):
            a = rec["ai"]
            if st.ai_day != cal.iso(day):
                st.ai_day, st.ai_cost = cal.iso(day), 0.0
            st.ai_cost += jvalue(a, "cost_usd", 0.0)
            if jvalue(a, "result", "") == "ok" and "decision" in a:
                step.ai = a["decision"]
            for x in a.get("left_out", []) if isinstance(a.get("left_out"), list) else []:
                self._book.journal({"type": "ai_not_taken", "entry": x.get("plan") if isinstance(x, dict) else None,
                                    "why": _jstr(x, "why")}, now)
        # HALT: the step's own record says from when (a rebuild gives the same book)
        halt_from = 0
        if isinstance(rec.get("halt"), dict):
            halt_from = jvalue(rec["halt"], "from", 0)
            hj = {"type": "halt", "step": type_, "from": cal.et_iso(halt_from), "why": jvalue(rec["halt"], "why", "")}
            if step.rules >= 3:
                self._book.journal_once("halt|%d" % halt_from, hj, now)
            else:
                self._book.journal(hj, now)
        enabled = step.enabled
        fills = []   # A435: the step's own fill rules (none in a record made before them)
        if "fills" in rec:
            fills = parse_fill_rules(rec["fills"])[0] or []
        self._book.set_fill_rules(fills)
        in_steps = step.rules >= 3   # A467: the day in steps
        # the day's 5-minute bars where the feed has them (the stops and the FAM weekly close as the engine checks them)
        b5 = rec["bars5"] if isinstance(rec.get("bars5"), dict) else {}

        def halt_buys(sym):
            # HALT: a symbol's working buys are cancelled before its first bar that ends after the HALT's time, and no
            # buy is placed from then on (the bars before it work as usual)
            step.enabled = False
            for pid in sorted(st.positions):
                if st.positions[pid].plan.symbol == sym:
                    self._book.cancel_plan_buys(pid, "HALT: no entry or average-down buy", now)

        def feed():   # the 5-minute bars through the book, each once
            check_t = model.weekly_check_at(day)
            step.intraday = True
            for sym in sorted(b5):
                last = done = 0
                if in_steps and sym in st.fed:
                    done, last = st.fed[sym]
                checked = bool(done) and done + 300 > check_t
                halted = False
                step.enabled = enabled
                for a in b5[sym]:
                    b = bar_from(a)
                    if done and b.t <= done:
                        continue
                    if halt_from and not halted and b.t + 300 > halt_from:
                        halted = True
                        halt_buys(sym)
                    if check_t and not checked and b.t + 300 > check_t:   # the bar still open at the check
                        checked = True
                        if last > 0:
                            model.weekly_check(self._book, step, sym, last, check_t)
                            step.weekly_done.add(sym)
                    for f in self._book.on_bar(sym, b):
                        model.on_fill(self._book, step, f)
                    last = b.c
                    if in_steps:
                        st.fed[sym] = (b.t, b.c)
                        self._book.mark(sym, b.c)
            step.intraday = False
            step.enabled = enabled
            if in_steps:
                st.weekly_done.update(step.weekly_done)

        def trade():   # a trading pass: the plan book's plans and the owner's manual tickets
            if halt_from and halt_from <= now:
                step.enabled = False   # no plan adopted, no entry or average-down buy
            for k, v in rec["marks"].items():
                self._book.mark(k, int(v))
            plans.extend(st.tickets[k] for k in sorted(st.tickets))
            model.on_open(self._book, step, plans)
            gone = []
            for k in sorted(st.tickets):
                t = st.tickets[k]
                if self._book.mine(k):
                    gone.append(k)   # adopted (or skipped, journaled with why)
                elif now > t.entry_by:
                    self._book.journal({"type": "ticket", "plan_id": k, "symbol": t.symbol,
                                        "why": "buy-by passed before it was adopted"}, now)
                    gone.append(k)
            for k in gone:
                del st.tickets[k]
            if in_steps:
                st.last_trade = now

        def new_day():
            self._book.cancel_all(now, "the DAY orders of an earlier day expire")
            st.fed.clear()
            st.weekly_done.clear()
            if "dividends" in rec:   # A439
                self._book.apply_dividends(parse_dividends(rec["dividends"]), day, now)
            if "splits" in rec:   # A433: before the marks and orders
                self._book.apply_splits(parse_splits(rec["splits"]), day, now)

        if type_ == "start":
            new_day()
            for k, v in rec["marks"].items():
                self._book.mark(k, int(v))
            step.start = True
            model.on_start(self._book, step)
            st.last_start = cal.iso(day)
            st.last_bars = st.last_trade = 0
        elif type_ == "open":
            if not in_steps:
                new_day()
            feed()
            trade()
            st.last_open = cal.iso(day)
            if in_steps and b5:
                st.last_bars = now
        elif type_ == "intraday":
            feed()
            if jvalue(rec, "trade", False):
                trade()
            st.last_bars = now
        else:
            feed()
            # a daily bar can't say when in the day it traded: a HALT before the close holds every buy of the day
            halt_day = bool(halt_from) and halt_from < cal.from_et(day, cal.close_minute(day))
            step.enabled = enabled
            bars = rec["bars"]
            sett = self._book.settings()
            morning = cal.from_et(day, max(sett.open_at, 570 if sett.extended_hours else 0), 20)
            for sym in sorted(bars):
                if sym in b5 or sym in st.fed:
                    continue
                if halt_day:
                    halt_buys(sym)
                b = bar_from(bars[sym])
                # one daily bar works on every order of the day, whenever the morning step placed it
                later = False
                for o in self._book.open_orders(sym):
                    if in_steps and o.placed > morning:
                        later = True
                    else:
                        b.t = max(b.t, o.placed)
                for f in self._book.on_bar(sym, b):
                    model.on_fill(self._book, step, f)
                # the orders placed after the morning step (rules 3): the day's bar does not say what traded after
                # them, its close does
                if later:
                    b.o = b.h = b.l = b.c
                    b.t = cal.from_et(day, cal.close_minute(day)) - 1
                    for f in self._book.on_bar(sym, b):
                        model.on_fill(self._book, step, f)
            self._book.cancel_all(now, "the day is over: its DAY orders are cancelled")
            for sym in sorted(bars):
                self._book.mark(sym, bar_from(bars[sym]).c)
            for sym in sorted(b5):   # no daily bar yet: the last 5-minute close
                if sym not in bars and b5[sym]:
                    self._book.mark(sym, bar_from(b5[sym][-1]).c)
            step.enabled = enabled and not (halt_from and halt_from <= now)
            step.weekly_done.update(st.weekly_done)
            model.on_close(self._book, step, plans)
            eq = self._book.equity_json()
            eq["type"] = "equity"
            eq["day"] = cal.iso(day)
            if fill_rules_at(fills, now) is not None:
                eq["fills"] = "realistic"
            self._book.journal(eq, now)
            st.last_close = cal.iso(day)
        st.steps += 1

    def _halt_record(self, now):
        if not self._halt_from or self._halt_from > now:
            return None
        return {"from": self._halt_from, "why": self._halt_why}

    def _add_halt(self, rec, now):
        hr = self._halt_record(now)
        if hr is not None:
            rec["halt"] = hr

    def _add_fills(self, rec, now, notes):
        """The fill rules in force, into the record."""
        repo = os.path.dirname(os.path.dirname(self._prompt_dir.rstrip("/"))) if self._prompt_dir else ""
        fills, why = load_fill_rules(fill_rules_path(self._prod_data, repo))
        if fills is None:
            notes.append(self._name + ": virtual_fills.json refused, simple fills: " + why)
            fills = []
        for r in fills:
            r.order_delay_sec = 0   # the SIP manager's lag only: a hold step's orders are written when dated
        if fills and fills[0].since <= now:
            rec["fills"] = fill_rules_json(fills)

    # ---- the inputs of a step ----
    def _book_splits(self, day, all_, before):
        """A433: the splits whose ex date has come, of the stocks this book holds, waits for or may buy. The plan
        book's plans take the new scale here (a plan the plan run already changed says so); the book's own positions
        in apply(). before: a price of each stock at the scale from before its split."""
        splits = []
        st = self._book.state()
        known, _ = self._src.splits()
        for sp in known or []:
            if sp.ex_date > day:
                continue
            ours = [False]

            def see(p, sp=sp, ours=ours):
                if p.symbol != sp.symbol or cal.iso(cal.to_et(p.issued).date) >= sp.ex_date:
                    return
                ours[0] = True
                if sp.ex_date not in p.splits:
                    before.setdefault(sp.symbol, p.entry_high)
            if self._book.mark_of(sp.symbol) > 0 and max(st.last_open, st.last_start) < sp.ex_date:
                before[sp.symbol] = self._book.mark_of(sp.symbol)
            for k in sorted(st.positions):
                see(st.positions[k].plan)
            for k in sorted(st.tickets):
                see(st.tickets[k])
            for p in all_:
                see(p)
                split_hold_plan(p, sp)
            if ours[0]:
                splits.append(sp)
        return splits

    def _mark_symbol(self, s, d, now, splits, before, marks, from_):
        """The price of a symbol at `now` into marks / from_: the last 5-minute close, else the previous daily
        close."""
        if s in marks:
            return
        prev = previous_trading_day(d)
        five = self._day_bars(s, d, now, False)
        if five:
            marks[s] = five[-1].c
            from_[s] = "5m " + cal.et_iso(five[-1].t)[11:16]
            return
        st = self._book.state()
        ours = any(p.plan.symbol == s for p in st.positions.values()) or \
            any(t.symbol == s for t in st.tickets.values())   # a stock of the book has the price the start step gave it
        if ours and st.last_start == cal.iso(d) and self._book.mark_of(s) > 0:
            marks[s] = self._book.mark_of(s)
            from_[s] = "book"
            return
        # A469: a stock the feed does not carry yet: its last trade in the market table, to plan with; its orders fill
        # only on the feed's own bars (the book's symbols go to the feed at the end of this cycle)
        seen, at = 0, 0
        if self._cfg.model == "hold_ai" and self._osa_data and _mt.table_price is not None:
            seen, at = _mt.table_price(s)
        if seen > 0 and at <= now and cal.to_et(at).date == d:
            marks[s] = seen
            from_[s] = "table " + cal.et_iso(at)[11:16]
            return
        b = self._src.bar(s, prev)
        if b is not None:
            c = b.c
            # the last close of before a split's ex date, not adjusted yet by the bar provider: at the new scale
            for x in splits:
                if (x.symbol == s and cal.iso(prev) < x.ex_date and s in before
                        and before_split_scale(float(c), float(before[s]), x)):
                    c = split_px(c, x)
            marks[s] = c
            from_[s] = "daily " + cal.iso(prev)

    def _book_symbols(self):
        """Of every position and working order."""
        st = self._book.state()
        return {p.plan.symbol for p in st.positions.values()} | {o.in_.symbol for o in self._book.open_orders()}

    def _day_bars(self, s, d, until, final_only):
        """The source's 5-minute bars within the core's day (hold.extended_hours)."""
        out = (self._src.bars5_final(s, d, until) if final_only else self._src.bars5(s, d, until)) or []
        lo = cal.from_et(d, hold_start_minute(self._cfg.hold))
        hi = cal.from_et(d, hold_end_minute(self._cfg.hold, d))
        return [b for b in out if lo <= b.t < hi]

    def _new_bars(self, d, until):
        """symbol -> its 5-minute bars the book has not had yet."""
        out = {}
        fed = self._book.state().fed
        for s in sorted(self._book_symbols()):
            five = self._day_bars(s, d, until, True)
            a = [bar_json(x) for x in five if s not in fed or x.t > fed[s][0]]
            if a:
                out[s] = a
        return out

    # ---- the steps ----
    def start_step(self, d, notes):
        """09:30 (04:00 extended): the DAY orders of an earlier day expire, splits and dividends; the held shares'
        stops, targets and exits work from the open on."""
        with _actor("manager", self._name):
            day = cal.iso(d)
            now = cal.from_et(d, hold_start_minute(self._cfg.hold))
            before = {}
            splits = self._book_splits(day, [], before)
            st = self._book.state()
            dividends = []   # A439: owed to a position today
            for x in self._src.dividends() or []:
                if any(q.plan.symbol == x.symbol and dividend_due(q, x, day) for q in st.positions.values()):
                    dividends.append(dividend_json(x))
            marks, from_ = {}, {}
            for k in sorted(st.positions):
                self._mark_symbol(st.positions[k].plan.symbol, d, now, splits, before, marks, from_)
            for k in sorted(st.tickets):
                self._mark_symbol(st.tickets[k].symbol, d, now, splits, before, marks, from_)
            rec = {"type": "start", "day": day, "now": now, "model": self._cfg.model, "rules": HOLD_RULES,
                   "enabled": self._cfg.enabled, "hold": hold_settings_json(self._cfg.hold), "marks": marks,
                   "marks_from": from_, "capped": hold_capped(self._cfg.model, self._cfg.run_mode,
                                                              self._cfg.production)}
            if dividends:
                rec["dividends"] = dividends
            if splits:
                rec["splits"] = [split_json(x) for x in splits]
            append_jsonl(self._path("steps.jsonl"), rec)
            self.apply(rec)
            self._save()
            if self._book.open_orders():
                notes.append("%s: hold day %s started: %d orders of the shares held" % (
                    self._name, day, len(self._book.open_orders())))

    def intraday_step(self, d, now, trade, notes):
        """The 5-minute bars not given to the book yet and, with `trade`, a trading pass. Without it a record is made
        only when there is a new bar: once every symbol has the bar that just ended, or BAR_WAIT seconds after its
        end."""
        with _actor("manager", self._name):
            day = cal.iso(d)
            bars = self._new_bars(d, now)
            decided = self._ai_rec is not None
            if not trade and not decided:
                if not bars:
                    return False
                ended = now // 300 * 300   # the bar that ended last
                if now < ended + self.BAR_WAIT:
                    for s in self._book_symbols():
                        if s not in bars or bars[s][-1][0] + 300 < ended:
                            return False   # still to come
            rec = {"type": "intraday", "day": day, "now": now, "trade": trade, "model": self._cfg.model,
                   "rules": HOLD_RULES, "enabled": self._cfg.enabled, "hold": hold_settings_json(self._cfg.hold),
                   "bars5": bars, "capped": hold_capped(self._cfg.model, self._cfg.run_mode, self._cfg.production)}
            why = ""
            ok = True
            st = self._book.state()
            if trade:
                ai = self._cfg.model == "hold_ai"   # the AI's own plans only: no call here
                all_, why = self._src.plans()
                ok = all_ is not None
                all_ = all_ or []
                before = {}
                splits = self._book_splits(day, all_, before)
                pj, same, marks, from_ = [], [], {}, {}

                def mark(s):
                    self._mark_symbol(s, d, now, splits, before, marks, from_)
                if ai:
                    same.extend(sorted(st.positions))
                elif ok:
                    for p in step_plans(all_, self._book, now):
                        if p.id in st.positions and not p.closed_at(now):
                            same.append(p.id)
                        elif p.id in st.positions or not self._book.mine(p.id) or p.id in st.skipped:
                            pj.append(hold_plan_json(p))
                        else:
                            continue
                        mark(p.symbol)
                for k in sorted(st.positions):
                    mark(st.positions[k].plan.symbol)
                for k in sorted(st.tickets):
                    mark(st.tickets[k].symbol)
                if ai and decided:
                    for p in self._ai_new:
                        pj.append(hold_plan_json(p))
                        mark(p.symbol)
                rec["plans_ok"] = ai or ok
                if not ok and not ai:
                    rec["plans_error"] = why
                rec["plans"] = pj
                rec["plans_same"] = same
                rec["marks"] = marks
            if decided:
                rec["ai"] = self._ai_rec
                notes.append("%s: the AI's call of %s: %s, %s" % (
                    self._name, cal.hhmm(cal.to_et(now).minute), _jstr(self._ai_rec, "result"),
                    _jstr(self._ai_rec, "why")))
                self._ai_rec = None
                self._ai_new = []
            self._add_fills(rec, now, notes)
            self._add_halt(rec, now)
            append_jsonl(self._path("steps.jsonl"), rec)
            had = set(st.positions)
            self.apply(rec)
            self._save()
            self._write_status(now)
            if not trade:
                return True
            if self._trade_memory_on():
                self._memory_lookups(d, now, had)
            fresh = sum(1 for k in st.positions if k not in had)
            if fresh or not ok:
                notes.append("%s: hold pass %s: %d new plans%s" % (
                    self._name, cal.hhmm(cal.to_et(now).minute), fresh, "" if ok else " (plan book: %s)" % why))
            return True

    def open_step(self, d, now, notes, cycle_now=0):
        """The morning step at open_at (now = its own time). cycle_now (A223): the manager cycle's own time (0 = now).
        A hold_ai core on a model that can start a call without waiting starts its call at `now` and returns; each
        later cycle only polls it, and the step is made at the first cycle after the call ends."""
        with _actor("manager", self._name):
            if cycle_now < now:
                cycle_now = now
            day = cal.iso(d)
            ai = self._cfg.model == "hold_ai"
            if not self.start_done(d):
                self.start_step(d, notes)
            # the step's time: its own (open_at:20) while no 5-minute bar has begun since then; run later, the real
            # time: no order fills on a bar already gone by (A467)
            at = now if cycle_now - now <= 300 - now % 300 else \
                min(cycle_now, cal.from_et(d, hold_end_minute(self._cfg.hold, d)))
            # A223 / A233: see the C++ (hold_manager.cpp open_step): a running call is polled, a call cut by a restart is
            # "lost", no call starts once the day's call window has passed ("skipped")
            ai_rec = None
            ai_have = False
            mine = []
            if ai and self._ai_wait.active and self._ai_wait.day != day:   # left from an earlier day: stopped
                self._ai_model_abandon()
                self._ai_wait = _AiWait()
            if ai and self._ai_wait.active:
                rep = self._ai_call_ended(d, cycle_now)
                if rep is None:
                    return
                ai_rec = self._ai_finish(self._ai_wait.rec, rep, d, at, mine)
                ai_have = True
            elif ai and self._ai_started_day == day:
                ai_rec = {"result": "lost", "why": "the AI call was cut by a restart: not asked again today",
                          "cost_usd": self._cfg.ai.timeout_cost_usd, "cost_estimated": True}
                ai_have = True
            all_, why = self._src.plans()
            ok = all_ is not None
            all_ = all_ or []
            before_split = {}
            splits = self._book_splits(day, all_, before_split)
            st = self._book.state()
            if not ai:
                plans = step_plans(all_, self._book, at) if ok else []
            else:
                plans = [st.positions[k].plan for k in sorted(st.positions)]   # the AI adds its own below
            # the price each symbol is entered and sized at: the last 5-minute close by now, else the previous trading
            # day's close (the daily rule)
            marks, from_ = {}, {}
            if ai_have and self._ai_wait.active and at == now:   # the prices the AI was shown at its start
                marks = dict(self._ai_wait.marks)
                from_ = dict(self._ai_wait.from_)
            self._ai_wait = _AiWait()

            def mark(s):
                self._mark_symbol(s, d, at, splits, before_split, marks, from_)
            for p in plans:
                mark(p.symbol)
            for k in sorted(st.positions):
                mark(st.positions[k].plan.symbol)
            for k in sorted(st.tickets):   # the owner's manual tickets
                mark(st.tickets[k].symbol)
            if ai:
                if not ai_have:
                    ideas = step_plans(all_, self._book, at) if ok else []
                    for p in ideas:
                        mark(p.symbol)
                    latest = self._ai_latest_start(d)
                    prep = None
                    if self._cfg.enabled and cycle_now >= latest:
                        ai_rec = {"result": "skipped",
                                  "why": "too late for today's AI call: the call window ended at %s ET (the close less "
                                         "ai.timeout_sec); the next trading day's morning step calls"
                                         % cal.et_iso(latest)[11:16],
                                  "cost_usd": 0.0, "checked_at": cycle_now}
                    else:
                        r, prep = self._ai_prepare(d, at, ideas, marks, ok)
                        if prep is None:
                            ai_rec = r
                    if prep is not None:
                        prompt, c, folder = prep
                        model = self._ai_model()
                        rep = self._ai_start(model, prompt, c, folder, now)
                        if rep is True:
                            # running: recorded first (so a restart never asks again today), then polled
                            append_jsonl(self._path("steps.jsonl"),
                                         {"type": "ai_start", "day": day, "now": now, "started": cycle_now})
                            self._ai_started_day = day
                            self._ai_count_call(day)
                            self._ai_last = cycle_now
                            w = self._ai_wait
                            w.active, w.day, w.started, w.rec = True, day, cycle_now, r
                            w.marks, w.from_ = dict(marks), dict(from_)
                            notes.append("%s: hold morning %s: AI call started (polled, never waited on)"
                                         % (self._name, day))
                            return
                        self._ai_count_call(day)
                        ai_rec = self._ai_finish(r, rep, d, at, mine)
                for p in mine:
                    if self._book.mine(p.id):
                        continue
                    plans.append(p)
                    mark(p.symbol)
            capped = hold_capped(self._cfg.model, self._cfg.run_mode, self._cfg.production)
            rec = {"type": "open", "day": day, "now": at, "model": self._cfg.model, "rules": HOLD_RULES,
                   "enabled": self._cfg.enabled, "hold": hold_settings_json(self._cfg.hold),
                   "plans_ok": True if ai else ok, "plans": [hold_plan_json(p) for p in plans], "marks": marks,
                   "marks_from": from_, "capped": capped}
            bars = self._new_bars(d, at)
            if bars:
                rec["bars5"] = bars
            self._add_fills(rec, at, notes)
            if not ok:
                rec["plans_error"] = why
            if ai:
                rec["ai"] = ai_rec
                self._ai_last = max(self._ai_last, at)
            self._add_halt(rec, at)
            append_jsonl(self._path("steps.jsonl"), rec)   # first the inputs, then the step
            before = set(st.positions)
            self.apply(rec)
            self._save()
            if self._trade_memory_on():
                self._memory_lookups(d, at, before)   # shadow: after the step, never part of it
            notes.append("%s: hold morning %s: %d positions, %d orders%s%s" % (
                self._name, day, len(st.positions), len(self._book.open_orders()),
                "" if ok else " (plan book: %s)" % why, ", AI " + _jstr(ai_rec, "result") if ai else ""))

    # ---- hold_ai ----
    def _ai_start(self, model, prompt, c, folder, now):
        """True: a call started (polled later); else the ModelReply of a call made at once (a stub or a recorded
        reply)."""
        if _can_start(model):
            started, rep = model.start(prompt, c, folder, now)
            if started:
                return True
            return rep
        return model.decide(prompt, c, folder, now)

    def _ai_model_abandon(self):
        f = getattr(self._ai_model(), "abandon", None)
        if f:
            f()

    def _ai_call_ended(self, d, now):
        """The running call: polled (None while it runs), stopped at the close."""
        model = self._ai_model()
        if now < cal.from_et(d, hold_end_minute(self._cfg.hold, d)):
            done, rep = model.poll(now)
            return rep if done else None
        self._ai_model_abandon()
        rep = ModelReply(error="the AI call was still running at the close: stopped",
                         cost_usd=self._cfg.ai.timeout_cost_usd)
        rep.cost_estimated = True
        return rep

    def _ai_planned_times(self, d):
        a = self._cfg.ai
        out = []
        latest = self._ai_latest_start(d)
        if a.hold_call_times:   # A488: the times named, after the morning step
            out.append(cal.from_et(d, self._cfg.hold.open_at, 20))
            for m in a.hold_call_times:
                if m > self._cfg.hold.open_at and cal.from_et(d, m, 20) < latest:
                    out.append(cal.from_et(d, m, 20))
            return out
        every = a.hold_every_min if a.hold_every_min > 0 else 355 if hold_book_of(self._cfg) == "fam" else 60
        t = cal.from_et(d, self._cfg.hold.open_at, 20)
        while t < latest:
            out.append(t)
            t += every * 60
        return out

    def ai_call_times(self, d):
        """Today's: the AI's own choice (A488), else the planned ones."""
        return list(self._ai_chosen) if self._ai_chosen_day == cal.iso(d) else self._ai_planned_times(d)

    def ai_calls_left(self, d):
        """The day has as many calls as planned times, no more."""
        used = self._ai_used if self._ai_used_day == cal.iso(d) else 0
        return max(0, len(self._ai_planned_times(d)) - used)

    def _ai_count_call(self, day):
        if self._ai_used_day != day:
            self._ai_used = 0
        self._ai_used_day = day
        self._ai_used += 1

    def _ai_choose_calls(self, d, now, decision):
        """A488: the AI may choose the times of its calls still to come today ("next_calls"), as many as are left."""
        if not isinstance(decision, dict) or not isinstance(decision.get("next_calls"), list):
            return
        asked = decision["next_calls"]
        times = set()
        latest = self._ai_latest_start(d)
        for x in asked:
            if not isinstance(x, str):
                continue
            m = re.fullmatch(r"(\d{1,2}):(\d{1,2})", x)
            if not m:
                continue
            h, mi = int(m.group(1)), int(m.group(2))
            if h > 23 or mi > 59:
                continue
            t = cal.from_et(d, h * 60 + mi, 20)
            if now < t < latest:
                times.add(t)
        if not times and asked:
            return   # none of them can be kept: the times stay as they were
        self._ai_chosen_day = cal.iso(d)
        self._ai_chosen = sorted(times)[:self.ai_calls_left(d)]

    def ai_later(self, d, now, notes):
        """A468: the AI's later calls of the day (ai_call_times). Started, then polled by the next cycles; True: one has
        ended and its decision goes into the trading pass made now. A call that fails is not repeated."""
        if self._cfg.model != "hold_ai":
            return False
        day = cal.iso(d)
        if self._ai_wait.active:
            if self._ai_wait.day != day:   # left from an earlier day
                self._ai_model_abandon()
                self._ai_wait = _AiWait()
                return False
            rep = self._ai_call_ended(d, now)
            if rep is None:
                return False
            self._ai_new = []
            self._ai_rec = self._ai_finish(self._ai_wait.rec, rep, d, now, self._ai_new)
            self._ai_wait = _AiWait()
            return True
        if self._ai_lost_day:
            today = self._ai_lost_day == day
            self._ai_lost_day = ""
            if today:
                self._ai_rec = {"result": "lost", "why": "the AI call was cut by a restart: the next one is at its own "
                                "time", "cost_usd": self._cfg.ai.timeout_cost_usd, "cost_estimated": True}
                return True
        if not self._cfg.enabled or now >= self._ai_latest_start(d) or (self._halt_from and self._halt_from <= now):
            return False
        # A486: a late call (the manager was down at its time) also takes the place of a call that is due right after it
        times = self.ai_call_times(d)
        near = 0
        if self._ai_chosen_day != day:   # the AI's own times are kept as they are
            for i in range(1, len(times)):
                gap = (times[i] - times[i - 1]) // 2
                near = gap if i == 1 else min(near, gap)
        due = any(t <= now and t > self._ai_last and t - self._ai_last >= near for t in times)
        if not due or self.ai_calls_left(d) == 0:
            return False
        self._ai_last = now
        with _actor("manager", self._name):
            all_, _ = self._src.plans()
            ok = all_ is not None
            all_ = all_ or []
            before = {}
            splits = self._book_splits(day, all_, before)
            ideas = step_plans(all_, self._book, now) if ok else []
            marks, from_ = {}, {}
            for p in ideas:
                self._mark_symbol(p.symbol, d, now, splits, before, marks, from_)
            st = self._book.state()
            for k in sorted(st.positions):
                self._mark_symbol(st.positions[k].plan.symbol, d, now, splits, before, marks, from_)
            r, prep = self._ai_prepare(d, now, ideas, marks, ok)
            if prep is None:
                notes.append("%s: no AI call at %s: %s" % (self._name, cal.hhmm(cal.to_et(now).minute), _jstr(r, "why")))
                return False
            prompt, c, folder = prep
            rep = self._ai_start(self._ai_model(), prompt, c, folder, now)
            if rep is True:
                append_jsonl(self._path("steps.jsonl"), {"type": "ai_start", "day": day, "now": now, "started": now,
                                                         "later": True})
                self._ai_started_day = day
                self._ai_count_call(day)
                w = self._ai_wait
                w.active, w.day, w.started, w.rec = True, day, now, r
                return False
            self._ai_count_call(day)
            self._ai_new = []
            self._ai_rec = self._ai_finish(r, rep, d, now, self._ai_new)
            return True

    def _ai_latest_start(self, d):
        """A233: the last time of day d a call may start: the close less ai.timeout_sec."""
        return cal.from_et(d, hold_end_minute(self._cfg.hold, d)) - int(self._cfg.ai.timeout_sec)

    def _ai_cost_today(self, d):
        st = self._book.state()
        return st.ai_cost if st.ai_day == cal.iso(d) else 0.0

    def _ai_model(self):
        if self._ai_ext is not None:
            return self._ai_ext
        a = self._cfg.ai
        key = "%s|%s|%d|%s" % (a.backend, a.model, a.timeout_sec, a.timeout_cost_usd)
        if self._ai_own is None or key != self._ai_own_key:
            self._ai_own_key = key
            self._ai_own = make_hold_ai_model(self._cfg)
        return self._ai_own

    def _ai_memory_open(self):
        """The core's own AI memory, and the memories its ai.memory_share_from names (read only); opened again when
        those settings change (the next step uses them, no restart)."""
        a = self._cfg.ai
        key = ("on" if a.memory else "off") + "".join("|" + o for o in a.memory_share_from) + \
            "|%d|%d" % (a.max_notes_kb, a.max_setups_kb)
        if key == self._mem_key:
            return
        self._mem_key = key
        self._mem = None
        self._shared = []
        if not a.memory or not self._prod_data:
            return
        self._mem = open_ai_memory(self._prod_data, self._name, memory_caps(a))
        self._shared = [open_ai_memory(self._prod_data, o, memory_caps(a), True) for o in a.memory_share_from
                        if o != self._name]

    def _ai_prepare(self, d, now, ideas, marks, ideas_ok):
        """The first half of an AI call: (r, None) = no call (r holds the result: skipped, stopped, error); (r,
        (prompt, context, folder)) = ready."""
        a = self._cfg.ai
        cost = self._ai_cost_today(d)
        r = {"result": "", "why": "", "cost_usd": 0.0}

        def done(result, why):
            r["result"], r["why"] = result, why
            return r, None
        if not self._cfg.enabled:
            return done("skipped", "the core is disabled")
        if a.max_cost_usd_per_day > 0 and cost >= a.max_cost_usd_per_day:   # the daily AI cost cap
            return done("stopped", "max_cost_usd_per_day reached: no AI call today")
        prompt = read_text(os.path.join(self._prompt_dir, a.prompt_file)) if self._prompt_dir else None
        if not prompt:
            return done("error", "no prompt file " + a.prompt_file)
        self._ai_memory_open()
        model = self._ai_model()
        read = []
        if self._mem is not None and self._mem.folder():
            read.append(self._mem.folder())
        read.extend(m.folder() for m in self._shared if m.folder())
        have_table, no_table = _mt.refresh_market_table(self._osa_data, self._prod_data, now) \
            if _mt.refresh_market_table is not None else (False, "no market table in the twin")
        if have_table:
            read.append(_mt.market_table_dir(self._prod_data))
        learning = _mt.learning_context(self._prod_data) if _mt.learning_context is not None else None   # A472
        if learning is not None:
            read.append(_mt.learning_tables_dir(self._prod_data))
        model.set_read_paths(read)
        # the context: the plan book's plans as ideas, the book, the money and the caps that apply
        book = hold_book_of(self._cfg)
        st = self._book.state()
        ij = [{"ticker": p.symbol, "plan_id": p.id, "score": float(p.score), "entry_high": dollars(p.entry_high),
               "stop": dollars(p.stop), "targets": [{"price": dollars(x.price), "part": float(x.part)}
                                                    for x in p.targets],
               "max_hold": cal.et_iso(p.max_hold), "last": dollars(marks[p.symbol]) if p.symbol in marks else None}
              for p in ideas]
        pos = []
        for k in sorted(st.positions):
            p = st.positions[k]
            m = marks[p.plan.symbol] if p.plan.symbol in marks else self._book.mark_of(p.plan.symbol)
            t = [{"price": dollars(x.price), "part": float(x.part), "sold": ("t%d" % (i + 1)) in p.filled}
                 for i, x in enumerate(p.plan.targets) if x.price > 0]
            e = {"ticker": p.plan.symbol, "plan_id": k, "own_plan": p.plan.ai,
                 "side": "short" if p.is_short() else "long", "shares": p.shares, "targets": t,
                 "max_hold": cal.et_iso(p.plan.max_hold) if p.plan.max_hold < hold_no_end() else None,
                 "stop_check": "week_end" if p.plan.stop_rule == "weekly_close" else "every_bar",
                 "good_until": None if p.open else cal.et_iso(p.plan.entry_by)[:10], "setup": p.plan.setup,
                 "reason": p.plan.reason, "avg": dollars(p.avg()), "stop": dollars(p.stop), "waiting": not p.open,
                 "adopted": p.adopted, "last": dollars(m) if m > 0 else None, "exiting": p.exiting}
            e["sell" if p.is_short() else "buy"] = dollars(p.plan.entry_high)
            pos.append(e)
        # A462: the news and the facts of every stock in the ideas and the book, with each AI call
        syms = {p.symbol for p in ideas} | {p.plan.symbol for p in st.positions.values()}
        facts = dict(self._src.facts(syms) or {})
        news = hold_news(self._prod_data, syms, d, now)
        for s in sorted(syms):
            pf = hold_price_facts(lambda x, s=s: self._src.bar(s, x), d,
                                  marks[s] if s in marks else self._book.mark_of(s))
            if pf is not None:
                facts.setdefault(s, {})["price"] = pf
            if s in news:
                facts.setdefault(s, {})["news"] = news[s]
        spendable = st.cash - self._book.working_buys()
        c = {"schema": "hold_context/1", "core": self._name, "day": cal.iso(d), "now": cal.et_iso(now), "book": book,
             "ideas": ij, "ideas_ok": ideas_ok, "positions": pos, "facts": facts, "news_days": HOLD_NEWS_DAYS,
             "cash": dollars(st.cash)}
        if have_table:
            tt = _mt.market_table_time()
            c["market_table"] = {"folder": _mt.market_table_dir(self._prod_data),
                                 "files": ["by_change.csv", "by_dollar_volume.csv", "by_gap.csv", "all.csv"],
                                 "time": cal.et_iso(tt), "age_sec": now - tt}
        else:
            c["market_table"] = {"missing": no_table}
        if learning is not None:
            c["learning"] = learning
        c["calls"] = [cal.hhmm(cal.to_et(t).minute) for t in self.ai_call_times(d)]
        c["calls_left"] = max(0, self.ai_calls_left(d) - 1)   # after this one
        c["session"] = {"from": cal.hhmm(hold_start_minute(self._cfg.hold)),
                        "to": cal.hhmm(hold_end_minute(self._cfg.hold, d))}
        if not hold_capped(self._cfg.model, self._cfg.run_mode, self._cfg.production):
            c["risk"] = {"mode": "own", "cash": dollars(st.cash), "equity": dollars(self._book.equity()),
                         "buying_power": dollars(max(spendable, 0)),
                         "default_size_dollars": self._cfg.hold.plan_dollars, "ai_cost_today_usd": cost,
                         "max_cost_usd_per_day": a.max_cost_usd_per_day}
        else:
            c["risk"] = {"mode": "rules"}
            c["limits"] = hold_settings_json(self._cfg.hold)
        if self._mem is not None:
            c["memory"] = self._mem.read_context(a.memory_trades_in_context)
            if self._shared:
                c["shared_memory"] = [m.read_context(0) for m in self._shared]
        folder = os.path.join(self._folder, "ai", cal.iso(d))
        os.makedirs(folder, exist_ok=True)
        return r, (prompt, c, folder)

    def _ai_finish(self, r, rep, d, now, out):
        """The record of a finished call (r from _ai_prepare); its plans into `out`."""
        r = dict(r)

        def done(result, why):
            r["result"], r["why"] = result, why
            return r
        book = hold_book_of(self._cfg)
        r["cost_usd"] = rep.cost_usd
        if getattr(rep, "cost_estimated", False):
            r["cost_estimated"] = True   # a timed-out call: ai.timeout_cost_usd (A143)
        if not rep.ok:
            return done("error", rep.error)
        if not rep.fresh:
            return done("none", "no new decision")
        bad = validate_hold_plan(rep.decision)
        r["decision"] = rep.decision
        self._ai_choose_calls(d, now, rep.decision)
        if bad:
            return done("rejected", "malformed hold_plan/1: " + bad)
        dec = rep.decision
        if isinstance(dec.get("screen"), list) and self._prod_data and _mt.write_screen is not None:   # A469
            picks, bad_picks = _mt.clean_screen_picks(dec["screen"])
            ok, why = _mt.write_screen(self._prod_data, self._name, now, _mt.market_table_time(), picks,
                                       _jstr(dec, "screen_why"))
            r["screen"] = {"picks": len(picks), "left_out": bad_picks} if ok else {"error": why}
        if isinstance(dec.get("suggest"), list) and self._prod_data and _mt.write_suggestions is not None:   # A472
            lst, bad_ones = _mt.clean_suggestions(dec["suggest"])
            ok, why = _mt.write_suggestions(self._prod_data, self._name, now, lst)
            r["suggest"] = {"kept": len(lst), "left_out": bad_ones} if ok else {"error": why}
        if _mt.refresh_market_table is not None:   # the first prices of the stocks it chose: of now
            _mt.refresh_market_table(self._osa_data, self._prod_data, now)
        left = []
        out[:] = hold_ai_plans(dec, d, now, book, left, self._cfg.hold.extended_hours)
        if any(p.is_short for p in out) and _mt.borrow_list is not None:   # A470: written with the trade
            borrow = _mt.borrow_list(self._osa_data)
            for p in out:
                if p.is_short and p.symbol in borrow:
                    p.borrow = borrow[p.symbol]
        ids = set()   # a stock named again by a later call of the day is a new plan
        for p in out:
            first = "ai-%s-%s" % (cal.iso(d), p.symbol)
            n = 2
            while self._book.mine(p.id) or p.id in ids:
                p.id = "%s-%d" % (first, n)
                n += 1
            ids.add(p.id)
        if left:
            r["left_out"] = left
        return done("ok", "%d plans%s" % (len(out), ", %d not an order" % len(left) if left else ""))

    def _ai_after_close(self, d, now, notes, again=False):
        """After the evening step: its closed trades to its memory, then the daily review (recorded as an ai_review
        step)."""
        self._ai_memory_open()
        if self._mem is None:
            return
        day = cal.iso(d)
        realized = 0.0
        for c in self._book.state().closed:   # the AI plans closed today, once each (by the record id)
            if not c.ai or c.closed != day:
                continue
            realized += dollars(c.realized)
            if c.invested <= 0:
                continue
            t = TradeRecord(core=self._name, model="hold_ai", day=day, symbol=c.symbol, setup=c.setup or "untagged",
                            entry_bucket="open", price_band="unknown", gap_bucket="unknown", rvol_bucket="unknown",
                            news="unknown")
            t.side = "short" if c.is_short else "long"
            ed = cal.parse_date(c.entered)
            t.entered = cal.from_et(ed, 570) if ed is not None else 0
            t.closed = now
            t.hold_min = (now - t.entered) // 60 if t.entered else 0
            t.pnl = dollars(c.realized)
            if c.risk > 0:
                t.r_mult = c.realized / c.risk
            t.source = "osa"
            self._mem.add_trade(t)
        if not self._cfg.ai.memory:
            return
        # A490: every call of the day, what became of its plans, and the fills
        proposals = 0
        decisions, fills, refused = [], [], []
        recs, _ = read_jsonl(self._path("steps.jsonl"))
        for r in recs:
            if not isinstance(r, dict) or r.get("day") != day or not isinstance(r.get("ai"), dict):
                continue
            a = r["ai"]
            x = {"time": cal.et_iso(jvalue(r, "now", 0)), "result": _jstr(a, "result"), "why": _jstr(a, "why")}
            if "decision" in a:
                x["decision"] = a["decision"]
                if isinstance(a["decision"], dict) and isinstance(a["decision"].get("plans"), list):
                    proposals += len(a["decision"]["plans"])
            if "left_out" in a:
                x["left_out"] = a["left_out"]
            decisions.append(x)
        jrecs, _ = read_jsonl(self._path("journal.jsonl"))
        for r in jrecs:
            if not isinstance(r, dict) or _jstr(r, "time")[:10] != day:
                continue
            t = _jstr(r, "type")
            if t == "fill":
                fills.append(r)
            elif t in ("refused", "skip", "wait", "ai_not_taken"):
                refused.append(r)
        review = read_text(os.path.join(self._prompt_dir, self._cfg.ai.review_prompt_file)) \
            if self._prompt_dir else None
        if review is None:
            return
        inp = MemoryReviewInput(core=self._name, day=day, now=now, realized_today=realized, proposals=proposals,
                                cost_today=self._ai_cost_today(d))
        st = self._book.state()
        holding = []
        for k in sorted(st.positions):   # A281: the holds still open at the review
            p = st.positions[k]
            if p.open and p.shares > 0:
                holding.append({"symbol": p.plan.symbol, "side": "short" if p.is_short() else "long", "qty": p.shares,
                                "avg": dollars(p.cost) / float(p.shares), "last": dollars(self._book.mark_of(p.plan.symbol)),
                                "stop": dollars(p.stop), "entered": p.entered, "setup": p.plan.setup,
                                "reason": p.plan.reason})
        inp.again, inp.decisions, inp.fills, inp.refused, inp.holding = again, decisions, fills, refused, holding
        # A223 (as A181): the review is started, never waited on, where the model can; ai_poll polls it
        self._review_job = MemoryReviewJob()
        if begin_memory_review(self._ai_model(), self._mem, self._shared, review, self._cfg.ai, inp, self._review_job):
            self._review_wait = True
            self._review_day = day
            self._review_started = cal.iso(cal.to_et(now).date)
            notes.append("%s: AI memory review %s started (polled, never waited on)" % (self._name, day))
            return
        self._ai_review_done(d, now, self._review_job.out, notes)

    def _ai_review_done(self, d, now, res, notes):
        day = cal.iso(d)
        if res.already:
            return
        rec = {"type": "ai_review", "day": day, "now": now, "result": res.result, "why": res.why,
               "cost_usd": res.cost_usd}
        if res.version:
            rec["version"] = res.version
        append_jsonl(self._path("steps.jsonl"), rec)
        self.apply(rec)
        self._book.journal({"type": "ai_review", "result": res.result, "why": res.why, "cost_usd": res.cost_usd}, now)
        self._save()
        notes.append("%s: AI memory review %s: %s" % (self._name, day, res.result))

    def ai_review_again(self, now, notes):
        """A490: the owner asked for the last day's review again (review_again_path)."""
        path = self._path("review_again.json")
        if self.ai_running() or not os.path.exists(path):
            return   # one at a time: it waits for a call or a review that is running
        try:
            os.remove(path)
        except OSError:
            pass
        st = self._book.state()
        open_day = max(st.last_open, st.last_start) > st.last_close
        d = cal.parse_date(st.last_close) if st.last_close else None
        if self._cfg.model != "hold_ai" or not self._cfg.ai.memory or open_day or d is None:
            notes.append("%s: AI memory review not run again: %s" % (
                self._name, "the trading day has begun" if open_day else
                "no AI memory" if self._cfg.model != "hold_ai" or not self._cfg.ai.memory else "no closed day"))
            return
        self._ai_after_close(d, now, notes, True)

    def ai_poll(self, now, notes):
        """A223: the evening review started by close_step, polled each cycle (the manager calls this every cycle)."""
        if not self._review_wait:
            return
        d = cal.parse_date(self._review_day)
        if cal.iso(cal.to_et(now).date) != self._review_started:   # still running at the day end: stopped
            self._ai_model_abandon()
            r = ModelReply(error="the review was still running at the day end: stopped")
        else:
            done, r = self._ai_model().poll_review(now)
            if not done:
                return
        self._review_wait = False
        if self._mem is None:
            return
        self._ai_review_done(d, now, end_memory_review(self._mem, self._review_job, r), notes)

    # ---- the evening step ----
    def close_step(self, d, now, force, notes):
        """False: no bar for the day yet (waits, unless force)."""
        with _actor("manager", self._name):
            st = self._book.state()
            syms = self._book_symbols()
            bars, fallback = {}, []
            bars5 = self._new_bars(d, now)
            any_ = False
            for s in sorted(syms):
                b = self._src.bar(s, d)
                if b is not None:
                    bars[s] = bar_json(b)
                five = s in bars5 or s in st.fed
                if not five:
                    fallback.append(s)   # no 5-minute bars in the feed today: the daily rule
                any_ = any_ or five or s in bars
            if syms and not any_ and not force:
                return False   # the day's bars are not there yet
            all_, why = self._src.plans()
            ok = all_ is not None
            pj = [hold_plan_json(p) for p in step_plans(all_, self._book, now)] if ok else []
            rec = {"type": "close", "day": cal.iso(d), "now": now, "model": self._cfg.model, "rules": HOLD_RULES,
                   "enabled": self._cfg.enabled, "hold": hold_settings_json(self._cfg.hold), "plans_ok": ok,
                   "plans": pj, "bars": bars, "bars5": bars5, "daily_fallback": fallback,
                   "symbols_without_bar": len(syms) - len(bars)}
            if not ok:
                rec["plans_error"] = why
            self._add_fills(rec, now, notes)
            self._add_halt(rec, now)
            append_jsonl(self._path("steps.jsonl"), rec)
            self.apply(rec)
            self._no_bar_day = cal.iso(d)
            self._no_bar = [x for x in sorted(syms) if x not in bars and x not in bars5 and x not in st.fed]
            self._fallback_day = cal.iso(d)
            self._fallback = list(fallback)
            self._save()
            if self._trade_memory_on():
                self._memory_record(now)
            if self._cfg.model == "hold_ai":
                self._ai_after_close(d, now, notes)
            self._write_status(now)
            notes.append("%s: hold evening %s: equity %s, %d positions%s%s" % (
                self._name, cal.iso(d), dumps(dollars(self._book.equity())), len(st.positions),
                ", %d symbols without a bar" % (len(syms) - len(bars)) if len(syms) > len(bars) else "",
                ", %d on the daily rule (no 5-minute bars)" % len(fallback) if fallback else ""))
            return True

    def status(self, now):
        s = self._book.equity_json()
        st = self._book.state()
        s.update({"core": self._name, "model": self._cfg.model, "enabled": self._cfg.enabled,
                  "last_open": st.last_open, "last_close": st.last_close})
        if st.last_bars:
            s["last_bars"] = cal.et_iso(st.last_bars)   # the 5-minute bars were read
        if st.last_trade:
            s["last_pass"] = cal.et_iso(st.last_trade)   # the last trading pass
        s["steps"] = st.steps
        s["checked_at"] = cal.et_iso(now)
        if self._cfg.model == "hold_ai":
            s["ai_running"] = self.ai_running()   # A223
        if self._halt_from:
            s["halt"] = {"from": cal.et_iso(self._halt_from), "why": self._halt_why}
        # the symbols of the last evening step that had no 5-minute bars in the feed (the daily rule)
        s["daily_fallback_day"] = self._fallback_day
        s["daily_fallback_count"] = len(self._fallback)
        s["daily_fallback"] = list(self._fallback)
        if self._trade_memory_on():
            s["memory"] = {"mode": "shadow", "day": self._mem_day, "lookups": self._mem_lookups,
                           "poor": self._mem_poor, "applied": 0, "recorded": self._mem_recorded}
        return s

    # ---- trade_memory (shadow) ----
    def _trade_memory_on(self):
        return self._tmem is not None and self._cfg.memory.enabled and self._cfg.model in ("tam_rules", "fam_rules")

    def _regime_of(self, day):
        r = self._regime(day) if self._regime else "unknown"
        return r or "unknown"

    def _memory_lookups(self, d, now, before):
        """The shadow lookup of the plans adopted by the day's morning step (ids not in `before`)."""
        m = self._cfg.memory
        day = cal.iso(d)
        if self._mem_day != day:
            self._mem_day = day
            self._mem_lookups = self._mem_poor = 0
        regime = ""
        st = self._book.state()
        for pid in sorted(st.positions):
            p = st.positions[pid]
            if pid in before or p.adopted != day:
                continue
            if not regime:
                regime = self._regime_of(day)
            q = TradeRecord(core=self._name, model=self._cfg.model, symbol=p.plan.symbol, plan_id=pid,
                            setup=p.plan.rating.lower() if p.plan.rating else "unknown",
                            score_band=score_band(p.plan.score), entry_bucket="open",
                            price_band=price_band(dollars(p.plan.entry_high)), gap_bucket="unknown",
                            rvol_bucket="unknown", news="unknown", regime=regime, entry_day=day)
            stats = self._tmem.lookup(q, m.keys, d, m.lookback_days)   # closed holds of earlier days only
            v = memory_verdict(m, stats)
            v.applied = False   # shadow only on a hold core: the plan, its orders and its size stay as they are
            self._mem_lookups += 1
            if v.verdict == "poor":
                self._mem_poor += 1
            append_jsonl(self._path("decisions.jsonl"), {
                "type": "memory", "day": day, "time": cal.et_iso(now), "plan_id": pid, "symbol": q.symbol,
                "model": q.model, "mode": "shadow", "keys": {k: q.key(k) for k in m.keys}, "stats": stats.to_json(),
                "verdict": v.verdict, "action": v.action, "applied": False, "lookback_days": m.lookback_days,
                "min_samples": m.min_samples})

    def _memory_record(self, now):
        """Closed holds -> the store (by record id: once each)."""
        for c in self._book.state().closed:
            if c.ai or c.invested <= 0:
                continue   # never bought: nothing to learn from (hold_ai: its own memory)
            cd = cal.parse_date(c.closed)
            if cd is None:
                continue
            r = TradeRecord(core=self._name, model=self._cfg.model, day=c.closed, symbol=c.symbol, plan_id=c.plan_id)
            r.closed = cal.from_et(cd, cal.close_minute(cd))   # the close of its day: the same id on every scan
            if self._tmem.has(r.id()):
                continue
            ed = cal.parse_date(c.entered)
            r.entry_day = c.entered if ed is not None else "unknown"
            r.setup = c.rating.lower() if c.rating else "unknown"
            r.score_band = score_band(c.score)
            r.entry_bucket = "open"
            r.price_band = price_band(dollars(c.invested) / c.bought) if c.bought > 0 else "unknown"
            r.gap_bucket = r.rvol_bucket = r.news = "unknown"
            r.regime = self._regime_of(c.entered) if ed is not None and self._regime else "unknown"
            r.entered = cal.from_et(ed, 570) if ed is not None else 0
            r.hold_min = (r.closed - r.entered) // 60 if r.entered else 0
            r.hold_days = cal.days_from_civil(cd) - cal.days_from_civil(ed) if ed is not None else -1
            r.pnl = dollars(c.realized)
            r.r_mult = c.realized / c.risk if c.risk > 0 else 0.0
            r.exit_reason = c.reason or "unknown"
            r.source = "osa"
            if self._tmem.add(r)[0]:
                self._mem_recorded += 1


def _jstr(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else ""


def hold_symbols_path(prod_data, suffix=""):
    """$OSA_PUBLIC_DATA/var/hold/hold_symbols.json (A210: suffix "_ai": the ai group's manager's file; the market
    feed reads both)."""
    return os.path.join(prod_data, "var", "hold", "hold_symbols%s.json" % suffix)


class HoldManagerOptions:
    def __init__(self, prod_data="", osa_data="", prompt_dir=""):
        self.prod_data = prod_data        # $OSA_PUBLIC_DATA
        self.osa_data = osa_data    # the engine's data (read-only)
        self.prompt_dir = prompt_dir   # hold_ai's prompts ("" = no prompt, no AI decision)


class HoldManager:
    def __init__(self, host, o):
        self._host = host
        self._o = o
        self._cores = {}
        self._own = {}
        self._sources = {}
        self._ai_models = {}
        self._waiting = {}   # core -> the day its evening step is waiting for bars (one note)
        self._tmem = None
        self._regime = None
        self._halt_from = 0
        self._halt_why = ""
        self._symbols_written = ""
        self._warnings = {}
        self._failed = {}    # A183
        self._owner = None   # A210
        self._suffix = ""

    def cores(self):
        return self._cores

    def warnings(self):
        """A436: core -> (the day, what its last evening step could not check: symbols it holds or works with no
        price bar)."""
        return self._warnings

    def failed(self):
        """A183: the hold cores whose step raised this cycle: core -> the error. One core's error does not stop the
        cores after it (each is retried next cycle)."""
        return self._failed

    def set_owner(self, owner, symbols_suffix):
        """A210: a group manager steps only the hold cores it owns (owner(name, state) -> bool; None: every one) and
        writes its own symbols file (hold_symbols_path(prod_data, suffix))."""
        self._owner = owner
        self._suffix = symbols_suffix

    def _mine(self, name, st):
        return self._owner is None or self._owner(name, st)

    def set_halt(self, from_, why):
        """HALT for every hold core from `from_` (0 = none)."""
        self._halt_from, self._halt_why = from_, why

    def set_source(self, core, src):
        """For tests: hand a core its source (else the core reads the engine's files under osa_data)."""
        self._sources[core] = src

    def set_ai_model(self, core, m):
        """For tests: a hold_ai core's AI model (a stub or recorded model)."""
        self._ai_models[core] = m

    def set_trade_memory(self, m, regime=None):
        """trade_memory's shared store for the rules hold cores (None: none). regime: the market regime of a day (None:
        market_regime on the engine's feed, kept in <prod_data>/regime)."""
        self._tmem, self._regime = m, regime

    def wants_trade_memory(self):
        """A good tam_rules / fam_rules core has its memory block enabled (the store is needed)."""
        return any(st.good and st.cfg.model in ("tam_rules", "fam_rules") and st.cfg.memory.enabled and
                   self._mine(k, st) for k, st in self._host.cores().items())

    def cycle(self, now, begin_host_cycle=True):
        """One manager cycle at `now`. begin_host_cycle: read the core.json files first."""
        notes = []
        if begin_host_cycle:
            for c in self._host.begin_cycle(now, "hold"):
                notes.append("%s: %s%s" % (c.core, c.action, " - " + c.detail if c.detail else ""))
        et = cal.to_et(now)
        seen = set()
        prod = self._host.production()
        self._failed = {}
        self._warnings = {}
        cores = self._host.cores()
        for name in sorted(cores):
            st = cores[name]
            if not st.good or not is_hold_model(st.cfg.model):
                continue
            if not self._mine(name, st):
                continue   # A210: the other group's manager steps it
            seen.add(name)
            # A183: each hold core's step is contained: an error (a bad file, a source that raises) is that core's,
            # noted and retried next cycle; the cores after it still run
            try:
                self._cycle_core(name, st, now, et, prod, notes)
            except Exception as e:   # noqa: BLE001 - the engine catches std::exception here
                self._failed[name] = str(e) or type(e).__name__
                notes.append("%s: hold step failed (%s): retried next cycle" % (name, self._failed[name]))
        for k in [k for k in self._cores if k not in seen]:
            del self._cores[k]
        self._write_hold_symbols()
        return notes

    def _cycle_core(self, name, st, now, et, prod, notes):
        m = hold_book_of(st.cfg)
        src = self._sources.get(name)
        if src is None:
            want = OsaHoldSource(self._o.osa_data, m, st.cfg.osa_core)
            have = self._own.get(name)
            if have is None or have.plan_path() != want.plan_path():
                self._own[name] = want
            src = self._own[name]
        c = self._cores.get(name)
        if c is None:
            c = HoldCore(name, os.path.join(self._o.prod_data, "cores", name, "hold"), st.cfg, src)
            c.set_ai_env(self._o.prod_data, self._o.prompt_dir, self._o.osa_data)
            c.load(notes)
            self._cores[name] = c
        c.set_config(st.cfg)        # the newest good core.json, every cycle (a model or book change: the next step)
        c.set_production(name == prod)
        c.set_halt(self._halt_from, self._halt_why)
        c.set_source(src)
        if name in self._ai_models:
            c.set_ai_model(self._ai_models[name])
        if self._tmem is not None:
            rg = self._regime
            if rg is None:
                from osa.cores.regime import market_regime
                od, prod_root = self._o.osa_data, self._o.prod_data

                def rg(day, od=od, prod_root=prod_root):
                    x = cal.parse_date(day)
                    return market_regime(od, prod_root, x).label if x is not None else "unknown"
            c.set_trade_memory(self._tmem, rg)
        else:
            c.set_trade_memory(None, None)
        hold = st.cfg.hold
        # A436: a day whose evening step never ran (the manager was down past midnight) is closed first: its orders
        # fill on its own bars, before the next morning step throws them away
        bst = c.book().state()
        last_open = max(bst.last_open, bst.last_start)
        open_day = cal.parse_date(last_open) if last_open else None
        if open_day is not None and last_open < cal.iso(et.date) and bst.last_close < last_open:
            c.close_step(open_day, cal.from_et(open_day, hold_end_minute(hold, open_day) + hold.close_delay_min),
                         True, notes)
            notes.append("%s: the evening of %s was missed: closed now on its own bars" % (name, last_open))
        d = et.date
        trading = cal.is_trading_day(d)
        # the shares held: their stops, targets and exits work from the open (before a manual order of today is read)
        if trading and c.active() and not c.start_done(d) and now >= cal.from_et(d, hold_start_minute(hold)):
            c.start_step(d, notes)
        asked = False
        # the owner's manual orders, in id order (a hold core takes them any time: while the market is open the
        # trading pass right after them carries them out, else the next morning step)
        core_dir = os.path.join(self._o.prod_data, "cores", name)
        for f in manual_request_files(core_dir):
            q, why = read_json(f)
            res = c.manual(q, now) if q is not None else {"status": "error", "reason": why}
            answer_manual_request(core_dir, f, q, res)
            asked = True
            notes.append("%s: manual %s %s: %s" % (name, _jstr(q, "action") or "?", _jstr(q, "symbol"),
                                                  res.get("status", "")))
        if c.no_bar():
            self._warnings[name] = (c.no_bar_day(), "no price bar on %s for %s: its orders, stop and targets were "
                                    "not checked that day" % (c.no_bar_day(), ", ".join(c.no_bar())))
        c.ai_review_again(now, notes)
        c.ai_poll(now, notes)   # A223: a review that is running: polled, never waited on
        if not trading or not c.active():
            return
        # the morning step at open_at:20: its orders work from the next 5-minute bar, and the price it reads is the
        # last bar closed by then
        open_t = cal.from_et(d, hold.open_at, 20)
        close_t = cal.from_et(d, hold_end_minute(hold, d) + hold.close_delay_min)
        if now >= open_t and not c.open_done(d):
            c.open_step(d, open_t, notes, now)
        if c.start_done(d) and not c.close_done(d) and now < close_t:
            pass_ = False
            ai = c.open_done(d) and c.ai_later(d, now, notes)
            if c.open_done(d) and now < cal.from_et(d, hold_end_minute(hold, d)):
                pass_ = asked or ai
                last = max(c.book().state().last_trade, open_t)
                for t in hold_pass_times(m, d, hold.extended_hours):
                    pass_ = pass_ or (last < t <= now)
            c.intraday_step(d, now, pass_, notes)
        if now >= close_t and c.open_done(d) and not c.close_done(d):
            force = now >= cal.from_et(d, 20 * 60)
            if c.close_step(d, close_t, force, notes):
                self._waiting.pop(name, None)
            elif self._waiting.get(name) != cal.iso(d):
                self._waiting[name] = cal.iso(d)
                notes.append("%s: hold evening %s waits for the day's bars (at 20:00 it runs with what is there)"
                             % (name, cal.iso(d)))

    def hold_symbols(self):
        """Every hold book's open-position and adopted-plan symbols ({"schema": "hold_symbols/1", "symbols": [...],
        "cores": {core: [...]}}), for the market feed's one 5-minute feed."""
        per, all_ = {}, set()
        for k in sorted(self._cores):
            mine = sorted({p.plan.symbol for p in self._cores[k].book().state().positions.values()})
            per[k] = mine
            all_.update(mine)
        return {"schema": "hold_symbols/1", "symbols": sorted(all_), "cores": per}

    def _write_hold_symbols(self):
        """Written only when it changes."""
        if not self._o.prod_data:
            return
        text = dump1(self.hold_symbols()) + "\n"
        if text == self._symbols_written:
            return
        path = hold_symbols_path(self._o.prod_data, self._suffix)
        if read_text(path) == text:
            self._symbols_written = text
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if atomic_write(path, text)[0]:
            self._symbols_written = text

    def status(self, now):
        return {k: c.status(now) for k, c in self._cores.items()}
