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

// cone_gate.h: the forecast cone's entry check. Before an entry the trader reads the pick's cone from the current
// SIP run (sip_forecast_latest.json) and decides: skip, reduce, tighten (Sell 1 lower), none, or no_cone. It may only
// skip an entry, make it smaller or move its Sell 1 lower; cone_mode shadow logs the same decision and changes nothing.
//
// The C++ production version of python/osa_sip/osa_sip/broker/cone_gate.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_cone_gate_cpp.py).

#ifndef OSA_TRADER_CONE_GATE_H
#define OSA_TRADER_CONE_GATE_H

#include <sys/stat.h>

#include <cmath>
#include <filesystem>
#include <regex>

#include "human.h"
#include "news_gate.h"
#include "planner.h"
#include "pyjson.h"
#include "risk.h"
#include "trader_py.h"

namespace otr {
namespace cone_gate {

namespace fs = std::filesystem;

inline const char *SKIP = "skip", *REDUCE = "reduce", *TIGHTEN = "tighten", *NONE = "none", *NO_CONE = "no_cone";
inline const char *SHADOW_BAND = "shadow_band_above_t1";
inline const char *LATEST = "sip_forecast_latest.json";
inline double q80_w() { return (0.8416 - 0.6745) / (1.2816 - 0.6745); }

struct ConeDecision {
    std::string decision, reason;
    double size_factor = 1.0;
    J numbers = J::object();
    std::string stamp;
    Opt new_t1;
    bool band_above_t1 = false;

