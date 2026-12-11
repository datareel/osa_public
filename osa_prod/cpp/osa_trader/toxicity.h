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

// toxicity.h: the toxicity score (0 clean to 100 toxic, from the list row's fields and its news text), the China
// small cap test and the day-only rule.
//
// The C++ production version of python/osa_sip/osa_sip/toxicity.py (the Python file stays the development version
// and the reference; tests: python/osa_sip/tests/test_trader_china_timing_cpp.py and test_trader_toxicity_cpp.py).
// Pure: no fetch, the score never raises.

#ifndef OSA_TRADER_TOXICITY_H
#define OSA_TRADER_TOXICITY_H

#include <map>
#include <regex>
#include <tuple>

#include "csv_frame.h"
#include "human.h"
#include "news_gate.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace toxicity {

// float(str(v).replace(',', '').replace('%', '')) when v is not None / '', NaN -> none
inline Opt num(const J &v) {
    if(v.is_null() || (v.is_string() && v.get<std::string>().empty())) return Opt();
    std::string s = py_str(v), t;
    for(char c : s) if(c != ',' && c != '%') t += c;
    double f;
    if(!reg::py_float_str(t, f)) return Opt();
    if(std::isnan(f)) return Opt();
    return f;
}

inline bool is_china(const J &value, bool edgar) {
    std::string v = strip(py_truthy(value) ? py_str(value) : "");
    std::string lo = lower(v);
    if(v.empty() || lo == "nan" || lo == "none" || lo == "null" || lo == "-") return false;
    std::string up = upper(v);
    if(edgar ? (up == "F4" || up == "K3") : (up == "CN" || up == "HK" || up == "CHN" || up == "HKG")) return true;
    for(const char *n : {"china", "hong kong", "macau", "macao", "people's republic of china", "prc"}) if(lo == n) return true;
    for(const char *n : {"china", "hong kong", "macau", "macao"}) if(lo.find(n) != std::string::npos) return true;
    return false;
}

// str.title()
inline std::string title(const std::string &s) {
    std::string o;
    bool prev_alpha = false;
    for(char c : s) {
        bool alpha = std::isalpha((unsigned char)c);
        if(alpha) o += char(prev_alpha ? std::tolower((unsigned char)c) : std::toupper((unsigned char)c));
        else o += c;
        prev_alpha = alpha;
    }
    return o;
}

inline std::string china_where(const J &row_in) {
    J row = py_truthy(row_in) ? row_in : J::object();
    std::vector<std::string> hits;
    for(const char *k : {"Country", "EDGAR_Business_Country", "EDGAR_Mail_Country"})
        if(is_china(get(row, k), std::string(k).rfind("EDGAR_", 0) == 0)) hits.push_back(std::string(k) + " " + py_str(get(row, k)));
    if(hits.empty()) return "";
    std::string inc;
    for(const char *k : {"Country", "EDGAR_Inc_State"}) {
        if(k[0] == 'E') inc += " ";
        inc += py_truthy(get(row, k)) ? py_str(get(row, k)) : "";
    }
    inc = lower(inc);
    std::string off;
    for(const char *n : {"cayman islands", "british virgin islands", "virgin islands, british", "bvi", "bermuda"})
        if(inc.find(n) != std::string::npos) { off = n; break; }
    std::string out = off.empty() ? "" : title(off) + " holding, ";
    for(size_t i = 0; i < hits.size(); i++) out += (i ? ", " : "") + hits[i];
    return out;
}

inline Opt market_cap(const J &row) {
    Opt cap = num(py_truthy(row) ? get(row, "Market_Cap") : J());
    if(!cap || *cap <= 0) return Opt();
    return *cap < 1e5 ? *cap * 1e6 : *cap;
}

inline std::string china_small_cap(const J &row) {
    try {
        std::string where = china_where(row);
        if(where.empty()) return "";
        Opt cap = market_cap(row);
        if(cap && *cap >= 300e6) return "";
        return "China small cap (" + where + "; market cap " + (cap ? "$" + fmt("%.0f", *cap / 1e6) + "M" : std::string("unknown")) + ")";
    } catch(...) {
        return "";
    }
}


