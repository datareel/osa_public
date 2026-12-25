// SPDX-License-Identifier: GPL-3.0-or-later
#include "ai_memory.h"

#include "audit.h"

#include <algorithm>
#include <set>
#include <cmath>
#include <filesystem>
#include <iostream>
#include <limits>
#include <map>
#include <mutex>

namespace fs = std::filesystem;

namespace osa {

J MemoryVersion::to_json() const {
  return J{{"id", id}, {"day", day}, {"source", source}, {"saved", saved}, {"notes_bytes", notes_bytes},
           {"setups_bytes", setups_bytes}, {"note", note}};
}

bool MemoryVersion::from_json(const J &j, MemoryVersion &v) {
  if(!j.is_object() || !j.contains("id") || !j["id"].is_string()) return false;
  try {
    v.id = j["id"].get<std::string>();
    v.day = j.value("day", "");
    v.source = j.value("source", "");
    v.saved = j.value("saved", "");
    v.notes_bytes = j.value("notes_bytes", 0L);
    v.setups_bytes = j.value("setups_bytes", 0L);
    v.note = j.value("note", "");
  } catch(...) {
    return false;
  }
  return !v.id.empty();
}

MemoryCaps memory_caps(const AiSettings &ai) {
  MemoryCaps c;
  c.max_notes_bytes = static_cast<long>(ai.max_notes_kb) * 1024;
  c.max_setups_bytes = static_cast<long>(ai.max_setups_kb) * 1024;
  return c;
}

J AiMemory::read_context(int max_trades) const {
  std::string n = notes();
  J s = setups();
  long sb = s.is_null() ? 0 : static_cast<long>(s.dump(1).size());
  std::vector<TradeRecord> tr = trades();
  struct Agg {
    int n = 0, wins = 0;
    double pnl = 0, r = 0;
    int with_r = 0;
  };
  std::map<std::string, Agg> by;
  for(const TradeRecord &t : tr) {
    Agg &a = by[t.setup.empty() ? "unknown" : t.setup];
    a.n++;
    if(t.pnl > 0) a.wins++;
    a.pnl += t.pnl;
    if(t.r_mult != 0) {
      a.r += t.r_mult;
      a.with_r++;
    }
  }
  J bys = J::object();
  for(const auto &kv : by)
    bys[kv.first] = J{{"trades", kv.second.n}, {"wins", kv.second.wins}, {"pnl", std::round(kv.second.pnl * 100) / 100},
                      {"avg_r", kv.second.with_r ? std::round(kv.second.r / kv.second.with_r * 100) / 100 : 0.0}};
  J recent = J::array();
  size_t keep = max_trades > 0 ? std::min(tr.size(), static_cast<size_t>(max_trades)) : 0;
  size_t from = tr.size() - keep;
  for(size_t i = from; i < tr.size(); i++) recent.push_back(tr[i].to_json());
  J c{{"core", core()},
      {"version", current_version()},
      {"notes", n},
      {"setups", s},
      {"notes_bytes", static_cast<long>(n.size())},
      {"max_notes_bytes", caps().max_notes_bytes},
      {"setups_bytes", sb},
      {"max_setups_bytes", caps().max_setups_bytes},
      {"trades_total", static_cast<long>(tr.size())},
      {"by_setup", bys},
      {"recent_trades", recent}};
  if(!folder().empty()) {
    fs::path f(folder());
    c["folder"] = folder();
    c["files"] = J{{"notes", (f / "notes.md").string()}, {"setups", (f / "setups.json").string()},
                   {"trades", (f / "trades.jsonl").string()}, {"versions", (f / "versions.jsonl").string()}};
  }
  return c;
}

// ---------------- the files backend ----------------

FilesAiMemory::FilesAiMemory(std::string folder, std::string core, MemoryCaps caps, bool read_only)
    : dir_(std::move(folder)), core_(std::move(core)), caps_(caps), ro_(read_only),
      trades_((fs::path(dir_) / "trades.jsonl").string()) {
  if(!ro_) {
    std::error_code ec;
    fs::create_directories(dir_, ec);
  }
}

std::string FilesAiMemory::path(const std::string &rel) const { return (fs::path(dir_) / rel).string(); }

bool FilesAiMemory::add_trade(const TradeRecord &r, std::string *why) {
  if(ro_) {
    if(why) *why = "read-only memory (another core's)";
    return false;
  }
  if(r.core != core_) {
    if(why) *why = "a trade of core " + r.core + " is not this core's (" + core_ + ")";
    return false;
  }
  return trades_.add(r, why);
}

std::string FilesAiMemory::notes() const {
  std::string t;
  read_text(path("notes.md"), t);
  return t;
}

J FilesAiMemory::setups() const {
  J j;
  if(!read_json(path("setups.json"), j)) return J();
  return j;
}

std::string FilesAiMemory::current_version() const {
  J j;
  if(!read_json(path("current.json"), j) || !j.is_object()) return "";
  return j.value("version", "");
}

std::vector<MemoryVersion> FilesAiMemory::versions() const {
  std::vector<MemoryVersion> out;
  for(const J &j : read_jsonl(path("versions.jsonl"))) {
    MemoryVersion v;
    if(MemoryVersion::from_json(j, v)) out.push_back(v);
  }
  return out;
}

namespace {

bool all_blank(const std::string &s) {
  return std::all_of(s.begin(), s.end(), [](unsigned char c) { return std::isspace(c); });
}

// A new version's checks, the same on every backend: false with why when refused. st: the setups text as stored
// ("null\n" when there are none); has_setups: whether there are.
bool check_version(const MemoryCaps &caps, const std::string &day, const std::string &notes, const std::string &setups_text,
                   std::string &st, bool &has_setups, std::string *why) {
  auto refuse = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  cal::Date d;
  if(!cal::parse_date(day, d)) return refuse("bad day " + day);
  if(all_blank(notes)) return refuse("empty notes");
  if(static_cast<long>(notes.size()) > caps.max_notes_bytes)
    return refuse("notes are " + std::to_string(notes.size()) + " bytes, over max_notes_kb (" + std::to_string(caps.max_notes_bytes) +
                  " bytes): summarize them");
  try {
    (void)J(notes).dump();   // the notes travel in JSON (the context, the database): UTF-8 text only
  } catch(...) {
    return refuse("notes are not UTF-8 text");
  }
  J setups;
  has_setups = !all_blank(setups_text);
  if(has_setups) {
    if(static_cast<long>(setups_text.size()) > caps.max_setups_bytes)
      return refuse("setups.json is " + std::to_string(setups_text.size()) + " bytes, over max_setups_kb (" +
                    std::to_string(caps.max_setups_bytes) + " bytes): summarize it");
    try {
      setups = J::parse(setups_text);
    } catch(const std::exception &e) {
      return refuse(std::string("setups.json is not valid JSON: ") + e.what());
    }
    if(setups.is_null()) has_setups = false;   // "null": no setups
    else if(!setups.is_object() && !setups.is_array()) return refuse("setups.json must be a JSON object or list");
  }
  try {
    st = has_setups ? setups.dump(1) + "\n" : std::string("null\n");
  } catch(...) {
    return refuse("setups.json is not UTF-8 text");
  }
  return true;
}

// the day's next number
std::string next_version_id(const std::vector<MemoryVersion> &vs, const std::string &day) {
  int n = 1;
  for(const MemoryVersion &v : vs)
    if(v.day == day) n++;
  return day + "_" + std::to_string(n);
}

// the staging area, the same on every backend: <folder>/staging with the current notes.md (and setups.json)
std::string stage_in(const std::string &folder, const std::string &notes, const J &setups, std::string *why) {
  std::string st = (fs::path(folder) / "staging").string();
  std::error_code ec;
  fs::remove_all(st, ec);
  fs::create_directories(st, ec);
  if(ec) {
    if(why) *why = "cannot make " + st + ": " + ec.message();
    return "";
  }
  std::string w;
  if(!atomic_write((fs::path(st) / "notes.md").string(), notes, &w)) {
    if(why) *why = w;
    return "";
  }
  if(!setups.is_null()) atomic_write((fs::path(st) / "setups.json").string(), setups.dump(1) + "\n");
  return st;
}

bool read_stage_in(const std::string &folder, std::string &notes, std::string &setups_text, std::string *why) {
  notes.clear();
  setups_text.clear();
  std::string st = (fs::path(folder) / "staging").string();
  if(!read_text((fs::path(st) / "notes.md").string(), notes)) {
    if(why) *why = "no staged notes.md";
    return false;
  }
  read_text((fs::path(st) / "setups.json").string(), setups_text);
  return true;
}

}  // namespace

bool FilesAiMemory::write_notes_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                                        const std::string &source, Ts now, std::string &id, std::string *why) {
  auto refuse = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  if(ro_) return refuse("read-only memory (another core's)");
  std::string st;
  bool has_setups = false;
  if(!check_version(caps_, day, notes, setups_text, st, has_setups, why)) return false;
  id = next_version_id(versions(), day);
  std::string w;
  if(!atomic_write(path("notes/" + id + ".md"), notes, &w) || !atomic_write(path("setups/" + id + ".json"), st, &w)) return refuse(w);
  // the current copies, then the version record and the pointer (a crash before the pointer leaves the old current)
  if(!atomic_write(path("notes.md"), notes, &w)) return refuse(w);
  std::error_code ec;
  if(has_setups) {
    if(!atomic_write(path("setups.json"), st, &w)) return refuse(w);
  } else {
    fs::remove(path("setups.json"), ec);
  }
  MemoryVersion v;
  v.id = id;
  v.day = day;
  v.source = source;
  v.saved = cal::et_iso(now);
  v.notes_bytes = static_cast<long>(notes.size());
  v.setups_bytes = has_setups ? static_cast<long>(st.size()) : 0;
  if(!append_jsonl(path("versions.jsonl"), v.to_json(), &w)) return refuse(w);
  if(!atomic_write(path("current.json"), J{{"version", id}}.dump() + "\n", &w)) return refuse(w);
  if(source != "rollback") audit::ai_memory_version(core_, id, source, "", now);   // a rollback is emitted by rollback()
  return true;
}

