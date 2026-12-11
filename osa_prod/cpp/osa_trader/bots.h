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

// bots.h: the bot toolkit's shadow book (SHADOW ONLY: ledger lines, never an order): resting buys at the far end of
// the typical sweep under each mapped level (level_map.json), their fills, the VWAP / stop / time / flatten exits,
// the 'trapped' tag of a stopped trade whose VWAP exit came later, the group low / high syncs and the regime tag.
//
// The C++ production version of python/osa_sip/osa_sip/bots/shadow.py (Params, Engine, minutes, off_round, px),
// live.py (clock, expiry, Running, group_sync, regime) and levels.py (read_map, map_path, et_rows, is_round,
// DEFAULT_SWEEP) - the Python files stay the development versions and the reference; tests:
// python/osa_sip/tests/test_trader_bots_cpp.py.

#ifndef OSA_TRADER_BOTS_H
#define OSA_TRADER_BOTS_H

#include <filesystem>
#include <map>
#include <optional>

#include "htf.h"
#include "pandas_lite.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace bots {

namespace fs = std::filesystem;

inline const char *EVENT = "bot_shadow", *SYNC_EVENT = "bot_group_sync";
inline const int OPEN_MIN = 570, CLOSE_MIN = 960;

inline double px(double x) { return std::fabs(x) < 1 ? py_round(x, 4) : py_round(x, 2); }
inline int hhmm(const std::string &s) { size_t c = s.find(':'); return std::stoi(s.substr(0, c)) * 60 + std::stoi(s.substr(c + 1)); }
inline std::string iso(double t) { return secs_iso(t); }          // naive ET seconds -> isoformat (whole seconds)
inline int minute_of(double t) { double s = t - std::floor(t / 86400.0) * 86400.0; return int(std::floor(s / 60.0)); }
inline double sod(double t) { return t - std::floor(t / 86400.0) * 86400.0; }

inline bool is_round(double price, double tol = 0.05) {
    double frac = std::fmod(price * 2, 1.0);
    if(frac < 0) frac += 1.0;
    frac /= 2;
    return frac <= tol + 1e-9 || 0.5 - frac <= tol + 1e-9;
}
inline double off_round(double stop) { return is_round(stop, 0.05) ? px(std::nearbyint(stop * 2) / 2 - 0.08) : px(stop); }

// ---------------------------------------------------------------- live.py
inline J expiry(long long day) {
    int y, m, d;
    civil_from_days(day, y, m, d);
    if(weekday_of(day) != 4) return J();
    if(15 <= d && d <= 21) return (m == 3 || m == 6 || m == 9 || m == 12) ? J("quarterly") : J("monthly");
    return J("weekly");
}

inline J clock(double now) {
    int m = minute_of(now);
    std::string window = m < 570 ? "premarket" : m < 585 ? "open_drive" : m < 720 ? "morning" : m < 780 ? "lunch" : m < 900 ? "afternoon" :
                         m < 950 ? "power_hour" : m < 960 ? "rebalance" : "after";
    static const std::vector<std::pair<const char *, int>> FLOW = {{"open", 570}, {"ten", 600}, {"noon", 720}, {"two", 840}, {"rebalance_3x", 950}, {"close", 960}};
    std::optional<std::pair<std::string, int>> near, nxt;
    for(auto &f : FLOW) {
        int d = m - f.second;
        if(std::abs(d) <= 5 && (!near || std::abs(d) < std::abs(near->second))) near = std::make_pair(std::string(f.first), d);
        if(d < 0 && !nxt) nxt = std::make_pair(std::string(f.first), -d);
    }
    return J{{"window", window}, {"near", near ? J(near->first) : J()}, {"near_min", near ? J(near->second) : J()}, {"next", nxt ? J(nxt->first) : J()},
             {"min_to_next", nxt ? J(nxt->second) : J()}, {"expiry", expiry((long long)std::floor(now / 86400.0))}};
}

struct Row { double ts, o, h, l, c, v; Opt vw; };

