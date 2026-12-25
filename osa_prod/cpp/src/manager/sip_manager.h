// SPDX-License-Identifier: GPL-3.0-or-later
// sip_manager.h: the osa_prod manager (osa manager). One process replaces the old OSA's trader managers (one per core),
// the sip_trader regression manager and the crontab's scheduled jobs. Every cycle (about every 5 s; at once on
// SIGHUP):
//   1. CoreHost::begin_cycle: changed core.json files apply now (docs/core_settings.md)
//   2. the job list (etc/jobs.json) is re-read, due jobs start, finished ones are reaped (docs/manager_jobs.md)
//   3. each running SIP / AI core trades every finished minute of the day it has not traded yet: the minute's bars
//      and newly seen plan rows from the old OSA's files (docs/osa_inputs.md) go through the same DayRunner as replays
//   4. the hold cores (tam_rules / fam_rules) make their morning / evening steps (hold_manager.h, the hold models notes (internal: hold_models.md))
// Each minute's inputs (bars, plan rows, AI replies) are appended to the day's inputs.jsonl before they are
// traded, so a restart rebuilds the day exactly: the manager replays inputs.jsonl into a fresh journal (the same
// code, the same answer) and goes on live. A minute is traded `lag_sec` after it ends (bars land in the old OSA's
// cache within about 15 s), and a bar that lands later than that is not traded (counted in status).
// Health (docs/health.md): job failure streaks, service heartbeats and cores with every entry refused are flagged
// in status() and raised once through the one alert path ($OSA_PROD_DATA/var/alerts.jsonl, AlertLog).
#ifndef OSA_SIP_MANAGER_H
#define OSA_SIP_MANAGER_H

#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "alerts.h"
#include "core_host.h"
#include "hold_manager.h"
#include "health.h"
#include "prod_venue.h"
#include "runner.h"
#include "regime_guard.h"
#include "ready_guard.h"
#include "edge_rules.h"
#include "simple_rules.h"
#include "ticker_cap.h"
#include "news_view.h"
#include "scheduler.h"

