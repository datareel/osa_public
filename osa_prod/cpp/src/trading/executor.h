// SPDX-License-Identifier: GPL-3.0-or-later
// executor.h: the position manager every stock model shares. A model hands it an EntryPlan (buy, stop, targets);
// the executor applies the core's typed entry and exit rules (TradeSettings) and works the orders through the
// StrategyContext: the entry buy(s), then a protective stop and the target sell(s), the entry time limit, the
// break-even move, the exit trail (trailing stop and N finished 5 minute closes under the EMA9).
// One entry per symbol per day. Fills reach it through on_fill; every bar through on_bar.
// A short plan (side Short) is worked mirrored: a short sale limit at `buy` (the sale price), a cover stop over it at
// `stop`, cover limits under it at t1 / t2; break-even, the trail and the EMA9 closes rule watch the low and the
// closes over the EMA9. The same TradeSettings apply (short_size_factor scales its size).
#ifndef OSA_EXECUTOR_H
#define OSA_EXECUTOR_H

#include <map>
#include <set>
#include <string>
#include <vector>

#include "strategy.h"

namespace osa {

struct EntryPlan {
  std::string symbol;
  Dir side = Dir::Long;  // Short: buy = the short sale price, stop over it, targets under it
  Px buy = 0, add = 0, stop = 0, t1 = 0, t2 = 0;
  double size = 1.0;     // a fraction of the full size (missed entry: 0.5)
  Qty shares = 0;        // > 0: at most this many shares (an AI plan's own size)
  int ttl_min = -1;      // >= 0: this entry's own time limit (else entry_ttl_min)
  std::string source;    // which model / rule
  Px gap_risk = 0;       // A493 (ext_gap_risk_pct): added to the risk a share when the size is set
  Qty max_adv_qty = 0;   // max_order_pct_adv: > 0: an entry sized over this many shares is refused (adv_cap says why)
  std::string adv_cap;   // "1% of the average daily volume 123456 shares (adv20_src feed)"
  // An AI plan (D18, docs/ai_cores.md): when its core's gate is AiVirtualFree the plan sets its own risk: no
  // min / max stop %, reward/risk, missed-entry halving, one-entry-a-day or no-reentry rule; the stop and the target
  // are optional (0: none placed); `shares` is the size as asked (refused when the cash cannot pay it, never cut).
  // With no size the core's max_position_dollars / max_risk_per_trade give the default size (capped by the cash).
  // Any other gate mode (paper / live) ignores this flag: the core's rules apply as for every core.
  bool own_risk = false;
};

enum class Offer { Placed, Retry, Refused };

// price_qty_tiers: the most shares one entry may take at this buy price (-1: no tier applies)
Qty price_qty_cap(const TradeSettings &s, Px buy);

// A manual order's outcome (cpp/src/cores/manual_orders.h reads the request; the executor works it)
struct ManualResult {
  std::string status = "refused";   // placed | done | refused
  std::string reason;
}; 

struct OfferResult {
  Offer status = Offer::Refused;
  std::string reason;
};

// The EMA9 of finished 5 minute closes (US Eastern 5 minute buckets of 1 minute bars)
class Ema5 {
public:
  // Returns true when this bar finished a 5 minute bucket (closes() then has the new close)
  bool add(const Bar &b);
  double ema() const { return ema_; }
  double last_close() const { return last_close_; }
  int closes() const { return n_; }

private:
  void finish(double close);
  long bucket_ = -1;
  double cur_close_ = 0, ema_ = 0, last_close_ = 0;
  int n_ = 0;
};

class Executor {
public:
  OfferResult offer(StrategyContext &ctx, const EntryPlan &p);
  void cancel_entry(StrategyContext &ctx, const std::string &symbol, const std::string &why);
  // A493: a halted stock's working buy is cancelled; it may be offered again (nothing was bought)
  void cancel_halted(StrategyContext &ctx, const std::string &symbol, const std::string &why);
  void cancel_all_entries(StrategyContext &ctx, const std::string &why);
  void on_fill(StrategyContext &ctx, const Fill &f);
  void on_bar(StrategyContext &ctx, const std::string &symbol, const Bar &bar);
  // Once a minute, whether or not a bar came (the runner calls it after the minute's bars): the entry time limit for
  // every working entry, so an entry whose ticker gets no bars still expires (CHANGELOG A97; on 12/17-12/18 such
  // entries worked from 04:01 to the 15:55 flatten and held the max_open_positions slots). A working entry order no
  // track knows of (orphaned) is cancelled once older than entry_ttl_hard_min (else entry_ttl_min). An AI core in
  // virtual keeps no entry time limit (C8): nothing is cancelled for it here.
  void on_clock(StrategyContext &ctx);
  // Sell a held long (or cover a held short) at the market now (its stop and targets cancelled); false when nothing is held
  bool exit_position(StrategyContext &ctx, const std::string &symbol, const std::string &why);
  bool known(const std::string &symbol) const { return t_.count(symbol) > 0; }
  // Manual orders (the owner's, from the manual trade window). Each goes through the same Session and risk gate.
  // sell / cover: qty 0 = the whole position; limit 0 = at the market. The position's stop and targets are cancelled
  // first (no orphaned stop); a partial sale gets them back for the shares left once it fills. The ticker stays
  // known to the executor, so the model does not buy it again today.
  ManualResult manual_close(StrategyContext &ctx, const std::string &symbol, Qty qty, Px limit);
  // the working entry orders of a ticker (an untracked working entry is cancelled too)
  ManualResult manual_cancel(StrategyContext &ctx, const std::string &symbol);
  // a buy or, with p.side Short, a short sale: p.buy = the limit, p.stop required (under a buy, over a short sale),
  // p.t1 optional (0 = the stop only), p.shares the size
  ManualResult manual_entry(StrategyContext &ctx, const EntryPlan &p);
  // the owner's new levels for a held position (long or short): stop and / or target 1 (0 = keep). The stop may be
  // tightened or loosened (the owner's call, said in the decision) but must stay on the losing side of the last price;
  // a target must be on the winning side. A new target replaces both targets with one for the whole position. The
  // stop and targets are placed again for the shares held (decision manual_levels with the old and new levels).
  ManualResult manual_levels(StrategyContext &ctx, const std::string &symbol, Px stop, Px target);
  bool working(const std::string &symbol) const;
  bool holding(const std::string &symbol) const;
  // D47 (an AI core in virtual holds overnight): a held long's levels for the next session ({} when not held), and
  // the next session taking it over (its stop and target placed again for the shares carried in)
  J carry_info(const std::string &symbol) const;
  void adopt(StrategyContext &ctx, const std::string &symbol, const J &info);
  // a held short taken over the same way (a restart pinned to the journal): info buy (the entry's sale price), stop,
  // t1, t2, risk, low, trail, breakeven, entry_t; its cover stop and targets placed again for the shares held short
  void adopt_short(StrategyContext &ctx, const std::string &symbol, const J &info);
  // A187: forget every track (a restart pinned to the previous journal adopts the held positions again)
  void reset() { t_.clear(); }
  // A restart pinned to the journal (A187): a ticker whose entry ended unfilled before the restart (expired, cut off,
  // broken, halted) keeps that end, so reenter_after_unfilled false still keeps it done for the day. Before, reset()
  // forgot it and the list's next row placed the entry again. expired / halted as the entry's end set them.
  void restore_done(const std::string &symbol, Dir side, Px buy, Px stop, bool expired, bool halted);

private:
  enum class State { Working, Holding, Done };
  struct Track {
    State st = State::Working;
    EntryPlan plan;
    Px risk = 0;          // buy - stop, per share
    Ts placed = 0;
    std::vector<std::uint64_t> entries, targets;
    std::uint64_t stop_id = 0;
    Px stop_px = 0;
    Px high = 0;
    Px low = 0;           // a short: the lowest price since the entry
    Ts entry_t = 0;       // A266: the last entry fill's time: a bar that began at or before it may have made its high
                          // (low) before the fill, so that bar gives only its close to the high (low)
    bool trail = false, breakeven = false;
    int under = 0;
    bool manual_exit = false;   // a manual sale is working: the targets stay off until it fills (A261: a manual
                                // limit sale keeps the stop working: the first to fill wins, the other is cancelled)
    std::uint64_t manual_id = 0;   // A261: the working manual sale (0: none)
    std::vector<std::uint64_t> parts;   // A459: entries filled in part, the rest still working (it gets a time limit)
    std::vector<std::pair<Px, Qty>> watched;   // A460: targets the broker refused: sold when a bar reaches them
    bool stop_retry = false;    // the new stop was refused while the old one still worked (its cancel pending): next bar
    bool had_bar = false;       // a bar of the symbol came while the entry worked (else its expiry says "no bars")
    bool expired = false;       // A285: the entry expired (its time limit) with nothing filled
    bool halted = false;        // A493: the entry was cancelled on a trading halt with nothing filled
  };
  // the entry time limit: true when the working entry is due to expire (close: the last price, 0 = none known)
  static bool ttl_due(const TradeSettings &s, const Track &t, Ts now, Px close, int &age);
  void expire(StrategyContext &ctx, const std::string &symbol, Track &t, int age);
  static bool reenter_ok(StrategyContext &ctx, const Track &t, const std::string &symbol);
  static bool opened_on_premarket_levels(const Track &t, Ts now);
  // The protective stop sent (outside review 2026-12-15, finding 2): never a position left without one. Refused while
  // another stop of the position still works (a cancel pending at the broker): placed again on the next bar.
  // Refused with no stop working: an audit event (an alert) and the position is closed at the market.
  bool place_stop(StrategyContext &ctx, Track &t, const OrderIntent &st, bool moved, const std::string &why);
  void retry_stop(StrategyContext &ctx, Track &t);
  void place_exits(StrategyContext &ctx, Track &t);
  void move_stop(StrategyContext &ctx, Track &t, Px to, const std::string &why);
  // a fill of an entry: the order stays tracked until it is closed (A459)
  static void entry_filled(StrategyContext &ctx, Track &t, std::uint64_t id);
  // A460 (both sides): true when a watched target was reached and its shares are being closed
  bool watched_targets(StrategyContext &ctx, Track &t, const Bar &bar);
  void exit_all(StrategyContext &ctx, const std::string &symbol, Track &t, const std::string &why);
  void cancel_ids(StrategyContext &ctx, std::vector<std::uint64_t> &ids, const std::string &why);
  OfferResult offer_own(StrategyContext &ctx, EntryPlan p);   // an AI plan in virtual (D18)
  // the short side (mirrored)
  OfferResult offer_short(StrategyContext &ctx, const EntryPlan &p);
  void place_exits_short(StrategyContext &ctx, Track &t);
  void move_stop_short(StrategyContext &ctx, Track &t, Px to, const std::string &why);
  void exit_all_short(StrategyContext &ctx, const std::string &symbol, Track &t, const std::string &why);
  void on_fill_short(StrategyContext &ctx, Track &t, const Fill &f);
  void on_bar_short(StrategyContext &ctx, const std::string &symbol, Track &t, const Bar &bar, bool five_done);

  std::map<std::string, Track> t_;
  std::map<std::string, Ema5> ema_;
  std::set<std::string> clamp_noted_;   // symbols whose levels_clamped decision is written
  // a plan's stop or target 1 farther than max_level_distance_pct from its entry, clamped to it; false: no sane level
  bool clamp_levels(StrategyContext &ctx, EntryPlan &p, bool is_short);
};

}  // namespace osa

#endif
