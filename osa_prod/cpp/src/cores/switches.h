// SPDX-License-Identifier: GPL-3.0-or-later
// switches.h: the old OSA core switches the kept rules cores have turned on (CHANGELOG D6, A55), ported one rule
// each from the old OSA's trader. Pure functions of the plan row, the day's 1 minute bars so far and the core's typed
// settings (cpp/src/settings); SipRulesStrategy::try_row calls them before the executor. Each is off at its default.
//
//   stop_tiers      the old OSA cpp/osa_trader/trader_enter.inc:1817-1878 (stop_tier): the stop to the smallest tier
//                   at or past the ticker's risk from its ATR % (under 6: the first tier, under 15: the second, else
//                   the last). The forecast cone read and its "run near its end" tightening are not ported (the cone
//                   is dropped, D1).
//   target_mode     trader_enter.inc:1880-1926 (realistic_target): "realistic" targets from the chart: target 1
//                   the nearest of Resistance / Session_High more than 1% over the buy, target 2 the next one (else
//                   one more step); with neither, half a daily ATR (ATR_14) over the buy, target 2 a full ATR. The
//                   cone quantiles are not ported (D1).
//   confirm_entry   trader_enter.inc:524-556 (confirm_row) + runner.h:337-376 (pullback_break, confirm_levels): a
//                   plan row whose price ran confirm_min_run_pct over its buy in the regular session is bought only
//                   on a confirmation break (the last finished 5 minute bar closes over the high of a red 5 minute
//                   bar before it, over the session VWAP, on at least the session's average volume), at new levels.
//   big_day_gain    trader_enter.inc:1232-1250 (rules_gate): no entry while the day's high is more than
//                   big_day_gain_pct over the previous close and the price is less than big_day_gain_pullback_pct
//                   under that high.
//   entry filters   the old OSA's trend, VWAP, toxicity and ETF rules, made simple (A489, entry_filter_reason).
//   halts, outside regular hours, themes, weak market, short trap (A493): the old OSA trader_enter.inc halt_guard_reason,
//                   ext_stop, theme_gate and position_slots, planner.h position_size (gap_pct), runner.h failed_breakout.
//                   All off but halt_cancel.
//   sub1 volume     planner.h:237-244 (eligible) + trader_enter.inc:191-208 (with_session_volume): a row priced
//                   under $1 needs sub1_min_dollar_volume of dollar volume in the current session.
// Fail-safe (AGENTS.md rule 11): an input that is not there (no ATR, no previous close, no bars yet) never refuses
// an entry; the rule just does not change it.
#ifndef OSA_SWITCHES_H
#define OSA_SWITCHES_H

#include <string>
#include <vector>

#include "executor.h"
#include "market_source.h"

namespace osa {

// The day's regular-session 5 minute bars finished by `now` (US Eastern buckets 09:30-15:55 of 1 minute bars)
std::vector<Bar> finished_5m_regular(const std::vector<Bar> &day_1m, Ts now);

// stop_tiers: the stop moved to its tier (p.stop changed, why says how); false when the rule does not apply
bool apply_stop_tier(const TradeSettings &s, const PlanRow &row, EntryPlan &p, std::string &why);
// target_mode realistic: the targets from the chart (p.t1 / p.t2 changed); false when the rule does not apply
bool apply_realistic_target(const TradeSettings &s, const PlanRow &row, EntryPlan &p, std::string &why);

// confirm_entry: what to do with a long plan row now
enum class Confirm { NotApplicable, Wait, Enter };
// Enter: p has the confirmation levels; Wait: why says what is missing (the row is offered again next minute)
Confirm confirm_entry(const TradeSettings &s, const std::vector<Bar> &day_1m, Ts now, EntryPlan &p, std::string &why);

// big_day_gain_pct: "" or why the entry waits. prior_close <= 0: not known (no check)
std::string big_day_gain_reason(const TradeSettings &s, const std::vector<Bar> &day_1m, Px last, double prior_close);
// min_avg_dollar_volume_20d: "" or why a long entry is not taken (adv20: the stock's 20-session mean of volume x close
// before the day, regime.h DailyStats; 0: not known, allowed); a short row is never checked
std::string min_adv20_reason(const TradeSettings &s, const PlanRow &row, double adv20);
// sub1_min_dollar_volume: "" or why the entry waits (row price = Reference_Price, else Close)
std::string sub1_volume_reason(const TradeSettings &s, const PlanRow &row, const std::vector<Bar> &day_1m, Ts now);

// A489: the old OSA's entry filters of a long row, all off by default: "" or why the entry waits.
//   trend_bear_frames   the 5, 15, 30 and 60 minute charts of the day so far (finished bars from 04:00): one points down
//                       when its last close is under the average of its last 9 closes (fewer than 3 bars: not counted)
//   vwap_max_over_pct   the price over the VWAP of the session it trades in
//   toxicity_limit      the row's Toxicity (not known: no check)
//   etf_deny, etf_allow the row's ticker, and whether it is a fund
std::string entry_filter_reason(const TradeSettings &s, const PlanRow &row, const std::vector<Bar> &day_1m, Px last, Ts now);

// A493 halt_cancel, halt_wait_min: "" or why the entry waits: the stock is halted (no bar since, and no resume time
// that has passed), or trading began again under halt_wait_min minutes ago. No halt known: no check
std::string halt_reason(const TradeSettings &s, const Halt &h, const std::vector<Bar> &day_1m, Ts now);
// A493, outside the regular session only: the stop widened to ext_min_stop_pct / ext_stop_atr_mult (p.stop changed), then
// p.gap_risk from ext_gap_risk_pct. applied says what changed; returns "" or why the entry waits (ext_min_reward_risk)
std::string apply_extended_rules(const TradeSettings &s, const PlanRow &row, Ts now, EntryPlan &p, std::string &applied);
// entry_price_mode last: a long entry's buy at the last price plus entry_last_pad_pct % in place of the plan's dip price
// (kept when it would not be over the stop); true when it moved the buy (why says so)
bool apply_entry_price(const TradeSettings &s, Px last, EntryPlan &p, std::string &why);
// A493 dynamic_positions: how many positions the day's regime ("bull", "neutral", "bear", else: not known) allows
int regime_positions(const TradeSettings &s, const std::string &regime);
// A493 short_trap: the last finished 5 minute bar closed back under the session high the bar before it had broken: p
// gets the levels of a short on that failure (the sale confirm_buy_pad_pct under the close, the stop
// confirm_stop_buffer_pct over the failed high, the target short_trap_target_r R under it). false: nothing changed
bool apply_short_trap(const TradeSettings &s, const std::vector<Bar> &day_1m, Ts now, EntryPlan &p, std::string &why);

}  // namespace osa

#endif
