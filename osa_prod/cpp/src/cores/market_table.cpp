// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_table.h"
#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <map>
#include <mutex>
#include <set>
#include <sstream>
#include <vector>

namespace fs = std::filesystem;

namespace osa {

namespace {

struct Last {
  Px price = 0;
  Ts time = 0;
};

struct Table {
  std::mutex lock;
  std::string source, written_to;
  Ts time = 0;
  std::map<std::string, Last> last;
};

Table &table() {
  static Table t;
  return t;
}

struct Row {
  std::string symbol, text;
  double change = NAN, gap = NAN, dollar_volume = NAN;
};

double num(const J &o, const char *k) {
  auto it = o.find(k);
  if(it == o.end() || !it->is_number()) return NAN;
  const double v = it->get<double>();
  return std::isfinite(v) && v > 0 ? v : NAN;   // a price or a volume of 0: not known
}

const J &part(const J &o, const char *k) {
  static const J none = J::object();
  auto it = o.find(k);
  return it != o.end() && it->is_object() ? *it : none;
}

Ts utc_time(const J &o) {   // "2026-12-23T18:03:00.007Z"
  auto it = o.find("t");
  if(it == o.end() || !it->is_string()) return 0;
  std::tm tm{};
  if(std::sscanf(it->get_ref<const std::string &>().c_str(), "%d-%d-%dT%d:%d:%d", &tm.tm_year, &tm.tm_mon, &tm.tm_mday, &tm.tm_hour, &tm.tm_min, &tm.tm_sec) != 6)
    return 0;
  tm.tm_year -= 1900;
  tm.tm_mon -= 1;
  return static_cast<Ts>(timegm(&tm));
}

std::string cell(double v, int places) {
  if(!std::isfinite(v)) return "";
  char b[64];
  std::snprintf(b, sizeof(b), "%.*f", places, v);
  std::string s = b;
  if(places > 0) {
    s.erase(s.find_last_not_of('0') + 1);
    if(s.back() == '.') s.pop_back();
  }
  return s == "-0" ? "0" : s;
}

std::string quoted(const std::string &s) {
  if(s.find_first_of(",\"\r\n") == std::string::npos) return s;
  std::string out = "\"";
  for(char c : s) {
    if(c == '\r' || c == '\n') c = ' ';
    if(c == '"') out += '"';
    out += c;
  }
  return out + "\"";
}

std::vector<std::string> cells(const std::string &line) {
  std::vector<std::string> v(1);
  bool in = false;
  for(size_t i = 0; i < line.size(); i++) {
    const char c = line[i];
    if(c == '"') {
      if(in && i + 1 < line.size() && line[i + 1] == '"') v.back() += line[++i];
      else in = !in;
    } else if(c == ',' && !in) v.emplace_back();
    else if(c != '\r') v.back() += c;
  }
  return v;
}

// the screener's newest list of its universe at or before `now` (sip_universe_<YYYYMMDD_HHMMSS>.csv, ET)
std::map<std::string, std::map<std::string, std::string>> universe(const std::string &osa_data, Ts now, std::string &stamp) {
  std::map<std::string, std::map<std::string, std::string>> out;
  std::string until = cal::et_iso(now), best;   // 2026-12-23T13:01:25 -> 20261223_130125
  until.erase(std::remove_if(until.begin(), until.end(), [](char c) { return c == '-' || c == ':'; }), until.end());
  std::replace(until.begin(), until.end(), 'T', '_');
  const std::string prefix = "sip_universe_";
  const fs::path dir = fs::path(osa_data) / "screeners" / "sip" / "reports" / "archive";
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    const std::string n = e.path().filename().string();
    if(n.size() != prefix.size() + 19 || n.rfind(prefix, 0) != 0 || n.substr(n.size() - 4) != ".csv") continue;
    const std::string at = n.substr(prefix.size(), 15);
    if(at <= until && at > best) best = at;
  }
  std::string text, line;
  if(best.empty() || !read_text((dir / (prefix + best + ".csv")).string(), text)) return out;
  std::istringstream in(text);
  if(!std::getline(in, line)) return out;
  const std::vector<std::string> head = cells(line);
  while(std::getline(in, line)) {
    const std::vector<std::string> v = cells(line);
    if(v.size() != head.size()) continue;   // a line cut short
    std::map<std::string, std::string> r;
    for(size_t i = 0; i < head.size(); i++) r[head[i]] = v[i];
    if(!r["Ticker"].empty()) out[r["Ticker"]] = r;
  }
  stamp = best.substr(0, 4) + "-" + best.substr(4, 2) + "-" + best.substr(6, 2) + "T" + best.substr(9, 2) + ":" + best.substr(11, 2) + ":" + best.substr(13, 2);
  return out;
}

double number_of(const std::map<std::string, std::string> &r, const char *k) {
  auto it = r.find(k);
  if(it == r.end() || it->second.empty()) return NAN;
  char *e = nullptr;
  const double v = std::strtod(it->second.c_str(), &e);
  return e && !*e && std::isfinite(v) ? v : NAN;
}

std::string text_of(const std::map<std::string, std::string> &r, const char *k) {
  auto it = r.find(k);
  return it == r.end() || it->second == "nan" ? "" : quoted(it->second);
}

const char *const kColumns = "symbol,name,last,change_pct,gap_pct,open,high,low,volume,dollar_volume,prev_close,prev_volume,bid,ask,"
                             "sector,industry,market_cap,float,short_pct_float,avg_volume,rel_volume,borrow";

Row make_row(const std::string &symbol, const J &s, const std::string &name, const std::map<std::string, std::string> &u,
             const std::string &borrow, const cal::Date &day, Last &last) {
  const J &trade = part(s, "latestTrade"), &quote = part(s, "latestQuote"), &bar = part(s, "dailyBar"), &prev = part(s, "prevDailyBar");
  const Ts bar_t = utc_time(bar);
  const bool today = bar_t > 0 && cal::to_et(bar_t).date == day;   // else the last bar is of an earlier day: it is the previous one
  const J &before = today ? prev : bar;
  static const J none = J::object();
  const J &now = today ? bar : none;
  Row r;
  r.symbol = symbol;
  double p = num(trade, "p");
  if(std::isfinite(p) && p < 1e6) {
    last.price = px(p);
    last.time = utc_time(trade);
  }
  if(!std::isfinite(p)) p = num(now, "c");
  const double close = num(before, "c"), open = num(now, "o"), vol = num(now, "v"), vw = num(now, "vw");
  r.change = (p / close - 1) * 100;
  r.gap = (open / close - 1) * 100;
  r.dollar_volume = vol * (std::isfinite(vw) ? vw : p);
  r.text = quoted(symbol) + "," + quoted(name);
  auto add = [&](double v, int places) { r.text += "," + cell(v, places); };
  add(p, 4), add(r.change, 2), add(r.gap, 2), add(open, 4), add(num(now, "h"), 4), add(num(now, "l"), 4), add(vol, 0);
  add(r.dollar_volume, 0), add(close, 4), add(num(before, "v"), 0), add(num(quote, "bp"), 4), add(num(quote, "ap"), 4);
  r.text += "," + text_of(u, "Sector") + "," + text_of(u, "Industry");
  add(number_of(u, "Market_Cap"), 0), add(number_of(u, "Float"), 0), add(number_of(u, "Short_Float") * 100, 2);
  add(number_of(u, "Avg_Volume"), 0), add(number_of(u, "Rel_Volume"), 2);
  r.text += "," + borrow;
  return r;
}

bool fail(std::string *why, const std::string &s) {
  if(why) *why = s;
  return false;
}

}  // namespace

