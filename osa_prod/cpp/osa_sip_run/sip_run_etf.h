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

// ----------------------------------------------------------- //
// The SIP day trade ETF rule: the C++ twin of python/osa_sip/osa_sip/etf_class.py (classify) and the run part of
// etf_policy.py (allowed, exclusion). Only the fast 3x ETFs of the nightly list ($OSA_DATA/var/osa_sip_run_cpp/
// etf_effective.json, as the run read it: settings.etf_effective) + sip.etf_allowlist - sip.etf_denylist may be on
// the day trade lists; every other ETF is dropped from the pool (build). tests/test_etf_class.py runs both
// classifiers on tests/data/etf_class_cases.json (osa_sip_run --etf-classify FILE).
// ----------------------------------------------------------- //
#ifndef SIP_RUN_ETF_H
#define SIP_RUN_ETF_H

#include <algorithm>
#include <cstdio>
#include <regex>
#include <string>
#include <vector>

#include "sip_run_rows.h"

namespace siprun {

struct EtfClass {
  std::string ticker;
  bool etf = false, inverse = false, leveraged = false;
  double leverage = 1.0, factor = 1.0;
  std::string source = "none", note = "not a fund";
  json to_json() const {
    return {{"ticker", ticker}, {"etf", etf}, {"leverage", leverage}, {"inverse", inverse}, {"factor", factor},
            {"leveraged", leveraged}, {"source", source}, {"note", note}};
  }
};

// etf_class._norm: ASCII lower case, runs of ASCII white space as one space, trimmed
inline std::string etf_norm(const std::string &s) {
  std::string out, word;
  auto flush = [&]() { if(!word.empty()) { if(!out.empty()) out += ' '; out += word; word.clear(); } };
  for(char ch : s) {
    if(ch == ' ' || ch == '\t' || ch == '\n' || ch == '\v' || ch == '\f' || ch == '\r') { flush(); continue; }
    word += (ch >= 'A' && ch <= 'Z') ? (char)(ch + 32) : ch;
  }
  flush();
  return out;
}

struct EtfRegex {
  std::regex factor{R"((\d+(?:\.\d+)?)\s*x\b)"}, percent{R"(\b(\d{3})%)"}, leveraged_n{R"(\b(\d+(?:\.\d+)?)\s+leveraged\b)"},
      fund_word{R"(\bet[fn]s?\b)"}, ultrapro{R"(\bultra\s?pro\b)"}, ultrashort{R"(\bultrashort\b)"}, ultra{R"(\bultra\b)"},
      shortw{R"(\bshort\b)"},
      short_not_inverse{R"(\bshort[\s-]*(term|duration|maturity|income|dated|government|bond|treasury|municipal|fixed)\b|long\s*/\s*short|\bshort\s+option\b)"},
      factor_short{R"(\d(?:\.\d+)?\s*x\s+(daily\s+)?short\b|\bshort\b[^,;]*?\b\d(?:\.\d+)?\s*x\b)"},
      inverse_word{R"(\b(bear|bearish|inverse)\b)"}, leverage_word{R"(\b(leveraged|daily\s+target|bull|bear)\b)"},
      issuer_lever{R"(\b(daily|long|short)\b)"}, levered{R"(\b(leveraged|daily)\b)"},
      issuer{R"(^(direxion|graniteshares|leverage\s+shares|defiance\s+daily|tradr|t-rex|microsectors|max\b))"};
};
inline const EtfRegex &etf_re() { static EtfRegex r; return r; }

struct NameLeverage { double leverage = 1.0; bool inverse = false, looks = false; std::string note; };

inline NameLeverage leverage_from_name(const std::string &company) {
  const EtfRegex &R = etf_re();
  std::string n = etf_norm(company);
  bool have = false, sign_minus = false;
  double lev = 0;
  std::string note;
  auto digit = [](char c) { return c >= '0' && c <= '9'; };
  auto alnum = [&](char c) { return digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); };
  for(auto it = std::sregex_iterator(n.begin(), n.end(), R.factor); it != std::sregex_iterator(); ++it) {
    size_t s = (size_t)it->position(0);
    if(s > 0 && (digit(n[s - 1]) || n[s - 1] == '.')) continue;
    lev = std::strtod((*it)[1].str().c_str(), nullptr);
    have = true;
    sign_minus = s > 0 && n[s - 1] == '-' && (s == 1 || !alnum(n[s - 2]));
    note = "name factor " + (*it)[0].str();
    break;
  }
  std::smatch m;
  if(!have && std::regex_search(n, m, R.percent)) { lev = std::strtod(m[1].str().c_str(), nullptr) / 100.0; have = true; note = "name " + m[0].str(); }
  if(!have && std::regex_search(n, m, R.leveraged_n)) { lev = std::strtod(m[1].str().c_str(), nullptr); have = true; note = "name " + m[0].str(); }
  bool proshares = n.rfind("proshares", 0) == 0;
  bool durational = std::regex_search(n, R.short_not_inverse);
  bool inverse = sign_minus || std::regex_search(n, R.inverse_word);
  if(proshares) {
    if(std::regex_search(n, R.ultrapro)) {
      if(!have) { lev = 3.0; have = true; note = "ProShares UltraPro"; }
      if(std::regex_search(n, R.shortw)) inverse = true;
    } else if(std::regex_search(n, R.ultrashort)) {
      if(!have) { lev = 2.0; have = true; note = "ProShares UltraShort"; }
      inverse = true;
    } else if(std::regex_search(n, R.ultra)) {
      if(!have) { lev = 2.0; have = true; note = "ProShares Ultra"; }
    } else if(std::regex_search(n, R.shortw)) {
      if(!have) { lev = 1.0; have = true; note = "ProShares Short"; }
      inverse = true;
    }
  }
  if(!inverse && have && !durational && std::regex_search(n, R.factor_short)) inverse = true;
  bool issuer = std::regex_search(n, R.issuer) && std::regex_search(n, R.issuer_lever);
  bool looks = std::regex_search(n, R.leverage_word) || issuer || inverse;
  if(!have) {
    if(inverse && !std::regex_search(n, R.levered) && !issuer) { lev = 1.0; note = "inverse word, no factor: 1x"; }
    else if(looks) { lev = 0.0; note = "looks leveraged, no factor"; }
    else { lev = 1.0; note = "no leverage words"; }
  }
  NameLeverage out;
  out.leverage = lev; out.inverse = inverse; out.looks = looks || lev != 1.0; out.note = note;
  return out;
}

