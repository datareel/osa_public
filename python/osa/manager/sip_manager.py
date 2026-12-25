# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The manager (osa manager): one process for every core's day and the job list. Every cycle (about every 5 s):
  1. CoreHost.begin_cycle: changed core.json files apply now
  2. the job list (etc/jobs.json) is re-read, due jobs start, finished ones are reaped
  3. the hold cores (tam_rules / fam_rules / hold_ai) make their morning / evening steps (HoldManager)
  4. each running SIP / AI core trades every finished minute of the day it has not traded yet: the minute's bars and
     newly seen plan rows from the engine's files go through the same DayRunner as replays
Each minute's inputs (bars, plan rows, the plan list, late bars, quotes, AI replies) are appended to the day's
inputs.jsonl before they are traded, so a restart rebuilds the day exactly: the manager replays inputs.jsonl into a
fresh journal (the same code, the same answer), checks the replay against the journal it replaced (A186, A187, A283)
and goes on live. A minute is traded lag_sec after it ends.
Health: job failure streaks, service heartbeats, cores with every entry refused, late bars (A199), held symbols with
no bar (A199), a core whose day threw (A141, A268) are flagged in status() and raised once through the one alert path
(<data>/var/alerts.jsonl, AlertLog). A210: the cores may run in two processes (--group rules | ai).

The public twin is virtual only: CoreHost refuses a core whose run_mode is not virtual, so no core here has an order
venue. It starts no process of its own (ManagerOptions.spawn, when given, runs the jobs; else every start is refused)
and calls no AI model (the stub). Engine parts the twin has no source for yet are skipped where they would be wired
(each says so where it is): old OSA's kill files, the technical checks' and the hourly store's daily inputs when the
strategy has no reader for them."""
import json
import math
import os
import time
from contextlib import nullcontext

from osa.audit import events as audit
from osa.broker import OrderType, Purpose, Quote
from osa.calendar import market as cal
from osa.calendar.macro import (load_macro_calendar_file, macro_calendar_path, macro_events_from_json,
                                 macro_events_json, major_events_on)
from osa.core import json_io
from osa.core.cnum import is_int, is_num
from osa.core.output_root import read_output_root
from osa.core.types import Bar, Dir, Side, dollars, tick_round
from osa.cores.ai_limits import AI_LOGINS, ai_limit_why
from osa.cores.ai_memory import ai_memory_folder, memory_caps, open_ai_memory
from osa.cores import level2_context
from osa.cores.ai_learning import learning_context, learning_tables_dir, write_suggestions
from osa.cores.ai_memory_edit import apply_owner_edits
from osa.cores.ai_trader import (AiMarket, AiModel, AiTraderStrategy, ModelReply, RecordedModel, ai_halt_gate,
                                 make_model)
from osa.cores.core_host import CoreHost, config_diff
from osa.cores.edge_rules import EdgeInput, make_edge_strategy
from osa.cores.manual_orders import answer_manual_request, manual_request_files, parse_manual_request
from osa.cores.regime import (Regime, adv20_from_hourly_store, adv20_store_wanted, daily_stats, daily_stats_from_json, daily_stats_htf,
                              daily_stats_json, market_regime)
from osa.cores.runner import ConfigFeed, DayRunner
from osa.cores.short_rules import ShortRulesStrategy
from osa.cores.simple_rules import SimpleRulesStrategy, SimpleShortStrategy, TickerBook
from osa.cores.market_table import (borrow_list, market_table_dir, market_table_time, refresh_market_table,
                                    universe_themes, write_screen)
from osa.cores.sip_rules import SipRulesStrategy
from osa.cores import tech_checks as _tc
from osa.settings.tech_names import tech_bars_path
from osa.cores.trade_memory import (commit_replay_records, drop_replay_records, hold_replay_records, open_trade_memory,
                                    replay_records_held)
from osa.hold.manager import HoldManager, HoldManagerOptions
from osa.live.switches import halt_on, halt_since
from osa.manager.alerts import AlertLog
from osa.manager.health import (CoreWatch, HealthFile, HealthSettings, JobHealth, LoopWatch, count_refusals,
                                 heartbeat_age, heartbeat_stale)
from osa.manager.ledger_export import ledger_folders, write_ledger
from osa.manager.scheduler import JobFile, JobKind, ProcessRunner, Restart, Scheduler, WakeEvent, wake_event_of
from osa.settings.cash_flows import read_cash_flows, starting_cash_on
from osa.report.daily_report import ReportOptions, run_daily_scoring
from osa.report.gate import AutoPauseState, raise_once, read_auto_pause, read_gate, write_auto_pause
from osa.report.ready_guard import ReadyBlock, read_ready_block, ready_guards_for
from osa.report.regime_guard import entry_guards_for
from osa.settings.settings import et_stamp, is_ai_model, is_hold_model, is_sip_rules_model, load_core_config
from osa.store import market_source as _ms
from osa.store.market_source import FixtureSource, PlanRow, parse_bars, parse_plan_csv, plan_csv_path
from osa.store.halts import FileHaltSource
from osa.store.options_lean import FileOptionsLeanSource
from osa.trading.level2_book import FileLevel2Source
from osa.trading.session import (Carry, EntryGuard, GateMode, Liquidity, NewsAnswer, carried_days,
                                 carried_for_next_bar, carried_out, gate_mode)
from osa.trading import session as _session
from osa.trading.ticker_cap import (BookTickerCap, TickerCapFile, TickerCapSettings, TickerExposure,
                                     ticker_cap_json, ticker_cap_mode_name, ticker_cap_path)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

# A258: the session's own list and the session's rows of a list (the store's readers; None until the store has them:
# a long core then reads the blended list, as before A258)
_long_plan_csv = getattr(_ms, "long_plan_csv", None)
_session_list_rows = getattr(_ms, "session_list_rows", None)
_plan_twin_path = getattr(_ms, "plan_twin_path", None)
_add_news_ratings = getattr(_ms, "add_news_ratings", None)
# the technical checks' bars reader: also for momentum_fade_block (tech_checks.tech_bars_wanted)
_tech_bars_wanted = _tc.tech_bars_wanted
# the broker's borrow facts (trading/borrow.py: the whole check in one file; Session.set_borrow)
from osa.trading.borrow import BorrowList as _BorrowList, borrow_facts_from_records, borrow_record, borrow_wanted  # noqa: E402

# the PlanRow fields an inputs.jsonl row keeps besides the levels (A124, A185, A489, tech_entry_news): a field the
# twin's PlanRow does not have yet is neither written nor read
_ROW_NUMS = ("reference_price", "atr_pct", "atr14", "resistance", "session_high", "toxicity")
_ROW_TEXTS = ("toxicity_why", "session_day", "exit_plan", "news_rating", "news_time")


def _mtime_ns(p):
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return -1


def _finite(x):
    return is_num(x) and math.isfinite(x)


def _num_or_none(x):
    return x if _finite(x) else None


def _nan_of(x):
    return float(x) if is_num(x) else float("nan")


def _numkey(v):
    return "%f" % v if _finite(v) else "nan"


def row_key(r):
    """A258: what makes a row new to a core: its levels and what the core's rules decide on (side, score, direction,
    entry state and style, session day). The market statistics (change, rvol, ...) are not part of it (they change
    every run); a waiting row gets them with the list (take_list)."""
    return "|".join((r.symbol, str(r.buy), str(r.stop), str(r.t1), str(r.t2), str(r.add),
                     "s" if r.side == Dir.Short else "l", _numkey(r.score), r.direction,
                     getattr(r, "entry_state", ""), r.entry_style, r.session_day))


def carried_row(pre, bars, minute_end, until):
    """A480: the row of a pre-market list stock from the first closed minute after the open, before `until`, that
    closed over its high of the day so far: the list's levels moved to that price (the same distances in percent).
    None: no such minute, or the stock was up less than 10% (old_osa list_runner_min_gain_pct)."""
    if pre.side == Dir.Short or pre.buy <= 0 or not (_finite(pre.change) and pre.change >= 0.10):
        return None
    high = 0
    for b in bars:
        m = cal.to_et(b.t).minute
        if m < 240:
            continue
        if m >= until or b.t + 60 > minute_end:
            return None
        if m >= 570 and high > 0 and b.c > high:
            k = float(b.c) / float(pre.buy)

            def at(p):
                return tick_round(int(round(float(p) * k))) if p > 0 else p
            out = PlanRow(**{f: getattr(pre, f) for f in pre.__dataclass_fields__})
            out.buy, out.add, out.stop, out.t1, out.t2 = at(pre.buy), at(pre.add), at(pre.stop), at(pre.t1), at(pre.t2)
            if hasattr(out, "entry_state"):
                out.entry_state = "Pre-market runner"
            if hasattr(out, "session_phase"):
                out.session_phase = "regular"
            out.time = b.t + 60
            return out
        high = max(high, b.h)
    return None


class _ListVersion:
    def __init__(self, stamp=0, rows=None):
        self.stamp = stamp    # when the version exists (the file's write time, at the latest the read's wall time)
        self.rows = rows if rows is not None else []


class _Cached:
    def __init__(self):
        self.mtime = -1
        self.bars = {}               # t -> Bar
        self.first_asked = -1        # the first and the last minute start asked for this symbol
        self.asked = -1
        self.history_given = False   # A282


class LiveSource:
    """The engine's files for one core, read as they change (read-only)."""

    def __init__(self, osa_data, plan_csv):
        self.osa, self.csv = osa_data, plan_csv
        self.is_recorded = False
        self.bars_dir = ""
        self.rec_rows = []
        self.rec_next = 0
        self.csv_mtime = -1
        self.short = False
        self.no_list_ = False
        self.short_root = ""
        self.csv_read = ""
        self.long_root = ""        # A258: a long core's list root (long_sessions)
        self.extended = False
        self.news = False          # news_ratings
        self.list_sig = ""         # A258: the file(s) and versions the last list was read from
        self.seen = set()          # row_key: read from the file (handed out or pending)
        self.pending = []          # read, stamped with the time first seen, not yet handed to a minute
        self.newly = []            # read for the first time by the last new_rows()
        self.lists = []            # A258: versions read, not yet handed to a minute (oldest first)
        self.restored = {}         # A258: rows read before a restart (A198), by key: the time each was read
        self.carry_until = 0       # A480
        self.pre_mtime = -1
        self.pre_rows, self.base_rows, self.carried = [], [], []
        self.cache = {}            # symbol -> _Cached
        self.late = []             # A199
        self.history_ = []         # A282

    @staticmethod
    def recorded(fixture, day):
        """A recorded day (a fixture folder: plan.jsonl with the times rows were seen, bars/<SYM>.json): the rows
        handed out when their recorded time comes."""
        s = LiveSource("", "")
        s.is_recorded = True
        s.bars_dir = os.path.join(fixture, "bars")
        s.rec_rows = FixtureSource(fixture).plan(day)
        return s

    def short_list(self, root):
        """A plan_side short core: read the short list of `root` (the session's own file, else the blended)."""
        self.short = True
        self.short_root = root

    def long_sessions(self, root, extended):
        """A258: a long core reads the list of the session it trades (extended_hours on: the session's own list;
        else the blended one) and only the rows for today in that session."""
        self.long_root = root
        self.extended = extended

    def carry_pre_list(self, minute):
        """A480 (old_osa pre_list_carry_until): a stock of the pre-market list that is not on the regular list joins
        it when it breaks its high of the day (from 04:00) after the open, until `minute` (0: off)."""
        self.carry_until = minute

    def no_list(self, on=True):
        self.no_list_ = on   # an edge_rules core trades no SIP list

    def news_ratings(self, on):
        self.news = bool(on)   # tech_entry_news: each row read takes its News_Hot_Rating from the list's twin

    def mark_seen(self, rows):
        """A restart: the rows inputs.jsonl shows traded count as handed out."""
        for r in rows:
            self.seen.add(row_key(r))

    def restore_pending(self, rows):
        """A restart: rows read before the stop (inputs.jsonl rows_seen) and not traded yet wait for their minute."""
        for r in rows:
            k = row_key(r)
            if k in self.seen:
                continue   # traded before the stop
            self.seen.add(k)
            self.pending.append(r)
            self.restored[k] = min(self.restored.get(k, r.time), r.time)   # A258: read, not yet traded

    def take_list(self, minute_end):
        """A258: the whole plan list of the newest file version due by `minute_end` not handed out yet; None when no
        new version is due. new_rows() must be called first for the same minute."""
        got = None
        k = 0
        while k < len(self.lists) and self.lists[k].stamp <= minute_end:   # the newest due version wins
            got = self.lists[k].rows
            k += 1
        del self.lists[:k]
        return got

    def take_newly_seen(self):
        v, self.newly = self.newly, []
        return v

    def _list_csv(self, phase):
        if self.short:
            return plan_csv_path(self.short_root, True, phase)
        if not self.long_root:
            return self.csv
        if _long_plan_csv is None:
            return plan_csv_path(self.long_root, False)
        return _long_plan_csv(self.long_root, phase, self.extended)

    def new_rows(self, minute_end, day, wall=0):
        """Plan rows for `day` not handed out before (a new symbol, new levels or a new decision field) that exist by
        `minute_end` (A198). The plan file is read at the wall time `wall` (the cycle's time); a row new in it is
        stamped with the file's write time (at the latest `wall`) and held until a minute that ends at or after that
        stamp. wall 0: minute_end. A row whose Session_Day names another day is not for today."""
        out = []
        if self.is_recorded:
            while self.rec_next < len(self.rec_rows) and self.rec_rows[self.rec_next].time <= minute_end:
                out.append(self.rec_rows[self.rec_next])
                self.rec_next += 1
            if out:   # A258: a recorded day's list is every row recorded so far (its plan file only grew)
                lv = _ListVersion(out[-1].time)
                at = {}
                for r in self.rec_rows[:self.rec_next]:
                    if r.symbol in at:
                        lv.rows[at[r.symbol]] = r
                    else:
                        at[r.symbol] = len(lv.rows)
                        lv.rows.append(r)
                self.lists.append(lv)
            return out
        if self.no_list_:
            return out
        if wall < minute_end:
            wall = minute_end
        phase = cal.session_name(cal.session_at(minute_end))
        new_list = False   # A480
        csv = self._list_csv(phase)
        # A258: a long core's regular session list that is another day's falls back to the blended list
        blended = "" if not self.long_root or self.short or _long_plan_csv is None else _long_plan_csv(
            self.long_root, "", False)
        fallback = bool(blended) and phase == "regular" and csv != blended
        mt = _mtime_ns(csv)
        bmt = _mtime_ns(blended) if fallback else -1
        sig = "%s|%d|%d|%s" % (csv, mt, bmt, "" if not self.long_root or not self.extended else phase)
        if mt < 0 and self.long_root and csv != self.csv_read and self.csv_read:
            # A258: the session's own list is not there (yet): the session's list is empty, not the last session's
            self.csv_read, self.csv_mtime, self.list_sig = csv, -1, sig
            self.lists.append(_ListVersion(wall))
        if mt >= 0 and not (mt == self.csv_mtime and csv == self.csv_read and sig == self.list_sig):
            text = json_io.read_text(csv)
            if text is not None:   # a failed read is tried again next cycle
                self.csv_mtime, self.csv_read, self.list_sig = mt, csv, sig
                written = mt // 1000000000
                stamp = written if 0 < written < wall else wall
                parsed = parse_plan_csv(text, stamp)
                read_from = csv
                if self.long_root and _session_list_rows is not None:   # A258: the session's list for today
                    today = _session_list_rows(parsed, phase if self.extended else "regular", cal.iso(day))
                    if fallback and not today and parsed:   # the regular list is another day's: the blended one
                        btext = json_io.read_text(blended) if bmt >= 0 else None
                        if btext is not None:
                            bw = bmt // 1000000000
                            bstamp = bw if 0 < bw < wall else wall
                            b = parse_plan_csv(btext, bstamp)
                            if b and getattr(b[0], "session_phase", "") in ("", "regular"):
                                today = _session_list_rows(b, phase, cal.iso(day))
                                stamp = bstamp
                                read_from = blended
                    parsed = today
                if self.news and _plan_twin_path is not None and _add_news_ratings is not None:
                    twin = _plan_twin_path(read_from)
                    ttext = json_io.read_text(twin) if twin else None
                    if ttext is not None:
                        _add_news_ratings(parsed, ttext)
                lv = _ListVersion(stamp)
                d = cal.iso(day)
                for r in parsed:
                    if r.session_day and r.session_day[:10] != d:
                        continue
                    lv.rows.append(r)
                    k = row_key(r)
                    # A258: a version holding a row read before the restart existed since that row was read
                    if k in self.restored:
                        lv.stamp = min(lv.stamp, self.restored[k])
                    if k in self.seen:
                        continue
                    self.seen.add(k)
                    self.pending.append(r)
                    self.newly.append(r)
                self.lists.append(lv)
                self.restored = {}   # only the first version read after the restart
                self.base_rows = list(lv.rows)
                new_list = True
        if self.carry_until > 0 and phase == "regular" and self.long_root and not self.short:
            self._carry(minute_end, day, new_list)
        keep = []
        for r in self.pending:
            (out if r.time <= minute_end else keep).append(r)
        self.pending = keep
        return out

    def _carry(self, minute_end, day, new_list):
        """A480: the pre-market list's runners that joined the regular list."""
        now = []
        if cal.to_et(minute_end).minute <= self.carry_until and _long_plan_csv is not None:
            pre = _long_plan_csv(self.long_root, "pre", True)
            mt = _mtime_ns(pre)
            if mt >= 0 and mt != self.pre_mtime:
                text = json_io.read_text(pre)
                if text is not None:
                    self.pre_mtime = mt
                    rows = parse_plan_csv(text, minute_end)
                    self.pre_rows = (_session_list_rows(rows, "pre", cal.iso(day)) if _session_list_rows is not None
                                     else rows)
            have = {r.symbol for r in self.base_rows}
            for r in self.pre_rows:
                if r.symbol in have:
                    continue
                j, _ = json_io.read_json(os.path.join(self.osa, "var/osa_sip/cache/bars1m", cal.iso(day),
                                                      r.symbol + ".json"))
                if j is None:
                    continue
                x = carried_row(r, parse_bars(j), minute_end, self.carry_until)
                if x is not None:
                    now.append(x)
        same = len(now) == len(self.carried) and all(row_key(a) == row_key(b) for a, b in zip(now, self.carried))
        self.carried = now
        if new_list:
            self.lists[-1].rows.extend(now)
        elif not same:
            self.lists.append(_ListVersion(minute_end, list(self.base_rows) + now))
        for r in now:
            k = row_key(r)
            if k not in self.seen:
                self.seen.add(k)
                self.pending.append(r)
                self.newly.append(r)

    def bars_at(self, day, start, symbols):
        """The bars of the minute starting at `start` for these symbols: [(symbol, Bar)]."""
        out = []
        for s in sorted(symbols):
            p = (os.path.join(self.bars_dir, s + ".json") if self.is_recorded
                 else os.path.join(self.osa, "var/osa_sip/cache/bars1m", cal.iso(day), s + ".json"))
            c = self.cache.setdefault(s, _Cached())
            mt = _mtime_ns(p)
            # 12/24: a stock that left the list and rejoins it is reread with the feed's refill of its day; the minutes
            # refilled from when it was followed before are no late bars of a stock being followed (nothing traded it
            # in between, it held nothing: a held stock never leaves the set), so they are not counted or alerted.
            # Late bars of a stock followed minute by minute still are.
            rejoined = c.asked >= 0 and start - c.asked > 60
            if mt >= 0 and mt != c.mtime:
                j, _ = json_io.read_json(p)
                if j is not None:
                    reread = c.mtime >= 0
                    c.mtime = mt
                    was, c.bars = c.bars, {}
                    for b in parse_bars(j):
                        if cal.to_et(b.t).date != day:
                            continue
                        c.bars[b.t] = b
                        # A199: a bar of a minute already asked for that was not there then (recorded days: never)
                        if (not self.is_recorded and reread and not rejoined and c.first_asked >= 0
                                and c.first_asked <= b.t <= c.asked and b.t < start and b.t not in was):
                            self.late.append((s, b))
            if not c.history_given and c.mtime >= 0:   # A282: the day so far (from 04:00) as the bars' history
                c.history_given = True
                for t in sorted(c.bars):
                    if t >= start:
                        break
                    if cal.to_et(t).minute >= 240:
                        self.history_.append((s, c.bars[t]))
            if c.first_asked < 0:
                c.first_asked = start
            c.asked = max(c.asked, start)
            b = c.bars.get(start)
            if b is not None:
                out.append((s, b))
        return out

    def take_history(self):
        """A282: the day's closed bars from 04:00 before the minute a symbol was first read: the strategy's bar
        history, never traded on; each returned once."""
        v, self.history_ = self.history_, []
        v.sort(key=lambda x: x[1].t)
        return v

    def take_late(self):
        """A199: the bars a reread brought for minutes already asked for; each returned once."""
        v, self.late = self.late, []
        v.sort(key=lambda x: x[1].t)
        return v

    def history_given(self, symbols):
        """A282: a restart replayed these symbols' history and minutes: their history is not handed again."""
        for s in symbols:
            self.cache.setdefault(s, _Cached()).history_given = True

    def window(self, symbol, frm, to):
        """A214: the bars of `symbol` read so far with frm <= t < to: their count and dollar volume (close x
        volume); known False when its file was never read (the liquidity floor's source)."""
        l = Liquidity()
        c = self.cache.get(symbol)
        if c is None or c.mtime < 0:
            return l
        l.known = True
        for t in sorted(c.bars):
            if frm <= t < to:
                l.bars += 1
                l.dollars += c.bars[t].c * c.bars[t].v
        return l


