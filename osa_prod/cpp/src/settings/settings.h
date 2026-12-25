// SPDX-License-Identifier: GPL-3.0-or-later
// settings.h: a core's typed configuration (cores/<name>/core.json) and its loader. Modeled on oca_prod's
// TradeSettings::load: every key is a typed field with a range or a list of choices, an unknown key is refused, a
// credential is refused, and hard live ceilings cap what a file can ask for. A refused file never half-applies: the
// caller keeps its last good config.
#ifndef OSA_SETTINGS_H
#define OSA_SETTINGS_H

#include <string>
#include <utility>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

enum class RunMode { Virtual, Paper, Live };
enum class ModelType { SipRules, AiTrader, TamRules, FamRules, SimpleRules, HoldAi, EdgeRules };
// live: the AI command-line tool (OSA_AI_CLI); api: an AI model service over HTTPS (cpp/src/cores/api_model.h;
// ai_trader only; no vendor transport shipped); recorded / stub: replays and tests (no AI call)
enum class AiBackend { Live, Recorded, Stub, Api };
enum class MissedEntry { Half, Refuse, Full };
// What the news veto does when the news service is stale (docs/news_service.md): Unset is refused on load when the
// veto is on, so a core always says which it wants; never a silent pass
enum class NewsStalePolicy { Unset, Block, Allow };

const char *run_mode_name(RunMode m);
const char *model_name(ModelType m);
// tam_rules / fam_rules / hold_ai: a hold core (cpp/src/hold), traded once a day by the hold manager, not by the day
// runner. hold_ai: the AI hold core (an AiModel returns its own plans once a day; CHANGELOG A32)
inline bool is_hold_model(ModelType m) { return m == ModelType::TamRules || m == ModelType::FamRules || m == ModelType::HoldAi; }
// a model with an ai block (an AI decides): ai_trader (SIP) and hold_ai (hold)
inline bool is_ai_model(ModelType m) { return m == ModelType::AiTrader || m == ModelType::HoldAi; }
// sip_rules / simple_rules: the SIP plan rows traded by fixed rules (trade_memory applies)
inline bool is_sip_rules_model(ModelType m) { return m == ModelType::SipRules || m == ModelType::SimpleRules; }
// The keys of "settings" a simple block owns
const std::vector<std::string> &simple_owned_keys();
// The entry rules a rules day core's entries come from (EntryPlan::source), the names entry_types_off takes:
// sip_plan (a SIP list row at its levels), confirm_break (confirm_entry), sip_short_plan (a short list row),
// short_trap (short_trap), simple_rules (a simple_rules core's row)
const std::vector<std::string> &entry_type_names();
// "YYYY-MM-DD HH:MM" (US Eastern) as a time; 0: not one
Ts et_stamp(const std::string &s);

