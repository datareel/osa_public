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

// entry_discipline.h: entry discipline (the owner 11/12, after NSPR): R1 ext_toxic in the extended sessions, R2 the VWAP
// rules (a buy at or over the VWAP needs a hold-and-break, a flush-and-reclaim or an ABCD C first).
//
// The C++ production version of python/osa_sip/osa_sip/broker/entry_discipline.py (the Python file stays the
// development version and the reference; tests: python/osa_sip/tests/test_trader_entry_discipline_cpp.py). Pure, and
// never raises from evaluate(): an error is an 'allow' with the error noted (its text is C++'s, not Python's).

#ifndef OSA_TRADER_ENTRY_DISCIPLINE_H
#define OSA_TRADER_ENTRY_DISCIPLINE_H

#include <regex>

#include "pandas_lite.h"

namespace otr {
namespace entry_discipline {

const double SPIKE_X = 5.0, SPIKE_DOLLARS = 25000.0;
const size_t SPIKE_AVG = 20;
const int WARMUP = 2;

inline std::string mode(const J &settings) {
    J v = attr_or(settings, "entry_discipline", J("off"));
    std::string s = py_truthy(v) ? lower(strip(py_str(v))) : "off";
    return (s == "off" || s == "shadow" || s == "on") ? s : "off";
}

inline Opt pnum(const J &v) {               // _num: float(v), None for what float() refuses and NaN
    double f;
    if(v.is_number() || v.is_boolean()) f = reg::to_float(v, "num");
    else if(v.is_string()) { if(!reg::py_float_str(v.get<std::string>(), f)) return Opt(); }
    else return Opt();
    return f == f ? Opt(f) : Opt();
}

inline Opt cap_of(const J &row) {
    Opt cap = pnum(get(row, "Market_Cap"));
    if(!cap || *cap <= 0) return Opt();
    return *cap < 1e5 ? *cap * 1e6 : *cap;
}

// ---- US Eastern time from UTC (the US rules since 2007: EDT from the second Sunday of March 02:00 local to the
// first Sunday of November 02:00 local)
inline long long nth_sunday(int y, int m, int n) {
    long long d1 = days_from_civil(y, m, 1);
    int wd = weekday_of(d1);
    long long first = d1 + ((6 - wd + 7) % 7);
    return first + 7LL * (n - 1);
}
inline double utc_to_et(double utc) {
    int y, m, d;
    civil_from_days((long long)std::floor(utc / 86400.0), y, m, d);
    double start = nth_sunday(y, 3, 2) * 86400.0 + 7 * 3600;   // 02:00 EST = 07:00 UTC
    double end = nth_sunday(y, 11, 1) * 86400.0 + 6 * 3600;    // 02:00 EDT = 06:00 UTC
    return utc + ((utc >= start && utc < end) ? -4 : -5) * 3600.0;
}

// _naive(pd.Timestamp(text)): an ISO time, naive = US Eastern already, with Z / +-HH:MM converted to US Eastern.
// Returns seconds (naive Eastern) or throws (Python's ValueError).
inline double naive_et(const std::string &text) {
    static const std::regex re(
        R"(^\s*(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,9}))?)?)?\s*(Z|[+-]\d{2}:?\d{2})?\s*$)");
    std::smatch m;
    if(!std::regex_match(text, m, re)) throw RuleError("ValueError: could not parse a time: " + text);
    int Y = std::stoi(m[1]), Mo = std::stoi(m[2]), D = std::stoi(m[3]);
    int H = m[4].matched ? std::stoi(m[4]) : 0, Mi = m[5].matched ? std::stoi(m[5]) : 0, S = m[6].matched ? std::stoi(m[6]) : 0;
    if(Mo < 1 || Mo > 12 || D < 1 || D > 31 || H > 23 || Mi > 59 || S > 59) throw RuleError("ValueError: bad time " + text);
    double secs = days_from_civil(Y, Mo, D) * 86400.0 + H * 3600.0 + Mi * 60.0 + S;
    if(m[7].matched) secs += std::stod("0." + m[7].str());
    if(m[8].matched) {
        std::string z = m[8];
        double off = 0;
        if(z != "Z") {
            std::string digits;
            for(char c : z) if(isdigit((unsigned char)c)) digits += c;
            off = (std::stoi(digits.substr(0, 2)) * 3600.0 + std::stoi(digits.substr(2, 2)) * 60.0) * (z[0] == '-' ? -1 : 1);
        }
        secs = utc_to_et(secs - off);
    }
    return secs;
}

// A 1 minute session frame with its times as seconds
struct Sess {
    Frame f;
    std::vector<double> ts;
    size_t size() const { return f.size(); }
};

// The session's closed 1 minute bars (start + 1 min <= now), oldest first
inline Sess session_bars(const Frame &m1, const std::string &now, const std::string &phase) {
    Sess out;
    out.f.has_volume = m1.has_volume;
    if(m1.empty()) return out;
    double t = iso_secs(now);
    double day0 = std::floor(t / 86400.0) * 86400.0;
    std::vector<size_t> order(m1.size());
    for(size_t i = 0; i < order.size(); i++) order[i] = i;
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) { return m1.t[a] < m1.t[b]; });
    for(size_t i : order) {
        double s = iso_secs(m1.t[i]);
        if(std::floor(s / 86400.0) * 86400.0 != day0 || s + 60 > t) continue;
        int tm = int((s - day0) / 60);
        bool in = phase == "pre" ? (tm >= 240 && tm < 570) : phase == "post" ? (tm >= 960 && tm < 1200) : (tm >= 570 && tm < 960);
        if(!in) continue;
        out.f.push(m1.t[i], m1.o[i], m1.h[i], m1.l[i], m1.c[i], m1.v[i]);
        out.ts.push_back(s);
    }
    return out;
}

