// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_screener.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <map>
#include <regex>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "market_gainers.h"
#include "market_quotes.h"
#include "market_yahoo.h"
#include "news_store.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market {

std::vector<std::vector<std::string>> csv_rows(const std::string &text);   // market_feed.cpp

namespace {
const std::vector<std::string> kExchanges = {"NASDAQ", "NYSE", "AMEX"};

double scale_of(const std::string &col) {
  if(col == "Market Cap" || col == "Shares Outstanding" || col == "Shares Float") return 1e6;
  if(col == "Average Volume") return 1e3;
  return 0;
}
std::string csv_q(const std::string &s) {
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char c : s) o += c == '"' ? std::string("\"\"") : std::string(1, c);
  return o + "\"";
}
std::string num_text(double v) { return std::isfinite(v) ? py_repr(v) : ""; }
double to_numeric(const std::string &t) {   // pd.to_numeric(errors='coerce')
  size_t a = t.find_first_not_of(" \t"), b = t.find_last_not_of(" \t");
  if(a == std::string::npos) return NAN;
  std::string s = t.substr(a, b - a + 1);
  char *end = nullptr;
  double v = std::strtod(s.c_str(), &end);
  return (end == s.c_str() || *end) ? NAN : v;
}
std::string stamp_of(Ts now) {
  cal::EtTime et = cal::to_et(now);
  char b[32];
  std::snprintf(b, sizeof b, "%04d%02d%02d_%02d%02d%02d", et.date.y, et.date.m, et.date.d, et.minute / 60, et.minute % 60, et.second);
  return b;
}
std::string upper(std::string s) {
  size_t a = s.find_first_not_of(" \t"), b = s.find_last_not_of(" \t");
  s = a == std::string::npos ? "" : s.substr(a, b - a + 1);
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
std::string trim(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

// one table: one export per exchange, the columns joined (the old OSA export_table); false when any exchange failed
bool export_all(news::Fetcher &f, const std::string &table, const std::string &avg, TextTable &all, std::string &why, int &requests) {
  for(const auto &ex : kExchanges) {
    news::Request r = screener_export_request(table, ex, avg);
    news::Response resp = f.get(r);
    requests++;
    TextTable t;
    if(resp.status != 200) {
      why = table + " table: " + ex + " could not be downloaded (" + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error) + ")";
      return false;
    }
    if(!parse_export(resp.body, t, why)) {
      why = table + " table: " + ex + ": " + why;
      return false;
    }
    if(t.rows.empty()) {
      if(all.cols.empty()) all.cols = t.cols;
      continue;
    }
    if(all.rows.empty()) all.cols = t.cols;
    for(auto &c : t.cols)
      if(std::find(all.cols.begin(), all.cols.end(), c) == all.cols.end()) all.cols.push_back(c);
    for(auto &r : t.rows) {
      std::vector<std::string> row(all.cols.size());
      for(size_t i = 0; i < t.cols.size() && i < r.size(); i++) row[static_cast<size_t>(all.col(t.cols[i]))] = r[i];
      all.rows.push_back(row);
    }
  }
  return true;
}

bool read_table_file(const std::string &path, TextTable &t) {
  std::string text;
  if(!read_text(path, text)) return false;
  auto rows = csv_rows(text);
  if(rows.empty()) return false;
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  return true;
}

// ---- the universe file ----
struct URow {
  std::string ticker, company, sector, industry, source;
  double price = NAN, change = NAN, volume = NAN, cap = NAN;
};
std::string universe_text(const std::vector<URow> &rows) {
  std::string out = "Ticker,Company,Price,Change,Volume,Market_Cap,Sector,Industry,Source\n";
  for(auto &r : rows)
    out += csv_q(r.ticker) + "," + csv_q(r.company) + "," + num_text(r.price) + "," + num_text(r.change) + "," + num_text(r.volume) + "," +
           num_text(r.cap) + "," + csv_q(r.sector) + "," + csv_q(r.industry) + "," + csv_q(r.source) + "\n";
  return out;
}
bool write_universe(const std::string &out_root, const std::vector<URow> &rows, const std::string &provider, Ts now, std::vector<std::string> &files) {
  std::string dir = out_root + "/var/osa_screener";
  OJ meta = OJ::object();
  meta["provider"] = provider;
  meta["updated"] = cal::et_iso(now);
  meta["rows"] = rows.size();
  if(!atomic_write(dir + "/universe.csv", universe_text(rows)) || !atomic_write(dir + "/universe.json", py_dumps(meta) + "\n")) return false;
  files.push_back("var/osa_screener/universe.csv");
  return true;
}
// the overview table's rows (scaled: the saved file's numbers are already in base units)
std::vector<URow> universe_of_overview(const TextTable &t, bool scaled) {
  std::vector<URow> out;
  std::set<std::string> seen;
  int tc = t.col("Ticker");
  if(tc < 0) return out;
  auto cell = [&](const std::vector<std::string> &r, const char *name) {
    int c = t.col(name);
    return c >= 0 && static_cast<size_t>(c) < r.size() ? r[static_cast<size_t>(c)] : std::string();
  };
  for(auto &r : t.rows) {
    URow u;
    u.ticker = upper(static_cast<size_t>(tc) < r.size() ? r[static_cast<size_t>(tc)] : "");
    if(!valid_symbol(u.ticker) || !seen.insert(u.ticker).second) continue;
    u.company = cell(r, "Company");
    u.sector = cell(r, "Sector");
    u.industry = cell(r, "Industry");
    u.price = parse_number(cell(r, "Price"));
    u.change = parse_number(cell(r, "Change"));
    u.volume = parse_number(cell(r, "Volume"));
    u.cap = scaled ? to_numeric(cell(r, "Market Cap")) : to_numeric(cell(r, "Market Cap")) * 1e6;
    u.source = "Finviz";
    out.push_back(u);
  }
  return out;
}

double jnum(const OJ &q, const char *k) {
  auto it = q.find(k);
  if(it == q.end() || it->is_null() || it->is_boolean()) return NAN;
  if(it->is_number()) return it->get<double>();
  if(it->is_string()) return parse_number(it->get<std::string>());
  return NAN;
}
std::string jtext(const OJ &q, const char *k) {
  auto it = q.find(k);
  return it != q.end() && it->is_string() ? it->get<std::string>() : "";
}

data::Attempt nasdaq_attempt(news::Fetcher &f, std::vector<URow> &rows) {
  news::Response resp = f.get(sources::nasdaq_screener_request());
  if(resp.status != 200) return {false, "nasdaq_screener: " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error)};
  OJ doc = OJ::parse(resp.body, nullptr, false);
  if(doc.is_discarded() || !doc.is_object()) return {false, "nasdaq_screener: not JSON"};
  OJ list = OJ::array();
  if(doc.contains("data") && doc["data"].is_object()) {
    const OJ &t = doc["data"];
    if(t.contains("rows") && t["rows"].is_array() && !t["rows"].empty()) list = t["rows"];
    else if(t.contains("table") && t["table"].is_object() && t["table"].contains("rows") && t["table"]["rows"].is_array()) list = t["table"]["rows"];
  }
  std::set<std::string> have;
  for(auto &q : list) {
    if(!q.is_object()) continue;
    URow u;
    u.ticker = upper(jtext(q, "symbol"));
    if(!valid_symbol(u.ticker) || !have.insert(u.ticker).second) continue;
    u.company = trim(jtext(q, "name"));
    u.price = jnum(q, "lastsale");
    u.change = jnum(q, "pctchange");
    u.volume = jnum(q, "volume");
    u.cap = jnum(q, "marketCap");
    u.sector = trim(jtext(q, "sector"));
    u.industry = trim(jtext(q, "industry"));
    u.source = "Nasdaq";
    rows.push_back(u);
  }
  if(rows.empty()) return {false, "nasdaq_screener: no stocks in the answer"};
  return {true, ""};
}

