// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/18/2026
// Date Last Modified: 11/18/2026
// Copyright (c) 2001-2026 DataReel Software Development
// ----------------------------------------------------------- //
/*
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
// osa_tox_sources_rules: the toxicity check's pull sources (tox_sources.h) on canned answers, one call per input line,
// for the parity test python/osa_sip/tests/test_trader_tox_sources_cpp.py. No network: every HTTP request is
// answered from the call's routes ([url substring, body]; none matches: HTTP 404), the bars from its canned
// {timeframe: {symbol: [records]}}.
//
//   osa_tox_sources_rules < calls.jsonl > results.jsonl
//
// Input line: {"source": NAME, "ticker", "today": "YYYY-MM-DD", "news_root", "data_dir", "routes", "canned",
// "now_utc", "yahoo": {...} (the child's answer, as given)}. Output line: {"ok": true, "result": the source's
// result, or {"ok": false, "note": "<Type>: <message>"} as Checker._run writes it, "urls": [requested urls]}.
// ----------------------------------------------------------- //

#include <iostream>
#include <string>

#include "tox_sources.h"

using namespace otr;

// The call being answered: the sources are kept across calls of the same roots (one process, as in the trader:
// the SEC client and docs.json state live on), their network hooks read this
struct Current { J routes, canned, urls, yahoo; bool has_yahoo = false; double now = 0; };
static Current &cur() { static Current c; return c; }

static std::string answer(const std::string &url) {
    cur().urls.push_back(url);
    if(cur().routes.is_array())
        for(const auto &r : cur().routes)
            if(url.find(py_str(r[0])) != std::string::npos) return py_str(r[1]);
    throw tox_flags::SourceError("HTTPError", "HTTP Error 404: Not Found");
}

static tox_sources::Net test_net() {
    tox_sources::Net net;
    net.no_sec_pace = true;
    net.http = [](const std::string &url, const std::vector<std::string> &, double, long limit) {
        std::string b = answer(url);
        return limit >= 0 && (long)b.size() > limit ? b.substr(0, (size_t)limit) : b;
    };
    net.news_transport = [](const std::string &url, const std::vector<std::pair<std::string, std::string>> &, double) {
        osan::HttpResponse r;
        try {
            r.body = answer(url);
        } catch(const tox_flags::SourceError &) {
            throw osan::HttpError("HTTP 404 Not Found from " + url, 404);
        }
        r.status = 200;
        return r;
    };
    net.bars = [](const mtf_feed::BarsQuery &q) -> J {
        J by = get(cur().canned, q.timeframe), out = J::object();
        for(auto &x : q.symbols) if(by.is_object() && by.contains(x)) out[x] = by.at(x);
        return out;
    };
    net.now_utc = [] { return cur().now ? cur().now : tox_sources::wall(); };
    return net;
}

// The Yahoo child's two trader reads (yahoo_child.h): the bars backup and the news slots' fetch
static J run_fn(const std::string &fn, const J &a) {
    if(fn == "yahoo_child.bars") {
        auto tb = yahoo_child::bars(py_str(get(a, "symbol")), py_str(get(a, "period")), py_str(get(a, "interval")));
        if(!tb) return J();
        J rows = J::array();
        for(size_t i = 0; i < tb->size(); i++) rows.push_back(J::array({secs_iso(tb->t[i]), tb->o[i], tb->h[i], tb->l[i], tb->c[i], tb->v[i]}));
        return rows;
    }
    if(fn == "alpaca_data.slot_fetch") {
        const J &e = get(a, "end_utc");
        auto got = alpaca_data::slot_fetch(py_str(get(a, "ticker")), fnum(a.at("start_utc"), "start"), e.is_null() ? Opt() : Opt(fnum(e, "end")),
                                           py_str(get(a, "period")));
        return J::array({got.first, got.second});
    }
    throw RuleError("no function " + fn);
}

static J run(const J &a) {
    if(a.contains("fn")) return J{{"ok", true}, {"result", run_fn(py_str(a.at("fn")), get(a, "args"))}};
    Current &c = cur();
    c.routes = get(a, "routes");
    c.canned = get(a, "canned");
    c.urls = J::array();
    c.now = py_truthy(get(a, "now_utc")) ? fnum(a.at("now_utc"), "now") : 0;
    c.has_yahoo = a.contains("yahoo");
    c.yahoo = c.has_yahoo ? a.at("yahoo") : J();
    std::string news_root = py_str(get(a, "news_root")), data_dir = py_str(get(a, "data_dir"));
    static std::map<std::string, std::vector<std::pair<std::string, tox_flags::Source>>> kept;
    std::string key = news_root + "\x1f" + data_dir + "\x1f" + (c.has_yahoo ? "y" : "");
    if(!kept.count(key)) {
        tox_sources::Net net = test_net();
        if(c.has_yahoo)
            net.yahoo_info = [](const std::string &) -> J {
                const J &y = cur().yahoo;
                if(y.is_object() && y.contains("error")) {
                    std::string e = py_str(y.at("error"));
                    size_t p = e.find(": ");
                    throw tox_flags::SourceError(p == std::string::npos ? "RuntimeError" : e.substr(0, p), p == std::string::npos ? e : e.substr(p + 2));
                }
                return y;
            };
        kept[key] = tox_sources::default_sources(news_root, data_dir, net);
    }
    std::string name = py_str(get(a, "source"));
    long long today = mtf::day_of(entry_discipline::naive_et(py_str(get(a, "today")) + "T12:00:00"));
    J out;
    for(auto &s : kept[key]) {
        if(s.first != name) continue;
        try {
            out = J{{"ok", true}, {"result", s.second(py_str(get(a, "ticker")), today)}};
        } catch(const tox_flags::SourceError &e) {
            out = J{{"ok", false}, {"note", e.type + ": " + news_gate::cp_slice(e.what(), 0, 100)}};
        } catch(const std::exception &e) {
            out = J{{"ok", false}, {"note", std::string("RuntimeError: ") + news_gate::cp_slice(e.what(), 0, 100)}};
        }
        out["urls"] = c.urls;
        return out;
    }
    throw RuleError("no source " + name);
}

int main() {
    std::ios::sync_with_stdio(false);
    std::string line;
    while(std::getline(std::cin, line)) {
        if(line.empty()) continue;
        J out;
        try {
            out = run(J::parse(line));
        } catch(const std::exception &e) {
            out = J{{"ok", false}, {"note", std::string("RAISED ") + e.what()}};
        }
        std::cout << out.dump(-1, ' ', false, J::error_handler_t::replace) << "\n" << std::flush;
    }
    return 0;
}
