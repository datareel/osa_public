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

// facts.h: the stock facts the news stack and the trader look up without a request (price, volumes, market cap,
// float, short float, ATR, RSI, the moving average distances, the 52 week high / low, sector, industry, company,
// country) from the files OSA already writes: news/facts/facts.json (the nightly cache), the last SIP run's
// sip_candidates.csv and the newest Finviz overview / technical / ownership tables (later files win). Plus
// tox_flags.finviz_facts, those facts as list row fields.
//
// The C++ production version of python/osa_news/osa_news/facts.py (Facts.files / load / get, number) and
// tox_flags.finviz_facts (the Python files stay the development versions and the reference; tests:
// python/osa_sip/tests/test_trader_facts_cpp.py).

#ifndef OSA_TRADER_FACTS_H
#define OSA_TRADER_FACTS_H

#include <sys/stat.h>

#include <filesystem>
#include <map>

#include "bar_cache.h"
#include "csv_frame.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace facts {

namespace fs = std::filesystem;

// number: '1.5%' -> 0.015, '12,345' -> 12345.0, '' -> none
inline J number(const J &value) {
    if(value.is_null()) return J();
    std::string t = strip(py_str(value)), x;
    for(char c : t) if(c != ',') x += c;
    if(x.empty() || x == "-" || x == "nan" || x == "None") return J();
    double f;
    bool pct = x.back() == '%';
    if(!reg::py_float_str(pct ? x.substr(0, x.size() - 1) : x, f)) return J();
    return pct ? f / 100.0 : f;
}

inline double mtime(const std::string &path) {
    struct stat st;
    if(::stat(path.c_str(), &st) != 0) return 0;
    return double(st.st_mtim.tv_sec) + double(st.st_mtim.tv_nsec) * 1e-9;
}

// newest(pattern): the file matching dir/prefix*suffix with the latest mtime
inline std::string newest(const std::string &dir, const std::string &prefix, const std::string &suffix) {
    std::string best;
    double bt = -1;
    std::error_code ec;
    for(const auto &e : fs::directory_iterator(dir, ec)) {
        std::string n = e.path().filename().string();
        if(n.size() < prefix.size() + suffix.size() || n.rfind(prefix, 0) != 0 || n.compare(n.size() - suffix.size(), suffix.size(), suffix) != 0) continue;
        if(!n.empty() && n[0] == '.') continue;                 // glob skips hidden files
        double t = mtime(e.path().string());
        if(t > bt) { bt = t; best = e.path().string(); }
    }
    return best;
}

inline std::string market_data_dir(const std::string &data) {
    return var_paths::pick(fs::path(data) / "var" / "stock_market_data", fs::path(data) / "proc" / "stock_market_data");
}

inline std::vector<std::string> files(const std::string &data) {
    std::vector<std::string> out = {(fs::path(data) / "news" / "facts" / "facts.json").string(),
                                    (fs::path(data) / "screeners" / "sip" / "reports" / "sip_candidates.csv").string()};
    for(const char *name : {"overview", "technical", "ownership"}) {
        std::string f = newest(market_data_dir(data), std::string("finvizelite_") + name + "_stock_table_", ".csv");
        if(!f.empty()) out.push_back(f);
    }
    std::vector<std::string> keep;
    std::error_code ec;
    for(auto &f : out) if(fs::exists(f, ec)) keep.push_back(f);
    return keep;
}

inline const std::vector<std::pair<std::string, std::string>> &COLUMNS() {
    static const std::vector<std::pair<std::string, std::string>> v = {
        {"Price", "price"}, {"Average Volume", "avg_volume"}, {"Volume", "volume"}, {"Market Cap", "market_cap"},
        {"Shares Float", "float_shares"}, {"Shares Outstanding", "shares_outstanding"}, {"Short Float", "short_float"},
        {"Short Ratio", "short_ratio"}, {"Average True Range", "atr"}, {"Relative Strength Index (14)", "rsi"},
        {"20-Day Simple Moving Average", "sma20_pct"}, {"50-Day Simple Moving Average", "sma50_pct"},
        {"200-Day Simple Moving Average", "sma200_pct"}, {"52-Week High", "high52_pct"}, {"52-Week Low", "low52_pct"},
        {"Change", "change"}, {"Gap", "gap"}, {"Insider Ownership", "insider_own"}, {"Institutional Ownership", "inst_own"},
        {"Sector", "sector"}, {"Industry", "industry"}, {"Company", "company"}, {"Country", "country"},
        {"Close", "price"}, {"Avg_Volume_20", "avg_volume"}, {"Float_Shares", "float_shares"},
        {"Short_Percent_Of_Float", "short_float"}, {"ATR_14", "atr"}, {"RSI_14", "rsi"}};
    return v;
}

