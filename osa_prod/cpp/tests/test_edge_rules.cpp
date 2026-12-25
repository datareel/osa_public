// SPDX-License-Identifier: GPL-3.0-or-later
// The edge_rules cores in this public copy: a PRIVATE CORE STUB (cores/edge_rules.h). Their core.json files load
// (virtual only, the edge block names the setup only), and the model places no order and reports the stub.
#include "edge_rules.h"
#include "json_io.h"
#include "settings.h"
#include "test_main.h"

using namespace osa;

TEST(edge_settings) {
  for(const char *n : {"tqqq_trend", "runner_shorts"}) {
    CoreConfig c;
    std::vector<std::string> e;
    CHECK(load_core_file(std::string(OSA_BUILD_REPO) + "/cores/" + n + "/core.json", c, e));
    CHECK(c.model == ModelType::EdgeRules);
    CHECK(c.run_mode == RunMode::Virtual);
    J j;
    CHECK(read_json(std::string(OSA_BUILD_REPO) + "/cores/" + n + "/core.json", j));
    auto refused = [](const J &x) {
      CoreConfig c2;
      std::vector<std::string> e2;
      return !load_core_config(x, c2, e2);
    };
    CHECK(!refused(j));
    for(const char *mode : {"paper", "live"}) {   // no way to an account
      J x = j;
      x["run_mode"] = mode;
      x["broker"] = "alpaca";   // no-feeds-ok: a broker name
      CHECK(refused(x));
    }
    J x = j;
    x["edge"]["gap"] = 0.3;   // the rules are not settings
    CHECK(refused(x));
    x = j;
    x["edge"]["setup"] = "other";
    CHECK(refused(x));
    x = j;
    x.erase("edge");
    CHECK(refused(x));
    x = j;
    x["model"] = "sip_rules";
    CHECK(refused(x));
  }
}

TEST(edge_stub_places_nothing) {
  for(const char *setup : {"index_trend", "runner_short"}) {
    auto s = make_edge_strategy(setup, "", "2026-12-11");
    CHECK(s != nullptr);
    CHECK(s->name() == "edge_stub");
    CHECK(s->watch().empty());
    CHECK(s->executor() == nullptr);
    J st = s->status();
    CHECK(st.value("stub", "") == std::string("private core stub"));
    CHECK(st.value("setup", "") == std::string(setup));
  }
}

// The input record kept by the manager (A498): the first use is kept once; a restored one is never kept again
TEST(edge_input_is_kept_once) {
  int kept = 0;
  EdgeInput in;
  in.keep = [&](const J &, const std::string &) { kept++; };
  in.used(J{{"a", 1}}, "read");
  in.used(J{{"a", 2}}, "again");
  CHECK(in.have && kept == 1 && in.content == J({{"a", 1}}) && in.why == "read");
  EdgeInput back;
  back.have = true;
  back.keep = [&](const J &, const std::string &) { kept++; };
  back.used(J(), "no file");
  CHECK_EQ(kept, 1);
  CHECK(make_edge_strategy("index_trend", "", "2026-12-11", std::move(in)) != nullptr);
}

TEST_MAIN()
