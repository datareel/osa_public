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
// news_repl.h: the news object databases (osa_news_db, osa_news_learn_db) in the replication (11/19/2026: the host's
// one DataReel 7.5 gxObjRepl node, osa_repl_hub; the writer spools through cpp/osa_oodb/osa_objrepl.h).
//
// One replicated object per news object. Its id is repl_id(day, event id) (63 bits, never 0), the same on every
// node. Its bytes are a 40-byte head, the story vector (market and world story roots only), then the object's line
// of the nightly text export (FORMAT.md) with the replicated ids as its local ids:
//
//   0  u32 magic "ONR1"     4  u32 head version (1)    8  u32 day yyyymmdd    12 u32 class id
//   16 i64 time_us          24 u64 seq (the day's append order)              32 u32 vector floats   36 u32 line bytes
//   40 float32[dim]         the vector member's floats (MarketStory 111, WorldEvent 99; none for the others)
//   40 + 4 dim              CLASS \t ID \t MEMBERS \t parent=ID|- \t NARRATIVE   (references to the same day as ids)
//
// Three classes: story_market (vector at 40, 111 floats), story_world (99) and objects (every other class), with
// "days" marks; in the host's one gxObjRepl node they are news-CLASS (osa_oodb/osa_repl_dbs.h: a B-tree on the day,
// the story vectors). The standby's apply (news_apply_spool) rebuilds a day from its objects with the export's own
// import (the lines in seq order, so parents come first), then the day's .vix files. The check compares the exports.
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_REPL_H
#define OSA_NEWS_REPL_H

#include <algorithm>
#include <csignal>
#include <functional>
#include <iostream>
#include <thread>
#ifndef _WIN32
#include <unistd.h>
#endif
#include <cstring>
#include <map>
#include <set>
#include <string>
#include <fcntl.h>
#include <unistd.h>
#include <vector>

#include "nlohmann/json.hpp"
#include "osa_platform.h"
#include "news_export.h"
#include "osa_objrepl.h"
#include "osa_dayrepl.h"   // swap_day, shared with the day databases

namespace newsdb {

const uint32_t REPL_MAGIC = 0x31524e4fu;   // "ONR1"
const uint32_t REPL_HEAD_VER = 1;
const uint32_t REPL_VEC_OFF = 40;

struct ReplHead {
  uint32_t magic, ver, day, cls;
  int64_t time_us;
  uint64_t seq;
  uint32_t dim, line_bytes;
};
static_assert(sizeof(ReplHead) == 40, "ReplHead is 40 bytes");

inline uint64_t repl_id(const std::string &day, const std::string &event_id) {
  uint64_t h = osaid::fnv64(day + "/" + event_id) & 0x7fffffffffffffffULL;
  return h ? h : 1;
}
inline uint32_t day_number(const std::string &day) {   // YYYY-MM-DD -> yyyymmdd
  return day.size() >= 10 ? (uint32_t)std::stoul(day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2)) : 0;
}
inline std::string day_text(uint32_t d) {
  char b[16];
  snprintf(b, sizeof(b), "%04u-%02u-%02u", d / 10000, d / 100 % 100, d % 100);
  return b;
}
inline const char *repl_db(int cls) {
  return cls == CLS_MARKET_STORY ? "story_market" : cls == CLS_WORLD_EVENT ? "story_world" : "objects";
}
inline unsigned repl_dim(int cls) {
#ifdef OSA_NEWS_VECTORS
  if(cls == CLS_MARKET_STORY) return (unsigned)newsvec::MARKET_DIM();
  if(cls == CLS_WORLD_EVENT) return (unsigned)newsvec::WORLD_DIM();
#endif
  (void)cls;
  return 0;
}
// The root's indexes (both nodes): the day of every object, the two story vectors
inline std::string repl_index() {
  std::string s = "day_objects:objects:B:8:4,day_market:story_market:B:8:4,day_world:story_world:B:8:4";
#ifdef OSA_NEWS_VECTORS
  s += ",vec_market:story_market:V:40:" + std::to_string(newsvec::MARKET_DIM());
  s += ",vec_world:story_world:V:40:" + std::to_string(newsvec::WORLD_DIM());
#endif
  return s;
}

