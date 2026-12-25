# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Runs one core over one day from a MarketSource, minute by minute, 04:00-20:00 US Eastern. Each minute:
  1. every symbol's bar for that minute goes to the broker (fills) and then to the strategy
  2. the plan rows written by the end of the minute go to the strategy
  3. the strategy's once-a-minute step (retries, the AI model's cadence)
  4. at flatten_at (min with the close - 5; every core) and post_flatten_at (an extended-hours core's post-session
     entries) every order is cancelled and every share sold (a window: the first minute at or past it, once a day)
Before step 1 of every minute a ConfigFeed, when given, hands over a changed core.json: it is swapped in for this
cycle, no restart. A disabled core places no new entry (its working entries are cancelled; shares held keep their
exits); enabled again, it trades again. At 20:00 anything still held is closed at its last price and the day's
snapshot is written; an AI core in virtual carries its longs into the next session instead."""
import os
import shutil

from osa.broker import OrderIntent, OrderType, Purpose, purpose_name
from osa.calendar import market as cal
from osa.core.json_io import read_jsonl, read_text, write_allowed
from osa.core.types import Dir, Side, dollars
from osa.trading import audit_hooks as audit
from osa.trading.session import (GateMode, Session, carried_for_next_bar, carried_out, gate_mode, post_flatten_minute,
                                 regular_flatten_minute)
from osa.trading.strategy import MarketBook, StrategyContext

from .ai_trader import AiTraderStrategy, make_model
from .edge_rules import make_edge_strategy
from .manual_orders import apply_manual_request, parse_manual_request
from .regime import Regime, daily_stats_from_json
from .short_rules import ShortRulesStrategy
from .simple_rules import SimpleRulesStrategy, SimpleShortStrategy
from .sip_rules import SipRulesStrategy


class DaySummary:
    def __init__(self, core="", day=""):
        self.core, self.day = core, day
        self.fills = self.round_trips = self.wins = self.losses = self.refusals = 0
        self.realized = 0
        self.trades = []    # [{symbol, pnl}]
        self.carried = []   # [{symbol, qty, cost, last}] held into the next session (written only when any)

    def to_json(self):
        j = {"core": self.core, "day": self.day, "fills": self.fills, "round_trips": self.round_trips,
             "wins": self.wins, "losses": self.losses, "refusals": self.refusals,
             "realized": float(dollars(self.realized)), "trades": self.trades}
        if self.carried:
            j["carried"] = self.carried
        return j


class ConfigFeed:
    """The start of each minute cycle: (True, new config, its changed keys) when the core's config changed."""

    def poll(self, now):
        return False, None, None


class HostConfigFeed(ConfigFeed):
    """The feed for one core from a CoreHost (each poll is one host cycle)."""

    def __init__(self, host, core, cycle="minute"):
        self.host, self.core, self.cycle = host, core, cycle

    def poll(self, now):
        got, cfg, changes = False, None, None
        for c in self.host.begin_cycle(now, self.cycle):
            if c.core != self.core or c.action == "refused":
                continue
            st = self.host.core(self.core)
            if st is None:
                continue   # removed: the day goes on with the config it has
            cfg, changes, got = st.cfg, c.changes, True
        return got, cfg, changes


def make_strategy(cfg, src, day, folder, prompt_dir=""):
    short = cfg.trade.plan_side == "short"
    if cfg.model == "sip_rules" and short:
        return ShortRulesStrategy()
    if cfg.model == "simple_rules" and short:
        r = src.regime_info(day)
        return SimpleShortStrategy(Regime.from_json(r) if isinstance(r, dict) else Regime(), None,
                                   daily_stats_from_json(src.daily_info(day)))
    if cfg.model == "sip_rules":
        return SipRulesStrategy(None, daily_stats_from_json(src.daily_info(day)))
    if cfg.model == "simple_rules":
        r = src.regime_info(day)
        return SimpleRulesStrategy(Regime.from_json(r) if isinstance(r, dict) else Regime())
    if cfg.model == "edge_rules":
        return make_edge_strategy(cfg.edge_setup, folder, cal.iso(day))
    prompt = ""
    if prompt_dir:
        prompt = read_text(os.path.join(prompt_dir, cfg.ai.prompt_file)) or ""
    if prompt and cfg.ai.prompt_note:
        prompt += "\n" + cfg.ai.prompt_note + "\n"   # the operators' note
    ai_folder = os.path.join(folder, "ai") if folder else ""
    if ai_folder and write_allowed(ai_folder):
        os.makedirs(ai_folder, exist_ok=True)
    return AiTraderStrategy(make_model(cfg, src.decisions(day)), prompt, ai_folder)