// The trade rules every model shares (the execution layer reads only these)
struct TradeSettings {
  // account and risk
  double virtual_cash = 25000;
  double max_position_dollars = 8250;
  double max_risk_per_trade = 250;
  double max_daily_loss = 1000;
  double max_total_exposure = 25000;
  int max_open_positions = 3;
  int max_trades_per_day = 0;       // 0: no cap
  int max_losses_per_day = 0;       // 0: no cap
  long long max_shares = 100000;
  // what may be bought
  double min_price = 0;     // 0: no price floor (a price must still be > 0)
  double max_price = 0;     // 0: no price ceiling
  double min_day_trade_score = 0;
  double min_entry_reward_risk = 0;   // (target 1 - buy) / (buy - stop); 0: off
  double min_stop_pct = 0;            // the stop at least this % under the buy (wider kept); 0: off
  double max_stop_pct = 0;            // refuse a stop farther than this %; 0: off
  // when (minutes of the US Eastern day)
  int regular_entry_not_before = 575;  // 09:35
  int entry_end = 930;                 // 15:30
  int flatten_at = 955;                // 15:55: every position sold, every order cancelled
  bool extended_hours = false;
  int pre_entry_not_before = 240;      // 04:00
  int pre_entry_end = 565;             // 09:25
  int post_entry_end = 1170;           // 19:30
  int post_flatten_at = 1195;          // 19:55 (extended_hours only: the post-session entries)
  int pre_list_carry_until = 0;        // A480: the pre-market list's runners stay on the list until then (0: off)
  // entries
  int entry_ttl_min = 15;              // a buy still working after this is cancelled ...
  double entry_ttl_away_pct = 1.5;     // ... when the last price is this % over its limit (0: at the time limit)
  int entry_ttl_hard_min = 30;         // ... and at this age in any case (0: off)
  MissedEntry missed_entry = MissedEntry::Half;
  bool no_reentry_after_stop = false;  // no new entry in a ticker that closed at a loss today
  // exits
  double split_min_reward_risk = 99;   // rr >= this: half at target 1, half at target 2; else all at target 1
  bool exit_trail = false;             // the trail takes over at trail_activate_r
  double trail_activate_r = 2;
  double trail_stop_r = 2;             // 0: no trailing stop (closes rule only)
  int trail_closes = 6;                // finished 5 minute closes in a row under the EMA9
  double breakeven_at_r = 0;           // the stop to the cost once the high is this many R over it; 0: off
  // short sales (docs/core_settings.md "Short selling"). The rules above apply to both sides, mirrored for a short
  // (its stop over the sale, its targets under it); max_open_positions counts the long side, short_max_positions
  // the short side; max_total_exposure, the cash and the day's loss limits count both.
  std::string plan_side = "long";      // the plan a sip_rules core trades: "long" (the SIP list) or "short" (the short list)
  bool allow_short = false;            // short sales allowed at all (off: every short entry is refused)
  int short_max_positions = 3;         // short positions held + short entries working
  double short_min_score = 40;         // a short row's Short_Score at least this
  double short_size_factor = 1.0;      // a short's size: this x the long sizing (max_position_dollars, max_risk_per_trade)
  double short_margin_pct = 150;       // a short holds this % of its sale value (the sale's proceeds + the rest from the cash)
  std::vector<std::string> hard_to_borrow;   // tickers never sold short
  // news (cpp/src/data/news/news_view.h): no new long when the stock has fresh dilution / offering / bankruptcy /
  // delisting news within news_veto_hours; news_stale_policy (required with the veto) decides when news is stale
  bool news_veto = false;
  int news_veto_hours = 24;
  NewsStalePolicy news_stale_policy = NewsStalePolicy::Unset;
  // the old OSA core switches the kept rules cores have on (CHANGELOG D6, A55; the rules in cpp/src/cores/switches.h).
  // Each defaults to off (the old OSA's own default); the ported cores set the old OSA's value in their core.json.
  std::vector<std::pair<double, long long>> price_qty_tiers;   // "PRICE:QTY,...": the most shares at a buy at or over
                                                               // PRICE (the highest PRICE that applies); empty: off
  std::vector<double> stop_tiers;      // "3,7,10": the stop % tiers by the row's ATR % (under 6 / under 15 / else); empty: off
  std::string target_mode;             // "" (the plan's targets) | "realistic" (targets from the chart levels)
  bool confirm_entry = false;          // a plan row that ran away from its buy is bought on a confirmation break
  bool confirm_vwap = true;            // ... the break closes over the session VWAP
  double confirm_min_run_pct = 1.0;    // ... applies once the last 5 minute close is this % over the buy
  double confirm_target_r = 2.0;       // ... target 1 at least this many R over the new buy
  int confirm_until = 900;             // ... in the regular session before this (15:00)
  double confirm_buy_pad_pct = 0.2;    // ... the buy this % over the break close (the old OSA runner_buy_pad_pct)
  double confirm_stop_buffer_pct = 0.5;  // ... the stop this % under the pullback low (the old OSA runner_stop_buffer_pct)
  double big_day_gain_pct = 0;         // no entry while the day's high is more than this % over the previous close ...
  double big_day_gain_pullback_pct = 20;   // ... and the price less than this % under that high; 0: off
  double sub1_min_dollar_volume = 0;   // a row priced under $1 needs this much session dollar volume; 0: off
  // A489: the old OSA's entry filters of the sip_rules cores' long rows, all off (switches.h entry_filter_reason)
  int trend_bear_frames = 0;           // no entry while this many of the 5, 15, 30 and 60 minute charts point down; 0: off
  double vwap_max_over_pct = 0;        // no entry more than this % over the session's VWAP; 0: off
  double toxicity_limit = 0;           // no entry in a row whose Toxicity is this or more (0-100); 0: off
  std::vector<std::string> etf_deny;   // funds never bought
  std::vector<std::string> etf_allow;  // not empty: the only funds bought (a row that is no fund is not touched)
  // the day rules cores (sip_rules) only, long entries only: a stock whose 20-session mean of (volume x close) is under
  // this is not bought; a stock with no 20-session history is; 0: off (never a price rule; the AI cores ignore it)
  double min_avg_dollar_volume_20d = 0;
  // where that 20-day mean comes from: "feed_then_store" (the old OSA feed's daily bars, else the hourly bar store's
  // 30 minute bars, for the stocks the feed does not carry) | "feed_only" (the feed's alone, as before)
  std::string adv20_source = "feed_then_store";
  // the old OSA's order size limit (virtual_max_order_pct_adv, trader_enter_main.inc liquidity_reason): an entry of more
  // shares than this % of the stock's 20-day average daily volume is refused. The volume in shares is the 20-day mean
  // of (volume x close) from adv20_source over the entry's buy price; a stock with no 20-day volume is not limited.
  // The day rules cores only (sip_rules and its simple twins); 0: off; the AI cores never have it
  double max_order_pct_adv = 0;
  // A493: the old OSA's remaining entry rules of the sip_rules day cores (switches.h); all off but the halt cancel, which
  // only takes back a buy that can't fill. An AI Trader has none of them
  bool halt_cancel = true;             // a stock is halted: its working buy is cancelled, and it is offered again after
  int halt_wait_min = 0;               // no entry in the first minutes after a halt ended; 0: off
  double ext_min_stop_pct = 0;         // outside 09:30-16:00 the stop at least this % under the buy ...
  double ext_stop_atr_mult = 0;        // ... and at least this many daily ATRs; 0: off
  double ext_min_reward_risk = 0;      // outside 09:30-16:00: target 1 at least this many times the stop distance; 0: off
  double ext_gap_risk_pct = 0;         // outside 09:30-16:00: this % of the price is added to the risk a share; 0: off
  int max_positions_per_theme = 0;     // positions held + entries working in one theme (funds, or a sector); 0: off
  bool dynamic_positions = false;      // max_open_positions times the factor of the day's market regime:
  double market_factor_neutral = 0.6;
  double market_factor_bearish = 0.3;
  bool short_trap = false;             // a short row whose break of the session high failed is sold short on that failure
  double short_trap_target_r = 2;      // ... its target this many R under the sale
  double max_limit_drift_pct = 0;      // no buy limit more than this % over the last price (it waits); 0: off
  // A plan row's stop or target 1 more than this % from its entry is clamped to it (12/23 RETO: a short at 7.80 with
  // its stop at 107.82 and target 1 at 0.01, from an ATR off the price's scale); journaled (decision levels_clamped)
  // and alerted once a day per symbol. 0: off
  double max_level_distance_pct = 50;
  // A285 (owner 12/23 "Yes make those too"): a short sale limit may be this % under the last price (it waits past it;
  // the old OSA's virtual broker band was 10); 0: off
  double short_limit_band_pct = 15;
  // A285: an entry that expired with nothing filled may be placed again while the row is on the list (the A258 rules
  // still apply: a working entry is never chased); false: the ticker is done for the day, as before
  bool reenter_after_unfilled = true;
  // From this time (US Eastern, "YYYY-MM-DD HH:MM"; "" never), a rules core's working entry orders are cancelled at
  // the day's last entry time (regular_entry_end_minute; an extended-hours core's post-market one too): an entry
  // placed in the window could fill long after it (short_bias CRML 12/24: placed 09:35, filled 12:49, cutoff 12:30).
  // Dated so the days before it replay as they ran. AI cores never (they make their own rules); manual orders never.
  std::string cancel_entries_at_cutoff_since = "2026-12-28 04:00";
  // ... and on a live (PROD) core too: the owner's call, off by default (virtual and paper cores only)
  bool cancel_entries_at_cutoff_live = false;
  // From this time (US Eastern, "YYYY-MM-DD HH:MM"; "" never), a rules core's short sale is refused when the day's
  // asset list (the broker's shortable flag, var/osa_sip/cache/alpaca_assets.json, kept in inputs.jsonl as "borrow")
  // says the stock cannot be sold short; a list that is missing or was not refreshed today is "unknown" and refuses
  // nothing (AGENTS.md rule 11) (short_bias 12/24: CRML, DDC, NNOX, JDZG were sold short though the list said not shortable).
  // Dated so the days before it replay as they ran. AI cores are not refused (the status is written in a decision).
  std::string shortable_check_since = "2026-12-25 04:00";
  // true: a stock the asset list marks not shortable may still be sold short (a paid locate assumed; an edge core
  // still checks its own locate quote). Off by default: the owner's switch
  bool allow_locate_shorts = false;
  // the minute (US Eastern) after which a day still without its asset list is warned, once (04:30)
  int borrow_list_warn_after = 4 * 60 + 30;
  // the timeframe technical entry checks of the sip_rules day cores' long rows (cores/tech_checks.h, docs/tech_checks.md):
  // a new entry waits, and is offered again the next minute, until they pass; a working order is kept. All off
  int tech_entry_choice = 0;           // 0 / 1 none, 2 daily + 4h up, 3 5m + 15m up, 4 all five up, 5 the momentum entry
  bool tech_entry_news = false;        // ... and strong good news on the row (News_Hot_Rating explode / up_lot)
  double tech_entry_news_max_age_hours = 4;   // ... published at most this long ago (0: no limit)
  std::vector<std::string> tech_checks;   // named checks, each must pass ("macd_breakout:5m", "chart_1m_setup", ...)
  int tech_macd_fast = 12, tech_macd_slow = 26, tech_macd_signal = 9;
  int tech_breakout_bars = 3;          // macd_breakout: the cross within this many bars (the forming one counts)
  double tech_sar_step = 0.02, tech_sar_max = 0.2;
  int tech_vwap_bars = 14;             // chart_1m_setup: the VWAP of this many 1 minute bars
  int tech_stochrsi_rsi = 14, tech_stochrsi_stoch = 14, tech_stochrsi_k = 3, tech_stochrsi_d = 3;
  double tech_rsi_min = 0, tech_rsi_max = 100;   // rsi_range
  double tech_vol_mult = 2;            // choice 5: the last 5 minute volume at least this many times the prior hour's mean
  // the buy price of a long entry of the sip_rules day cores: "plan" (the plan's dip price, as before) | "last" (the
  // last price plus entry_last_pad_pct %)
  std::string entry_price_mode = "plan";
  double entry_last_pad_pct = 0.1;
  // A285: a long row whose Direction is "Mixed" is refused only when this is true (the old OSA refused "Bearish" only)
  bool refuse_mixed_direction = false;
  // The manual switches (docs/manual_switches.md; the owner's rule of 12/24: every one is off by default and only on
  // when turned on by hand in a core's core.json). The rules day cores only: an AI core (is_ai_model) never has one,
  // even when it is set, and the owner's manual orders are never touched. None of them is a rule on the stock price.
  std::vector<std::string> entry_types_off;   // entry rules (entry_type_names()) that take no new entries; empty: off
  bool momentum_fade_block = false;    // a long entry waits after a momentum_fade_move_pct move in the hour while the
  double momentum_fade_move_pct = 15;  // 5 minute MACD fades (its histogram down momentum_fade_decline_bars finished
  int momentum_fade_decline_bars = 3;  // bars in a row, or the MACD just crossed under its signal; cores/tech_checks.h)
  double max_target_r = 0;             // a target farther than this many R from the entry is pulled in to it; 0: off
  double max_loss_r = 0;               // a held position whose open loss at a bar's close reaches this many R (its
                                       // planned risk) is closed at the market (the next bar); 0: off
  // macro events (cpp/src/calendar/macro_calendar.h, etc/macro_calendar.json): no new entry from pause_window_min
  // minutes before to pause_window_min minutes after a major event; exits always run. Read every cycle (a change applies on the next cycle).
  bool pause_on_major_event = false;
  int pause_window_min = 15;           // the pause: this many minutes before and after a major event (1-120)
  // the options lean (cpp/src/store/options_lean.h, read from OOA's shared files): on, no long entry when the lean is
  // bearish and no short entry when it is bullish; an absent lean (no file, stale) never refuses. Off: recorded only.
  bool options_lean_filter = false;
  // A214 thin stocks (docs/core_settings.md "Thin stocks"). Rules day cores only (sip_rules, simple_rules); an AI
  // core sets its own risk and is never checked. quote_exits: a held symbol with no 1 minute bar in a regular-session
  // minute has its stop and target checked against the feed's latest bid / ask, when the quote is at most
  // quote_max_age_sec old (virtual: filled at the bid / ask; PROD: alerted only). liquidity_floor: no new entry in a
  // symbol with fewer than liquidity_min_bars 1 minute bars or less than liquidity_min_dollars of dollar volume in the
  // last liquidity_window_min minutes of the cache (0: that part off)
  bool quote_exits = true;
  int quote_max_age_sec = 120;
  bool liquidity_floor = true;
  // A285: the floor refuses the entry only when this is true; false: it is logged (a liquidity_floor decision,
  // filter shadow_would_refuse) and the entry goes on
  bool liquidity_floor_refuse = false;
  int liquidity_window_min = 30;
  int liquidity_min_bars = 15;
  double liquidity_min_dollars = 10000;
  // Level 2 (docs/level2.md): the broker's book read each minute for the day list and the open day positions
  // (cpp/src/level2). Rules day cores only; an AI core gets the book as data in its context, never a rule.
  //   level2_mode off: not read; shadow (default): the old OSA's book_gate logged only (a level2 decision,
  //   shadow_would_refuse); enforce: the old OSA's book_gate refuses (a buy when sellers lead the book, a short when
  //   buyers lead); require_buyers_strong: a buy only with a fresh book whose bid / ask ratio is at least
  //   level2_min_bid_ask_ratio (a short: at most its inverse), none without a fresh book.
  // A book older than level2_max_age_sec is missing: every mode but require_buyers_strong trades as without it
  std::string level2_mode = "shadow";
  int level2_max_age_sec = 120;
  double level2_min_bid_ask_ratio = 2.0;
};

