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

// osa_sip_picks: hot picks from the command line in C++ (osa_public python/osa_sip/osa_sip/picks.py main; the Python
// stays the development version and the reference). automate/osa_sip_picks.sh is the wrapper. Prints only; no key.
//
//   osa_sip_picks [--data-dir DIR] add TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F]
//                 [--sessions pre,regular,post] [--priority N] [--side long|short] [--user NAME] [--json]
//   osa_sip_picks [--data-dir DIR] remove [TICKER] [--id ID] [--reason TEXT] [--expires ...] [--user NAME] [--json]
//   osa_sip_picks [--data-dir DIR] list [--all] [--json]
//   osa_sip_picks [--data-dir DIR] expire
// Test hook: --now ISO (the clock, naive US Eastern). Exit 0 done, 64 a bad request, 1 a file error.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <iostream>

#include "picks.h"

namespace {

using nh::J;
using nh::get;
namespace P = sj::picks;

std::string line_of(const J &p) {
    std::string sf;
    double f = nh::truthy(get(p, "size_factor")) ? nh::fnum(p["size_factor"]) : 1.0;
    if(f != 1) sf = " size x" + nh::fmt("%g", nh::fnum(p["size_factor"]));
    std::vector<std::string> ses;
    for(auto &x : nh::or_list(get(p, "sessions"))) ses.push_back(nh::repr(x));
    if(!nh::truthy(get(p, "sessions"))) ses = {"pre", "regular", "post"};
    std::string sess;
    if(ses != std::vector<std::string>{"pre", "regular", "post"}) { sess = " ["; for(size_t i = 0; i < ses.size(); i++) sess += (i ? "," : "") + ses[i]; sess += "]"; }
    std::string side = P::s_of(p, "side") == "long" ? "" : " " + nh::repr(get(p, "side")) + " (recorded, not traded)";
    std::string ea = P::s_of(p, "expires_at");
    std::string until = ea.size() >= 16 ? ea.substr(5, 11) : ea.substr(std::min<size_t>(5, ea.size()));
    for(auto &c : until) if(c == 'T') c = ' ';
    auto pad = [](std::string x, size_t w) { while(nh::ulen(x) < w) x += ' '; return x; };
    std::string tk = pad(P::s_of(p, "ticker"), 6), src = pad(P::s_of(p, "source"), 22);
    return "  " + std::string(tk) + " " + src + " until " + until + sess + " p" + nh::repr(get(p, "priority")) + sf + side + "  " +
           P::s_of(p, "reason") + "  (" + P::s_of(p, "id") + ")";
}

}  // namespace

