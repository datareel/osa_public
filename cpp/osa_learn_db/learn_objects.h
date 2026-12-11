/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// learn_objects.h: the learning object database's classes (design:
// OSA_OODB_AUDIT_20261105.md sections 2, 3.1 kinds 10 / 19 and 3.5).
// The object layer is the news database's (cpp/osa_news_db): every
// class derives from newsdb::Object, a DataReel gxPersistent stored
// under a gxObjectHeader + NewsLinks (parent / next sibling / first
// and last child, the body's CRC, length and capacity) by its own
// Write / Read / Find / ObjectLength (news_store.h). One member list
// (members) drives the persistent body, the nightly text export and
// its import. The narrative is built from the members
// (learn_narrative.h). Header only.
//
// Class ids (never reused; news owns 1-29, 30-39 are kept for the
// pattern store): learning 40-59.
//   40 TradingDay  41 Session  42 AccountDay  43 Run  44 ListPick
//   45 Decision  46 SetupSnapshot  47 Order  48 Fill  49 Trade
//   50 ExitReview  51 LossReview  52 KeepStop   (53-59 reserved)
//
// The tree (every object hangs off its day; references cross it):
//   TradingDay
//   ├─ AccountDay            one per account (paper, core:<name> ...)
//   ├─ KeepStop              one per subject, written by the 20:00 review
//   └─ Session x5            overnight, pre, regular, post, night
//      ├─ Run                one SIP run (its archived lists)
//      │  ├─ ListPick        one row of one list (top10, phase list, candidates)
//      │  └─ Decision        taken / refused / missed, under the run live at its time
//      │     ├─ SetupSnapshot
//      │     ├─ Order ─ Fill
//      │     └─ Trade ─ ExitReview, LossReview
//      └─ Decision           (a session with no run yet)
//
// References inside the day are a Ref (address + event id); a list of
// references (news items, fills, similar losses) is a list of event
// ids (osa_event_id.h): the same ids the news database uses, so a
// Decision names the NewsItems that were live at that moment.
// ----------------------------------------------------------- //
#ifndef OSA_LEARN_OBJECTS_H
#define OSA_LEARN_OBJECTS_H

#include <algorithm>
#include <cmath>
#include <limits>
#include <memory>
#include <string>
#include <vector>

#include "news_objects.h"

