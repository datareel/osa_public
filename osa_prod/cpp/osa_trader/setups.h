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

// setups.h: two entry types of their own and the owner's per-ticker overrides:
//   low_bounce  the session low bounce (P6): a higher low after the session's flush on a premium name
//   candles     the candlestick-only core: a book pattern's entry, stop and target
//   overrides   allow / block / hold a ticker until a time (trading/<api>/<mode>/human/overrides.json)
//
// The C++ production versions of python/osa_sip/osa_sip/broker/low_bounce.py, candles.py and overrides.py (the Python
// files stay the development versions and the reference; tests: python/osa_sip/tests/test_trader_setups_cpp.py).
// The overrides file and the learning cases file are the same files in the same format. candles.pick takes each
// pattern item's use from its 'use' field (the trader passes patterns.signal's use_of answer that way).

#ifndef OSA_TRADER_SETUPS_H
#define OSA_TRADER_SETUPS_H

#include <functional>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>

#include "pandas_lite.h"
#include "strategy.h"

namespace otr {

using strategy::px;

inline double sfv(const J &s, const char *k) { return fnum(attr(s, k), k); }
inline double sf_or0(const J &s, const char *k, double d = 0) {   // float(getattr(s, k, d) or 0)
    J v = attr_or(s, k, J(d));
    return py_truthy(v) ? fnum(v, k) : 0.0;
}

namespace low_bounce {

// Today's regular-session 5 minute bars closed by now (duplicates: the last one; sorted)
inline Frame session5(const Frame &b, const std::string &now) {
    Frame out;
    out.has_volume = b.has_volume;
    if(b.empty()) return out;
    std::map<std::string, size_t> last;                 // a duplicated stamp keeps its last row
    for(size_t i = 0; i < b.size(); i++) last[b.t[i]] = i;
    double t = iso_secs(now);
    std::string day = now.substr(0, 10);
    for(auto &kv : last) {
        size_t i = kv.second;
        double s = iso_secs(b.t[i]);
        double sod = s - std::floor(s / 86400.0) * 86400.0;
        if(b.date(i) != day || sod < 9.5 * 3600 || sod >= 16 * 3600 || s + 300 > t) continue;
        out.push(b.t[i], b.o[i], b.h[i], b.l[i], b.c[i], b.v[i]);
    }
    return out;
}

// The trigger when the LAST closed bar is a higher-low trigger, else null
inline J trigger(const Frame &day) {
    if(day.size() < 2) return J();
    bool have_low = false, have_flush = false;
    double low = 0, flow = 0, fhigh = 0;
    J hit;
    for(size_t i = 0; i < day.size(); i++) {
        hit = J();
        if(have_flush && day.l[i] > flow && day.c[i] > fhigh) {
            hit = {{"bar", day.t[i].substr(11, 5)}, {"flush_low", flow}, {"flush_high", fhigh}, {"close", day.c[i]},
                   {"session_low", have_low ? J(low) : J()}};
            have_flush = false;
        }
        if(!have_low || day.l[i] < low) {
            low = day.l[i];
            have_low = true;
            flow = low;
            fhigh = day.h[i];
            have_flush = true;
        }
    }
    return hit;
}

inline Opt rth_vwap(const Frame &day) {
    if(day.empty() || !day.has_volume) return Opt();
    Col v(day.size()), tv(day.size());
    for(size_t i = 0; i < day.size(); i++) v[i] = day.v[i] == day.v[i] ? day.v[i] : 0.0;
    double vs = nansum(v);
    if(vs <= 0) return Opt();
    for(size_t i = 0; i < day.size(); i++) tv[i] = (day.h[i] + day.l[i] + day.c[i]) / 3 * v[i];
    return nansum(tv) / vs;
}

inline J levels(double last, const J &s, Opt vwap = Opt()) {
    double entry = px(last * (1 + sfv(s, "low_bounce_entry_pad_pct") / 100));
    double stop_usd = sfv(s, "low_bounce_stop_usd");
    double stop = px(entry - stop_usd);
    double tgt = px(entry + sfv(s, "low_bounce_target_usd"));
    J mode = attr_or(s, "low_bounce_target", J("usd"));
    if(mode.is_string() && mode.get<std::string>() == "vwap" && vwap && *vwap != 0.0) {
        double v = px(*vwap - sfv(s, "low_bounce_vwap_offset_cents") / 100);
        if(v > entry) tgt = v;
    }
    return {{"Buy_Start", entry}, {"Add_Price", entry}, {"Stop_Exit", stop}, {"Sell_Target_1", tgt}, {"Sell_Target_2", tgt},
            {"Reward_Risk", stop_usd > 0 ? J(py_round((tgt - entry) / stop_usd, 2)) : J()}};
}

}  // namespace low_bounce

namespace candles {

inline std::string book_ref(const J &item) {
    const J &br = get(item, "book_ref");
    if(py_truthy(br)) return py_str(br);
    static const std::map<std::string, std::string> REFS = {
        {"hammer", "Aziz-HTDTL 1.7; Aziz-ATDT 1.4"}, {"dragonfly_doji", "Aziz-HTDTL 1.7; Aziz-ATDT 1.4"},
        {"bull_engulfing", "Aziz-ATDT 1.5"}, {"abcd_bull", "Aziz-HTDTL 2.1; Aziz-ATDT 2.3"},
        {"abcd_bull_reversal", "Aziz-HTDTL 2.1; Aziz-ATDT 2.3"}, {"bull_flag", "Aziz-HTDTL 2.2; Aziz-ATDT 2.6; QSG 2.10"},
        {"bull_pennant", "Aziz-HTDTL 2.2; Aziz-ATDT 2.6"}, {"bottom_reversal", "Aziz-HTDTL 3.3; Aziz-ATDT 3.10"},
        {"vwap_reclaim", "Aziz-ATDT 3.3; Aziz-ATDT 3.5"}, {"vwap_bounce", "Aziz-HTDTL 3.6; Aziz-ATDT 3.2"},
        {"orb_break_up", "Aziz-HTDTL 3.9; Aziz-ATDT 3.1"}, {"hod_break", "Aziz-HTDTL 3.12; Aziz-ATDT 3.14"},
        {"premarket_high_break", "Aziz-HTDTL 2.4; Aziz-ATDT 3.9"}, {"support_bounce", "Aziz-HTDTL 3.7"},
        {"ema9_pullback", "Aziz-HTDTL 3.5; QSG 3.9"}, {"ema20_pullback", "Aziz-HTDTL 3.5; QSG 3.9"},
        {"double_bottom", "QSG 2.8"}, {"inverse_head_shoulders", "QSG 3.2"}, {"ascending_triangle", "QSG 3.7"},
        {"symmetric_triangle_up", "QSG 3.7"}, {"prior_high_break", "QSG 3.13"}};
    std::string name = py_truthy(get(item, "name")) ? py_str(get(item, "name")) : "";
    auto it = REFS.find(name);
    return it == REFS.end() ? "" : it->second;
}

inline Opt trigger(const J &item) {
    if(item.contains("entry")) return num(item["entry"]);
    for(const char *k : {"level", "price"}) {
        Opt v = num(get(item, k));
        if(v && *v != 0.0) return v;
    }
    return Opt();
}

inline J pick(const J &items, Opt last, const J &s, const std::function<std::string(const J &)> &use_of = nullptr) {
    if(!last) return J();
    J srcv = attr_or(s, "candle_rule_source", J("book_or_general"));
    std::string source = py_truthy(srcv) ? py_str(srcv) : "";
    J mrr = attr_or(s, "candle_min_reward_risk", J(0));
    double min_rr = py_truthy(mrr) ? fnum(mrr, "candle_min_reward_risk") : 0.0;
    const J *best = nullptr;
    double best_score = 0;
    if(!items.is_array()) return J();
    for(const auto &i : items) {
        if(!eq(i, "direction", "long") || (use_of ? use_of(i) != "entry" : !eq(i, "use", "entry")) || book_ref(i).empty()) continue;
        std::string rs = py_truthy(get(i, "rule_source")) ? py_str(get(i, "rule_source")) : "";
        if(source == "book_only" && rs != "book") continue;
        if(source == "book_entry" && !(rs == "book" || rs.rfind("entry book", 0) == 0)) continue;
        Opt t = trigger(i);
        std::string er = py_truthy(get(i, "entry_rule")) ? py_str(get(i, "entry_rule")) : "";
        if(!t || (*last < *t && er != "close")) continue;
        Opt rr = num(get(i, "reward_risk"));
        if(rr && *rr < min_rr) continue;
        double sc = py_truthy(get(i, "score")) ? fnum(get(i, "score"), "score") : 0.0;
        if(!best || sc > best_score) { best = &i; best_score = sc; }
    }
    return best ? *best : J();
}

inline J levels(const J &item, double last, const J &s) {
    double buy = px(last * (1 + sf_or0(s, "candle_entry_pad_pct") / 100));
    Opt st = num(get(item, "stop"));
    if(!st || *st == 0.0) st = num(get(item, "pattern_stop"));
    double floor = buy * (1 - sf_or0(s, "candle_min_stop_pct") / 100);
    double stop;
    if(!st || *st == 0.0 || *st >= buy) {
        J fb = attr(s, "candle_fallback_stop_pct");
        stop = buy * (1 - (py_truthy(fb) ? fnum(fb, "fb") : 20.0) / 100);
    } else stop = *st;
    stop = px(py_min(stop, floor));
    Opt tg = num(get(item, "target"));
    double target = (!tg || *tg == 0.0 || *tg <= buy) ? buy + 2 * (buy - stop) : *tg;
    target = px(target);
    return {{"Buy_Start", buy}, {"Add_Price", buy}, {"Stop_Exit", stop}, {"Sell_Target_1", target}, {"Sell_Target_2", target},
            {"Reward_Risk", buy > stop ? J(py_round((target - buy) / (buy - stop), 2)) : J()}};
}

inline J row(const J &base, const std::string &ticker, const J &item, double last, const J &s, const std::string &day,
             const J &phase) {
    J out = base.is_object() ? base : J::object();
    J lv = levels(item, last, s);
    for(auto it = lv.begin(); it != lv.end(); ++it) out[it.key()] = *it;
    std::string name = py_str(get(item, "name")) + "@" + py_str(get(item, "tf"));
    auto or_else = [&](const char *k) { return py_truthy(get(base, k)) ? get(base, k) : J(last); };
    J add = {{"Ticker", ticker}, {"Model", "candle"}, {"Session_Day", day}, {"Session_Phase", phase},
             {"Day_Trade_Score", 100.0}, {"Session_Score", 100.0}, {"Direction", "Bullish"}, {"Intraday_Trend", "Bullish"},
             {"Entry_Style", "Full size"}, {"Entry_State", "Candle: " + name}, {"Peak_Broken", false}, {"Higher_Low", true},
             {"Intraday_Last", last}, {"Reference_Price", or_else("Reference_Price")}, {"Close", or_else("Close")},
             {"Pattern_Names", name}, {"Pattern_Signal", get(item, "score")}, {"Book_Ref", book_ref(item)},
             {"Rule_Source", py_truthy(get(item, "rule_source")) ? get(item, "rule_source")
                                                                 : J(py_truthy(get(item, "book_ref")) ? "book" : "map")},
             {"Entry_Rule", py_truthy(get(item, "entry_rule")) ? get(item, "entry_rule") : J("")},
             {"Stop_Rule", py_truthy(get(item, "stop_rule")) ? get(item, "stop_rule") : J("")},
             {"Target_Rule", py_truthy(get(item, "target_rule")) ? get(item, "target_rule") : J("")}};
    for(auto it = add.begin(); it != add.end(); ++it) out[it.key()] = *it;
    return out;
}

inline Opt in_range(const J &r, const J &s) {
    for(const char *k : {"Intraday_Last", "Price", "Close", "Reference_Price", "Buy_Start"}) {
        Opt p = num(get(r, k));
        if(p && *p != 0.0) {
            if(sfv(s, "candle_min_price") <= *p && *p <= sfv(s, "candle_max_price")) return p;
            return Opt();
        }
    }
    return Opt();
}

const double RISK_OFF = 1e12;
inline double risk_cap(const J &s) {
    double r = sf_or0(s, "max_risk_per_trade");
    return (0 < r && r < RISK_OFF) ? r : RISK_OFF;
}
inline long long shares(const J &row, const J &s) {
    J cs = attr(s, "candle_shares");
    long long n = py_truthy(cs) ? (long long)fnum(cs, "candle_shares") : 0;
    Opt buy = num(get(row, "Buy_Start")), stop = num(get(row, "Stop_Exit"));
    double cap = risk_cap(s);
    if(cap < RISK_OFF && buy && *buy != 0.0 && stop && *buy > *stop) n = std::min(n, (long long)py_floordiv(cap, *buy - *stop));
    return std::max(0LL, n);
}

// The Alpaca SIP gainers scan's rows (passed only), or []
inline J gainers(const std::string &data_dir) {
    std::ifstream f(std::filesystem::path(data_dir) / "screeners" / "sip" / "gainers" / "alpaca_gainers.json");
    if(!f) return J::array();
    std::stringstream ss;
    ss << f.rdbuf();
    J doc;
    J out = J::array();
    if(!reg::loads(ss.str(), doc) || !doc.is_object()) return out;
    const J &rows = get(doc, "rows");
    if(!py_truthy(rows) || !rows.is_array()) return out;
    for(const auto &r : rows) {
        if(!r.is_object()) return J::array();
        bool passed = r.contains("Passed") ? py_truthy(r["Passed"]) : true;
        if(py_truthy(get(r, "Ticker")) && passed) out.push_back(r);
    }
    return out;
}

}  // namespace candles

namespace overrides {

namespace fs = std::filesystem;

inline fs::path path(const std::string &mode_dir) { return fs::path(mode_dir) / "human" / "overrides.json"; }

// datetime.fromisoformat(text).replace(tzinfo=None) -> seconds (throws on what fromisoformat refuses)
inline double iso_naive(const std::string &text) {
    static const std::regex re(
        R"(^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2})(?::?(\d{2})(?::?(\d{2})(?:[.,](\d{1,6}))?)?)?)?(?:Z|[+-]\d{2}(?::?\d{2}(?::?\d{2})?)?)?$)");
    std::smatch m;
    if(!std::regex_match(text, m, re)) throw RuleError("ValueError: Invalid isoformat string: " + text);
    int Y = std::stoi(m[1]), Mo = std::stoi(m[2]), D = std::stoi(m[3]);
    int H = m[4].matched ? std::stoi(m[4]) : 0, Mi = m[5].matched ? std::stoi(m[5]) : 0, S = m[6].matched ? std::stoi(m[6]) : 0;
    if(Mo < 1 || Mo > 12 || D < 1 || D > 31 || H > 23 || Mi > 59 || S > 59) throw RuleError("ValueError: bad isoformat " + text);
    double s = days_from_civil(Y, Mo, D) * 86400.0 + H * 3600.0 + Mi * 60.0 + S;
    if(m[7].matched) { std::string f = m[7].str(); while(f.size() < 6) f += '0'; s += std::stoll(f) / 1e6; }
    return s;
}
// datetime.isoformat(): microseconds only when non-zero
inline std::string isoformat(long long micros_since_epoch) {
    long long secs = micros_since_epoch / 1000000, us = micros_since_epoch % 1000000;
    if(us < 0) { us += 1000000; secs -= 1; }
    std::string s = secs_iso(double(secs));
    if(us) { char b[16]; snprintf(b, sizeof(b), ".%06lld", us); s += b; }
    return s;
}

inline J read_doc(const std::string &mode_dir, bool &ok) {
    ok = false;
    std::ifstream f(path(mode_dir));
    if(!f) return J();
    std::stringstream ss;
    ss << f.rdbuf();
    J doc;
    if(!reg::loads(ss.str(), doc)) return J();
    ok = true;
    return doc;
}

// The overrides still in force at now (naive Eastern); {} on any problem
inline J load(const std::string &mode_dir, const std::string &now) {
    bool ok;
    J doc = read_doc(mode_dir, ok);
    J out = J::object();
    if(!ok || !doc.is_object()) return out;
    double t = iso_secs(now);
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        const J &o = *it;
        double until;
        try {
            if(!o.is_object()) continue;      // o.get on a non-dict: AttributeError, skipped
            until = iso_naive(py_str(get(o, "until")));
        } catch(const std::exception &) {
            continue;
        }
        std::string action = get(o, "action").is_string() ? get(o, "action").get<std::string>() : "";
        if((action == "allow" || action == "block" || action == "hold") && until > t) out[upper(it.key())] = o;
    }
    return out;
}

inline void write_doc(const std::string &mode_dir, const J &doc) {
    fs::path p = path(mode_dir);
    fs::create_directories(p.parent_path());
    fs::path tmp = p.parent_path() / (p.filename().string() + ".tmp");
    { std::ofstream o(tmp); o << reg::dumps(doc) << "\n"; }
    fs::rename(tmp, p);
}

inline void learn(const std::string &data_dir, const J &c) {
    fs::path p = fs::path(data_dir) / "news" / "learn_cases" / "overrides.jsonl";
    fs::create_directories(p.parent_path());
    std::ofstream o(p, std::ios::app);
    o << dumps_tight(c) << "\n";
}

inline J set_override(const std::string &data_dir, const std::string &mode_dir, const std::string &ticker,
                      const std::string &action, double minutes, const std::string &reason, const std::string &actor,
                      const std::string &now) {
    if(action != "allow" && action != "block" && action != "hold")
        throw RuleError("ValueError: action must be one of allow, block, hold");
    if(!(0 < minutes && minutes <= 7 * 24 * 60)) throw RuleError("ValueError: minutes must be over 0 and at most a week");
    long long now_us = (long long)std::llround(iso_secs(now) * 1e6);
    long long until_us = now_us + (long long)std::nearbyint(minutes * 60.0 * 1e6);
    std::string t = upper(strip(ticker));
    J o = {{"action", action}, {"until", isoformat(until_us)}, {"reason", reason}, {"actor", actor}, {"set", isoformat(now_us)}};
    bool ok;
    J doc = read_doc(mode_dir, ok);
    if(!ok || !doc.is_object()) doc = J::object();
    doc[t] = o;
    write_doc(mode_dir, doc);
    J c = {{"type", "override"}, {"label", action}, {"ticker", t}};
    for(auto it = o.begin(); it != o.end(); ++it) c[it.key()] = *it;
    c["mode_dir"] = mode_dir;
    learn(data_dir, c);
    return o;
}

inline bool clear(const std::string &data_dir, const std::string &mode_dir, const std::string &ticker,
                  const std::string &actor, const std::string &now) {
    std::string t = upper(strip(ticker));
    bool ok;
    J doc = read_doc(mode_dir, ok);
    if(!ok || !doc.is_object() || !doc.contains(t)) return false;
    J old = doc[t];
    doc.erase(t);
    write_doc(mode_dir, doc);
    learn(data_dir, {{"type", "override"}, {"label", "clear"}, {"ticker", t}, {"was", old}, {"actor", actor},
                     {"set", isoformat((long long)std::llround(iso_secs(now)) * 1000000)}, {"mode_dir", mode_dir}});
    return true;
}

}  // namespace overrides
}  // namespace otr

#endif