struct Running {
    Opt prior_close;
    double pv = 0, v = 0;
    Opt high, low, last, first;
    std::optional<double> high_at, low_at;
    long long bars = 0;
    Opt vwap() const { return v > 0 ? Opt(pv / v) : last; }
    void feed(const Row &r) {
        int m = minute_of(r.ts);
        if(!(OPEN_MIN <= m && m < CLOSE_MIN)) return;
        double tp = (r.vw && *r.vw) ? *r.vw : (r.h + r.l + r.c) / 3;
        pv += tp * r.v;
        v += r.v;
        if(!high || r.h > *high) { high = r.h; high_at = r.ts; }
        if(!low || r.l < *low) { low = r.l; low_at = r.ts; }
        if(!first) first = r.o;
        last = r.c;
        bars++;
    }
    Opt change() const {
        Opt base = prior_close && *prior_close ? prior_close : first;
        if(base && *base && last && *last) return *last / *base - 1;
        return Opt();
    }
};

inline J group_sync(const std::vector<std::pair<std::string, Running>> &run, const std::set<std::string> &inverse, double now, long long min_names,
                    long long window_min, long long skip_open_min) {
    J out = J::array();
    if(sod(now) < (OPEN_MIN + skip_open_min) * 60.0) return out;
    double since = now - window_min * 60.0;
    for(const char *side : {"low", "high"}) {
        std::vector<std::string> names;
        for(auto &kv : run) {
            bool flip = inverse.count(kv.first);
            const Running &r = kv.second;
            std::optional<double> at = std::string(side) == "low" ? (flip ? r.high_at : r.low_at) : (flip ? r.low_at : r.high_at);
            if(at && *at >= since && r.bars > skip_open_min) names.push_back(kv.first);
        }
        if((long long)names.size() >= min_names) {
            std::sort(names.begin(), names.end());
            J nj = J::array();
            for(auto &n : names) nj.push_back(n);
            out.push_back(J{{"side", side}, {"names", nj}, {"n", (long long)names.size()}});
        }
    }
    return out;
}

inline J regime(const Running *spy, const std::vector<std::pair<std::string, Running>> &run, const std::set<std::string> &inverse, double crash_spy = 1.5,
                double crash_group = 4.0) {
    J out = J{{"spy_vs_vwap", nullptr}, {"spy_vwap_pct", nullptr}, {"spy_day_pct", nullptr}, {"breadth", nullptr}, {"group_day_pct", nullptr},
              {"crash_day", false}, {"regime", "unknown"}};
    if(spy && spy->last && *spy->last && spy->vwap() && *spy->vwap()) {
        out["spy_vwap_pct"] = py_round((*spy->last / *spy->vwap() - 1) * 100, 2);
        out["spy_vs_vwap"] = *spy->last >= *spy->vwap() ? "above" : "below";
        Opt ch = spy->change();
        out["spy_day_pct"] = ch ? J(py_round(*ch * 100, 2)) : J();
    }
    std::vector<bool> over;
    std::vector<double> changes;
    for(auto &kv : run) {
        const Running &r = kv.second;
        if(!r.last || !*r.last || !r.vwap() || !*r.vwap()) continue;
        bool flip = inverse.count(kv.first);
        bool above = *r.last >= *r.vwap();
        over.push_back(above != flip);
        Opt ch = r.change();
        if(ch) changes.push_back(flip ? -*ch : *ch);
    }
    if(!over.empty()) {
        long long s = 0;
        for(bool b : over) s += b;
        out["breadth"] = py_round(double(s) / double(over.size()), 2);
    }
    if(!changes.empty()) {
        std::sort(changes.begin(), changes.end());
        out["group_day_pct"] = py_round(changes[changes.size() / 2] * 100, 2);
    }
    bool crash = (!out["spy_day_pct"].is_null() && out["spy_day_pct"].get<double>() <= -crash_spy) ||
                 (!out["group_day_pct"].is_null() && out["group_day_pct"].get<double>() <= -crash_group);
    out["crash_day"] = crash;
    double br = out["breadth"].is_null() ? 0.0 : out["breadth"].get<double>();
    if(crash) out["regime"] = "crash";
    else if(out["spy_vs_vwap"] == J("below") && br < 0.4) out["regime"] = "risk_off";
    else if(out["spy_vs_vwap"] == J("above") && br > 0.6) out["regime"] = "risk_on";
    else if(!out["spy_vs_vwap"].is_null()) out["regime"] = "mixed";
    return out;
}

