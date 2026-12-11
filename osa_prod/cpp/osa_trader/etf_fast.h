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

// etf_fast.h: the fast 3x ETFs the trader may trade: the ETF policy's nightly effective list (var/osa_sip_run_cpp/
// etf_effective.json) while it is fresh, plus the allowlist, minus the denylist, from the core's live model params
// ($OSAvar/osa_core_engine/<core>/params.json "sip" block; the defaults when the file is missing or refused).
//
// The C++ production version of broker/explosive.fast_etfs, etf_policy.read_record / allowed / effective_path and
// model_params.load / load_sip / read / params_file (the Python files stay the development versions and the
// reference; tests: python/osa_sip/tests/test_trader_etf_fast_cpp.py).

#ifndef OSA_TRADER_ETF_FAST_H
#define OSA_TRADER_ETF_FAST_H

#include <chrono>
#include <filesystem>
#include <map>
#include <regex>
#include <set>

#include "../osa_sip_run/sip_run_etf.h"
#include "corrections.h"
#include "csv_frame.h"
#include "model_params_defaults.h"
#include "pyjson.h"
#include "trader_py.h"

namespace otr {
namespace model_params {

namespace fs = std::filesystem;

inline const J &groups() {
    static const J g = J::parse(DEFAULTS_JSON);
    return g;
}
inline bool in(const J &list, const std::string &k) { for(const auto &x : list) if(x == J(k)) return true; return false; }
inline bool is_num(const J &v) { return v.is_number() && !v.is_boolean(); }
inline bool whole(const J &v) { return v.is_number_integer() || (v.is_number_float() && std::isfinite(v.get<double>()) && v.get<double>() == std::floor(v.get<double>())); }
// _whole: 30.0 -> 30
inline J whole_of(const J &v) { return (v.is_number_float() && std::isfinite(v.get<double>()) && v.get<double>() == std::floor(v.get<double>()) && std::fabs(v.get<double>()) < 9e18) ? J((long long)v.get<double>()) : v; }
inline bool steps_ok(const J &v) {
    if(!v.is_array() || v.empty()) return false;
    for(const auto &p : v) {
        if(!p.is_array() || p.size() != 2) return false;
        for(const auto &x : p) if(!is_num(x)) return false;
    }
    return true;
}
inline bool descending(const J &v) {
    for(size_t i = 1; i < v.size(); i++) if(v[i][0].get<double>() > v[i - 1][0].get<double>()) return false;
    return true;
}
inline std::string vbad(const std::string &m) { throw RuleError("ValueError: " + m); }

inline J load_sip(const J &doc_in) {
    const J &G = groups();
    J doc = doc_in.is_null() ? J::object() : doc_in;
    if(!doc.is_object()) vbad("\"sip\" must be an object");
    J out = G.at("SIP_DEFAULTS");
    static const std::regex ticker(R"(^[A-Z][A-Z0-9.\-]{0,9}$)");
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        const std::string &k = it.key();
        const J &v = it.value();
        if(!G.at("SIP_DEFAULTS").contains(k)) continue;
        if(in(G.at("SIP_STEPS"), k)) {
            if(!steps_ok(v)) vbad("sip." + k + " must be a list of [threshold, points]");
            if(!descending(v)) vbad("sip." + k + ": thresholds must go from high to low");
            out[k] = v;
        } else if(k == "dt_price_bands") {
            if(!v.is_array()) vbad("sip.dt_price_bands must be a list of [low, high, points]");
            for(const auto &bnd : v) if(!bnd.is_array() || bnd.size() != 3) vbad("sip.dt_price_bands must be a list of [low, high, points]");
            J o = J::array();
            for(const auto &bnd : v) {
                const J &x = bnd[2];
                if(!(x.is_number() || x.is_string())) throw std::runtime_error("TypeError: float() argument");   // escapes read(), as in Python
                double f;
                if(x.is_string()) { if(!reg::py_float_str(x.get<std::string>(), f)) vbad("could not convert string to float"); }
                else f = x.get<double>();
                o.push_back(J::array({bnd[0], bnd[1], f}));
            }
            out[k] = o;
        } else if(in(G.at("SIP_TICKER_LISTS"), k)) {
            if(!v.is_array()) vbad("sip." + k + " must be a list of ticker strings");
            for(const auto &t : v) if(!t.is_string() || !std::regex_match(pyjson::py_upper(strip(t.get<std::string>())), ticker)) vbad("sip." + k + " must be a list of ticker strings");
            J o = J::array();
            std::set<std::string> seen;
            for(const auto &t : v) { std::string u = pyjson::py_upper(strip(t.get<std::string>())); if(seen.insert(u).second) o.push_back(u); }
            out[k] = o;
        } else if(k == "price_tier_exempt") {
            if(!v.is_string()) vbad("sip.price_tier_exempt must be a comma list of gainer, news, etf, pick");
            std::vector<std::string> kinds;
            std::string s = v.get<std::string>(), cur;
            for(size_t i = 0; i <= s.size(); i++) {
                if(i == s.size() || s[i] == ',') { std::string x = strip(cur); if(!x.empty()) kinds.push_back(x); cur.clear(); }
                else cur += s[i];
            }
            std::string o;
            std::set<std::string> seen;
            for(auto &x : kinds) {
                if(!(x == "gainer" || x == "news" || x == "etf" || x == "pick")) vbad("sip.price_tier_exempt must be a comma list of gainer, news, etf, pick");
                if(seen.insert(x).second) o += (o.empty() ? "" : ",") + x;
            }
            out[k] = o;
        } else if(k == "premium_start") {
            static const std::regex hm(R"(^(|([01]\d|2[0-3]):[0-5]\d)$)");
            if(!v.is_string() || !std::regex_match(strip(v.get<std::string>()), hm)) vbad("sip.premium_start must be HH:MM (US Eastern) or empty");
            out[k] = strip(v.get<std::string>());
        } else if(G.at("SIP_CHOICES").contains(k)) {
            bool ok = false;
            for(const auto &c : G.at("SIP_CHOICES").at(k)) if(py_eq(c, v) && v.is_string()) ok = true;
            if(!ok) vbad("sip." + k + " must be one of a choice");
            out[k] = v;
        } else if(in(G.at("SIP_BOOLS"), k)) {
            if(!v.is_boolean()) vbad("sip." + k + " must be true or false");
            out[k] = v;
        } else if(G.at("SIP_COUNTS").contains(k)) {
            double lo = G.at("SIP_COUNTS").at(k)[0].get<double>(), hi = G.at("SIP_COUNTS").at(k)[1].get<double>();
            if(is_num(v) && std::isinf(v.get<double>())) throw std::runtime_error("OverflowError: cannot convert float infinity to integer");
            if(!is_num(v) || !whole(v) || !(v.get<double>() >= lo && v.get<double>() <= hi)) vbad("sip." + k + " must be a whole number");
            out[k] = (long long)v.get<double>();
        } else if(in(G.at("SIP_WHOLE"), k)) {
            if(is_num(v) && std::isinf(v.get<double>())) throw std::runtime_error("OverflowError: cannot convert float infinity to integer");
            if(!is_num(v) || !whole(v) || !(v.get<double>() >= 1 && v.get<double>() <= 400)) vbad("sip." + k + " must be a whole number 1-400");
            out[k] = (long long)v.get<double>();
        } else if(k == "sl_targets") {
            if(!v.is_array() || v.size() != 4) vbad("sip.sl_targets must be 4 numbers");
            out[k] = v;
        } else {
            if(!is_num(v) || !(v.get<double>() >= -1e12 && v.get<double>() <= 1e12)) vbad("sip." + k + " must be a number");
            out[k] = in(G.at("FLOAT_KEYS"), k) ? J(v.get<double>()) : whole_of(v);
        }
    }
    return out;
}

inline J load(const J &doc) {
    const J &G = groups();
    if(!doc.is_object()) vbad("the params file is not a JSON object");
    J out = G.at("DEFAULTS");
    out["sip"] = load_sip(doc.contains("sip") ? doc.at("sip") : J());
    for(const auto &kj : G.at("STEPS")) {
        std::string k = kj.get<std::string>();
        if(!doc.contains(k)) continue;
        const J &v = doc.at(k);
        if(!steps_ok(v)) vbad(k + " must be a list of [threshold, points]");
        if(!descending(v)) vbad(k + ": thresholds must go from high to low");
        J o = J::array();
        for(const auto &p : v) o.push_back(J::array({p[0], whole_of(p[1])}));
        out[k] = o;
    }
    for(auto it = G.at("RANGES").begin(); it != G.at("RANGES").end(); ++it) {
        const std::string &k = it.key();
        if(!doc.contains(k)) continue;
        const J &v = doc.at(k);
        if(!is_num(v)) vbad(k + " must be a number");
        double lo = it.value()[0].get<double>(), hi = it.value()[1].get<double>(), x = v.get<double>();
        if(!(x >= lo && x <= hi)) vbad(k + " out of range");
        if(k == "direction_votes" && !whole(v)) vbad(k + " must be a whole number");
        out[k] = k == "direction_votes" ? J((long long)x) : whole_of(v);
    }
    return out;
}

inline std::string params_file(const std::string &core_in = "") {
    auto env = [](const char *k) { const char *v = std::getenv(k); return std::string(v ? v : ""); };
    std::string core = core_in;
    if(core.empty()) core = env("OSA_SIP_ENGINE_CORE");
    if(core.empty()) core = env("OSA_CORE");
    if(core.empty()) core = "main";
    core = strip(core);
    if(core.empty()) core = "main";
    std::string data = env("OSA_DATA");
    if(data.empty()) data = (fs::path(env("HOME")) / "osa_data").string();
    std::string var = env("OSAvar");
    if(var.empty()) var = (fs::path(data) / "var").string();
    return (fs::path(var) / "osa_core_engine" / core / "params.json").string();
}

// read: the core's rules now ({'params': ...}); the defaults when the file is missing, unreadable or refused
inline J read_params(const std::string &path) {
    J defaults = load(J::object());
    std::error_code ec;
    if(!fs::exists(path, ec)) return defaults;
    J doc;
    try { doc = pyjson::read_json(path); } catch(const std::exception &) { return defaults; }
    try { return load(doc); } catch(const RuleError &) { return defaults; }
}

}  // namespace model_params

