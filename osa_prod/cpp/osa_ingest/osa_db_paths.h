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
// osa_db_paths.h: where the OSA databases live and how a finished one
// is published (install 2026-11-02n; the Python side is
// python/osa_news/osa_news/datapaths.py, keep the two in step).
//
//   $OSA_DATA/db/   finished databases and permanent stores (backed up,
//                   DRCM mirrored): db/news/store, db/news_learn,
//                   db/realtime/<day>, db/patterns, db/journal, db/monitor
//   $OSAvar         processing space: the writers build there and
//                   PUBLISH the finished copy to db/
//
//   DbRoot(data)        $OSAdb, else <data>/db
//   DirId(dir)          a folder's identity: changes when a publish swaps it
//   RealtimeDayDir(realtime, day)  a realtime day for readers: the live
//                       realtime/<day>, else db/realtime/<day>, else the
//                       var archive/YYYY/MM/DD
//   Pick(new, old)      new when it exists, else old when that exists,
//                       else new: the read fallback until the migration
//                       (install_20261102n/migrate_paths.py) copied it
//   PublishDir(src, dst) copy src to a hidden <dst>.tmp-<pid> sibling,
//                       fsync every file and the folder, then swap it in
//                       with one renameat2(RENAME_EXCHANGE) (rename when
//                       dst is new): a reader sees the old or the new
//                       copy, never a part of one. *.lock, *.jnl and
//                       *.tmp* are left out. The DRCM mirror's "*.tmp*"
//                       exclude keeps the half-made copy off the other node.
//                       The old copy stays as .<name>.tmp-old-<ns> until a
//                       publish at least 2 minutes later (readers that opened
//                       it before the swap still find all its files). Since
//                       12/04/2026 any publish into the folder removes every
//                       old copy there past the 2 minutes, whatever its name
//                       (a realtime day is published once or twice, so its
//                       old copy used to stay for good: 74 copies, 39 GB).
//
// Header only, C++17 <filesystem>. On Windows the swap is two
// MoveFileEx calls (the destination is briefly absent: readers fall
// back to the var copy).
// ----------------------------------------------------------- //
#ifndef OSA_DB_PATHS_H
#define OSA_DB_PATHS_H

#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <functional>
#include <string>
#include <system_error>
#include <vector>

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <process.h>
#else
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>
#if defined(__linux__)
#include <sys/ioctl.h>
#include <linux/fs.h>               // FICLONE: a reflink copy (XFS reflink=1, btrfs)
#endif
#endif