struct AiSettings {
  AiBackend backend = AiBackend::Stub;
  std::string model;             // "" = the AI tool's own default model
  int timeout_sec = 300;
  int every_min = 7;           // regular session cadence
  int every_min_ext = 20;      // pre / post cadence
  int hold_every_min = 0;      // hold_ai: minutes between its calls of a day, from the morning step on (0: its book's own, tam 60, fam 355; 390: one a day)
  std::vector<int> hold_call_times;   // hold_ai (A488): the times of its calls after the morning step, in place of hold_every_min
  int wake_gap_min = 2;        // A250b: strong news decides at once, at most this often (0: off; the old OSA bus_gap_sec 120)
  double max_cost_usd_per_day = 50;
  double timeout_cost_usd = 0.5;   // a timed-out AI CLI call counts this toward max_cost_usd_per_day (A143)
  int entry_ttl_min = 30;
  double marketable_pct = 0.1; // a "marketable" entry is a limit this % over the last price
  int window_start = 240;      // 04:00
  int window_end = 1200;       // 20:00
  std::string prompt_file = "trade_plan.md";
  // one note from the operators appended to the core's trade and review prompts (empty: none), e.g. that a section
  // of the core's notes was written by them and was removed (the owner 12/23: "AI cores make their own rules")
  std::string prompt_note;
  // virtual only: an AI short needs only its sale price (a stop and a target placed when given) and no sale price band
  // applies to it (the owner 12/23: "AI cores make their own rules"); shipped off (the 12/24 rule): both needed, as before
  bool own_short_levels = false;
  // the core's own memory (docs/ai_cores.md "Memory"): $OSA_PROD_DATA/cores/<core>/memory (its trades, notes.md,
  // setups.json, every version kept) read in each decision's context, and a daily review after the close
  bool memory = true;
  int review_at = 990;                  // 16:30: the daily review (16:00 to 19:59)
  std::string review_prompt_file = "daily_review.md";
  int max_notes_kb = 16;                // a notes version over this is refused (the previous kept)
  int max_setups_kb = 16;               // the same for setups.json
  int memory_trades_in_context = 30;    // the newest own trades in each decision's context (0: none)
  std::vector<std::string> memory_share_from;   // other AI cores whose notes / setups this core may read (default none)
  // backend api: the price of a million tokens in and out (USD), from the reply's token counts each call's cost;
  // required over 0 with that backend so the daily cost cap counts
  double price_in_usd_per_mtok = 0;
  double price_out_usd_per_mtok = 0;
};

