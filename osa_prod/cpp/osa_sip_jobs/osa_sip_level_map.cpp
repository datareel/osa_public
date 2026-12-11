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

// osa_sip_level_map: the bot toolkit's nightly level map in C++ (osa_public python/osa_sip/osa_sip/bots/levels.py, the
// development version and the reference). Cron runs it at 20:45 and 09:20 (automate/osa_sip_level_map.sh).
//
//   osa_sip_level_map build [--data DIR] [--out DIR] [--day YYYY-MM-DD] [--lookback N] [--no-options]
//   osa_sip_level_map show [--data DIR] [--out DIR]
//   osa_sip_level_map rules        the parity runner (one JSON request a line: build / option_walls from given rows)
//
// The group: premium_effective.json's selected names (the premium seed without it) + etf_effective.json's selected
// ETFs (inverse ones marked). 1 minute and daily bars from Alpaca SIP; the option walls from Yahoo's chains through
// python/osa_yahoo (open interest), Alpaca's OPRA snapshots (volume) when Yahoo has none. Refuses a fetch 09:30-16:00.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <iostream>
#include <regex>

#include "fetch_common.h"
#include "levels.h"
#include "sip_run_etf.h"
#include "trader_py.h"
#include "yahoo_child.h"

namespace {

using nh::J;
using nh::get;
namespace L = sj::levels;

std::string generated_iso(nh::Tus t) {          // datetime.now(ET).isoformat(timespec='seconds')
    nh::Et e = nh::et(t);
    long long wall = nh::days_from_civil(e.y, unsigned(e.m), unsigned(e.d)) * 86400 + e.H * 3600 + e.M * 60 + e.S;
    long long off = wall - (t >= 0 ? t / 1000000 : -((-t + 999999) / 1000000));
    char b[48];
    std::snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d%c%02lld:%02lld", e.y, e.m, e.d, e.H, e.M, e.S, off < 0 ? '-' : '+',
                  std::llabs(off) / 3600, std::llabs(off) % 3600 / 60);
    return b;
}

// bars.alpaca_bars_many: {symbol: [bar dicts]} (paged); throws on an HTTP / network error
J bars_many(const std::vector<std::string> &symbols, nh::Tus start, nh::Tus end, const std::string &timeframe,
            const std::string &adjustment, int max_pages) {
    std::string k = osafetch::secret("APCA_API_KEY_ID"), s = osafetch::secret("APCA_API_SECRET_KEY");
    if(k.empty() || s.empty()) throw std::runtime_error("no Alpaca keys");
    std::string syms;
    for(size_t i = 0; i < symbols.size(); i++) syms += (i ? "," : "") + symbols[i];
    std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", timeframe}, {"start", nh::iso(start)},
                                                          {"limit", "10000"}, {"feed", "sip"}, {"adjustment", adjustment},
                                                          {"sort", "asc"}, {"end", nh::iso(end)}};
    J out = J::object();
    std::string token;
    for(int page = 0; page < max_pages; page++) {
        auto qq = q;
        if(!token.empty()) qq.push_back({"page_token", token});
        std::string body = osafetch::http_get("https://data.alpaca.markets/v2/stocks/bars?" + osafetch::query(qq),
                                              {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + s, "Accept: application/json"}, 60, {k, s});
        J doc = nh::loads(body);
        const J &b = get(doc, "bars");
        if(b.is_object())
            for(auto it = b.begin(); it != b.end(); ++it) {
                if(!out.contains(it.key())) out[it.key()] = J::array();
                for(auto &r : nh::or_list(it.value())) out[it.key()].push_back(r);
            }
        token = nh::truthy(get(doc, "next_page_token")) ? nh::repr(doc["next_page_token"]) : "";
        if(token.empty()) return out;
    }
    throw std::runtime_error("more than " + std::to_string(max_pages) + " pages of bars");
}