bool FilesAiMemory::read_version(const std::string &id, std::string &notes, std::string &setups_text) const {
  notes.clear();
  setups_text.clear();
  bool known = false;
  for(const MemoryVersion &v : versions()) known = known || v.id == id;
  if(!known || !read_text(path("notes/" + id + ".md"), notes)) return false;
  read_text(path("setups/" + id + ".json"), setups_text);
  return true;
}

bool FilesAiMemory::rollback(const std::string &id, Ts now, std::string *why) {
  bool known = false;
  for(const MemoryVersion &v : versions()) known = known || v.id == id;
  if(!known) {
    if(why) *why = "no version " + id;
    return false;
  }
  std::string n, s;
  if(!read_version(id, n, s)) {
    if(why) *why = "version " + id + ": notes file missing";
    return false;
  }
  if(s == "null\n" || s == "null") s.clear();
  std::string day = cal::iso(cal::to_et(now).date), nid, w;
  if(!write_notes_version(day, n, s, "rollback", now, nid, &w)) {
    if(why) *why = w;
    return false;
  }
  // the note on the version record names what was restored
  std::vector<J> recs = read_jsonl(path("versions.jsonl"));
  if(!recs.empty() && recs.back().value("id", "") == nid) {
    recs.back()["note"] = "rollback of " + id;
    std::string text;
    for(const J &r : recs) text += r.dump() + "\n";
    atomic_write(path("versions.jsonl"), text);
  }
  audit::ai_memory_version(core_, nid, "rollback", id, now);
  return true;
}

