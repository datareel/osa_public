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
// osa_repl_hub: the ONE DataReel 7.5 gxObjRepl node of a host, holding every production OSA database (the owner
// 11/19/2026: "the replication is over 1 TCP port 2073 and all the database stream objects over that 1 port";
// "only objects go over the wire"; "the indexes get built on the other side"; DataReel 7.4's own replication).
//
//   osa_repl_hub primary [--data DIR] [--db DIR] [--no-index]      the primary host: owns db/objrepl/hub (gxObjRepl PRIMARY, its
//        objrepl.conf names the standby: "copy HOST:2073"); takes each database's OUT spool (db/objrepl/spool/NAME,
//        written by the database's writer after each of its commits, osa_spool.h) in order and puts the objects in
//        the node as "NAME-CLASS", one node commit per writer transaction, then pumps the one stream
//   osa_repl_hub copy --root DIR --conf FILE --spool-in DIR      the standby: the node's copy (objrepl.conf
//        "listen 0.0.0.0:2073"); after each applied commit it writes the objects that commit changed to the IN spool
//        of their database (DIR/NAME), which the database's apply reads (--repl-apply-spool) to build its stores
//   osa_repl_hub status [--root DIR]
//
// How the copy knows what a commit changed: with every node commit the primary hub also puts "_log" (ring id
// 1..1000000: the database, id and kind of each change) and "_meta" (id 1: the commit counter). A copy that fell
// further behind than the ring (or took a full send) writes a reset and every object of every database instead.
// Only gxObjRepl objects travel; each node builds the indexes of osa_repl_dbs.h from them.
//
// 12/04/2026 (workstation memory): --no-index on the primary too. gxVectorIndex keeps every node of a .vix (vector, tags,
// graph) in the heap while it is open, and an update is a delete (the old node stays as a stepping stone) plus an insert,
// so the hub's patterns_pat_setup.vix (5.3 GB on disk) grew the hub to 12 GB RSS+swap in 13 hours. Nothing reads the
// hub's own indexes (the databases build theirs from their spools; the standby copy has run --no-index since 11/19), and
// gxObjRepl drops an index file it is no longer configured for when it opens, so the node then keeps ids only.
// ----------------------------------------------------------- //
#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <thread>
#include <vector>
#include <unistd.h>

#include "gxobjrepl.h"
#include "osa_objrepl.h"
#include "osa_repl_dbs.h"
#include "osa_spool.h"

using namespace osaoodb;
namespace fs = std::filesystem;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

static const uint64_t RING = 1000000;
static const size_t MAX_COMMIT = 40u * 1024 * 1024;
static const int QUARANTINE_AFTER = 5;          // tries of one failing record before it is set aside

static void logm(const std::string &m) {
  char w[32];
  time_t t = time(nullptr);
  strftime(w, sizeof(w), "%F %T", localtime(&t));
  fprintf(stderr, "%s osa_repl_hub: %s\n", w, m.c_str());
}

static bool load_conf(const std::string &path, datareel::gxObjReplConfig &cfg, std::string &why) {
  std::ifstream in(path);
  if(!in) { why = path + ": cannot read"; return false; }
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
    if(!cfg.Set(k, v, &w)) { why = path + " line " + std::to_string(no) + ": " + w; return false; }
  }
  return true;
}

static void save_done(const std::string &path, uint64_t done) {   // durable (fsync) before the rename
  std::string t = path + ".tmp", body = std::to_string(done) + "\n";
  int fd = ::open(t.c_str(), O_WRONLY | O_CREAT | O_TRUNC, 0644);
  if(fd < 0) return;
  bool ok = ::write(fd, body.data(), body.size()) == (ssize_t)body.size() && fsync(fd) == 0;
  ::close(fd);
  if(ok) std::rename(t.c_str(), path.c_str());
}
static uint64_t ring_id(uint64_t counter) { return (counter - 1) % RING + 1; }

static void write_status(const std::string &path, const std::string &body) {
  std::string t = path + ".tmp";
  { std::ofstream o(t); o << body; }
  std::rename(t.c_str(), path.c_str());
}

