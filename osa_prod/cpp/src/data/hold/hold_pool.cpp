// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_pool.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <regex>
#include <set>
#include <sstream>

#include "hold_py.h"

namespace osa::hdata {

namespace fs = std::filesystem;
using TableRows = std::vector<std::map<std::string, std::string>>;

static std::string trim(const std::string &s, const char *ws = " \t") {
  size_t a = s.find_first_not_of(ws), b = s.find_last_not_of(ws);
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

double parse_number(const std::string &t) {
  double pv;
  if(pandas_xstrtod(t, pv)) return pv;
  std::string x;
  for(char c : t)
    if(c != ',' && c != '$') x += c;
  x = trim(x, " \t\r\n");
  if(x.empty() || x == "-" || x == "--" || x == "N/A" || x == "NA" || x == "nan" || x == "NaN" || x == "None") return NAN;
  double scale = 1.0;
  if(x.back() == '%') {
    x.pop_back();
    scale = 0.01;
  } else if(x.back() == 'K' || x.back() == 'M' || x.back() == 'B' || x.back() == 'T') {
    scale = x.back() == 'K' ? 1e3 : x.back() == 'M' ? 1e6 : x.back() == 'B' ? 1e9 : 1e12;
    x.pop_back();
  }
  char *end = nullptr;
  double v = std::strtod(x.c_str(), &end);
  if(!end || *end || x.empty()) return NAN;
  return v * scale;
}

static const std::regex &ticker_re() {
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  return re;
}

// one table: the columns kept (renamed), tickers checked, the first row of a ticker kept (universe.normalize)
static TableRows table_rows(const std::vector<std::vector<std::string>> &rows) {
  TableRows out;
  if(rows.empty()) return out;
  static const std::map<std::string, std::string> COLS = {
      {"Ticker", "Ticker"}, {"Company", "Company"}, {"Sector", "Sector"}, {"Industry", "Industry"}, {"Market Cap", "Market_Cap"}, {"Price", "Price"},
      {"Market_Cap", "Market_Cap"}, {"Volume", "Volume"}, {"Avg Volume", "Avg_Volume"}, {"Average Volume", "Avg_Volume"}, {"Country", "Country"}};
  const auto &head = rows[0];
  std::set<std::string> seen;
  for(size_t r = 1; r < rows.size(); r++) {
    std::map<std::string, std::string> m;
    for(size_t c = 0; c < head.size(); c++) {
      auto it = COLS.find(head[c]);
      if(it == COLS.end() || m.count(it->second)) continue;
      m[it->second] = c < rows[r].size() ? rows[r][c] : "";
    }
    std::string t = trim(m["Ticker"]);
    for(auto &ch : t) ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    if(t.empty()) t = "NAN";
    if(!std::regex_match(t, ticker_re()) || !seen.insert(t).second) continue;
    m["Ticker"] = t;
    out.push_back(m);
  }
  return out;
}

static TableRows read_table(const std::string &path) {
  std::string text;
  if(!read_file(path, text)) return {};
  return table_rows(csv_rows(text));
}

// universe._join: the second table's columns the first lacks, by ticker (a left merge)
static void join_table(TableRows &raw, const TableRows &own) {
  std::map<std::string, const std::map<std::string, std::string> *> by;
  for(const auto &r : own) by[r.at("Ticker")] = &r;
  std::set<std::string> have;
  if(!raw.empty())
    for(const auto &kv : raw[0]) have.insert(kv.first);
  const std::map<std::string, std::string> none;
  for(auto &r : raw) {
    auto it = by.find(r["Ticker"]);
    const auto &src = it == by.end() ? (own.empty() ? none : own[0]) : *it->second;
    for(const auto &kv : src)
      if(!have.count(kv.first)) r[kv.first] = it == by.end() ? "" : kv.second;
  }
}

std::pair<std::vector<PoolRow>, std::string> stock_pool(const std::string &tables_dir, const std::string &seed_file, const PoolSettings &s,
                                                        double now_s, const PoolLog &log) {
  std::vector<std::string> chain;
  if(s.source == "tables" || s.source == "screener" || s.source == "seed") chain = {s.source};
  else chain = {"tables", "screener", "seed"};   // A444: the old OSA had two sources between the tables and the seed list
  for(const auto &step : chain) {
    TableRows raw;
    if(step == "tables") {
      static const std::regex TABLE_RE(R"(^finviz(?:finance|elite)_([a-z]+)_stock_table_\d{8}_\d{6}_(\d+)\.csv$)");
      std::map<std::string, std::pair<long long, fs::path>> best;
      std::error_code ec;
      if(fs::is_directory(tables_dir, ec))
        for(const auto &e : fs::directory_iterator(tables_dir, ec)) {
          std::smatch m;
          std::string n = e.path().filename().string();
          if(!std::regex_match(n, m, TABLE_RE)) continue;
          std::string table = m[1].str();
          if(table != "overview" && table != "ownership") continue;
          long long epoch = std::stoll(m[2].str());
          if(now_s - static_cast<double>(epoch) <= s.max_age_hours * 3600 && epoch > (best.count(table) ? best[table].first : 0))
            best[table] = {epoch, e.path()};
        }
      if(!best.count("overview")) {
        log("WARNING", "stock pool: tables source unavailable (no saved screener table in the last " + gfmt(s.max_age_hours) + " hours)");
        continue;
      }
      raw = read_table(best["overview"].second.string());
      std::string names = best["overview"].second.filename().string();
      if(best.count("ownership")) {
        join_table(raw, read_table(best["ownership"].second.string()));
        names += ", " + best["ownership"].second.filename().string();
      }
      log("INFO", "stock pool: saved screener tables " + names);
    } else if(step == "screener") {
      // the screener chain's own answer (market_screener): when Finviz is down it comes from a backup provider
      const fs::path uni = fs::path(tables_dir).parent_path() / "osa_screener" / "universe.csv";
      std::error_code ec;
      auto written = fs::last_write_time(uni, ec);
      double age_h = ec ? 0 : std::chrono::duration<double>(fs::file_time_type::clock::now() - written).count() / 3600;
      if(!ec) raw = read_table(uni.string());
      if(raw.empty() || age_h > s.max_age_hours) {
        log("WARNING", "stock pool: screener source unavailable (no universe file in the last " + gfmt(s.max_age_hours) + " hours)");
        continue;
      }
    } else {
      std::string text;
      read_file(seed_file, text);
      std::istringstream ss(text);
      std::string line;
      std::set<std::string> seen;
      while(std::getline(ss, line)) {
        std::string body = line.substr(0, line.find('#'));
        for(auto &c : body)
          if(c == ',') c = ' ';
        std::istringstream ws(body);
        std::string w;
        while(ws >> w) {
          for(auto &c : w) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
          if(std::regex_match(w, ticker_re()) && seen.insert(w).second) raw.push_back({{"Ticker", w}});
        }
      }
    }
    std::vector<PoolRow> rows;
    for(auto &r : raw) {
      PoolRow p;
      p.ticker = r["Ticker"];
      p.company = r.count("Company") ? r["Company"] : "";
      p.sector = r.count("Sector") ? r["Sector"] : "";
      p.industry = r.count("Industry") ? r["Industry"] : "";
      p.price = r.count("Price") ? parse_number(r["Price"]) : NAN;
      p.market_cap = r.count("Market_Cap") ? parse_number(r["Market_Cap"]) : NAN;
      p.volume = r.count("Volume") ? parse_number(r["Volume"]) : NAN;
      p.avg_volume = r.count("Avg_Volume") ? parse_number(r["Avg_Volume"]) : NAN;
      double vol = p.avg_volume == p.avg_volume ? p.avg_volume : p.volume;
      p.dollar_volume = vol * p.price;
      if((s.min_price > 0 && p.price < s.min_price) || p.market_cap < s.min_market_cap || p.dollar_volume < s.min_dollar_volume) continue;
      std::string ind = trim(p.industry);
      for(auto &c : ind) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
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
    for(size_t i = 0; i < rows.size(); i++) rows[i].rank = static_cast<long>(i) + 1;
    if(rows.size() > static_cast<size_t>(s.pool)) rows.resize(static_cast<size_t>(s.pool));
    if(rows.empty()) {
      log("WARNING", "stock pool: no stock of the " + step + " source passed the filters");
      continue;
    }
    log("INFO", "stock pool: " + std::to_string(rows.size()) + " stocks from the " + step + " source (" + std::to_string(raw.size()) +
                    " before the filters)");
    return {rows, step};
  }
  return {{}, ""};
}

}  // namespace osa::hdata