bool FilesAiMemory::log_review(const J &rec) {
  if(ro_) return false;
  return append_jsonl(path("reviews.jsonl"), rec);
}

std::vector<J> FilesAiMemory::reviews() const { return read_jsonl(path("reviews.jsonl")); }

std::string FilesAiMemory::stage(std::string *why) {
  if(ro_) {
    if(why) *why = "read-only memory (another core's)";
    return "";
  }
  return stage_in(dir_, notes(), setups(), why);
}

bool FilesAiMemory::read_stage(std::string &notes, std::string &setups_text, std::string *why) const {
  return read_stage_in(dir_, notes, setups_text, why);
}

// ---------------- the OODB backend (A60) ----------------

namespace {

// The writer claim of a database, shared by every open in this process (a SIP day's strategy and the next one, a
// model switch that keeps the old strategy for the day): one writer PROCESS per database, as trade_memory (A12)
std::shared_ptr<WriterClaim> shared_claim(const std::string &dir, std::string *why) {
  static std::mutex mu;
  static std::map<std::string, std::weak_ptr<WriterClaim>> claims;
  std::lock_guard<std::mutex> g(mu);
  std::error_code ec;
  std::string key = fs::weakly_canonical(dir, ec).string();
  if(key.empty()) key = dir;
  if(auto p = claims[key].lock()) return p;
  auto c = std::make_shared<WriterClaim>();
  if(!c->claim(dir, why)) return nullptr;
  claims[key] = c;
  return c;
}

const char *const kViewMarker = "oodb_view.json";

std::string version_body(const MemoryVersion &v, const std::string &notes, const std::string &st) {
  return J{{"version", v.to_json()}, {"notes", notes}, {"setups", st}}.dump();
}

}  // namespace

OodbAiMemory::OodbAiMemory(std::string db_dir, std::string folder, std::string core, MemoryCaps caps, bool read_only)
    : db_(std::move(db_dir)), dir_(std::move(folder)), core_(std::move(core)), caps_(caps), ro_(read_only) {
  if(ro_) return;
  std::string why;
  claim_ = shared_claim(db_, &why);
  if(!claim_) {
    claim_error_ = "read-only: " + why;
    return;
  }
  RecordDb db(db_);
  DbState st;
  // a journal a crash left is replayed by the writer when it opens (A12); a new database starts as the primary
  if(!db.recover(&why) || !db.state(st, &why) || (!st.exists && !db.set_role("primary", &why))) {
    claim_.reset();
    claim_error_ = "read-only: " + why;
    return;
  }
  std::error_code ec;
  fs::create_directories(dir_, ec);
  refresh();
  if(c_.damage.empty()) write_view();
}

std::string OodbAiMemory::error() const {
  if(!claim_error_.empty()) return claim_error_;
  refresh();
  return c_.damage;
}

void OodbAiMemory::refresh() const {
  RecordDb db(db_);
  DbState st;
  std::string why;
  if(!db.state(st, &why)) {
    c_ = Cache();
    c_.damage = why.empty() ? "cannot read " + db_ : why;
    return;
  }
  if(c_.loaded && st.last_seq == c_.seq && st.count == c_.count && st.last_key == c_.last_key) return;
  Cache n;
  std::vector<DbRecord> all;
  auto damage = [&](const std::string &w) {
    c_ = Cache();   // a damaged store reads as empty (never a partial set) until it is repaired
    c_.damage = w;
  };
  if(!db.read_all(all, &why)) return damage(why.empty() ? "damage: " + db_ : why);
  // the reader stops at the first record that is not what this backend writes, and says which
  for(const DbRecord &d : all) {
    size_t bar = d.key.find('|');
    std::string kind = bar == std::string::npos ? d.key : d.key.substr(0, bar), rest = bar == std::string::npos ? "" : d.key.substr(bar + 1);
    J j = J::parse(d.body, nullptr, false);
    std::string at = "damage: " + db_ + " seq " + std::to_string(d.seq) + " (" + d.key + "): ";
    if(j.is_discarded() || !j.is_object()) return damage(at + "the body is not a JSON object");
    if(kind == "trade") {
      TradeRecord r;
      // a record stored before 12/23 has the close-time id (TradeRecord::legacy_id)
      if(!TradeRecord::from_json(j, r) || (r.id() != rest && r.legacy_id() != rest)) return damage(at + "not a trade record of that id");
      if(r.core != core_) return damage(at + "a trade of core " + r.core + " in the memory of " + core_);
      if(!n.trade_ids.insert(r.id()).second) continue;
      n.trades.push_back(r);
    } else if(kind == "version") {
      MemoryVersion v;
      if(!j.contains("version") || !MemoryVersion::from_json(j["version"], v) || v.id != rest || !j.contains("notes") ||
         !j["notes"].is_string() || !j.contains("setups") || !j["setups"].is_string())
        return damage(at + "not a version record of that id");
      n.texts[v.id] = {j["notes"].get<std::string>(), j["setups"].get<std::string>()};
      n.versions.push_back(v);
    } else if(kind == "review") {
      n.reviews.push_back(j);
    } else {
      return damage(at + "a key this store does not write");
    }
  }
  n.loaded = true;
  n.seq = st.last_seq;
  n.count = st.count;
  n.last_key = st.last_key;
  c_ = std::move(n);
}