// A440 (H13): the screener from the Alpaca snapshots (alpaca_sip, then alpaca_iex): every tradable US listing with its
// last trade, the change from the close before, and the last session's volume (left empty on the IEX feed, whose volume is one
// venue's). Alpaca knows no market cap, sector or industry: those are taken from the newest saved overview table, at
// most 14 days old, and are empty for a stock it does not have.
data::Attempt alpaca_screen_attempt(news::Fetcher &f, const std::string &source, const std::string &out_root, Ts now, std::vector<URow> &rows,
                                    std::vector<std::string> &log) {
  std::map<std::string, std::string> names;
  std::string why;
  if(!tradable_assets(f, out_root + "/var/osa_sip/cache/alpaca_assets.json", names, why)) return {false, source + ": " + why};
  std::map<std::string, URow> facts;
  std::string saved = latest_table(out_root + "/var/stock_market_data", "overview", 14 * 24, now);
  TextTable t;
  if(!saved.empty() && read_table_file(saved, t))
    for(auto &u : universe_of_overview(t, true)) facts[u.ticker] = u;
  std::vector<std::string> syms;
  for(auto &kv : names) syms.push_back(kv.first);
  std::string today = cal::iso(cal::to_et(now).date);
  static const OJ none = OJ::object();
  for(size_t i = 0; i < syms.size(); i += 1000) {
    std::vector<std::string> part(syms.begin() + static_cast<long>(i), syms.begin() + static_cast<long>(std::min(syms.size(), i + 1000)));
    news::Response resp = f.get(sources::snapshots_request(source, part));
    if(resp.status != 200) return {false, source + ": snapshots " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error)};
    OJ doc = OJ::parse(resp.body, nullptr, false);
    if(!doc.is_object()) return {false, source + ": snapshots: not an object"};
    for(auto it = doc.begin(); it != doc.end(); ++it) {
      const OJ &s = it.value();
      if(!s.is_object()) continue;
      auto obj = [&](const char *k) -> const OJ & { return s.contains(k) && s[k].is_object() ? s[k] : none; };
      const OJ &daily = obj("dailyBar"), &prev = obj("prevDailyBar");
      bool daily_today = jtext(daily, "t").substr(0, 10) == today;
      double last = jnum(obj("latestTrade"), "p"), ref = jnum(daily_today ? prev : daily, "c");
      if(!std::isfinite(last) || last <= 0) last = jnum(daily, "c");
      if(!std::isfinite(last) || last <= 0) continue;
      URow u;
      auto fact = facts.find(it.key());
      if(fact != facts.end()) u = fact->second;
      u.ticker = it.key();
      if(u.company.empty()) u.company = names[u.ticker];
      u.price = last;
      u.change = std::isfinite(ref) && ref > 0 ? std::nearbyint((last / ref - 1) * 1e4) / 1e4 : NAN;
      u.volume = source == "alpaca_iex" ? NAN : jnum(daily, "v");   // before the open: the last session's
      u.source = source == "alpaca_iex" ? "Alpaca IEX" : "Alpaca SIP";
      rows.push_back(u);
    }
  }
  if(rows.empty()) return {false, source + ": no snapshots"};
  std::sort(rows.begin(), rows.end(), [](const URow &a, const URow &b) { return a.ticker < b.ticker; });
  log.push_back(source + ": " + std::to_string(rows.size()) + " stocks, market cap and sector from " +
                (facts.empty() ? std::string("no saved table") : fs::path(saved).filename().string()));
  return {true, ""};
}

