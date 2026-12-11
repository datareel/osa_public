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
// osa_news_learn_db: news learning as DataReel persistent objects
// (docs/design/osa_news_oodb.md, step 2; README.md, FORMAT.md). The
// replacement of osa_learn_ingest, run in SHADOW beside it: nothing
// reads it yet, and the learn job's JSONL stays the master copy.
//
// Inputs (the learn job, osa_news.sh learn at 04:30, $OSA_DATA/learn):
//   runners/<day>.jsonl        runner, dump, signal, miss, false_alarm,
//                              closed_item, news, surge, check, action
//   phrases/items/<day>.jsonl  phrase_item (an item's phrases)
//   phrases/phrase_delta_<day>.json   the day's phrase counts
//   priors/priors.json         the priors table learned that night
// One database day per learned trading day (the records' 'day'):
//   <out>/YYYY/MM/DD/          a POD as in news_store.h; root LearnDay
//     LearnDay > RunnerCase > Signal / Miss (by runner_key)
//              > ItemOutcome, ClosedItem, FalseAlarm, StackEvent,
//                PhraseStat, Priors
// Every object has its learn key(s), its main members typed, every
// other record field as typed named facts, and a narrative. References
// to the news database (NewsItem, Runner, NewsSession) are event ids.
//
//   osa_news_learn_db --once | --backfill FROM [TO] | --nightly
//   osa_news_learn_db --export DAY [--to FILE] | --import DAY --from FILE --into DIR | --roundtrip DAY
//   osa_news_learn_db --parity DAY | --check DAY | --dump DAY | --stats DAY
//   osa_news_learn_db --query --symbol T [--days N] | --event ID
//   options: --data DIR --learn DIR --var DIR --db DIR --out DIR --news DIR
// ----------------------------------------------------------- //

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "osa_db_paths.h"
#include "osa_event_id.h"
#include "osa_learn_db.h"
#include "osa_platform.h"
#include "news_narrative.h"
#include "news_objects.h"
#include "news_store.h"
#include "news_export.h"
#include "news_repl.h"

namespace fs = std::filesystem;
using json = nlohmann::json;
using namespace newsdb;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }
static const double NaN = std::numeric_limits<double>::quiet_NaN();

// ----------------------------------------------------------- //
// Small helpers
// ----------------------------------------------------------- //
static int64_t iso_us(const std::string &s) {                 // UTC 'YYYY-MM-DDTHH:MM:SS[.f][Z|+00:00]'
  struct tm t = {};
  if(s.size() < 10 || sscanf(s.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return 0;
  if(s.size() >= 19) sscanf(s.c_str() + 11, "%2d:%2d:%2d", &t.tm_hour, &t.tm_min, &t.tm_sec);
  t.tm_year -= 1900; t.tm_mon -= 1;
  return (int64_t)osaplat::utc_mktime(&t) * 1000000;
}

static std::string add_days(const std::string &day, int n) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday += n; t.tm_hour = 12;
  time_t x = osaplat::utc_mktime(&t);
  struct tm u;
  gmtime_r(&x, &u);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &u);
  return b;
}

static std::string jstr(const json &j, const char *k) {
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return "";
  if(it->is_string()) return it->get<std::string>();
  return it->dump();
}

static double jnum(const json &j, const char *k) {
  auto it = j.find(k);
  if(it == j.end() || !it->is_number()) return NaN;
  return it->get<double>();
}

static int64_t jint(const json &j, const char *k) {
  auto it = j.find(k);
  if(it == j.end()) return 0;
  if(it->is_boolean()) return it->get<bool>() ? 1 : 0;
  if(it->is_number()) return (int64_t)it->get<double>();
  return 0;
}

static bool is_day(const std::string &d) { return d.size() == 10 && d[4] == '-' && d[7] == '-'; }

// ----------------------------------------------------------- //
// A record's fields: typed members (record()) first, the rest as
// typed named facts the schema allows; the record rebuilt from both
// ----------------------------------------------------------- //
// The facts the schema allows per record type (after the typed members): exact names, 'prefix*', and '#' for a run
// of digits (m#_* = m15_accel, m30_hot, ...). A field not here is refused, logged and listed on the LearnDay.
static const std::map<std::string, std::vector<std::string>> FACTS_ALLOWED = {
  {"runner", {"caught_at", "first10", "ledger_first_fill_et", "m#_*"}},
  {"dump", {"first10"}},
  {"miss", {"avg_volume", "ref"}},
  {"signal", {"avg_volume", "ref"}},
  {"false_alarm", {}},
  {"closed_item", {}},
  {"news", {"base_*", "baseline_days", "f_ret_*", "f_rpre_*", "f_rvol_*", "fetched_note", "maxup_*", "path_*",
            "pre30_*", "price", "published_et", "ret_*", "rpre_*", "runner_day_lead_min", "rvol_*", "trades_*",
            "usd_*", "vol_*"}},
  {"surge", {"first5", "ref", "s#_et", "s#_lead", "s#_up"}},
  {"check", {"options.*"}},
  {"action", {"ledgers.*", "time_et"}},
  {"phrase_item", {"day", "dn_60", "dn_close", "down", "dump", "f_r5", "f_rvol_5", "item", "lead5_min", "price_bucket",
                   "published", "r15", "r30", "r5", "r60", "r_next_close", "rating", "rule", "runner", "rvol_5",
                   "session", "symbol", "title", "up", "up_60", "up_close"}},
};

static bool pattern_match(const std::string &pat, const std::string &name) {
  size_t i = 0, j = 0;
  while(i < pat.size()) {
    if(pat[i] == '*') return true;                      // the rest is free
    if(pat[i] == '#') {
      size_t k = j;
      while(k < name.size() && isdigit((unsigned char)name[k])) k++;
      if(k == j) return false;
      j = k; i++; continue;
    }
    if(j >= name.size() || pat[i] != name[j]) return false;
    i++; j++;
  }
  return j == name.size();
}

static bool fact_allowed(const std::string &type, const std::string &field) {
  auto it = FACTS_ALLOWED.find(type);
  if(it == FACTS_ALLOWED.end()) return false;
  for(auto &p : it->second) if(pattern_match(p, field)) return true;
  return false;
}

static void flatten(const json &j, const std::string &name, LearnObject &o) {
  if(j.is_object()) {
    if(j.empty()) { o.text_names.push_back(name + "{}"); o.texts.push_back(""); return; }
    for(auto it = j.begin(); it != j.end(); ++it) flatten(it.value(), name.empty() ? it.key() : name + "." + it.key(), o);
  } else if(j.is_array()) {
    if(j.empty()) { o.text_names.push_back(name + "[]"); o.texts.push_back(""); return; }
    for(size_t i = 0; i < j.size(); i++) flatten(j[i], name + "[" + std::to_string(i) + "]", o);
  } else if(j.is_boolean()) {
    o.flag_names.push_back(name); o.flags.push_back(j.get<bool>() ? 1 : 0);
  } else if(j.is_number()) {
    o.num_names.push_back(name); o.nums.push_back(j.get<double>());
  } else if(j.is_string()) {
    o.text_names.push_back(name); o.texts.push_back(j.get<std::string>());
  } else {                                       // null
    o.num_names.push_back(name); o.nums.push_back(NaN);
  }
}

