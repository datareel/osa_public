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
// osa_core_scoreboard: how every core's strategy did, side by side,
// so the production core can be adjusted to the market (the owner,
// 2026-11-23). Read only on the ledgers; writes its own folder.
//
//   osa_core_scoreboard [--data ROOT] [--out DIR] [--since YYYY-MM-DD]
//                       [--min-trades N] [--margin R] [--summary]
//
// Cores: the registry ($ROOT/cores/registry.json): production trades
// paper on ROOT (trading/webull/paper), each candidate its own run mode
// on ROOT/cores/<name> (trading/webull/<run_mode>). Every day ledger
// (<day>.jsonl, the long book, and <day>_short.jsonl, the short book)
// is folded into trades: one per (day, ticker, side), net = proceeds -
// cost of the fills ("placed" intents + "status" fills; a carried
// position enters at its mark), open when the shares do not balance.
//
// Each closed trade gets
//   R           net / the risk per trade in force at its entry (the
//               last "goal" record's risk_per_trade, the news book's
//               news_max_risk_per_trade, else max_risk_per_trade)
//   block       pre (<09:30), open (09:30-10:30), late_morning
//               (10:30-12:00), midday (12:00-15:00), close (15:00-16:00),
//               post (16:00+), from the first entry fill
//   regime      the market state of its day (history.jsonl): the
//               recorded drawdown state and the trend state below
// Trend state (the books' bear market rules; computed from the
// regime file's drawdown, close, 50 and 200 day averages):
//   bear        drawdown >= 20%, or under a 200 day average the 50 day
//               is also under, with a drawdown of 10% or more
//   correction  drawdown >= 10%, or the close under the 200 day average
//   pullback    drawdown >= 5%, or the close under the 50 day average
//   bull        otherwise
//
// Outputs ($OSAvar/osa_core_scoreboard unless --out):
//   trades.csv        every trade of every core
//   scoreboard.json   per core: all, last 5 / 20 days, today, per
//                     regime, per block, per side; the recommendation
//   scoreboard.html   the same as a page
//   history.jsonl     one regime record per day the scoreboard ran
// Recommendation (recommend only, never a promote): the candidate whose
// expectancy in R over the current trend state beats production's by
// --margin (0.10 R) with --min-trades (30) closed trades there and a
// positive expectancy; else "keep production".
// --summary prints one line per core (the Pushover text).
// NOTICE: rules based automation from public market data, not financial
// advice.
// ----------------------------------------------------------- //
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "drivers.h"

namespace fs = std::filesystem;
using json = nlohmann::ordered_json;

namespace {

std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  if(!f) return "";
  std::ostringstream s;
  s << f.rdbuf();
  return s.str();
}

json read_json(const std::string &p) {
  std::string s = slurp(p);
  if(s.empty()) return json();
  try { return json::parse(s); } catch(...) { return json(); }
}

bool write_atomic(const std::string &p, const std::string &body) {
  std::error_code ec;
  fs::create_directories(fs::path(p).parent_path(), ec);
  std::string tmp = p + ".tmp";
  {
    std::ofstream f(tmp, std::ios::binary | std::ios::trunc);
    if(!f) return false;
    f << body;
    if(!f) return false;
  }
  fs::rename(tmp, p, ec);
  return !ec;
}

double num(const json &v, double d = 0) {
  if(v.is_number()) return v.get<double>();
  if(v.is_string()) { char *e = nullptr; double x = std::strtod(v.get_ref<const std::string &>().c_str(), &e); if(e && *e == 0) return x; }
  return d;
}
std::string str(const json &o, const char *k) {
  if(!o.is_object()) return "";
  auto it = o.find(k);
  return it != o.end() && it->is_string() ? it->get<std::string>() : "";
}
bool truthy(const json &v) {
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string()) return !v.get<std::string>().empty();
  return !v.is_null() && !v.empty();
}

const json &at(const json &o, const char *k) {
  static const json none;
  if(!o.is_object()) return none;
  auto it = o.find(k);
  return it == o.end() ? none : *it;
}

std::string fmt(const char *f, double v) { char b[64]; std::snprintf(b, sizeof b, f, v); return b; }

std::string esc(const std::string &s) {
  std::string o;
  for(char c : s) {
    if(c == '&') o += "&amp;"; else if(c == '<') o += "&lt;"; else if(c == '>') o += "&gt;"; else if(c == '"') o += "&quot;"; else o += c;
  }
  return o;
}