// ---- primary ----
static int run_primary(const std::string &data, const std::string &db, bool no_index) {
  std::string root = db + "/objrepl/hub", conf = root + "/objrepl.conf", spools = db + "/objrepl/spool";
  datareel::gxObjReplConfig cfg;
  std::string why;
  if(!load_conf(conf, cfg, why)) { logm(why); return 2; }
  if(cfg.copy.empty()) { logm(conf + " names no copy"); return 2; }
  if(cfg.index.empty() && !no_index) cfg.index = node_index_config();
  if(cfg.name.empty() || cfg.name == "node") cfg.name = "osa-hub";
  cfg.log = [](const std::string &m) { logm(m); };
  datareel::gxObjRepl node;
  if(node.Open(root, cfg, datareel::gxObjRepl::PRIMARY) != 0) { logm("open " + root + ": " + node.Error()); return 2; }
  std::set<std::string> opened;
  for(auto &d : node.Databases()) opened.insert(d);
  auto ensure_db = [&](const std::string &d) {
    if(opened.count(d)) return true;
    if(node.OpenDatabase(d) != 0) { logm("open database " + d + ": " + node.Error()); return false; }
    opened.insert(d);
    return true;
  };
  if(!ensure_db("_log") || !ensure_db("_meta")) return 2;
  uint64_t counter = 0;
  {
    std::vector<unsigned char> b;
    if(node.Get("_meta", 1, b) == 0 && b.size() == 8) memcpy(&counter, b.data(), 8);
  }
  fs::create_directories(root + "/pos");
  logm("primary: " + root + " -> " + cfg.copy + ", commit " + std::to_string(counter));
  SpoolReader reader;
  unsigned long long commits = 0, objects = 0, errors = 0, quarantined = 0;
  std::map<std::string, int> fail_tries;          // a transaction's start position: how often it failed
  time_t last_status = 0;
  while(!g_stop) {
    std::set<std::string> listed = replicate_list(data);
    bool any = false, failed_turn = false;
    for(auto &d : repl_dbs()) {
      std::string name = d.name;
      if(!listed.count("db/" + name)) continue;
      std::string dir = spools + "/" + name, posf = root + "/pos/" + name + ".pos";
      SpoolPos pos;
      load_pos(posf, pos);
      if(pos.seg == "-") pos.seg.clear();
      for(int k = 0; k < 10 && !g_stop; k++) {           // up to 10 writer transactions a turn for one database
        std::vector<SpoolRec> txn;
        SpoolPos start = pos;
        std::string start_key = name + "@" + start.seg + ":" + std::to_string(start.off);
        if(!reader.next(dir, pos, txn, why)) {
          if(!why.empty()) {
            // 11/20/2026 (review R5): a spool the hub cannot read past (damage) is an ALERT, once in 10 minutes
            logm(name + ": " + why);
            errors++;
            static std::map<std::string, time_t> said;
            if(time(nullptr) - said[name] >= 600) {
              said[name] = time(nullptr);
              std::ofstream a(root + "/ALERT", std::ios::app);
              a << time(nullptr) << " ALERT " << name << ": the spool is stuck: " << why << "\n";
            }
          }
          break;
        }
        if(txn.empty()) { save_pos(posf, pos); continue; }
        // a database is opened between transactions only
        bool ok = true;
        for(auto &r : txn) if(r.op == SP_PUT || r.op == SP_REMOVE) ok = ok && ensure_db(node_db(name, r.cls));
        if(!ok) { errors++; break; }
        std::string log;
        size_t bytes = 0;
        bool in_txn = false;
        auto commit = [&]() -> bool {
          counter++;
          node.Put("_log", ring_id(counter), log.data(), (uint32_t)log.size());
          node.Put("_meta", 1, &counter, 8);
          if(node.Commit() != 0) { logm("commit: " + node.Error()); node.Rollback(); counter--; return false; }
          commits++;
          log.clear(); bytes = 0; in_txn = false;
          return true;
        };
        for(auto &r : txn) {
          if(!in_txn) { if(node.Begin() != 0) { logm("begin: " + node.Error()); ok = false; break; } in_txn = true; }
          std::string ndb = node_db(name, r.cls);
          int rc = r.op == SP_PUT ? node.Put(ndb, r.id, r.bytes.data(), (uint32_t)r.bytes.size()) : node.Remove(ndb, r.id);
          if(rc != 0 && r.op == SP_REMOVE) {          // already gone (a transaction taken again): nothing to remove
            std::vector<unsigned char> g;
            if(node.Get(ndb, r.id, g) != 0) rc = 0;
          }
          if(rc != 0) {
            // 11/20/2026 (review): the transaction is rolled back and its position kept, so it is taken again next
            // turn; a record that still fails after QUARANTINE_AFTER tries goes to ROOT/quarantine/NAME (a spool:
            // the record whole, for a look and a hand re-send) with an ALERT, and the stream goes on past it
            std::string what = std::string(r.op == SP_PUT ? "put " : "remove ") + ndb + " " + std::to_string(r.id) + ": " + node.Error();
            int tries = ++fail_tries[start_key];
            if(tries < QUARANTINE_AFTER) { logm(what + " (try " + std::to_string(tries) + ", again next turn)"); ok = false; break; }
            SpoolWriter q;
            std::string qw;
            bool qok = q.open(root + "/quarantine/" + name, qw);
            if(qok) { if(r.op == SP_PUT) q.put(r.cls, r.id, r.bytes.data(), (uint32_t)r.bytes.size()); else q.remove(r.cls, r.id); qok = q.commit(); }
            if(!qok) { logm(what + ": the quarantine write failed too (" + qw + "): again next turn"); ok = false; break; }
            quarantined++;
            std::string alert = "ALERT " + what + ": quarantined after " + std::to_string(tries) + " tries in " + root + "/quarantine/" + name;
            logm(alert);
            { std::ofstream a(root + "/ALERT", std::ios::app); a << time(nullptr) << " " << alert << "\n"; }
            continue;                                   // this one record only; the rest of the transaction goes on
          }
          log += ndb + "\t" + std::to_string(r.id) + "\t" + (r.op == SP_PUT ? "p" : "r") + "\n";
          bytes += r.bytes.size();
          objects++;
          if(bytes > MAX_COMMIT && !commit()) { ok = false; break; }
        }
        if(ok && in_txn && !commit()) ok = false;
        if(!ok) { if(in_txn) node.Rollback(); errors++; pos = start; failed_turn = true; break; }   // prune keeps it
        fail_tries.erase(start_key);
        save_pos(posf, pos);
        any = true;
      }
      spool_prune(dir, pos);
      if(any) node.Pump();                     // after each database's turn: the stream keeps up with a long fill
      time_t t2 = time(nullptr);
      if(t2 - last_status >= 5) {
        last_status = t2;
        std::ostringstream st;
        st << "role primary\npid " << getpid() << "\ncopy " << cfg.copy << "\ncounter " << counter << "\ncommits " << commits
           << "\nobjects " << objects << "\nerrors " << errors << "\nquarantined " << quarantined << "\nlast_seq " << node.LastSeq()
           << "\ncopy_applied " << node.CopyApplied() << "\ntime " << t2 << "\n";
        write_status(root + "/osa_repl_hub.status", st.str());
      }
    }
    time_t now = time(nullptr);
    if(now - last_status >= 5) {
      last_status = now;
      std::ostringstream st;
      st << "role primary\npid " << getpid() << "\ncopy " << cfg.copy << "\ncounter " << counter << "\ncommits " << commits << "\nobjects "
         << objects << "\nerrors " << errors << "\nquarantined " << quarantined << "\nlast_seq " << node.LastSeq()
         << "\ncopy_applied " << node.CopyApplied() << "\ntime " << now << "\n";
      write_status(root + "/osa_repl_hub.status", st.str());
    }
    if(failed_turn) sleep(1);                    // a failing transaction is tried again at most once a second
    if(!any) {
      if(node.LastSeq() > node.CopyApplied()) node.Pump();   // the copy came back: send what it lacks
      for(int i = 0; i < 5 && !g_stop; i++) usleep(100000);
    }
  }
  node.Close();
  logm("primary stopped");
  return 0;
}