inline bool etf_is_fund(const std::string &industry, const std::string &company) {
  if(etf_norm(industry) == "exchange traded fund") return true;
  std::string n = etf_norm(company);
  return std::regex_search(n, etf_re().fund_word);
}

inline std::string etf_ticker(const std::string &t) {     // str(t).strip().upper()
  size_t a = t.find_first_not_of(" \t\n\v\f\r"), b = t.find_last_not_of(" \t\n\v\f\r");
  std::string s = a == std::string::npos ? std::string() : t.substr(a, b - a + 1);
  for(auto &c : s) if(c >= 'a' && c <= 'z') c = (char)(c - 32);
  return s;
}

// overrides: {TICKER: {"leverage": n, "inverse": bool, "note": str}} (etf_class.normalize_overrides)
inline EtfClass etf_classify(const std::string &ticker, const std::string &company, const std::string &industry,
                             const json &overrides) {
  EtfClass c;
  c.ticker = etf_ticker(ticker);
  if(overrides.is_object() && overrides.contains(c.ticker) && overrides[c.ticker].is_object() && !overrides[c.ticker].empty()) {
    const json &ov = overrides[c.ticker];
    c.etf = true;
    c.leverage = ov.contains("leverage") && ov["leverage"].is_number() ? ov["leverage"].get<double>() : 0.0;
    c.inverse = ov.contains("inverse") && truthy(ov["inverse"]);
    c.factor = c.inverse ? -c.leverage : c.leverage;
    c.leveraged = c.leverage != 1.0 || c.inverse;
    c.source = "override";
    std::string note = ov.contains("note") && ov["note"].is_string() ? ov["note"].get<std::string>() : "";
    c.note = note.empty() ? "override" : note;
    return c;
  }
  if(!etf_is_fund(industry, company)) return c;
  NameLeverage r = leverage_from_name(company);
  c.etf = true;
  c.leverage = r.leverage; c.inverse = r.inverse;
  c.factor = c.inverse ? -c.leverage : c.leverage;
  c.leveraged = c.leverage != 1.0 || c.inverse;
  c.source = "name"; c.note = r.note;
  return c;
}

// Python's f"{x:g}"
inline std::string py_g(double x) { char b[64]; std::snprintf(b, sizeof b, "%g", x); return b; }

struct EtfRule {
  std::vector<std::string> pool, allowlist, denylist, allow;
  json overrides = json::object();
  bool list_rule = false;           // sip.etf_list_rule (list_exclusion)
  static bool has(const std::vector<std::string> &v, const std::string &t) { return std::find(v.begin(), v.end(), t) != v.end(); }
  // etf_policy.allowed: the file's list while fresh, + the allowlist, - the denylist
  void set_allowed(const json &rec, double max_age_hours) {
    allow.clear();
    bool fresh = rec.is_object() && !rec.empty() && !truthy(get(rec, "error")) && get(rec, "age_hours").is_number() &&
                 get(rec, "age_hours").get<double>() <= max_age_hours;
    std::vector<std::string> src;
    if(fresh && get(rec, "selected").is_array())
      for(auto &t : rec["selected"]) if(t.is_string()) src.push_back(t.get<std::string>());
    for(auto &t : allowlist) src.push_back(t);
    for(auto &t : src) if(!has(allow, t) && !has(denylist, t)) allow.push_back(t);
  }
  // etf_policy.exclusion
  std::string exclusion(const Row &r) const {
    const json &tk = get(r, "Ticker"), &co = get(r, "Company"), &in = get(r, "Industry");
    std::string t = etf_ticker(truthy(tk) ? pystr(tk) : "");
    bool known = has(pool, t) || has(allowlist, t) || has(denylist, t);
    EtfClass c = etf_classify(t, truthy(co) ? pystr(co) : "", truthy(in) ? pystr(in) : "", overrides);
    if(!c.etf && !known) return "";
    if(has(denylist, t)) return "ETF on the denylist";
    if(has(allow, t)) return "";
    if(c.etf && c.leverage != 3.0) return "ETF (" + py_g(c.leverage) + "x): only fast 3x ETFs are day traded";
    return "ETF not on the fast 3x list";
  }
  // etf_policy.list_exclusion: the rule above with sip.etf_list_rule, else only the denylist
  std::string list_exclusion(const Row &r) const {
    if(list_rule) return exclusion(r);
    const json &tk = get(r, "Ticker");
    return has(denylist, etf_ticker(truthy(tk) ? pystr(tk) : "")) ? "ETF on the denylist" : "";
  }
};

}  // namespace siprun

#endif
