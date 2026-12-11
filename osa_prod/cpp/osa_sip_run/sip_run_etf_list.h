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
// sip_run_etf_list.h: the nightly fast 3x ETF list in C++, the twin of
// etf_policy.metrics / rank / build_file (python/osa_sip/osa_sip/
// etf_policy.py stays the development version and the reference).
//
//   osa_sip_run --etf-list REQUEST.json
//     {"bars_file": feed lines, "params": the sip params block, "names":
//      {TICKER: Company}, "overrides": etf_class overrides, "generated":
//      ISO, "generated_epoch": n, "source": text}
//   prints the effective list document (etf_effective.json's fields);
//   etf_policy.refresh (switch etf_list.<core> = cpp) compares it with its
//   own field by field and writes the C++ one on a match.
// ----------------------------------------------------------- //
#ifndef OSA_SIP_RUN_ETF_LIST_H
#define OSA_SIP_RUN_ETF_LIST_H

#include <algorithm>
#include <cmath>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "sip_run_csv.h"
#include "sip_run_etf.h"

namespace siprun {

// etf_policy.POOL_INFO: ticker -> (sector, the other side of its pair)
inline const std::map<std::string, std::pair<std::string, std::string>> &etf_pool_info() {
  static const std::map<std::string, std::pair<std::string, std::string>> m = {
    {"SOXL", {"Semiconductors", "SOXS"}}, {"SOXS", {"Semiconductors", "SOXL"}},
    {"TECL", {"Technology", "TECS"}}, {"TECS", {"Technology", "TECL"}},
    {"TQQQ", {"Nasdaq 100", "SQQQ"}}, {"SQQQ", {"Nasdaq 100", "TQQQ"}},
    {"SPXL", {"S&P 500", "SPXS"}}, {"SPXS", {"S&P 500", "SPXL"}},
    {"UPRO", {"S&P 500", "SPXU"}}, {"SPXU", {"S&P 500", "UPRO"}},
    {"UDOW", {"Dow 30", "SDOW"}}, {"SDOW", {"Dow 30", "UDOW"}},
    {"TNA", {"Small caps", "TZA"}}, {"TZA", {"Small caps", "TNA"}},
    {"URTY", {"Small caps", "SRTY"}}, {"SRTY", {"Small caps", "URTY"}},
    {"LABU", {"Biotech", "LABD"}}, {"LABD", {"Biotech", "LABU"}},
    {"FNGU", {"FANG+", "FNGD"}}, {"FNGD", {"FANG+", "FNGU"}},
    {"BULZ", {"FANG & Innovation", "BERZ"}}, {"BERZ", {"FANG & Innovation", "BULZ"}},
    {"GDXU", {"Gold miners", "GDXD"}}, {"GDXD", {"Gold miners", "GDXU"}},
    {"YINN", {"China", "YANG"}}, {"YANG", {"China", "YINN"}},
    {"OILU", {"Oil & gas E&P", "OILD"}}, {"OILD", {"Oil & gas E&P", "OILU"}},
    {"NRGU", {"Big oil", ""}}, {"WTID", {"Energy", ""}},
    {"FAS", {"Financials", "FAZ"}}, {"FAZ", {"Financials", "FAS"}},
    {"DPST", {"Regional banks", ""}},
    {"EDC", {"Emerging markets", "EDZ"}}, {"EDZ", {"Emerging markets", "EDC"}},
    {"TMF", {"20+ year Treasuries", "TMV"}}, {"TMV", {"20+ year Treasuries", "TMF"}},
    {"DRN", {"Real estate", "DRV"}}, {"DRV", {"Real estate", "DRN"}},
    {"CURE", {"Healthcare", ""}}, {"PILL", {"Pharma", ""}}, {"NAIL", {"Homebuilders", ""}}, {"RETL", {"Retail", ""}},
    {"KORU", {"South Korea", ""}}, {"WEBL", {"Internet", ""}}, {"DFEN", {"Aerospace & defense", ""}},
    {"SHNY", {"Gold", ""}}, {"HIBS", {"S&P 500 high beta", ""}}, {"UTSL", {"Utilities", ""}}, {"JETD", {"Airlines", ""}},
  };
  return m;
}

// CPython 3.12+ sum() of floats: Neumaier compensated summation, the compensation added last
inline double etf_py_sum(const std::vector<double> &v) {
  if(v.empty()) return 0.0;
  double f = 0.0 + v[0], c = 0.0;
  for(size_t i = 1; i < v.size(); ++i) {
    double x = v[i], t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x;
    else c += (x - t) + f;
    f = t;
  }
  if(c != 0.0 && std::isfinite(c)) f += c;
  return f;
}

// str() of a JSON number as Python prints it (int as int, float as repr)
inline std::string etf_py_num(const json &v) {
  if(v.is_number_integer() || v.is_number_unsigned()) return std::to_string(v.get<long long>());
  if(v.is_number()) return py_repr(v.get<double>());
  if(v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if(v.is_string()) return v.get<std::string>();
  return "None";
}

inline std::string etf_fmt(const char *f, double x) { char b[128]; std::snprintf(b, sizeof b, f, x); return b; }

// round(x, 2): the exact binary value rounded (glibc printf), read back
inline double etf_fmt_round2(double x) { return std::isfinite(x) ? std::strtod(etf_fmt("%.2f", x).c_str(), nullptr) : x; }

// f"{x:,.0f}"
inline std::string etf_commas0(double x) {
  std::string s = etf_fmt("%.0f", x);
  bool neg = !s.empty() && s[0] == '-';
  std::string d = neg ? s.substr(1) : s, out;
  for(size_t i = 0; i < d.size(); i++) {
    if(i && (d.size() - i) % 3 == 0) out += ',';
    out += d[i];
  }
  return neg ? "-" + out : out;
}

inline bool etf_num(const json &b, const char *k, double &x) {      // etf_policy._f: a finite float
  if(!b.contains(k)) return false;
  const json &v = b[k];
  if(v.is_number() && !v.is_boolean()) x = v.get<double>();
  else if(v.is_boolean()) x = v.get<bool>() ? 1.0 : 0.0;
  else if(v.is_string()) { try { size_t p; x = std::stod(v.get<std::string>(), &p); } catch(...) { return false; } }
  else return false;
  return std::isfinite(x);
}

inline json etf_metrics(const std::vector<json> &raw, long lookback, long norm_lookback) {
  struct B { double o, h, l, c, v; std::string d; };
  std::vector<B> bars;
  for(auto &b : raw) {
    B x;
    if(!etf_num(b, "o", x.o) || !etf_num(b, "h", x.h) || !etf_num(b, "l", x.l) || !etf_num(b, "c", x.c) ||
       !etf_num(b, "v", x.v)) continue;
    x.d = b.contains("d") ? (b["d"].is_string() ? b["d"].get<std::string>() : etf_py_num(b["d"])) : "";
    bars.push_back(x);
  }
  json out = {{"sessions", 0}, {"atr_pct", nullptr}, {"range_pct", nullptr}, {"avg_volume", nullptr},
              {"dollar_volume", nullptr}, {"norm_atr_pct", nullptr}, {"speed_ratio", nullptr}, {"speed_score", nullptr},
              {"last_close", nullptr}, {"last_day", ""}};
  if(bars.size() < 2) return out;
  std::vector<std::pair<bool, double>> tr;
  for(size_t i = 1; i < bars.size(); i++) {
    double pc = bars[i - 1].c;
    if(pc > 0) tr.push_back({true, (std::max(bars[i].h, pc) - std::min(bars[i].l, pc)) / pc * 100});
    else tr.push_back({false, 0});
  }
  auto tail = [](size_t n, long k) { return k <= 0 ? (size_t)0 : (n > (size_t)k ? n - (size_t)k : 0); };
  size_t r0 = tail(bars.size(), lookback);
  std::vector<double> rtr, ntr, rng, vol, dv;
  for(size_t i = tail(tr.size(), lookback); i < tr.size(); i++) if(tr[i].first) rtr.push_back(tr[i].second);
  for(size_t i = tail(tr.size(), norm_lookback); i < tr.size(); i++) if(tr[i].first) ntr.push_back(tr[i].second);
  for(size_t i = r0; i < bars.size(); i++) {
    if(bars[i].o > 0) rng.push_back((bars[i].h - bars[i].l) / bars[i].o * 100);
    vol.push_back(bars[i].v);
    dv.push_back(bars[i].c * bars[i].v);
  }
  size_t nrecent = bars.size() - r0;
  out["sessions"] = std::min(nrecent, rtr.size());
  out["last_close"] = bars.back().c;
  out["last_day"] = bars.back().d;
  double atr = 0, norm = 0, range = 0;
  if(!rtr.empty()) out["atr_pct"] = atr = etf_py_sum(rtr) / (double)rtr.size();
  if(!ntr.empty()) out["norm_atr_pct"] = norm = etf_py_sum(ntr) / (double)ntr.size();
  if(!rng.empty()) out["range_pct"] = range = etf_py_sum(rng) / (double)rng.size();
  out["avg_volume"] = etf_py_sum(vol) / (double)nrecent;
  out["dollar_volume"] = etf_py_sum(dv) / (double)nrecent;
  if(!rtr.empty() && !ntr.empty() && norm != 0) out["speed_ratio"] = atr / norm;
  if(!rtr.empty() && !rng.empty() && !out["speed_ratio"].is_null())
    out["speed_score"] = (atr + range) / 2 * out["speed_ratio"].get<double>();
  return out;
}

// etf_policy.rank
inline json etf_rank(const std::map<std::string, json> &numbers, const json &p, const json &names, const json &overrides) {
  std::vector<std::string> pool;
  for(auto &t : p["etf_pool_3x"]) pool.push_back(t.get<std::string>());
  auto in_pool = [&](const std::string &t) { return std::find(pool.begin(), pool.end(), t) != pool.end(); };
  long lb = p["etf_lookback"].get<long>();
  json rows = json::object();
  std::vector<std::string> passing;
  for(auto &t : pool) {
    auto it = numbers.find(t);
    json m = it != numbers.end() ? it->second : etf_metrics({}, lb, p["etf_norm_lookback"].get<long>());
    auto pi = etf_pool_info().find(t);
    std::string sector = pi != etf_pool_info().end() ? pi->second.first : "Other";
    std::string pair = pi != etf_pool_info().end() ? pi->second.second : "";
    m["sector"] = sector;
    m["pair"] = (!pair.empty() && in_pool(pair)) ? pair : "";
    m["in"] = false;
    m["rank"] = nullptr;
    std::vector<std::string> why;
    if(names.is_object() && names.contains(t)) {
      std::string company = names[t].is_string() ? names[t].get<std::string>() : "";
      EtfClass c = etf_classify(t, company, "Exchange Traded Fund", overrides);
      m["company"] = names[t];
      if(c.leverage != 3.0) why.push_back("not a 3x fund by its name (" + c.note + ")");
    }
    if(m["sessions"].get<long>() < lb) {
      why.push_back(std::to_string(m["sessions"].get<long>()) + " sessions of bars (needs " + etf_py_num(p["etf_lookback"]) + ")");
    } else {
      const std::pair<const char *, const char *> checks[] = {
        {"avg_volume", "average volume"}, {"dollar_volume", "dollar volume"}, {"atr_pct", "ATR %"},
        {"range_pct", "intraday range %"}};
      const char *floors[] = {"etf_min_avg_volume", "etf_min_dollar_volume", "etf_min_atr_pct", "etf_min_intraday_range_pct"};
      for(int i = 0; i < 4; i++) {
        double floor = p[floors[i]].get<double>();
        const json &v = m[checks[i].first];
        if(v.is_null() || v.get<double>() < floor) {
          std::string val = v.is_null() ? "None" : py_repr(etf_fmt_round2(v.get<double>()));
          why.push_back(std::string(checks[i].second) + " " + val + " under " + py_g(floor));
        }
      }
    }
    std::string w;
    for(size_t i = 0; i < why.size(); i++) w += (i ? "; " : "") + why[i];
    m["why"] = w;
    rows[t] = m;
    if(why.empty() && !m["speed_score"].is_null()) passing.push_back(t);
  }
  std::stable_sort(passing.begin(), passing.end(), [&](const std::string &a, const std::string &b) {
    double x = rows[a]["speed_score"].get<double>(), y = rows[b]["speed_score"].get<double>();
    if(x != y) return x > y;
    return a < b;
  });
  for(size_t i = 0; i < passing.size(); i++) rows[passing[i]]["rank"] = i + 1;
  std::vector<std::string> selected;
  long cap = (long)p["etf_max"].get<double>();
  auto has = [](const std::vector<std::string> &v, const std::string &t) { return std::find(v.begin(), v.end(), t) != v.end(); };
  std::string nlb = etf_py_num(p["etf_norm_lookback"]);
  for(auto &t : passing) {
    if(has(selected, t)) continue;
    std::string pair = rows[t]["pair"].get<std::string>();
    std::vector<std::string> unit = (!pair.empty() && has(passing, pair) && !has(selected, pair))
                                    ? std::vector<std::string>{t, pair} : std::vector<std::string>{t};
    if((long)(selected.size() + unit.size()) > cap) {
      rows[t]["why"] = "speed rank " + std::to_string(rows[t]["rank"].get<long>()) + ": no room under etf_max " +
                       std::to_string(cap) + (unit.size() == 2 ? " for the " + t + "/" + pair + " pair" : "");
      continue;
    }
    for(auto &u : unit) {
      selected.push_back(u);
      json &r = rows[u];
      r["in"] = true;
      r["why"] = "speed rank " + std::to_string(r["rank"].get<long>()) + " (" + etf_fmt("%.2f", r["speed_score"].get<double>()) +
                 "): ATR " + etf_fmt("%.1f", r["atr_pct"].get<double>()) + "%, range " + etf_fmt("%.1f", r["range_pct"].get<double>()) +
                 "%, x" + etf_fmt("%.2f", r["speed_ratio"].get<double>()) + " its " + nlb + " session norm, $" +
                 etf_commas0(r["dollar_volume"].get<double>() / 1e6) + "M a day" + (u != t ? "; kept with its pair " + t : "");
    }
  }
  return {{"selected", selected}, {"etfs", rows}};
}

inline int etf_list_main(const std::string &request_file) {
  json rq;
  std::string er;
  if(!read_json(request_file, rq, er) || !rq.is_object()) { std::cerr << "osa_sip_run: " << er << "\n"; return 1; }
  const json &p = rq["params"];
  std::map<std::string, std::vector<json>> bars;
  std::ifstream in(rq.value("bars_file", ""));
  if(!in) { std::cerr << "osa_sip_run: cannot read the bars file\n"; return 1; }
  std::string line;
  while(std::getline(in, line)) {
    json j;
    try { j = json::parse(line); } catch(...) { continue; }
    if(!j.is_object() || j.value("k", "") != "d" || !j.contains("s") || !j["s"].is_string() || j["s"].get<std::string>().empty()) continue;
    bars[j["s"].get<std::string>()].push_back(j);
  }
  for(auto &kv : bars)
    std::stable_sort(kv.second.begin(), kv.second.end(), [](const json &a, const json &b) {
      return a.value("d", std::string()) < b.value("d", std::string());
    });
  long lb = (long)p["etf_lookback"].get<double>(), nlb = (long)p["etf_norm_lookback"].get<double>();
  std::map<std::string, json> numbers;
  for(auto &t : p["etf_pool_3x"]) {
    auto it = bars.find(t.get<std::string>());
    numbers[t.get<std::string>()] = etf_metrics(it == bars.end() ? std::vector<json>() : it->second, lb, nlb);
  }
  json ranked = etf_rank(numbers, p, rq.contains("names") ? rq["names"] : json::object(),
                         rq.contains("overrides") ? rq["overrides"] : json::object());
  json params = json::object();
  for(const char *k : {"etf_pool_3x", "etf_allowlist", "etf_denylist", "etf_lookback", "etf_norm_lookback", "etf_max",
                       "etf_min_atr_pct", "etf_min_intraday_range_pct", "etf_min_avg_volume", "etf_min_dollar_volume",
                       "etf_max_age_hours", "etf_add_to_run"})
    if(p.contains(k)) params[k] = p[k];
  json doc = {{"version", 1}, {"generated", rq.value("generated", "")}, {"generated_epoch", rq["generated_epoch"]},
              {"source", rq.value("source", "")}, {"params", params}, {"selected", ranked["selected"]},
              {"etfs", ranked["etfs"]}};
  std::cout << doc.dump() << "\n";
  return 0;
}

}  // namespace siprun

#endif
