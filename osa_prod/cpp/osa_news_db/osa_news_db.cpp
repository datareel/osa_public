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
// osa_news_db: the news object database (docs/design/osa_news_oodb.md).
// Builds typed news objects (news_objects.h) from the same inputs as
// osa_ingest and runs beside it in SHADOW: no reader uses it yet.
//
//   inputs   db/news/store/<day>/news.jsonl      -> NewsItem, SymbolMention, Rating, ItemVersion
//            news/hot/events.jsonl               -> HotEntry, HotEvent (checked: Rating when it changes)
//            news/hot/hot_list.json (snapshots)  -> HotEntry facts, InstantCheck
//            news/hot/runners.json (snapshots)   -> Runner
//            screeners/sip/reports/archive/sip_daytrade_top10_<phase>_<stamp>.csv  -> TechCheckSnapshot (a ticker
//                                                   with a hot entry that day)
//            a backfill reads the hot events and snapshots of a past day from osa_ingest's realtime day instead
//   output   <out>/YYYY/MM/DD (news_store.h); default <var>/osa_news_db/oodb
//   exports  <db>/news/export/YYYY/MM/DD.txt (never under screeners/, profiles/ or data/)
//
// Commands:
//   --once                     what is new in today's / yesterday's inputs, then exit
//   --follow                   the same every 2 seconds (the shadow writer)
//   --backfill FROM [TO]       past days (store files + the realtime days)
//   --export DAY [--to FILE]   the day's text export (a changed day gets DD.v2.txt beside the first)
//   --import DAY --from FILE --into DIR   a day back from its export (checksum checked)
//   --roundtrip DAY            export, import into a scratch folder, export again: the two must be identical
//   --parity DAY               the objects against the JSONL and osa_ingest's realtime day
//   --dump DAY | --query (--event ID | --symbol T [--days N] | --hot KEY)
//   --keys DAY                 every index entry in key order (the standard key, store version 2: FORMAT.md)
//   --stats DAY
// Options: --data DIR, --var DIR, --db DIR, --out DIR, --root DIR (the realtime root to read)
// ----------------------------------------------------------- //

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <sstream>
#include <string>
#include <vector>
#include <functional>
#include <zlib.h>
#include <thread>
#ifndef _WIN32
#include <unistd.h>
#endif

#include "nlohmann/json.hpp"
#include "osa_db_paths.h"
#include "osa_db_reader.h"
#include "osa_event_id.h"
#include "osa_platform.h"
#include "osa_record.h"
#include "news_narrative.h"
#include "news_objects.h"
#include "news_sha256.h"
#include "news_store.h"
#include "news_export.h"
#include "news_route.h"
#include "news_lookup.h"
#include "osa_bar_store.h"
#ifdef OSA_NEWS_VECTORS
#include "gxvmember.h"
#endif
#include "news_links.h"
#include "news_repl.h"

namespace fs = std::filesystem;
using json = nlohmann::json;
using namespace newsdb;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

// ----------------------------------------------------------- //
// Time and small helpers
// ----------------------------------------------------------- //
static int64_t iso_us(const std::string &s) {
  if(s.size() < 19) return 0;
  struct tm t = {};
  if(sscanf(s.c_str(), "%4d-%2d-%2dT%2d:%2d:%2d", &t.tm_year, &t.tm_mon, &t.tm_mday, &t.tm_hour, &t.tm_min,
            &t.tm_sec) != 6) return 0;
  t.tm_year -= 1900; t.tm_mon -= 1;
  int64_t secs = (int64_t)osaplat::utc_mktime(&t), frac = 0;
  if(s.size() > 20 && s[19] == '.') {
    int64_t scale = 100000;
    for(size_t i = 20; i < s.size() && isdigit((unsigned char)s[i]) && scale; i++, scale /= 10) frac += (s[i] - '0') * scale;
  }
  size_t z = s.find_first_of("+-", 19);
  if(z != std::string::npos) {
    int hh = 0, mm = 0;
    if(sscanf(s.c_str() + z + 1, "%2d:%2d", &hh, &mm) == 2) secs -= (hh * 3600 + mm * 60) * (s[z] == '+' ? 1 : -1);
  }
  return secs * 1000000 + frac;
}

static std::string iso_us_str(int64_t us) {
  if(us <= 0) return "";
  time_t t = (time_t)(us / 1000000);
  struct tm u;
  gmtime_r(&t, &u);
  char b[32];
  strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%SZ", &u);
  return b;
}

static std::string et_day(int64_t us) { return et_day_of(us); }

static int64_t day_start_us(const std::string &day, int hh = 0, int mm = 0) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = hh; t.tm_min = mm; t.tm_isdst = -1;
  return (int64_t)mktime(&t) * 1000000;
}

static std::string add_days(const std::string &day, int n) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday += n; t.tm_hour = 12; t.tm_isdst = -1;
  mktime(&t);
  char b[16];
  strftime(b, sizeof(b), "%Y-%m-%d", &t);
  return b;
}

static int weekday(const std::string &day) {
  struct tm t = {};
  sscanf(day.c_str(), "%4d-%2d-%2d", &t.tm_year, &t.tm_mon, &t.tm_mday);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_hour = 12; t.tm_isdst = -1;
  mktime(&t);
  return t.tm_wday;
}

static std::string jstr(const json &j, const char *k) {
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return "";
  if(it->is_string()) return it->get<std::string>();
  if(it->is_number() || it->is_boolean()) return it->dump();
  return "";
}

static double jnum(const json &j, const char *k, double def = 0) {
  auto it = j.find(k);
  if(it == j.end() || it->is_null()) return def;
  if(it->is_number()) return it->get<double>();
  if(it->is_string()) { try { return std::stod(it->get<std::string>()); } catch(...) {} }
  return def;
}

static std::vector<std::string> jstrs(const json &j, const char *k) {
  std::vector<std::string> out;
  auto it = j.find(k);
  if(it != j.end() && it->is_array()) for(auto &x : *it) if(x.is_string()) out.push_back(x.get<std::string>());
  return out;
}

static uint8_t node_id() {
  static int id = -1;
  if(id < 0) {
    const char *env = getenv("OSA_NODE_ID");
    int v = env ? atoi(env) : 0;
    if(v < 1 || v > 255) {
      uint32_t h = 2166136261u;
      for(char c : osaplat::host_name()) { h ^= (uint8_t)c; h *= 16777619u; }
      v = 1 + (int)(h % 255);
    }
    id = v;
  }
  return (uint8_t)id;
}

// One CSV line (quotes, doubled quotes inside)
static std::vector<std::string> csv_split(const std::string &line) {
  std::vector<std::string> out;
  std::string cur;
  bool q = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(q) {
      if(c == '"') { if(i + 1 < line.size() && line[i + 1] == '"') { cur += '"'; i++; } else q = false; }
      else cur += c;
    } else if(c == '"') q = true;
    else if(c == ',') { out.push_back(cur); cur.clear(); }
    else if(c != '\r') cur += c;
  }
  out.push_back(cur);
  return out;
}

static std::set<std::string> load_holidays(const std::string &data, const std::string &var) {
  std::set<std::string> out;
  for(const std::string &p : {data + "/etc/osa_sip_manager/config.json", var + "/osa_sip_manager/config.json"}) {
    std::ifstream in(p);
    if(!in) continue;
    json j = json::parse(in, nullptr, false);
    if(j.is_object()) for(auto &h : jstrs(j, "holidays")) out.insert(h);
    if(!out.empty()) break;
  }
  return out;
}

// ----------------------------------------------------------- //
// The writer
// ----------------------------------------------------------- //
struct ItemState {
  int64_t addr = 0;
  int64_t fetched_us = 0;               // the fetch of the item's last line (same fetch + new symbols: no version)
  std::vector<std::string> apis, symbols;
  // 11/23/2026: what the NewsItem object holds now: the symbols and subjects of the item's last line read (the store
  // rewrites its merged line as it learns more; the object always carries the last one, in an overflow block when
  // it outgrew its own space)
  std::vector<std::string> item_symbols, item_subjects;
  std::string rating, rule, title;
  std::string src;                      // the store file the item came from
  int64_t last_off = -1;                // the offset of the last line of src applied to the item: a line at or
                                        // before it was read already (a reread adds nothing)
};

// A market story or world event as the writer keeps it while the day is open (the object itself, rewritten at the
// batch's end when it changed)
struct StoryCtx {
  MarketStory story;
  bool dirty = false;
};
struct EventCtx {
  WorldEvent event;
  ImpactRating impact;
  bool dirty = false;
  std::set<std::string> entities;       // "<kind>:<name>" already under it
};

struct DayCtx {
  std::unique_ptr<DayStore> st;
  NewsDay day;
  NewsSession sess[5];
  WorldDay world;                       // the world branch's day (under the NewsDay)
  std::map<int64_t, StoryCtx> stories;  // address -> story (loaded per symbol, lazily)
  std::map<std::string, std::vector<int64_t>> stories_of;   // symbol -> its stories' addresses
  std::set<std::string> loaded_symbols;
  std::map<int64_t, EventCtx> events;   // address -> world event (all loaded at the first world item)
  bool events_loaded = false;
  std::map<std::string, int64_t> world_categories;          // category -> events
  CalendarDay calendar;                 // the calendar branch's day
  std::map<std::string, int64_t> cal_entries;               // calendar entry event id -> address (loaded lazily)
  std::map<int64_t, std::pair<std::string, std::string>> cal_state;   // address -> (kind, status), for the counts
  bool calendar_loaded = false;
  std::set<int64_t> reactions_open;     // Reaction / MarketReaction addresses with a window not read yet
  bool reactions_scanned = false;
  std::map<std::string, ItemState> items;   // id16 -> state (the day's items, for versions)
  bool changed = false;
  uint64_t used = 0;          // the writer's pass counter when last used (the least recently used day is closed)
};

static void day_jsonl_lines(const std::string &db, const std::string &data, const std::string &day,
                            const std::function<void(const std::string &)> &fn);

class Writer {
  bool backfilling_ = false;                  // --backfill: archived days are read from their .gz
public:
  std::string data, var, db, out, realtime;
  std::set<std::string> holidays;
  size_t created = 0, skipped = 0, updated = 0;
  size_t item_overflows = 0, item_lists_failed = 0;   // items whose lists moved their body to an overflow block / failed
  size_t batch_limit = 2000;

  Writer(const std::string &d, const std::string &v, const std::string &dbroot, const std::string &o, const std::string &rt)
    : data(d), var(v), db(dbroot), out(o), realtime(rt) {
    holidays = load_holidays(data, var);
    state_path_ = out + "/sources.json";
  }

  ~Writer() { close_all(); }

  bool lock() {
    std::error_code ec;
    fs::create_directories(out, ec);
    if(!osarepl::lock_waiting_for_gxrepl([&]() { return lock_.try_lock(out + "/osa_news_db.lock"); }, out + "/osa_news_db.lock", "osa_news_db")) {
      std::cerr << "osa_news_db: " << osarepl::lock_busy_reason(out + "/osa_news_db.lock") << "\n";
      return false;
    }
    load_state();
    // the replication root (news_repl.h): only when flags/replicate lists db/news; never stops the writer
    repl_.log = [](const std::string &m) { std::cerr << m << "\n"; };
    repl_.open(data, "news", db, repl_index());
    // 11/24/2026: what a writer killed between its day commits and the replication commit never sent
    repl_catch_up(repl_, out, "osa_news_db", add_days(et_day(now_us()), -6));
    return true;
  }
  osaoodb::ReplRoot &repl() { return repl_; }

  bool trading(const std::string &day) const {
    int w = weekday(day);
    return w >= 1 && w <= 5 && !holidays.count(day);
  }

  std::string next_trading(const std::string &day) const {
    std::string d = add_days(day, 1);
    for(int i = 0; i < 10 && !trading(d); i++) d = add_days(d, 1);
    return d;
  }

  // The session of a time inside day D (a time before D: closed, after: evening)
  std::string session_of(int64_t us, const std::string &day) const {
    if(us < day_start_us(day)) return "closed";
    if(us >= day_start_us(add_days(day, 1))) return "evening";
    if(us < day_start_us(day, 4)) return "closed";
    if(us < day_start_us(day, 9, 30)) return "pre";
    if(us < day_start_us(day, 16)) return "regular";
    if(us < day_start_us(day, 20)) return "post";
    return "evening";
  }

  std::string trades_in(const std::string &day, const std::string &sess) const {
    if(sess == "evening" || !trading(day)) return next_trading(day) + ":pre";
    if(sess == "closed") return day + ":pre";
    return day + ":" + sess;
  }

  // ---- days ----
  DayCtx *day_ctx(const std::string &day) {
    auto it = days_.find(day);
    if(it != days_.end()) { it->second->used = ++use_; return it->second.get(); }
    if(days_.size() >= 8) {                    // keep eight days open (older days get late lines too): the least
      auto old = days_.begin();                // recently used one is closed
      for(auto x = days_.begin(); x != days_.end(); ++x) if(x->second->used < old->second->used) old = x;
      finish(*old->second);
      days_.erase(old);
    }
    auto c = std::make_unique<DayCtx>();
    c->st.reset(new DayStore);
    c->st->node = node_id();
#ifdef OSA_NEWS_VECTORS
    c->st->vectors = true;                    // the day's market.vix / world.vix, on its journal (news_store.h)
#endif
    if(!c->st->open(day_dir(out, day), day, true)) {
      // 11/11/2026 (backlog fix): the line that wanted this day is not applied: read_lines() keeps its
      // offset (this line and the rest of the file are read again next pass), never dropped
      day_open_failed_ = true;
      long long now = (long long)time(0);
      if(now - held_logged_[day] >= 60) {
        std::cerr << "osa_news_db: " << day << " will not open: its lines are held (read again next pass)\n";
        held_logged_[day] = now;
      }
      return nullptr;
    }
    if(!c->st->commit->root) {
      // 11/20/2026: a commit that names no root over an objects file that already holds data (a commit.bin reset):
      // a new root there would hide every object of the day (the 08/22-10/18 empty trees). The day is not opened: its
      // lines are held (read again next pass) until it is rebuilt (--backfill into a scratch --out, then --import)
      std::error_code fe;
      auto sz = fs::file_size(day_dir(out, day) + "/objects.gxd", fe);
      if(!fe && sz > 65536) {
        day_open_failed_ = true;
        long long now = (long long)time(0);
        if(now - held_logged_[day] >= 60) {
          std::cerr << "osa_news_db: " << day << ": commit.bin names no root but objects.gxd holds " << sz
                    << " bytes: not made again, its lines are held (rebuild the day)\n";
          held_logged_[day] = now;
        }
        c->st->rollback();
        c->st->touched.clear();
        return nullptr;
      }
    }
    c->st->strict_commit = true;              // a failed journal commit throws: the pass is rolled back (abandon_pass)
    try {
      if(!c->st->commit->root) make_root(*c, day);
      else load_root(*c);
    } catch(...) {                             // never a half-made root committed by the store's close
      c->st->rollback();
      c->st->touched.clear();
      throw;
    }
    DayCtx *p = c.get();
    p->used = ++use_;
    days_[day] = std::move(c);
    return p;
  }

  void make_root(DayCtx &c, const std::string &day) {
    NewsDay &d = c.day;
    d.event_id = osaid::news_day(day); d.date = day; d.trading = trading(day) ? 1 : 0;
    d.time_us = day_start_us(day); d.learn = "@" + osaid::learn_day(day);
    d.narrative = narrate(d);
    int64_t root = c.st->append(d, 0);
    static const int bounds[6][2] = {{0, 0}, {4, 0}, {9, 30}, {16, 0}, {20, 0}, {24, 0}};
    int64_t s_addr[5];
    for(int i = 0; i < 5; i++) {
      NewsSession &s = c.sess[i];
      s.kind = SESSION_KINDS[i]; s.event_id = osaid::news_session(day, s.kind);
      s.start_us = bounds[i][0] == 24 ? day_start_us(add_days(day, 1)) : day_start_us(day, bounds[i][0], bounds[i][1]);
      s.end_us = bounds[i + 1][0] == 24 ? day_start_us(add_days(day, 1)) : day_start_us(day, bounds[i + 1][0], bounds[i + 1][1]);
      s.time_us = s.start_us;
      if(s.kind == "pre" || s.kind == "regular" || s.kind == "post") s.learn = "@" + osaid::learn_session(day, s.kind);
      s.narrative = narrate(s);
      s_addr[i] = c.st->append(s, root);
    }
    make_world_day(c, day, root);
    make_calendar_day(c, day, root);
    c.st->set_root(root, s_addr);
    c.changed = true;
  }

  // The world branch's day, the NewsDay's last child
  void make_world_day(DayCtx &c, const std::string &day, int64_t root) {
    WorldDay &w = c.world;
    w.event_id = osaid::news_world_day(day); w.date = day; w.time_us = day_start_us(day);
    w.narrative = narrate(w);
    c.st->append(w, root);
  }

  void load_root(DayCtx &c) {
    std::unique_ptr<Object> d = c.st->read(c.st->commit->root);
    if(d && d->cls == CLS_DAY) c.day = *(NewsDay *)d.get();
    for(int i = 0; i < 5; i++) {
      std::unique_ptr<Object> s = c.st->read(c.st->commit->sessions[i]);
      if(s && s->cls == CLS_SESSION) c.sess[i] = *(NewsSession *)s.get();
    }
    int64_t w = c.st->find(osaid::news_world_day(c.day.date));
    std::unique_ptr<Object> wo = w ? c.st->read(w) : nullptr;
    if(wo && wo->cls == CLS_WORLD_DAY) c.world = *(WorldDay *)wo.get();
    else make_world_day(c, c.day.date, c.st->commit->root);     // a day written before the branches
    int64_t k = c.st->find(osaid::news_calendar_day(c.day.date));
    std::unique_ptr<Object> ko = k ? c.st->read(k) : nullptr;
    if(ko && ko->cls == CLS_CALENDAR_DAY) c.calendar = *(CalendarDay *)ko.get();
    else make_calendar_day(c, c.day.date, c.st->commit->root);   // a day written before the calendar branch
  }

  // The calendar branch's day, after the world day
  void make_calendar_day(DayCtx &c, const std::string &day, int64_t root) {
    CalendarDay &k = c.calendar;
    k.event_id = osaid::news_calendar_day(day); k.date = day; k.time_us = day_start_us(day);
    k.narrative = narrate(k);
    c.st->append(k, root);
  }

  // ---- the calendar branch (python osa_news.calendar writes <db>/news/calendar/<day>/calendar.jsonl) ----
  std::string calendar_root() const {
    return osadb::Pick(db + "/news/calendar", data + "/news/calendar");
  }

  // The calendar's day folders in [today - STORE_KEEP_DAYS, today + 60]
  std::vector<std::string> calendar_days(const std::string &today) {
    std::vector<std::string> out;
    std::string first = first_open_day(today), last = add_days(today, 60);
    std::error_code ec;
    for(auto &e : fs::directory_iterator(calendar_root(), ec)) {
      std::string d = e.path().filename().string();
      if(d.size() == 10 && d[4] == '-' && d[7] == '-' && d >= first && d <= last) out.push_back(d);
    }
    std::sort(out.begin(), out.end());
    return out;
  }