data::Attempt yahoo_screens_attempt(news::Fetcher &f, const ScreenerConfig &cfg, std::vector<URow> &rows, std::vector<std::string> &log) {
  std::set<std::string> have;
  std::string err;
  for(const auto &name : cfg.yahoo_screens) {
    news::Response resp = f.get(sources::yahoo_screen_request(name, cfg.yahoo_count));
    std::vector<OJ> quotes;
    std::string why;
    if(resp.status != 200 || !parse_screen(resp.body, quotes, why)) {
      err = "yfinance_screens " + name + ": " + (resp.status != 200 ? (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error) : why);
      log.push_back(err);
      continue;
    }
    log.push_back("Yahoo " + name + ": " + std::to_string(quotes.size()) + " stocks");
    for(auto &q : quotes) {
      URow u;
      u.ticker = upper(jtext(q, "symbol"));
      if(!valid_symbol(u.ticker) || !have.insert(u.ticker).second) continue;
      u.company = jtext(q, "longName");
      if(u.company.empty()) u.company = jtext(q, "shortName");
      u.price = jnum(q, "regularMarketPrice");
      double ch = jnum(q, "regularMarketChangePercent");
      u.change = std::isfinite(ch) ? ch / 100 : NAN;
      u.volume = jnum(q, "regularMarketVolume");
      u.cap = jnum(q, "marketCap");
      u.industry = jtext(q, "quoteType") == "ETF" ? "Exchange Traded Fund" : "";
      u.source = "Yahoo " + name;
      rows.push_back(u);
    }
  }
  if(rows.empty()) return {false, err.empty() ? "yfinance_screens: no Yahoo list could be read" : err};
  return {true, ""};
}
}  // namespace

int TextTable::col(const std::string &name) const {
  auto it = std::find(cols.begin(), cols.end(), name);
  return it == cols.end() ? -1 : static_cast<int>(it - cols.begin());
}

