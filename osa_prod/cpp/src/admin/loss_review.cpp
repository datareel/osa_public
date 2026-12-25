// SPDX-License-Identifier: GPL-3.0-or-later
// osa journal losses (A427): the port of the old OSA's loss review (osa_ops/loss_review.h) over osa_prod's own records. Read
// only on the cores' files; makes no request: the bars are the ones the core itself was given (inputs.jsonl).
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <limits>
#include <map>
#include <optional>
#include <ostream>
#include <set>

#include "calendar.h"
#include "core_admin.h"
#include "gui_model.h"
#include "json_io.h"

namespace osa::admin {
namespace fs = std::filesystem;
using namespace osagui;

namespace {
constexpr size_t kMaxNews = 30;
constexpr Ts kMin = 60;

struct Bar {
  Ts t = 0;
  double o = 0, h = 0, l = 0, c = 0, v = 0;
};
using Bars = std::vector<Bar>;

std::string field(const J &r, const char *k) { return r.is_object() && r.contains(k) && r[k].is_string() ? r[k].get<std::string>() : ""; }
double number(const J &r, const char *k) { return r.is_object() && r.contains(k) && r[k].is_number() ? r[k].get<double>() : 0; }
double round_to(double x, int n) {
  double p = std::pow(10.0, n);
  return std::round(x * p) / p;
}
std::string fixed(double v, int n) { return num(v, n); }
std::string pct(double v) { return (v >= 0 ? "+" : "") + num(v, 2) + "%"; }
double move(double from, double to) { return from > 0 ? (to / from - 1) * 100 : 0; }

// a symbol's minute bars of the day (the first copy of a minute wins, as the core saw it) and its plan rows, oldest first
struct Seen {
  Bars bars;
  std::vector<J> plans;
  J plan_at(Ts t) const {   // the newest one the core had at t
    J p;
    for(const J &x : plans)
      if(x["time"].get<Ts>() <= t) p = x;
    return p;
  }
};
std::map<std::string, Seen> read_inputs(const std::string &path, const std::set<std::string> &symbols) {
  std::map<std::string, Seen> out;
  std::map<std::string, std::map<Ts, Bar>> bars;
  for(const J &r : read_jsonl(path)) {
    if(field(r, "type") != "minute") continue;
    if(r.contains("bars") && r["bars"].is_array())
      for(const J &b : r["bars"]) {
        if(!b.is_array() || b.size() < 7 || !b[0].is_string() || !symbols.count(b[0].get<std::string>())) continue;
        bool ok = true;
        for(size_t i = 1; i < 7; i++) ok = ok && b[i].is_number();
        if(!ok) continue;
        Bar x{b[1].get<Ts>(), dollars(b[2].get<Px>()), dollars(b[3].get<Px>()), dollars(b[4].get<Px>()), dollars(b[5].get<Px>()), b[6].get<double>()};
        bars[b[0].get<std::string>()].emplace(x.t, x);
      }
    if(r.contains("rows") && r["rows"].is_array())
      for(const J &p : r["rows"])
        if(symbols.count(field(p, "ticker")) && p.contains("time") && p["time"].is_number_integer()) out[field(p, "ticker")].plans.push_back(p);
  }
  for(auto &kv : bars)
    for(auto &b : kv.second) out[kv.first].bars.push_back(b.second);
  return out;
}

Bars five_minute(const Bars &m1, Ts at) {   // only the ones finished at `at`
  Bars out;
  for(const Bar &b : m1) {
    Ts k = b.t - b.t % 300;
    if(k + 300 > at) break;
    if(out.empty() || out.back().t != k) {
      out.push_back(b);
      out.back().t = k;
      continue;
    }
    Bar &x = out.back();
    x.h = std::max(x.h, b.h);
    x.l = std::min(x.l, b.l);
    x.c = b.c;
    x.v += b.v;
  }
  return out;
}
double ema(const std::vector<double> &x, int span) {
  double a = 2.0 / (span + 1), e = x.front();
  for(size_t i = 1; i < x.size(); i++) e = a * x[i] + (1 - a) * e;
  return e;
}

// what the chart showed at `at`: the finished minutes only, so nothing the core could not have known
J technicals(const Bars &all, Ts at, double price) {
  J out = J::object();
  Bars m1;
  for(const Bar &b : all)
    if(b.t + kMin <= at) m1.push_back(b);
  if(m1.empty() || price <= 0) return out;
  // VWAP of the session the time is in (premarket, regular, after hours), as the old OSA's review
  const int m = cal::to_et(at).minute, close = cal::close_minute(cal::to_et(at).date), start = m >= close ? close : m >= 570 ? 570 : 240;
  double pv = 0, vol = 0, hi = 0, lo = std::numeric_limits<double>::max();
  for(const Bar &b : m1) {
    hi = std::max(hi, b.h);
    lo = std::min(lo, b.l);
    if(cal::to_et(b.t).minute < start) continue;
    pv += (b.h + b.l + b.c) / 3 * b.v;
    vol += b.v;
  }
  out["price"] = round_to(price, 4);
  if(vol > 0) out["vwap"] = round_to(pv / vol, 4);
  std::vector<double> c;
  for(const Bar &b : five_minute(m1, at)) c.push_back(b.c);
  if(c.size() >= 9) out["ema9_5m"] = round_to(ema(c, 9), 4);
  if(c.size() >= 20) out["ema20_5m"] = round_to(ema(c, 20), 4);
  if(c.size() >= 15) {
    double up = 0, down = 0;   // Wilder's RSI(14)
    for(size_t i = 1; i < c.size(); i++) {
      double d = c[i] - c[i - 1], u = std::max(d, 0.0), n = std::max(-d, 0.0);
      if(i == 1) up = u, down = n;
      else up += (u - up) / 14, down += (n - down) / 14;
    }
    if(up + down > 0) out["rsi14_5m"] = round_to(100 * up / (up + down), 1);
  }
  if(m1.size() >= 21) {
    double avg = 0;
    for(size_t i = m1.size() - 21; i + 1 < m1.size(); i++) avg += m1[i].v / 20;
    if(avg > 0) out["volume_1m_x"] = round_to(m1.back().v / avg, 2);
  }
  if(hi > 0) out["from_high_pct"] = round_to(move(hi, price), 2);
  if(lo > 0) out["from_low_pct"] = round_to(move(lo, price), 2);
  return out;
}
std::string tech_text(const J &t) {
  std::string s;
  for(auto it = t.begin(); it != t.end(); ++it) s += (s.empty() ? "" : ", ") + it.key() + " " + it.value().dump();
  return s.empty() ? "(no bars)" : s;
}

// candle patterns of the last three finished 5 minute candles. Reversal shapes only: name, and which way it points
J patterns(const Bars &all, Ts at) {
  J out = J::array();
  const Bars b = five_minute(all, at);
  for(size_t i = b.size() > 3 ? b.size() - 3 : 1; i < b.size(); i++) {
    const Bar &p = b[i - 1], &x = b[i];
    const double range = x.h - x.l, body = std::fabs(x.c - x.o), top = x.h - std::max(x.o, x.c), low = std::min(x.o, x.c) - x.l;
    auto add = [&](const char *name, const char *dir) {
      out.push_back(J{{"name", name}, {"direction", dir}, {"time", cal::et_iso(x.t).substr(11, 5)}});
    };
    if(range <= 0) continue;
    if(p.c > p.o && x.c < x.o && x.o >= p.c && x.c <= p.o) add("bearish engulfing", "short");
    if(p.c < p.o && x.c > x.o && x.o <= p.c && x.c >= p.o) add("bullish engulfing", "long");
    if(body > 0 && top >= 2 * body && low <= 0.25 * range && x.h > p.h) add("shooting star", "short");
    if(body > 0 && low >= 2 * body && top <= 0.25 * range && x.l < p.l) add("hammer", "long");
  }
  return out;
}

// the best and worst price after the exit, in percent of the exit price, over 30 and 60 minutes and to the last bar
J after_exit(const Bars &bars, Ts at, double price) {
  J out = J::object();
  if(price <= 0) return out;
  const std::pair<const char *, Ts> spans[] = {{"30m", at + 30 * kMin}, {"60m", at + 60 * kMin}, {"day", std::numeric_limits<Ts>::max()}};
  for(const auto &s : spans) {
    double hi = 0, lo = std::numeric_limits<double>::max();
    for(const Bar &b : bars)
      if(b.t >= at && b.t < s.second) hi = std::max(hi, b.h), lo = std::min(lo, b.l);
    if(hi > 0) out[s.first] = J{{"up", round_to(move(price, hi), 2)}, {"down", round_to(move(price, lo), 2)}};
  }
  return out;
}

struct NewsItem {
  Ts t = 0;
  std::string id, title, publisher, rating;
};
// osa_prod's own news store, from the last session's close on: one pass for every losing symbol of the day
std::map<std::string, std::vector<NewsItem>> read_news(const std::string &data, const cal::Date &day, const std::set<std::string> &symbols, Ts &since) {
  long z = cal::days_from_civil(day) - 1;
  while(!cal::is_trading_day(cal::civil_from_days(z))) z--;
  const cal::Date prior = cal::civil_from_days(z);
  since = cal::from_et(prior, cal::close_minute(prior));
  std::map<std::string, std::map<std::string, NewsItem>> seen;
  for(long d = z; d <= cal::days_from_civil(day) + 1; d++)   // the store's days are UTC days
    for(const J &r : read_jsonl(data + "/news/items/" + cal::iso(cal::civil_from_days(d)) + ".jsonl")) {
      NewsItem n;
      if(!r.is_object() || !cal::parse_time(field(r, "time"), n.t) || n.t < since) continue;
      n.id = field(r, "id");
      n.title = field(r, "title");
      n.publisher = field(r, "publisher");
      n.rating = field(r, "rating");
      for(const char *k : {"symbols", "subjects"})
        if(r.contains(k) && r[k].is_array())
          for(const J &s : r[k])
            if(s.is_string() && symbols.count(s.get<std::string>())) seen[s.get<std::string>()][n.id] = n;   // a story's last copy
    }
  std::map<std::string, std::vector<NewsItem>> out;
  for(auto &kv : seen) {
    std::vector<NewsItem> &v = out[kv.first];
    for(auto &n : kv.second) v.push_back(n.second);
    std::stable_sort(v.begin(), v.end(), [](const NewsItem &a, const NewsItem &b) { return a.t < b.t; });
  }
  return out;
}

struct Loss {
  std::string core;
  TripRow trip;
  std::vector<FillRow> in, out;
  J rec;
};

// rules in the old OSA's order; more than one can be true. cfg: null for a hold core (its sizes are the plan's, not these)
std::vector<std::string> causes(const Loss &x, const CoreConfig *cfg, const std::vector<J> &events) {
  std::vector<std::string> out;
  const J &r = x.rec, &te = r["tech_entry"], &plan = r["plan"], &after = r["after"];
  const bool is_short = x.trip.side == "short";
  const double entry = is_short ? x.trip.avg_sell : x.trip.avg_buy, gone = is_short ? x.trip.avg_buy : x.trip.avg_sell;
  const double cost = entry * static_cast<double>(x.trip.shares), limit = cfg ? cfg->trade.max_position_dollars : 0;
  const double risk = cfg ? cfg->trade.max_risk_per_trade : 0, stop = number(plan, "stop");
  for(const J &e : events)
    if(field(e, "type") == "refused" && field(e, "purpose") != "entry") {
      out.push_back("an exit order was refused");
      break;
    }
  if(limit > 0 && cost > limit * 1.02) out.push_back("oversize (over the core's position limit)");
  const double vwap = number(te, "vwap"), e20 = number(te, "ema20_5m");
  const double sign = is_short ? -1 : 1;
  if((vwap > 0 && sign * move(vwap, entry) > 5) || (e20 > 0 && sign * move(e20, entry) > 8)) out.push_back("chased extended");
  int against = 0, with = 0;
  for(const J &p : r["patterns_entry"]) (field(p, "direction") == (is_short ? "long" : "short") ? against : with)++;
  if(against > with) out.push_back(is_short ? "bullish pattern at entry" : "bearish pattern at entry");
  if(r.value("news_hour_before", false) && r.contains("price_entry_30m") && sign * (r["price_entry_30m"].get<double>() - entry) < 0) out.push_back("news fade");
  const bool stopped = x.trip.exit.find("stop") != std::string::npos || x.trip.exit.compare(0, 8, "Stop hit") == 0;
  if(stopped && stop > 0 && sign * (stop - gone) > stop * 0.01) out.push_back("gap through the stop");
  if(risk > 0 && -x.trip.pnl > risk * 1.1) out.push_back("lost more than the risk per trade");
  if(stopped && after.contains("60m")) {
    const double best = gone * (1 + after["60m"][is_short ? "down" : "up"].get<double>() / 100);
    if(sign * (best - entry) > 0) out.push_back("stop too tight (back over the entry within 60 minutes)");
  }
  if(entry > 0 && entry < 1) out.push_back("under $1: slippage");
  if(x.trip.exit.find("time") != std::string::npos) out.push_back("time stop");
  if(x.trip.exit.find("flatten") != std::string::npos) out.push_back("flatten");
  if(x.trip.exit.find("Sell signal") != std::string::npos) out.push_back("the plan's sell signal");
  if(out.empty()) out.push_back(stopped ? "stop hit (no rule matched)" : "no rule matched");
  return out;
}

std::string joined(const J &a) {
  std::string s;
  for(const J &x : a) s += (s.empty() ? "" : "; ") + x.get<std::string>();
  return s;
}
std::string cell(std::string s) {   // a table cell: no pipe and no line break
  for(char &c : s)
    if(c == '|' || c == '\n' || c == '\r') c = ' ';
  return s;
}

std::string page(const std::string &day, const std::vector<Loss> &all) {
  double net = 0;
  std::map<std::string, int> by_cause;
  std::map<std::string, std::pair<int, double>> by_core;
  for(const Loss &x : all) {
    net += x.trip.pnl;
    for(const J &c : x.rec["likely_cause"]) {
      std::string s = c.get<std::string>();
      by_cause[s.substr(0, s.find(" ("))]++;
    }
    auto &b = by_core[x.core];
    b.first++;
    b.second += x.trip.pnl;
  }
  std::string s = "# Loss review " + day + " (internal: never published)\n\n**" + std::to_string(all.size()) + " losing round trip(s), " + money(net) + "**\n";
  if(all.empty()) return s;
  std::vector<std::pair<int, std::string>> order;
  for(auto &kv : by_cause) order.push_back({-kv.second, kv.first});
  std::sort(order.begin(), order.end());
  s += "\n| Likely cause | Losses |\n|---|---|\n";
  for(auto &c : order) s += "| " + c.second + " | " + std::to_string(-c.first) + " |\n";
  s += "\n| Core | Losses | P&L |\n|---|---|---|\n";
  for(auto &kv : by_core) s += "| " + kv.first + " | " + std::to_string(kv.second.first) + " | " + money(kv.second.second) + " |\n";
  s += "\n| Core | Symbol | Shares | Bought at | Sold at | P&L | Exit | Likely cause |\n|---|---|---|---|---|---|---|---|\n";
  for(const Loss &x : all)
    s += "| " + x.core + " | " + x.trip.symbol + (x.trip.side == "short" ? " (short)" : "") + " | " + std::to_string(x.trip.shares) + " | " + fixed(x.trip.avg_buy, 4) +
         " | " + fixed(x.trip.avg_sell, 4) + " | " + money(x.trip.pnl) + " | " + cell(x.trip.exit) + " | " + cell(joined(x.rec["likely_cause"])) + " |\n";
  for(const Loss &x : all) {
    const J &r = x.rec;
    s += "\n## " + x.trip.symbol + " - " + x.core + " - " + money(x.trip.pnl) + "\n\n- Likely cause: **" + joined(r["likely_cause"]) + "**\n";
    if(r.contains("note")) s += "- Note: " + r["note"].get<std::string>() + "\n";
    const J &p = r["plan"];
    if(!p.empty()) {
      s += "- Plan at the entry:";
      for(const char *k : {"buy", "stop", "t1", "t2"}) s += std::string(k[0] == 'b' ? " " : ", ") + k + " " + (number(p, k) > 0 ? fixed(number(p, k), 4) : "-");
      s += "; score " + fixed(number(p, "score"), 1) + ", rr " + fixed(number(p, "rr"), 2) + ", rvol " + fixed(number(p, "rvol"), 2) + "\n";
    }
    for(const FillRow &f : x.in) s += "- In: " + std::to_string(f.qty) + " at " + fixed(f.price, 4) + ", " + f.time + " (" + f.tag + ")\n";
    for(const FillRow &f : x.out) s += "- Out: " + std::to_string(f.qty) + " at " + fixed(f.price, 4) + ", " + f.time + " (" + f.purpose + ")\n";
    s += "- Chart at the entry: " + tech_text(r["tech_entry"]) + "\n- Chart at the exit: " + tech_text(r["tech_exit"]) + "\n";
    for(const char *k : {"patterns_entry", "patterns_exit"}) {
      std::string t;
      for(const J &q : r[k]) t += (t.empty() ? "" : ", ") + field(q, "name") + " at " + field(q, "time") + " (" + field(q, "direction") + ")";
      s += std::string("- Candles at the ") + (k[9] == 'e' && k[10] == 'n' ? "entry" : "exit") + ": " + (t.empty() ? "-" : t) + "\n";
    }
    std::string a;
    for(auto it = r["after"].begin(); it != r["after"].end(); ++it)
      a += (a.empty() ? "" : "; ") + (it.key() == "day" ? std::string("to the last bar") : it.key()) + " " + pct(it.value()["up"].get<double>()) + " / " +
           pct(it.value()["down"].get<double>());
    s += "- After the exit (highest / lowest): " + (a.empty() ? "(no bars)" : a) + "\n- News: " + (r["news"].empty() ? "none" : "") + "\n";
    for(const J &n : r["news"])
      s += "  - " + field(n, "time") + " [" + field(n, "publisher") + ", " + field(n, "rating") + "] " + field(n, "title") + "\n";
    for(const J &e : r["events"]) s += "- " + field(e, "time") + " " + field(e, "type") + ": " + (field(e, "why").empty() ? field(e, "reason") : field(e, "why")) + "\n";
  }
  return s;
}
}  // namespace

int loss_review(const LossOptions &o, std::ostream &out) {
  cal::Date day;
  if(!cal::parse_date(o.day, day)) {
    out << "not a day: " << o.day << "\n";
    return 1;
  }
  std::vector<Loss> all;
  std::map<std::string, CoreConfig> cfgs;
  std::map<std::string, std::vector<J>> journals;
  std::set<std::string> symbols;
  for(const std::string &c : list_cores(o.data)) {
    const std::string hold_dir = o.data + "/cores/" + c + "/hold";
    const bool hold = fs::exists(hold_dir + "/journal.jsonl");
    const std::string dir = hold ? hold_dir : day_folder(o.data, c, o.day);
    if(!fs::exists(dir + "/journal.jsonl")) continue;
    CoreConfig cfg;
    if(!hold && load_core(o.data, c, cfg)) cfgs[c] = cfg;
    const DayTrades t = read_day_trades(dir, hold);
    std::map<std::string, std::string> ended;   // a hold core: the plan's own words on why it closed, by symbol
    if(J book; hold && read_json(dir + "/book.json", book) && book.contains("closed") && book["closed"].is_array())
      for(const J &b : book["closed"])
        if(field(b, "closed") == o.day) {
          const std::string why = field(b, "reason"), lead = "the model ended the plan: ";
          ended[field(b, "symbol")] = why.compare(0, lead.size(), lead) == 0 ? why.substr(lead.size()) : why;
        }
    for(const TripRow &trip : t.trips) {
      if(trip.open || trip.pnl >= 0 || trip.closed.compare(0, 10, o.day) != 0) continue;
      Loss x;
      x.core = c;
      x.trip = trip;
      if(auto e = ended.find(trip.symbol); e != ended.end() && !e->second.empty()) x.trip.exit = e->second;
      const bool is_short = trip.side == "short", iso_open = trip.opened.size() >= 19 && trip.opened[4] == '-';
      for(const FillRow &f : t.fills) {
        if(f.symbol != trip.symbol || f.time > trip.closed || (iso_open && f.time < trip.opened)) continue;
        if(f.side == (is_short ? "SHORT" : "BUY")) x.in.push_back(f);
        else if(f.side == (is_short ? "COVER" : "SELL")) x.out.push_back(f);
      }
      symbols.insert(trip.symbol);
      all.push_back(std::move(x));
    }
    journals[c] = read_jsonl(dir + "/journal.jsonl");
  }
  std::map<std::string, J> notes;   // the owner's own words on a trade: {"id": ..., "note": ..., "exit_cause": ...}
  const std::string root = o.data + "/reports/losses";
  for(const J &n : read_jsonl(root + "/notes.jsonl")) notes[field(n, "id")] = n;
  Ts since = 0;
  const auto news = symbols.empty() ? std::map<std::string, std::vector<NewsItem>>() : read_news(o.data, day, symbols, since);

  for(auto first = all.begin(); first != all.end();) {   // core by core: a core's inputs file is read once
    auto last = std::find_if(first, all.end(), [&](const Loss &x) { return x.core != first->core; });
    const std::string inputs = day_folder(o.data, first->core, o.day) + "/inputs.jsonl";
    std::set<std::string> mine;
    for(auto it = first; it != last; ++it) mine.insert(it->trip.symbol);
    const std::map<std::string, Seen> seen = read_inputs(inputs, mine);
    const auto cfg = cfgs.find(first->core);
    for(auto it = first; it != last; ++it) {
      Loss &x = *it;
      Ts t_in = 0, t_out = 0;
      cal::parse_time(x.trip.closed, t_out);
      if(!cal::parse_time(x.trip.opened, t_in)) t_in = 0;   // carried in: opened on an earlier day
      const auto found = seen.find(x.trip.symbol);
      const Seen s = found == seen.end() ? Seen() : found->second;
      const bool is_short = x.trip.side == "short";
      const double px_in = x.in.empty() ? (is_short ? x.trip.avg_sell : x.trip.avg_buy) : x.in.front().price;
      const double px_out = x.out.empty() ? (is_short ? x.trip.avg_buy : x.trip.avg_sell) : x.out.back().price;
      const std::string hm = x.trip.opened.size() >= 16 && x.trip.opened[10] == 'T' ? x.trip.opened.substr(11, 2) + x.trip.opened.substr(14, 2) : "carried";
      J plan = J::object();
      const J row = s.plan_at(t_in);
      if(row.is_object()) {
        for(const char *k : {"buy", "stop", "t1", "t2"}) plan[k] = number(row, k) / 10000.0;
        for(const char *k : {"score", "rr", "rvol", "atr14", "change", "entry_state", "entry_style", "catalyst"})
          if(row.contains(k)) plan[k] = row[k];
      }
      x.rec = J{{"schema", "loss_review/1"}, {"id", o.day + "|" + x.core + "|" + x.trip.symbol + "|" + hm}, {"day", o.day}, {"core", x.core},
                {"symbol", x.trip.symbol}, {"side", x.trip.side}, {"opened", x.trip.opened}, {"closed", x.trip.closed}, {"exit", x.trip.exit},
                {"shares", x.trip.shares}, {"avg_buy", x.trip.avg_buy}, {"avg_sell", x.trip.avg_sell}, {"pnl", x.trip.pnl}, {"plan", plan},
                {"tech_entry", t_in ? technicals(s.bars, t_in, px_in) : J::object()}, {"tech_exit", technicals(s.bars, t_out, px_out)},
                {"patterns_entry", t_in ? patterns(s.bars, t_in) : J::array()}, {"patterns_exit", patterns(s.bars, t_out)},
                {"after", after_exit(s.bars, t_out, px_out)}, {"news", J::array()}, {"events", J::array()}};
      for(const Bar &b : s.bars)
        if(t_in && b.t >= t_in + 29 * kMin && b.t <= t_in + 31 * kMin) x.rec["price_entry_30m"] = b.c;
      bool near = false;
      auto nit = news.find(x.trip.symbol);
      if(nit != news.end()) {
        std::vector<const NewsItem *> v;
        for(const NewsItem &n : nit->second)
          if(n.t <= t_out) v.push_back(&n);
        for(size_t i = v.size() > kMaxNews ? v.size() - kMaxNews : 0; i < v.size(); i++) {
          near = near || (v[i]->t <= t_in && v[i]->t >= t_in - 60 * kMin);
          x.rec["news"].push_back(J{{"time", cal::et_iso(v[i]->t)}, {"publisher", v[i]->publisher}, {"rating", v[i]->rating}, {"title", v[i]->title}, {"id", v[i]->id}});
        }
      }
      x.rec["news_hour_before"] = near;
      std::vector<J> events;
      for(const J &e : journals[x.core]) {
        const std::string type = field(e, "type"), time = field(e, "time");
        if(field(e, "symbol") != x.trip.symbol || time > x.trip.closed || (t_in && time < x.trip.opened)) continue;
        if(type == "stop_watch" || type == "refused" || type == "retire") events.push_back(e);
      }
      for(size_t i = events.size() > 20 ? events.size() - 20 : 0; i < events.size(); i++) x.rec["events"].push_back(events[i]);
      J list = J::array();
      auto note = notes.find(x.rec["id"].get<std::string>());
      if(note != notes.end()) {
        if(!field(note->second, "exit_cause").empty()) list.push_back("exit: " + field(note->second, "exit_cause") + " (noted)");
        if(!field(note->second, "note").empty()) x.rec["note"] = field(note->second, "note");
      }
      for(const std::string &c : causes(x, cfg == cfgs.end() ? nullptr : &cfg->second, events)) list.push_back(c);
      x.rec["likely_cause"] = list;
    }
    first = last;
  }
  std::stable_sort(all.begin(), all.end(), [](const Loss &a, const Loss &b) { return a.trip.pnl < b.trip.pnl; });
  std::string lines, why;
  for(const Loss &x : all) lines += x.rec.dump() + "\n";
  const std::string text = page(o.day, all);
  if(!o.write) {
    out << text;
    return 0;
  }
  std::error_code ec;
  fs::create_directories(root, ec);
  if(!atomic_write(root + "/" + o.day + ".jsonl", lines, &why) || !atomic_write(root + "/" + o.day + ".md", text, &why)) {
    out << "cannot write " << root << "/" << o.day << ": " << why << "\n";
    return 1;
  }
  out << all.size() << " losing round trip(s)\nOUTPUT " << fs::absolute(root + "/" + o.day + ".md").string() << "\n";
  return 0;
}

}  // namespace osa::admin
