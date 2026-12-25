// SPDX-License-Identifier: GPL-3.0-or-later
// Recovery: a Session rebuilt from journal.jsonl (a restart in the same day) has the same books and open orders
// as the one that wrote it.
#include <fcntl.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <fstream>
#include <stdexcept>

#include "scenario.h"
#include "test_main.h"

using namespace osa;

static OrderIntent lim(Side s, const std::string &sym, double p, Qty q, Purpose pu, double risk_stop = 0) {
  OrderIntent o;
  o.symbol = sym;
  o.side = s;
  o.type = OrderType::Limit;
  o.limit = px(p);
  o.qty = q;
  o.purpose = pu;
  o.risk_stop = px(risk_stop);
  o.tag = "x";
  return o;
}
static Bar bar(Ts t, double o, double h, double l, double c) { return Bar{t, px(o), px(h), px(l), px(c), 100}; }

// A164: a throw while a json_io lock is held (a caller's function, or dump() on a string that is not UTF-8) leaves the
// file unlocked and closed: a later lock in the same process is not blocked (before, it waited forever)
static bool lock_free(const std::string &f) {
  int fd = ::open(f.c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0644);
  if(fd < 0) return false;
  bool ok = ::flock(fd, LOCK_EX | LOCK_NB) == 0;
  ::close(fd);
  return ok;
}
TEST(json_io_locks_are_released_on_a_throw) {
  std::string d = osa_test::scratch("json_io_throw");
  std::string f = d + "/x.json";
  bool threw = false;
  try {
    with_lock(f, [] { throw std::runtime_error("boom"); });
  } catch(const std::exception &) {
    threw = true;
  }
  CHECK(threw);
  CHECK(lock_free(f + ".lock"));
  FileMark mark;
  threw = false;
  try {
    locked_read_append(d + "/y.jsonl", mark, [](const std::string &, bool) -> std::string { throw std::runtime_error("boom"); });
  } catch(const std::exception &) {
    threw = true;
  }
  CHECK(threw);
  CHECK(lock_free(d + "/y.jsonl"));
  std::string why;
  CHECK(!append_jsonl(d + "/z.jsonl", J{{"bad", std::string("\xff\xfe")}}, &why));
  CHECK(why.find("cannot write a record") != std::string::npos);
  CHECK(lock_free(d + "/z.jsonl"));
  CHECK(append_jsonl(d + "/z.jsonl", J{{"ok", 1}}));
}

TEST(recovered_books_equal_live_books) {
  CoreConfig c = scen::core("private_rules");
  std::string out = osa_test::scratch("jr");
  Session live(c, out, scen::day());
  CHECK(live.submit(lim(Side::Buy, "A", 10, 100, Purpose::Entry, 9.5), scen::at(10, 0)).ok);
  CHECK(live.submit(lim(Side::Buy, "B", 5, 200, Purpose::Entry, 4.8), scen::at(10, 0)).ok);
  live.on_bar("A", bar(scen::at(10, 0), 10, 10, 9.9, 10));                 // A bought
  CHECK(live.submit(lim(Side::Sell, "A", 11, 100, Purpose::Target), scen::at(10, 1)).ok);
  live.on_bar("A", bar(scen::at(10, 1), 11, 11.2, 11, 11.1));               // A sold: +100
  CHECK(live.submit(lim(Side::Buy, "C", 2, 300, Purpose::Entry, 1.9), scen::at(10, 2)).ok);
  live.on_bar("C", bar(scen::at(10, 2), 2, 2, 2, 2));                       // C held
  std::uint64_t bid = live.submit(lim(Side::Buy, "D", 3, 10, Purpose::Entry, 2.9), scen::at(10, 3)).id;
  live.cancel(bid, scen::at(10, 4), "test");

  Session back(c, out, scen::day());
  std::string why;
  CHECK(back.recover(&why));
  const DayState &a = live.day_state(), &b = back.day_state();
  CHECK_EQ(a.cash, b.cash);
  CHECK_EQ(a.realized, b.realized);
  CHECK_EQ(a.realized, px(100));
  CHECK_EQ(a.entries, b.entries);
  CHECK_EQ(a.closed.size(), b.closed.size());
  CHECK_EQ(back.held("C"), Qty(300));
  CHECK_EQ(back.held("A"), Qty(0));
  CHECK_EQ(live.open_orders().size(), back.open_orders().size());   // B still working, D cancelled
  CHECK_EQ(back.open_orders().size(), size_t(1));
  // the recovered session goes on as the live one would
  auto f1 = live.on_bar("B", bar(scen::at(10, 5), 5, 5, 4.9, 5));
  auto f2 = back.on_bar("B", bar(scen::at(10, 5), 5, 5, 4.9, 5));
  CHECK_EQ(f1.size(), f2.size());
}

TEST(a_bad_journal_line_is_reported) {
  CoreConfig c = scen::core("private_rules");
  std::string out = osa_test::scratch("jr_bad");
  {
    Session s(c, out, scen::day());
    s.submit(lim(Side::Buy, "A", 10, 100, Purpose::Entry, 9.5), scen::at(10, 0));
  }
  std::ofstream(out + "/journal.jsonl", std::ios::app) << "{not json\n";
  Session back(c, out, scen::day());
  std::string why;
  CHECK(!back.recover(&why));
  CHECK(why.find("bad line") != std::string::npos);
}

// Lessons from OTT 12/14 (internal notes: lessons_from_ott): reads and writes of a shared file are locked, and a write in
// progress is never read as damage.
TEST(torn_last_line_is_not_damage) {
  std::string out = osa_test::scratch("jr_torn");
  std::string p = out + "/j.jsonl";
  append_jsonl(p, J{{"a", 1}});
  std::ofstream(p, std::ios::app) << "{\"a\": 2, \"b\"";   // a crash in the middle of a write
  int bad = -1;
  auto v = read_jsonl(p, &bad);
  CHECK_EQ(v.size(), size_t(1));
  CHECK_EQ(bad, 0);
}

TEST(concurrent_appends_never_read_as_bad) {
  std::string out = osa_test::scratch("jr_conc");
  std::string p = out + "/j.jsonl";
  const int N = 3000;
  pid_t kid = ::fork();
  if(kid == 0) {   // the writer (as the manager, while the CLI or a window reads)
    std::string pad(300, 'x');
    for(int i = 0; i < N; i++) append_jsonl(p, J{{"i", i}, {"pad", pad}});
    ::_exit(0);
  }
  size_t last = 0;
  int worst = 0;
  bool ordered = true;
  for(int k = 0; k < 400; k++) {
    int bad = 0;
    auto v = read_jsonl(p, &bad);
    worst = std::max(worst, bad);
    if(v.size() < last) ordered = false;
    for(size_t i = 0; i < v.size(); i++)
      if(v[i]["i"].get<int>() != static_cast<int>(i)) ordered = false;
    last = v.size();
  }
  int st = 0;
  ::waitpid(kid, &st, 0);
  CHECK_EQ(worst, 0);
  CHECK(ordered);
  CHECK_EQ(read_jsonl(p).size(), size_t(N));
}

TEST_MAIN()
