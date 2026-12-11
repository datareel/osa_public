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

// evidence.h: the evidence-only fields of an entry line (never a gate): the employee count with tiny_staff /
// tiny_lab (osa_sip/employees.py) and the crowdfunded origin (osa_sip/crowdfunding.py), from the list row's columns,
// else the files the trader reads once a day at the cycle start (news/facts/facts.json, the Yahoo profile disk cache,
// news/facts/crowdfunding.json).
//
// The C++ production version of employees.count / flag / tiny_staff / tiny_lab / is_lab / band / max_of /
// facts_entries / info_cache_entries / load_table / read_record / entry_of / ledger_fields and crowdfunding.flag /
// _text / load_cache / table / read_record / entry_of / ledger_fields (the Python files stay the development
// versions and the reference; tests: python/osa_sip/tests/test_trader_evidence_cpp.py).

#ifndef OSA_TRADER_EVIDENCE_H
#define OSA_TRADER_EVIDENCE_H

#include <ctime>
#include <filesystem>
#include <map>

#include "pickle.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace evidence {

namespace fs = std::filesystem;

// ------------------------------------------------------------------ employees
namespace employees {

inline const long long DEFAULT_MAX = 50;

// a positive whole employee count, else none (missing, 0, negative, NaN, text)
inline std::optional<long long> count(const J &v) {
    if(v.is_null() || v.is_boolean()) return std::nullopt;
    std::string s;
    if(v.is_string()) s = v.get<std::string>();
    else s = py_str(v);
    std::string t;
    for(char c : s) if(c != ',') t += c;
    t = strip(t);
    double f;
    if(!reg::py_float_str(t, f)) return std::nullopt;
    if(!std::isfinite(f) || f <= 0) return std::nullopt;
    return (long long)py_round(f, 0);
}

inline J flag(const J &v) {
    if(v.is_boolean()) return v;
    std::string s = v.is_null() ? "" : lower(strip(py_str(v)));
    return s == "true" ? J(true) : s == "false" ? J(false) : J();
}

inline long long max_of(const J &settings) {
    const J &v = get(settings, "tiny_staff_max_employees");
    if(v.is_boolean() || !v.is_number()) return DEFAULT_MAX;
    double d = v.get<double>();
    if(!std::isfinite(d)) return DEFAULT_MAX;
    return (long long)d;               // int(): toward zero
}

inline bool is_lab(const J &sector, const J &industry) {
    std::string s = lower(strip(py_truthy(sector) ? py_str(sector) : "")), i = lower(strip(py_truthy(industry) ? py_str(industry) : ""));
    return s == "healthcare" && (i.rfind("biotechnology", 0) == 0 || i.rfind("drug manufacturers", 0) == 0 || i.rfind("pharmaceutical", 0) == 0);
}
inline J tiny_staff(const J &employees, long long mx) {
    auto n = count(employees);
    return n ? J(*n < mx) : J();
}
inline J tiny_lab(const J &sector, const J &industry, const J &employees, long long mx) {
    J t = tiny_staff(employees, mx);
    return t.is_null() ? J() : J(t.get<bool>() && is_lab(sector, industry));
}

inline std::string ts_date(double ts) {
    if(!std::isfinite(ts)) return "";
    std::time_t tt = (std::time_t)std::floor(ts);
    std::tm lt{};
    if(!localtime_r(&tt, &lt)) return "";
    char b[16];
    std::snprintf(b, sizeof b, "%04d-%02d-%02d", lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday);
    return b;
}

struct Entry { long long n; std::string src, as_of; double ts; };

inline std::map<std::string, Entry> facts_entries(const std::string &data) {
    std::map<std::string, Entry> out;
    J doc;
    try { doc = pyjson::read_json((fs::path(data) / "news" / "facts" / "facts.json").string()); } catch(const std::exception &) { return out; }
    J syms = doc.is_object() ? get(doc, "symbols") : J();
    if(!syms.is_object()) return out;
    for(auto it = syms.begin(); it != syms.end(); ++it) {
        try {
            const J &rec = it.value();
            if(!rec.is_object()) continue;
            auto n = count(get(rec, "employees"));
            if(!n) continue;
            J tsj = py_truthy(get(rec, "employees_as_of")) ? rec.at("employees_as_of") : py_truthy(get(rec, "_as_of")) ? rec.at("_as_of") : J(0);
            double ts = reg::to_float(tsj, "float");
            J srcj = py_truthy(get(rec, "employees_from")) ? rec.at("employees_from") : py_truthy(get(rec, "_from")) ? rec.at("_from") : J("yahoo");
            out[pyjson::py_upper(it.key())] = Entry{*n, "facts_" + py_str(srcj), ts_date(ts), ts};
        } catch(const std::exception &) { continue; }
    }
    return out;
}

inline std::map<std::string, Entry> info_cache_entries(const std::string &data) {
    std::map<std::string, Entry> out;
    for(fs::path d : {fs::path(data) / "var" / "osa_sip" / "cache" / "info", fs::path(data) / "proc" / "osa_sip" / "cache" / "info"}) {
        std::error_code ec;
        if(!fs::is_directory(d, ec)) continue;
        std::vector<fs::path> files;
        for(const auto &e : fs::directory_iterator(d, ec)) {
            std::string n = e.path().filename().string();
            if(n.size() > 4 && n.compare(n.size() - 4, 4, ".pkl") == 0 && n[0] != '.') files.push_back(e.path());
        }
        for(const auto &p : files) {
            J doc;
            double ts;
            J value;
            try {
                doc = pickle::load_file(p.string());
                value = py_truthy(get(doc, "value")) ? doc.at("value") : J::object();
                ts = py_truthy(get(doc, "fetched")) ? reg::to_float(doc.at("fetched"), "float") : 0.0;
            } catch(const std::exception &) { continue; }
            std::optional<long long> n;
            if(value.is_object()) n = count(get(value, "fullTimeEmployees"));
            std::string stem = p.stem().string();
            std::string sym = pyjson::py_upper(py_truthy(get(doc, "symbol")) ? py_str(doc.at("symbol")) : stem);
            if(n && (!out.count(sym) || ts > out[sym].ts)) out[sym] = Entry{*n, "yahoo_info_cache", ts_date(ts), ts};
        }
    }
    return out;
}

inline J load_table(const std::string &data) {
    std::map<std::string, Entry> best;
    for(auto entries : {facts_entries(data), info_cache_entries(data)})
        for(auto &kv : entries)
            if(!best.count(kv.first) || kv.second.ts > best[kv.first].ts) best[kv.first] = kv.second;
    J out = J::object();
    for(auto &kv : best) out[kv.first] = J::array({kv.second.n, kv.second.src, kv.second.as_of});
    return out;
}

inline J read_record(const std::string &data, const std::string &now) {
    return J{{"generated", now.substr(0, 19)}, {"symbols", load_table(data)}};
}

inline std::tuple<std::optional<long long>, std::string, std::string> entry_of(const J &record, const J &symbol) {
    J syms = record.is_object() ? get(record, "symbols") : J();
    J e = syms.is_object() ? get(syms, pyjson::py_upper(py_truthy(symbol) ? py_str(symbol) : "")) : J();
    if(!e.is_array() || e.empty()) return {std::nullopt, "", ""};
    std::string src = e.size() > 1 && e[1].is_string() ? e[1].get<std::string>() : "";
    std::string as_of = e.size() > 2 && e[2].is_string() ? e[2].get<std::string>() : "";
    std::optional<long long> n;
    if(!e[0].is_boolean() && e[0].is_number()) n = count(e[0]);
    return {n, src, as_of};
}

inline J ledger_fields(const J &row_in, const std::string &ticker, const J &record, long long mx) {
    J row = py_truthy(row_in) ? row_in : J::object();
    if(row.contains("Employees") || row.contains("Tiny_Staff")) {
        auto n = count(get(row, "Employees"));
        return J{{"employees", n ? J(*n) : J()},
                 {"employees_source", n ? (py_truthy(get(row, "Employees_Source")) ? py_str(row.at("Employees_Source")) : std::string()) : std::string()},
                 {"tiny_staff", n ? flag(get(row, "Tiny_Staff")) : J()}, {"tiny_lab", n ? flag(get(row, "Tiny_Lab")) : J()}};
    }
    auto e = entry_of(record, ticker.empty() ? get(row, "Ticker") : J(ticker));
    auto n = std::get<0>(e);
    J nj = n ? J(*n) : J();
    return J{{"employees", nj}, {"employees_source", n ? std::get<1>(e) : std::string()}, {"tiny_staff", tiny_staff(nj, mx)},
             {"tiny_lab", tiny_lab(get(row, "Sector"), get(row, "Industry"), nj, mx)}};
}

}  // namespace employees