// ---------------------------------------------------------------- levels.py
inline std::string map_path(const std::string &root) { return (fs::path(root) / "var" / "osa_sip_run_cpp" / "level_map.json").string(); }
inline J read_map(const std::string &root, const std::string &day = "") {
    J doc;
    try { doc = pyjson::read_json(map_path(root)); } catch(const std::exception &) { return J(); }
    if(!day.empty() && get(doc, "day") != J(day)) return J();
    return doc;
}

// et_rows: Alpaca bar dicts -> rows on naive ET seconds, sorted, unique (a later duplicate wins)
inline std::vector<Row> et_rows(const J &bars) {
    std::map<double, Row> out;
    if(bars.is_array())
        for(const auto &b : bars) {
            try {
                std::string t = py_str(b.at("t"));
                if(!t.empty() && t.back() == 'Z') t = t.substr(0, t.size() - 1) + "+00:00";
                double utc = htf::utc_secs(t);
                double ts = std::floor(entry_discipline::utc_to_et(utc) * 1e6 + 0.5) / 1e6;
                auto f = [&](const char *k) { return reg::to_float(b.at(k), "float"); };
                Row r{ts, f("o"), f("h"), f("l"), f("c"), py_truthy(get(b, "v")) ? reg::to_float(b.at("v"), "v") : 0.0, Opt()};
                double vw = py_truthy(get(b, "vw")) ? reg::to_float(b.at("vw"), "vw") : 0.0;
                if(vw) r.vw = vw;
                out[ts] = r;
            } catch(const std::exception &) { continue; }
        }
    std::vector<Row> v;
    for(auto &kv : out) v.push_back(kv.second);
    return v;
}

// ---------------------------------------------------------------- shadow.py
struct Params {
    double size_usd = 2000.0, exit_vwap_cents = 20.0, stop_buffer = 0.03, stop_mult = 1.0, min_overshoot = 0.02, min_rr = 1.0, reach_atr5 = 6.0,
           min_gap_atr5 = 0.5, merge_atr5 = 0.1;
    std::string first_rest = "09:35", last_fill = "15:30", flatten = "15:55";
    long long time_stop_min = 90, max_rests_per_level = 2, max_fills_per_ticker = 3, sync_min_names = 3, sync_window_min = 3, sync_skip_open_min = 5;
    static Params from_settings(const J &s) {
        Params p;
        auto fl = [&](const char *k, double &d) { const J &v = get(s, (std::string("bot_") + k).c_str()); if(!v.is_null()) d = reg::to_float(v, "float"); };
        auto in = [&](const char *k, long long &d) {
            const J &v = get(s, (std::string("bot_") + k).c_str());
            if(v.is_null()) return;
            if(v.is_string()) { d = std::stoll(strip(v.get<std::string>())); return; }
            d = (long long)(v.is_number_float() ? std::trunc(v.get<double>()) : v.get<double>());
        };
        auto st = [&](const char *k, std::string &d) { const J &v = get(s, (std::string("bot_") + k).c_str()); if(!v.is_null()) d = py_str(v); };
        fl("size_usd", p.size_usd); fl("exit_vwap_cents", p.exit_vwap_cents); fl("stop_buffer", p.stop_buffer); fl("stop_mult", p.stop_mult);
        fl("min_overshoot", p.min_overshoot); fl("min_rr", p.min_rr); fl("reach_atr5", p.reach_atr5); fl("min_gap_atr5", p.min_gap_atr5);
        fl("merge_atr5", p.merge_atr5);
        st("first_rest", p.first_rest); st("last_fill", p.last_fill); st("flatten", p.flatten);
        in("time_stop_min", p.time_stop_min); in("max_rests_per_level", p.max_rests_per_level); in("max_fills_per_ticker", p.max_fills_per_ticker);
        in("sync_min_names", p.sync_min_names); in("sync_window_min", p.sync_window_min); in("sync_skip_open_min", p.sync_skip_open_min);
        return p;
    }
};