class StoreNewsVeto:
    """H18: the news veto from the twin's news store, every answer kept in inputs.jsonl ("news_veto" records: a
    restart's replay answers the same, never a fresh read); the store re-read at most once a minute."""

    def __init__(self, prod_data, record):
        from osa.data.news.view import NewsView
        self.view = NewsView(prod_data)
        self.read = 0
        self.record = record
        self.seen = {}
        for r in json_io.read_jsonl(record)[0]:
            if isinstance(r, dict) and r.get("type") == "news_veto" and "symbol" in r and "t" in r:
                self.seen[(r["symbol"], r["t"])] = NewsAnswer(bool(r.get("refuse", False)), r.get("why", "") or "")

    def check(self, symbol, now, t):
        from osa.data.news.view import news_gate
        key = (symbol, now)
        if key in self.seen:
            return self.seen[key]
        if not self.read or now - self.read >= 60 or now < self.read:
            self.view.refresh(now)
            self.read = now
        g = news_gate(t, self.view.check(symbol, now, t.news_veto_hours))
        a = NewsAnswer(g.refuse, g.reason)
        self.seen[key] = a
        json_io.append_jsonl(self.record, {"type": "news_veto", "symbol": symbol, "t": now, "refuse": a.refuse,
                                           "why": a.why})
        return a


class CacheLiquidity:
    """A214: the liquidity floor's answers for one core from its LiveSource's bar cache. Each first answer for
    (symbol, to) is appended to inputs.jsonl ({"type": "liquidity", ...}); the ones there answer a restart's replay."""

    def __init__(self, src, record):
        self.src, self.record = src, record
        self.seen = {}
        if record:
            for r in json_io.read_jsonl(record)[0]:
                if isinstance(r, dict) and r.get("type") == "liquidity" and "symbol" in r and "to" in r:
                    self.seen[(r["symbol"], r["to"])] = Liquidity(bool(r.get("known", False)), int(r.get("bars", 0)),
                                                                  int(r.get("dollars", 0)))

    def get(self, symbol, frm, to):
        key = (symbol, to)
        if key in self.seen:
            return self.seen[key]
        l = self.src.window(symbol, frm, to) if self.src is not None else Liquidity()
        self.seen[key] = l
        if self.record:
            json_io.append_jsonl(self.record, {"type": "liquidity", "symbol": symbol, "from": frm, "to": to,
                                               "known": l.known, "bars": l.bars, "dollars": l.dollars})
        return l


def _quote_time(o):
    t = o.get("t") if isinstance(o, dict) else None
    if not isinstance(t, str) or len(t) < 19:
        return 0
    v = cal.parse_time(t[:19] + "Z")
    return v if isinstance(v, int) else 0


class SnapshotQuotes:
    """A214: the market feed's quote snapshots (<osa_data>/market/snapshots/sip/<epoch>.json, read only): the newest
    file at or before a time, parsed once (its latestQuote bid / ask / t of every symbol)."""

    def __init__(self, folder):
        self.dir = folder
        self.path = ""
        self.seen = 0
        self.q = {}

    def quote(self, symbol, at):
        """The quote of `symbol` in the newest file at or before `at` (q.seen = the file's epoch); None when none."""
        best, best_t = "", 0
        try:
            names = os.listdir(self.dir)
        except OSError:
            names = []
        for n in names:
            if len(n) < 6 or not n.endswith(".json"):
                continue
            digits = n[:-5]
            t = int(digits) if digits.isdigit() else 0
            if 0 < t <= at and t > best_t:
                best_t, best = t, os.path.join(self.dir, n)
        if not best:
            return None
        if best != self.path:
            self.path, self.seen, self.q = best, best_t, {}
            doc, _ = json_io.read_json(best)
            if isinstance(doc, dict):
                from osa.core.types import px
                for k, v in doc.items():
                    lq = v.get("latestQuote") if isinstance(v, dict) else None
                    if not isinstance(lq, dict):
                        continue
                    self.q[k] = Quote(symbol=k, bid=px(lq["bp"]) if is_num(lq.get("bp")) else 0,
                                      ask=px(lq["ap"]) if is_num(lq.get("ap")) else 0, t=_quote_time(lq), seen=best_t)
        return self.q.get(symbol)

    @staticmethod
    def usable(q, at, max_age_sec):
        """A quote fit to check an exit at `at`: "" when it is, else what was wrong."""
        if q.seen <= 0 or q.seen > at:
            return "not seen by the minute's end"
        if at - q.seen > max_age_sec:
            return "the snapshot is %d s old" % (at - q.seen)
        if q.t <= 0 or at - q.t > max_age_sec:
            return "the quote is " + ("%d s old" % (at - q.t) if q.t > 0 else "without a time")
        if q.bid <= 0 or q.ask < q.bid:
            return "bid / ask not sane"
        return ""


class QueuedFeed(ConfigFeed):
    """Hands a core its config changes from the manager's one host cycle."""

    def __init__(self):
        self.cfg = None
        self.changes = []
        self.has = False

    def push(self, cfg, changes):
        self.cfg = cfg
        self.changes.extend(changes or [])
        self.has = True

    def poll(self, now):
        if not self.has:
            return False, None, None
        cfg, ch = self.cfg, self.changes
        self.changes, self.has = [], False
        return True, cfg, ch


class CoreDay:
    """One core's trading day in the manager."""

    def __init__(self, core, day, folder):
        self.core, self.day, self.folder = core, day, folder
        self.wake_given = 0       # A250b: the newest news wake handed to the core (its event's time)
        self.src = None
        self.strategy = None
        self.old_strategies = []
        self.runner = None
        self.feed = QueuedFeed()
        self.symbols = set()
        self.next_minute = 240
        self.finished = False
        self.late_bars = 0        # A199: bars that landed after their minute was traded
        self.late_alerted = False
        self.last_bar_m = {}      # A199: a held symbol's last minute with a bar (the missing-bars alert)
        self.errors = []
        self.daily_added = {}     # A277: daily levels learnt in the day (kept in the minute record's "daily")
        self.daily_tried = {}
        self.tech_added = {}      # the technical checks' history files given
        self.tech_tried = {}
        self.adv20_added = {}     # adv20 from the hourly bar store given
        self.adv20_tried = set()
        self.regime = Regime()
        self.gate = None          # the core's gate status at the day's start (the PROD auto pause reads it)
        self.guard_sig = ""
        self.halt_from = 0        # a HALT with no time of its own (an unreadable brokers folder): first seen
        self.lean = None
        self.cap = None
        self.liq = None           # A214
        self.level2 = None        # the Level 2 book reads (live only)
        self.news_veto = None     # H18
        self.halts = None         # A493: the day's trading halts (live only)
        self.quote_checks = {}    # A214: a held symbol's quote checks today
        self.quote_fills = 0      # A214: exits filled on a quote today
        self.stale_told = set()   # stale-price sweep: symbols whose too-old quote was alerted today
        self.borrow = None        # the broker's borrow facts (trading/borrow.py BorrowFacts; readings kept in inputs.jsonl)


def _poll_borrow(d, osa_data, at):
    """The broker's asset list for the day's borrow facts (CoreDay.borrow): read when there is no reading yet or the
    last one was not from today, and kept in inputs.jsonl as a "borrow" record applying from `at` (the next minute's
    order time, so a restart and a replay apply it to the same minutes as this run). True when a record was written"""
    bf = d.borrow
    if bf.known():
        return False
    path = os.path.join(osa_data, "var", "osa_sip", "cache", "alpaca_assets.json")
    ns = -1 if not osa_data else _mtime_ns(path)
    mt = 0 if ns < 0 else ns // 1000000000
    today = bool(mt) and cal.to_et(mt).date == d.day
    if not today and bf.lists:   # still unknown: already written so
        return False
    bl = _BorrowList()
    bl.at = at
    bl.asof = cal.et_iso(mt) if mt else ""
    # known: today's list was read and names at least one stock (a list where every stock is shortable is known, not
    # "unknown"; an empty or unreadable file is not a list)
    listed = borrow_list(osa_data) if today else {}
    bl.not_shortable = set(k for k, v in listed.items() if v == "no")
    bl.known = today and len(listed) > 0
    if not bl.known:
        if bf.lists:
            return False
        bl.not_shortable = set()
    json_io.append_jsonl(os.path.join(d.folder, "inputs.jsonl"), borrow_record(bl))
    bf.lists.append(bl)
    return True