// A hold core's settings (the "hold" block of a tam_rules / fam_rules / hold_ai core.json). Ported from the old OSA's
// trading/hold_settings_<model>.json (cpp/osa_trader/hold_trader.h Settings); see the hold models notes (internal: hold_models.md).
struct HoldSettings {
  double virtual_cash = 25000;     // the account the book starts with (carried across days)
  double plan_dollars = 2500;      // the full size of one plan. average_down true: the entry buys entry_weight of
                                   // it and each average-down leg its add weight (the old OSA; all legs = plan_dollars);
                                   // average_down false: the one entry buys all of it (D44)
  int max_open_plans = 10;         // waiting + open positions
  double max_exposure = 25000;     // cost held + working buys
  double min_price = 0;            // no entry under this last price (0: none)
  double buy_pad_pct = 1;          // the entry limit is at most the last close + this %
  double sell_pad_pct = 1;         // a target limit is at least the last close - this %
  std::string start_day;           // "YYYY-MM-DD": plans issued before it are not adopted ("" = no limit)
  int open_at = 580;               // 09:40: the morning step (new plans adopted, the day's orders placed), the old OSA's
                                   // first trader cycle; entries are priced at the last 5-minute close by then
  int close_delay_min = 40;        // the evening step runs this long after the close (the old OSA's after-close plan
                                   // runs end at 16:10 TAM / 16:20 FAM)
  bool extended_hours = false;     // A488: the day of the core is 04:00 to 20:00 (17:00 on an early close day), not 09:30 to
                                   // the close: its orders fill on the bars before and after the session too, and
                                   // close_delay_min counts from that end
  bool sell_on_drop = true;        // a held position whose plan is gone from the model's plan book (out of its top
                                   // 10) is sold at the next open, as the old OSA does; false: it keeps its own levels
  bool manual_buys = false;        // the owner's manual buy tickets (manual_order/1 "buy") are taken by this core
                                   // (tam_rules / fam_rules, virtual only); false: a manual buy is refused. the old OSA
                                   // allowed them on the owner's dev hold cores, never on main (docs/core_settings.md)
  bool average_down = true;        // the plan's average-down legs are bought (the old OSA: until Sell 1 fills, no chase);
                                   // false: one entry per position. Owner 2026-12-15 (D20 scope)
  // The stop of a rules plan (not hold_ai's or a manual ticket's own stop):
  //   ""          the book's own: tam "plan", fam "disaster" (owner 2026-12-15: FAM keeps a wide disaster stop)
  //   "plan"      the plan's stop as the book wrote it (TAM: a stop order on 5-minute bars; FAM: the weekly close)
  //   "wider"     a stop order at L - stop_wider_mult x (L - the plan's stop), L = the last average-down level
  //               (TAM: 1.0 = the plan's own stop, add2 - 1.0 x ATR; 1.5 = add2 - 1.5 x ATR)
  //   "disaster"  a resting stop order disaster_stop_pct % under L (no weekly-close check)
  std::string stop_rule;
  double stop_wider_mult = 1.0;
  double disaster_stop_pct = 30;   // FAM default (the 12/15 replay, tam_stop_proposal_20261215.md)
  std::string book;                // "tam" | "fam" | "" (the model's own: tam_rules tam, fam_rules fam, hold_ai tam).
                                   // hold_ai: the plan book it is shown as ideas and its stop rule (tam: a stop order
                                   // watched on 5-minute bars; fam: the weekly close)
};