inline const J &DEFAULT_SWEEP() {
    static const J d = J{{"n", 0}, {"median_usd", 0.25}, {"p75_usd", 0.62}, {"median_atr", 0.055}, {"p75_atr", 0.15}, {"source", "study 11/02-11/05 (default)"}};
    return d;
}

class Engine {
public:
    J map;
    Params p;
    std::string spy;
    J tk;
    std::set<std::string> inverse;
    J sweeps;
    std::vector<std::pair<std::string, Running>> run;
    Running spy_run;
    std::map<std::string, std::pair<double, double>> pm;
    std::map<std::string, J> levels;
    std::vector<std::pair<std::string, J>> orders;           // "ticker|key" -> resting order, in insertion order
    std::map<std::string, long long> rests, fills;
    std::set<std::string> done;
    std::map<std::string, J> pos;
    J watch = J::array();
    J reg = J{{"regime", "unknown"}};
    std::map<std::string, double> last_sync;

    Engine(const J &level_map, const Params &params, const std::string &spy_ = "SPY") : map(py_truthy(level_map) ? level_map : J::object()), p(params), spy(spy_) {
        tk = py_truthy(get(map, "tickers")) ? map.at("tickers") : J::object();
        if(py_truthy(get(map, "inverse"))) for(const auto &x : map.at("inverse")) inverse.insert(py_str(x));
        sweeps = py_truthy(get(map, "sweeps")) ? map.at("sweeps") : J::object();
        for(auto it = tk.begin(); it != tk.end(); ++it) { Running r; r.prior_close = num(get(it.value(), "pdc")); run.push_back({it.key(), r}); }
        spy_run.prior_close = num(get(get(map, "spy"), "pdc"));
    }
    Running &run_of(const std::string &t) { for(auto &kv : run) if(kv.first == t) return kv.second; throw RuleError("KeyError " + t); }

    std::pair<double, double> sweep(const std::string &typ, Opt atr_d) {
        J s = py_truthy(get(sweeps, typ)) ? sweeps.at(typ) : py_truthy(get(sweeps, "all")) ? sweeps.at("all") : DEFAULT_SWEEP();
        if(atr_d && *atr_d && !get(s, "median_atr").is_null() && !get(s, "p75_atr").is_null())
            return {fnum(s.at("median_atr"), "m") * *atr_d, fnum(s.at("p75_atr"), "p") * *atr_d};
        return {py_truthy(get(s, "median_usd")) ? reg::to_float(s.at("median_usd"), "f") : 0.25, py_truthy(get(s, "p75_usd")) ? reg::to_float(s.at("p75_usd"), "f") : 0.62};
    }

    J build_levels(const std::string &t) {
        static const std::vector<std::string> ORDER = {"pdl", "pml", "put_oi", "pdc", "round", "pdh", "pmh", "call_oi"};
        const J &e = tk.at(t);
        J raw = J::array();
        if(py_truthy(get(e, "levels"))) for(const auto &x : e.at("levels")) raw.push_back(x);
        std::set<std::string> have;
        for(auto &x : raw) have.insert(py_str(x.at("type")));
        if(pm.count(t)) {
            if(!have.count("pmh")) raw.push_back(J{{"type", "pmh"}, {"price", py_round(pm[t].first, 2)}});
            if(!have.count("pml")) raw.push_back(J{{"type", "pml"}, {"price", py_round(pm[t].second, 2)}});
        }
        double a5 = py_truthy(get(e, "atr5")) ? fnum(e.at("atr5"), "a5") : 0.0;
        std::vector<J> rv(raw.begin(), raw.end());
        std::stable_sort(rv.begin(), rv.end(), [](const J &a, const J &b) { return -fnum(a.at("price"), "p") < -fnum(b.at("price"), "p"); });
        std::vector<std::pair<double, std::vector<std::string>>> merged;
        for(auto &x : rv) {
            double price = fnum(x.at("price"), "p");
            if(!merged.empty() && merged.back().first - price <= p.merge_atr5 * a5) { merged.back().second.push_back(py_str(x.at("type"))); continue; }
            merged.push_back({price, {py_str(x.at("type"))}});
        }
        J out = J::array();
        Opt atr_d = num(get(e, "atr_d"));
        for(auto &m : merged) {
            std::set<std::string> uniq(m.second.begin(), m.second.end());
            std::vector<std::string> types(uniq.begin(), uniq.end());
            auto rank = [&](const std::string &k) { auto it = std::find(ORDER.begin(), ORDER.end(), k); return it == ORDER.end() ? 99 : int(it - ORDER.begin()); };
            std::stable_sort(types.begin(), types.end(), [&](const std::string &a, const std::string &b) { return rank(a) < rank(b); });
            double mx_a = -1e300, mx_b = -1e300;
            for(auto &k : types) { auto sw = sweep(k, atr_d); mx_a = std::max(mx_a, sw.first); mx_b = std::max(mx_b, sw.second); }
            double over = std::max(p.min_overshoot, mx_a), deep = mx_b * p.stop_mult, L = m.first;
            double buy = px(L - over), stop = off_round(L - std::max(deep, over + 0.02) - p.stop_buffer);
            if(stop >= buy - 0.02) stop = off_round(buy - 0.05);
            J tj = J::array();
            for(auto &k : types) tj.push_back(k);
            out.push_back(J{{"key", types[0] + "@" + fmt("%g", L)}, {"types", tj}, {"level", L}, {"buy", buy}, {"stop", stop}, {"overshoot", py_round(over, 3)},
                            {"sweep_p75", py_round(deep, 3)}});
        }
        return out;
    }