namespace osa {

// the old OSA's files for one core, read as they change (read-only)
class LiveSource {
public:
  LiveSource(std::string osa_data, std::string plan_csv) : osa_(std::move(osa_data)), csv_(std::move(plan_csv)) {}
  // A recorded day (tools/extract_fixture.py folder: plan.jsonl with the times rows were seen, bars/<SYM>.json):
  // the same calls, the rows handed out when their recorded time comes (ManagerOptions::recorded; no osa command
  // sets it: a recorded-day manager run is not built)
  static std::unique_ptr<LiveSource> recorded(const std::string &fixture, const cal::Date &day);
  // plan rows for `day` not handed out before (a new symbol or new levels) that exist by `minute_end` (A198). The
  // plan file is read at the wall time `wall` (the cycle's time); a row new in it is stamped with the file's write
  // time (at the latest `wall`) and held until a minute that ends at or after that stamp. The manager trades a minute
  // lag_sec after it ends, so before this a row read then went to minutes up to lag_sec before it existed, and a late
  // start handed the whole morning's file to 04:00 (ocacore_sim findings 1 and 2, 12/21). wall 0: minute_end. A row
  // whose Session_Day names another day (the evening list for tomorrow, yesterday's left in place) is not for today.
  std::vector<PlanRow> new_rows(Ts minute_end, const cal::Date &day, Ts wall = 0);
  // a restart: the rows inputs.jsonl shows traded count as handed out
  void mark_seen(const std::vector<PlanRow> &rows);
  // a restart: rows read before the stop (inputs.jsonl rows_seen) and not traded yet wait for their minute again
  void restore_pending(const std::vector<PlanRow> &rows);
  // the rows the last new_rows() read from the file for the first time (the manager keeps them in inputs.jsonl)
  std::vector<PlanRow> take_newly_seen();
  // A258: the whole plan list (today's rows) of the newest file version due by `minute_end` that was not handed out
  // yet; false when no new version is due. the old OSA read the list every cycle and entered only rows still on it; osa_prod
  // handed out new rows only, so a row waiting in a core (max_open_positions, a switch, the drift rule) was entered
  // after it had left the list (12/21-12/22: 9 fills). new_rows() must be called first for the same minute.
  bool take_list(Ts minute_end, std::vector<PlanRow> &list);
  // a plan_side short core: read the short list of `root` (plan_csv_path: the session's own file, else the blended)
  void short_list(const std::string &root) {
    short_ = true;
    short_root_ = root;
  }
  // A258: a long core reads the list of the session it trades (long_plan_csv: extended_hours on, the session's own
  // list; else the blended one) and only the rows for today in that session (session_list_rows), as the old OSA
  void long_sessions(const std::string &root, bool extended) {
    long_root_ = root;
    extended_ = extended;
  }
  // A480 (the old OSA pre_list_carry_until): a stock of the pre-market list that is not on the regular list joins it when
  // it breaks its high of the day (from 04:00) after the open, until `minute` (0: off). carried_row: its row then
  void carry_pre_list(int minute) { carry_until_ = minute; }
  void no_list(bool on = true) { no_list_ = on; }   // an edge_rules core trades no SIP list
  // tech_entry_news (cores/tech_checks.h): each row read takes its News_Hot_Rating from the list's internal twin
  // (plan_twin_path); off: rows carry none, as before
  void news_ratings(bool on) { news_ = on; }
  // the bars of the minute starting at `start` for these symbols
  std::vector<std::pair<std::string, Bar>> bars_at(const cal::Date &day, Ts start, const std::set<std::string> &symbols);
  // A199: the bars that a reread of a symbol's file brought for minutes already asked for (they were not there when
  // their minute was traded: late or missing then); each is returned once (ocacore_sim finding 6). 12/24: only for a
  // stock asked for the minute before (followed); one that rejoins after a gap brings no late bars
  std::vector<std::pair<std::string, Bar>> take_late();
  // A282: the day's closed bars from 04:00 before the minute a symbol was first read (its first read of the cache
  // file): the strategy's bar history (VWAP, the session's volume and high), never traded on; each returned once
  std::vector<std::pair<std::string, Bar>> take_history();
  // A282: a restart replayed these symbols' history and minutes: their history is not handed again
  void history_given(const std::set<std::string> &symbols) {
    for(const std::string &s : symbols) cache_[s].history_given = true;
  }
  // A214: the bars of `symbol` read so far (its whole file, as of its last read) with from <= t < to: their count and
  // dollar volume (close x volume); known false when its file was never read (the liquidity floor's source)
  Liquidity window(const std::string &symbol, Ts from, Ts to) const;

private:
  std::string osa_, csv_;
  bool recorded_ = false;
  std::string bars_dir_;            // recorded: <fixture>/bars
  std::vector<PlanRow> rec_rows_;
  size_t rec_next_ = 0;
  long long csv_mtime_ = -1;
  bool short_ = false, no_list_ = false;
  std::string short_root_, csv_read_;   // short: the root, and the file last read
  std::string long_root_;               // A258: a long core's list root (long_sessions)
  bool extended_ = false;
  bool news_ = false;                   // news_ratings
  std::string list_sig_;                // A258: the file(s) and versions the last list was read from
  std::set<std::string> seen_;   // symbol|buy|stop|t1|t2 (read from the file: handed out or pending)
  std::vector<PlanRow> pending_; // read, stamped with the time first seen, not yet handed to a minute
  std::vector<PlanRow> newly_;   // read for the first time by the last new_rows()
  struct ListVersion {
    Ts stamp = 0;                 // when the version exists (the file's write time, at the latest the read's wall time)
    std::vector<PlanRow> rows;
  };
  void carry(Ts minute_end, const cal::Date &day, bool new_list);   // A480
  int carry_until_ = 0;
  long long pre_mtime_ = -1;
  std::vector<PlanRow> pre_rows_, base_rows_, carried_;   // the pre-market list, the newest list read, what joined it
  std::vector<ListVersion> lists_;   // A258: versions read, not yet handed to a minute (oldest first)
  std::map<std::string, Ts> restored_;   // A258: rows read before a restart (A198), by key: the time each was read
  struct Cached {
    long long mtime = -1;
    std::map<Ts, Bar> bars;
    Ts first_asked = -1, asked = -1;   // the first and the last minute start asked for this symbol
    bool history_given = false;        // A282
  };
  std::vector<std::pair<std::string, Bar>> late_;
  std::vector<std::pair<std::string, Bar>> history_;   // A282
  std::map<std::string, Cached> cache_;
};

// A480: the row of a pre-market list stock from the first closed minute after the open, before `until`, that closed over
// its high of the day so far: the list's levels moved to that price (the same distances in percent). false: no such
// minute, or the stock was up less than 10% (the old OSA list_runner_min_gain_pct)
bool carried_row(const PlanRow &pre, const std::vector<Bar> &bars, Ts minute_end, int until, PlanRow &out);

// A214: the liquidity floor's answers for one core from its LiveSource's bar cache. Each first answer for (symbol,
// to) is appended to the core's inputs.jsonl ({"type": "liquidity", "symbol", "from", "to", "known", "bars",
// "dollars"}); the ones already there answer a restart's replay (the cache then holds the whole day)
// H18: the news veto from osa_prod's news store (news_view.h), every answer kept in inputs.jsonl ("news_veto" records: a
// restart's replay answers the same, never a fresh read); the store re-read at most once a minute
class StoreNewsVeto : public NewsVetoSource {
public:
  StoreNewsVeto(std::string prod_data, std::string record);
  NewsAnswer check(const std::string &symbol, Ts now, const TradeSettings &t) override;

private:
  news::NewsView view_;
  Ts read_ = 0;
  std::string record_;
  std::map<std::pair<std::string, Ts>, NewsAnswer> seen_;
};

class CacheLiquidity : public LiquiditySource {
public:
  CacheLiquidity(const LiveSource *src, std::string record);
  Liquidity get(const std::string &symbol, Ts from, Ts to) override;

private:
  const LiveSource *src_;
  std::string record_;
  std::map<std::pair<std::string, Ts>, Liquidity> seen_;
};

// A214: the market feed's quote snapshots (<osa_data>/market/snapshots/sip/<epoch>.json, Alpaca's snapshots document,
// read only): the newest file at or before a time, parsed once (its latestQuote bid / ask / t of every symbol)
class SnapshotQuotes {
public:
  explicit SnapshotQuotes(std::string dir) : dir_(std::move(dir)) {}
  // the quote of `symbol` in the newest file at or before `at` (q.seen = the file's epoch); false when none
  bool quote(const std::string &symbol, Ts at, Quote &q);
  // a quote fit to check an exit at `at`: seen at or before it and both the snapshot and the quote's own time at most
  // max_age_sec old, bid > 0 and ask >= bid; else false and why says what was wrong
  static bool usable(const Quote &q, Ts at, int max_age_sec, std::string *why = nullptr);

private:
  std::string dir_, path_;
  Ts seen_ = 0;
  std::map<std::string, Quote> q_;
};

// Hands a core its config changes from the manager's one host cycle
class QueuedFeed : public ConfigFeed {
public:
  void push(const CoreConfig &c, const J &changes) {
    cfg_ = c;
    for(const J &x : changes) changes_.push_back(x);
    has_ = true;
  }
  bool poll(Ts, CoreConfig &cfg, J &changes) override {
    if(!has_) return false;
    cfg = cfg_;
    changes = changes_;
    changes_ = J::array();
    has_ = false;
    return true;
  }

private:
  CoreConfig cfg_;
  J changes_ = J::array();
  bool has_ = false;
};

// One core's trading day in the manager
struct CoreDay {
  Ts wake_given = 0;   // A250b: the newest news wake handed to the core (its event's time)
  std::string core;
  cal::Date day;
  std::string folder;
  std::unique_ptr<LiveSource> src;
  std::unique_ptr<Strategy> strategy;
  std::vector<std::unique_ptr<Strategy>> old_strategies;   // replaced by a model change in the day (kept alive)
  std::unique_ptr<OrderVenue> venue;   // PROD: the broker account (ProdVenue) or a refusal; null: the virtual broker
  std::unique_ptr<NewsVetoSource> news_veto;   // H18 (before runner: the session points at it)
  std::unique_ptr<HaltSource> halts;   // A493 (likewise)
  std::unique_ptr<DayRunner> runner;   // after venue: destroyed first (its session points at the venue)
  QueuedFeed feed;
  std::set<std::string> symbols;   // symbols with plan rows or shares: their bars are read
  int next_minute = 240;
  bool finished = false;
  int late_bars = 0;                  // A199: bars that landed after their minute was traded
  bool late_alerted = false;
  std::map<std::string, int> last_bar_m;   // A199: a held symbol's last minute with a bar (the missing-bars alert)
  std::vector<std::string> errors;
  // A277: daily levels learnt in the day (a plan row's symbol the morning's daily stats did not have; kept in the
  // minute record's "daily", so a restart gives them at the same minute) and when a symbol was last looked for
  std::map<std::string, DailyStats> daily_added;
  std::map<std::string, J> tech_added;   // the technical checks' history files given (cores/tech_checks.h)
  std::map<std::string, int> tech_tried;
  std::map<std::string, double> adv20_added;   // adv20 from the hourly bar store given (Strategy::add_adv20)
  std::set<std::string> adv20_tried;
  std::map<std::string, int> daily_tried;
  Regime regime;              // the day's market regime (the entry guards check it)
  GateStatus gate;            // the core's gate status at the day's start (the PROD auto pause reads it)
  bool has_gate = false;
  std::string guard_sig;      // the entry guards last set on the session
  Ts halt_from = 0;           // a HALT with no time of its own (an unreadable brokers folder): first seen
  std::unique_ptr<OptionsLeanSource> lean;   // the options lean of the day (OOA's files; reads kept in inputs.jsonl)
  std::unique_ptr<TickerCapSource> cap;      // the per-ticker cap across cores (ticker_cap.h; answers kept in inputs.jsonl)
  std::unique_ptr<CacheLiquidity> liq;       // A214: the liquidity floor's source (answers kept in inputs.jsonl)
  std::unique_ptr<Level2Source> level2;      // Level 2 (docs/level2.md): the book reads (answers kept in inputs.jsonl)
  std::map<std::string, int> quote_checks;   // A214: a held symbol's quote checks today (the missing-bars alert says so)
  int quote_fills = 0;                       // A214: exits filled on a quote today (the day summary)
  std::set<std::string> stale_told;          // stale-price sweep: symbols whose too-old quote was alerted today
  std::shared_ptr<BorrowFacts> borrow;       // the broker's borrow facts (session.h; readings kept in inputs.jsonl)
};

// the inputs.jsonl form of plan rows (a minute's "rows", A258's "list"; tests build recorded days with it)
J plan_rows_json(const std::vector<PlanRow> &rows);

struct ManagerOptions;
// A PROD core's order venue for its day (make_order_venue + start), set on the session; "" when fine. A core the
// gate refuses or whose broker can't be used gets a RefusedVenue and an alert: it never falls back to virtual.
std::string attach_venue(CoreDay &d, const CoreConfig &cfg, const ManagerOptions &o, bool replaying, AlertLog &alerts, Ts now,
                         BrokerMaker maker = nullptr);

// A210: which cores one manager process runs (osa manager ... --group all|rules|ai; docs/manager_jobs.md "Two
// managers"). all: every core, the jobs, the ready marker and the day-end scoring (the one manager of before A210).
// rules: the rules cores (sip_rules, simple_rules, tam_rules, fam_rules), the jobs, the marker and the scoring. ai: the
// AI cores (ai_trader, hold_ai) only, so an AI call that hangs or a crash in AI code never stalls the rules cores.
enum class ManagerGroup { All, Rules, Ai };
const char *manager_group_name(ManagerGroup g);
bool parse_manager_group(const std::string &s, ManagerGroup &g);
// The group a core belongs to on `day`, the same answer in both processes (read from disk): a hold core by its model
// now (hold_ai: ai); a day core by the model of the day's config_start record (cores/<core>/<day>/inputs.jsonl, so a
// day keeps the process it started in), else by its model now; a core with no good config: rules (it writes the
// refusal). *from_start: the answer came from the config_start record (it cannot change for the day).
ManagerGroup core_group(const std::string &prod_data, const std::string &core, const CoreState &st, const cal::Date &day,
                        bool *from_start = nullptr);

struct ManagerOptions {
  ManagerGroup group = ManagerGroup::All;   // A210 (all: the files of before, byte for byte)
  std::string prod_data;      // $OSA_PROD_DATA
  std::string osa_data;    // $OSA_DATA (read-only)
  std::string ooa_data;    // $OSA_OOA_DATA (read-only): OOA's shared options files, the options lean ("" = none)
  std::string repo;        // the osa_public checkout (prompts, the job commands' working folder)
  int lag_sec = 75;        // trade a minute this long after it ends
  bool run_jobs = true;    // start the job list's jobs (tests turn it off)
  bool memory = true;      // trade_memory store for the rules cores (tests may turn it off)
  std::string recorded;    // a folder of recorded days <core>_<YYYY-MM-DD>/ instead of the old OSA's live files
  bool scoring = true;     // the day end's daily report, gate files and PROD alerts (cpp/src/report, docs/reports.md)
  // A499: osa replay day (docs/day_diff.md): no AI call of any kind (decisions, memory reviews) is ever made; the
  // recorded replies in inputs.jsonl answer, anything else is refused as if the kill switch were on
  bool no_ai_calls = false;
};

// A123: $OSA_PROD_DATA/var/cores/day_symbols.json (day_symbols/1): every day core's held (long and short) and working
// order symbols, {"schema": "day_symbols/1", "symbols": [...], "cores": {core: [...]}}, written after each trading
// cycle when it changed (atomic). The market feed adds them to its symbols (the old OSA's fast pass refreshed the bars of
// every held / working ticker), so a position whose ticker left the SIP lists still gets bars for its stop and target.
// A210: the ai group's manager writes its own file (day_symbols_ai.json: suffix "_ai"); the feed reads both.
std::string day_symbols_path(const std::string &prod_data, const std::string &suffix = "");
J day_symbols(const std::map<std::string, std::unique_ptr<CoreDay>> &days, const cal::Date &day);

class SipManager {
public:
  explicit SipManager(ManagerOptions o);
  ~SipManager();
  // One cycle at `now`; returns notes for the log
  std::vector<std::string> cycle(Ts now);
  const std::map<std::string, std::unique_ptr<CoreDay>> &days() const { return days_; }
  CoreHost &host() { return host_; }
  HoldManager &hold() { return hold_; }
  const JobHealth &job_health() const { return job_health_; }
  const AlertLog &alerts() const { return alerts_; }
  const HealthSettings &health_settings() const { return hs_; }
  J status(Ts now) const;
  // A210: this manager runs the core (always true in the all group)
  bool owns(const std::string &core, const CoreState &st, const cal::Date &day) const;
  // A182: the loop watchdog: the run loop reports each cycle's seconds (notes: a slow cycle, an alerted stall)
  void loop_tick(double secs, Ts now, std::vector<std::string> &notes) { loop_.tick(secs, now, hs_, alerts_, notes); }

private:
  // closing: the day is an earlier one, replayed only to be finished (finish_earlier_day): its inputs are not added to
  CoreDay *ensure_day(const std::string &core, const CoreConfig &cfg, const cal::Date &day, std::vector<std::string> &notes,
                      bool closing = false);
  // A144: a manager down across a day's end (20:00) never finished that day (no end_of_day snapshot, no summary, and
  // an AI core's overnight carry lost). At a core's first day of this run, its newest earlier day with inputs and no
  // summary.json is replayed from its inputs.jsonl and finished, before today starts (virtual cores only).
  void finish_earlier_day(const std::string &core, const CoreConfig &cfg, const cal::Date &today, Ts now,
                          std::vector<std::string> &notes);
  // A141: a core whose day threw: logged (the day's errors, the notes), alerted, and stopped for the day; the
  // other cores and the process go on
  void core_failed(const std::string &core, const cal::Date &day, const std::string &where, const std::string &what, Ts now,
                   std::vector<std::string> &notes);
  // A268: a core whose day threw. Before, it was stopped for the day (A141) and its positions were left unmanaged.
  // Now its new entries are held (recorded in inputs.jsonl: entries_held), its day is rebuilt from its inputs on the
  // next cycle and its positions keep their exits; the entries are tried again after 1, 2, 5, then 15 minutes. A
  // failure while the entries are held (the exits threw) also waits that long before the next try.
  struct CoreFail {
    std::string day;
    std::vector<std::string> whys;
    int fails = 0;
    Ts retry = 0;           // the entries are tried again at
    Ts skip_until = 0;      // no try of the day before (the failure came with the entries held)
    Ts released_at = 0;     // the entries were tried again at (0: not yet)
    bool held = false, recovered = false;
  };
  std::map<std::string, CoreFail> fails_;
  std::set<std::string> rebuild_after_fail_;   // the next ensure_day of the core is the rebuild after an error
  std::set<std::string> earlier_checked_;   // cores whose earlier unfinished day was looked for in this run
  // A267: a disabled core still starts its day when its last day carried virtual positions out (their stops, targets
  // and the day-end sale are kept; no new entries). Looked up once per core and day (core -> day, carries)
  std::map<std::string, std::pair<std::string, bool>> carry_looked_;
  bool carries_in(const std::string &core, const CoreConfig &cfg, const cal::Date &day);
  void trade_minutes(CoreDay &d, Ts now, std::vector<std::string> &notes);
  void write_day_symbols(const cal::Date &day);   // A123 (day_symbols_path)
  std::string day_symbols_written_;
  Ts clock_ = 0;   // the current cycle's time (AI calls for minutes long past are not made)
  std::map<std::string, long long> ledger_size_;   // core|day -> the journal size its ledger was written from
  void export_ledger(CoreDay &d, const std::string &core, const std::string &prod, std::vector<std::string> &notes);
  void finish_day(CoreDay &d, std::vector<std::string> &notes);
  // A222: the alerts for the longs the day carried out because its flatten found no bar (carried / carried_again)
  void carry_alerts(CoreDay &d, std::vector<std::string> &notes);
  // the core's manual order requests written up to this minute (cpp/src/cores/manual_orders.h)
  void held_bars_check(CoreDay &d, int m, const std::vector<std::pair<std::string, Bar>> &bars, Ts now);
  // A214: the quotes for the held symbols of a rules core with no bar in minute m (regular session, quote_exits on);
  // A222: also a carried long's next-bar sale (any day core)
  std::vector<Quote> held_quotes(CoreDay &d, int m, const std::vector<std::pair<std::string, Bar>> &bars);
  std::unique_ptr<SnapshotQuotes> quotes_;   // A214: live only (no recorded days)
  void manual_orders(CoreDay &d, int m, Ts start);
  void job_ended(const std::string &job, int code, Ts now, std::vector<std::string> &notes);
  void check_heartbeats(Ts now, std::vector<std::string> &notes);
  void watch_core(CoreDay &d, Ts now, std::vector<std::string> &notes);
  const JobSpec *job(const std::string &name) const;