bool OodbAiMemory::can_write(std::string *why) const {
  auto refuse = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  if(ro_) return refuse("read-only memory (another core's)");
  if(!claim_) return refuse("the store is open read-only here: " + claim_error_);
  refresh();
  if(!c_.damage.empty()) return refuse("the store is damaged, nothing is written until it is repaired (osa memory check --db " + db_ + "): " + c_.damage);
  return true;
}

bool OodbAiMemory::add_trade(const TradeRecord &r, std::string *why) {
  if(ro_) {
    if(why) *why = "read-only memory (another core's)";
    return false;
  }
  if(r.core != core_) {
    if(why) *why = "a trade of core " + r.core + " is not this core's (" + core_ + ")";
    return false;
  }
  if(!can_write(why)) return false;
  bool held_already = false;
  for(const TradeRecord &h : held_) held_already = held_already || h.id() == r.id();
  if(c_.trade_ids.count(r.id()) || held_already) {   // a second close of a stored trade changes nothing
    std::cerr << "ai_memory " << core_ << ": " << r.id() << ": duplicate close ignored (closed " << r.closed << ")\n";
    return true;
  }
  if(replay_records_held(r.core)) {   // a restart's replay: written only if the replay stands
    held_.push_back(r);
    return true;
  }
  if(RecordDb(db_).put("trade|" + r.id(), r.to_json().dump(), why) == RecordDb::Put::Failed) return false;
  refresh();
  write_view();
  return true;
}

void OodbAiMemory::replay_commit(const std::string &core) {
  if(core != core_ || held_.empty()) return;
  std::vector<TradeRecord> h;
  h.swap(held_);
  for(const TradeRecord &r : h) {
    std::string why;
    if(!add_trade(r, &why)) std::cerr << "ai_memory " << core_ << ": " << r.id() << ": not stored after the replay: " << why << "\n";
  }
}

void OodbAiMemory::replay_drop(const std::string &core) {
  if(core == core_) held_.clear();
}

std::vector<TradeRecord> OodbAiMemory::trades() const {
  refresh();
  std::vector<TradeRecord> t = c_.trades;
  t.insert(t.end(), held_.begin(), held_.end());
  return t;
}

std::string OodbAiMemory::current_version() const {
  refresh();
  return c_.versions.empty() ? "" : c_.versions.back().id;
}

std::string OodbAiMemory::notes() const {
  refresh();
  return c_.versions.empty() ? "" : c_.texts[c_.versions.back().id].first;
}

J OodbAiMemory::setups() const {
  refresh();
  if(c_.versions.empty()) return J();
  J j = J::parse(c_.texts[c_.versions.back().id].second, nullptr, false);
  return j.is_discarded() ? J() : j;
}

std::vector<MemoryVersion> OodbAiMemory::versions() const {
  refresh();
  return c_.versions;
}

bool OodbAiMemory::read_version(const std::string &id, std::string &notes, std::string &setups_text) const {
  refresh();
  notes.clear();
  setups_text.clear();
  auto it = c_.texts.find(id);
  if(it == c_.texts.end()) return false;
  notes = it->second.first;
  setups_text = it->second.second;
  return true;
}

bool OodbAiMemory::put_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                               const std::string &source, const std::string &note, Ts now, std::string &id, std::string *why) {
  if(!can_write(why)) return false;
  std::string st;
  bool has_setups = false;
  if(!check_version(caps_, day, notes, setups_text, st, has_setups, why)) return false;
  id = next_version_id(c_.versions, day);
  MemoryVersion v;
  v.id = id;
  v.day = day;
  v.source = source;
  v.saved = cal::et_iso(now);
  v.notes_bytes = static_cast<long>(notes.size());
  v.setups_bytes = has_setups ? static_cast<long>(st.size()) : 0;
  v.note = note;
  // one put: the notes, the setups and the version record together (all or nothing); the newest is the current
  RecordDb::Put p = RecordDb(db_).put("version|" + id, version_body(v, notes, st), why);
  if(p == RecordDb::Put::Failed) return false;
  if(p == RecordDb::Put::Exists) {
    if(why) *why = "version " + id + " is stored already";
    return false;
  }
  refresh();
  write_view();
  return true;
}

bool OodbAiMemory::write_notes_version(const std::string &day, const std::string &notes, const std::string &setups_text,
                                       const std::string &source, Ts now, std::string &id, std::string *why) {
  if(!put_version(day, notes, setups_text, source, "", now, id, why)) return false;
  if(source != "rollback") audit::ai_memory_version(core_, id, source, "", now);   // a rollback is emitted by rollback()
  return true;
}

bool OodbAiMemory::rollback(const std::string &id, Ts now, std::string *why) {
  std::string n, s;
  if(!read_version(id, n, s)) {
    if(why) *why = "no version " + id;
    return false;
  }
  if(s == "null\n" || s == "null") s.clear();
  std::string day = cal::iso(cal::to_et(now).date), nid;
  if(!put_version(day, n, s, "rollback", "rollback of " + id, now, nid, why)) return false;
  audit::ai_memory_version(core_, nid, "rollback", id, now);
  return true;
}