def row_json(p):
    """A plan row as an inputs.jsonl record: minute records and rows_seen records (A198) share it."""
    x = {"time": p.time, "ticker": p.symbol, "buy": p.buy, "add": p.add, "stop": p.stop, "t1": p.t1, "t2": p.t2,
         "rr": _num_or_none(p.reward_risk), "score": _num_or_none(p.score), "direction": p.direction,
         "entry_style": p.entry_style, "change": _num_or_none(p.change), "rvol": _num_or_none(p.rvol),
         "catalyst": _num_or_none(p.catalyst)}
    if p.side == Dir.Short:
        x["side"] = "short"   # a short list row (a long row's record is unchanged)
    es = getattr(p, "entry_state", "")
    if es:
        x["entry_state"] = es   # A124
    # A185: every other field the cores read (a record without them replays as before)
    for k in _ROW_NUMS:
        v = getattr(p, k, None)
        if _finite(v):
            x[k] = v
    if getattr(p, "fund", False):
        x["fund"] = True
    for k in _ROW_TEXTS:
        v = getattr(p, k, "")
        if v:
            x[k] = v
    return x


def rows_json(rows):
    return [row_json(p) for p in rows]


plan_rows_json = rows_json


def row_from_json(x):
    p = PlanRow(time=x["time"], symbol=x["ticker"])
    if x.get("side") == "short":
        p.side = Dir.Short
    p.buy, p.add, p.stop, p.t1, p.t2 = x["buy"], x["add"], x["stop"], x["t1"], x["t2"]
    p.reward_risk, p.score = _nan_of(x.get("rr")), _nan_of(x.get("score"))
    p.direction = x.get("direction", "") or ""
    p.entry_style = x.get("entry_style", "") or ""
    if hasattr(p, "entry_state"):
        p.entry_state = x.get("entry_state", "") or ""
    p.change, p.rvol, p.catalyst = _nan_of(x.get("change")), _nan_of(x.get("rvol")), _nan_of(x.get("catalyst"))
    for k in _ROW_NUMS:   # A185 (a record written before A185 has none of them: not known, as then)
        if hasattr(p, k):
            setattr(p, k, _nan_of(x.get(k)))
    if hasattr(p, "fund"):
        p.fund = bool(x.get("fund", False))
    for k in _ROW_TEXTS:
        if hasattr(p, k):
            setattr(p, k, x.get(k, "") or "")
    return p


def bars_json(bars):
    return [[s, x.t, x.o, x.h, x.l, x.c, x.v] for s, x in bars]


def bars_from_json(arr):
    return [(a[0], Bar(a[1], a[2], a[3], a[4], a[5], a[6])) for a in arr or []]


def quotes_json(qs):
    return [[q.symbol, q.bid, q.ask, q.t, q.seen] for q in qs]


def quotes_from_json(arr):
    return [Quote(symbol=a[0], bid=a[1], ask=a[2], t=a[3], seen=a[4]) for a in arr or []]


def inputs_record(m, bars, rows, late=(), quotes=(), lst=None, history=(), daily=None):
    """Bars and rows of one minute as one inputs.jsonl record. late: A199, the bars that landed after their minute
    was traded; quotes: A214, the quotes of held symbols with no bar; lst: A258, the whole plan list of a new file
    version due in this minute (None: none); history: A282; daily: A277. Each only when there is any (a minute
    without keeps the old record, so a day recorded before them replays as it traded)."""
    r = {"type": "minute", "m": m, "bars": bars_json(bars), "rows": rows_json(rows)}
    if history:
        r["history"] = bars_json(history)
    if daily:
        r["daily"] = daily_stats_json(daily)["symbols"]
    if late:
        r["late"] = bars_json(late)
    if quotes:
        r["quotes"] = quotes_json(quotes)
    if lst is not None:
        r["list"] = rows_json(lst)
    return r


def from_record(rec):
    """(bars, rows) of an inputs.jsonl minute record."""
    return bars_from_json(rec.get("bars")), [row_from_json(x) for x in rec.get("rows") or []]


class RecordingModel(AiModel):
    """An AI model whose replies are kept in inputs.jsonl: a restart replays them instead of asking again. A minute
    already stale_sec old when it is first traded (the manager started late) is not asked about.
    A165, the asynchronous call: inputs.jsonl records {"type": "ai_start", "t"} at the minute a call starts and the
    reply {"type": "ai", "t"} at the minute it is applied, so a restart replays both at the same minutes without asking
    the model again. A call that was running when the manager stopped has no reply: once the replay reaches live
    minutes it is reported lost (the model is not asked about the past again)."""

    def __init__(self, live, inputs, recorded, clock, stale_sec):
        super().__init__()
        self.live, self.inputs, self.rec, self.clock, self.stale = live, inputs, recorded, clock, stale_sec
        self.starts = set()
        self.replaying = False

    def set_starts(self, s):
        self.starts = set(s)

    def _past(self, now):
        return self.clock() - now > self.stale

    def _record(self, now, r):
        json_io.append_jsonl(self.inputs, {"type": "ai", "t": now, "ok": r.ok, "fresh": r.fresh,
                                           "decision": r.decision, "cost_usd": r.cost_usd, "error": r.error})

    def can_start(self):
        # a recorded day of asynchronous calls is replayed the way it ran, also where the backend here answers at once:
        # without this its replies, recorded a minute or more after their questions, were never read. start() asks the
        # backend nothing decide() would not (the same past-minute rule and the same gate), so a replay starts no call
        return bool(self.starts) or self.live.can_start()

    def start(self, prompt, context, folder, now):
        if now in self.rec:   # a reply recorded at this minute (a call that ended at once, or the blocking form)
            return False, self.rec[now]
        if now in self.starts:   # replay: this minute started a call; its reply is recorded at a later minute
            self.replaying = True
            return True, None
        if self._past(now):
            r = ModelReply(error="not asked: the minute was past when the manager reached it")
            self._record(now, r)
            return False, r
        started, r = self.live.start(prompt, context, folder, now)
        if not started:
            self._record(now, r)
            return False, r
        json_io.append_jsonl(self.inputs, {"type": "ai_start", "t": now})
        self.replaying = False
        return True, None

    def poll(self, now):
        if now in self.rec:
            self.replaying = False
            return True, self.rec[now]
        if self.replaying:
            if self._past(now):
                return False, None   # still replaying the past: the reply is later
            self.replaying = False
            r = ModelReply(error="the model call was lost when the manager restarted")
            self._record(now, r)
            return True, r
        done, r = self.live.poll(now)
        if not done:
            return False, None
        self._record(now, r)
        return True, r

    def abandon(self):
        self.replaying = False
        self.live.abandon()

    def decide(self, prompt, context, folder, now):
        if now in self.rec:
            return self.rec[now]
        if self._past(now):
            r = ModelReply(error="not asked: the minute was past when the manager reached it")
        else:
            r = self.live.decide(prompt, context, folder, now)
        self._record(now, r)
        return r

    # the daily memory review is not recorded here: the memory's review log keeps it (a rebuilt day does not rerun it)
    def review(self, prompt, context, staging, now):
        return self.live.review(prompt, context, staging, now)

    def start_review(self, prompt, context, staging, now):
        return self.live.start_review(prompt, context, staging, now)   # A181

    def poll_review(self, now):
        return self.live.poll_review(now)

    def can_review(self):
        return self.live.can_review()

    def set_read_paths(self, paths):
        self.live.set_read_paths(paths)


def previous_day_folder(core_dir, day):
    """The newest day folder (YYYY-MM-DD) of a core before `day` ("" = none)."""
    want, best = cal.iso(day), ""
    try:
        names = os.listdir(core_dir)
    except OSError:
        return ""
    for n in names:
        if (len(n) != 10 or n[4] != "-" or n[7] != "-" or n >= want
                or not os.path.isdir(os.path.join(core_dir, n))):
            continue
        best = max(best, n)
    return os.path.join(core_dir, best) if best else ""


# ---- A210: manager groups ----
GROUPS = ("all", "rules", "ai")


def manager_group_name(g):
    return g if g in GROUPS else "all"


def parse_manager_group(s):
    """The group of `--group S`; None when S is not all, rules or ai."""
    return s if s in GROUPS else None


def core_group(prod_data, core, st, day):
    """(group, from_start): the group a core belongs to on `day`, the same answer in both processes (read from disk):
    a hold core by its model now (hold_ai: ai); a day core by the model of the day's config_start record (so a day
    keeps the process it started in), else by its model now; a core with no good config: rules."""
    if not st.good:
        return "rules", False
    if is_hold_model(st.cfg.model):
        return ("ai" if is_ai_model(st.cfg.model) else "rules"), False
    p = os.path.join(prod_data, "cores", core, cal.iso(day), "inputs.jsonl")
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            line = f.readline()
    except OSError:
        line = ""
    try:
        r = json.loads(line) if line else None
    except ValueError:
        r = None
    if isinstance(r, dict) and r.get("type") == "config_start" and isinstance(r.get("core"), dict):
        m = r["core"].get("model", "")
        if isinstance(m, str) and m:
            return ("ai" if m in ("ai_trader", "hold_ai") else "rules"), True
    return ("ai" if is_ai_model(st.cfg.model) else "rules"), False


def day_symbols_path(prod_data, suffix=""):
    """A123: <data>/var/cores/day_symbols.json (A210: the ai group's manager writes day_symbols_ai.json)."""
    return os.path.join(prod_data, "var", "cores", "day_symbols" + suffix + ".json")


def day_symbols(days, day):
    """A123: every day core's held (long and short) and working order symbols, {"schema": "day_symbols/1", "symbols":
    [...], "cores": {core: [...]}}: the market feed adds them to its symbols, so a position whose ticker left the SIP
    lists still gets bars for its stop and target."""
    every, per = set(), {}
    for name in sorted(days):
        d = days[name]
        if d.runner is None or d.day != day:
            continue
        s = d.runner.session()
        mine = {k for k, p in s.day_state().positions.items() if p.qty > 0}
        mine |= {k for k, p in s.day_state().shorts.items() if p.qty > 0}
        mine |= {o.in_.symbol for o in s.open_orders()}
        if d.strategy is not None:
            mine |= set(d.strategy.watch() or [])
        per[name] = sorted(mine)
        every |= mine
    return {"schema": "day_symbols/1", "symbols": sorted(every), "cores": per}


class ManagerOptions:
    def __init__(self, prod_data="", osa_data="", ooa_data="", repo=REPO, prompt_dir="", lag_sec=75, run_jobs=True,
                 memory=True, recorded="", scoring=True, spawn=None, group="all", no_ai_calls=False):
        self.group = group            # A210: all | rules | ai (all: the files of before, byte for byte)
        self.prod_data = prod_data          # the twin's data folder (OSA_PUBLIC_DATA)
        self.osa_data = osa_data      # the engine's data (read-only)
        self.ooa_data = ooa_data      # the options project's shared files, read-only ("" = no options lean)
        self.repo = repo              # this checkout (etc/ defaults, the job commands' working folder)
        self.prompt_dir = prompt_dir  # the AI cores' prompts ("" = none: the public twin ships stubs)
        self.lag_sec = lag_sec        # trade a minute this long after it ends
        self.run_jobs = run_jobs      # start the job list's jobs (tests turn it off)
        self.memory = memory          # trade_memory store for the rules cores
        self.recorded = recorded      # a folder of recorded days <core>_<YYYY-MM-DD>/ instead of the live files
        self.scoring = scoring        # the day end's daily report, gate files and PROD alerts
        self.spawn = spawn            # spawn(argv, log_path, cwd) -> handle (ProcessRunner); None = no process
        # A499: osa replay day (docs/day_diff.md): no AI call of any kind is ever made; the recorded replies in
        # inputs.jsonl answer, anything else is refused as if the kill switch were on
        self.no_ai_calls = no_ai_calls


class _Beat:
    def __init__(self):
        self.age = -1
        self.stale = False
        self.flagged_run = 0
        self.restarts = 0


class _CoreFail:
    """A268: a core whose day threw: its new entries held, its day rebuilt from its inputs on the next cycle, the
    entries tried again after 1, 2, 5, then 15 minutes."""

    def __init__(self, day=""):
        self.day = day
        self.whys = []
        self.fails = 0
        self.retry = 0           # the entries are tried again at
        self.skip_until = 0      # no try of the day before (the failure came with the entries held)
        self.released_at = 0     # the entries were tried again at (0: not yet)
        self.held = False
        self.recovered = False


_BACK_MIN = (1, 2, 5, 15)


def refuse_manual_requests(prod_data, core, why, now):
    """A core that is not trading now (not a trading day, disabled, its day over) answers its manual requests at once,
    refused with the reason."""
    core_dir = os.path.join(prod_data, "cores", core)
    for f in manual_request_files(core_dir):
        req, bad = json_io.read_json(f)
        if req is None:
            answer_manual_request(core_dir, f, {"file": os.path.basename(f)}, {"status": "error", "reason": bad})
            continue
        answer_manual_request(core_dir, f, req, {"status": "refused", "reason": "not trading: " + why,
                                                 "at": cal.et_iso(now)})