// Collects the addresses an object's references hold (the same day's objects)
struct RefAddrs : Visitor {
  std::vector<int64_t> addrs;
  void i64(const char *, int64_t &) override {}
  void f64(const char *, double &) override {}
  void str(const char *, std::string &) override {}
  void strs(const char *, std::vector<std::string> &) override {}
  void ref(const char *, Ref &v) override { if(v.addr) addrs.push_back(v.addr); }
  void f64s(const char *, std::vector<double> &) override {}
  void bytes(const char *, std::string &, size_t) override {}
};

// The vector member's floats ("GXVM" head of 12 bytes, float32), or empty (no vector / all zero)
inline std::vector<float> member_floats(const std::string &vec, unsigned dim) {
  std::vector<float> f;
  if(!dim || vec.size() < 12 + 4 * (size_t)dim || memcmp(vec.data(), "GXVM", 4) != 0) return f;
  f.resize(dim);
  memcpy(f.data(), vec.data() + 12, 4 * (size_t)dim);
  return f;
}
inline const std::string *vector_member(Object &o) {
  if(o.cls == CLS_MARKET_STORY) return &static_cast<MarketStory &>(o).vec;
  if(o.cls == CLS_WORLD_EVENT) return &static_cast<WorldEvent &>(o).vec;
  return nullptr;
}

// One object's replicated bytes. Reads the objects it refers to (and its parent) for their event ids
inline bool repl_record(DayStore &st, Object &o, std::string &out, uint64_t &id) {
  LocalIds lids;
  RefAddrs ra;
  ra.body_ver = o.version();
  o.common(ra); o.members(ra);
  std::vector<int64_t> want = ra.addrs;
  if(o.parent) want.push_back(o.parent);
  for(int64_t a : want) {
    if(lids.count(a)) continue;
    std::unique_ptr<Object> x = st.read(a);
    if(!x) return false;
    lids[a] = (int64_t)repl_id(st.day, x->event_id);
  }
  id = repl_id(st.day, o.event_id);
  TextWriter w(lids);
  w.body_ver = o.version();
  o.common(w); o.members(w); o.prefix(w);
  auto p = lids.find(o.parent);
  std::string line = std::string(class_name(o.cls)) + "\t" + std::to_string((int64_t)id) + "\t" + w.out + "\t" +
                     "parent=" + (o.parent && p != lids.end() ? std::to_string(p->second) : std::string("-")) + "\t" +
                     esc_field(o.narrative);
  unsigned dim = repl_dim(o.cls);
  std::vector<float> f;
  if(dim) {
    const std::string *vm = vector_member(o);
    if(vm) f = member_floats(*vm, dim);
    if(f.empty()) f.assign(dim, 0.0f);          // no vector yet: zeros (the head says the dimension anyway)
  }
  ReplHead h{REPL_MAGIC, REPL_HEAD_VER, day_number(st.day), (uint32_t)o.cls, o.time_us, o.seq, dim,
             (uint32_t)line.size()};
  out.assign((const char *)&h, sizeof h);
  if(dim) out.append((const char *)f.data(), 4 * (size_t)dim);
  out += line;
  return true;
}