// ------------------------------------------------------------------ crowdfunding
namespace crowdfunding {

inline J flag(const J &v) { return employees::flag(v); }
inline std::string text(const J &v) {
    if(v.is_null() || (v.is_number_float() && std::isnan(v.get<double>()))) return "";
    return py_str(v);
}

inline J table(const std::string &data) {
    J doc;
    try { doc = pyjson::read_json((fs::path(data) / "news" / "facts" / "crowdfunding.json").string()); } catch(const std::exception &) { doc = J(); }
    if(!doc.is_object()) doc = J::object();
    J ciks = get(doc, "ciks").is_object() ? doc.at("ciks") : J::object();
    J tickers = get(doc, "tickers").is_object() ? doc.at("tickers") : J::object();
    std::map<std::string, J> out;
    for(auto it = tickers.begin(); it != tickers.end(); ++it) {
        try {
            J e = get(ciks, py_str(it.value()));
            if(!e.is_object()) continue;
            J fl = get(e, "crowdfunded");
            J forms = get(e, "forms").is_array() ? e.at("forms") : J::array();
            std::string fs2;
            for(size_t i = 0; i < forms.size(); i++) fs2 += (i ? "," : "") + py_str(forms[i]);
            auto s = [&](const char *k) { return py_truthy(get(e, k)) ? py_str(e.at(k)) : std::string(); };
            out[pyjson::py_upper(it.key())] = J::array({fl.is_boolean() ? fl : J(), fs2, s("first"), s("last"), s("as_of")});
        } catch(const std::exception &) { continue; }
    }
    J o = J::object();
    for(auto &kv : out) o[kv.first] = kv.second;
    return o;
}

inline J read_record(const std::string &data, const std::string &now) {
    return J{{"generated", now.substr(0, 19)}, {"symbols", table(data)}};
}

inline J ledger_fields(const J &row_in, const std::string &ticker, const J &record) {
    J row = py_truthy(row_in) ? row_in : J::object();
    if(row.contains("Crowdfunded_Origin"))
        return J{{"crowdfunded_origin", flag(get(row, "Crowdfunded_Origin"))}, {"crowdfunding_forms", text(get(row, "Crowdfunding_Forms"))},
                 {"crowdfunding_first", text(get(row, "Crowdfunding_First"))}, {"crowdfunding_last", text(get(row, "Crowdfunding_Last"))}};
    J syms = record.is_object() ? get(record, "symbols") : J();
    J sym = ticker.empty() ? get(row, "Ticker") : J(ticker);
    J e = syms.is_object() ? get(syms, pyjson::py_upper(py_truthy(sym) ? py_str(sym) : "")) : J();
    if(!e.is_array() || e.empty()) return J{{"crowdfunded_origin", nullptr}, {"crowdfunding_forms", ""}, {"crowdfunding_first", ""}, {"crowdfunding_last", ""}};
    auto s = [&](size_t i) { return e.size() > i && e[i].is_string() ? e[i].get<std::string>() : std::string(); };
    return J{{"crowdfunded_origin", e[0].is_boolean() ? e[0] : J()}, {"crowdfunding_forms", s(1)}, {"crowdfunding_first", s(2)}, {"crowdfunding_last", s(3)}};
}

}  // namespace crowdfunding
}  // namespace evidence
}  // namespace otr

#endif
