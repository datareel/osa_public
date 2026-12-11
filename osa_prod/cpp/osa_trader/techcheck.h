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

// techcheck.h: the technical confirmation gate (vwap, hold, rvol, higher_lows, extension, rsi, trend: each pass,
// fail or na), as the trader runs it before an entry on the stock's live bars.
//
// The C++ production version of python/osa_sip/osa_sip/techcheck.py (evaluate, verdict, reasons; the Python file
// stays the development version and the reference; tests: python/osa_sip/tests/test_trader_techcheck_cpp.py). The
// SIP run's own copy is cpp/osa_sip_run/sip_run_tech.h. Bars are naive US Eastern (mtf::TB).

#ifndef OSA_TRADER_TECHCHECK_H
#define OSA_TRADER_TECHCHECK_H

#include <algorithm>

#include "mtf.h"
#include "trader_py.h"

namespace otr {
namespace techcheck {

using mtf::TB;

inline const std::vector<std::string> &CHECKS() {
    static const std::vector<std::string> v{"vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend"};
    return v;
}
inline const double HOLD_NOISE = 0.005;

inline J defaults(const char *k) {
    static const J d = J{{"tech_gate", true}, {"tech_min_rvol", 1.5}, {"tech_min_hold", 0.5}, {"tech_max_adr", 5.0},
                         {"tech_max_rsi", 85.0}, {"tech_low_slack", 0.002}, {"tech_min_bars", 6}, {"tech_min_coverage", 0.5},
                         {"tech_min_data", 3},
                         {"tech_required", J::array({"vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend"})}};
    return d.at(k);
}
inline J setting(const J &s, const char *k) { return s.is_null() ? defaults(k) : attr_or(s, k, defaults(k)); }
inline double sf(const J &s, const char *k) { return fnum(setting(s, k), k); }

inline Opt f_(const J &v) { return num(v); }

inline std::pair<int, int> span(const std::string &phase) {
    if(phase == "pre") return {240, 570};
    if(phase == "regular") return {570, 960};
    return {960, 1200};
}
inline int minute_of(double t) { long long s = (long long)std::floor(t); long long sod = s - mtf::day_of(t) * 86400; return int(sod / 60); }

struct Session { TB session, all; Opt prev_close; bool has = false, has_all = false; };

// (this phase's latest session bars up to now, all bars, the last regular close before that session)
inline Session session_bars(const TB &bars, const std::string &phase, double now) {
    Session out;
    if(bars.empty() || !(phase == "pre" || phase == "regular" || phase == "post")) return out;
    double step = 300;
    if(bars.size() > 2) {
        Col d;
        for(size_t i = 1; i < bars.size(); i++) d.push_back(bars.t[i] - bars.t[i - 1]);
        std::vector<double> s = d;
        std::sort(s.begin(), s.end());
        size_t n = s.size();
        double med = n % 2 ? s[n / 2] : (s[n / 2 - 1] + s[n / 2]) / 2;
        step = std::min(med, 3600.0);
    }
    TB b = bars.where([&](size_t i) { return bars.t[i] + step <= now; });
    out.all = b;
    out.has_all = true;
    auto sp = span(phase);
    TB sp_b = b.where([&](size_t i) { int m = minute_of(b.t[i]); return m >= sp.first && m < sp.second; });
    if(sp_b.empty()) return out;
    long long day = mtf::day_of(now);
    TB ses = sp_b.where([&](size_t i) { return mtf::day_of(sp_b.t[i]) == day; });
    if(ses.empty()) return out;
    TB before = b.where([&](size_t i) { int m = minute_of(b.t[i]); return m >= 570 && m < 960 && b.t[i] < ses.t[0]; });
    if(!before.empty()) out.prev_close = before.c.back();
    out.session = ses;
    out.has = true;
    return out;
}

inline double pd_sum(const Col &x) { Col v = x; for(auto &a : v) if(a != a) a = 0; return np_sum(v); }

inline Opt rvol(const TB &session, const TB &bars, const std::string &phase) {
    double vol = pd_sum(session.v);
    if(vol <= 0) return Opt();
    int lo = span(phase).first, end = minute_of(session.t.back());
    long long sday = mtf::day_of(session.t[0]);
    std::map<long long, std::pair<double, double>> daily;     // day -> Kahan (sum, comp)
    std::vector<long long> order;
    for(size_t i = 0; i < bars.size(); i++) {
        int m = minute_of(bars.t[i]);
        long long d = mtf::day_of(bars.t[i]);
        if(!(m >= lo && m <= end && d < sday)) continue;
        if(!daily.count(d)) { daily[d] = {0, 0}; order.push_back(d); }
        double v = bars.v[i];
        if(v == v) { auto &p = daily[d]; double y = v - p.second, t = p.first + y; p.second = t - p.first - y; p.first = t; }
    }
    if(daily.empty()) return Opt();
    std::vector<double> vs;
    for(auto &kv : daily) if(kv.second.first > 0) vs.push_back(kv.second.first);
    if(vs.empty()) return Opt();
    std::sort(vs.begin(), vs.end());
    size_t n = vs.size();
    double med = n % 2 ? vs[n / 2] : (vs[n / 2 - 1] + vs[n / 2]) / 2;
    return vol / med;
}

// The session's lows in three parts: the latest part's low holds at or above the earliest part's low
inline J higher_lows(const Col &lows, double slack, long long min_bars) {
    if((long long)lows.size() < std::max(min_bars, 3LL)) return J();
    size_t n = lows.size(), q = n / 3, r = n % 3;
    size_t s0 = q + (r > 0 ? 1 : 0), s1 = q + (r > 1 ? 1 : 0);
    auto pmin = [&](size_t a, size_t b) {     // numpy min (NaN propagates)
        double m = lows[a];
        for(size_t i = a; i < b; i++) { if(lows[i] != lows[i]) return NaN; if(lows[i] < m) m = lows[i]; }
        return m;
    };
    double first = pmin(0, s0), last = pmin(s0 + s1, n);
    return last >= first * (1 - slack);
}

struct Check { std::string state = "na"; J value; };

inline Check hold(double ref, double high, double last, const J &s) {
    if(ref == 0) return {"na", J()};                // not ref (a NaN ref goes on, as in Python)
    if((high - ref) / ref < HOLD_NOISE) return last / ref - 1 < -HOLD_NOISE ? Check{"fail", J(-1.0)} : Check{"na", J()};
    double held = (last - ref) / (high - ref);
    return {held >= sf(s, "tech_min_hold") ? "pass" : "fail", J(held)};
}

inline std::string fail_text(const std::string &c, const J &value, const J &s) {
    if(c == "vwap") return py_truthy(value) ? "under VWAP " + fmt("%.2f", fnum(value, "v")) : "under VWAP";
    if(c == "hold") {
        if(value.is_null()) return "gains not held";
        double v = fnum(value, "v");
        double m = -1.0 > v ? -1.0 : v;              // max(value, -1)
        return "gave back the session's gains (holds " + fmt("%.0f", m * 100) + "%)";
    }
    if(c == "rvol") {                               // no value: the candles' own RVOL check (trader _candle_fill)
        if(value.is_null()) return "low RVOL";
        return "RVOL " + fmt("%.1f", fnum(value, "v")) + "x < " + fmt_g(sf(s, "tech_min_rvol")) + "x";
    }
    if(c == "higher_lows") return "lower lows";
    if(c == "extension") return "extended " + fmt("%.1f", fnum(value, "v")) + "x ADR > " + fmt_g(sf(s, "tech_max_adr")) + "x";
    if(c == "rsi") return "RSI " + fmt("%.0f", fnum(value, "v")) + " > " + fmt_g(sf(s, "tech_max_rsi"));
    if(c == "trend") return "daily trend bearish";
    return c;
}

inline std::string reasons(const std::map<std::string, Check> &detail, const J &s) {
    std::vector<std::string> out;
    for(const auto &c : CHECKS()) {
        const Check &d = detail.at(c);
        if(d.state != "pass") continue;
        if(c == "vwap") out.push_back("Above VWAP");
        else if(c == "hold") out.push_back("holding gains");
        else if(c == "rvol") out.push_back(!d.value.is_null() ? "RVOL " + fmt("%.1f", fnum(d.value, "v")) + "x" : "RVOL up");
        else if(c == "higher_lows") out.push_back("higher lows");
        else if(c == "extension") out.push_back("room to " + fmt_g(sf(s, "tech_max_adr")) + "x ADR (" + fmt("%.1f", fnum(d.value, "v")) + "x now)");
        else if(c == "rsi") out.push_back("RSI " + fmt("%.0f", fnum(d.value, "v")));
        else if(c == "trend") out.push_back(d.value == J("Bullish") ? "daily trend up" : "daily trend not bearish");
    }
    std::string text;
    for(size_t i = 0; i < out.size(); i++) text += (i ? ", " : "") + out[i];
    if(text.empty()) return "No technical confirmation yet";
    if(text[0] >= 'a' && text[0] <= 'z') text[0] = char(text[0] - 32);
    return text;
}

inline J verdict(const std::map<std::string, Check> &detail, const J &s) {
    std::set<std::string> required;
    for(const auto &x : setting(s, "tech_required")) required.insert(py_str(x));
    std::vector<std::string> failed, passed, known;
    for(const auto &c : CHECKS()) {
        const Check &d = detail.at(c);
        if(d.state == "fail" && required.count(c)) failed.push_back(c);
        if(d.state == "pass") passed.push_back(c);
        if(d.state != "na") known.push_back(c);
    }
    long long need = (long long)fnum(setting(s, "tech_min_data"), "tech_min_data");
    bool ok = failed.empty() && (long long)known.size() >= need;
    std::string refusal;
    if(!failed.empty()) {
        refusal = "technical check failed: ";
        for(size_t i = 0; i < failed.size(); i++) refusal += (i ? ", " : "") + fail_text(failed[i], detail.at(failed[i]).value, s);
    } else if(!ok) {
        refusal = "insufficient technical data (" + std::to_string(known.size()) + " of " + std::to_string(need) + " checks have data)";
    }
    std::string checks;
    J det = J::object();
    for(size_t i = 0; i < CHECKS().size(); i++) {
        const auto &c = CHECKS()[i];
        checks += (i ? ";" : "") + c + "=" + detail.at(c).state;
        det[c] = J::array({detail.at(c).state, detail.at(c).value});
    }
    return J{{"Tech_Pass", ok}, {"Tech_Passed", std::to_string(passed.size()) + "/" + std::to_string(known.size())}, {"Tech_Checks", checks},
             {"Tech_Reasons", reasons(detail, s)}, {"Tech_Refusal", refusal}, {"Tech_Detail", det}};
}

// The checks for one pick in a session phase (pre / regular / post from its bars, night from tonight's quotes)
inline J evaluate(const J &row, const std::string &phase, const J &s, double now, const TB &bars, Opt last_in = Opt(),
                  const std::vector<J> &path = {}, Opt base = Opt()) {
    std::map<std::string, Check> detail;
    for(const auto &c : CHECKS()) detail[c] = Check();
    Opt move, last = last_in;
    if(phase == "night") {
        Col quotes;
        for(const auto &q : path) { Opt x = f_(q); if(x && *x != 0.0) quotes.push_back(*x); }
        if(!quotes.empty()) {
            if(!last) last = quotes.back();
            if(base && *base != 0.0) {
                move = *last / *base - 1;
                double mx = quotes[0];
                for(double q : quotes) if(q > mx) mx = q;
                detail["hold"] = hold(*base, mx, *last, s);
            }
            J hl = higher_lows(quotes, sf(s, "tech_low_slack"), (long long)sf(s, "tech_min_bars"));
            if(!hl.is_null()) detail["higher_lows"] = {hl.get<bool>() ? "pass" : "fail", J()};
        }
        if(!move) move = f_(get(row, "Session_Move"));
    } else {
        if(!(phase == "pre" || phase == "regular" || phase == "post")) throw RuleError("KeyError: " + py_repr_str(phase));   // SPANS[phase]
        Session ss = session_bars(bars, phase, now);
        size_t n = ss.has ? ss.session.size() : 0;
        auto sp = span(phase);
        double coverage = 0;
        if(n) {
            int end = minute_of(ss.session.t.back()) + 5;
            double slots = std::max(1.0, double(std::min(end, sp.second) - sp.first) / 5);
            coverage = double(n) / slots;
        }
        bool enough = (double)n >= sf(s, "tech_min_bars");
        bool dense = enough && coverage >= sf(s, "tech_min_coverage");
        if(n) {
            const TB &se = ss.session;
            if(!last) last = se.c.back();
            Col tv(n), typ(n);
            for(size_t i = 0; i < n; i++) { typ[i] = (se.h[i] + se.l[i] + se.c[i]) / 3; tv[i] = typ[i] * se.v[i]; }
            double vs = pd_sum(se.v);
            double vwap;
            if(vs > 0) vwap = pd_sum(tv) / vs;
            else {
                size_t cnt = 0;
                for(double x : typ) if(x == x) cnt++;
                vwap = cnt ? pd_sum(typ) / double(cnt) : NaN;
            }
            if(dense) detail["vwap"] = {*last >= vwap ? "pass" : "fail", J(vwap)};
            double start = se.o[0], high = NaN;
            for(double x : se.h) if(x == x && (high != high || x > high)) high = x;
            double ref = (ss.prev_close && *ss.prev_close != 0.0 && phase != "regular") ? *ss.prev_close : start;
            if(enough || phase != "regular") detail["hold"] = hold(ref, high, *last, s);
            Opt rv = rvol(se, ss.all, phase);
            if(rv) detail["rvol"] = {*rv >= sf(s, "tech_min_rvol") ? "pass" : "fail", J(*rv)};
            if(dense) {
                J hl = higher_lows(se.l, sf(s, "tech_low_slack"), (long long)sf(s, "tech_min_bars"));
                if(!hl.is_null()) detail["higher_lows"] = {hl.get<bool>() ? "pass" : "fail", J()};
            }
            if(ss.prev_close && *ss.prev_close != 0.0) move = *last / *ss.prev_close - 1;
        }
        Opt rcol = f_(get(row, "RVOL"));
        if(detail["rvol"].state == "na" && phase == "regular" && enough && rcol)
            detail["rvol"] = {*rcol >= sf(s, "tech_min_rvol") ? "pass" : "fail", J(*rcol)};
        if(!move) move = phase != "regular" ? f_(get(row, "Session_Move")) : f_(get(row, "Change"));
    }
    Opt adr = f_(get(row, "ADR_Pct"));
    if(!adr || *adr == 0.0) adr = f_(get(row, "ATR_Pct"));
    if(adr && *adr > 0 && move) {
        double mult = std::max(*move, 0.0) / *adr;
        detail["extension"] = {mult <= sf(s, "tech_max_adr") ? "pass" : "fail", J(mult)};
    }
    Opt rsi = f_(get(row, "RSI_14"));
    if(rsi) detail["rsi"] = {*rsi <= sf(s, "tech_max_rsi") ? "pass" : "fail", J(*rsi)};
    const J &dir = get(row, "Direction");
    if(dir.is_string() && !dir.get<std::string>().empty() && dir.get<std::string>() != "Warmup")
        detail["trend"] = {dir.get<std::string>() == "Bearish" ? "fail" : "pass", dir};
    return verdict(detail, s);
}

}  // namespace techcheck
}  // namespace otr

#endif