// the facts of these files: {SYMBOL: {key: value}} (later files win)
inline J load_files(const std::vector<std::string> &paths) {
    J facts = J::object();
    for(const auto &f : paths) {
        if(f.size() >= 5 && f.compare(f.size() - 5, 5, ".json") == 0) {
            try {
                J doc = pyjson::read_json(f);
                if(!doc.is_object()) continue;
                const J &syms = get(doc, "symbols");
                if(!py_truthy(syms)) continue;
                if(!syms.is_object()) continue;
                for(auto it = syms.begin(); it != syms.end(); ++it) {
                    std::string s = pyjson::py_upper(it.key());
                    if(!facts.contains(s)) facts[s] = J::object();
                    if(!it.value().is_object()) throw RuleError("TypeError: update");
                    for(auto k = it.value().begin(); k != it.value().end(); ++k) facts[s][k.key()] = k.value();
                }
            } catch(const std::exception &) {
                continue;
            }
            continue;
        }
        std::string text;
        if(!csv::read_text(f, text)) continue;
        try { pyjson::decode_utf8(text); } catch(const pyjson::PyError &) { continue; }
        auto rows = csv::rows(text);
        if(rows.empty()) continue;
        const auto &head = rows[0];
        double mt = mtime(f);
        // a column a header names twice: the last one wins (DictReader)
        std::map<std::string, size_t> col;
        for(size_t c = 0; c < head.size(); c++) col[head[c]] = c;
        for(size_t r = 1; r < rows.size(); r++) {
            const auto &row = rows[r];
            auto val = [&](const std::string &name) -> J {
                auto it = col.find(name);
                if(it == col.end()) return J();
                return it->second < row.size() ? J(row[it->second]) : J();
            };
            J tk = val("Ticker");
            std::string sym = pyjson::py_upper(strip(tk.is_string() ? tk.get<std::string>() : ""));
            if(sym.empty()) continue;
            if(!facts.contains(sym)) facts[sym] = J::object();
            J &rec = facts[sym];
            for(const auto &kv : COLUMNS()) {
                if(!col.count(kv.first)) continue;
                J v = val(kv.first);
                if(v.is_null() || v.get<std::string>().empty()) continue;
                bool text_key = kv.second == "sector" || kv.second == "industry" || kv.second == "company" || kv.second == "country";
                J x = text_key ? J(strip(v.get<std::string>())) : number(v);
                if(!x.is_null() && !(x.is_string() && x.get<std::string>().empty())) rec[kv.second] = x;
            }
            rec["_as_of"] = mt;
        }
    }
    return facts;
}

// Facts(data).load(): {SYMBOL: {key: value}} (later files win)
inline J load(const std::string &data) { return load_files(files(data)); }

// tox_flags.finviz_facts: the facts as list row fields
inline J finviz_facts(const J &all, const std::string &ticker) {
    J f = get(all, pyjson::py_upper(ticker));
    J out = J::object();
    if(!f.is_object()) return out;
    for(auto kv : std::vector<std::pair<const char *, const char *>>{{"market_cap", "Market_Cap"}, {"float_shares", "Float_Shares"}, {"country", "Country"},
                                                                    {"high52_pct", "High52_Pct"}, {"volume", "Volume"}, {"avg_volume", "Avg_Volume_3M"},
                                                                    {"shares_outstanding", "Shares_Outstanding"}}) {
        const J &v = get(f, kv.first);
        if(!(v.is_null() || (v.is_string() && v.get<std::string>().empty()))) out[kv.second] = v;
    }
    return out;
}

}  // namespace facts
}  // namespace otr

#endif
