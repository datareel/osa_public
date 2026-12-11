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
// osa_dayrepl.h: a day-organized object database (the learning and forecast databases, <root>/YYYY/MM/DD) on the
// gxObjRepl replication root as one object per day: the day's own text export (the nightly export's format, the
// objects and their narratives, gzipped), the OODB rule "nightly text export + day-by-day import" carried live.
// Plan: claude_code_docs OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md (D1 = A). The learning database rebuilds
// whole days (DD.building + rename), so a day is its natural unit; the forecast database is small (MB a day).
//
//   database "days", id yyyymmdd:  0 u32 magic "ODR1"  4 u32 version (1)  8 u32 day  12 u32 text bytes (unzipped)
//                                  16 u64 FNV-64 of the text  24 the gzipped text
//   version 2 (a database with a day vector, DayOps::day_vector): 24 u32 dimension, 28 the floats, then the gzipped
//   text; each node's vector index "NAME:days:V:28:DIM" finds the days like a day (the learning DB: learning/day/v1)
//
// Primary: send_changed() exports each day whose commit block changed since the last send (its file id and
// generation, kept in ROOT/sent.json) and puts it, one replication commit a day. One process owns a root at a
// time (gxObjRepl's lock), so the writers do not send: a --repl-send run (cron, under flock) does.
// Standby: day_apply_spool() reads the IN spool (osa_repl_hub copy) and imports each new or changed day into a stage
// folder with the database's own import, then swaps it in the way readers follow (swap_day: commit.bin even and 2 past the live one, the live
// one made odd, the files renamed in, the new commit.bin last).
// Header only. Needs zlib and DataReel 7.5.
// ----------------------------------------------------------- //
#ifndef OSA_OODB_DAYREPL_H
#define OSA_OODB_DAYREPL_H

#include <algorithm>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>
#include <zlib.h>
#ifndef _WIN32
#include <unistd.h>
#endif

#include "nlohmann/json.hpp"
#include "osa_objrepl.h"
#include "osa_repl_dbs.h"
#include "osa_platform.h"

