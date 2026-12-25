// SPDX-License-Identifier: GPL-3.0-or-later
#include "manual_check.h"

#include "calendar.h"
#include "json_io.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <map>

namespace osagui {
namespace {

namespace fs = std::filesystem;
namespace cal = osa::cal;

// the last `span` bytes of a file from the first whole line, without a last line still being written
std::string tail(const fs::path &path, long long span) {
  std::ifstream in(path, std::ios::binary);
  if(!in) return "";
  in.seekg(0, std::ios::end);
  long long size = static_cast<long long>(in.tellg()), from = size > span ? size - span : 0;
  std::string s(static_cast<size_t>(size - from), '\0');
  in.seekg(from);
  in.read(&s[0], static_cast<std::streamsize>(s.size()));
  size_t end = s.rfind('\n');
  s.resize(end == std::string::npos ? 0 : end + 1);
  if(from > 0) s.erase(0, s.find('\n') + 1);
  return s;
}

// fn(line) from the newest line back, until it returns true
template <class F> void newest_first(const std::string &text, F fn) {
  size_t end = text.size();
  while(end > 0) {
    size_t nl = end >= 2 ? text.rfind('\n', end - 2) : std::string::npos;
    size_t begin = nl == std::string::npos ? 0 : nl + 1;
    if(fn(text.substr(begin, end - 1 - begin))) return;
    end = begin;
  }
}

std::string pct(double x) {
  char b[32];
  std::snprintf(b, sizeof b, "%.0f%%", x);
  return b;
}

}  // namespace

LivePrice live_price(const std::string &data, const std::string &osa_data, const std::string &core, const std::string &symbol, Ts now) {
  LivePrice out;
  if(symbol.empty()) return out;
  const std::string day = today_et(now);
  auto take = [&](double p, Ts t, const char *source) {
    if(p > 0 && std::isfinite(p) && t > out.t && t <= now + 60) out = LivePrice{p, t, source};
  };
  std::map<std::string, LastPrice> own = last_prices(data, core, day, {symbol});
  if(own.count(symbol)) take(own[symbol].price, own[symbol].t + 60, "the core's last bar");
  if(osa_data.empty()) return out;
  const std::string key = "\"s\": \"" + symbol + "\"";
  newest_first(tail(fs::path(osa_data) / "market" / "feed" / day / "bars.jsonl", 1 << 20), [&](const std::string &line) {
    if(line.find(key) == std::string::npos || line.find("\"k\": \"m\"") == std::string::npos) return false;
    J j = J::parse(line, nullptr, false);
    if(!j.is_object() || !j.contains("c") || !j["c"].is_number() || !j.contains("ts") || !j["ts"].is_number()) return false;
    // the bar is 5 minutes long and still growing until then: its price is as old as now at most
    take(j["c"].get<double>(), std::min<Ts>(static_cast<Ts>(j["ts"].get<double>()) + 300, now), "price feed");
    return true;
  });
  newest_first(tail(fs::path(osa_data) / "screeners" / "sip" / "quotes" / (day + ".csv"), 1 << 18), [&](const std::string &line) {
    size_t a = line.find(','), b = a == std::string::npos ? a : line.find(',', a + 1);
    if(b == std::string::npos || line.compare(a + 1, b - a - 1, symbol) != 0) return false;
    int h, m, s;
    cal::Date d;
    if(a < 19 || !cal::parse_date(line.substr(0, 10), d) || std::sscanf(line.c_str() + 11, "%d:%d:%d", &h, &m, &s) != 3) return false;
    take(std::atof(line.c_str() + b + 1), cal::from_et(d, h * 60 + m, s), "quotes");
    return true;
  });
  return out;
}

std::string stock_halted(const std::string &data, const std::string &symbol, Ts now) {
  std::string why;
  const std::string day = today_et(now);
  Ts newest = 0;
  std::ifstream f(fs::path(data) / "news" / "items" / (day + ".jsonl"));
  std::string line;
  while(!symbol.empty() && f && std::getline(f, line)) {
    if(line.find("\"kind\":\"halt\"") == std::string::npos || line.find("\"" + symbol + "\"") == std::string::npos) continue;
    J i = J::parse(line, nullptr, false);
    int y, mo, d, h, m, s;
    if(!i.is_object() || !i.contains("time") || !i["time"].is_string() ||
       std::sscanf(i["time"].get_ref<const std::string &>().c_str(), "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &m, &s) != 6)
      continue;
    Ts t = static_cast<Ts>(cal::days_from_civil(cal::Date{y, mo, d})) * 86400 + h * 3600 + m * 60 + s;
    if(t > now || t < newest) continue;
    newest = t;
    std::string resumed, reason;
    if(i.contains("extra") && i["extra"].is_object()) {
      const J &x = i["extra"];
      if(x.contains("resumed") && x["resumed"].is_string()) resumed = x["resumed"].get<std::string>();
      if(x.contains("reason") && x["reason"].is_string()) reason = x["reason"].get<std::string>();
    }
    why = symbol + " is halted since " + cal::et_iso(t).substr(11, 5) + " ET" + (reason.empty() ? "" : " (" + reason + ")");
    if(std::sscanf(resumed.c_str(), "%d/%d/%d %d:%d:%d", &mo, &d, &y, &h, &m, &s) == 6) {
      Ts back = cal::from_et(cal::Date{y, mo, d}, h * 60 + m, s);
      why = back <= now ? "" : why + ", trading resumes at " + cal::et_iso(back).substr(11, 5);
    }
  }
  return why;
}

std::vector<std::string> ticket_notes(const std::string &data, const ManualOrder &o, const LivePrice &live, Ts now) {
  std::vector<std::string> out;
  const bool buy = o.action == "buy", sell = o.action == "sell", is_short = o.action == "short";
  ManagerView mgr = read_manager(data, now);
  if(!mgr.running) out.push_back("the manager is not running: the request waits until it does");
  if((buy || is_short) && read_halt(data).on) out.push_back("HALT is on: no core opens a new position until it is lifted");
  if(o.action == "pause" || o.action == "block" || o.action == "size")
    out.push_back("it holds new entries only: positions keep their exits, working entries stay (cancel them if you want them gone)");
  if(!buy && !sell && !is_short) return out;
  CoreCard card = read_core_card(data, o.core, "", mgr);
  std::string halted = stock_halted(data, o.symbol, now);
  if(!halted.empty()) out.push_back(halted + ": nothing fills until it trades again");
  if(live.price <= 0) out.push_back("no price for " + o.symbol + " today: the limit cannot be checked");
  else {
    long long age = static_cast<long long>((now - live.t) / 60);
    if(age >= 10) out.push_back("the last price " + num(live.price, 2) + " is " + std::to_string(age) + " minutes old");
    if(o.limit > 0) {   // the old OSA manual.h limit_warnings
      double off = (o.limit / live.price - 1.0) * 100.0;
      if(std::fabs(off) > 20) out.push_back("the limit " + num(o.limit, 2) + " is " + pct(std::fabs(off)) + " from the last price " + num(live.price, 2));
      if(buy && !card.hold && off > 5) out.push_back("the buy limit is more than 5% over the last price: it fills at once, at the market");
      if((sell || is_short) && !card.hold && off < -5) out.push_back("the " + std::string(is_short ? "short sale" : "sell") + " limit is more than 5% under the last price: it fills at once, at the market");
    }
    if(buy && o.stop > 0 && o.stop >= live.price) out.push_back("the stop " + num(o.stop, 2) + " is not under the last price " + num(live.price, 2));
    if(is_short && o.stop > 0 && o.stop <= live.price) out.push_back("the stop " + num(o.stop, 2) + " is not over the last price " + num(live.price, 2));
  }
  cal::EtTime et = cal::to_et(now);
  bool regular = cal::is_trading_day(et.date) && et.minute >= 570 && et.minute < cal::close_minute(et.date);
  if(card.hold) out.push_back(regular ? "a TAM or FAM core trades on the next finished 5-minute bar"
                                : "the market is closed: a TAM or FAM core trades it at the next session");
  else if(!regular) out.push_back("the regular session is closed: few shares trade now, so a fill can be far from the last price or not come");
  long long held = 0, held_short = 0;
  for(const PositionRow &p : card.positions)
    if(p.symbol == o.symbol && p.state != "waiting") (p.is_short ? held_short : held) += p.shares;
  const long long out_of = held > 0 ? held : held_short;   // a sell of a short position covers it
  if(sell && out_of == 0) out.push_back("the core holds no " + o.symbol);
  else if(sell && o.shares > out_of) out.push_back("it holds only " + std::to_string(out_of) + " " + o.symbol);
  if(is_short && held > 0) out.push_back("the core holds " + std::to_string(held) + " " + o.symbol + " long: a short sale is refused until they are sold");
  if(is_short) out.push_back("a short loses without a limit when the price rises: only its stop bounds it, and a jump goes past the stop");
  if(buy) {
    double at = o.limit > 0 ? o.limit : live.price, cost = o.dollars > 0 ? o.dollars : at * static_cast<double>(o.shares);
    if(card.has_day && cost > card.cash) out.push_back("it costs " + money(cost) + " and the core has " + money(card.cash) + " in cash");
    if(o.stop <= 0) out.push_back("no stop: nothing sells these shares if the trade goes against you");
  }
  return out;
}

}  // namespace osagui