// The day mark (database "days", id = yyyymmdd): the day store's object count and last seq at the commit that sent
// it. The copy rebuilds a day when its mark changed and it holds that many of the day's objects
const uint32_t REPL_MARK_MAGIC = 0x44524e4fu;   // "ONRD"
struct ReplMark { uint32_t magic, day; uint64_t last_seq, objects; };
static_assert(sizeof(ReplMark) == 24, "ReplMark is 24 bytes");
// 11/24/2026: the local copy of the mark (ROOT/marks/DAY) also keeps the commit generation it was sent from
// (ReplRoot::mark_local; the standby gets the 24-byte mark only): repl_catch_up finds a day changed and never sent
inline void repl_mark(osaoodb::ReplRoot &r, DayStore &st) {
  if(!st.commit) return;
  ReplMark m{REPL_MARK_MAGIC, day_number(st.day), (uint64_t)st.commit->last_seq, (uint64_t)st.commit->objects};
  r.put("days", m.day, &m, sizeof m);
  uint64_t g = st.commit->generation;
  r.mark_local(m.day, &g, sizeof g);
}

// Sends what the day's batch changed (st.touched, cleared here) to the root. Call after the day's commit_batch()
inline size_t repl_send(osaoodb::ReplRoot &r, DayStore &st) {
  if(!r.enabled()) { st.touched.clear(); return 0; }
  std::set<int64_t> seen;
  size_t n = 0;
  for(int64_t a : st.touched) {
    if(!seen.insert(a).second) continue;
    std::unique_ptr<Object> o = st.read(a);
    std::string bytes;
    uint64_t id = 0;
    if(!o || !repl_record(st, *o, bytes, id)) continue;
    r.put(repl_db(o->cls), id, bytes.data(), (uint32_t)bytes.size());
    n++;
  }
  st.touched.clear();
  if(n) repl_mark(r, st);
  return n;
}

// Every object of a day (the initial fill of a root from a day store, or a re-send)
inline size_t repl_send_day(osaoodb::ReplRoot &r, DayStore &st) {
  st.touched.clear();
  bool ok = st.consistent([&]() {
    st.touched.clear();
    st.walk([&](Object &o, int) { st.touched.push_back(o.addr); });
  });
  if(!ok) { st.touched.clear(); return 0; }
  return repl_send(r, st);
}

// Whether a gxdJournal file holds a batch (its 8-byte header magic; a checkpoint zeroes it): the writer did not close
// the day cleanly since its last commit
inline bool journal_holds_batch(const std::string &jnl) {
  std::ifstream in(jnl, std::ios::binary);
  char m[8] = {0};
  return in.read(m, 8) && memcmp(m, "GXDWAL01", 8) == 0;
}

// Tests only (OSA_NEWS_KILL_BEFORE_SEND=N, 11/24/2026): SIGKILL at the Nth commit_all, after every day's commit and
// before the replication commit (the objects put, nothing spooled)
inline void kill_before_send_point() {
  static long left = []() { const char *e = getenv("OSA_NEWS_KILL_BEFORE_SEND"); return e ? atol(e) : 0L; }();
  if(left > 0 && --left == 0) { std::cerr.flush(); kill(getpid(), SIGKILL); }
}