  void load_calendar(DayCtx &c) {
    if(c.calendar_loaded) return;
    c.calendar_loaded = true;
    std::unique_ptr<Object> k = c.calendar.addr ? c.st->read(c.calendar.addr) : nullptr;
    for(int64_t a = k ? k->first_child : 0; a;) {
      std::unique_ptr<Object> o = c.st->read(a);
      if(!o) break;
      if(o->cls == CLS_CALENDAR_ENTRY) {
        CalendarEntry &e = *(CalendarEntry *)o.get();
        c.cal_entries[e.event_id] = a;
        c.cal_state[a] = {e.kind, e.status};
      }
      a = o->next;
    }
  }

  static double jnan(const json &j, const char *k) {
    auto it = j.find(k);
    return it != j.end() && it->is_number() ? it->get<double>() : std::numeric_limits<double>::quiet_NaN();
  }

  void calendar_count(DayCtx &c, const std::string &kind, const std::string &status, int dir) {
    if(kind == "macro_release") c.calendar.macro += dir;
    else if(kind == "central_bank") c.calendar.central_bank += dir;
    else if(kind == "earnings") c.calendar.earnings += dir;
    if(status == "released") c.calendar.released += dir;
    if(status == "postponed") c.calendar.postponed += dir;
  }

  // One calendar line: the entry's newest state (a new entry under the calendar day, else rewritten in place)
  void calendar_line(const std::string &day, const std::string &line, const std::string &src, int64_t off) {
    json j = json::parse(line, nullptr, false);
    if(!j.is_object()) return;
    std::string cid = jstr(j, "id");
    std::string prefix = "cal:" + day + ":";
    if(cid.compare(0, prefix.size(), prefix) != 0) return;
    DayCtx *c = day_ctx(day);
    if(!c) return;
    load_calendar(*c);
    CalendarEntry e;
    e.event_id = osaid::news_calendar(day, cid.substr(prefix.size())); e.cal_id = cid;
    e.kind = jstr(j, "kind"); e.name = jstr(j, "name"); e.agency = jstr(j, "agency"); e.symbol = jstr(j, "symbol");
    e.country = jstr(j, "country"); e.period = jstr(j, "period"); e.importance = jstr(j, "importance");
    e.event = jstr(j, "event"); e.indicator = j.value("indicator", false) ? 1 : 0;
    e.time_et = jstr(j, "time_et"); e.time_firm = jstr(j, "time_firm"); e.session = jstr(j, "session");
    e.scheduled_us = iso_us(jstr(j, "time"));
    e.time_us = e.scheduled_us ? e.scheduled_us : day_start_us(day);
    e.consensus = jnan(j, "consensus"); e.consensus_source = jstr(j, "consensus_source");
    e.prior = jnan(j, "prior"); e.actual = jnan(j, "actual"); e.actual_source = jstr(j, "actual_source");
    e.unit = jstr(j, "unit"); e.surprise = jnan(j, "surprise"); e.surprise_basis = jstr(j, "surprise_basis");
    e.typical_move = jnan(j, "typical_move"); e.revenue_estimate = jnan(j, "revenue_estimate");
    e.revenue_actual = jnan(j, "revenue_actual"); e.cross_checked = jstr(j, "cross_checked");
    e.status = jstr(j, "status"); e.sources = jstrs(j, "sources");
    if(j.contains("revisions") && j["revisions"].is_array())
      for(auto &r : j["revisions"]) {
        if(!r.is_object() || e.revisions.size() >= 24) continue;
        auto val = [&](const char *k) { auto it = r.find(k); return it == r.end() ? std::string("") : it->is_string() ? it->get<std::string>() : it->dump(); };
        e.revisions.push_back(val("at") + " " + val("field") + ": " + val("old") + " (" + val("old_source") + ") -> " +
                              val("new") + " (" + val("new_source") + ")");
      }
    e.src = src; e.src_off = off;
    e.narrative = narrate(e);
    auto it = c->cal_entries.find(e.event_id);
    int64_t at = it != c->cal_entries.end() ? it->second : c->st->find(e.event_id);
    if(at) {
      std::unique_ptr<Object> cur = c->st->read(at);
      e.addr = at;
      if(cur) { e.node = cur->node; }
      if(cur) {                                   // the same state on a later line (only 'updated' moved): unchanged
        CalendarEntry same = e;
        same.src = cur->src; same.src_off = cur->src_off;
        if(encode(*cur) == encode(same)) { skipped++; return; }
      }
      auto &st = c->cal_state[at];
      calendar_count(*c, st.first, st.second, -1);
      if(c->st->rewrite(e, true)) updated++;
      st = {e.kind, e.status};
      calendar_count(*c, e.kind, e.status, +1);
    } else {
      at = c->st->append(e, c->calendar.addr);
      if(!at) return;
      created++;
      c->cal_entries[e.event_id] = at;
      c->cal_state[at] = {e.kind, e.status};
      c->calendar.entries++;
      calendar_count(*c, e.kind, e.status, +1);
      // an earnings entry links both ways with the company's market stories of the day
      if(e.kind == "earnings" && !e.symbol.empty()) {
        load_symbol(*c, e.symbol);
        for(int64_t s : c->stories_of[e.symbol])
          add_link(*c, s, c->stories[s].story.event_id, "calendar", e.event_id, "calendar:1:earnings", false);
      }
    }
    c->changed = true;
    maybe_commit();
  }

  // calendar:1: the release or meeting a world event is the result of: the day's entry of the matching kind whose
  // time is at most 6 h before the event's first item (or 30 min after), named by the event's key words
  static bool calendar_words_match(const CalendarEntry &k, const WorldEvent &e) {
    static const std::vector<std::pair<std::string, std::vector<std::string>>> words = {
      {"Consumer Price Index", {"cpi", "inflation", "prices"}}, {"Employment Situation", {"jobs", "payrolls", "unemployment", "nonfarm"}},
      {"Producer Price Index", {"ppi", "producer"}}, {"Gross Domestic Product", {"gdp", "growth", "economy"}},
      {"Personal Income and Outlays", {"pce", "spending", "income"}},
      {"Advance Monthly Sales for Retail and Food Services", {"retail", "sales"}},
      {"Job Openings and Labor Turnover Survey", {"jolts", "openings"}}, {"New Residential Construction", {"housing", "starts"}}};
    std::string text = lower(e.title + " " + join(e.key_words, " "));
    std::vector<std::string> ws = words_of(text);
    if(k.kind == "central_bank")
      return has_word(ws, "fed") || has_word(ws, "fomc") || has_word(ws, "powell") || has_word(ws, "rate") || has_word(ws, "rates");
    for(auto &w : words) if(w.first == k.name) { for(auto &x : w.second) if(has_word(ws, x)) return true; return false; }
    for(auto &x : words_of(lower(k.name))) if(x.size() >= 4 && has_word(ws, x)) return true;
    return false;
  }

  void link_event_to_calendar(DayCtx &c, int64_t ev) {
    load_calendar(c);
    EventCtx &ec = c.events[ev];
    if(ec.event.category != "data" && ec.event.category != "policy") return;
    for(auto &kv : c.cal_entries) {
      std::unique_ptr<Object> o = c.st->read(kv.second);
      if(!o || o->cls != CLS_CALENDAR_ENTRY) continue;
      CalendarEntry &k = *(CalendarEntry *)o.get();
      if(k.kind == "earnings" || !k.scheduled_us) continue;
      if(ec.event.first_us < k.scheduled_us - 30LL * 60000000 || ec.event.first_us > k.scheduled_us + 6LL * 3600000000) continue;
      if(!calendar_words_match(k, ec.event)) continue;
      add_link(c, ev, ec.event.event_id, "result_of", k.event_id, "calendar:1", true);
    }
  }

  void link_story_to_calendar(DayCtx &c, int64_t story) {
    load_calendar(c);
    MarketStory &m = c.stories[story].story;
    for(auto &kv : c.cal_entries) {
      if(kv.first.find(":calendar:earnings:") == std::string::npos) continue;
      std::unique_ptr<Object> o = c.st->read(kv.second);
      if(o && o->cls == CLS_CALENDAR_ENTRY && ((CalendarEntry *)o.get())->symbol == m.symbol)
        add_link(c, story, m.event_id, "calendar", kv.first, "calendar:1:earnings", false);
    }
  }

  // ---- the market branch: stories (story:1, news_route.h) ----
  void load_symbol(DayCtx &c, const std::string &sym) {
    if(!c.loaded_symbols.insert(sym).second) return;
    for(int64_t a : c.st->find_symbol(sym, CLS_MARKET_STORY)) {
      std::unique_ptr<Object> o = c.st->read(a);
      if(!o || o->cls != CLS_MARKET_STORY) continue;
      MarketStory &m = *(MarketStory *)o.get();
      if(m.symbol != sym) continue;
      c.stories[a].story = m;
      c.stories_of[sym].push_back(a);
    }
  }

  static bool in_window(const MarketStory &m, int64_t t, const std::vector<std::string> &words) {
    if(t >= m.first_us - STORY_BURST_US && t <= m.last_us + STORY_BURST_US) return true;          // a burst
    return t >= m.first_us - STORY_WINDOW_US && t <= m.last_us + STORY_WINDOW_US && words_match(m.key_words, words);
  }

  void add_source(std::vector<std::string> &v, const std::vector<std::string> &apis, const std::string &publisher) {
    for(auto &a : apis) if(!a.empty() && std::find(v.begin(), v.end(), a) == v.end() && v.size() < 16) v.push_back(a);
    if(!publisher.empty() && std::find(v.begin(), v.end(), publisher) == v.end() && v.size() < 16) v.push_back(publisher);
  }

  void note_rating(std::string &best, std::vector<std::string> &hist, const std::string &rating, int64_t t) {
    if(rating.empty()) return;
    if(best.empty() || rating_strength(rating) > rating_strength(best)) best = rating;
    // in time order: a change is recorded where the item's time puts it (items arrive out of order)
    std::string at = et_hhmm(t) + " " + rating;
    auto pos = std::upper_bound(hist.begin(), hist.end(), at);
    std::string before = pos == hist.begin() ? "" : (pos - 1)->substr((pos - 1)->find(' ') + 1);
    if(before != rating && hist.size() < 20) hist.insert(pos, at);
  }

  // The story an item joins (or a new one under the session of the item): its address
  int64_t story_for(DayCtx &c, const std::string &day, const NewsItem &i, const std::string &sym, int si,
                    const std::vector<std::string> &words) {
    load_symbol(c, sym);
    std::vector<int64_t> hits, by_words;
    for(int64_t a : c.stories_of[sym]) {
      MarketStory &m = c.stories[a].story;
      if(!m.merged_into.empty() || !in_window(m, i.time_us, words)) continue;
      hits.push_back(a);
      if(words_match(m.key_words, words) && i.time_us >= m.first_us - STORY_WINDOW_US &&
         i.time_us <= m.last_us + STORY_WINDOW_US) by_words.push_back(a);
    }
    if(!hits.empty()) {
      auto older = [&](int64_t x, int64_t y) { return c.stories[x].story.first_us < c.stories[y].story.first_us; };
      std::sort(hits.begin(), hits.end(), older);
      std::sort(by_words.begin(), by_words.end(), older);
      int64_t a = by_words.empty() ? hits.back() : by_words[0];   // a burst: the latest story; key words: the oldest
      StoryCtx &sc = c.stories[a];
      for(size_t k = 1; k < by_words.size(); k++) {       // the item's key words match two stories: they merge (recorded)
        StoryCtx &o = c.stories[by_words[k]];
        o.story.merged_into = sc.story.event_id;
        if(sc.story.merged_from.size() < 20 && std::find(sc.story.merged_from.begin(), sc.story.merged_from.end(), o.story.event_id) == sc.story.merged_from.end())
          sc.story.merged_from.push_back(o.story.event_id);
        o.story.narrative = narrate(o.story);
        o.dirty = true;
      }
      MarketStory &m = sc.story;
      m.items++;
      m.first_us = std::min(m.first_us, i.time_us); m.last_us = std::max(m.last_us, i.time_us);
      add_source(m.sources, i.apis, i.publisher);
      note_rating(m.best_rating, m.rating_history, i.rating, i.time_us);
      for(auto &w : words)
        if(!std::binary_search(m.key_words.begin(), m.key_words.end(), w) && m.key_words.size() < 24) {
          m.key_words.push_back(w); std::sort(m.key_words.begin(), m.key_words.end());
        }
      m.narrative = narrate(m);
      sc.dirty = true;
      return a;
    }
    MarketStory m;
    m.event_id = osaid::news_story(day, sym, i.id); m.symbol = sym; m.rule = STORY_RULES; m.time_us = i.time_us;
    m.first_us = m.last_us = i.time_us; m.items = 1; m.title = i.title; m.key_words = words;
    m.src = i.src; m.src_off = i.src_off;
    add_source(m.sources, i.apis, i.publisher);
    note_rating(m.best_rating, m.rating_history, i.rating, i.time_us);
    follows_story(day, m);
    m.narrative = narrate(m);
    make_story_vec(c, day, i, sym, si, m);
    int64_t a = c.st->append(m, c.sess[si].addr);
    if(!a) return 0;
    created++;
    index_root_vector(c, false, a, m.vec);
    c.stories[a].story = m;
    c.stories_of[sym].push_back(a);
    c.day.stories++; c.sess[si].stories++;
    // its reaction: bar-store references after the first item
    Reaction r;
    r.event_id = m.event_id + ":reaction"; r.time_us = m.time_us; r.symbol = sym; r.from_us = m.time_us;
    int64_t close = day_start_us(day, 16);
    if(m.time_us >= close) close = day_start_us(day, 20);
    struct W { const char *n; int64_t len; } ws[] = {{"5m", 5LL * 60000000}, {"30m", 30LL * 60000000}, {"60m", 60LL * 60000000}};
    for(auto &w : ws) { r.windows.push_back(w.n); r.bars.push_back(bar_ref(sym, "1m", m.time_us, m.time_us + w.len)); }
    r.windows.push_back("close"); r.bars.push_back(bar_ref(sym, "1m", m.time_us, std::max(close, m.time_us)));
    r.moves.assign(r.windows.size(), std::numeric_limits<double>::quiet_NaN());
    r.volumes = r.moves;
    r.fill.assign(r.windows.size(), '.');
    r.narrative = narrate(r);
    if(int64_t ra = c.st->append(r, a)) { created++; c.reactions_open.insert(ra); }
    if(!m.follows.empty()) add_link(c, a, m.event_id, "follows", m.follows.id, STORY_RULES, false);
    link_story_to_calendar(c, a);
    return a;
  }

  // story:1's follow rule: the symbol's story of the day before, last item at most 24 h earlier, 2+ key words
  void follows_story(const std::string &day, MarketStory &m) {
    std::string prev = add_days(day, -1);
    auto it = days_.find(prev);
    if(it == days_.end()) return;
    DayCtx &p = *it->second;
    load_symbol(p, m.symbol);
    int64_t best = 0;
    for(int64_t a : p.stories_of[m.symbol]) {
      MarketStory &o = p.stories[a].story;
      if(m.first_us - o.last_us <= FOLLOW_WINDOW_US && m.first_us >= o.last_us && shared_words(o.key_words, m.key_words) >= 2 &&
         (!best || o.last_us > p.stories[best].story.last_us)) best = a;
    }
    if(best) m.follows = Ref{0, p.stories[best].story.event_id};
  }

  // A link under an owner (a market story: Link; a world event: WorldLink), once per relation and target
  void add_link(DayCtx &c, int64_t owner, const std::string &owner_id, const std::string &relation,
                const std::string &target, const std::string &why, bool world) {
    std::string eid = owner_id + ":link:" + relation + ":" + osaid::hex16(osaid::fnv64(target));
    if(c.st->find(eid)) return;
    std::unique_ptr<Link> l(world ? (Link *)new WorldLink : new Link);
    l->event_id = eid; l->relation = relation; l->target = Ref{0, target}; l->why = why;
    l->time_us = c.day.time_us;
    l->narrative = narrate(*l);
    if(c.st->append(*l, owner)) created++;
  }

  // ---- the world branch: events (world:1) ----
  void load_events(DayCtx &c) {
    if(c.events_loaded) return;
    c.events_loaded = true;
    int64_t w = c.st->find(osaid::news_world_day(c.day.date));
    if(!w) return;
    std::unique_ptr<Object> wo = c.st->read(w);
    for(int64_t a = wo ? wo->first_child : 0; a;) {
      std::unique_ptr<Object> o = c.st->read(a);
      if(!o) break;
      if(o->cls == CLS_WORLD_EVENT) {
        EventCtx &e = c.events[a];
        e.event = *(WorldEvent *)o.get();
        for(int64_t k = o->first_child; k;) {          // its impact rating and entities
          std::unique_ptr<Object> x = c.st->read(k);
          if(!x) break;
          if(x->cls == CLS_IMPACT) e.impact = *(ImpactRating *)x.get();
          if(x->cls == CLS_ENTITY) e.entities.insert(((Entity *)x.get())->kind + ":" + ((Entity *)x.get())->name);
          k = x->next;
        }
      }
      a = o->next;
    }
  }

  void add_entity(DayCtx &c, int64_t ev, EventCtx &e, const std::string &kind, const std::string &name,
                  const std::string &ticker) {
    std::string k = kind + ":" + name;
    if(!e.entities.insert(k).second) return;
    Entity x;
    x.event_id = e.event.event_id + ":entity:" + kind + ":" + name; x.kind = kind; x.name = name; x.ticker = ticker;
    x.time_us = e.event.first_us;
    x.narrative = narrate(x);
    if(c.st->append(x, ev)) created++;
  }

