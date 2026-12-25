// SPDX-License-Identifier: GPL-3.0-or-later
// trade_memory.h: rules cores learn from their own past trades before making similar ones (replaces the old OSA's
// learning database and similar setups).
//   * Every closed round trip appends one record to $OSA_PROD_DATA/memory/trades.jsonl: core, model, setup (the plan's
//     Entry_Style), entry time bucket, price band, gap bucket, relative-volume bucket, news flag, market regime,
//     the options lean at the entry (options_lean.h; "absent" when OOA's file was missing or stale), hold time,
//     R multiple and P&L. A record has an id (core|day|symbol|closed time): appending it twice is a no-op,
//     so a manager that rebuilds a day after a restart does not duplicate it.
//   * Before a rules entry the core looks up records that match the entry on the configured keys (core.json
//     "memory.keys") from the lookback window of EARLIER trading days only: a trade closed today, or later, is never
//     seen. So a replay or a rebuild gets the same answer whatever order the cores ran in (no look-ahead).
//   * The verdict: fewer than min_samples matches -> "not_enough" (the entry goes ahead); a win rate under
//     min_win_rate or an average R under min_avg_r -> "poor" (enforce: skip or half size; shadow: logged only).
// Every lookup is written to the day's decisions.jsonl ("memory" records) and counted in the core's status.
#ifndef OSA_TRADE_MEMORY_H
#define OSA_TRADE_MEMORY_H

#include <functional>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "calendar.h"
#include "json_io.h"
#include "market_source.h"
#include "record_db.h"
#include "settings.h"