// 11/24/2026 (the osa_ingest 11/23 gap): a writer killed between a day's commit (commit_batch) and the replication
// commit (commit_all's repl.commit) left objects durable here and never spooled: the standby's day then waits for
// objects that never come (a mark counting more than it holds), or keeps an old copy of a rewritten object. At the
// writer's start, each day of OUT is checked against the root's last mark for it: a day whose journal holds a batch is
// first opened for writing (the replay, and commit.bin follows the day head); then a day whose objects, last seq or
// commit generation (the mark's local note) differ from its mark is sent again whole (repl_send_day: the standby
// takes the same objects again, by id). A day with no mark at all is sent when it is RECENT_FROM or later, or its
// journal held a batch (a day older than the replication, never sent, is left to a fill). Only committed objects are
// ever sent. Returns the days sent.
inline size_t repl_catch_up(osaoodb::ReplRoot &r, const std::string &out, const std::string &prog,
                            const std::string &recent_from) {
  if(!r.enabled()) return 0;
  size_t days = 0;
  std::error_code ec;
  for(auto &day : osaoodb::store_days(out)) {
    std::string dir = day_dir(out, day);
    if(!fs::exists(dir + "/objects.gxd", ec)) continue;
    bool journaled = journal_holds_batch(dir + "/news.jnl");
    if(journaled) { DayStore w; if(w.open(dir, day, true)) w.close(); }
    NewsCommit c{};
    { std::ifstream in(dir + "/commit.bin", std::ios::binary); if(!in.read((char *)&c, sizeof c)) continue; }
    if(c.magic != NEWS_COMMIT_MAGIC || (c.generation & 1) || !c.objects) continue;
    std::vector<unsigned char> b;
    std::string why;
    if(!r.last_mark(day_number(day), b) || b.size() < sizeof(ReplMark)) {
      if(day < recent_from && !journaled) continue;
      why = "no day mark in the replication root";
    } else {
      ReplMark m;
      memcpy(&m, b.data(), sizeof m);
      uint64_t g = 0;
      if(m.objects != c.objects || m.last_seq != c.last_seq)
        why = "the last mark sent says " + std::to_string(m.objects) + " objects, seq " + std::to_string(m.last_seq) +
              ", the day has " + std::to_string(c.objects) + ", seq " + std::to_string(c.last_seq);
      else if(b.size() >= sizeof m + sizeof g && (memcpy(&g, b.data() + sizeof m, sizeof g), g != c.generation))
        why = "changed since its last mark was sent (generation " + std::to_string(g) + ", now " +
              std::to_string(c.generation) + ")";
    }
    if(why.empty()) continue;
    DayStore st;
    if(!st.open(dir, day, false)) continue;
    size_t n = repl_send_day(r, st);
    bool ok = r.commit();
    std::cerr << prog << ": " << day << ": " << why << ": committed but never sent (a writer killed after its commit): "
              << "the day sent again, " << n << " objects" << (ok ? "" : " (spool write failed)") << "\n";
    days++;
  }
  if(days) r.pump();
  return days;
}

// Decodes a replicated object's head and line. Returns false for bytes that are not one
inline bool repl_parse(const std::vector<unsigned char> &b, ReplHead &h, std::string &line) {
  if(b.size() < sizeof h) return false;
  memcpy(&h, b.data(), sizeof h);
  size_t at = sizeof h + 4 * (size_t)h.dim;
  if(h.magic != REPL_MAGIC || h.ver != REPL_HEAD_VER || at + h.line_bytes != b.size()) return false;
  line.assign((const char *)b.data() + at, h.line_bytes);
  return true;
}

// POST: run on a stage after the import (the news database's vector rebuild); returns 0 or sets why
using ReplPost = std::function<int(const std::string &stage, std::string &why)>;

// The nightly check: a day's export in OUT against the copy's in INTO, byte for byte. Prints one JSON line
inline int repl_check(const std::string &out, const std::string &into, const std::string &day,
                      const std::string &tag = NEWS_EXPORT_TAG) {
  std::string a, b, wa, wb;
  DayStore s1, s2;
  bool o1 = s1.open(day_dir(out, day), day, false) && export_day(s1, a, &wa, tag);
  bool o2 = s2.open(day_dir(into, day), day, false) && export_day(s2, b, &wb, tag);
  nlohmann::json j = {{"day", day},
                      {"primary", o1 ? nlohmann::json(std::count(a.begin(), a.end(), '\n')) : nlohmann::json(wa)},
                      {"copy", o2 ? nlohmann::json(std::count(b.begin(), b.end(), '\n')) : nlohmann::json(wb)},
                      {"equal", o1 && o2 && a == b}};
  std::cout << j.dump() << "\n";
  return o1 && o2 && a == b ? 0 : 1;
}


