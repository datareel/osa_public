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

// agent_test.cpp: osa_agent_test CASE.json - the AI agent core's decision reader (agent.h) on one case, for
// automate/tests/run_osa_agent_core_tests.sh (the same case run through osa_public's cores/agent.py must print the same).
//
// CASE: {"root": the core root (its agent/<day>/ files), "now": naive ET time, "manifest": core.json, "limits":
// {"entries": {phase: cap}, "tickers": [..]}, "phase": "pre" | "regular" | "post" | "", "human": a human_controls
// summary, "settings": {"goal_trades_pre": n, ...}}
// Prints one JSON line: {"controls": the agent's summary, "decisions": every decision's record, "human": the owner's
// controls with the agent's merged, "settings": the settings with the agent's entry caps} - or {"error": true} when
// the decisions could not be read at all (the trader then keeps what it had: Public's).

#include <cstdio>

#include "agent.h"

using namespace otr;

int main(int argc, char **argv) {
    if(argc != 2) { std::fprintf(stderr, "usage: osa_agent_test CASE.json\n"); return 2; }
    J c = pyjson::read_json(argv[1]);
    std::string now = c.at("now").get<std::string>();
    J cfg = agent::agent_config(c.at("manifest"));
    agent::Controls ac;
    try {
        ac = agent::controls(c.at("root").get<std::string>(), now, cfg, c.at("limits"), c.at("phase").get<std::string>());
    } catch(const std::exception &e) {
        std::printf("%s\n", dumps_compact(J{{"error", true}}).c_str());
        return 0;
    }
    J recs = J::array();
    for(const auto &d : ac.decisions) recs.push_back(d.record());
    human::HumanControls h = human::HumanControls::from_summary(c.at("human"), now.substr(0, 10), "test");
    agent::merge_human(h, ac);
    J out = J{{"controls", ac.summary()}, {"decisions", recs}, {"human", h.summary()}, {"settings", agent::clamp_entries(c.at("settings"), ac)}};
    if(c.contains("own_rows"))      // an ai_trader core's rows from its trade plan (the list rows as their base)
        out["own_rows"] = agent::own_trade_rows(c.at("root").get<std::string>(), now, cfg, c.at("phase").get<std::string>(), c.at("own_rows"));
    std::printf("%s\n", dumps_compact(out).c_str());
    return 0;
}
