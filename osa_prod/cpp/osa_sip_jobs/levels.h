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

// levels.h: the bot toolkit's nightly level map (osa_public python/osa_sip/osa_sip/bots/levels.py): the obvious levels
// the bots trade around (prior day high / low / close, the pre-market high / low, round numbers, the option walls),
// the daily and 5 minute ATRs and the measured sweep table, per premium name and selected 3x ETF, for the next
// session -> $OSA_DATA/var/osa_sip_run_cpp/level_map.json (json.dump indent=1, sort_keys). Shadow only: the toolkit
// logs, it never trades. The builders are pure (rows in, JSON out); the fetch is in osa_sip_level_map.cpp.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#ifndef OSA_SIP_JOBS_LEVELS_H
#define OSA_SIP_JOBS_LEVELS_H

#include "nh_py.h"

namespace sj {
namespace levels {

using nh::J;
using nh::get;

const char *const LEVEL_TYPES[] = {"pdh", "pdl", "pdc", "pmh", "pml", "round", "call_oi", "put_oi"};
const double ROUND_STEPS[] = {0.5, 1.0, 5.0, 10.0, 25.0, 50.0, 100.0};
const double ROUND_ATR_FACTOR = 0.2, ROUND_SPAN_ATR = 2.0;
const int ATR5_SESSIONS = 2, RECLAIM_BARS = 10, MIN_SWEEPS = 8, OPTIONS_DAYS = 8;
inline J DEFAULT_SWEEP() {
    J d = J::object();
    d["n"] = 0; d["median_usd"] = 0.25; d["p75_usd"] = 0.62; d["median_atr"] = 0.055; d["p75_atr"] = 0.15;
    d["source"] = "study 11/02-11/05 (default)";
    return d;
}

// a 1 minute row: ts = naive US Eastern seconds (wall clock as if UTC)
struct Row { long long ts; double o, h, l, c, v; std::optional<double> vw; };
inline long long day_of(long long ts) { return ts >= 0 ? ts / 86400 : -((-ts + 86399) / 86400); }
inline int min_of(long long ts) { return int((ts - day_of(ts) * 86400) / 60); }
inline long long sod(long long ts) { return ts - day_of(ts) * 86400; }

// levels.et_rows: Alpaca bar dicts -> rows sorted by time, one per time (the last wins)
inline std::vector<Row> et_rows(const J &bars) {
    std::map<long long, Row> out;
    for(auto &b : nh::or_list(bars)) {
        try {
            auto t = nh::parse_iso(nh::repr(b.at("t")));
            if(!t) continue;
            nh::Et e = nh::et(*t);
            long long ts = nh::days_from_civil(e.y, unsigned(e.m), unsigned(e.d)) * 86400 + e.H * 3600 + e.M * 60 + e.S;
            Row r{ts, nh::fnum(b.at("o")), nh::fnum(b.at("h")), nh::fnum(b.at("l")), nh::fnum(b.at("c")),
                  nh::truthy(get(b, "v")) ? nh::fnum(b["v"]) : 0.0, std::nullopt};
            double vw = nh::truthy(get(b, "vw")) ? nh::fnum(b["vw"]) : 0.0;
            if(vw != 0) r.vw = vw;
            out[ts] = r;
        } catch(const std::exception &) { continue; }
    }
    std::vector<Row> v;
    for(auto &kv : out) v.push_back(kv.second);
    return v;
}
inline std::vector<Row> rth(const std::vector<Row> &rows) {
    std::vector<Row> o;
    for(auto &r : rows) { long long s = sod(r.ts); if(s >= 9 * 3600 + 1800 && s < 16 * 3600) o.push_back(r); }
    return o;
}
inline std::vector<Row> pre(const std::vector<Row> &rows) {
    std::vector<Row> o;
    for(auto &r : rows) { long long s = sod(r.ts); if(s >= 4 * 3600 && s < 9 * 3600 + 1800) o.push_back(r); }
    return o;
}
// levels.five: 1 minute rows -> 5 minute rows on the :00/:05 grid
inline std::vector<Row> five(const std::vector<Row> &rows) {
    std::map<long long, Row> out;
    for(auto &r : rows) {
        long long k = r.ts - (r.ts % 60) - (min_of(r.ts) % 5) * 60;
        auto it = out.find(k);
        if(it == out.end()) out[k] = Row{k, r.o, r.h, r.l, r.c, r.v, std::nullopt};
        else {
            Row &b = it->second;
            b.h = std::max(b.h, r.h); b.l = std::min(b.l, r.l); b.c = r.c; b.v = b.v + r.v;
        }
    }
    std::vector<Row> v;
    for(auto &kv : out) v.push_back(kv.second);
    return v;
}
inline double pymax(double a, double b) { return b > a ? b : a; }        // max(a, b): the first unless b is larger
inline double pymin(double a, double b) { return b < a ? b : a; }
inline J atr5(const std::vector<std::vector<Row>> &sessions) {
    std::vector<double> trs;
    for(auto &s : sessions) {
        std::optional<double> prev;
        for(auto &b : five(rth(s))) {
            trs.push_back(!prev ? b.h - b.l : pymax(b.h, *prev) - pymin(b.l, *prev));
            prev = b.c;
        }
    }
    if(trs.empty()) return J();
    return reg::py_round(reg::py_sum(trs) / double(trs.size()), 4);
}
struct Daily { long long date; double o, h, l, c; };
inline J atr_daily(const std::vector<Daily> &daily, int n = 14) {
    if(daily.size() < 2) return J();
    std::vector<double> trs;
    for(size_t i = 1; i < daily.size(); i++) trs.push_back(pymax(daily[i].h, daily[i - 1].c) - pymin(daily[i].l, daily[i - 1].c));
    if(trs.size() > (size_t)n) trs.erase(trs.begin(), trs.end() - n);
    if(trs.empty()) return J();
    return reg::py_round(reg::py_sum(trs) / double(trs.size()), 4);
}
inline double round_step(const J &atr_d, double price) {
    double want = ROUND_ATR_FACTOR * (nh::truthy(atr_d) ? nh::fnum(atr_d) : price * 0.03);
    for(double s : ROUND_STEPS) if(s >= want) return s;
    return ROUND_STEPS[6];
}
inline std::vector<double> rounds(double center, double step, double span) {
    double lo = center - span, hi = center + span;
    long long k = (long long)std::ceil(lo / step);
    std::vector<double> out;
    while(double(k) * step <= hi) {
        if(double(k) * step > 0) out.push_back(reg::py_round(double(k) * step, 2));
        k++;
    }
    return out;
}

// levels.option_walls
inline J option_walls(const J &contracts, const J &price, int top = 3) {
    if(!nh::truthy(contracts)) return J::object();
    bool by_oi = false;
    for(auto &c : contracts) { const J &oi = get(c, "oi"); if(nh::truthy(oi) && nh::fnum(oi) > 0) by_oi = true; }
    std::string by = by_oi ? "oi" : "volume";
    std::vector<std::pair<double, double>> agg[2];      // C, P: (strike, total) in first-seen order
    for(auto &c : contracts) {
        std::string t = nh::repr(get(c, "type"));
        if((t != "C" && t != "P") || !nh::truthy(get(c, "strike"))) continue;
        auto &d = agg[t == "C" ? 0 : 1];
        double k = nh::fnum(c["strike"]);
        const J &v = get(c, by.c_str());
        double add = nh::truthy(v) ? nh::fnum(v) : 0.0;
        bool found = false;
        for(auto &kv : d) if(kv.first == k) { kv.second = kv.second + add; found = true; break; }
        if(!found) d.push_back({k, 0.0 + add});
    }
    J out = J::object();
    out["by"] = by;
    const char *keys[] = {"call_oi", "put_oi"};
    for(int i = 0; i < 2; i++) {
        std::vector<std::pair<double, double>> r;
        for(auto &kv : agg[i]) if(kv.second > 0) r.push_back(kv);
        std::stable_sort(r.begin(), r.end(), [](const auto &a, const auto &b) { return -a.second < -b.second; });
        if(nh::truthy(price)) {
            double p = nh::fnum(price);
            std::vector<std::pair<double, double>> k2;
            for(auto &kv : r) if(std::fabs(kv.first / p - 1) <= 0.25) k2.push_back(kv);
            r = k2;
        }
        J l = J::array();
        for(size_t j = 0; j < r.size() && (int)j < top; j++) l.push_back(J::array({reg::py_round(r[j].first, 2), (long long)r[j].second}));
        out[keys[i]] = l;
    }
    return out;
}

inline std::string date_str(long long ts) { return nh::day_str(day_of(ts)); }
inline double maxh(const std::vector<Row> &v) { double m = v[0].h; for(auto &r : v) m = pymax(m, r.h); return m; }
inline double minl(const std::vector<Row> &v) { double m = v[0].l; for(auto &r : v) m = pymin(m, r.l); return m; }
inline J level(const char *t, double p) { J x = J::object(); x["type"] = t; x["price"] = p; return x; }
inline J sorted_levels(std::vector<J> lv) {
    std::stable_sort(lv.begin(), lv.end(), [](const J &a, const J &b) { return -nh::fnum(a["price"]) < -nh::fnum(b["price"]); });
    return J(lv);
}

// levels.ticker_levels
inline J ticker_levels(const std::vector<Row> &prior, const std::vector<Row> &today_pre, const std::vector<Daily> &daily,
                       const std::vector<std::vector<Row>> &recent, const J &walls) {
    auto p = rth(prior);
    if(p.empty()) return J::object();
    double pdh = maxh(p), pdl = minl(p), pdc = p.back().c;
    J a_d = atr_daily(daily);
    std::vector<std::vector<Row>> rec;
    if(!recent.empty()) rec.assign(recent.end() - std::min<size_t>(ATR5_SESSIONS, recent.size()), recent.end());
    else rec.push_back(prior);
    J a_5 = atr5(rec);
    double step = round_step(a_d, pdc);
    std::vector<J> lv = {level("pdh", reg::py_round(pdh, 2)), level("pdl", reg::py_round(pdl, 2)), level("pdc", reg::py_round(pdc, 2))};
    auto pm = pre(today_pre);
    if(!pm.empty()) { lv.push_back(level("pmh", reg::py_round(maxh(pm), 2))); lv.push_back(level("pml", reg::py_round(minl(pm), 2))); }
    for(double x : rounds(pdc, step, ROUND_SPAN_ATR * (nh::truthy(a_d) ? nh::fnum(a_d) : pdc * 0.03))) lv.push_back(level("round", x));
    for(const char *key : {"call_oi", "put_oi"}) {
        const J &w = get(walls, key);
        if(nh::truthy(w) && w.is_array() && !w.empty()) lv.push_back(level(key, nh::fnum(w[0][0])));
    }
    J out = J::object();
    out["prior_day"] = date_str(p.back().ts);
    out["pdh"] = reg::py_round(pdh, 2); out["pdl"] = reg::py_round(pdl, 2); out["pdc"] = reg::py_round(pdc, 2);
    out["pmh"] = pm.empty() ? J() : J(reg::py_round(maxh(pm), 2));
    out["pml"] = pm.empty() ? J() : J(reg::py_round(minl(pm), 2));
    out["atr_d"] = a_d; out["atr5"] = a_5; out["round_step"] = step;
    out["levels"] = sorted_levels(lv);
    if(nh::truthy(walls)) out["options"] = walls;
    return out;
}

inline std::vector<J> day_levels(const std::vector<Row> &prior, const std::vector<Row> &day, const J &atr_d) {
    auto p = rth(prior), pm = pre(day);
    if(p.empty()) return {};
    double pdc = p.back().c;
    std::vector<std::pair<const char *, double>> out = {{"pdh", maxh(p)}, {"pdl", minl(p)}, {"pdc", pdc}};
    if(!pm.empty()) { out.push_back({"pmh", maxh(pm)}); out.push_back({"pml", minl(pm)}); }
    for(double x : rounds(pdc, round_step(atr_d, pdc), ROUND_SPAN_ATR * (nh::truthy(atr_d) ? nh::fnum(atr_d) : pdc * 0.03))) out.push_back({"round", x});
    std::vector<J> v;
    for(auto &t : out) v.push_back(level(t.first, reg::py_round(t.second, 2)));
    return v;
}

struct Event { std::string type; double level; bool swept; double depth; std::string at; J atr_d, atr5; };
inline std::vector<Event> sweeps_of_day(const std::vector<Row> &day, const std::vector<J> &lvls) {
    auto s = rth(day);
    std::vector<Event> out;
    for(auto &lv : lvls) {
        double L = nh::fnum(lv["price"]);
        for(size_t i = 1; i < s.size(); i++) {
            if(s[i - 1].c > L && s[i].l < L) {
                double low = s[i].l;
                bool swept = s[i].c > L;
                size_t j = i;
                while(!swept && j + 1 < s.size() && j + 1 <= i + RECLAIM_BARS) { j++; low = pymin(low, s[j].l); swept = s[j].c > L; }
                char at[8];
                std::snprintf(at, sizeof at, "%02d:%02d", min_of(s[i].ts) / 60, min_of(s[i].ts) % 60);
                out.push_back({nh::repr(lv["type"]), L, swept, reg::py_round(L - low, 4), at, J(), J()});
                break;
            }
        }
    }
    return out;
}
inline double q(std::vector<double> xs, double p) {
    std::sort(xs.begin(), xs.end());
    if(xs.size() == 1) return xs[0];
    double k = double(xs.size() - 1) * p;
    size_t f = (size_t)std::floor(k);
    return xs[f] + (xs[std::min(f + 1, xs.size() - 1)] - xs[f]) * (k - double(f));
}
inline double median(std::vector<double> xs) {
    std::sort(xs.begin(), xs.end());
    size_t n = xs.size();
    return n % 2 ? xs[n / 2] : (xs[n / 2 - 1] + xs[n / 2]) / 2;
}
inline J sweep_table(const std::vector<Event> &events) {
    J out = J::object();
    std::set<std::string> ts;
    for(auto &e : events) ts.insert(e.type);
    std::vector<std::string> types(ts.begin(), ts.end());
    types.push_back("all");
    for(auto &t : types) {
        std::vector<const Event *> ev, sw;
        for(auto &e : events) if(t == "all" || e.type == t) { ev.push_back(&e); if(e.swept) sw.push_back(&e); }
        J row = J::object();
        row["tests"] = (long)ev.size();
        row["n"] = (long)sw.size();
        row["reclaim_pct"] = ev.empty() ? J() : J(reg::py_round(100.0 * double(sw.size()) / double(ev.size()), 1));
        if((int)sw.size() >= MIN_SWEEPS) {
            std::vector<double> d, da, d5;
            for(auto *e : sw) {
                d.push_back(e->depth);
                if(nh::truthy(e->atr_d)) da.push_back(e->depth / nh::fnum(e->atr_d));
                if(nh::truthy(e->atr5)) d5.push_back(e->depth / nh::fnum(e->atr5));
            }
            row["median_usd"] = reg::py_round(median(d), 3);
            row["p75_usd"] = reg::py_round(q(d, 0.75), 3);
            row["median_atr"] = da.empty() ? J() : J(reg::py_round(median(da), 4));
            row["p75_atr"] = da.empty() ? J() : J(reg::py_round(q(da, 0.75), 4));
            row["median_atr5"] = d5.empty() ? J() : J(reg::py_round(median(d5), 3));
            row["p75_atr5"] = d5.empty() ? J() : J(reg::py_round(q(d5, 0.75), 3));
            row["source"] = "measured";
        } else {
            J ds = DEFAULT_SWEEP();
            for(auto it = ds.begin(); it != ds.end(); ++it) if(it.key() != "n") row[it.key()] = it.value();
        }
        out[t] = row;
    }
    for(const char *t : LEVEL_TYPES)
        if(!out.contains(t)) { J d = DEFAULT_SWEEP(); d["tests"] = 0; d["reclaim_pct"] = J(); out[t] = d; }
    return out;
}

// {ticker: {day number: rows}}, {ticker: daily rows}
using M1 = std::map<std::string, std::map<long long, std::vector<Row>>>;
using DailyMap = std::map<std::string, std::vector<Daily>>;

inline std::vector<Event> measure_sweeps(const M1 &m1, const DailyMap &daily, const std::vector<long long> &days) {
    std::vector<Event> events;
    for(auto &tk : m1) {
        std::vector<long long> sessions;
        for(auto &d : tk.second) if(!rth(d.second).empty()) sessions.push_back(d.first);
        for(long long d : days) {
            auto it = std::find(sessions.begin(), sessions.end(), d);
            if(!tk.second.count(d) || it == sessions.end() || it == sessions.begin()) continue;
            const auto &prior = tk.second.at(*(it - 1));
            std::vector<Daily> dl;
            auto di = daily.find(tk.first);
            if(di != daily.end()) for(auto &r : di->second) if(r.date < d) dl.push_back(r);
            J a_d = atr_daily(dl);
            J a_5 = atr5({prior});
            for(auto e : sweeps_of_day(tk.second.at(d), day_levels(prior, tk.second.at(d), a_d))) {
                e.atr_d = a_d;
                e.atr5 = a_5;
                events.push_back(e);
            }
        }
    }
    return events;
}

// levels.build: the map for session `day`
inline J build(const std::vector<std::string> &tickers, const M1 &m1, const DailyMap &daily, long long day, const J &walls,
               const std::set<std::string> &inverse, int lookback, const std::string &generated) {
    J doc = J::object();
    doc["version"] = 1;
    doc["day"] = nh::day_str(day);
    doc["generated"] = generated;
    doc["tickers"] = J::object();
    J inv = J::array();
    for(auto &s : inverse) inv.push_back(s);
    doc["inverse"] = inv;
    doc["lookback"] = lookback;
    std::set<long long> measured;
    for(auto &tk : tickers) {
        auto mi = m1.find(tk);
        if(mi == m1.end()) continue;
        const auto &per = mi->second;
        std::vector<long long> sessions;
        for(auto &d : per) if(d.first < day && !rth(d.second).empty()) sessions.push_back(d.first);
        if(sessions.empty()) continue;
        std::vector<Daily> dl;
        auto di = daily.find(tk);
        if(di != daily.end()) for(auto &r : di->second) if(r.date < day) dl.push_back(r);
        std::vector<std::vector<Row>> recent;
        for(size_t i = sessions.size() - std::min<size_t>(ATR5_SESSIONS, sessions.size()); i < sessions.size(); i++) recent.push_back(per.at(sessions[i]));
        auto pit = per.find(day);
        J entry = ticker_levels(per.at(sessions.back()), pit == per.end() ? std::vector<Row>() : pit->second, dl, recent, get(walls, tk));
        if(!entry.empty()) {
            entry["inverse"] = inverse.count(tk) > 0;
            doc["tickers"][tk] = entry;
        }
        size_t take = lookback == 0 ? sessions.size() : std::min<size_t>((size_t)std::max(0, lookback), sessions.size());   // [-0:] = all
        for(size_t i = sessions.size() - take; i < sessions.size(); i++) measured.insert(sessions[i]);
    }
    std::vector<long long> md(measured.begin(), measured.end());
    if(lookback != 0 && md.size() > (size_t)std::max(0, lookback)) md.erase(md.begin(), md.end() - std::max(0, lookback));
    M1 before;
    for(auto &tk : tickers) {
        auto mi = m1.find(tk);
        auto &dst = before[tk];
        if(mi != m1.end()) for(auto &d : mi->second) if(d.first < day) dst[d.first] = d.second;
    }
    doc["sweeps"] = sweep_table(measure_sweeps(before, daily, md));
    J sd = J::array();
    for(auto d : md) sd.push_back(nh::day_str(d));
    doc["sweep_days"] = sd;
    return doc;
}

}  // namespace levels
}  // namespace sj

#endif