news::Request screener_export_request(const std::string &table, const std::string &exchange, const std::string &avg_volume_filter) {
  return sources::export_request(sources::view_code(table), sources::exchange_filter(exchange) + (avg_volume_filter.empty() ? "" : "," + avg_volume_filter),
                                 "", "");
}

bool parse_export(const std::string &body, TextTable &t, std::string &why) {
  std::string b = body;
  if(b.size() >= 3 && static_cast<unsigned char>(b[0]) == 0xef && static_cast<unsigned char>(b[1]) == 0xbb && static_cast<unsigned char>(b[2]) == 0xbf)
    b = b.substr(3);
  if(trim(b).empty()) {
    why = "empty Finviz export (no header row)";
    return false;
  }
  auto rows = csv_rows(b);
  if(rows.empty() || std::find(rows[0].begin(), rows[0].end(), "Ticker") == rows[0].end()) {
    why = "no table in the export (check the token, subscription or filters)";
    return false;
  }
  t.cols = rows[0];
  t.rows.assign(rows.begin() + 1, rows.end());
  int no = t.col("No.");
  if(no >= 0) {
    t.cols.erase(t.cols.begin() + no);
    for(auto &r : t.rows)
      if(static_cast<size_t>(no) < r.size()) r.erase(r.begin() + no);
  }
  return true;
}

std::string table_file_text(const TextTable &t) {
  std::string out;
  for(size_t i = 0; i < t.cols.size(); i++) out += (i ? "," : "") + csv_q(t.cols[i]);
  out += "\n";
  for(auto &r : t.rows) {
    for(size_t i = 0; i < t.cols.size(); i++) {
      std::string cell = i < r.size() ? r[i] : "";
      double sc = scale_of(t.cols[i]);
      if(sc > 0) cell = num_text(to_numeric(cell) * sc);
      out += (i ? "," : "") + csv_q(cell);
    }
    out += "\n";
  }
  return out;
}

std::string table_file_name(const std::string &table, Ts now) {
  return "finvizelite_" + table + "_stock_table_" + stamp_of(now) + "_" + std::to_string(now) + ".csv";
}

std::string latest_table(const std::string &dir, const std::string &table, double max_age_h, Ts now) {
  static const std::regex re("^finviz(?:finance|elite)_([a-z]+)_stock_table_\\d{8}_\\d{6}_(\\d+)\\.csv$");
  std::string best;
  long long be = -1;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    std::smatch m;
    if(!std::regex_match(n, m, re) || m[1] != table) continue;
    long long ep = std::atoll(m[2].str().c_str());
    if(static_cast<double>(now - ep) <= max_age_h * 3600 && ep > be) {
      be = ep;
      best = e.path().string();
    }
  }
  return best;
}

ScreenerReport screener_cycle(data::ProviderChain &chain, news::Fetcher &f, const ScreenerConfig &cfg, const std::string &out_root, Ts now) {
  ScreenerReport rep;
  std::string dir = out_root + "/var/stock_market_data";
  rep.cycle = chain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    std::vector<URow> rows;
    if(p.name == "finviz_elite") {
      TextTable overview;
      bool have_overview = false, overview_scaled = true;
      int requests = 0;
      for(const auto &table : cfg.tables) {
        std::string fresh = latest_table(dir, table, cfg.max_age_h, now);
        if(!fresh.empty()) {
          rep.log.push_back("finviz " + table + ": " + fs::path(fresh).filename().string() + " (fresh, not asked)");
          if(table == "overview") have_overview = read_table_file(fresh, overview);
          continue;
        }
        TextTable t;
        std::string why;
        if(!export_all(f, table, cfg.avg_volume_filter, t, why, requests)) return {false, "finviz_elite: " + why};
        if(t.rows.empty()) return {false, "finviz_elite: " + table + " table has no rows"};
        std::string name = table_file_name(table, now);
        if(!atomic_write(dir + "/" + name, table_file_text(t))) return {false, "finviz_elite: cannot write " + dir + "/" + name};
        rep.files.push_back("var/stock_market_data/" + name);
        rep.log.push_back("finviz " + table + ": downloaded (" + std::to_string(t.rows.size()) + " rows)");
        if(table == "overview") {
          overview = t;
          have_overview = true;
          overview_scaled = false;
        }
      }
      if(have_overview) rows = universe_of_overview(overview, overview_scaled);
      if(rows.empty()) return {false, "finviz_elite: no overview rows for the universe"};
    } else if(p.name == "nasdaq_screener") {
      data::Attempt a = nasdaq_attempt(f, rows);
      if(!a.ok) return a;
    } else if(p.name == "yfinance_screens") {
      data::Attempt a = yahoo_screens_attempt(f, cfg, rows, rep.log);
      if(!a.ok) return a;
    } else if(p.name == "alpaca_sip" || p.name == "alpaca_iex") {
      data::Attempt a = alpaca_screen_attempt(f, p.name, out_root, now, rows, rep.log);
      if(!a.ok) return a;
    } else {
      return {false, p.name + ": no screener fetcher for this provider"};
    }
    if(!write_universe(out_root, rows, p.name, now, rep.files)) return {false, "cannot write the universe file"};
    rep.rows = static_cast<int>(rows.size());
    return {true, ""};
  });
  return rep;
}