std::string today_iso() {
  std::time_t t = std::time(nullptr);
  std::tm lt{};
  localtime_r(&t, &lt);
  char b[16];
  std::strftime(b, sizeof b, "%Y-%m-%d", &lt);
  return b;
}
std::string now_iso() {
  std::time_t t = std::time(nullptr);
  std::tm lt{};
  localtime_r(&t, &lt);
  char b[32];
  std::strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &lt);
  return b;
}

// ---- the market state ---------------------------------------------------------------------------------------------

std::string trend_state(const json &reg) {
  double dd = num(at(reg, "drawdown_pct"), NAN), c = num(at(reg, "last_close"), NAN);
  double s50 = num(at(reg, "sma50"), NAN), s200 = num(at(reg, "sma200"), NAN);
  if(std::isnan(dd)) return "unknown";
  bool under200 = !std::isnan(c) && !std::isnan(s200) && c < s200;
  bool under50 = !std::isnan(c) && !std::isnan(s50) && c < s50;
  bool cross = !std::isnan(s50) && !std::isnan(s200) && s50 < s200;
  if(dd >= 20 || (under200 && cross && dd >= 10)) return "bear";
  if(dd >= 10 || under200) return "correction";
  if(dd >= 5 || under50) return "pullback";
  return "bull";
}

// ---- trades -------------------------------------------------------------------------------------------------------

struct Trade {
  std::string core, day, ticker, side, book = "list", entry_mode, first_time, block, regime = "unknown", drawdown_state;
  double cost = 0, proceeds = 0, bought = 0, sold = 0, risk = 0, net = 0, r = NAN;
  double stop_risk = 0;                                // sum of |fill - planned stop| x shares of the opening fills
  bool open = false;
};

std::string block_of(const std::string &t) {
  if(t.size() < 16) return t == "carry" ? "carry" : "unknown";
  std::string hm = t.substr(11, 5);
  if(hm < "09:30") return "pre";
  if(hm < "10:30") return "open";
  if(hm < "12:00") return "late_morning";
  if(hm < "15:00") return "midday";
  if(hm < "16:00") return "close";
  return "post";
}

// fold one ledger file into trades
void fold(const std::string &path, const std::string &core, const std::string &day, bool short_book,
          const json &settings, std::vector<Trade> &out) {
  std::ifstream f(path);
  if(!f) return;
  std::map<std::string, json> orders;                 // client_order_id -> intent + filled_qty
  std::map<std::string, Trade> trades;                // ticker -> trade
  std::vector<std::string> order_of;
  std::set<std::string> news;
  std::map<std::string, double> stop_of;              // ticker -> the planned stop (entry_levels Stop_Exit)
  double risk_now = num(at(settings, "max_risk_per_trade"), 0);
  double news_risk = num(at(settings, "news_max_risk_per_trade"), risk_now);
  std::string line;
  auto trade = [&](const std::string &t) -> Trade & {
    auto it = trades.find(t);
    if(it == trades.end()) {
      Trade x; x.core = core; x.day = day; x.ticker = t; x.side = short_book ? "short" : "long";
      it = trades.emplace(t, x).first;
      order_of.push_back(t);
    }
    return it->second;
  };
  while(std::getline(f, line)) {
    if(line.empty()) continue;
    json r;
    try { r = json::parse(line); } catch(...) { continue; }
    std::string ev = str(r, "event");
    if(ev == "goal") { double v = num(at(r, "risk_per_trade"), 0); if(v > 0) risk_now = v; }
    else if(ev == "news_entry") news.insert(str(r, "ticker"));
    else if(ev == "entry_levels") {
      double st = num(at(at(r, "levels"), "Stop_Exit"), 0);
      if(st > 0) stop_of[str(r, "ticker")] = st;
    }
    else if(ev == "entry_mode") { Trade &t = trade(str(r, "ticker")); if(t.entry_mode.empty()) t.entry_mode = str(r, "mode"); }
    else if(ev == "placed") {
      json o = at(r, "intent");
      if(!o.is_object()) continue;
      o["filled_qty"] = 0.0;
      orders[str(o, "client_order_id")] = o;
    } else if(ev == "status") {
      auto it = orders.find(str(r, "client_order_id"));
      if(it == orders.end()) continue;
      json &o = it->second;
      double q = num(at(r, "filled_qty"), 0), prev = num(at(o, "filled_qty"), 0);
      const json &pr = at(r, "filled_price");
      if(q > prev && pr.is_number()) {
        double d = q - prev, p = num(pr);
        std::string side = str(o, "side"), purpose = str(o, "purpose"), tk = str(o, "ticker");
        Trade &t = trade(tk);
        bool opening = short_book ? side == "SHORT" : side == "BUY";
        if(opening) {
          auto so = stop_of.find(tk);
          if(so != stop_of.end()) t.stop_risk += std::fabs(p - so->second) * d;
          if(t.first_time.empty()) {
            t.first_time = str(r, "time");
            bool nb = news.count(tk) > 0;
            t.book = nb ? "news" : "list";
            t.risk = nb ? news_risk : risk_now;
          }
        }
        if(side == "BUY") { t.bought += d; t.cost += d * p; } else { t.sold += d; t.proceeds += d * p; }
        o["filled_qty"] = q;
      }
    } else if(ev == "adopted_carry" && !short_book) {
      Trade &t = trade(str(r, "ticker"));
      double sh = num(at(r, "shares"), 0), m = num(at(r, "mark"), num(at(r, "avg_cost"), 0));
      t.bought += sh; t.cost += sh * m;
      if(t.first_time.empty()) { t.first_time = "carry"; t.risk = risk_now; }
    }
  }
  for(auto &tk : order_of) {
    Trade &t = trades[tk];
    if(t.bought <= 0 && t.sold <= 0) continue;
    t.open = std::fabs(t.bought - t.sold) > 0.5;
    t.net = t.proceeds - t.cost;
    t.block = block_of(t.first_time);
    // 12/07/2026 (SIP review): R is the trade's own risk, entry to its planned stop. The risk cap in force was used
    // before, and cores with "no limits" caps (personal 25000, the AI cores 1e12) got R near 0 for every trade, which
    // drove the promotion advice. Without a planned stop the cap stands only when it is under the position's cost.
    if(t.stop_risk > 0) t.risk = t.stop_risk;
    else if(t.risk >= t.cost) t.risk = 0;
    if(!t.open && t.risk > 0) t.r = t.net / t.risk;
    out.push_back(t);
  }
}

