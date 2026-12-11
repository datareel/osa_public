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
// osa_realtime_repl.h: the realtime object database (osa_ingest) on the gxObjRepl replication root
// (cpp/osa_oodb/osa_objrepl.h; plan claude_code_docs OSA_DB_PORT_VECTORS_OBJREPL_PLAN_20261119.md, D1 = A).
//
// One replicated object per realtime record, id = rt_id(day, seq) (yyyymmdd << 36 | seq: 63 bits, the same on every
// node, so the copy finds the next record without an index). Database "records":
//   0  u32 magic "ORT1"   4 u32 version (1)   8 u32 day yyyymmdd   12 u16 tickers   14 u16 sources
//   16 RecordHeader (64 bytes, osa_record.h; seq, node and crc as the primary wrote them)
//   80 the payload (payload_len bytes)
//   then the keys: per ticker u8 length, the ticker, u8 about (1/0); per source u8 length, the source
// Database "days" (id = yyyymmdd): ReplDayMark - the day's last seq and records at the commit that sent it, and
// the first record's fingerprint (a --rebuild renumbers a day: the copy then makes its day again from seq 1).
// The copy appends the records in seq order to its own day store with the same keys (osa_ingest --repl-copy).
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_REALTIME_REPL_H
#define OSA_REALTIME_REPL_H

#include <cstdint>
#include <cstring>
#include <string>
#include <vector>

#include <functional>
#include <map>
#include <tuple>
#include <fcntl.h>
#include <unistd.h>
#include <set>
#include <fstream>
#include <filesystem>
#include <csignal>
#include <iostream>
#include <unistd.h>
#include "osa_spool.h"
#include "osa_record.h"
#include "osa_db_store.h"
#include "osa_objrepl.h"

namespace osart {

using osadb::RecordHeader;

const uint32_t RT_MAGIC = 0x3154524fu;       // "ORT1"
const uint32_t RT_MARK_MAGIC = 0x4454524fu;  // "ORTD"
const uint32_t RT_VER = 1;

struct ReplDayMark { uint32_t magic, day; uint64_t last_seq, records, first; };
static_assert(sizeof(ReplDayMark) == 32, "ReplDayMark is 32 bytes");

inline uint32_t day_number(const std::string &day) {    // YYYY-MM-DD... -> yyyymmdd, 0 when it is not a day
  if(day.size() < 10 || day[4] != '-' || day[7] != '-') return 0;
  for(int i : {0, 1, 2, 3, 5, 6, 8, 9}) if(day[i] < '0' || day[i] > '9') return 0;
  return (uint32_t)std::stoul(day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2));
}
inline std::string day_text(uint32_t d) {
  char b[16];
  snprintf(b, sizeof(b), "%04u-%02u-%02u", d / 10000, d / 100 % 100, d % 100);
  return b;
}
inline uint64_t rt_id(uint32_t day, uint64_t seq) { return ((uint64_t)day << 36) | (seq & ((1ULL << 36) - 1)); }
// The store's identity in its mark: its first record and a SALT - the time the writer appended that first record
// (so a --rebuild is seen even when its first record is the same), or for --repl-fill of an existing store its data
// file's id
inline uint64_t fingerprint(const RecordHeader &h, uint64_t salt) {
  return ((uint64_t)h.event_us * 1000003ULL ^ h.id64 * 31ULL ^ h.crc32 ^ ((uint64_t)h.kind << 48) ^
          (uint64_t)h.seen_us * 7ULL) ^ (salt * 0x9E3779B97F4A7C15ULL);
}