    std::string action() const {
        if(decision == SKIP || decision == NO_CONE) return decision;
        std::string parts;
        if(decision == REDUCE && size_factor < 1) parts = "reduce";
        if(new_t1) parts += std::string(parts.empty() ? "" : "+") + "tighten";
        if(!parts.empty()) return parts;
        return band_above_t1 ? SHADOW_BAND : NONE;
    }
    J record(const std::string &ticker, const std::string &mode) const {
        J out = J{{"ticker", ticker}, {"decision", decision}, {"action", action()}, {"mode", mode}, {"reason", reason}, {"stamp", stamp}};
        for(auto it = numbers.begin(); it != numbers.end(); ++it) out[it.key()] = it.value();
        out["size_factor"] = size_factor;
        if(new_t1) out["new_t1"] = *new_t1;
        if(band_above_t1) out["band_above_t1"] = true;
        if(mode != "on" && (decision == SKIP || decision == REDUCE || decision == TIGHTEN)) out["effect"] = "none (shadow)";
        return out;
    }
};

// float(v) when finite, else none
inline Opt fin(const J &v) {
    double f;
    if(v.is_number() || v.is_boolean()) f = reg::to_float(v, "v");
    else if(v.is_string()) { if(!reg::py_float_str(v.get<std::string>(), f)) return Opt(); }
    else return Opt();
    return std::isfinite(f) ? Opt(f) : Opt();
}

inline std::string cone_path(const std::string &reports_dir) { return (fs::path(reports_dir) / "forecast" / LATEST).string(); }

// The cone document with its file's mtime as '_mtime'; null when missing or unreadable
inline J read_doc(const std::string &path) {
    J doc;
    try { doc = pyjson::read_json(path); } catch(const pyjson::PyError &) { return J(); }
    if(!doc.is_object()) return J();
    struct stat st;
    if(::stat(path.c_str(), &st) != 0) return J();
    doc["_mtime"] = double(st.st_mtim.tv_sec) + double(st.st_mtim.tv_nsec) * 1e-9;
    return doc;
}

// datetime.strptime(str(stamp)[:15], '%Y%m%d_%H%M%S') as naive seconds; false on a ValueError
inline bool stamp_time(const J &stamp, long long &secs) {
    std::string s = news_gate::cp_slice(py_str(stamp), 0, 15);
    static const std::regex re(R"((\d\d\d\d)(1[0-2]|0[1-9]|[1-9])(3[0-1]|[1-2]\d|0[1-9]|[1-9]| [1-9])_(2[0-3]|[0-1]\d|\d)([0-5]\d|\d)(6[0-1]|[0-5]\d|\d))");
    std::smatch m;
    if(!std::regex_search(s, m, re, std::regex_constants::match_continuous) || size_t(m.length(0)) != s.size()) return false;
    int y = std::stoi(m[1]), mo = std::stoi(m[2]), d = std::stoi(strip(m[3].str())), H = std::stoi(m[4]), M = std::stoi(m[5]),
        S = std::stoi(m[6]);
    static const int dim[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    int maxd = dim[mo - 1] + (mo == 2 && ((y % 4 == 0 && y % 100 != 0) || y % 400 == 0));
    if(d > maxd || S > 59 || y < 1) return false;
    secs = days_from_civil(y, mo, d) * 86400LL + H * 3600 + M * 60 + S;
    return true;
}

inline double naive_secs(const std::string &now) {
    long long us;
    if(!human::from_iso(now, us, false)) throw RuleError("bad now " + now);
    return double(us) / 1e6;
}

inline std::string stale(const J &doc, const std::string &day, const std::string &phase, const std::string &now,
                         Opt plan_mtime, double max_age_min) {
    if(!py_truthy(doc)) return "no cone file";
    const J &d = get(doc, "day");
    if((py_truthy(d) ? py_str(d) : "") != day) return "cone is for " + py_str(d) + ", not " + day;
    const J &p = get(doc, "phase");
    if(!phase.empty() && (py_truthy(p) ? py_str(p) : "") != phase) return "cone is for the " + py_str(p) + " session, not " + phase;
    if(py_truthy(get(doc, "baseline"))) return "baseline cone (no fitted model)";
    long long st;
    if(!stamp_time(doc.contains("stamp") ? doc.at("stamp") : J(""), st)) return "cone without a stamp";
    // (naive - st).total_seconds(): microseconds exact, then / 1e6
    long long nus;
    human::from_iso(now, nus, false);
    double age = double(nus - st * 1000000LL) / 1e6 / 60.0;
    std::string sp = py_str(get(doc, "stamp"));
    if(age < -1) return "cone stamp " + sp + " is after now";
    if(max_age_min > 0 && age > max_age_min) return "cone " + sp + " is " + fmt("%.0f", age) + " min old (over " + fmt_g(max_age_min) + ")";
    const J &mt = get(doc, "_mtime");
    if(plan_mtime && !mt.is_null() && fnum(mt, "_mtime") + 1.0 < *plan_mtime) return "cone " + sp + " is older than the current list";
    return "";
}

inline const J *pick_of(const J &doc, const std::string &ticker) {
    std::string t = pyjson::py_upper(ticker);
    const J &picks = get(doc, "picks");
    if(!py_truthy(picks)) return nullptr;
    if(!picks.is_array()) throw RuleError("TypeError: picks");
    for(const auto &p : picks) {
        if(!p.is_object()) throw RuleError("AttributeError: '" + human::type_name(p) + "' object has no attribute 'get'");
        J tk = p.contains("ticker") ? p.at("ticker") : J("");
        if(pyjson::py_upper(py_str(tk)) == t) return &p;
    }
    return nullptr;
}

// (minutes, node) of the longest uncut horizon at or under want
inline std::pair<J, const J *> horizon(const J &pick, long long want) {
    const J &hz = get(pick, "horizons");
    std::pair<J, const J *> best{J(), nullptr};
    if(!py_truthy(hz)) return best;
    if(!hz.is_object()) throw RuleError("AttributeError: '" + human::type_name(hz) + "' object has no attribute 'items'");
    long long bh = 0;
    for(auto it = hz.begin(); it != hz.end(); ++it) {
        long long h;
        if(!risk::py_int_str(it.key(), h)) continue;
        const J &node = it.value();
        if(!node.is_object()) continue;
        J cut = node.contains("cut") ? node.at("cut") : J(true);
        if(h <= want && !py_truthy(cut) && fin(get(node, "q90"))) {
            if(!best.second || h > bh) { bh = h; best = {J(h), &node}; }
        }
    }
    return best;
}

inline Opt band_top(const J *node, const std::string &band) {
    if(!node || !py_truthy(*node)) return Opt();
    Opt q75 = fin(get(*node, "q75")), q90 = fin(get(*node, "q90"));
    if(band == "q90") return q90;
    if(band == "q75") return q75;
    if(band == "q80" && q75 && q90) return *q75 + q80_w() * (*q90 - *q75);
    return Opt();
}

// The price rounded up to the broker's tick (4 decimals under $1, 2 from $1)
inline double up_tick(double price) {
    double step = price < 1 ? 0.0001 : 0.01;
    return py_round(std::ceil(py_round(price / step, 6)) * step, price < 1 ? 4 : 2);
}

inline std::string sattr(const J &s, const char *k, const char *dflt) { J v = attr_or(s, k, J(dflt)); return v.is_string() ? v.get<std::string>() : py_str(v); }
inline double fattr(const J &s, const char *k, double dflt) { return fnum(attr_or(s, k, J(dflt)), k); }
inline double fattr_or0(const J &s, const char *k, double dflt) { J v = attr_or(s, k, J(dflt)); return py_truthy(v) ? fnum(v, k) : 0.0; }
inline long long iattr_or(const J &s, const char *k, long long dflt) {
    J v = attr_or(s, k, J(dflt));
    if(!py_truthy(v)) return dflt;
    return v.is_number_integer() ? v.get<long long>() : (long long)fnum(v, k);
}

inline std::pair<Opt, J> tighten(const J &pick, double entry, double risk, double t1, const J &s, const J &row) {
    std::string band = sattr(s, "cone_t1_band", "off");
    if(!(band == "q75" || band == "q80" || band == "q90")) return {Opt(), J::object()};
    const J &ep = get(row, "Exit_Plan");
    if((py_truthy(ep) ? py_str(ep) : "") == "runner") return {Opt(), J::object()};
    auto hn = horizon(pick, iattr_or(s, "cone_t1_horizon_min", 30));
    Opt top = band_top(hn.second, band);
    J nums = J{{"t1_band", band}, {"t1_band_horizon", hn.first}, {"t1_band_top", top ? J(py_round(*top, 4)) : J()}};
    if(!top || *top >= t1) return {Opt(), nums};
    double floor = entry + std::max(0.0, fattr_or0(s, "cone_t1_min_r", 0.25)) * risk;
    double nw = up_tick(floor > *top ? floor : *top);
    if(!(entry < nw && nw < t1)) return {Opt(), nums};
    nums["t1_floor"] = py_round(floor, 4);
    return {nw, nums};
}

inline bool close(Opt a, Opt b, double tol) { return a && b && *b > 0 && std::fabs(*a - *b) / *b * 100.0 <= tol; }

// The cone's decision for one entry (pure: reads nothing, changes nothing). entry: the buy price (or null)
inline ConeDecision decide(const J &doc, const std::string &ticker, const J &row, const J &entry_in, const J &s,
                           const std::string &now, const std::string &day, const std::string &phase, Opt plan_mtime = Opt()) {
    std::string mode = sattr(s, "cone_mode", "off");
    if(mode != "shadow" && mode != "on") return ConeDecision{NO_CONE, "cone_mode off"};
    J ma = attr_or(s, "cone_max_age_min", J(15));
    std::string why = stale(doc, day, phase, now, plan_mtime, py_truthy(ma) ? fnum(ma, "cone_max_age_min") : 0.0);
    if(!why.empty()) {
        ConeDecision d{NO_CONE, why};
        J st = py_truthy(doc) ? (doc.contains("stamp") ? doc.at("stamp") : J("")) : J("");
        d.stamp = py_str(st);
        return d;
    }
    std::string stamp = py_str(doc.contains("stamp") ? doc.at("stamp") : J(""));
    const J *pk = pick_of(doc, ticker);
    if(!pk) { ConeDecision d{NO_CONE, "pick not in the cone"}; d.stamp = stamp; return d; }
    const J &pick = *pk;
    if(py_truthy(get(pick, "baseline"))) { ConeDecision d{NO_CONE, "baseline cone for this pick"}; d.stamp = stamp; return d; }
    // the cone's origin bar must be recent: a pick whose bars stopped hours ago gives a cone from an old price
    // (review round 1: origin_index had no age limit); cone_max_origin_age_min, default 60, 0 = no limit
    {
        J om = attr_or(s, "cone_max_origin_age_min", J(60));
        double max_min = py_truthy(om) ? fnum(om, "cone_max_origin_age_min") : 0.0;
        std::string ot = py_str(get(pick, "origin_time"));
        if(max_min > 0 && ot.size() >= 16 && now.size() >= 16 && ot.substr(0, 10) == now.substr(0, 10)) {
            int om_ = std::atoi(ot.substr(11, 2).c_str()) * 60 + std::atoi(ot.substr(14, 2).c_str());
            int nm_ = std::atoi(now.substr(11, 2).c_str()) * 60 + std::atoi(now.substr(14, 2).c_str());
            if(nm_ - om_ > max_min) {
                ConeDecision d{NO_CONE, "the cone's origin bar (" + ot.substr(11, 5) + ") is over " + fmt("%.0f", max_min) + " min old"};
                d.stamp = stamp;
                return d;
            }
        }
    }
    Opt stop = fin(get(row, "Stop_Exit")), t1 = fin(get(row, "Sell_Target_1"));
    Opt e = fin(entry_in);
    if(!e || *e == 0.0) e = fin(get(row, "Buy_Start"));
    if(!(stop && *stop != 0.0 && t1 && *t1 != 0.0 && e && *e != 0.0) || !(*t1 > *e && *e > *stop)) {
        ConeDecision d{NO_CONE, "no long plan levels (stop < entry < T1)"};
        d.stamp = stamp;
        return d;
    }
    double entry = *e, risk = entry - *stop, breakeven = risk / (*t1 - *stop);
    J lv = py_truthy(get(pick, "levels")) ? get(pick, "levels") : J::object();
    double tol = fattr_or0(s, "cone_level_tolerance_pct", 2.0);
    Opt p_t1 = fin(get(pick, "p_t1_first"));
    bool same = close(fin(get(lv, "t1")), t1, tol) && close(fin(get(lv, "stop")), stop, tol);
    auto hn = horizon(pick, iattr_or(s, "cone_horizon_min", 30));
    Opt q50 = hn.second ? fin(get(*hn.second, "q50")) : Opt(), q90 = hn.second ? fin(get(*hn.second, "q90")) : Opt();
    J nums = J{{"entry", py_round(entry, 4)}, {"stop", *stop}, {"t1", *t1}, {"breakeven", py_round(breakeven, 3)},
               {"p_t1_first", p_t1 ? J(py_round(*p_t1, 3)) : J()}, {"levels_match", same},
               {"origin_price", opt_json(fin(get(pick, "origin_price")))}, {"origin_time", get(pick, "origin_time")},
               {"horizon_min", hn.first}, {"q50", q50 ? J(py_round(*q50, 4)) : J()}, {"q90", q90 ? J(py_round(*q90, 4)) : J()}};
    double skip_p = fattr(s, "cone_skip_p_t1", 0.20);
    double floor = breakeven < skip_p ? breakeven : skip_p;          // min(skip_p, breakeven)
    int odds = (!p_t1 || !same) ? -1 : (*p_t1 < floor ? 1 : 0);
    int band = !q90 ? -1 : ((*q90 < *t1 && (*q90 - entry) < risk) ? 1 : 0);
    std::string rule = sattr(s, "cone_skip_rule", "both");
    bool sign = rule == "both" ? (odds == 1 && band == 1) : rule == "odds" ? odds == 1 : rule == "band" ? band == 1
              : rule == "either" ? (odds == 1 || band == 1) : false;
    std::vector<std::string> parts;
    if(odds >= 0) parts.push_back("P(Sell 1 first) " + fmt("%.2f", *p_t1) + " " + (odds ? "<" : ">=") + " " + fmt("%.2f", floor));
    else parts.push_back(std::string("no plan odds") + (p_t1 ? " (levels changed)" : ""));
    if(band >= 0)
        parts.push_back(py_str(hn.first) + " min 90th pct " + fmt("%.4g", *q90) + " " + (*q90 < *t1 ? "under" : "reaches") +
                        " T1 " + fmt("%.4g", *t1) + ", upside " + fmt("%+.4g", *q90 - entry) + " vs risk " + fmt("%.4g", risk));
    else parts.push_back("no band horizon");
    std::string text = parts[0] + "; " + parts[1];
    if(sign) { ConeDecision d{SKIP, "cone (" + rule + "): " + text}; d.numbers = nums; d.stamp = stamp; return d; }
    double factor = 1.0;
    std::vector<std::string> notes;
    if(p_t1 && same) {
        const char *pairs[][2] = {{"cone_reduce_p_t1", "cone_reduce_factor"}, {"cone_reduce_low_p_t1", "cone_reduce_low_factor"}};
        for(auto &pf : pairs) {
            double f = fattr(s, pf[1], 1.0), lim = fattr(s, pf[0], 0.0);
            if(0 < f && f < 1 && *p_t1 < lim && f < factor) {
                factor = f;
                notes = {"P(Sell 1 first) " + fmt("%.2f", *p_t1) + " < " + fmt("%.2f", lim) + ": size x " + fmt_g(f)};
            }
        }
    }
    auto tn = tighten(pick, entry, risk, *t1, s, row);
    for(auto it = tn.second.begin(); it != tn.second.end(); ++it) nums[it.key()] = it.value();
    if(tn.first)
        notes.push_back(py_str(tn.second.at("t1_band_horizon")) + " min " + py_str(tn.second.at("t1_band")) + " " +
                        fmt("%.4g", fnum(tn.second.at("t1_band_top"), "top")) + " under T1 " + fmt("%.4g", *t1) + ": Sell 1 " +
                        fmt("%.4g", *t1) + " -> " + fmt("%.4g", *tn.first));
    double above_r = fattr_or0(s, "cone_band_above_t1_r", 0.0);
    bool shadow_band = false;
    if(above_r > 0) {
        auto sn = horizon(pick, iattr_or(s, "cone_t1_horizon_min", 30));
        Opt top90 = band_top(sn.second, "q90");
        if(top90 && *top90 > *t1 + above_r * risk) {
            shadow_band = true;
            nums["q90_over_t1_r"] = py_round((*top90 - *t1) / risk, 2);
            notes.push_back("q90 " + fmt("%.4g", *top90) + " is " + fmt("%.1f", (*top90 - *t1) / risk) + "R over T1 " +
                            fmt("%.4g", *t1) + " (shadow, no action)");
        }
    }
    ConeDecision d;
    d.decision = factor < 1 ? REDUCE : (tn.first ? TIGHTEN : NONE);
    std::string joined;
    for(size_t i = 0; i < notes.size(); i++) joined += (i ? "; " : "") + notes[i];
    d.reason = "cone: " + (joined.empty() ? text : joined);
    d.size_factor = factor;
    d.numbers = nums;
    d.stamp = stamp;
    d.new_t1 = tn.first;
    d.band_above_t1 = shadow_band;
    return d;
}

// (intents, refusal reason) after the decision: only 'on' changes anything
inline std::pair<std::vector<planner::OrderIntent>, std::string> apply(const ConeDecision &d,
                                                                        const std::vector<planner::OrderIntent> &intents,
                                                                        const std::string &mode) {
    if(mode != "on" || (d.decision != SKIP && d.decision != REDUCE)) return {intents, ""};
    if(d.decision == SKIP) return {intents, d.reason};
    double f = std::min(1.0, std::max(0.0, d.size_factor));
    std::vector<planner::OrderIntent> out;
    for(const auto &i : intents) {
        long long q = (long long)(double(i.quantity) * f);
        if(0 < q && q <= i.quantity) { planner::OrderIntent x = i; x.quantity = q; out.push_back(x); }
    }
    if(!out.empty()) return {out, ""};
    return {intents, d.reason + " (rounds to 0 shares)"};
}

// The plan row after the decision: only 'on' with a new_t1, only Sell_Target_1, only lower, still over the entry
inline J apply_row(const ConeDecision &d, const J &row, const J &entry_in, const std::string &mode) {
    if(mode != "on" || d.decision == SKIP || d.decision == NO_CONE || !d.new_t1) return row;
    Opt t1 = fin(get(row, "Sell_Target_1")), nw = d.new_t1, e = fin(entry_in);
    if(!e || *e == 0.0) e = fin(get(row, "Buy_Start"));
    if(!t1 || !nw || !e || !(*e < *nw && *nw < *t1)) return row;
    J out = row;
    out["Sell_Target_1"] = *nw;
    return out;
}

// '' or what is wrong with the cone settings
inline std::string validate(const J &s, const std::string &where = "") {
    std::string m = py_str(attr(s, "cone_mode"));
    if(!attr(s, "cone_mode").is_string() || !(m == "off" || m == "shadow" || m == "on")) return where + "cone_mode must be off, shadow or on";
    std::string r = py_str(attr(s, "cone_skip_rule"));
    if(!attr(s, "cone_skip_rule").is_string() || !(r == "both" || r == "odds" || r == "band" || r == "either"))
        return where + "cone_skip_rule must be both, odds, band or either";
    J b = attr_or(s, "cone_t1_band", J("off"));
    std::string bs = b.is_string() ? b.get<std::string>() : "";
    if(!(bs == "off" || bs == "q75" || bs == "q80" || bs == "q90")) return where + "cone_t1_band must be off, q75, q80 or q90";
    struct R { const char *k; double lo, hi; };
    for(const R &x : {R{"cone_skip_p_t1", 0, 1}, R{"cone_reduce_p_t1", 0, 1}, R{"cone_reduce_factor", 0, 1},
                      R{"cone_reduce_low_p_t1", 0, 1}, R{"cone_reduce_low_factor", 0, 1}, R{"cone_t1_min_r", 0, 10},
                      R{"cone_band_above_t1_r", 0, 10}}) {
        const J &v = attr(s, x.k);
        if(!v.is_number() || !(x.lo <= v.get<double>() && v.get<double>() <= x.hi))
            return where + x.k + " must be a number from " + fmt_g(x.lo) + " to " + fmt_g(x.hi);
    }
    for(const char *k : {"cone_horizon_min", "cone_t1_horizon_min", "cone_max_age_min", "cone_level_tolerance_pct"}) {
        const J &v = attr(s, k);
        if(!v.is_number() || v.get<double>() < 0) return where + k + " must be a number, 0 or more";
    }
    return "";
}

}  // namespace cone_gate
}  // namespace otr

#endif