// ---- stats --------------------------------------------------------------------------------------------------------

struct Stats {
  long n = 0, wins = 0, open = 0, nr = 0;
  double net = 0, gross_win = 0, gross_loss = 0, sum_r = 0, peak = 0, cum = 0, max_dd = 0;
  void add(const Trade &t) {
    if(t.open) { open++; return; }
    n++;
    net += t.net;
    if(t.net > 0) { wins++; gross_win += t.net; } else gross_loss -= t.net;
    if(!std::isnan(t.r)) { nr++; sum_r += t.r; }
    cum += t.net;
    peak = std::max(peak, cum);
    max_dd = std::max(max_dd, peak - cum);
  }
  double exp_r() const { return nr ? sum_r / nr : NAN; }
  json to_json() const {
    json j;
    j["trades"] = n; j["open"] = open; j["wins"] = wins;
    j["win_rate"] = n ? json(std::round(1000.0 * wins / n) / 1000.0) : json();
    j["net"] = std::round(net * 100) / 100;
    j["profit_factor"] = gross_loss > 0 ? json(std::round(100 * gross_win / gross_loss) / 100) : json();
    j["expectancy_r"] = nr ? json(std::round(1000 * exp_r()) / 1000) : json();
    j["r_valid"] = n ? json(std::round(1000.0 * nr / n) / 1000.0) : json();   // closed trades with an R (12/07/2026)
    j["max_drawdown"] = std::round(max_dd * 100) / 100;
    return j;
  }
};

std::string csv_field(const std::string &s) {
  if(s.find_first_of(",\"\n") == std::string::npos) return s;
  std::string o = "\"";
  for(char c : s) { if(c == '"') o += '"'; o += c; }
  return o + "\"";
}

}  // namespace