// trade_memory: before a rules entry, the core looks up past closed trades with the same setup (the `keys`) from
// earlier days and, in enforce mode, skips or halves an entry whose history is poor (cpp/src/cores/trade_memory.h)
enum class MemoryMode { Shadow, Enforce };
enum class MemoryAction { Skip, HalfSize };
struct MemorySettings {
  bool enabled = true;
  MemoryMode mode = MemoryMode::Shadow;   // shadow: log what enforce would do, never change an order
  int lookback_days = 60;                 // calendar days before the trading day
  int min_samples = 10;                   // fewer matches: no verdict (the entry goes ahead)
  double min_win_rate = 0.35;             // a match set under this win rate is poor ...
  double min_avg_r = 0.0;                 // ... or under this average R multiple
  MemoryAction action = MemoryAction::Skip;
  std::vector<std::string> keys{"setup", "entry_bucket", "price_band"};
};
const std::vector<std::string> &memory_key_names();   // the keys a lookup may match on

// The broker account a core's orders go to (core.json "broker"; cpp/src/brokerapi). A virtual core trades on the
// virtual broker; a paper / live (PROD) core names its broker. A change waits until the core is flat (no shares, no
// working order): docs/live_path.md.
enum class BrokerName { Virtual, Alpaca, Webull, Schwab, TradeStation };   // no-feeds-ok: broker accounts
const char *broker_name(BrokerName b);
bool parse_broker_name(const std::string &s, BrokerName &out);
// A broker with no paper endpoint (Schwab): a core on it runs virtual or live, never paper
bool broker_has_paper(BrokerName b);