// levels.fetch_m1: 04:00-20:00 1 minute bars, one batched request a weekday
L::M1 fetch_m1(const std::vector<std::string> &tickers, long long start, long long end) {
    L::M1 out;
    for(long long d = start; d <= end; d++) {
        if(nh::weekday_of_day(d) >= 5) continue;
        nh::Tus st = nh::et_to_utc(d, 4, 0, 0);
        J got = bars_many(tickers, st, st + 16LL * 3600 * 1000000, "1Min", "raw", 400);
        for(auto it = got.begin(); it != got.end(); ++it) {
            auto rows = L::et_rows(it.value());
            if(!rows.empty()) out[it.key()][d] = rows;
        }
    }
    return out;
}

// levels.fetch_daily: 45 days of daily bars (split adjusted)
L::DailyMap fetch_daily(const std::vector<std::string> &tickers, long long end, int days = 45) {
    nh::Tus st = (end - days) * 86400LL * 1000000, en = (end * 86400LL + 23 * 3600 + 59 * 60) * 1000000;
    J got = bars_many(tickers, st, en, "1Day", "split", 200);
    L::DailyMap out;
    for(auto it = got.begin(); it != got.end(); ++it) {
        auto &v = out[it.key()];
        for(auto &b : it.value())
            v.push_back({nh::day_num(nh::repr(b["t"]).substr(0, 10)), nh::fnum(b["o"]), nh::fnum(b["h"]), nh::fnum(b["l"]), nh::fnum(b["c"])});
    }
    return out;
}

J yahoo_contracts(const std::string &tk, const std::string &today) {
    return get(otr::yahoo_child::run({"news_options", tk, today, std::to_string(L::OPTIONS_DAYS), "2"}, 60), "contracts");
}
J alpaca_contracts(const std::string &tk, const std::string &today) {
    std::string k = osafetch::secret("APCA_API_KEY_ID"), s = osafetch::secret("APCA_API_SECRET_KEY");
    if(k.empty() || s.empty()) throw std::runtime_error("no Alpaca keys");
    static const std::regex OCC(R"(^([A-Z.]{1,6})(\d\d)(\d\d)(\d\d)([CP])(\d{8})$)");
    std::vector<std::pair<std::string, std::string>> q = {{"feed", "opra"}, {"limit", "1000"},
                                                          {"expiration_date_lte", nh::day_str(nh::day_num(today) + L::OPTIONS_DAYS)}};
    J out = J::array();
    std::string token;
    for(int i = 0; i < 10; i++) {
        auto qq = q;
        if(!token.empty()) qq.push_back({"page_token", token});
        J doc = nh::loads(osafetch::http_get("https://data.alpaca.markets/v1beta1/options/snapshots/" + tk + "?" + osafetch::query(qq),
                                             {"APCA-API-KEY-ID: " + k, "APCA-API-SECRET-KEY: " + s}, 8, {k, s}));
        const J &snaps = get(doc, "snapshots");
        if(snaps.is_object())
            for(auto it = snaps.begin(); it != snaps.end(); ++it) {
                std::smatch m;
                std::string occ = it.key();
                if(!std::regex_match(occ, m, OCC)) continue;
                J bar = get(it.value(), "dailyBar");
                J c = J::object();
                c["type"] = m[5].str();
                c["expiry"] = nh::ymd(2000 + std::stoi(m[2]), std::stoi(m[3]), std::stoi(m[4]));
                c["strike"] = double(std::stoll(m[6])) / 1000.0;
                c["volume"] = nh::truthy(get(bar, "v")) ? nh::fnum(bar["v"]) : 0.0;
                c["oi"] = J();
                out.push_back(c);
            }
        token = nh::truthy(get(doc, "next_page_token")) ? nh::repr(doc["next_page_token"]) : "";
        if(token.empty()) break;
    }
    return out;
}