  int64_t event_for(DayCtx &c, const std::string &day, const NewsItem &i, const std::string &category,
                    const std::vector<std::string> &words) {
    load_events(c);
    std::vector<int64_t> hits;
    for(auto &kv : c.events) {
      WorldEvent &e = kv.second.event;
      if(e.merged_into.empty() && e.category == category && i.time_us >= e.first_us - WORLD_WINDOW_US &&
         i.time_us <= e.last_us + WORLD_WINDOW_US && words_match(e.key_words, words)) hits.push_back(kv.first);
    }
    int64_t a = 0;
    if(!hits.empty()) {
      std::sort(hits.begin(), hits.end(), [&](int64_t x, int64_t y) { return c.events[x].event.first_us < c.events[y].event.first_us; });
      a = hits[0];
      EventCtx &ec = c.events[a];
      for(size_t k = 1; k < hits.size(); k++) {
        EventCtx &o = c.events[hits[k]];
        o.event.merged_into = ec.event.event_id;
        if(std::find(ec.event.merged_from.begin(), ec.event.merged_from.end(), o.event.event_id) == ec.event.merged_from.end())
          ec.event.merged_from.push_back(o.event.event_id);
        o.event.narrative = narrate(o.event);
        o.dirty = true;
      }
      WorldEvent &e = ec.event;
      e.items++;
      e.first_us = std::min(e.first_us, i.time_us); e.last_us = std::max(e.last_us, i.time_us);
      add_source(e.sources, i.apis, i.publisher);
      for(auto &w : words)
        if(!std::binary_search(e.key_words.begin(), e.key_words.end(), w) && e.key_words.size() < 24) {
          e.key_words.push_back(w); std::sort(e.key_words.begin(), e.key_words.end());
        }
      for(auto &r : regions_of(i.title)) if(std::find(e.regions.begin(), e.regions.end(), r) == e.regions.end()) e.regions.push_back(r);
      ec.dirty = true;
    } else {
      WorldEvent e;
      e.event_id = osaid::news_world_event(day, category, i.id); e.category = category; e.rule = WORLD_RULES;
      e.time_us = e.first_us = e.last_us = i.time_us; e.items = 1; e.title = i.title; e.key_words = words;
      e.regions = regions_of(i.title); e.src = i.src; e.src_off = i.src_off;
      e.scheduled = category == "data" ? 1 : 0;
      add_source(e.sources, i.apis, i.publisher);
      // world:1's follow rule: the same category's event of the day before, at most 24 h, 2+ key words
      auto pv = days_.find(add_days(day, -1));
      if(pv != days_.end()) {
        load_events(*pv->second);
        int64_t best = 0;
        for(auto &kv : pv->second->events) {
          WorldEvent &o = kv.second.event;
          if(o.category == category && e.first_us >= o.last_us && e.first_us - o.last_us <= FOLLOW_WINDOW_US &&
             shared_words(o.key_words, e.key_words) >= 2 && (!best || o.last_us > pv->second->events[best].event.last_us))
            best = kv.first;
        }
        if(best) e.follows = Ref{0, pv->second->events[best].event.event_id};
      }
      e.narrative = narrate(e);
      int64_t w = c.st->find(osaid::news_world_day(day));
      make_event_vec(c, day, i, e);
      a = c.st->append(e, w);
      if(!a) return 0;
      created++;
      index_root_vector(c, true, a, e.vec);
      EventCtx &ec = c.events[a];
      ec.event = e;
      c.day.world_events++; c.world.events++;
      c.world_categories[category]++;
      ImpactRating ir;
      ir.event_id = e.event_id + ":impact"; ir.time_us = e.time_us; ir.rule = IMPACT_RULES;
      ir.narrative = narrate(ir);
      if(c.st->append(ir, a)) created++;
      ec.impact = ir;
      MarketReaction mr;
      mr.event_id = e.event_id + ":reaction"; mr.time_us = mr.from_us = e.time_us;
      mr.instruments = reaction_instruments();
      mr.windows = {"5m", "30m", "60m", "session", "next_day"};
      int64_t lens[] = {5LL * 60000000, 30LL * 60000000, 60LL * 60000000};
      for(auto &ins : mr.instruments) {
        for(int k = 0; k < 3; k++) mr.bars.push_back(bar_ref(ins, "1m", e.time_us, e.time_us + lens[k]));
        mr.bars.push_back(bar_ref(ins, "1m", e.time_us, std::max(day_start_us(day, 20), e.time_us)));
        mr.bars.push_back(bar_ref(ins, "1d", day_start_us(add_days(day, 1)), day_start_us(add_days(day, 2))));
      }
      mr.moves.assign(mr.bars.size(), std::numeric_limits<double>::quiet_NaN());
      mr.fill.assign(mr.bars.size(), '.');
      mr.narrative = narrate(mr);
      if(int64_t ra = c.st->append(mr, a)) { created++; c.reactions_open.insert(ra); }
      if(!e.follows.empty()) add_link(c, a, e.event_id, "follows_event", e.follows.id, WORLD_RULES, true);
      link_event_to_calendar(c, a);
    }
    EventCtx &ec = c.events[a];
    // its entities: the named ones, and the tickers (companies; index instruments)
    std::vector<std::string> ws = words_of(i.title);
    for(auto &n : named_entities()) if(has_phrase(ws, n.phrase)) add_entity(c, a, ec, n.kind, n.name, "");
    for(auto &t : i.symbols) if(!t.empty()) add_entity(c, a, ec, index_ticker(t) ? "index" : "company", t, t);
    // impact:1, from the event's sources and its items' ratings so far
    std::string why, imp = impact_of(category, ec.event.sources.size(), i.rating, why);
    if(imp != ec.impact.impact && (ec.impact.impact.empty() || imp == "high" || (imp == "medium" && ec.impact.impact == "low"))) {
      ec.impact.impact = imp; ec.impact.rule = std::string(IMPACT_RULES) + ":" + why;
      if(ec.impact.history.size() < 20) ec.impact.history.push_back(et_hhmm(i.time_us) + " " + imp + " " + why);
      ec.event.impact = imp;
    }
    ec.event.narrative = narrate(ec.event);
    ec.dirty = true;
    return a;
  }

  // A world item naming companies: links both ways with those companies' market stories of the day
  void link_world_item(DayCtx &c, int64_t ev, const NewsItem &i) {
    EventCtx &ec = c.events[ev];
    for(auto &t : i.symbols) {
      if(t.empty() || index_ticker(t)) continue;
      load_symbol(c, t);
      for(int64_t a : c.stories_of[t]) {
        MarketStory &m = c.stories[a].story;
        add_link(c, a, m.event_id, "world_event", ec.event.event_id, std::string(ROUTER_VERSION) + ":world names " + t, false);
        add_link(c, ev, ec.event.event_id, "market_story", m.event_id, std::string(ROUTER_VERSION) + ":world names " + t, true);
      }
    }
  }

  // The day's and its sessions' counts and narratives, written in place
  void finish(DayCtx &c) {
    for(auto &kv : c.stories)
      if(kv.second.dirty) { kv.second.story.narrative = narrate(kv.second.story); c.st->rewrite(kv.second.story); kv.second.dirty = false; }
    for(auto &kv : c.events)
      if(kv.second.dirty) {
        kv.second.event.narrative = narrate(kv.second.event);
        c.st->rewrite(kv.second.event);
        kv.second.impact.narrative = narrate(kv.second.impact);
        if(kv.second.impact.addr) c.st->rewrite(kv.second.impact);
        kv.second.dirty = false;
      }
    if(c.changed) {
      c.day.narrative = narrate(c.day);
      c.st->rewrite(c.day);
      for(auto &s : c.sess) { s.narrative = narrate(s); c.st->rewrite(s); }
      c.world.categories.clear();
      for(auto &kv : c.world_categories) c.world.categories.push_back(kv.first + " " + std::to_string(kv.second));
      c.world.narrative = narrate(c.world);
      if(c.world.addr) c.st->rewrite(c.world);
      c.calendar.narrative = narrate(c.calendar);
      if(c.calendar.addr) c.st->rewrite(c.calendar);
      c.changed = false;
    }
    c.st->commit_batch();
    repl_send(repl_, *c.st);                  // what the batch changed, to the replication root
  }

  void commit_all() {
    for(auto &kv : days_) finish(*kv.second);
    kill_before_send_point();                 // tests only: the days committed, their objects not spooled
    repl_.commit();                           // one replication commit for every day of the batch
    repl_.pump();                             // to the copy, when objrepl.conf names one
    save_state();
    pending_ = 0;
    if(created + updated != committed_) { committed_ = created + updated; last_commit_us_ = now_us(); }
    beat();
  }

  // writer.json in <out>: the supervisor's heartbeat (the news manager restarts a writer whose beat stops) and the
  // last commit that wrote objects; written at most every 2 s, at every pass and every batch (a long first start
  // keeps beating)
  void beat(bool force = false) {
    int64_t t = now_us();
    if(!force && t - last_beat_us_ < 2000000) return;
    last_beat_us_ = t;
    json j = {{"pid", osaplat::pid()}, {"heartbeat", (double)t / 1e6}, {"started", (double)started_us_ / 1e6},
              {"last_commit", last_commit_us_ ? json((double)last_commit_us_ / 1e6) : json(nullptr)},
              {"created", created}, {"updated", updated}, {"days_open", days_.size()},
              {"phase", passes_ ? "follow" : "first pass"}};
    std::string f = out + "/writer.json", tmp = f + ".tmp";
    {
      std::ofstream o(tmp);
      o << j.dump() << "\n";
    }
    std::error_code ec;
    fs::rename(tmp, f, ec);
  }
  size_t passes_ = 0;

  // After a pass that failed half way: every open day's batch dropped (as at its last commit), the days closed and the
  // read offsets taken again from sources.json (saved only after a commit), so the next pass redoes what was lost
  void abandon_pass() {
    repl_.commit();                           // only days already committed in their stores were sent: keep them
    for(auto &kv : days_) {
      if(!kv.second->st->rollback())
        std::cerr << "osa_news_db: " << kv.first << ": no journal to roll the failed pass back with (kept as written)\n";
      kv.second->st->touched.clear();
      kv.second->st->close();
    }
    days_.clear();
    pending_ = 0;
    sources_.clear();
    processed_.clear();
    load_state();
    last_fill_us_ = 0;                         // the reaction fill runs again on the next pass
  }

  void close_all() {
    commit_all();
    for(auto &kv : days_) kv.second->st->close();
    days_.clear();
  }

  void count_rating(int64_t &e, int64_t &ul, int64_t &uli, int64_t &dl, int64_t &dlo, int64_t &du, const std::string &r) {
    if(r == "explode") e++; else if(r == "up_lot") ul++; else if(r == "up_little") uli++;
    else if(r == "down_little") dl++; else if(r == "down_lot") dlo++; else if(r == "dumped") du++;
  }

  void maybe_commit() { if(++pending_ >= batch_limit) commit_all(); }

  // ---- news items ----
  void item_line(const std::string &day, const std::string &line, const std::string &src, int64_t off) {
    json j = json::parse(line, nullptr, false);
    if(!j.is_object()) return;
    std::string id = jstr(j, "id");
    if(id.empty()) return;
    DayCtx *c = day_ctx(day);
    if(!c) return;
    std::string eid = osaid::news_item(day, id);
    auto it = c->items.find(id);
    if(it == c->items.end()) {
      int64_t addr = c->st->find(eid);
      if(addr) {
        ItemState st = load_item_state(*c, addr);
        it = c->items.emplace(id, st).first;
      }
    }
    std::vector<std::string> apis = jstrs(j, "apis"), symbols = jstrs(j, "symbols");
    if(apis.empty() && !jstr(j, "api").empty()) apis.push_back(jstr(j, "api"));
    std::string rating = jstr(j, "rating"), rule = jstr(j, "rating_rule");
    if(it != c->items.end() && src == it->second.src && off <= it->second.last_off) { skipped++; return; }
    if(it == c->items.end()) {
      std::vector<std::string> subjects0 = jstrs(j, "subjects");
      Route route = route_item(jstr(j, "title"), symbols, subjects0);
      std::unique_ptr<NewsItem> ip(route.branch == "world" ? new WorldStory : new NewsItem);
      NewsItem &i = *ip;
      i.branch = route.branch; i.route_rule = route.rule;
      i.event_id = eid; i.id = id; i.src = src; i.src_off = off;
      i.title = jstr(j, "title"); i.summary = jstr(j, "summary"); i.url = jstr(j, "url");
      i.publisher = jstr(j, "publisher"); i.publishers = jstrs(j, "publishers"); i.apis = apis;
      i.kind = jstr(j, "kind"); i.tags = jstrs(j, "tags"); i.symbols = symbols; i.subjects = jstrs(j, "subjects");
      i.published_us = iso_us(jstr(j, "time")); i.fetched_us = iso_us(jstr(j, "fetched"));
      i.time_us = i.published_us ? i.published_us : i.fetched_us;
      i.rating = rating; i.rule = rule; i.conf = jnum(j, "rating_conf");
      std::string sk = session_of(i.time_us, day);
      i.trades_in = trades_in(day, sk);
      i.narrative = narrate(i, sk);
      int si = session_index(sk);
      // the item hangs under its story (market) or its world event (world)
      std::vector<std::string> words = key_words_of(i.title, i.symbols);
      int64_t parent = 0;
      if(route.branch == "world") {
        parent = event_for(*c, day, i, route.category, words);
        if(parent) i.story = Ref{parent, c->events[parent].event.event_id};
        c->day.world_items++; c->world.items++;
      } else {
        std::string sym = !i.subjects.empty() ? i.subjects[0] : (!i.symbols.empty() ? i.symbols[0] : std::string("-"));
        parent = story_for(*c, day, i, sym, si, words);
        if(parent) i.story = Ref{parent, c->stories[parent].story.event_id};
        c->sess[si].items++;
      }
      if(!parent) return;
      i.narrative = narrate(i, sk);
      int64_t addr = c->st->append(i, parent);
      if(!addr) return;
      created++;
      if(route.branch == "world") link_world_item(*c, parent, i);
      std::set<std::string> subj(i.subjects.begin(), i.subjects.end()), seen;
      for(auto &t : symbols) {
        if(t.empty() || !seen.insert(t).second) continue;
        SymbolMention m;
        m.event_id = osaid::news_mention(eid, t); m.time_us = i.time_us; m.ticker = t;
        m.about = subj.count(t) ? 1 : 0; m.item = Ref{addr, eid}; m.src = src; m.src_off = off;
        m.narrative = narrate(m, i.title);
        if(c->st->append(m, addr, {t})) created++;
      }
      if(!rating.empty()) {
        Rating r;
        r.event_id = osaid::news_rating(eid, "rules"); r.time_us = i.time_us; r.rating = rating; r.rule = rule;
        r.by = "rules"; r.conf = i.conf; r.item = Ref{addr, eid}; r.src = src; r.src_off = off;
        r.narrative = narrate(r, "");
        if(c->st->append(r, addr)) created++;
      }
      c->day.items++;
      count_rating(c->day.explode, c->day.up_lot, c->day.up_little, c->day.down_little, c->day.down_lot, c->day.dumped, rating);
      count_rating(c->sess[si].explode, c->sess[si].up_lot, c->sess[si].up_little, c->sess[si].down_little,
                   c->sess[si].down_lot, c->sess[si].dumped, rating);
      if(!c->day.first_us || i.time_us < c->day.first_us) c->day.first_us = i.time_us;
      if(i.time_us > c->day.last_us) c->day.last_us = i.time_us;
      c->changed = true;
      ItemState st; st.addr = addr; st.apis = apis; st.symbols = symbols; st.rating = rating; st.rule = rule; st.title = i.title;
      st.item_symbols = i.symbols; st.item_subjects = i.subjects;
      st.fetched_us = i.fetched_us; st.src = src; st.last_off = off;
      c->items[id] = st;
      maybe_commit();
      return;
    }
    // the same item again: a version when its APIs, symbols or rating changed (the line's hash names it, so reading
    // the line again adds nothing)
    ItemState &st = it->second;
    std::vector<std::string> what;
    std::set<std::string> had(st.apis.begin(), st.apis.end());
    std::vector<std::string> new_apis;
    for(auto &a : apis) if(!had.count(a)) new_apis.push_back(a);
    if(!new_apis.empty()) what.push_back("now also from " + join(new_apis, " and "));
    std::set<std::string> hads(st.symbols.begin(), st.symbols.end());
    std::vector<std::string> new_syms;
    for(auto &t : symbols) if(!hads.count(t)) new_syms.push_back(t);
    if(!new_syms.empty()) what.push_back("now names " + join(new_syms));
    bool rated = !rating.empty() && rating != st.rating;
    if(rated) what.push_back("rated " + rating_words(rating) + " (was " + rating_words(st.rating) + ")");
    // 11/23/2026: the item's own lists are the line's (the store's merged line: its symbols grow, its subjects can
    // also shrink), rewritten whenever they differ; a body that outgrew its space moves to an overflow block
    std::vector<std::string> subjects = jstrs(j, "subjects");
    bool lists = symbols != st.item_symbols || subjects != st.item_subjects;
    if(what.empty() && !lists) { skipped++; return; }
    if(lists) set_item_lists(*c, st, symbols, subjects);
    // more symbols named (the store rewrites the merged line as it learns them): a mention for each; only a new API
    // or a new rating makes a version
    if(!new_syms.empty()) add_mentions(*c, st, eid, subjects, new_syms, off);
    if(src == st.src) st.last_off = std::max(st.last_off, off);
    if(new_apis.empty() && !rated) return;
    what.clear();
    if(!new_apis.empty()) what.push_back("now also from " + join(new_apis, " and "));
    if(rated) what.push_back("rated " + rating_words(rating) + " (was " + rating_words(st.rating) + ")");
    std::string veid = osaid::news_version(eid, osaid::hex16(osaid::fnv64(line)));
    if(c->st->find(veid)) { skipped++; return; }
    ItemVersion v;
    v.event_id = veid; v.time_us = iso_us(jstr(j, "fetched")); if(!v.time_us) v.time_us = iso_us(jstr(j, "time"));
    v.what = join(what, "; ", 10); v.apis = apis; v.symbols = symbols; v.rating = rating; v.rule = rule;
    v.item = Ref{st.addr, eid}; v.src = src; v.src_off = off;
    v.narrative = narrate(v);
    if(!c->st->append(v, st.addr)) return;
    created++;
    c->day.versions++;
    if(rated) {
      Rating r;
      r.event_id = osaid::news_rating(eid, "v:" + osaid::hex16(osaid::fnv64(line)).substr(0, 8)); r.time_us = v.time_us;
      r.rating = rating; r.rule = rule; r.by = "rules"; r.conf = jnum(j, "rating_conf"); r.item = Ref{st.addr, eid};
      r.src = src; r.src_off = off;
      r.narrative = narrate(r, st.rating);
      if(c->st->append(r, st.addr)) created++;
    }
    for(auto &a : new_apis) st.apis.push_back(a);
    if(!rating.empty()) { st.rating = rating; st.rule = rule; }
    c->changed = true;
    maybe_commit();
  }

  // The item's symbols and subjects set to its last line's and the object rewritten (its narrative with them): in
  // place while it fits, else its body moves to an overflow block (news_store.h: the object keeps its address, so
  // its links, its by_event entry and every reference to it stay as they are)
  bool set_item_lists(DayCtx &c, ItemState &st, const std::vector<std::string> &symbols,
                      const std::vector<std::string> &subjects) {
    std::unique_ptr<Object> o = c.st->read(st.addr);
    if(!o || (o->cls != CLS_ITEM && o->cls != CLS_WORLD_STORY)) return false;
    NewsItem &i = *(NewsItem *)o.get();
    i.symbols = symbols; i.subjects = subjects;
    std::string sk = session_of(i.time_us, c.day.date);
    i.narrative = narrate(i, sk);
    uint64_t moves = overflow_moves();
    if(!c.st->rewrite(i, false, true)) { item_lists_failed++; return false; }
    updated++;
    if(overflow_moves() != moves) item_overflows++;
    st.item_symbols = symbols; st.item_subjects = subjects;
    c.changed = true;
    maybe_commit();
    return true;
  }

