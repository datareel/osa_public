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

// pre_buy.h: the shared pre-buy checks of every buy (distribution spike, no-catalyst block, the weighted score per
// entry type, the shadow fields).
//
// The C++ production version of python/osa_sip/osa_sip/broker/pre_buy.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_pre_buy_cpp.py). Differences by design:
//   - configure(settings) sets module globals in Python; here the limits are a Limits value passed in.
//   - components() takes the higher-timeframe answer (htf_context.htf_blocks) as an argument: -1 blocked, 0 not,
//     unset = no htf context.
//   - pre_buy_toxicity (the step 1 hook) is the tox-flags code, not this file.

#ifndef OSA_TRADER_PRE_BUY_H
#define OSA_TRADER_PRE_BUY_H

#include <algorithm>
#include <set>

#include "pandas_lite.h"
#include "plan_rules.h"

namespace otr {
namespace pre_buy {

const std::vector<std::string> DILUTION = {"share_capital", "atm", "shelf"};
const std::vector<std::string> COMPONENTS = {"align", "grid_1m", "grid_5m", "grid_15m", "grid_4h", "grid_D",
                                             "ma_position", "extended", "fade", "distribution", "no_catalyst",
                                             "turnover_hi", "mover", "htf", "candles", "toxicity", "l2"};
const double BASE = 50.0;

inline const J &plan_rules_null() {
    static const J o = J::object();
    return o;
}

struct Limits {
    double spike_ratio = 10.0;
    long long spike_lookback = 20;
    double fade_pct = 5.0;
    double wick_frac = 0.5;
    double turnover_x = 5.0;
    // configure(settings): the prebuy_* settings, defaults where one is missing
    static Limits from_settings(const J &s) {
        Limits l;
        l.spike_ratio = fnum(attr_or(s, "prebuy_spike_ratio", J(10.0)), "prebuy_spike_ratio");
        l.spike_lookback = (long long)fnum(attr_or(s, "prebuy_spike_lookback", J(20)), "prebuy_spike_lookback");
        l.fade_pct = fnum(attr_or(s, "prebuy_fade_pct", J(5.0)), "prebuy_fade_pct");
        l.wick_frac = fnum(attr_or(s, "prebuy_wick_frac", J(0.5)), "prebuy_wick_frac");
        l.turnover_x = fnum(attr_or(s, "prebuy_turnover_x", J(5.0)), "prebuy_turnover_x");
        return l;
    }
};

// '' or the distribution spike on today's closed 5 minute bars (the highest-volume-ratio bar of the day)
inline std::string spike_fade(const Frame &b5, Opt last, const Limits &lim) {
    double ratio = lim.spike_ratio, fade_pct = lim.fade_pct, wick = lim.wick_frac;
    long long lookback = lim.spike_lookback;
    if(b5.empty() || (long long)b5.size() < lookback + 1 || !last || *last == 0.0) return "";
    Col v = b5.v;
    if(!b5.has_volume) throw RuleError("KeyError 'Volume'");
    Col base = roll_mean(shift1(v), (size_t)lookback, (size_t)lookback);
    std::string today = b5.date(b5.size() - 1);
    double best = NaN;
    size_t best_i = 0;
    for(size_t i = 0; i < b5.size(); i++) {
        if(b5.date(i) != today) continue;
        double b = base[i] > 0 ? base[i] : NaN;
        double r = v[i] / b;
        if(r != r) continue;
        if(best != best || r > best) { best = r; best_i = i; }
    }
    if(best != best || best < ratio) return "";
    double hi = b5.h[best_i], lo = b5.l[best_i];
    double rng = hi - lo;
    double upper = hi - py_max(b5.o[best_i], b5.c[best_i]);
    double faded = hi > 0 ? 100 * (1 - *last / hi) : 0.0;
    if(rng > 0 && upper / rng >= wick && faded > fade_pct)
        return "distribution spike " + b5.t[best_i].substr(11, 5) + " 5m volume " + fmt_0f(best) + "x, faded " +
               fmt("%.1f", faded) + "% off its high " + fmt_g(hi) + ", upper wick " + fmt_0f(100 * upper / rng) +
               "% of the bar";
    return "";
}

inline std::set<std::string> flags_of(const J &info) {
    std::set<std::string> out;
    const J &f = get(info, "flags");
    if(f.is_array())
        for(const auto &x : f) if(x.is_string()) out.insert(x.get<std::string>());
    return out;
}
inline std::vector<std::string> dilution(const std::set<std::string> &flags) {
    std::vector<std::string> d;
    for(const auto &x : flags)            // sorted, as Python's sorted(set & set)
        if(std::find(DILUTION.begin(), DILUTION.end(), x) != DILUTION.end()) d.push_back(x);
    return d;
}
inline std::string join(const std::vector<std::string> &v, const char *sep = ", ") {
    std::string s;
    for(size_t i = 0; i < v.size(); i++) s += (i ? sep : "") + v[i];
    return s;
}

// '' or why no_catalyst_distribution_block refuses
inline std::string no_catalyst_reason(const J &info_in, Opt price, const Frame &b5, Opt turnover_pct, const J &grid,
                                      const Limits &lim) {
    const J &info = py_truthy(info_in) ? info_in : plan_rules_null();
    bool fresh = py_truthy(get(info, "fresh_headline_24h"));
    auto flags = flags_of(info);
    auto dil = dilution(flags);
    bool late = flags.count("late_filing") > 0;
    if(!fresh && price && *price < 1) return "no catalyst: no fresh headline (24h) and price " + fmt_g(*price) + " < $1";
    if(!fresh && !dil.empty()) return "no catalyst: no fresh headline (24h) and dilution flag " + join(dil);
    std::string why = spike_fade(b5, price, lim);
    if(!why.empty()) return "distribution: " + why;
    const J &g = py_truthy(grid) ? grid : plan_rules_null();
    Opt bv = num(get(g, "bear"));
    double bears = bv && *bv != 0.0 ? *bv : 0.0;
    if(turnover_pct && *turnover_pct > 100 * lim.turnover_x && !fresh && (!dil.empty() || late || bears >= 2)) {
        std::vector<std::string> w = dil;
        if(late) w.push_back("late_filing");
        std::string what = w.empty() ? "grid " + py_str(py_truthy(get(g, "bear")) ? get(g, "bear") : J(0)) + "/4 bearish"
                                     : join(w);
        return "no catalyst: turnover " + fmt("%.1f", *turnover_pct / 100) + "x float, no fresh headline (24h), " + what;
    }
    return "";
}

// The profile an entry type uses
inline std::string profile_type(const std::string &e) {
    if(e == "news_play" || e == "news_slot" || e == "surge_slot" || e == "news_pick") return "news_play";
    if(e.rfind("runner", 0) == 0 || e.rfind("list_runner", 0) == 0) return "runner";
    if(e == "candle" || e == "ma_reversion" || e == "short") return e;
    if(e.rfind("night", 0) == 0) return "night";
    return "plan_limit";
}

inline J grid_val(const J &m, const std::string &tf) {
    const J &r0 = get(m, tf);
    if(!py_truthy(r0)) return J();
    const J &l = get(r0, "l");
    if(l.is_null() || (l.is_string() && l.get<std::string>() == "na") || !py_truthy(get(r0, "n"))) return J();
    double s = fnum(get(r0, "s"), "s"), n = fnum(get(r0, "n"), "n");
    return py_round(2 * (s / n - 0.5), 3);
}

// {component: value -1 .. 1 or None} for one candidate. htf_block: -1 = no htf context, 0 / 1 = htf_blocks()
inline J components(const J &m_in, const J &row_in, const J &info_in, Opt price, const Frame *b5, Opt turnover,
                    int htf_block, const Limits &lim) {
    const J &row = py_truthy(row_in) ? row_in : plan_rules_null();
    const J &info = py_truthy(info_in) ? info_in : plan_rules_null();
    const J &m = py_truthy(m_in) ? m_in : plan_rules_null();
    J out = J::object();
    for(const auto &c : COMPONENTS) out[c] = nullptr;
    for(const char *tf : {"1m", "5m", "15m", "4h", "D"}) out[std::string("grid_") + tf] = grid_val(m, tf);
    bool anyg = false;
    for(const char *tf : {"1m", "5m", "15m", "4h"}) if(!out[std::string("grid_") + tf].is_null()) anyg = true;
    if(!get(m, "align").is_null() && !py_truthy(get(m, "na")) && anyg)
        out["align"] = py_round((fnum(get(m, "align"), "align") - 2.5) / 1.5, 3);
    std::string picks;
    for(const char *tf : {"15m", "4h"}) {
        const J &t = get(m, tf);
        const J &c = get(py_truthy(t) ? t : plan_rules_null(), "c");
        std::string s = py_truthy(c) ? py_str(c) : std::string();
        std::string sl = s.size() > 1 ? s.substr(1, 3) : std::string();
        for(char ch : sl) if(ch != '-') picks += ch;
    }
    if(picks.size() >= 2) {
        double ones = (double)std::count(picks.begin(), picks.end(), '1');
        out["ma_position"] = py_round(2 * (ones / double(picks.size()) - 0.5), 3);
    }
    try {
        if(b5 && b5->size() >= 30 && price && *price != 0.0) {
            out["extended"] = plan_rules::extended_wait(*b5, *price).empty() ? 0.0 : -1.0;
            out["fade"] = plan_rules::momentum_fade(*b5).empty() ? 0.0 : -1.0;
        }
        if(b5 && price && *price != 0.0) out["distribution"] = spike_fade(*b5, price, lim).empty() ? 0.0 : -1.0;
    } catch(const std::exception &) {
    }
    bool fresh = py_truthy(get(info, "fresh_headline_24h"));
    auto flags = flags_of(info);
    bool dil = !dilution(flags).empty(), late = flags.count("late_filing") > 0;
    if(price && *price != 0.0) out["no_catalyst"] = (!fresh && (*price < 1 || dil)) ? -1.0 : 0.0;
    if(turnover) {
        out["mover"] = py_round(py_min(py_max(*turnover, 0.0) / (100 * lim.turnover_x), 1.0), 3);
        Opt bv = num(get(m, "bear"));
        double bears = bv && *bv != 0.0 ? *bv : 0.0;
        out["turnover_hi"] = (*turnover > 100 * lim.turnover_x && !fresh && (dil || late || bears >= 2)) ? -1.0 : 0.0;
    }
    if(htf_block >= 0) out["htf"] = htf_block ? -1.0 : 0.0;
    const J &pb = get(row, "Pattern_Bearish");
    const J &ps = get(row, "Pattern_Signal");
    if(py_truthy(pb)) out["candles"] = -1.0;
    else if(row.contains("Pattern_Signal") && !ps.is_null() && !(ps.is_string() && ps.get<std::string>().empty())) {
        double f;
        bool okf = ps.is_number() || ps.is_boolean() ? (f = reg::to_float(ps, "Pattern_Signal"), true)
                                                     : (ps.is_string() && reg::py_float_str(ps.get<std::string>(), f));
        if(okf) out["candles"] = py_max(-1.0, py_min(1.0, f));
    }
    J tox = info.contains("toxicity") ? info["toxicity"] : get(row, "Toxicity");
    if(!tox.is_null() && !(tox.is_string() && tox.get<std::string>().empty())) {
        double f;
        bool okf = tox.is_number() || tox.is_boolean() ? (f = reg::to_float(tox, "toxicity"), true)
                                                       : (tox.is_string() && reg::py_float_str(tox.get<std::string>(), f));
        if(okf) out["toxicity"] = -py_min(py_max(f, 0.0), 100.0) / 100;
    }
    return out;
}

// The profile's enabled components after its context switches
inline std::set<std::string> active_components(const J &profile, const J &ctx) {
    std::set<std::string> on;
    const J &en = get(profile, "enabled");
    if(en.is_array()) for(const auto &x : en) if(x.is_string()) on.insert(x.get<std::string>());
    const J &sw = get(profile, "switches");
    if(sw.is_object())
        for(auto it = sw.begin(); it != sw.end(); ++it) {
            if(!py_truthy(get(ctx, it.key()))) continue;
            const J &s = py_truthy(*it) ? *it : plan_rules_null();
            const J &off = get(s, "off"), &onl = get(s, "on");
            if(py_truthy(off)) for(const auto &x : off) if(x.is_string()) on.erase(x.get<std::string>());
            if(py_truthy(onl)) for(const auto &x : onl) if(x.is_string()) on.insert(x.get<std::string>());
        }
    std::set<std::string> out;
    for(const auto &c : on) if(std::find(COMPONENTS.begin(), COMPONENTS.end(), c) != COMPONENTS.end()) out.insert(c);
    return out;
}

inline J switch_context(const J &m, Opt price, Opt turnover, const J &info, const J &row, const Limits &lim) {
    const J &inf = py_truthy(info) ? info : plan_rules_null();
    J tox = inf.contains("toxicity") ? inf["toxicity"] : get(py_truthy(row) ? row : plan_rules_null(), "Toxicity");
    Opt toxv;
    double f;
    if(tox.is_number() || tox.is_boolean()) toxv = reg::to_float(tox, "toxicity");
    else if(tox.is_string() && reg::py_float_str(tox.get<std::string>(), f)) toxv = f;
    const J &r4 = get(py_truthy(m) ? m : plan_rules_null(), "4h");
    const J &r4o = py_truthy(r4) ? r4 : plan_rules_null();
    Opt s4 = num(r4o.contains("s") ? r4o["s"] : J(0)), n4 = num(r4o.contains("n") ? r4o["n"] : J(0));
    J out = J::object();
    out["sub1"] = price && *price != 0.0 && *price < 1;
    out["turnover5x"] = turnover && *turnover > 100 * lim.turnover_x;
    out["tox_high"] = toxv && *toxv >= 50;
    out["strong_4h"] = py_truthy(get(r4o, "n")) && s4 && *s4 >= 7 && n4 && *n4 >= 9;
    return out;
}

inline std::string label(const std::string &c) {
    if(c == "grid_1m") return "1m";
    if(c == "grid_5m") return "5m";
    if(c == "grid_15m") return "15m";
    if(c == "grid_4h") return "4h";
    if(c == "grid_D") return "daily";
    return c;
}

struct Score {
    double total = 0;
    std::string veto;
    std::vector<std::pair<std::string, double>> parts;
};

inline Score score(const J &comps, const J &profile, const J &ctx) {
    auto act = active_components(profile, ctx);
    const J &w0 = get(profile, "weights");
    const J &w = py_truthy(w0) ? w0 : plan_rules_null();
    Score s;
    for(const auto &c : COMPONENTS) {
        const J &v = get(comps, c);
        const J &wc = get(w, c);
        if(act.count(c) && !v.is_null() && py_truthy(wc))
            s.parts.emplace_back(label(c), py_round(fnum(wc, "weight") * fnum(v, "component"), 1));
    }
    const J &vetoes = get(profile, "vetoes");
    if(py_truthy(vetoes))
        for(const auto &x : vetoes) {
            if(!x.is_string()) continue;
            std::string c = x.get<std::string>();
            const J &v = get(comps, c);
            if(act.count(c) && !v.is_null() && fnum(v, "component") <= -0.5) { s.veto = c; break; }
        }
    std::vector<double> ps;
    for(const auto &p : s.parts) ps.push_back(p.second);
    s.total = py_round(BASE + (ps.empty() ? 0.0 : py_sum(ps)), 1);
    std::stable_sort(s.parts.begin(), s.parts.end(),
                     [](const auto &a, const auto &b) { return -std::fabs(a.second) < -std::fabs(b.second); });
    return s;
}

inline std::string fmt_plus_g(double x) { return fmt("%+g", x); }

inline std::string score_reason(const J &comps, const J &profile, const J &ctx) {
    Score s = score(comps, profile, ctx);
    double th = fnum(profile.contains("threshold") ? profile["threshold"] : J(BASE), "threshold");
    std::string shown;
    for(const auto &p : s.parts)
        if(p.second != 0.0) shown += (shown.empty() ? "" : ", ") + p.first + " " + fmt_plus_g(p.second);
    if(shown.empty()) shown = "no components";
    if(!s.veto.empty()) return "veto " + s.veto + " (score " + fmt_g(s.total) + "): " + shown;
    if(s.total < th) return "score " + fmt_g(s.total) + " < " + fmt_g(th) + ": " + shown;
    return "";
}

// The shadow fields of the MA study (recorded on the entry line)
// DEFAULT_PROFILES with the settings' pre_buy_profiles merged in per type and per key (weights merged)
inline J DEFAULT_PROFILES() {
    J ex = J{{"daily_bearish_session_only", true}, {"all_in_all_out", true}};
    auto p = [&](J enabled, J weights, J vetoes, J exits) {
        return J{{"enabled", enabled}, {"weights", weights}, {"threshold", 50}, {"vetoes", vetoes}, {"switches", J::object()}, {"exits", exits}};
    };
    J out = J::object();
    out["plan_limit"] = p(J::array({"align"}), J{{"align", 30}}, J::array(), ex);
    out["runner"] = p(J::array({"align", "distribution", "no_catalyst", "turnover_hi"}), J{{"align", 30}},
                      J::array({"distribution", "no_catalyst", "turnover_hi"}), ex);
    out["news_play"] = p(J::array(), J::object(), J::array(), ex);
    out["candle"] = p(J::array(), J::object(), J::array(), ex);
    out["ma_reversion"] = p(J::array(), J::object(), J::array(), J::object());
    out["night"] = p(J::array(), J::object(), J::array(), ex);
    out["short"] = p(J::array(), J::object(), J::array(), J::object());
    return out;
}
inline J profiles(const J &overrides) {
    J out = DEFAULT_PROFILES();
    if(!py_truthy(overrides) || !overrides.is_object()) return out;
    for(auto it = overrides.begin(); it != overrides.end(); ++it) {
        if(!out.contains(it.key())) out[it.key()] = J::object();
        J &base = out[it.key()];
        const J &p = it.value();
        if(!py_truthy(p)) continue;
        if(!p.is_object()) throw RuleError("AttributeError: 'list' object has no attribute 'items'");
        for(auto k = p.begin(); k != p.end(); ++k) {
            if(k.key() == "weights" && k.value().is_object()) {
                J w = base.contains("weights") && base["weights"].is_object() ? base["weights"] : J::object();
                for(auto x = k.value().begin(); x != k.value().end(); ++x) w[x.key()] = x.value();
                base["weights"] = w;
            } else base[k.key()] = k.value();
        }
    }
    return out;
}

inline J shadow(const J &m, Opt price, Opt turnover, const Limits &lim) {
    J out = J::object();
    out["pullback_to_ma"] = nullptr;
    out["turnover_quick_exit"] = turnover && *turnover > 100 * lim.turnover_x;
    const J &mm = py_truthy(m) ? m : plan_rules_null();
    const J &t5 = get(mm, "5m");
    const J &v0 = get(py_truthy(t5) ? t5 : plan_rules_null(), "val");
    const J &v = py_truthy(v0) ? v0 : plan_rules_null();
    if(price && *price != 0.0) {
        std::string bk;
        double bl = 0;
        bool any = false;
        for(const char *k : {"ema20", "sma50"}) {
            const J &x = get(v, k);
            if(!py_truthy(x)) continue;
            double lv = fnum(x, k);
            if(lv < *price && (!any || lv > bl)) { bk = k; bl = lv; any = true; }
        }
        if(any) {
            J p = J::object();
            p["ma"] = bk + "_5m";
            p["level"] = py_round(bl, 4);
            p["dist_pct"] = py_round(100 * (1 - bl / *price), 2);
            out["pullback_to_ma"] = p;
        }
    }
    return out;
}

// The "fuel left" shadow fields from CLOSED 1 minute bars at decision time `now` (fails open: every field None)
inline J fuel_shadow(const Frame &m1_in, const std::string &now, int full, Opt max_stale_min) {
    static const char *KEYS[] = {"vwap_ext_gt8", "full_size_after_peak", "vwap_ext_pct", "burst_age_min",
                                 "min_since_peak", "pct_under_peak", "vwap"};
    J out = J::object();
    for(const char *k : KEYS) out[k] = nullptr;
    try {
        if(m1_in.empty()) return out;
        double t = iso_secs(now);
        double day0 = std::floor(t / 86400.0) * 86400.0;
        // sort_index (stable), then 04:00 <= start and start + 1 min <= now
        std::vector<size_t> order(m1_in.size());
        for(size_t i = 0; i < order.size(); i++) order[i] = i;
        std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return m1_in.t[a] < m1_in.t[b]; });
        std::vector<double> ts;
        Col h, lo, c, v;
        for(size_t i : order) {
            double s = iso_secs(m1_in.t[i]);
            if(s >= day0 + 4 * 3600 && s + 60 <= t) {
                ts.push_back(s); h.push_back(m1_in.h[i]); lo.push_back(m1_in.l[i]); c.push_back(m1_in.c[i]);
                v.push_back(m1_in.v[i] == m1_in.v[i] ? m1_in.v[i] : 0.0);
            }
        }
        if(ts.size() < 5) return out;
        if(max_stale_min && (t - (ts.back() + 60)) > *max_stale_min * 60) return out;
        double vs = nansum(v);
        if(vs <= 0) return out;
        double price = c.back();
        Col tv(ts.size());
        for(size_t i = 0; i < ts.size(); i++) tv[i] = (h[i] + lo[i] + c[i]) / 3 * v[i];
        double vw = nansum(tv) / vs;
        if(!(price > 0) || !(vw > 0)) return out;
        double dv = price / vw - 1;
        J res = J::object();
        res["vwap_ext_gt8"] = dv > 0.08;
        res["vwap_ext_pct"] = py_round(100 * dv, 2);
        res["vwap"] = vw;          // 11/30/2026: the session VWAP itself (the buy price is checked against it)
        Col avg = roll_mean(shift1(v), 20, 10);
        bool peaked = false;
        long long onset = -1;
        for(size_t i = 0; i < ts.size(); i++) {
            bool burst = (v[i] >= 5.0 * avg[i]) && (v[i] * c[i] >= 25000.0);
            if(burst && ts[i] >= t - 60 * 60) { onset = (long long)i; break; }
        }
        if(onset >= 0) {
            double peak = NaN;
            size_t pi = 0;
            for(size_t i = (size_t)onset; i < ts.size(); i++)
                if(ts[i] >= ts[(size_t)onset] && h[i] == h[i] && (peak != peak || h[i] > peak)) { peak = h[i]; pi = i; }
            if(peak != peak) throw RuleError("ValueError: idxmax of an all-NaN series");
            peaked = peak >= price * (1 + 0.01);
            res["burst_age_min"] = py_round((t - ts[(size_t)onset]) / 60, 1);
            res["min_since_peak"] = py_round((t - ts[pi]) / 60, 1);
            res["pct_under_peak"] = py_round(100 * (price / peak - 1), 2);
        }
        if(full < 0) res["full_size_after_peak"] = nullptr;
        else res["full_size_after_peak"] = bool(full) && peaked;
        for(auto it = res.begin(); it != res.end(); ++it) out[it.key()] = *it;
        return out;
    } catch(const std::exception &) {
        J o = J::object();
        for(const char *k : KEYS) o[k] = nullptr;
        return o;
    }
}

}  // namespace pre_buy
}  // namespace otr

#endif