namespace osaoodb {

namespace dfs = std::filesystem;

// What a database gives the day replication
struct DayOps {
  std::string prog;                                                     // messages
  // the day's export text from a store root (false and why when there is none)
  std::function<bool(const std::string &root, const std::string &day, std::string &text, std::string &why)> export_text;
  // the day imported into an empty folder (0, else why)
  std::function<int(const std::string &text, const std::string &day, const std::string &into, std::string &why)> import_text;
  // optional: the day's vector (a fixed dimension; empty when the day has none), carried in a version 2 object
  std::function<std::vector<float>(const std::string &root, const std::string &day)> day_vector;
  std::string index;                     // the roots' indexes (both nodes), e.g. "learn_day:days:V:28:12"
  // optional (11/19/2026, forecast/cone/v1): more objects of the day, in their own classes, put in the day's commit
  // (class, id, bytes); one already sent with the same bytes is not sent again (ROOT/sent.json "objects/DAY")
  struct Extra { std::string cls; uint64_t id; std::string bytes; };
  std::function<std::vector<Extra>(const std::string &root, const std::string &day)> day_objects;
};

const uint32_t DAY_MAGIC = 0x3152444fu;   // "ODR1"

inline std::string ymd_dir(const std::string &root, const std::string &day) {
  return root + "/" + day.substr(0, 4) + "/" + day.substr(5, 2) + "/" + day.substr(8, 2);
}
inline uint32_t ymd(const std::string &day) {
  if(day.size() < 10) return 0;
  return (uint32_t)atoi(day.substr(0, 4).c_str()) * 10000 + (uint32_t)atoi(day.substr(5, 2).c_str()) * 100 +
         (uint32_t)atoi(day.substr(8, 2).c_str());
}
inline std::string ymd_text(uint32_t d) {
  char b[16];
  snprintf(b, sizeof(b), "%04u-%02u-%02u", d / 10000, d / 100 % 100, d % 100);
  return b;
}
inline uint64_t fnv64(const std::string &s) {
  uint64_t h = 1469598103934665603ULL;
  for(unsigned char c : s) { h ^= c; h *= 1099511628211ULL; }
  return h;
}

// The days of a store root (YYYY/MM/DD folders holding commit.bin), oldest first
inline std::vector<std::string> store_days(const std::string &root) {
  std::vector<std::string> out;
  std::error_code ec;
  for(auto &y : dfs::directory_iterator(root, ec)) {
    if(!y.is_directory() || y.path().filename().string().size() != 4) continue;
    for(auto &m : dfs::directory_iterator(y.path(), ec)) {
      if(!m.is_directory() || m.path().filename().string().size() != 2) continue;
      for(auto &d : dfs::directory_iterator(m.path(), ec)) {
        std::string dd = d.path().filename().string();
        if(!d.is_directory() || dd.size() != 2 || !dfs::exists(d.path() / "commit.bin", ec)) continue;
        out.push_back(y.path().filename().string() + "-" + m.path().filename().string() + "-" + dd);
      }
    }
  }
  std::sort(out.begin(), out.end());
  return out;
}

// The generation of a commit.bin (offset 8, every OSA day store), optionally moved by ADD
inline bool commit_generation(const std::string &path, uint64_t &g, int64_t add = 0) {
  FILE *f = fopen(path.c_str(), add ? "r+b" : "rb");
  if(!f) return false;
  bool ok = fseek(f, 8, SEEK_SET) == 0 && fread(&g, 8, 1, f) == 1;
  if(ok && add) {
    g += (uint64_t)add;
    ok = fseek(f, 8, SEEK_SET) == 0 && fwrite(&g, 8, 1, f) == 1 && fflush(f) == 0;
#ifndef _WIN32
    if(ok) fsync(fileno(f));
#endif
  }
  fclose(f);
  return ok;
}

// A day built in STAGE swapped into DAY_DIR the way readers follow (osa_ingest/gxrepl_swap_test.py)
inline bool swap_day(const std::string &stage, const std::string &day_dir, std::string &why) {
  std::error_code ec;
  std::string live = day_dir + "/commit.bin", next = stage + "/commit.bin";
  uint64_t lg = 0, sg = 0;
  if(!commit_generation(next, sg)) { why = next + ": unreadable"; return false; }
  if(dfs::exists(live, ec)) {
    if(!commit_generation(live, lg)) { why = live + ": unreadable"; return false; }
    uint64_t want = (lg | 1) + 1 + 2;
    if(!commit_generation(next, sg, (int64_t)(want - sg))) { why = next + ": cannot set its generation"; return false; }
    if(!(lg & 1) && !commit_generation(live, lg, 1)) { why = live + ": cannot mark it changing"; return false; }
  } else {
    dfs::create_directories(day_dir, ec);
  }
  std::vector<std::string> names;
  for(auto &e : dfs::directory_iterator(stage, ec))
    if(e.is_regular_file() && e.path().filename() != "commit.bin") names.push_back(e.path().filename().string());
  std::sort(names.begin(), names.end());
  for(auto &n : names) { dfs::rename(stage + "/" + n, day_dir + "/" + n, ec); if(ec) { why = n + ": " + ec.message(); return false; } }
  dfs::rename(next, live, ec);
  if(ec) { why = "commit.bin: " + ec.message(); return false; }
  dfs::remove_all(stage, ec);
  return true;
}

inline bool gz(const std::string &in, std::string &out) {
  uLongf n = compressBound((uLong)in.size());
  out.resize(n);
  if(compress2((Bytef *)&out[0], &n, (const Bytef *)in.data(), (uLong)in.size(), 6) != Z_OK) return false;
  out.resize(n);
  return true;
}
inline bool gunz(const unsigned char *in, size_t n, size_t want, std::string &out) {
  out.resize(want);
  uLongf got = (uLongf)want;
  if(uncompress((Bytef *)&out[0], &got, (const Bytef *)in, (uLong)n) != Z_OK || got != want) return false;
  return true;
}

inline std::string encode_day(uint32_t day, const std::string &text, const std::vector<float> *vec = nullptr) {
  std::string z;
  if(!gz(text, z)) return "";
  std::string b(24, '\0');
  uint32_t m = DAY_MAGIC, v = vec ? 2 : 1, n = (uint32_t)text.size();
  uint64_t h = fnv64(text);
  memcpy(&b[0], &m, 4); memcpy(&b[4], &v, 4); memcpy(&b[8], &day, 4); memcpy(&b[12], &n, 4); memcpy(&b[16], &h, 8);
  if(vec) {
    uint32_t dim = (uint32_t)vec->size();
    b.append((const char *)&dim, 4);
    b.append((const char *)vec->data(), 4 * (size_t)dim);
  }
  return b + z;
}
inline bool decode_day(const std::vector<unsigned char> &b, uint32_t &day, uint64_t &hash, std::string &text) {
  if(b.size() < 24) return false;
  uint32_t m, v, n;
  memcpy(&m, &b[0], 4); memcpy(&v, &b[4], 4); memcpy(&day, &b[8], 4); memcpy(&n, &b[12], 4); memcpy(&hash, &b[16], 8);
  if(m != DAY_MAGIC || (v != 1 && v != 2)) return false;
  size_t at = 24;
  if(v == 2) {
    uint32_t dim;
    if(b.size() < 28) return false;
    memcpy(&dim, &b[24], 4);
    at = 28 + 4 * (size_t)dim;
    if(at > b.size()) return false;
  }
  return gunz(b.data() + at, b.size() - at, n, text) && fnv64(text) == hash;
}

// Primary: every day of STORE whose commit block changed since the last send. Returns the days sent, -1 on a failure
inline int send_changed(ReplRoot &r, const std::string &store, const DayOps &ops, std::string &why) {
  if(!r.enabled()) { why = r.why(); return -1; }
  std::string state = r.root() + "/sent.json";
  nlohmann::json sent = nlohmann::json::object();
  { std::ifstream in(state); if(in) { auto j = nlohmann::json::parse(in, nullptr, false); if(j.is_object()) sent = j; } }
  int n = 0;
  for(auto &day : store_days(store)) {
    std::string cb = ymd_dir(store, day) + "/commit.bin";
    uint64_t g = 0;
    if(!commit_generation(cb, g) || (g & 1)) continue;                 // busy: the next run
    std::string key = std::to_string(osaplat::file_id(cb)) + "/" + std::to_string(g);
    // the same day already sent (and its objects, for a database with day_objects: a send before them sends them once)
    if(sent.value(day, std::string()) == key && (!ops.day_objects || sent.contains("objects/" + day))) continue;
    std::string text, w;
    if(!ops.export_text(store, day, text, w)) { std::cerr << ops.prog << ": " << day << ": " << w << "\n"; continue; }
    std::vector<float> dv;
    if(ops.day_vector) dv = ops.day_vector(store, day);
    std::string b = encode_day(ymd(day), text, ops.day_vector ? &dv : nullptr);
    if(b.empty()) { why = day + ": gzip failed"; return -1; }
    if(b.size() > 30u * 1024 * 1024) { std::cerr << ops.prog << ": " << day << ": the day is over 30 MB gzipped: not sent\n"; continue; }
    r.put("days", ymd(day), b.data(), (uint32_t)b.size());
    nlohmann::json xs = nlohmann::json::array();
    if(ops.day_objects) {
      std::vector<uint64_t> had;
      auto old = sent.find("objects/" + day);
      if(old != sent.end() && old->is_array()) for(auto &x : *old) if(x.is_number_unsigned()) had.push_back(x.get<uint64_t>());
      std::sort(had.begin(), had.end());
      size_t bytes = b.size();
      for(auto &x : ops.day_objects(store, day)) {
        uint64_t h = fnv64(x.cls + "/" + std::to_string(x.id) + "/" + x.bytes);
        xs.push_back(h);
        if(std::binary_search(had.begin(), had.end(), h)) continue;
        r.put(x.cls, x.id, x.bytes.data(), (uint32_t)x.bytes.size());
        bytes += x.bytes.size();
        if(bytes > 32u * 1024 * 1024) { if(!r.commit()) { why = r.why(); return -1; } bytes = 0; }
      }
    }
    if(!r.commit()) { why = r.why(); return -1; }
    sent[day] = key;
    if(ops.day_objects) sent["objects/" + day] = xs;
    n++;
  }
  std::ofstream o(state + ".tmp");
  o << sent.dump(1) << "\n";
  o.close();
  std::error_code ec;
  dfs::rename(state + ".tmp", state, ec);
  r.pump();
  return n;
}

inline bool load_copy_config(const std::string &conf, datareel::gxObjReplConfig &cfg, std::string &why) {
  if(conf.empty()) return true;
  std::ifstream in(conf);
  if(!in) { why = conf + ": cannot read"; return false; }
  std::string line; int no = 0;
  while(std::getline(in, line)) {
    no++;
    size_t h = line.find('#');
    if(h != std::string::npos) line.erase(h);
    std::istringstream ss(line);
    std::string k, v, w;
    if(!(ss >> k)) continue;
    std::getline(ss, v);
    size_t a = v.find_first_not_of(" \t"), e = v.find_last_not_of(" \t\r");
    v = a == std::string::npos ? "" : v.substr(a, e - a + 1);
    if(!cfg.Set(k, v, &w)) { why = conf + " line " + std::to_string(no) + ": " + w; return false; }
  }
  return true;
}

// Copy: one received day into INTO (its own import into a stage folder, then the swap)
inline bool apply_day(const DayOps &ops, const std::string &into, const std::string &day, const std::string &text,
                      std::string &why) {
  std::string dd = ymd_dir(into, day), stage = dd + ".repl";
  std::error_code ec;
  dfs::remove_all(stage, ec);
  dfs::create_directories(dfs::path(stage).parent_path(), ec);
  if(ops.import_text(text, day, stage, why) != 0) { dfs::remove_all(stage, ec); return false; }
  return swap_day(stage, dd, why);
}

// The K days nearest DAY by the day vector (INDEX names it), from a root no process holds: JSON lines {day, distance}
inline int similar_days(const DayOps &ops, const std::string &name, const std::string &root, const std::string &conf, const std::string &index,
                        const std::string &day, unsigned k) {
  datareel::gxObjReplConfig cfg;
  std::string why;
  if(!load_copy_config(conf, cfg, why)) { std::cerr << ops.prog << ": " << why << "\n"; return 2; }
  // the host's one node (osa_repl_hub: "NAME-days", index "NAME_IX"); ops.prog names the database
  if(cfg.index.empty()) cfg.index = node_index_config();
  cfg.log = [](const std::string &) {};
  datareel::gxObjRepl node;
  int rc = node.Open(root, cfg, datareel::gxObjRepl::COPY);
  if(rc == 4) rc = node.Open(root, cfg, datareel::gxObjRepl::PRIMARY);
  if(rc != 0) { std::cerr << ops.prog << ": " << node.Error() << "\n"; return 2; }
  const std::string DAYS = node_db(name, "days"), IXN = name + "_" + index;
  std::vector<unsigned char> b;
  if(node.Get(DAYS, ymd(day), b) != 0 || b.size() < 28) { std::cerr << ops.prog << ": no day " << day << "\n"; return 1; }
  uint32_t v, dim;
  memcpy(&v, &b[4], 4); memcpy(&dim, &b[24], 4);
  if(v != 2 || b.size() < 28 + 4 * (size_t)dim) { std::cerr << ops.prog << ": " << day << " carries no vector\n"; return 1; }
  std::vector<float> q(dim);
  memcpy(q.data(), &b[28], 4 * (size_t)dim);
  std::vector<datareel::gxObjReplHit> hits;
  if(node.Nearest(IXN, q.data(), k, hits) != 0) { std::cerr << ops.prog << ": " << node.Error() << "\n"; return 1; }
  for(auto &h : hits) std::cout << nlohmann::json({{"day", ymd_text((uint32_t)h.id)}, {"distance", h.distance}}).dump() << "\n";
  node.Close();
  return 0;
}

// The nightly check: a day's export from STORE against the copy's from INTO, byte for byte. One JSON line
inline int check_day(const DayOps &ops, const std::string &store, const std::string &into, const std::string &day) {
  std::string a, b, wa, wb;
  bool oa = ops.export_text(store, day, a, wa), ob = ops.export_text(into, day, b, wb);
  nlohmann::json j = {{"day", day}, {"primary", oa ? nlohmann::json(a.size()) : nlohmann::json(wa)},
                      {"copy", ob ? nlohmann::json(b.size()) : nlohmann::json(wb)}, {"equal", oa && ob && a == b}};
  std::cout << j.dump() << "\n";
  return oa && ob && a == b ? 0 : 1;
}


// 11/19/2026 (one node per host): the standby's apply from its IN spool (osa_repl_hub copy): each day object is
// imported and swapped in once its text changed (INTO/repl_applied.json keeps each day's hash)
inline int day_apply_spool(const DayOps &ops, const std::string &spool, const std::string &into, int secs,
                           volatile sig_atomic_t &stop) {
  std::error_code ec;
  dfs::create_directories(into, ec);
  std::string posf = into + "/.repl_spool.pos", state = into + "/repl_applied.json";
  SpoolPos pos;
  load_pos(posf, pos);
  if(pos.seg == "-") pos.seg.clear();
  nlohmann::json done = nlohmann::json::object();
  { std::ifstream in(state); if(in) { auto j = nlohmann::json::parse(in, nullptr, false); if(j.is_object()) done = j; } }
  SpoolReader reader;
  while(!stop) {
    int n = 0;
    bool changed = false;
    std::string why;
    bool failed = false;
    for(; n < 200 && !stop && !failed; n++) {
      std::vector<SpoolRec> txn;
      SpoolPos before = pos;
      if(!reader.next(spool, pos, txn, why)) break;
      for(auto &r : txn) {
        if(r.op == SP_RESET) { done = nlohmann::json::object(); changed = true; continue; }
        if(r.op != SP_PUT || r.cls != "days") continue;
        std::vector<unsigned char> b(r.bytes.begin(), r.bytes.end());
        uint32_t d; uint64_t h; std::string text;
        if(!decode_day(b, d, h, text)) { std::cerr << ops.prog << " apply: day " << r.id << ": unreadable\n"; continue; }
        std::string day = ymd_text(d), hs = std::to_string(h), w;
        if(done.value(day, std::string()) == hs) continue;
        if(!apply_day(ops, into, day, text, w)) {
          // 11/20/2026 (review R3): the position stays before this transaction: it is applied again next pass
          std::cerr << ops.prog << " apply: " << day << ": " << w << " (again next pass)\n";
          pos = before;
          failed = true;
          break;
        }
        done[day] = hs;
        changed = true;
      }
    }
    if(!why.empty()) std::cerr << ops.prog << " apply: " << why << "\n";
    if(changed) {
      std::ofstream o(state + ".tmp");
      o << done.dump(1) << "\n";
      o.close();
      dfs::rename(state + ".tmp", state, ec);
    }
    if(n) { save_pos(posf, pos); spool_prune(spool, pos); }
    if(n == 0 || failed) for(int i = 0; i < secs * 10 && !stop; i++) osaplat::sleep_ms(100);
  }
  return 0;
}

}  // namespace osaoodb

#endif