  // Symbols named by more lines of the same fetch: a mention for each (about = in the naming line's subjects)
  void add_mentions(DayCtx &c, ItemState &st, const std::string &eid, const std::vector<std::string> &subjects,
                    const std::vector<std::string> &new_syms, int64_t off) {
    std::unique_ptr<Object> o = c.st->read(st.addr);
    if(!o || (o->cls != CLS_ITEM && o->cls != CLS_WORLD_STORY)) return;
    NewsItem &i = *(NewsItem *)o.get();
    for(auto &t : new_syms) {
      SymbolMention m;
      m.event_id = osaid::news_mention(eid, t); m.time_us = i.time_us; m.ticker = t;
      m.about = std::find(subjects.begin(), subjects.end(), t) != subjects.end() ? 1 : 0;
      m.item = Ref{st.addr, eid}; m.src = i.src; m.src_off = off; m.narrative = narrate(m, i.title);   // the line that named it
      if(!c.st->find(m.event_id) && c.st->append(m, st.addr, {t})) created++;
      st.symbols.push_back(t);
    }
    c.changed = true;
    maybe_commit();
  }

  ItemState load_item_state(DayCtx &c, int64_t addr) {
    ItemState st;
    st.addr = addr;
    std::unique_ptr<Object> o = c.st->read(addr);
    if(!o || (o->cls != CLS_ITEM && o->cls != CLS_WORLD_STORY)) return st;
    NewsItem *i = (NewsItem *)o.get();
    st.apis = i->apis; st.symbols = i->symbols; st.rating = i->rating; st.rule = i->rule; st.title = i->title;
    st.item_symbols = i->symbols; st.item_subjects = i->subjects;
    st.fetched_us = i->fetched_us; st.src = i->src; st.last_off = i->src_off;
    c.st->walk([&](Object &x, int depth) {     // later versions change what the item is now
      if(depth != 1) return;
      if(x.src == st.src) st.last_off = std::max(st.last_off, x.src_off);   // the last line applied
      if(x.cls == CLS_VERSION) {
        ItemVersion &v = (ItemVersion &)x;
        for(auto &a : v.apis) if(std::find(st.apis.begin(), st.apis.end(), a) == st.apis.end()) st.apis.push_back(a);
        for(auto &t : v.symbols) if(std::find(st.symbols.begin(), st.symbols.end(), t) == st.symbols.end()) st.symbols.push_back(t);
        if(!v.rating.empty()) { st.rating = v.rating; st.rule = v.rule; }
      }
    }, addr);
    return st;
  }

  // ---- the hot list's events (events.jsonl lines) ----
  void hot_line(const json &j, const std::string &src, int64_t off) {
    std::string ev = jstr(j, "event");
    const char *when_key = ev == "hot" ? "seen" : ev == "checked" ? "checked" : ev == "ordered" ? "ordered" :
                           ev == "requeued" ? "fresh_at" : "seen";
    int64_t when = iso_us(jstr(j, when_key));
    if(!when) { when = iso_us(jstr(j, "published")); when_key = "published"; }   // e.g. story_copy (no 'seen')
    if(!when) return;
    std::string day = et_day(when), key = jstr(j, "key"), sym = jstr(j, "symbol");
    DayCtx *c = day_ctx(day);
    if(!c) return;
    if(ev == "hot") {
      hot_entry(*c, day, j, when, src, off);
      return;
    }
    // an event on a hot entry: the entry's day is the event's or one of the three before it
    Ref hot = find_hot_entry(key, sym, day);
    std::string base = hot.empty() ? osaid::news_hot(day, key.empty() ? "?:" + sym : key) : hot.id;
    std::string eid = osaid::news_hot_part(base, ev, osaid::hex16(osaid::fnv64(jstr(j, when_key))).substr(0, 12));
    if(c->st->find(eid)) { skipped++; return; }
    HotEvent e;
    e.event_id = eid; e.time_us = when; e.event = ev; e.symbol = sym; e.rating = jstr(j, "rating");
    e.rating_after = jstr(j, "rating_after"); e.verdict = jstr(j, "verdict"); e.mode = jstr(j, "mode");
    e.shares = (int64_t)jnum(j, "shares"); e.stage = jstr(j, "stage"); e.hot = hot; e.src = src; e.src_off = off;
    e.narrative = narrate(e);
    int64_t parent = hot.addr && same_day(hot.id, day) ? hot.addr : c->sess[session_index(session_of(when, day))].addr;
    if(c->st->append(e, parent, {sym})) created++;
    if(ev == "checked" && !e.rating_after.empty() && e.rating_after != e.rating && !key.empty()) {
      std::string item_id = key.substr(0, key.find(':'));
      std::string item_day = hot_item_day(hot, day);
      std::string ieid = osaid::news_item(item_day, item_id);
      Rating r;
      r.event_id = osaid::news_rating(ieid, "check:" + osaid::hex16(osaid::fnv64(jstr(j, "checked"))).substr(0, 12));
      if(!c->st->find(r.event_id)) {
        r.time_us = when; r.rating = e.rating_after; r.by = "check"; r.item = Ref{0, ieid};
        if(item_day == day) r.item.addr = c->st->find(ieid);
        r.check = Ref{0, eid}; r.src = src; r.src_off = off;
        r.narrative = narrate(r, e.rating);
        int64_t rp = r.item.addr ? r.item.addr : c->sess[session_index(session_of(when, day))].addr;
        if(c->st->append(r, rp)) created++;
      }
    }
    c->changed = true;
    maybe_commit();
  }

  static bool same_day(const std::string &eid, const std::string &day) { return eid.compare(5, 10, day) == 0; }

  std::string hot_item_day(const Ref &hot, const std::string &fallback) {
    if(hot.empty()) return fallback;
    DayCtx *c = day_ctx(hot.id.substr(5, 10));
    if(!c) return fallback;
    std::unique_ptr<Object> o = c->st->read(hot.addr ? hot.addr : c->st->find(hot.id));
    if(o && o->cls == CLS_HOT) return ((HotEntry *)o.get())->item.id.substr(5, 10);
    return fallback;
  }

  // The hot entry a key (or, without a key, a symbol) names, in the day or the three before it
  Ref find_hot_entry(const std::string &key, const std::string &sym, const std::string &day) {
    for(int back = 0; back < 4; back++) {
      std::string d = add_days(day, -back);
      if(!fs::exists(day_dir(out, d) + "/objects.gxd") && back) continue;
      DayCtx *c = day_ctx(d);
      if(!c) continue;
      int64_t a = 0;
      if(!key.empty()) a = c->st->find_hot(key);
      else if(!sym.empty()) {
        std::vector<int64_t> v = c->st->find_symbol(sym, CLS_HOT);
        if(!v.empty()) a = v.back();
      }
      if(a) {
        std::unique_ptr<Object> o = c->st->read(a);
        if(o) {
          if(d != day) return Ref{0, o->event_id};       // another day's object: by its event id only
          return Ref{a, o->event_id};
        }
      }
    }
    return Ref();
  }

  int64_t hot_entry(DayCtx &c, const std::string &day, const json &j, int64_t when, const std::string &src, int64_t off) {
    std::string key = jstr(j, "key"), sym = jstr(j, "symbol");
    if(key.empty()) return 0;
    std::string eid = osaid::news_hot(day, key);
    int64_t have = c.st->find_hot(key);
    if(have) { skipped++; return have; }
    HotEntry h;
    h.event_id = eid; h.key = key; h.symbol = sym; h.time_us = when; h.src = src; h.src_off = off;
    h.rating = jstr(j, "rating"); h.rule = jstr(j, "rule"); h.conf = jnum(j, "conf");
    h.published_us = iso_us(jstr(j, "published")); h.seen_us = when; h.rated_us = iso_us(jstr(j, "rated"));
    std::string item_day = h.published_us ? et_day(h.published_us) : day;
    std::string ieid = osaid::news_item(item_day, key.substr(0, key.find(':')));
    h.item = Ref{0, ieid};
    if(item_day == day) h.item.addr = c.st->find(ieid);
    fill_facts(h, j);
    h.narrative = narrate(h);
    int si = session_index(session_of(when, day));
    int64_t a = c.st->append(h, c.sess[si].addr, {sym}, key);
    if(!a) return 0;
    created++;
    c.day.hot++; c.sess[si].hot++;
    c.changed = true;
    maybe_commit();
    return a;
  }

  static void fill_facts(HotEntry &h, const json &j) {
    double price = jnum(j, "price");
    if(price <= 0) return;
    auto f = j.find("facts");
    const json &fx = f != j.end() && f->is_object() ? *f : j;
    h.price = price; h.avg_volume = jnum(j, "avg_volume", jnum(fx, "avg_volume"));
    h.float_shares = jnum(j, "float_shares", jnum(fx, "float_shares"));
    h.short_float = jnum(j, "short_float", jnum(fx, "short_float"));
    h.market_cap = jnum(j, "market_cap", jnum(fx, "market_cap"));
    h.runway_months = jnum(fx, "runway_months");
    h.liquidity = jstr(j, "liquidity");
    h.run_prob = jnum(j, "run_prob", -1);
    h.queued = j.contains("fresh_at") ? 1 : 0;
    h.fresh_at_us = iso_us(jstr(j, "fresh_at"));
    h.requeued_for = jstr(j, "requeued_for");
    h.facts = 1;
  }

  // ---- hot list snapshots (hot_list.json): the entries' facts and instant checks ----
  void hot_snapshot(const json &doc, int64_t when) {
    auto items = doc.find("items");
    if(items == doc.end() || !items->is_array()) return;
    for(auto &j : *items) {
      if(!j.is_object()) continue;
      std::string key = jstr(j, "key");
      int64_t seen = iso_us(jstr(j, "seen"));
      if(key.empty() || !seen) continue;
      std::string day = et_day(seen);
      DayCtx *c = day_ctx(day);
      if(!c) continue;
      int64_t a = c->st->find_hot(key);
      if(!a) a = hot_entry(*c, day, j, seen, "hot/hot_list.json", -1);
      if(!a) continue;
      std::unique_ptr<Object> o = c->st->read(a);
      if(!o || o->cls != CLS_HOT) continue;
      HotEntry &h = *(HotEntry *)o.get();
      if(!h.facts && jnum(j, "price") > 0) {
        fill_facts(h, j);
        h.narrative = narrate(h);
        if(c->st->rewrite(h)) updated++;
        c->changed = true;
      }
      auto ck = j.find("check");
      if(ck == j.end() || !ck->is_object() || jstr(*ck, "verdict").empty()) continue;
      const json &k = *ck;
      json q = k.contains("quote") && k["quote"].is_object() ? k["quote"] : json::object();
      std::string sig = jstr(k, "verdict") + "|" + jstr(k, "rating_after") + "|" + jstr(k, "points") + "|" +
                        (k.contains("reasons") ? k["reasons"].dump() : "") + "|" + jstr(q, "time");
      int64_t at = iso_us(jstr(j, "checked"));
      if(!at) at = iso_us(jstr(q, "time"));
      if(!at) at = when;
      std::string cday = et_day(at);
      std::string eid = osaid::news_hot_part(h.event_id, "check", osaid::hex16(osaid::fnv64(sig)).substr(0, 12));
      DayCtx *cc = day_ctx(cday);
      if(!cc || cc->st->find(eid)) continue;
      InstantCheck x;
      x.event_id = eid; x.time_us = at; x.symbol = h.symbol; x.verdict = jstr(k, "verdict");
      x.rating_before = h.rating; x.rating_after = jstr(k, "rating_after"); x.points = jnum(k, "points");
      x.reasons = jstrs(k, "reasons"); x.quote_source = jstr(q, "source"); x.quote_last = jnum(q, "last");
      x.quote_vwap = jnum(q, "vwap"); x.quote_volume = jnum(q, "volume"); x.quote_us = iso_us(jstr(q, "time"));
      x.seconds = jnum(k, "seconds", jnum(j, "check_sec")); x.provisional = k.value("provisional", false) ? 1 : 0;
      x.provisional_why = jstr(k, "provisional_why"); x.src = "hot/hot_list.json";
      x.hot = Ref{cday == day ? a : 0, h.event_id};
      x.narrative = narrate(x);
      int64_t parent = cday == day ? a : cc->sess[session_index(session_of(at, cday))].addr;
      if(cc->st->append(x, parent, {h.symbol})) created++;
      cc->changed = true;
      maybe_commit();
    }
  }

  // ---- runner snapshots (runners.json) ----
  void runners_snapshot(const json &doc, int64_t when) {
    int64_t t = iso_us(jstr(doc, "time"));
    if(!t) t = when;
    auto rs = doc.find("runners");
    if(rs == doc.end() || !rs->is_array()) return;
    std::string day = et_day(t);
    DayCtx *c = day_ctx(day);
    if(!c) return;
    for(auto &r : *rs) {
      if(!r.is_object()) continue;
      std::string sym = jstr(r, "Ticker"), phase = jstr(r, "Phase");
      if(phase.empty()) phase = jstr(doc, "phase");
      if(sym.empty()) continue;
      std::string eid = osaid::news_runner(day, sym, phase);
      double gain = jnum(r, "Gain_Pct");
      int64_t a = c->st->find(eid);
      if(a) {
        std::unique_ptr<Object> o = c->st->read(a);
        if(!o || o->cls != CLS_RUNNER) continue;
        Runner &x = *(Runner *)o.get();
        if(t <= x.last_us) { skipped++; continue; }
        x.last_us = t; x.seen++; x.gain_pct = gain; x.best_gain_pct = std::max(x.best_gain_pct, gain);
        x.last = jnum(r, "Last"); x.session_volume = jnum(r, "Session_Volume");
        x.narrative = narrate(x);
        if(c->st->rewrite(x)) updated++;
        c->changed = true;
        continue;
      }
      Runner x;
      x.event_id = eid; x.time_us = t; x.symbol = sym; x.phase = phase; x.reasons = jstr(r, "Runner_Reasons");
      x.score = jnum(r, "Runner_Score"); x.gain_pct = gain; x.best_gain_pct = gain; x.last = jnum(r, "Last");
      x.prev_close = jnum(r, "Prev_Close"); x.session_volume = jnum(r, "Session_Volume");
      x.first_us = t; x.last_us = t; x.seen = 1; x.src = "hot/runners.json";
      std::vector<int64_t> ms = c->st->find_symbol(sym, CLS_MENTION);
      for(auto it = ms.rbegin(); it != ms.rend() && x.items.size() < 5; ++it) {
        std::unique_ptr<Object> m = c->st->read(*it);
        if(m && m->time_us <= t) x.items.push_back(((SymbolMention *)m.get())->item.id);
      }
      x.narrative = narrate(x);
      int si = session_index(session_of(t, day));
      if(c->st->append(x, c->sess[si].addr, {sym})) { created++; c->day.runners++; c->sess[si].runners++; }
      c->changed = true;
    }
    maybe_commit();
  }