inline Col vol0(const Frame &b) {
    if(!b.has_volume) throw RuleError("KeyError 'Volume'");
    Col v(b.size());
    for(size_t i = 0; i < b.size(); i++) v[i] = b.v[i] == b.v[i] ? b.v[i] : 0.0;
    return v;
}

// The running session VWAP after each bar, forward filled
inline Col vwaps(const Frame &b) {
    Col v = vol0(b), tp(b.size()), tpv(b.size());
    for(size_t i = 0; i < b.size(); i++) { tp[i] = (b.h[i] + b.l[i] + b.c[i]) / 3; tpv[i] = tp[i] * v[i]; }
    Col cv = cumsum(v), ctpv = cumsum(tpv), out(b.size());
    double lastv = NaN;
    for(size_t i = 0; i < b.size(); i++) {
        double d = cv[i] > 0 ? cv[i] : NaN;
        double x = ctpv[i] / d;
        if(x == x) lastv = x;
        out[i] = x == x ? x : lastv;
    }
    return out;
}

// The first bar of the session's latest volume spike, or -1
inline long long spike_start(const Frame &b) {
    Col v = vol0(b), avg = roll_mean(shift1(v), SPIKE_AVG, 1);
    long long last = -1;
    bool prev = false;
    for(size_t i = 0; i < b.size(); i++) {
        bool hit = avg[i] == avg[i] && v[i] >= SPIKE_X * avg[i] && v[i] * b.c[i] >= SPIKE_DOLLARS;
        if(hit && !prev) last = (long long)i;
        prev = hit;
    }
    return last;
}

