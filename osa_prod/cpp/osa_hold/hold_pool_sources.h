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

// hold_pool_sources.h: the two network sources of the TAM / FAM stock pool (osa_public
// python/osa_hold/osa_hold/universe.py elite_tables and nasdaq_table), as the hold_universe.h pool_sources() hooks:
//
//   elite   the Finviz Elite export: the overview and ownership tables of every exchange (average volume over 500K,
//           price over 5), the scaled columns (Market Cap x 1e6, Average Volume x 1e3) in base units; the token only
//           from FINVIZ_AUTH_TOKEN (never argv or a file)
//   nasdaq  the free Nasdaq stock screener (api.nasdaq.com/api/screener/stocks): ticker, name, price, the day's
//           volume, market cap, sector, industry
//
// Test hooks: OSA_HOLD_POOL_REPLAY=DIR answers from DIR/elite_overview.csv, DIR/elite_ownership.csv (the raw export,
// every exchange in one CSV) and DIR/nasdaq.json (the screener's JSON); a missing file is that table's failure.
// OSA_HOLD_POOL_RECORD=DIR keeps the raw answers there in the same form.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_POOL_SOURCES_H
#define OSA_HOLD_POOL_SOURCES_H

#include "finviz.h"
#include "hold_universe.h"

namespace hold {

inline std::string pool_env(const char *k) { const char *v = std::getenv(k); return v && *v ? v : ""; }

// a raw export table (header + rows) as CSV text, for the record files
inline std::string raw_csv(const osafetch::RawTable &t) {
  auto cell = [](const std::string &c) {
    if(c.find_first_of(",\"\n\r") == std::string::npos) return c;
    std::string q = "\"";
    for(char ch : c) { if(ch == '"') q += '"'; q += ch; }
    return q + "\"";
  };
  std::string out;
  for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + cell(t.cols[i]);
  out += "\n";
  for(auto &r : t.rows) {
    for(size_t i = 0; i < r.size(); i++) out += (i ? "," : "") + cell(r[i]);
    out += "\n";
  }
  return out;
}

// client._scale_units after pd.read_csv: the magnitude columns as numbers in base units (a cell that is not a number
// is NaN), the rest as text; then universe.normalize
inline TableRows elite_rows(const osafetch::RawTable &t) {
  std::vector<std::vector<std::string>> rows;
  rows.push_back(t.cols);
  std::vector<double> scale(t.cols.size(), 0.0);
  for(size_t i = 0; i < t.cols.size(); i++) {
    auto it = osafetch::unit_scale().find(t.cols[i]);
    if(it != osafetch::unit_scale().end()) scale[i] = it->second;
  }
  for(auto &r : t.rows) {
    std::vector<std::string> row(t.cols.size());
    for(size_t i = 0; i < t.cols.size(); i++) {
      std::string c = i < r.size() ? r[i] : "";
      if(scale[i] != 0.0) {
        double v;
        row[i] = num_cell(pandas_xstrtod(c, v) ? v * scale[i] : NAN);
      } else row[i] = c;
    }
    rows.push_back(row);
  }
  return table_rows(rows);
}

inline osafetch::RawTable raw_table_of(const std::string &text) {
  osafetch::RawTable t;
  auto rows = osafetch::csv_rows(text);
  if(rows.empty()) return t;
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  return t;
}

// universe.elite_tables
inline TableRows elite_pool(const std::function<void(const std::string &, const std::string &)> &log) {
  std::string rep = pool_env("OSA_HOLD_POOL_REPLAY"), rec = pool_env("OSA_HOLD_POOL_RECORD");
  std::string auth = pool_env("FINVIZ_AUTH_TOKEN");
  if(auth.empty() && rep.empty()) throw std::runtime_error("no screener subscription token");
  TableRows joined;
  bool fetched = false, any = false;
  for(const char *table : {"overview", "ownership"}) {
    osafetch::RawTable t;
    try {
      if(!rep.empty()) {
        std::string text;
        if(!read_file((fs::path(rep) / (std::string("elite_") + table + ".csv")).string(), text))
          throw std::runtime_error(std::string(table) + " table: not in the replay folder");
        t = raw_table_of(text);
      } else
        t = osafetch::export_table(table, auth, "Over 500K", {"sh_price_o5"}, "", "usa", 2.0, 3, 60, 60);
      if(!rec.empty()) { std::error_code ec; fs::create_directories(rec, ec); atomic_write(fs::path(rec) / (std::string("elite_") + table + ".csv"), raw_csv(t)); }
    } catch(const std::exception &e) {
      std::string why = osafetch::redact(e.what(), {auth});
      if(!fetched) throw std::runtime_error("screener export failed: " + why);
      log("WARNING", std::string("stock pool: ") + table + " table failed (" + why + "), using the day's volume");
      continue;
    }
    fetched = true;
    if(t.rows.empty()) continue;             // universe._join: an empty frame is left out
    TableRows rows = elite_rows(t);
    if(!any) joined = rows; else join_table(joined, rows);
    any = true;
  }
  if(joined.empty()) throw std::runtime_error("no table");
  return joined;
}

// osa_sip.universe.nasdaq_download: the screener rows (the API's two shapes)
inline J nasdaq_screener_rows(const J &doc) {
  if(!doc.is_object()) return J::array();
  const J &d = doc.contains("data") && doc["data"].is_object() ? doc["data"] : J();
  if(d.is_null()) return J::array();
  if(d.contains("rows") && d["rows"].is_array() && !d["rows"].empty()) return d["rows"];
  if(d.contains("table") && d["table"].is_object() && d["table"].contains("rows") && d["table"]["rows"].is_array()) return d["table"]["rows"];
  return J::array();
}

// universe.parse_number on what the Python frame holds: None -> NaN, a number as it is, a text with ',' and '$' gone
// read by float() ('%' -> x 0.01, K / M / B / T suffixes)
inline double py_parse_number(const J &v) {
  if(v.is_null() || v.is_boolean()) return NAN;
  if(v.is_number()) return v.get<double>();
  if(!v.is_string()) return NAN;
  std::string x;
  for(char c : v.get<std::string>()) if(c != ',' && c != '$') x += c;
  size_t a = x.find_first_not_of(" \t\r\n\f\v"), b = x.find_last_not_of(" \t\r\n\f\v");
  x = a == std::string::npos ? "" : x.substr(a, b - a + 1);
  if(x.empty() || x == "-" || x == "--" || x == "N/A" || x == "NA" || x == "nan" || x == "NaN" || x == "None") return NAN;
  double scale = 1.0;
  if(x.back() == '%') { x.pop_back(); scale = 0.01; }
  else if(x.back() == 'K' || x.back() == 'M' || x.back() == 'B' || x.back() == 'T') {
    scale = x.back() == 'K' ? 1e3 : x.back() == 'M' ? 1e6 : x.back() == 'B' ? 1e9 : 1e12;
    x.pop_back();
  }
  // float(): decimal text only (no hex), surrounding white space allowed
  size_t p = x.find_first_not_of(" \t\r\n\f\v"), q = x.find_last_not_of(" \t\r\n\f\v");
  x = p == std::string::npos ? "" : x.substr(p, q - p + 1);
  if(x.empty() || x.find_first_of("xX") != std::string::npos) return NAN;
  char *end = nullptr;
  double out = std::strtod(x.c_str(), &end);
  if(!end || *end) return NAN;
  return out * scale;
}

inline std::string py_strip_text(const J &v) {
  if(!v.is_string()) return "";                        // (q.get('name') or '').strip(): None / '' -> ''
  std::string s = v.get<std::string>();
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

// universe.nasdaq_table
inline TableRows nasdaq_pool() {
  std::string rep = pool_env("OSA_HOLD_POOL_REPLAY"), rec = pool_env("OSA_HOLD_POOL_RECORD");
  J doc;
  try {
    std::string body;
    if(!rep.empty()) {
      if(!read_file((fs::path(rep) / "nasdaq.json").string(), body)) throw std::runtime_error("nasdaq.json not in the replay folder");
    } else
      body = osafetch::http_get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=0&offset=0&download=true",
        {"User-Agent: Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36",
         "Accept: application/json, text/plain, */*", "Accept-Language: en-US,en;q=0.9", "Origin: https://www.nasdaq.com",
         "Referer: https://www.nasdaq.com/"}, 60, {});
    doc = J::parse(body);
    if(!rec.empty()) { std::error_code ec; fs::create_directories(rec, ec); atomic_write(fs::path(rec) / "nasdaq.json", body); }
  } catch(const std::exception &e) {
    throw std::runtime_error(std::string("Nasdaq screener failed: ") + e.what());
  }
  std::vector<std::vector<std::string>> rows;
  rows.push_back({"Ticker", "Company", "Price", "Volume", "Market Cap", "Sector", "Industry"});
  for(auto &q : nasdaq_screener_rows(doc)) {
    if(!q.is_object()) continue;
    const J &sym = q.contains("symbol") ? q["symbol"] : J("");
    std::string t = sym.is_string() ? sym.get<std::string>() : sym.is_null() ? "None" : sym.dump();
    auto g = [&](const char *k) { return q.contains(k) ? q[k] : J(); };
    rows.push_back({t, py_strip_text(g("name")), num_cell(py_parse_number(g("lastsale"))), num_cell(py_parse_number(g("volume"))),
                    num_cell(py_parse_number(g("marketCap"))), py_strip_text(g("sector")), py_strip_text(g("industry"))});
  }
  TableRows out = table_rows(rows);
  if(out.empty()) throw std::runtime_error("no table");
  return out;
}

// the hooks, for a program's main
inline void use_pool_sources(const std::function<void(const std::string &, const std::string &)> &log) {
  pool_sources().elite = [log]() { return elite_pool(log); };
  pool_sources().nasdaq = []() { return nasdaq_pool(); };
}

}  // namespace hold

#endif