  // ---- technical check snapshots from the session list archives ----
  void tech_day(const std::string &day) {
    std::string arch = data + "/screeners/sip/reports/archive";
    std::error_code ec;
    if(!fs::is_directory(arch, ec)) return;
    std::string ymd = day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2);
    std::vector<std::string> files;
    for(auto &e : fs::directory_iterator(arch, ec)) {
      std::string n = e.path().filename().string();
      if(n.rfind("sip_daytrade_top10_", 0) != 0 || n.size() < 40 || n.substr(n.size() - 4) != ".csv") continue;
      if(n.find("_" + ymd + "_") == std::string::npos) continue;
      files.push_back(e.path().string());
    }
    std::sort(files.begin(), files.end());
    DayCtx *c = nullptr;
    for(auto &f : files) {
      std::string n = fs::path(f).filename().string();
      std::string rest = n.substr(19, n.size() - 19 - 4);          // <phase>_<YYYYmmdd>_<HHMMSS>
      size_t u = rest.find('_');
      if(u == std::string::npos) continue;
      std::string phase = rest.substr(0, u), stamp = rest.substr(u + 1);
      if(phase != "pre" && phase != "regular" && phase != "post" && phase != "night") continue;
      if(processed_.count(f)) continue;
      processed_.insert(f);
      std::ifstream in(f);
      std::string line;
      if(!std::getline(in, line)) continue;
      std::vector<std::string> head = csv_split(line);
      std::map<std::string, size_t> col;
      for(size_t i = 0; i < head.size(); i++) col[head[i]] = i;
      if(!col.count("Tech_Checks") || !col.count("Ticker")) continue;
      struct tm tt = {};
      sscanf(stamp.c_str(), "%4d%2d%2d_%2d%2d%2d", &tt.tm_year, &tt.tm_mon, &tt.tm_mday, &tt.tm_hour, &tt.tm_min, &tt.tm_sec);
      tt.tm_year -= 1900; tt.tm_mon -= 1; tt.tm_isdst = -1;
      int64_t at = (int64_t)mktime(&tt) * 1000000;
      if(!c) c = day_ctx(day);
      if(!c) return;
      auto get = [&](const std::vector<std::string> &row, const char *k) {
        auto it = col.find(k);
        return it != col.end() && it->second < row.size() ? row[it->second] : std::string();
      };
      while(std::getline(in, line)) {
        std::vector<std::string> row = csv_split(line);
        std::string sym = get(row, "Ticker"), checks = get(row, "Tech_Checks");
        if(sym.empty() || checks.empty()) continue;
        std::vector<int64_t> hots = c->st->find_symbol(sym, CLS_HOT);
        int64_t hot = 0;
        for(int64_t h : hots) { std::unique_ptr<Object> o = c->st->read(h); if(o && o->time_us <= at) hot = h; }
        if(!hot) continue;                      // a technical check is kept for a stock with news on the hot list
        std::string eid = osaid::news_tech(day, phase, stamp, sym);
        if(c->st->find(eid)) { skipped++; continue; }
        std::unique_ptr<Object> ho = c->st->read(hot);
        TechCheckSnapshot t;
        t.event_id = eid; t.time_us = at; t.symbol = sym; t.phase = phase; t.run_stamp = stamp; t.list = phase;
        t.rank = (int64_t)atof(get(row, "DT_Rank").c_str()); t.checks = checks;
        t.pass = get(row, "Tech_Pass") == "True" ? 1 : 0; t.passed = get(row, "Tech_Passed");
        t.reasons = get(row, "Tech_Reasons"); t.refusal = get(row, "Tech_Refusal");
        t.score = atof(get(row, phase == "regular" ? "Day_Trade_Score" : "Session_Score").c_str());
        if(t.score == 0) t.score = atof(get(row, "Day_Trade_Score").c_str());
        t.news_points = atof(get(row, "News_Points").c_str()); t.tech_points = atof(get(row, "Tech_Points").c_str());
        t.hot = Ref{hot, ho ? ho->event_id : ""};
        t.decision = "@" + osaid::learn_decision(day, phase, stamp, sym);
        t.src = fs::path(f).filename().string(); t.src_off = 0;
        t.narrative = narrate(t);
        if(c->st->append(t, hot, {sym})) { created++; c->day.techs++; c->changed = true; }
      }
      maybe_commit();
    }
  }

  // ---- line sources ----
  struct Source { uint64_t id = 0, offset = 0; int64_t mtime = 0; };
  bool day_open_failed_ = false;                 // 11/11/2026: set by day_ctx() when a day will not open
  std::map<std::string, long long> held_logged_;

  // Reads the new whole lines of a file (a line without its newline waits); fn(line, offset)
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
      if(!line.empty()) {
        day_open_failed_ = false;
        fn(line, (int64_t)here);
        // 11/11/2026: a day that would not open: stop at this line, keep it for the next pass
        if(day_open_failed_) { pos = here; break; }
        n++;
      }
      if(g_stop) break;
    }
    s.offset = pos;
    return n;
  }

  // 11/20/2026: the old data/news/store tree only when there is no db/news/store at all (a stale copy of the old tree
  // had a fraction of the archived days' items: 08/10-08/17 rebuilt with 244 of 613)
  std::string store_file(const std::string &day) {
    std::error_code ec;
    if(fs::exists(db + "/news/store", ec)) return db + "/news/store/" + day + "/news.jsonl";
    return data + "/news/store/" + day + "/news.jsonl";
  }

  void store_day(const std::string &day) {
    std::string f = store_file(day);
    std::string src = "store/" + day + "/news.jsonl";
    std::error_code ec;
    if(!fs::exists(f, ec)) {                     // an archived day: in a rebuild (--backfill) its db/news/archive/<day>*.gz
      if(!backfilling_) return;
      int64_t off = 0;
      day_jsonl_lines(db, data, day, [&](const std::string &l) { item_line(day, l, "archive/" + day, off); off += (int64_t)l.size() + 1; });
      return;
    }
    read_lines(f, [&](const std::string &l, int64_t off) { item_line(day, l, src, off); });
  }

  void events_file() {
    std::string f = osadb::Pick(db + "/news/hot/events.jsonl", data + "/news/hot/events.jsonl");
    read_lines(f, [&](const std::string &l, int64_t off) {
      json j = json::parse(l, nullptr, false);
      if(j.is_object()) hot_line(j, "hot/events.jsonl", off);
    });
  }

  void snapshot_files() {
    for(const char *name : {"hot_list.json", "runners.json"}) {
      std::string f = osadb::Pick(db + "/news/hot/" + name, data + "/news/hot/" + name);
      int64_t mt = osaplat::file_mtime_us(f);
      if(mt < 0) continue;
      Source &s = sources_[f];
      if(s.mtime == mt) continue;
      std::ifstream in(f);
      json j = json::parse(in, nullptr, false);
      if(j.is_discarded()) continue;          // mid-write: the next pass
      s.mtime = mt;
      if(std::string(name) == "hot_list.json") hot_snapshot(j, mt); else runners_snapshot(j, mt);
    }
  }

  // A past day's hot events and snapshots, as osa_ingest kept them
  size_t realtime_day(const std::string &day) {
    osadb::DayReader r;
    if(!r.Open(realtime, day, db + "/realtime")) return 0;
    r.WaitIdle();
    size_t n = 0;
    r.Poll([&](const osadb::RecordHeader &h, const std::string &line) {
      json j = json::parse(line, nullptr, false);
      if(!j.is_object()) return;
      if(h.kind == osadb::KIND_HOT_ENTRY || h.kind == osadb::KIND_HOT_EVENT) hot_line(j, "realtime/" + day, (int64_t)h.src_off);
      else if(h.kind == osadb::KIND_HOT_STATE) hot_snapshot(j, h.event_us);
      else if(h.kind == osadb::KIND_HOT_DELTA) {          // 12/09: the entries new or changed since the record before
        json up = {{"items", j.contains("upsert") && j["upsert"].is_array() ? j["upsert"] : json::array()}};
        hot_snapshot(up, h.event_us);
      }
      else if(h.kind == osadb::KIND_RUNNERS) runners_snapshot(j, h.event_us);
      else return;
      n++;
    });
    return n;
  }

  // ---- passes ----
  // The news store appends an item to the day it was published, up to its keep_days (STORE_KEEP_DAYS) back, and
  // writes a merged line again when it learns a new symbol: an older day's file keeps growing. A day file is closed
  // once its day is older than that (the store refuses such items and archives the day); until then it is followed.
  static const int STORE_KEEP_DAYS = 90;

  static std::string first_open_day(const std::string &today) { return add_days(today, -(STORE_KEEP_DAYS - 1)); }

  std::vector<std::string> store_days(const std::string &today) {
    std::set<std::string> out = {add_days(today, -1), today};
    std::string first = first_open_day(today);
    std::error_code ec;
    for(const std::string &root : {db + "/news/store", data + "/news/store"}) {
      if(!fs::is_directory(root, ec)) continue;
      if(root == data + "/news/store" && fs::is_directory(db + "/news/store", ec)) continue;   // the old tree: only alone
      for(auto &e : fs::directory_iterator(root, ec)) {
        std::string d = e.path().filename().string();
        if(d.size() == 10 && d[4] == '-' && d[7] == '-' && d >= first && d <= today) out.insert(d);
      }
    }
    return std::vector<std::string>(out.begin(), out.end());
  }

  // A day's database: written in var (out) while its store file is open, then closed (see nightly)
  void close_day(const std::string &day) {
    auto it = days_.find(day);
    if(it == days_.end()) return;
    finish(*it->second);
    it->second->st->close();
    days_.erase(it);
  }

  void calendar_file(const std::string &day) {
    std::string f = calendar_root() + "/" + day + "/calendar.jsonl";
    std::string src = "calendar/" + day + "/calendar.jsonl";
    read_lines(f, [&](const std::string &l, int64_t off) { calendar_line(day, l, src, off); });
  }

  // ---- the reaction-fill pass (rule fill:1): the moves of each Reaction / MarketReaction window from the bar store
  // (osa_market, $OSAvar/osa_market: minute/<day>/ and daily/), read once the window is over. A minute window's move
  // = the close at its end over the price at its start (the close of the bar the start falls in, else the first
  // bar's open), in percent; the volume = the bars' volume. next_day = the next trading day's close over the day's
  // close (daily bars). A window with no bars is 'n' (NaN for good); a window not over yet stays '.'.
  int64_t fill_now_us() const {
    const char *t = getenv("OSA_NEWS_DB_TEST_NOW_US");      // tests only (never set in production)
    return t && *t ? atoll(t) : now_us();
  }

  struct BarCache {
    std::string root;
    std::map<std::string, std::unique_ptr<osamkt::BarStore>> minute;   // day -> store (nullptr = none)
    std::unique_ptr<osamkt::BarStore> daily;
    bool daily_tried = false;
    std::map<std::pair<std::string, std::string>, std::vector<osamkt::Bar>> bars;   // (day or "daily", symbol)
    osamkt::BarStore *minute_store(const std::string &day) {
      auto it = minute.find(day);
      if(it != minute.end()) return it->second.get();
      auto s = std::make_unique<osamkt::BarStore>();
      std::string err;
      if(!fs::exists(root + "/minute/" + day + "/bars.gxd") || !s->open(root + "/minute/" + day, day, false, err)) s.reset();
      return (minute[day] = std::move(s)).get();
    }
    osamkt::BarStore *daily_store() {
      if(!daily_tried) {
        daily_tried = true;
        daily = std::make_unique<osamkt::BarStore>();
        std::string err;
        if(!fs::exists(root + "/daily/bars.gxd") || !daily->open(root + "/daily", "daily", false, err)) daily.reset();
      }
      return daily.get();
    }
    const std::vector<osamkt::Bar> *of(const std::string &day, const std::string &sym, bool is_daily) {
      auto key = std::make_pair(is_daily ? std::string("daily") : day, sym);
      auto it = bars.find(key);
      if(it != bars.end()) return &it->second;
      osamkt::BarStore *st = is_daily ? daily_store() : minute_store(day);
      std::vector<osamkt::Bar> v;
      if(st && osamkt::read_retry(*st, sym, is_daily ? osamkt::KIND_DAILY : osamkt::KIND_MINUTE, 0, v) != 0) v.clear();
      return &(bars[key] = std::move(v));
    }
  };

  // ---- the story vectors (frozen spec v1, news_vector_spec.h; DataReel 7.4 only): built when a MarketStory /
  // WorldEvent root is made, from its first item and the bars before it, in the same commit as the root ----
  std::unique_ptr<BarCache> ctx_bars_;          // reset every pass (new bars), the bar store opened read only
  BarCache &ctx_bars() {
    if(!ctx_bars_) { ctx_bars_.reset(new BarCache); ctx_bars_->root = var + "/osa_market"; }
    return *ctx_bars_;
  }

  // The symbol's market before t: prior move (last close vs the day before's close), gap (the day's first bar open
  // vs that close), relative volume (the day's volume so far / the 20-day average), price; NaN when not known
  void market_before(const std::string &sym, int64_t t_us, const std::string &day, double &prior, double &gap,
                     double &rvol, double &price) {
    const double nan = std::numeric_limits<double>::quiet_NaN();
    prior = gap = rvol = price = nan;
    BarCache &bc = ctx_bars();
    const std::vector<osamkt::Bar> *d = bc.of(day, sym, true), *m = bc.of(day, sym, false);
    int64_t dn = osamkt::ymd_int(day);
    double prev = nan, vsum = 0;
    int nv = 0;
    for(auto it = d->rbegin(); it != d->rend(); ++it) {
      if(it->t >= dn) continue;
      if(prev != prev) prev = it->c;
      if(nv < 20) { vsum += it->v; nv++; }
    }
    double first_open = nan, last_close = nan, vol = 0;
    int64_t ts = t_us / 1000000;
    for(auto &b : *m) {
      if(b.t + 60 > ts) break;                     // bars that closed before the item only
      if(first_open != first_open) first_open = b.o;
      last_close = b.c;
      vol += b.v;
    }
    if(prev == prev && prev > 0) {
      if(last_close == last_close) prior = (last_close / prev - 1.0) * 100.0;
      if(first_open == first_open) gap = (first_open / prev - 1.0) * 100.0;
    }
    if(nv > 0 && vsum > 0 && last_close == last_close) rvol = vol / (vsum / nv);
    price = last_close == last_close ? last_close : prev;
  }

  static unsigned label_index(const std::string &v, const std::vector<std::string> &choices) {
    for(size_t k = 0; k < choices.size(); k++) if(choices[k] == v) return (unsigned)k;
    return (unsigned)choices.size();
  }

  size_t vectors_added = 0;

  // The root's vector member (body version 2, news_objects.h): built from its first item before the root is written,
  // so the record carries it; the day's .vix gets the same bytes once the root has its address (index_root_vector)
  static std::string pack_vec(const std::vector<unsigned char> &member, const unsigned tags[3], size_t total) {
    std::string v((const char *)member.data(), member.size());
    for(int k = 0; k < 3; k++) v.append((const char *)&tags[k], 4);
    v.resize(total, '\0');
    return v;
  }

  void make_story_vec(DayCtx &c, const std::string &day, const NewsItem &i, const std::string &sym, int si, MarketStory &m) {
#ifdef OSA_NEWS_VECTORS
    if(!c.st->vix_market) return;
    newsvec::MarketInput in;
    in.title = i.title; in.rating = i.rating; in.kind = i.kind; in.tags = i.tags;
    std::vector<std::string> src;
    add_source(src, i.apis, i.publisher);
    in.sources = (double)src.size();
    in.session = newsvec::SESSIONS()[(size_t)si];
    in.et_minutes = (double)((i.time_us - day_start_us(day)) / 60000000);
    market_before(sym, i.time_us, day, in.prior_move_pct, in.gap_pct, in.rvol, in.price);
    std::vector<float> v = newsvec::market_vector(in);
    std::vector<unsigned char> member;
    if(c.st->vix_market->MakeMember(v.data(), member) != datareel::gxv_NO_ERROR)
      throw std::runtime_error(day + ": the market vector member could not be made");
    unsigned tags[3] = {(unsigned)si, label_index(i.kind, newsvec::KINDS()), (unsigned)osamkt::ymd_int(day)};
    m.vec = pack_vec(member, tags, MarketStory::vec_bytes());
#else
    (void)c; (void)day; (void)i; (void)sym; (void)si; (void)m;
#endif
  }

  void make_event_vec(DayCtx &c, const std::string &day, const NewsItem &i, WorldEvent &ev) {
#ifdef OSA_NEWS_VECTORS
    if(!c.st->vix_world) return;
    newsvec::WorldInput in;
    in.title = i.title; in.category = ev.category; in.scheduled = ev.scheduled != 0; in.regions = ev.regions;
    std::vector<std::string> src;
    add_source(src, i.apis, i.publisher);
    in.sources = (double)src.size();
    std::string sess = session_of(i.time_us, day);
    in.session = sess;
    in.et_minutes = (double)((i.time_us - day_start_us(day)) / 60000000);
    double g, r, p;
    market_before("SPY", i.time_us, day, in.spy_move_pct, g, r, p);
    market_before("QQQ", i.time_us, day, in.qqq_move_pct, g, r, p);
    market_before("VIXY", i.time_us, day, in.vixy_move_pct, g, r, p);
    std::vector<float> v = newsvec::world_vector(in);
    std::vector<unsigned char> member;
    if(c.st->vix_world->MakeMember(v.data(), member) != datareel::gxv_NO_ERROR)
      throw std::runtime_error(day + ": the world vector member could not be made");
    unsigned tags[3] = {label_index(sess, newsvec::SESSIONS()), label_index(ev.category, newsvec::CATEGORIES()),
                        (unsigned)osamkt::ymd_int(day)};
    ev.vec = pack_vec(member, tags, WorldEvent::vec_bytes());
#else
    (void)c; (void)day; (void)i; (void)ev;
#endif
  }

  // The root's member into the day's index under its address (the same bytes the record holds)
  void index_root_vector(DayCtx &c, bool world, int64_t root, const std::string &vec) {
#ifdef OSA_NEWS_VECTORS
    datareel::gxVectorIndex *vix = world ? c.st->vix_world.get() : c.st->vix_market.get();
    if(!vix || vec.empty() || vix->Contains(root)) return;
    size_t ms = vix->MemberSize();
    if(vec.size() < ms + 12) return;
    unsigned tags[4] = {0, 0, 0, 0};
    memcpy(tags, vec.data() + ms, 12);
    datareel::gxvError e = vix->InsertMember(root, (const unsigned char *)vec.data(), (unsigned)ms, tags);
    if(e != datareel::gxv_NO_ERROR)
      throw std::runtime_error(c.day.date + ": " + (world ? "world" : "market") + " vector insert failed (" + std::to_string((int)e) + ")");
    vectors_added++;
#else
    (void)c; (void)world; (void)root; (void)vec;
#endif
  }

  static bool parse_bar_ref(const std::string &ref, std::string &sym, std::string &tf, int64_t &from, int64_t &to) {
    std::vector<std::string> p;
    std::stringstream ss(ref);
    for(std::string x; std::getline(ss, x, ':');) p.push_back(x);
    if(p.size() != 5 || p[0] != "osa_market") return false;
    sym = p[1]; tf = p[2]; from = atoll(p[3].c_str()); to = atoll(p[4].c_str());
    return true;
  }

  // One window: 'y' (move / volume set), 'n' (no bars), '.' (not over yet)
  char fill_window(BarCache &bc, const std::string &ref, int64_t now, double &move, double &vol) {
    std::string sym, tf; int64_t from = 0, to = 0;
    move = vol = std::numeric_limits<double>::quiet_NaN();
    if(!parse_bar_ref(ref, sym, tf, from, to)) return 'n';
    std::string day = et_day(from);
    if(tf == "1d") {
      day = add_days(day, -1);                              // the reference starts at the event day's next midnight
      std::string next = next_trading(day);
      if(now < day_start_us(next, 20) + 120000000LL) return '.';            // the next session's bars are final
      const std::vector<osamkt::Bar> *b = bc.of(day, sym, true);
      int64_t dn = osamkt::ymd_int(day), nn = osamkt::ymd_int(next);
      double c0 = std::numeric_limits<double>::quiet_NaN(), c1 = c0;
      for(auto &x : *b) { if(x.t <= dn) c0 = x.c; if(x.t == nn) c1 = x.c; }
      if(c0 != c0 || c1 != c1 || c0 <= 0) return 'n';
      move = (c1 / c0 - 1.0) * 100.0;
      return 'y';
    }
    if(now < to + 120000000LL) return '.';                 // two minutes after the window: its last bar is in
    const std::vector<osamkt::Bar> *b = bc.of(day, sym, false);
    double start = std::numeric_limits<double>::quiet_NaN(), end = start, v = 0;
    int64_t fs_ = from / 1000000, ts = to / 1000000;
    bool any = false;
    for(auto &x : *b) {
      if(x.t <= fs_ && x.t + 60 > fs_) start = x.c;        // the bar the start falls in
      if(x.t + 60 <= fs_) continue;
      if(x.t >= ts) break;
      if(start != start) start = x.o;                       // no bar at the start: the first bar after it
      if(x.t + 60 <= ts) { end = x.c; any = true; }
      v += x.v;
    }
    if(!any || start != start || start <= 0) return 'n';
    move = (end / start - 1.0) * 100.0;
    vol = v;
    return 'y';
  }

  // The day's Reaction / MarketReaction objects (their parents: the market stories and the world events)
  void scan_reactions(DayCtx &c, bool retry_no_bars = false) {
    if(c.reactions_scanned && !retry_no_bars) return;
    c.reactions_scanned = true;
    auto open_ = [&](const std::string &fill, size_t n) {
      return fill.size() != n || fill.find('.') != std::string::npos || (retry_no_bars && fill.find('n') != std::string::npos);
    };
    std::vector<int64_t> parents;
    for(int i = 0; i < 5; i++) {
      std::unique_ptr<Object> so = c.sess[i].addr ? c.st->read(c.sess[i].addr) : nullptr;   // the stored links
      for(int64_t a = so ? so->first_child : 0; a;) {
        std::unique_ptr<Object> o = c.st->read(a);
        if(!o) break;
        if(o->cls == CLS_MARKET_STORY) parents.push_back(a);
        a = o->next;
      }
    }
    std::unique_ptr<Object> w = c.world.addr ? c.st->read(c.world.addr) : nullptr;
    for(int64_t a = w ? w->first_child : 0; a;) {
      std::unique_ptr<Object> o = c.st->read(a);
      if(!o) break;
      if(o->cls == CLS_WORLD_EVENT) parents.push_back(a);
      a = o->next;
    }
    for(int64_t p : parents) {
      std::unique_ptr<Object> po = c.st->read(p);
      for(int64_t a = po ? po->first_child : 0; a;) {
        std::unique_ptr<Object> o = c.st->read(a);
        if(!o) break;
        if(o->cls == CLS_REACTION) {
          auto &r = *(Reaction *)o.get();
          if(open_(r.fill, r.bars.size())) c.reactions_open.insert(a);
        } else if(o->cls == CLS_MARKET_REACTION) {
          auto &r = *(MarketReaction *)o.get();
          if(open_(r.fill, r.bars.size())) c.reactions_open.insert(a);
        }
        a = o->next;
      }
    }
  }

  template <class R> bool fill_object(BarCache &bc, R &r, std::vector<double> *volumes, int64_t now, bool retry) {
    if(r.fill.size() != r.bars.size()) r.fill.assign(r.bars.size(), '.');
    r.moves.resize(r.bars.size(), std::numeric_limits<double>::quiet_NaN());
    if(volumes) volumes->resize(r.bars.size(), std::numeric_limits<double>::quiet_NaN());
    bool changed = false;
    for(size_t k = 0; k < r.bars.size(); k++) {
      if(r.fill[k] != '.' && !(retry && r.fill[k] == 'n')) continue;
      double mv, vol;
      char f = fill_window(bc, r.bars[k], now, mv, vol);
      if(f == '.' || f == r.fill[k]) continue;            // not over yet, or still no bars
      r.fill[k] = f; r.moves[k] = mv;
      if(volumes) (*volumes)[k] = vol;
      changed = true;
    }
    return changed;
  }

  size_t reactions_filled = 0;

  // Fills the day's open reactions whose windows are over; returns the objects rewritten
  // retry_no_bars: the windows read as 'n' are read again (bars a later fetch added: the nightly step, before a day's
  // export and before it closes; --backfill)
  size_t fill_reactions(const std::string &day, int64_t now, bool retry_no_bars = false) {
    if(!fs::exists(day_dir(out, day) + "/objects.gxd")) return 0;
    DayCtx *c = day_ctx(day);
    if(!c) return 0;
    scan_reactions(*c, retry_no_bars);
    BarCache bc;
    bc.root = var + "/osa_market";
    size_t n = 0;
    for(auto it = c->reactions_open.begin(); it != c->reactions_open.end() && !g_stop;) {
      std::unique_ptr<Object> o = c->st->read(*it);
      bool done = true, changed = false;
      if(o && o->cls == CLS_REACTION) {
        auto &r = *(Reaction *)o.get();
        changed = fill_object(bc, r, &r.volumes, now, retry_no_bars);
        done = r.fill.find('.') == std::string::npos;
        if(changed) { r.filled_us = now; r.narrative = narrate(r); }
      } else if(o && o->cls == CLS_MARKET_REACTION) {
        auto &r = *(MarketReaction *)o.get();
        changed = fill_object(bc, r, nullptr, now, retry_no_bars);
        done = r.fill.find('.') == std::string::npos;
        if(changed) { r.filled_us = now; r.narrative = narrate(r); }
      }
      if(changed) {
        o->body_ver = 0;                                   // written as body version 2 (fill, filled_us)
        if(c->st->rewrite(*o, true)) { n++; updated++; c->changed = true; }
        maybe_commit();
      }
      it = done ? c->reactions_open.erase(it) : std::next(it);
    }
    reactions_filled += n;
    return n;
  }

  // The open days' pass, at most every OSA_NEWS_REACTION_EVERY seconds (default 300): every day from the trading
  // day before today (its next_day window closes today) through today
  int64_t last_fill_us_ = 0;
  void fill_open_days() {
    int64_t now = fill_now_us();
    const char *e = getenv("OSA_NEWS_REACTION_EVERY");
    int64_t every = (e && *e ? atoll(e) : 300) * 1000000LL;
    if(last_fill_us_ && now - last_fill_us_ < every) return;
    last_fill_us_ = now;
    // every day from the trading day before today through today (a Monday: Friday, Saturday, Sunday, Monday: the
    // weekend's stories wait for Monday's session for their next_day window; 11/14 fix: the weekend days were left)
    std::string today = et_day(now);
    std::string p = add_days(today, -1);
    for(int i = 0; i < 10 && !trading(p); i++) p = add_days(p, -1);
    for(std::string d = p; d <= today; d = add_days(d, 1)) fill_reactions(d, now);
  }

  void once() {
    std::string today = et_day(now_us()), yesterday = add_days(today, -1);
    ctx_bars_.reset();                         // the story vectors read the bars as they are now
    for(auto &d : calendar_days(today)) calendar_file(d);     // first: the day's stories and events link to them
    for(auto &d : store_days(today)) store_day(d);
    if(const char *t = getenv("OSA_NEWS_DB_TEST_THROW_ONCE")) {      // tests only: a pass that fails half way
      std::error_code ec;
      if(*t && fs::remove(t, ec)) throw std::runtime_error("test: a pass failed half way");
    }
    events_file();
    snapshot_files();
    tech_day(yesterday); tech_day(today);
    fill_open_days();
    commit_all();
  }

  void backfill(const std::string &from, const std::string &to) {
    backfilling_ = true;
    for(std::string d = from; d <= to && !g_stop; d = add_days(d, 1)) {
      size_t before = created;
      ctx_bars_.reset();
      calendar_file(d);
      store_day(d);
      size_t rt = realtime_day(d);
      tech_day(d);
      size_t rf = fill_reactions(d, fill_now_us(), true);
      commit_all();
      std::cerr << "osa_news_db: " << d << ": " << (created - before) << " objects (" << rt << " realtime records read, "
                << rf << " reactions filled)\n";
    }
  }

  // ---- sources.json: how far each file was read (saved after the commit; re-reading adds nothing anyway) ----
  void load_state() {
    std::ifstream in(state_path_);
    json j = json::parse(in, nullptr, false);
    if(!j.is_object()) return;
    for(auto &s : j["sources"]) {
      Source x; x.id = s.value("id", 0ULL); x.offset = s.value("offset", 0ULL); x.mtime = s.value("mtime", 0LL);
      sources_[s.value("path", "")] = x;
    }
    for(auto &p : j["processed"]) if(p.is_string()) processed_.insert(p.get<std::string>());
  }

  void save_state() {
    json j; j["sources"] = json::array(); j["processed"] = json::array();
    for(auto &kv : sources_) j["sources"].push_back({{"path", kv.first}, {"id", kv.second.id}, {"offset", kv.second.offset},
                                                     {"mtime", kv.second.mtime}});
    for(auto &p : processed_) j["processed"].push_back(p);
    std::string tmp = state_path_ + ".tmp";
    { std::ofstream o(tmp); o << j.dump(1) << "\n"; }
    osaplat::durable_replace(tmp, state_path_, out);
  }