namespace osa {

struct TradeRecord {
  std::string core, model, day, symbol;
  std::string setup;          // Entry_Style ("" -> "unknown")
  std::string entry_bucket;   // pre | open | am | mid | pm | post
  std::string price_band;     // u2 | 2_5 | 5_10 | 10_20 | 20_50 | 50up
  std::string gap_bucket;     // down | 0_10 | 10_25 | 25_50 | 50_100 | 100up | unknown
  std::string rvol_bucket;    // u2 | 2_5 | 5_20 | 20up | unknown
  std::string news;           // yes | no | unknown
  std::string regime = "unknown";
  // the options lean at the entry (options_lean.h): bullish | bearish | neutral | absent (no fresh OOA file);
  // unknown for records made before it was kept, and for the old OSA seed
  std::string options_lean = "unknown";
  Ts entered = 0, closed = 0;
  int hold_min = 0;
  double r_mult = 0;          // P&L / (risk per share x shares bought); 0 when the risk is not known
  double pnl = 0;             // dollars
  std::string source = "osa";  // osa_prod | the old OSA (seeded)
  // the side of a day trade: long | short (a short_bias round trip: short sale, then cover). A record without the
  // field is long (every record before it was kept was a long trade). A lookup only matches records of its own side.
  std::string side = "long";
  // a hold (tam_rules / fam_rules) position: the plan id (non-empty marks a hold record), the calendar days from the
  // first buy to the close, the plan's score band, the day of the first buy and why it closed. Day trade records
  // carry none of these (they read as unknown); a lookup only matches holds with holds and day trades with day trades.
  std::string plan_id;
  int hold_days = -1;                 // -1: unknown
  std::string score_band = "unknown";  // u50 | 50_60 | 60_70 | 70_80 | 80_90 | 90up | unknown
  std::string entry_day = "unknown";
  std::string exit_reason = "unknown";
  bool is_hold() const { return !plan_id.empty(); }
  std::string id() const;
  // the id before 12/23 (core|day|symbol|close time[|plan id]): the key of the records stored before then
  std::string legacy_id() const;
  std::string key(const std::string &name) const;   // the value of one lookup key
  J to_json() const;
  static bool from_json(const J &j, TradeRecord &r);
};

// A262: the trade record an AI core carried overnight (its carry plan's memory.record). A record saved before A262
// has an empty day (the day was set only at the close), which from_json refuses: the carry then lost the trade's
// setup, risk and entry time. Such a record is read with the day it was carried from. False (why set) only for a
// record that cannot be read at all; the caller logs and alerts it, never drops it silently.
bool carried_record(const J &record, const std::string &from_day, TradeRecord &r, std::string *why = nullptr);

// buckets (shared by live records, lookups and the old OSA seed)
std::string entry_bucket(Ts t);   // US Eastern: pre < 09:30 <= open < 10:00 <= am < 11:30 <= mid < 14:00 <= pm < 16:00 <= post
std::string price_band(double price);
std::string gap_bucket(double change_fraction);   // NaN -> unknown
std::string rvol_bucket(double rvol);
std::string news_flag(double catalyst);
std::string score_band(double score);   // a hold plan's score (0-100); 0 or less / NaN -> unknown

// The features of an entry before it is placed (the query of a lookup)
TradeRecord entry_features(const std::string &core, const std::string &model, const PlanRow &row, Ts now,
                           const std::string &regime = "unknown");

struct MemoryStats {
  int n = 0, wins = 0;
  double win_rate = 0, avg_r = 0, pnl = 0;
  J to_json() const;
};

struct MemoryVerdict {
  std::string verdict;    // off | not_enough | ok | poor
  std::string action;     // none | skip | half_size: what is done (enforce) or would be done (shadow)
  bool applied = false;   // enforce mode and a poor verdict
};

MemoryVerdict memory_verdict(const MemorySettings &m, const MemoryStats &s);

// The store's backend (A25): jsonl = memory/trades.jsonl (the default), oodb = memory/trades.oodb (DataReel's OODB,
// src/store/record_db.h). The choice is $OSA_PROD_DATA/memory/store.json {"backend": "jsonl" | "oodb"}; no file means
// jsonl. Lookups give the same answers on both (the records are loaded in commit order either way).
enum class MemoryBackend { Jsonl, Oodb };
const char *memory_backend_name(MemoryBackend b);
bool parse_memory_backend(const std::string &s, MemoryBackend &b);
// Reads store.json. A missing file is jsonl (true); a bad file (unknown key, unknown backend, not JSON) is refused:
// false with why, and b stays jsonl.
bool load_memory_backend(const std::string &prod_data, MemoryBackend &b, std::string *why = nullptr);
std::string trade_memory_path(const std::string &prod_data, MemoryBackend b);

// A restart's replay (sip_manager): while a core replays its day, every trade store of this process (the shared
// trade memory, each AI memory) keeps that core's new records in memory only: lookups see them, nothing is
// written. Once the manager knows whether the replay stands: commit_replay_records writes them; drop_replay_records
// forgets them (the replay was discarded and the journal it replaced pinned: its trades were stored when they were
// traded). A core not held is written at once, as before.
void hold_replay_records(const std::string &core);
void commit_replay_records(const std::string &core);
void drop_replay_records(const std::string &core);
bool replay_records_held(const std::string &core);

// A store that takes part (registered for its life)
class ReplayHeldStore {
public:
  ReplayHeldStore();
  virtual ~ReplayHeldStore();
  ReplayHeldStore(const ReplayHeldStore &) = delete;
  ReplayHeldStore &operator=(const ReplayHeldStore &) = delete;
  virtual void replay_commit(const std::string &core) = 0;
  virtual void replay_drop(const std::string &core) = 0;
};

class TradeMemory : public ReplayHeldStore {
public:
  // path: the store (JSON lines). Loads it; a missing file is an empty store.
  explicit TradeMemory(std::string path);
  void replay_commit(const std::string &core) override;
  void replay_drop(const std::string &core) override;
  // backend oodb: path is the database folder. writer: this process is the store's ONE writer (the manager): it
  // claims the database's writer.lock for its life (a second writer is refused; add() then fails with the reason)
  // and replays a journal a crash left. A reader (writer false) never writes.
  TradeMemory(std::string path, MemoryBackend backend, bool writer);
  // Appends a record (no-op when its id is stored). false with why when the store cannot be written.
  bool add(const TradeRecord &r, std::string *why = nullptr);
  bool has(const std::string &id) const { return ids_.count(id) > 0; }
  // Records matching q on every key, closed on a trading day in [day - lookback_days, day) (calendar days). Only
  // records of q's kind (a hold or a day trade) and, for day trades, q's side are matched.
  MemoryStats lookup(const TradeRecord &q, const std::vector<std::string> &keys, const cal::Date &day, int lookback_days) const;
  const std::vector<TradeRecord> &records() const { return recs_; }
  const std::string &path() const { return path_; }
  MemoryBackend backend() const { return backend_; }
  // "" when the store loaded; else why (damage found by the reader, a refused writer claim): with damage the store
  // holds no records (a lookup says not_enough, the entry goes ahead; AGENTS.md rule 11) until it is repaired
  const std::string &error() const { return error_; }
  void reload();
  size_t held() const { return held_.size(); }   // records held back for a replaying core
  size_t duplicates() const { return dups_; }    // second closes of a stored trade, ignored

private:
  bool store(const TradeRecord &r, std::string *why);
  std::vector<TradeRecord> held_;
  size_t dups_ = 0;
  std::string path_;
  MemoryBackend backend_ = MemoryBackend::Jsonl;
  bool writer_ = true;
  std::string error_;
  std::shared_ptr<WriterClaim> claim_;
  std::vector<TradeRecord> recs_;
  std::set<std::string> ids_;
};

// The store the manager uses: store.json's backend under prod_data (notes: the backend, a refused store.json, a load error)
std::unique_ptr<TradeMemory> open_trade_memory(const std::string &prod_data, bool writer, std::vector<std::string> *notes = nullptr);

// osa memory export: the store as JSON lines in commit order (the OODB's stored bodies byte for byte; for jsonl the
// records as loaded). false with why on damage.
bool export_memory(const std::string &path, MemoryBackend b, std::string &text, std::string *why = nullptr);

// osa memory migrate: every record of a JSONL store into the OODB folder, idempotent by record id (a record stored
// already is counted, not written again). Refused while another process is the database's writer.
struct MigrateResult {
  bool ok = false;
  int read = 0, bad = 0, added = 0, already = 0, repeated = 0;
  std::string error;
  J to_json() const;
};
MigrateResult migrate_memory(const std::string &jsonl_path, const std::string &oodb_dir);

// Seed the store from the old OSA's ledgers (read only): <osa_data>/cores/<core>/trading/webull/virtual/<day>.jsonl and (no-feeds-ok: a folder name)
// the production root <osa_data>/trading/webull/paper/<day>.jsonl (core "production"). Round trips are rebuilt from (no-feeds-ok: a folder name)
// "placed" + FILLED "status" events (FIFO per symbol per day); setup from entry_mode reads, risk from entry_levels,
// news from news_entry, regime from market_regime. Returns the number of records added.
struct SeedResult {
  int files = 0, trades = 0, added = 0;
  std::vector<std::string> notes;
};
// The round trips of one the old OSA ledger day file (read only), rebuilt by FIFO per symbol: a long file (BUY opens,
// SELL closes) or a short file <day>_short.jsonl (SHORT opens, BUY covers; pnl = sale proceeds - cover cost). The
// seed and the report's the old OSA baseline (cpp/src/report) share it.
std::vector<TradeRecord> old_osa_round_trips(const std::string &file, const std::string &core, const std::string &model,
                                              const std::string &day);
// cores: the old OSA core names (the folders under <osa_data>/cores; "production" or its osa_prod name "public" = the main
// root's paper ledgers) and osa_prod hold core names (below); empty = every one. A core's long day files <day>.jsonl and its
// short day files <day>_short.jsonl (short_bias) are both read.
SeedResult seed_from_old_osa(TradeMemory &mem, const std::string &osa_data, const std::vector<std::string> &cores = {});

// The hold cores' closed positions from the old OSA's hold books (read only): the "closed" list of
// <root>/trading/webull/virtual/hold_<m>/book.json (no-feeds-ok: a folder name), m = tam | fam, root = <osa_data> for the main book (osa_prod core
// <m>_public) or <osa_data>/cores/hold/<m>/<X> for a dev core (osa_prod core <m>_X). The plan's rating (TAM BUY | PULLBACK,
// FAM BUY | ACCUMULATE: the record's setup) and score come from that root's plan book
// screeners/<m>/reports/<m>_plans.json when it still has the plan ("unknown" otherwise). regime: the market regime
// of a day (the day of the first buy), or nullptr for "unknown".
// cores: osa_prod hold core names (tam_public, fam_private, ...); empty = every hold book found.
using RegimeOfDay = std::function<std::string(const std::string &day)>;
std::vector<TradeRecord> old_osa_closed_holds(const std::string &book_json, const std::string &plans_json, const std::string &core,
                                               const std::string &model, const RegimeOfDay &regime = nullptr);
SeedResult seed_holds_from_old_osa(TradeMemory &mem, const std::string &osa_data, const std::vector<std::string> &cores = {},
                                    const RegimeOfDay &regime = nullptr);

// The report: what enforce would have saved or cost over the stored days. For each core folder under
// <prod_data>/cores, each day's decisions.jsonl "memory" records with a poor verdict are matched to that day's closed
// trades of the same symbol (in trades.jsonl): skip saves -pnl, half_size saves -pnl/2. A hold core's lookups are in
// <core>/hold/decisions.jsonl (one per adopted plan): a poor one is matched to the closed hold of the same plan id,
// whatever day it closed (shadow only: what a skip would have saved).
J memory_report(const std::string &prod_data, const TradeMemory &mem);

}  // namespace osa

#endif