    J ctx(double at) {
        J o = J{{"clock", clock(at)}, {"regime", reg}};
        auto it = last_sync.find("low");
        o["group_low_sync_min"] = it == last_sync.end() ? J() : J((long long)std::nearbyint((at - it->second) / 60));
        return o;
    }
    Opt target(const std::string &t, Opt entry = Opt()) {
        Opt v = run_of(t).vwap();
        if(!v) return Opt();
        double tg = px(*v - p.exit_vwap_cents / 100);
        return entry ? Opt(std::max(tg, px(*entry + 0.05))) : Opt(tg);
    }
    bool rr_ok(const J &o, Opt tg) {
        double buy = fnum(o.at("buy"), "b"), stop = fnum(o.at("stop"), "s");
        return tg && *tg - buy >= p.min_rr * (buy - stop);
    }
    // int(size_usd // price): Python's float floor division (2000.0 // 3.2 is 624, floor(2000.0 / 3.2) 625)
    long long shares_for(double price) const { return price > 0 ? (long long)py_floordiv(p.size_usd, price) : 0; }

    void close(const std::string &t, double at, double price, const std::string &why, J &out) {
        J ps = pos.at(t);
        price = px(price);
        double fill = ps.at("fill").get<double>();
        long long sh = ps.at("shares").get<long long>();
        J rec = J{{"stage", "exit"}, {"ticker", t}, {"key", ps.at("key")}, {"types", ps.at("types")}, {"level", ps.at("level")}, {"fill", fill},
                  {"fill_at", iso(ps.at("at").get<double>())}, {"exit", price}, {"why", why}, {"at", iso(at)}, {"shares", sh},
                  {"pnl", py_round(double(sh) * (price - fill), 2)}, {"pct", py_round((price / fill - 1) * 100, 2)},
                  {"hold_min", (long long)std::nearbyint((at - ps.at("at").get<double>()) / 60)}, {"mae", px(fill - ps.at("low").get<double>())},
                  {"regime_at_fill", ps.at("regime")}};
        J c = ctx(at);
        for(auto it = c.begin(); it != c.end(); ++it) rec[it.key()] = it.value();
        out.push_back(J::array({EVENT, rec}));
        pos.erase(t);
        if(why == "stop") { Opt tg = target(t); watch.push_back(J{{"ticker", t}, {"rec", rec}, {"target", opt_json(tg)}}); }
    }