private:
  osaoodb::ReplRoot repl_;
  std::map<std::string, std::unique_ptr<DayCtx>> days_;
  std::map<std::string, Source> sources_;
  std::set<std::string> processed_;
  std::string state_path_;
  osaplat::ProcessLock lock_;
  size_t pending_ = 0;
  uint64_t use_ = 0;
  size_t committed_ = 0;
  int64_t last_commit_us_ = 0, last_beat_us_ = 0, started_us_ = now_us();
};

// Export, import and round trip: news_export.h
static std::string export_root(const std::string &db) { return db + "/news/export"; }

// ----------------------------------------------------------- //
// Parity against the JSONL and osa_ingest's realtime day
// ----------------------------------------------------------- //
// 11/20/2026: the day's JSONL as the news store keeps it: db/news/store/<day>/news.jsonl while the day is open, then its
// archive db/news/archive/<day>*.gz; the old data/news/store tree only when there is no db/news/store at all (a stale
// copy of the old tree there once made 08/21's parity count 123 items of its 344)
static void day_jsonl_lines(const std::string &db, const std::string &data, const std::string &day,
                            const std::function<void(const std::string &)> &fn) {
  std::error_code ec;
  std::string store = db + "/news/store";
  if(!fs::exists(store, ec)) store = data + "/news/store";
  std::ifstream in(store + "/" + day + "/news.jsonl");
  std::string line;
  if(in) { while(std::getline(in, line)) fn(line); return; }
  std::string arch = db + "/news/archive";
  std::vector<std::string> gz;
  for(auto &e : fs::directory_iterator(arch, ec)) {
    std::string n = e.path().filename().string();
    if(n.compare(0, day.size(), day) == 0 && n.size() > 3 && n.compare(n.size() - 3, 3, ".gz") == 0) gz.push_back(e.path().string());
  }
  std::sort(gz.begin(), gz.end());
  for(auto &g : gz) {
    gzFile f = gzopen(g.c_str(), "rb");
    if(!f) continue;
    std::string buf, cur;
    char b[65536];
    int n;
    while((n = gzread(f, b, sizeof b)) > 0)
      for(int i = 0; i < n; i++) { if(b[i] == '\n') { fn(cur); cur.clear(); } else cur += b[i]; }
    if(!cur.empty()) fn(cur);
    gzclose(f);
  }
}

static int parity(const std::string &out, const std::string &data, const std::string &db, const std::string &realtime,
                  const std::string &day, bool quiet) {
  DayStore st;
  if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
  std::set<std::string> items, hot_keys;
  std::map<std::string, size_t> events, mentions_by;     // event type -> count; ticker -> mentions
  size_t mentions = 0;
  // the branches: every item routed once (one object per item id, with its rule) and in exactly one story / event
  std::map<std::string, size_t> item_count, by_rule;
  std::map<int64_t, int> cls_at;
  size_t not_in_story = 0, no_rule = 0, wrong_branch = 0, stories = 0, world_events = 0, merged = 0, links = 0,
         world_items = 0, market_items = 0;
  std::vector<std::string> bad;
  st.consistent([&]() {
    items.clear(); hot_keys.clear(); events.clear(); mentions_by.clear(); mentions = 0;
    item_count.clear(); by_rule.clear(); cls_at.clear(); bad.clear();
    not_in_story = no_rule = wrong_branch = stories = world_events = merged = links = world_items = market_items = 0;
    st.walk([&](Object &o, int) {
      cls_at[o.addr] = o.cls;
      if(o.cls == CLS_ITEM || o.cls == CLS_WORLD_STORY) {
        NewsItem &i = (NewsItem &)o;
        items.insert(i.id);
        item_count[i.id]++;
        by_rule[i.route_rule.empty() ? "(none)" : i.route_rule]++;
        if(i.route_rule.empty()) no_rule++;
        int pc = cls_at.count(o.parent) ? cls_at[o.parent] : 0;
        bool world = o.cls == CLS_WORLD_STORY;
        (world ? world_items : market_items)++;
        if(pc != (world ? CLS_WORLD_EVENT : CLS_MARKET_STORY) || i.story.addr != o.parent) {
          not_in_story++;
          if(bad.size() < 5) bad.push_back("not in one story: " + i.event_id);
        }
        if(i.branch != (world ? "world" : "market")) wrong_branch++;
      }
      else if(o.cls == CLS_MARKET_STORY) { stories++; if(!((MarketStory &)o).merged_into.empty()) merged++; }
      else if(o.cls == CLS_WORLD_EVENT) { world_events++; if(!((WorldEvent &)o).merged_into.empty()) merged++; }
      else if(o.cls == CLS_LINK || o.cls == CLS_WORLD_LINK) links++;
      else if(o.cls == CLS_HOT) hot_keys.insert(((HotEntry &)o).key);
      else if(o.cls == CLS_HOT_EVENT) events[((HotEvent &)o).event]++;
      else if(o.cls == CLS_MENTION) { mentions++; mentions_by[((SymbolMention &)o).ticker]++; }
    });
  });
  // the JSONL: every id and its symbols (the first line of an id, plus symbols named later)
  std::set<std::string> j_ids;
  std::map<std::string, std::set<std::string>> j_syms;
  std::vector<std::string> jl;
  day_jsonl_lines(db, data, day, [&](const std::string &l) { jl.push_back(l); });
  for(auto &line : jl) {
    json j = json::parse(line, nullptr, false);
    if(!j.is_object()) continue;
    std::string id = jstr(j, "id");
    if(id.empty()) continue;
    j_ids.insert(id);
    for(auto &t : jstrs(j, "symbols")) if(!t.empty()) j_syms[id].insert(t);
  }
  size_t j_mentions = 0;
  for(auto &kv : j_syms) j_mentions += kv.second.size();
  // osa_ingest's day
  std::set<std::string> r_items, r_hot;
  std::map<std::string, size_t> r_events;
  bool have_rt = false;
  osadb::DayReader r;
  if(r.Open(realtime, day, db + "/realtime")) {
    have_rt = true;
    r.WaitIdle();
    r.Poll([&](const osadb::RecordHeader &h, const std::string &p) {
      json j = json::parse(p, nullptr, false);
      if(!j.is_object()) return;
      if(h.kind == osadb::KIND_NEWS_ITEM) r_items.insert(jstr(j, "id"));
      else if(h.kind == osadb::KIND_HOT_ENTRY) r_hot.insert(jstr(j, "key"));
      else if(h.kind == osadb::KIND_HOT_EVENT) r_events[jstr(j, "event")]++;
    });
  }
  auto diff = [](const std::set<std::string> &a, const std::set<std::string> &b) {
    std::vector<std::string> o;
    std::set_difference(a.begin(), a.end(), b.begin(), b.end(), std::back_inserter(o));
    return o;
  };
  json rep;
  rep["day"] = day;
  rep["items"] = items.size(); rep["jsonl_items"] = j_ids.size();
  rep["items_missing_vs_jsonl"] = diff(j_ids, items).size(); rep["items_extra_vs_jsonl"] = diff(items, j_ids).size();
  rep["mentions"] = mentions; rep["jsonl_mentions"] = j_mentions;
  rep["hot_entries"] = hot_keys.size();
  rep["hot_events"] = events;
  if(have_rt) {
    rep["realtime_items"] = r_items.size();
    rep["items_missing_vs_realtime"] = diff(r_items, items).size();
    rep["items_extra_vs_realtime"] = diff(items, r_items).size();
    rep["realtime_hot_entries"] = r_hot.size();
    rep["hot_missing_vs_realtime"] = diff(r_hot, hot_keys).size();
    rep["realtime_hot_events"] = r_events;
    size_t ev_missing = 0;
    for(auto &kv : r_events) { size_t mine = events.count(kv.first) ? events[kv.first] : 0; if(mine < kv.second) ev_missing += kv.second - mine; }
    rep["hot_events_missing_vs_realtime"] = ev_missing;
  } else rep["realtime"] = "no realtime day";
  bool ok = j_ids == items && mentions == j_mentions && (!have_rt || (diff(r_items, items).empty() &&
                                                                      diff(r_hot, hot_keys).empty() &&
                                                                      rep["hot_events_missing_vs_realtime"] == 0));
  size_t routed_twice = 0;
  for(auto &kv : item_count) if(kv.second != 1) { routed_twice++; if(bad.size() < 5) bad.push_back("routed " + std::to_string(kv.second) + " times: " + kv.first); }
  rep["branches"] = {{"market_items", market_items}, {"world_items", world_items}, {"stories", stories},
                     {"world_events", world_events}, {"merged", merged}, {"links", links}, {"by_rule", by_rule},
                     {"items_not_in_exactly_one_story", not_in_story}, {"items_routed_more_than_once", routed_twice},
                     {"items_without_a_rule", no_rule}, {"items_in_the_wrong_branch", wrong_branch}, {"examples", bad}};
  ok = ok && not_in_story == 0 && routed_twice == 0 && no_rule == 0 && wrong_branch == 0;
  rep["match"] = ok;
  if(!quiet) std::cout << rep.dump() << "\n";
  return ok ? 0 : 1;
}

// ----------------------------------------------------------- //
// main
// ----------------------------------------------------------- //

static void usage() {
  std::cout << "osa_news_db: the news object database (shadow beside osa_ingest)\n"
               "  --once | --follow | --backfill FROM [TO]\n"
               "    (a rebuild: --backfill into a scratch --out, --check / --parity there, then --export and\n"
               "     --import each day into the live tree; README \"Rebuilding days\". Never --out the live tree.)\n"
               "  --fill-reactions DAY [TO]   read the bar store into the days' Reaction / MarketReaction moves\n"
               "  --reactions DAY             the day's reaction fill as JSON (filled, no bars, pending, symbols)\n"
               "  --similar EVENT_ID [--k 20] [--days 30] [--same-session]   the nearest past stories / world events\n"
               "                              by the story vectors (each root's vector member; market.vix / world.vix)\n"
               "  --repl-fill FROM [TO]        the replication root (db/objrepl/news) filled from these day stores\n"
               "  --repl-apply-spool IN --into OUT [--apply-secs N]   the standby: the IN spool (osa_repl_hub copy) into OUT\n"
               "  --repl-check DAY --into OUT  this day's export (--out) against the copy's: equal byte for byte\n"
               "  --vector EVENT_ID | --vectors-digest DAY | --rebuild-vectors DAY   a stored vector; the indexes'\n"
               "                              logical digests; the indexes rebuilt from the roots' members (writer lock)\n"
               "  --export DAY [--to FILE] | --import DAY --from FILE --into DIR | --roundtrip DAY\n"
               "  --check DAY [--no-links] [--links-budget SECS]   the day is sound; the links out of it (budget 120 s)\n"
               "  --parity DAY | --dump DAY | --stats DAY\n"
               "  --keys DAY   every index entry in key order (the standard key: <index> TAB <40 key bytes hex> TAB <address>)\n"
               "  --query --event ID | --query --symbol T [--days N] | --query --hot KEY [--day DAY]\n"
               "  --stories SYMBOL --since T --until T | --world [--category C] --since T --until T\n"
               "    (T: YYYY-MM-DD, 'YYYY-MM-DD HH:MM' ET, or an ISO UTC time; JSON lines, news_lookup.h)\n"
               "  options: --data DIR --var DIR --db DIR --out DIR --root REALTIME_DIR\n";
}

// ----------------------------------------------------------- //
// Round trip, the nightly step, publishing and retention
// ----------------------------------------------------------- //
static std::string news_export_path(const std::string &db, const std::string &day) {
  return export_path(export_root(db), day);
}

// The published (read only) copy of a day: <db>/news/oodb/YYYY/MM/DD
static std::string published_dir(const std::string &db, const std::string &day) { return day_dir(db + "/news/oodb", day); }

static bool has_export(const std::string &db, const std::string &day) {
  std::error_code ec;
  (void)ec;
  return !existing_export(news_export_path(db, day)).empty();
}

