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

// virtual_parity: the C++ side of the virtual broker parity (virtual.h); the Python side is
// automate/tests/virtual/virtual_parity.py on osa_public's broker/virtual.py. Same script, same outputs in WORK:
// account.json, the ledger lines, out.jsonl (one result per step). See automate/tests/run_osa_virtual_tests.sh.
//   virtual_parity SCRIPT.json WORK
#include <cstdio>
#include <fstream>
#include <iostream>
#include <sstream>

#include "virtual.h"

using namespace otr;

int main(int argc, char **argv) {
    if(argc != 3) { std::fprintf(stderr, "usage: virtual_parity SCRIPT.json WORK\n"); return 64; }
    std::ifstream f(argv[1]);
    std::stringstream ss;
    ss << f.rdbuf();
    J script;
    if(!reg::loads(ss.str(), script)) { std::fprintf(stderr, "bad script\n"); return 2; }
    std::string work = argv[2];
    std::filesystem::create_directories(work);
    double now = entry_discipline::naive_et(py_str(script["steps"][0]["now"]));
    std::map<std::string, mtf::TB> bars, bars1m;
    if(script.contains("bars")) for(auto it = script["bars"].begin(); it != script["bars"].end(); ++it) bars[it.key()] = mtf::from_rows(*it);
    bool have1m = script.contains("bars1m") && !script["bars1m"].is_null();
    if(have1m) for(auto it = script["bars1m"].begin(); it != script["bars1m"].end(); ++it) bars1m[it.key()] = mtf::from_rows(*it);
    auto get_bars = [&](const std::map<std::string, mtf::TB> &m, const std::string &s) -> std::optional<mtf::TB> {
        auto it = m.find(s);
        if(it == m.end() || it->second.empty()) return std::nullopt;
        return it->second;
    };
    virt::VirtualBroker::Bars b1m = nullptr;
    if(have1m) b1m = [&](const std::string &s) { return get_bars(bars1m, s); };
    J sett = script.contains("settings") ? script["settings"] : J::object();
    double cash = script.contains("cash") ? fnum(script["cash"], "cash") : 100000.0;
    virt::VirtualBroker b(work + "/account.json", cash, [&](const std::string &s) { return get_bars(bars, s); },
                          [&]() { return now; }, virt::Model::from_settings(sett), work, b1m, virt::PRICE_BAND_PCT,
                          script.contains("owner") ? script["owner"] : J());
    std::string out;
    auto nul = [](const J &s, const char *k) { return s.contains(k) ? s[k] : J(); };
    for(const auto &step : script["steps"]) {
        now = entry_discipline::naive_et(py_str(step["now"]));
        std::string op = py_str(step["op"]);
        J rec = J::object();
        rec["op"] = op;
        try {
            J r;
            if(op == "place") r = b.place(step["orders"], nul(step, "combo"));
            else if(op == "replace") r = b.replace(py_str(step["cid"]), nul(step, "quantity"), nul(step, "limit_price"), nul(step, "stop_price"));
            else if(op == "cancel") r = b.cancel(py_str(step["cid"]));
            else if(op == "update_prices") { b.update_prices(step["prices"]); r = J(); }
            else if(op == "order") r = b.order(py_str(step["cid"]));
            else if(op == "check_lines") r = b.check_lines("virtual");
            else if(op == "positions") r = b.positions();
            else if(op == "short_positions") r = b.short_positions();
            else if(op == "cash_balances") r = b.cash_balances();
            else if(op == "settled_cash") r = b.settled_cash();
            else if(op == "open_order_map") r = b.open_order_map();
            else if(op == "account_type") r = b.account_type();
            else if(op == "reopen") {           // the account again, as the step's owner (a hold core's account)
                virt::VirtualBroker again(work + "/account.json", 1.0, nullptr, [&]() { return now; }, virt::Model::from_settings(J::object()), "", nullptr,
                                          virt::PRICE_BAND_PCT, nul(step, "owner"));
                r = "opened";
            } else if(op == "sip_owner") {      // a fresh SIP account, then the same file as the step's owner
                virt::VirtualBroker sip(work + "/sip_account.json", 1000.0, nullptr, [&]() { return now; }, virt::Model::from_settings(J::object()));
                virt::VirtualBroker again(work + "/sip_account.json", 1000.0, nullptr, [&]() { return now; }, virt::Model::from_settings(J::object()), "",
                                          nullptr, virt::PRICE_BAND_PCT, nul(step, "owner"));
                r = "opened";
            }
            else { std::fprintf(stderr, "unknown op %s\n", op.c_str()); return 2; }
            rec["ok"] = r;
        } catch(const broker::BrokerError &e) {
            rec["error"] = e.what();
            rec["code"] = e.code;
        }
        out += dumps_compact(rec) + "\n";
    }
    std::ofstream(work + "/out.jsonl") << out;
    return 0;
}
