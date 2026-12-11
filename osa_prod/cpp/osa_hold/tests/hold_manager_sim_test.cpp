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

// hold_manager_sim_test: the TAM / FAM manager (osam::hold::Manager) on a script of ticks with a fake clock and fake
// children: what it starts (argv, heavy or light), the reasons, the history and the state's child / light / agent queue,
// one line each, for the parity with osa_public's manager.py (automate/tests/hold_trader/hold_manager_sim.py; run by
// automate/tests/run_osa_hold_trader_tests.sh). Covers the yield windows, SIP's run lock, the light stop watch beside a
// heavy run, the cycle / stop watch waits, the upload after trader passes and the agent after a full / follow run.
//
//   hold_manager_sim_test SCRIPT.json DIR      SCRIPT: {"model", "config": {...}, "files": {path under DIR: JSON},
//                                              "steps": [{"at": "YYYY-MM-DD HH:MM:SS", "lock": bool,
//                                                         "finish": {"child": rc, "light": rc}}]}
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <sstream>
#include <string>

#include "hold_manager.h"

using namespace osam;

struct FakeChild : Child {
  std::optional<int> rc;
  std::optional<int> poll() override { return rc; }
  int wait() override { return rc ? *rc : 0; }
};
struct FakeRunner : Runner {
  long n = 1000;
  std::vector<std::pair<std::vector<std::string>, std::shared_ptr<FakeChild>>> started;
  std::shared_ptr<Child> spawn(const Spawn &s) override {
    auto c = std::make_shared<FakeChild>();
    c->pid = ++n;
    started.push_back({s.argv, c});
    return c;
  }
  int killpg(long, int) override { return 0; }
  int kill(long, int) override { return 0; }
  bool alive(long) override { return true; }
};
struct FakeClock : Clock {
  double t = 0;
  double now() override { return t; }
  void sleep(double) override {}
};

static double local_ts(const std::string &s) {
  struct tm t{};
  std::sscanf(s.c_str(), "%d-%d-%d %d:%d:%d", &t.tm_year, &t.tm_mon, &t.tm_mday, &t.tm_hour, &t.tm_min, &t.tm_sec);
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_isdst = -1;
  return (double)mktime(&t);
}

int main(int argc, char **argv) {
  if(argc != 3) { std::fprintf(stderr, "usage: hold_manager_sim_test SCRIPT.json DIR\n"); return 64; }
  setenv("TZ", "America/New_York", 1);
  tzset();
  std::string dir = argv[2];
  setenv("OSA_DATA", dir.c_str(), 1); setenv("OSAdata", dir.c_str(), 1);
  setenv("OSAvar", (dir + "/var").c_str(), 1); setenv("OSAetc", (dir + "/etc").c_str(), 1); setenv("OSAlogs", (dir + "/logs").c_str(), 1);
  unsetenv("OSA_MARKET_CLOSED"); unsetenv("OSA_HOLD_MANAGER_CONFIG"); setenv("OSA_UPLOAD", "1", 1);
  std::ifstream f(argv[1]);
  std::stringstream ss;
  ss << f.rdbuf();
  json sc = json::parse(ss.str());
  std::string model = sc["model"].get<std::string>();
  for(auto it = sc["files"].begin(); it != sc["files"].end(); ++it) { makedirs(dirname(join(dir, it.key()))); write_json(join(dir, it.key()), *it); }
  std::string cfg = dir + "/etc/osa_hold_manager/" + model + ".json";
  json c = sc["config"];
  c["gate"] = "";
  makedirs(dirname(cfg));
  write_json(cfg, c);
  FakeClock clock;
  FakeRunner runner;
  clock.t = local_ts(sc["steps"][0]["at"].get<std::string>());
  Files files(dir + "/var/osa_hold_manager/" + model);
  hold::Manager m(files, model, cfg, clock, runner, "/repo");
  bool lock = false;
  m.sip_lock = [&lock] { return lock; };
  if(!m.acquire()) { std::fprintf(stderr, "no lock\n"); return 1; }
  size_t seen = 0;
  for(auto &st : sc["steps"]) {
    clock.t = local_ts(st["at"].get<std::string>());
    if(st.contains("lock")) lock = st["lock"].get<bool>();
    if(st.contains("finish")) {
      for(auto it = st["finish"].begin(); it != st["finish"].end(); ++it) {
        auto &which = it.key() == "child" ? m.child : m.light;
        if(which) for(auto &sp : runner.started) if(sp.second->pid == which->proc->pid) sp.second->rc = it->get<int>();
      }
    }
    m.tick(clock.t);
    std::string line = st["at"].get<std::string>().substr(11) + " |";
    for(; seen < runner.started.size(); seen++) {
      std::string a;
      for(auto &x : runner.started[seen].first) a += " " + x;
      line += " start" + a + " |";
    }
    json state = read_json(files.state, json::object());
    auto kind = [](const json &v) { return v.is_object() ? v["kind"].get<std::string>() + "@" + v["core"].get<std::string>() : std::string("-"); };
    line += " child " + kind(state.value("child", json())) + " light " + kind(state.value("light", json())) + " queue " +
            py_dumps(state.value("agent_queue", json::array())) + " | " + m.reason;
    std::printf("%s\n", line.c_str());
  }
  for(auto &h : read_history(files.history, 500))
    std::printf("history %s %s %s %s %s\n", h["kind"].get<std::string>().c_str(), h["at"].get<std::string>().c_str(),
                h["core"].get<std::string>().c_str(), h["result"].get<std::string>().c_str(), h["why"].get<std::string>().c_str());
  return 0;
}
