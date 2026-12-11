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

// csv_frame.h: pd.read_csv(path).to_dict(orient='records') for the trader's list files (sip_daytrade_*.csv).
//
// Per column: int64 when every field is an integer and none is missing, else float64 when every present field is a
// number (pandas' precise_xstrtod; missing words NaN), else bool for True / False words, else text (missing NaN); an
// empty column is float64 NaN. A first row longer than the header puts its leading fields in the index (dropped). The same rules as cpp/osa_sip_validate/validate_py.h read_frame (parity tested on the
// SIP run's CSVs), kept here without that header's dependencies. Tests: python/osa_sip/tests/test_trader_short_cpp.py.

#ifndef OSA_TRADER_CSV_FRAME_H
#define OSA_TRADER_CSV_FRAME_H

#include <cmath>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "trader_py.h"

namespace otr {
namespace csv {

inline double nan_() { return std::numeric_limits<double>::quiet_NaN(); }

inline std::vector<std::vector<std::string>> rows(const std::string &text) {
    std::vector<std::vector<std::string>> out;
    std::vector<std::string> rec;
    std::string f;
    bool q = false, any = false;
    for(size_t i = 0; i < text.size(); i++) {
        char ch = text[i];
        if(q) { if(ch == '"') { if(i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; } else q = false; } else f += ch; continue; }
        if(ch == '"') { q = true; any = true; }
        else if(ch == ',') { rec.push_back(f); f.clear(); any = true; }
        else if(ch == '\r') {}
        else if(ch == '\n') { rec.push_back(f); f.clear(); if(!(rec.size() == 1 && rec[0].empty())) out.push_back(rec); rec.clear(); any = false; }
        else { f += ch; any = true; }
    }
    if(any || !f.empty() || !rec.empty()) { rec.push_back(f); out.push_back(rec); }
    return out;
}

// pandas' tokenizer.c precise_xstrtod (NaN when not a number)
inline double xstrtod(const std::string &text) {
    static double e[309];
    static bool init = false;
    if(!init) { e[0] = 1.0; for(int i = 1; i < 309; i++) e[i] = std::strtod(("1e" + std::to_string(i)).c_str(), nullptr); init = true; }
    const char *p = text.c_str();
    while(*p == ' ' || *p == '\t') p++;
    bool neg = false;
    if(*p == '-') { neg = true; p++; } else if(*p == '+') p++;
    double number = 0;
    int exponent = 0, digits = 0, decimals = 0;
    const int max_digits = 17;
    while(*p >= '0' && *p <= '9') { if(digits < max_digits) { number = number * 10. + (*p - '0'); digits++; } else exponent++; p++; }
    if(*p == '.') {
        p++;
        while(digits < max_digits && *p >= '0' && *p <= '9') { number = number * 10. + (*p - '0'); p++; digits++; decimals++; }
        if(digits >= max_digits) while(*p >= '0' && *p <= '9') p++;
        exponent -= decimals;
    }
    if(digits == 0) return nan_();
    if(neg) number = -number;
    if(*p == 'e' || *p == 'E') {
        p++;
        bool en = false;
        if(*p == '-') { en = true; p++; } else if(*p == '+') p++;
        if(!(*p >= '0' && *p <= '9')) return nan_();
        int n = 0;
        while(*p >= '0' && *p <= '9') { n = n * 10 + (*p - '0'); p++; }
        exponent += en ? -n : n;
    }
    while(*p == ' ' || *p == '\t') p++;
    if(*p) return nan_();
    if(exponent > 308) return neg ? -HUGE_VAL : HUGE_VAL;
    if(exponent > 0) number *= e[exponent];
    else if(exponent < -308) { if(exponent < -616) number = 0.; else { number /= e[-308 - exponent]; number /= e[308]; } }
    else number /= e[-exponent];
    return number;
}

inline bool default_na(const std::string &s) {
    static const std::set<std::string> na = {"", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan",
                                             "1.#IND", "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a",
                                             "nan", "null"};
    return na.count(s) > 0;
}
inline bool is_int_text(const std::string &s) {
    static const std::regex re("^[+-]?[0-9]+$");
    return std::regex_match(s, re) && s.size() < 19;
}
inline int bool_text(const std::string &s) {
    if(s == "True" || s == "TRUE" || s == "true") return 1;
    if(s == "False" || s == "FALSE" || s == "false") return 0;
    return -1;
}

// The records of a CSV text; throws on an empty file (EmptyDataError) or a row longer than the header
inline J records(const std::string &text) {
    auto raw = rows(text);
    if(raw.empty()) throw RuleError("No columns to parse from file");
    const auto &cols = raw[0];
    size_t n = raw.size() - 1;
    // a first data row longer than the header: its leading extra fields are the index (pandas' implicit index_col),
    // never in the records; a later row longer than that is a tokenizing error
    size_t k = n && raw[1].size() > cols.size() ? raw[1].size() - cols.size() : 0;
    for(size_t r = 1; r < raw.size(); r++)
        if(raw[r].size() > cols.size() + k) throw RuleError("Error tokenizing data");
    std::vector<std::vector<J>> cells(cols.size(), std::vector<J>(n));
    for(size_t c = 0; c < cols.size(); c++) {
        std::vector<std::string> v(n);
        bool any = false, all_int = true, all_num = true, all_bool = true, has_na = false;
        for(size_t r = 0; r < n; r++) {
            v[r] = c + k < raw[r + 1].size() ? raw[r + 1][c + k] : "";
            if(default_na(v[r])) { has_na = true; continue; }
            any = true;
            if(!is_int_text(v[r])) all_int = false;
            if(std::isnan(xstrtod(v[r]))) all_num = false;
            if(bool_text(v[r]) < 0) all_bool = false;
        }
        for(size_t r = 0; r < n; r++) {
            bool na = default_na(v[r]);
            if(!any) cells[c][r] = nan_();
            else if(all_int && !has_na) cells[c][r] = (int64_t)std::stoll(v[r]);
            else if(all_num) cells[c][r] = na ? nan_() : (all_int ? (double)std::stoll(v[r]) : xstrtod(v[r]));
            else if(all_bool) cells[c][r] = na ? J(nan_()) : J(bool_text(v[r]) == 1);
            else cells[c][r] = na ? J(nan_()) : J(v[r]);
        }
    }
    J out = J::array();
    for(size_t r = 0; r < n; r++) {
        J row = J::object();
        for(size_t c = 0; c < cols.size(); c++) row[cols[c]] = cells[c][r];
        out.push_back(row);
    }
    return out;
}

// false when the file can't be read
inline bool read_text(const std::string &path, std::string &out) {
    std::ifstream f(path, std::ios::binary);
    if(!f) return false;
    std::stringstream ss;
    ss << f.rdbuf();
    out = ss.str();
    return true;
}

}  // namespace csv
}  // namespace otr

#endif
