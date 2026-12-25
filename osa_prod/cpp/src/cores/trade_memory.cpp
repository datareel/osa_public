// SPDX-License-Identifier: GPL-3.0-or-later
#include "trade_memory.h"

#include <algorithm>
#include <cmath>
#include <deque>
#include <filesystem>
#include <iostream>
#include <mutex>
#include <set>

namespace fs = std::filesystem;

namespace osa {

namespace {
std::string lower_ascii(std::string s) {
  for(char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
}  // namespace

// ---------------- buckets ----------------

std::string entry_bucket(Ts t) {
  cal::EtTime e = cal::to_et(t);
  int m = e.minute;
  if(m < 570) return "pre";
  if(m < 600) return "open";
  if(m < 690) return "am";
  if(m < 840 && m < cal::close_minute(e.date)) return "mid";
  if(m < cal::close_minute(e.date)) return "pm";   // A276: the close (13:00 on a half day)
  return "post";
}

std::string price_band(double p) {
  if(!std::isfinite(p) || p <= 0) return "unknown";
  if(p < 2) return "u2";
  if(p < 5) return "2_5";
  if(p < 10) return "5_10";
  if(p < 20) return "10_20";
  if(p < 50) return "20_50";
  return "50up";
}

std::string gap_bucket(double c) {
  if(!std::isfinite(c)) return "unknown";
  double pct = c * 100;
  if(pct < 0) return "down";
  if(pct < 10) return "0_10";
  if(pct < 25) return "10_25";
  if(pct < 50) return "25_50";
  if(pct < 100) return "50_100";
  return "100up";
}

std::string rvol_bucket(double r) {
  if(!std::isfinite(r) || r < 0) return "unknown";
  if(r < 2) return "u2";
  if(r < 5) return "2_5";
  if(r < 20) return "5_20";
  return "20up";
}

std::string news_flag(double catalyst) {
  if(!std::isfinite(catalyst)) return "unknown";
  return catalyst > 0 ? "yes" : "no";
}

std::string score_band(double s) {
  if(!std::isfinite(s) || s <= 0) return "unknown";
  if(s < 50) return "u50";
  if(s < 60) return "50_60";
  if(s < 70) return "60_70";
  if(s < 80) return "70_80";
  if(s < 90) return "80_90";
  return "90up";
}

// ---------------- records ----------------

std::string TradeRecord::id() const {
  // One trade, one id: the entry time, not the close (12/23: a restart's replay closed CLRO again at another minute
  // and the store kept both). The close time only when the entry time is unknown. A short adds "short"; a hold record
  // adds its plan id (two plans of one symbol may close on the same evening step).
  if(entered <= 0) return legacy_id();
  return core + "|" + day + "|" + symbol + "|e" + std::to_string(entered) + (side == "short" ? "|short" : "") +
         (plan_id.empty() ? "" : "|" + plan_id);
}

std::string TradeRecord::legacy_id() const {
  return core + "|" + day + "|" + symbol + "|" + std::to_string(closed) + (plan_id.empty() ? "" : "|" + plan_id);
}

std::string TradeRecord::key(const std::string &k) const {
  if(k == "core") return core;
  if(k == "model") return model;
  if(k == "setup") return setup.empty() ? "unknown" : setup;
  if(k == "entry_bucket") return entry_bucket;
  if(k == "price_band") return price_band;
  if(k == "gap_bucket") return gap_bucket;
  if(k == "rvol_bucket") return rvol_bucket;
  if(k == "news") return news;
  if(k == "regime") return regime;
  if(k == "options_lean") return options_lean;
  if(k == "score_band") return score_band;
  return "";
}

J TradeRecord::to_json() const {
  J j{{"id", id()},           {"core", core},         {"model", model},
           {"day", day},           {"symbol", symbol},     {"setup", setup.empty() ? "unknown" : setup},
           {"entry_bucket", entry_bucket}, {"price_band", price_band}, {"gap_bucket", gap_bucket},
           {"rvol_bucket", rvol_bucket},   {"news", news}, {"regime", regime},
           {"options_lean", options_lean},
           {"entered", entered},   {"closed", closed},     {"hold_min", hold_min},
           {"r_mult", std::round(r_mult * 1000) / 1000},   {"pnl", std::round(pnl * 100) / 100},
           {"source", source}};
  // added fields only where they say something, so a long day trade's line is the same as before they existed
  if(side == "short") j["side"] = side;
  if(is_hold()) {
    j["plan_id"] = plan_id;
    j["hold_days"] = hold_days;
    j["score_band"] = score_band;
    j["entry_day"] = entry_day;
    j["exit_reason"] = exit_reason;
  }
  return j;
}

bool TradeRecord::from_json(const J &j, TradeRecord &r) {
  if(!j.is_object() || !j.contains("core") || !j.contains("day") || !j.contains("symbol") || !j.contains("closed")) return false;
  try {
    r.core = j.value("core", "");
    r.model = j.value("model", "");
    r.day = j.value("day", "");
    r.symbol = j.value("symbol", "");
    r.setup = j.value("setup", "unknown");
    r.entry_bucket = j.value("entry_bucket", "unknown");
    r.price_band = j.value("price_band", "unknown");
    r.gap_bucket = j.value("gap_bucket", "unknown");
    r.rvol_bucket = j.value("rvol_bucket", "unknown");
    r.news = j.value("news", "unknown");
    r.regime = j.value("regime", "unknown");
    r.options_lean = j.value("options_lean", "unknown");
    r.entered = j.value("entered", static_cast<Ts>(0));
    r.closed = j.value("closed", static_cast<Ts>(0));
    r.hold_min = j.value("hold_min", 0);
    r.r_mult = j.value("r_mult", 0.0);
    r.pnl = j.value("pnl", 0.0);
    r.source = renamed_source(j.value("source", "osa"));
    r.side = j.value("side", "long");
    r.plan_id = j.value("plan_id", "");
    r.hold_days = j.value("hold_days", -1);
    r.score_band = j.value("score_band", "unknown");
    r.entry_day = j.value("entry_day", "unknown");
    r.exit_reason = j.value("exit_reason", "unknown");
  } catch(...) {
    return false;
  }
  cal::Date d;
  return cal::parse_date(r.day, d);
}

bool carried_record(const J &record, const std::string &from_day, TradeRecord &r, std::string *why) {
  if(TradeRecord::from_json(record, r)) return true;
  if(record.is_object()) {
    cal::Date d;
    J fixed = record;
    if(!(fixed.contains("day") && fixed["day"].is_string() && cal::parse_date(fixed["day"].get<std::string>(), d))) {
      fixed["day"] = from_day;
      if(TradeRecord::from_json(fixed, r)) return true;
    }
  }
  if(why) {
    if(!record.is_object()) *why = "the carried trade record is missing";
    else *why = "the carried trade record cannot be read (core, day, symbol or closed missing or bad; carried from '" + from_day + "')";
  }
  return false;
}

TradeRecord entry_features(const std::string &core, const std::string &model, const PlanRow &row, Ts now,
                           const std::string &regime) {
  TradeRecord q;
  q.core = core;
  q.model = model;
  q.symbol = row.symbol;
  // A437: the one-entry lists have no Entry_Style: the entry state the list gave the row ("entry still ok", "chasing",
  // "missed"), so a new record says how the stock stood at the entry
  q.setup = !row.entry_style.empty() ? row.entry_style : !row.entry_state.empty() ? lower_ascii(row.entry_state) : "unknown";
  // A471: the short list gives neither: its direction ("short bearish", "short mixed")
  if(q.setup == "unknown" && row.side == Dir::Short && !row.direction.empty()) q.setup = "short " + lower_ascii(row.direction);
  q.entry_bucket = entry_bucket(now);
  q.price_band = price_band(dollars(row.buy));
  q.gap_bucket = gap_bucket(row.change);
  q.rvol_bucket = rvol_bucket(row.rvol);
  q.news = news_flag(row.catalyst);
  q.regime = regime;
  q.entered = now;
  return q;
}

J MemoryStats::to_json() const {
  return J{{"matches", n}, {"wins", wins}, {"win_rate", std::round(win_rate * 1000) / 1000},
           {"avg_r", std::round(avg_r * 1000) / 1000}, {"pnl", std::round(pnl * 100) / 100}};
}

MemoryVerdict memory_verdict(const MemorySettings &m, const MemoryStats &s) {
  MemoryVerdict v;
  if(!m.enabled) {
    v.verdict = "off";
    v.action = "none";
    return v;
  }
  if(s.n < m.min_samples) {
    v.verdict = "not_enough";
    v.action = "none";
    return v;
  }
  bool poor = s.win_rate < m.min_win_rate || s.avg_r < m.min_avg_r;
  v.verdict = poor ? "poor" : "ok";
  v.action = poor ? (m.action == MemoryAction::Skip ? "skip" : "half_size") : "none";
  v.applied = poor && m.mode == MemoryMode::Enforce;
  return v;
}

// ---------------- the store ----------------

const char *memory_backend_name(MemoryBackend b) { return b == MemoryBackend::Oodb ? "oodb" : "jsonl"; }

bool parse_memory_backend(const std::string &s, MemoryBackend &b) {
  if(s == "jsonl") b = MemoryBackend::Jsonl;
  else if(s == "oodb") b = MemoryBackend::Oodb;
  else return false;
  return true;
}

bool load_memory_backend(const std::string &prod_data, MemoryBackend &b, std::string *why) {
  b = MemoryBackend::Jsonl;
  std::string p = (fs::path(prod_data) / "memory" / "store.json").string();
  if(!fs::exists(p)) return true;
  J j;
  std::string w;
  auto bad = [&](const std::string &m) {
    if(why) *why = p + ": " + m + " (the store stays jsonl)";
    return false;
  };
  if(!read_json(p, j, &w)) return bad(w);
  if(!j.is_object()) return bad("not a JSON object");
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "backend" && it.key() != "description") return bad("unknown key \"" + it.key() + "\"");
  if(!j.contains("backend") || !j["backend"].is_string()) return bad("\"backend\" must be \"jsonl\" or \"oodb\"");
  MemoryBackend got;
  if(!parse_memory_backend(j["backend"].get<std::string>(), got)) return bad("\"backend\" must be \"jsonl\" or \"oodb\"");
  b = got;
  return true;
}

std::string trade_memory_path(const std::string &prod_data, MemoryBackend b) {
  return (fs::path(prod_data) / "memory" / (b == MemoryBackend::Oodb ? "trades.oodb" : "trades.jsonl")).string();
}

namespace {
std::mutex &replay_mu() { static std::mutex m; return m; }
std::set<std::string> &replay_held_cores() { static std::set<std::string> s; return s; }
std::set<ReplayHeldStore *> &replay_stores() { static std::set<ReplayHeldStore *> s; return s; }
std::set<ReplayHeldStore *> end_hold(const std::string &core) {
  std::lock_guard<std::mutex> g(replay_mu());
  replay_held_cores().erase(core);
  return replay_stores();
}
}  // namespace

ReplayHeldStore::ReplayHeldStore() { std::lock_guard<std::mutex> g(replay_mu()); replay_stores().insert(this); }
ReplayHeldStore::~ReplayHeldStore() { std::lock_guard<std::mutex> g(replay_mu()); replay_stores().erase(this); }

void hold_replay_records(const std::string &core) {
  std::lock_guard<std::mutex> g(replay_mu());
  replay_held_cores().insert(core);
}
bool replay_records_held(const std::string &core) {
  std::lock_guard<std::mutex> g(replay_mu());
  return replay_held_cores().count(core) > 0;
}
void commit_replay_records(const std::string &core) { for(ReplayHeldStore *m : end_hold(core)) m->replay_commit(core); }
void drop_replay_records(const std::string &core) { for(ReplayHeldStore *m : end_hold(core)) m->replay_drop(core); }

void TradeMemory::replay_commit(const std::string &core) {
  std::vector<TradeRecord> keep;
  for(TradeRecord &r : held_) {
    if(r.core != core) { keep.push_back(std::move(r)); continue; }
    std::string why;
    if(!store(r, &why)) std::cerr << "trade_memory: " << r.id() << ": not stored after the replay: " << why << "\n";
  }
  held_ = std::move(keep);
}

void TradeMemory::replay_drop(const std::string &core) {
  std::set<std::string> gone;
  std::vector<TradeRecord> keep;
  for(TradeRecord &r : held_) {
    if(r.core == core) gone.insert(r.id());
    else keep.push_back(std::move(r));
  }
  held_ = std::move(keep);
  if(gone.empty()) return;
  for(const std::string &id : gone) ids_.erase(id);
  recs_.erase(std::remove_if(recs_.begin(), recs_.end(), [&](const TradeRecord &r) { return gone.count(r.id()) > 0; }), recs_.end());
}

TradeMemory::TradeMemory(std::string path) : path_(std::move(path)) { reload(); }

TradeMemory::TradeMemory(std::string path, MemoryBackend backend, bool writer)
    : path_(std::move(path)), backend_(backend), writer_(writer) {
  if(backend_ == MemoryBackend::Oodb && writer_) {
    claim_ = std::make_shared<WriterClaim>();
    std::string why;
    if(!claim_->claim(path_, &why)) {
      claim_.reset();
      writer_ = false;
      error_ = "read-only: " + why;
    } else if(!RecordDb(path_).recover(&why)) {
      error_ = why;
    }
  }
  reload();
}

void TradeMemory::reload() {
  recs_.clear();
  ids_.clear();
  if(backend_ == MemoryBackend::Jsonl) {
    for(const J &j : read_jsonl(path_)) {
      TradeRecord r;
      if(!TradeRecord::from_json(j, r)) continue;
      if(!ids_.insert(r.id()).second) continue;
      recs_.push_back(r);
    }
    return;
  }
  std::vector<DbRecord> all;
  std::string why;
  if(!RecordDb(path_).read_all(all, &why)) {
    // a damaged store gives no records (never a partial set that could mislead a verdict) until it is repaired
    error_ = why;
    return;
  }
  if(error_.rfind("read-only: ", 0) != 0) error_.clear();
  for(const DbRecord &d : all) {
    J j = J::parse(d.body, nullptr, false);
    TradeRecord r;
    if(j.is_discarded() || !TradeRecord::from_json(j, r)) continue;
    if(!ids_.insert(r.id()).second) continue;
    recs_.push_back(r);
  }
}

bool TradeMemory::add(const TradeRecord &r, std::string *why) {
  if(ids_.count(r.id())) {   // the trade is stored: a second close of it (a replay's) changes nothing
    dups_++;
    std::cerr << "trade_memory: " << r.id() << ": duplicate close ignored (closed " << r.closed << ")\n";
    return true;
  }
  if(replay_records_held(r.core)) {   // its core is replaying a restart: held until the replay stands or is dropped
    ids_.insert(r.id());
    recs_.push_back(r);
    held_.push_back(r);
    return true;
  }
  if(!store(r, why)) return false;
  ids_.insert(r.id());
  recs_.push_back(r);
  return true;
}

bool TradeMemory::store(const TradeRecord &r, std::string *why) {
  if(backend_ == MemoryBackend::Oodb) {
    if(!writer_) {
      if(why) *why = "the store is open read-only here" + (error_.empty() ? std::string() : ": " + error_);
      return false;
    }
    if(RecordDb(path_).put(r.id(), r.to_json().dump(), why) == RecordDb::Put::Failed) return false;
  } else {
    std::error_code ec;
    fs::create_directories(fs::path(path_).parent_path(), ec);
    if(!append_jsonl(path_, r.to_json(), why)) return false;
  }
  return true;
}

std::unique_ptr<TradeMemory> open_trade_memory(const std::string &prod_data, bool writer, std::vector<std::string> *notes) {
  MemoryBackend b;
  std::string why;
  if(!load_memory_backend(prod_data, b, &why) && notes) notes->push_back("trade_memory: " + why);
  auto m = std::make_unique<TradeMemory>(trade_memory_path(prod_data, b), b, writer);
  if(notes) {
    if(b == MemoryBackend::Oodb)   // the jsonl default adds no note: nothing changes for a manager that keeps it
      notes->push_back(std::string("trade_memory: ") + memory_backend_name(b) + " store, " + std::to_string(m->records().size()) + " records");
    if(!m->error().empty()) notes->push_back("trade_memory: " + m->error());
  }
  return m;
}

bool export_memory(const std::string &path, MemoryBackend b, std::string &text, std::string *why) {
  text.clear();
  if(b == MemoryBackend::Jsonl) {
    TradeMemory m(path);
    for(const TradeRecord &r : m.records()) text += r.to_json().dump() + "\n";
    return true;
  }
  std::vector<DbRecord> all;
  if(!RecordDb(path).read_all(all, why)) return false;
  for(const DbRecord &d : all) text += d.body + "\n";
  return true;
}

J MigrateResult::to_json() const {
  return J{{"ok", ok}, {"read", read}, {"bad_lines", bad}, {"added", added}, {"already_stored", already},
           {"repeated_ids", repeated}, {"error", error}};
}

MigrateResult migrate_memory(const std::string &jsonl_path, const std::string &oodb_dir) {
  MigrateResult m;
  WriterClaim claim;
  if(!claim.claim(oodb_dir, &m.error)) return m;
  RecordDb db(oodb_dir);
  if(!db.recover(&m.error)) return m;
  std::set<std::string> seen;
  for(const J &j : read_jsonl(jsonl_path, &m.bad)) {
    TradeRecord r;
    if(!TradeRecord::from_json(j, r)) {
      m.bad++;
      continue;
    }
    m.read++;
    if(!seen.insert(r.id()).second) {
      m.repeated++;
      continue;
    }
    std::string why;
    RecordDb::Put p = db.put(r.id(), r.to_json().dump(), &why);
    if(p == RecordDb::Put::Failed) {
      m.error = r.id() + ": " + why;
      return m;
    }
    (p == RecordDb::Put::Added ? m.added : m.already)++;
  }
  m.ok = true;
  return m;
}

MemoryStats TradeMemory::lookup(const TradeRecord &q, const std::vector<std::string> &keys, const cal::Date &day,
                                int lookback_days) const {
  MemoryStats s;
  std::string today = cal::iso(day);
  std::string first = cal::iso(cal::civil_from_days(cal::days_from_civil(day) - lookback_days));
  double rsum = 0;
  for(const TradeRecord &r : recs_) {
    if(r.day >= today || r.day < first) continue;   // earlier trading days only: never today or later
    if(r.is_hold() != q.is_hold() || (!q.is_hold() && r.side != q.side)) continue;   // holds with holds, a side with its side
    bool match = true;
    for(const std::string &k : keys)
      if(r.key(k) != q.key(k)) {
        match = false;
        break;
      }
    if(!match) continue;
    s.n++;
    if(r.pnl > 0) s.wins++;
    rsum += r.r_mult;
    s.pnl += r.pnl;
  }
  if(s.n) {
    s.win_rate = static_cast<double>(s.wins) / s.n;
    s.avg_r = rsum / s.n;
  }
  return s;
}

// ---------------- the old OSA seed ----------------

namespace {

struct Lot {
  Qty qty;
  double price;
  Ts t;
};

struct Open {
  std::deque<Lot> lots;
  Qty bought = 0;
  double cost = 0, proceeds = 0;
  Ts first = 0;
  double risk = NAN;   // buy - stop per share, from entry_levels
  std::string setup;
};

Ts et_ts(const std::string &iso_et) {
  // "YYYY-MM-DDTHH:MM:SS" US Eastern
  cal::Date d;
  if(iso_et.size() < 19 || !cal::parse_date(iso_et.substr(0, 10), d)) return 0;
  int hh = std::atoi(iso_et.substr(11, 2).c_str()), mm = std::atoi(iso_et.substr(14, 2).c_str()),
      ss = std::atoi(iso_et.substr(17, 2).c_str());
  return cal::from_et(d, hh * 60 + mm) + ss;
}

}  // namespace

std::vector<TradeRecord> old_osa_round_trips(const std::string &file, const std::string &core, const std::string &model,
                                              const std::string &day) {
  std::vector<TradeRecord> out;
  std::map<std::string, std::string> order_side, order_sym;   // client_order_id -> BUY/SELL/SHORT, ticker
  std::map<std::string, Open> open;
  std::map<std::string, Open> shorts;   // a _short.jsonl ledger: SHORT opens, BUY covers
  std::map<std::string, J> levels;
  std::map<std::string, std::string> setup;
  std::set<std::string> news;
  std::string regime = "unknown";
  auto record = [&](const std::string &sym, const Open &o, Ts t, double pnl, double avg, bool short_side) {
    TradeRecord r;
    r.side = short_side ? "short" : "long";
    r.core = core;
    r.model = model;
    r.day = day;
    r.symbol = sym;
    r.setup = o.setup.empty() ? "unknown" : o.setup;
    r.entry_bucket = entry_bucket(o.first);
    r.price_band = price_band(avg);
    r.gap_bucket = "unknown";
    r.rvol_bucket = "unknown";
    r.news = news.count(sym) ? "yes" : "no";
    r.regime = regime;
    r.entered = o.first;
    r.closed = t;
    r.hold_min = static_cast<int>((t - o.first) / 60);
    r.pnl = pnl;
    r.r_mult = std::isfinite(o.risk) && o.risk > 0 ? r.pnl / (o.risk * static_cast<double>(o.bought)) : 0;
    r.source = "old_osa";
    out.push_back(r);
  };
  for(const J &e : read_jsonl(file)) {
    std::string ev = e.value("event", "");
    if(ev == "market_regime") regime = e.value("state", "unknown");
    else if(ev == "entry_levels" && e.contains("levels")) levels[e.value("ticker", "")] = e["levels"];
    else if(ev == "entry_mode" && e.contains("reads") && e["reads"].is_object())
      setup[e.value("ticker", "")] = e["reads"].value("Entry_Style", "unknown");
    else if(ev == "news_entry") news.insert(e.value("ticker", ""));
    else if(ev == "placed" && e.contains("intent") && e["intent"].is_object()) {
      const J &in = e["intent"];
      order_side[in.value("client_order_id", "")] = in.value("side", "");
      order_sym[in.value("client_order_id", "")] = in.value("ticker", "");
    } else if(ev == "status" && e.value("status", "") == "FILLED") {
      std::string id = e.value("client_order_id", "");
      std::string sym = e.value("ticker", order_sym.count(id) ? order_sym[id] : "");
      std::string side = order_side.count(id) ? order_side[id] : "";
      double q = e.value("filled_qty", 0.0), p = e.value("filled_price", 0.0);
      Ts t = et_ts(e.value("time", ""));
      if(sym.empty() || side.empty() || q <= 0 || p <= 0) continue;
      auto sh = shorts.find(sym);
      if(side == "SHORT" || (side == "BUY" && sh != shorts.end() && !sh->second.lots.empty())) {
        // the short side: proceeds from the short sales, cost of the covers (FIFO lots), flat = one round trip
        Open &o = shorts[sym];
        if(side == "SHORT") {
          if(o.lots.empty() && o.bought == 0) {
            o.first = t;
            o.setup = setup.count(sym) ? setup[sym] : "unknown";
          }
          o.lots.push_back(Lot{static_cast<Qty>(q), p, t});
          o.bought += static_cast<Qty>(q);
          o.proceeds += q * p;
        } else {
          Qty left = static_cast<Qty>(q);
          o.cost += q * p;
          while(left > 0 && !o.lots.empty()) {
            Lot &l = o.lots.front();
            Qty take = std::min(left, l.qty);
            l.qty -= take;
            left -= take;
            if(l.qty == 0) o.lots.pop_front();
          }
          if(o.lots.empty() && o.bought > 0) {
            record(sym, o, t, o.proceeds - o.cost, o.proceeds / static_cast<double>(o.bought), true);
            o = Open();
          }
        }
        continue;
      }
      Open &o = open[sym];
      if(side == "BUY") {
        if(o.lots.empty() && o.bought == 0) {
          o.first = t;
          auto lv = levels.find(sym);
          if(lv != levels.end() && lv->second.is_object()) {
            double b = lv->second.value("Buy_Start", 0.0), s = lv->second.value("Stop_Exit", 0.0);
            if(b > 0 && s > 0 && b > s) o.risk = b - s;
          }
          o.setup = setup.count(sym) ? setup[sym] : "unknown";
        }
        o.lots.push_back(Lot{static_cast<Qty>(q), p, t});
        o.bought += static_cast<Qty>(q);
        o.cost += q * p;
      } else if(side == "SELL") {
        Qty left = static_cast<Qty>(q);
        o.proceeds += q * p;
        while(left > 0 && !o.lots.empty()) {
          Lot &l = o.lots.front();
          Qty take = std::min(left, l.qty);
          l.qty -= take;
          left -= take;
          if(l.qty == 0) o.lots.pop_front();
        }
        if(o.lots.empty() && o.bought > 0) {   // flat: one round trip
          record(sym, o, t, o.proceeds - o.cost, o.cost / static_cast<double>(o.bought), false);
          o = Open();
        }
      }
    }
  }
  return out;
}

namespace {

int seed_file(TradeMemory &mem, const std::string &file, const std::string &core, const std::string &model,
              const std::string &day, SeedResult &res) {
  int added = 0;
  for(const TradeRecord &r : old_osa_round_trips(file, core, model, day)) {
    res.trades++;
    std::size_t before = mem.records().size();
    if(mem.add(r) && mem.records().size() > before) added++;
  }
  return added;
}

// <day>.jsonl (the long ledger) or <day>_short.jsonl (the short trader's own ledger, short_bias)
bool is_day_file(const fs::path &p, std::string &day) {
  std::string n = p.filename().string();
  if(p.extension() != ".jsonl" || (n.size() != 16 && !(n.size() == 22 && n.compare(10, 6, "_short") == 0))) return false;
  day = n.substr(0, 10);
  cal::Date d;
  return cal::parse_date(day, d);
}

}  // namespace

SeedResult seed_from_old_osa(TradeMemory &mem, const std::string &osa_data, const std::vector<std::string> &cores) {
  SeedResult res;
  std::vector<std::pair<std::string, fs::path>> dirs;   // core -> ledger folder
  std::error_code ec;
  fs::path root = fs::path(osa_data) / "cores";
  if(cores.empty() || std::find(cores.begin(), cores.end(), "production") != cores.end() ||
     std::find(cores.begin(), cores.end(), "public") != cores.end())   // osa_prod's name for the production core
    dirs.push_back({"production", fs::path(osa_data) / "trading/webull/paper"});  // no-feeds-ok: the old OSA ledger folder (a file read, not an API)
  for(auto it = fs::directory_iterator(root, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    if(!it->is_directory()) continue;
    std::string c = it->path().filename().string();
    if(!cores.empty() && std::find(cores.begin(), cores.end(), c) == cores.end()) continue;
    fs::path led = it->path() / "trading/webull/virtual";  // no-feeds-ok: the old OSA ledger folder (a file read, not an API)
    if(fs::is_directory(led)) dirs.push_back({c, led});
  }
  std::sort(dirs.begin(), dirs.end());
  for(const auto &d : dirs) {
    std::vector<std::pair<std::string, fs::path>> files;
    for(auto it = fs::directory_iterator(d.second, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
      std::string day;
      if(it->is_regular_file() && is_day_file(it->path(), day)) files.push_back({day, it->path()});
    }
    std::sort(files.begin(), files.end());
    std::string model = d.first.find("ai") != std::string::npos ? "ai_trader" : "sip_rules";
    for(const auto &f : files) {
      res.files++;
      res.added += seed_file(mem, f.second.string(), d.first, model, f.first, res);
    }
  }
  res.notes.push_back(std::to_string(dirs.size()) + " ledgers, " + std::to_string(res.files) + " day files, " +
                      std::to_string(res.trades) + " round trips, " + std::to_string(res.added) + " new records");
  return res;
}

// ---------------- the old OSA hold seed ----------------

namespace {

double jnum(const J &j, const char *k, double dflt = 0) {
  if(!j.is_object() || !j.contains(k)) return dflt;
  const J &v = j[k];
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) {
    char *end = nullptr;
    double d = std::strtod(v.get<std::string>().c_str(), &end);
    if(end && *end == 0) return d;
  }
  return dflt;
}

std::string jstr(const J &j, const char *k) { return j.is_object() && j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : ""; }

}  // namespace

std::vector<TradeRecord> old_osa_closed_holds(const std::string &book_json, const std::string &plans_json, const std::string &core,
                                               const std::string &model, const RegimeOfDay &regime) {
  std::vector<TradeRecord> out;
  J book, plans;
  if(!read_json(book_json, book) || !book.is_object() || !book.contains("closed") || !book["closed"].is_array()) return out;
  std::map<std::string, std::pair<std::string, double>> plan_info;   // plan id -> (rating, score)
  if(read_json(plans_json, plans) && plans.is_object()) {
    auto take = [&](const J &p) {
      if(p.is_object() && !jstr(p, "id").empty()) plan_info[jstr(p, "id")] = {jstr(p, "rating"), jnum(p, "score")};
    };
    if(plans.contains("active") && plans["active"].is_object())
      for(auto it = plans["active"].begin(); it != plans["active"].end(); ++it) take(it.value());
    if(plans.contains("closed") && plans["closed"].is_array())
      for(const J &p : plans["closed"]) take(p);
  }
  for(const J &c : book["closed"]) {
    if(!c.is_object()) continue;
    std::string pid = jstr(c, "plan_id"), sym = jstr(c, "ticker"), entered = jstr(c, "entered"), closed = jstr(c, "closed");
    double invested = jnum(c, "bought_value");
    if(pid.empty() || sym.empty() || invested <= 0 || entered.size() < 10 || closed.size() < 10) continue;   // never bought
    double bought = 0;
    if(c.contains("orders") && c["orders"].is_object())
      for(auto it = c["orders"].begin(); it != c["orders"].end(); ++it)
        if(jstr(it.value(), "side") == "BUY") bought += jnum(it.value(), "filled_qty");
    TradeRecord r;
    r.core = core;
    r.model = model;
    r.symbol = sym;
    r.plan_id = pid;
    r.day = closed.substr(0, 10);
    r.entry_day = entered.substr(0, 10);
    auto pi = plan_info.find(pid);
    r.setup = pi != plan_info.end() && !pi->second.first.empty() ? lower_ascii(pi->second.first) : "unknown";
    r.score_band = pi != plan_info.end() ? score_band(pi->second.second) : "unknown";
    r.entry_bucket = "open";
    double avg = bought > 0 ? invested / bought : NAN;
    r.price_band = price_band(avg);
    r.gap_bucket = r.rvol_bucket = r.news = "unknown";
    r.regime = regime ? regime(r.entry_day) : "unknown";
    if(r.regime.empty()) r.regime = "unknown";
    r.entered = et_ts(entered);
    r.closed = et_ts(closed);
    r.hold_min = r.entered && r.closed > r.entered ? static_cast<int>((r.closed - r.entered) / 60) : 0;
    cal::Date ed, cd;
    if(cal::parse_date(r.entry_day, ed) && cal::parse_date(r.day, cd))
      r.hold_days = static_cast<int>(cal::days_from_civil(cd) - cal::days_from_civil(ed));
    r.pnl = jnum(c, "realized");
    double stop = jnum(c, "plan_stop");
    double risk = bought > 0 && stop > 0 && stop < avg ? invested - bought * stop : 0;
    r.r_mult = risk > 0 ? r.pnl / risk : 0;
    r.exit_reason = jstr(c, "close_reason").empty() ? "unknown" : jstr(c, "close_reason");
    r.source = "old_osa";
    cal::Date x;
    if(!cal::parse_date(r.day, x)) continue;
    out.push_back(r);
  }
  return out;
}

SeedResult seed_holds_from_old_osa(TradeMemory &mem, const std::string &osa_data, const std::vector<std::string> &cores,
                                    const RegimeOfDay &regime) {
  SeedResult res;
  struct Src {
    std::string core, model, root, m;
  };
  std::vector<Src> srcs;
  std::error_code ec;
  for(const std::string m : {"tam", "fam"}) {
    std::string model = m + "_rules";
    srcs.push_back({m + "_public", model, osa_data, m});
    for(auto it = fs::directory_iterator(fs::path(osa_data) / "cores/hold" / m, ec); !ec && it != fs::directory_iterator(); it.increment(ec))
      if(it->is_directory()) srcs.push_back({m + "_" + it->path().filename().string(), model, it->path().string(), m});
  }
  std::sort(srcs.begin(), srcs.end(), [](const Src &a, const Src &b) { return a.core < b.core; });
  int books = 0;
  for(const Src &s : srcs) {
    if(!cores.empty() && std::find(cores.begin(), cores.end(), s.core) == cores.end()) continue;
    fs::path book = fs::path(s.root) / "trading/webull/virtual" / ("hold_" + s.m) / "book.json";  // no-feeds-ok: the old OSA hold book (a file read, not an API)
    if(!fs::is_regular_file(book)) continue;
    books++;
    res.files++;
    std::string plans = (fs::path(s.root) / "screeners" / s.m / "reports" / (s.m + "_plans.json")).string();
    for(const TradeRecord &r : old_osa_closed_holds(book.string(), plans, s.core, s.model, regime)) {
      res.trades++;
      std::size_t before = mem.records().size();
      if(mem.add(r) && mem.records().size() > before) res.added++;
    }
  }
  res.notes.push_back(std::to_string(books) + " hold books, " + std::to_string(res.trades) + " closed holds, " +
                      std::to_string(res.added) + " new records");
  return res;
}

// ---------------- the report ----------------

J memory_report(const std::string &prod_data, const TradeMemory &mem) {
  // closed trades per core|day|symbol
  std::map<std::string, std::vector<const TradeRecord *>> closed;
  std::map<std::string, const TradeRecord *> holds;   // core|plan id -> its closed hold
  for(const TradeRecord &r : mem.records()) {
    if(r.source != "osa") continue;
    if(r.is_hold()) holds[r.core + "|" + r.plan_id] = &r;
    else closed[r.core + "|" + r.day + "|" + r.symbol].push_back(&r);
  }
  J cores = J::object();
  std::error_code ec;
  for(auto it = fs::directory_iterator(fs::path(prod_data) / "cores", ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    if(!it->is_directory()) continue;
    std::string core = it->path().filename().string();
    int lookups = 0, poor = 0, skipped = 0, halved = 0, traded_poor = 0;
    double saved = 0;
    J days = J::array();
    std::vector<fs::path> dd;
    for(auto d = fs::directory_iterator(it->path(), ec); !ec && d != fs::directory_iterator(); d.increment(ec)) {
      cal::Date x;
      if(d->is_directory() && cal::parse_date(d->path().filename().string(), x)) dd.push_back(d->path());
    }
    std::sort(dd.begin(), dd.end());
    for(const fs::path &d : dd) {
      std::string day = d.filename().string();
      double day_saved = 0;
      int day_poor = 0;
      std::set<std::string> seen;
      for(const J &r : read_jsonl((d / "decisions.jsonl").string())) {
        if(r.value("type", "") != "memory") continue;
        lookups++;
        if(r.value("verdict", "") != "poor") continue;
        std::string sym = r.value("symbol", "");
        if(!seen.insert(sym).second) continue;
        poor++;
        day_poor++;
        std::string act = r.value("action", "");
        if(act == "skip") skipped++;
        else halved++;
        auto c = closed.find(core + "|" + day + "|" + sym);
        if(c == closed.end()) continue;
        for(const TradeRecord *t : c->second) {
          traded_poor++;
          double s = act == "skip" ? -t->pnl : -t->pnl / 2;
          day_saved += s;
        }
      }
      if(day_poor) days.push_back(J{{"day", day}, {"poor", day_poor}, {"enforce_would_save", std::round(day_saved * 100) / 100}});
      saved += day_saved;
    }
    // a hold core: one lookup per adopted plan in hold/decisions.jsonl; a poor one is matched to that plan's closed
    // hold (whenever it closed; a plan still held counts as not closed yet)
    int hold_lookups = 0, still_open = 0;
    std::map<std::string, std::pair<int, double>> hold_days;   // lookup day -> (poor, saved)
    std::set<std::string> plans_seen;
    for(const J &r : read_jsonl((it->path() / "hold" / "decisions.jsonl").string())) {
      if(r.value("type", "") != "memory") continue;
      lookups++;
      hold_lookups++;
      std::string pid = r.value("plan_id", "");
      if(r.value("verdict", "") != "poor" || !plans_seen.insert(pid).second) continue;
      poor++;
      std::string act = r.value("action", "");
      if(act == "skip") skipped++;
      else halved++;
      auto &hd = hold_days[r.value("day", "")];
      hd.first++;
      auto h = holds.find(core + "|" + pid);
      if(h == holds.end()) {
        still_open++;
        continue;
      }
      traded_poor++;
      double sv = act == "skip" ? -h->second->pnl : -h->second->pnl / 2;
      hd.second += sv;
      saved += sv;
    }
    for(const auto &hd : hold_days)
      days.push_back(J{{"day", hd.first}, {"poor", hd.second.first}, {"enforce_would_save", std::round(hd.second.second * 100) / 100}});
    if(!lookups) continue;
    cores[core] = J{{"lookups", lookups}, {"poor", poor}, {"would_skip", skipped}, {"would_half", halved},
                    {"poor_that_traded", traded_poor}, {"enforce_would_save", std::round(saved * 100) / 100}, {"days", days}};
    if(hold_lookups) {
      cores[core]["kind"] = "hold";
      cores[core]["poor_still_held"] = still_open;
    }
  }
  return J{{"store", mem.path()}, {"records", mem.records().size()}, {"cores", cores},
           {"note", "enforce_would_save > 0: enforcing would have kept that much (skipped or halved losers); < 0: it would have cost that much"}};
}

}  // namespace osa