    // feed_minute: t0 = the bar's start (naive ET seconds); rows in the minute's ticker order
    J feed_minute(double t0, const std::vector<std::pair<std::string, Row>> &rows) {
        J out = J::array();
        int tm = minute_of(t0);
        double tsod = sod(t0);
        if(tsod < OPEN_MIN * 60.0) {
            for(auto &kv : rows) {
                if(!tk.contains(kv.first)) continue;
                auto it = pm.find(kv.first);
                if(it == pm.end()) pm[kv.first] = {kv.second.h, kv.second.l};
                auto &hl = pm[kv.first];
                hl.first = std::max(hl.first, kv.second.h);
                hl.second = std::min(hl.second, kv.second.l);
            }
            return out;
        }
        if(tsod >= CLOSE_MIN * 60.0) return out;
        double end = t0 + 60;
        int first_rest = hhmm(p.first_rest), last_fill = hhmm(p.last_fill), flatten = hhmm(p.flatten);
        double tmin = tsod / 60.0;          // the bar's time of day in minutes (with seconds)
        (void)tm;
        for(auto &kv : rows) {
            const std::string &t = kv.first;
            const Row &r = kv.second;
            if(!tk.contains(t)) continue;
            if(!levels.count(t)) levels[t] = build_levels(t);
            auto pit = pos.find(t);
            if(pit != pos.end()) {
                J &ps = pit->second;
                ps["low"] = std::min(ps.at("low").get<double>(), r.l);
                Opt tg = target(t, ps.at("fill").get<double>());
                double stop = ps.at("stop").get<double>();
                if(r.l <= stop) close(t, end, std::min(stop, r.o), "stop", out);
                else if(tg && r.h >= *tg) close(t, end, std::max(*tg, r.o), "vwap", out);
                else if(end >= ps.at("at").get<double>() + p.time_stop_min * 60.0) close(t, end, r.c, "time", out);
                else if(sod(end) >= flatten * 60.0) close(t, end, r.c, "flatten", out);
            }
            J keep = J::array();
            for(auto &w : watch) {
                if(w.at("ticker") == J(t) && !w.at("target").is_null() && r.h >= w.at("target").get<double>() && tmin < flatten) {
                    J line = J{{"stage", "trapped"}, {"ticker", t}, {"key", w.at("rec").at("key")}, {"types", w.at("rec").at("types")}, {"level", w.at("rec").at("level")},
                               {"stop_at", w.at("rec").at("at")}, {"stop_exit", w.at("rec").at("exit")}, {"target", w.at("target")}, {"at", iso(end)}};
                    J c = ctx(end);
                    for(auto it = c.begin(); it != c.end(); ++it) line[it.key()] = it.value();
                    out.push_back(J::array({EVENT, line}));
                    continue;
                }
                keep.push_back(w);
            }
            watch = keep;
            std::vector<std::string> keys;
            for(auto &o : orders) if(o.first.substr(0, o.first.find('|')) == t) keys.push_back(o.first);
            for(auto &k : keys) {
                auto oit = std::find_if(orders.begin(), orders.end(), [&](const auto &x) { return x.first == k; });
                if(oit == orders.end()) continue;
                J o = oit->second;
                Opt tg = target(t);
                if(tmin >= last_fill) {
                    out.push_back(J::array({EVENT, J{{"stage", "cancel"}, {"ticker", t}, {"key", o.at("key")}, {"why", "time"}, {"at", iso(end)}}}));
                    orders.erase(oit);
                } else if(!rr_ok(o, tg)) {
                    out.push_back(J::array({EVENT, J{{"stage", "cancel"}, {"ticker", t}, {"key", o.at("key")}, {"why", "vwap"}, {"target", opt_json(tg)}, {"at", iso(end)}}}));
                    orders.erase(oit);
                } else if(!pos.count(t) && r.l <= o.at("buy").get<double>() - 0.01) {
                    double fill = px(std::min(o.at("buy").get<double>(), r.o));
                    long long sh = shares_for(fill);
                    orders.erase(oit);
                    done.insert(k);
                    fills[t]++;
                    J ps = J{{"key", o.at("key")}, {"types", o.at("types")}, {"level", o.at("level")}, {"fill", fill}, {"stop", o.at("stop")}, {"shares", sh},
                             {"at", t0}, {"low", r.l}, {"regime", get(reg, "regime")}};
                    pos[t] = ps;
                    J line = J{{"stage", "fill"}, {"ticker", t}, {"key", o.at("key")}, {"types", o.at("types")}, {"level", o.at("level")}, {"buy", o.at("buy")},
                               {"fill", fill}, {"stop", o.at("stop")}, {"target", opt_json(target(t, fill))}, {"shares", sh}, {"at", iso(t0)}, {"rest_at", o.at("at")}};
                    J c = ctx(end);
                    for(auto it = c.begin(); it != c.end(); ++it) line[it.key()] = it.value();
                    out.push_back(J::array({EVENT, line}));
                    if(r.l <= o.at("stop").get<double>()) close(t, end, std::min(o.at("stop").get<double>(), r.o), "stop", out);
                }
            }
            run_of(t).feed(r);
        }
        for(auto &kv : rows) if(kv.first == spy) spy_run.feed(kv.second);
        reg = regime(&spy_run, run, inverse);
        for(const auto &s : group_sync(run, inverse, end, p.sync_min_names, p.sync_window_min, p.sync_skip_open_min)) {
            std::string side = s.at("side").get<std::string>();
            auto it = last_sync.find(side);
            if(it == last_sync.end() || end - it->second > 300) {
                J line = s;
                line["at"] = iso(end);
                line["clock"] = clock(end);
                line["regime"] = reg;
                out.push_back(J::array({SYNC_EVENT, line}));
            }
            last_sync[side] = end;
        }
        double esod = sod(end);
        if(first_rest * 60.0 <= esod && esod < last_fill * 60.0) {
            for(auto &kv : rows) {
                const std::string &t = kv.first;
                if(!tk.contains(t) || pos.count(t) || fills[t] >= p.max_fills_per_ticker) continue;
                double a5 = py_truthy(get(tk.at(t), "atr5")) ? fnum(tk.at(t).at("atr5"), "a5") : 0.0;
                Opt lastp = run_of(t).last;
                Opt tg = target(t);
                for(const auto &lv : levels[t]) {
                    std::string k = t + "|" + py_str(lv.at("key"));
                    bool resting = std::find_if(orders.begin(), orders.end(), [&](const auto &x) { return x.first == k; }) != orders.end();
                    if(resting || done.count(k) || rests[k] >= p.max_rests_per_level) continue;
                    double L = lv.at("level").get<double>(), buy = lv.at("buy").get<double>();
                    if(!lastp) throw RuleError("TypeError: '<' not supported between instances of 'NoneType' and 'float'");
                    if(*lastp < L + p.min_gap_atr5 * a5 || *lastp - buy > p.reach_atr5 * a5) continue;
                    J o = lv;
                    o["at"] = iso(end);
                    if(!rr_ok(o, tg)) continue;
                    orders.push_back({k, o});
                    rests[k]++;
                    J line = J{{"stage", "rest"}, {"ticker", t}};
                    for(const char *x : {"key", "types", "level", "buy", "stop", "overshoot", "sweep_p75"}) line[x] = lv.at(x);
                    line["target"] = opt_json(tg);
                    line["last"] = *lastp;
                    line["shares"] = shares_for(buy);
                    line["atr5"] = a5;
                    line["at"] = iso(end);
                    J c = ctx(end);
                    for(auto it = c.begin(); it != c.end(); ++it) line[it.key()] = it.value();
                    out.push_back(J::array({EVENT, line}));
                }
            }
        }
        return out;
    }
};

// minutes: (minute start, [(ticker, row)]) in time order over per ticker rows, start <= minute < end
inline std::vector<std::pair<double, std::vector<std::pair<std::string, Row>>>> minutes(const std::vector<std::pair<std::string, std::vector<Row>>> &per,
                                                                                        double start, double end) {
    std::map<double, std::vector<std::pair<std::string, Row>>> grid;
    for(auto &kv : per)
        for(auto &r : kv.second)
            if(r.ts >= start && r.ts < end) {
                auto &v = grid[r.ts];
                bool f = false;
                for(auto &x : v) if(x.first == kv.first) { x.second = r; f = true; }
                if(!f) v.push_back({kv.first, r});
            }
    return std::vector<std::pair<double, std::vector<std::pair<std::string, Row>>>>(grid.begin(), grid.end());
}

}  // namespace bots
}  // namespace otr

#endif