// ---- fundamentals ----
namespace {
const char *kInfoFields[] = {"floatShares", "sharesShort", "shortPercentOfFloat", "shortRatio", "marketCap",
                             "longName", "shortName", "sector", "industry"};

// a profile table row -> the info fields (the old OSA sipinputs::info_row; sharesShort is not in the profile table)
OJ profile_info(const TextTable &t, const std::vector<std::string> &r) {
  auto cell = [&](const char *name) {
    int c = t.col(name);
    return c >= 0 && static_cast<size_t>(c) < r.size() ? r[static_cast<size_t>(c)] : std::string();
  };
  OJ e = OJ::object();
  auto num = [&](const char *k, double v) {
    if(std::isfinite(v)) e[k] = v;
  };
  num("floatShares", to_numeric(cell("Shares Float")));
  num("shortPercentOfFloat", parse_number(cell("Short Float")));
  num("shortRatio", to_numeric(cell("Short Ratio")));
  num("marketCap", to_numeric(cell("Market Cap")));
  std::string co = cell("Company");
  if(!co.empty()) {
    e["longName"] = co;
    e["shortName"] = co;
  }
  if(!cell("Sector").empty()) e["sector"] = cell("Sector");
  if(!cell("Industry").empty()) e["industry"] = cell("Industry");
  return e;
}

// the news fields of a symbol from osa_prod's news store (the last news_days days): count, tagged count, the newest title
// and its tags
void news_fields(const std::map<std::string, std::vector<const news::Item *>> &by_sym, const std::string &sym, OJ &e) {
  auto it = by_sym.find(sym);
  int n = 0, tagged = 0;
  const news::Item *latest = nullptr;
  if(it != by_sym.end())
    for(auto *i : it->second) {
      n++;
      if(!i->tags.empty()) tagged++;
      if(!latest || i->time >= latest->time) latest = i;
    }
  e["news_count"] = n;
  e["tagged_news_count"] = tagged;
  e["latest_news"] = latest ? latest->title : "";
  std::string tags;
  if(latest)
    for(size_t k = 0; k < latest->tags.size(); k++) tags += (k ? ", " : "") + latest->tags[k];
  e["news_tags"] = tags;
}
}  // namespace