// A gain as percent: 0.29 and 29 both mean +29 %
inline Opt pct(const J &v) {
    Opt x = num(v);
    if(!x) return Opt();
    return (std::fabs(*x) <= 5 && py_str(v).find('%') == std::string::npos) ? *x * 100 : *x;
}

// The 52 week high: High_52W (a price) or High52_Pct (the price's distance from it)
inline Opt high52(const J &row, Opt price) {
    Opt hi = num(get(row, "High_52W"));
    if(hi && *hi != 0.0 && *hi > 0) return hi;
    Opt p = num(get(row, "High52_Pct"));
    if(p && price && *price != 0.0) {
        double q = std::fabs(*p) > 1.5 ? *p / 100 : *p;
        if(-1 < q && q <= 0) return *price / (1 + q);
    }
    return Opt();
}

// ('' | 'reverse split <date> <factor>' | '?') when Last_Split_Date is within 12 months and the factor a reverse one
inline std::string reverse_split(const J &row, long long today) {
    std::string d = strip(py_truthy(get(row, "Last_Split_Date")) ? py_str(get(row, "Last_Split_Date")) : "");
    std::string f = strip(py_truthy(get(row, "Last_Split_Factor")) ? py_str(get(row, "Last_Split_Factor")) : "");
    if(d.empty() || lower(d) == "nan" || lower(d) == "none") return "?";
    long long us;
    std::string d10 = news_gate::cp_slice(d, 0, 10);
    static const std::regex date_only(R"(^\d{4}-?\d{2}-?\d{2}$)");
    if(!std::regex_match(d10, date_only) || !human::from_iso(d10, us, false)) return "?";
    long long day = news_gate::floordiv(us, 86400000000LL);
    static const std::regex re(R"(^\s*([\d.]+)\s*(?::|/|-for-|for)\s*([\d.]+)\s*$)", std::regex::icase);
    std::smatch m;
    if(!std::regex_match(f, m, re)) return "";
    double a, b;
    if(!reg::py_float_str(m[1].str(), a) || !reg::py_float_str(m[2].str(), b)) throw RuleError("ValueError: could not convert string to float");
    if(a >= b) return "";
    if(0 <= today - day && today - day <= 365) return "reverse split " + civil_date(day) + " " + f;
    return "";
}

inline const std::vector<std::pair<std::string, double>> &DEFAULT_POINTS() {
    static const std::vector<std::pair<std::string, double>> v{{"cap_5m", 10}, {"high52", 10}, {"neg_eps", 10}, {"reverse_split", 15},
                                                               {"split_likely", 10}, {"eps_over_price", 30}, {"unknown", 60},
                                                               {"hard_flag", 60}, {"china_small_cap", 40}};
    return v;
}

// {name: points} from the tox_points_<name> settings (the defaults for what they lack)
inline J points_from(const J &s) {
    J out = J::object();
    for(auto &kv : DEFAULT_POINTS())
        out[kv.first] = s.is_null() ? kv.second : fnum(attr_or(s, ("tox_points_" + kv.first).c_str(), J(kv.second)), "points");
    return out;
}

struct Hit { std::string name; double points; std::string why; };

