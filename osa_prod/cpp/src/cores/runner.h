// SPDX-License-Identifier: GPL-3.0-or-later
// runner.h: runs one core over one day from a MarketSource, minute by minute, 04:00-20:00 US Eastern. The same
// loop serves replays of recorded days and (later) the live manager. Each minute:
//   1. every symbol's bar for that minute goes to the broker (fills) and then to the strategy
//   2. the plan rows written by the end of the minute go to the strategy
//   3. the strategy's once-a-minute step (retries, the AI model's cadence)
//   4. at flatten_at (min with the close - 5; every core) and post_flatten_at (an extended-hours core's post-session
//      entries) every order is cancelled and every share sold
// Before step 1 of every minute (the start of the model cycle) a ConfigFeed, when given, hands over a changed
// core.json: it is swapped in for this cycle, no restart (docs/core_settings.md). A disabled core places no new
// entry (its working entries are cancelled; shares held keep their exits); enabled again, it trades again.
// At 20:00 anything still held is closed at its last price and the day's snapshot is written; an AI core in virtual
// carries its longs into the next session instead (D47: carry_out / carry_in, docs/ai_cores.md). In virtual what the
// flatten could not close, long or short, is carried and closed at the next session's first real price (docs/cores.md).
#ifndef OSA_RUNNER_H
#define OSA_RUNNER_H

#include <functional>
#include <memory>
#include <optional>
#include <string>

#include "core_host.h"
#include "models.h"

namespace osa {

struct DaySummary {
  std::string core, day;
  int fills = 0, round_trips = 0, wins = 0, losses = 0, refusals = 0;
  Money realized = 0;
  J trades = J::array();    // [{symbol, pnl}]
  J carried = J::array();   // D47: [{symbol, qty, cost, last}] held into the next session (written only when any)
  J to_json() const;
};

// The start of each minute cycle: true and the new config (and its changed keys) when the core's config changed
class ConfigFeed {
public:
  virtual ~ConfigFeed() = default;
  virtual bool poll(Ts now, CoreConfig &cfg, J &changes) = 0;
};

// The feed for one core from a CoreHost (each poll is one host cycle). A manager running many cores calls
// CoreHost::begin_cycle once per cycle and hands each core its own change instead.
class HostConfigFeed : public ConfigFeed {
public:
  HostConfigFeed(CoreHost &host, std::string core, std::string cycle = "minute")
      : host_(host), core_(std::move(core)), cycle_(std::move(cycle)) {}
  bool poll(Ts now, CoreConfig &cfg, J &changes) override;

private:
  CoreHost &host_;
  std::string core_, cycle_;
};

std::unique_ptr<Strategy> make_strategy(const CoreConfig &cfg, MarketSource &src, const cal::Date &day,
                                        const std::string &folder, const std::string &prompt_dir);

// One core's day, one minute at a time (the replay and the live manager share it). minute(m): the bars of minute
// m (US Eastern minute of the day, its bars start at m), then the plan rows seen by its end. finish(): 20:00.
class DayRunner {
public:
  // fresh: start a new journal (a replay); else the folder's journal is kept (the manager recovers it first)
  DayRunner(const CoreConfig &cfg, const cal::Date &day, const std::string &folder, Strategy *st,
            ConfigFeed *feed = nullptr, bool fresh = true);
  // list (A258): the whole plan list of a new file version due this minute (nullptr: none), handed to the strategy
  // (Strategy::on_list) before the new rows
  void minute(int m, const std::vector<std::pair<std::string, Bar>> &bars, const std::vector<PlanRow> &rows,
              const std::vector<PlanRow> *list = nullptr);
  // A199: bars that landed after their minute was traded, applied before minute m: exits only (an open stop or
  // target they reached fills), no entry, no strategy bar; returns the fills
  // A282: bars before a symbol's first minute (the day from 04:00): added to the strategy's bars only (no order is
  // checked against them, nothing is traded)
  void history(const std::vector<std::pair<std::string, Bar>> &bars);
  // A250b: a strong news item for minute m (the manager reads the bus; kept in the minute record, so a restart gives
  // the same); a disabled core does not take it
  void news_wake(int m, const std::string &detail);
  // A268: a core whose day threw takes no new entry (its working entries are cancelled, as when disabled) while its
  // positions keep their exits; released when the manager tries the entries again. m: the minute it applies from
  void hold_entries(bool held, int m, const std::string &why);
  bool entries_held() const { return held_; }
  int late_bars(int m, const std::vector<std::pair<std::string, Bar>> &bars);
  // A214: the quotes of held symbols that had no bar in minute m, applied before minute m's bars: exits only
  // (Session::exits_on_quote); returns the fills. A PROD core fills nothing: what the quotes would have filled goes to
  // `would` (the manager alerts it)
  int quote_exits(int m, const std::vector<Quote> &quotes, std::vector<Fill> *would = nullptr);
  DaySummary finish();
  // D47: positions carried in from the core's last session (an AI core in virtual), before the day's first minute
  void carry_in(const std::vector<Carry> &in);
  // A187: after a restart's replay that diverged from the previous journal (`prev`, the journal before the restart):
  // that journal is the day's again (journal.jsonl), the session's state is rebuilt from it (Session::recover), its
  // working orders are cancelled and every held long is adopted again by the strategy's executor with the stop and
  // targets its orders had, so the trades already made stand and the code trades on from here. False (with why, and
  // nothing changed) when it cannot: the file has bad lines, or it holds a short (no short adoption).
  bool pin_to_journal(const std::string &prev, std::string &why);
  // A manual order (cpp/src/cores/manual_orders.h) at the start of minute m, before its bars; the result
  J manual(int m, const J &request);
  Session &session() { return session_; }
  int last_minute() const { return last_minute_; }
  // A broker / run_mode change is applied only while the core is flat (else kept pending and journaled); the
  // owner of the runner (the manager) swaps the order venue in this callback (docs/live_path.md)
  void on_broker_change(std::function<void(const CoreConfig &)> f) { on_broker_change_ = std::move(f); }
  bool broker_change_pending() const { return pending_broker_.has_value(); }
  // A model or plan_side change (another Strategy) is applied on the next cycle while the core is flat, else kept
  // pending until it is: the owner builds the new strategy in this callback and keeps it alive for the day (null:
  // refused, the old one stays). Without a callback (replays) the change waits for the next day's start.
  void on_model_change(std::function<Strategy *(const CoreConfig &)> f) { on_model_change_ = std::move(f); }
  bool model_change_pending() const { return pending_model_.has_value(); }
  bool flat() const;

private:
  std::function<void(const CoreConfig &)> on_broker_change_;
  std::optional<CoreConfig> pending_broker_;
  std::function<Strategy *(const CoreConfig &)> on_model_change_;
  std::optional<CoreConfig> pending_model_;
  Session session_;
  Strategy *st_;
  ConfigFeed *feed_;
  cal::Date day_;
  MarketBook book_;
  bool enabled_;
  bool held_ = false;   // A268
  DaySummary sum_;
  int last_minute_ = -1;
  bool reg_flat_done_ = false, post_flat_done_ = false;   // each day-end sale once (the flatten window)
};

// folder: where the core's journal goes ("" = nothing on disk). prompt_dir: cpp/prompts (AI cores). Every journal
// and decisions record it writes carries "origin": "replay" (Session::set_origin): a replay is never published.
DaySummary run_day(const CoreConfig &cfg, MarketSource &src, const cal::Date &day, const std::string &folder,
                   const std::string &prompt_dir = "", Strategy *strategy = nullptr, ConfigFeed *feed = nullptr);

}  // namespace osa

#endif
