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
// osa_spool.h: the object spools between the OSA databases and the one DataReel 7.5 gxObjRepl node of a host
// (the owner 11/19/2026: replication only through DataReel 7.4's own gxObjRepl, every database in one stream on port
// 2073, only objects over the wire, indexes built on the other side).
//
// A gxObjRepl node is opened by one process. So on each host one hub (osa_repl_hub) owns the node and the databases
// talk to it through spools:
//   primary host:  each database's writer appends the objects of every commit to its OUT spool
//                  (db/objrepl/spool/NAME); the hub puts them into the node and pumps the one stream to the standby
//   standby host:  the hub (the node's copy, listening on 2073) writes what each commit changed to that database's IN
//                  spool; the database's apply reads it and builds its own stores and indexes
//
// A spool is a folder of segment files <ns>.spl (names sort in write order), records appended and never changed:
//   0 u32 magic "OSP1"  4 u8 op (1 put, 2 remove, 3 commit, 4 reset)  5 u8 0  6 u16 class name bytes
//   8 u32 object bytes  12 u64 id  20 class name  ...  object bytes  ...  u32 CRC-32 of everything before it
// A transaction is the records up to a commit record; a reader only ever returns whole transactions, so a torn tail
// (a writer that died mid-commit) is never read. "reset" (IN spools only) = drop everything and take what follows.
// The writer fdatasyncs at each commit. The reader's position (segment, offset) is the consumer's to keep; segments
// wholly before it are removed by prune(), never the newest.
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_OODB_SPOOL_H
#define OSA_OODB_SPOOL_H

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>
#ifndef _WIN32
#include <fcntl.h>
#include <unistd.h>
#endif

#include "gxcrc32.h"

