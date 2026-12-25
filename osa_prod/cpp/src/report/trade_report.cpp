// SPDX-License-Identifier: GPL-3.0-or-later
// trade_report.cpp: see trade_report.h (the old OSA's osa_trade_report over osa_prod's journals)
#include "trade_report.h"

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <iostream>
#include <set>
#include <sstream>

#include "alerts.h"
#include "calendar.h"
#include "cash_flows.h"
#include "json_io.h"
#include "last_prices.h"
#include "session.h"

namespace osa {

namespace {

namespace fs = std::filesystem;
const int LATE_MIN = 10;   // a slot is due for this many minutes after its time

// ---- number formats (the old OSA's) ----
std::string commas(double v, int nd) {
  char b[64];
  snprintf(b, sizeof b, "%.*f", nd, std::fabs(v));
  std::string s = b, frac;
  size_t dot = s.find('.');
  if(dot != std::string::npos) {
    frac = s.substr(dot);
    s = s.substr(0, dot);
  }
  std::string o;
  for(size_t i = 0; i < s.size(); i++) {
    if(i && (s.size() - i) % 3 == 0) o += ',';
    o += s[i];
  }
  return o + frac;
}
std::string money(double v) {
  if(std::fabs(v) < 0.005) return "$0.00";
  return std::string(v < 0 ? "-" : "+") + "$" + commas(v, 2);
}
std::string dollars_s(double v) { return std::string(v < 0 ? "-" : "") + "$" + commas(v, 2); }
std::string price_s(double v) {
  char b[32];
  snprintf(b, sizeof b, v < 1 ? "%.4f" : "%.2f", v);
  return b;
}
std::string pctx(double v) {
  char b[32];
  snprintf(b, sizeof b, "%+.2f%%", v * 100);
  return b;
}
std::string pad(std::string s, size_t n) { return s.size() >= n ? s + " " : s + std::string(n - s.size(), ' '); }

// ---- the schedule ----
std::vector<int> slots_for(int close) {
  std::vector<int> s;
  for(int m = 4 * 60; m <= 8 * 60; m += 60) s.push_back(m);
  for(int m = 8 * 60 + 30; m <= 10 * 60 + 30; m += 15)
    if(m <= close) s.push_back(m);
  for(int m = 11 * 60; m <= close; m += 60) s.push_back(m);
  return s;
}
std::string window_of(int m, int close) {
  if(m < 8 * 60 + 30) return "pre-market hourly";
  if(m <= 10 * 60 + 30) return "opening 15 minutes";
  return m == close ? "the close" : "midday hourly";
}

// ---- the journals ----
struct TradeFill {
  std::string core, mode, where, symbol, side, purpose, time, key;
  std::uint64_t id = 0;
  Qty qty = 0;
  Px price = 0;
  Ts t = 0;
};
struct Close {
  std::string symbol, time, side;   // side: long / short
  double pnl = 0, cost = 0;
};
struct Open {
  Qty qty = 0;
  double cost = 0;   // dollars (long: paid; short: taken in)
  double realized = 0;
  double last = 0;   // the last price known (0: none)
  std::string last_at;
};
struct DaySum {
  int closed = 0, wins = 0;
  double net = 0;
};
struct Book {
  std::string core, mode;
  bool hold = false, any_today = false;
  std::vector<TradeFill> fills_today;
  std::vector<Close> closes_today;
  std::map<std::string, Open> longs, shorts;
  double realized_today = 0;
  int wins = 0, losses = 0;
  double start = 0;                       // the core's starting capital (its settings; with cash_flows.json: the record's, to today)
  CashFlows cash;                         // the deposits record (cores/<core>/etc/cash_flows.json), when there is one
  double open_pnl = 0;                    // of the open positions that have a price
  int no_price = 0;                       // the ones that have none
  std::map<std::string, DaySum> by_day;   // every trading day so far, today included (A424)
};

std::string run_mode_of(const std::string &core_dir) {
  J j;
  if(!read_json(core_dir + "/core.json", j) || !j.is_object()) return "virtual";
  std::string m = j.value("run_mode", "virtual");
  return m.empty() ? "virtual" : m;
}

// one journal's fills, applied to the book; today's are kept for the report, every one goes to `all`
void read_journal(const std::string &path, const std::string &where, const std::string &today, Book &b, std::vector<TradeFill> &all,
                  Ts since, Ts until) {
  for(const J &r : read_jsonl(path)) {
    if(!r.is_object()) continue;
    // A132: the day starts with the positions carried in from the last session (D47, as Session::carry_in: the
    // shares, their cost and the round trip's realized P&L so far), so a sell of them is scored against that cost
    if(r.value("type", "") == "carry_in") {
      std::string sym = r.value("symbol", "");
      Qty q = r.contains("qty") && r["qty"].is_number_integer() ? r["qty"].get<Qty>() : 0;
      Money cost = r.contains("cost") && r["cost"].is_number_integer() ? r["cost"].get<Money>() : 0;
      if(sym.empty() || q <= 0 || cost <= 0) continue;
      Open &o = (r.value("side", "") == "short" ? b.shorts : b.longs)[sym];
      if(o.qty == 0) o.realized = r.contains("realized") && r["realized"].is_number_integer() ? dollars(r["realized"].get<Money>()) : 0;
      o.qty += q;
      o.cost += dollars(cost);
      continue;
    }
    if(r.value("type", "") != "fill") continue;
    TradeFill f;
    f.core = b.core;
    f.mode = b.mode;
    f.where = where;
    f.symbol = r.value("symbol", "");
    f.side = r.value("side", "");
    f.purpose = r.value("purpose", "");
    if(r.contains("exit_via") && r["exit_via"].is_string()) f.purpose = r["exit_via"].get<std::string>();   // A214: quote_stop / quote_target
    f.time = r.value("time", "");
    f.id = r.value("id", std::uint64_t(0));
    f.qty = r.value("qty", Qty(0));
    // A160: the hold journal (HoldBook) writes "price" in dollars (a float) and no "t", only "time" (ET); the day
    // journal writes Px units and "t". Read either, so TAM / FAM fills are reported at their real price and day.
    const J &pj = r.contains("price") ? r["price"] : J();
    if(pj.is_number_float()) f.price = px(pj.get<double>());
    else if(pj.is_number_integer()) f.price = pj.get<Px>();
    if(r.contains("t") && r["t"].is_number_integer()) f.t = r["t"].get<Ts>();
    else if(!cal::parse_time(f.time, f.t)) continue;   // neither: not a fill this report can place in time
    if(f.t > until || f.qty <= 0) continue;   // a dry run with an earlier --now sees the journal as it was then
    f.key = f.core + "|" + where + "|" + std::to_string(f.id) + "|" + std::to_string(f.t) + "|" + f.side + "|" + f.symbol + "|" +
            std::to_string(f.qty) + "|" + std::to_string(f.price);
    double px = dollars(f.price), q = static_cast<double>(f.qty);
    bool is_today = cal::iso(cal::to_et(f.t).date) == today;
    double realized = 0;
    bool closed = false;
    Open *pos = nullptr;
    if(f.side == "BUY") {
      Open &o = b.longs[f.symbol];
      o.qty += f.qty;
      o.cost += q * px;
    } else if(f.side == "SHORT") {
      Open &o = b.shorts[f.symbol];
      o.qty += f.qty;
      o.cost += q * px;
    } else if(f.side == "SELL" || f.side == "COVER") {
      bool sell = f.side == "SELL";
      Open &o = sell ? b.longs[f.symbol] : b.shorts[f.symbol];
      Qty take = std::min(o.qty, f.qty);
      double avg = o.qty > 0 ? o.cost / static_cast<double>(o.qty) : px;
      realized = sell ? static_cast<double>(take) * (px - avg) : static_cast<double>(take) * (avg - px);
      o.cost -= static_cast<double>(take) * avg;
      o.qty -= take;
      o.realized += realized;
      pos = &o;
      closed = take > 0 && o.qty == 0;   // A132: a sell of shares the book does not hold closes nothing
    }
    if(b.hold && f.t <= until) {   // the one journal of every day: each day's closes from it
      DaySum &ds = b.by_day[cal::iso(cal::to_et(f.t).date)];
      ds.net += realized;
      if(closed && pos) ds.closed++, ds.wins += std::llround(pos->realized * 10000.0) > 0;
    }
    if(is_today) {
      b.any_today = true;
      b.fills_today.push_back(f);
      b.realized_today += realized;
      if(closed && pos) {
        Close c;
        c.symbol = f.symbol;
        c.time = f.time;
        c.side = f.side == "SELL" ? "long" : "short";
        c.pnl = pos->realized;
        b.closes_today.push_back(c);
        // A133: the scorecard's rule (report/scorecard.cpp, the runner's summary.json): a win above $0, a loss
        // below, a $0.00 trade neither (in the journal's unit, 1/10000 dollar, so float dust is not a result)
        long long units = std::llround(c.pnl * 10000.0);
        if(units > 0) b.wins++;
        else if(units < 0) b.losses++;
      }
    }
    if(closed && pos) {
      pos->realized = 0;
      pos->cost = 0;
    }
    if(f.t >= since) all.push_back(f);
  }
}

// the last price of each open position and the profit or loss at it (short: the sale's money less the cost to buy back)
void mark_book(Book &b, const std::map<std::string, LastPrice> &px_of) {
  for(auto *book : {&b.longs, &b.shorts})
    for(auto &kv : *book) {
      Open &o = kv.second;
      if(o.qty <= 0) continue;
      auto it = px_of.find(kv.first);
      if(it == px_of.end() || it->second.price <= 0) {
        b.no_price++;
        continue;
      }
      o.last = it->second.price;
      o.last_at = it->second.at;
      double value = o.last * static_cast<double>(o.qty);
      b.open_pnl += book == &b.longs ? value - o.cost : o.cost - value;
    }
}
// a finished day's result: its summary.json, or its journal replayed when the day never finished
DaySum day_result(const std::string &folder, const std::string &day, Ts until) {
  J s;
  DaySum d;
  if(read_json(folder + "/summary.json", s) && s.is_object() && s.contains("realized") && s["realized"].is_number()) {
    auto count = [&](const char *k) { return s.contains(k) && s[k].is_number_integer() ? s[k].get<int>() : 0; };
    d.net = s["realized"].get<double>();
    d.closed = count("round_trips");
    d.wins = count("wins");
    return d;
  }
  Book b;
  std::vector<TradeFill> none;
  read_journal(folder + "/journal.jsonl", day, day, b, none, until, until);
  d.net = b.realized_today;
  d.closed = static_cast<int>(b.closes_today.size());
  d.wins = b.wins;
  return d;
}

std::vector<Book> load_books(const std::string &prod_data, Ts now, int lookback, std::vector<TradeFill> &all) {
  std::vector<Book> out;
  std::string today = cal::iso(cal::to_et(now).date);
  cal::Date t0 = cal::to_et(now).date;
  std::string first = cal::iso(cal::civil_from_days(cal::days_from_civil(t0) - lookback));
  Ts since = now - static_cast<Ts>(lookback + 1) * 86400;
  std::vector<std::string> cores;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(prod_data + "/cores", ec))
    if(e.is_directory(ec)) cores.push_back(e.path().filename().string());
  std::sort(cores.begin(), cores.end());
  for(const auto &name : cores) {
    std::string dir = prod_data + "/cores/" + name;
    Book b;
    b.core = name;
    b.mode = run_mode_of(dir);
    bool any = false;
    J cj;
    if(read_json(dir + "/core.json", cj) && cj.is_object())
      for(const char *k : {"settings", "hold"})
        if(cj.contains(k) && cj[k].is_object() && cj[k].contains("virtual_cash") && cj[k]["virtual_cash"].is_number())
          b.start = cj[k]["virtual_cash"].get<double>();
    // the deposits record: the account is its starting cash plus the flows to today (a deposit is no profit)
    if(read_cash_flows(prod_data, name, b.cash)) b.start = starting_cash_on(b.cash, today, b.start);
    std::vector<std::string> days, before;
    for(const auto &e : fs::directory_iterator(dir, ec)) {
      std::string n = e.path().filename().string();
      cal::Date d;
      if(n.size() == 10 && cal::parse_date(n, d) && n <= today && fs::exists(e.path() / "journal.jsonl")) {
        if(n >= first) days.push_back(n);
        if(n < today) before.push_back(n);
      }
    }
    std::sort(days.begin(), days.end());
    for(const auto &d : days) {
      Book day_book = b;   // each day's journal is its own book: flat, or its carry_in records (A132)
      day_book.longs.clear();
      day_book.shorts.clear();
      read_journal(dir + "/" + d + "/journal.jsonl", d, today, day_book, all, since, now);
      if(d == today) b = day_book;
      any = true;
    }
    // before today's session starts there is no journal of today: the open positions are the ones the last day
    // carried out (its records are the next day's carry_in)
    if(!days.empty() && days.back() != today)
      for(const Carry &c : carried_out(dir + "/" + days.back())) {
        Open &o = (c.side == Dir::Short ? b.shorts : b.longs)[c.symbol];
        o.qty += c.qty;
        o.cost += dollars(c.cost);
        o.realized = dollars(c.realized);
      }
    for(const auto &d : before) b.by_day[d] = day_result(dir + "/" + d, d, now);
    if(!days.empty()) {
      if(b.any_today || days.back() == today) b.by_day[today] = DaySum{static_cast<int>(b.closes_today.size()), b.wins, b.realized_today};
      std::vector<std::string> held;
      for(const auto *book : {&b.longs, &b.shorts})
        for(const auto &kv : *book)
          if(kv.second.qty > 0) held.push_back(kv.first);
      std::map<std::string, LastPrice> px_of = last_bar_prices(dir + "/" + days.back(), held);
      if(days.back() == today && days.size() > 1 && px_of.size() < held.size())   // carried in, no bar yet today
        for(const auto &kv : last_bar_prices(dir + "/" + days[days.size() - 2], held)) {
          LastPrice p = kv.second;
          p.at = days[days.size() - 2].substr(5) + " " + p.at.substr(0, 5);
          px_of.insert({kv.first, p});
        }
      mark_book(b, px_of);
    }
    if(fs::exists(dir + "/hold/journal.jsonl")) {
      b.hold = true;
      read_journal(dir + "/hold/journal.jsonl", "hold", today, b, all, since, now);
      J hb;   // the hold book's own marks: the last close it stepped
      std::map<std::string, LastPrice> px_of;
      if(read_json(dir + "/hold/book.json", hb) && hb.is_object() && hb.contains("marks") && hb["marks"].is_object()) {
        std::string at = hb.contains("last_close") && hb["last_close"].is_string() ? hb["last_close"].get<std::string>() : "";
        for(auto it = hb["marks"].begin(); it != hb["marks"].end(); ++it)
          if(it.value().is_number_integer()) px_of[it.key()] = LastPrice{dollars(it.value().get<Px>()), 0, at.size() == 10 ? at.substr(5) + " close" : ""};
      }
      b.open_pnl = 0, b.no_price = 0;
      mark_book(b, px_of);
      any = true;
    }
    if(any) out.push_back(b);
  }
  return out;
}

// ---- the cursor ----
struct State {
  std::string last_slot, last_kind;
  std::map<std::string, Ts> carried;
  Ts last_sent = 0;
};
State load_state(const std::string &p) {
  State s;
  J d;
  if(!read_json(p, d) || !d.is_object()) return s;
  s.last_slot = d.value("last_slot", "");
  s.last_kind = d.value("last_kind", "");
  s.last_sent = d.value("last_sent", Ts(0));
  if(d.contains("carried") && d["carried"].is_object())
    for(auto it = d["carried"].begin(); it != d["carried"].end(); ++it)
      if(it.value().is_number_integer()) s.carried[it.key()] = it.value().get<Ts>();
  return s;
}
bool save_state(const std::string &p, const State &s) {
  J c = J::object();
  for(const auto &kv : s.carried) c[kv.first] = kv.second;
  J d = {{"schema", "trade_report_state/1"}, {"last_slot", s.last_slot}, {"last_kind", s.last_kind}, {"last_sent", s.last_sent},
         {"carried", c}};
  return atomic_write(p, d.dump(1) + "\n");
}

std::string mode_label(const std::string &m) {
  std::string u = m;
  std::transform(u.begin(), u.end(), u.begin(), ::toupper);
  return u;
}

}  // namespace