namespace osadb {

namespace fs = std::filesystem;

inline std::string DbRoot(const std::string &data) {
  const char *e = getenv("OSAdb");
  if(e && *e) return e;
  return data + "/db";
}

// The db root a program uses: --db when given; else, when --var was given, the db/ next to it (<var>/../db: the
// production $OSAvar is <data>/var, and a test's own var never reaches the live db/); else, when --data was
// given, <data>/db; else $OSAdb, else <data>/db.
inline std::string DbRootFor(const std::string &db_arg, const std::string &var_arg, const std::string &data_arg,
                             const std::string &data) {
  if(!db_arg.empty()) return db_arg;
  if(!var_arg.empty()) {
    fs::path v = fs::path(var_arg).lexically_normal();
    if(!v.has_filename()) v = v.parent_path();
    return (v.parent_path() / "db").string();
  }
  if(!data_arg.empty()) return data_arg + "/db";
  return DbRoot(data);
}

inline bool Exists(const std::string &p) {
  std::error_code ec;
  return fs::exists(p, ec);
}

inline std::string Pick(const std::string &new_path, const std::string &old_path) {
  if(Exists(new_path)) return new_path;
  if(Exists(old_path)) return old_path;
  return new_path;
}

// The identity of a folder (device + inode; 0 when it can't be read or on Windows). A publish swaps a new
// folder in under the same name, so a reader that opened a database's files one by one checks that the
// folder's id is the same after its read as before it: if not, a publish happened meanwhile and it reads
// again (otherwise it might hold learn.gxd of one copy and an index of the other).
inline uint64_t DirId(const std::string &p) {
#ifdef _WIN32
  (void)p;
  return 0;
#else
  struct stat st;
  if(stat(p.c_str(), &st) != 0) return 0;
  return ((uint64_t)st.st_dev << 40) ^ (uint64_t)st.st_ino;
#endif
}

inline bool SkipName(const std::string &n) {
  auto ends = [&](const char *s) { std::string t(s); return n.size() >= t.size() && n.compare(n.size() - t.size(), t.size(), t) == 0; };
  return ends(".lock") || ends(".jnl") || n.find(".tmp") != std::string::npos;
}

inline void SyncPath(const std::string &p, bool dir) {
#ifdef _WIN32
  (void)p; (void)dir;
#else
  int fd = open(p.c_str(), O_RDONLY | (dir ? O_DIRECTORY : 0));
  if(fd >= 0) { fsync(fd); close(fd); }
#endif
}

// The bytes PublishDir copied and the bytes it cloned (a reflink shares the blocks: no data is written)
struct CopyStats { uint64_t copied = 0, cloned = 0; };
inline CopyStats &LastCopy() { static CopyStats s; return s; }

// One file: a reflink clone where the file system has them, else a byte copy
inline bool CopyOneFile(const fs::path &from, const fs::path &to, std::error_code &ec) {
#if defined(__linux__) && defined(FICLONE)
  int in = ::open(from.c_str(), O_RDONLY | O_CLOEXEC);
  if(in >= 0) {
    int out = ::open(to.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if(out >= 0) {
      bool ok = ::ioctl(out, FICLONE, in) == 0;
      ::close(out);
      ::close(in);
      if(ok) {
        std::error_code e2;
        LastCopy().cloned += (uint64_t)fs::file_size(from, e2);
        std::error_code ep;
        fs::permissions(to, fs::status(from, ep).permissions(), ep);
        return true;
      }
    } else ::close(in);
  }
#endif
  fs::copy_file(from, to, fs::copy_options::overwrite_existing, ec);
  if(ec) return false;
  std::error_code e2;
  LastCopy().copied += (uint64_t)fs::file_size(from, e2);
  return true;
}

inline bool CopyTree(const fs::path &src, const fs::path &dst, std::string *why) {
  std::error_code ec;
  fs::create_directories(dst, ec);
  if(ec) { if(why) *why = dst.string() + ": " + ec.message(); return false; }
  for(auto &e : fs::directory_iterator(src, ec)) {
    std::string name = e.path().filename().string();
    if(SkipName(name)) continue;
    fs::path to = dst / name;
    if(e.is_directory() && !e.is_symlink()) {
      if(!CopyTree(e.path(), to, why)) return false;
    } else if(e.is_regular_file()) {
      if(!CopyOneFile(e.path(), to, ec)) { if(why) *why = to.string() + ": " + ec.message(); return false; }
      std::error_code ec2;
      fs::last_write_time(to, fs::last_write_time(e.path(), ec2), ec2);
      SyncPath(to.string(), false);
    }
  }
  if(ec) { if(why) *why = src.string() + ": " + ec.message(); return false; }
  SyncPath(dst.string(), true);
  return true;
}

inline int ProcessId() {
#ifdef _WIN32
  return (int)GetCurrentProcessId();
#else
  return (int)getpid();
#endif
}

// Swap two existing paths in one step; false when the system can't.
inline bool Exchange(const std::string &a, const std::string &b) {
#if defined(__linux__) && defined(SYS_renameat2)
  return syscall(SYS_renameat2, AT_FDCWD, a.c_str(), AT_FDCWD, b.c_str(), 2u /* RENAME_EXCHANGE */) == 0;
#else
  (void)a; (void)b;
  return false;
#endif
}

// The swapped-out copy is kept as .<name>.tmp-old-<ns> for readers that opened it just before the swap; earlier
// ones older than OLD_GRACE_SEC are removed (the same rule as datapaths.py _retire)
static const int OLD_GRACE_SEC = 120;

inline int64_t NowNs() {
  return (int64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(
             std::chrono::system_clock::now().time_since_epoch()).count();
}

// every old copy in DIR (".<any name>.tmp-old-<ns>") retired more than OLD_GRACE_SEC ago: removed. A reader that
// still has one of its files open keeps reading it (the file goes when it is closed). The number removed
inline int SweepRetired(const fs::path &dir) {
  std::error_code ec;
  int64_t now = NowNs();
  static const std::string mark = ".tmp-old-";
  std::vector<fs::path> gone;
  for(auto it = fs::directory_iterator(dir, ec); !ec && it != fs::directory_iterator(); it.increment(ec)) {
    std::string n = it->path().filename().string();
    size_t at = n.rfind(mark);
    if(n.empty() || n[0] != '.' || at == std::string::npos || at == 0) continue;
    const char *ts = n.c_str() + at + mark.size();
    if(!*ts || std::strspn(ts, "0123456789") != std::strlen(ts)) continue;
    int64_t t = atoll(ts);
    if(t > 0 && now - t > (int64_t)OLD_GRACE_SEC * 1000000000LL) gone.push_back(it->path());
  }
  for(auto &p : gone) { std::error_code e2; fs::remove_all(p, e2); }
  return (int)gone.size();
}

inline void Retire(const std::string &old, const fs::path &dst) {
  std::error_code ec;
  std::string prefix = "." + dst.filename().string() + ".tmp-old-";
  fs::rename(old, dst.parent_path() / (prefix + std::to_string(NowNs())), ec);
  if(ec) { fs::remove_all(old, ec); return; }
  SweepRetired(dst.parent_path());
}

// still_ok (optional) runs after the copy and before the swap: false (the source changed while it was copied,
// e.g. another process's commit generation moved) drops the copy and PublishDir returns false.
inline bool PublishDir(const std::string &src, const std::string &dst, std::string *why = nullptr,
                       const std::function<bool()> &still_ok = nullptr) {
  std::error_code ec;
  if(!fs::is_directory(src, ec)) { if(why) *why = "nothing to publish: " + src; return false; }
  fs::path d(dst);
  fs::create_directories(d.parent_path(), ec);
  std::string tmp = (d.parent_path() / ("." + d.filename().string() + ".tmp-" + std::to_string(ProcessId()))).string();
  fs::remove_all(tmp, ec);
  if(!CopyTree(src, tmp, why)) { fs::remove_all(tmp, ec); return false; }
  if(still_ok && !still_ok()) {
    fs::remove_all(tmp, ec);
    if(why) *why = src + " changed while it was copied";
    return false;
  }
  if(Exists(dst)) {
    if(Exchange(tmp, dst)) {
      Retire(tmp, d);                                       // tmp now holds the old copy
    } else {
      std::string old = (d.parent_path() / ("." + d.filename().string() + ".tmp-swap-" + std::to_string(ProcessId()))).string();
      fs::rename(dst, old, ec);
      if(ec) { if(why) *why = dst + ": " + ec.message(); fs::remove_all(tmp, ec); return false; }
      fs::rename(tmp, dst, ec);
      if(ec) { if(why) *why = dst + ": " + ec.message(); return false; }
      Retire(old, d);
    }
  } else {
    fs::rename(tmp, dst, ec);
    if(ec) { if(why) *why = dst + ": " + ec.message(); fs::remove_all(tmp, ec); return false; }
  }
  SyncPath(d.parent_path().string(), true);
  return true;
}

// ---- the realtime database's days ----
// db/realtime of a realtime root (<data>/var/osa_monitor/realtime): $OSAdb/realtime, else <data>/db/realtime
// (the realtime root's third parent is the data root when $OSAvar is the default <data>/var)
inline std::string RealtimeDbDir(const std::string &realtime_root) {
  const char *e = getenv("OSAdb");
  if(e && *e) return std::string(e) + "/realtime";
  fs::path p(realtime_root);
  return (p.parent_path().parent_path().parent_path() / "db" / "realtime").string();
}

inline bool HasDay(const std::string &dir) {
  return Exists(dir + "/commit.bin") || Exists(dir + "/events.sqlite") || Exists(dir + "/events.gxd");
}

// Where a day's realtime database is read: realtime/<day> while osa_ingest keeps it there (the live look-back
// days, or a day just remade by --rebuild), else the published copy db/realtime/<day>, else the var archive
// <var>/osa_monitor/archive/YYYY/MM/DD (before the migration). '' when none has it.
inline std::string RealtimeDayDir(const std::string &realtime_root, const std::string &day,
                                  std::string db_realtime = "") {
  std::string live = realtime_root + "/" + day;
  if(HasDay(live)) return live;
  if(day.size() != 10) return "";
  if(db_realtime.empty()) db_realtime = RealtimeDbDir(realtime_root);
  std::string pub = db_realtime + "/" + day;
  if(HasDay(pub)) return pub;
  fs::path up = fs::path(realtime_root).parent_path();
  std::string arc = (up / "archive" / day.substr(0, 4) / day.substr(5, 2) / day.substr(8, 2)).string();
  if(HasDay(arc)) return arc;
  return "";
}

}  // namespace osadb

#endif