// levels.fetch_walls
J fetch_walls(const std::vector<std::string> &tickers, const std::map<std::string, double> &prices, const std::string &today) {
    J out = J::object();
    for(auto &tk : tickers) {
        std::string src;
        J contracts = J::array();
        try { contracts = yahoo_contracts(tk, today); src = "yahoo"; }
        catch(const std::exception &e) { std::cerr << tk << ": yahoo options failed (" << e.what() << ")\n"; }
        if(!nh::truthy(contracts)) {
            try { contracts = alpaca_contracts(tk, today); src = "alpaca"; }
            catch(const std::exception &e) { std::cerr << tk << ": alpaca options failed (" << e.what() << ")\n"; }
        }
        auto pi = prices.find(tk);
        J w = L::option_walls(contracts, pi == prices.end() ? J() : J(pi->second));
        if(nh::truthy(get(w, "call_oi")) || nh::truthy(get(w, "put_oi"))) {
            w["source"] = src.empty() ? J() : J(src);
            out[tk] = w;
        }
    }
    return out;
}

// levels.group: (tickers, inverse ETFs)
std::pair<std::vector<std::string>, std::set<std::string>> group(const std::string &data) {
    std::string root = nh::join(data, "var/osa_sip_run_cpp");
    std::vector<std::string> names;
    std::set<std::string> inverse;
    J pe;
    bool ok = nh::try_load(nh::join(root, "premium_effective.json"), pe) && pe.is_object() && pe.contains("selected");
    if(ok) for(auto &x : pe["selected"]) names.push_back(nh::repr(x));
    else for(const char *s : {"PLTR", "ALAB", "NVDA", "AMD", "AVGO", "TSLA", "META", "MU", "SMCI", "ARM", "COIN", "MSTR"}) names.push_back(s);
    J doc;
    if(nh::try_load(nh::join(root, "etf_effective.json"), doc) && doc.is_object()) {
        for(auto &x : nh::or_list(get(doc, "selected"))) {
            std::string tk = nh::repr(x);
            names.push_back(tk);
            J info = get(get(doc, "etfs"), tk);
            std::string company = nh::truthy(get(info, "company")) ? nh::repr(info["company"]) : "";
            if(siprun::etf_classify(tk, company, "Exchange Traded Fund", siprun::json::object()).inverse) inverse.insert(tk);
        }
    }
    std::vector<std::string> seen;
    for(auto &n : names) if(std::find(seen.begin(), seen.end(), n) == seen.end()) seen.push_back(n);
    return {seen, inverse};
}

void write_map(const J &doc, const std::string &root) {
    std::string path = nh::join(root, "var/osa_sip_run_cpp/level_map.json");
    nh::makedirs(nh::fs::path(path).parent_path().string());
    nh::write_replace(path, nh::dump_indent1(doc, true) + "\n", path + ".tmp");
}

// the parity runner's inputs: m1 {ticker: {day: [bar dicts]}}, daily {ticker: [{date, o, h, l, c}]}
L::M1 m1_of(const J &j) {
    L::M1 out;
    if(j.is_object()) for(auto it = j.begin(); it != j.end(); ++it)
        for(auto d = it.value().begin(); d != it.value().end(); ++d) {
            auto rows = L::et_rows(d.value());
            out[it.key()][nh::day_num(d.key())] = rows;
        }
    return out;
}
L::DailyMap daily_of(const J &j) {
    L::DailyMap out;
    if(j.is_object()) for(auto it = j.begin(); it != j.end(); ++it) {
        auto &v = out[it.key()];
        for(auto &b : it.value()) v.push_back({nh::day_num(nh::repr(b["date"])), nh::fnum(b["o"]), nh::fnum(b["h"]), nh::fnum(b["l"]), nh::fnum(b["c"])});
    }
    return out;
}