// Fills the record() members from the record; the names it took
struct JsonReader : Visitor {
  const json &j;
  LearnObject &o;
  std::set<std::string> took, names;
  JsonReader(const json &r, LearnObject &x) : j(r), o(x) {}
  const json *at(const char *n) {
    names.insert(n);
    auto it = j.find(n);
    if(it == j.end()) { o.absent.push_back(n); return nullptr; }
    if(it->is_null()) { o.nulls.push_back(n); took.insert(n); return nullptr; }
    return &*it;
  }
  void i64(const char *n, int64_t &v) override { const json *x = at(n); if(x && x->is_number()) { v = x->get<int64_t>(); took.insert(n); } else if(x) o.absent.push_back(n); }
  void f64(const char *n, double &v) override {
    const json *x = at(n);
    if(!x) { v = NaN; return; }
    if(x->is_number()) { v = x->get<double>(); took.insert(n); } else { v = NaN; o.absent.push_back(n); }   // another type: a fact
  }
  void flag(const char *n, int64_t &v) override {
    const json *x = at(n);
    if(x && x->is_boolean()) { v = x->get<bool>() ? 1 : 0; took.insert(n); } else if(x) o.absent.push_back(n);
  }
  void str(const char *n, std::string &v) override {
    const json *x = at(n);
    if(x && x->is_string()) { v = x->get<std::string>(); took.insert(n); } else if(x) o.absent.push_back(n);
  }
  void strs(const char *n, std::vector<std::string> &v) override {
    const json *x = at(n);
    if(!x) return;
    bool ok = x->is_array();
    if(ok) for(auto &e : *x) if(!e.is_string()) ok = false;
    if(ok) { v = x->get<std::vector<std::string>>(); took.insert(n); } else o.absent.push_back(n);
  }
  void ref(const char *, Ref &) override {}
  void f64s(const char *, std::vector<double> &) override {}
};

// The record rebuilt from the record() members: name -> "n:<number>" / "t:<text>" / "f:0|1" / "null"
struct JsonWriter : Visitor {
  const LearnObject &o;
  std::map<std::string, std::string> &out;
  JsonWriter(const LearnObject &x, std::map<std::string, std::string> &m) : o(x), out(m) {}
  bool skip(const char *n) { return std::find(o.absent.begin(), o.absent.end(), n) != o.absent.end(); }
  bool null(const char *n) {
    if(std::find(o.nulls.begin(), o.nulls.end(), n) == o.nulls.end()) return false;
    out[n] = "null";
    return true;
  }
  void num(const char *n, double v) { char b[64]; snprintf(b, sizeof(b), "n:%.17g", v); out[n] = b; }
  void i64(const char *n, int64_t &v) override { if(!skip(n) && !null(n)) num(n, (double)v); }
  void f64(const char *n, double &v) override { if(!skip(n) && !null(n)) num(n, v); }
  void flag(const char *n, int64_t &v) override { if(!skip(n) && !null(n) && v >= 0) out[n] = v ? "f:1" : "f:0"; }
  void str(const char *n, std::string &v) override { if(!skip(n) && !null(n)) out[n] = "t:" + v; }
  void strs(const char *n, std::vector<std::string> &v) override {
    if(skip(n) || null(n)) return;
    if(v.empty()) { out[std::string(n) + "[]"] = "t:"; return; }
    for(size_t i = 0; i < v.size(); i++) out[std::string(n) + "[" + std::to_string(i) + "]"] = "t:" + v[i];
  }
  void ref(const char *, Ref &) override {}
  void f64s(const char *, std::vector<double> &) override {}
};

// A record's flattened fields (the same naming), for the parity check
static void flat_map(const json &j, const std::string &name, std::map<std::string, std::string> &out) {
  char b[64];
  if(j.is_object()) {
    if(j.empty()) { out[name + "{}"] = "t:"; return; }
    for(auto it = j.begin(); it != j.end(); ++it) flat_map(it.value(), name.empty() ? it.key() : name + "." + it.key(), out);
  } else if(j.is_array()) {
    if(j.empty()) { out[name + "[]"] = "t:"; return; }
    for(size_t i = 0; i < j.size(); i++) flat_map(j[i], name + "[" + std::to_string(i) + "]", out);
  } else if(j.is_boolean()) out[name] = j.get<bool>() ? "f:1" : "f:0";
  else if(j.is_number()) { snprintf(b, sizeof(b), "n:%.17g", j.get<double>()); out[name] = b; }
  else if(j.is_string()) out[name] = "t:" + j.get<std::string>();
  else out[name] = "null";
}

// The record type an object was made from (for a phrase record merged into its item outcome: phrase_item)
static std::string record_type(const LearnObject &o, bool phrase) {
  if(phrase) return "phrase_item";
  switch(o.cls) {
    case CLS_RUNNER_CASE: return ((const RunnerCase &)o).direction == "down" ? "dump" : "runner";
    case CLS_SIGNAL: return "signal";
    case CLS_MISS: return "miss";
    case CLS_FALSE_ALARM: return "false_alarm";
    case CLS_CLOSED_ITEM: return "closed_item";
    case CLS_ITEM_OUTCOME: return "news";
    case CLS_STACK_EVENT: return ((const StackEvent &)o).type;
  }
  return "";
}

// The record of `key` rebuilt from the object: its typed members, its facts (a phrase record: the facts under ph.
// and the item's phrases), the key and the type
static std::map<std::string, std::string> object_map(LearnObject &o, const std::string &key, bool phrase) {
  std::map<std::string, std::string> out;
  char b[64];
  std::string prefix = phrase ? "ph." : "";
  auto mine = [&](const std::string &n) { return phrase ? n.rfind("ph.", 0) == 0 : n.rfind("ph.", 0) != 0; };
  auto strip = [&](const std::string &n) { return n.substr(prefix.size()); };
  if(!phrase) { JsonWriter w(o, out); o.record(w); }
  else {
    std::vector<std::string> ph = o.cls == CLS_ITEM_OUTCOME ? ((ItemOutcome &)o).phrases : std::vector<std::string>();
    if(ph.empty()) out["phrases[]"] = "t:";
    for(size_t i = 0; i < ph.size(); i++) out["phrases[" + std::to_string(i) + "]"] = "t:" + ph[i];
  }
  for(size_t i = 0; i < o.num_names.size(); i++) {
    if(!mine(o.num_names[i])) continue;
    if(o.nums[i] != o.nums[i]) out[strip(o.num_names[i])] = "null";
    else { snprintf(b, sizeof(b), "n:%.17g", o.nums[i]); out[strip(o.num_names[i])] = b; }
  }
  for(size_t i = 0; i < o.text_names.size(); i++) if(mine(o.text_names[i])) out[strip(o.text_names[i])] = "t:" + o.texts[i];
  for(size_t i = 0; i < o.flag_names.size(); i++)
    if(mine(o.flag_names[i])) out[strip(o.flag_names[i])] = o.flags[i] != 0 ? "f:1" : "f:0";
  out["key"] = "t:" + key;
  out["type"] = "t:" + record_type(o, phrase);
  return out;
}

// ----------------------------------------------------------- //
// The news database, read only, for references (NewsItem, Runner)
// ----------------------------------------------------------- //
class NewsLookup {
public:
  std::vector<std::string> roots;           // working copy first, then the published copies
  bool find(const std::string &day, const std::string &event_id) {
    DayStore *st = open(day);
    if(!st) return false;
    int64_t a = 0;
    st->consistent([&]() { a = st->find(event_id); });
    return a != 0;
  }
  // The news day of an item id seen around 'day' (that day and up to 3 before); '' when not found
  std::string item_day(const std::string &id16, const std::string &day) {
    for(int i = 0; i <= 3; i++) {
      std::string d = add_days(day, -i);
      if(find(d, osaid::news_item(d, id16))) return d;
    }
    return "";
  }
private:
  DayStore *open(const std::string &day) {
    auto it = open_.find(day);
    if(it != open_.end()) return it->second.get();
    if(open_.size() > 8) open_.clear();
    std::unique_ptr<DayStore> st;
    for(auto &r : roots) {
      std::unique_ptr<DayStore> s(new DayStore);
      std::streambuf *old = std::cerr.rdbuf(nullptr);           // a missing day is not an error here
      bool ok = s->open(day_dir(r, day), day, false);
      std::cerr.rdbuf(old);
      if(ok) { st = std::move(s); break; }
    }
    DayStore *p = st.get();
    open_[day] = std::move(st);
    return p;
  }
  std::map<std::string, std::unique_ptr<DayStore>> open_;
};

// ----------------------------------------------------------- //
// The writer
// ----------------------------------------------------------- //
struct LearnCtx {
  std::unique_ptr<DayStore> st;
  LearnDay day;
  bool changed = false;
};

class Writer {
public:
  std::string learn, var, db, out;
  std::string data;                     // $OSA_DATA (flags/replicate: the replication root, news_repl.h)
  NewsLookup news;
  size_t created = 0, updated = 0, skipped = 0, outgrew = 0;
  size_t batch_limit = 4000;