// ---- copy ----
static int run_copy(const std::string &root, const std::string &conf, const std::string &spool_in, bool no_index) {
  datareel::gxObjReplConfig cfg;
  std::string why;
  if(!load_conf(conf, cfg, why)) { logm(why); return 2; }
  // --no-index: the copy's node keeps only its ids (the applies read objects by id and build the databases' own
  // indexes); a slow standby disk then writes far less per object. Without it the node keeps osa_repl_dbs.h's indexes
  if(cfg.index.empty() && !no_index) cfg.index = node_index_config();
  cfg.log = [](const std::string &m) { logm(m); };
  datareel::gxObjRepl node;
  if(node.Open(root, cfg, datareel::gxObjRepl::COPY) != 0) { logm("open " + root + ": " + node.Error()); return 2; }
  std::thread serve([&] { if(node.Serve() != 0) logm("serve: " + node.Error()); });
  std::map<std::string, SpoolWriter> out;
  bool wfail = false;                         // a spool write failed: nothing advances, the step is taken again
  auto writer = [&](const std::string &name) -> SpoolWriter & {
    auto it = out.find(name);
    if(it == out.end()) {
      it = out.emplace(name, SpoolWriter()).first;
      std::string w;
      if(!it->second.open(spool_in + "/" + name, w)) { logm("IN spool " + name + ": " + w); wfail = true; }
    }
    return it->second;
  };
  auto wcommit = [&](SpoolWriter &w) { if(!w.commit()) { logm("IN spool " + w.dir() + ": write failed"); wfail = true; } };
  auto rollback_all = [&]() { for(auto &kv : out) kv.second.rollback(); };
  // a full export that did not finish (a crash in the middle): its marker makes the next start do it again whole
  std::string fullf = root + "/osa_repl_hub.full_pending";
  std::string statef = root + "/osa_repl_hub.done";
  uint64_t done = 0;
  { std::ifstream in(statef); in >> done; }
  logm("copy: " + root + " -> " + spool_in + ", done to commit " + std::to_string(done));
  bool was_snapshot = fs::exists(fullf);
  int full_fails = 0;
  time_t last_status = 0;
  unsigned long long sent = 0;
  while(!g_stop) {
    if(node.InSnapshot()) { was_snapshot = true; usleep(200000); continue; }
    // ROOT/export.request: database names, one a line: each gets a reset and every object of its node databases in
    // its IN spool, from this node (no network): an apply on the standby made again without a new send
    {
      std::string er = root + "/export.request";
      std::ifstream in(er);
      std::string want;
      std::vector<std::string> names;
      while(in >> want) names.push_back(want);
      in.close();
      if(!names.empty()) {
        wfail = false;
        for(auto &name : names) {
          SpoolWriter &w = writer(name);
          w.reset();
          wcommit(w);
          size_t n = 0;
          for(auto &d : node.Databases()) {
            std::string nm, cls;
            if(d[0] == '_' || !split_node_db(d, nm, cls) || nm != name) continue;
            for(uint64_t id : node.Ids(d)) {
              std::vector<unsigned char> o;
              if(node.Get(d, id, o) != 0) continue;
              w.put(cls, id, o.data(), (uint32_t)o.size());
              n++;
              if(w.pending_bytes() > MAX_COMMIT) wcommit(w);
            }
          }
          wcommit(w);
          logm("export of " + name + " to its IN spool: " + std::to_string(n) + " objects" + (wfail ? " (FAILED: again)" : ""));
        }
        if(!wfail) std::remove(er.c_str());       // the request goes once the export is whole
        else {                                      // again later each time (30 s ... 10 min), as a full export
          rollback_all();
          full_fails++;
          int wait = std::min(600, 30 * full_fails);
          logm("export.request failed (" + std::to_string(full_fails) + " in a row): again in " + std::to_string(wait) + " s");
          for(int i = 0; i < wait * 5 && !g_stop; i++) usleep(200000);
          continue;
        }
        full_fails = 0;
      }
    }
    uint64_t counter = 0, a1 = node.AppliedSeq();
    std::vector<unsigned char> b;
    if(node.Get("_meta", 1, b) == 0 && b.size() == 8) memcpy(&counter, b.data(), 8);
    if(node.AppliedSeq() != a1 || node.InSnapshot()) { usleep(50000); continue; }   // read between applied commits
    if(counter > done) {
      bool full = was_snapshot || done == 0 || counter - done >= RING;
      if(full) {
        // every database again: a reset, then every live object (the applies start over from these)
        logm("full export at commit " + std::to_string(counter));
        { std::ofstream(fullf) << counter << "\n"; }
        wfail = false;
        std::map<std::string, std::vector<std::string>> by_name;
        for(auto &d : node.Databases()) {
          std::string name, cls;
          if(d[0] == '_' || !split_node_db(d, name, cls)) continue;
          by_name[name].push_back(cls);
        }
        for(auto &kv : by_name) {
          SpoolWriter &w = writer(kv.first);
          w.reset();
          wcommit(w);
          for(auto &cls : kv.second) {
            for(uint64_t id : node.Ids(node_db(kv.first, cls))) {
              std::vector<unsigned char> o;
              if(node.Get(node_db(kv.first, cls), id, o) != 0) continue;
              w.put(cls, id, o.data(), (uint32_t)o.size());
              sent++;
              if(w.pending_bytes() > MAX_COMMIT) wcommit(w);
            }
          }
          wcommit(w);
        }
        if(wfail) {                                  // the marker stays: the export is done again whole, later each
          rollback_all();                            // time (30 s, 60 s, ... up to 10 min: a full disk is not filled faster)
          full_fails++;
          int wait = std::min(600, 30 * full_fails);
          logm("full export failed (" + std::to_string(full_fails) + " in a row): again in " + std::to_string(wait) + " s");
          for(int i = 0; i < wait * 5 && !g_stop; i++) usleep(200000);
          continue;
        }
        full_fails = 0;
        done = counter;
        was_snapshot = false;
      } else {
        for(uint64_t k = done + 1; k <= counter && !g_stop; k++) {
          std::vector<unsigned char> lg;
          if(node.Get("_log", ring_id(k), lg) != 0) { logm("no _log " + std::to_string(k)); was_snapshot = true; break; }
          std::istringstream in(std::string(lg.begin(), lg.end()));
          std::string line;
          std::set<std::string> touched;
          while(std::getline(in, line)) {
            size_t t1 = line.find('\t'), t2 = line.find('\t', t1 + 1);
            if(t1 == std::string::npos || t2 == std::string::npos) continue;
            std::string d = line.substr(0, t1), name, cls;
            uint64_t id = strtoull(line.c_str() + t1 + 1, nullptr, 10);
            if(!split_node_db(d, name, cls)) continue;
            SpoolWriter &w = writer(name);
            std::vector<unsigned char> o;
            if(node.Get(d, id, o) == 0) w.put(cls, id, o.data(), (uint32_t)o.size());
            else w.remove(cls, id);
            sent++;
            touched.insert(name);
          }
          wfail = false;
          for(auto &n : touched) wcommit(writer(n));
          if(wfail) { rollback_all(); break; }        // this commit is taken again (puts by id: the same objects)
          done = k;
        }
      }
      save_done(statef, done);
      if(wfail) sleep(1);                         // a failing IN spool write: no busy loop
      if(!was_snapshot && fs::exists(fullf)) fs::remove(fullf);
    } else {
      if(counter < done && counter) {            // the primary's counter went back (its node made again): say so
        static time_t said = 0;
        if(time(nullptr) - said >= 300) { logm("the primary's commit " + std::to_string(counter) + " is below done " + std::to_string(done) +
                                               ": nothing new is taken until it passes it (a new node? remove " + statef + " for a full export)"); said = time(nullptr); }
      }
      usleep(200000);
    }
    time_t now = time(nullptr);
    if(now - last_status >= 5) {
      last_status = now;
      std::ostringstream st;
      st << "role copy\npid " << getpid() << "\ncounter " << counter << "\ndone " << done << "\napplied_seq " << node.AppliedSeq()
         << "\nobjects_out " << sent << "\ntime " << now << "\n";
      write_status(root + "/osa_repl_hub.status", st.str());
    }
  }
  node.Stop();
  serve.join();
  node.Close();
  logm("copy stopped");
  return 0;
}