// VEC (version 2): a vector carried at offset 20 (u32 dimension at 16, then the floats), before the record header,
// so each node's gxObjRepl vector index ("NAME:DB:V:20:DIM") reads it at a fixed place
inline std::string encode(uint32_t day, const RecordHeader &h, const std::string &payload, const osadb::Tickers &tickers,
                          const osadb::Sources &sources, const std::vector<float> *vec = nullptr) {
  std::string b(16, '\0');
  uint32_t m = RT_MAGIC, v = vec ? 2 : RT_VER;
  uint16_t nt = (uint16_t)std::min<size_t>(tickers.size(), 65535), ns = (uint16_t)std::min<size_t>(sources.size(), 65535);
  memcpy(&b[0], &m, 4); memcpy(&b[4], &v, 4); memcpy(&b[8], &day, 4); memcpy(&b[12], &nt, 2); memcpy(&b[14], &ns, 2);
  if(vec) {
    uint32_t dim = (uint32_t)vec->size();
    b.append((const char *)&dim, 4);
    b.append((const char *)vec->data(), 4 * (size_t)dim);
  }
  b.append((const char *)&h, sizeof h);
  b += payload;
  for(size_t i = 0; i < nt; i++) {
    const std::string &t = tickers[i].first;
    b += (char)(uint8_t)std::min<size_t>(t.size(), 255);
    b.append(t, 0, std::min<size_t>(t.size(), 255));
    b += (char)(uint8_t)(tickers[i].second ? 1 : 0);
  }
  for(size_t i = 0; i < ns; i++) {
    const std::string &s = sources[i];
    b += (char)(uint8_t)std::min<size_t>(s.size(), 255);
    b.append(s, 0, std::min<size_t>(s.size(), 255));
  }
  return b;
}

inline bool decode(const std::vector<unsigned char> &b, uint32_t &day, RecordHeader &h, std::string &payload,
                   osadb::Tickers &tickers, osadb::Sources &sources, std::vector<float> *vec = nullptr) {
  if(b.size() < 16 + sizeof h) return false;
  uint32_t m, v; uint16_t nt, ns;
  memcpy(&m, &b[0], 4); memcpy(&v, &b[4], 4); memcpy(&day, &b[8], 4); memcpy(&nt, &b[12], 2); memcpy(&ns, &b[14], 2);
  if(m != RT_MAGIC || (v != 1 && v != 2)) return false;
  size_t at = 16;
  if(vec) vec->clear();
  if(v == 2) {
    uint32_t dim;
    memcpy(&dim, &b[16], 4);
    if(20 + 4 * (size_t)dim + sizeof h > b.size()) return false;
    if(vec) { vec->resize(dim); memcpy(vec->data(), &b[20], 4 * (size_t)dim); }
    at = 20 + 4 * (size_t)dim;
  }
  memcpy(&h, &b[at], sizeof h);
  at += sizeof h;
  if(at + h.payload_len > b.size()) return false;
  payload.assign((const char *)&b[at], h.payload_len);
  at += h.payload_len;
  tickers.clear(); sources.clear();
  for(uint16_t i = 0; i < nt; i++) {
    if(at >= b.size()) return false;
    size_t n = b[at++];
    if(at + n + 1 > b.size()) return false;
    tickers.push_back({std::string((const char *)&b[at], n), b[at + n] ? 1 : 0});
    at += n + 1;
  }
  for(uint16_t i = 0; i < ns; i++) {
    if(at >= b.size()) return false;
    size_t n = b[at++];
    if(at + n > b.size()) return false;
    sources.push_back(std::string((const char *)&b[at], n));
    at += n;
  }
  return at == b.size();
}

inline std::string index_config() { return "rt_day:records:B:8:4"; }
// the pattern store: detections (kind 21) carry patterns/setup/v1 (pattern_vector_spec.h) in database "detections"
inline std::string pattern_index_config() { return "pat_day:records:B:8:4,pat_setup:detections:V:20:43"; }


// ---- the standby's apply from its IN spool (11/19/2026: one node per host, osa_repl_hub copy writes the spools) ----
// A seq-ordered store (a realtime day, or the pattern store as day 0): the records of each transaction are kept in a
// pending file per day until they follow the store's last seq, then appended in order. A day mark whose first
// record changed (the primary made the day again) remakes it. State in INTO/.repl_spool (the spool position, the
// pending records, each day's mark); a transaction read twice after a crash adds nothing (seq already there).
struct SeqApplyOps {
  std::function<uint64_t(uint32_t day)> seq;                                // the store's last seq (0: none)
  std::function<bool(uint32_t day, const std::vector<std::vector<unsigned char>> &recs)> append;   // in seq order
  std::function<void(uint32_t day)> remake;                                 // drop the day's store
  std::string prog;
};

