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

// explosive.h: explosive runner mode, the big gainer exit, and the price tier / list slot helpers.
//
// The C++ production version of python/osa_sip/osa_sip/broker/explosive.py (the Python file stays the development
// version and the reference; tests: python/osa_sip/tests/test_trader_explosive_cpp.py). Bars are a naive US Eastern
// Frame. Not here: fast_etfs (it reads the ETF policy's nightly list through etf_policy, ported with the SIP run's
// ETF rule) - the trader passes the set in.

#ifndef OSA_TRADER_EXPLOSIVE_H
#define OSA_TRADER_EXPLOSIVE_H

#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <sstream>

#include "entry_discipline.h"
#include "pandas_lite.h"
#include "strategy.h"

namespace otr {
namespace explosive {

using strategy::px;

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline double sod_of(double secs) { return secs - std::floor(secs / 86400.0) * 86400.0; }

// duplicates: the last row of a stamp; sorted
inline Frame naive(const Frame &b) {
    Frame f;
    f.has_volume = b.has_volume;
    std::map<std::string, size_t> last;
    for(size_t i = 0; i < b.size(); i++) last[b.t[i]] = i;
    for(auto &kv : last) { size_t i = kv.second; f.push(b.t[i], b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]); }
    return f;
}

inline Frame closed_bars(const Frame &b, const std::string &now, int minutes = 5) {
    Frame df = naive(b), f;
    f.has_volume = df.has_volume;
    double t = iso_secs(now);
    for(size_t i = 0; i < df.size(); i++)
        if(iso_secs(df.t[i]) + minutes * 60 <= t) f.push(df.t[i], df.o[i], df.h[i], df.l[i], df.c[i], df.v[i]);
    return f;
}

inline Opt prev_close(const Frame &b, const std::string &now) {
    Frame df = closed_bars(b, now);
    if(df.empty()) return Opt();
    std::string today = now.substr(0, 10);
    long long ref = -1;
    for(size_t i = 0; i < df.size(); i++) {
        double s = sod_of(iso_secs(df.t[i]));
        if(df.date(i) < today && s >= 9.5 * 3600 && s < 16 * 3600) ref = (long long)i;
    }
    if(ref < 0) return Opt();
    double c = df.c[(size_t)ref];
    return c > 0 ? Opt(c) : Opt();
}

// Today's closed bars from 04:00 with EMA9, VWAP (from 04:00), HOD, cumulative volume and dollar volume
struct Today {
    Frame f;
    Col ema9, vwap, hod, cumvol, cumdollar;
    bool empty() const { return f.empty(); }
    size_t size() const { return f.size(); }
};
inline Today today(const Frame &b, const std::string &now) {
    Today d;
    Frame df = closed_bars(b, now);
    d.f.has_volume = df.has_volume;
    std::string day = now.substr(0, 10);
    for(size_t i = 0; i < df.size(); i++)
        if(df.date(i) == day && sod_of(iso_secs(df.t[i])) >= 4 * 3600) d.f.push(df.t[i], df.o[i], df.h[i], df.l[i], df.c[i], df.v[i]);
    size_t n = d.f.size();
    if(!n) return d;
    Col vol(n, 0.0), tpv(n);
    if(d.f.has_volume) for(size_t i = 0; i < n; i++) vol[i] = d.f.v[i] == d.f.v[i] ? d.f.v[i] : 0.0;
    for(size_t i = 0; i < n; i++) tpv[i] = (d.f.h[i] + d.f.l[i] + d.f.c[i]) / 3 * vol[i];
    d.ema9 = ewm_span(d.f.c, 9);
    d.cumvol = cumsum(vol);
    d.cumdollar = cumsum(tpv);
    d.vwap.resize(n);
    for(size_t i = 0; i < n; i++) {
        double cv = d.cumvol[i] > 0 ? d.cumvol[i] : NaN;
        double v = d.cumdollar[i] / cv;
        d.vwap[i] = v == v ? v : d.f.c[i];
    }
    d.hod.resize(n);
    double m = NaN;
    for(size_t i = 0; i < n; i++) {             // cummax: NaN stays NaN at its place
        if(d.f.h[i] == d.f.h[i]) { if(m != m || d.f.h[i] > m) m = d.f.h[i]; d.hod[i] = m; }
        else d.hod[i] = NaN;
    }
    return d;
}

inline Opt daily_close(const Frame &daily, const std::string &day) {
    Frame d = naive(daily);
    if(d.empty()) return Opt();
    long long k = -1;
    for(size_t i = 0; i < d.size(); i++) if(d.date(i) < day) k = (long long)i;
    if(k < 0) return Opt();
    double c = d.c[(size_t)k];
    return c > 0 ? Opt(c) : Opt();
}

inline Opt avg_daily_volume(const Frame &daily, const std::string &day, size_t n = 20) {
    Frame d = naive(daily);
    if(d.empty() || !d.has_volume) return Opt();
    Col v;
    for(size_t i = 0; i < d.size(); i++) if(d.date(i) < day) v.push_back(d.v[i]);
    if(v.size() < 5) return Opt();
    double m = nanmean(Col(v.end() - std::min(n, v.size()), v.end()));
    return m > 0 ? Opt(m) : Opt();
}

// Python's builtin min over a few numbers (the first unless a later one is smaller)
inline double bmin(const Col &v, size_t s, size_t e) {
    double m = v[s];
    for(size_t i = s + 1; i < e; i++) if(v[i] < m) m = v[i];
    return m;
}
inline long long round_int_checked(double x) {
    if(x != x) throw RuleError("ValueError: cannot convert float NaN to integer");
    if(std::isinf(x)) throw RuleError("OverflowError: cannot convert float infinity to integer");
    return py_round_int(x);
}

// The qualifying reads at the last closed 5 minute bar ({} without today's bars or a previous close)
inline J features(const Frame &bars, const std::string &now, Opt adv, Opt ref_close) {
    Today day = today(bars, now);
    Opt pc = prev_close(bars, now);
    if(!pc || *pc == 0.0) pc = ref_close;
    if(day.empty() || !pc || *pc == 0.0) return J::object();
    size_t n = day.size(), k = n - 1;
    const Col &lows = day.f.l;
    bool hl = n >= 6 && bmin(lows, n - 3, n) > bmin(lows, n - 6, n - 3);
    double close = day.f.c[k];
    long long streak = 0;
    for(size_t i = n; i-- > 0;) { if(!(day.f.c[i] > day.vwap[i])) break; streak++; }
    J rv = nullptr;
    if(day.f.has_volume && 0 < streak && streak < (long long)n) {
        size_t i = n - (size_t)streak;
        double a = day.f.v[i] == day.f.v[i] ? day.f.v[i] : 0.0, b = day.f.v[i - 1] == day.f.v[i - 1] ? day.f.v[i - 1] : 0.0;
        rv = a > b;
    }
    double hod = day.hod[k];
    double low3;
    if(n >= 3) low3 = bmin(lows, n - 3, n);
    else { low3 = lows[0]; for(double x : lows) { if(x != x) { low3 = x; break; } if(x < low3) low3 = x; } }
    J out = J::object();
    out["bar"] = day.f.t[k].substr(11, 5);
    out["close"] = close;
    out["prev_close"] = py_round(*pc, 4);
    out["gain_pct"] = py_round((close / *pc - 1) * 100, 2);
    out["volume"] = day.cumvol[k];
    out["adv"] = adv && *adv != 0.0 ? J(round_int_checked(*adv)) : J();
    out["rvol"] = adv && *adv != 0.0 ? J(py_round(day.cumvol[k] / *adv, 2)) : J();
    out["dollar_volume"] = round_int_checked(day.cumdollar[k]);
    out["vwap"] = py_round(day.vwap[k], 4);
    out["ema9"] = py_round(day.ema9[k], 4);
    out["hod"] = hod;
    out["hod_frac"] = hod > 0 ? J(py_round(close / hod, 3)) : J();
    out["higher_lows"] = hl;
    out["low3"] = low3;
    out["vwap_closes"] = streak;
    out["reclaim_volume_up"] = rv;
    out["bars"] = (long long)n;
    return out;
}

inline std::pair<double, double> thresholds(const J &s, bool etf) {
    double gain = sf(s, "explosive_min_gain_pct"), rvol = sf(s, "explosive_min_rvol");
    if(etf) {
        J eg = attr(s, "explosive_etf_min_gain_pct"), er = attr(s, "explosive_etf_min_rvol");
        double g = py_truthy(eg) ? fnum(eg, "eg") : 0.0, r = py_truthy(er) ? fnum(er, "er") : 0.0;
        if(g != 0.0) gain = g;
        if(r != 0.0) rvol = r;
    }
    return {gain, rvol};
}

// The checks a row fails ([] = qualified)
inline J misses(const J &f, const J &s, const std::string &phase, bool etf = false, bool news = false) {
    J out = J::array();
    bool in = false;
    const J &ses = attr(s, "explosive_sessions");
    if(py_truthy(ses)) for(const auto &x : ses) if(x.is_string() && x.get<std::string>() == phase && !phase.empty()) in = true;
    if(!in) { out.push_back("session " + (phase.empty() ? std::string("closed") : phase) + " not in explosive_sessions"); return out; }
    if(!py_truthy(f)) { out.push_back("no bars today or no previous close"); return out; }
    auto th = thresholds(s, etf);
    double gp = fnum(f["gain_pct"], "g");
    if(gp < th.first) out.push_back("gain " + fmt_0f(gp) + "% < " + fmt_g(th.first) + "%");
    if(f["rvol"].is_null()) out.push_back("no 20 day average volume");
    else if(fnum(f["rvol"], "rvol") < th.second) out.push_back("volume " + fmt("%.1f", fnum(f["rvol"], "rvol")) + "x < " + fmt_g(th.second) + "x");
    double dv = fnum(f["dollar_volume"], "dv"), mdv = sf(s, "explosive_min_dollar_volume");
    if(dv < mdv) out.push_back("$ volume " + fmt_commas_0f(dv) + " < " + fmt_commas_0f(mdv));
    J rvc = attr_or(s, "runner_vwap_closes", J(1));
    long long need = std::max(1LL, py_truthy(rvc) ? (long long)fnum(rvc, "rvc") : 1);
    long long vc = f.contains("vwap_closes") ? (long long)fnum(f["vwap_closes"], "vc")
                                             : (fnum(f["close"], "c") > fnum(f["vwap"], "v") ? 1 : 0);
    if(vc < need)
        out.push_back(std::to_string(f.contains("vwap_closes") ? vc : 0) + " of the last " + std::to_string(need) + " closes above VWAP");
    else if(py_truthy(attr_or(s, "runner_reclaim_volume_rising", J(false))) && f.contains("reclaim_volume_up") &&
            f["reclaim_volume_up"].is_boolean() && !f["reclaim_volume_up"].get<bool>() &&
            (f.contains("vwap_closes") ? vc : 0) <= need + 1)
        out.push_back("VWAP reclaim bar on falling volume");
    if(fnum(f["close"], "c") < fnum(f["ema9"], "e")) out.push_back("close under EMA9");
    if(!py_truthy(f["higher_lows"])) out.push_back("no higher lows");
    double mhf = sf(s, "explosive_min_hod_frac");
    if(f["hod_frac"].is_null() || fnum(f["hod_frac"], "h") < mhf)
        out.push_back("close " + py_str(f["hod_frac"]) + " of the high < " + fmt_g(mhf));
    if(py_truthy(attr(s, "explosive_require_news")) && !news) out.push_back("no fresh news of its own");
    return out;
}

inline Opt gain_pct(const Frame &bars, const std::string &now, const J &row, Opt ref_close) {
    Today day = today(bars, now);
    Opt pc = prev_close(bars, now);
    if(!pc || *pc == 0.0) pc = ref_close;
    if(!day.empty() && pc && *pc != 0.0) return py_round((day.f.c.back() / *pc - 1) * 100, 2);
    J rowv = py_truthy(row) ? row : J::object();          // a named copy: get() returns a reference into it
    const J &g = get(rowv, "Gainer_Change");
    double v;
    if(g.is_number() || g.is_boolean()) v = reg::to_float(g, "g");
    else if(g.is_string()) { if(!reg::py_float_str(g.get<std::string>(), v)) return Opt(); }
    else return Opt();
    return v == v ? Opt(py_round(v * 100, 2)) : Opt();
}

inline double entry_price(double last, const J &s) { return px(last * (1 + sf(s, "explosive_entry_pad_pct") / 100)); }

inline double stop_level(const J &f, double entry, const J &s) {
    double mx = sf(s, "explosive_stop_max_pct");
    double floor = entry * (1 - mx / 100);
    double low3 = fnum(f["low3"], "low3"), vw = fnum(f["vwap"], "vwap") * sf(s, "explosive_stop_vwap_frac");
    J mode = attr_or(s, "explosive_stop_mode", J("highest"));
    double st;
    if(mode.is_string() && mode.get<std::string>() == "lowest") st = py_max(py_min(low3, vw), floor);
    else { st = low3; if(vw > st) st = vw; if(floor > st) st = floor; }
    if(st >= entry) st = entry * (1 - mx / 100);
    return px(st);
}

inline double cap_level(double entry, const J &s) { return px(entry * (1 + sf(s, "explosive_cap_pct") / 100)); }

// a runner cap CAP_OFF_PCT or more over the cost is no cap at all (personal core 11/27 "get rid of any hard cap" set
// explosive_cap_pct to 100000: a $2.74 entry got a $2,742.74 sell limit that never fills and a live broker could refuse).
// Such a runner gets no cap order: only its targets and the (trailing) stop work. A missing cap is not "off"
const double CAP_OFF_PCT = 1000.0;
inline bool cap_off(Opt cap, double cost) { return cap && *cap > 0 && cost > 0 && *cap >= cost * (1 + CAP_OFF_PCT / 100); }

// {'bar', 'close', 'ema9'} when the last n closed bars that opened at or after since all closed under the EMA9
inline J trail_due(const Frame &bars, const std::string &now, const std::string &since, long long n = 2) {
    Today day = today(bars, now);
    if(day.empty() || since.empty()) return J();
    double s0 = entry_discipline::naive_et(since);
    double fl = std::floor(s0 / 300.0) * 300.0;
    std::vector<size_t> held;
    for(size_t i = 0; i < day.size(); i++) if(iso_secs(day.f.t[i]) >= fl) held.push_back(i);
    if((long long)held.size() < n || n <= 0) return J();
    bool all = true;
    for(size_t k = held.size() - (size_t)n; k < held.size(); k++) { size_t i = held[k]; if(!(day.f.c[i] < day.ema9[i])) all = false; }
    if(!all) return J();
    size_t i = held.back();
    return {{"bar", day.f.t[i].substr(11, 5)}, {"close", day.f.c[i]}, {"ema9", py_round(day.ema9[i], 4)}};
}

inline long long first_qty(long long shares, double frac) {
    if(shares < 2) return shares;
    return std::max(1LL, std::min(shares - 1, py_round_int(double(shares) * frac)));
}

const char *PREMIUM_SEED[] = {"PLTR", "ALAB", "NVDA", "AMD", "AVGO", "TSLA", "META", "MU", "SMCI", "ARM", "COIN", "MSTR"};

// The premium-tier names of var/osa_sip_run_cpp/premium_effective.json (the seed list without the file)
inline std::set<std::string> premium_names(const std::string &data_root) {
    std::set<std::string> out;
    std::ifstream f(std::filesystem::path(data_root) / "var" / "osa_sip_run_cpp" / "premium_effective.json");
    J doc;
    bool ok = false;
    if(f) { std::stringstream ss; ss << f.rdbuf(); ok = reg::loads(ss.str(), doc); }
    try {
        if(!ok) throw RuleError("unreadable");
        J names;                        // (selected or names or []) if a dict else the document itself
        if(doc.is_object()) {
            const J &sel = get(doc, "selected");
            names = py_truthy(sel) ? sel : (py_truthy(get(doc, "names")) ? doc["names"] : J::array());
        } else names = doc;
        if(names.is_object()) { J k = J::array(); for(auto it = names.begin(); it != names.end(); ++it) k.push_back(it.key()); names = k; }
        if(!names.is_array()) throw RuleError("not iterable");
        for(const auto &x : names) { std::string t = upper(strip(py_str(x))); if(!t.empty()) out.insert(t); }
    } catch(const std::exception &) {
        out = std::set<std::string>(std::begin(PREMIUM_SEED), std::end(PREMIUM_SEED));
    }
    return out;
}

inline bool truthy_mark(const J &v, bool none_word) {
    if(v.is_null() || (v.is_string() && v.get<std::string>().empty())) return false;
    if(v.is_string()) {
        std::string s = lower(strip(v.get<std::string>()));
        return !(s.empty() || s == "0" || s == "false" || s == "nan" || s == "no" || (none_word && s == "none"));
    }
    if(v.is_number_float()) { double d = v.get<double>(); return d != 0.0 && d == d; }
    return py_truthy(v);
}
inline bool slot_mark(const J &row, const std::string &column) { return truthy_mark(get(row, column), true); }
inline bool premium_row(const J &row) { return truthy_mark(get(row, "Premium_Slot"), false); }

inline bool screen_origin(const J &row) {
    std::string src = lower(py_truthy(get(row, "Source")) ? py_str(get(row, "Source")) : "");
    if(src.find("gainer") != std::string::npos || src.find("news") != std::string::npos || src.find("hot") != std::string::npos)
        return true;
    for(const char *col : {"Gainer_Change", "News_Hot_Rating"}) {
        const J &v = get(row, col);
        if(!v.is_null()) { std::string t = lower(strip(py_str(v))); if(!(t.empty() || t == "nan" || t == "none")) return true; }
    }
    return false;
}

inline std::string exempt_slot(const J &row, const J &exempt) {
    std::vector<std::string> ex;
    if(py_truthy(exempt)) for(const auto &x : exempt) ex.push_back(lower(strip(py_str(x))));
    for(const auto &e : ex) if(e == "gainer_screen" && screen_origin(row)) return "gainer_screen";
    static const std::map<std::string, std::string> COLS = {{"gainer", "Gainer_Slot"}, {"news", "News_Slot"},
                                                            {"etf", "Etf_Slot"}, {"pick", "Pick_Slot"}};
    for(const auto &e : ex) { auto it = COLS.find(e); if(it != COLS.end() && slot_mark(row, it->second)) return e; }
    return "";
}

// The align bypass guard: the last runner_vwap_closes closes above the day's VWAP (and a reclaim on rising volume)
inline std::pair<bool, std::string> vwap_guard(const Frame &bars, const std::string &now, const J &s) {
    Today day = today(bars, now);
    if(day.empty()) return {false, "no bars today"};
    J rvc = attr_or(s, "runner_vwap_closes", J(2));
    long long need = std::max(1LL, py_truthy(rvc) ? (long long)fnum(rvc, "rvc") : 1);
    size_t n = day.size();
    long long streak = 0;
    for(size_t i = n; i-- > 0;) { if(!(day.f.c[i] > day.vwap[i])) break; streak++; }
    if(streak < need) return {false, std::to_string(streak) + " of the last " + std::to_string(need) + " closes above VWAP"};
    if(py_truthy(attr_or(s, "runner_reclaim_volume_rising", J(false))) && streak < (long long)n && streak <= need + 1 &&
       day.f.has_volume) {
        size_t i = n - (size_t)streak;
        double a = day.f.v[i] == day.f.v[i] ? day.f.v[i] : 0.0, b = day.f.v[i - 1] == day.f.v[i - 1] ? day.f.v[i - 1] : 0.0;
        if(!(a > b)) return {false, "VWAP reclaim bar on falling volume"};
    }
    return {true, std::to_string(streak) + " closes above VWAP " + fmt("%.4g", day.vwap.back())};
}

}  // namespace explosive
}  // namespace otr

#endif