bool OodbAiMemory::log_review(const J &rec) {
  if(!can_write(nullptr)) return false;
  std::string body;
  try {
    body = rec.dump();
  } catch(...) {
    return false;
  }
  if(RecordDb(db_).put("review|" + std::to_string(c_.reviews.size() + 1), body) != RecordDb::Put::Added) return false;
  refresh();
  return true;
}

std::vector<J> OodbAiMemory::reviews() const {
  refresh();
  return c_.reviews;
}

std::string OodbAiMemory::stage(std::string *why) {
  if(ro_) {
    if(why) *why = "read-only memory (another core's)";
    return "";
  }
  return stage_in(dir_, notes(), setups(), why);
}

bool OodbAiMemory::read_stage(std::string &notes, std::string &setups_text, std::string *why) const {
  return read_stage_in(dir_, notes, setups_text, why);
}

bool OodbAiMemory::write_view(std::string *why) const {
  if(!claim_) {
    if(why) *why = "only the writer writes the read view";
    return false;
  }
  refresh();
  if(!c_.damage.empty()) {
    if(why) *why = c_.damage;
    return false;
  }
  auto p = [&](const char *rel) { return (fs::path(dir_) / rel).string(); };
  std::error_code ec;
  fs::create_directories(dir_, ec);
  std::string w;
  bool ok = atomic_write(p(kViewMarker), J{{"view_of", db_}, {"note", "notes.md, setups.json, trades.jsonl, versions.jsonl and current.json here "
                                                                     "are a read view of the database (the store); they are rewritten from it "
                                                                     "and never read back (docs/ai_cores.md \"Storage backends\")"}}
                                                .dump(1) + "\n", &w);
  std::string tr, vr;
  for(const TradeRecord &t : c_.trades) tr += t.to_json().dump() + "\n";
  for(const MemoryVersion &v : c_.versions) vr += v.to_json().dump() + "\n";
  auto put = [&](const char *rel, const std::string &text, bool keep) {
    if(!keep) {
      fs::remove(p(rel), ec);
      return;
    }
    if(!atomic_write(p(rel), text, &w)) ok = false;
  };
  bool cur = !c_.versions.empty();
  const auto &txt = cur ? c_.texts[c_.versions.back().id] : std::pair<std::string, std::string>();
  put("notes.md", txt.first, cur);
  put("setups.json", txt.second, cur && txt.second != "null\n");
  put("trades.jsonl", tr, !tr.empty());
  put("versions.jsonl", vr, !vr.empty());
  put("current.json", cur ? J{{"version", c_.versions.back().id}}.dump() + "\n" : "", cur);
  if(!ok && why) *why = w;
  return ok;
}

// ---------------- choosing the backend (A60) ----------------

const char *ai_memory_backend_name(AiMemoryBackend b) { return b == AiMemoryBackend::Oodb ? "oodb" : "files"; }

bool parse_ai_memory_backend(const std::string &s, AiMemoryBackend &b) {
  if(s == "files") b = AiMemoryBackend::Files;
  else if(s == "oodb") b = AiMemoryBackend::Oodb;
  else return false;
  return true;
}

std::string ai_memory_folder(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "cores" / core / "memory").string();
}

std::string ai_memory_store_json(const std::string &prod_data, const std::string &core) {
  return (fs::path(ai_memory_folder(prod_data, core)) / "store.json").string();
}

std::string ai_memory_db_name(const std::string &core) { return "ai_" + core; }

std::string ai_memory_db_path(const std::string &prod_data, const std::string &core) {
  return (fs::path(prod_data) / "memory" / (ai_memory_db_name(core) + ".oodb")).string();
}

bool load_ai_memory_backend(const std::string &prod_data, const std::string &core, AiMemoryBackend &b, std::string *why) {
  b = AiMemoryBackend::Files;
  std::string p = ai_memory_store_json(prod_data, core);
  std::error_code ec;
  if(!fs::exists(p, ec)) return true;
  J j;
  std::string w;
  auto bad = [&](const std::string &m) {
    if(why) *why = p + ": " + m + " (the memory stays on files)";
    return false;
  };
  if(!read_json(p, j, &w)) return bad(w);
  if(!j.is_object()) return bad("not a JSON object");
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "backend" && it.key() != "description") return bad("unknown key \"" + it.key() + "\"");
  AiMemoryBackend got;
  if(!j.contains("backend") || !j["backend"].is_string() || !parse_ai_memory_backend(j["backend"].get<std::string>(), got))
    return bad("\"backend\" must be \"files\" or \"oodb\"");
  b = got;
  return true;
}

bool ai_memory_files_data(const std::string &folder) {
  std::error_code ec;
  fs::path f(folder);
  if(fs::exists(f / kViewMarker, ec)) return fs::exists(f / "notes", ec) || fs::exists(f / "setups", ec) || fs::exists(f / "reviews.jsonl", ec);
  for(const char *n : {"trades.jsonl", "notes.md", "setups.json", "notes", "setups", "versions.jsonl", "current.json", "reviews.jsonl"})
    if(fs::exists(f / n, ec)) return true;
  return false;
}