  Writer(const std::string &l, const std::string &v, const std::string &d, const std::string &o) :
    learn(l), var(v), db(d), out(o) { state_path_ = out + "/sources.json"; }
  ~Writer() { close_all(); }

  bool lock() {
    std::error_code ec;
    fs::create_directories(out, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock_.try_lock(out + "/osa_news_learn_db.lock"); }, out + "/osa_news_learn_db.lock", "osa_news_learn_db")) {
      std::cerr << "osa_news_learn_db: " << osarepl::lock_busy_reason(out + "/osa_news_learn_db.lock") << "\n";
      return false;
    }
    load_state();
    // the replication root: only when flags/replicate lists db/news_learn; never stops the writer
    repl_.log = [](const std::string &m) { std::cerr << m << "\n"; };
    if(!data.empty()) repl_.open(data, "news_learn", db, repl_index());
    // 11/24/2026: what a writer killed between its day commits and the replication commit never sent
    if(repl_.enabled()) {
      time_t t = time(nullptr) - 7 * 86400;
      struct tm u{};
      gmtime_r(&t, &u);
      char b[16];
      strftime(b, sizeof b, "%Y-%m-%d", &u);
      repl_catch_up(repl_, out, "osa_news_learn_db", b);
    }
    return true;
  }
  osaoodb::ReplRoot &repl() { return repl_; }

  LearnCtx *ctx(const std::string &day) {
    auto it = days_.find(day);
    if(it != days_.end()) return it->second.get();
    if(days_.size() >= 3) { finish(*days_.begin()->second); days_.erase(days_.begin()); }
    auto c = std::make_unique<LearnCtx>();
    c->st.reset(new DayStore);
    if(!c->st->open(day_dir(out, day), day, true)) return nullptr;
    if(!c->st->commit->root) {
      c->day.event_id = osaid::news_learn_day(day); c->day.date = day; c->day.time_us = iso_us(day + "T12:00:00Z");
      c->day.news_day = "@news:" + day;
      c->day.narrative = narrate(c->day);
      int64_t root = c->st->append(c->day, 0);
      int64_t none[5] = {0, 0, 0, 0, 0};
      c->st->set_root(root, none);
      c->st->commit_batch();
      created++;
    } else {
      std::unique_ptr<Object> r = c->st->read(c->st->commit->root);
      if(r && r->cls == CLS_LEARN_DAY) c->day = *(LearnDay *)r.get();
    }
    LearnCtx *p = c.get();
    days_[day] = std::move(c);
    return p;
  }

  void finish(LearnCtx &c) {
    if(c.changed) {
      c.day.narrative = narrate(c.day);
      c.st->rewrite(c.day);
      c.changed = false;
    }
    c.st->commit_batch();
    repl_send(repl_, *c.st);                  // what the batch changed, to the replication root
  }

  void commit_all() {
    for(auto &kv : days_) finish(*kv.second);
    kill_before_send_point();                 // tests only: the days committed, their objects not spooled
    repl_.commit();
    repl_.pump();
    save_state();
    pending_ = 0;
  }

  void close_all() {
    commit_all();
    for(auto &kv : days_) kv.second->st->close();
    days_.clear();
  }

  void maybe_commit() { if(++pending_ >= batch_limit) commit_all(); }

  // Writes o (new), or rewrites it in place when its key was learned again with other content: the later line
  // holds, the earlier one is kept as a superseded revision (its time and the fields it said otherwise). A line at
  // or before the one the object holds (the same file) was read already: a reread adds nothing.
  bool put(LearnCtx &c, LearnObject &o, int64_t parent, const std::string &key) {
    int64_t at = c.st->find(o.event_id);
    if(at) {
      std::unique_ptr<Object> cur = c.st->read(at);
      LearnObject *old = dynamic_cast<LearnObject *>(cur.get());
      if(!old) return false;
      if(old->src == o.src && o.src_off <= old->src_off) { skipped++; return false; }
      o.addr = at;
      o.rev_times = old->rev_times; o.rev_changes = old->rev_changes;
      for(auto &k : old->learn_keys)
        if(std::find(o.learn_keys.begin(), o.learn_keys.end(), k) == o.learn_keys.end()) o.learn_keys.push_back(k);
      std::map<std::string, std::string> was = object_map(*old, key, false), now = object_map(o, key, false);
      if(was == now) { skipped++; return false; }
      size_t rev = old->rev_times.size() + 1;
      for(auto &kv : was) {
        auto n = now.find(kv.first);
        if(n == now.end() || n->second != kv.second)
          o.rev_changes.push_back(std::to_string(rev) + ":" + kv.first + "=" + kv.second.substr(kv.second.find(':') + 1));
      }
      o.rev_times.push_back((double)old->time_us);
      o.narrative = narrate_any(o);
      if(!c.st->rewrite(o, true)) {
        outgrew++;
        std::cerr << "osa_news_learn_db: " << o.event_id << " learned again but outgrew its space: kept as it was\n";
        return false;
      }
      updated++;
      c.day.revised++;
      c.changed = true;
      maybe_commit();
      return true;
    }
    if(!c.st->append(o, parent)) return false;
    created++;
    c.changed = true;
    maybe_commit();
    return true;
  }

  static std::string narrate_any(LearnObject &o) {
    switch(o.cls) {
      case CLS_RUNNER_CASE: return narrate((RunnerCase &)o);
      case CLS_SIGNAL: return narrate((Signal &)o);
      case CLS_MISS: return narrate((Miss &)o);
      case CLS_FALSE_ALARM: return narrate((FalseAlarm &)o);
      case CLS_CLOSED_ITEM: return narrate((ClosedItem &)o);
      case CLS_ITEM_OUTCOME: return narrate((ItemOutcome &)o);
      case CLS_STACK_EVENT: return narrate((StackEvent &)o);
    }
    return o.narrative;
  }

  // A field the schema does not allow: refused, logged once, listed on the day
  void unknown(LearnCtx &c, const std::string &type, const std::string &field) {
    std::string n = type + "." + field;
    static std::set<std::string> told;
    if(told.insert(n).second)
      std::cerr << "osa_news_learn_db: field '" << field << "' of " << type << " records is not in the schema: refused\n";
    if(std::find(c.day.unknown_fields.begin(), c.day.unknown_fields.end(), n) == c.day.unknown_fields.end()) {
      c.day.unknown_fields.push_back(n);
      c.changed = true;
    }
  }

  // The typed members from the record, then every other field the schema allows as facts (prefix: a merged record's)
  void fill(LearnCtx &c, LearnObject &o, const json &j, const std::string &type, const std::string &prefix = "") {
    std::set<std::string> took, names;
    if(prefix.empty()) {
      JsonReader r(j, o);
      o.record(r);
      took = r.took; names = r.names;
    }
    for(auto it = j.begin(); it != j.end(); ++it) {
      const std::string &k = it.key();
      if(k == "key" || k == "type" || took.count(k)) continue;
      if(!prefix.empty() && k == "phrases") continue;          // the item's phrases: a member
      bool ok = names.count(k) > 0;                            // a member's field of another JSON type: a fact
      if(!ok) {
        ok = fact_allowed(type, k);
        if(!ok && (it->is_object() || it->is_array())) {      // a nested field: allowed by its path (options.*)
          LearnObject *probe = &o;
          (void)probe;
          ok = fact_allowed(type, k + ".") || fact_allowed(type, k + "[");
        }
      }
      if(!ok) { unknown(c, type, k); continue; }
      flatten(it.value(), prefix + k, o);
    }
  }

  // The news item a record names, as an event id in the news database (its publish day; else looked up)
  Ref item_ref(const std::string &id16, const std::string &published, const std::string &near_day) {
    Ref r;
    if(id16.empty()) return r;
    std::string d = published.empty() ? "" : et_day_of(iso_us(published));
    if(d.empty()) d = news.item_day(id16, near_day);
    if(d.empty()) d = near_day;
    r.id = osaid::news_item(d, id16);
    return r;
  }

  int64_t runner_parent(LearnCtx &c, const std::string &day, const std::string &runner_key, Ref &runner) {
    if(runner_key.empty()) return c.st->commit->root ? c.st->commit->root : 0;
    std::string eid = osaid::news_learn(day, runner_key);
    int64_t a = c.st->find(eid);
    runner.id = eid; runner.addr = a;
    return a ? a : c.st->commit->root;
  }

  void common(LearnCtx &c, LearnObject &o, const json &j, const std::string &day, const std::string &key,
              const std::string &src, int64_t off) {
    o.event_id = osaid::news_learn(day, key);
    o.learn_keys = {key};
    o.src = src; o.src_off = off;
    fill(c, o, j, jstr(j, "type"));
  }

  // One runners/<day>.jsonl line
  void runner_line(const std::string &line, const std::string &src, int64_t off,
                   const std::map<std::string, json> &phrase_of) {
    json j = json::parse(line, nullptr, false);
    if(!j.is_object()) return;
    std::string day = jstr(j, "day"), type = jstr(j, "type"), key = jstr(j, "key");
    if(!is_day(day) || key.empty()) return;
    LearnCtx *c = ctx(day);
    if(!c) return;
    int64_t root = c->st->commit->root;
    if(type == "runner" || type == "dump") {
      RunnerCase r;
      r.direction = type == "dump" ? "down" : "up";
      common(*c, r, j, day, key, src, off);
      r.time_us = iso_us(r.first5);
      std::string rid = osaid::news_runner(day, r.symbol, r.session);
      if(news.find(day, rid)) r.news_runner.id = rid;
      r.narrative = narrate(r);
      if(put(*c, r, root, key) && !r.rev_times.size()) { if(type == "dump") c->day.dumps++; else c->day.runners++; }
    } else if(type == "signal") {
      Signal g;
      common(*c, g, j, day, key, src, off);
      g.time_us = iso_us(g.published);
      g.item_ref = item_ref(g.item, g.published, day);
      int64_t parent = runner_parent(*c, day, g.runner_key, g.runner);
      g.narrative = narrate(g);
      if(put(*c, g, parent, key) && !g.rev_times.size()) c->day.signals++;
    } else if(type == "miss") {
      Miss m;
      common(*c, m, j, day, key, src, off);
      m.time_us = iso_us(m.first5);
      int64_t parent = runner_parent(*c, day, m.runner_key, m.runner);
      m.narrative = narrate(m);
      if(put(*c, m, parent, key) && !m.rev_times.size()) c->day.misses++;
    } else if(type == "false_alarm") {
      FalseAlarm f;
      common(*c, f, j, day, key, src, off);
      f.time_us = iso_us(f.time);
      std::string id16;                                   // false_alarm:<source>:<item>:<SYM>[:<stage>]
      {
        size_t a = key.find(':'), b = a == std::string::npos ? a : key.find(':', a + 1),
               e = b == std::string::npos ? b : key.find(':', b + 1);
        if(e != std::string::npos) id16 = key.substr(b + 1, e - b - 1);
      }
      f.item_ref = item_ref(id16, "", f.time_us ? et_day_of(f.time_us) : day);
      f.narrative = narrate(f);
      if(put(*c, f, root, key) && !f.rev_times.size()) c->day.false_alarms++;
    } else if(type == "closed_item") {
      ClosedItem x;
      common(*c, x, j, day, key, src, off);
      x.time_us = iso_us(x.published);
      x.item_ref = item_ref(x.item, x.published, day);
      x.next_session.id = osaid::news_session(day, "pre");
      x.narrative = narrate(x);
      if(put(*c, x, root, key) && !x.rev_times.size()) c->day.closed_items++;
    } else if(type == "news") {
      ItemOutcome o;
      common(*c, o, j, day, key, src, off);
      o.event_id = osaid::news_learn_item(day, o.item, o.symbol);
      o.time_us = iso_us(o.published.empty() ? o.fetched : o.published);
      o.item_ref = item_ref(o.item, o.published, day);
      auto ph = phrase_of.find(o.item + ":" + o.symbol);
      if(ph != phrase_of.end()) add_phrase(*c, o, ph->second);    // the item's phrase record, read first: one object
      int64_t at = c->st->find(o.event_id);
      if(at) {                                    // made from its phrase record before: that record joins this one
        std::unique_ptr<Object> cur = c->st->read(at);
        ItemOutcome *was = dynamic_cast<ItemOutcome *>(cur.get());
        if(was && std::find(was->learn_keys.begin(), was->learn_keys.end(), key) == was->learn_keys.end()) {
          if(o.phrases.empty()) { o.phrases = was->phrases; copy_prefixed(*was, o, "ph."); }
          for(auto &k : was->learn_keys)
            if(std::find(o.learn_keys.begin(), o.learn_keys.end(), k) == o.learn_keys.end()) o.learn_keys.push_back(k);
          o.addr = at;
          o.narrative = narrate(o);
          if(c->st->rewrite(o, true)) { updated++; c->changed = true; maybe_commit(); }
          else { outgrew++; std::cerr << "osa_news_learn_db: " << o.event_id << ": outgrew its space\n"; }
          return;
        }
      }
      o.narrative = narrate(o);
      if(put(*c, o, root, key) && !o.rev_times.size()) c->day.item_outcomes++;
    } else if(type == "surge" || type == "check" || type == "action") {
      StackEvent e;
      e.type = type;
      common(*c, e, j, day, key, src, off);
      e.time_us = iso_us(e.time);
      std::string id16 = e.item;
      if(id16.empty() && type == "check" && key.size() > 6) id16 = key.substr(6, key.find(':', 6) - 6);
      if(!id16.empty()) e.item_ref = item_ref(id16, "", e.time_us ? et_day_of(e.time_us) : day);
      e.narrative = narrate(e);
      if(put(*c, e, root, key) && !e.rev_times.size()) c->day.stack_events++;
    } else {
      static std::set<std::string> told;
      if(told.insert(type).second) std::cerr << "osa_news_learn_db: record type '" << type << "' not modelled: skipped\n";
      return;
    }
    c->changed = true;
  }

  // A phrase_item's own fields: the item's phrases (a member) and the rest as facts under ph.
  void add_phrase(LearnCtx &c, ItemOutcome &o, const json &j) {
    std::string key = jstr(j, "key");
    if(std::find(o.learn_keys.begin(), o.learn_keys.end(), key) == o.learn_keys.end()) o.learn_keys.push_back(key);
    o.phrases = j.contains("phrases") && j["phrases"].is_array() ? j["phrases"].get<std::vector<std::string>>()
                                                                 : std::vector<std::string>();
    fill(c, o, j, "phrase_item", "ph.");
  }

  static void copy_prefixed(const LearnObject &from, LearnObject &to, const std::string &prefix) {
    for(size_t i = 0; i < from.num_names.size(); i++)
      if(from.num_names[i].rfind(prefix, 0) == 0) { to.num_names.push_back(from.num_names[i]); to.nums.push_back(from.nums[i]); }
    for(size_t i = 0; i < from.text_names.size(); i++)
      if(from.text_names[i].rfind(prefix, 0) == 0) { to.text_names.push_back(from.text_names[i]); to.texts.push_back(from.texts[i]); }
    for(size_t i = 0; i < from.flag_names.size(); i++)
      if(from.flag_names[i].rfind(prefix, 0) == 0) { to.flag_names.push_back(from.flag_names[i]); to.flags.push_back(from.flags[i]); }
  }

  // A phrase_item whose news record is not in the database (or came later): its own ItemOutcome, or merged in place
  void phrase_line(const json &j, const std::string &src, int64_t off) {
    std::string day = jstr(j, "day"), key = jstr(j, "key"), id16 = jstr(j, "item"), sym;
    if(!is_day(day) || key.empty()) return;
    size_t p = key.rfind(':');
    sym = p == std::string::npos ? "" : key.substr(p + 1);
    LearnCtx *c = ctx(day);
    if(!c) return;
    std::string eid = osaid::news_learn_item(day, id16, sym);
    int64_t at = c->st->find(eid);
    if(at) {
      std::unique_ptr<Object> cur = c->st->read(at);
      if(!cur || cur->cls != CLS_ITEM_OUTCOME) return;
      ItemOutcome &o = *(ItemOutcome *)cur.get();
      if(std::find(o.learn_keys.begin(), o.learn_keys.end(), key) != o.learn_keys.end()) { skipped++; return; }
      add_phrase(*c, o, j);
      o.narrative = narrate(o);
      if(c->st->rewrite(o, true)) { updated++; c->changed = true; maybe_commit(); }
      else { outgrew++; std::cerr << "osa_news_learn_db: " << eid << ": its phrases outgrew the object: not added\n"; }
      return;
    }
    ItemOutcome o;
    o.event_id = eid; o.symbol = sym; o.src = src; o.src_off = off;
    o.item_ref = item_ref(id16, jstr(j, "published"), day);
    json empty = json::object();
    { JsonReader none(empty, o); o.record(none); }             // no news record: every typed member absent
    o.symbol = sym;                                            // (the finder key only)
    add_phrase(*c, o, j);
    o.narrative = narrate(o);
    if(put(*c, o, c->st->commit->root, key)) { c->day.item_outcomes++; c->changed = true; }
  }

  // phrases/phrase_delta_<day>.json: a PhraseStat per phrase (items from the day's phrase records)
  void phrase_stats(const std::string &day, const std::map<std::string, std::vector<std::string>> &items_of) {
    std::string f = learn + "/phrases/phrase_delta_" + day + ".json";
    int64_t mt = osaplat::file_mtime_us(f);
    if(mt < 0) return;
    Source &s = sources_[f];
    if(s.mtime == mt) return;
    std::ifstream in(f);
    json j = json::parse(in, nullptr, false);
    if(!j.is_object() || !j.contains("phrases") || !j["phrases"].is_object()) return;   // mid-write: the next pass
    LearnCtx *c = ctx(day);
    if(!c) return;
    int64_t root = c->st->commit->root;
    for(auto it = j["phrases"].begin(); it != j["phrases"].end() && !g_stop; ++it) {
      const json &v = it.value();
      PhraseStat p;
      p.phrase = it.key();
      p.event_id = osaid::news_learn(day, "phrase:" + osaid::hex16(osaid::fnv64(p.phrase)));
      p.time_us = c->day.time_us; p.src = "phrases/phrase_delta_" + day + ".json"; p.src_off = -1;
      p.n = jint(v, "n"); p.up = jint(v, "up"); p.down = jint(v, "down"); p.sum_move = v.value("sum_move", 0.0);
      auto im = items_of.find(p.phrase);
      if(im != items_of.end()) {
        p.items_total = (int64_t)im->second.size();
        for(size_t i = 0; i < im->second.size() && i < 20; i++) p.items.push_back(im->second[i]);
      }
      p.narrative = narrate(p);
      int64_t at = c->st->find(p.event_id);
      if(at) {
        std::unique_ptr<Object> cur = c->st->read(at);
        p.addr = at;
        if(cur && encode(*cur) == encode(p)) { skipped++; continue; }
        if(c->st->rewrite(p, true)) updated++; else outgrew++;
        maybe_commit();
        continue;
      }
      if(c->st->append(p, root)) { created++; c->day.phrases++; c->changed = true; maybe_commit(); }
    }
    s.mtime = mt;
  }

  // priors/priors.json: the night's table, in the learned day it was built after
  void priors(const std::string &day_hint = "") {
    std::string f = learn + "/priors/priors.json";
    int64_t mt = osaplat::file_mtime_us(f);
    if(mt < 0) return;
    Source &s = sources_[f];
    if(s.mtime == mt && day_hint.empty()) return;
    std::ifstream in(f);
    json j = json::parse(in, nullptr, false);
    if(!j.is_object()) return;
    // the learned day: the last backtest night, else the newest runners day
    std::string day;
    if(j.contains("backtest") && j["backtest"].contains("nights") && j["backtest"]["nights"].is_array() &&
       !j["backtest"]["nights"].empty())
      day = jstr(j["backtest"]["nights"].back(), "night");
    if(!is_day(day)) return;
    if(!day_hint.empty() && day != day_hint) return;
    LearnCtx *c = ctx(day);
    if(!c) return;
    Priors p;
    p.event_id = osaid::news_learn(day, "priors");
    p.time_us = mt; p.src = "priors/priors.json"; p.src_off = -1;
    p.updated = jstr(j, "updated"); p.items = jnum(j, "items"); p.nights = jnum(j, "nights");
    p.prior_weight = jnum(j, "prior_weight");
    if(j.contains("base")) { p.base_ran = jnum(j["base"], "ran"); p.base_moved = jnum(j["base"], "moved");
                             p.base_dumped = jnum(j["base"], "dumped"); }
    for(const char *outcome : {"ran", "moved", "dumped"}) {
      if(!j.contains(outcome) || !j[outcome].is_object()) continue;
      for(auto f1 = j[outcome].begin(); f1 != j[outcome].end(); ++f1)
        for(auto b = f1.value().begin(); b != f1.value().end(); ++b) {
          const json &r = b.value();
          p.outcome.push_back(outcome); p.factor.push_back(f1.key()); p.bucket.push_back(b.key());
          p.n.push_back(jnum(r, "n")); p.k.push_back(jnum(r, "k")); p.p.push_back(jnum(r, "p"));
          p.raw.push_back(jnum(r, "raw")); p.lift.push_back(jnum(r, "lift"));
          bool ci = r.contains("ci") && r["ci"].is_array() && r["ci"].size() == 2;
          p.ci_lo.push_back(ci && r["ci"][0].is_number() ? r["ci"][0].get<double>() : NaN);
          p.ci_hi.push_back(ci && r["ci"][1].is_number() ? r["ci"][1].get<double>() : NaN);
        }
    }
    StackEvent rest;                             // the other fields (backtest, ...) as named facts
    for(auto it = j.begin(); it != j.end(); ++it) {
      std::string k = it.key();
      if(k == "ran" || k == "moved" || k == "dumped" || k == "base" || k == "updated" || k == "items" ||
         k == "nights" || k == "prior_weight") continue;
      flatten(it.value(), k, rest);
    }
    p.num_names = rest.num_names; p.nums = rest.nums; p.text_names = rest.text_names; p.texts = rest.texts;
    for(size_t i = 0; i < rest.flag_names.size(); i++) { p.num_names.push_back(rest.flag_names[i] + "?"); p.nums.push_back(rest.flags[i]); }
    p.narrative = narrate(p);
    int64_t at = c->st->find(p.event_id);
    if(at) {
      std::unique_ptr<Object> cur = c->st->read(at);
      p.addr = at;
      if(!(cur && encode(*cur) == encode(p))) { if(c->st->rewrite(p, true)) updated++; else outgrew++; }
    } else if(c->st->append(p, c->st->commit->root)) { created++; c->day.priors++; c->changed = true; }
    s.mtime = mt;
  }

  // Reads the new whole lines of a file; fn(line, offset)
  size_t read_lines(const std::string &path, const std::function<void(const std::string &, int64_t)> &fn) {
    std::error_code ec;
    uint64_t size = (uint64_t)fs::file_size(path, ec);
    if(ec) return 0;
    Source &s = sources_[path];
    uint64_t id = osaplat::file_id(path);
    if(s.id != id || size < s.offset) { s.id = id; s.offset = 0; }
    if(size == s.offset) return 0;
    std::ifstream in(path, std::ios::binary);
    in.seekg((std::streamoff)s.offset);
    std::string line;
    uint64_t pos = s.offset;
    size_t n = 0;
    while(std::getline(in, line)) {
      if(in.eof()) break;                      // no newline yet: the next pass
      uint64_t here = pos;
      pos += line.size() + 1;
      if(!line.empty()) { fn(line, (int64_t)here); n++; }
      if(g_stop) break;
    }
    s.offset = pos;
    return n;
  }

  // One learned day: its phrase records first (so a news record and its phrases make one object), then the
  // runners file, then the phrase records left over, the phrase counts and the priors
  void day(const std::string &d) {
    std::string pf = learn + "/phrases/items/" + d + ".jsonl", rf = learn + "/runners/" + d + ".jsonl";
    std::map<std::string, json> phrase_of;                       // <item>:<SYM> -> its phrase record (new lines)
    std::map<std::string, std::vector<std::string>> items_of;    // phrase -> item ids (the whole day file)
    std::vector<std::pair<json, int64_t>> phrase_lines;
    {
      std::ifstream all(pf);
      std::string line;
      while(std::getline(all, line)) {
        json j = json::parse(line, nullptr, false);
        if(!j.is_object() || !j.contains("phrases") || !j["phrases"].is_array()) continue;
        for(auto &ph : j["phrases"]) if(ph.is_string()) items_of[ph.get<std::string>()].push_back(jstr(j, "item"));
      }
    }
    read_lines(pf, [&](const std::string &l, int64_t off) {
      json j = json::parse(l, nullptr, false);
      if(!j.is_object()) return;
      std::string key = jstr(j, "key");
      size_t p = key.rfind(':');
      phrase_of[jstr(j, "item") + ":" + (p == std::string::npos ? "" : key.substr(p + 1))] = j;
      phrase_lines.push_back({j, off});
    });
    std::set<std::string> used;
    read_lines(rf, [&](const std::string &l, int64_t off) {
      runner_line(l, "runners/" + d + ".jsonl", off, phrase_of);
      json j = json::parse(l, nullptr, false);
      if(j.is_object() && jstr(j, "type") == "news") used.insert(jstr(j, "item") + ":" + jstr(j, "symbol"));
    });
    for(auto &pl : phrase_lines) {
      std::string key = jstr(pl.first, "key");
      size_t p = key.rfind(':');
      if(used.count(jstr(pl.first, "item") + ":" + (p == std::string::npos ? "" : key.substr(p + 1)))) continue;
      phrase_line(pl.first, "phrases/items/" + d + ".jsonl", pl.second);
    }
    phrase_stats(d, items_of);
    priors(d);
    commit_all();
  }

  std::vector<std::string> learned_days() {
    std::set<std::string> out;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(learn + "/runners", ec)) {
      std::string n = e.path().filename().string();
      if(n.size() == 16 && n.substr(10) == ".jsonl" && is_day(n.substr(0, 10))) out.insert(n.substr(0, 10));
    }
    for(auto &e : fs::directory_iterator(learn + "/phrases/items", ec)) {
      std::string n = e.path().filename().string();
      if(n.size() == 16 && n.substr(10) == ".jsonl" && is_day(n.substr(0, 10))) out.insert(n.substr(0, 10));
    }
    return std::vector<std::string>(out.begin(), out.end());
  }

  // --once: every learned day whose files grew (the learn job appends a day at 04:30), the priors
  void once() {
    for(auto &d : learned_days()) {
      if(g_stop) break;
      day(d);
    }
    priors();
    commit_all();
  }

  void backfill(const std::string &from, const std::string &to) {
    for(auto &d : learned_days()) {
      if(d < from || d > to || g_stop) continue;
      size_t before = created;
      day(d);
      std::cerr << "osa_news_learn_db: " << d << ": " << (created - before) << " objects\n";
    }
    priors();
    commit_all();
  }

  // ---- sources.json ----
  struct Source { uint64_t id = 0, offset = 0; int64_t mtime = 0; };
  void load_state() {
    std::ifstream in(state_path_);
    json j = json::parse(in, nullptr, false);
    if(!j.is_object()) return;
    for(auto &s : j["sources"]) {
      Source x; x.id = s.value("id", 0ULL); x.offset = s.value("offset", 0ULL); x.mtime = s.value("mtime", 0LL);
      sources_[s.value("path", "")] = x;
    }
  }
  void save_state() {
    json j; j["sources"] = json::array();
    for(auto &kv : sources_) j["sources"].push_back({{"path", kv.first}, {"id", kv.second.id}, {"offset", kv.second.offset},
                                                     {"mtime", kv.second.mtime}});
    std::string tmp = state_path_ + ".tmp";
    { std::ofstream o(tmp); o << j.dump(1) << "\n"; }
    osaplat::durable_replace(tmp, state_path_, out);
  }