class DayRunner:
    """One core's day, one minute at a time. minute(m): the bars of minute m (US Eastern minute of the day), then the
    plan rows seen by its end. finish(): 20:00."""

    def __init__(self, cfg, day, folder, st, feed=None, fresh=True):
        self._session = Session(cfg, folder, day)
        self.st = st
        self.feed = feed
        self.day = day
        self.book = MarketBook()
        self.enabled = cfg.enabled or feed is None
        self.sum = DaySummary(cfg.name, cal.iso(day))
        self._last_minute = -1
        self.held = False          # A268
        self.reg_flat_done = self.post_flat_done = False   # each day-end sale once (the flatten window)
        self.on_broker_change_fn = None
        self.pending_broker = None
        self.on_model_change_fn = None
        self.pending_model = None
        if fresh and folder:
            for n in ("journal.jsonl", "decisions.jsonl"):
                p = os.path.join(folder, n)
                if write_allowed(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass

    def session(self):
        return self._session

    def last_minute(self):
        return self._last_minute

    def on_broker_change(self, f):
        """A broker / run_mode change is applied only while the core is flat (the twin runs virtual only)."""
        self.on_broker_change_fn = f

    def broker_change_pending(self):
        return self.pending_broker is not None

    def on_model_change(self, f):
        """A model or plan_side change is applied on the next cycle while the core is flat: f builds the new strategy
        (None: refused). Without a callback (replays) the change waits for the next day's start."""
        self.on_model_change_fn = f

    def model_change_pending(self):
        return self.pending_model is not None

    def flat(self):
        d = self._session.day_state()
        if any(p.qty != 0 for p in d.positions.values()) or any(p.qty != 0 for p in d.shorts.values()):
            return False
        return not self._session.open_orders()

    def _ctx(self, now):
        return StrategyContext(self._session, self.book, now)

    def _poll_feed(self, now):
        got, nxt, changes = self.feed.poll(now)
        if not got:
            return
        nxt = _copy(nxt)
        detail = ""
        cur = self._session.config()
        if nxt.model == cur.model and nxt.trade.plan_side == cur.trade.plan_side:
            if self.pending_model is not None:
                detail = "the pending model change is withdrawn (the file is back to %s)" % cur.model
            self.pending_model = None
        elif self.on_model_change_fn is None:
            detail = ("the model / plan_side change waits for the next day's start (this day keeps %s / %s)"
                      % (cur.model, cur.trade.plan_side))
            nxt.model, nxt.trade.plan_side = cur.model, cur.trade.plan_side
        elif self.flat():
            ns = self.on_model_change_fn(nxt)
            self.pending_model = None
            if ns is not None:
                self.st = ns
                detail = "model now %s / %s (the core was flat)" % (nxt.model, nxt.trade.plan_side)
            else:
                detail = "the model change was refused (the old model stays)"
                nxt.model, nxt.trade.plan_side = cur.model, cur.trade.plan_side
        else:
            self.pending_model = nxt
            detail = ("model %s / %s pending until the core is flat (keeps %s / %s)"
                      % (nxt.model, nxt.trade.plan_side, cur.model, cur.trade.plan_side))
            nxt = _copy(nxt)
            nxt.model, nxt.trade.plan_side = cur.model, cur.trade.plan_side
        cur = self._session.config()
        if nxt.broker != cur.broker or nxt.run_mode != cur.run_mode:
            if self.flat():
                if self.on_broker_change_fn is not None:
                    self.on_broker_change_fn(nxt)
                self.pending_broker = None
            else:
                self.pending_broker = nxt
                detail += ("" if not detail else "; ") + (
                    "broker %s / run_mode %s pending until the core is flat (keeps %s / %s)"
                    % (nxt.broker, nxt.run_mode, cur.broker, cur.run_mode))
                nxt = _copy(nxt)
                nxt.broker, nxt.run_mode = cur.broker, cur.run_mode
        self._session.apply_config(nxt, changes, now, detail)
        if self.enabled and not nxt.enabled:
            self.st.on_disable(self._ctx(now))
        self.enabled = nxt.enabled

    def news_wake(self, m, detail):
        """A250b: a strong news item for minute m; a disabled core does not take it."""
        if not self.enabled:
            return
        self.st.on_news_wake(self._ctx(cal.from_et(self.day, m)), detail)

    def hold_entries(self, held, m, why):
        """A268: a core whose day threw takes no new entry (its working entries are cancelled, as when disabled) while
        its positions keep their exits; released when the manager tries the entries again."""
        if held == self.held:
            return
        now = cal.from_et(self.day, m)
        if held and self.enabled:
            self.st.on_disable(self._ctx(now))
        self.held = held
        self._session.decision({"type": "entries_held", "held": held, "why": why}, now)

    def entries_held(self):
        return self.held

    def history(self, bars):
        """A282: bars before a symbol's first minute: added to the strategy's bars only (nothing is traded)."""
        for sym, b in bars:
            self.book.add(sym, b)

    def late_bars(self, m, bars):
        """A199: bars that landed after their minute was traded, applied before minute m: exits only."""
        now = cal.from_et(self.day, m) + 60
        n = 0
        for sym, b in bars:
            fills = self._session.exits_on_late_bar(sym, b)
            ctx = self._ctx(now)
            for f in fills:
                self.sum.fills += 1
                n += 1
                self.st.on_fill(ctx, f)
        return n

    def quote_exits(self, m, quotes, would=None):
        """A214: the quotes of held symbols that had no bar in minute m, before minute m's bars: exits only."""
        start = cal.from_et(self.day, m)
        now = start + 60
        n = 0
        for q in quotes:
            w = []
            fills = self._session.exits_on_quote(q, start, w)
            if would is not None:
                would.extend(w)
            ctx = self._ctx(now)
            for f in fills:
                self.sum.fills += 1
                n += 1
                self.st.on_fill(ctx, f)
        return n

    def minute(self, m, bars, rows, lst=None):
        """lst (A258): the whole plan list of a new file version due this minute (None: none), handed to the
        strategy (on_list) before the new rows."""
        start = cal.from_et(self.day, m)
        now = start + 60
        if self.feed is not None:   # the start of the model cycle: a changed core.json applies now
            self._poll_feed(now)
        if self.pending_broker is not None and self.flat():
            c = _copy(self._session.config())
            p = self.pending_broker
            ch = [{"key": "broker", "old": c.broker, "new": p.broker},
                  {"key": "run_mode", "old": c.run_mode, "new": p.run_mode}]
            c.broker, c.run_mode, c.live, c.trade = p.broker, p.run_mode, p.live, p.trade
            if self.on_broker_change_fn is not None:
                self.on_broker_change_fn(c)
            why = "the pending broker / run_mode change applied: the core is flat"
            self._session.apply_config(c, ch, now, why)
            audit.config_pending_applied(c.name, ch, why, now)
            self.pending_broker = None
        if self.pending_model is not None and self.flat() and self.on_model_change_fn is not None:
            c = _copy(self._session.config())
            p = self.pending_model
            ch = [{"key": "model", "old": c.model, "new": p.model},
                  {"key": "settings.plan_side", "old": c.trade.plan_side, "new": p.trade.plan_side}]
            c.model, c.trade.plan_side = p.model, p.trade.plan_side
            self.pending_model = None
            ns = self.on_model_change_fn(c)
            if ns is not None:
                self.st = ns
                why = "the pending model change applied: the core is flat"
                self._session.apply_config(c, ch, now, why)
                audit.config_pending_applied(c.name, ch, why, now)
        if self._session.venue is not None:
            ctx = self._ctx(now)
            for f in self._session.cycle(now, self.book.lasts()):
                self.sum.fills += 1
                self.st.on_fill(ctx, f)
        else:
            self._session.cancel_guarded_entries(now)
        t = self._session.config().trade
        post_flat = post_flatten_minute(t, self.day)
        reg_flat = regular_flatten_minute(t, self.day)
        for sym, b in bars:
            self.book.add(sym, b)
            fills = self._session.on_bar(sym, b)
            ctx = self._ctx(now)
            entered = False
            for f in fills:
                self.sum.fills += 1
                if f.purpose == Purpose.Entry:
                    entered = True
                self.st.on_fill(ctx, f)
            if entered:   # A191: the stop of an entry that filled in this bar works on this bar too
                for f in self._session.stops_on_fill_bar(sym, b):
                    self.sum.fills += 1
                    self.st.on_fill(ctx, f)
            self.st.on_bar(ctx, sym, b)
        ctx = self._ctx(now)
        # the entry time limit every minute, a bar or not (CHANGELOG A97): before the rows, so a freed slot is used this minute
        ex = self.st.executor()
        if ex is not None:
            ex.on_clock(ctx)
        if lst is not None and self.enabled and not self.held:
            self.st.on_list(ctx, lst)   # A258: rows that left the list stop waiting; waiting rows refreshed
        for r in rows:
            if self.enabled and not self.held:
                self.st.on_plan(ctx, r)   # a disabled core lets the rows go by (A268: a held one too)
        if self.enabled and not self.held:
            self.st.on_minute(ctx)
        nm = m + 1
        # an AI core in virtual is never flattened: it holds until it exits or its stop or target fills, overnight
        # too (carried into the next session at 20:00); every other core is flattened as always
        no_flatten = gate_mode(self._session.config()) == GateMode.AiVirtualFree
        # a window, not one minute: the first minute at or past it flattens (once a day each)
        for i, at in enumerate((reg_flat, post_flat)):
            done = self.reg_flat_done if i == 0 else self.post_flat_done
            if at <= 0 or nm < at or done:
                continue
            if i == 0:
                self.reg_flat_done = True
            else:
                self.post_flat_done = True
            why = ("flatten_at " if i == 0 else "post_flatten_at ") + cal.hhmm(at)
            if nm > at:
                why += " (late, at " + cal.hhmm(nm) + ": its minute was missed)"
            if no_flatten:
                self._session.decision({"action": "flatten_skipped",
                                        "why": why + ": an AI core in virtual is not flattened (C8)"}, now)
            else:
                self._session.flatten(now, why)
        self._last_minute = m

    def manual(self, m, request):
        """A manual order at the start of minute m, before its bars; the result."""
        ctx = self._ctx(cal.from_et(self.day, m))
        r, why = parse_manual_request(request)
        if r is None:
            ctx.decide({"type": "manual", "source": "manual", "result": "error", "why": why})
            return {"status": "error", "reason": why, "at": cal.et_iso(ctx.now())}
        return apply_manual_request(self.st, ctx, r)

    def carry_in(self, carries):
        """Positions carried in from the core's last session, before the first minute."""
        if not carries:
            return
        now = cal.from_et(self.day, 240)
        self._session.carry_in(carries, now)
        ctx = self._ctx(now)
        for c in carries:
            if carried_for_next_bar(c):   # A201: a day end without a bar: sold (a short: covered) at the first bar
                self._session.submit(OrderIntent(symbol=c.symbol, side=Side.Cover if c.side == Dir.Short else Side.Sell,
                                                 type=OrderType.Market, qty=c.qty, purpose=Purpose.Flatten,
                                                 tag="carried"), now)
                self.st.on_carried_exit(ctx, c)
                continue
            if not self.st.on_carry_in(ctx, c) and self.st.executor() is not None:
                self.st.executor().adopt(ctx, c.symbol, c.plan)

    def pin_to_journal(self, prev):
        """A187: after a restart's replay that diverged from the previous journal (`prev`): that journal is the day's
        again, the session is rebuilt from it, its working orders are cancelled and every held long and short is
        adopted again by the executor with the levels its orders had. (ok, why)."""
        cur = self._session.journal_path()
        if not cur:
            return False, "the day has no journal on disk"
        recs, bad = read_jsonl(prev)
        if bad > 0:
            return False, "%d bad line(s) in %s" % (bad, prev)
        if not write_allowed(cur):
            return False, "cannot copy " + prev + ": the path is not writable here"
        try:
            shutil.copyfile(prev, cur)
        except OSError as e:
            return False, "cannot copy " + prev + ": " + str(e)
        rec = self._session.recover()
        if not rec:
            return False, rec.why
        now = cal.from_et(self.day, self._last_minute + 1)
        stops, cover_stops, targets, cover_targets = {}, {}, {}, {}
        ids = []
        ex = self.st.executor()
        # a core with no executor (the edge cores) has nothing that places its exits again, so its working exits (the
        # protective stops) are kept as the journal has them; only its entries are cancelled. Before, they were
        # cancelled too and the positions were left with no stop
        kept_exits, carried_covers = [], set()
        for o in self._session.open_orders():
            sell, cover = o.in_.side == Side.Sell, o.in_.side == Side.Cover
            if ex is None and (sell or cover):
                kept_exits.append({"id": o.id, "symbol": o.in_.symbol, "purpose": purpose_name(o.in_.purpose)})
                continue
            if cover and o.in_.type == OrderType.Market and o.in_.tag == "carried":
                # a carried short's cover still waiting for its first bar or quote stays: no executor takes it over
                kept_exits.append({"id": o.id, "symbol": o.in_.symbol, "purpose": purpose_name(o.in_.purpose)})
                carried_covers.add(o.in_.symbol)
                continue
            ids.append(o.id)
            if not sell and not cover:
                continue
            if o.in_.purpose == Purpose.Stop:
                (stops if sell else cover_stops)[o.in_.symbol] = o.in_.stop
            if o.in_.purpose == Purpose.Target:
                (targets if sell else cover_targets).setdefault(o.in_.symbol, []).append(o.in_.limit)
        for i in ids:
            self._session.cancel(i, now, "a restart pinned to the journal (A187): placed again")
        if ex is not None:
            ex.reset()
        ctx = self._ctx(now)
        adopted = []
        entry_orders, entry_plan, entry_t, short_plan, short_t = {}, {}, {}, {}, {}
        for r in recs:
            if not isinstance(r, dict):
                continue
            typ, side = r.get("type", ""), r.get("side", "")
            if typ == "order" and r.get("purpose", "") == "entry" and side in ("BUY", "SHORT"):
                entry_orders[r.get("id", 0)] = (r.get("limit", 0), r.get("risk_stop", 0))
            if typ == "fill" and r.get("purpose", "") == "entry" and side in ("BUY", "SHORT"):
                sym = r.get("symbol", "")
                o = entry_orders.get(r.get("id", 0))
                if o is not None:
                    (entry_plan if side == "BUY" else short_plan)[sym] = o
                d = entry_t if side == "BUY" else short_t
                d[sym] = max(d.get(sym, 0), r.get("t", 0))
        ts = self._session.config().trade
        d = self._session.day_state()
        for sym in sorted(d.positions):
            p = d.positions[sym]
            if p.qty <= 0 or ex is None:
                continue
            avg = p.avg()
            info = {"buy": avg, "source": "pinned"}
            if sym in stops:
                info["stop"] = stops[sym]
                if avg > stops[sym]:
                    info["risk"] = avg - stops[sym]
            ep = entry_plan.get(sym)
            if ep is not None and ep[1] > 0:
                buy = ep[0] if ep[0] > 0 else avg
                if buy > ep[1]:
                    risk = buy - ep[1]
                    info["buy"], info["risk"] = buy, risk
                    et = entry_t.get(sym, 0)
                    high = avg
                    for b in self.book.bars(sym):
                        if et > 0 and b.t + 60 > et:
                            high = max(high, b.c if b.t <= et else b.h)
                    info["high"], info["entry_t"] = high, et
                    h, a, rr = float(high), float(avg), float(risk)
                    info["breakeven"] = ts.breakeven_at_r > 0 and h >= a + ts.breakeven_at_r * rr
                    info["trail"] = ts.exit_trail and h >= a + ts.trail_activate_r * rr
            tg = sorted(targets.get(sym, []))
            if tg:
                info["t1"], info["t2"] = tg[0], tg[-1]
            ex.adopt(ctx, sym, info)
            adopted.append(sym)
        for sym in sorted(d.shorts):
            p = d.shorts[sym]
            if p.qty <= 0 or ex is None or sym in carried_covers:
                continue
            avg = p.avg()
            info = {"buy": avg, "source": "pinned"}
            if sym in cover_stops:
                info["stop"] = cover_stops[sym]
                if cover_stops[sym] > avg:
                    info["risk"] = cover_stops[sym] - avg
            sp = short_plan.get(sym)
            if sp is not None and sp[1] > 0:
                sale = sp[0] if sp[0] > 0 else avg
                if sp[1] > sale:
                    risk = sp[1] - sale
                    info["buy"], info["risk"] = sale, risk
                    info.setdefault("stop", sp[1])
                    et = short_t.get(sym, 0)
                    low = avg
                    for b in self.book.bars(sym):
                        if et > 0 and b.t + 60 > et:
                            low = min(low, b.c if b.t <= et else b.l)
                    info["low"], info["entry_t"] = low, et
                    lo, a, rr = float(low), float(avg), float(risk)
                    info["breakeven"] = ts.breakeven_at_r > 0 and lo <= a - ts.breakeven_at_r * rr
                    info["trail"] = ts.exit_trail and lo <= a - ts.trail_activate_r * rr
            tg = sorted(cover_targets.get(sym, []))
            if tg:
                info["t1"], info["t2"] = tg[-1], tg[0]   # a short's first target is the higher price
            ex.adopt_short(ctx, sym, info)
            adopted.append(sym)
        kept = self._restore_done_entries(ex, recs, ids) if ex is not None else []
        # A451: the day's fill count is the journal's, not the discarded replay's
        self.sum.fills = sum(1 for r in recs if isinstance(r, dict) and r.get("type", "") == "fill")
        pinned = {"type": "replay_pinned", "from": os.path.basename(prev), "adopted": adopted}
        if kept_exits:
            pinned["kept_exits"] = kept_exits
        if kept:
            pinned["done"] = kept
        self._session.note(pinned, now)
        return True, ""

    def _restore_done_entries(self, ex, recs, ids):
        """A ticker whose last executor entry ended unfilled before the restart keeps that end (T6): reset() forgot
        its done track, so with reenter_after_unfilled false the list's next row placed the entry again. The end is
        the journal's cancel of that entry: expired (its time limit or the last entry time), halted (halt_cancel), or
        any other (broken, a broker end) that kept the ticker done. Not kept: an entry still working at this restart
        (it is cancelled to be placed again), one cancelled by an earlier pinned restart or for the open's new levels
        (the executor forgot those itself), one never sent (no track), and the owner's manual entries. The "done"
        list of the replay_pinned record."""
        open_now = set(ids)
        last_entry = {}   # symbol -> [id, side, buy, stop]
        cancel_why, filled = {}, set()
        for r in recs:
            if not isinstance(r, dict):
                continue
            typ = r.get("type", "")
            if typ == "order" and r.get("purpose", "") == "entry":
                side, tag = r.get("side", ""), r.get("tag", "")
                ours = isinstance(tag, str) and len(tag) >= 2 and tag[0] in "bs" and tag[1] in "0123456789"
                if not ours or side not in ("BUY", "SHORT"):
                    continue
                last_entry[r.get("symbol", "")] = [r.get("id", 0), Dir.Short if side == "SHORT" else Dir.Long,
                                                   r.get("limit", 0), r.get("risk_stop", 0)]
            elif typ == "cancel":
                cancel_why[r.get("id", 0)] = r.get("why", "")
            elif typ == "fill":
                filled.add(r.get("id", 0))
        d = self._session.day_state()
        kept = []
        for sym in sorted(last_entry):
            eid, side, buy, stop = last_entry[sym]
            if not sym or eid == 0 or eid in open_now:
                continue
            if sym in d.positions and d.positions[sym].qty > 0:
                continue
            if sym in d.shorts and d.shorts[sym].qty > 0:
                continue
            w = cancel_why.get(eid)
            if w is not None and w.startswith(("not sent: ", "a restart pinned to the journal", "new levels")):
                continue
            w = w or ""
            unfilled = eid not in filled
            expired = unfilled and w.startswith(("entry expired", "the last entry time passed"))
            halted = unfilled and w.startswith("halt_cancel")
            ex.restore_done(sym, side, buy, stop, expired, halted)
            kept.append({"symbol": sym, "expired": expired, "halted": halted})
        return kept

    def finish(self):
        plans = {}
        d = self._session.day_state()
        for sym in sorted(d.positions):
            if d.positions[sym].qty <= 0:
                continue
            info = self.st.carry_info(sym)
            if info is None and self.st.executor() is not None:
                info = self.st.executor().carry_info(sym)
            plans[sym] = info
        for sym in sorted(d.shorts):   # a short is carried for its next-bar cover: only its trade record's facts
            if d.shorts[sym].qty > 0 and sym not in plans:
                plans[sym] = self.st.carry_info(sym)
        end = cal.from_et(self.day, 1200)
        self._session.end_of_day(end, self.book.lasts(), plans)
        self.st.on_day_end(self._ctx(end))
        d = self._session.day_state()
        self.sum.realized = d.realized
        self.sum.refusals = self._session.refusals()
        for c in d.closed:
            self.sum.round_trips += 1
            if c.pnl > 0:
                self.sum.wins += 1
            if c.pnl < 0:
                self.sum.losses += 1
            tr = {"symbol": c.symbol, "pnl": float(dollars(c.pnl))}
            if c.side == Dir.Short:
                tr["side"] = "short"
            self.sum.trades.append(tr)
        if self._session.folder():
            for c in carried_out(self._session.folder()):
                self.sum.carried.append({"symbol": c.symbol, "qty": c.qty, "cost": float(dollars(c.cost)),
                                         "last": float(dollars(c.last))})
                if c.side == Dir.Short:
                    self.sum.carried[-1]["side"] = "short"
        else:   # nothing on disk (tests): what the books still hold
            for sym in sorted(d.positions):
                p = d.positions[sym]
                if p.qty > 0:
                    self.sum.carried.append({"symbol": sym, "qty": p.qty, "cost": float(dollars(p.cost))})
            for sym in sorted(d.shorts):
                p = d.shorts[sym]
                if p.qty > 0:
                    self.sum.carried.append({"symbol": sym, "qty": p.qty, "cost": float(dollars(p.cost)),
                                             "side": "short"})
        return self.sum


def _copy(cfg):
    from osa.settings.settings import copy_config
    return copy_config(cfg)


def run_day(cfg, src, day, folder, prompt_dir="", strategy=None, feed=None):
    """folder: where the core's journal goes ("" = nothing on disk). Every journal and decisions record it writes
    carries "origin": "replay": a replay is never published."""
    st = strategy if strategy is not None else make_strategy(cfg, src, day, folder, prompt_dir)
    run = DayRunner(cfg, day, folder, st, feed, True)
    run.session().set_origin("replay")
    by_min = {}
    for s in src.symbols(day):
        for b in src.bars(s, day):
            by_min.setdefault(b.t, []).append((s, b))
    plan = src.plan(day)
    nxt = 0
    for m in range(240, 1200):
        start = cal.from_et(day, m)
        rows = []
        while nxt < len(plan) and plan[nxt].time <= start + 60:
            rows.append(plan[nxt])
            nxt += 1
        run.minute(m, by_min.get(start, []), rows)
    return run.finish()