class SipManager:
    def __init__(self, o):
        self.o = o
        self.host_ = CoreHost(o.prod_data)
        self.memory_ = None
        self.tickers_ = TickerBook()
        self.cap_file_ = TickerCapFile("")
        self.cap_ = [TickerCapSettings()]
        self.exposure_ = TickerExposure()
        self.jobs_file_ = JobFile(os.path.join(o.prod_data, "etc", "jobs.json"))
        self.jobs_ = []
        self.sched_ = Scheduler()
        self.runner_ = ProcessRunner(os.path.join(o.prod_data, "logs", "jobs"), o.repo, o.spawn)
        self.days_ = {}
        self.jobs_error_ = ""
        self.health_file_ = HealthFile(os.path.join(o.prod_data, "etc", "health.json"))
        self.hs_ = HealthSettings()
        self.alerts_ = AlertLog(os.path.join(o.prod_data, "var", "alerts.jsonl"))
        self.ai_limit_alerted_ = {}   # AI login -> the block last alerted (ai_limits.py)
        self.job_health_ = JobHealth()
        self.watch_ = CoreWatch()
        self.loop_ = LoopWatch()   # A182
        self.beats_ = {}
        self.watched_minute_ = {}
        self.hold_ = HoldManager(self.host_, HoldManagerOptions(o.prod_data, o.osa_data, o.prompt_dir))
        self.hold_halt_seen_ = 0
        self.scored_day_ = ""
        self.ready_ = ReadyBlock()
        self.ready_day_ = ""
        self.clock_ = 0
        self.ledger_size_ = {}
        self.fails_ = {}                 # A268: core -> _CoreFail
        self.rebuild_after_fail_ = set()
        self.earlier_checked_ = set()    # A144
        self.carry_looked_ = {}          # A267: core -> (day, carries)
        self.day_symbols_written_ = ""   # A123
        self.owner_cache_ = {}           # A210: core -> (day, group) from config_start
        self.adv20_day_ = ""
        self.adv20_store_ = {}
        # A250: the news bus read position (-1: not looked at yet); A250b: the newest strong event for the AI cores
        self.bus_path_ = ""
        self.bus_off_ = -1
        self.ai_wake_ = WakeEvent()
        # A210: a group manager writes the files of its own cores only; the host still reads every core
        if o.group != "all":
            def own(core, st):
                return self.owns(core, st, cal.to_et(self.clock_).date)
            self.host_.set_owner(own)
            self.hold_.set_owner(own, "_ai" if o.group == "ai" else "")
            if o.group == "ai":
                self.alerts_.set_source("osa_manager_ai")
        # A214: the feed's quote snapshots (live only)
        self.quotes_ = (SnapshotQuotes(os.path.join(o.osa_data, "market/snapshots/sip"))
                        if not o.recorded and o.osa_data else None)
        # A204: the job slots handled before a restart are not logged as missed again
        self.jobs_record_ = False
        done, _ = json_io.read_json(os.path.join(o.prod_data, "var", "scheduler_done.json"))
        if done is not None:
            self.sched_.restore_done(done)
            self.jobs_record_ = True

    # ---- accessors ----
    def days(self):
        return self.days_

    def host(self):
        return self.host_

    def hold(self):
        return self.hold_

    def job_health(self):
        return self.job_health_

    def alerts(self):
        return self.alerts_

    def health_settings(self):
        return self.hs_

    def loop_tick(self, secs, now, notes):
        """A182: the loop watchdog: the run loop reports each cycle's seconds (a slow cycle, an alerted stall)."""
        self.loop_.tick(secs, now, self.hs_, self.alerts_, notes)

    def owns(self, core, st, day):
        """A210: this manager runs the core (always true in the all group)."""
        if self.o.group == "all":
            return True
        iso = cal.iso(day)
        c = self.owner_cache_.get(core)
        if c is not None and c[0] == iso and not is_hold_model(st.cfg.model):
            g = c[1]
        else:
            g, fixed = core_group(self.o.prod_data, core, st, day)
            if fixed:
                self.owner_cache_[core] = (iso, g)
        return g == self.o.group

    def finished_on_disk(self, core, day, need_no_errors):
        """A210: a running day core of the other group finished `day` cleanly, judged from its summary.json."""
        s, _ = json_io.read_json(os.path.join(self.o.prod_data, "cores", core, cal.iso(day), "summary.json"))
        if not isinstance(s, dict):
            return False
        if not need_no_errors:
            return True
        e = s.get("errors")
        return e is None or (isinstance(e, list) and not e)

    def _quiet(self, on):
        return audit.quiet() if on else nullcontext()

    # ---- the strategy ----
    def build_strategy(self, core, d, cfg, rg, fixture, notes):
        """The core's strategy for its day (the model and plan side in cfg); also for a model change in the day."""
        o = self.o
        day = d.day
        inputs = os.path.join(d.folder, "inputs.jsonl")
        short = cfg.trade.plan_side == "short"
        out = None
        if cfg.model == "edge_rules":
            # its own files (cores/edge_rules): $OSA_PROD_DATA/var/edge/<core>; a recorded day reads its fixture's
            edir = fixture if o.recorded else os.path.join(o.prod_data, "var/edge", core)
            ein = EdgeInput()
            if not o.recorded:
                os.makedirs(edir, exist_ok=True)
                # what the day used of its file, once, at its first use: a restart or a later replay answers from
                # the record (A498)
                for r in json_io.read_jsonl(inputs)[0]:
                    if isinstance(r, dict) and r.get("type") == "edge_input" and r.get("setup") == cfg.edge_setup:
                        ein.have = True
                        ein.content = r.get("content")
                        w = r.get("why")
                        ein.why = w if isinstance(w, str) else ""
                        break

                def keep(content, why, setup=cfg.edge_setup):
                    json_io.append_jsonl(inputs, {"type": "edge_input", "setup": setup, "content": content,
                                                  "why": why})
                ein.keep = keep
            out = make_edge_strategy(cfg.edge_setup, edir, cal.iso(day), ein)
        elif cfg.model == "sip_rules" and short:
            if o.memory and cfg.memory.enabled and self.memory_ is None:
                self.memory_ = open_trade_memory(o.prod_data, True, notes)
            out = ShortRulesStrategy(self.memory_ if o.memory and cfg.memory.enabled else None)
        elif cfg.model == "simple_rules" and short:
            daily = {}
            if cfg.simple.short_levels == "own":
                daily = self._daily(fixture, day)
                notes.append("%s: own short levels, daily stats for %d symbols" % (core, len(daily)))
            out = SimpleShortStrategy(rg, self.tickers_, daily)
        elif is_sip_rules_model(cfg.model):
            if o.memory and self.memory_ is None:
                self.memory_ = open_trade_memory(o.prod_data, True, notes)
            mem = self.memory_ if o.memory else None
            if cfg.model == "simple_rules":
                out = SimpleRulesStrategy(rg, mem, self.tickers_)
            else:
                daily = self._daily(fixture, day)
                if cfg.trade.big_day_gain_pct > 0:
                    notes.append("%s: big_day_gain_pct, daily stats for %d symbols" % (core, len(daily)))
                out = SipRulesStrategy(mem, daily)
        else:
            rec, starts = {}, set()
            recs = json_io.read_jsonl(inputs)[0]
            for r in recs:
                if isinstance(r, dict) and r.get("type") == "ai_start" and is_int(r.get("t")):
                    starts.add(r["t"])
            for r in recs:
                if isinstance(r, dict) and r.get("type") == "ai" and is_int(r.get("t")):
                    rec[r["t"]] = ModelReply(ok=bool(r.get("ok", False)), fresh=bool(r.get("fresh", False)),
                                             decision=r.get("decision"), cost_usd=float(r.get("cost_usd", 0.0) or 0.0),
                                             error=r.get("error", "") or "")
            prompt = ""
            if o.prompt_dir:
                prompt = json_io.read_text(os.path.join(o.prompt_dir, cfg.ai.prompt_file)) or ""
            note = cfg.ai.prompt_note   # the operators' note (settings: ai.prompt_note)
            if prompt and note:
                prompt += "\n" + note + "\n"
            ai = os.path.join(d.folder, "ai")
            if json_io.write_allowed(ai):
                os.makedirs(ai, exist_ok=True)
            gate = ai_halt_gate(o.prod_data)
            if o.no_ai_calls:
                def gate():
                    return "osa replay day: no AI calls (A499)"
            live = (make_model(cfg, [], gate) if not o.recorded
                    else RecordedModel(FixtureSource(fixture).decisions(day)))
            recm = RecordingModel(live, inputs, rec, lambda: self.clock_, o.lag_sec + 600)
            recm.set_starts(starts)
            ait = AiTraderStrategy(recm, prompt, ai)
            if cfg.ai.memory:
                review = ""
                if o.prompt_dir:
                    review = json_io.read_text(os.path.join(o.prompt_dir, cfg.ai.review_prompt_file)) or ""
                if review and note:
                    review += "\n" + note + "\n"
                shared = [open_ai_memory(o.prod_data, other, memory_caps(cfg.ai), True)
                          for other in cfg.ai.memory_share_from if other != core]
                ait.set_memory(open_ai_memory(o.prod_data, core, memory_caps(cfg.ai), False, notes), shared, review)
                v = ait.memory().current_version()
                notes.append("%s: AI memory %s (version %s)" % (core, ai_memory_folder(o.prod_data, core), v or "none yet"))
            if not o.recorded and o.prod_data:   # A476: the whole market, and its own list of stocks
                ait.set_market(self._ai_market(core))
            out = ait
        if isinstance(out, SipRulesStrategy):   # A493: read once, when a core with a theme limit asks
            themes = {}
            read = [False]

            def theme_of(symbol, themes=themes, read=read):
                if not read[0]:
                    themes.update(universe_themes(o.osa_data, self.clock_))
                    read[0] = True
                return themes.get(symbol, "")
            out.set_themes(theme_of)
        if out is not None:
            out.set_day_regime(rg.label)   # the trade records carry the day's regime
        return out

    def _ai_market(self, core):
        """A476 / A472: the market table, the AI core's own screen, the learning tables and its suggestions."""
        o = self.o
        am = AiMarket()
        am.folder = market_table_dir(o.prod_data)

        def table():
            ok, why = refresh_market_table(o.osa_data, o.prod_data, self.clock_)
            if not ok:
                return {"missing": why}
            return {"folder": market_table_dir(o.prod_data),
                    "files": ["by_change.csv", "by_dollar_volume.csv", "by_gap.csv", "all.csv"],
                    "time": cal.et_iso(market_table_time()), "age_sec": self.clock_ - market_table_time()}

        def screen(t, picks, why):
            # a day built again after a restart keeps each list once
            last, _ = json_io.read_json(os.path.join(o.prod_data, "screeners", core, "screen.json"))
            if isinstance(last, dict) and isinstance(last.get("time"), str) and last["time"] >= cal.et_iso(t):
                return True
            return write_screen(o.prod_data, core, t, market_table_time(), picks, why)
        am.table = table
        am.screen = screen
        am.learning_folder = learning_tables_dir(o.prod_data)
        am.learning = lambda: learning_context(o.prod_data)
        am.suggest = lambda t, lst: write_suggestions(o.prod_data, core, t, lst)
        return am

    def _daily(self, fixture, day):
        if self.o.recorded:
            j, _ = json_io.read_json(os.path.join(fixture, "daily.json"))
            return daily_stats_from_json(j) if j is not None else {}
        return daily_stats(self.o.osa_data, self.o.prod_data, day)

    # ---- a core's day ----
    def ensure_day(self, core, cfg_now, day, notes, closing=False):
        """closing: the day is an earlier one, replayed only to be finished (finish_earlier_day): no input is added."""
        try:
            return self._ensure_day(core, cfg_now, day, notes, closing)
        finally:   # a setup that ends early (a throw): what was held is written, as a replay that stands
            if replay_records_held(core):
                commit_replay_records(core)

    def _ensure_day(self, core, cfg_now, day, notes, closing):
        o = self.o
        slot = self.days_.get(core)
        if slot is not None and slot.day == day:
            return slot
        d = CoreDay(core, day, os.path.join(o.prod_data, "cores", core, cal.iso(day)))
        if json_io.write_allowed(d.folder):
            os.makedirs(d.folder, exist_ok=True)
        inputs = os.path.join(d.folder, "inputs.jsonl")
        # the config the day started with: a restart starts from it and replays the day's config changes at their
        # minutes, so the replay trades on the same settings as the first run
        cfg = cfg_now
        have_start = False
        for r in json_io.read_jsonl(inputs)[0]:
            if isinstance(r, dict) and r.get("type") == "config_start":
                c0, _ = load_core_config(r.get("core"))
                if c0 is not None:
                    cfg = c0
                have_start = True
                break
        hs = self.host_.core(core)
        if not have_start and hs is not None and not o.recorded:
            json_io.append_jsonl(inputs, {"type": "config_start", "core": hs.json})
        # A288: the deposits record; a bad one, or one that disagrees with virtual_cash today, is alerted once a day
        if not o.recorded:
            cf, cwhy = read_cash_flows(o.prod_data, core)
            dayiso = cal.iso(day)
            if cwhy:
                raise_once(self.alerts_, "cash_flows:%s:%s" % (core, dayiso), "warn",
                           core + ": the deposits record is not used: " + cwhy, self.clock_)
            elif cf.present and abs(starting_cash_on(cf, dayiso, 0) - cfg.trade.virtual_cash) >= 0.01:
                raise_once(self.alerts_, "cash_flows:%s:%s" % (core, dayiso), "warn",
                           "%s: core.json virtual_cash %.2f differs from the deposits record (%.2f on %s): the reports "
                           "use the record" % (core, cfg.trade.virtual_cash, starting_cash_on(cf, dayiso, 0), dayiso),
                           self.clock_)
        reports = os.path.join("screeners", "sip", "reports", "sip_daytrade_top10.csv")
        csv = (os.path.join(o.osa_data, reports) if not cfg.osa_core
               else os.path.join(o.osa_data, "cores", cfg.osa_core, reports))
        fixture = os.path.join(o.recorded, core + "_" + cal.iso(day)) if o.recorded else ""
        if o.recorded:
            if not os.path.exists(os.path.join(fixture, "plan.jsonl")):
                notes.append("%s: no recorded day %s" % (core, fixture))
                return None
            d.src = LiveSource.recorded(fixture, day)
        else:
            d.src = LiveSource(o.osa_data, csv)
            root = o.osa_data if not cfg.osa_core else os.path.join(o.osa_data, "cores", cfg.osa_core)
            if cfg.model == "edge_rules":
                d.src.no_list()   # it trades no SIP list
            elif cfg.trade.plan_side == "short":
                d.src.short_list(root)
            else:
                d.src.long_sessions(root, getattr(cfg.trade, "extended_hours", False))   # A258
                d.src.carry_pre_list(getattr(cfg.trade, "pre_list_carry_until", 0))     # A480
        recs = [r for r in json_io.read_jsonl(inputs)[0] if isinstance(r, dict)]
        # the day's regime: simple_rules filters on it, and every core's entry guard checks it
        if o.recorded:
            rj, _ = json_io.read_json(os.path.join(fixture, "regime.json"))
            rg = Regime.from_json(rj) if isinstance(rj, dict) else Regime()
        else:
            rg = market_regime(o.osa_data, o.prod_data, day)
        notes.append("%s: regime %s (%s)" % (core, rg.label, rg.why))
        d.strategy = self.build_strategy(core, d, cfg, rg, fixture, notes)
        # A186: a restart keeps the journal it replaces (restarts/journal_<time>.jsonl) to check the replay against it
        prev_journal = ""
        jp = os.path.join(d.folder, "journal.jsonl")
        if any(r.get("type") == "minute" for r in recs) and os.path.exists(jp) and os.path.getsize(jp) > 0 \
                and json_io.write_allowed(d.folder):
            stamp = str(self.clock_ or int(time.time()))
            os.makedirs(os.path.join(d.folder, "restarts"), exist_ok=True)
            prev_journal = os.path.join(d.folder, "restarts", "journal_" + stamp + ".jsonl")
            try:
                os.rename(jp, prev_journal)
            except OSError:
                prev_journal = ""
            try:
                os.rename(os.path.join(d.folder, "decisions.jsonl"),
                          os.path.join(d.folder, "restarts", "decisions_" + stamp + ".jsonl"))
            except OSError:
                pass
        d.runner = DayRunner(cfg, day, d.folder, d.strategy, d.feed, True)
        if o.recorded:
            d.runner.session().set_origin("replay")   # a recorded day: never published

        def model_change(nxt, dp=d, rg=rg, fixture=fixture, core=core):
            n = []
            if dp.src is not None and not o.recorded:
                dp.src.no_list(nxt.model == "edge_rules")
                if nxt.trade.plan_side == "short":
                    dp.src.short_list(o.osa_data if not nxt.osa_core
                                      else os.path.join(o.osa_data, "cores", nxt.osa_core))
            ns = self.build_strategy(core, dp, nxt, rg, fixture, n)
            if ns is None:
                return None
            for k, v in dp.daily_added.items():   # A277
                ns.add_daily(k, v)
            self._give(ns, "add_tech", dp.tech_added)
            self._give(ns, "add_adv20", dp.adv20_added)
            dp.old_strategies.append(dp.strategy)
            dp.strategy = ns
            return ns
        d.runner.on_model_change(model_change)
        # the day's major macro events: kept in the day's inputs at the start, so a restart pauses at the same minutes
        major, have = [], False
        for r in recs:
            if r.get("type") == "macro":
                major = macro_events_from_json(r.get("events", []))
                have = True
                break
        if not have and o.recorded:
            mj, _ = json_io.read_json(os.path.join(fixture, "macro.json"))
            if mj is not None:
                major = major_events_on(macro_events_from_json(mj), day)
        elif not have:
            all_, errs = load_macro_calendar_file(macro_calendar_path(o.prod_data, o.repo))
            if not errs:
                major = major_events_on(all_, day)
            else:
                why = errs[0]
                notes.append("%s: macro calendar refused: %s" % (core, why))
                raise_once(self.alerts_, "macro_calendar:" + cal.iso(day), "warn",
                           "macro calendar refused (no macro pause today): " + why, self.clock_)
            json_io.append_jsonl(inputs, {"type": "macro", "events": macro_events_json(major)})
        sp = d.runner.session()
        sp.set_macro_events(major)
        if major:
            notes.append("%s: major macro events today: %s" % (core, ", ".join(e.name + " " + e.time for e in major)))
        # the broker's borrow facts (session BorrowFacts; settings.shortable_check_since): cores that may sell short.
        # The day's readings of the asset list are kept in the day's inputs ("borrow", each with the first order time
        # it applies to); a restart and a replay take them from there. A live run reads the list again each cycle
        # until that day's list is seen (_poll_borrow, trade_minutes). A recorded run with no record: no check (the
        # days before it replay as they ran)
        if borrow_wanted(sp.config(), cal.from_et(day, 1439)):
            bf = borrow_facts_from_records(recs)
            if not o.recorded or bf.lists:
                d.borrow = bf
                sp.set_borrow(bf)
        # the options lean: the options project's shared files, read only; every read kept in inputs.jsonl
        if not o.recorded and o.ooa_data:
            d.lean = FileOptionsLeanSource(os.path.join(o.ooa_data, "feed/options"),
                                           os.path.join(o.osa_data, "market/inputs/inputs.json"), inputs)
            sp.set_options_lean(d.lean)
        # the per-ticker cap across cores: every answer kept in inputs.jsonl (a restart answers from there)
        d.cap = BookTickerCap(self.exposure_, self.cap_, core, inputs)
        sp.set_ticker_cap(d.cap)
        # A214: the liquidity floor from the core's bar cache (answers kept in inputs.jsonl)
        d.liq = CacheLiquidity(d.src, inputs)
        sp.set_liquidity(d.liq)
        # Level 2 (docs/level2.md): the depth job's reads of the day (live only; a recorded day has no book)
        if not o.recorded:
            d.level2 = FileLevel2Source(o.prod_data, day, inputs)
            sp.set_level2(d.level2)
        # A435: the virtual fill rules, before any minute is traded or replayed
        from osa.broker import fill_rules_path, load_fill_rules
        fills, fwhy = load_fill_rules(fill_rules_path(o.prod_data, o.repo))
        if fills is None:
            notes.append("%s: virtual_fills.json refused, simple fills: %s" % (core, fwhy))
            fills = []
        sp.set_fill_rules(fills)
        # H18: the news veto (live only; a recorded day sets none: its entries go by as recorded)
        if not o.recorded:
            d.news_veto = StoreNewsVeto(o.prod_data, inputs)
            sp.set_news_veto(d.news_veto)
            d.halts = FileHaltSource(o.prod_data, day, inputs)   # A493
            sp.set_halts(d.halts)
        self.exposure_.set(core, lambda sym, sp=sp: sp.exposure(sym))
        self.exposure_.set_ai(core, is_ai_model(cfg.model))   # A192
        # the entry guards before any minute is traded (a restart's replay sees them too)
        d.regime = rg
        d.gate, _ = read_gate(o.prod_data, core)
        self.update_guards(d, cfg, self.host_.production() == core, self.clock_, notes)
        # D47: the positions an AI core in virtual held overnight, from its last session's journal; recorded in
        # inputs.jsonl first (once a day), so a restart carries in the same positions before it replays the minutes
        carry, have = [], False
        for r in recs:
            if r.get("type") == "carry_in":
                have = True
                for c in r.get("positions") or []:
                    x = Carry.from_json(c)
                    if x is not None:
                        carry.append(x)
                break
        if not have and not o.recorded:
            prev = previous_day_folder(os.path.join(o.prod_data, "cores", core), day)
            if prev:
                carry = carried_out(prev)
            json_io.append_jsonl(inputs, {"type": "carry_in", "from": os.path.basename(prev) if prev else "",
                                          "positions": [c.to_json() for c in carry]})
        if carry:
            with self._quiet(have):   # a restart: the re-armed orders were audited when first placed
                d.runner.carry_in(carry)
            notes.append("%s: carried in %d position(s) held overnight (D47)" % (core, len(carry)))
        # a restart: the minutes already traded are replayed from inputs.jsonl (fresh journal, the same answer).
        # 12/23: the replay's closed trades are held in memory (lookups see them) and written to the trade stores only
        # if the replay stands; a pinned journal's trades were stored when they were traded (trade_memory)
        hold_replay_records(core)
        replay_kept = True
        replayed = 0
        seen_rows, read_rows, given = [], [], set()   # A198, A198, A282
        # A268: the entries held / tried again, each before the minute it names
        held_at = [(r["m"], bool(r.get("held", False)), r.get("why", "") or "") for r in recs
                   if r.get("type") == "entries_held" and is_int(r.get("m"))]
        held_next = [0]

        def apply_held(upto):
            while held_next[0] < len(held_at) and held_at[held_next[0]][0] <= upto:
                m0, h0, w0 = held_at[held_next[0]]
                d.runner.hold_entries(h0, m0, w0)
                held_next[0] += 1
        with audit.quiet():   # their audit events were emitted when they were first traded
            for r in recs:
                t = r.get("type")
                if t == "rows_seen":   # plan rows read before the stop, held for their minute
                    read_rows.extend(row_from_json(x) for x in r.get("rows") or [])
                    continue
                if t == "manual":
                    d.runner.manual(r["m"], r.get("request"))
                    continue
                if t == "config":
                    c, _ = load_core_config(r.get("core"))
                    if c is not None:
                        d.feed.push(c, r.get("changes") or [])
                    continue
                if t != "minute":
                    continue
                m = r["m"]
                if is_int(m):
                    apply_held(m)   # A268
                bars, rows = from_record(r)
                for p in rows:
                    d.symbols.add(p.symbol)
                seen_rows.extend(rows)
                w = r.get("wake")
                if isinstance(w, dict):   # A250b: the news wake given at this minute
                    d.wake_given = max(d.wake_given, w.get("t", 0) or 0)
                    d.runner.news_wake(m, w.get("detail", "") or "")
                if "daily" in r:   # A277: the levels learnt at this minute
                    for k, v in daily_stats_from_json({"symbols": r["daily"]}).items():
                        d.daily_added[k] = v
                        if d.strategy is not None:
                            d.strategy.add_daily(k, v)
                if isinstance(r.get("adv20"), dict):   # the hourly store's adv20 given at this minute
                    for k, v in r["adv20"].items():
                        if is_num(v):
                            d.adv20_added[k] = float(v)
                            self._give(d.strategy, "add_adv20", {k: float(v)})
                if isinstance(r.get("tech"), dict):   # the technical checks' bars before the day
                    for k, v in r["tech"].items():
                        d.tech_added[k] = v
                        self._give(d.strategy, "add_tech", {k: v})
                if "history" in r:   # A282
                    hist = bars_from_json(r["history"])
                    given.update(s for s, _ in hist)
                    d.runner.history(hist)
                given.update(s for s, _ in bars)
                if "late" in r:   # A199
                    late = bars_from_json(r["late"])
                    given.update(s for s, _ in late)
                    d.late_bars += len(late)
                    d.runner.late_bars(m, late)
                if "quotes" in r:   # A214: the recorded quotes, never a fresh read
                    qs = quotes_from_json(r["quotes"])
                    for q in qs:
                        d.quote_checks[q.symbol] = d.quote_checks.get(q.symbol, 0) + 1
                    d.quote_fills += d.runner.quote_exits(m, qs)
                lst = [row_from_json(x) for x in r["list"]] if "list" in r else None   # A258
                d.runner.minute(m, bars, rows, lst)
                d.next_minute = m + 1
                replayed += 1
            apply_held(1 << 20)   # A268: the held records past the last replayed minute
        # a change made while the manager was down: the file now differs from the last config the day traded on
        if replayed and not o.recorded and not closing:
            last = None
            for r in recs:
                if r.get("type") in ("config_start", "config"):
                    last = r.get("core")
            hs = self.host_.core(core)
            if hs is not None and last is not None and last != hs.json:
                changes = config_diff(last, hs.json)
                json_io.append_jsonl(inputs, {"type": "config", "m": d.next_minute, "core": hs.json,
                                              "changes": changes})
                d.feed.push(hs.cfg, changes)
                notes.append(core + ": core.json changed while the manager was down: applied on the next cycle")
        if replayed and prev_journal:
            replay_kept = self._check_replay(d, core, day, prev_journal, notes)
        if replay_kept:
            commit_replay_records(core)
        else:
            drop_replay_records(core)
            notes.append(core + ": the replay's trade records were dropped (the journal it replaced stands)")
        # A198: the plan rows already traded do not count as new again; rows read before the stop but not traded yet
        # wait for their minute with their first stamp; a row of the file in neither came while the manager was down
        if replayed or read_rows:
            d.src.mark_seen(seen_rows)
            d.src.restore_pending(read_rows)
            d.src.history_given(given)   # A282
            notes.append("%s: recovered %d minutes of %s from inputs.jsonl" % (core, replayed, cal.iso(day)))
        else:
            notes.append("%s: day %s started" % (core, cal.iso(day)))
        self.rebuild_after_fail_.discard(core)   # A268
        self.days_[core] = d
        return d

    @staticmethod
    def _give(strategy, method, items):
        """The technical checks' bars and the hourly store's adv20 to a strategy that reads them (a strategy without
        the reader takes nothing: the trading side's batch B port)."""
        f = getattr(strategy, method, None) if strategy is not None else None
        if f is None:
            return
        for k, v in items.items():
            f(k, v)

    def _check_replay(self, d, core, day, prev_journal, notes):
        """A186 / A187 / A283: the replay against the journal it replaced. A byte-identical replay drops the previous
        copy; any other difference is alerted (replay_diverged) and the previous journal stands (pinned;
        OSA_PIN_REPLAY=0 keeps the replay). A268: the rebuild after the core's error keeps the replay. -> whether the
        replay stands (its held trade records are then written)."""
        def fills_of(p):
            v = []
            for r in json_io.read_jsonl(p)[0]:
                if isinstance(r, dict) and r.get("type") == "fill":
                    v.append("%s %s %s %s@%s" % (r.get("time", ""), r.get("side", ""), r.get("symbol", ""),
                                                 r.get("qty", 0), r.get("price", 0)))
            return v
        jp = os.path.join(d.folder, "journal.jsonl")
        was, now_f = fills_of(prev_journal), fills_of(jp)
        was_text, now_text = json_io.read_text(prev_journal), json_io.read_text(jp)
        if was_text is not None and now_text is not None and was_text == now_text:
            try:
                os.remove(prev_journal)
            except OSError:
                pass
            return True
        was_text, now_text = was_text or "", now_text or ""
        fills_same = was == now_f
        if fills_same:   # the first row that differs
            a, line = 0, 1
            while a < len(was_text) and a < len(now_text) and was_text[a] == now_text[a]:
                if was_text[a] == "\n":
                    line += 1
                a += 1
            first = "the same fills; rows differ from line %d" % line
        else:
            i = 0
            while i < len(was) and i < len(now_f) and was[i] == now_f[i]:
                i += 1
            first = "fill %d: before %s, replayed %s" % (i + 1, was[i] if i < len(was) else "none",
                                                         now_f[i] if i < len(now_f) else "none")
        base = os.path.basename(prev_journal)
        stamp = base[len("journal_"):]   # "<time>.jsonl"
        replay_copy = os.path.join(d.folder, "restarts", "replay_" + stamp)
        json_io.atomic_write(replay_copy, now_text)
        pin = os.environ.get("OSA_PIN_REPLAY", "") != "0"
        after_fail = core in self.rebuild_after_fail_
        kept = True
        if after_fail:
            outcome = "the replay stands (the day rebuilt after the core's error, A268)"
        else:
            ok, why = d.runner.pin_to_journal(prev_journal) if pin else (False, "")
            if pin and ok:
                outcome = "the previous journal stands (pinned); the code trades on from here"
                kept = False
                dp = os.path.join(d.folder, "decisions.jsonl")
                prev_dec = os.path.join(d.folder, "restarts", "decisions_" + stamp)
                if os.path.exists(prev_dec):   # its decisions too: the replay's are kept beside it
                    try:
                        os.rename(dp, os.path.join(d.folder, "restarts", "replay_decisions_" + stamp))
                    except OSError:
                        pass
                    json_io.atomic_write(dp, json_io.read_text(prev_dec) or "")
            else:
                outcome = ("the replay stands (not pinned: " + why + ")") if pin else \
                    "the replay stands (OSA_PIN_REPLAY=0)"
        text = ("%s: the restart's replay of %s differs from the journal it replaced (%d fills before, %d replayed; "
                "%s): %s" % (core, cal.iso(day), len(was), len(now_f), first, outcome))
        notes.append(text)
        if not after_fail:   # A268: the error was alerted already
            raise_once(self.alerts_, "replay_diverged:%s:%s:%s" % (core, cal.iso(day), base),
                       "warn" if fills_same else "error", text, self.clock_)
        d.runner.session().decision({"type": "replay_diverged", "before": base,
                                     "replay": os.path.basename(replay_copy), "fills_before": len(was),
                                     "fills_replayed": len(now_f), "first": first, "outcome": outcome},
                                    cal.from_et(day, d.next_minute))
        return kept

    def trade_minutes(self, d, now, notes):
        inputs = os.path.join(d.folder, "inputs.jsonl")
        o = self.o
        # A200: the options activity files of the watched symbols, read when they change and kept with their epoch
        if d.lean is not None and not d.finished and hasattr(d.lean, "poll"):
            d.lean.poll(d.symbols, now)
        # the borrow facts: the asset list read again until that day's list is seen; one warning a day when it is
        # still not there at settings.borrow_list_warn_after (before it, a rules core's short is refused "borrow
        # status unknown")
        if d.borrow is not None and not o.recorded and not d.finished and not d.borrow.known():
            _poll_borrow(d, o.osa_data, cal.from_et(d.day, d.next_minute) + 60)
            last = d.borrow.lists[-1] if d.borrow.lists else None
            warn_after = getattr(d.runner.session().config().trade, "borrow_list_warn_after", 4 * 60 + 30)
            if not d.borrow.known() and now >= cal.from_et(d.day, warn_after):
                raise_once(self.alerts_, "borrow_list:" + cal.iso(d.day), "warn",
                           "borrow status unknown: the broker's asset list " +
                           ("was last refreshed " + last.asof if last is not None and last.asof else "is missing") +
                           " (shorts are not checked against it until today's list is read)", self.clock_)
        while not d.finished and d.next_minute < 1200:
            m = d.next_minute
            start = cal.from_et(d.day, m)
            if start + 60 + o.lag_sec > now:
                break
            s = d.runner.session()
            rows = d.src.new_rows(start + 60, d.day, now)
            seen = d.src.take_newly_seen()   # read this cycle: a restart holds them again (A198)
            if seen:
                json_io.append_jsonl(inputs, {"type": "rows_seen", "t": now, "rows": rows_json(seen)})
            for p in rows:
                d.symbols.add(p.symbol)
            d.symbols.update(d.strategy.watch() or [])
            for sym, p in s.day_state().positions.items():
                if p.qty > 0:
                    d.symbols.add(sym)
            self.manual_orders(d, m, start)
            # a working order's symbol is watched too: a manual buy of a symbol off the list got no bar
            for x in s.open_orders():
                d.symbols.add(x.in_.symbol)
            bars = d.src.bars_at(d.day, start, d.symbols)
            late = d.src.take_late()
            history = d.src.take_history()   # A282
            quotes = self.held_quotes(d, m, bars)   # A214
            lst = d.src.take_list(start + 60)   # A258
            # A277: a row's symbol the day's daily stats did not have: its levels from the market feed's daily cache,
            # looked for again every 10 minutes while not found
            daily = {}
            htf = daily_stats_htf
            if not o.recorded and d.strategy is not None:
                for p in rows:
                    if p.symbol in daily or not d.strategy.wants_daily(p.symbol):
                        continue
                    tr = d.daily_tried.get(p.symbol)
                    if tr is not None and m - tr < 10:
                        continue
                    d.daily_tried[p.symbol] = m
                    st = htf(o.osa_data, d.day, p.symbol)
                    if st is not None:
                        daily[p.symbol] = st
            for k, v in daily.items():
                d.daily_added[k] = v
                d.strategy.add_daily(k, v)
            # min_avg_dollar_volume_20d or max_order_pct_adv, adv20_source feed_then_store: the hourly bar store's adv20
            # for a row's symbol the feed's daily stats have none for (read once a day); kept in inputs.jsonl "adv20" (a
            # strategy without the reader: none). Both off: nothing read or recorded (adv20_store_wanted)
            adv = {}
            at = s.config().trade
            store = adv20_from_hourly_store
            wants_adv = getattr(d.strategy, "wants_adv20", None)
            if (not o.recorded and wants_adv is not None
                    and adv20_store_wanted(getattr(at, "min_avg_dollar_volume_20d", 0), getattr(at, "max_order_pct_adv", 0),
                                           getattr(at, "adv20_source", ""))):
                for p in rows:
                    if p.side != Dir.Long or p.symbol in d.adv20_tried or not wants_adv(p.symbol):
                        continue
                    d.adv20_tried.add(p.symbol)
                    if self.adv20_day_ != cal.iso(d.day):
                        self.adv20_day_ = cal.iso(d.day)
                        self.adv20_store_ = store(os.path.join(o.prod_data, "market/hourly/bars"), d.day)
                    v = self.adv20_store_.get(p.symbol, 0)
                    if v > 0:
                        adv[p.symbol] = v
            d.adv20_added.update(adv)
            self._give(d.strategy, "add_adv20", adv)
            # the technical entry checks: a long row's bars before the day from the tech-bars job's file, given once
            # (kept in inputs.jsonl "tech"); a strategy without the reader takes nothing, a core with the checks (and
            # momentum_fade_block) off reads nothing
            tech = {}
            d.src.news_ratings(getattr(at, "tech_entry_news", False))
            wants_tech = getattr(d.strategy, "wants_tech", None)
            tech_path = tech_bars_path
            if not o.recorded and wants_tech is not None and _tech_bars_wanted(at):
                for sym in sorted(d.symbols):
                    if sym in d.tech_added or not wants_tech(sym):
                        continue
                    tr = d.tech_tried.get(sym)
                    if tr is not None and m - tr < 10:
                        continue
                    d.tech_tried[sym] = m
                    j, _ = json_io.read_json(tech_path(o.prod_data, cal.iso(d.day), sym))
                    if isinstance(j, dict) and j.get("schema") == "tech_bars/1" and isinstance(j.get("bars"), dict):
                        tech[sym] = j["bars"]
            d.tech_added.update(tech)
            self._give(d.strategy, "add_tech", tech)
            # A250b: an AI core takes the newest strong news item due by this minute's end, once (at most 10 min old)
            wake = None
            if not o.recorded and self.ai_wake_.time > d.wake_given and is_ai_model(s.config().model):
                due = max(self.ai_wake_.fresh, self.ai_wake_.time)
                if due <= start + 60 and start + 60 - due <= 600:
                    wake = {"t": self.ai_wake_.time, "detail": self.ai_wake_.detail}
                    d.wake_given = self.ai_wake_.time
            rec = inputs_record(m, bars, rows, late, quotes, lst, history, daily)
            if tech:
                rec["tech"] = tech
            if adv:
                rec["adv20"] = adv
            if wake is not None:
                rec["wake"] = wake
            json_io.append_jsonl(inputs, rec)   # first the inputs, then the trading (restart-safe)
            if wake is not None:
                d.runner.news_wake(m, wake["detail"])
            if history:
                d.runner.history(history)   # A282: the bars before the symbol's first minute, no trading
            if late:   # A199: exits only, before this minute
                d.late_bars += len(late)
                n = d.runner.late_bars(m, late)
                if n:
                    notes.append("%s: %d exit fill(s) on bars that landed late" % (d.core, n))
                if not d.late_alerted and d.late_bars >= self.hs_.late_bars_alert:
                    d.late_alerted = True
                    raise_once(self.alerts_, "late_bars:%s:%s" % (d.core, cal.iso(d.day)), "warn",
                               "%s: %d bars landed after their minute was traded today (first %s %s); their exits "
                               "were checked late, entries never" % (d.core, d.late_bars, late[0][0],
                                                                    cal.hhmm(cal.to_et(late[0][1].t).minute)), now)
            if quotes:   # A214: exits only, before this minute's bars
                would = []
                for q in quotes:
                    d.quote_checks[q.symbol] = d.quote_checks.get(q.symbol, 0) + 1
                n = d.runner.quote_exits(m, quotes, would)
                d.quote_fills += n
                if n:
                    notes.append("%s: %d exit fill(s) on the quote of a held symbol with no bar (A214)" % (d.core, n))
                for f in would:   # PROD only (the twin has none): the owner is told the quote reached an exit
                    raise_once(self.alerts_, "quote_exit:%s:%s:%s:%d" % (d.core, cal.iso(d.day), f.symbol, f.order_id),
                               "error", "%s: %s has no bar at %s and its quote reached the %s (order %d, %s%s): a PROD "
                               "core's exits are its broker's, check the position (nothing was sent)"
                               % (d.core, f.symbol, cal.hhmm(m), "stop" if f.purpose == Purpose.Stop else "exit",
                                  f.order_id, "bid " if f.side == Side.Sell else "ask ",
                                  json_io.dumps(float(dollars(f.price)))), now)
            d.runner.minute(m, bars, rows, lst)
            self.held_bars_check(d, m, bars, now)
            d.next_minute = m + 1
        if not d.finished and d.next_minute >= 1200:
            self.finish_day(d, notes)

    def held_bars_check(self, d, m, bars, now):
        """A199: a held symbol (shares or a short) with no bar for held_no_bar_min minutes of the regular session: its
        stop is not watched, alerted once a symbol and day (error)."""
        for s, _ in bars:
            d.last_bar_m[s] = m
        if cal.session_at(cal.from_et(d.day, m)) != cal.Session.Regular:
            return
        st = d.runner.session().day_state()
        held = {k for k, p in st.positions.items() if p.qty > 0} | {k for k, p in st.shorts.items() if p.qty > 0}
        for s in sorted(held):
            last = d.last_bar_m.get(s)
            if last is None:
                d.last_bar_m[s] = m   # held from now (no bar seen yet): counted from here
                continue
            gap = m - last
            if gap >= self.hs_.held_no_bar_min:
                raise_once(self.alerts_, "held_no_bars:%s:%s:%s" % (d.core, cal.iso(d.day), s), "error",
                           "%s: %s is held and has had no bar for %d minutes (since %s): its stop and target are not "
                           "being checked%s" % (d.core, s, gap, cal.hhmm(last),
                                                (" on bars (checked on %d quote(s), A214)" % d.quote_checks[s])
                                                if s in d.quote_checks else ""), now)

    def held_quotes(self, d, m, bars):
        """A214: a rules day core's held symbol with an open exit stop or limit and no bar in minute m of the regular
        session: the feed's newest quote at or before the minute's end, when it is usable. A222: also a carried
        position's next-bar exit (any day core)."""
        out = []
        if self.quotes_ is None:
            return out
        s = d.runner.session()
        cfg = s.config()
        if not getattr(cfg.trade, "quote_exits", False):
            return out
        rules = not is_ai_model(cfg.model)
        start = cal.from_et(d.day, m)
        end = start + 60
        if cal.session_at(start) != cal.Session.Regular:
            return out
        with_bar = {x for x, _ in bars}
        st = s.day_state()
        held = {k for k, p in st.positions.items() if p.qty > 0} | {k for k, p in st.shorts.items() if p.qty > 0}
        for sym in sorted(held):
            if sym in with_bar:
                continue
            exit_ = False
            for x in s.open_orders(sym):
                i = x.in_
                if rules and i.side in (Side.Sell, Side.Cover) and i.type in (OrderType.Stop, OrderType.Limit):
                    exit_ = True
                if i.side in (Side.Sell, Side.Cover) and i.type == OrderType.Market and i.tag == "carried":
                    exit_ = True   # A222
            if not exit_:
                continue
            q = self.quotes_.quote(sym, end)
            if q is None:
                continue
            why = SnapshotQuotes.usable(q, end, cfg.trade.quote_max_age_sec)
            if why:
                # never a fill from a stale price: the exit waits for a fresh quote or a bar; said once a day
                if not self.o.recorded and sym not in d.stale_told:
                    d.stale_told.add(sym)
                    raise_once(self.alerts_, "stale_quote:%s:%s:%s" % (d.core, cal.iso(d.day), sym), "warn",
                               "%s: %s held without a bar and its quote is not usable (%s): no exit is filled on it; "
                               "the exit waits for a fresh quote or a bar" % (d.core, sym, why), end)
                continue
            out.append(q)
        return out

    def manual_orders(self, d, m, start):
        """The core's manual order requests written up to this minute."""
        from osa.trading.owner_controls import is_owner_control, write_owner_controls
        core_dir = os.path.join(self.o.prod_data, "cores", d.core)
        for f in manual_request_files(core_dir):
            req, why = json_io.read_json(f)
            if req is None:
                answer_manual_request(core_dir, f, {"file": os.path.basename(f)}, {"status": "error", "reason": why})
                continue
            r, _ = parse_manual_request(req)
            if r is not None and r.created_t > start:
                break   # written after this minute: its turn comes
            json_io.append_jsonl(os.path.join(d.folder, "inputs.jsonl"), {"type": "manual", "m": m, "request": req})
            res = d.runner.manual(m, req)
            a = req.get("action", "") if isinstance(req, dict) else ""
            if isinstance(a, str) and is_owner_control(a):   # A485: what the owner set by hand today
                write_owner_controls(core_dir, cal.iso(d.day), d.runner.session().owner())
            answer_manual_request(core_dir, f, req, res)

    def finish_day(self, d, notes):
        s = d.runner.finish()
        d.finished = True
        j = s.to_json()
        j["late_bars"] = d.late_bars
        if d.quote_fills:
            j["quote_fills"] = d.quote_fills   # A214 (a day without any keeps the old summary)
        j["errors"] = d.errors
        json_io.atomic_write(os.path.join(d.folder, "summary.json"), json_io.dump1(j) + "\n")
        notes.append("%s: day %s finished, realized %s" % (d.core, cal.iso(d.day), json_io.dumps(float(dollars(s.realized)))))
        self.carry_alerts(d, notes)

    def carry_alerts(self, d, notes):
        """A222: a long the day-end flatten could not sell (no bar, A201) is carried into the next session: alerted
        the first time (carried:<core>:<day>:<symbol>) and escalated when it is carried again (carried_again). A
        carried short: the same, covered there."""
        iso = cal.iso(d.day)
        for c in carried_out(d.folder):
            if not carried_for_next_bar(c):
                continue
            days = carried_days(c)
            sh = c.side == Dir.Short
            qty = "%d %s%s" % (c.qty, c.symbol, " short" if sh else "")
            closed = "covered" if sh else "sold"
            # an AI core in virtual is never flattened: its short is held at every day end, so the first carry is no fault
            ai_short = sh and gate_mode(d.runner.session().config()) == GateMode.AiVirtualFree
            if days <= 1 and not ai_short:
                raise_once(self.alerts_, "carried:%s:%s:%s" % (d.core, iso, c.symbol), "error",
                           "%s: %s carried past the %s day end (the flatten found no bar, A201): %s at the next "
                           "session's first bar, or its first usable quote (A222)" % (d.core, qty, iso, closed),
                           self.clock_)
            elif days > 1:
                raise_once(self.alerts_, "carried_again:%s:%s:%s" % (d.core, iso, c.symbol), "error",
                           "%s: %s carried again past the %s day end (day %d; no bar and no usable quote all session): "
                           "check the symbol, it is %s at the next session's first bar or usable quote"
                           % (d.core, qty, iso, days, closed), self.clock_)
            notes.append("%s: %s carried into the next session (no bar at the day end%s)"
                         % (d.core, qty, ", day %d" % days if days > 1 else ""))

    def carries_in(self, core, cfg, day):
        """A267: a disabled core still starts its day when its last day carried virtual positions out."""
        if self.o.recorded or cfg.run_mode != "virtual":
            return False
        iso = cal.iso(day)
        c = self.carry_looked_.get(core)
        if c is not None and c[0] == iso:
            return c[1]
        prev = previous_day_folder(os.path.join(self.o.prod_data, "cores", core), day)
        yes = bool(prev) and bool(carried_out(prev))
        self.carry_looked_[core] = (iso, yes)
        return yes

    def core_failed(self, core, day, where, what, now, notes):
        """A141 / A268: a core whose day threw: its new entries are held (recorded in inputs.jsonl), its day is
        rebuilt from its inputs on the next cycle and its positions keep their exits; the entries are tried again
        after 1, 2, 5, then 15 minutes. The other cores and the process go on."""
        iso = cal.iso(day)
        why = where + " failed: " + what
        f = self.fails_.get(core)
        if f is None or f.day != iso:
            f = self.fails_[core] = _CoreFail(iso)
        exits_threw = f.held and f.released_at == 0   # the entries were held already: the exits threw
        f.fails += 1
        f.whys.append(why)
        mins = _BACK_MIN[min(f.fails, 4) - 1]
        f.retry = now + mins * 60
        f.skip_until = f.retry if exits_threw else 0
        f.held, f.released_at, f.recovered = True, 0, False
        folder = os.path.join(self.o.prod_data, "cores", core, iso)
        if not self.o.recorded and os.path.exists(folder):
            m = 240
            for r in json_io.read_jsonl(os.path.join(folder, "inputs.jsonl"))[0]:
                if isinstance(r, dict) and r.get("type") == "minute" and is_int(r.get("m")):
                    m = r["m"]
            json_io.append_jsonl(os.path.join(folder, "inputs.jsonl"),
                                 {"type": "entries_held", "held": True, "m": m, "why": why})
        text = ("core %s: %s; new entries held, its positions keep their exits; %s%s (failure %d today; the other "
                "cores go on)" % (core, why, "the day is tried again at " if exits_threw else "entries tried again at ",
                                  cal.hhmm(cal.to_et(f.retry).minute), f.fails))
        notes.append(text)
        # each failure alerted; one that repeats with the same error at the 15 minute tries: once an hour
        same = len(f.whys) >= 2 and f.whys[-2] == why
        if f.fails <= 4 or not same or f.fails % 4 == 0:
            raise_once(self.alerts_, "core_exception:%s:%s%s" % (core, iso, ":%d" % f.fails if f.fails > 1 else ""),
                       "error", text, now)
        self.days_.pop(core, None)   # rebuilt from its inputs on the next cycle (the minute may be half applied)
        self.rebuild_after_fail_.add(core)
        self.exposure_.set(core, lambda sym: 0)

    def finish_earlier_day(self, core, cfg, today, now, notes):
        """A144: a manager down across a day's end (20:00) never finished that day. At a core's first day of this
        run, its newest earlier day with inputs and no summary.json is replayed from its inputs.jsonl and finished,
        before today starts (virtual days only)."""
        if self.o.recorded or core in self.earlier_checked_:
            return
        self.earlier_checked_.add(core)
        if self.days_.get(core) is not None:
            return   # this run traded an earlier day of the core: it finished it (or stopped it)
        prev = previous_day_folder(os.path.join(self.o.prod_data, "cores", core), today)
        if (not prev or os.path.exists(os.path.join(prev, "summary.json"))
                or not os.path.exists(os.path.join(prev, "inputs.jsonl"))):
            return
        pd = cal.parse_date(os.path.basename(prev))
        if pd is None:
            return
        c0, have_start = None, False
        for r in json_io.read_jsonl(os.path.join(prev, "inputs.jsonl"))[0]:
            if isinstance(r, dict) and r.get("type") == "config_start":
                c0, _ = load_core_config(r.get("core"))
                have_start = c0 is not None
                break
        iso = cal.iso(pd)
        if not have_start or c0.run_mode != "virtual":
            notes.append("%s: day %s was not finished; left as it is (%s)" % (
                core, iso, "not a virtual day" if have_start else "no config_start in its inputs"))
            return
        try:
            with audit.quiet():   # its events were audited when first traded; the day's audit file is sealed
                d = self.ensure_day(core, cfg, pd, notes, True)
                if d is None:
                    return
                self.finish_day(d, notes)
                self.export_ledger(d, core, self.host_.production(), notes)
            notes.append("%s: day %s was not finished (the manager was down at its end): replayed to minute %s and "
                         "finished now (A144)" % (core, iso, cal.hhmm(d.next_minute)))
            raise_once(self.alerts_, "late_finish:%s:%s" % (core, iso), "warn",
                       "core %s: day %s finished late (the manager was down at its end), from its inputs to %s"
                       % (core, iso, cal.hhmm(d.next_minute)), now)
        except Exception as e:   # today still starts: only the earlier day is left unfinished
            text = "core %s: day %s could not be finished late (%s); today starts without it" % (core, iso, e)
            notes.append(text)
            raise_once(self.alerts_, "late_finish:%s:%s" % (core, iso), "error", text, now)
            self.days_.pop(core, None)
            self.exposure_.set(core, lambda sym: 0)

    # ---- one cycle ----
    def cycle(self, now):
        o = self.o
        notes = []
        self.clock_ = now
        level2_context.publish(o.prod_data, now)   # Level 2 as data for the AI cores' context (docs/level2.md)
        audit.tick(now)   # the audit trail seals the days before today
        # 1. configs
        changed = {}
        for c in self.host_.begin_cycle(now, "manager"):
            notes.append("%s: %s%s" % (c.core, c.action, " - " + c.detail if c.detail else ""))
            if c.action != "refused":
                changed[c.core] = c
        # 2. jobs (A210: the ai group's manager runs none: the rules manager is their one owner)
        jobs_here = o.group != "ai"
        if jobs_here:
            ok, why = self.jobs_file_.reload(self.jobs_)
            if ok:
                self.sched_.set_jobs(self.jobs_)
                notes.append("jobs: %d in the list" % len(self.jobs_))
            elif why and why != self.jobs_error_:
                notes.append("jobs: " + why)
            self.jobs_error_ = why
        ch, hs = self.health_file_.reload(self.hs_)
        if ch:
            self.hs_ = hs
            self.alerts_.set_cap(hs.alert_daily_cap)
        cp = ticker_cap_path(o.prod_data, o.repo)
        if cp != self.cap_file_.path:
            self.cap_file_ = TickerCapFile(cp)
        before = self.cap_file_.error
        if self.cap_file_.reload(self.cap_):
            notes.append("ticker_cap: mode " + ticker_cap_mode_name(self.cap_[0].mode))
        if self.cap_file_.error and self.cap_file_.error != before:
            notes.append("ticker_cap: " + self.cap_file_.error)
        if jobs_here:
            for n in self.runner_.poll(now):
                notes.append("job " + n)
            for name, code in self.runner_.reaped():
                self.job_ended(name, code, now, notes)
            self.check_heartbeats(now, notes)
        if not o.recorded:
            self.read_bus(now, notes)   # A250: the jobs' news wakes; A250b: the AI cores'
        if o.run_jobs and jobs_here:
            self._run_jobs(now, notes)
        # 3. the hold cores' daily steps (before the SIP cores: those return early on a non-trading day)
        if o.memory and self.hold_.wants_trade_memory() and self.memory_ is None:
            self.memory_ = open_trade_memory(o.prod_data, True, notes)
        self.hold_.set_trade_memory(self.memory_ if o.memory else None)
        on, hwhy = halt_on(o.prod_data)
        if not on:
            self.hold_halt_seen_ = 0
            self.hold_.set_halt(0, "")
        else:
            frm = halt_since(o.prod_data)
            if frm == 0:   # an unreadable brokers folder
                if not self.hold_halt_seen_:
                    self.hold_halt_seen_ = now
                frm = self.hold_halt_seen_
            self.hold_.set_halt(frm, "HALT is on (" + hwhy + ")")
        # A141: an exception in the hold cores' steps is alerted (once a day) and the cycle goes on
        day_iso = cal.iso(cal.to_et(now).date)
        try:
            notes.extend(self.hold_.cycle(now, False))
            failed = self.hold_.failed() if hasattr(self.hold_, "failed") else {}
            for core, why in sorted(failed.items()):   # A183: one alert a day per failing hold core (the others ran)
                raise_once(self.alerts_, "hold_exception:%s:%s" % (core, day_iso), "error",
                           "hold core %s: its step failed (%s): retried each cycle" % (core, why), now)
            for core, (wday, text) in sorted(self.hold_.warnings().items()):   # A436
                raise_once(self.alerts_, "hold_no_bars:%s:%s" % (core, wday), "error", "hold core %s: %s" % (core, text),
                           now)
        except Exception as e:
            text = "hold cores: the cycle failed (%s): retried next cycle" % e
            notes.append(text)
            raise_once(self.alerts_, "hold_exception:" + day_iso, "error", text, now)
        # the hold cores count as holders for the per-ticker cap (their open positions' cost)
        for name in list(self.hold_.cores()):
            def held(sym, name=name):
                m = 0
                c = self.hold_.cores().get(name)
                if c is None:
                    return m
                for p in c.book().state().positions.values():
                    if p.plan is not None and p.plan.symbol == sym and p.shares > 0:
                        m += p.cost
                return m
            c0 = self.hold_.cores().get(name)
            if c0 is not None:
                self.exposure_.set_ai(name, is_ai_model(c0.config().model))   # A192
            self.exposure_.set(name, held)
        # A286: the owner's queued notes edits (osa ai memory edit) saved by the memory's writer, this manager (live)
        if not o.recorded:
            for name in sorted(self.days_):
                strat = self.days_[name].strategy
                if isinstance(strat, AiTraderStrategy) and strat.memory() is not None:
                    for n in apply_owner_edits(strat.memory(), o.prod_data, name, now):
                        self.alerts_.raise_("ai_memory_edit:%s:%d" % (name, now), "info", n, now)
                        notes.append(n)
        # the owner 12/23 (rate limits): one alert per new block of an AI login (ai_limits.py); the calls wait it out
        if not o.recorded:
            for agent in AI_LOGINS:
                why = ai_limit_why(agent, int(time.time()))
                if why and why != self.ai_limit_alerted_.get(agent, ""):
                    self.alerts_.raise_("ai_rate_limited:" + agent, "warn", why + ": its AI calls are skipped until then",
                                        now)
                self.ai_limit_alerted_[agent] = why
        # 4. trading: each running core trades the finished minutes of today
        et = cal.to_et(now)
        if not cal.is_trading_day(et.date):
            if not o.recorded:
                for name, st in sorted(self.host_.cores().items()):
                    if st.good and not is_hold_model(st.cfg.model) and self.owns(name, st, et.date):
                        refuse_manual_requests(o.prod_data, name, "today is not a trading day", now)
            return notes
        prod = self.host_.production()
        self.ready_day_ = cal.iso(et.date)
        self.ready_ = read_ready_block(o.prod_data, self.ready_day_)
        cores = self.host_.cores()
        for name in sorted(cores):
            st = cores[name]
            if not st.good or is_hold_model(st.cfg.model):
                continue
            if not self.owns(name, st, et.date):
                continue   # A210: the other group's manager runs it
            ex = self.days_.get(name)
            have = ex is not None and ex.day == et.date
            # a disabled core does not start a day (a running one keeps its exits), unless it carried positions in
            if not st.cfg.enabled and not have and not self.carries_in(name, st.cfg, et.date):
                if not o.recorded:
                    refuse_manual_requests(o.prod_data, name, "the core is disabled", now)
                continue
            if et.minute < 240:
                continue
            fail = self.fails_.get(name)
            if fail is not None and fail.day != cal.iso(et.date):
                fail = None
            if fail is not None and fail.skip_until > now:
                continue   # A268: the exits threw; tried again then
            where = "the day's start"
            try:
                if not have:
                    self.finish_earlier_day(name, st.cfg, et.date, now, notes)   # A144
                d = self.ensure_day(name, st.cfg, et.date, notes)
                if d is None:
                    continue
                where = "trading"
                c = changed.get(name)
                if c is not None and have:
                    if not o.recorded:   # first the inputs (a restart replays it at the same minute), then the change
                        json_io.append_jsonl(os.path.join(d.folder, "inputs.jsonl"),
                                             {"type": "config", "m": d.next_minute, "core": st.json,
                                              "changes": c.changes})
                    d.feed.push(st.cfg, c.changes)
                if fail is not None:   # A268: the day's errors stay on the rebuilt day
                    for w in fail.whys:
                        if w not in d.errors:
                            d.errors.append(w)
                if fail is None and d.runner.entries_held() and not d.finished:   # held by an earlier run's error
                    if not o.recorded:
                        json_io.append_jsonl(os.path.join(d.folder, "inputs.jsonl"),
                                             {"type": "entries_held", "held": False, "m": d.next_minute,
                                              "why": "the manager restarted"})
                    d.runner.hold_entries(False, d.next_minute, "the manager restarted")
                    notes.append(name + ": new entries tried again (held by an earlier run's error, A268)")
                self.update_guards(d, st.cfg, name == prod, now, notes)
                self.trade_minutes(d, now, notes)
                if d.finished and not o.recorded:
                    refuse_manual_requests(o.prod_data, name, "the core's day is over (20:00)", now)
                self.watch_core(d, now, notes)
                self.export_ledger(d, name, prod, notes)
                if fail is not None and fail.held and not d.finished:   # A268: tried again, then told when it ran
                    if fail.released_at == 0 and now >= fail.retry:
                        if not o.recorded:
                            json_io.append_jsonl(os.path.join(d.folder, "inputs.jsonl"),
                                                 {"type": "entries_held", "held": False, "m": d.next_minute,
                                                  "why": "tried again after the error"})
                        d.runner.hold_entries(False, d.next_minute, "tried again after the error")
                        fail.released_at = now
                        notes.append(name + ": new entries tried again after the error (A268)")
                    elif fail.released_at and now - fail.released_at >= 60:
                        fail.held, fail.recovered = False, True
                        text = "core %s: recovered: new entries again after %d failure(s) today (last: %s)" % (
                            name, fail.fails, fail.whys[-1])
                        notes.append(text)
                        raise_once(self.alerts_, "core_recovered:%s:%s:%d" % (name, cal.iso(et.date), fail.fails),
                                   "info", text, now)
            except Exception as e:
                self.core_failed(name, et.date, where, str(e) or type(e).__name__, now, notes)
        self.write_day_symbols(et.date)   # A123: the feed follows what the day cores hold and work
        # the ready marker: every enabled core finished today's session with no errors (A210: the rules or the all
        # manager writes it; a core the other manager runs is judged from its summary.json)
        sip = [c for c in self.host_.running() if not is_hold_model(self.host_.core(c).cfg.model)]
        all_ = bool(sip) and o.group != "ai"
        for c in sip:
            if not all_:
                break
            if not self.owns(c, self.host_.core(c), et.date):
                if not self.finished_on_disk(c, et.date, True):
                    all_ = False
                continue
            x = self.days_.get(c)
            if x is None or not x.finished or x.day != et.date or x.errors:
                all_ = False
        if all_:
            marker = os.path.join(o.prod_data, "var/ready/full_virtual_session.ok")
            text = json_io.read_text(marker) or ""
            if not text.startswith(cal.iso(et.date)):
                json_io.atomic_write(marker, cal.iso(et.date) + " full virtual session, errors 0, cores:" +
                                     "".join(" " + c for c in sip) + "\n")
                notes.append("ready: %s full virtual session written" % cal.iso(et.date))
        self.day_end_scoring(et.date, et.minute, now, notes)
        return notes

    def _run_jobs(self, now, notes):
        missed = {}   # A207: job -> [slots, first minute, last minute]
        for a in self.sched_.tick(now, self.runner_.running, self.runner_.last_exit):
            if a.action == "missed":
                x = missed.setdefault(a.job, [0, a.minute, a.minute])
                x[0] += 1
                x[2] = a.minute
            if a.action in ("start", "wake"):
                for j in self.sched_.jobs():
                    if j.name != a.job:
                        continue
                    ok, w = self.runner_.start(j, now)
                    notes.append("job " + a.job + (": started (" + a.detail + ")" if ok else ": not started: " + w))
                    if not ok and w != "still running":
                        self.job_ended(a.job, 127, now, notes)   # a start that fails is a failed run
            else:
                notes.append("job %s: %s %s" % (a.job, a.action, a.detail))
        # A207: since A204 a missed slot is real: one alert a cycle that has any (not on the first start without a
        # handled-slots record, whose "missed" are the old guess)
        if missed and self.jobs_record_:
            slots = sum(x[0] for x in missed.values())
            shown = []
            for k in sorted(missed)[:5]:
                n, a0, a1 = missed[k]
                shown.append(k + " " + cal.hhmm(a0) + ("-%s (%d)" % (cal.hhmm(a1), n) if n > 1 else ""))
            lst = ", ".join(shown)
            if len(missed) > 5:
                lst += ", and %d more jobs" % (len(missed) - 5)
            text = "%d job slot%s passed while the manager was not running and were not run: %s" % (
                slots, "" if slots == 1 else "s", lst)
            self.alerts_.raise_("jobs_missed", "warn", text, now)
            notes.append("health: " + text)
        self.jobs_record_ = True
        if self.sched_.done_changed():   # A204: kept for a restart (a failed write: the next change writes it again)
            ok, w = json_io.atomic_write(os.path.join(self.o.prod_data, "var", "scheduler_done.json"),
                                         json.dumps(self.sched_.done_state(), separators=(",", ":")) + "\n")
            if not ok:
                notes.append("jobs: cannot keep the handled slots: " + w)

    def write_day_symbols(self, day):
        """A123: written only when it changes, never by a recorded-day run (its holdings are not the live day's)."""
        if not self.o.prod_data or self.o.recorded:
            return
        text = json_io.dump1(day_symbols(self.days_, day)) + "\n"
        if text == self.day_symbols_written_:
            return
        path = day_symbols_path(self.o.prod_data, "_ai" if self.o.group == "ai" else "")
        if json_io.read_text(path) == text:
            self.day_symbols_written_ = text
            return
        ok, _ = json_io.atomic_write(path, text)
        if ok:
            self.day_symbols_written_ = text

    def export_ledger(self, d, core, prod, notes):
        """The engine's trade ledger of the core's day under the output root, rewritten when the journal grew."""
        journal = os.path.join(d.folder, "journal.jsonl")
        try:
            size = os.path.getsize(journal)
        except OSError:
            return
        key = core + "|" + cal.iso(d.day)
        if self.ledger_size_.get(key) == size:
            return
        cfgs = {k: v.cfg for k, v in self.host_.cores().items() if v.good}
        folders, _ = ledger_folders(cfgs, prod)
        self.ledger_size_[key] = size
        f = folders.get(core)
        if f is None:
            return
        ok, why = write_ledger(journal, read_output_root(self.o.prod_data).root, f, cal.iso(d.day))
        if not ok:
            notes.append(core + ": ledger not written: " + why)

    def update_guards(self, d, cfg, production, now, notes):
        """The PROD regime guard, the PROD auto pause, the readiness guard and HALT, set on the core's session when
        they change. An enforced guard on the production core is logged and alerted once a day; a dev core's shadow
        guard is only logged."""
        o = self.o
        s = d.runner.session()
        s.set_production(production)
        pause = read_auto_pause(o.prod_data, d.core) if production else None
        g = entry_guards_for(cfg, production, d.regime, d.gate, pause)
        for x in g:   # an enforced auto pause holds until the owner clears it
            if x.kind == "auto_pause" and x.enforce and not (pause is not None and pause.paused) and not o.recorded:
                p = AutoPauseState()
                p.paused = True
                p.since = cal.et_iso(now)
                p.why = x.why
                p.red_weeks = d.gate.red_weeks_in_row if d.gate is not None else 0
                write_auto_pause(o.prod_data, d.core, p)
        if self.ready_day_ == cal.iso(d.day):   # a readiness FAIL: a shadow record (A284: never enforced)
            g.extend(ready_guards_for(production, self.ready_, cfg.run_mode == "virtual"))
        # HALT: every core's new entries, virtual and AI cores too, from the time it was set; the working entries
        # are cancelled; exits go. An unreadable brokers folder counts as halted, from now.
        on, hwhy = halt_on(o.prod_data)
        if not on:
            d.halt_from = 0
        else:
            frm = halt_since(o.prod_data)
            if frm == 0:
                if not d.halt_from:
                    d.halt_from = now
                frm = d.halt_from
            g.append(EntryGuard("halt", True, "HALT is on (" + hwhy + ")", from_t=frm, cancel_working=True))
        # A272: the old OSA's kill files (the engine's live/broker_switches old_kills): the twin has no reader yet
        sig = "prod" if production else "dev"
        for x in g:
            sig += "|%s%s%s@%d-%d" % (x.kind, ":enforce:" if x.enforce else ":shadow:", x.why, x.from_t,
                                      getattr(x, "until", 0) or 0)
        if sig == d.guard_sig:
            return
        first = not d.guard_sig
        d.guard_sig = sig
        s.set_entry_guards(g)
        day = cal.iso(d.day)
        if not g:
            if not first:
                notes.append(d.core + ": entry guards cleared")
            return
        for x in g:
            rec = {"type": "entry_guard_set", "kind": x.kind, "mode": "enforce" if x.enforce else "shadow",
                   "production": production, "regime": d.regime.label, "declared": cfg.regime, "why": x.why}
            if x.from_t:
                rec["from"] = cal.et_iso(x.from_t)
            if getattr(x, "until", 0):
                rec["until"] = cal.et_iso(x.until)
            s.decision(rec, now)
            notes.append("%s: %s%s%s" % (d.core, x.kind, " (enforced): " if x.enforce else " (shadow): ", x.why))
            if x.kind == "old_kill":   # A272: said once a day per core, whatever its role
                raise_once(self.alerts_, "old_kill:%s:%s" % (d.core, day), "warn", d.core + ": " + x.why, now)
            elif production and (x.enforce or x.kind in ("auto_pause", "ready_guard")):   # the virtual flags too
                raise_once(self.alerts_, "%s:%s:%s" % (x.kind, d.core, day), "warn",
                           "PROD core %s: %s" % (d.core, x.why), now)

    def read_bus(self, now, notes):
        """A250: the news bus's new lines. The first look takes the end of the file (an old event is not news), but
        (A273) the closed-market events of its last 4 MB still queued for the next session are read again; a file that
        got shorter was started again. Whole lines only."""
        p = os.path.join(read_output_root(self.o.prod_data).root, "news", "bus", "events.jsonl")
        try:
            size = os.path.getsize(p)
        except OSError:
            return
        cap = 4 << 20
        first = self.bus_off_ < 0 or p != self.bus_path_
        try:
            with open(p, "rb") as f:
                if first:
                    self.bus_path_ = p
                    self.bus_off_ = max(0, size - cap)
                    if self.bus_off_ > 0:   # from the next whole line
                        f.seek(self.bus_off_)
                        self.bus_off_ += len(f.readline())
                if size < self.bus_off_:
                    self.bus_off_ = 0
                if size == self.bus_off_:
                    return
                want = min(size - self.bus_off_, cap)
                f.seek(self.bus_off_)
                data = f.read(want)
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            if want >= cap:
                self.bus_off_ += want   # one line over 4 MB: not a bus line
            return
        self.bus_off_ += end + 1
        for line in data[:end].split(b"\n"):
            try:
                j = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                j = None
            e = wake_event_of(j)
            if not e.matches or e.time > now + 60:
                continue
            if first:
                if not (e.fresh > e.time and now - e.fresh <= 600):   # A273
                    continue
            elif now - max(e.fresh, e.time) > 600:
                continue
            if self.o.run_jobs and self.o.group != "ai":
                self.sched_.wake(e)
            # A475: a macro release and an event the owner sent wake the AI cores as strong news does
            if e.matches & {"news_strong", "macro", "owner"}:
                w = self.ai_wake_
                if max(e.fresh, e.time) >= max(w.fresh, w.time):
                    self.ai_wake_ = e

    def day_end_scoring(self, day, minute, now, notes):
        """Once every running day core finished today (or at 20:30 in any case): the daily report, each core's gate
        status and the PROD core's alerts. Once a day; a restart runs it again (alerts are raised once by key)."""
        dd = cal.iso(day)
        if not self.o.scoring or self.o.group == "ai" or self.scored_day_ == dd or minute < 1200:
            return
        done = True
        for c in self.host_.running():
            st = self.host_.core(c)
            if is_hold_model(st.cfg.model):
                continue
            if not self.owns(c, st, day):   # A210: the other manager's core: its summary.json on disk
                if not self.finished_on_disk(c, day, False):
                    done = False
                continue
            x = self.days_.get(c)
            if x is None or x.day != day or not x.finished:
                done = False
        if not done and minute < 1230:
            return
        self.scored_day_ = dd
        r = run_daily_scoring(ReportOptions(self.o.prod_data, self.o.osa_data, dd, now), self.alerts_)
        notes.extend("score: " + n for n in r.notes)

    def status(self, now):
        cores = {}
        for name in sorted(self.days_):
            d = self.days_[name]
            s = d.runner.session()
            st = s.day_state()
            held = sum(p.qty for p in st.positions.values())
            c = {"day": cal.iso(d.day), "next_minute": cal.hhmm(d.next_minute), "finished": d.finished,
                 "realized": float(dollars(st.realized)), "cash": float(dollars(st.cash)), "shares_held": held,
                 "symbols": len(d.symbols), "refusals": s.refusals(), "ticker_cap": s.ticker_cap_status()}
            if d.strategy is not None:
                x = d.strategy.status()
                if isinstance(x, dict):
                    c.update(x)
            c["health"] = self.watch_.status(name, cal.iso(d.day))
            cores[name] = c
        services = {k: {"heartbeat_age_sec": b.age, "stale": b.stale, "stale_restarts": b.restarts}
                    for k, b in sorted(self.beats_.items())}
        flags = ["job %s: failed %d runs in a row" % (j, self.job_health_.get(j).streak)
                 for j in self.job_health_.flagged()]
        flags += ["service %s: heartbeat stale" % k for k, b in sorted(self.beats_.items()) if b.stale]
        flags += ["core %s: every entry refused" % k for k, d in sorted(self.days_.items())
                  if self.watch_.flagged(k, cal.iso(d.day))]
        today = cal.iso(cal.to_et(now).date)
        for k, f in sorted(self.fails_.items()):   # A141 / A268
            if f.day == today and f.held:
                t = "error (%d today): %s; new entries held, tried again at %s" % (
                    f.fails, f.whys[-1], cal.hhmm(cal.to_et(f.retry).minute))
                flags.append("core %s: %s" % (k, t))
                if k in cores:
                    cores[k]["stopped"] = t
                    cores[k]["entries_held"] = True
        cap = ticker_cap_json(self.cap_[0])
        would = refused = 0
        for d in self.days_.values():
            t = d.runner.session().ticker_cap_status()
            would += t.get("shadow_would_refuse", 0)
            refused += t.get("refused", 0)
        cap["shadow_would_refuse"] = would
        cap["refused"] = refused
        cap["error"] = self.cap_file_.error
        out = {"time": cal.et_iso(now), "cores": cores, "hold": self.hold_.status(now), "jobs_error": self.jobs_error_,
               "ticker_cap": cap,
               "health": {"flags": flags, "jobs": self.job_health_.status(), "services": services,
                          "alerts": self.alerts_.status(), "loop": self.loop_.status(),
                          "settings_error": self.health_file_.error()}}
        if self.o.group != "all":
            out["group"] = self.o.group   # A210 (all: the file of before)
        if self.o.group == "ai":
            out["health"].pop("jobs", None)   # no jobs here: the rules manager's file has them
        return out

    # ---- health ----
    def job(self, name):
        for j in self.sched_.jobs():
            if j.name == name:
                return j
        return None

    def job_ended(self, name, code, now, notes):
        """(1) a failure streak: flagged in status, one alert when it reaches the job's fail_alert_after."""
        j = self.job(name)
        after = j.fail_alert_after if j is not None else 3
        h = self.job_health_.get(name)
        was = h is not None and h.flagged
        if self.job_health_.on_exit(name, code, after, j.clear_after if j is not None else 1):
            text = "job %s failed %d runs in a row (last exit %d, log logs/jobs/%s.log)" % (name, after, code, name)
            self.alerts_.raise_("job_fail_streak:" + name, "warn", text, now)
            notes.append("health: " + text)
        elif was and code == 0 and not self.job_health_.get(name).flagged:
            notes.append("health: job %s ran clean again" % name)

    def check_heartbeats(self, now, notes):
        """(2) a running service whose heartbeat file is older than stale_sec: flagged, alerted once per run, and
        stopped unless its restart policy is never (the scheduler then starts it again per the policy)."""
        for j in self.sched_.jobs():
            if j.kind != JobKind.Service or not j.heartbeat_file:
                continue
            b = self.beats_.setdefault(j.name, _Beat())
            if not self.runner_.running(j.name):
                b.age, b.stale = -1, False
                continue
            started = self.runner_.started(j.name)
            try:
                mt = int(os.stat(os.path.join(self.o.prod_data, j.heartbeat_file)).st_mtime)
            except OSError:
                mt = -1
            b.age = heartbeat_age(started, mt, now)
            b.stale = heartbeat_stale(started, mt, j.stale_sec, now)
            if not b.stale or b.flagged_run == started:
                continue
            b.flagged_run = started
            restart = j.restart != Restart.Never
            text = ("service %s: heartbeat %s not updated for %d s (stale_sec %d)%s"
                    % (j.name, j.heartbeat_file, b.age, j.stale_sec,
                       ": stopped, its restart policy starts it again" if restart else ": left running (restart never)"))
            self.alerts_.raise_("service_stale:" + j.name, "warn", text, now)
            notes.append("health: " + text)
            if restart and self.runner_.terminate(j.name, now):
                b.restarts += 1

    def watch_core(self, d, now, notes):
        """(3) a core whose every entry is refused: counted once a minute from its day files. Also what the core's
        day flagged for the owner (levels clamped, ...) and the virtual daily loss with open P/L: one alert each."""
        for key, text in d.runner.session().take_flags():
            if not self.o.recorded:
                i = key.find(":")
                k = (key[:i] + ":" + d.core + ":" + cal.iso(d.day) + key[i:]) if i >= 0 else \
                    (key + ":" + d.core + ":" + cal.iso(d.day))
                raise_once(self.alerts_, k, "warn", d.core + ": " + text, now)
        if d.finished:
            return
        l = d.runner.session().open_loss()
        if not self.o.recorded and l:
            raise_once(self.alerts_, "daily_loss_open:%s:%s" % (d.core, cal.iso(d.day)), "warn",
                       "%s: max_daily_loss %.0f reached with open positions (closed %.2f, open %.2f, total %.2f) at %s; "
                       "virtual: entries go on, logged" % (d.core, l.get("limit", 0.0), l.get("realized", 0.0),
                                                           l.get("open", 0.0), l.get("total", 0.0), l.get("at", "")),
                       now)
        et = cal.to_et(now)
        if et.date != d.day or et.minute < self.hs_.refusal_check_minute:
            return
        day = cal.iso(d.day)
        if self.watch_.flagged(d.core, day):
            return
        k = d.core + "|" + day
        if self.watched_minute_.get(k) == et.minute:
            return
        self.watched_minute_[k] = et.minute
        refusals, placed = count_refusals(d.folder)
        if self.watch_.check(d.core, day, et.minute, refusals, placed, self.hs_):
            text = "core %s: %d entries refused and 0 placed by %s (see %s/decisions.jsonl)" % (
                d.core, refusals, cal.hhmm(et.minute), day)
            self.alerts_.raise_("core_all_refused:" + d.core, "warn", text, now)
            notes.append("health: " + text)