// The nightly step (cron: osa_news_db --nightly, after midnight ET; a running --follow writer does it when asked).
//   yesterday: exported (written once; a changed text gets .vN beside it) and its database published to db/news/oodb
//   (a copy: replaced at its close, while late lines still change the day)
//   a day whose store file closed (older than STORE_KEEP_DAYS): its final export (round trip checked), its database
//   published, then its working copy in var removed. The JSONL is never removed here: the store's own archive() does
//   that at the same age, once nothing can be appended.
// 11/20/2026 (review of the 08/18-08/21 empty exports: an unreadable tree walked as 0 objects, exported empty,
// published over the good copy and its working copy removed): what must hold before a day is exported, published or
// removed. '' = go on; else why not (the day is left exactly as it is, the nightly reports it and exits 1):
//   the day is sound (--check: the tree's walk finds every committed object);
//   a day whose JSONL has items has NewsItems in its tree;
//   the published copy, when there is one, holds no more objects than this one.
static std::string nightly_guard(const std::string &dir, const std::string &published, const std::string &day,
                                 const std::string &db, const std::string &data) {
  DayStore st;
  if(!st.open(dir, day, false)) return "the day will not open to be checked";
  std::string bad = st.check();
  if(!bad.empty()) return "not sound: " + bad;
  uint64_t objects = st.commit ? st.commit->objects : 0, items = 0;
  st.consistent([&]() { items = 0; st.walk([&](Object &o, int) { if(o.cls == CLS_ITEM || o.cls == CLS_WORLD_STORY) items++; }); });
  size_t jsonl = 0;
  day_jsonl_lines(db, data, day, [&](const std::string &l) { if(!l.empty()) jsonl++; });
  if(jsonl && !items) return "the JSONL has items but the tree holds no NewsItem or WorldStory";
  if(fs::exists(published + "/objects.gxd")) {
    DayStore pub;
    if(pub.open(published, day, false) && pub.commit && pub.commit->objects > objects)
      return "the published copy holds " + std::to_string(pub.commit->objects) + " objects, this one " + std::to_string(objects);
  }
  return "";
}

static int nightly(Writer &w, const std::string &today, json &report, int republish_days = 7) {
  int rc = 0;
  report = json::object();
  report["today"] = today;
  report["days"] = json::array();
  auto one = [&](const std::string &d, bool closing) {
    json r = {{"day", d}, {"closing", closing}};
    // the reaction fill's last word on the day before it is exported: windows over are read, 'n' read again
    r["reactions_filled"] = w.fill_reactions(d, w.fill_now_us(), true);
    w.commit_all();
    w.close_day(d);
    std::string dir = day_dir(w.out, d), text, why, written;
    if(!fs::exists(dir + "/objects.gxd")) { r["skipped"] = "no database"; report["days"].push_back(r); return; }
    std::string held = nightly_guard(dir, published_dir(w.db, d), d, w.db, w.data);
    if(!held.empty()) {
      r["refused"] = held;                      // nothing exported, published or removed
      rc = 1;
      std::cerr << "osa_news_db: nightly " << d << ": REFUSED: " << r.dump() << "\n";
      report["days"].push_back(r);
      return;
    }
    bool ok = round_trip(dir, d, w.var, text, why);
    if(ok) ok = write_export(text, news_export_path(w.db, d), export_root(w.db), written);
    if(ok) r["export"] = written;
    osadb::LastCopy() = osadb::CopyStats();
    if(ok && !osadb::PublishDir(dir, published_dir(w.db, d), &why)) ok = false;
    if(ok) {
      r["published"] = published_dir(w.db, d);
      r["bytes_copied"] = osadb::LastCopy().copied;    // a reflink clone writes no data
      r["bytes_cloned"] = osadb::LastCopy().cloned;
    }
    if(ok && closing) {
      std::error_code ec;
      fs::remove_all(dir, ec);
      r["working_copy_removed"] = !ec;
    }
    if(!ok) { r["error"] = why.empty() ? "export refused" : why; rc = 1; }
    std::cerr << "osa_news_db: nightly " << d << ": " << r.dump() << "\n";
    report["days"].push_back(r);
  };
  w.commit_all();
  one(add_days(today, -1), false);
  std::string first = Writer::first_open_day(today);
  std::error_code ec;
  std::vector<std::string> closed;               // working copies of days that are closed now
  for(auto &y : fs::directory_iterator(w.out, ec)) {
    if(!y.is_directory(ec) || y.path().filename().string().size() != 4) continue;
    for(auto &m : fs::directory_iterator(y.path(), ec))
      for(auto &dd : fs::directory_iterator(m.path(), ec)) {
        std::string d = y.path().filename().string() + "-" + m.path().filename().string() + "-" + dd.path().filename().string();
        if(d.size() == 10 && d < first) closed.push_back(d);
      }
  }
  std::sort(closed.begin(), closed.end());
  for(auto &d : closed) one(d, true);
  // 11/20/2026: the open days of the last REPUBLISH_DAYS (default 7) whose working copy changed since it was published
  // (late lines) are published again, so db/news/oodb stays current (no export: that is written at the day's close)
  report["republished"] = json::array();
  for(auto &y : fs::directory_iterator(w.out, ec)) {
    if(!y.is_directory(ec) || y.path().filename().string().size() != 4) continue;
    for(auto &m : fs::directory_iterator(y.path(), ec))
      for(auto &dd : fs::directory_iterator(m.path(), ec)) {
        std::string d = y.path().filename().string() + "-" + m.path().filename().string() + "-" + dd.path().filename().string();
        if(d.size() != 10 || d < first || d >= add_days(today, -1) || d < add_days(today, -republish_days)) continue;
        std::string dir = day_dir(w.out, d), pub = published_dir(w.db, d);
        if(!fs::exists(dir + "/objects.gxd")) continue;
        uint64_t wo = 0, ws = 0, po = 0, ps = 0;
        w.commit_all();
        w.close_day(d);                         // a --follow writer holds its open days: closed first (it reopens on demand)
        bool read = false;
        { DayStore a; if(a.open(dir, d, false) && a.commit) { wo = a.commit->objects; ws = a.commit->last_seq; read = true; } }
        if(!read) { report["republished"].push_back(json{{"day", d}, {"error", "the working copy will not open to be read"}}); rc = 1; continue; }
        { DayStore b; if(fs::exists(pub + "/objects.gxd") && b.open(pub, d, false) && b.commit) { po = b.commit->objects; ps = b.commit->last_seq; } }
        if(wo == po && ws == ps) continue;
        json r = {{"day", d}, {"objects", wo}, {"published_had", po}};
        std::string held = nightly_guard(dir, pub, d, w.db, w.data), why;
        if(!held.empty()) { r["refused"] = held; rc = 1; }
        else if(!osadb::PublishDir(dir, pub, &why)) { r["error"] = why; rc = 1; }
        std::cerr << "osa_news_db: nightly republish " << d << ": " << r.dump() << "\n";
        report["republished"].push_back(r);
      }
  }
  return rc;
}

#ifdef OSA_NEWS_VECTORS
// The gxvmember config of a branch's roots: the member right after the body version (record offset: the object
// header, the NewsLinks, the u16 body version), then its 3 tags (u32 each); tag 3 is 0
static std::string vec_member_config(bool world) {
  size_t off = (size_t)OBJ_HEAD + sizeof(NewsLinks) + 2;
  size_t ms = 12 + 4 * (world ? newsvec::WORLD_DIM() : newsvec::MARKET_DIM());
  return "member=offset:" + std::to_string(off) + " tags=offset:" + std::to_string(off + ms) + ",offset:" +
         std::to_string(off + ms + 4) + ",offset:" + std::to_string(off + ms + 8) + ",-";
}

// A day folder's market.vix and world.vix rebuilt from its roots' vector members (gxvRebuildFromMembers: every
// record in address order, the same file on every node): after an --import, on a copy, or by hand. The caller holds
// the day's lock (no writer). 0, or 1 with why.
static int rebuild_vectors(const std::string &dir, std::string &why, unsigned long long records[2]) {
  for(int k = 0; k < 2; k++) {
    std::string br = k ? "world" : "market", f = dir + "/" + br + ".vix", spec = newsvec::spec_id(br);
    datareel::gxVectorIndex like;
    std::string tmp;
    datareel::gxvError e;
    if(fs::exists(f)) e = like.Open(f.c_str(), datareel::gxDBASE_READONLY, spec.c_str());
    else {
      tmp = f + ".like";
      e = like.Create(tmp.c_str(), (unsigned)(k ? newsvec::WORLD_DIM() : newsvec::MARKET_DIM()), datareel::gxvFLOAT32,
                      datareel::gxvL2, 16, spec.c_str());
    }
    if(e != datareel::gxv_NO_ERROR) { why = f + ": no index header to rebuild from (" + std::to_string((int)e) + ")"; return 1; }
    records[k] = 0;
    int rc = datareel::gxvRebuildFromMembers(dir + "/objects.gxd", f, like, vec_member_config(k == 1), records[k], why);
    like.Close();
    std::error_code ec;
    if(!tmp.empty()) fs::remove(tmp, ec);
    if(rc != 0) { why = f + ": " + why; return 1; }
  }
  return 0;
}
#endif

// The day's reaction fill (read only): windows filled / no bars / pending, and the symbols the bar store had no bars
// for (every window of theirs read and none found)
static int reactions_report(const std::string &out, const std::string &day) {
  DayStore st;
  if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
  size_t nr = 0, nm = 0, y = 0, n = 0, pend = 0, old = 0;
  std::map<std::string, std::pair<int, int>> sym;          // symbol -> (windows with bars, windows without)
  std::vector<int64_t> todo = {st.commit->root};
  auto count = [&](const std::string &s, const std::string &fill, size_t k) {
    char f = k < fill.size() ? fill[k] : '.';
    if(f == 'y') { y++; sym[s].first++; } else if(f == 'n') { n++; sym[s].second++; } else pend++;
  };
  while(!todo.empty()) {
    int64_t a = todo.back(); todo.pop_back();
    for(; a;) {
      std::unique_ptr<Object> o = st.read(a);
      if(!o) break;
      if(o->cls == CLS_REACTION) {
        auto &r = *(Reaction *)o.get();
        nr++; if(r.version() < 2) old++;
        for(size_t k = 0; k < r.bars.size(); k++) count(r.symbol, r.fill, k);
      } else if(o->cls == CLS_MARKET_REACTION) {
        auto &r = *(MarketReaction *)o.get();
        nm++; if(r.version() < 2) old++;
        size_t nw = r.windows.size();
        for(size_t k = 0; k < r.bars.size(); k++) count(nw ? r.instruments[std::min(k / nw, r.instruments.size() - 1)] : "", r.fill, k);
      }
      if(o->first_child) todo.push_back(o->first_child);
      a = o->next;
    }
  }
  json j;
  std::vector<std::string> none;
  size_t with = 0;
  for(auto &kv : sym) { if(kv.second.first) with++; else if(kv.second.second) none.push_back(kv.first); }
  j["day"] = day; j["reactions"] = nr; j["market_reactions"] = nm; j["body_v1"] = old;
  j["windows"] = {{"filled", y}, {"no_bars", n}, {"pending", pend}};
  j["symbols"] = sym.size(); j["symbols_with_bars"] = with; j["symbols_without_bars"] = none.size();
  j["symbols_without_bars_list"] = none;
  std::cout << j.dump() << "\n";
  return 0;
}

