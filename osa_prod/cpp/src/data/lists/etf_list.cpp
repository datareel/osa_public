// SPDX-License-Identifier: GPL-3.0-or-later
#include "etf_list.h"

#include <algorithm>
#include <cmath>
#include <regex>

namespace osa::lists {

namespace {

// ticker -> (sector, the other side of its pair)
const std::map<std::string, std::pair<std::string, std::string>> &pool_info() {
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

// ASCII lower case, runs of ASCII white space as one space, trimmed
std::string norm_name(const std::string &s) {
  std::string out, word;
  auto flush = [&]() {
    if(word.empty()) return;
    if(!out.empty()) out += ' ';
    out += word;
    word.clear();
  };
  for(char ch : s) {
    if(ch == ' ' || ch == '\t' || ch == '\n' || ch == '\v' || ch == '\f' || ch == '\r') { flush(); continue; }
    word += (ch >= 'A' && ch <= 'Z') ? (char)(ch + 32) : ch;
  }
  flush();
  return out;
}

struct NameRe {
  std::regex factor{R"((\d+(?:\.\d+)?)\s*x\b)"}, percent{R"(\b(\d{3})%)"}, leveraged_n{R"(\b(\d+(?:\.\d+)?)\s+leveraged\b)"},
      ultrapro{R"(\bultra\s?pro\b)"}, ultrashort{R"(\bultrashort\b)"}, ultra{R"(\bultra\b)"}, shortw{R"(\bshort\b)"},
      short_not_inverse{
          R"(\bshort[\s-]*(term|duration|maturity|income|dated|government|bond|treasury|municipal|fixed)\b|long\s*/\s*short|\bshort\s+option\b)"},
      factor_short{R"(\d(?:\.\d+)?\s*x\s+(daily\s+)?short\b|\bshort\b[^,;]*?\b\d(?:\.\d+)?\s*x\b)"},
      inverse_word{R"(\b(bear|bearish|inverse)\b)"}, leverage_word{R"(\b(leveraged|daily\s+target|bull|bear)\b)"},
      issuer_lever{R"(\b(daily|long|short)\b)"}, levered{R"(\b(leveraged|daily)\b)"},
      issuer{R"(^(direxion|graniteshares|leverage\s+shares|defiance\s+daily|tradr|t-rex|microsectors|max\b))"};
};
const NameRe &re() {
  static NameRe r;
  return r;
}

// the leverage a fund's name says (etf_class.leverage_from_name)
void leverage_from_name(const std::string &company, double &lev_out, bool &inverse_out, std::string &note_out) {
  const NameRe &R = re();
  std::string n = norm_name(company);
  bool have = false, sign_minus = false;
  double lev = 0;
  std::string note;
  auto digit = [](char c) { return c >= '0' && c <= '9'; };
  auto alnum = [&](char c) { return digit(c) || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); };
  for(auto it = std::sregex_iterator(n.begin(), n.end(), R.factor); it != std::sregex_iterator(); ++it) {
    size_t s = (size_t)it->position(0);
    if(s > 0 && (digit(n[s - 1]) || n[s - 1] == '.')) continue;   // part of a bigger number
    lev = std::strtod((*it)[1].str().c_str(), nullptr);
    have = true;
    sign_minus = s > 0 && n[s - 1] == '-' && (s == 1 || !alnum(n[s - 2]));
    note = "name factor " + (*it)[0].str();
    break;
  }
  std::smatch m;
  if(!have && std::regex_search(n, m, R.percent)) {
    lev = std::strtod(m[1].str().c_str(), nullptr) / 100.0;
    have = true;
    note = "name " + m[0].str();
  }
  if(!have && std::regex_search(n, m, R.leveraged_n)) {
    lev = std::strtod(m[1].str().c_str(), nullptr);
    have = true;
    note = "name " + m[0].str();
  }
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
  lev_out = lev;
  inverse_out = inverse;
  note_out = note;
}

J opt(const Opt &o) { return o ? J(*o) : J(); }
Opt opt_from(const J &row, const char *k) {
  if(row.contains(k) && row[k].is_number()) return row[k].get<double>();
  return std::nullopt;
}

double mean(const std::vector<double> &v) { return py_fsum(v) / (double)v.size(); }

// a[-k:] of n items: the first index
size_t tail_from(size_t n, long k) { return k <= 0 ? 0 : (n > (size_t)k ? n - (size_t)k : 0); }

}  // namespace

Overrides load_overrides(const std::string &path) {
  Overrides out;
  std::string text;
  if(!read_text(path, text)) return out;
  J doc = J::parse(text, nullptr, false);
  if(doc.is_discarded() || !doc.is_object()) return out;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    if(it.key().rfind("_", 0) == 0 || !it.value().is_object()) continue;
    const J &v = it.value();
    if(!v.contains("leverage") || !v["leverage"].is_number() || v["leverage"].get<double>() < 0) continue;
    Override o;
    o.leverage = std::fabs(v["leverage"].get<double>());
    o.inverse = v.contains("inverse") && v["inverse"].is_boolean() && v["inverse"].get<bool>();
    o.note = v.contains("note") && v["note"].is_string() ? v["note"].get<std::string>() : "";
    out[ascii_upper(py_strip(it.key()))] = o;
  }
  return out;
}

