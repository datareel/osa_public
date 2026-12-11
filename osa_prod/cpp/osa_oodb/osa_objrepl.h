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
// osa_objrepl.h: how a production OSA database hands its objects to the replication (since 11/19/2026: the host's
// ONE DataReel 7.5 gxObjRepl node, owned by osa_repl_hub, every database in one stream on port 2073).
//
// osaoodb::ReplRoot: open(osa_data, NAME) -> put(class, id, bytes) ... commit() after the database's own commit:
// the objects go to the database's OUT spool db/objrepl/spool/NAME (osa_spool.h, fdatasync'd), the hub puts them in
// the node as "NAME-CLASS" and pumps. Only databases listed in $OSA_DATA/flags/replicate ("db/NAME") replicate; dev
// (osa_public) and candidate cores never do. A failure is logged and counted, never stops the writer. Vectors travel
// inside the objects; each node builds its indexes (osa_repl_dbs.h).
//
// Header only.
// ----------------------------------------------------------- //
#ifndef OSA_OODB_OBJREPL_H
#define OSA_OODB_OBJREPL_H

#include <cstdint>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <system_error>
#include <filesystem>
#include <functional>

#include <map>
#include "gxobjrepl.h"
#include "osa_spool.h"

namespace osaoodb {

// The folders of $OSA_DATA/flags/replicate (comments and blanks skipped). A line naming a dev root, a candidate core,
// an absolute path or ".." is refused here too (osa_data_flags.sh osa_replicate_list is the same rule)
inline std::set<std::string> replicate_list(const std::string &osa_data) {
  std::set<std::string> out;
  std::ifstream in(osa_data + "/flags/replicate");
  std::string line;
  while(std::getline(in, line)) {
    size_t h = line.find('#');
    if(h != std::string::npos) line.erase(h);
    size_t a = line.find_first_not_of(" \t\r"), b = line.find_last_not_of(" \t\r");
    if(a == std::string::npos) continue;
    line = line.substr(a, b - a + 1);
    if(line.empty() || line[0] == '/' || line.find("..") != std::string::npos) continue;
    if(line.rfind("cores/", 0) == 0 || line.find("/cores/") != std::string::npos) continue;
    if(line.rfind("osa_public", 0) == 0) continue;
    out.insert(line);
  }
  return out;
}

class ReplRoot {
public:
  ReplRoot() = default;
  ~ReplRoot() { close(); }
  ReplRoot(const ReplRoot &) = delete;
  ReplRoot &operator=(const ReplRoot &) = delete;

  // 11/19/2026 (the owner: DataReel 7.4's own replication, one node, one stream on 2073): a database no longer opens a
  // gxObjRepl node itself. It writes the objects of each of its commits to its OUT spool db/objrepl/spool/NAME
  // (osa_spool.h); the host's one hub (osa_repl_hub primary) owns the node and sends them. Open when the database is
  // in flags/replicate and the hub is set up (db/objrepl/hub/objrepl.conf names the standby); else disabled.
  // DB_DIR: the databases' folder when it is not $OSA_DATA/db. INDEX: kept for the callers (the hub has the indexes)
  bool open(const std::string &osa_data, const std::string &name, const std::string &db_dir = "",
            const std::string &index = "") {
    (void)index;
    close();
    name_ = name;
    std::string db = db_dir.empty() ? osa_data + "/db" : db_dir;
    root_ = db + "/objrepl/spool/" + name;
    const char *env = getenv("OSA_OBJREPL");
    if(env && std::string(env) == "0") { why_ = "OSA_OBJREPL=0"; return false; }
    if(!replicate_list(osa_data).count("db/" + name)) { why_ = "db/" + name + " is not in flags/replicate"; return false; }
    std::string conf = db + "/objrepl/hub/objrepl.conf";
    std::error_code ec;
    if(!hub_names_copy(conf)) { why_ = conf + " names no copy (the hub is not set up)"; return false; }
    std::string w;
    if(!spool_.open(root_, w)) return fail(w);
    std::filesystem::create_directories(root_ + "/marks", ec);
    open_ = true;
    status("open");
    return true;
  }
  void close() {
    // 11/20/2026 (review R8): a batch kept after a failed spool write (its database commit is done) is written once more
    // at close, never dropped; a batch never committed by the writer (pending_ without a database commit) is the
    // writer's rollback() to make
    if(open_) {
      if(spool_.pending_bytes() && kept_) { if(!spool_.commit()) error("spool write failed at close in " + root_ + ": the batch is lost to the standby (a fill sends it again)"); }
      spool_.rollback(); status("closed"); spool_.close();
    }
    open_ = false;
    marks_.clear();
  }