FundamentalsReport fundamentals_cycle(data::ProviderChain &chain, news::Fetcher &f, const FundamentalsConfig &cfg, const std::string &out_root,
                                      const std::string &prod_data, const std::vector<std::string> &symbols, Ts now) {
  FundamentalsReport rep;
  rep.symbols = static_cast<int>(symbols.size());
  std::string dir = out_root + "/var/stock_market_data", path = out_root + "/market/inputs/inputs.json";
  OJ prev;
  {
    std::string text;
    if(read_text(path, text)) prev = OJ::parse(text, nullptr, false);
  }
  const OJ prev_syms = prev.is_object() && prev.contains("symbols") && prev["symbols"].is_object() ? prev["symbols"] : OJ::object();
  std::map<std::string, OJ> info;   // symbol -> info fields of this cycle (with "source")
  rep.cycle = chain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    info.clear();
    if(p.name == "finviz_elite") {
      TextTable t;
      std::string fresh = latest_table(dir, "profile", cfg.profile_max_age_h, now);
      if(!fresh.empty()) {
        if(!read_table_file(fresh, t)) return {false, "finviz_elite: cannot read " + fresh};
        rep.log.push_back("finviz profile: " + fs::path(fresh).filename().string() + " (fresh, not asked)");
      } else {
        news::Response resp = f.get(sources::profile_request());
        std::string why;
        if(resp.status != 200) return {false, "finviz_elite: profile " + (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error)};
        TextTable raw;
        if(!parse_export(resp.body, raw, why)) return {false, "finviz_elite: profile: " + why};
        if(raw.rows.empty()) return {false, "finviz_elite: profile table has no rows"};
        std::string text = table_file_text(raw), name = table_file_name("profile", now);
        if(!atomic_write(dir + "/" + name, text)) return {false, "finviz_elite: cannot write " + dir + "/" + name};
        rep.files.push_back("var/stock_market_data/" + name);
        rep.log.push_back("finviz profile: downloaded (" + std::to_string(raw.rows.size()) + " rows)");
        t.cols.clear();
        auto rows = csv_rows(text);   // the saved (scaled) form
        t.cols = rows[0];
        t.rows.assign(rows.begin() + 1, rows.end());
      }
      std::set<std::string> want(symbols.begin(), symbols.end());
      int tc = t.col("Ticker");
      for(auto &r : t.rows) {
        if(tc < 0 || static_cast<size_t>(tc) >= r.size()) continue;
        std::string s = upper(r[static_cast<size_t>(tc)]);
        if(!want.count(s)) continue;
        OJ e = profile_info(t, r);
        e["source"] = "finviz_elite";
        info[s] = e;
      }
      return {true, ""};
    }
    if(p.name == "yfinance") {
      // the symbols with no entry yet first, then the rest (the oldest kept entries are refreshed over cycles)
      std::vector<std::string> order;
      for(auto &s : symbols)
        if(!prev_syms.contains(s)) order.push_back(s);
      for(auto &s : symbols)
        if(prev_syms.contains(s)) order.push_back(s);
      int asked = 0, answered = 0;
      std::string err;
      for(auto &s : order) {
        if(asked >= cfg.max_symbols) break;
        std::string ys = s;
        for(auto &c : ys)
          if(c == '.') c = '-';
        news::Response resp = f.get(sources::yahoo_summary_request(ys, "defaultKeyStatistics,summaryDetail,price,assetProfile"));
        asked++;
        OJ all;
        std::string why;
        if(resp.status != 200 || !parse_summary(resp.body, all, why)) {
          err = "yfinance " + s + ": " + (resp.status != 200 ? (resp.status ? "HTTP " + std::to_string(resp.status) : resp.error) : why);
          if(resp.status == 0 || resp.status == 429) break;   // the gate stopped (cap, 429) or no answer
          continue;
        }
        OJ e = OJ::object();
        for(const char *k : kInfoFields)
          if(all.contains(k) && !all[k].is_null()) e[k] = all[k];
        e["source"] = "yfinance";
        info[s] = e;
        answered++;
      }
      rep.log.push_back("yfinance: " + std::to_string(answered) + " of " + std::to_string(asked) + " symbols answered");
      if(!symbols.empty() && answered == 0) return {false, err.empty() ? "yfinance: no symbol answered" : err};
      return {true, ""};
    }
    return {false, p.name + ": no fundamentals fetcher for this provider"};
  });
  if(!rep.cycle.ok) return rep;
  // the news fields from osa_prod's news store
  std::map<std::string, std::vector<news::Item>> days;
  std::map<std::string, std::vector<const news::Item *>> by_sym;
  if(!prod_data.empty()) {
    news::Store store(prod_data);
    long today = today_et(now);
    for(long d = today - cfg.news_days; d <= today; d++) days[day_iso(d)] = store.day_items(day_iso(d));
    std::set<std::string> want(symbols.begin(), symbols.end());
    for(auto &kv : days)
      for(auto &i : kv.second) {
        if(i.time < now - static_cast<Ts>(cfg.news_days + 1) * 86400 || i.title.empty()) continue;
        for(auto &s : i.symbols)
          if(want.count(s)) by_sym[s].push_back(&i);
      }
  }
  OJ out = OJ::object();
  for(auto &s : symbols) {
    OJ e = OJ::object();
    auto it = info.find(s);
    const OJ *src = it != info.end() ? &it->second : prev_syms.contains(s) ? &prev_syms[s] : nullptr;
    if(it != info.end()) rep.answered++;
    if(src) {
      for(const char *k : kInfoFields)
        if(src->contains(k) && !(*src)[k].is_null()) e[k] = (*src)[k];
    }
    news_fields(by_sym, s, e);
    if(src && src->contains("source")) e["source"] = (*src)["source"];
    out[s] = e;
  }
  OJ body = OJ::object();
  body["updated"] = cal::et_iso(now);
  body["symbols"] = out;
  if(atomic_write(path, py_dumps(body) + "\n")) rep.files.push_back("market/inputs/inputs.json");
  else rep.log.push_back("cannot write " + path);
  return rep;
}

}  // namespace osa::market