namespace osaoodb {

namespace sfs = std::filesystem;

const uint32_t SPOOL_MAGIC = 0x3150534fu;   // "OSP1"
enum SpoolOp : uint8_t { SP_PUT = 1, SP_REMOVE = 2, SP_COMMIT = 3, SP_RESET = 4 };
const size_t SPOOL_SEGMENT_BYTES = 64u * 1024 * 1024;

struct SpoolRec {
  uint8_t op = 0;
  std::string cls;
  uint64_t id = 0;
  std::string bytes;
};

inline uint32_t spool_crc(const std::string &b) {
  return (uint32_t)datareel::calcCRC32((char *)b.data(), (unsigned)b.size());
}

inline std::vector<std::string> spool_segments_of(const std::string &dir) {
  std::vector<std::string> v;
  std::error_code ec;
  for(auto &e : sfs::directory_iterator(dir, ec))
    if(e.is_regular_file() && e.path().extension() == ".spl") v.push_back(e.path().filename().string());
  std::sort(v.begin(), v.end());
  return v;
}

// ---- writer: one process per spool ----
class SpoolWriter {
public:
  ~SpoolWriter() { close(); }
  bool open(const std::string &dir, std::string &why) {
    close();
    dir_ = dir;
    std::error_code ec;
    sfs::create_directories(dir_, ec);
    if(ec) { why = dir_ + ": " + ec.message(); return false; }
    // 11/20/2026 (review): new segment names never sort before the newest one there (a clock stepped back would put a
    // new segment before the reader's position: skipped and pruned)
    last_ns_ = 0;
    for(auto &n : spool_segments_of(dir_)) last_ns_ = std::max(last_ns_, std::strtoll(n.c_str(), nullptr, 10));
    return true;
  }
  void close() {
    if(f_) { std::fclose(f_); f_ = nullptr; }
  }
  void put(const std::string &cls, uint64_t id, const void *bytes, uint32_t n) { add(SP_PUT, cls, id, bytes, n); }
  void remove(const std::string &cls, uint64_t id) { add(SP_REMOVE, cls, id, nullptr, 0); }
  void reset() { add(SP_RESET, "", 0, nullptr, 0); }
  // The transaction's records and its commit, durable (fdatasync) before it returns. False on a write failure
  bool commit() {
    if(pending_.empty()) return true;
    add_to(pending_, SP_COMMIT, "", 0, nullptr, 0);
    if(!f_ || seg_bytes_ >= SPOOL_SEGMENT_BYTES) { if(!rotate()) { pending_.resize(pending_.size() - commit_rec_bytes()); return false; } }
    size_t before = seg_bytes_;
    bool ok = std::fwrite(pending_.data(), 1, pending_.size(), f_) == pending_.size() && std::fflush(f_) == 0;
#ifndef _WIN32
    if(!ok) {
      // 11/20/2026 (review): a short write leaves no torn bytes for the next transaction to follow: the segment is cut
      // back to its last whole transaction (a reader never passes an incomplete one: no commit record, no CRC), else
      // the next commit starts a new segment. The batch is kept for the next commit
      std::clearerr(f_);
      if(ftruncate(fileno(f_), (off_t)before) == 0 && fseeko(f_, 0, SEEK_END) == 0) seg_bytes_ = before;
      else { close(); seg_bytes_ = SPOOL_SEGMENT_BYTES; }
      pending_.resize(pending_.size() - commit_rec_bytes());
      return false;
    }
    if(fdatasync(fileno(f_)) != 0) {
      // the whole transaction is written and visible (a reader may have taken it): never cut back; it is not known to
      // be durable, so the segment is closed (the next commit starts a new one) and the failure reported
      seg_bytes_ += pending_.size();
      pending_.clear();
      close();
      seg_bytes_ = SPOOL_SEGMENT_BYTES;
      return false;
    }
#endif
    seg_bytes_ += pending_.size();
    pending_.clear();
    return ok;
  }
  void rollback() { pending_.clear(); }
  static size_t commit_rec_bytes() { return 24; }   // a commit record: 20 header bytes + its CRC
  size_t pending_bytes() const { return pending_.size(); }
  const std::string &dir() const { return dir_; }

private:
  static void add_to(std::string &out, uint8_t op, const std::string &cls, uint64_t id, const void *bytes, uint32_t n) {
    std::string r(20, '\0');
    uint32_t m = SPOOL_MAGIC;
    uint16_t cl = (uint16_t)cls.size();
    memcpy(&r[0], &m, 4); r[4] = (char)op; memcpy(&r[6], &cl, 2); memcpy(&r[8], &n, 4); memcpy(&r[12], &id, 8);
    r += cls;
    if(n) r.append((const char *)bytes, n);
    uint32_t c = spool_crc(r);
    r.append((const char *)&c, 4);
    out += r;
  }
  void add(uint8_t op, const std::string &cls, uint64_t id, const void *bytes, uint32_t n) { add_to(pending_, op, cls, id, bytes, n); }
  bool rotate() {
    close();
    long long ns = (long long)std::chrono::duration_cast<std::chrono::nanoseconds>(
                       std::chrono::system_clock::now().time_since_epoch()).count();
    if(ns <= last_ns_) ns = last_ns_ + 1;
    last_ns_ = ns;
    char name[64];
    snprintf(name, sizeof(name), "%020lld.spl", ns);
    f_ = std::fopen((dir_ + "/" + name).c_str(), "ab");
    seg_bytes_ = 0;
#ifndef _WIN32
    if(f_) { int dfd = ::open(dir_.c_str(), O_RDONLY | O_DIRECTORY); if(dfd >= 0) { fsync(dfd); ::close(dfd); } }   // the new name is durable
#endif
    return f_ != nullptr;
  }
  std::string dir_, pending_;
  FILE *f_ = nullptr;
  size_t seg_bytes_ = 0;
  long long last_ns_ = 0;
};

// ---- reader ----
struct SpoolPos {
  std::string seg;      // segment file name ("" = the start)
  uint64_t off = 0;
};

inline std::vector<std::string> spool_segments(const std::string &dir) {
  std::vector<std::string> v;
  std::error_code ec;
  for(auto &e : sfs::directory_iterator(dir, ec))
    if(e.is_regular_file() && e.path().extension() == ".spl") v.push_back(e.path().filename().string());
  std::sort(v.begin(), v.end());
  return v;
}

// The next whole transaction after POS (its records without the commit record); advances POS past it. False when
// there is none yet (or only a torn tail). A record that fails its CRC in the middle of a segment is an error (why)
class SpoolReader {
public:
  bool next(const std::string &dir, SpoolPos &pos, std::vector<SpoolRec> &txn, std::string &why) {
    txn.clear();
    why.clear();
    std::vector<std::string> segs = spool_segments(dir);
    size_t i = 0;
    if(!pos.seg.empty()) {
      while(i < segs.size() && segs[i] < pos.seg) i++;
      if(i == segs.size() || segs[i] != pos.seg) { if(i < segs.size()) { pos.seg = segs[i]; pos.off = 0; } else return false; }
    } else if(!segs.empty()) { pos.seg = segs[0]; pos.off = 0; } else return false;
    for(; i < segs.size(); i++) {
      if(segs[i] != pos.seg) { pos.seg = segs[i]; pos.off = 0; }
      std::string path = dir + "/" + pos.seg;
      std::error_code ec;
      uint64_t size = (uint64_t)sfs::file_size(path, ec);
      if(ec || pos.off >= size) continue;                 // this segment is read to its end: the next one
      std::ifstream in(path, std::ios::binary);
      in.seekg((std::streamoff)pos.off);
      uint64_t at = pos.off;
      std::vector<SpoolRec> recs;
      while(at + 24 <= size) {
        char h[20];
        if(!in.read(h, 20)) break;
        uint32_t m, n; uint16_t cl; uint64_t id;
        memcpy(&m, h, 4); memcpy(&cl, h + 6, 2); memcpy(&n, h + 8, 4); memcpy(&id, h + 12, 8);
        if(m != SPOOL_MAGIC) { why = path + " offset " + std::to_string(at) + ": no record"; return false; }
        uint64_t len = 20 + (uint64_t)cl + n + 4;
        if(at + len > size) break;                         // a tail still being written (or torn)
        std::string body(h, 20);
        body.resize(20 + cl + n);
        if(cl + n && !in.read(&body[20], (std::streamsize)(cl + n))) break;
        uint32_t c;
        if(!in.read((char *)&c, 4)) break;
        if(c != spool_crc(body)) {
          // a torn tail is cut at the next commit by the writer's next transaction only if it is the last segment;
          // in an older segment it is damage
          if(i + 1 < segs.size()) { why = path + " offset " + std::to_string(at) + ": CRC"; return false; }
          break;
        }
        at += len;
        SpoolRec r;
        r.op = (uint8_t)h[4];
        r.cls = body.substr(20, cl);
        r.id = id;
        r.bytes = body.substr(20 + cl);
        if(r.op == SP_COMMIT) { txn.swap(recs); pos.off = at; return true; }
        recs.push_back(std::move(r));
      }
      // no commit after pos in this segment: a newer segment means the writer moved on (its tail was torn)
      if(i + 1 < segs.size()) continue;
      return false;
    }
    return false;
  }
};

// Segments wholly before POS go (never the newest one)
inline void spool_prune(const std::string &dir, const SpoolPos &pos) {
  std::vector<std::string> segs = spool_segments(dir);
  std::error_code ec;
  for(size_t i = 0; i + 1 < segs.size(); i++)
    if(!pos.seg.empty() && segs[i] < pos.seg) sfs::remove(dir + "/" + segs[i], ec);
}

inline bool load_pos(const std::string &path, SpoolPos &p) {
  std::ifstream in(path);
  return (bool)(in >> p.seg >> p.off);
}
// the position, durable before it is renamed in (11/20/2026 review: prune runs right after it)
inline void save_pos(const std::string &path, const SpoolPos &p) {
  std::string t = path + ".tmp";
  std::string body = (p.seg.empty() ? std::string("-") : p.seg) + " " + std::to_string(p.off) + "\n";
#ifndef _WIN32
  int fd = ::open(t.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if(fd < 0) return;
  bool ok = ::write(fd, body.data(), body.size()) == (ssize_t)body.size() && fsync(fd) == 0;
  ::close(fd);
  if(!ok) return;
#else
  { std::ofstream o(t); o << body; }
#endif
  std::rename(t.c_str(), path.c_str());
}

}  // namespace osaoodb

#endif
