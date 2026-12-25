// SPDX-License-Identifier: GPL-3.0-or-later
// strategy.h: the core interface. A core is a Strategy; it sees the market and acts ONLY through its
// StrategyContext (orders go through the session and its risk gate; it never touches files, brokers or other
// cores). Modeled on ooa_prod cpp/src/trading/strategy.h, adapted to stocks.
#ifndef OSA_STRATEGY_H
#define OSA_STRATEGY_H

#include <map>
#include <string>
#include <vector>

#include "market_source.h"
#include "session.h"

namespace osa {

class Executor;

// The day's bars seen so far, per symbol (the context's read-only market view)
class MarketBook {
public:
  void add(const std::string &symbol, const Bar &b) {
    auto &v = bars_[symbol];
    v.push_back(b);
    last_[symbol] = b.c;
  }
  Px last(const std::string &symbol) const {
    auto it = last_.find(symbol);
    return it == last_.end() ? 0 : it->second;
  }
  const std::vector<Bar> &bars(const std::string &symbol) const {
    static const std::vector<Bar> none;
    auto it = bars_.find(symbol);
    return it == bars_.end() ? none : it->second;
  }
  const std::map<std::string, Px> &lasts() const { return last_; }

private:
  std::map<std::string, std::vector<Bar>> bars_;
  std::map<std::string, Px> last_;
};

class StrategyContext {
public:
  StrategyContext(Session &s, const MarketBook &m, Ts now) : s_(s), m_(m), now_(now) {}
  SubmitResult submit(const OrderIntent &o) { return s_.submit(o, now_); }
  bool cancel(std::uint64_t id, const std::string &why) { return s_.cancel(id, now_, why); }
  Qty held(const std::string &symbol) const { return s_.held(symbol); }
  Px avg_cost(const std::string &symbol) const {
    auto it = s_.day_state().positions.find(symbol);
    return it == s_.day_state().positions.end() ? 0 : it->second.avg();
  }
  Qty held_short(const std::string &symbol) const { return s_.held_short(symbol); }
  Px avg_short(const std::string &symbol) const {   // the average short sale price
    auto it = s_.day_state().shorts.find(symbol);
    return it == s_.day_state().shorts.end() ? 0 : it->second.avg();
  }
  const DayState &day() const { return s_.day_state(); }
  std::vector<const Order *> open_orders(const std::string &symbol = "") const { return s_.open_orders(symbol); }
  const Order *order(std::uint64_t id) const { return s_.broker().order(id); }
  Px last(const std::string &symbol) const { return m_.last(symbol); }
  const MarketBook &market() const { return m_; }
  const TradeSettings &settings() const { return s_.config().trade; }
  const CoreConfig &config() const { return s_.config(); }
  Ts now() const { return now_; }
  cal::Date day_date() const { return s_.day(); }
  void decide(const J &record) { s_.decision(record, now_); }
  void flag(const std::string &key, const std::string &text) { s_.flag(key, text); }
  const std::string &day_folder() const { return s_.folder(); }   // journal.jsonl, decisions.jsonl ("": none)
  OwnerControls &owner() { return s_.owner(); }   // A485: the owner's own controls (none until used)
  // The ticker's options lean now (options_lean.h): absent when the session has no source or OOA's file is missing
  Halt halt(const std::string &symbol) const { return s_.halt(symbol, now_); }   // A493: its newest trading halt today
  OptionsLean options_lean(const std::string &symbol) const { return s_.options_lean(symbol, now_); }

private:
  Session &s_;
  const MarketBook &m_;
  Ts now_;
};

struct DailyStats;   // cores/regime.h

class Strategy {
public:
  virtual ~Strategy() = default;
  // A277: a symbol's levels before the day, learnt in the day (the morning file did not have it). wants_daily: the
  // strategy uses them and does not know the symbol yet
  virtual bool wants_daily(const std::string &) const { return false; }
  virtual void add_daily(const std::string &, const DailyStats &) {}
  // the technical entry checks (cores/tech_checks.h): a symbol's bars before the day (a tech_bars/1 file's "bars"),
  // given once; wants_tech: the strategy uses them and has none for the symbol yet
  virtual bool wants_tech(const std::string &) const { return false; }
  virtual void add_tech(const std::string &, const J &) {}
  // min_avg_dollar_volume_20d with adv20_source feed_then_store: a symbol's 20-day dollar volume from the hourly bar
  // store when the feed's daily stats have none (cores/regime.h adv20_from_hourly_store); wants_adv20: it has none yet
  virtual bool wants_adv20(const std::string &) const { return false; }
  virtual void add_adv20(const std::string &, double) {}
  virtual std::string name() const = 0;
  virtual void on_plan(StrategyContext &, const PlanRow &) {}
  // A258: the whole plan list of a new file version (today's rows), before that version's new rows: a row waiting in
  // the core that is no longer on it stops waiting, a waiting row still on it takes the list's newest content
  virtual void on_list(StrategyContext &, const std::vector<PlanRow> &) {}
  virtual void on_bar(StrategyContext &, const std::string &, const Bar &) {}
  virtual void on_fill(StrategyContext &, const Fill &) {}
  virtual void on_minute(StrategyContext &) {}   // once a minute, after the bars and the plan rows
  // A250b: a strong news item on the bus (detail: "news up_lot ACME: <title>"), before the minute's bars
  virtual void on_news_wake(StrategyContext &, const std::string &) {}
  // The core was disabled in its core.json: drop the working entries (held shares keep their stops and targets)
  virtual void on_disable(StrategyContext &) {}
  // 20:00: the day's last positions were closed by the Session (end of day; an AI core in virtual carries them, D47)
  virtual void on_day_end(StrategyContext &) {}
  // the symbols the model needs bars of before it holds or orders them (asked every minute; {}: the plan rows only)
  virtual std::vector<std::string> watch() { return {}; }
  // what the model reports in the core's status (null: nothing)
  virtual J status() const { return J(); }
  // the executor the model works its orders through (manual orders use it; nullptr: the model takes none)
  virtual Executor *executor() { return nullptr; }
  // D47 (an AI core in virtual holds overnight): what the model keeps of a held position for the next session (null:
  // its executor's levels), and the next session's take-over of a carried position (false: the executor adopts it)
  virtual J carry_info(const std::string &) { return J(); }
  virtual bool on_carry_in(StrategyContext &, const Carry &) { return false; }
  // a position carried in only to be closed at its next bar or quote (carried_for_next_bar): its order is placed already
  virtual void on_carried_exit(StrategyContext &, const Carry &) {}
  // the day's market regime (regime.h regime_name), set by the manager when it builds the strategy; the trade records
  // carry it (12/23: only simple_rules passed it on, every other core recorded "unknown"). "": not known
  void set_day_regime(const std::string &r) { day_regime_ = r; }
  const std::string &day_regime() const { return day_regime_; }

private:
  std::string day_regime_;
};

}  // namespace osa

#endif