EtfClass classify_fund(const std::string &ticker, const std::string &company, const Overrides &ov) {
  EtfClass c;
  auto it = ov.find(ascii_upper(py_strip(ticker)));
  c.etf = true;
  if(it != ov.end()) {
    c.leverage = it->second.leverage;
    c.inverse = it->second.inverse;
    c.source = "override";
    c.note = it->second.note.empty() ? "override" : it->second.note;
    return c;
  }
  leverage_from_name(company, c.leverage, c.inverse, c.note);
  c.source = "name";
  return c;
}

EtfMetrics etf_metrics(const std::vector<DailyBar> &all, long lookback, long norm_lookback) {
  std::vector<DailyBar> bars;
  for(auto &b : all)
    if(std::isfinite(b.o) && std::isfinite(b.h) && std::isfinite(b.l) && std::isfinite(b.c) && std::isfinite(b.v)) bars.push_back(b);
  EtfMetrics m;
  if(bars.size() < 2) return m;
  // true range % per session (none when the previous close is not positive: it keeps its place in the windows)
  std::vector<std::pair<bool, double>> tr;
  for(size_t i = 1; i < bars.size(); i++) {
    double pc = bars[i - 1].c;
    if(pc > 0) tr.push_back({true, (std::max(bars[i].h, pc) - std::min(bars[i].l, pc)) / pc * 100});
    else tr.push_back({false, 0});
  }
  size_t r0 = tail_from(bars.size(), lookback);
  std::vector<double> rtr, ntr, rng, vol, dv;
  for(size_t i = tail_from(tr.size(), lookback); i < tr.size(); i++)
    if(tr[i].first) rtr.push_back(tr[i].second);
  for(size_t i = tail_from(tr.size(), norm_lookback); i < tr.size(); i++)
    if(tr[i].first) ntr.push_back(tr[i].second);
  for(size_t i = r0; i < bars.size(); i++) {
    if(bars[i].o > 0) rng.push_back((bars[i].h - bars[i].l) / bars[i].o * 100);
    vol.push_back(bars[i].v);
    dv.push_back(bars[i].c * bars[i].v);
  }
  size_t nrecent = bars.size() - r0;
  m.sessions = (long)std::min(nrecent, rtr.size());
  m.last_close = bars.back().c;
  m.last_day = bars.back().day;
  if(!rtr.empty()) m.atr_pct = mean(rtr);
  if(!ntr.empty()) m.norm_atr_pct = mean(ntr);
  if(!rng.empty()) m.range_pct = mean(rng);
  m.avg_volume = py_fsum(vol) / (double)nrecent;
  m.dollar_volume = py_fsum(dv) / (double)nrecent;
  if(m.atr_pct && m.norm_atr_pct && *m.norm_atr_pct != 0) m.speed_ratio = *m.atr_pct / *m.norm_atr_pct;
  if(m.atr_pct && m.range_pct && m.speed_ratio) m.speed_score = (*m.atr_pct + *m.range_pct) / 2 * *m.speed_ratio;
  return m;
}

J etf_metrics_json(const EtfMetrics &m) {
  return J{{"sessions", m.sessions},          {"atr_pct", opt(m.atr_pct)},
           {"range_pct", opt(m.range_pct)},   {"avg_volume", opt(m.avg_volume)},
           {"dollar_volume", opt(m.dollar_volume)}, {"norm_atr_pct", opt(m.norm_atr_pct)},
           {"speed_ratio", opt(m.speed_ratio)}, {"speed_score", opt(m.speed_score)},
           {"last_close", opt(m.last_close)}, {"last_day", m.last_day}};
}

