// SPDX-License-Identifier: GPL-3.0-or-later
// The manual switches (docs/manual_switches.md): the owner's rule of 12/24 is that each one is off by default and on
// only when turned on by hand in a core's core.json. This copy checks every switch is off in the build's own defaults
// (TradeSettings, AiSettings, etc/news_hot.json). The production tree also checks a snapshot of its live cores'
// settings; that snapshot is private and is not shipped, so that test is not in this copy.
// A new manual switch is added to kSwitches (its key and its off value) and to docs/manual_switches.md.
#include <string>
#include <vector>

#include "json_io.h"
#include "settings.h"
#include "test_main.h"

using namespace osa;

namespace {

// the "settings" keys of the manual switches and their off value
const std::vector<std::pair<std::string, J>> &switches() {
  static const std::vector<std::pair<std::string, J>> k = {
      {"entry_types_off", J::array()},              // no entry rule turned off
      {"momentum_fade_block", J(false)},
      {"max_target_r", J(0)},
      {"max_loss_r", J(0)},
      {"max_order_pct_adv", J(0)},                  // the order size limit (shipped off)
      {"cancel_entries_at_cutoff_live", J(false)},  // the entry cutoff on a live core (shipped off)
  };
  return k;
}

bool off_value(const J &v, const J &off) {
  if(off.is_number()) return v.is_number() && v.get<double>() == off.get<double>();
  return v == off;
}

}  // namespace

TEST(every_manual_switch_is_off_by_default) {
  const TradeSettings t;
  CHECK(t.entry_types_off.empty());
  CHECK(!t.momentum_fade_block);
  CHECK_EQ(t.max_target_r, 0.0);
  CHECK_EQ(t.max_loss_r, 0.0);
  CHECK_EQ(t.max_order_pct_adv, 0.0);
  CHECK(!t.cancel_entries_at_cutoff_live);
  CHECK(!AiSettings().own_short_levels);
  // the same through the loader: a core file that names none of them
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(J{{"name", "t"}, {"model", "sip_rules"}, {"settings", J::object()}}, c, e));
  const J ts = J{{"entry_types_off", c.trade.entry_types_off}, {"momentum_fade_block", c.trade.momentum_fade_block},
                 {"max_target_r", c.trade.max_target_r}, {"max_loss_r", c.trade.max_loss_r},
                 {"max_order_pct_adv", c.trade.max_order_pct_adv}, {"cancel_entries_at_cutoff_live", c.trade.cancel_entries_at_cutoff_live}};
  for(const auto &kv : switches()) {
    CHECK(ts.contains(kv.first));
    if(ts.contains(kv.first) && !off_value(ts[kv.first], kv.second)) std::cout << "  on by default: " << kv.first << "\n";
    CHECK(ts.contains(kv.first) && off_value(ts[kv.first], kv.second));
  }
  // the news hot list's recheck (etc/news_hot.json, the build's copy; $OSA_PROD_DATA/etc/news_hot.json replaces it)
  J hot;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/news_hot.json", hot));
  CHECK(hot.is_object() && hot.contains("recheck") && hot["recheck"] == J(false));
}

TEST_MAIN()