// The PROD limits a core may set for itself (core.json "live" block, paper / live only). They can only tighten
// $OSA_PROD_DATA/etc/live_limits.json (cpp/src/live/live_limits.h): the stricter value wins. 0: the ceiling's value.
struct LiveCoreSettings {
  double max_drawdown_from_peak = 0;
  int max_orders_per_minute = 0;
  int max_orders_per_day = 0;
};

// simple_rules: one small rule set every rules core can share (the "simple" block of a simple_rules core.json).
// The block owns the trade settings it names (they are set from it and may not be given in "settings"):
// min_entry_reward_risk is checked here on the plan's target 1, min_price, entry_end = last_long_entry,
// max_losses_per_day, breakeven_at_r, flatten_at, extended_hours = false, exit_trail = false (target 1 always stays),
// and the exits (half at partial_r, the rest at the plan's last target capped at max_target_r). The stop is the plan's stop, placed at the broker; the size comes
// from it (max_risk_per_trade / (buy - stop)), so a stopped trade loses about 1R.
enum class RegimeMode { Enforce, Shadow };
struct SimpleSettings {
  double min_reward_risk = 1.5;      // (target 1 - buy) / (buy - stop) at least this
  double max_target_r = 3;           // the last target at most this many R over the buy
  double partial_r = 1.5;            // half the shares sold at this many R
  double min_price = 0;              // no entry under this buy price (0: none)
  int last_long_entry = 840;         // 14:00: no new long after this
  int max_losses_per_day = 2;        // the daily brake (losing round trips)
  double breakeven_r = 0.5;          // the stop to the cost at +this R
  int flatten_at = 955;              // 15:55 (no carry)
  std::vector<std::string> long_regimes{"bull"};    // the regimes a long may open in
  std::vector<std::string> short_regimes{"bear"};   // the regimes a short may open in (shorts: when the core trades them)
  RegimeMode regime_mode = RegimeMode::Enforce;     // shadow: log what the filter would do, never refuse for it
  int max_cores_per_ticker = 0;      // > 0: at most this many simple cores enter one ticker in a day (0: off)
  // short list cores: "plan" = the list's own stop and targets; "own" = osa_prod sets them (regime.h DailyStats): the
  // stop stop_atr_mult x ATR(14) over the entry, and over the day's high so far + stop_high_buffer_atr x ATR when
  // stop_over_day_high; the target the nearest support (the plan's cover targets, the prior session's low and close)
  // at least min_reward_risk R under the entry, else target_atr_mult x ATR under it; never past max_target_r R
  std::string short_levels = "plan";
  double stop_atr_mult = 1.0;
  bool stop_over_day_high = true;
  double stop_high_buffer_atr = 0.25;
  double target_atr_mult = 2.0;
  double short_min_stop_pct = 0;        // own levels: the cover stop at least this % over the entry (0: off)
  double short_low_price = 0;           // a short entry under this price ...
  double short_low_price_size = 1.0;    // ... is sized at this fraction (1: full size)
};
J simple_settings_json(const SimpleSettings &s);