inline double sf(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline std::string g(const J &v) { return fmt_g(fnum(v, "value")); }

// R1 (null outside the pre-market / after hours)
inline J ext_toxic(const J &row, const std::string &phase, const J &price, const Sess &sess, const J &s) {
    if(phase != "pre" && phase != "post") return J();
    std::vector<std::string> reasons;
    J nums = J::object();
    Opt p = pnum(price), cap = cap_of(row), tox = pnum(get(row, "Toxicity"));
    nums["price"] = opt_json(p); nums["market_cap"] = opt_json(cap); nums["toxicity"] = opt_json(tox);
    if(p && *p < sf(s, "entry_ext_max_price"))
        reasons.push_back("price " + fmt("%.4g", *p) + " under $" + g(attr(s, "entry_ext_max_price")));
    if(cap && *cap < sf(s, "entry_ext_min_cap"))
        reasons.push_back("market cap $" + fmt("%.1f", *cap / 1e6) + "M under $" + fmt_g(sf(s, "entry_ext_min_cap") / 1e6) + "M");
    if(tox && *tox >= sf(s, "entry_ext_max_toxicity"))
        reasons.push_back("toxicity " + fmt_g(*tox) + " >= " + g(attr(s, "entry_ext_max_toxicity")));
    J pd = attr(s, "entry_ext_prenews_dollars");
    double floor = py_truthy(pd) ? fnum(pd, "entry_ext_prenews_dollars") : 0.0;
    if(floor > 0) {
        if(sess.size() == 0 || nansum(vol0(sess.f)) <= 0) {
            nums["prenews_basis"] = "no bars";
        } else {
            bool have_cut = false;
            double cut = 0;
            std::string basis;
            std::string pub = strip(py_truthy(get(row, "News_Hot_Time")) ? py_str(get(row, "News_Hot_Time")) : std::string());
            std::string pl = lower(pub);
            if(!pub.empty() && pl != "nan" && pl != "none") {
                try {
                    double t = naive_et(pub);
                    if(sess.ts.front() < t && t <= sess.ts.back() + 60) { cut = t; have_cut = true; basis = "news_time"; }
                } catch(const std::exception &) {
                }
            }
            if(!have_cut) {
                long long sp = spike_start(sess.f);
                if(sp >= 0) { cut = sess.ts[(size_t)sp]; have_cut = true; basis = "spike_start"; }
                else basis = "no_spike";
            }
            Col prod;
            size_t npre = 0;
            for(size_t i = 0; i < sess.size(); i++) {
                if(have_cut && !(sess.ts[i] < cut)) continue;
                npre++;
                double v = sess.f.v[i] == sess.f.v[i] ? sess.f.v[i] : 0.0;
                prod.push_back(v * sess.f.c[i]);
            }
            if(basis == "no_spike") nums["prenews_basis"] = "no_spike";
            else if(npre == 0) nums["prenews_basis"] = basis + ": no bars before";
            else {
                double dollars = nansum(prod);
                nums["prenews_dollars"] = py_round_int(dollars);
                nums["prenews_basis"] = basis;
                nums["prenews_cut"] = secs_iso(cut).substr(11, 5);
                nums["prenews_bars"] = (long long)npre;
                if(dollars < floor)
                    reasons.push_back("pre-news session $ volume " + fmt_commas_0f(dollars) + " under " + fmt_commas_0f(floor) +
                                      " (" + basis + ")");
            }
        }
    }
    J out = J::object();
    out["rule"] = "ext_toxic";
    out["would"] = reasons.empty() ? "allow" : "refuse";
    out["reasons"] = reasons;
    out["numbers"] = nums;
    return out;
}

// numpy min / argmax / argmin: NaN wins (the first NaN)
inline double np_min(const Col &v, size_t s, size_t e) {
    if(s >= e) throw RuleError("ValueError: zero-size array to reduction operation minimum");
    double m = v[s];
    for(size_t i = s; i < e; i++) { if(v[i] != v[i]) return v[i]; if(v[i] < m) m = v[i]; }
    return m;
}
inline size_t np_argmax(const Col &v, size_t s, size_t e) {
    if(s >= e) throw RuleError("ValueError: attempt to get argmax of an empty sequence");
    size_t b = s;
    for(size_t i = s; i < e; i++) { if(v[i] != v[i]) return i; if(v[i] > v[b]) b = i; }
    return b;
}
inline size_t np_argmin(const Col &v, size_t s, size_t e) {
    if(s >= e) throw RuleError("ValueError: attempt to get argmin of an empty sequence");
    size_t b = s;
    for(size_t i = s; i < e; i++) { if(v[i] != v[i]) return i; if(v[i] < v[b]) b = i; }
    return b;
}

inline long long hold_break(const Frame &b, const Col &w, double band, long long hold) {
    long long run = 0, last = -1;
    for(size_t i = WARMUP; i < b.size(); i++) {
        if(run >= hold && b.c[i] > w[i] * (1 + band)) { last = (long long)i; run = 0; continue; }
        if(b.c[i] >= w[i] * (1 - band) && b.l[i] <= w[i] * (1 + band)) run++;
        else if(b.c[i] < w[i] * (1 - band)) run = 0;
    }
    return last;
}

inline void flush_reclaim(const Frame &b, const Col &w, double band, long long &reclaim, bool &higher) {
    size_t n = b.size();
    std::vector<bool> under(n);
    for(size_t i = 0; i < n; i++) under[i] = (long long)i >= WARMUP && b.l[i] < w[i] * (1 - band);
    auto run_low = [&](long long end, long long &f, double &low) {
        f = -1;
        for(long long i = 0; i <= end; i++) if(under[(size_t)i]) f = i;
        if(f < 0) return;
        long long k = f;
        while(k - 1 >= 0 && under[(size_t)(k - 1)]) k--;
        low = np_min(b.l, (size_t)k, (size_t)f + 1);
    };
    long long j = (long long)n - 1, f;
    double low;
    reclaim = -1;
    higher = false;
    run_low(j, f, low);
    if(f < 0) return;
    for(size_t x = (size_t)f + 1; x < n; x++) if(b.c[x] >= w[x]) { reclaim = (long long)x; break; }
    long long pf = -1;
    double plow = NaN;
    if(j >= 1) run_low(j - 1, pf, plow);
    higher = pf >= 0 && j - pf <= 5 && b.l[(size_t)j] > plow && b.c[(size_t)j] > b.o[(size_t)j];
}

inline long long abcd_c(const Frame &b, const Col &w, double band) {
    size_t n = b.size();
    if(n < 5) return -1;
    size_t bi = np_argmax(b.h, 0, n);
    if(bi < 1 || bi >= n - 2) return -1;
    double a = np_min(b.l, 0, bi);
    size_t ci = bi + 1 + (np_argmin(b.l, bi + 1, n) - (bi + 1));
    if(b.l[ci] <= a || ci >= n - 1 || b.l[ci] < w[ci] * (1 - band)) return -1;
    long long rev = -1;
    for(size_t j = ci + 1; j < n; j++) if(b.c[j] > b.o[j] && b.c[j] > b.h[j - 1]) { rev = (long long)j; break; }
    return (rev >= 0 && b.l[n - 1] > b.l[ci]) ? rev : -1;
}

inline std::string sub_mode(const J &s, const char *name) {
    J v = attr_or(s, name, J("shadow"));
    std::string x = py_truthy(v) ? lower(strip(py_str(v))) : "shadow";
    return (x == "off" || x == "shadow" || x == "on") ? x : "shadow";
}

// R2 as three verdicts (vwap_core, vwap_chase, vwap_no_reclaim)
inline J vwap_rules(const Sess &sess, const J &s, const J &price) {
    double band = sf(s, "entry_vwap_band_pct") / 100;
    J me = attr(s, "entry_vwap_max_ext_pct");
    double max_ext = py_truthy(me) ? fnum(me, "entry_vwap_max_ext_pct") : 0.0;
    J rb = attr_or(s, "entry_vwap_pattern_bars", J(15));
    long long recent = py_truthy(rb) ? (long long)fnum(rb, "entry_vwap_pattern_bars") : 15;   // int(x or 15)
    std::string chase_mode = max_ext > 0 ? sub_mode(s, "entry_vwap_chase") : "off";
    std::string nr_mode = sub_mode(s, "entry_vwap_no_reclaim");
    std::vector<std::pair<std::string, bool>> rules = {{"vwap_core", true}};
    if(chase_mode != "off") rules.push_back({"vwap_chase", chase_mode == "on"});
    if(nr_mode != "off") rules.push_back({"vwap_no_reclaim", nr_mode == "on"});
    J nums = J::object();
    nums["bars"] = (long long)sess.size();
    J out = J::array();
    if((long long)sess.size() < (long long)sf(s, "entry_vwap_min_bars") || nansum(vol0(sess.f)) <= 0) {
        for(auto &r : rules) {
            J n2 = nums;
            n2["note"] = "no vwap yet";
            out.push_back({{"rule", r.first}, {"would", "allow"}, {"reasons", J::array()}, {"enforce", r.second}, {"numbers", n2}});
        }
        return out;
    }
    const Frame &b = sess.f;
    Col vw = vwaps(b);
    double last = b.c.back(), vwap = vw.back();
    Opt bp = pnum(price);
    double buy = bp && *bp != 0.0 && *bp > 0 ? *bp : last;
    double ext = 100 * (buy / vwap - 1);
    long long n = (long long)sess.size() - 1;
    auto fresh = [&](long long i) { return i >= 0 && n - i < recent; };
    long long hb = hold_break(b, vw, band, (long long)sf(s, "entry_vwap_hold_bars"));
    long long rc;
    bool higher_low;
    flush_reclaim(b, vw, band, rc, higher_low);
    long long ab = abcd_c(b, vw, band);
    bool near = max_ext <= 0 || ext <= max_ext;
    bool pattern = near && (fresh(hb) || fresh(rc) || fresh(ab));
    nums["last"] = py_round(last, 4); nums["buy"] = py_round(buy, 4); nums["vwap"] = py_round(vwap, 4);
    nums["vwap_ext_pct"] = py_round(ext, 2); nums["last_ext_pct"] = py_round(100 * (last / vwap - 1), 2);
    nums["hold_break_ago"] = hb < 0 ? J() : J(n - hb);
    nums["reclaim_ago"] = rc < 0 ? J() : J(n - rc);
    nums["abcd_c_ago"] = ab < 0 ? J() : J(n - ab);
    nums["higher_low"] = higher_low;
    nums["pattern"] = pattern;
    bool under = py_max(buy, last) < vwap * (1 - band);
    std::vector<std::string> core, chase, nr;
    if(!(under || pattern))
        core.push_back("vwap_first_touch: buy " + fmt("%.4g", buy) + " " + fmt("%+.1f", ext) + "% vs the VWAP " +
                       fmt("%.4g", vwap) + " (last " + fmt("%.4g", last) + "), no hold-and-break, flush-and-reclaim or ABCD C in the last " +
                       std::to_string(recent) + " bars");
    if(max_ext > 0 && ext > max_ext)
        chase.push_back("vwap_chase: buy " + fmt("%.4g", buy) + " " + fmt("%.1f", ext) + "% over the VWAP " + fmt("%.4g", vwap) +
                        " (> " + fmt_g(max_ext) + "%)");
    if(under && !higher_low)
        nr.push_back("vwap_no_reclaim: buy " + fmt("%.4g", buy) + " " + fmt("%.1f", ext) + "% under the VWAP " + fmt("%.4g", vwap) +
                     ", no higher low");
    for(auto &r : rules) {
        const auto &why = r.first == "vwap_core" ? core : r.first == "vwap_chase" ? chase : nr;
        out.push_back({{"rule", r.first}, {"would", why.empty() ? "allow" : "refuse"}, {"reasons", why},
                       {"enforce", r.second}, {"numbers", nums}});
    }
    return out;
}

inline J error_verdict(const std::string &rule, const std::exception &e) {
    std::string msg = std::string(e.what()).substr(0, 120);
    return {{"rule", rule}, {"would", "allow"}, {"reasons", J::array()}, {"enforce", false}, {"numbers", {{"error", msg}}}};
}

// The verdicts for one entry; never raises
inline J evaluate(const J &row, const std::string &phase, const J &price, const Frame &m1, const std::string &now,
                  const J &s) {
    J out = J::array();
    Sess sess;
    try {
        sess = session_bars(m1, now, phase);
    } catch(const std::exception &e) {
        sess = Sess();
        out.push_back(error_verdict("bars", e));
    }
    try {
        J r = ext_toxic(row, phase, price, sess, s);
        if(!r.is_null()) { r["enforce"] = true; out.push_back(r); }
    } catch(const std::exception &e) {
        out.push_back(error_verdict("ext_toxic", e));
    }
    try {
        for(auto &v : vwap_rules(sess, s, price)) out.push_back(v);
    } catch(const std::exception &e) {
        out.push_back(error_verdict("vwap_core", e));
    }
    return out;
}

inline std::vector<std::string> tags(const J &verdict) {
    std::vector<std::string> out;
    const J &rs = get(verdict, "reasons");
    if(!py_truthy(rs)) return out;
    for(const auto &r : rs) {
        std::string s = py_str(r);
        std::string first = s.substr(0, s.find(' '));
        while(!first.empty() && first.back() == ':') first.pop_back();
        out.push_back(first);
    }
    return out;
}

inline std::string refusal(const J &verdicts) {
    std::vector<std::string> why;
    for(const auto &v : verdicts) {
        if(!(eq(v, "would", "refuse") && py_truthy(get(v, "enforce")))) continue;
        std::string rs;
        for(const auto &r : get(v, "reasons")) rs += (rs.empty() ? "" : "; ") + py_str(r);
        why.push_back(py_str(get(v, "rule")) + ": " + rs);
    }
    if(why.empty()) return "";
    std::string s = "entry discipline ";
    for(size_t i = 0; i < why.size(); i++) s += (i ? " | " : "") + why[i];
    return s;
}

}  // namespace entry_discipline
}  // namespace otr

#endif