// ---- 11/19/2026 (one node per host): the standby's apply from its IN spool (osa_repl_hub copy) ----
// Each day's objects are kept in INTO/.repl_spool/days/<yyyymmdd>.log (appended: u64 id, u32 bytes, the object; 0
// bytes = removed); a day whose mark's object count is there is rebuilt (the export's import, then POST) and
// swapped in as readers follow. A log three times its live size is written again. A reset drops the logs.
inline int news_apply_spool(const std::string &prog, const std::string &spool, const std::string &into, int secs,
                            volatile sig_atomic_t &stop, const std::string &tag = NEWS_EXPORT_TAG,
                            const ReplPost &post = nullptr) {
  std::string st = into + "/.repl_spool", posf = st + "/pos";
  std::error_code ec;
  fs::create_directories(st + "/days", ec);
  osaoodb::SpoolPos pos;
  osaoodb::load_pos(posf, pos);
  if(pos.seg == "-") pos.seg.clear();
  osaoodb::SpoolReader reader;
  auto logp = [&](uint32_t d) { return st + "/days/" + std::to_string(d) + ".log"; };
  auto markp = [&](uint32_t d) { return st + "/days/" + std::to_string(d) + ".mark"; };
  auto load = [&](uint32_t d, std::map<uint64_t, std::string> &objs, uint64_t &bytes_in_file) {
    objs.clear(); bytes_in_file = 0;
    std::ifstream in(logp(d), std::ios::binary);
    uint64_t id; uint32_t n;
    while(in.read((char *)&id, 8) && in.read((char *)&n, 4)) {
      std::string b(n, '\0');
      if(n && !in.read(&b[0], n)) break;
      bytes_in_file += 12 + n;
      if(n) objs[id] = b; else objs.erase(id);
    }
  };
  while(!stop) {
    std::map<uint32_t, std::string> appends;   // day -> log bytes to append
    std::set<uint32_t> touched;
    std::string why;
    int n = 0;
    size_t held = 0;                                    // at most ~64 MB of a batch in memory (exports are GBs)
    for(; n < 500 && !stop && held < (64u << 20); n++) {
      std::vector<osaoodb::SpoolRec> txn;
      if(!reader.next(spool, pos, txn, why)) break;
      for(auto &r : txn) held += r.bytes.size();
      for(auto &r : txn) {
        if(r.op == osaoodb::SP_RESET) {
          for(auto &e : fs::directory_iterator(st + "/days", ec)) fs::remove(e.path(), ec);
          appends.clear();
          continue;
        }
        if(r.cls == "days") {
          if(r.op == osaoodb::SP_PUT && r.bytes.size() == sizeof(ReplMark)) {
            ReplMark m; memcpy(&m, r.bytes.data(), sizeof m);
            std::ofstream(markp(m.day), std::ios::binary).write((const char *)&m, sizeof m);
            touched.insert(m.day);
          }
          continue;
        }
        uint32_t d = 0;
        if(r.op == osaoodb::SP_PUT) {
          std::vector<unsigned char> b(r.bytes.begin(), r.bytes.end());
          ReplHead h; std::string line;
          if(!repl_parse(b, h, line)) continue;
          d = h.day;
        } else {
          d = 0;                                 // a remove names no day: look the id up in the day logs below
          for(auto &e : fs::directory_iterator(st + "/days", ec)) {
            if(e.path().extension() != ".log") continue;
            uint32_t dd = (uint32_t)std::stoul(e.path().stem().string());
            std::map<uint64_t, std::string> objs; uint64_t fb;
            load(dd, objs, fb);
            if(objs.count(r.id)) { d = dd; break; }
          }
          if(!d) continue;
        }
        std::string &a = appends[d];
        uint32_t nb = r.op == osaoodb::SP_PUT ? (uint32_t)r.bytes.size() : 0;
        a.append((const char *)&r.id, 8); a.append((const char *)&nb, 4);
        if(nb) a += r.bytes;
        touched.insert(d);
      }
    }
    if(!why.empty()) std::cerr << prog << " apply: " << why << "\n";
    // 11/20/2026 (review R3): the day logs are durable before the position moves past their objects, and a day whose
    // import failed is kept in .repl_spool/retry and imported again each pass (its objects are in its log)
    bool logs_ok = true;
    for(auto &kv : appends) {
      int fd = ::open(logp(kv.first).c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
      bool ok = fd >= 0 && ::write(fd, kv.second.data(), kv.second.size()) == (ssize_t)kv.second.size() && fdatasync(fd) == 0;
      if(fd >= 0) ::close(fd);
      if(!ok) { logs_ok = false; std::cerr << prog << " apply: day log " << kv.first << ": write failed\n"; }
    }
    if(!logs_ok) {                                // the position stays: the batch is read again
      osaoodb::load_pos(posf, pos);
      if(pos.seg == "-") pos.seg.clear();
      for(int i = 0; i < 50 && !stop; i++) osaplat::sleep_ms(100);
      continue;
    }
    std::set<uint32_t> retry;
    { std::ifstream in(st + "/retry"); uint32_t d; while(in >> d) retry.insert(d); }
    for(uint32_t d : retry) touched.insert(d);
    std::set<uint32_t> failed;
    for(uint32_t d : touched) {
      ReplMark m{};
      { std::ifstream in(markp(d), std::ios::binary); if(!in.read((char *)&m, sizeof m)) continue; }
      std::map<uint64_t, std::string> objs; uint64_t fb = 0;
      load(d, objs, fb);
      if(objs.size() < m.objects) continue;     // not all of the day here yet
      std::vector<std::pair<uint64_t, std::string>> rows;
      uint64_t live = 0;
      for(auto &o : objs) {
        std::vector<unsigned char> b(o.second.begin(), o.second.end());
        ReplHead h; std::string line;
        if(repl_parse(b, h, line) && h.day == d) rows.push_back({h.seq, line});
        live += 12 + o.second.size();
      }
      std::sort(rows.begin(), rows.end(), [](const auto &a, const auto &b) { return a.first < b.first; });
      std::string day = day_text(d);
      std::string head = "#" + tag + " 1 day=" + day + " objects=" + std::to_string(rows.size()) + "\n", body;
      for(auto &r : rows) body += r.second + "\n";
      Sha256 sha;
      sha.update(head); sha.update(body);
      std::string text = head + body + "#checksum sha256=" + sha.hex() + " objects=" + std::to_string(rows.size()) + "\n";
      std::string dd = day_dir(into, day), stage = dd + ".repl", w;
      fs::remove_all(stage, ec);
      fs::create_directories(fs::path(stage).parent_path(), ec);
      if(import_day(text, day, stage, w, tag) != 0 || (post && post(stage, w)) || !osaoodb::swap_day(stage, dd, w)) {
        std::cerr << prog << " apply: " << day << ": " << w << " (kept: imported again next pass)\n";
        fs::remove_all(stage, ec);
        failed.insert(d);
        continue;
      }
      if(fb > 3 * live + (1u << 20)) {          // the log again, live objects only
        std::string t = logp(d) + ".tmp";
        { std::ofstream o(t, std::ios::binary); for(auto &ob : objs) { uint32_t nb = (uint32_t)ob.second.size(); o.write((const char *)&ob.first, 8); o.write((const char *)&nb, 4); o.write(ob.second.data(), nb); } }
        fs::rename(t, logp(d), ec);
      }
    }
    if(failed != retry) {
      std::string t = st + "/retry.tmp";
      { std::ofstream o(t); for(uint32_t d : failed) o << d << "\n"; }
      fs::rename(t, st + "/retry", ec);
    }
    if(n) { osaoodb::save_pos(posf, pos); osaoodb::spool_prune(spool, pos); }
    if(n == 0) for(int i = 0; i < secs * 10 && !stop; i++) osaplat::sleep_ms(100);
  }
  return 0;
}

}  // namespace newsdb

#endif