// The extended-hours exit of a PROD core (core.json top-level "ext_exit"; the old OSA's ext_flatten_* settings,
// cpp/osa_trader/flatten_price.h + trader_flatten.inc). Outside the regular session no broker here takes a market
// order, so the PROD venue sends a market exit (a flatten, an exit, the guard's sale, the close of a position whose
// stop could not be placed) as a limit with extended hours on, priced by cpp/src/trading/ext_exit.h, and re-prices
// it on the ladder while it works. Virtual cores never read it (their market orders fill at the next bar's open).
struct ExtExitSettings {
  bool reprice = true;                        // the ladder and the band floor (the old OSA ext_flatten_reprice); false:
                                              // one limit at the last price less slippage_pct, never re-priced
  double slippage_pct = 2.0;                  // the first limit: the last price less this % (a buy: plus)
  double band_pct = 10.0;                     // no sale under max(last, prior regular close) less this % (the floor;
                                              // a buy: no limit over min(last, prior close) plus this %)
  int ladder_sec = 30;                        // at least this long between re-prices (the venue looks once a cycle)
  std::vector<double> ladder_pct{0, 1, 2, 3}; // step k's limit: the reference less slippage, less this % more
  double final_pct = 3.0;                     // after the last step: the reference less slippage less
  double final_cents = 0.05;                  // max(final_pct %, final_cents dollars), still never under the floor
  int final_lead_sec = 90;                    // the final limit is in by the session's end less this (19:58:30)
};
J ext_exit_settings_json(const ExtExitSettings &e);