namespace learndb {

using newsdb::Object;
using newsdb::Ref;
using newsdb::Visitor;

enum ClassId : uint16_t {
  CLS_DAY = 40, CLS_SESSION = 41, CLS_ACCOUNT = 42, CLS_RUN = 43, CLS_PICK = 44, CLS_DECISION = 45,
  CLS_SNAPSHOT = 46, CLS_ORDER = 47, CLS_FILL = 48, CLS_TRADE = 49, CLS_EXIT = 50, CLS_LOSS = 51, CLS_KEEPSTOP = 52
};
const int CLS_FIRST = CLS_DAY, CLS_LAST = CLS_KEEPSTOP;

inline const char *class_name(int c) {
  switch(c) {
    case CLS_DAY: return "TradingDay"; case CLS_SESSION: return "Session"; case CLS_ACCOUNT: return "AccountDay";
    case CLS_RUN: return "Run"; case CLS_PICK: return "ListPick"; case CLS_DECISION: return "Decision";
    case CLS_SNAPSHOT: return "SetupSnapshot"; case CLS_ORDER: return "Order"; case CLS_FILL: return "Fill";
    case CLS_TRADE: return "Trade"; case CLS_EXIT: return "ExitReview"; case CLS_LOSS: return "LossReview";
    case CLS_KEEPSTOP: return "KeepStop";
  }
  return "";
}

inline int class_id(const std::string &n) {
  for(int c = CLS_FIRST; c <= CLS_LAST; c++) if(n == class_name(c)) return c;
  return 0;
}

// The five sessions of a day (ET): overnight 00:00-04:00, pre 04:00-09:30, regular 09:30-16:00, post 16:00-20:00,
// night 20:00-24:00 (the night ledger)
static const char *SESSIONS[5] = {"overnight", "pre", "regular", "post", "night"};
inline int session_index(const std::string &k) {
  for(int i = 0; i < 5; i++) if(k == SESSIONS[i]) return i;
  return -1;
}

// ---- the day ----
struct TradingDay : Object {
  std::string date;                    // YYYY-MM-DD (ET)
  int64_t trading = 0;                 // 1 = a market day
  // the market regime (minute and daily bars of the market store; 0 / "" when the store has no bars for it)
  double spy_change_pct = 0, qqq_change_pct = 0, soxx_change_pct = 0;
  double spy_vs_vwap_pct = 0;          // SPY's last regular-session close against its session VWAP
  double spy_low_pct = 0;              // SPY's low of the day against the prior close
  double breadth_up = 0;               // share of the store's tickers that closed the regular session over their open
  int64_t breadth_n = 0;
  std::string regime;                  // up_day / down_day / crash_day / unknown, and above_vwap / below_vwap
  int64_t runs = 0, picks = 0, taken = 0, refused = 0, missed = 0, orders = 0, fills = 0, trades = 0;
  int64_t wins = 0, losses = 0;
  double pnl = 0, left_on_table = 0;
  std::string lesson;                  // the day's biggest lesson (its costliest loss review's)
  std::string news;                    // @news:<day>
  TradingDay() : Object(CLS_DAY) {}
  int64_t capacity() const override { return 4096; }
  void members(Visitor &v) override {
    v.str("date", date); v.i64("trading", trading);
    v.f64("spy_change_pct", spy_change_pct); v.f64("qqq_change_pct", qqq_change_pct);
    v.f64("soxx_change_pct", soxx_change_pct); v.f64("spy_vs_vwap_pct", spy_vs_vwap_pct);
    v.f64("spy_low_pct", spy_low_pct); v.f64("breadth_up", breadth_up); v.i64("breadth_n", breadth_n);
    v.str("regime", regime);
    v.i64("runs", runs); v.i64("picks", picks); v.i64("taken", taken); v.i64("refused", refused);
    v.i64("missed", missed); v.i64("orders", orders); v.i64("fills", fills); v.i64("trades", trades);
    v.i64("wins", wins); v.i64("losses", losses); v.f64("pnl", pnl); v.f64("left_on_table", left_on_table);
    v.str("lesson", lesson); v.str("news", news);
  }
};

struct Session : Object {
  std::string kind;                    // SESSIONS[]
  int64_t start_us = 0, end_us = 0;
  int64_t runs = 0, picks = 0, taken = 0, refused = 0, missed = 0, trades = 0, wins = 0, losses = 0;
  double pnl = 0;
  std::string news;                    // @news:<day>:<kind> of the news database
  Session() : Object(CLS_SESSION) {}
  int64_t capacity() const override { return 2048; }
  void members(Visitor &v) override {
    v.str("kind", kind); v.i64("start_us", start_us); v.i64("end_us", end_us);
    v.i64("runs", runs); v.i64("picks", picks); v.i64("taken", taken); v.i64("refused", refused);
    v.i64("missed", missed); v.i64("trades", trades); v.i64("wins", wins); v.i64("losses", losses);
    v.f64("pnl", pnl); v.str("news", news);
  }
};

// One account's day: the ledger's start_of_day, last cash and last goal lines
struct AccountDay : Object {
  std::string account;                 // paper, live, virtual, core:<name>
  std::string ledger;                  // the ledger file(s) read
  double start_settled = 0, settled = 0, unsettled = 0, spendable = 0, bought_today = 0, sold_today = 0;
  double goal_amount = 0, day_target = 0, period_pnl = 0, today_pnl = 0, risk_per_trade = 0;
  std::string period;
  int64_t entries_today = 0, entries_left = 0;
  int64_t decisions = 0, orders = 0, fills = 0, trades = 0, wins = 0, losses = 0;
  double pnl = 0;                      // the round trips' P&L (fills)
  AccountDay() : Object(CLS_ACCOUNT) {}
  void members(Visitor &v) override {
    v.str("account", account); v.str("ledger", ledger);
    v.f64("start_settled", start_settled); v.f64("settled", settled); v.f64("unsettled", unsettled);
    v.f64("spendable", spendable); v.f64("bought_today", bought_today); v.f64("sold_today", sold_today);
    v.str("period", period); v.f64("goal_amount", goal_amount); v.f64("day_target", day_target);
    v.f64("period_pnl", period_pnl); v.f64("today_pnl", today_pnl); v.f64("risk_per_trade", risk_per_trade);
    v.i64("entries_today", entries_today); v.i64("entries_left", entries_left);
    v.i64("decisions", decisions); v.i64("orders", orders); v.i64("fills", fills); v.i64("trades", trades);
    v.i64("wins", wins); v.i64("losses", losses); v.f64("pnl", pnl);
  }
};

// One SIP run: the archived lists of one stamp
struct Run : Object {
  std::string stamp;                   // YYYYmmdd_HHMMSS
  std::vector<std::string> lists;      // the archived files read (names only)
  int64_t top10 = 0, phase_picks = 0, candidates = 0;
  std::string first_pick;              // rank 1 of the day trade top 10
  Run() : Object(CLS_RUN) {}
  void members(Visitor &v) override {
    v.str("stamp", stamp); v.strs("lists", lists); v.i64("top10", top10); v.i64("phase_picks", phase_picks);
    v.i64("candidates", candidates); v.str("first_pick", first_pick);
  }
};

// One row of one list of a run
struct ListPick : Object {
  std::string list;                    // top10, top10_pre, top10_regular, top10_post, top10_night, candidates
  int64_t rank = 0;
  std::string ticker, company, entry_style, entry_state, collapse_risk, news_rating, action, direction;
  double score = 0, price = 0, change_pct = 0, gap_pct = 0, rvol = 0, rsi14 = 0, atr_pct = 0;
  double buy = 0, add = 0, stop = 0, t1 = 0, t2 = 0, reward_risk = 0, float_shares = 0, short_float = 0;
  std::string warnings, reasons;
  std::vector<std::string> tags;       // crowded / leveraged group tags
  std::vector<std::string> missing;    // body v2: the members the list did not give (no column / an empty cell): NaN
  ListPick() : Object(CLS_PICK) {}
  uint16_t latest_version() const override { return 2; }
  void members(Visitor &v) override {
    v.str("list", list); v.i64("rank", rank); v.str("ticker", ticker); v.str("company", company);
    v.f64("score", score); v.str("action", action); v.str("direction", direction);
    v.str("entry_style", entry_style); v.str("entry_state", entry_state); v.str("collapse_risk", collapse_risk);
    v.str("news_rating", news_rating); v.f64("price", price); v.f64("change_pct", change_pct); v.f64("gap_pct", gap_pct);
    v.f64("rvol", rvol); v.f64("rsi14", rsi14); v.f64("atr_pct", atr_pct);
    v.f64("buy", buy); v.f64("add", add); v.f64("stop", stop); v.f64("t1", t1); v.f64("t2", t2);
    v.f64("reward_risk", reward_risk); v.f64("float_shares", float_shares); v.f64("short_float", short_float);
    v.str("warnings", warnings); v.str("reasons", reasons); v.strs("tags", tags);
    if(v.since(2, "missing")) v.strs("missing", missing);
  }
};

// A decision on a setup: taken (the trader set entry levels), refused (a rule said no), missed (a list pick no account
// entered). Recorded as it happened: no score or count cutoff.
struct Decision : Object {
  std::string account, ticker, outcome;    // outcome: taken / refused / missed
  std::string alias;                       // learn:<day>:<session>:run:<stamp>:decision:<TICKER> (osa_event_id.h):
                                           // the run's first decision on the ticker, the id the news DB links to
  std::string entry_type, model, mode, rule, step, reason;
  double buy = 0, add = 0, stop = 0, t1 = 0, t2 = 0, reward_risk = 0;
  int64_t toxicity = 0;
  std::string toxicity_reasons, session_only, patterns, reads;
  int64_t repeats = 1, last_us = 0;        // a refusal repeated over the session: how often, and its last time
  // what happened after a refusal or a miss (the journal's follow-up)
  double after_max_up_pct = 0, after_max_down_pct = 0, after_last_pct = 0, list_net_pct = 0;
  std::string verdict, list_outcome, list_why;   // saved / cost / flat; Win / Loss
  std::vector<std::string> refused_by;
  std::vector<std::string> tags;           // crowded:<group>, leveraged:<2x|3x>, trap:<kind>, regime:<state>
  Ref run, pick, snapshot, trade;
  std::vector<std::string> news;           // event ids of the NewsItems about the ticker live at the decision (24 h)
  std::vector<std::string> orders;         // event ids of its orders
  Decision() : Object(CLS_DECISION) {}
  bool grows() const override { return true; }
  void members(Visitor &v) override {
    v.str("account", account); v.str("ticker", ticker); v.str("outcome", outcome); v.str("alias", alias);
    v.str("entry_type", entry_type); v.str("model", model); v.str("mode", mode); v.str("rule", rule);
    v.str("step", step); v.str("reason", reason);
    v.f64("buy", buy); v.f64("add", add); v.f64("stop", stop); v.f64("t1", t1); v.f64("t2", t2);
    v.f64("reward_risk", reward_risk); v.i64("toxicity", toxicity); v.str("toxicity_reasons", toxicity_reasons);
    v.str("session_only", session_only); v.str("patterns", patterns); v.str("reads", reads);
    v.i64("repeats", repeats); v.i64("last_us", last_us);
    v.f64("after_max_up_pct", after_max_up_pct); v.f64("after_max_down_pct", after_max_down_pct);
    v.f64("after_last_pct", after_last_pct); v.str("verdict", verdict); v.str("list_outcome", list_outcome);
    v.str("list_why", list_why); v.f64("list_net_pct", list_net_pct); v.strs("refused_by", refused_by);
    v.strs("tags", tags); v.ref("run", run); v.ref("pick", pick); v.ref("snapshot", snapshot); v.ref("trade", trade);
    v.strs("news", news); v.strs("orders", orders);
  }
};

// The setup at a moment (a decision's entry, or a trade's exit): the technical read, the market, the news. Built from
// the loss review's tech snapshot when there is one, else from the market store's minute bars.
struct SetupSnapshot : Object {
  std::string ticker, at, source;          // at: entry / exit; source: loss_review / bars / none
  double price = 0, vwap = 0, vwap_dist_pct = 0, ema9 = 0, ema20 = 0, sma50 = 0, ma200 = 0;
  double macd = 0, macd_signal = 0, macd_hist = 0, macd_slope = 0, rsi14 = 0, psar = 0;
  std::string psar_trend;
  double rvol = 0, pct_from_hod = 0, pct_from_lod = 0, prior_close = 0, pct_from_prior_close = 0;
  int64_t minute_of_day = 0;               // ET minutes after midnight
  std::string list;                        // the run's list it was on, and its rank
  int64_t rank = 0;
  std::string news_rating;                 // the newest live item's rating, and its age in minutes
  double news_age_min = -1;
  double spy_vs_vwap_pct = 0;              // the market at that minute
  int64_t bars = 0;                        // minute bars it was built from
  // body v2: the members not available (too few bars for the indicator, no SPY bars, a field the loss review did
  // not have): their value is NaN, and known() is false. A v1 body (before 11/10) wrote 0 for them.
  std::vector<std::string> missing;
  SetupSnapshot() : Object(CLS_SNAPSHOT) {}
  uint16_t latest_version() const override { return 2; }
  void members(Visitor &v) override {
    v.str("ticker", ticker); v.str("at", at); v.str("source", source);
    v.f64("price", price); v.f64("vwap", vwap); v.f64("vwap_dist_pct", vwap_dist_pct); v.f64("ema9", ema9);
    v.f64("ema20", ema20); v.f64("sma50", sma50); v.f64("ma200", ma200); v.f64("macd", macd);
    v.f64("macd_signal", macd_signal); v.f64("macd_hist", macd_hist); v.f64("macd_slope", macd_slope);
    v.f64("rsi14", rsi14); v.f64("psar", psar); v.str("psar_trend", psar_trend); v.f64("rvol", rvol);
    v.f64("pct_from_hod", pct_from_hod); v.f64("pct_from_lod", pct_from_lod); v.f64("prior_close", prior_close);
    v.f64("pct_from_prior_close", pct_from_prior_close); v.i64("minute_of_day", minute_of_day);
    v.str("list", list); v.i64("rank", rank); v.str("news_rating", news_rating); v.f64("news_age_min", news_age_min);
    v.f64("spy_vs_vwap_pct", spy_vs_vwap_pct); v.i64("bars", bars);
    if(v.since(2, "missing")) v.strs("missing", missing);
  }
};

struct Order : Object {
  std::string account, ticker, client_order_id, order_id, combo_order_id, slot, side, leg, purpose, order_type;
  double qty = 0, limit_price = 0, stop_price = 0;
  int64_t version = 0;
  std::vector<std::string> history;        // "<HH:MM:SS> <status> <filled_qty>@<price>" and cancel / expiry lines
  std::string status;                      // the last status
  double filled_qty = 0, filled_price = 0;
  std::string cancel_reason;
  int64_t ttl_min = 0;
  Ref decision;
  std::vector<std::string> fills;
  Order() : Object(CLS_ORDER) {}
  bool grows() const override { return true; }
  void members(Visitor &v) override {
    v.str("account", account); v.str("ticker", ticker); v.str("client_order_id", client_order_id);
    v.str("order_id", order_id); v.str("combo_order_id", combo_order_id); v.str("slot", slot); v.str("side", side);
    v.str("leg", leg); v.str("purpose", purpose); v.str("order_type", order_type); v.f64("qty", qty);
    v.f64("limit_price", limit_price); v.f64("stop_price", stop_price); v.i64("version", version);
    v.strs("history", history); v.str("status", status); v.f64("filled_qty", filled_qty);
    v.f64("filled_price", filled_price); v.str("cancel_reason", cancel_reason); v.i64("ttl_min", ttl_min);
    v.ref("decision", decision); v.strs("fills", fills);
  }
};

struct Fill : Object {
  std::string account, ticker, side, purpose;
  double price = 0, qty = 0;
  Ref order;
  Fill() : Object(CLS_FILL) {}
  void members(Visitor &v) override {
    v.str("account", account); v.str("ticker", ticker); v.str("side", side); v.str("purpose", purpose);
    v.f64("price", price); v.f64("qty", qty); v.ref("order", order);
  }
};

// One round trip (flat to flat) of one account in one ticker
struct Trade : Object {
  std::string account, ticker, entry_type, exit_reason;
  double shares = 0, avg_buy = 0, avg_sell = 0, cost = 0, pnl = 0, pnl_pct = 0, max_position_dollars = 0;
  double plan_buy = 0, plan_stop = 0, plan_t1 = 0, plan_t2 = 0;
  int64_t entry_us = 0, exit_us = 0, open = 0;     // open: still held when the ledger ends
  // the raw measures behind the trap / regime tags (no cutoff decides what is stored: the tags are labels derived
  // from these by the rules named in tag_rules, so they can be recomputed with other rules later; -1 = did not happen)
  double atr14 = 0;                       // the daily ATR(14) before the day
  double stop_to_half_dollar_pct = 0;     // the stop's distance to the nearest whole / half dollar, % of the stop
  double stop_to_vwap_pct = 0;            // the stop against VWAP at the exit, %
  double stop_to_prior_low_pct = 0;       // the stop against the day's low before the entry, %
  double sweep_low = 0, sweep_depth_usd = 0, sweep_depth_atr = 0;  // the low from the entry to 60 min after the exit,
  int64_t sweep_low_us = 0;               //   how far under the stop (in $ and ATRs; <0 = it stayed over), and when
  int64_t reclaim_sec = -1;               // from that low until a close back over the stop
  int64_t t1_after_exit_sec = -1;         // from the exit until the first high at or over T1
  int64_t exit_vs_session_low_sec = 0;    // the exit's time minus the time of the stock's regular-session low
  int64_t group_peers = 0;                // peers with bars (the crowded group, else the day's traded / listed tickers)
  std::vector<std::string> group_low_offsets;   // "<TICKER>|<seconds from this stock's low to the peer's low>", all
  int64_t group_sync_count = 0, group_sync_window_sec = 0;  // derived: peers within the window (the window stored)
  double entry_vwap_dist_pct = 0;         // the buy against VWAP at the entry, %
  double deepest_vwap_dist_pct = 0;       // the deepest low against VWAP from the entry to 30 min after the exit, %
  int64_t vwap_touch_sec = -1;            // from the entry until a low at VWAP
  int64_t vwap_reclaim_entry_sec = -1;    // from that touch until a close back over the buy
  double spy_vs_vwap_entry_pct = 0, spy_change_entry_pct = 0;   // the market at the entry (0 without SPY bars)
  int64_t spy_bars = 0;
  std::string tag_rules;                  // the cutoffs the tags were derived with
  std::vector<std::string> tags;
  Ref decision, exit_review, loss_review;
  std::vector<std::string> fills;
  Trade() : Object(CLS_TRADE) {}
  void members(Visitor &v) override {
    v.str("account", account); v.str("ticker", ticker); v.str("entry_type", entry_type);
    v.str("exit_reason", exit_reason); v.f64("shares", shares); v.f64("avg_buy", avg_buy);
    v.f64("avg_sell", avg_sell); v.f64("cost", cost); v.f64("pnl", pnl); v.f64("pnl_pct", pnl_pct);
    v.f64("max_position_dollars", max_position_dollars); v.f64("plan_buy", plan_buy); v.f64("plan_stop", plan_stop);
    v.f64("plan_t1", plan_t1); v.f64("plan_t2", plan_t2); v.i64("entry_us", entry_us); v.i64("exit_us", exit_us);
    v.i64("open", open);
    v.f64("atr14", atr14); v.f64("stop_to_half_dollar_pct", stop_to_half_dollar_pct);
    v.f64("stop_to_vwap_pct", stop_to_vwap_pct); v.f64("stop_to_prior_low_pct", stop_to_prior_low_pct);
    v.f64("sweep_low", sweep_low); v.f64("sweep_depth_usd", sweep_depth_usd); v.f64("sweep_depth_atr", sweep_depth_atr);
    v.i64("sweep_low_us", sweep_low_us); v.i64("reclaim_sec", reclaim_sec); v.i64("t1_after_exit_sec", t1_after_exit_sec);
    v.i64("exit_vs_session_low_sec", exit_vs_session_low_sec); v.i64("group_peers", group_peers);
    v.strs("group_low_offsets", group_low_offsets); v.i64("group_sync_count", group_sync_count);
    v.i64("group_sync_window_sec", group_sync_window_sec); v.f64("entry_vwap_dist_pct", entry_vwap_dist_pct);
    v.f64("deepest_vwap_dist_pct", deepest_vwap_dist_pct); v.i64("vwap_touch_sec", vwap_touch_sec);
    v.i64("vwap_reclaim_entry_sec", vwap_reclaim_entry_sec); v.f64("spy_vs_vwap_entry_pct", spy_vs_vwap_entry_pct);
    v.f64("spy_change_entry_pct", spy_change_entry_pct); v.i64("spy_bars", spy_bars); v.str("tag_rules", tag_rules);
    v.strs("tags", tags); v.ref("decision", decision); v.ref("exit_review", exit_review);
    v.ref("loss_review", loss_review); v.strs("fills", fills);
  }
};

// After the exit: what the stock did, the money left on the table, and the alternative exits replayed on the bars
struct ExitReview : Object {
  std::string ticker, reason;
  double sold_price = 0, shares = 0;
  int64_t sold_us = 0;
  double high_5m = 0, high_15m = 0, high_30m = 0, high_60m = 0, close = 0;
  double run_high = 0;                     // the highest price from the entry to 60 minutes after the exit
  double left_dollars = 0, left_pct = 0;   // (the 60 minute high - the sell) x shares, and in % of the sell
  double kept_share = 0;                   // the part of the move from the buy to the run high that was kept (0..1+)
  std::vector<std::string> alt_exits;      // "<rule>|<price>|<dollars>": hold to close, T2, EMA9 trail, 3% trail
  std::string best_alt;
  int64_t bars = 0;
  Ref trade, snapshot;
  ExitReview() : Object(CLS_EXIT) {}
  void members(Visitor &v) override {
    v.str("ticker", ticker); v.str("reason", reason); v.f64("sold_price", sold_price); v.f64("shares", shares);
    v.i64("sold_us", sold_us); v.f64("high_5m", high_5m); v.f64("high_15m", high_15m); v.f64("high_30m", high_30m);
    v.f64("high_60m", high_60m); v.f64("close", close); v.f64("run_high", run_high);
    v.f64("left_dollars", left_dollars); v.f64("left_pct", left_pct); v.f64("kept_share", kept_share);
    v.strs("alt_exits", alt_exits); v.str("best_alt", best_alt); v.i64("bars", bars); v.ref("trade", trade);
    v.ref("snapshot", snapshot);
  }
};

// A losing trade's review (journal/losses/<day>.jsonl, the last version of each id) with its avoidance replay, one
// lesson, and the most similar earlier losses (nearest by their setup, no cutoff: always the nearest ones, with counts)
struct LossReview : Object {
  std::string review_id, account, ticker, entry_type, session, exit_reason;
  double pnl = 0, pnl_pct = 0;
  std::vector<std::string> likely_cause;
  double vwap_dist_pct = 0, rsi14 = 0, pct_from_hod = 0, macd_hist = 0, rel_volume = 0;
  int64_t mtf_align = 0, toxicity = 0;
  std::string htf_bias;
  double after_up_30m = 0, after_down_30m = 0, after_up_60m = 0, after_up_close = 0;
  std::vector<std::string> patterns_entry;
  std::vector<std::string> avoidance;      // every avoidance rule replayed, fired or not:
                                           // "<rule>|<measure>|<fired 0/1>|<saved dollars if it had refused>"
  std::string lesson;                      // derived from the first rule that fired (else the likely cause)
  int64_t final_review = 0;
  int64_t same_cause_count = 0;            // earlier losses with the same first cause (in the store), and their sum
  double same_cause_pnl = 0;
  std::vector<std::string> similar;        // event ids of every earlier LossReview in the store, nearest first
  std::vector<std::string> similar_dist;   // their distances, the same order
  std::vector<std::string> news;
  Ref trade;
  std::vector<std::string> missing;        // body v2: the members the review did not have (NaN; mtf_align / toxicity 0)
  LossReview() : Object(CLS_LOSS) {}
  uint16_t latest_version() const override { return 2; }
  void members(Visitor &v) override {
    v.str("review_id", review_id); v.str("account", account); v.str("ticker", ticker);
    v.str("entry_type", entry_type); v.str("session", session); v.str("exit_reason", exit_reason);
    v.f64("pnl", pnl); v.f64("pnl_pct", pnl_pct); v.strs("likely_cause", likely_cause);
    v.f64("vwap_dist_pct", vwap_dist_pct); v.f64("rsi14", rsi14); v.f64("pct_from_hod", pct_from_hod);
    v.f64("macd_hist", macd_hist); v.f64("rel_volume", rel_volume); v.i64("mtf_align", mtf_align);
    v.i64("toxicity", toxicity); v.str("htf_bias", htf_bias);
    v.f64("after_up_30m", after_up_30m); v.f64("after_down_30m", after_down_30m);
    v.f64("after_up_60m", after_up_60m); v.f64("after_up_close", after_up_close);
    v.strs("patterns_entry", patterns_entry); v.strs("avoidance", avoidance); v.str("lesson", lesson);
    v.i64("final_review", final_review); v.i64("same_cause_count", same_cause_count);
    v.f64("same_cause_pnl", same_cause_pnl); v.strs("similar", similar); v.strs("similar_dist", similar_dist); v.strs("news", news); v.ref("trade", trade);
    if(v.since(2, "missing")) v.strs("missing", missing);
  }
};

// The 20:00 review's verdict on one subject for the day (an entry type, an exit reason, a refusal rule, a tag)
struct KeepStop : Object {
  std::string subject;                     // entry_type:<x> / exit_reason:<x> / rule:<x> / tag:<x>
  std::string verdict;                     // keep / stop / watch: the sign of its money, nothing filtered out
  int64_t n = 0, wins = 0, losses = 0;
  double pnl = 0, expectancy = 0, saved_dollars = 0, cost_dollars = 0, left_dollars = 0;
  int64_t saved = 0, cost = 0;             // refusal follow-ups that saved / cost
  // the journal scorecard (to date) for a refusal rule
  int64_t to_date_refusals = 0, to_date_saved = 0, to_date_cost = 0;
  double to_date_right_pct = 0;
  std::vector<std::string> examples;       // event ids (Trades or Decisions)
  KeepStop() : Object(CLS_KEEPSTOP) {}
  void members(Visitor &v) override {
    v.str("subject", subject); v.str("verdict", verdict); v.i64("n", n); v.i64("wins", wins);
    v.i64("losses", losses); v.f64("pnl", pnl); v.f64("expectancy", expectancy);
    v.f64("saved_dollars", saved_dollars); v.f64("cost_dollars", cost_dollars); v.f64("left_dollars", left_dollars);
    v.i64("saved", saved); v.i64("cost", cost); v.i64("to_date_refusals", to_date_refusals);
    v.i64("to_date_saved", to_date_saved); v.i64("to_date_cost", to_date_cost);
    v.f64("to_date_right_pct", to_date_right_pct); v.strs("examples", examples);
  }
};

// ---- not available: a member a source did not give (design rule 11/10: 0 is a value, not "missing") ----
// The value is NaN (an i64 member keeps 0) and its name is on the object's `missing` list (body v2), so a reader
// tells "RSI 0" from "no RSI". An object of body v1 (before 11/10) has no list: its 0 may mean either.
const double NA = std::numeric_limits<double>::quiet_NaN();

inline bool is_na(double v) { return std::isnan(v); }

inline bool has(const std::vector<std::string> &missing, const std::string &name) {
  return std::find(missing.begin(), missing.end(), name) != missing.end();
}

// Marks `name` not available: its value NaN (always the same quiet NaN, so the export prints "nan" and reads it back
// bit for bit), its name once on the list
inline void mark_na(std::vector<std::string> &missing, const std::string &name, double &v) {
  v = NA;
  if(!has(missing, name)) missing.push_back(name);
}
inline void mark_na(std::vector<std::string> &missing, const std::string &name) {
  if(!has(missing, name)) missing.push_back(name);
}

// A member's value known: not on the list and not NaN
inline bool known(const std::vector<std::string> &missing, const std::string &name, double v) {
  return !std::isnan(v) && !has(missing, name);
}

inline std::unique_ptr<Object> make_object(int cls) {
  switch(cls) {
    case CLS_DAY: return std::make_unique<TradingDay>();
    case CLS_SESSION: return std::make_unique<Session>();
    case CLS_ACCOUNT: return std::make_unique<AccountDay>();
    case CLS_RUN: return std::make_unique<Run>();
    case CLS_PICK: return std::make_unique<ListPick>();
    case CLS_DECISION: return std::make_unique<Decision>();
    case CLS_SNAPSHOT: return std::make_unique<SetupSnapshot>();
    case CLS_ORDER: return std::make_unique<Order>();
    case CLS_FILL: return std::make_unique<Fill>();
    case CLS_TRADE: return std::make_unique<Trade>();
    case CLS_EXIT: return std::make_unique<ExitReview>();
    case CLS_LOSS: return std::make_unique<LossReview>();
    case CLS_KEEPSTOP: return std::make_unique<KeepStop>();
  }
  return nullptr;
}

// The ticker an object is filed under in the by_ticker finder ("" = none)
inline std::string ticker_of(Object &o) {
  switch(o.cls) {
    case CLS_PICK: return ((ListPick &)o).ticker;
    case CLS_DECISION: return ((Decision &)o).ticker;
    case CLS_SNAPSHOT: return ((SetupSnapshot &)o).ticker;
    case CLS_ORDER: return ((Order &)o).ticker;
    case CLS_FILL: return ((Fill &)o).ticker;
    case CLS_TRADE: return ((Trade &)o).ticker;
    case CLS_EXIT: return ((ExitReview &)o).ticker;
    case CLS_LOSS: return ((LossReview &)o).ticker;
  }
  return "";
}

} // namespace learndb

#endif