int main(int argc, char **argv) {
  std::string data, out, since;
  long min_trades = 30;
  double margin = 0.10;
  bool summary = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &dst) { if(i + 1 < argc) dst = argv[++i]; };
    if(a == "--data") val(data);
    else if(a == "--out") val(out);
    else if(a == "--since") val(since);
    else if(a == "--min-trades" && i + 1 < argc) min_trades = std::atol(argv[++i]);
    else if(a == "--margin" && i + 1 < argc) margin = std::atof(argv[++i]);
    else if(a == "--summary") summary = true;
    else if(a == "-h" || a == "--help") {
      std::cout << "usage: osa_core_scoreboard [--data ROOT] [--out DIR] [--since YYYY-MM-DD] [--min-trades N] [--margin R] [--summary]\n";
      return 0;
    } else { std::cerr << "osa_core_scoreboard: unknown option " << a << "\n"; return 2; }
  }
  if(data.empty()) { const char *e = std::getenv("OSA_DATA"); data = e && *e ? e : std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/osa_data"; }
  if(out.empty()) { const char *v = std::getenv("OSAvar"); out = (v && *v ? std::string(v) : data + "/var") + "/osa_core_scoreboard"; }

  // the regime of today, appended once per day to the history
  json reg = read_json(data + "/var/market_regime/regime.json");
  std::string today = today_iso();
  std::map<std::string, json> hist;
  {
    std::ifstream h(out + "/history.jsonl");
    std::string line;
    while(std::getline(h, line)) { try { json r = json::parse(line); hist[str(r, "day")] = r; } catch(...) {} }
  }
  if(reg.is_object()) {
    json rec;
    rec["day"] = today; rec["time"] = now_iso();
    rec["drawdown_state"] = at(reg, "state"); rec["trend_state"] = trend_state(reg);
    for(const char *k : {"drawdown_pct", "last_close", "sma50", "sma200", "high_date"}) rec[k] = at(reg, k);
    hist[today] = rec;
  }
  std::string hist_body;
  for(auto &kv : hist) hist_body += kv.second.dump() + "\n";
  write_atomic(out + "/history.jsonl", hist_body);
  std::string state_now = hist.count(today) ? str(hist[today], "trend_state") : "unknown";

  // the cores
  json registry = read_json(data + "/cores/registry.json");
  std::string prod = str(registry, "production");
  if(prod.empty()) prod = "public";
  std::vector<std::pair<std::string, std::string>> cores;      // name -> ledger folder
  std::map<std::string, std::string> roots;
  if(registry.is_object() && at(registry, "cores").is_object()) {
    for(auto it = registry["cores"].begin(); it != registry["cores"].end(); ++it) {
      std::string name = it.key();
      std::string root = name == prod ? data : data + "/cores/" + name;
      std::string mode = "paper";
      if(name != prod) { json m = read_json(root + "/core.json"); mode = str(m, "run_mode"); if(mode.empty()) mode = "virtual"; }
      cores.push_back({name, root + "/trading/webull/" + mode});
      roots[name] = root;
    }
  } else { cores.push_back({prod, data + "/trading/webull/paper"}); roots[prod] = data; }

  std::vector<Trade> all;
  std::vector<drivers::Attempt> attempts;
  for(auto &c : cores) {
    json settings = read_json(roots[c.first] + "/trading/trade_settings_paper.json");
    std::error_code ec;
    std::vector<std::string> files;
    if(fs::is_directory(c.second, ec))
      for(auto &e : fs::directory_iterator(c.second, ec)) if(e.path().extension() == ".jsonl") files.push_back(e.path().string());
    std::sort(files.begin(), files.end());
    for(auto &p : files) {
      std::string stem = fs::path(p).stem().string();
      bool sb = stem.size() == 16 && stem.substr(10) == "_short";
      std::string day = stem.substr(0, 10);
      if(!(stem.size() == 10 || sb) || day.size() != 10 || day[4] != '-' || day[7] != '-') continue;
      if(!since.empty() && day < since) continue;
      fold(p, c.first, day, sb, settings, all);
      if(!sb) {
        std::string reg = "unknown";
        auto hit = hist.find(day);
        if(hit != hist.end()) reg = str(hit->second, "trend_state");
        for(auto &at : drivers::attempts_of(p, c.first, day, reg)) attempts.push_back(at);
      }
    }
  }
  for(auto &t : all) {
    auto it = hist.find(t.day);
    if(it != hist.end()) { t.regime = str(it->second, "trend_state"); t.drawdown_state = str(it->second, "drawdown_state"); }
  }

  // trades.csv
  std::string csv = "Core,Day,Side,Book,Ticker,Entry_Mode,First_Entry,Block,Regime,Result,Net,R,Risk,Cost,Proceeds\n";
  for(auto &t : all)
    csv += csv_field(t.core) + "," + t.day + "," + t.side + "," + t.book + "," + csv_field(t.ticker) + "," + csv_field(t.entry_mode) + "," +
           t.first_time + "," + t.block + "," + t.regime + "," + (t.open ? "Open" : t.net > 0 ? "Win" : "Loss") + "," + fmt("%.2f", t.net) + "," +
           (std::isnan(t.r) ? std::string() : fmt("%.3f", t.r)) + "," + fmt("%.2f", t.risk) + "," + fmt("%.2f", t.cost) + "," + fmt("%.2f", t.proceeds) + "\n";
  write_atomic(out + "/trades.csv", csv);

  // the trade driver scorecard (drivers.h): every attempted entry, its driver scores, joined to its trade
  {
    std::map<std::string, const Trade *> tix;
    for(auto &t : all) if(t.side == "long") tix[t.core + "|" + t.day + "|" + t.ticker] = &t;
    for(auto &at : attempts) {
      auto it = tix.find(at.core + "|" + at.day + "|" + at.ticker);
      if(it != tix.end() && !it->second->open && at.filled) { at.net = it->second->net; at.r = it->second->r; }
    }
    // the list rows (each core's own archive)
    std::map<std::string, drivers::ListArchive> arch;
    for(auto &at : attempts) {
      if(!arch.count(at.core)) arch.emplace(at.core, drivers::ListArchive(roots[at.core] + "/screeners/sip/reports/archive"));
      std::string hms = at.time.size() >= 19 ? at.time.substr(11, 2) + at.time.substr(14, 2) + at.time.substr(17, 2) : "235959";
      at.list = arch.at(at.core).row(at.day, hms, at.ticker);
      drivers::score(at);
    }
    std::string dc = "Core,Day,Time,Ticker,Entry_Type,Filled,Exit,Net,R";
    for(auto &n : drivers::NAMES()) dc += "," + n;
    dc += "\n";
    std::string jl;
    for(auto &at : attempts) {
      dc += csv_field(at.core) + "," + at.day + "," + at.time + "," + csv_field(at.ticker) + "," + at.entry_type + "," + (at.filled ? "yes" : "no") + "," +
            at.exit_kind + "," + (std::isnan(at.net) ? std::string() : fmt("%.2f", at.net)) + "," + (std::isnan(at.r) ? std::string() : fmt("%.3f", at.r));
      for(auto &n : drivers::NAMES()) dc += "," + fmt("%.1f", at.scores[n].get<double>());
      dc += "\n";
      json j = {{"core", at.core}, {"day", at.day}, {"time", at.time}, {"ticker", at.ticker}, {"entry_type", at.entry_type}, {"filled", at.filled},
                {"exit", at.exit_kind}, {"net", std::isnan(at.net) ? json() : json(at.net)}, {"r", std::isnan(at.r) ? json() : json(at.r)},
                {"scores", at.scores}, {"parts", at.parts}};
      jl += j.dump() + "\n";
    }
    write_atomic(out + "/drivers.csv", dc);
    write_atomic(out + "/drivers.jsonl", jl);
  }

  // per-core stats
  std::set<std::string> days;
  for(auto &t : all) days.insert(t.day);
  std::vector<std::string> dv(days.begin(), days.end());
  auto last_n = [&](size_t n) { return dv.size() > n ? dv[dv.size() - n] : (dv.empty() ? std::string() : dv.front()); };
  std::string d5 = last_n(5), d20 = last_n(20);
  json board = json::object();
  board["generated"] = now_iso();
  board["r_method"] = "stop";       // 12/07/2026: R = net / (fill to planned stop x shares); osa_core promote checks it
  board["production"] = prod;
  board["trend_state"] = state_now;
  board["drawdown_state"] = hist.count(today) ? hist[today]["drawdown_state"] : json();
  json cj = json::object();
  std::map<std::string, Stats> in_state;
  for(auto &c : cores) {
    Stats a, s5, s20, st, ls, ss;
    std::map<std::string, Stats> by_reg, by_block, by_book;
    for(auto &t : all) {
      if(t.core != c.first) continue;
      a.add(t);
      if(t.day >= d5) s5.add(t);
      if(t.day >= d20) s20.add(t);
      if(t.day == today) st.add(t);
      (t.side == "short" ? ss : ls).add(t);
      by_reg[t.regime].add(t);
      by_block[t.block].add(t);
      by_book[t.book].add(t);
    }
    in_state[c.first] = by_reg[state_now];
    json j;
    j["role"] = c.first == prod ? "production" : "candidate";
    j["ledgers"] = c.second;
    j["all"] = a.to_json(); j["last_5_days"] = s5.to_json(); j["last_20_days"] = s20.to_json(); j["today"] = st.to_json();
    j["long"] = ls.to_json(); j["short"] = ss.to_json();
    json r = json::object(), b = json::object(), k = json::object();
    for(auto &kv : by_reg) r[kv.first] = kv.second.to_json();
    for(auto &kv : by_block) b[kv.first] = kv.second.to_json();
    for(auto &kv : by_book) k[kv.first] = kv.second.to_json();
    j["by_regime"] = r; j["by_block"] = b; j["by_book"] = k;
    // an AI core's operating cost (11/24): every agent run's cost (agent/<day>/costs.jsonl, API-equivalent dollars)
    // and the P&L net of it; agent.kill_if_net_negative_days N writes agent/KILL after N cost days in a row with
    // the day's net under its AI cost
    {
      const std::string &root = roots[c.first];
      json m = read_json(root + "/core.json");
      json ag = m.is_object() && at(m, "agent").is_object() ? m["agent"] : json::object();
      std::map<std::string, double> cost;
      std::error_code ec;
      std::string adir = root + "/agent";
      if(fs::is_directory(adir, ec))
        for(auto &e : fs::directory_iterator(adir, ec)) {
          std::string d = e.path().filename().string();
          if(d.size() != 10 || !e.is_directory()) continue;
          std::istringstream in(slurp(e.path().string() + "/costs.jsonl"));
          std::string line;
          while(std::getline(in, line)) {
            try { json r = json::parse(line); if(at(r, "cost_usd").is_number()) cost[d] += r["cost_usd"].get<double>(); } catch(...) {}
          }
        }
      if(!cost.empty() || truthy(at(ag, "enabled"))) {
        double ca = 0, c5 = 0, c20 = 0, ct = 0;
        for(auto &kv : cost) {
          ca += kv.second;
          if(kv.first >= d5 || d5.empty()) c5 += kv.second;
          if(kv.first >= d20 || d20.empty()) c20 += kv.second;
          if(kv.first == today) ct += kv.second;
        }
        auto r2 = [](double x) { return std::round(100 * x) / 100; };
        json ai = json::object();
        ai["today"] = {{"cost", r2(ct)}, {"net_after_ai", r2(num(at(j["today"], "net")) - ct)}};
        ai["last_5_days"] = {{"cost", r2(c5)}, {"net_after_ai", r2(num(at(j["last_5_days"], "net")) - c5)}};
        ai["last_20_days"] = {{"cost", r2(c20)}, {"net_after_ai", r2(num(at(j["last_20_days"], "net")) - c20)}};
        ai["all"] = {{"cost", r2(ca)}, {"net_after_ai", r2(num(at(j["all"], "net")) - ca)}};
        const json &kn = at(ag, "kill_if_net_negative_days");
        if(kn.is_number() && kn.get<double>() >= 1 && (long)cost.size() >= (long)kn.get<double>()) {
          long n = (long)kn.get<double>(), neg = 0;
          std::vector<std::string> cd;
          for(auto &kv : cost) cd.push_back(kv.first);
          for(long i = (long)cd.size() - n; i < (long)cd.size(); i++) {
            double dn = 0;
            for(auto &t : all) if(t.core == c.first && t.day == cd[i]) dn += t.net;
            if(dn - cost[cd[i]] < 0) neg++;
          }
          ai["kill_rule"] = {{"days", n}, {"negative_days", neg}};
          std::string kill = adir + "/KILL";
          if(neg == n && !fs::exists(kill, ec)) {
            write_atomic(kill, "net after AI cost negative " + std::to_string(n) + " cost days in a row (scoreboard " + today + ")\n");
            ai["killed"] = true;
            std::cerr << "osa_core_scoreboard: " << c.first << ": agent/KILL written (net after AI cost negative " << n << " days in a row)\n";
          }
        }
        j["ai_cost"] = ai;
      }
    }
    cj[c.first] = j;
  }
  board["cores"] = cj;

  // the recommendation (never a promote)
  std::string best;
  double prod_e = in_state[prod].nr ? in_state[prod].exp_r() : 0.0, best_e = prod_e + margin;
  // 12/07/2026 (SIP review): only cores whose trades nearly all have a real R are compared
  auto r_ok = [](const Stats &s) { return s.n == 0 || s.nr >= 0.9 * s.n; };
  for(auto &kv : in_state) {
    if(kv.first == prod || kv.second.nr < min_trades || !r_ok(kv.second)) continue;
    double e = kv.second.exp_r();
    if(e > 0 && e >= best_e) { best = kv.first; best_e = e; }
  }
  json rec;
  rec["state"] = state_now; rec["min_trades"] = min_trades; rec["margin_r"] = margin;
  rec["production_expectancy_r"] = in_state[prod].nr ? json(std::round(1000 * prod_e) / 1000) : json();
  if(!r_ok(in_state[prod])) {
    rec["action"] = "keep production";
    rec["why"] = "production's R is not valid (" + std::to_string(in_state[prod].nr) + " of " + std::to_string(in_state[prod].n) +
                 " closed trades have a planned stop): no comparison";
  } else if(best.empty()) {
    rec["action"] = "keep production";
    rec["why"] = "no candidate has " + std::to_string(min_trades) + "+ closed trades in the " + state_now +
                 " state with a positive expectancy " + fmt("%.2f", margin) + " R over production's";
  } else {
    rec["action"] = "consider promote";
    rec["core"] = best;
    rec["expectancy_r"] = std::round(1000 * best_e) / 1000;
    rec["command"] = "automate/osa_core.sh promote " + best + " --when weekend";
    rec["why"] = best + " made " + fmt("%.2f", best_e) + " R per trade over " + std::to_string(in_state[best].nr) + " trades in the " +
                 state_now + " state against production's " + fmt("%.2f", prod_e) + " R";
  }
  board["recommendation"] = rec;
  {
    // per driver: the closed filled attempts with a high (60+) vs a low (under 40) score, their average R and win rate
    json dj = json::object();
    for(auto &n : drivers::NAMES()) {
      double hs = 0, ls = 0; long hn = 0, ln = 0, hw = 0, lw = 0;
      for(auto &at : attempts) {
        if(std::isnan(at.r)) continue;
        double v = at.scores[n].get<double>();
        bool hi = n == "discipline" ? v >= 99.9 : v >= 60, lo = n == "discipline" ? v < 99.9 : v < 40;   // discipline: all checks vs any miss
        if(hi) { hs += at.r; hn++; if(at.r > 0) hw++; }
        else if(lo) { ls += at.r; ln++; if(at.r > 0) lw++; }
      }
      dj[n] = {{"high_n", hn}, {"high_avg_r", hn ? json(std::round(1000 * hs / hn) / 1000) : json()}, {"high_win", hn ? json(std::round(1000.0 * hw / hn) / 1000) : json()},
               {"low_n", ln}, {"low_avg_r", ln ? json(std::round(1000 * ls / ln) / 1000) : json()}, {"low_win", ln ? json(std::round(1000.0 * lw / ln) / 1000) : json()}};
    }
    long filled = 0;
    for(auto &at : attempts) if(at.filled) filled++;
    board["drivers"] = {{"attempts", (long)attempts.size()}, {"filled", filled}, {"by_driver", dj}};
  }
  write_atomic(out + "/scoreboard.json", board.dump(1) + "\n");

  // the page
  auto cell = [](const json &s, const char *k, const char *f) {
    const json &v = at(s, k);
    return v.is_number() ? fmt(f, v.get<double>()) : std::string("-");
  };
  std::string h = "<!doctype html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
                  "<title>OSA core scoreboard</title><style>body{font-family:sans-serif;margin:16px;background:#fff;color:#111}"
                  "table{border-collapse:collapse;margin:8px 0 20px}td,th{border:1px solid #ccc;padding:4px 8px;text-align:right}"
                  "th:first-child,td:first-child{text-align:left}.prod{font-weight:bold}.neg{color:#b00}.pos{color:#070}</style></head><body>";
  h += "<h1>OSA core scoreboard</h1><p>Generated " + esc(str(board, "generated")) + ". Market: <b>" + esc(state_now) +
       "</b> (drawdown state " + esc(board["drawdown_state"].is_string() ? board["drawdown_state"].get<std::string>() : "-") + "). Production: <b>" + esc(prod) + "</b>.</p>";
  h += "<p><b>" + esc(str(rec, "action")) + "</b>: " + esc(str(rec, "why")) + "</p>";
  auto table = [&](const std::string &title, const char *key) {
    h += "<h2>" + esc(title) + "</h2><table><tr><th>Core</th><th>Trades</th><th>Open</th><th>Win %</th><th>Net $</th><th>Exp. R</th><th>Profit factor</th><th>Max DD $</th></tr>";
    for(auto &c : cores) {
      const json &s = cj[c.first][key];
      double net = num(at(s, "net"));
      h += std::string("<tr") + (c.first == prod ? " class=\"prod\"" : "") + "><td>" + esc(c.first) + "</td><td>" + cell(s, "trades", "%.0f") + "</td><td>" +
           cell(s, "open", "%.0f") + "</td><td>" + (at(s, "win_rate").is_number() ? fmt("%.0f", 100 * num(at(s, "win_rate"))) : "-") + "</td><td class=\"" +
           (net < 0 ? "neg" : "pos") + "\">" + fmt("%.2f", net) + "</td><td>" + cell(s, "expectancy_r", "%.2f") + "</td><td>" + cell(s, "profit_factor", "%.2f") +
           "</td><td>" + cell(s, "max_drawdown", "%.2f") + "</td></tr>";
    }
    h += "</table>";
  };
  table("Today", "today");
  table("Last 5 trading days", "last_5_days");
  table("Last 20 trading days", "last_20_days");
  table("All recorded days", "all");
  {     // the AI cores' operating cost (API-equivalent dollars) and the P&L net of it
    bool any = false;
    for(auto &c : cores) any = any || cj[c.first].contains("ai_cost");
    if(any) {
      h += "<h2>AI cost (API-equivalent $) and net after it</h2><table><tr><th>Core</th><th>Today cost</th><th>Today net</th>"
           "<th>5 days cost</th><th>5 days net</th><th>20 days cost</th><th>20 days net</th><th>All cost</th><th>All net</th></tr>";
      for(auto &c : cores) {
        if(!cj[c.first].contains("ai_cost")) continue;
        const json &a = cj[c.first]["ai_cost"];
        h += "<tr><td>" + esc(c.first) + "</td>";
        for(const char *k : {"today", "last_5_days", "last_20_days", "all"}) {
          double n = num(at(a[k], "net_after_ai"));
          h += "<td>" + fmt("%.2f", num(at(a[k], "cost"))) + "</td><td class=\"" + (n < 0 ? "neg" : "pos") + "\">" + fmt("%.2f", n) + "</td>";
        }
        h += "</tr>";
      }
      h += "</table>";
    }
  }
  auto split = [&](const std::string &title, const char *key) {
    std::set<std::string> ks;
    for(auto &c : cores) for(auto it = cj[c.first][key].begin(); it != cj[c.first][key].end(); ++it) ks.insert(it.key());
    h += "<h2>" + esc(title) + " (expectancy R / trades)</h2><table><tr><th>Core</th>";
    for(auto &k : ks) h += "<th>" + esc(k) + "</th>";
    h += "</tr>";
    for(auto &c : cores) {
      h += std::string("<tr") + (c.first == prod ? " class=\"prod\"" : "") + "><td>" + esc(c.first) + "</td>";
      for(auto &k : ks) {
        const json &s = at(cj[c.first][key], k.c_str());
        h += "<td>" + (s.is_object() ? cell(s, "expectancy_r", "%.2f") + " / " + cell(s, "trades", "%.0f") : std::string("-")) + "</td>";
      }
      h += "</tr>";
    }
    h += "</table>";
  };
  split("By market state", "by_regime");
  split("By time of day", "by_block");
  split("By book", "by_book");
  {
    const json &dv = board["drivers"];
    h += "<h2>Trade drivers (" + std::to_string(dv["attempts"].get<long>()) + " attempted entries, " + std::to_string(dv["filled"].get<long>()) +
         " filled)</h2><p>Closed trades whose driver scored 60+ (high) or under 40 (low): average R and win rate (discipline: every check kept vs any missed). drivers.csv / drivers.jsonl "
         "hold every attempt with its per-indicator parts.</p><table><tr><th>Driver</th><th>High: trades</th><th>High: avg R</th><th>High: win %</th>"
         "<th>Low: trades</th><th>Low: avg R</th><th>Low: win %</th></tr>";
    for(auto &n : drivers::NAMES()) {
      const json &d = dv["by_driver"][n];
      auto c = [&](const char *k, const char *f2, double mul) { const json &v = d[k]; return v.is_number() ? fmt(f2, v.get<double>() * mul) : std::string("-"); };
      h += "<tr><td>" + esc(n) + "</td><td>" + c("high_n", "%.0f", 1) + "</td><td>" + c("high_avg_r", "%.2f", 1) + "</td><td>" + c("high_win", "%.0f", 100) +
           "</td><td>" + c("low_n", "%.0f", 1) + "</td><td>" + c("low_avg_r", "%.2f", 1) + "</td><td>" + c("low_win", "%.0f", 100) + "</td></tr>";
    }
    h += "</table>";
  }
  h += "<p>Recommend only: a promote is the owner's call (automate/osa_core.sh promote NAME --when weekend). "
       "Rules based automation from public market data, not financial advice.</p></body></html>\n";
  write_atomic(out + "/scoreboard.html", h);

  if(summary) {
    std::cout << "OSA scoreboard " << today << " (" << state_now << "): ";
    bool first = true;
    for(auto &c : cores) {
      const json &s = cj[c.first]["today"], &f = cj[c.first]["last_5_days"];
      std::cout << (first ? "" : "; ") << c.first << (c.first == prod ? "*" : "") << " " << fmt("%+.0f", num(at(s, "net"))) << " today, "
                << fmt("%+.0f", num(at(f, "net"))) << " 5d";
      first = false;
    }
    std::cout << ". " << str(rec, "action") << (best.empty() ? "" : " " + best) << "\n";
  }
  std::cerr << "osa_core_scoreboard: " << all.size() << " trades from " << cores.size() << " cores -> " << out << "\n";
  return 0;
}
