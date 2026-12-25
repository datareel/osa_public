// SPDX-License-Identifier: GPL-3.0-or-later
// The one active screener (core/screeners.h, the owner 12/23): the registry, the screen/1 file, the fallback to the
// rules screener and the lease that lets only the active screener send requests.
#include "scenario.h"
#include "screeners.h"
#include "test_main.h"

using namespace osa;

namespace {

J registry(const std::string &active) {
  return J{{"schema", "screeners/1"}, {"active", active},
           {"screeners", J::array({J{{"name", "rules"}, {"kind", "rules"}},
                                   J{{"name", "ai_trader"}, {"kind", "agent"}, {"agent", "ai"}, {"call", "core"}, {"core", "ai_trader"}, {"stale_min", 30}}})}};
}

void write_screen_file(const std::string &prod_root, const std::string &name, const std::string &day, const J &picks) {
  atomic_write(screen_path(prod_root, name), J{{"schema", "screen/1"}, {"screener", name}, {"day", day}, {"time", day + "T10:00:00-05:00"},
                                        {"picks", picks}, {"why", "test"}}.dump(1));
}

}  // namespace

// The repo's registry is valid and names rules active; bad documents are refused with their reasons
TEST(registry_loads_and_refuses_bad_files) {
  ScreenerRegistry r = load_screeners(OSA_BUILD_REPO, "");
  CHECK(r.errors.empty());
  CHECK_EQ(r.active, std::string("rules"));
  CHECK(r.find("rules") && r.find("ai_trader"));
  ScreenerRegistry out;
  CHECK(check_screeners(registry("ai_trader"), out).empty());
  CHECK(!check_screeners(registry("nobody"), out).empty());   // active names no screener
  J no_rules = registry("ai_trader");
  no_rules["screeners"].erase(0);
  CHECK(!check_screeners(no_rules, out).empty());   // the rules screener is the fallback: required
  J twice = registry("rules");
  twice["screeners"].push_back(J{{"name", "rules"}, {"kind", "rules"}});
  CHECK(!check_screeners(twice, out).empty());
  // a bad file in the data root: the repo's is used, with the reason kept
  std::string prod_root = osa_test::scratch("scr_badfile");
  atomic_write(prod_root + "/etc/screeners.json", registry("nobody").dump());
  ScreenerRegistry r2 = load_screeners(OSA_BUILD_REPO, prod_root);
  CHECK(!r2.errors.empty());
  CHECK_EQ(r2.active, std::string("rules"));
}

// screen/1: picks best first, a bad symbol or side dropped with a note, never the whole screen
TEST(screen_file_parses_and_drops_bad_picks) {
  ScreenResult s;
  std::string why;
  CHECK(parse_screen(J{{"schema", "screen/1"}, {"screener", "ai_trader"}, {"day", "2026-12-11"},
                       {"picks", J::array({"abc", J{{"symbol", "XYZ"}, {"side", "short"}, {"score", 7}}, "not a ticker!", J{{"symbol", "QQ"}, {"side", "up"}}})}},
                     s, &why));
  CHECK_EQ(s.picks.size(), size_t(2));
  CHECK_EQ(s.picks[0].symbol, std::string("ABC"));
  CHECK(s.picks[1].side == "short" && s.picks[1].has_score && s.picks[1].score == 7);
  CHECK_EQ(s.notes.size(), size_t(2));
  CHECK(!parse_screen(J{{"schema", "screen/1"}, {"screener", "ai_trader"}, {"day", "x"}, {"picks", J::array()}}, s, &why));
}

// An AI screener in use only with today's screen; else rules, with the reason (the manager alerts it)
TEST(an_ai_screener_without_todays_screen_falls_back_to_rules) {
  std::string prod_root = osa_test::scratch("scr_fallback");
  atomic_write(prod_root + "/etc/screeners.json", registry("ai_trader").dump());
  Ts now = scen::at(10, 5);
  std::string today = cal::iso(scen::day());
  ActiveScreener a = active_screener(load_screeners(OSA_BUILD_REPO, prod_root), prod_root, now);
  CHECK(a.fallback && a.name == "rules" && a.configured == "ai_trader");
  CHECK(a.why.find("no usable screen") != std::string::npos);
  write_screen_file(prod_root, "ai_trader", "2026-12-01", J::array({"ABC"}));
  a = active_screener(load_screeners(OSA_BUILD_REPO, prod_root), prod_root, now);
  CHECK(a.fallback && a.why.find("no screen for today") != std::string::npos);
  write_screen_file(prod_root, "ai_trader", today, J::array({"ABC"}));
  a = active_screener(load_screeners(OSA_BUILD_REPO, prod_root), prod_root, now);
  CHECK(!a.fallback && a.name == "ai_trader");
}

// The lease: only the active screener may send requests; switching gives it to the new one at once
TEST(only_the_active_screener_holds_the_lease) {
  std::string prod_root = osa_test::scratch("scr_lease");
  Ts now = scen::at(10, 5);
  atomic_write(prod_root + "/etc/screeners.json", registry("rules").dump());
  std::string why;
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "rules", now, &why));
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now, &why));
  // switch to ai_trader with today's screen: rules is refused from its next check, ai_trader gets it
  atomic_write(prod_root + "/etc/screeners.json", registry("ai_trader").dump());
  write_screen_file(prod_root, "ai_trader", cal::iso(scen::day()), J::array({"ABC"}));
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "rules", now + 60, &why));
  CHECK(why.find("the active screener is ai_trader") != std::string::npos);
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now + 60, &why));
  // and back: ai_trader loses it, rules has it again
  atomic_write(prod_root + "/etc/screeners.json", registry("rules").dump());
  CHECK(!screener_lease(OSA_BUILD_REPO, prod_root, "ai_trader", now + 120, &why));
  CHECK(screener_lease(OSA_BUILD_REPO, prod_root, "rules", now + 120, &why));
}

TEST_MAIN()