private:
  osaoodb::ReplRoot repl_;
  std::map<std::string, std::unique_ptr<LearnCtx>> days_;
  std::map<std::string, Source> sources_;
  std::string state_path_;
  osaplat::ProcessLock lock_;
  size_t pending_ = 0;
};

// ----------------------------------------------------------- //
// Parity: the learn job's JSONL (every record, field for field) and
// the current learning database (osa_learn_ingest: every record key)
// ----------------------------------------------------------- //
static int parity(const std::string &out, const std::string &learn, const std::string &db, const std::string &var,
                  const std::string &day) {
  DayStore st;
  if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_learn_db: no database for " << day << "\n"; return 2; }
  // the objects by learn key
  std::vector<std::unique_ptr<Object>> objs;
  std::map<std::string, LearnObject *> by_key;                   // every learn key -> the object holding it
  std::set<std::string> refused;                                 // "<type>.<field>": not in the schema (LearnDay)
  std::map<std::string, size_t> classes;
  size_t phrase_stats = 0;
  bool have_priors = false;
  st.consistent([&]() {
    by_key.clear(); objs.clear(); classes.clear(); refused.clear(); phrase_stats = 0; have_priors = false;
    std::vector<int64_t> addrs;
    st.walk([&](Object &o, int) { addrs.push_back(o.addr); });
    for(int64_t a : addrs) {
      std::unique_ptr<Object> o = st.read(a);
      if(!o) continue;
      classes[class_name(o->cls)]++;
      if(o->cls == CLS_PHRASE_STAT) { phrase_stats++; continue; }
      if(o->cls == CLS_PRIORS) { have_priors = true; continue; }
      if(o->cls == CLS_LEARN_DAY) { for(auto &f : ((LearnDay *)o.get())->unknown_fields) refused.insert(f); continue; }
      LearnObject *lo = dynamic_cast<LearnObject *>(o.get());
      if(!lo) continue;
      for(auto &k : lo->learn_keys) by_key[k] = lo;
      objs.push_back(std::move(o));
    }
  });
  // the JSONL
  size_t records = 0, missing = 0, different = 0, extra = 0;
  std::map<std::string, size_t> jsonl_types;
  std::set<std::string> jsonl_keys;
  std::vector<std::string> examples;
  // a key learned twice (the learn job wrote a later line for it): the later line is what the object holds
  size_t duplicates = 0;
  std::vector<std::string> dup_keys;
  std::map<std::string, std::pair<json, bool>> last;            // key -> (its last record, from the phrase file)
  auto read_file = [&](const std::string &f, bool phrase) {
    std::ifstream in(f);
    std::string line;
    while(std::getline(in, line)) {
      json j = json::parse(line, nullptr, false);
      if(!j.is_object() || jstr(j, "day") != day) continue;
      std::string key = jstr(j, "key");
      if(key.empty()) continue;
      records++;
      jsonl_types[jstr(j, "type")]++;
      if(!jsonl_keys.insert(key).second) { duplicates++; dup_keys.push_back(key); }
      last[key] = {j, phrase};
    }
  };
  auto check_all = [&]() {
    for(auto &kv : last) {
      const std::string &key = kv.first;
      const json &j = kv.second.first;
      bool phrase = kv.second.second;
      auto it = by_key.find(key);
      if(it == by_key.end()) { missing++; if(examples.size() < 5) examples.push_back("missing " + key); continue; }
      LearnObject *lo = it->second;                  // a phrase record merged into its item outcome: that object
      std::map<std::string, std::string> want, got = object_map(*lo, key, phrase);
      flat_map(j, "", want);
      std::string type = jstr(j, "type");
      for(auto w = want.begin(); w != want.end();) {   // a refused field (listed on the day) is not a difference
        std::string top = w->first.substr(0, w->first.find_first_of(".["));
        if(refused.count(type + "." + top)) w = want.erase(w); else ++w;
      }
      if(want != got) {
        different++;
        if(examples.size() < 5) {
          std::string d;
          for(auto &x : want) { auto g = got.find(x.first); if(g == got.end() || g->second != x.second) { d = x.first; break; } }
          if(d.empty()) for(auto &x : got) if(!want.count(x.first)) { d = "+" + x.first; break; }
          examples.push_back("different " + key + " (" + d + ")");
        }
      }
    }
  };
  read_file(learn + "/runners/" + day + ".jsonl", false);
  read_file(learn + "/phrases/items/" + day + ".jsonl", true);
  check_all();
  for(auto &kv : by_key) if(!jsonl_keys.count(kv.first)) { extra++; if(examples.size() < 8) examples.push_back("extra " + kv.first); }
  // the current learning database (osa_learn_ingest)
  json cur = nullptr;
  {
    osadb::learn::Reader r;
    osadb::learn::Query q;
    q.from = day; q.to = day;
    std::vector<std::string> lines;
    std::string why;
    int rc = r.Run(osadb::learn::LearnReadDir(db, var), q, lines, &why);
    if(rc == 0) {
      std::set<std::string> keys;
      for(auto &l : lines) { json j = json::parse(l, nullptr, false); if(j.is_object()) keys.insert(jstr(j, "key")); }
      size_t not_here = 0, not_there = 0, kept = 0;
      for(auto &k : keys) if(!by_key.count(k)) not_here++;
      for(auto &k : jsonl_keys) if(!keys.count(k)) not_there++;
      // known, explained difference: a key the learn job wrote twice; osa_learn_ingest keeps its first line, this
      // database the later one, with the first kept as a superseded revision (the learn job writes one key per
      // requeue stage since e733530)
      std::set<std::string> dk(dup_keys.begin(), dup_keys.end());
      for(auto &k : dk) { auto o = by_key.find(k); if(o != by_key.end() && !o->second->rev_times.empty()) kept++; }
      cur = {{"records", keys.size()}, {"missing_here", not_here}, {"jsonl_keys_not_in_learn_db", not_there},
             {"known_differences", {{"keys_learned_twice", dk.size()}, {"superseded_revisions_kept", kept},
                                    {"why", "the learn job wrote these keys twice (a hot entry requeued at night and again "
                                            "at the 4:00 open); osa_learn_ingest keeps the first line, this database the "
                                            "later one with the first as a revision; fixed in the learn job (one key per "
                                            "requeue stage)"},
                                    {"keys", json(std::vector<std::string>(dk.begin(), dk.end()))}}}};
    } else cur = "no learning database (" + why + ")";
  }
  // phrase counts
  size_t delta_phrases = 0;
  {
    std::ifstream in(learn + "/phrases/phrase_delta_" + day + ".json");
    json j = json::parse(in, nullptr, false);
    if(j.is_object() && j.contains("phrases") && j["phrases"].is_object()) delta_phrases = j["phrases"].size();
  }
  size_t revisions = 0;
  for(auto &k : std::set<std::string>(dup_keys.begin(), dup_keys.end())) {
    auto o = by_key.find(k);
    if(o != by_key.end() && !o->second->rev_times.empty()) revisions++;
  }
  bool match = missing == 0 && different == 0 && extra == 0 && phrase_stats == delta_phrases &&
               revisions == std::set<std::string>(dup_keys.begin(), dup_keys.end()).size();
  json rep = {{"day", day}, {"match", match}, {"records", records}, {"missing", missing}, {"different", different},
              {"extra", extra}, {"duplicate_keys", duplicates}, {"revisions_kept", revisions},
              {"refused_fields", json(std::vector<std::string>(refused.begin(), refused.end()))}, {"types", jsonl_types}, {"classes", classes}, {"phrase_stats", phrase_stats},
              {"phrase_delta", delta_phrases}, {"priors", have_priors}, {"learn_db", cur}, {"examples", examples}};
  std::cout << rep.dump() << "\n";
  return match ? 0 : 1;
}

