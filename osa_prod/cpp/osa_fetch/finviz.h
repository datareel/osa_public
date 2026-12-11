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
// finviz.h: Finviz Elite in C++ (get_market_data/finvizelite/client.py and
// osa_sip/universe.py): the export URL and CSV fetch (retries, the scaled
// magnitude columns to base units), normalize_finviz, the tables joined by
// ticker (an outer merge: tickers in sorted order), the movers pass, the
// gainers and after-hours passes, the pre-screen filters and score.
// A frame is a list of rows (json objects) with its column order; a cell
// is a string (text columns), a number or null (NaN / missing).
// The token goes in the export URL's auth parameter (Finviz's API); it is
// never printed and is redacted from every error.
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_FINVIZ_H
#define OSA_FETCH_FINVIZ_H

#include <algorithm>
#include <chrono>
#include <cmath>
#include <regex>
#include <thread>

#include "fetch_common.h"
#include "nlohmann/json.hpp"

namespace osafetch {

using ojson = nlohmann::ordered_json;

struct DFrame {
  std::vector<std::string> cols;
  std::vector<ojson> rows;                          // each row: col -> value (missing = NaN)
  bool has(const std::string &c) const { return std::find(cols.begin(), cols.end(), c) != cols.end(); }
  void add_col(const std::string &c) { if(!has(c)) cols.push_back(c); }
};

inline double NaNv() { return std::numeric_limits<double>::quiet_NaN(); }
inline double cnum(const ojson &r, const std::string &c) {
  auto it = r.find(c);
  if(it == r.end() || !it->is_number()) return NaNv();
  return it->get<double>();
}
inline std::string cstr(const ojson &r, const std::string &c) {
  auto it = r.find(c);
  return (it != r.end() && it->is_string()) ? it->get<std::string>() : "";
}

static const char *EXPORT_URL = "https://elite.finviz.com/export";      // export.ashx 301s here since 11/04
inline int view_code(const std::string &t) {
  static const std::map<std::string, int> m = {{"overview", 111}, {"valuation", 121}, {"ownership", 131}, {"performance", 141},
                                               {"financial", 161}, {"technical", 171}, {"afterhours", 152},
                                               {"profile", 152}};
  auto it = m.find(t);
  return it == m.end() ? -1 : it->second;
}
inline std::string avg_volume_code(const std::string &label) {
  static const std::map<std::string, std::string> m = {{"Over 50K", "sh_avgvol_o50"}, {"Over 100K", "sh_avgvol_o100"},
    {"Over 200K", "sh_avgvol_o200"}, {"Over 300K", "sh_avgvol_o300"}, {"Over 400K", "sh_avgvol_o400"}, {"Over 500K", "sh_avgvol_o500"},
    {"Over 750K", "sh_avgvol_o750"}, {"Over 1M", "sh_avgvol_o1000"}, {"Over 2M", "sh_avgvol_o2000"}};
  if(trim(label) == "Any") return "";                  // no average-volume filter (the profile table)
  auto it = m.find(trim(label));
  if(it != m.end()) return it->second;
  if(label.rfind("sh_avgvol_", 0) == 0) return label;
  throw FetchError("unknown average-volume filter " + label);
}

inline std::string export_url(const std::string &table, const std::string &exchange, const std::string &auth,
                              const std::string &avg_volume, const std::vector<std::string> &extra, const std::string &sort,
                              const std::string &geo) {
  static const std::map<std::string, std::string> ex = {{"NASDAQ", "exch_nasd"}, {"NYSE", "exch_nyse"}, {"AMEX", "exch_amex"}};
  // ALL: no exchange filter, one request (the profile table: every listing, Cboe too)
  std::vector<std::string> parts = {exchange == "ALL" ? std::string() : ex.at(exchange), avg_volume_code(avg_volume),
                                    geo != "all" ? std::string("geo_usa") : std::string()};
  for(auto &c : extra) parts.push_back(c);
  std::string codes;
  for(auto &c : parts) if(!c.empty()) codes += (codes.empty() ? "" : ",") + c;
  std::vector<std::pair<std::string, std::string>> q = {{"v", std::to_string(view_code(table))}, {"f", codes}, {"auth", auth}};
  if(table == "afterhours") q.push_back({"c", "1,2,3,4,5,6,61,63,64,65,66,67,71,72,141"});
  if(table == "profile") q.push_back({"c", "1,2,3,4,6,25,30,31,68"});     // client.COLUMN_CODES['profile']
  if(!sort.empty()) q.push_back({"o", sort});
  return std::string(EXPORT_URL) + "?" + query(q);
}

// a CSV (pandas read_csv semantics for what the screens read: a field is text; numbers are parsed by the readers)
inline std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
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

// universe.parse_number / client.parse_number
inline double parse_number(std::string t) {
  t = trim(t);
  std::string o;
  for(char c : t) if(c != ',' && c != '$') o += c;
  if(o.empty() || o == "-" || o == "--" || o == "N/A" || o == "NA" || o == "nan" || o == "NaN" || o == "None") return NaNv();
  double scale = 1.0;
  if(o.back() == '%') { o.pop_back(); scale = 0.01; }
  else if(o.back() == 'K' || o.back() == 'M' || o.back() == 'B' || o.back() == 'T') {
    scale = o.back() == 'K' ? 1e3 : o.back() == 'M' ? 1e6 : o.back() == 'B' ? 1e9 : 1e12;
    o.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(o.c_str(), &end);
  if(end == o.c_str() || *end) return NaNv();
  return v * scale;
}
// pandas' CSV float parser (tokenizer.c precise_xstrtod): up to 17 digits summed in a double, then one multiply or
// divide by a power of ten. Not always the correctly rounded value (a 17 digit '2126469999.9999998' reads as
// 2126470000.0), so a value pandas read from a CSV is matched only by the same algorithm. NaN when not a number.
inline double pandas_xstrtod(const std::string &text) {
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
  if(digits == 0) return NaNv();
  if(neg) number = -number;
  if(*p == 'e' || *p == 'E') {
    p++;
    bool en = false;
    if(*p == '-') { en = true; p++; } else if(*p == '+') p++;
    if(!(*p >= '0' && *p <= '9')) return NaNv();
    int n = 0;
    while(*p >= '0' && *p <= '9') { n = n * 10 + (*p - '0'); p++; }
    exponent += en ? -n : n;
  }
  while(*p == ' ' || *p == '\t') p++;
  if(*p) return NaNv();
  if(exponent > 308) return neg ? -HUGE_VAL : HUGE_VAL;
  if(exponent > 0) number *= e[exponent];
  else if(exponent < -308) { if(exponent < -616) number = 0.; else { number /= e[-308 - exponent]; number /= e[308]; } }
  else number /= e[-exponent];
  return number;
}

// pd.to_numeric(errors='coerce') of a CSV field
inline double to_numeric(const std::string &t) {
  std::string s = trim(t);
  if(s.empty()) return NaNv();
  char *end = nullptr;
  double v = std::strtod(s.c_str(), &end);
  return (end == s.c_str() || *end) ? NaNv() : v;
}

// client._fetch_csv: the export as raw text rows (header first); the Elite magnitude columns scaled to base units
struct RawTable { std::vector<std::string> cols; std::vector<std::vector<std::string>> rows; std::map<std::string, std::vector<double>> scaled; };

inline RawTable fetch_table(const std::string &url, double timeout, const std::string &auth) {
  std::string body = http_get(url, {"User-Agent: OSA market data (Finviz Elite export)"}, timeout, {auth});
  RawTable t;
  if(trim(body).empty()) throw FetchError("empty Finviz export (no header row)");   // a real export always has its header
  auto rows = csv_rows(body);
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end())
    throw FetchError("no table in the export (check the auth token, subscription or filters)");
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  auto no = std::find(t.cols.begin(), t.cols.end(), "No.");
  if(no != t.cols.end()) {
    size_t k = (size_t)(no - t.cols.begin());
    t.cols.erase(no);
    for(auto &r : t.rows) if(k < r.size()) r.erase(r.begin() + (long)k);
  }
  return t;
}

// client.export_table: one table for every exchange, concatenated (retried; FetchError when an exchange fails)
inline RawTable export_table(const std::string &table, const std::string &auth, const std::string &avg_volume,
                             const std::vector<std::string> &extra, const std::string &sort, const std::string &geo,
                             double sleep_sec, int retries = 3, double retry_wait = 60, double timeout = 60) {
  if(auth.empty()) throw FetchError("no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)");
  RawTable all;
  bool first = true;
  for(const char *ex : {"NASDAQ", "NYSE", "AMEX"}) {
    if(!first && sleep_sec > 0) std::this_thread::sleep_for(std::chrono::milliseconds((long)(sleep_sec * 1000)));
    first = false;
    std::string url = export_url(table, ex, auth, avg_volume, extra, sort, geo);
    RawTable t;
    double wait = retry_wait;
    for(int attempt = 1;; attempt++) {
      try { t = fetch_table(url, timeout, auth); break; }
      catch(const FetchError &e) {
        std::string w = e.what();
        if(w.find("no table in the export") != std::string::npos || attempt > retries)
          throw FetchError(table + " table: " + ex + " could not be downloaded (" + redact(w, {auth}) + ")");
        std::this_thread::sleep_for(std::chrono::milliseconds((long)(wait * 1000)));
        wait *= 2;
      }
    }
    if(t.rows.empty()) { if(all.cols.empty()) all.cols = t.cols; continue; }
    if(all.rows.empty()) all.cols = t.cols;
    for(auto &c : t.cols) if(std::find(all.cols.begin(), all.cols.end(), c) == all.cols.end()) all.cols.push_back(c);
    for(auto &r : t.rows) {
      std::vector<std::string> row(all.cols.size());
      for(size_t i = 0; i < t.cols.size() && i < r.size(); i++)
        row[(size_t)(std::find(all.cols.begin(), all.cols.end(), t.cols[i]) - all.cols.begin())] = r[i];
      all.rows.push_back(row);
    }
  }
  return all;
}

// one exchange's export of a table (export_table's loop body; the shared movers + gainers export)
inline RawTable export_table_one(const std::string &table, const std::string &ex, const std::string &auth, const std::string &avg_volume,
                                 const std::vector<std::string> &extra, const std::string &sort, const std::string &geo,
                                 double sleep_sec, int retries = 3, double retry_wait = 60, double timeout = 60) {
  if(auth.empty()) throw FetchError("no Finviz Elite auth token (set FINVIZ_AUTH_TOKEN)");
  static bool any = false;                                   // the pause between requests, as export_table
  if(any && sleep_sec > 0) std::this_thread::sleep_for(std::chrono::milliseconds((long)(sleep_sec * 1000)));
  any = true;
  std::string url = export_url(table, ex, auth, avg_volume, extra, sort, geo);
  double wait = retry_wait;
  for(int attempt = 1;; attempt++) {
    try { return fetch_table(url, timeout, auth); }
    catch(const FetchError &e) {
      std::string w = e.what();
      if(w.find("no table in the export") != std::string::npos || attempt > retries)
        throw FetchError(table + " table: " + ex + " could not be downloaded (" + redact(w, {auth}) + ")");
      std::this_thread::sleep_for(std::chrono::milliseconds((long)(wait * 1000)));
      wait *= 2;
    }
  }
}

// the raw table as pandas would hold it after _scale_units, written back as CSV (the cache file the download
// script writes): Market Cap / Shares Outstanding / Shares Float x 1e6, Average Volume x 1e3, as floats
inline const std::map<std::string, double> &unit_scale() {
  static const std::map<std::string, double> m = {{"Market Cap", 1e6}, {"Shares Outstanding", 1e6}, {"Shares Float", 1e6}, {"Average Volume", 1e3}};
  return m;
}

static const std::map<std::string, std::string> &finviz_columns() {
  static const std::map<std::string, std::string> m = {
    {"Ticker", "Ticker"}, {"Company", "Company"}, {"Sector", "Sector"}, {"Industry", "Industry"}, {"Country", "Country"},
    {"Market Cap", "Market_Cap"}, {"P/E", "PE"}, {"Price", "Price"}, {"Change", "Change"}, {"Change %", "Change"},
    {"Volume", "Volume"}, {"Avg Volume", "Avg_Volume"}, {"Rel Volume", "Rel_Volume"}, {"Gap", "Gap"}, {"ATR", "ATR"},
    {"RSI", "RSI"}, {"SMA20", "SMA20_Dist"}, {"SMA50", "SMA50_Dist"}, {"SMA200", "SMA200_Dist"}, {"52W High", "High52_Dist"},
    {"52W Low", "Low52_Dist"}, {"Change from Open", "Change_From_Open"}, {"Change from Open %", "Change_From_Open"},
    {"Beta", "Beta"}, {"Float", "Float"}, {"Outstanding", "Outstanding"}, {"Short Float", "Short_Float"},
    {"Short Ratio", "Short_Ratio"}, {"Insider Own", "Insider_Own"}, {"Inst Own", "Inst_Own"}, {"Perf Week", "Perf_Week"},
    {"Perf Month", "Perf_Month"}, {"Volatility W", "Volatility_W"}, {"Volatility M", "Volatility_M"}, {"Recom", "Recom"},
    {"Average Volume", "Avg_Volume"}, {"Relative Volume", "Rel_Volume"}, {"Average True Range", "ATR"},
    {"52-Week High", "High52_Dist"}, {"52-Week Low", "Low52_Dist"}, {"Shares Outstanding", "Outstanding"},
    {"Shares Float", "Float"}, {"Insider Ownership", "Insider_Own"}, {"Institutional Ownership", "Inst_Own"},
    {"Performance (Week)", "Perf_Week"}, {"Performance (Month)", "Perf_Month"}, {"Volatility (Week)", "Volatility_W"},
    {"Volatility (Month)", "Volatility_M"}};
  return m;
}
inline bool text_col(const std::string &c) { return c == "Ticker" || c == "Company" || c == "Sector" || c == "Industry" || c == "Country"; }

// universe.normalize_finviz on raw text rows (`scaled`: the magnitude columns already in base units, as the cache file)
inline DFrame normalize(const RawTable &t, bool scale_raw) {
  DFrame f;
  std::vector<std::pair<size_t, std::string>> keep;                // raw index -> new name (first of a duplicate wins)
  std::set<std::string> seen;
  for(size_t i = 0; i < t.cols.size(); i++) {
    auto it = finviz_columns().find(t.cols[i]);
    if(it == finviz_columns().end() || seen.count(it->second)) continue;
    seen.insert(it->second);
    keep.push_back({i, it->second});
    f.cols.push_back(it->second);
  }
  if(!seen.count("Ticker")) { f.cols = {"Ticker"}; return f; }
  static const std::regex tick("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  // read_csv's column types: a column whose every non-empty field is a number is numeric (pandas_xstrtod), else text
  std::vector<bool> numeric(t.cols.size(), true);
  for(size_t i = 0; i < t.cols.size(); i++)
    for(auto &r : t.rows) { const std::string c = i < r.size() ? r[i] : ""; if(!c.empty() && std::isnan(pandas_xstrtod(c))) { numeric[i] = false; break; } }
  std::set<std::string> tickers;
  for(auto &r : t.rows) {
    ojson row = ojson::object();
    for(auto &k : keep) {
      std::string cell = k.first < r.size() ? r[k.first] : "";
      if(text_col(k.second)) {
        if(k.second == "Ticker") { std::string u = trim(cell); for(auto &c : u) c = (char)std::toupper((unsigned char)c); row["Ticker"] = u; }
        else row[k.second] = cell.empty() ? ojson(nullptr) : ojson(cell);
      } else {
        double v;
        auto sc = unit_scale().find(t.cols[k.first]);
        double raw = numeric[k.first] ? pandas_xstrtod(cell) : NaNv();     // the value read_csv holds
        if(scale_raw && sc != unit_scale().end()) v = (numeric[k.first] ? raw : to_numeric(cell)) * sc->second;
        else v = numeric[k.first] ? raw : parse_number(cell);
        row[k.second] = std::isnan(v) ? ojson(nullptr) : ojson(v);
      }
    }
    std::string tk = row["Ticker"].get<std::string>();
    if(!std::regex_match(tk, tick) || tickers.count(tk)) continue;
    tickers.insert(tk);
    f.rows.push_back(row);
  }
  return f;
}

// merged.merge(df[['Ticker'] + new columns], on='Ticker', how='outer'): the union of tickers, sorted
inline DFrame merge_outer(const DFrame &a, const DFrame &b) {
  DFrame m;
  m.cols = a.cols;
  std::vector<std::string> extra;
  for(auto &c : b.cols) if(!a.has(c)) { extra.push_back(c); m.cols.push_back(c); }
  std::map<std::string, ojson> by;
  for(auto &r : a.rows) by[r["Ticker"].get<std::string>()] = r;
  for(auto &r : b.rows) {
    std::string t = r["Ticker"].get<std::string>();
    ojson &x = by[t];
    if(x.is_null()) x = ojson{{"Ticker", t}};
    for(auto &c : extra) if(r.contains(c)) x[c] = r[c];
  }
  for(auto &kv : by) m.rows.push_back(kv.second);
  return m;
}

inline std::string geo_of(const std::string &countries) { std::string c = countries; for(auto &x : c) x = (char)std::tolower((unsigned char)x); return c == "usa" ? "usa" : "all"; }
inline std::string rel_volume_filter(double x) {
  if(!(x > 0)) return "";
  double st = 0.25;
  for(double c : {0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 10.0, 20.0}) if(c <= x) st = c;
  char b[32]; snprintf(b, sizeof(b), "sh_relvol_o%g", st); return b;
}
inline std::string price_over_filter(double x) {
  if(!(x > 0)) return "";
  int st = 0;
  for(int c : {1, 2, 3, 4, 5, 7, 10, 15, 20, 30, 40, 50}) if(c <= x) st = c;
  return st ? "sh_price_o" + std::to_string(st) : "";
}
inline std::string change_up_filter(double x) {
  double pct = x * 100;
  if(!(pct > 0)) return "ta_change_u";
  int st = 0;
  for(int c : {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 15, 20}) if(c <= pct) st = c;
  return st ? "ta_change_u" + std::to_string(st) : "ta_change_u";
}

}  // namespace osafetch

#endif