EtfMetrics etf_metrics_from_json(const J &row) {
  EtfMetrics m;
  m.sessions = row.value("sessions", 0L);
  m.atr_pct = opt_from(row, "atr_pct");
  m.range_pct = opt_from(row, "range_pct");
  m.avg_volume = opt_from(row, "avg_volume");
  m.dollar_volume = opt_from(row, "dollar_volume");
  m.norm_atr_pct = opt_from(row, "norm_atr_pct");
  m.speed_ratio = opt_from(row, "speed_ratio");
  m.speed_score = opt_from(row, "speed_score");
  m.last_close = opt_from(row, "last_close");
  m.last_day = row.value("last_day", std::string());
  return m;
}

J build_etf_doc(const ListsConfig &cfg, const EtfInputs &in) {
  const auto &pool = cfg.etf_pool_3x;
  auto has = [](const std::vector<std::string> &v, const std::string &t) { return std::find(v.begin(), v.end(), t) != v.end(); };
  const long lb = cfg.etf_lookback;
  J rows = J::object();
  std::vector<std::string> passing;
  for(auto &t : pool) {
    auto mi = in.metrics.find(t);
    J m = etf_metrics_json(mi != in.metrics.end() ? mi->second : EtfMetrics());
    auto pi = pool_info().find(t);
    std::string sector = pi != pool_info().end() ? pi->second.first : "Other";
    std::string pair = pi != pool_info().end() ? pi->second.second : "";
    m["sector"] = sector;
    m["pair"] = (!pair.empty() && has(pool, pair)) ? pair : "";
    m["in"] = false;
    m["rank"] = nullptr;
    std::vector<std::string> why;
    auto ni = in.names.find(t);
    if(ni != in.names.end()) {
      EtfClass c = classify_fund(t, ni->second, in.overrides);
      m["company"] = ni->second;
      if(c.leverage != 3.0) why.push_back("not a 3x fund by its name (" + c.note + ")");
    }
    long sessions = m["sessions"].get<long>();
    if(sessions < lb) {
      why.push_back(std::to_string(sessions) + " sessions of bars (needs " + std::to_string(lb) + ")");
    } else {
      struct Check { const char *key, *label; double floor; };
      const Check checks[] = {{"avg_volume", "average volume", (double)cfg.etf_min_avg_volume},
                              {"dollar_volume", "dollar volume", (double)cfg.etf_min_dollar_volume},
                              {"atr_pct", "ATR %", cfg.etf_min_atr_pct},
                              {"range_pct", "intraday range %", cfg.etf_min_intraday_range_pct}};
      for(auto &ck : checks) {
        const J &v = m[ck.key];
        if(v.is_null() || v.get<double>() < ck.floor) {
          std::string val = v.is_null() ? "None" : py_float(py_round2(v.get<double>()));
          why.push_back(std::string(ck.label) + " " + val + " under " + fmt("%g", ck.floor));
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
  for(size_t i = 0; i < passing.size(); i++) rows[passing[i]]["rank"] = (long)(i + 1);
  std::vector<std::string> selected;
  const long cap = cfg.etf_max;
  const std::string nlb = std::to_string(cfg.etf_norm_lookback);
  for(auto &t : passing) {
    if(has(selected, t)) continue;
    std::string pair = rows[t]["pair"].get<std::string>();
    std::vector<std::string> unit = (!pair.empty() && has(passing, pair) && !has(selected, pair))
                                        ? std::vector<std::string>{t, pair}
                                        : std::vector<std::string>{t};
    if((long)(selected.size() + unit.size()) > cap) {
      rows[t]["why"] = "speed rank " + std::to_string(rows[t]["rank"].get<long>()) + ": no room under etf_max " +
                       std::to_string(cap) + (unit.size() == 2 ? " for the " + t + "/" + pair + " pair" : "");
      continue;
    }
    for(auto &u : unit) {
      selected.push_back(u);
      J &r = rows[u];
      r["in"] = true;
      r["why"] = "speed rank " + std::to_string(r["rank"].get<long>()) + " (" + fmt("%.2f", r["speed_score"].get<double>()) +
                 "): ATR " + fmt("%.1f", r["atr_pct"].get<double>()) + "%, range " + fmt("%.1f", r["range_pct"].get<double>()) +
                 "%, x" + fmt("%.2f", r["speed_ratio"].get<double>()) + " its " + nlb + " session norm, $" +
                 commas0(r["dollar_volume"].get<double>() / 1e6) + "M a day" + (u != t ? "; kept with its pair " + t : "");
    }
  }
  return J{{"version", 1},
           {"generated", in.generated},
           {"generated_epoch", in.generated_epoch},
           {"source", in.source},
           {"params", cfg.etf_params()},
           {"selected", selected},
           {"etfs", rows}};
}

std::string etf_file_text(const J &doc) { return py_dumps(doc, 1) + "\n"; }

}  // namespace osa::lists
