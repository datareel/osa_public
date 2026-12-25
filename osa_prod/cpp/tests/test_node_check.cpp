// SPDX-License-Identifier: GPL-3.0-or-later
// node_check: a running manager asks the node gate again; a stand-in gate, no cluster and no other computer
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <fstream>

#include "node_check.h"
#include "test_main.h"

using namespace osa;

namespace {

std::string gate(const std::string &name, const std::string &body) {
  const std::string p = osa_test::scratch("node_check") + "/" + name + ".sh";
  std::ofstream(p) << "#!/bin/sh\n" << body << "\n";
  ::chmod(p.c_str(), 0755);
  return p;
}

// n answers, a minute apart; true: told to stop at one of them
bool minutes(NodeCheck &c, Ts &now, int n) {
  for(int i = 0; i < n; i++) {
    if(c.must_stop(now)) return true;
    if(c.asking() > 0) {   // the stand-in gate has ended (its answer is still there to read), however busy the machine is
      siginfo_t si;
      ::waitid(P_PID, static_cast<id_t>(c.asking()), &si, WEXITED | WNOWAIT);
    }
    now += NodeCheck::kEverySec;
  }
  return false;
}

}  // namespace

TEST(a_refused_computer_stops_after_three_answers) {
  Ts now = 1000000;
  NodeCheck c(gate("no", "exit 1"), "osa_manager");
  CHECK(!minutes(c, now, 3));   // asked three times, two answers read
  CHECK_EQ(c.refusals(), 2);
  CHECK(c.must_stop(now));
}

TEST(a_yes_starts_the_count_again) {
  const std::string dir = osa_test::scratch("node_check_flip");
  Ts now = 1000000;
  NodeCheck c(gate("flip", "[ -e " + dir + "/no ] && exit 1; exit 0"), "osa_manager");
  std::ofstream(dir + "/no") << "x";
  CHECK(!minutes(c, now, 2));
  ::unlink((dir + "/no").c_str());
  CHECK(!minutes(c, now, 3));
  CHECK_EQ(c.refusals(), 0);
}

TEST(no_answer_stops_nothing) {
  Ts now = 1000000;
  NodeCheck none("", "osa_manager"), missing("/nonexistent/gate.sh", "osa_manager"), broken(gate("broken", "exit 7"), "osa_manager");
  CHECK(!minutes(none, now, 6));
  CHECK_EQ(none.no_answers(), 0);
  CHECK(!minutes(missing, now, 6));
  CHECK(!minutes(broken, now, 6));
  CHECK(missing.no_answers() >= 5 && broken.no_answers() >= 5 && broken.refusals() == 0);
}

TEST(a_slow_gate_never_holds_the_manager) {
  Ts now = 1000000;
  NodeCheck c(gate("slow", "sleep 30; exit 1"), "osa_manager");
  const auto t0 = std::chrono::steady_clock::now();
  CHECK(!c.must_stop(now));
  CHECK(!c.must_stop(now + 5));
  CHECK(!c.must_stop(now + NodeCheck::kEverySec));   // too long: ended, asked again
  CHECK_EQ(c.no_answers(), 1);
  CHECK(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count() < 2);
}

// the gate says yes when it cannot reach the other computer (it only writes a warning)
TEST(an_unreachable_backup_stops_nothing) {
  Ts now = 1000000;
  NodeCheck c(gate("unreachable", "echo 'WARNING cannot ask the backup' >&2; exit 0"), "osa_manager");
  CHECK(!minutes(c, now, 6));
  CHECK(c.refusals() == 0 && c.no_answers() == 0);
}

TEST(the_gate_gets_the_job_name) {
  Ts now = 1000000;
  NodeCheck c(gate("name", "[ \"$1\" = osa_manager ] || exit 1; exit 0"), "osa_manager");
  CHECK(!minutes(c, now, 5));
  CHECK_EQ(c.refusals(), 0);
}

TEST_MAIN()