std::unique_ptr<AiMemory> open_ai_memory(const std::string &prod_data, const std::string &core, const MemoryCaps &caps, bool read_only,
                                         std::vector<std::string> *notes) {
  AiMemoryBackend b;
  std::string why, folder = ai_memory_folder(prod_data, core);
  if(!load_ai_memory_backend(prod_data, core, b, &why) && notes) notes->push_back(core + ": AI memory: " + why);
  if(b == AiMemoryBackend::Oodb && ai_memory_files_data(folder)) {
    // never a database view over files data that is not in it (it would hide that data, or overwrite it)
    if(notes)
      notes->push_back(core + ": AI memory: store.json says oodb but " + folder + " holds files data not in the database: the files are kept " +
                       "(osa memory ai-migrate " + core + " --to oodb)");
    b = AiMemoryBackend::Files;
  }
  if(b == AiMemoryBackend::Files) return std::make_unique<FilesAiMemory>(folder, core, caps, read_only);
  auto m = std::make_unique<OodbAiMemory>(ai_memory_db_path(prod_data, core), folder, core, caps, read_only);
  if(notes) {
    notes->push_back(core + ": AI memory: oodb " + m->db_dir() + (read_only ? " (read only)" : m->writer() ? " (writer)" : ""));
    if(!m->error().empty()) notes->push_back(core + ": AI memory: " + m->error());
  }
  return m;
}

// ---------------- the same on both, and the switch (A60) ----------------

bool same_ai_memory(const AiMemory &a, const AiMemory &b, std::string *why) {
  auto differ = [&](const std::string &w) {
    if(why) *why = w;
    return false;
  };
  auto text = [](const J &j) { return j.dump(-1, ' ', false, J::error_handler_t::replace); };
  if(text(a.read_context(std::numeric_limits<int>::max())) != text(b.read_context(std::numeric_limits<int>::max())))
    return differ("read_context differs");
  std::vector<MemoryVersion> va = a.versions(), vb = b.versions();
  if(va.size() != vb.size()) return differ("versions: " + std::to_string(va.size()) + " vs " + std::to_string(vb.size()));
  for(size_t i = 0; i < va.size(); i++) {
    if(text(va[i].to_json()) != text(vb[i].to_json())) return differ("version record " + va[i].id + " differs");
    std::string na, sa, nb, sb;
    if(!a.read_version(va[i].id, na, sa) || !b.read_version(vb[i].id, nb, sb)) return differ("version " + va[i].id + " cannot be read");
    if(na != nb) return differ("version " + va[i].id + ": the notes differ");
    if(sa != sb) return differ("version " + va[i].id + ": the setups differ");
  }
  std::vector<J> ra = a.reviews(), rb = b.reviews();
  if(ra.size() != rb.size()) return differ("reviews: " + std::to_string(ra.size()) + " vs " + std::to_string(rb.size()));
  for(size_t i = 0; i < ra.size(); i++)
    if(text(ra[i]) != text(rb[i])) return differ("review " + std::to_string(i + 1) + " differs");
  return true;
}

J AiMigrateResult::to_json() const {
  return J{{"ok", ok},           {"core", core},         {"from", from},       {"to", to},          {"backup", backup},
           {"trades", trades},   {"versions", versions}, {"reviews", reviews}, {"error", error}};
}