int rules() {
    std::string line;
    while(std::getline(std::cin, line)) {
        if(otr::strip(line).empty()) continue;
        J ans = J::object();
        try {
            J r = nh::loads(line);
            std::string fn = nh::sget(r, "fn");
            J out;
            if(fn == "option_walls") out = L::option_walls(r["contracts"], get(r, "price"));
            else if(fn == "build") {
                std::vector<std::string> tk;
                for(auto &x : r["tickers"]) tk.push_back(nh::repr(x));
                std::set<std::string> inv;
                for(auto &x : nh::or_list(get(r, "inverse"))) inv.insert(nh::repr(x));
                out = L::build(tk, m1_of(r["m1"]), daily_of(r["daily"]), nh::day_num(nh::repr(r["day"])), get(r, "walls"), inv,
                               int(nh::fnum(r["lookback"])), nh::repr(r["generated"]));
                out = J::parse(nh::dump_indent1(out, true));        // the file's form (sorted keys)
                ans["file"] = nh::dump_indent1(out, true) + "\n";
            } else if(fn == "group") {
                auto g = group(nh::repr(r["data"]));
                J t = J::array(), i = J::array();
                for(auto &x : g.first) t.push_back(x);
                for(auto &x : g.second) i.push_back(x);
                out = J::array({t, i});
            } else throw std::runtime_error("unknown fn " + fn);
            ans["ok"] = true;
            ans["out"] = out;
        } catch(const std::exception &e) {
            ans = J::object();
            ans["ok"] = false;
            ans["error"] = e.what();
        }
        std::cout << nh::dumps(ans) << "\n" << std::flush;
    }
    return 0;
}

}  // namespace

int main(int argc, char **argv) {
    nh::set_eastern();
    std::string cmd = argc > 1 ? argv[1] : "";
    if(cmd == "rules") return rules();
    if(cmd != "build" && cmd != "show") {
        std::cerr << "usage: osa_sip_level_map build|show [--data DIR] [--out DIR] [--day YYYY-MM-DD] [--lookback N] [--no-options]\n";
        return 2;
    }
    std::string data = !nh::env("OSA_DATA").empty() ? nh::env("OSA_DATA") : nh::home() + "/osa_data", out, day_s;
    int lookback = 5;
    bool no_options = false;
    for(int i = 2; i < argc; i++) {
        std::string a = argv[i];
        auto val = [&]() { if(i + 1 >= argc) throw std::runtime_error(a + ": expected one argument"); return std::string(argv[++i]); };
        if(a == "--data") data = val();
        else if(a == "--out") out = val();
        else if(a == "--day") day_s = val();
        else if(a == "--lookback") lookback = std::stoi(val());
        else if(a == "--no-options") no_options = true;
        else { std::cerr << "unrecognized argument " << a << "\n"; return 2; }
    }
    std::string root = out.empty() ? data : out;
    if(cmd == "show") {
        J doc;
        if(!nh::try_load(nh::join(root, "var/osa_sip_run_cpp/level_map.json"), doc)) { std::cout << "no level map\n"; return 1; }
        std::cout << nh::dump_indent1(doc) << "\n";
        return 0;
    }
    nh::Tus now = nh::now_us();
    nh::Et e = nh::et(now);
    int mins = e.H * 60 + e.M;
    if(e.wday < 5 && mins >= 570 && mins < 960) { std::cerr << "refusing a fetch in market hours (09:30-16:00 ET)\n"; return 2; }
    long long day;
    if(!day_s.empty()) day = nh::day_num(day_s);
    else if(e.wday < 5 && mins < 570) day = e.dn;
    else { day = e.dn + 1; while(nh::weekday_of_day(day) >= 5) day++; }
    try {
        auto g = group(data);
        long long start = day - (long long)(lookback * 1.6) - 4;
        L::M1 m1 = fetch_m1(g.first, start, std::min(day, e.dn));
        L::DailyMap daily = fetch_daily(g.first, day - 1);
        J walls = J::object();
        if(!no_options) {
            std::map<std::string, double> prices;
            for(auto &tk : m1) {
                if(tk.second.empty()) continue;
                auto last = L::rth(tk.second.rbegin()->second);
                if(!last.empty()) prices[tk.first] = last.back().c;
            }
            walls = fetch_walls(g.first, prices, nh::day_str(e.dn));
        }
        J doc = L::build(g.first, m1, daily, day, walls, g.second, lookback, generated_iso(now));
        write_map(doc, root);
        J all = doc["sweeps"]["all"];
        std::cout << nh::join(root, "var/osa_sip_run_cpp/level_map.json") << ": " << doc["tickers"].size() << " tickers for " << nh::day_str(day)
                  << ", options for " << walls.size() << ", sweeps (all): " << otr::py_repr(all) << "\n";
    } catch(const std::exception &ex) {
        std::cerr << "level map failed: " << ex.what() << "\n";
        return 1;
    }
    return 0;
}
