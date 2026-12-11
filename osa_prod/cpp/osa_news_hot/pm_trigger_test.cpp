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

// pm_trigger_test: the 1-minute trigger's rule (pm_trigger.h evaluate / window_of / the fire dedupe) and the movers
// file reader (movers.h) on canned bars; no network. Exit 0 when every check passes.
//
//   cpp/bin/osa_pm_trigger_test

#include <cstdlib>
#include <iostream>

#include "pm_trigger.h"

namespace {
int fails = 0;
void ok(bool c, const std::string &what) {
    std::cout << (c ? "ok   " : "FAIL ") << what << "\n";
    if(!c) fails++;
}
}  // namespace

int main() {
    using namespace nh;
    set_eastern();
    J cfg = pmt::defaults();
    const int64_t s0 = 1796720400;      // a session start (any minute boundary)

    // a quiet stock, then a 10 % pop on 10x its volume with $60K traded: fires
    {
        std::vector<pmt::Bar> b;
        for(int i = 0; i < 60; i++) b.push_back({s0 + i * 60, 1.00, 2000, 1.00});
        for(int i = 60; i < 65; i++) b.push_back({s0 + i * 60, 1.10, 11000, 1.08});
        auto e = pmt::evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg);
        ok(e.trigger, "quiet stock popping 10% on 10x volume, $59K: fires");
        ok(e.recent > 0.09 && e.ratio > 3, "recent move and volume ratio read");
    }
    // the same pop on $10K: no fire ($25K floor)
    {
        std::vector<pmt::Bar> b;
        for(int i = 0; i < 60; i++) b.push_back({s0 + i * 60, 1.00, 200, 1.00});
        for(int i = 60; i < 65; i++) b.push_back({s0 + i * 60, 1.10, 1800, 1.08});
        auto e = pmt::evaluate(b, 1.10, 1.00, s0, s0 + 65 * 60, cfg);
        ok(!e.trigger, "the same pop on $10K: no fire");
    }
    // a steady climber without a volume burst: no fire
    {
        std::vector<pmt::Bar> b;
        for(int i = 0; i < 65; i++) b.push_back({s0 + i * 60, 1.0 + i * 0.004, 20000, 1.0 + i * 0.004});
        auto e = pmt::evaluate(b, b.back().c, 1.00, s0, s0 + 65 * 60, cfg);
        ok(!e.trigger, "steady climb on even volume: no fire (ratio " + std::to_string(e.ratio) + ")");
    }
    // a 04:00 gapper: no bars before the lookback, the gap is the move, every print is new volume
    {
        std::vector<pmt::Bar> b = {{s0, 1.40, 30000, 1.40}, {s0 + 60, 1.45, 20000, 1.44}};
        auto e = pmt::evaluate(b, 1.45, 1.00, s0, s0 + 120, cfg);
        ok(e.trigger && e.moving, "04:00 gapper +45% on $71K: fires and is moving");
    }
    // a stock down on the day: no fire even on a bounce
    {
        std::vector<pmt::Bar> b;
        for(int i = 0; i < 60; i++) b.push_back({s0 + i * 60, 0.80, 2000, 0.80});
        for(int i = 60; i < 65; i++) b.push_back({s0 + i * 60, 0.88, 20000, 0.88});
        auto e = pmt::evaluate(b, 0.88, 1.00, s0, s0 + 65 * 60, cfg);
        ok(!e.trigger, "a bounce while down 12% on the day: no fire");
    }
    // windows
    ok(pmt::window_of("04:00-09:30,16:00-20:00", 4 * 60) == "pre", "04:00 is pre");
    ok(pmt::window_of("04:00-09:30,16:00-20:00", 9 * 60 + 30) == "", "09:30 is outside");
    ok(pmt::window_of("04:00-09:30,16:00-20:00", 19 * 60 + 59) == "post", "19:59 is post");
    ok(pmt::window_of("04:00-09:30,16:00-20:00", 20 * 60) == "", "20:00 is outside");
    // the fire dedupe: once, again only 15 % higher and 10 minutes later, at most 3 a day
    {
        pmt::Scanner sc("/nonexistent");
        ok(sc.may_fire("ABC", 1.0, s0, cfg), "first fire allowed");
        sc.note_fired("ABC", 1.0, s0);
        ok(!sc.may_fire("ABC", 1.30, s0 + 300, cfg), "5 minutes later: held");
        ok(!sc.may_fire("ABC", 1.10, s0 + 900, cfg), "only 10% higher: held");
        ok(sc.may_fire("ABC", 1.20, s0 + 900, cfg), "20% higher, 15 min later: allowed");
        sc.note_fired("ABC", 1.20, s0 + 900);
        sc.note_fired("ABC", 1.50, s0 + 1800);
        ok(!sc.may_fire("ABC", 3.00, s0 + 7200, cfg), "a fourth fire in a day: held");
    }
    // movers.h: a fresh file is read, a symbol under the floors is not moving
    {
        std::string dir = "/tmp/osa_pm_trigger_test_" + std::to_string(getpid());
        makedirs(join(dir, "news/hot"));
        J doc = J::object();
        doc["updated"] = to_ts(now_us());
        doc["movers"] = loads(R"({"AAA": {"day": 0.30, "dollars": 90000}, "BBB": {"day": 0.06, "dollars": 900000}})");
        write_text(join(dir, "news/hot/movers_1m.json"), dumps(doc));
        ok(movers::moving(dir, "AAA", 0.10, 50000).has_value(), "AAA +30% on $90K is moving");
        ok(!movers::moving(dir, "BBB", 0.10, 50000).has_value(), "BBB +6% is not moving");
        ok(!movers::moving(dir, "CCC", 0.10, 50000).has_value(), "CCC is not in the file");
        std::error_code ec;
        fs::remove_all(dir, ec);
    }
    std::cout << (fails ? "FAILED " + std::to_string(fails) : std::string("all passed")) << "\n";
    return fails ? 1 : 0;
}