namespace etf_fast {

namespace fs = std::filesystem;

inline std::string effective_path(const std::string &root) { return (fs::path(root) / "var" / "osa_sip_run_cpp" / "etf_effective.json").string(); }

// etf_policy.read_record: {'generated', 'age_hours', 'selected', 'error'}; now_epoch: the run's now
inline J read_record(const std::string &root, double now_epoch) {
    J rec = J{{"file", effective_path(root)}, {"generated", ""}, {"age_hours", nullptr}, {"selected", J::array()}, {"error", ""}};
    std::error_code ec;
    if(!fs::exists(effective_path(root), ec)) { rec["error"] = "missing"; return rec; }
    J doc;
    try { doc = pyjson::read_json(effective_path(root)); }
    catch(const std::exception &e) { rec["error"] = std::string("unreadable: ") + e.what(); return rec; }
    J sel = doc.is_object() ? get(doc, "selected") : J();
    Opt ep = doc.is_object() ? corrections::snum(get(doc, "generated_epoch")) : Opt();
    if(!sel.is_array() || !ep) { rec["error"] = "bad file"; return rec; }
    J s = J::array();
    for(const auto &t : sel) if(t.is_string() && !strip(t.get<std::string>()).empty()) s.push_back(pyjson::py_upper(strip(t.get<std::string>())));
    rec["selected"] = s;
    rec["generated"] = doc.contains("generated") ? J(py_str(doc.at("generated"))) : J("");
    rec["age_hours"] = py_round((now_epoch - *ep) / 3600.0, 3);
    return rec;
}

inline std::vector<std::string> allowed(const J &p, const J &rec) {
    std::vector<std::string> out;
    bool fresh = py_truthy(rec) && !py_truthy(get(rec, "error")) && !get(rec, "age_hours").is_null() &&
                 reg::to_float(rec.at("age_hours"), "f") <= reg::to_float(p.at("etf_max_age_hours"), "f");
    std::vector<J> all;
    if(fresh && py_truthy(get(rec, "selected"))) for(const auto &t : rec.at("selected")) all.push_back(t);
    for(const auto &t : p.at("etf_allowlist")) all.push_back(t);
    for(auto &t : all) {
        std::string x = py_str(t);
        bool deny = false;
        for(const auto &d : p.at("etf_denylist")) if(d == t) deny = true;
        if(std::find(out.begin(), out.end(), x) == out.end() && !deny) out.push_back(x);
    }
    return out;
}

// explosive.fast_etfs: the set, re-read at most every ttl seconds per data root; never raises
inline std::set<std::string> fast_etfs(double now_epoch, const std::string &root, const std::string &params_path = "", double ttl = 60.0) {
    static std::map<std::string, std::pair<double, std::set<std::string>>> cache;
    double t = std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count();
    auto hit = cache.find(root);
    if(hit != cache.end() && t - hit->second.first <= ttl) return hit->second.second;
    std::set<std::string> out;
    try {
        J p = model_params::read_params(params_path.empty() ? model_params::params_file() : params_path).at("sip");
        for(auto &x : allowed(p, read_record(root, now_epoch))) out.insert(x);
    } catch(const std::exception &) { out.clear(); }
    cache[root] = {t, out};
    return out;
}

inline const char *UNNAMED = "unclassified: no name for the ETF check";

// etf_class.normalize_overrides of the overrides file ({} when missing or bad)
inline J load_overrides(const std::string &path) {
    J doc;
    try { doc = pyjson::read_json(path); } catch(const std::exception &) { return J::object(); }
    J out = J::object();
    if(!doc.is_object()) return out;
    for(auto it = doc.begin(); it != doc.end(); ++it) {
        if(it.key().rfind("_", 0) == 0 || !it.value().is_object()) continue;
        const J &v = it.value();
        const J &lev = get(v, "leverage");
        if(!lev.is_number() || lev.is_boolean() || lev.get<double>() < 0) continue;
        out[pyjson::py_upper(strip(it.key()))] = J{{"leverage", std::fabs(lev.get<double>())}, {"inverse", py_truthy(v.contains("inverse") ? v.at("inverse") : J(false))},
                                                  {"note", v.contains("note") ? J(py_str(v.at("note"))) : J("")}};
    }
    return out;
}

// profile_info: {TICKER: [Company, Industry]} of the newest saved Finviz profile table
inline J profile_info(const std::string &root) {
    fs::path folder = fs::path(root) / "var" / "stock_market_data";
    std::error_code ec;
    std::vector<std::string> files;
    if(fs::is_directory(folder, ec))
        for(const auto &e : fs::directory_iterator(folder, ec)) {
            std::string n = e.path().filename().string();
            if(n.rfind("finvizelite_profile_stock_table_", 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".csv") == 0) files.push_back(e.path().string());
        }
    J out = J::object();
    if(files.empty()) return out;
    std::sort(files.begin(), files.end());
    std::string text;
    if(!csv::read_text(files.back(), text)) throw RuleError("OSError: profile table");
    auto rows = csv::rows(text);
    if(rows.empty()) return out;
    std::map<std::string, size_t> col;
    for(size_t c = 0; c < rows[0].size(); c++) col[rows[0][c]] = c;
    auto cell = [&](const std::vector<std::string> &r, const char *k) -> J {
        auto it = col.find(k);
        if(it == col.end()) return J();
        return it->second < r.size() ? J(r[it->second]) : J();
    };
    for(size_t i = 1; i < rows.size(); i++) {
        J t = cell(rows[i], "Ticker");
        if(!py_truthy(t)) continue;
        J c = cell(rows[i], "Company"), ind = cell(rows[i], "Industry");
        out[pyjson::py_upper(strip(t.get<std::string>()))] = J::array({py_truthy(c) ? c : J(""), py_truthy(ind) ? ind : J("")});
    }
    return out;
}

// asset_names.read_file: {TICKER: name}
inline J asset_names(const std::string &root) {
    J doc;
    try { doc = pyjson::read_json((fs::path(root) / "var" / "osa_sip_run_cpp" / "asset_names.json").string()); } catch(const std::exception &) { return J::object(); }
    J out = J::object();
    if(!doc.is_object()) return out;
    for(auto it = doc.begin(); it != doc.end(); ++it)
        if(it.key().rfind("_", 0) != 0 && it.value().is_string() && !strip(it.value().get<std::string>()).empty())
            out[pyjson::py_upper(strip(it.key()))] = it.value();
    return out;
}

// etf_policy.exclusion
inline std::string exclusion(const J &row, const J &p, const std::vector<std::string> &allow, const J &overrides) {
    std::string t = pyjson::py_upper(strip(py_truthy(get(row, "Ticker")) ? py_str(row.at("Ticker")) : ""));
    auto in = [&](const char *k) { for(const auto &x : p.at(k)) if(x == J(t)) return true; return false; };
    bool known = in("etf_pool_3x") || in("etf_allowlist") || in("etf_denylist");
    auto text = [&](const char *k) { return py_truthy(get(row, k)) ? py_str(row.at(k)) : std::string(); };
    siprun::EtfClass c = siprun::etf_classify(t, text("Company"), text("Industry"), overrides);
    if(!c.etf && !known) return "";
    if(in("etf_denylist")) return "ETF on the denylist";
    if(std::find(allow.begin(), allow.end(), t) != allow.end()) return "";
    if(c.etf && c.leverage != 3.0) return "ETF (" + fmt("%g", c.leverage) + "x): only fast 3x ETFs are day traded";
    return "ETF not on the fast 3x list";
}

struct TraderRule { double at = -1e18; J p; std::vector<std::string> allow; J ov, info; };

// etf_policy.trader_exclusion's data root when none is given: $OSA_CORE_MAIN_DATA, else $OSA_DATA, else $OSAdata,
// else ~/osa_data. The replay passes this (its own environment's root, as the Python replay's trader does), never
// the replay's source data folder: a replay run with OSA_DATA on a scratch root reads no live ETF state.
inline std::string trader_root() {
    for(const char *k : {"OSA_CORE_MAIN_DATA", "OSA_DATA", "OSAdata"}) {
        const char *v = std::getenv(k);
        if(v && *v) return v[0] == '~' ? std::string(std::getenv("HOME") ? std::getenv("HOME") : "") + (v + 1) : std::string(v);
    }
    return std::string(std::getenv("HOME") ? std::getenv("HOME") : "") + "/osa_data";
}

// etf_policy.trader_exclusion: '' or why the trader must not trade this pick (re-read at most every ttl seconds)
inline std::string trader_exclusion(J row, double now_epoch, const std::string &root, const std::string &params_path, const std::string &overrides_path,
                                    bool refuse_unnamed, double ttl = 60.0) {
    static std::map<std::string, TraderRule> cache;
    double t = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
    auto &h = cache[root];
    if(t - h.at > ttl) {
        try { h.p = model_params::read_params(params_path.empty() ? model_params::params_file() : params_path).at("sip"); }
        catch(const std::exception &) { h.p = model_params::groups().at("SIP_DEFAULTS"); }
        J rec;
        try { rec = read_record(root, now_epoch); } catch(const std::exception &) { rec = J(); }
        h.allow = allowed(h.p, rec);
        h.ov = load_overrides(overrides_path);
        try { h.info = profile_info(root); } catch(const std::exception &) { h.info = J::object(); }
        h.at = t;
    }
    std::string tk = pyjson::py_upper(strip(py_truthy(get(row, "Ticker")) ? py_str(row.at("Ticker")) : ""));
    if(h.info.contains(tk) && !py_truthy(get(row, "Industry"))) {
        if(!py_truthy(get(row, "Company"))) row["Company"] = h.info[tk][0];
        row["Industry"] = h.info[tk][1];
    }
    std::string company = py_truthy(get(row, "Company")) ? py_str(row.at("Company")) : "";
    if(strip(company).empty() || lower(strip(company)) == "nan") {
        std::string name;
        try { J n = get(asset_names(root), tk); name = n.is_string() ? n.get<std::string>() : ""; } catch(const std::exception &) { name = ""; }
        if(!name.empty()) row["Company"] = name;
        else if(refuse_unnamed && !tk.empty() && !h.ov.contains(tk)) {
            auto in = [&](const char *k) { for(const auto &x : h.p.at(k)) if(x == J(tk)) return true; return false; };
            if(!in("etf_pool_3x") && !in("etf_allowlist") && !in("etf_denylist")) return UNNAMED;
        }
    }
    return exclusion(row, h.p, h.allow, h.ov);
}

}  // namespace etf_fast
}  // namespace otr

#endif