AiMigrateResult migrate_ai_memory(const std::string &prod_data, const std::string &core, const MemoryCaps &caps, AiMemoryBackend to,
                                  const std::string &stamp) {
  AiMigrateResult r;
  r.core = core;
  r.to = ai_memory_backend_name(to);
  std::string folder = ai_memory_folder(prod_data, core), db = ai_memory_db_path(prod_data, core), why;
  AiMemoryBackend cur;
  if(!load_ai_memory_backend(prod_data, core, cur, &why)) {
    r.error = why + ": fix or remove it first";
    return r;
  }
  if(cur == AiMemoryBackend::Oodb && ai_memory_files_data(folder)) cur = AiMemoryBackend::Files;   // what open_ai_memory uses
  r.from = ai_memory_backend_name(cur);
  if(cur == to) {
    r.error = "the memory of " + core + " is on " + r.to + " already";
    return r;
  }
  auto claim = shared_claim(db, &why);
  if(!claim) {
    r.error = why + " (stop the manager first)";
    return r;
  }
  fs::path bk = fs::path(prod_data) / "backup" / "memory" / ("ai-" + core + "-" + r.from + "-" + stamp);
  std::error_code ec;
  if(fs::exists(bk, ec)) {
    r.error = bk.string() + " exists already";
    return r;
  }
  auto store_json = [&](AiMemoryBackend b) {
    J j{{"backend", ai_memory_backend_name(b)},
        {"description", "this AI core's memory backend (files | oodb), written by osa memory ai-migrate; read when the memory is opened"}};
    return atomic_write(ai_memory_store_json(prod_data, core), j.dump(1) + "\n", &why);
  };
  const char *const files_data[] = {"trades.jsonl", "notes.md", "setups.json", "notes", "setups", "versions.jsonl", "current.json", "reviews.jsonl"};
  if(to == AiMemoryBackend::Oodb) {
    RecordDb rdb(db);
    DbState st;
    if(!rdb.recover(&why) || !rdb.state(st, &why)) {
      r.error = why;
      return r;
    }
    if(st.exists && st.role != "primary") {
      r.error = db + " is a backup copy (role " + st.role + "): promote it or move it aside first";
      return r;
    }
    if(!st.exists && !rdb.set_role("primary", &why)) {
      r.error = why;
      return r;
    }
    FilesAiMemory src(folder, core, caps, true);
    // every record in its order (a rerun after a stop finds the same keys stored: nothing is written twice)
    for(const TradeRecord &t : src.trades()) {
      if(rdb.put("trade|" + t.id(), t.to_json().dump(), &why) == RecordDb::Put::Failed) {
        r.error = t.id() + ": " + why;
        return r;
      }
      r.trades++;
    }
    for(const MemoryVersion &v : src.versions()) {
      std::string n, s;
      if(!src.read_version(v.id, n, s)) {
        r.error = "version " + v.id + ": its notes file is missing";
        return r;
      }
      if(rdb.put("version|" + v.id, version_body(v, n, s), &why) == RecordDb::Put::Failed) {
        r.error = v.id + ": " + why;
        return r;
      }
      r.versions++;
    }
    for(const J &rv : src.reviews()) {
      if(rdb.put("review|" + std::to_string(++r.reviews), rv.dump(), &why) == RecordDb::Put::Failed) {
        r.error = "review " + std::to_string(r.reviews) + ": " + why;
        return r;
      }
    }
    OodbAiMemory dst(db, folder, core, caps, true);
    if(!dst.error().empty()) {
      r.error = dst.error();
      return r;
    }
    if(!same_ai_memory(src, dst, &why)) {
      r.error = "the database does not read the same as the files (" + why + "): nothing switched, the files stay in use; the database is at " + db;
      return r;
    }
    // the backup copy of the files first, then the switch, then the files go (a stop in between leaves the files in
    // use: open_ai_memory keeps files while their data is there, and a rerun finishes)
    for(const char *n : files_data) {   // (a memory with no files yet has no backup folder)
      fs::path f = fs::path(folder) / n;
      if(!fs::exists(f, ec)) continue;
      fs::create_directories(bk, ec);
      fs::copy(f, bk / n, fs::copy_options::recursive, ec);
      if(ec) {
        r.error = "cannot copy " + f.string() + " to " + bk.string() + ": " + ec.message() + " (nothing switched)";
        return r;
      }
      r.backup = bk.string();
    }
    if(!store_json(AiMemoryBackend::Oodb)) {
      r.error = why + " (nothing switched; a copy of the files is in " + bk.string() + ")";
      return r;
    }
    for(const char *n : files_data) fs::remove_all(fs::path(folder) / n, ec);
    OodbAiMemory w(db, folder, core, caps, false);   // shares this claim: writes the read view
    if(!w.write_view(&why)) {
      r.error = "switched to oodb, but the read view was not written: " + why;
      return r;
    }
    r.ok = true;
    return r;
  }
  // oodb -> files
  OodbAiMemory src(db, folder, core, caps, false);   // shares this claim
  if(!src.error().empty()) {
    r.error = src.error();
    return r;
  }
  auto p = [&](const std::string &rel) { return (fs::path(folder) / rel).string(); };
  std::vector<MemoryVersion> vs = src.versions();
  std::string vtext, ttext, rtext;
  bool ok = true;
  for(const MemoryVersion &v : vs) {
    std::string n, s;
    src.read_version(v.id, n, s);
    ok = ok && atomic_write(p("notes/" + v.id + ".md"), n, &why) && atomic_write(p("setups/" + v.id + ".json"), s, &why);
    vtext += v.to_json().dump() + "\n";
    r.versions++;
  }
  for(const TradeRecord &t : src.trades()) {
    ttext += t.to_json().dump() + "\n";
    r.trades++;
  }
  for(const J &rv : src.reviews()) {
    rtext += rv.dump() + "\n";
    r.reviews++;
  }
  if(ok && !rtext.empty()) ok = atomic_write(p("reviews.jsonl"), rtext, &why);
  // notes.md, setups.json, trades.jsonl, versions.jsonl and current.json are the read view already: written again
  ok = ok && src.write_view(&why);
  FilesAiMemory chk(folder, core, caps, true);
  std::string w2;
  if(ok && !same_ai_memory(src, chk, &w2)) {
    ok = false;
    why = "the files do not read the same as the database (" + w2 + ")";
  }
  if(!ok) {
    for(const char *n : {"notes", "setups", "reviews.jsonl"}) fs::remove_all(p(n), ec);   // back to a plain view
    r.error = why + ": nothing switched, the database stays in use";
    return r;
  }
  fs::create_directories(bk, ec);
  if(!store_json(AiMemoryBackend::Files)) {
    for(const char *n : {"notes", "setups", "reviews.jsonl"}) fs::remove_all(p(n), ec);
    r.error = why + ": nothing switched, the database stays in use";
    return r;
  }
  fs::remove(p(kViewMarker), ec);
  fs::rename(db, bk / (ai_memory_db_name(core) + ".oodb"), ec);
  r.backup = bk.string();
  if(ec) {
    r.error = "switched to files, but the database could not be moved to " + bk.string() + ": " + ec.message() + " (move it by hand)";
    return r;
  }
  r.ok = true;
  return r;
}

// ---- A29: the seed from the old OSA (read only) ----

static bool read_small(const std::string &p, std::string &out) {
  std::error_code ec;
  if(!fs::is_regular_file(p, ec)) return false;
  return read_text(p, out);
}

// a string field, "" when it is absent or not a string (the old OSA's lesson lines have nulls)
static std::string str_of(const J &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}

static std::string one_line(std::string s) {
  for(char &c : s)
    if(c == '\n' || c == '\r' || c == '\t') c = ' ';
  return s;
}