int main(int argc, char **argv) {
    nh::set_eastern();
    std::vector<std::string> args(argv + 1, argv + argc);
    std::string data_dir, now_text;
    std::vector<std::string> rest;
    for(size_t i = 0; i < args.size(); i++) {
        if(args[i] == "--data-dir" && i + 1 < args.size()) { data_dir = args[++i]; continue; }
        if(args[i] == "--now" && i + 1 < args.size()) { now_text = args[++i]; continue; }
        if(args[i] == "--core" && i + 1 < args.size()) {
            if(args[i + 1] != "main") { std::cerr << "error: osa_prod keeps the production core's picks only (dev cores: osa_public's osa_sip_picks.sh)\n"; return 64; }
            i++;
            continue;
        }
        rest.push_back(args[i]);
    }
    if(rest.empty()) { std::cerr << "usage: osa_sip_picks [--data-dir DIR] add|remove|list|expire ...\n"; return 2; }
    std::string root = data_dir;
    if(root.empty()) root = !nh::env("OSA_DATA").empty() ? nh::env("OSA_DATA") : !nh::env("OSAdata").empty() ? nh::env("OSAdata") : nh::home() + "/osa_data";
    root = nh::abspath(root);
    P::Naive now = P::naive_of(nh::now_us());
    if(!now_text.empty()) { auto t = P::parse_naive(now_text); if(!t) { std::cerr << "error: --now\n"; return 2; } now = *t; }
    std::string cmd = rest[0];
    std::map<std::string, std::string> opt;
    std::set<std::string> flags;
    std::vector<std::string> pos;
    for(size_t i = 1; i < rest.size(); i++) {
        const std::string &a = rest[i];
        if(a == "--json" || a == "--all") { flags.insert(a); continue; }
        if(a.rfind("--", 0) == 0) {
            if(i + 1 >= rest.size()) { std::cerr << "error: argument " << a << ": expected one argument\n"; return 2; }
            opt[a] = rest[++i];
            continue;
        }
        pos.push_back(a);
    }
    auto o = [&](const char *k, const std::string &d) { auto it = opt.find(k); return it == opt.end() ? d : it->second; };
    try {
        if(cmd == "add") {
            if(pos.empty()) { std::cerr << "error: the following arguments are required: ticker\n"; return 2; }
            J sf = 1.0;
            if(opt.count("--size-factor")) { double v; if(!reg::py_float_str(opt["--size-factor"], v)) { std::cerr << "error: --size-factor\n"; return 2; } sf = v; }
            J pr = opt.count("--priority") ? J(std::stoll(opt["--priority"])) : J();
            std::string ses = o("--sessions", "");
            J req = P::make_request(pos[0], "add", o("--side", "long"), o("--reason", ""), P::manual_source(o("--user", "")), o("--expires", "day"),
                                    sf, ses.empty() ? J() : J(ses), pr, now);
            P::append(root, {req}, now);
            if(flags.count("--json")) std::cout << nh::dumps(req) << "\n";
            else {
                std::cout << "added " << P::s_of(req, "ticker") << " (" << P::s_of(req, "source") << ", until " << P::s_of(req, "expires_at")
                          << ", id " << P::s_of(req, "id") << ")\n";
                if(nh::fnum(req["size_factor"]) > 1) std::cout << "note: a size factor above 1 is capped by the trade setting pick_size_factor_max (default 1)\n";
                if(P::s_of(req, "side") != "long") std::cout << "note: short picks are recorded but not traded yet\n";
            }
            return 0;
        }
        if(cmd == "remove") {
            std::string ticker = pos.empty() ? "" : pos[0], id = o("--id", "");
            if(ticker.empty() && id.empty()) throw P::PickError("remove: a ticker or --id");
            J req = P::make_request(ticker, "remove", "long", o("--reason", ""), P::manual_source(o("--user", "")), o("--expires", "day"), 1.0, J(), J(),
                                    now, id);
            P::append(root, {req}, now);
            if(flags.count("--json")) std::cout << nh::dumps(req) << "\n";
            else {
                std::string what = P::s_of(req, "ticker");
                if(what.empty()) what = P::s_of(req, "target_id");
                std::cout << "removed " << what << " (feeds kept out until " << P::s_of(req, "expires_at") << ")\n";
            }
            return 0;
        }
        if(cmd == "expire") {
            J before = get(P::read_active(root), "picks");
            J doc = P::write_active(root, now);
            std::set<std::string> was, is;
            for(auto &p : nh::or_list(before)) was.insert(P::s_of(p, "ticker"));
            for(auto &p : doc["picks"]) is.insert(P::s_of(p, "ticker"));
            std::string gone;
            for(auto &t : was) if(!is.count(t)) gone += (gone.empty() ? "" : ", ") + t;
            std::cout << doc["counts"]["active"].get<long>() << " active, expired or removed since the last fold: " << (gone.empty() ? "none" : gone) << "\n";
            return 0;
        }
        if(cmd == "list") {
            std::vector<std::string> warns;
            auto reqs = P::read_requests(root, &warns);
            for(auto &w : warns) std::cerr << w << "\n";
            auto st = P::fold_state(reqs, now);
            if(flags.count("--json")) {
                J d = J::object();
                d["now"] = P::iso(now);
                d["picks"] = J(st.first);
                d["blocked"] = st.second;
                std::cout << nh::dump_indent1(d) << "\n";
                return 0;
            }
            std::cout << st.first.size() << " active hot pick(s) at " << P::iso(now) << " (" << P::folder(root) << "):\n";
            for(auto &p : st.first) std::cout << line_of(p) << "\n";
            if(!st.second.empty()) {
                std::string b;
                for(auto it = st.second.begin(); it != st.second.end(); ++it) b += (b.empty() ? "" : ", ") + it.key() + " until " + nh::repr(it.value()).substr(11, 5);
                std::cout << "kept out of the feeds (manual remove): " << b << "\n";
            }
            if(flags.count("--all")) {
                std::string day = P::iso(now).substr(0, 10);
                std::cout << "today's requests:\n";
                for(auto &q : reqs) {
                    std::string c = P::s_of(q, "created");
                    if(c.rfind(day, 0) != 0) continue;
                    std::string t = P::s_of(q, "ticker");
                    if(t.empty()) t = P::s_of(q, "target_id");
                    auto pad = [](std::string x, size_t w) { while(nh::ulen(x) < w) x += ' '; return x; };
                    std::cout << "  " << c.substr(11) << " " << pad(P::s_of(q, "action"), 6) << " " << pad(t, 6) << " " << P::s_of(q, "source") << " " << P::s_of(q, "reason") << "\n";
                }
            }
            return 0;
        }
        std::cerr << "error: argument cmd: invalid choice: '" << cmd << "' (choose from 'add', 'remove', 'list', 'expire')\n";
        return 2;
    } catch(const P::PickError &e) {
        std::cerr << "error: " << e.what() << "\n";
        return 64;
    } catch(const std::exception &e) {
        std::cerr << "error: " << e.what() << "\n";
        return 1;
    }
}