  // One object (CLS = its class). A batch over MAX_COMMIT_BYTES goes as several transactions, in order; each
  // database's mark goes last, so a copy applies a day only once all of it is there
  static const size_t MAX_COMMIT_BYTES = 40u * 1024 * 1024;
  void put(const std::string &cls, uint64_t id, const void *bytes, uint32_t n) {
    if(!open_) return;
    if(spool_.pending_bytes() + n > MAX_COMMIT_BYTES) commit();
    spool_.put(cls, id, bytes, n);
    if(cls == "days") marks_[id].assign((const char *)bytes, n);
    pending_++;
  }
  // 11/24/2026: bytes kept after a "days" mark in ROOT/marks/ID only (never sent): the writer's own note of what the
  // mark was sent from (news_repl.h: the day's commit generation, so a start finds a day changed and never sent).
  // Call right after put("days", ID, ...); last_mark() returns the mark and these bytes
  void mark_local(uint64_t id, const void *bytes, uint32_t n) {
    if(!open_) return;
    auto it = marks_.find(id);
    if(it != marks_.end()) it->second.append((const char *)bytes, n);
  }
  void remove(const std::string &cls, uint64_t id) {
    if(!open_) return;
    spool_.remove(cls, id);
    pending_++;
  }
  // The batch as one spool transaction (fdatasync'd). Returns false on a failure (logged; the writer goes on)
  bool commit() {
    if(!open_ || !pending_) return true;
    // 11/20/2026 (review): a failed spool write keeps the batch (the spool keeps its records): the next commit writes it
    // again with what follows, so a database commit is never lost to the standby
    if(!spool_.commit()) { kept_ = true; error("spool write failed in " + root_ + " (kept: written with the next commit)"); return false; }
    kept_ = false;
    for(auto &m : marks_) {                     // the last mark of each "days" id, for the writer's next open
      std::string p = root_ + "/marks/" + std::to_string(m.first), t = p + ".tmp";
      std::ofstream(t, std::ios::binary).write(m.second.data(), (std::streamsize)m.second.size());
      std::rename(t.c_str(), p.c_str());
    }
    marks_.clear();
    commits_++; objects_ += pending_; pending_ = 0;
    status("ok");
    return true;
  }
  void rollback() { if(open_) spool_.rollback(); pending_ = 0; marks_.clear(); kept_ = false; }
  // The hub sends; a writer never waits on the network
  int pump() { return open_ ? 0 : -1; }
  int drain(int seconds) { (void)seconds; return open_ ? 0 : -1; }
  // The last "days" mark this database committed with ID (its writer reads it back on a later open)
  bool last_mark(uint64_t id, std::vector<unsigned char> &b) {
    b.clear();
    std::ifstream in(root_ + "/marks/" + std::to_string(id), std::ios::binary);
    if(!in) return false;
    b.assign(std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>());
    return !b.empty();
  }

  bool enabled() const { return open_; }
  bool failed() const { return failed_; }
  const std::string &why() const { return why_; }
  const std::string &root() const { return root_; }   // the OUT spool folder (fill requests and send state live here)
  unsigned long long commits() const { return commits_; }
  unsigned long long objects() const { return objects_; }
  unsigned long long errors() const { return errors_; }
  // Messages go here (default: stderr, one line each, "osa_objrepl NAME: ...")
  std::function<void(const std::string &)> log = nullptr;

  static bool hub_names_copy(const std::string &conf) {
    std::ifstream in(conf);
    std::string line;
    while(std::getline(in, line)) {
      std::istringstream ss(line);
      std::string k, v;
      if(ss >> k >> v && k == "copy" && !v.empty()) return true;
    }
    return false;
  }

private:
  bool kept_ = false;                  // a committed batch whose spool write failed, still in the spool writer

  bool fail(const std::string &m) {
    failed_ = true; why_ = m; errors_++;
    log_(m);
    return false;
  }
  void error(const std::string &m) {
    errors_++; why_ = m;
    log_(m);
    status("error");
  }
  void log_(const std::string &m) {
    std::string line = "osa_objrepl " + name_ + ": " + m;
    if(log) log(line); else fprintf(stderr, "%s\n", line.c_str());
  }
  void status(const char *state) {
    std::string p = root_ + "/osa_objrepl.status", t = p + ".tmp";
    FILE *f = fopen(t.c_str(), "w");
    if(!f) return;
    fprintf(f, "state %s\ntime %lld\ncommits %llu\nobjects %llu\nerrors %llu\nlast_error %s\n", state,
            (long long)time(nullptr), commits_, objects_, errors_, why_.c_str());
    fclose(f);
    std::rename(t.c_str(), p.c_str());
  }

  SpoolWriter spool_;
  std::map<uint64_t, std::string> marks_;
  std::string name_, root_, why_;
  bool open_ = false, failed_ = false;
  unsigned long long commits_ = 0, objects_ = 0, errors_ = 0, pending_ = 0;
};

}  // namespace osaoodb

#endif
