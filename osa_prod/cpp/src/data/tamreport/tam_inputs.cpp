// SPDX-License-Identifier: GPL-3.0-or-later
#include "tam_inputs.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <regex>
#include <set>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "market_fetch.h"
#include "market_quotes.h"
#include "market_screener.h"
#include "market_yahoo.h"
#include "news_store.h"
#include "hold_run.h"
#include "sources/sources.h"
#include "tam_options_alpaca.h"
#include "tam_render.h"
#include "tam_watchlist.h"

namespace osa::tamr {

std::string ooa_data_root(const std::string &given, const std::string &env_value, const std::string &home) {
  if(!given.empty()) return given;
  if(!env_value.empty()) return env_value;
  return home.empty() ? std::string() : home + "/ooa_data";
}

namespace {

bool slurp(const fs::path &p, std::string &out) {
  std::ifstream in(p, std::ios::binary);
  if(!in) return false;
  std::ostringstream ss;
  ss << in.rdbuf();
  out = ss.str();
  return true;
}
std::string trim(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}
std::string upper(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  return s;
}
// the words of a list line: "#" ends it, commas and white space split it
std::vector<std::string> line_words(std::string line) {
  size_t h = line.find('#');
  if(h != std::string::npos) line.erase(h);
  for(auto &c : line)
    if(c == ',' || c == '\r') c = ' ';
  std::istringstream ss(line);
  std::vector<std::string> out;
  std::string w;
  while(ss >> w) out.push_back(w);
  return out;
}
std::string et_wall(Ts t) {   // "YYYY-MM-DD HH:MM:SS" US Eastern
  cal::EtTime e = cal::to_et(t);
  char b[40];
  std::snprintf(b, sizeof b, "%04d-%02d-%02d %02d:%02d:%02d", e.date.y, e.date.m, e.date.d, e.minute / 60, e.minute % 60, e.second);
  return b;
}
std::string utc_day(Ts t) {
  long d = static_cast<long>(t >= 0 ? t / 86400 : -((-t + 86399) / 86400));
  return cal::iso(cal::civil_from_days(d));
}
long day_num(const std::string &iso) {
  cal::Date d;
  return cal::parse_date(iso.substr(0, 10), d) ? cal::days_from_civil(d) : 0;
}
std::string resp_error(const news::Response &r) { return r.status ? "HTTP " + std::to_string(r.status) : r.error; }

// a pandas column type of JSON cells (pd.DataFrame(list of dicts)): int64 when every cell is a whole JSON number,
// float64 when numbers with a missing cell or a fraction, bool when every cell is a bool, else object
std::string infer_dtype(const std::vector<const J *> &cells) {
  bool any = false, all_int = true, all_num = true, all_bool = true, missing_any = false;
  for(const J *c : cells) {
    if(!c || c->is_null()) {
      missing_any = true;
      continue;
    }
    any = true;
    if(c->is_boolean()) {
      all_int = all_num = false;
      continue;
    }
    all_bool = false;
    if(c->is_number_integer() || c->is_number_unsigned()) continue;
    all_int = false;
    if(!c->is_number_float()) all_num = false;
  }
  if(!any) return "float64";   // reindex: a column with no value is all NaN
  if(all_bool) return missing_any ? "object" : "bool";
  if(all_num) return all_int && !missing_any ? "int64" : "float64";
  return "object";
}

const char *kOptionCols[] = {"contractSymbol", "lastTradeDate", "strike", "lastPrice", "bid", "ask", "change", "percentChange",
                             "volume", "openInterest", "impliedVolatility", "inTheMoney", "contractSize", "currency"};

// Finviz "11/2/2026 4:30:00 PM" (or "2026-11-02") -> "2026-11-02"
std::string finviz_day(const std::string &text) {
  static const std::regex us(R"(^\s*(\d{1,2})/(\d{1,2})/(\d{4}))"), iso(R"(^\s*(\d{4})-(\d{2})-(\d{2}))");
  std::smatch m;
  char b[16];
  if(std::regex_search(text, m, us)) {
    std::snprintf(b, sizeof b, "%04d-%02d-%02d", std::stoi(m[3]), std::stoi(m[1]), std::stoi(m[2]));
    return b;
  }
  if(std::regex_search(text, m, iso)) return m[1].str() + "-" + m[2].str() + "-" + m[3].str();
  return "";
}

J info_entry(const J &v) {
  J e = J::object();
  e["v"] = v;
  e["t"] = v.is_boolean() ? "bool" : (v.is_number_integer() || v.is_number_unsigned()) ? "int" : v.is_number_float() ? "float" : v.is_string() ? "str" : "NoneType";
  return e;
}

// Yahoo quoteSummary (flattened): the info keys the old OSA's ticker_serve kept, and the next earnings day
J yahoo_info(const J &all, const std::string &today, std::string &next) {
  J info = J::object();
  for(const char *k : {"sharesShort", "sharesShortPriorMonth", "floatShares", "averageVolume", "shortPercentOfFloat", "shortRatio", "dateShortInterest"})
    if(all.contains(k) && all[k].is_number()) info[k] = info_entry(all[k]);
  next.clear();
  const J *dates = nullptr;
  if(all.contains("earningsDate")) dates = &all["earningsDate"];
  else if(all.contains("earnings") && all["earnings"].is_object() && all["earnings"].contains("earningsDate")) dates = &all["earnings"]["earningsDate"];
  if(dates && dates->is_array()) {
    long td = day_num(today);
    for(const auto &d : *dates) {
      J v = d.is_object() && d.contains("raw") ? d["raw"] : d;
      if(!v.is_number()) continue;
      std::string day = utc_day(static_cast<Ts>(v.get<double>()));
      if(day_num(day) >= td && (next.empty() || day < next)) next = day;
    }
  }
  return info;
}

}  // namespace

bool ticker_ok(const std::string &t) {
  static const std::regex re(R"(^[A-Z0-9][A-Z0-9.=^-]{0,19}$)");
  return std::regex_match(t, re);
}

std::vector<WatchListFile> read_watchlists(const std::string &profiles_dir, std::vector<std::string> *log) {
  std::vector<WatchListFile> out;
  std::error_code ec;
  if(profiles_dir.empty() || !fs::is_directory(profiles_dir, ec)) {
    if(log) log->push_back("no profiles folder " + profiles_dir);
    return out;
  }
  std::vector<fs::path> profiles;
  for(auto &e : fs::directory_iterator(profiles_dir, ec))
    if(fs::is_directory(e.path() / "watchlists")) profiles.push_back(e.path() / "watchlists");
  std::sort(profiles.begin(), profiles.end());   // the shell glob's order
  static const std::regex proc_no(R"(^[ \t]*#[ \t]*PROC:[ \t]*[Nn][Oo]([ \t]|$))");
  for(auto &wl : profiles) {
    std::vector<std::string> files;   // find ... -name archive -prune -o -name '*.txt' | sort -z
    for(auto it = fs::recursive_directory_iterator(wl, ec); it != fs::recursive_directory_iterator(); it.increment(ec)) {
      if(ec) break;
      if(it->is_directory() && it->path().filename() == "archive") {
        it.disable_recursion_pending();
        continue;
      }
      if(it->is_regular_file() && it->path().extension() == ".txt") files.push_back(it->path().string());
    }
    std::sort(files.begin(), files.end());
    for(auto &f : files) {
      std::string text;
      if(!slurp(f, text)) continue;
      std::istringstream ss(text);
      std::string line;
      bool skip = false;
      std::vector<std::string> lines;
      while(std::getline(ss, line)) {
        if(!line.empty() && line.back() == '\r') line.pop_back();
        if(std::regex_search(line, proc_no)) skip = true;
        lines.push_back(line);
      }
      if(skip) {
        if(log) log->push_back("skipping " + f + " (# PROC:NO)");
        continue;
      }
      WatchListFile w1;
      w1.user = wl.parent_path().filename().string();
      w1.stem = fs::path(f).lexically_relative(wl).replace_extension().generic_string();
      std::replace(w1.stem.begin(), w1.stem.end(), '/', '_');
      static const std::regex name_line(R"(^[ \t]*#[ \t]*NAME:[ \t]*(.*)$)");
      std::smatch nm;
      for(auto &l : lines) {
        std::string t = trim(l);
        if(w1.name.empty() && std::regex_match(l, nm, name_line)) w1.name = trim(nm[1].str());
        if(t.empty() || t[0] == '#') continue;
        for(auto &w : line_words(l)) {
          std::string u = upper(w);
          if(!ticker_ok(u)) {
            if(log) log->push_back(f + ": skipping invalid ticker '" + w + "'");
            continue;
          }
          if(std::find(w1.tickers.begin(), w1.tickers.end(), u) == w1.tickers.end()) w1.tickers.push_back(u);
        }
      }
      if(w1.name.empty()) w1.name = fs::path(f).stem().string();
      if(!w1.tickers.empty()) out.push_back(w1);
      else if(log) log->push_back(f + ": no tickers");
    }
  }
  return out;
}

std::vector<std::string> watchlist_tickers(const std::string &profiles_dir, std::vector<std::string> *log) {
  std::vector<std::string> out;
  std::set<std::string> seen;
  for(auto &l : read_watchlists(profiles_dir, log))
    for(auto &t : l.tickers)
      if(seen.insert(t).second) out.push_back(t);
  return out;
}

std::vector<std::string> extra_tickers(const std::vector<std::string> &files, std::vector<std::string> *log) {
  std::vector<std::string> out;
  std::set<std::string> seen;
  for(auto &f : files) {
    std::string text;
    if(!slurp(f, text)) {
      if(log) log->push_back("extra ticker file " + f + " not found, skipped");
      continue;
    }
    bool csv = fs::path(f).extension() == ".csv";
    std::istringstream ss(text);
    std::string line;
    bool first = true;
    while(std::getline(ss, line)) {
      if(csv) {   // a top 10 CSV: the Ticker column (the first)
        if(first) {
          first = false;
          continue;
        }
        std::string cell = line.substr(0, line.find(','));
        if(!cell.empty() && cell.front() == '"') cell = cell.substr(1, cell.size() > 1 ? cell.size() - 2 : 0);
        line = cell;
      }
      for(auto &w : line_words(line)) {
        std::string u = upper(w);
        if(ticker_ok(u) && seen.insert(u).second) out.push_back(u);
      }
    }
  }
  return out;
}

std::string tag_headline(const std::string &title) {
  static const std::vector<std::pair<std::string, std::regex>> tags = [] {
    std::vector<std::pair<std::string, std::regex>> t;
    auto add = [&](const char *n, const char *p) { t.push_back({n, std::regex(p, std::regex::ECMAScript | std::regex::icase)}); };
    add("Earnings", R"(earnings|quarter|q[1-4]\b|revenue|eps|results|profit)");
    add("Guidance", R"(guidance|outlook|forecast|raises|lowers|cuts)");
    add("Analyst", R"(upgrade|downgrade|price target|initiat|overweight|underweight|outperform|neutral rating)");
    add("M&A", R"(acqui|merger|buyout|takeover|deal to buy|to be bought)");
    add("Regulatory", R"(fda|sec\b|approval|antitrust|regulator|probe|investigation|ftc|doj)");
    add("Legal", R"(lawsuit|sues|settle|court|verdict)");
    add("Capital", R"(offering|buyback|repurchase|dividend|split|debt|notes due)");
    add("Product", R"(launch|unveil|release|partnership|contract|order)");
    add("Management", R"(\bceo\b|\bcfo\b|resign|appoint|steps down|executive)");
    add("Short squeeze", R"(short squeeze|short sellers?|short interest|squeez)");
    return t;
  }();
  std::string out;
  for(auto &t : tags)
    if(std::regex_search(title, t.second)) out += (out.empty() ? "" : ", ") + t.first;
  return out.empty() ? "General" : out;
}

Raw yahoo_contracts(const J &rows) {
  Raw r;
  std::vector<const J *> objs;
  if(rows.is_array())
    for(auto &x : rows)
      if(x.is_object()) objs.push_back(&x);
  for(const char *c : kOptionCols) {
    r.cols.push_back(c);
    std::vector<const J *> cells;
    for(auto *o : objs) cells.push_back(o->contains(c) ? &(*o)[c] : nullptr);
    r.dtypes.push_back(std::string(c) == "lastTradeDate" ? "datetime64[ns, UTC]" : infer_dtype(cells));
  }
  for(auto *o : objs) {
    std::vector<J> row;
    for(size_t k = 0; k < r.cols.size(); k++) {
      const std::string &c = r.cols[k], &d = r.dtypes[k];
      J v = o->contains(c) ? (*o)[c] : J();
      if(c == "lastTradeDate") {   // pd.to_datetime(unit='s', utc=True)
        if(v.is_number()) {
          Ts t = static_cast<Ts>(v.get<double>());
          cal::Date dd = cal::civil_from_days(static_cast<long>(t >= 0 ? t / 86400 : -((-t + 86399) / 86400)));
          long sec = static_cast<long>(((t % 86400) + 86400) % 86400);
          char b[48];
          std::snprintf(b, sizeof b, "%04d-%02d-%02d %02ld:%02ld:%02ld+00:00", dd.y, dd.m, dd.d, sec / 3600, (sec / 60) % 60, sec % 60);
          v = std::string(b);
        } else v = J();
      } else if(d == "float64" && v.is_number()) v = v.get<double>();
      row.push_back(v);
    }
    r.rows.push_back(row);
  }
  return r;
}

J profile_info_of(const std::vector<std::string> &cols, const std::vector<std::string> &row, const std::string &today, std::string &next) {
  auto cell = [&](const char *name) {
    for(size_t k = 0; k < cols.size() && k < row.size(); k++)
      if(cols[k] == name) return row[k];
    return std::string();
  };
  J info = J::object();
  auto put = [&](const char *k, double v) {
    if(std::isfinite(v)) info[k] = J{{"v", v}, {"t", "float"}};
  };
  put("floatShares", market::parse_number(cell("Shares Float")));
  put("shortPercentOfFloat", market::parse_number(cell("Short Float")));
  put("shortRatio", market::parse_number(cell("Short Ratio")));
  next.clear();
  std::string day = finviz_day(cell("Earnings Date"));
  if(!day.empty() && day_num(day) >= day_num(today)) next = day;
  return info;
}

bool parse_events(const std::string &body, const std::string &today, StockEvents &out, std::string &why) {
  out = StockEvents();
  J doc = J::parse(body, nullptr, false);
  if(!doc.is_object() || !doc.contains("quoteSummary") || !doc["quoteSummary"].is_object()) {
    why = "Yahoo quoteSummary: not its JSON";
    return false;
  }
  const J &res = jget(doc["quoteSummary"], "result");
  if(!res.is_array() || res.empty() || !res[0].is_object()) {
    why = "Yahoo quoteSummary: no result";
    return false;
  }
  auto epoch = [](const J &v) -> Ts {   // a number or {"raw": number}; 0 none
    const J &x = v.is_object() ? jget(v, "raw") : v;
    return x.is_number() ? static_cast<Ts>(x.get<double>()) : 0;
  };
  auto text = [](const J &o, const char *k) {
    const J &v = jget(o, k);
    return v.is_string() ? trim(v.get<std::string>()) : std::string();
  };
  const J &hist = jget(jget(res[0], "upgradeDowngradeHistory"), "history");
  if(hist.is_array())
    for(const auto &h : hist) {
      StockEvents::Grade g{epoch(jget(h, "epochGradeDate")), text(h, "firm"), text(h, "action"), text(h, "fromGrade"), text(h, "toGrade")};
      if(g.t > 0 && !g.firm.empty()) out.grades.push_back(g);
    }
  const J &cal = jget(res[0], "calendarEvents");
  if(Ts t = epoch(jget(cal, "exDividendDate"))) out.ex_dividend = utc_day(t);
  const J &dates = jget(jget(cal, "earnings"), "earningsDate");
  if(dates.is_array())
    for(const auto &d : dates) {
      Ts t = epoch(d);
      std::string day = t ? utc_day(t) : "";
      if(!day.empty() && day >= today && (out.earnings.empty() || day < out.earnings)) out.earnings = day;
    }
  return true;
}

Frame catalysts_of(const std::vector<news::Item> &items, const std::string &symbol, const std::string &next_earnings, Ts now, int news_days,
                   const StockEvents &events, int analyst_days) {
  struct Row {
    Ts when;
    std::string ts, type, tags, detail, source, url;
  };
  std::vector<Row> rows;
  std::set<std::string> ids;
  for(auto &i : items) {
    if(std::find(i.symbols.begin(), i.symbols.end(), symbol) == i.symbols.end()) continue;
    std::string title = trim(i.title);
    if(title.empty() || i.time <= 0 || !ids.insert(i.id).second) continue;
    Ts age = now - i.time;
    long days = static_cast<long>(age >= 0 ? age / 86400 : -((-age + 86399) / 86400));   // (now - when).days
    if(days > news_days) continue;
    rows.push_back({i.time, et_wall(i.time), "News", tag_headline(title), title, i.publisher, i.url});
  }
  for(const auto &g : events.grades) {
    if(g.t > now || (now - g.t) / 86400 > analyst_days) continue;
    std::string detail = g.firm + ": " + g.action + (g.from.empty() ? "" : " " + g.from) + " -> " + g.to;
    rows.push_back({g.t, et_wall(g.t), "Analyst", "Analyst", detail, g.firm, ""});
  }
  cal::Date ex;
  if(cal::parse_date(events.ex_dividend, ex) && std::labs(cal::days_from_civil(ex) - day_num(et_wall(now))) <= std::max(news_days, 30))
    rows.push_back({cal::from_et(ex, 0), events.ex_dividend + " 00:00:00", "Ex-dividend", "Capital", "Ex-dividend date " + events.ex_dividend,
                    "Dividend calendar", ""});
  if(!next_earnings.empty()) {
    cal::Date d;
    cal::parse_date(next_earnings, d);
    rows.push_back({cal::from_et(d, 0), next_earnings + " 00:00:00", "Earnings (upcoming)", "Earnings", "Next earnings report " + next_earnings,
                    "Earnings calendar", ""});
  }
  std::stable_sort(rows.begin(), rows.end(), [](const Row &a, const Row &b) { return a.when < b.when; });
  Frame f = empty_catalysts();
  long long n = 1;
  for(auto &r : rows) {
    J o = J::object();
    o["Number"] = n++;
    o["Timestamp"] = r.ts;
    o["Type"] = r.type;
    o["Tags"] = r.tags;
    o["Detail"] = r.detail;
    o["Source"] = r.source;
    o["URL"] = r.url;
    f.rows.push_back(o);
  }
  return f;
}

bool TamRunReport::ok() const {
  if(held || written == 0) return false;
  for(auto &kv : chains)
    if(kv.second.level == data::Level::Fail || !kv.second.ok) return false;
  return true;
}

std::vector<std::string> report_tickers(const std::string &out, const std::string &in, const std::string &profiles_in, const std::vector<std::string> &extra_in,
                                        std::vector<std::string> *log) {
  std::string profiles = profiles_in.empty() ? out + "/profiles" : profiles_in;
  std::error_code ec;
  if(profiles_in.empty() && !fs::is_directory(profiles, ec) && !in.empty()) profiles = in + "/profiles";
  std::vector<std::string> tickers = watchlist_tickers(profiles, log);
  std::vector<std::string> extra = extra_in;
  if(extra.empty()) extra = {out + "/screeners/tam/reports/tam_top10.csv", out + "/screeners/fam/reports/fam_top10.csv"};
  for(auto &t : extra_tickers(extra, log))
    if(std::find(tickers.begin(), tickers.end(), t) == tickers.end()) tickers.push_back(t);
  // A218: every symbol on a TAM or FAM card (the plan books' active plans, not only the top 10): each card links its
  // technical report
  for(const char *model : {"tam", "fam"}) {
    size_t added = 0;
    for(auto &t : hdata::card_symbols(out, in, model))
      if(std::find(tickers.begin(), tickers.end(), t) == tickers.end()) {
        tickers.push_back(t);
        added++;
      }
    if(log) log->push_back(std::string(model) + " cards: " + std::to_string(added) + " more tickers");
  }
  return tickers;
}

TamRunReport tam_report_run(Chains &chains, news::Fetcher &f, const TamRunConfig &cfg, const std::string &out_root, const std::string &prod_data,
                            const std::vector<std::string> &tickers_in, Ts now, const std::function<void()> &reset) {
  TamRunReport rep;
  const Settings &s = cfg.s;
  std::vector<std::string> tickers = tickers_in;
  if(static_cast<int>(tickers.size()) > cfg.max_tickers) {
    rep.log.push_back("WARNING: " + std::to_string(tickers.size()) + " tickers, only the first " + std::to_string(cfg.max_tickers) + " asked");
    tickers.resize(static_cast<size_t>(cfg.max_tickers));
  }
  rep.tickers = static_cast<int>(tickers.size());
  std::string generated = et_wall(now), today = generated.substr(0, 10);
  std::string stamp = generated.substr(0, 4) + generated.substr(5, 2) + generated.substr(8, 2) + "_" + generated.substr(11, 2) + generated.substr(14, 2) +
                      generated.substr(17, 2);
  auto again = [&] {
    if(reset) reset();
  };

  // ---- fundamentals: one chain cycle for every ticker
  std::map<std::string, J> infos;
  std::map<std::string, std::string> earnings;
  std::string mdir = out_root + "/var/stock_market_data";
  data::CycleReport fc = chains.fundamentals.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    infos.clear();
    earnings.clear();
    if(p.name == "finviz_elite") {
      std::string path = market::latest_table(mdir, "profile", cfg.profile_max_age_h, now), text, why;
      market::TextTable t;
      if(!path.empty()) {
        if(!slurp(path, text) || !market::parse_export(text, t, why)) return {false, "finviz_elite: cannot read " + path + " " + why};
        rep.log.push_back("finviz profile: " + fs::path(path).filename().string());
      } else {
        news::Response r = f.get(market::sources::profile_request());
        if(r.status != 200) return {false, "finviz_elite: profile " + resp_error(r)};
        market::TextTable raw;
        if(!market::parse_export(r.body, raw, why)) return {false, "finviz_elite: profile: " + why};
        if(raw.rows.empty()) return {false, "finviz_elite: profile table has no rows"};
        std::string ftext = market::table_file_text(raw), name = market::table_file_name("profile", now);
        if(!write_file(fs::path(mdir) / name, ftext)) return {false, "finviz_elite: cannot write " + mdir + "/" + name};
        rep.files.push_back("var/stock_market_data/" + name);
        if(!market::parse_export(ftext, t, why)) return {false, "finviz_elite: " + why};
      }
      std::set<std::string> want(tickers.begin(), tickers.end());
      int tc = t.col("Ticker");
      for(auto &r : t.rows) {
        if(tc < 0 || static_cast<size_t>(tc) >= r.size()) continue;
        std::string sym = upper(trim(r[static_cast<size_t>(tc)]));
        if(!want.count(sym)) continue;
        std::string next;
        infos[sym] = profile_info_of(t.cols, r, today, next);
        earnings[sym] = next;
      }
      rep.log.push_back("finviz profile: " + std::to_string(infos.size()) + " of " + std::to_string(tickers.size()) + " tickers");
      return {true, ""};
    }
    if(p.name == "yfinance") {
      int asked = 0, answered = 0;
      std::string err;
      for(auto &sym : tickers) {
        again();
        std::string ys = sym;
        std::replace(ys.begin(), ys.end(), '.', '-');
        news::Response r = f.get(market::sources::yahoo_summary_request(ys, "defaultKeyStatistics,summaryDetail,calendarEvents"));
        asked++;
        J all;
        std::string why;
        if(r.status != 200 || !market::parse_summary(r.body, all, why)) {
          err = "yfinance " + sym + ": " + (r.status != 200 ? resp_error(r) : why);
          if(r.status == 0 || r.status == 429) break;
          continue;
        }
        std::string next;
        infos[sym] = yahoo_info(all, today, next);
        StockEvents ev;   // the dates are a list, which parse_summary leaves out
        if(next.empty() && parse_events(r.body, today, ev, why)) next = ev.earnings;
        earnings[sym] = next;
        answered++;
      }
      rep.log.push_back("yfinance info: " + std::to_string(answered) + " of " + std::to_string(asked) + " tickers");
      if(!tickers.empty() && answered == 0) return {false, err.empty() ? "yfinance: no ticker answered" : err};
      return {true, ""};
    }
    return {false, p.name + ": no fundamentals reader for the TAM report"};
  });
  rep.chains["fundamentals"] = fc;
  if(fc.held) {
    rep.held = true;
    rep.log.push_back(data::kFeedsHeld);
    return rep;
  }
  if(!fc.ok) rep.log.push_back("WARNING: no fundamentals (short interest and earnings left out): " + (fc.tried.empty() ? std::string() : fc.tried.back()));

  // ---- the news store (catalysts)
  std::vector<news::Item> items;
  if(!prod_data.empty()) {
    news::Store store(prod_data);
    long td = market::today_et(now);
    for(long d = td - s.news_days - 1; d <= td; d++) {
      auto day = store.day_items(market::day_iso(d));
      items.insert(items.end(), day.begin(), day.end());
    }
  }

  // ---- the pages' stylesheet (all_stocks/css/osa_trend.css), as the old OSA writes it at the start of a run (A218)
  if(write_stylesheet(out_root)) rep.files.push_back((fs::path(out_root) / "all_stocks" / "css" / css_file_name()).string());

  // ---- each ticker: bars (quotes chain), options (options chain), then the report
  std::vector<std::string> bar_srcs;
  for(auto &p : chains.quotes.usable(now))
    if(std::find(market::sources::bar_source_names().begin(), market::sources::bar_source_names().end(), p.name) != market::sources::bar_source_names().end())
      bar_srcs.push_back(p.name);
  std::vector<data::ProviderSpec> opt_srcs = chains.options.usable(now);
  AlpacaOptions alpaca(f, cfg.alpaca, cfg.deadline, cfg.clock, cfg.sleep);   // A231: alpaca_contracts, once per run
  int alpaca_asked = 0, alpaca_capped = 0, alpaca_answered = 0;
  size_t alpaca_iv = 0;   // A234: contracts whose IV OSA computed
  bool alpaca_used = false;
  market::SourceTally bars_tally;
  std::map<std::string, data::Attempt> opt_out;
  auto opt_mark = [&](const std::string &name, bool ok, const std::string &err) {
    auto it = opt_out.find(name);
    if(it == opt_out.end()) opt_out[name] = {ok, err};
    else if(!ok) it->second = {false, err};   // a provider that failed any ticker did not answer the cycle
  };
  cal::EtTime et = cal::to_et(now);
  cal::Date start = et.date;
  start.y -= 5;
  if(start.m == 2 && start.d == 29) start.d = 28;
  Ts start_ts = cal::from_et(cal::civil_from_days(cal::days_from_civil(start) - 1), 0);
  long td = day_num(today);
  std::vector<J> rows;
  int ev_asked = 0, ev_answered = 0, ev_failed_row = 0;   // A430
  std::string ev_err;
  for(auto &sym : tickers) {
    again();
    TickerData d;
    d.symbol = sym;
    d.today = today;
    auto ilog = [&](const std::string &level, const std::string &msg) { rep.log.push_back(level + " " + sym + ": " + msg); };
    // bars
    market::BarsQuery q;
    q.symbols = {sym};
    q.timeframe = "1Day";
    q.frame = market::Frame::Daily;
    q.adjustment = "all";
    q.volume_int = true;
    q.start = start_ts;
    q.now = now;
    market::BarsResult br = market::fetch_bars(f, bar_srcs, q);
    bars_tally.add(br);
    auto bit = br.bars.find(sym);
    size_t n = bit == br.bars.end() ? 0 : bit->second.size();
    if(static_cast<long long>(n) < s.min_bars) {
      ilog("ERROR", "only " + std::to_string(n) + " bars returned, need at least " + std::to_string(s.min_bars) + (br.error.empty() ? "" : " (" + br.error + ")"));
      rep.failed++;
      continue;
    }
    for(auto &b : bit->second) {
      d.bars.index.push_back(market::day_iso(b.day) + " 00:00:00");
      d.bars.o.push_back(b.o);
      d.bars.h.push_back(b.h);
      d.bars.l.push_back(b.l);
      d.bars.c.push_back(b.c);
      d.bars.v.push_back(std::round(b.v));
    }
    d.bars.v_int = true;
    // options
    bool got = false;
    std::string last_err;
    for(auto &p : opt_srcs) {
      if(p.name == "alpaca_contracts") {   // A231: the contracts' open interest merged with the option snapshots
        alpaca_used = true;
        if(alpaca.down()) {   // stopped for the run (marked failed once): the ticker goes on down the chain
          last_err = alpaca.down_reason();
          continue;
        }
        if(alpaca_asked >= cfg.alpaca.max_symbols) {   // past the cap: not a failure, the next provider asked
          alpaca_capped++;
          continue;
        }
        alpaca_asked++;
        double spot = d.bars.c.empty() ? NAN : d.bars.c.back();
        AlpacaOptions::Chain ac = alpaca.fetch(sym, today, static_cast<int>(s.option_days), static_cast<int>(s.max_expirations), spot, s.rate);
        alpaca_iv += ac.iv_computed;
        if(!ac.warning.empty()) ilog("WARNING", ac.warning);
        if(ac.outcome == AlpacaOptions::Outcome::Failed) {
          last_err = ac.error;
          opt_mark(p.name, false, last_err);
          continue;
        }
        opt_mark(p.name, true, "");
        if(ac.outcome == AlpacaOptions::Outcome::NotServed) {
          ilog("INFO", ac.error + " (the next provider asked)");
          last_err = ac.error;
          continue;
        }
        alpaca_answered++;
        d.expirations = ac.expirations;
        d.chains = ac.chains;
        if(d.expirations.empty()) d.options_error = ac.warning;
        else
          ilog("INFO", "alpaca_contracts: " + std::to_string(ac.contracts) + " contracts (" + std::to_string(ac.quoted) + " quoted), open interest of " +
                           (ac.oi_date.empty() ? std::string("an unknown day") : ac.oi_date) +
                           (ac.iv_computed ? ", IV computed by OSA for " + std::to_string(ac.iv_computed) + " contracts (none from Alpaca)" : std::string()));
        got = true;
        break;
      }
      if(p.name.rfind("ooa_", 0) == 0) {   // the OOA project's shared files (etc/providers.json)
        std::string e = cfg.ooa_data.empty() ? "OOA's data root is not set" :
                        "OOA's shared options files (ooa_shared_options/1) carry no open interest, and only during OOA's hours";
        opt_mark(p.name, false, e);
        last_err = e;
        continue;
      }
      if(p.name == "yfinance_options") {
        std::string ys = sym;
        std::replace(ys.begin(), ys.end(), '.', '-');
        news::Response r = f.get(market::sources::yahoo_options_request(ys, 0));
        J first;
        std::string why;
        if(r.status != 200 || !market::parse_options(r.body, first, why)) {
          last_err = "yfinance_options " + sym + ": " + (r.status != 200 ? resp_error(r) : why);
          opt_mark(p.name, false, last_err);
          continue;
        }
        std::vector<std::pair<std::string, Ts>> exps;
        for(auto &e : first["expirations"]) {
          if(!e.is_number()) continue;
          Ts t = static_cast<Ts>(e.get<double>());
          std::string day = utc_day(t);
          long dd = day_num(day) - td;
          if(dd >= 0 && dd <= s.option_days) exps.push_back({day, t});
          if(static_cast<int>(exps.size()) >= s.max_expirations) break;
        }
        bool fail = false;
        for(size_t k = 0; k < exps.size(); k++) {
          J ch;
          const J &all = first["expirations"];
          if(!all.empty() && all[0].is_number() && static_cast<Ts>(all[0].get<double>()) == exps[k].second) ch = first;
          else {
            news::Response cr = f.get(market::sources::yahoo_options_request(ys, exps[k].second));
            if(cr.status != 200 || !market::parse_options(cr.body, ch, why)) {
              last_err = "yfinance_options " + sym + " " + exps[k].first + ": " + (cr.status != 200 ? resp_error(cr) : why);
              fail = true;
              break;
            }
          }
          d.expirations.push_back(exps[k].first);
          d.chains.push_back({yahoo_contracts(ch["calls"]), yahoo_contracts(ch["puts"])});
        }
        if(fail) {
          d.expirations.clear();
          d.chains.clear();
          opt_mark(p.name, false, last_err);
          continue;
        }
        opt_mark(p.name, true, "");
        got = true;
        break;
      }
      opt_mark(p.name, false, p.name + ": no options reader for the TAM report");
    }
    if(!got) {
      d.options_error = last_err.empty() ? "no options provider usable" : last_err;
      ilog("WARNING", "options unavailable: " + d.options_error);
    }
    // fundamentals, catalysts
    auto inf = infos.find(sym);
    if(inf != infos.end()) d.info = inf->second;
    d.next_earnings = earnings.count(sym) && !earnings[sym].empty() ? earnings[sym] + " 00:00:00" : "";
    StockEvents events;
    const bool late = cfg.deadline > 0 && (cfg.clock ? cfg.clock() : static_cast<double>(std::time(nullptr))) >= cfg.deadline;
    if(cfg.analyst_events && ev_failed_row < 3 && !late) {
      std::string ys = sym, why;
      std::replace(ys.begin(), ys.end(), '.', '-');
      news::Response r = f.get(market::sources::yahoo_summary_request(ys, "upgradeDowngradeHistory,calendarEvents"));
      ev_asked++;
      // 404: a fund or a name Yahoo has no such page for: an answer
      if(r.status == 404 || (r.status == 200 && parse_events(r.body, today, events, why))) {
        ev_answered++;
        ev_failed_row = 0;
      } else {
        ev_failed_row++;
        ev_err = sym + ": " + (r.status == 200 ? why : resp_error(r));
      }
    }
    if(d.next_earnings.empty() && !events.earnings.empty()) {   // the profile table had none
      earnings[sym] = events.earnings;
      d.next_earnings = events.earnings + " 00:00:00";
    }
    d.catalysts = catalysts_of(items, sym, earnings.count(sym) ? earnings[sym] : "", now, s.news_days, events, s.analyst_days);
    Report r = analyze_ticker(d, s, out_root, generated, stamp, ilog);
    if(!r.error.empty()) {
      ilog("ERROR", r.error);
      rep.failed++;
      continue;
    }
    rep.written++;
    rows.push_back(r.row);
    for(auto &fl : r.files) rep.files.push_back(fl);
  }
  if(ev_asked)
    rep.log.push_back((ev_failed_row >= 3 ? "WARNING: " : "") + std::string("analyst and ex-dividend rows: ") + std::to_string(ev_answered) + " of " +
                      std::to_string(ev_asked) + " tickers answered" + (ev_err.empty() ? "" : " (last failure " + ev_err + ")") +
                      (ev_failed_row >= 3 ? "; three in a row failed, the rest not asked" : ""));
  if(alpaca_used) {
    char w[32];
    std::snprintf(w, sizeof w, "%.0f", alpaca.waited());
    rep.log.push_back("alpaca_contracts: " + std::to_string(alpaca_answered) + " of " + std::to_string(alpaca_asked) + " tickers answered (cap " +
                      std::to_string(cfg.alpaca.max_symbols) + "), " + std::to_string(alpaca.requests()) + " requests, " +
                      std::to_string(alpaca.retries()) + " retries, " + w + " s waited, IV computed by OSA for " + std::to_string(alpaca_iv) +
                      " contracts");
    if(alpaca_capped)
      rep.log.push_back("WARNING: alpaca_contracts symbol cap " + std::to_string(cfg.alpaca.max_symbols) + " reached: " + std::to_string(alpaca_capped) +
                        " tickers left to the next provider");
    if(alpaca.down()) rep.log.push_back("WARNING: alpaca_contracts stopped for this run: " + alpaca.down_reason());
  }
  if(bars_tally.any()) rep.chains["quotes"] = chains.quotes.record(now, bars_tally.attempts());
  if(!opt_out.empty()) rep.chains["options"] = chains.options.record(now, opt_out);
  if(!rows.empty())
    for(auto &fl : write_summary(out_root, rows, stamp, generated, s.keep_runs, false, [&](const std::string &l, const std::string &m) { rep.log.push_back(l + " " + m); }))
      rep.files.push_back(fl);
  return rep;
}

std::string stamp_tam_update(const std::string &out_root, TamRunReport &rep, bool whole_run, Ts at) {
  if(!whole_run || rep.held || rep.written <= 0 || rep.written * 2 < rep.tickers) return "";
  const std::string rel = "all_stocks/osa_tam_last_update.txt";
  if(!atomic_write(out_root + "/" + rel, std::to_string(static_cast<long long>(at)) + "\n")) {
    rep.log.push_back("ERROR could not write " + rel);
    return "";
  }
  rep.files.push_back(rel);
  return rel;
}

}  // namespace osa::tamr
