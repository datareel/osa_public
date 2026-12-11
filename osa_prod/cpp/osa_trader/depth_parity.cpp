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

// depth_parity: the book narrative collector (depth.h) on a script, for the parity with osa_public's
// broker/depth.py (DepthCollector with a scripted broker). Reads the script, writes one compact JSON line a step:
//
//   depth_parity SCRIPT.json > out.jsonl
//
// The script: {"levels": 20, "ticks": true, "trades": true, "steps": [STEP, ...]}. A step:
//   {"op": "narrative" | "sample" | "due_held", "now": EPOCH, "symbol": S, "price": P, "shares": N, "side": "BUY",
//    "kind": "entry", "stop": P, "gate": "none", "reasons": [..], "symbols": [..] (due_held),
//    "depth": [ANSWER, ...] (one an attempt), "ticks": ANSWER, "trades": [[t, p, s], ...]}
// An ANSWER: {"body": ...} | {"skip": true} (no room: null) | {"error": TEXT, "status": N, "code": C} (a refusal).
// The line: {"narrative": {...}} / {"done": true} / {"due": [..]}, then "asked" (the levels asked next) and "calls".
// No broker, no network, no file written.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <fstream>
#include <iostream>

#include "depth.h"

using namespace otr;

static J answer(const J &a) {
    if(a.is_object() && a.contains("error"))
        throw broker::BrokerError(py_str(a.at("error")), a.contains("status") ? a.at("status") : J(), a.contains("code") ? py_str(a.at("code")) : "");
    if(a.is_object() && a.contains("body")) return a.at("body");
    return J();
}

int main(int argc, char **argv) {
    if(argc != 2) { std::fprintf(stderr, "usage: depth_parity SCRIPT.json\n"); return 64; }
    std::ifstream in(argv[1]);
    J script = J::parse(in);
    const J *step = nullptr;
    size_t depth_i = 0;
    depth::Reads r;
    r.depth_quote = [&](const std::string &, int) {
        const J &d = step->contains("depth") ? step->at("depth") : J::array();
        J a = depth_i < d.size() ? d.at(depth_i) : J{{"skip", true}};
        depth_i++;
        return answer(a);
    };
    if(!script.contains("ticks") || py_truthy(script.at("ticks")))
        r.ticks = [&](const std::string &, int) { return answer(step->contains("ticks") ? step->at("ticks") : J{{"skip", true}}); };
    double now = 0;
    depth::Memory mem;
    depth::Collector col(r, script.contains("levels") ? script.at("levels").get<int>() : 20, depth::CAP_MEMORY_MIN, [&] { return now; }, &mem);
    col.log = [](const std::string &) {};
    if(script.contains("trades") && !py_truthy(script.at("trades"))) col.trades = nullptr;
    else
        col.trades = [&](const std::string &, double, double) {
            depth::Prints p;
            if(step->contains("trades")) for(const auto &t : step->at("trades")) p.push_back({t.at(0).get<double>(), t.at(1).get<double>(), t.at(2).get<double>()});
            return p;
        };
    for(const auto &s : script.at("steps")) {
        step = &s;
        depth_i = 0;
        now = s.at("now").get<double>();
        auto g = [&](const char *k, J d = J()) { return s.contains(k) ? s.at(k) : d; };
        std::string op = py_str(s.at("op"));
        J out = J::object();
        if(op == "narrative") {
            out["narrative"] = col.book_narrative(py_str(s.at("symbol")), g("price"), g("shares"), py_str(g("side", "BUY")), py_str(g("kind", "entry")),
                                                  g("stop"), py_str(g("gate", "none")), g("reasons", J::array()));
        } else if(op == "sample") {
            col.sample(py_str(s.at("symbol")), g("price"), g("stop"), g("shares"), py_str(g("kind", "entry")));
            out["done"] = true;
        } else {
            std::vector<std::string> syms;
            for(const auto &x : s.at("symbols")) syms.push_back(py_str(x));
            J due = J::array();
            for(const auto &x : col.due_held(syms)) due.push_back(x);
            out["due"] = due;
        }
        out["asked"] = col.asked_levels(now);
        J calls = J::object();
        for(const char *k : {"depth", "ticks", "trades", "skipped"}) calls[k] = col.calls[k];
        out["calls"] = calls;
        std::cout << out.dump() << "\n";
    }
    return 0;
}