TradeDecision decide_trade_report(Ts now) {
  TradeDecision d;
  cal::EtTime e = cal::to_et(now);
  d.trading = cal::is_trading_day(e.date);
  d.close = cal::close_minute(e.date);
  if(!d.trading) return d;
  d.scheduled_period = e.minute >= 4 * 60 && e.minute <= d.close;
  int last = -1;
  for(int s : slots_for(d.close))
    if(s <= e.minute) last = s;
  if(last >= 0 && e.minute - last < LATE_MIN) {
    d.slot = last;
    d.slot_key = cal::iso(e.date) + " " + cal::hhmm(last);
    d.window = window_of(last, d.close);
  }
  return d;
}

int run_trade_report(const TradeReportOptions &o, Sender &sender, std::ostream &out) {
  std::string state_path = o.state_path.empty() ? o.prod_data + "/var/trade_report/state.json" : o.state_path;
  std::error_code ec;
  fs::create_directories(fs::path(state_path).parent_path(), ec);
  int lock = ::open((fs::path(state_path).parent_path() / "run.lock").c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(lock < 0 || ::flock(lock, LOCK_EX | LOCK_NB) != 0) {
    if(lock >= 0) ::close(lock);
    out << "trade report: another run is active\n";
    return 3;
  }
  struct Closer {
    int fd;
    ~Closer() { ::close(fd); }
  } closer{lock};

  cal::EtTime et = cal::to_et(o.now);
  std::string day = cal::iso(et.date), hm = cal::hhmm(et.minute);
  TradeDecision d = decide_trade_report(o.now);
  bool have_state = fs::exists(state_path);
  State st = load_state(state_path);
  std::vector<TradeFill> all;
  std::vector<Book> books = load_books(o.prod_data, o.now, o.lookback_days, all);
  int new_fills = 0;
  for(const auto &f : all)
    if(!st.carried.count(f.key)) new_fills++;

  std::string kind, reason;
  if(d.slot >= 0 && st.last_slot != d.slot_key) {
    kind = "scheduled";
    reason = "scheduled " + cal::hhmm(d.slot) + " (" + d.window + ")";
  } else if(!d.scheduled_period && new_fills > 0) {
    kind = "trade";
    int wd = cal::weekday(et.date);
    std::string part = !d.trading ? (wd == 0 || wd == 6 ? "weekend" : "market holiday")
                                  : (et.minute < 4 * 60 ? "overnight" : (et.minute < d.close + 4 * 60 ? "after hours" : "overnight"));
    reason = std::to_string(new_fills) + " new fill" + (new_fills == 1 ? "" : "s") + " (" + part + ": reported only on a trade)";
  } else if(o.force) {
    kind = "forced";
    reason = "--force";
  }
  std::string why;
  {
    std::ostringstream w;
    w << day << " " << hm << " ET: " << (d.trading ? "trading day, close " + cal::hhmm(d.close) : "no market (weekend or holiday)") << "; ";
    if(!kind.empty()) w << "due: " << reason;
    else if(d.slot >= 0) w << "not due: " << cal::hhmm(d.slot) << " already sent";
    else if(d.scheduled_period) w << "not due: between the scheduled reports";
    else w << "not due: no new fill since the last report";
    why = w.str();
  }
  auto record_all = [&](State &s) {
    for(const auto &f : all) s.carried[f.key] = f.t;
    Ts keep = o.now - static_cast<Ts>(o.lookback_days + 2) * 86400;   // the cursor keeps only what can still be read
    for(auto it = s.carried.begin(); it != s.carried.end();) it = it->second < keep ? s.carried.erase(it) : std::next(it);
  };
  if(!have_state && kind == "trade" && !o.force) {   // first run: the fills so far count as reported, nothing sent
    why += " (first run: the fills so far are recorded as reported, nothing sent)";
    if(o.send && !o.why_only) {
      record_all(st);
      st.last_kind = "seed";
      if(!save_state(state_path, st)) {
        out << "trade report: could not write " << state_path << "\n";
        return 1;
      }
    }
    out << why << "\n";
    return 0;
  }
  if(o.why_only || kind.empty()) {
    out << why << "\n";
    return 0;
  }

  // ---- the push line ----
  std::vector<std::string> parts;
  bool live_named = false;
  double total = 0;
  for(const auto &b : books) {
    if(b.mode == "live") live_named = true;
    size_t open_n = 0;
    for(const auto &kv : b.longs) open_n += kv.second.qty > 0;
    for(const auto &kv : b.shorts) open_n += kv.second.qty > 0;
    if(!b.any_today && open_n == 0) {
      if(b.mode == "live") parts.push_back(b.core + " LIVE no trades");
      continue;
    }
    total += b.realized_today;
    std::ostringstream p;
    p << b.core << " " << mode_label(b.mode) << " " << b.fills_today.size() << " fill" << (b.fills_today.size() == 1 ? "" : "s") << ", "
      << b.closes_today.size() << " closed";
    if(b.wins + b.losses) p << " " << b.wins << "W/" << b.losses << "L";
    p << ", P/L real " << money(b.realized_today) << ", " << open_n << " open";
    if(open_n > static_cast<size_t>(b.no_price)) p << " (" << money(b.open_pnl) << (b.no_price ? ", " + std::to_string(b.no_price) + " without a price" : "") << ")";
    parts.push_back(p.str());
  }
  if(!live_named) parts.push_back("LIVE no trades");
  std::string push = "OSA " + day.substr(5) + " " + hm + (kind == "trade" ? " trade" : "") + ": ";
  for(size_t i = 0; i < parts.size(); i++) push += (i ? " | " : "") + parts[i];

  // ---- the mail ----
  std::ostringstream m;
  m << push << "\n\n";
  m << "OSA trade report, " << day << " " << hm << " ET (" << reason << ")\n";
  m << (d.trading ? "Trading day, regular close " + cal::hhmm(d.close) + (cal::is_early_close(et.date) ? " (early close)" : "") +
                        ", after hours to " + cal::hhmm(d.close + 4 * 60)
                  : std::string("No regular session today (weekend or market holiday)"))
    << "\n";
  m << "Open positions are priced at the last bar their core used (a hold core: its last close).\n";
  for(const auto &b : books) {
    m << "\n== " << b.core << " (" << mode_label(b.mode) << (b.hold ? ", hold" : "") << ") ==\n";
    m << "P/L realized today " << money(b.realized_today) << "; fills today " << b.fills_today.size() << ", closed " << b.closes_today.size()
      << " (" << b.wins << " win, " << b.losses << " loss)\n";
    size_t open_n = 0;
    for(const auto *book : {&b.longs, &b.shorts})
      for(const auto &kv : *book) open_n += kv.second.qty > 0;
    if(open_n)
      m << "P/L of the open positions " << (open_n > static_cast<size_t>(b.no_price) ? money(b.open_pnl) : "unknown")
        << (b.no_price ? " (" + std::to_string(b.no_price) + " without a price)" : "") << "; today's closed plus open "
        << money(b.realized_today + b.open_pnl) << "\n";
    m << "Open positions:\n";
    bool any_open = false;
    for(const auto *book : {&b.longs, &b.shorts})
      for(const auto &kv : *book) {
        if(kv.second.qty <= 0) continue;
        if(!any_open) m << "  " << pad("Ticker", 8) << pad("Side", 6) << pad("Shares", 9) << pad("Avg cost", 10) << pad("Cost", 12) << pad("Last", 10) << pad("P/L", 12) << "Priced at\n";
        any_open = true;
        double avg = kv.second.cost / static_cast<double>(kv.second.qty);
        m << "  " << pad(kv.first, 8) << pad(book == &b.longs ? "long" : "short", 6) << pad(std::to_string(kv.second.qty), 9)
          << pad(price_s(avg), 10) << pad(dollars_s(kv.second.cost), 12);
        if(kv.second.last > 0) {
          double value = kv.second.last * static_cast<double>(kv.second.qty);
          m << pad(price_s(kv.second.last), 10) << pad(money(book == &b.longs ? value - kv.second.cost : kv.second.cost - value), 12) << kv.second.last_at;
        } else m << "-";
        m << "\n";
      }
    if(!any_open) m << "  none\n";
    m << "Closed today:\n";
    if(b.closes_today.empty()) m << "  none\n";
    for(const auto &c : b.closes_today)
      m << "  " << pad(c.time.size() >= 19 ? c.time.substr(11, 8) : c.time, 9) << pad(c.symbol, 8) << pad(c.side, 6) << money(c.pnl) << "\n";
    m << "Fills today:\n";
    if(b.fills_today.empty()) m << "  none\n";
    else {
      m << "  " << pad("Time", 9) << pad("Ticker", 8) << pad("Side", 6) << pad("Shares", 9) << pad("Price", 10) << pad("Value", 12)
        << pad("Purpose", 8) << "New\n";
      for(const auto &f : b.fills_today)
        m << "  " << pad(f.time.size() >= 19 ? f.time.substr(11, 8) : f.time, 9) << pad(f.symbol, 8) << pad(f.side, 6)
          << pad(std::to_string(f.qty), 9) << pad(price_s(dollars(f.price)), 10)
          << pad(dollars_s(dollars(f.price) * static_cast<double>(f.qty)), 12) << pad(f.purpose, 8) << (st.carried.count(f.key) ? "" : "*") << "\n";
    }
  }
  for(const auto &b : books) {
    if(b.by_day.empty()) continue;
    DaySum sum;
    std::vector<std::pair<std::string, double>> run;   // day -> the result up to and with it
    for(const auto &kv : b.by_day) {
      sum.closed += kv.second.closed, sum.wins += kv.second.wins, sum.net += kv.second.net;
      run.push_back({kv.first, sum.net});
    }
    m << "\n== " << b.core << ": the last days ==\n  " << pad("Day", 12) << pad("Closed", 8) << pad("Wins", 6) << pad("Net", 12) << "Since start\n";
    for(size_t i = run.size() > 5 ? run.size() - 5 : 0; i < run.size(); i++) {
      const DaySum &x = b.by_day.at(run[i].first);
      m << "  " << pad(run[i].first, 12) << pad(std::to_string(x.closed), 8) << pad(std::to_string(x.wins), 6) << pad(money(x.net), 12) << money(run[i].second) << "\n";
    }
    m << "  Since " << run.front().first << ": " << sum.closed << " closed, " << sum.wins << " wins, net " << money(sum.net) << "\n";
    if(b.start > 0) {
      m << "  Account: start ";
      if(b.cash.present && !b.cash.flows.empty()) {   // the cash put in, then each deposit or withdrawal with its day
        m << dollars_s(b.cash.starting_cash);
        for(const CashFlow &f : b.cash.flows)
          if(f.day <= day) m << (f.amount < 0 ? ", withdrawn " : ", deposited ") << dollars_s(std::fabs(f.amount)) << " on " << f.day;
        m << " (put in " << dollars_s(b.start) << ")";
      } else {
        m << dollars_s(b.start);
      }
      m << ", closed trades " << money(sum.net) << ", open positions " << money(b.open_pnl) << ", now "
        << dollars_s(b.start + sum.net + b.open_pnl) << "\n";
    }
  }
  if(books.empty()) m << "\nNo core journal in the last " << o.lookback_days << " days.\n";
  if(!live_named) m << "\n== LIVE ==\nNo live core: no live trades (live trading is off unless the owner turns it on)\n";
  m << "\nSchedule (ET, trading days): hourly 04:00-08:00, every 15 minutes 08:30-10:30, hourly 11:00 to the close;"
       " after hours, overnight, weekends and holidays only when there is a new fill (marked * above).\n";
  std::string subject = "OSA trades " + day + " " + hm + " ET" + (kind == "trade" ? " (new trade)" : "") + ": P/L " + money(total);

  if(!o.send) {
    out << "decision: " << why << "\npush: " << push << "\n\nSubject: " << subject << "\n\n" << m.str();
    return 0;
  }
  int rm = sender.mail(subject, m.str());
  int rp = sender.push(push + "\n");
  out << why << "\nsent: " << subject << " (mail rc " << rm << ", push rc " << rp << ")\n";
  if(rm != 0 && rp != 0) {
    int rc = (rm == 2 && rp == 2) ? 2 : 1;
    AlertLog alerts(o.prod_data + "/var/alerts.jsonl");
    alerts.raise("trade_report:not_sent", "warn",
                 std::string("trade report not sent: ") + (rc == 2 ? "no sender configured (etc/notify.json)" : "every sender failed"), o.now);
    return rc;
  }
  if(kind == "scheduled") st.last_slot = d.slot_key;
  record_all(st);
  st.last_sent = o.now;
  st.last_kind = kind;
  if(!save_state(state_path, st)) out << "trade report: could not write " << state_path << "\n";
  return 0;
}

}  // namespace osa