MemorySeed build_old_osa_seed(const std::string &osa_data, const std::string &osa_core, const MemoryCaps &caps,
                               const std::string &day, const std::string &current_notes) {
  MemorySeed s;
  if(osa_core.empty()) {
    s.why = "the core names no the old OSA core (osa_core)";
    return s;
  }
  if(!current_notes.empty()) {
    // seeded already: the current notes hold the markdown sections a fresh seed would write and its newest lesson
    // (how many older lessons fit depends on the room left, so they are not compared)
    MemorySeed fresh = build_old_osa_seed(osa_data, osa_core, caps, day, "");
    const std::string &f = fresh.notes;
    size_t at = f.find("\n## the old OSA "), les = f.find("\n## the old OSA lessons");
    std::string md = at != std::string::npos && at != les ? f.substr(at, les == std::string::npos ? std::string::npos : les - at) : "";
    std::string newest;
    size_t l = les == std::string::npos ? les : f.find("\n- ", les);
    if(l != std::string::npos) newest = f.substr(l + 1, f.find('\n', l + 1) - l);
    if((!md.empty() || !newest.empty()) && (md.empty() || current_notes.find(md) != std::string::npos) &&
       (newest.empty() || current_notes.find(newest) != std::string::npos)) {
      fresh.notes = current_notes;
      return fresh;
    }
  }
  fs::path agent = fs::path(osa_data) / "cores" / osa_core / "agent";
  long budget = caps.max_notes_bytes * 3 / 4;   // room left for the AI's own lessons under the cap
  std::string head = "# Notes seeded from the old OSA (core " + osa_core + ", " + day + ")\n\n" +
                     "These came from the old OSA AI trader this core is ported from: its playbook, notes and newest "
                     "lessons. They were written for the old OSA's rules and account; keep what still holds, drop what "
                     "does not.\n";
  std::string body;
  auto source = [&](const std::string &path, long bytes, const std::string &what, bool used, const std::string &note) {
    J j{{"path", path}, {"bytes", bytes}, {"what", what}, {"used", used}};
    if(!note.empty()) j["note"] = note;
    s.sources.push_back(j);
  };
  // the playbook and any notes / lessons markdown the agent kept
  for(const char *name : {"playbook.md", "notes.md", "lessons.md"}) {
    std::string p = (agent / name).string(), text;
    if(!read_small(p, text)) continue;
    bool blank = std::all_of(text.begin(), text.end(), [](unsigned char c) { return std::isspace(c); });
    if(blank) {
      source(p, static_cast<long>(text.size()), name, false, "empty");
      continue;
    }
    std::string part = "\n## the old OSA " + std::string(name) + "\n\n" + text + (text.back() == '\n' ? "" : "\n");
    long total = static_cast<long>(current_notes.size() + head.size() + body.size() + part.size());
    if(total > caps.max_notes_bytes) {
      source(p, static_cast<long>(text.size()), name, false, "left out: it would put the notes over max_notes_kb");
      continue;
    }
    body += part;
    source(p, static_cast<long>(text.size()), name, true, "");
  }
  // setups the agent kept (a JSON object or list within max_setups_kb)
  {
    std::string p = (agent / "setups.json").string(), text;
    if(read_small(p, text)) {
      std::string note;
      try {
        J j = J::parse(text);
        if(!j.is_object() && !j.is_array()) note = "not a JSON object or list";
        else if(static_cast<long>(text.size()) > caps.max_setups_bytes) note = "over max_setups_kb";
      } catch(...) {
        note = "not valid JSON";
      }
      if(note.empty()) s.setups_text = text;
      source(p, static_cast<long>(text.size()), "setups.json", note.empty(), note.empty() ? "" : "left out: " + note);
    }
  }
  // the lessons the old OSA's AI wrote for this core (var/osa_agent_learning/lessons.jsonl, kind lesson): newest first,
  // one each (same text once), while the notes stay within 3/4 of max_notes_kb
  {
    std::string p = (fs::path(osa_data) / "var" / "osa_agent_learning" / "lessons.jsonl").string();
    std::error_code ec;
    if(fs::is_regular_file(p, ec)) {
      std::vector<J> mine;
      for(const J &r : read_jsonl(p))
        if(r.is_object() && str_of(r, "core") == osa_core && str_of(r, "kind") == "lesson" && !str_of(r, "text").empty()) mine.push_back(r);
      std::stable_sort(mine.begin(), mine.end(), [](const J &a, const J &b) { return str_of(a, "time") < str_of(b, "time"); });
      s.lessons_found = static_cast<int>(mine.size());
      std::set<std::string> seen;
      std::string lines;
      long fixed = static_cast<long>(current_notes.size() + head.size() + body.size()) + 80;   // + the section head
      for(auto it = mine.rbegin(); it != mine.rend(); ++it) {
        std::string text = one_line(str_of(*it, "text"));
        if(!seen.insert(text).second) continue;
        std::string when = str_of(*it, "time").substr(0, 10), tk = str_of(*it, "ticker");
        std::string line = "- " + when + (tk.empty() ? "" : " " + tk) + ": " + text + "\n";
        if(fixed + static_cast<long>(lines.size() + line.size()) > budget) break;
        lines += line;
        s.lessons_used++;
      }
      if(s.lessons_used > 0)
        body += "\n## the old OSA lessons (newest first, " + std::to_string(s.lessons_used) + " of " +
                std::to_string(s.lessons_found) + ")\n\n" + lines;
      source(p, static_cast<long>(fs::file_size(p, ec)), "lessons (kind lesson, core " + osa_core + ")", s.lessons_used > 0,
             std::to_string(s.lessons_found) + " found, " + std::to_string(s.lessons_used) + " used (newest first, " +
                 "repeats once, within 3/4 of max_notes_kb)");
    }
  }
  if(body.empty() && s.setups_text.empty()) {
    s.why = "nothing to import under " + agent.string() + " or the lessons file";
    return s;
  }
  s.notes = current_notes.empty() ? head + body : current_notes + (current_notes.back() == '\n' ? "\n" : "\n\n") + head + body;
  return s;
}

}  // namespace osa