int main(int argc, char **argv) {
  osaplat::set_eastern_tz();
  std::string data, var, db, out, root, mode, day, to, from, into, event, symbol, hot, since, until, category;
  int republish_days = 7;                     // --nightly --republish-days N: the open days published again when changed
  int days = 30;
  bool no_links = false;
  int similar_k = 20;
  bool same_session = false;
  int links_budget = 120;
  std::string repl_root, repl_conf;
  int apply_secs = 10;
  std::vector<std::string> args(argv + 1, argv + argc);
  for(size_t i = 0; i < args.size(); i++) {
    const std::string &a = args[i];
    auto next = [&]() { return i + 1 < args.size() ? args[++i] : std::string(); };
    if(a == "--data") data = next();
    else if(a == "--var") var = next();
    else if(a == "--db") db = next();
    else if(a == "--out") out = next();
    else if(a == "--root") root = next();
    else if(a == "--once" || a == "--follow" || a == "--query" || a == "--nightly") mode = a.substr(2);
    else if(a == "--republish-days") republish_days = std::max(0, atoi(next().c_str()));
    else if(a == "--fill-reactions") { mode = "fill"; from = next(); if(i + 1 < args.size() && args[i + 1][0] != '-') to = next(); }
    else if(a == "--reactions") { mode = "reactions"; day = next(); }
    else if(a == "--similar") { mode = "similar"; event = next(); }
    else if(a == "--vector") { mode = "vector"; event = next(); }
    else if(a == "--rebuild-vectors") { mode = "rebuild_vectors"; day = next(); }
    else if(a == "--vectors-digest") { mode = "vectors_digest"; day = next(); }
    else if(a == "--k") similar_k = std::max(1, atoi(next().c_str()));
    else if(a == "--same-session") same_session = true;
    else if(a == "--backfill") { mode = "backfill"; from = next(); if(i + 1 < args.size() && args[i + 1][0] != '-') to = next(); }
    else if(a == "--export" || a == "--import" || a == "--roundtrip" || a == "--parity" || a == "--dump" || a == "--stats" ||
            a == "--check" || a == "--keys") {
      mode = a.substr(2); day = next();
    }
    else if(a == "--to") to = next();
    else if(a == "--from") from = next();
    else if(a == "--into") into = next();
    else if(a == "--event") event = next();
    else if(a == "--stories") { mode = "stories"; symbol = next(); }
    else if(a == "--world") mode = "world";
    else if(a == "--category") category = next();
    else if(a == "--since") since = next();
    else if(a == "--until") until = next();
    else if(a == "--symbol") symbol = next();
    else if(a == "--hot") hot = next();
    else if(a == "--day") day = next();
    else if(a == "--days") days = atoi(next().c_str());
    else if(a == "--no-links") no_links = true;
    else if(a == "--links-budget") links_budget = std::max(1, atoi(next().c_str()));
    else if(a == "--repl-fill") { mode = "repl_fill"; from = next(); if(i + 1 < args.size() && args[i + 1][0] != '-') to = next(); }
    else if(a == "--repl-apply-spool") { mode = "repl_apply_spool"; repl_root = next(); }   // one node per host
    else if(a == "--repl-check") { mode = "repl_check"; day = next(); }
    else if(a == "--repl-root") repl_root = next();
    else if(a == "--repl-conf") repl_conf = next();
    else if(a == "--apply-secs") apply_secs = std::max(1, atoi(next().c_str()));
    else if(a == "--help" || a == "-h") { usage(); return 0; }
    else { std::cerr << "osa_news_db: unknown argument " << a << "\n"; usage(); return 2; }
  }
  if(mode.empty()) { usage(); return 2; }
  if(data.empty()) { const char *e = getenv("OSA_DATA"); data = e && *e ? e : osaplat::home() + "/osa_data"; }
  if(var.empty()) { const char *e = getenv("OSAvar"); var = e && *e ? e : data + "/var"; }
  if(db.empty()) { const char *e = getenv("OSAdb"); db = e && *e ? e : data + "/db"; }
  if(out.empty()) out = var + "/osa_news_db/oodb";
  if(root.empty()) root = var + "/osa_monitor/realtime";
  signal(SIGINT, on_signal); signal(SIGTERM, on_signal);

  if(mode == "nightly") {
    std::string today = et_day(now_us());
    {
      Writer w(data, var, db, out, root);
      if(w.lock()) {
        w.once();
        json report;
        int rc = nightly(w, today, report, republish_days);
        report["rc"] = rc;
        w.close_all();
        std::cout << report.dump() << "\n";
        return rc;
      }
    }
    // the --follow writer holds the lock: it does the step when asked (the request file) and writes the result
    std::string req = out + "/nightly.request", res = out + "/nightly.result";
    std::error_code ec;
    fs::remove(res, ec);
    { std::ofstream o(req + ".tmp"); o << today << "\n" << republish_days << "\n"; }
    fs::rename(req + ".tmp", req, ec);
    for(int i = 0; i < 20 * 60 * 10 && !g_stop; i++) {         // up to 20 minutes
      if(fs::exists(res, ec)) {
        std::ifstream in(res);
        std::string t((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
        std::cout << t;
        json j = json::parse(t, nullptr, false);
        return j.is_object() && j.value("rc", 1) == 0 ? 0 : 1;
      }
      osaplat::sleep_ms(100);
    }
    std::cerr << "osa_news_db: the running writer did not do the nightly step in 20 minutes\n";
    return 1;
  }
  if(mode == "fill") {
    Writer w(data, var, db, out, root);
    if(!w.lock()) return 3;
    if(to.empty()) to = from;
    int64_t now = w.fill_now_us();
    size_t n = 0;
    for(std::string d = from; d <= to && !g_stop; d = add_days(d, 1)) n += w.fill_reactions(d, now);
    w.commit_all();
    w.close_all();
    std::cout << "osa_news_db: " << n << " reactions filled\n";
    return 0;
  }
  if(mode == "repl_fill") {                     // the replication root filled from the day stores (FROM [TO])
    Writer w(data, var, db, out, root);
    if(!w.lock()) return 3;
    if(!w.repl().enabled()) { std::cerr << "osa_news_db: no replication root: " << w.repl().why() << "\n"; return 2; }
    if(to.empty()) to = from;
    size_t n = 0, nd = 0;
    for(std::string d = from; d <= to && !g_stop; d = add_days(d, 1)) {
      DayStore st;
      if(!fs::exists(day_dir(out, d) + "/objects.gxd") || !st.open(day_dir(out, d), d, false)) continue;
      size_t k = repl_send_day(w.repl(), st);
      w.repl().commit();
      if(k) { n += k; nd++; }
    }
    int pr = w.repl().pump();
    std::cout << "osa_news_db: " << n << " objects of " << nd << " days in " << w.repl().root() << " (pump " << pr << ")\n";
    return w.repl().errors() ? 1 : 0;
  }
#ifdef OSA_NEWS_VECTORS
  ReplPost post = [](const std::string &stage, std::string &why) { unsigned long long nv[2] = {0, 0}; return rebuild_vectors(stage, why, nv); };
#else
  ReplPost post = nullptr;
#endif
  if(mode == "repl_apply_spool") {             // the standby's apply from its IN spool (osa_repl_hub copy)
    if(repl_root.empty() || into.empty()) { usage(); return 2; }
    return news_apply_spool("osa_news_db", repl_root, into, apply_secs, g_stop, NEWS_EXPORT_TAG, post);
  }
  if(mode == "repl_check") {                    // a day's export here (--out) against the copy's (--into)
    if(into.empty()) { usage(); return 2; }
    return repl_check(out, into, day);
  }
  if(mode == "reactions") return reactions_report(out, day);
  if(mode == "vectors_digest") {                 // read only: each index's logical digest and live nodes
#ifdef OSA_NEWS_VECTORS
    json j = {{"day", day}};
    for(const char *br : {"market", "world"}) {
      DayStore st;
      datareel::gxVectorIndex vix;
      if(!open_vix({out}, day, br, st, vix)) { j[br] = nullptr; continue; }
      unsigned long long nodes = 0, d = vix.LogicalDigest(&nodes);
      char h[24];
      snprintf(h, sizeof(h), "%016llx", d);
      j[br] = {{"digest", h}, {"nodes", nodes}, {"live", vix.Count()}};
    }
    std::cout << j.dump() << "\n";
    return 0;
#else
    std::cerr << "osa_news_db: --vectors-digest needs the DataReel 7.4 vector index\n";
    return 2;
#endif
  }
  if(mode == "rebuild_vectors") {
#ifdef OSA_NEWS_VECTORS
    Writer w(data, var, db, out, root);
    if(!w.lock()) return 3;                     // the day's writer must not run (its lock)
    std::string why;
    unsigned long long n[2] = {0, 0};
    if(rebuild_vectors(day_dir(out, day), why, n)) { std::cerr << "osa_news_db: " << why << "\n"; return 1; }
    std::cout << "osa_news_db: " << day << ": market.vix " << n[0] << " stories, world.vix " << n[1] << " events, from the records\n";
    return 0;
#else
    std::cerr << "osa_news_db: --rebuild-vectors needs the DataReel 7.4 vector index\n";
    return 2;
#endif
  }
  if(mode == "vector") {                       // a story's / event's stored vector (the spec and the floats)
#ifdef OSA_NEWS_VECTORS
    if(event.compare(0, 5, "news:") != 0 || event.size() < 15) { std::cerr << "osa_news_db: not a news event id\n"; return 2; }
    std::string d = event.substr(5, 10), br = event.find(":world:") != std::string::npos ? "world" : "market";
    DayStore st;
    datareel::gxVectorIndex vix;
    if(!open_vix({out, db + "/news/oodb"}, d, br, st, vix)) { std::cerr << "osa_news_db: no " << br << ".vix for " << d << "\n"; return 2; }
    int64_t a = 0;
    st.consistent([&]() { a = st.find(event); });
    std::vector<float> v(vix.Dim());
    unsigned tags[4];
    if(!a || vix.Get(a, v.data(), tags) != datareel::gxv_NO_ERROR) { std::cerr << "osa_news_db: no vector for " << event << "\n"; return 2; }
    std::cout << json({{"event_id", event}, {"spec", vix.Spec()}, {"tags", {tags[0], tags[1], tags[2], tags[3]}},
                       {"vector", v}}).dump() << "\n";
    return 0;
#else
    std::cerr << "osa_news_db: --vector needs a build with the DataReel 7.4 vector index (OSA_DATAREEL_DIR)\n";
    return 2;
#endif
  }
  if(mode == "similar") {
#ifdef OSA_NEWS_VECTORS
    std::vector<std::string> roots = {out, db + "/news/oodb"};
    for(auto &h : similar(roots, event, (unsigned)similar_k, days, same_session))
      std::cout << json({{"event_id", h.event_id}, {"day", h.day}, {"kind", h.kind}, {"symbol", h.symbol},
                         {"category", h.category}, {"rating", h.rating}, {"title", h.title}, {"distance", h.distance},
                         {"summary", h.summary}, {"reaction", h.reaction}}).dump() << "\n";
    return 0;
#else
    std::cerr << "osa_news_db: --similar needs a build with the DataReel 7.4 vector index (OSA_DATAREEL_DIR)\n";
    return 2;
#endif
  }
  if(mode == "once" || mode == "follow" || mode == "backfill") {
    Writer w(data, var, db, out, root);
    if(!w.lock()) return 3;
    if(mode == "backfill") {
      if(to.empty()) to = from;
      w.backfill(from, to);
    } else if(mode == "once") w.once();
    else {
      int failed_passes = 0;
      while(!g_stop) {
        // one bad pass (an exception from a source line, a store read, a bar read) is logged and the next pass runs:
        // the writer keeps following (its offsets are saved only after a commit, so nothing is skipped)
        try {
          w.once();
          failed_passes = 0;
        } catch(const std::exception &e) {
          std::cerr << "osa_news_db: a pass failed: " << e.what() << " (rolled back; the next pass runs)\n";
          w.abandon_pass();
          failed_passes++;
        } catch(...) {
          std::cerr << "osa_news_db: a pass failed (unknown error; rolled back; the next pass runs)\n";
          w.abandon_pass();
          failed_passes++;
        }
        // the same failure pass after pass (a line that always fails): exit, so the news manager's supervisor and
        // proc_check see it, instead of a heartbeat that looks healthy while nothing is written
        if(failed_passes >= 20) {
          std::cerr << "osa_news_db: 20 passes failed in a row: exiting (the supervisor restarts the writer)\n";
          w.close_all();
          return 4;
        }
        w.passes_++;
        w.beat(w.passes_ == 1);
        std::string req = out + "/nightly.request";
        std::error_code ec;
        if(fs::exists(req, ec)) {                     // osa_news_db --nightly asked
          std::ifstream in(req);
          std::string today;
          std::getline(in, today);
          std::string rd;
          int rdays = std::getline(in, rd) && !rd.empty() ? std::max(0, atoi(rd.c_str())) : 7;
          fs::remove(req, ec);
          json report;
          int rc = 1;
          try { rc = nightly(w, today.size() == 10 ? today : et_day(now_us()), report, rdays); }
          catch(const std::exception &e) { report["error"] = e.what(); w.abandon_pass(); }
          catch(...) { report["error"] = "unknown error"; w.abandon_pass(); }
          report["rc"] = rc;
          std::string res = out + "/nightly.result";
          { std::ofstream o(res + ".tmp"); o << report.dump() << "\n"; }
          fs::rename(res + ".tmp", res, ec);
        }
        // 11/19/2026: the replication root's first fill, served by the writer that holds the root: ROOT/fill.request
        // lists days (YYYY-MM-DD, one a line); one day a pass is sent whole (every object, then its mark), the rest
        // written back; ROOT/fill.done gets a line per day sent (osa_objrepl.sh fill writes the request)
        if(w.repl().enabled()) {
          std::string fr = w.repl().root() + "/fill.request";
          if(fs::exists(fr, ec)) {
            std::vector<std::string> days;
            { std::ifstream in(fr); std::string d; while(std::getline(in, d)) if(d.size() >= 10) days.push_back(d.substr(0, 10)); }
            if(!days.empty()) {
              w.commit_all();
              std::string d = days.front();
              size_t n = 0;
              DayStore st;
              if(fs::exists(day_dir(out, d) + "/objects.gxd", ec) && st.open(day_dir(out, d), d, false)) {
                n = repl_send_day(w.repl(), st);
                w.repl().commit();
                w.repl().pump();
              }
              { std::ofstream o(w.repl().root() + "/fill.done", std::ios::app); o << d << " " << n << "\n"; }
              std::cerr << "osa_news_db: fill " << d << ": " << n << " objects to the replication root\n";
              days.erase(days.begin());
            }
            if(days.empty()) fs::remove(fr, ec);
            else {
              { std::ofstream o(fr + ".tmp"); for(auto &d : days) o << d << "\n"; }
              fs::rename(fr + ".tmp", fr, ec);
            }
          }
        }
        for(int i = 0; i < 20 && !g_stop; i++) osaplat::sleep_ms(100);
      }
    }
    w.close_all();
    std::cout << "osa_news_db: " << w.created << " objects added, " << w.updated << " updated, " << w.skipped
              << " already in";
    if(w.item_overflows || w.item_lists_failed)
      std::cout << " (items moved to an overflow block: " << w.item_overflows << ", lists not written: "
                << w.item_lists_failed << ")";
    std::cout << "\n";
    return 0;
  }
  if(mode == "export" || mode == "dump") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
    std::string text, why;
    if(!export_day(st, text, &why)) { std::cerr << "osa_news_db: " << why << "\n"; return 1; }
    if(mode == "dump") { std::cout << text; return 0; }
    std::string path = to.empty() ? news_export_path(db, day) : to;
    std::string written;
    if(!write_export(text, path, export_root(db), written)) return 1;
    std::cout << "osa_news_db: " << day << " exported to " << written << "\n";
    return 0;
  }
  if(mode == "import") {
    if(from.empty() || into.empty()) { usage(); return 2; }
    std::string text;
    {
      std::string rwhy;
      if(!read_export_file(from, text, &rwhy)) { std::cerr << "import refused: " << rwhy << "\n"; return 2; }
    }
    std::string why;
    // only into this program's own folders (or the tests' scratch folder), never a public one, and one import or
    // writer at a time: the folder's lock is the writer's (an import into the live database is refused)
    const char *t = getenv("OSA_NEWS_DB_TEST_EXPORTS");
    if(public_path(into) || !(inside(into, var + "/osa_news_db") || inside(into, out) || inside(into, db + "/news/oodb") ||
                              (t && *t && inside(into, t)))) {
      std::cerr << "osa_news_db: import refused: " << into << " is not under " << var << "/osa_news_db or " << db
                << "/news/oodb\n";
      return 2;
    }
    // the lock: the writer's own when the import goes into its folder (refused while it runs), else one beside the
    // target day folder (two imports of the same day)
    std::error_code ec;
    std::string lockf = inside(into, out) ? out + "/osa_news_db.lock" : fs::path(into).lexically_normal().string() + ".import.lock";
    fs::create_directories(fs::path(lockf).parent_path(), ec);
    osaplat::ProcessLock lk;
    if(!lk.try_lock(lockf)) {
      std::cerr << "osa_news_db: import refused: a writer or another import holds " << lockf << "\n";
      return 3;
    }
    int rc = import_day(text, day, into, why);
#ifdef OSA_NEWS_VECTORS
    if(!rc) {                                   // the day's indexes from the imported roots' vector members
      unsigned long long n[2] = {0, 0};
      if(rebuild_vectors(into, why, n)) rc = 1;
      else std::cout << "osa_news_db: " << day << ": vectors rebuilt from the records (market " << n[0] << ", world " << n[1] << ")\n";
    }
#endif
    if(rc) std::cerr << "osa_news_db: import refused: " << why << "\n";
    else std::cout << "osa_news_db: " << day << " imported into " << into << "\n";
    return rc;
  }
  if(mode == "roundtrip") {
    std::string text, why;
    bool same = round_trip(day_dir(out, day), day, var, text, why);
    if(!same && text.empty()) { std::cerr << "osa_news_db: round trip: " << why << "\n"; return why.rfind("no database", 0) == 0 ? 2 : 1; }
    std::cout << "osa_news_db: " << day << " round trip " << (same ? "OK" : "DIFFERENT") << " (" << text.size() << " bytes)"
              << (same ? "" : ": " + why) << "\n";
    return same ? 0 : 1;
  }
  if(mode == "check") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
    std::string why = st.check();
    if(!st.commit) { std::cerr << "osa_news_db: " << day << ": the day could not be opened again\n"; return 1; }
    // the links out of the day: every @event id resolved in the database it names (unresolved: WARN, not a failure:
    // the other databases are written on their own schedule)
    if(no_links) {
      std::cout << "osa_news_db: " << day << ": " << (why.empty() ? "sound (" + std::to_string(st.commit->objects) + " objects)" : why) << "\n";
      return why.empty() ? 0 : 1;
    }
    // the link walk's time budget (11/13: proc_check gives --check 180 s; a real day took 2.9 s): past it the rest
    // is not walked and the links line says partial
    auto t0 = std::chrono::steady_clock::now();
    bool partial = false;
    LinkChecker lc;
    lc.roots["news"] = {out, db + "/news/oodb"};
    lc.roots["news_learn"] = {var + "/osa_news_db/learn", db + "/news_learn/oodb"};
    lc.roots["learning"] = {db + "/learning/oodb", var + "/osa_learn_db/oodb"};
    LinkReport lr;
    st.consistent([&]() {
      lr = LinkReport();
      std::vector<int64_t> addrs;
      st.walk([&](Object &o, int) { addrs.push_back(o.addr); });
      partial = false;
      size_t n = 0;
      for(int64_t a : addrs) {
        if(++n % 2000 == 0 && std::chrono::steady_clock::now() - t0 > std::chrono::seconds(links_budget)) { partial = true; break; }
        std::unique_ptr<Object> o = st.read(a);
        if(o) lc.add(*o, lr);
      }
    });
    json lj = {{"references", lr.references}, {"resolved", lr.resolved}, {"unresolved", lr.unresolved},
               {"by_database", lr.by_database}, {"unresolved_by_database", lr.unresolved_by_database},
               {"missing", lr.missing}, {"partial", partial},
               {"seconds", std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count()}};
    std::string per;
    for(auto &kv : lr.unresolved_by_database) per += (per.empty() ? "" : ", ") + kv.first + " " + std::to_string(kv.second);
    std::cout << "osa_news_db: " << day << ": links " << lj.dump() << "\n";
    std::cout << "osa_news_db: " << day << ": " << (lr.unresolved || partial ? "WARN" : "OK") << " links"
              << (partial ? " (partial: past the " + std::to_string(links_budget) + " s budget)" : "") << ": " << lr.references
              << " references out of the day, " << lr.resolved << " resolved, " << lr.unresolved << " unresolved"
              << (per.empty() ? "" : " (" + per + ")") << "\n";
    for(auto &m : lr.missing) std::cout << "  missing " << m << "\n";
#ifdef OSA_NEWS_VECTORS
    {   // the story vectors: every MarketStory / WorldEvent root has one in its day's .vix (a WARN when not)
      size_t roots[2] = {0, 0}, have[2] = {0, 0}, nodes[2] = {0, 0};
      bool open_ok[2] = {false, false};
      for(int k = 0; k < 2; k++) {
        DayStore vst;
        datareel::gxVectorIndex vix;
        open_ok[k] = open_vix({out}, day, k ? "world" : "market", vst, vix);
        if(open_ok[k]) nodes[k] = (size_t)vix.Count();
        st.consistent([&]() {
          roots[k] = have[k] = 0;
          st.walk([&](Object &o, int) {
            if(o.cls != (k ? CLS_WORLD_EVENT : CLS_MARKET_STORY)) return;
            roots[k]++;
            if(open_ok[k] && vix.Contains(o.addr)) have[k]++;
          });
        });
      }
      bool vok = have[0] == roots[0] && have[1] == roots[1] && nodes[0] == roots[0] && nodes[1] == roots[1];
      std::cout << "osa_news_db: " << day << ": " << (vok ? "OK" : "WARN") << " vectors: market " << have[0] << " of "
                << roots[0] << " stories (" << nodes[0] << " in market.vix), world " << have[1] << " of " << roots[1]
                << " events (" << nodes[1] << " in world.vix)\n";
    }
#endif
    std::cout << "osa_news_db: " << day << ": " << (why.empty() ? "sound (" + std::to_string(st.commit->objects) + " objects)" : why) << "\n";
    return why.empty() ? 0 : 1;
  }
  if(mode == "parity") return parity(out, data, db, root, day, false);
  if(mode == "keys") {                          // 11/20/2026: the index walk (the cross-language test reads it with Python)
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
    std::string text;
    bool ok = st.consistent([&]() {
      text.clear();
      for(int i = 0; i < IX_N; i++) {
        size_t n = 0;
        st.index_walk(i, [&](const osakey::StdKey &k) {
          static const char *hx = "0123456789abcdef";
          text += INDEX_NAMES[i];
          text += '\t';
          for(size_t b = 0; b < osakey::KEY_BYTES; b++) { text += hx[k.k[b] >> 4]; text += hx[k.k[b] & 15]; }
          text += '\t' + std::to_string(osakey::value_of(k)) + '\n';
          n++;
        });
        text += "#count " + std::string(INDEX_NAMES[i]) + " " + std::to_string(n) + "\n";
      }
    });
    if(!ok) { std::cerr << "osa_news_db: " << day << ": not consistent\n"; return 1; }
    std::cout << text;
    return 0;
  }
  if(mode == "stats") {
    DayStore st;
    if(!st.open(day_dir(out, day), day, false)) { std::cerr << "osa_news_db: no database for " << day << "\n"; return 2; }
    std::map<std::string, size_t> n;
    st.consistent([&]() { n.clear(); st.walk([&](Object &o, int) { n[class_name(o.cls)]++; }); });
    json j(n);
    if(!st.commit) { std::cerr << "osa_news_db: " << day << ": the day could not be opened again\n"; return 1; }
    std::cout << json({{"day", day}, {"objects", st.commit->objects}, {"by_class", j}}).dump() << "\n";
    return 0;
  }
  if(mode == "stories" || mode == "world") {
    // a time: YYYY-MM-DD (ET midnight; --until: the end of that day), 'YYYY-MM-DD HH:MM' (ET), or ISO UTC with Z
    auto when = [&](const std::string &t, bool end) -> int64_t {
      if(t.empty()) return end ? now_us() : now_us() - 86400LL * 1000000;
      if(t.find('T') != std::string::npos) return iso_us(t);
      int hh = 0, mm = 0;
      if(t.size() >= 16) sscanf(t.c_str() + 11, "%d:%d", &hh, &mm);
      int64_t base = day_start_us(t.substr(0, 10), hh, mm);
      return t.size() < 16 && end ? day_start_us(add_days(t.substr(0, 10), 1)) - 1 : base;
    };
    int64_t f = when(since, false), u = when(until, true);
    std::vector<std::string> roots = {out, db + "/news/oodb"};
    std::vector<NewsHit> hits = mode == "stories" ? stories_by_symbol(roots, symbol, f, u) : world_events(roots, f, u, category);
    for(auto &h : hits)
      std::cout << json({{"event_id", h.event_id}, {"branch", h.branch}, {"kind", h.kind}, {"symbol", h.symbol},
                         {"category", h.category}, {"rating", h.rating}, {"title", h.title}, {"summary", h.summary},
                         {"first", iso_us_str(h.first_us)}, {"last", iso_us_str(h.last_us)}, {"items", h.items},
                         {"item_ids", h.item_ids}, {"day", h.day}}).dump() << "\n";
    return 0;
  }
  if(mode == "query") {
    std::vector<std::string> ds;
    if(!day.empty()) ds.push_back(day);
    else { std::string d = et_day(now_us()); for(int i = 0; i < days; i++) ds.push_back(add_days(d, -i)); }
    if(!event.empty() && day.empty()) { ds.clear(); ds.push_back(event.size() > 15 ? event.substr(5, 10) : ""); }
    for(auto &d : ds) {
      DayStore st;
      if(d.empty() || !st.open(day_dir(out, d), d, false)) continue;
      std::vector<int64_t> hits;
      st.consistent([&]() {
        hits.clear();
        if(!event.empty()) { int64_t a = st.find(event); if(a) hits.push_back(a); }
        else if(!hot.empty()) { int64_t a = st.find_hot(hot); if(a) hits.push_back(a); }
        else if(!symbol.empty()) { hits = st.find_symbol(symbol); std::reverse(hits.begin(), hits.end()); }
      });
      for(int64_t a : hits) {
        std::unique_ptr<Object> o = st.read(a);
        if(!o) continue;
        std::string text = o->narrative;
        if(o->cls == CLS_MENTION) {                // the finder: show the item it points to
          std::unique_ptr<Object> it = st.read(((SymbolMention *)o.get())->item.addr);
          if(it) text = it->narrative;
        }
        std::cout << d << "\t" << class_name(o->cls) << "\t" << o->event_id << "\t" << text << "\n";
      }
    }
    return 0;
  }
  usage();
  return 2;
}
