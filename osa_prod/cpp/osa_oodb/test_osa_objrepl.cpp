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

// test_osa_objrepl.cpp: osa_objrepl.h (ReplRoot, the databases' side of the one-node replication) and osa_spool.h.
//   test_osa_objrepl SCRATCH_DIR
// Checks: the replicate list rules; a database not listed, or a host without the hub set up, writes nothing; puts,
// removes and commits land in the OUT spool as whole transactions in order; a batch over 40 MB goes as several
// transactions; the "days" marks come back with last_mark(); a torn tail is never read; a reader resumes from its
// position; prune keeps the newest segment. Prints one line per check; exit 0 when all pass.
#include "osa_objrepl.h"

#include <cstring>
#include <vector>

static int failures = 0, checks = 0;
static void check(bool ok, const std::string &what) {
  checks++;
  if(!ok) failures++;
  printf("%s %s\n", ok ? "ok  " : "FAIL", what.c_str());
}
static void write_file(const std::string &p, const std::string &s) { std::ofstream(p) << s; }

int main(int argc, char **argv) {
  if(argc < 2) { fprintf(stderr, "usage: test_osa_objrepl SCRATCH\n"); return 64; }
  std::string S = argv[1];
  std::error_code ec;
  std::filesystem::remove_all(S, ec);
  std::filesystem::create_directories(S + "/data/flags");
  write_file(S + "/data/flags/replicate",
             "# test\ndb/news   # prod\n/abs/path\n../up\ncores/candles/db\nosa_public/db/x\ndb/patterns\n");
  auto L = osaoodb::replicate_list(S + "/data");
  check(L.size() == 2 && L.count("db/news") && L.count("db/patterns"), "replicate list: prod folders only, comments skipped");

  osaoodb::ReplRoot off;
  off.log = [](const std::string &) {};
  check(!off.open(S + "/data", "dev_thing") && !off.failed(), "a database not in flags/replicate does not replicate");
  check(!off.open(S + "/data", "news") && off.why().find("hub is not set up") != std::string::npos,
        "no hub objrepl.conf naming the standby: nothing replicates yet");
  setenv("OSA_OBJREPL", "0", 1);
  std::filesystem::create_directories(S + "/data/db/objrepl/hub");
  write_file(S + "/data/db/objrepl/hub/objrepl.conf", "copy 127.0.0.1:2073\n");
  check(!off.open(S + "/data", "news") && !off.failed(), "OSA_OBJREPL=0 disables it");
  unsetenv("OSA_OBJREPL");

  std::string spool = S + "/data/db/objrepl/spool/news";
  {
    osaoodb::ReplRoot r;
    r.log = [](const std::string &) {};
    check(r.open(S + "/data", "news"), "the news database opens its OUT spool: " + r.why());
    check(r.root() == spool, "the spool is db/objrepl/spool/news");
    for(uint64_t i = 1; i <= 100; i++) {
      std::string b = "object " + std::to_string(i);
      r.put("story", i, b.data(), (uint32_t)b.size());
      if(i % 25 == 0) r.commit();
    }
    r.remove("story", 7);
    uint32_t mark = 20261119;
    r.put("days", 20261119, &mark, 4);
    check(r.commit() && r.commits() == 5 && r.errors() == 0, "5 transactions, no errors");
    std::vector<unsigned char> m;
    check(r.last_mark(20261119, m) && m.size() == 4 && memcmp(m.data(), &mark, 4) == 0, "last_mark returns the day's mark");
    std::string big(1024 * 1024, 'x');
    unsigned long long c0 = r.commits();
    for(uint64_t i = 0; i < 90; i++) r.put("blob", 1000 + i, big.data(), (uint32_t)big.size());
    r.commit();
    check(r.commits() - c0 >= 3, "a 90 MB batch goes as several transactions (" + std::to_string(r.commits() - c0) + ")");
  }
  osaoodb::SpoolReader rd;
  osaoodb::SpoolPos pos;
  std::vector<osaoodb::SpoolRec> txn;
  std::string why;
  std::vector<size_t> sizes;
  size_t blobs = 0;
  bool removed_seen = false, order_ok = true;
  uint64_t last_story = 0;
  while(rd.next(spool, pos, txn, why)) {
    sizes.push_back(txn.size());
    for(auto &x : txn) {
      if(x.cls == "story" && x.op == osaoodb::SP_PUT) { if(x.id != last_story + 1) order_ok = false; last_story = x.id; }
      if(x.cls == "story" && x.op == osaoodb::SP_REMOVE && x.id == 7) removed_seen = true;
      if(x.cls == "blob") blobs++;
    }
  }
  check(why.empty(), "no reader error " + why);
  check(sizes.size() >= 7 && sizes[0] == 25 && sizes[3] == 25 && sizes[4] == 2, "whole transactions in order (25,25,25,25,2,...)");
  check(order_ok && last_story == 100 && removed_seen && blobs == 90, "every put and the remove, in order");
  // a torn tail: half a transaction appended by hand is never read; the next whole one is
  {
    auto segs = osaoodb::spool_segments(spool);
    std::ofstream o(spool + "/" + segs.back(), std::ios::binary | std::ios::app);
    o << "OSP1garbage";
  }
  check(!rd.next(spool, pos, txn, why) && why.empty(), "a torn tail is not read");
  {
    osaoodb::ReplRoot r;
    r.log = [](const std::string &) {};
    r.open(S + "/data", "news");
    std::string b = "after";
    r.put("story", 500, b.data(), (uint32_t)b.size());
    r.commit();
  }
  check(rd.next(spool, pos, txn, why) && txn.size() == 1 && txn[0].id == 500, "the next transaction (a new segment) is read");
  osaoodb::save_pos(S + "/pos", pos);
  osaoodb::SpoolPos p2;
  check(osaoodb::load_pos(S + "/pos", p2) && p2.seg == pos.seg && p2.off == pos.off, "the position round-trips");
  osaoodb::spool_prune(spool, pos);
  check(osaoodb::spool_segments(spool).size() >= 1 && osaoodb::spool_segments(spool).back() == pos.seg,
        "prune keeps the segment being read");
  {  // 11/20/2026: a clock behind the newest segment never names a segment before it
    std::string d2 = S + "/clockback";
    std::filesystem::create_directories(d2);
    std::ofstream(d2 + "/05000000000000000000.spl").close();
    osaoodb::SpoolWriter w;
    std::string why2;
    w.open(d2, why2);
    w.put("x", 1, "a", 1);
    w.commit();
    auto segs = osaoodb::spool_segments(d2);
    check(segs.size() == 2 && segs.back() > "05000000000000000000.spl", "a new segment sorts after the newest one even with the clock behind");
  }
  printf("%d checks, %d failed\n", checks, failures);
  return failures ? 1 : 0;
}
