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

// ----------------------------------------------------------- //
// drivers.h: the trade driver scorecard (the owner, 2026-11-24): for
// every entry the trader attempted (an entry_levels line: the order was
// placed, filled or not) a score per input driver of why and when it was
// attempted and how it was exited, joined to its outcome.
//
//   technical     the multi-timeframe grid and pre-buy components (per
//                 indicator), the list's momentum / setup / volume parts,
//                 RSI, RVOL
//   fundamentals  toxicity (per reason), market cap, float, short float,
//                 tiny staff / crowdfunded origin
//   news          the list's catalyst part, the news book, the news rating
//   cone          the forecast cone's odds of Sell 1 before the stop
//   learned       the learning database: the similar setups' win rate
//   instinct      why the plan thought it was a good trade: the day trade
//                 score, the entry type and state, the plan's reasons
//   intuition     what the market looked like: the market state, the daily
//                 trend, the turnover
//   discipline    the methods followed: a stop at entry, an entry at the
//                 plan's level, every gate passed, an exit by a rule
//                 (stop / target / trail) rather than a flatten or fallback
//
// Scores are 0-100 (50 = neutral or unknown); each driver also keeps its
// per-indicator parts. Read only on the ledgers and the archived lists.
// NOTICE: rules based automation from public market data, not financial
// advice.
// ----------------------------------------------------------- //
#ifndef OSA_SCOREBOARD_DRIVERS_H
#define OSA_SCOREBOARD_DRIVERS_H

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace drivers {

namespace fs = std::filesystem;
using json = nlohmann::ordered_json;

inline const std::vector<std::string> &NAMES() {
    static const std::vector<std::string> v{"technical", "fundamentals", "news", "cone", "learned", "instinct", "intuition", "discipline"};
    return v;
}

// ---- small helpers ----
inline double dnum(const json &v, double d = NAN) {
    if(v.is_number()) return v.get<double>();
    if(v.is_string()) { char *e = nullptr; const std::string &s = v.get_ref<const std::string &>(); double x = std::strtod(s.c_str(), &e); if(e && e != s.c_str() && *e == 0) return x; }
    return d;
}
inline const json &jat(const json &o, const std::string &k) {
    static const json none;
    if(!o.is_object()) return none;
    auto it = o.find(k);
    return it == o.end() ? none : *it;
}
inline std::string jstr(const json &o, const std::string &k) { const json &v = jat(o, k); return v.is_string() ? v.get<std::string>() : ""; }
inline double clamp100(double x) { return std::isnan(x) ? 50.0 : std::max(0.0, std::min(100.0, x)); }
inline double r1(double x) { return std::isnan(x) ? x : std::round(x * 10) / 10; }

// ---- CSV (the archived lists) ----
inline std::vector<std::string> csv_line(const std::string &line, size_t &pos, const std::string &all) {
    (void)line;
    std::vector<std::string> out;
    std::string cur;
    bool q = false;
    for(; pos < all.size(); pos++) {
        char c = all[pos];
        if(q) {
            if(c == '"') { if(pos + 1 < all.size() && all[pos + 1] == '"') { cur += '"'; pos++; } else q = false; }
            else cur += c;
        } else if(c == '"') q = true;
        else if(c == ',') { out.push_back(cur); cur.clear(); }
        else if(c == '\n') { pos++; break; }
        else if(c != '\r') cur += c;
    }
    out.push_back(cur);
    return out;
}

// the rows of a list CSV by ticker
inline std::map<std::string, std::map<std::string, std::string>> read_list(const std::string &path) {
    std::map<std::string, std::map<std::string, std::string>> out;
    std::ifstream f(path, std::ios::binary);
    if(!f) return out;
    std::string all((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    size_t pos = 0;
    auto head = csv_line("", pos, all);
    while(pos < all.size()) {
        auto cells = csv_line("", pos, all);
        if(cells.size() < 2) continue;
        std::map<std::string, std::string> row;
        for(size_t i = 0; i < head.size() && i < cells.size(); i++) row[head[i]] = cells[i];
        auto it = row.find("Ticker");
        if(it != row.end() && !it->second.empty()) out[it->second] = row;
    }
    return out;
}

// The archived list row of a ticker at or before an entry: the newest sip_daytrade_top10*_<day>_<HHMMSS>.csv of that day
// whose stamp is not after the entry time and that holds the ticker
struct ListArchive {
    std::string dir;
    std::map<std::string, std::vector<std::string>> by_day;          // YYYYMMDD -> files, sorted by stamp
    std::map<std::string, std::map<std::string, std::map<std::string, std::string>>> cache;
    explicit ListArchive(const std::string &d) : dir(d) {
        std::error_code ec;
        for(const std::string sub : {"", "history/"}) {               // today's runs, then the history the archive moves them to
            if(!fs::is_directory(dir + "/" + sub, ec)) continue;
            for(auto &e : fs::directory_iterator(dir + "/" + sub, ec)) {
                std::string n = e.path().filename().string();
                if(n.rfind("sip_daytrade_top10_", 0) != 0 || e.path().extension() != ".csv") continue;
                if(n.size() < 19 + 15 + 4) continue;
                std::string stamp = n.substr(n.size() - 4 - 15, 15);       // YYYYMMDD_HHMMSS
                if(stamp[8] != '_') continue;
                by_day[stamp.substr(0, 8)].push_back(sub + n);
            }
        }
        for(auto &kv : by_day)
            std::sort(kv.second.begin(), kv.second.end(), [](const std::string &a, const std::string &b) {
                return a.substr(a.size() - 19) < b.substr(b.size() - 19);
            });
    }
    std::map<std::string, std::string> row(const std::string &day, const std::string &hhmmss, const std::string &ticker) {
        std::string d = day.substr(0, 4) + day.substr(5, 2) + day.substr(8, 2);
        auto it = by_day.find(d);
        if(it == by_day.end()) return {};
        for(auto f = it->second.rbegin(); f != it->second.rend(); ++f) {
            std::string stamp = f->substr(f->size() - 4 - 6, 6);
            if(stamp > hhmmss) continue;
            auto c = cache.find(*f);
            if(c == cache.end()) c = cache.emplace(*f, read_list(dir + "/" + *f)).first;
            auto r = c->second.find(ticker);
            if(r != c->second.end()) return r->second;
        }
        return {};
    }
};

inline double lnum(const std::map<std::string, std::string> &row, const std::string &k) {
    auto it = row.find(k);
    if(it == row.end() || it->second.empty()) return NAN;
    char *e = nullptr;
    double x = std::strtod(it->second.c_str(), &e);
    return (e && *e == 0) ? x : NAN;
}
inline std::string lstr(const std::map<std::string, std::string> &row, const std::string &k) {
    auto it = row.find(k);
    return it == row.end() ? "" : it->second;
}

// ---- one attempt ----
struct Attempt {
    std::string core, day, ticker, time, entry_type, regime = "unknown";
    json levels, mtf, pre_buy, cone, similar, similar_gate;
    double toxicity = NAN;
    std::string toxicity_reasons, exit_kind = "none";
    bool news = false, filled = false, trail = false, gates_ok = true;
    double fill_price = NAN, net = NAN, r = NAN, peak_r = NAN;
    std::map<std::string, std::string> list;
    json scores = json::object(), parts = json::object();
};

// ---- the scores ----
inline void score(Attempt &a) {
    // technical: the pre-buy components (each -1..1) and the grid, then the list's momentum / setup / volume parts
    json tp = json::object();
    double sum = 0; int n = 0;
    const json &comp = jat(a.pre_buy, "components");
    if(comp.is_object())
        for(auto it = comp.begin(); it != comp.end(); ++it)
            if(it->is_number()) { double v = it->get<double>(); tp[it.key()] = r1(50 + 50 * std::max(-1.0, std::min(1.0, v))); sum += tp[it.key()].get<double>(); n++; }
    for(const char *tf : {"1m", "5m", "15m", "4h", "D"}) {
        const json &g = jat(a.mtf, tf);
        double s = dnum(jat(g, "s")), nn = dnum(jat(g, "n"));
        if(!std::isnan(s) && nn > 0 && !tp.contains(std::string("grid_") + tf)) { tp[std::string("mtf_") + tf] = r1(100 * s / nn); sum += 100 * s / nn; n++; }
    }
    struct LP { const char *k; double mx; };
    for(const LP &p : {LP{"DT_Momentum", 15}, LP{"DT_Setup", 10}, LP{"DT_Volume", 15}, LP{"DT_Move", 25}}) {
        double v = lnum(a.list, p.k);
        if(!std::isnan(v)) { tp[p.k] = r1(100 * v / p.mx); sum += clamp100(100 * v / p.mx); n++; }
    }
    double rsi = lnum(a.list, "RSI_14");
    if(!std::isnan(rsi)) { double s = rsi >= 80 ? 30 : rsi >= 70 ? 55 : rsi >= 45 ? 75 : rsi >= 30 ? 55 : 40; tp["RSI_14"] = s; sum += s; n++; }
    double rvol = lnum(a.list, "RVOL");
    if(!std::isnan(rvol)) { double s = clamp100(20 * rvol); tp["RVOL"] = r1(s); sum += s; n++; }
    a.parts["technical"] = tp;
    a.scores["technical"] = n ? r1(sum / n) : 50.0;

    // fundamentals
    json fp = json::object();
    double tox = !std::isnan(a.toxicity) ? a.toxicity : lnum(a.list, "Toxicity");
    double f = 50; int fn = 0; double fsum = 0;
    if(!std::isnan(tox)) { fp["toxicity"] = r1(100 - tox); fsum += 100 - tox; fn++; }
    double cap = lnum(a.list, "Market_Cap");
    if(!std::isnan(cap)) { double s = cap >= 2e9 ? 85 : cap >= 300e6 ? 70 : cap >= 50e6 ? 50 : 25; fp["market_cap"] = s; fsum += s; fn++; }
    double flt = lnum(a.list, "Float_Shares");
    if(!std::isnan(flt)) { double s = flt < 5e6 ? 40 : flt < 20e6 ? 65 : flt < 500e6 ? 70 : 60; fp["float"] = s; fsum += s; fn++; }
    double sf = lnum(a.list, "Short_Percent_Of_Float");
    if(!std::isnan(sf)) { double s = sf >= 0.3 ? 40 : sf >= 0.15 ? 60 : 55; fp["short_float"] = s; fsum += s; fn++; }
    if(fn) f = fsum / fn;
    if(!a.toxicity_reasons.empty()) fp["toxicity_reasons"] = a.toxicity_reasons;
    a.parts["fundamentals"] = fp;
    a.scores["fundamentals"] = r1(f);

    // news
    json np = json::object();
    double cat = lnum(a.list, "DT_Catalyst");
    double ns = 50;
    if(!std::isnan(cat)) { ns = clamp100(100 * cat / 15); np["DT_Catalyst"] = r1(ns); }
    if(a.news) { ns = std::max(ns, 85.0); np["news_book"] = 85; }
    a.parts["news"] = np;
    a.scores["news"] = r1(ns);

    // cone
    double p = dnum(jat(a.cone, "p_t1_first"));
    a.parts["cone"] = {{"decision", jat(a.cone, "decision")}, {"p_t1_first", std::isnan(p) ? json() : json(p)}};
    a.scores["cone"] = std::isnan(p) ? 50.0 : r1(100 * p);

    // learned: "similar setups: W/N won (..)" else the log line's key "k|tw/tn|ow/on|labels"
    double ls = 50;
    std::string why = jstr(a.similar_gate, "reason");
    size_t sl = why.find('/');
    if(sl != std::string::npos) {
        size_t b = why.rfind(' ', sl);
        double w = std::atof(why.substr(b + 1, sl - b - 1).c_str()), nn = std::atof(why.c_str() + sl + 1);
        if(nn > 0) ls = 100 * w / nn;
    } else {
        std::string key = jstr(a.similar, "key");
        double w = 0, nn = 0;
        size_t p1 = key.find('|');
        for(int k = 0; k < 2 && p1 != std::string::npos; k++) {
            size_t p2 = key.find('|', p1 + 1);
            std::string part = key.substr(p1 + 1, p2 == std::string::npos ? std::string::npos : p2 - p1 - 1);
            size_t s = part.find('/');
            if(s != std::string::npos) { w += std::atof(part.substr(0, s).c_str()); nn += std::atof(part.c_str() + s + 1); }
            p1 = p2;
        }
        if(nn > 0) ls = 100 * w / nn;
    }
    a.parts["learned"] = {{"gate", jat(a.similar_gate, "action")}, {"reason", why.empty() ? jat(a.similar, "reason") : json(why)}};
    a.scores["learned"] = r1(ls);

    // instinct: the plan's own conviction
    double dts = lnum(a.list, "Day_Trade_Score");
    a.parts["instinct"] = {{"day_trade_score", std::isnan(dts) ? json() : json(dts)}, {"entry_type", a.entry_type},
                           {"entry_state", lstr(a.list, "Entry_State")}, {"reasons", lstr(a.list, "Reasons")}};
    a.scores["instinct"] = std::isnan(dts) ? 50.0 : r1(clamp100(dts));

    // intuition: what the market looked like
    double is = a.regime == "bull" ? 75 : a.regime == "pullback" ? 60 : a.regime == "correction" ? 40 : a.regime == "bear" ? 25 : 50;
    bool dbear = jat(a.mtf, "daily_bearish").is_boolean() && jat(a.mtf, "daily_bearish").get<bool>();
    if(dbear) is -= 15;
    double turn = dnum(jat(a.mtf, "turnover_pct_float"));
    if(!std::isnan(turn) && turn >= 50) is += 10;
    a.parts["intuition"] = {{"market_state", a.regime}, {"daily_bearish", dbear}, {"turnover_pct_float", std::isnan(turn) ? json() : json(turn)}};
    a.scores["intuition"] = r1(clamp100(is));

    // discipline: the methods followed (six checks, 100 / 6 points each)
    double buy = dnum(jat(a.levels, "Buy_Start")), stop = dnum(jat(a.levels, "Stop_Exit"));
    bool has_stop = !std::isnan(stop) && !std::isnan(buy) && stop < buy;
    bool at_level = !a.filled || std::isnan(buy) || std::isnan(a.fill_price) || a.fill_price <= buy * 1.005;   // no chase
    bool rule_exit = a.exit_kind == "stop" || a.exit_kind == "target" || a.exit_kind == "trail" || a.exit_kind == "none";
    bool kept_gain = !(!std::isnan(a.peak_r) && a.peak_r >= 1.0 && !std::isnan(a.net) && a.net < 0);         // +1R never became a loss
    bool loss_in_plan = std::isnan(a.r) || a.r >= -1.5;                                                        // the stop held the loss
    bool rr_ok = true;
    double t1 = dnum(jat(a.levels, "Sell_Target_1"));
    if(has_stop && !std::isnan(t1)) rr_ok = (t1 - buy) / (buy - stop) >= 1.0;                                // aimed for at least 1R
    int ok = (int)has_stop + (int)at_level + (int)a.gates_ok + (int)rule_exit + (int)kept_gain + (int)loss_in_plan;
    (void)rr_ok;
    a.parts["discipline"] = {{"stop_at_entry", has_stop}, {"entry_at_plan_level", at_level}, {"gates_passed", a.gates_ok}, {"exit", a.exit_kind},
                             {"kept_1r_gain", kept_gain}, {"loss_within_1_5r", loss_in_plan},
                             {"peak_r", std::isnan(a.peak_r) ? json() : json(r1(a.peak_r))}};
    a.scores["discipline"] = r1(100.0 * ok / 6);
}

// The attempts of one ledger day (the long book): entry_levels lines, with the cone / similar / news lines before them,
// the fills and the exit kind
inline std::vector<Attempt> attempts_of(const std::string &path, const std::string &core, const std::string &day, const std::string &regime) {
    std::vector<Attempt> out;
    std::ifstream f(path);
    if(!f) return out;
    std::map<std::string, json> cone, sim, simg, orders;
    std::map<std::string, size_t> idx;                     // ticker -> its attempt (the first of the day)
    std::set<std::string> news;
    std::string line;
    while(std::getline(f, line)) {
        if(line.empty()) continue;
        json r;
        try { r = json::parse(line); } catch(...) { continue; }
        std::string ev = jstr(r, "event"), tk = jstr(r, "ticker");
        if(ev == "cone") cone[tk] = r;
        else if(ev == "similar") sim[tk] = r;
        else if(ev == "similar_gate") simg[tk] = r;
        else if(ev == "news_entry") news.insert(tk);
        else if(ev == "entry_levels" && !idx.count(tk)) {
            Attempt a;
            a.core = core; a.day = day; a.ticker = tk; a.time = jstr(r, "time"); a.entry_type = jstr(r, "entry_type"); a.regime = regime;
            a.levels = jat(r, "levels"); a.mtf = jat(r, "mtf"); a.pre_buy = jat(r, "pre_buy");
            a.toxicity = dnum(jat(r, "toxicity")); a.toxicity_reasons = jstr(r, "toxicity_reasons");
            a.cone = cone.count(tk) ? cone[tk] : json(); a.similar = sim.count(tk) ? sim[tk] : json(); a.similar_gate = simg.count(tk) ? simg[tk] : json();
            a.news = news.count(tk) > 0;
            std::string cd = jstr(a.cone, "decision"), sg = jstr(a.similar_gate, "action");
            a.gates_ok = cd != "skip" && sg != "skip";
            idx[tk] = out.size();
            out.push_back(a);
        } else if(ev == "placed") {
            json o = jat(r, "intent");
            o["filled_qty"] = 0.0;
            orders[jstr(o, "client_order_id")] = o;
        } else if(ev == "exit_trail" && idx.count(tk)) {
            Attempt &a = out[idx[tk]];
            a.trail = true;
            double pk = dnum(jat(r, "peak")), avg = dnum(jat(r, "avg_cost")), rk = dnum(jat(r, "risk"));
            if(!std::isnan(pk) && !std::isnan(avg) && rk > 0) a.peak_r = std::isnan(a.peak_r) ? (pk - avg) / rk : std::max(a.peak_r, (pk - avg) / rk);
        }
        else if(ev == "status") {
            auto it = orders.find(jstr(r, "client_order_id"));
            if(it == orders.end()) continue;
            json &o = it->second;
            double q = dnum(jat(r, "filled_qty"), 0), prev = dnum(jat(o, "filled_qty"), 0);
            double pr = dnum(jat(r, "filled_price"));
            std::string t2 = jstr(o, "ticker");
            if(q > prev && !std::isnan(pr) && idx.count(t2)) {
                Attempt &a = out[idx[t2]];
                std::string side = jstr(o, "side"), leg = jstr(o, "leg"), type = jstr(o, "order_type");
                if(side == "BUY" && jstr(o, "purpose") == "entry") { if(!a.filled) a.fill_price = pr; a.filled = true; }
                else if(side == "SELL") {
                    std::string k = type == "STOP_LOSS" || leg.find('s') == leg.size() - 1 ? "stop"
                                  : jstr(o, "purpose") == "flatten" || leg == "fl" ? "flatten"
                                  : leg.find('t') != std::string::npos ? "target" : "other";
                    if(a.trail && (k == "stop" || k == "other")) k = "trail";
                    a.exit_kind = k;
                }
            }
            o["filled_qty"] = q;
        }
    }
    for(auto &a : out) score(a);
    return out;
}

}  // namespace drivers

#endif