int main(int argc, char **argv) {
  if(argc < 2) { fprintf(stderr, "usage: osa_repl_hub primary [--data D] [--db D] [--no-index] | copy --root R --conf F --spool-in D [--no-index]\n"); return 64; }
  std::string mode = argv[1], data, db, root, conf, spool_in;
  bool no_index = false;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() { return i + 1 < argc ? std::string(argv[++i]) : std::string(); };
    if(a == "--data") data = val();
    else if(a == "--db") db = val();
    else if(a == "--root") root = val();
    else if(a == "--conf") conf = val();
    else if(a == "--spool-in") spool_in = val();
    else if(a == "--no-index") no_index = true;
    else { fprintf(stderr, "osa_repl_hub: unknown option %s\n", a.c_str()); return 64; }
  }
  if(data.empty()) { const char *e = getenv("OSA_DATA"); data = e && *e ? e : std::string(getenv("HOME") ? getenv("HOME") : ".") + "/osa_data"; }
  if(db.empty()) db = data + "/db";
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  if(mode == "primary") return run_primary(data, db, no_index);
  if(mode == "copy") {
    if(root.empty() || conf.empty() || spool_in.empty()) return 64;
    return run_copy(root, conf, spool_in, no_index);
  }
  if(mode == "status") {
    std::string r = root.empty() ? db + "/objrepl/hub" : root;
    std::ifstream in(r + "/osa_repl_hub.status");
    std::cout << in.rdbuf();
    return 0;
  }
  return 64;
}