// [(name, points, reason)] of the score's inputs
inline std::vector<Hit> components(const J &row, const std::string &text, long long today, const J &points = J()) {
    std::map<std::string, double> pts;
    for(auto &kv : DEFAULT_POINTS()) pts[kv.first] = kv.second;
    if(points.is_object()) for(auto it = points.begin(); it != points.end(); ++it) pts[it.key()] = fnum(it.value(), "points");
    std::vector<Hit> hits;
    auto add = [&](const std::string &n, double p, const std::string &w) { if(p != 0.0) hits.push_back({n, p, w}); };
    Opt price = num(get(row, "Price"));
    if(!price || *price == 0.0) price = num(get(row, "Close"));
    if(!price || *price == 0.0) price = num(get(row, "Reference_Price"));
    if(price && *price > 0)
        for(auto lp : {std::pair<int, int>{1, 25}, {2, 15}, {5, 5}})
            if(*price < lp.first) { add("price", lp.second, "price under $" + std::to_string(lp.first)); break; }
    Opt cap = num(get(row, "Market_Cap"));
    if(cap && *cap > 0) {
        double c = *cap < 1e5 ? *cap * 1e6 : *cap;
        if(c < 50e6) {
            add("market_cap", 20, "market cap under $50M");
            if(c < 5e6) add("cap_5m", pts["cap_5m"], "market cap under $5M");
        } else if(c < 300e6) add("market_cap", 10, "market cap under $300M");
    }
    Opt fl = num(get(row, "Float_Shares"));
    if(!fl || *fl == 0.0) fl = num(get(row, "Shares_Float"));
    if(fl && 0 < *fl) {
        double x = *fl < 1e4 ? *fl * 1e6 : *fl;
        if(x < 2e6) add("float", 5, "float under 2M");
    }
    Opt hi = (price && *price != 0.0) ? high52(row, price) : Opt();
    if(hi && *hi != 0.0 && price && *price != 0.0 && *price < 0.05 * *hi)
        add("high52", pts["high52"], "price " + fmt("%.1f", 100 * *price / *hi) + "% of the 52w high");
    Opt eps = num(get(row, "EPS_TTM"));
    if(eps && *eps < 0 && price && 0 < *price && *price < 1) add("neg_eps", pts["neg_eps"], "negative EPS under $1");
    if(eps && *eps < 0 && price && *price != 0.0 && std::fabs(*eps) > *price)
        add("eps_over_price", pts["eps_over_price"], "EPS " + fmt_g(*eps) + " larger than the price");
    std::string split = reverse_split(row, today);
    if(!split.empty() && split != "?") add("reverse_split", pts["reverse_split"], split);
    else if(split == "?" && hi && *hi != 0.0 && price && *price != 0.0 && *price < 0.01 * *hi)
        add("split_likely", pts["split_likely"], "reverse split likely (52w high)");
    std::vector<double> gains;
    for(Opt g : {pct(get(row, "Gainer_Change")), pct(get(row, "Change")), num(get(row, "Runner_Gain_Pct"))}) if(g) gains.push_back(*g);
    if(!gains.empty()) {
        double mv = gains[0];
        for(double g : gains) if(g > mv) mv = g;
        if(mv >= 50) add("move", mv >= 100 ? 15 : 10, "up " + fmt("%.0f", mv) + "%");
    }
    std::string country = strip(py_truthy(get(row, "Country")) ? py_str(get(row, "Country")) : "");
    std::string cl = lower(country);
    if(cl == "nan" || cl == "none" || cl == "null" || cl == "-") country = "";
    std::string cu = upper(country);
    if(!country.empty() && !(cu == "USA" || cu == "US" || cu == "UNITED STATES")) add("non_us", 10, "non-US (" + country + ")");
    std::string china = china_small_cap(row);
    if(!china.empty()) add("china_small_cap", pts["china_small_cap"], china);
    const J &sfv = get(row, "Short_Percent_Of_Float");
    Opt sfp = (sfv.is_null() || (sfv.is_string() && sfv.get<std::string>().empty())) ? Opt() : pct(sfv);
    if(sfp && *sfp >= 30) add("short_float", 5, "short float " + fmt("%.0f", *sfp) + "%");
    std::string words = text;
    for(const char *k : {"News_Hot_Title", "News_Title", "News_Headline", "Headline", "title", "Reasons", "News"}) {
        const J &v = get(row, k);
        words += " " + (py_truthy(v) ? py_str(v) : std::string());
    }
    static const std::vector<std::tuple<double, std::string, std::regex>> NEWS = {
        {50, "bankruptcy", std::regex(R"(\b(bankrupt\w*|chapter\s*11|chapter\s*7)\b)", std::regex::icase)},
        {40, "dilution", std::regex(R"(\b(offering|registered direct|at[- ]the[- ]market|ATM program|private placement|warrants?|dilut\w*|shelf registration|S-1|F-1|S-3|F-3|424B\d?)\b)", std::regex::icase)},
        {30, "listing risk", std::regex(R"(\b(reverse (stock )?split|delist\w*|deficiency notice|minimum bid|nasdaq notice|non-?compliance|going concern)\b)", std::regex::icase)}};
    for(const auto &nw : NEWS) {
        std::smatch m;
        if(std::regex_search(words, m, std::get<2>(nw))) {
            std::string n = std::get<1>(nw);
            std::replace(n.begin(), n.end(), ' ', '_');
            add("news_" + n, std::get<0>(nw), "news: " + std::get<1>(nw) + " (" + m[0].str() + ")");
        }
    }
    return hits;
}