// ----------------------------------------------------------- //
// main
// ----------------------------------------------------------- //
static void usage() {
  std::cout << "osa_news_learn_db: news learning as DataReel persistent objects (shadow of osa_learn_ingest)\n"
               "  --once | --backfill FROM [TO] | --nightly\n"
               "  --export DAY [--to FILE] | --import DAY --from FILE --into DIR | --roundtrip DAY\n"
               "  --parity DAY | --check DAY | --dump DAY | --stats DAY | --query --symbol T [--days N] | --event ID\n"
               "  --repl-fill FROM [TO] | --repl-apply-spool IN --into OUT [--apply-secs N] | --repl-check DAY --into OUT\n"
               "                                    the replication (the host's one gxObjRepl node, news_repl.h)\n"
               "  --data DIR --learn DIR --var DIR --db DIR --out DIR --news DIR\n";
}

static std::string export_root(const std::string &db) { return db + "/news_learn/export"; }

int main(int argc, char **argv) {
  osaplat::set_eastern_tz();
  std::string data, learn, var, db, out, news_dir, mode, day, from, to, into, event, symbol;
  int days = 30;
  std::string repl_root, repl_conf;
  int apply_secs = 10;
  std::vector<std::string> args(argv + 1, argv + argc);
  for(size_t i = 0; i < args.size(); i++) {
    const std::string &a = args[i];
    auto next = [&]() { return i + 1 < args.size() ? args[++i] : std::string(); };
    if(a == "--data") data = next();
    else if(a == "--learn") learn = next();
    else if(a == "--var") var = next();
    else if(a == "--db") db = next();
    else if(a == "--out") out = next();
    else if(a == "--news") news_dir = next();
    else if(a == "--once" || a == "--nightly" || a == "--query") mode = a.substr(2);
    else if(a == "--backfill") { mode = "backfill"; from = next(); if(i + 1 < args.size() && args[i + 1][0] != '-') to = next(); }
    else if(a == "--export" || a == "--import" || a == "--roundtrip" || a == "--parity" || a == "--dump" || a == "--stats" ||
            a == "--check") { mode = a.substr(2); day = next(); }
    else if(a == "--to") to = next();
    else if(a == "--from") from = next();
    else if(a == "--into") into = next();
    else if(a == "--event") event = next();
    else if(a == "--symbol") symbol = next();
    else if(a == "--day") day = next();
    else if(a == "--days") days = atoi(next().c_str());
    else if(a == "--repl-fill") { mode = "repl_fill"; from = next(); if(i + 1 < args.size() && args[i + 1][0] != '-') to = next(); }
    else if(a == "--repl-apply-spool") { mode = "repl_apply_spool"; repl_root = next(); }   // one node per host
    else if(a == "--repl-check") { mode = "repl_check"; day = next(); }
    else if(a == "--repl-root") repl_root = next();
    else if(a == "--repl-conf") repl_conf = next();
    else if(a == "--apply-secs") apply_secs = std::max(1, atoi(next().c_str()));
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_news_learn_db: unknown argument " << a << "\n"; usage(); return 2; }
  }
  if(mode.empty()) { usage(); return 2; }
  if(data.empty()) { const char *e = getenv("OSA_DATA"); data = e && *e ? e : osaplat::home() + "/osa_data"; }
  if(learn.empty()) { const char *e = getenv("OSA_LEARN_OUT"); learn = e && *e ? e : data + "/learn"; }
  if(var.empty()) { const char *e = getenv("OSAvar"); var = e && *e ? e : data + "/var"; }
  if(db.empty()) { const char *e = getenv("OSAdb"); db = e && *e ? e : data + "/db"; }
  if(out.empty()) out = var + "/osa_news_db/learn";
  if(news_dir.empty()) news_dir = var + "/osa_news_db/oodb";
  signal(SIGINT, on_signal); signal(SIGTERM, on_signal);
  auto writer = [&]() {
    std::unique_ptr<Writer> w(new Writer(learn, var, db, out));
    w->data = data;
    w->news.roots = {news_dir, db + "/news/oodb"};
    return w;
  };

  if(mode == "repl_fill") {                     // the replication root filled from the day stores (FROM [TO])
    std::unique_ptr<Writer> w = writer();
    if(!w->lock()) return 3;
    if(!w->repl().enabled()) { std::cerr << "osa_news_learn_db: no replication root: " << w->repl().why() << "\n"; return 2; }
    if(to.empty()) to = from;
    size_t n = 0;
    for(std::string d = from; d <= to && !g_stop; d = add_days(d, 1)) {
      DayStore st;
      if(!fs::exists(day_dir(out, d) + "/objects.gxd") || !st.open(day_dir(out, d), d, false)) continue;
      n += repl_send_day(w->repl(), st);
      w->repl().commit();
    }
    int pr = w->repl().pump();
    std::cout << "osa_news_learn_db: " << n << " objects in " << w->repl().root() << " (pump " << pr << ")\n";
    return w->repl().errors() ? 1 : 0;
  }
  if(mode == "repl_apply_spool") {             // the standby's apply from its IN spool (osa_repl_hub copy)
    if(repl_root.empty() || into.empty()) { usage(); return 2; }
    return news_apply_spool("osa_news_learn_db", repl_root, into, apply_secs, g_stop, LEARN_EXPORT_TAG, nullptr);
  }
  if(mode == "repl_check") {
    if(into.empty()) { usage(); return 2; }
    return repl_check(out, into, day, LEARN_EXPORT_TAG);
  }
  if(mode == "once" || mode == "backfill" || mode == "nightly") {
    std::unique_ptr<Writer> w = writer();
    if(!w->lock()) return 3;
    if(mode == "backfill") w->backfill(from, to.empty() ? from : to);
    else w->once();
    w->close_all();
    std::cout << "osa_news_learn_db: " << w->created << " objects added, " << w->updated << " updated, " << w->skipped
              << " already in" << (w->outgrew ? ", " + std::to_string(w->outgrew) + " outgrew" : "") << "\n";
    if(mode != "nightly") return 0;
    // nightly: every learned day whose text changed gets its export (round trip checked) and its published copy
    int rc = 0;
    // a day exported at its last sequence is final (the learn job writes a day once, at 04:30): no round trip, no
    // export, no publish again; exported.json holds each day's last sequence at its export
    json exported;
    { std::ifstream in(out + "/exported.json"); exported = json::parse(in, nullptr, false); }
    if(!exported.is_object()) exported = json::object();
    size_t unchanged = 0;
    for(auto &d : w->learned_days()) {
      std::string dir = day_dir(out, d), text, why, written;
      if(!fs::exists(dir + "/objects.gxd")) continue;
      std::string path = export_path(export_root(db), d);
      uint64_t seq = 0;
      {
        DayStore st;
        if(st.open(dir, d, false) && st.commit) seq = st.commit->last_seq;
      }
      if(exported.value(d, (uint64_t)0) == seq && seq && !existing_export(path).empty()) { unchanged++; continue; }
      bool ok = round_trip(dir, d, var, text, why, LEARN_EXPORT_TAG);
      if(ok) {
        std::string old, have = existing_export(path);
        if(!have.empty() && read_export_file(have, old) && old == text) { exported[d] = seq; continue; }   // the same
        ok = write_export(text, path, export_root(db), written);
      }
      if(ok) ok = osadb::PublishDir(dir, day_dir(db + "/news_learn/oodb", d), &why);
      std::cerr << "osa_news_learn_db: nightly " << d << ": " << (ok ? "exported to " + written + ", published" : "FAILED: " + why) << "\n";
      if(!ok) rc = 1;
      else {
        exported[d] = seq;
        std::string tmp = out + "/exported.json.tmp";
        { std::ofstream o(tmp); o << exported.dump(1) << "\n"; }
        osaplat::durable_replace(tmp, out + "/exported.json", out);
      }
    }
    std::cerr << "osa_news_learn_db: nightly: " << unchanged << " day(s) unchanged since their export\n";
    return rc;
  }
  if(mode == "export" || mode == "dump") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_learn_db: no database for " << day << "\n"; return 2; }
    std::string text, why;
    if(!export_day(st, text, &why, LEARN_EXPORT_TAG)) { std::cerr << "osa_news_learn_db: " << why << "\n"; return 1; }
    if(mode == "dump") { std::cout << text; return 0; }
    std::string path = to.empty() ? export_path(export_root(db), day) : to, written;
    if(!write_export(text, path, export_root(db), written)) return 1;
    std::cout << "osa_news_learn_db: " << day << " exported to " << written << "\n";
    return 0;
  }
  if(mode == "import") {
    if(from.empty() || into.empty()) { usage(); return 2; }
    const char *t = getenv("OSA_NEWS_DB_TEST_EXPORTS");
    if(public_path(into) || !(inside(into, var + "/osa_news_db") || inside(into, out) ||
                              inside(into, db + "/news_learn/oodb") || (t && *t && inside(into, t)))) {
      std::cerr << "osa_news_learn_db: import refused: " << into << " is not under " << var << "/osa_news_db or " << db
                << "/news_learn/oodb\n";
      return 2;
    }
    std::error_code ec;
    std::string lockf = inside(into, out) ? out + "/osa_news_learn_db.lock" : fs::path(into).lexically_normal().string() + ".import.lock";
    fs::create_directories(fs::path(lockf).parent_path(), ec);
    osaplat::ProcessLock lk;
    if(!lk.try_lock(lockf)) { std::cerr << "osa_news_learn_db: import refused: a writer or another import holds " << lockf << "\n"; return 3; }
    std::string text;
    {
      std::string rwhy;
      if(!read_export_file(from, text, &rwhy)) { std::cerr << "import refused: " << rwhy << "\n"; return 2; }
    }
    std::string why;
    int rc = import_day(text, day, into, why, LEARN_EXPORT_TAG);
    if(rc) std::cerr << "osa_news_learn_db: import refused: " << why << "\n";
    else std::cout << "osa_news_learn_db: " << day << " imported into " << into << "\n";
    return rc;
  }
  if(mode == "roundtrip") {
    std::string text, why;
    bool same = round_trip(day_dir(out, day), day, var, text, why, LEARN_EXPORT_TAG);
    if(!same && text.empty()) { std::cerr << "osa_news_learn_db: round trip: " << why << "\n"; return why.rfind("no database", 0) == 0 ? 2 : 1; }
    std::cout << "osa_news_learn_db: " << day << " round trip " << (same ? "OK" : "DIFFERENT") << " (" << text.size()
              << " bytes)" << (same ? "" : ": " + why) << "\n";
    return same ? 0 : 1;
  }
  if(mode == "check") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_learn_db: no database for " << day << "\n"; return 2; }
    std::string why = st.check();
    if(!st.commit) { std::cerr << "osa_news_learn_db: " << day << ": the day could not be opened again\n"; return 1; }
    std::cout << "osa_news_learn_db: " << day << ": " << (why.empty() ? "sound (" + std::to_string(st.commit->objects) + " objects)" : why) << "\n";
    return why.empty() ? 0 : 1;
  }
  if(mode == "parity") return parity(out, learn, db, var, day);
  if(mode == "stats") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_learn_db: no database for " << day << "\n"; return 2; }
    std::map<std::string, size_t> n;
    st.consistent([&]() { n.clear(); st.walk([&](Object &o, int) { n[class_name(o.cls)]++; }); });
    if(!st.commit) { std::cerr << "osa_news_learn_db: " << day << ": the day could not be opened again\n"; return 1; }
    std::cout << json({{"day", day}, {"objects", st.commit->objects}, {"by_class", json(n)}}).dump() << "\n";
    return 0;
  }
  if(mode == "query") {
    std::vector<std::string> ds;
    if(!event.empty()) { size_t a = event.find(':'); if(a != std::string::npos) ds.push_back(event.substr(a + 1, 10)); }
    else if(!day.empty()) ds.push_back(day);
    else {
      std::unique_ptr<Writer> w = writer();
      std::vector<std::string> all = w->learned_days();
      for(int i = (int)all.size() - 1; i >= 0 && (int)ds.size() < days; i--) ds.push_back(all[i]);
    }
    for(auto &d : ds) {
      DayStore st;
      if(!is_day(d) || !st.open(day_dir(out, d), d, false)) continue;
      std::vector<int64_t> hits;
      st.consistent([&]() {
        hits.clear();
        if(!event.empty()) { int64_t a = st.find(event); if(a) hits.push_back(a); }
        else if(!symbol.empty()) hits = st.find_symbol(symbol);
      });
      for(int64_t a : hits) {
        std::unique_ptr<Object> o = st.read(a);
        if(o) std::cout << d << "\t" << class_name(o->cls) << "\t" << o->event_id << "\t" << o->narrative << "\n";
      }
    }
    return 0;
  }
  usage();
  return 2;
}