std::map<std::string, std::string> universe_themes(const std::string &osa_data, Ts now) {
  std::map<std::string, std::string> out;
  std::string stamp;
  auto small = [](std::map<std::string, std::string> &r, const char *k) {
    std::string s = r[k];
    std::transform(s.begin(), s.end(), s.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return s == "nan" || s == "none" || s == "-" ? std::string() : s;
  };
  for(auto &kv : universe(osa_data, now, stamp)) {
    const std::string theme = small(kv.second, "Industry") == "exchange traded fund" ? "fund" : small(kv.second, "Sector");
    if(!theme.empty()) out[kv.first] = theme;
  }
  return out;
}

std::map<std::string, std::string> borrow_list(const std::string &osa_data) {
  std::map<std::string, std::string> out;
  J list;
  if(osa_data.empty() || !read_json((fs::path(osa_data) / "var" / "osa_sip" / "cache" / "alpaca_assets.json").string(), list) || !list.is_array()) return out;
  for(const J &a : list) {
    if(!a.is_object() || !a.value("symbol", J()).is_string()) continue;
    const J s = a.value("shortable", J()), e = a.value("easy_to_borrow", J());
    if(!s.is_boolean()) continue;
    out[a["symbol"].get<std::string>()] = !s.get<bool>() ? "no" : e.is_boolean() ? (e.get<bool>() ? "easy" : "hard") : "";
  }
  return out;
}

std::string market_table_dir(const std::string &prod_data) { return (fs::path(prod_data) / "market" / "table").string(); }

bool refresh_market_table(const std::string &osa_data, const std::string &prod_data, Ts now, std::string *why) {
  Table &t = table();
  std::lock_guard<std::mutex> hold(t.lock);
  if(osa_data.empty() || prod_data.empty()) return fail(why, "no data folder");
  const fs::path dir = fs::path(osa_data) / "market" / "snapshots";
  std::vector<Ts> times;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir / "sip", ec)) {
    const std::string n = e.path().stem().string();
    if(e.path().extension() != ".json" || n.empty() || n.size() > 12 || !std::all_of(n.begin(), n.end(), [](unsigned char c) { return std::isdigit(c); })) continue;
    const Ts at = static_cast<Ts>(std::strtoll(n.c_str(), nullptr, 10));
    if(at <= now) times.push_back(at);
  }
  std::sort(times.rbegin(), times.rend());
  if(times.empty()) return fail(why, "no market snapshot in " + (dir / "sip").string());
  if(times.size() > 3) times.resize(3);
  std::string err;
  for(Ts at : times) {   // the newest one that can be read
    const std::string file = (dir / "sip" / (std::to_string(at) + ".json")).string();
    if(t.source == file && t.written_to == prod_data) return true;
    J all;
    if(!read_json(file, all, &err)) continue;
    if(!all.is_object() || all.empty()) {
      err = file + ": no stocks";
      continue;
    }
    J names;
    if(!read_json((dir / "assets.json").string(), names) || !names.is_object()) names = J::object();
    std::string stamp;
    const auto uni = universe(osa_data, now, stamp);
    static const std::map<std::string, std::string> no_row;
    const std::map<std::string, std::string> borrow = borrow_list(osa_data);
    const cal::Date day = cal::to_et(at).date;
    std::vector<Row> rows;
    std::map<std::string, Last> last;
    for(auto it = all.begin(); it != all.end(); ++it) {
      if(!it.value().is_object()) continue;
      auto u = uni.find(it.key());
      Last l;
      auto b = borrow.find(it.key());
      const std::string name = names.contains(it.key()) && names[it.key()].is_string() ? names[it.key()].get<std::string>() : "";
      rows.push_back(make_row(it.key(), it.value(), name, u == uni.end() ? no_row : u->second, b == borrow.end() ? "" : b->second, day, l));
      if(l.price > 0) last[it.key()] = l;
    }
    const std::string head = "# market_table/1 " + cal::et_iso(at) + " rows=" + std::to_string(rows.size()) + " screener=" + (stamp.empty() ? "none" : stamp) +
                             "\n" + kColumns + "\n";
    auto write = [&](const char *file_name, double Row::*key) {
      std::vector<const Row *> v;
      for(const Row &r : rows) v.push_back(&r);
      std::stable_sort(v.begin(), v.end(), [&](const Row *a, const Row *b) {
        if(!key) return a->symbol < b->symbol;
        const bool x = std::isfinite(a->*key), y = std::isfinite(b->*key);
        return x != y ? x : x && a->*key > b->*key;   // not known: last
      });
      std::string text = head;
      for(const Row *r : v) text += r->text + "\n";
      return atomic_write((fs::path(market_table_dir(prod_data)) / file_name).string(), text, why);
    };
    if(!write("all.csv", nullptr) || !write("by_change.csv", &Row::change) || !write("by_dollar_volume.csv", &Row::dollar_volume) ||
       !write("by_gap.csv", &Row::gap))
      return false;
    t.source = file;
    t.written_to = prod_data;
    t.time = at;
    t.last = std::move(last);
    return true;
  }
  return fail(why, err);
}