// (0-100, [reasons]); never raises
inline std::pair<long long, std::vector<std::string>> score(const J &row, const std::string &text, long long today, const J &points = J()) {
    try {
        auto hits = components(row, text, today, points);
        std::vector<double> ps;
        std::vector<std::string> why;
        for(auto &h : hits) { ps.push_back(h.points); why.push_back(h.why); }
        double total = ps.empty() ? 0.0 : py_sum(ps);
        long long t = (long long)total;
        return {std::max(0LL, std::min(100LL, t)), why};
    } catch(...) {
        return {0, {}};
    }
}

inline J annotate(const J &row, const std::string &text, long long today) {
    auto sc = score(row, text, today);
    std::string why;
    for(size_t i = 0; i < sc.second.size(); i++) why += (i ? "; " : "") + sc.second[i];
    J out = row.is_object() ? row : J::object();
    out["Toxicity"] = sc.first;
    out["Toxicity_Reasons"] = why;
    if(sc.first) {
        std::string list;
        for(size_t i = 0; i < sc.second.size(); i++) list += (i ? ", " : "") + sc.second[i];
        std::string tag = "toxicity " + std::to_string(sc.first) + (sc.second.empty() ? "" : " (" + list + ")");
        std::string prev = strip(py_truthy(get(row, "Tech_Reasons")) ? py_str(get(row, "Tech_Reasons")) : "");
        if(prev.find("toxicity ") == std::string::npos) out["Tech_Reasons"] = prev.empty() ? tag : prev + "; " + tag;
    }
    return out;
}

inline bool day_only(const J &s, const J &tox) {
    if(!py_truthy(attr_or(s, "toxicity_day_only", J(false))) || tox.is_null()) return false;
    J th = attr_or(s, "toxicity_threshold", J(60));
    return fnum(tox, "tox") >= (py_truthy(th) ? fnum(th, "threshold") : 60.0);
}

// {ticker: row} from the list files given (the first file a ticker is in wins); DictReader rows (text values)
inline J lookup(const std::vector<std::string> &paths) {
    J out = J::object();
    for(const auto &p : paths) {
        std::string text;
        if(!csv::read_text(p, text)) continue;
        try { pyjson::decode_utf8(text); } catch(const pyjson::PyError &) { continue; }
        auto rows = csv::rows(text);
        if(rows.empty()) continue;
        const auto &head = rows[0];
        for(size_t r = 1; r < rows.size(); r++) {
            J d = J::object();
            for(size_t c = 0; c < head.size(); c++) d[head[c]] = c < rows[r].size() ? J(rows[r][c]) : J();
            std::string t = pyjson::py_upper(strip(d.contains("Ticker") && d["Ticker"].is_string() ? d["Ticker"].get<std::string>() : ""));
            if(!t.empty() && !out.contains(t)) out[t] = d;
        }
    }
    return out;
}

}  // namespace toxicity
}  // namespace otr

#endif