  ManagerOptions o_;
  CoreHost host_;
  std::unique_ptr<TradeMemory> memory_;   // $OSA_PROD_DATA/memory/trades.jsonl or trades.oodb (store.json; shared by the rules cores)
  TickerBook tickers_;   // simple_rules: which cores entered which ticker today (max_cores_per_ticker)
  // the per-ticker exposure cap across cores (etc/ticker_cap.json, re-read every cycle; ticker_cap.h)
  TickerCapFile cap_file_{""};
  TickerCapSettings cap_;
  TickerExposure exposure_;
  JobFile jobs_file_;
  Scheduler sched_;
  // A250: the news bus (<output root>/news/bus/events.jsonl) read to here; -1 before the first look
  std::string bus_path_;
  long long bus_off_ = -1;
  WakeEvent ai_wake_;   // A250b: the newest strong news event for the AI cores (time 0: none)
  std::string adv20_day_;                     // the day adv20_store_ was read for (once a day, when a core needs it)
  std::map<std::string, double> adv20_store_;   // regime.h adv20_from_hourly_store
  void read_bus(Ts now, std::vector<std::string> &notes);
  bool jobs_record_ = false;   // A207: the handled-slots record was there at start (or has been written since)
  ProcessRunner runner_;
  std::map<std::string, std::unique_ptr<CoreDay>> days_;   // by core
  std::unique_ptr<Strategy> build_strategy(const std::string &core, CoreDay &d, const CoreConfig &cfg, const Regime &rg,
                                           const std::string &fixture, std::vector<std::string> &notes);
  std::string jobs_error_;
  // health
  HealthFile health_file_;
  HealthSettings hs_;
  AlertLog alerts_;
  std::string screener_alerted_;   // the screener fallback last alerted (core/screeners.h)
  std::map<std::string, std::string> ai_limit_alerted_;   // agent -> the block last alerted (ai_limits.h)
  JobHealth job_health_;
  CoreWatch watch_;
  LoopWatch loop_;   // A182
  struct Beat {
    long age = -1;
    bool stale = false;
    Ts flagged_run = 0;   // the start time of the run that went stale (one flag per run)
    int restarts = 0;
  };
  std::map<std::string, Beat> beats_;
  std::map<std::string, int> watched_minute_;   // core|day -> the last minute CoreWatch counted
  HoldManager hold_;   // the hold cores share the host (one core.json read per cycle)
  Ts hold_halt_seen_ = 0;   // a HALT with no time of its own (an unreadable brokers folder): first seen, for the hold cores
  std::string scored_day_;   // the day the day-end scoring last ran for
  ReadyBlock ready_;         // today's readiness block (var/ready, `osa ready`; D23), read once a cycle
  std::string ready_day_;
  void update_guards(CoreDay &d, const CoreConfig &cfg, bool production, Ts now, std::vector<std::string> &notes);
  void day_end_scoring(const cal::Date &day, int minute, Ts now, std::vector<std::string> &notes);
  // A210: a running day core of the other group finished `day` cleanly, judged from its summary.json on disk
  bool finished_on_disk(const std::string &core, const cal::Date &day, bool need_no_errors) const;
  mutable std::map<std::string, std::pair<std::string, ManagerGroup>> owner_cache_;   // core -> (day, group) from config_start
};

}  // namespace osa

#endif