inline int seq_apply_spool(const std::string &spool, const std::string &into, const SeqApplyOps &ops, int secs,
                           volatile sig_atomic_t &stop) {
  namespace sf = std::filesystem;
  std::string st = into + "/.repl_spool", posf = st + "/pos";
  std::error_code ec;
  sf::create_directories(st + "/pending", ec);
  sf::create_directories(st + "/marks", ec);
  osaoodb::SpoolPos pos;
  osaoodb::load_pos(posf, pos);
  if(pos.seg == "-") pos.seg.clear();
  osaoodb::SpoolReader reader;
  auto pend_path = [&](uint32_t d) { return st + "/pending/" + std::to_string(d) + ".bin"; };
  auto read_pending = [&](uint32_t d) {
    std::vector<std::vector<unsigned char>> v;
    std::ifstream in(pend_path(d), std::ios::binary);
    uint32_t n;
    while(in.read((char *)&n, 4)) { std::vector<unsigned char> b(n); if(!in.read((char *)b.data(), n)) break; v.push_back(std::move(b)); }
    return v;
  };
  auto write_pending = [&](uint32_t d, const std::vector<std::vector<unsigned char>> &v) {
    std::string p = pend_path(d), t = p + ".tmp";
    if(v.empty()) { sf::remove(p, ec); return; }
    std::string body;
    for(auto &b : v) { uint32_t n = (uint32_t)b.size(); body.append((char *)&n, 4); body.append((const char *)b.data(), n); }
    int fd = ::open(t.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);   // durable before the position moves (R3)
    bool ok = fd >= 0 && ::write(fd, body.data(), body.size()) == (ssize_t)body.size() && fdatasync(fd) == 0;
    if(fd >= 0) ::close(fd);
    if(ok) sf::rename(t, p, ec);
    else std::cerr << ops.prog << " apply: pending " << p << ": write failed\n";
  };
  auto mark_of = [&](uint32_t d, ReplDayMark &m) {
    std::ifstream in(st + "/marks/" + std::to_string(d), std::ios::binary);
    return (bool)in.read((char *)&m, sizeof m);
  };
  auto applied_first = [&](uint32_t d) -> uint64_t {
    std::ifstream in(st + "/marks/" + std::to_string(d) + ".applied");
    uint64_t f = 0; in >> f; return f;
  };
  std::map<uint32_t, std::tuple<uint64_t, uint64_t, size_t>> gaps;      // day -> (have, next pending, pending)
  // 11/21/2026: each applied record's crc32, u32 at 4*(seq-1) in .repl_spool/crc/DAY: a record sent again (a fill, an
  // export of a day made again) is compared with the one applied: one that differs remakes the day at once
  sf::create_directories(st + "/crc", ec);
  auto crc_path = [&](uint32_t d) { return st + "/crc/" + std::to_string(d); };
  auto crc_get = [&](uint32_t d, uint64_t seq, uint32_t &c) -> bool {
    int fd = ::open(crc_path(d).c_str(), O_RDONLY);
    if(fd < 0) return false;
    bool ok = ::pread(fd, &c, 4, (off_t)(4 * (seq - 1))) == 4;
    ::close(fd);
    return ok;
  };
  // 11/27/2026: each applied record's whole-record crc32 too, u32 at 4*(seq-1) in .repl_spool/rcrc/DAY. The payload crc
  // misses a header-only change: a primary --rebuild writes the same payloads with a new seen_us, so a copy compared
  // only by the payload crc kept the old records (the copy's bytes no longer the primary's; DataReel 7.5's timing
  // showed it). A day applied before this file has none: its records are compared by the payload crc only, as before
  sf::create_directories(st + "/rcrc", ec);
  auto rcrc_path = [&](uint32_t d) { return st + "/rcrc/" + std::to_string(d); };
  auto rcrc_of = [](const std::vector<unsigned char> &b) { return (uint32_t)calcCRC32((char *)b.data(), (unsigned)b.size()); };
  auto rcrc_get = [&](uint32_t d, uint64_t seq, uint32_t &c) -> bool {
    int fd = ::open(rcrc_path(d).c_str(), O_RDONLY);
    if(fd < 0) return false;
    bool ok = ::pread(fd, &c, 4, (off_t)(4 * (seq - 1))) == 4 && c != 0;
    ::close(fd);
    return ok;
  };
  auto rcrc_put = [&](uint32_t d, uint64_t first_seq, const std::vector<std::vector<unsigned char>> &recs) {
    std::string body;
    for(auto &b : recs) { uint32_t c = rcrc_of(b); if(!c) c = 1; body.append((const char *)&c, 4); }
    int fd = ::open(rcrc_path(d).c_str(), O_WRONLY | O_CREAT, 0644);
    if(fd < 0) return;
    if(::pwrite(fd, body.data(), body.size(), (off_t)(4 * (first_seq - 1))) != (ssize_t)body.size())
      std::cerr << ops.prog << " apply: " << rcrc_path(d) << ": write failed\n";
    ::close(fd);
  };
  auto crc_put = [&](uint32_t d, uint64_t first_seq, const std::vector<std::vector<unsigned char>> &recs) {
    std::string body;
    for(auto &b : recs) { RecordHeader h; memcpy(&h, b.data() + (b[4] == 2 ? 20 + 4 * (size_t)*(uint32_t *)(b.data() + 16) : 16), sizeof h); body.append((const char *)&h.crc32, 4); }
    int fd = ::open(crc_path(d).c_str(), O_WRONLY | O_CREAT, 0644);
    if(fd < 0) return;
    if(::pwrite(fd, body.data(), body.size(), (off_t)(4 * (first_seq - 1))) != (ssize_t)body.size())
      std::cerr << ops.prog << " apply: " << crc_path(d) << ": write failed\n";
    ::close(fd);
  };
  std::set<uint32_t> no_crc_said;               // days applied before the crc file: said once
  // 11/21/2026: more pending than this (a gap only an export fills) keeps no more records past the gap: they are
  // dropped with an ALERT (a fresh export sends them again; its reset still comes through the spool, read on)
  uintmax_t PENDING_CAP = 256ull << 20;          // read_pending + by_seq hold the bytes about three times: 256 MB keeps a pass under 1 GB
  if(const char *e = getenv("OSA_APPLY_PENDING_CAP_MB")) PENDING_CAP = (uintmax_t)strtoull(e, nullptr, 10) << 20;
  std::map<uint32_t, uint64_t> dropped;        // day -> records dropped past a gap (over the cap)
  while(!stop) {
    uintmax_t pend_bytes = 0;
    for(auto &e : sf::directory_iterator(st + "/pending", ec)) pend_bytes += sf::file_size(e.path(), ec);
    bool over_cap = pend_bytes > PENDING_CAP;
    std::set<uint32_t> touched;
    std::map<uint32_t, std::vector<std::vector<unsigned char>>> fresh;
    std::string why;
    int n = 0;
    size_t held = 0;                                    // bytes of this batch in memory: at most ~64 MB (an export
    for(; n < 500 && !stop && held < (64u << 20); n++) {  // or a fill is GBs: a batch of 500 took a 7 GB box down)
      std::vector<osaoodb::SpoolRec> txn;
      if(!reader.next(spool, pos, txn, why)) break;
      for(auto &r : txn) held += r.bytes.size();
      for(auto &r : txn) {
        if(r.op == osaoodb::SP_RESET) {                 // everything again follows: the pending records go
          for(auto &e : sf::directory_iterator(st + "/pending", ec)) sf::remove(e.path(), ec);
          fresh.clear();
          dropped.clear();
          over_cap = false;
          continue;
        }
        if(r.op != osaoodb::SP_PUT) continue;
        if(r.cls == "days" && r.bytes.size() == sizeof(ReplDayMark)) {
          ReplDayMark m; memcpy(&m, r.bytes.data(), sizeof m);
          std::string p = st + "/marks/" + std::to_string(m.day);
          std::ofstream(p, std::ios::binary).write((const char *)&m, sizeof m);
          touched.insert(m.day);
          continue;
        }
        std::vector<unsigned char> b(r.bytes.begin(), r.bytes.end());
        uint32_t day; RecordHeader h; std::string pl; osadb::Tickers t; osadb::Sources so;
        if(!decode(b, day, h, pl, t, so)) continue;
        fresh[day].push_back(std::move(b));
        touched.insert(day);
      }
    }
    if(!why.empty()) std::cerr << ops.prog << " apply: " << why << "\n";
    for(uint32_t d : touched) {
      {                                        // records sent again: the same as the applied ones?
        uint64_t have_now = ops.seq(d);
        uint64_t diff = 0;
        bool no_crc = false;
        for(auto &b : fresh[d]) {
          RecordHeader h; memcpy(&h, b.data() + (b[4] == 2 ? 20 + 4 * (size_t)*(uint32_t *)(b.data() + 16) : 16), sizeof h);
          if(!h.seq || h.seq > have_now) continue;
          uint32_t c, rc;
          if(!crc_get(d, h.seq, c)) no_crc = true;
          else if(c != h.crc32 && (!diff || h.seq < diff)) diff = h.seq;
          else if(rcrc_get(d, h.seq, rc) && rc != (rcrc_of(b) ? rcrc_of(b) : 1u) && (!diff || h.seq < diff)) diff = h.seq;   // the header too
        }
        if(no_crc && !no_crc_said.count(d)) {
          no_crc_said.insert(d);
          std::cerr << ops.prog << " apply: day " << d << ": crc missing (applied before 11/21/2026): records sent again cannot be compared\n";
        }
        if(diff) {                             // whatever the mark: the copy's records are not the primary's
          std::cerr << ops.prog << " apply: ALERT day " << d << ": record " << diff << " sent again differs: made again here from "
                    << "this batch; the records sent before it need a second fill or a fresh export\n";
          ops.remake(d);
          sf::remove(crc_path(d), ec);
          sf::remove(rcrc_path(d), ec);
          write_pending(d, {});
        }
      }
      ReplDayMark m{};
      bool have = mark_of(d, m);
      // a new first record: the primary made the day again. The first mark a day gets is only noted: its records may
      // already be applied (they come before the mark), and dropping them would lose them
      uint64_t was = applied_first(d);
      if(have && was != m.first) {
        // 11/21/2026: a new first record alone (a fill's mark, a day upgraded on the primary with the same records)
        // keeps the day: its records come before the mark and are compared by crc as they come (a differing one
        // remakes the day at once); remade here only when the primary's day is shorter than the copy's
        uint64_t cur = ops.seq(d);
        if(was && cur) {
          if(m.last_seq < cur) {
            std::cerr << ops.prog << " apply: ALERT day " << d << " made again on the primary, shorter (" << m.last_seq << " < " << cur
                      << "): made again here; the records sent before this mark need a second fill or a fresh export\n";
            ops.remake(d);
            sf::remove(crc_path(d), ec);
            sf::remove(rcrc_path(d), ec);
          } else std::cerr << ops.prog << " apply: day " << d << ": a new day mark, the same records so far: the day is kept\n";
        }
        std::ofstream(st + "/marks/" + std::to_string(d) + ".applied") << m.first << "\n";
      }
      std::vector<std::vector<unsigned char>> all = read_pending(d);
      for(auto &b : fresh[d]) all.push_back(b);
      std::map<uint64_t, std::vector<unsigned char>> by_seq;
      for(auto &b : all) { RecordHeader h; memcpy(&h, b.data() + (b[4] == 2 ? 20 + 4 * (size_t)*(uint32_t *)(b.data() + 16) : 16), sizeof h); by_seq[h.seq] = b; }
      uint64_t have_seq = ops.seq(d);
      std::vector<std::vector<unsigned char>> run;
      for(auto it = by_seq.begin(); it != by_seq.end();) {
        if(it->first <= have_seq) { it = by_seq.erase(it); continue; }
        if(it->first != have_seq + run.size() + 1) break;
        run.push_back(it->second);
        it = by_seq.erase(it);
      }
      std::vector<std::vector<unsigned char>> rest;
      uint64_t run_first = have_seq + 1;
      bool appended = !run.empty() && ops.append(d, run);
      if(appended) {                           // the store may stop short (a bad record): crc only what it holds
        uint64_t now_seq = ops.seq(d);
        if(now_seq >= run_first) {
          std::vector<std::vector<unsigned char>> held_(run.begin(), run.begin() + std::min<size_t>(run.size(), now_seq - run_first + 1));
          crc_put(d, run_first, held_);
          rcrc_put(d, run_first, held_);
        }
      }
      if(!run.empty() && !appended) {
        // 11/20/2026 (review R3): the records stay pending (durable) and are appended again next pass
        std::cerr << ops.prog << " apply: day " << d << ": append failed (kept pending)\n";
        rest = run;
      }
      for(auto &kv : by_seq) rest.push_back(kv.second);
      if(over_cap && !rest.empty() && rest.size() > (appended ? 0u : run.size())) {
        size_t keep = appended ? 0 : run.size();          // an append that failed stays pending; past the gap goes
        dropped[d] += rest.size() - keep;
        rest.resize(keep);
        std::cerr << ops.prog << " apply: ALERT day " << d << ": " << dropped[d] << " records past a gap dropped (over "
                  << (PENDING_CAP >> 20) << " MB pending): needs a fresh export (osa_repl_hub copy: ROOT/export.request)\n";
      }
      write_pending(d, rest);
      // 11/20/2026 (review R4): a day whose next pending record is past a gap waits for records that may never come
      // (lost upstream): said once a pass in .repl_spool/gaps (day have_seq next_pending pending_count) and the log;
      // the cure is a fresh export of the database (osa_repl_hub copy: ROOT/export.request)
      if(!rest.empty()) {
        RecordHeader h0;
        auto &b0 = rest.front();
        memcpy(&h0, b0.data() + (b0[4] == 2 ? 20 + 4 * (size_t)*(uint32_t *)(b0.data() + 16) : 16), sizeof h0);
        uint64_t now_have = ops.seq(d);
        if(h0.seq > now_have + 1) gaps[d] = {now_have, h0.seq, rest.size()};
        else gaps.erase(d);
      } else if(dropped.count(d)) gaps[d] = {ops.seq(d), 0, (size_t)dropped[d]};
      else gaps.erase(d);
    }
    {
      std::string gp = st + "/gaps", gt = gp + ".tmp";
      if(gaps.empty()) sf::remove(gp, ec);
      else {
        { std::ofstream o(gt); for(auto &g : gaps) o << g.first << " " << std::get<0>(g.second) << " " << std::get<1>(g.second) << " " << std::get<2>(g.second) << "\n"; }
        sf::rename(gt, gp, ec);
        static time_t said = 0;
        if(time(nullptr) - said >= 600) {
          said = time(nullptr);
          for(auto &g : gaps) std::cerr << ops.prog << " apply: ALERT day " << g.first << " waits past a gap: has seq " << std::get<0>(g.second)
                                        << ", next pending " << std::get<1>(g.second) << " (" << std::get<2>(g.second) << " pending): needs a fresh export\n";
        }
      }
    }
    if(n) { osaoodb::save_pos(posf, pos); osaoodb::spool_prune(spool, pos); }
    if(n == 0) for(int i = 0; i < secs * 10 && !stop; i++) usleep(100000);
  }
  return 0;
}

}  // namespace osart

#endif