Ts market_table_time() {
  std::lock_guard<std::mutex> hold(table().lock);
  return table().time;
}

Px table_price(const std::string &symbol, Ts *time) {
  Table &t = table();
  std::lock_guard<std::mutex> hold(t.lock);
  auto it = t.last.find(symbol);
  if(time) *time = it == t.last.end() ? 0 : it->second.time;
  return it == t.last.end() ? 0 : it->second.price;
}

J clean_screen_picks(const J &picks, int *left_out) {
  J out = J::array();
  int left = 0;
  std::set<std::string> seen;
  if(picks.is_array())
    for(const J &p : picks) {
      const J s = p.is_string() ? p : p.is_object() ? (p.contains("symbol") ? p["symbol"] : p.value("ticker", J())) : J();
      std::string sym = s.is_string() ? s.get<std::string>() : "";
      for(char &c : sym) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
      const bool good = !sym.empty() && sym.size() <= 12 && std::isalpha(static_cast<unsigned char>(sym[0])) &&
                        std::all_of(sym.begin(), sym.end(), [](unsigned char c) { return std::isalnum(c) || c == '.' || c == '-'; });
      if(!good || !seen.insert(sym).second) {   // the first of two entries of a stock is the better one
        left += good ? 0 : 1;
        continue;
      }
      J x{{"symbol", sym}};
      if(p.is_object()) {
        if(p.value("side", J()) == "long" || p.value("side", J()) == "short") x["side"] = p["side"];
        if(p.contains("score") && p["score"].is_number()) x["score"] = p["score"];
        if(p.contains("reason") && p["reason"].is_string()) x["reason"] = p["reason"];
      }
      out.push_back(x);
    }
  if(left_out) *left_out = left;
  return out;
}

bool write_screen(const std::string &prod_data, const std::string &screener, Ts now, Ts table_time, const J &picks,
                  const std::string &reason, std::string *why) {
  const std::string day = cal::iso(cal::to_et(now).date);
  const J rec{{"schema", "screen/1"}, {"screener", screener}, {"day", day}, {"time", cal::et_iso(now)},
              {"table_time", table_time > 0 ? J(cal::et_iso(table_time)) : J(nullptr)}, {"picks", clean_screen_picks(picks)}, {"why", reason}};
  const fs::path dir = fs::path(prod_data) / "screeners" / screener;
  return append_jsonl((dir / (day + ".jsonl")).string(), rec, why) && atomic_write((dir / "screen.json").string(), rec.dump(1) + "\n", why);
}

}  // namespace osa
