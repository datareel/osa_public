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

// hold_universe.h: the TAM / FAM stock pool (osa_public python/osa_hold/osa_hold/universe.py): the first source that
// answers of the newest saved screener tables (overview + ownership, at most 96 hours old), the Finviz Elite export
// (overview + ownership), the free Nasdaq screener and the seed list; then the model's floors (price, market cap,
// dollar volume, no funds) and its ranking (TAM: dollar volume, FAM: market cap). The two network sources are
// pool_sources() hooks the programs fill (hold_pool_sources.h), so this header needs no HTTP.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_UNIVERSE_H
#define OSA_HOLD_UNIVERSE_H

#include "hold_model.h"

namespace hold {

struct PoolSettings {
  int pool = 150; std::string rank_by = "dollar_volume";
  double min_price = 10.0, min_market_cap = 2e9, min_dollar_volume = 20e6, max_age_hours = 96.0;
  std::string source = "auto";                      // auto | tables | elite | nasdaq | seed
};
// the --pool-source choices (cli.py)
inline bool valid_pool_source(const std::string &s) { return s == "auto" || s == "tables" || s == "elite" || s == "nasdaq" || s == "seed"; }

// a table's rows: column name -> cell text (a cell that starts with NUM_MARK holds an exact number: "%a" of a double,
// for the values the Python had as floats before its normalize step, the export's scaled columns and the Nasdaq rows)
using TableRows = std::vector<std::map<std::string, std::string>>;
inline const char NUM_MARK = '\x01';
inline std::string num_cell(double v) { char b[64]; snprintf(b, sizeof b, "%c%a", NUM_MARK, v); return b; }
// the network sources: each returns the joined table (normalized as table_rows does) or throws with the reason
struct PoolSources {
  std::function<TableRows()> elite, nasdaq;
};
inline PoolSources &pool_sources() { static PoolSources p; return p; }

inline std::vector<std::vector<std::string>> csv_rows(const std::string &text) {
  std::vector<std::vector<std::string>> out;
  std::vector<std::string> row;
  std::string f;
  bool q = false, any = false;
  for(size_t i = 0; i < text.size(); i++) {
    char c = text[i];
    if(q) {
      if(c == '"') { if(i + 1 < text.size() && text[i + 1] == '"') { f += '"'; i++; } else q = false; }
      else f += c;
      continue;
    }
    if(c == '"') { q = true; any = true; }
    else if(c == ',') { row.push_back(f); f.clear(); any = true; }
    else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
      if(any || !f.empty() || !row.empty()) { row.push_back(f); out.push_back(row); }
      row.clear(); f.clear(); any = false;
    } else { f += c; any = true; }
  }
  if(any || !f.empty() || !row.empty()) { row.push_back(f); out.push_back(row); }
  return out;
}

// pandas' read_csv float parser (tokenizer.c precise_xstrtod, float_precision None / 'high'): 17 digits accumulated
// in a double, then one multiply / divide by a power of ten. false when the text is not a plain number
inline bool pandas_xstrtod(const std::string &s, double &out) {
  static double e[309];
  static bool init = false;
  if(!init) { for(int i = 0; i <= 308; i++) e[i] = std::strtod(("1e" + std::to_string(i)).c_str(), nullptr); init = true; }
  const char *p = s.c_str();
  while(*p == ' ' || *p == '\t') p++;
  bool neg = false;
  if(*p == '-') { neg = true; p++; } else if(*p == '+') p++;
  double number = 0.;
  int exponent = 0, num_digits = 0, num_decimals = 0;
  const int max_digits = 17;
  while(*p >= '0' && *p <= '9') { if(num_digits < max_digits) { number = number * 10. + (*p - '0'); num_digits++; } else ++exponent; p++; }
  if(*p == '.') {
    p++;
    while(num_digits < max_digits && *p >= '0' && *p <= '9') { number = number * 10. + (*p - '0'); p++; num_digits++; num_decimals++; }
    if(num_digits >= max_digits) while(*p >= '0' && *p <= '9') ++p;
    exponent -= num_decimals;
  }
  if(num_digits == 0) return false;
  if(neg) number = -number;
  if(*p == 'e' || *p == 'E') {
    bool en = false;
    ++p;
    if(*p == '-') { en = true; p++; } else if(*p == '+') p++;
    int nd = 0, n = 0;
    while(nd < max_digits && *p >= '0' && *p <= '9') { n = n * 10 + (*p - '0'); nd++; p++; }
    exponent += en ? -n : n;
    if(nd == 0) p--;
  }
  if(exponent > 308) return false;
  else if(exponent > 0) number *= e[exponent];
  else if(exponent < -308) { if(exponent < -616) number = 0.; else { number /= e[-308 - exponent]; number /= e[308]; } }
  else number /= e[-exponent];
  while(*p == ' ' || *p == '\t') p++;
  if(*p) return false;
  out = number;
  return true;
}