struct CoreConfig {
  std::string name;
  // which the old OSA core's SIP plan this core trades: its plan CSV is <osa_data>/cores/<osa_core>/screeners/sip/
  // reports/sip_daytrade_top10.csv ("" = the production root <osa_data>/screeners/sip/reports/). A hold core: its
  // plan book is <osa_data>/cores/hold/<tam|fam>/<osa_core>/screeners/<m>/reports/<m>_plans.json ("" = the main root)
  std::string osa_core;
  bool enabled = true;
  std::string description;
  RunMode run_mode = RunMode::Virtual;
  ModelType model = ModelType::SipRules;
  TradeSettings trade;
  AiSettings ai;
  HoldSettings hold;   // tam_rules / fam_rules / hold_ai only
  MemorySettings memory;   // sip_rules / simple_rules (long: shadow or enforce; short: shadow); tam_rules / fam_rules (shadow, opt in)
  SimpleSettings simple;   // simple_rules only
  std::string edge_setup;  // edge_rules only (its edge block's "setup"): index_trend | runner_short (cores/edge_rules.h)
  BrokerName broker = BrokerName::Virtual;
  LiveCoreSettings live;   // paper / live only
  ExtExitSettings ext_exit;   // the extended-hours exit limit and its re-price ladder (the PROD venue reads it)
  // The market regime the core is built for (top-level "regime": bull | bear | neutral | any; default any). Only
  // the production core is held to it (the PROD regime guard, docs/reports.md); a dev core trades in every regime
  // and its guard is a shadow record unless regime_filter is enforce.
  std::string regime = "any";
  std::string regime_filter = "shadow";   // shadow | enforce: the guard on a dev core
  // A285 (owner 12/23): the production core's regime guard (the market direction guard): shadow (a warning, the
  // default) | enforce (no new entries while the market is not the declared regime, as before)
  std::string prod_regime_filter = "shadow";
  // Pause new entries after this many red weeks in a row (0: off). Applies only to the production core. -1: not set
  // in core.json, the default rule (report/gate.h auto_pause_rule; default, owner may change): off (flag and alert
  // only) while the production core runs virtual, on at 2 red weeks once it runs paper or live.
  int auto_pause_after_red_weeks = -1;
  // Not a core.json key: true while this core is the production core (cores/registry.json "production"), set by the
  // manager each cycle and kept across config changes by the Session. An AI core that is production trades on the
  // rules gate even in virtual (gate_mode, D18): once in PROD it can trade live.
  bool production = false;
};

// The most any file may ask for in paper or live (the lower value wins; min_price: the higher). Virtual is not
// capped. The four with a value are the build's own ceilings (load_core_config applies them to every paper / live
// core); the owner's etc/live_limits.json (cpp/src/live/live_limits.h) fills every field and is applied on top.
// 0 = not capped by this LiveCeilings.
struct LiveCeilings {
  double max_position_dollars = 2500;
  double max_risk_per_trade = 100;
  double max_daily_loss = 500;
  int max_open_positions = 3;
  double max_total_exposure = 0;
  long long max_shares = 0;
  double min_price = 0;
  double max_price = 0;
};
void apply_live_ceilings(TradeSettings &t, const LiveCeilings &c = LiveCeilings());

// A hold core's plan book: "tam" or "fam"
std::string hold_book_of(const CoreConfig &c);
// The hold money gate's caps (max_exposure, max_open_plans, min_price, one plan per ticker) apply: always, except
// to a dev hold_ai core in a virtual account (D18: an AI core in virtual is limited only by its cash and its AI cost
// cap). The production core (cores/registry.json) is capped in every run mode: once in PROD it can trade live (D55).
inline bool hold_capped(ModelType m, RunMode r, bool production = false) {
  return production || !(m == ModelType::HoldAi && r == RunMode::Virtual);
}

// Parse a core.json object into cfg. Returns false with every reason in errors; cfg is then unchanged.
bool load_core_config(const J &j, CoreConfig &cfg, std::vector<std::string> &errors);
bool load_core_file(const std::string &path, CoreConfig &cfg, std::vector<std::string> &errors);
// The trade settings as JSON (for journals and the AI context)
J trade_settings_json(const TradeSettings &t);
J hold_settings_json(const HoldSettings &h);
// A hold block alone (the hold book's step records carry the settings each step used); false with every reason
bool load_hold_settings(const J &j, HoldSettings &h, std::vector<std::string> &errors);

}  // namespace osa

#endif