// universe.parse_number: 1.5, '-1.15%' (-> -0.0115), '1.2M', '$3.40'; '-' / '' -> NaN. A plain number reads as
// pd.read_csv parsed it (a numeric column)
inline double parse_number(std::string t) {
  if(!t.empty() && t[0] == NUM_MARK) return std::strtod(t.c_str() + 1, nullptr);
  double pv;
  if(pandas_xstrtod(t, pv)) return pv;
  std::string x;
  for(char c : t) if(c != ',' && c != '$') x += c;
  size_t a = x.find_first_not_of(" \t\r\n"), b = x.find_last_not_of(" \t\r\n");
  x = a == std::string::npos ? "" : x.substr(a, b - a + 1);
  if(x.empty() || x == "-" || x == "--" || x == "N/A" || x == "NA" || x == "nan" || x == "NaN" || x == "None") return NAN;
  double scale = 1.0;
  if(x.back() == '%') { x.pop_back(); scale = 0.01; }
  else if(x.back() == 'K' || x.back() == 'M' || x.back() == 'B' || x.back() == 'T') {
    scale = x.back() == 'K' ? 1e3 : x.back() == 'M' ? 1e6 : x.back() == 'B' ? 1e9 : 1e12;
    x.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(x.c_str(), &end);
  if(!end || *end || x.empty()) return NAN;
  return v * scale;
}

struct PoolRow { std::string ticker, company, sector, industry; double market_cap = NAN, price = NAN, volume = NAN, avg_volume = NAN, dollar_volume = NAN; long rank = 0; };

// one table: the COLUMNS kept (renamed), numbers parsed, tickers checked, the first row of a ticker kept (universe.normalize)
inline TableRows table_rows(const std::vector<std::vector<std::string>> &rows) {
  TableRows out;
  if(rows.empty()) return out;
  static const std::map<std::string, std::string> COLS = {{"Ticker", "Ticker"}, {"Company", "Company"}, {"Sector", "Sector"}, {"Industry", "Industry"},
    {"Market Cap", "Market_Cap"}, {"Price", "Price"}, {"Volume", "Volume"}, {"Avg Volume", "Avg_Volume"}, {"Average Volume", "Avg_Volume"}, {"Country", "Country"}};
  const std::vector<std::string> &head = rows[0];
  std::set<std::string> seen;
  for(size_t r = 1; r < rows.size(); r++) {
    std::map<std::string, std::string> m;
    for(size_t c = 0; c < head.size(); c++) {
      auto it = COLS.find(head[c]);
      if(it == COLS.end() || m.count(it->second)) continue;
      m[it->second] = c < rows[r].size() ? rows[r][c] : "";
    }
    std::string t = m["Ticker"];
    size_t a = t.find_first_not_of(" \t"), b = t.find_last_not_of(" \t");
    t = a == std::string::npos ? "" : t.substr(a, b - a + 1);
    for(auto &ch : t) ch = (char)std::toupper((unsigned char)ch);
    if(t.empty()) t = "NAN";
    static const std::regex TICKER("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
    if(!std::regex_match(t, TICKER) || !seen.insert(t).second) continue;
    m["Ticker"] = t;
    out.push_back(m);
  }
  return out;
}
inline TableRows read_table(const std::string &path) {
  std::string text;
  if(!read_file(path, text)) return {};
  return table_rows(csv_rows(text));
}
// universe._join of a second table: its columns the first lacks, by ticker (a left merge)
inline void join_table(TableRows &raw, const TableRows &own) {
  std::map<std::string, const std::map<std::string, std::string> *> by;
  for(auto &r : own) by[r.at("Ticker")] = &r;
  std::set<std::string> have;
  if(!raw.empty()) for(auto &kv : raw[0]) have.insert(kv.first);
  for(auto &r : raw) {
    auto it = by.find(r["Ticker"]);
    for(auto &kv : (it == by.end() ? own.empty() ? std::map<std::string, std::string>() : own[0] : *it->second))
      if(!have.count(kv.first)) r[kv.first] = it == by.end() ? "" : kv.second;
  }
}
// stock_pool: (the pool rows, the source used); empty when every source failed
inline std::pair<std::vector<PoolRow>, std::string> stock_pool(const fs::path &root, const PoolSettings &s, const fs::path &seed_file,
                                                              const std::function<void(const std::string &, const std::string &)> &log) {
  std::vector<std::string> chain;
  if(s.source == "tables" || s.source == "elite" || s.source == "nasdaq" || s.source == "seed") chain = {s.source};
  else chain = {"tables", "elite", "nasdaq", "seed"};
  for(auto &step : chain) {
    TableRows raw;
    if(step == "tables") {
      fs::path nw = root / "var" / "stock_market_data", old = root / "proc" / "stock_market_data";
      std::error_code ec;
      fs::path folder = (fs::exists(nw, ec) || !fs::exists(old, ec)) ? nw : old;
      static const std::regex TABLE_RE(R"(^finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv$)");
      std::map<std::string, std::pair<long long, fs::path>> best;
      double now = (double)time(nullptr);
      if(fs::is_directory(folder, ec))
        for(auto &e : fs::directory_iterator(folder, ec)) {
          std::smatch m;
          std::string n = e.path().filename().string();
          if(!std::regex_match(n, m, TABLE_RE)) continue;
          std::string table = m[1].str();
          if(table != "overview" && table != "ownership") continue;
          long long epoch = std::stoll(m[2].str());
          if(now - (double)epoch <= s.max_age_hours * 3600 && epoch > (best.count(table) ? best[table].first : 0)) best[table] = {epoch, e.path()};
        }
      if(!best.count("overview")) { log("WARNING", "stock pool: tables source unavailable (no saved screener table in the last " + gfmt(s.max_age_hours) + " hours)"); continue; }
      raw = read_table(best["overview"].second.string());
      std::string names = best["overview"].second.filename().string();
      if(best.count("ownership")) {
        join_table(raw, read_table(best["ownership"].second.string()));
        names += ", " + best["ownership"].second.filename().string();
      }
      log("INFO", "stock pool: saved screener tables " + names);
    } else if(step == "elite" || step == "nasdaq") {
      auto &src = step == "elite" ? pool_sources().elite : pool_sources().nasdaq;
      try {
        if(!src) throw std::runtime_error("not available in this program");
        raw = src();
        if(raw.empty()) throw std::runtime_error("no table");
      } catch(const std::exception &e) {
        log("WARNING", "stock pool: " + step + " source unavailable (" + e.what() + ")");
        continue;
      }
    } else {
      std::string text;
      read_file(seed_file.string(), text);
      std::istringstream ss(text);
      std::string line;
      std::set<std::string> seen;
      static const std::regex TICKER("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
      while(std::getline(ss, line)) {
        std::string body = line.substr(0, line.find('#'));
        for(auto &c : body) if(c == ',') c = ' ';
        std::istringstream ws(body);
        std::string w;
        while(ws >> w) { for(auto &c : w) c = (char)std::toupper((unsigned char)c); if(std::regex_match(w, TICKER) && seen.insert(w).second) raw.push_back({{"Ticker", w}}); }
      }
    }
    // apply_filters: a missing number passes its floor; funds out; ranked; the first `pool`
    std::vector<PoolRow> rows;
    for(auto &r : raw) {
      PoolRow p;
      p.ticker = r["Ticker"]; p.company = r.count("Company") ? r["Company"] : ""; p.sector = r.count("Sector") ? r["Sector"] : "";
      p.industry = r.count("Industry") ? r["Industry"] : "";
      p.price = r.count("Price") ? parse_number(r["Price"]) : NAN; p.market_cap = r.count("Market_Cap") ? parse_number(r["Market_Cap"]) : NAN;
      p.volume = r.count("Volume") ? parse_number(r["Volume"]) : NAN; p.avg_volume = r.count("Avg_Volume") ? parse_number(r["Avg_Volume"]) : NAN;
      double vol = p.avg_volume == p.avg_volume ? p.avg_volume : p.volume;
      p.dollar_volume = vol * p.price;
      if(p.price < s.min_price || p.market_cap < s.min_market_cap || p.dollar_volume < s.min_dollar_volume) continue;
      std::string ind = p.industry;
      size_t a = ind.find_first_not_of(" \t"), b = ind.find_last_not_of(" \t");
      ind = a == std::string::npos ? "" : ind.substr(a, b - a + 1);
      for(auto &c : ind) c = (char)std::tolower((unsigned char)c);
      if(ind == "exchange traded fund") continue;
      rows.push_back(p);
    }
    bool by_cap = s.rank_by == "market_cap";
    std::stable_sort(rows.begin(), rows.end(), [&](const PoolRow &x, const PoolRow &y) {
      double a = by_cap ? x.market_cap : x.dollar_volume, b = by_cap ? y.market_cap : y.dollar_volume;
      bool na = a != a, nb = b != b;
      if(na != nb) return !na;
      if(!na && a != b) return a > b;
      return x.ticker < y.ticker;
    });
    for(size_t i = 0; i < rows.size(); i++) rows[i].rank = (long)i + 1;
    if(rows.size() > (size_t)s.pool) rows.resize((size_t)s.pool);
    if(rows.empty()) { log("WARNING", "stock pool: no stock of the " + step + " source passed the filters"); continue; }
    log("INFO", "stock pool: " + std::to_string(rows.size()) + " stocks from the " + step + " source (" + std::to_string(raw.size()) + " before the filters)");
    return {rows, step};
  }
  return {{}, ""};
}

}  // namespace hold

#endif
