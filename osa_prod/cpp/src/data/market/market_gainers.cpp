// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_gainers.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <map>
#include <regex>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "market_yahoo.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market {

namespace {
struct Asset {
  std::string symbol, name, exchange;
};
struct Move {
  double change;
  std::string sym;
  double last, ref;
  bool has_spread;
  double spread;
};

double jnum(const OJ &o, const char *k) {
  if(!o.is_object() || !o.contains(k) || !o[k].is_number()) return 0;
  return o[k].get<double>();
}
std::string jstr(const OJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
double pyround(double x, int n) {
  char b[64];
  std::snprintf(b, sizeof b, "%.*f", n, x);
  return std::strtod(b, nullptr);
}
std::string err_of(const news::Response &r) { return r.status ? "HTTP " + std::to_string(r.status) : r.error; }

// the asset list: the cache when younger than 20 h, else the trading API (filtered as the old OSA filters it)
bool assets(news::Fetcher &f, const std::string &cache, std::vector<Asset> &out, std::string &why) {
  std::error_code ec;
  auto mt = fs::last_write_time(cache, ec);
  if(!ec && std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - mt).count() < 20 * 3600) {
    J doc;
    if(read_json(cache, doc) && doc.is_array()) {
      for(auto &a : doc)
        if(a.is_object()) out.push_back({a.value("symbol", ""), a.value("name", ""), a.contains("exchange") && a["exchange"].is_string() ? a["exchange"].get<std::string>() : ""});
      if(!out.empty()) return true;
    }
  }
  news::Response resp = f.get(sources::assets_request());
  if(resp.status != 200) {
    why = "assets: " + err_of(resp);
    return false;
  }
  OJ doc = OJ::parse(resp.body, nullptr, false);
  if(!doc.is_array()) {
    why = "assets: not a list";
    return false;
  }
  static const std::regex sym_re("^[A-Z]{1,5}$"), skip("\\b(warrants?|rights?|units?)\\b", std::regex::icase);
  static const std::set<std::string> ex = {"NASDAQ", "NYSE", "AMEX", "ARCA", "BATS"};
  OJ keep = OJ::array();
  for(auto &a : doc) {
    if(!a.is_object()) continue;
    std::string sym = jstr(a, "symbol"), name = jstr(a, "name"), exch = jstr(a, "exchange");
    if(!(a.contains("tradable") && a["tradable"].is_boolean() && a["tradable"].get<bool>()) || !ex.count(exch) || !std::regex_match(sym, sym_re) ||
       std::regex_search(name, skip))
      continue;
    out.push_back({sym, name, exch});
    OJ row{{"symbol", sym}, {"name", name}, {"exchange", exch}};
    for(const char *k : {"shortable", "easy_to_borrow"})   // can its shares be borrowed (A470, market_table.h)
      if(a.contains(k) && a[k].is_boolean()) row[k] = a[k];
    keep.push_back(row);
  }
  atomic_write(cache, keep.dump());
  return true;
}

std::vector<Move> movers(const OJ &snaps, const std::string &today, const std::string &phase, const GainersConfig &c, bool down) {
  std::vector<Move> out;
  OJ empty = OJ::object();
  for(auto it = snaps.begin(); it != snaps.end(); ++it) {
    const OJ &s = it.value();
    if(!s.is_object()) continue;
    auto obj = [&](const char *k) -> const OJ & { return s.contains(k) && s[k].is_object() ? s[k] : empty; };
    const OJ &trade = obj("latestTrade"), &daily = obj("dailyBar"), &prev = obj("prevDailyBar"), &quote = obj("latestQuote");
    double last = jnum(trade, "p");
    std::string tt = jstr(trade, "t");
    Ts tts = 0;
    if(!(last > 0) || last < c.min_price || tt.empty() || !cal::parse_time(tt.substr(0, 19) + "Z", tts) || day_iso(et_day(tts)) != today) continue;
    std::string dt = jstr(daily, "t").substr(0, 10);
    bool daily_today = dt == today;
    const OJ &ref_bar = phase == "post" ? (daily_today ? daily : empty) : (daily_today ? prev : daily);
    double ref = jnum(ref_bar, "c");
    cal::Date rd, td;
    if(ref <= 0 || !cal::parse_date(jstr(ref_bar, "t").substr(0, 10), rd) || !cal::parse_date(today, td) ||
       cal::days_from_civil(td) - cal::days_from_civil(rd) > 7)
      continue;
    double change = last / ref - 1;
    if(down ? (change > -c.min_change) : (change < c.min_change)) continue;
    double ask = jnum(quote, "ap"), bid = jnum(quote, "bp");
    bool hs = ask > 0 && bid > 0 && ask >= bid;
    double spread = hs ? (ask - bid) / ((ask + bid) / 2) * 100 : 0;
    if(c.max_spread_pct > 0 && (!hs || spread > c.max_spread_pct)) continue;
    out.push_back({change, it.key(), last, ref, hs, spread});
  }
  std::sort(out.begin(), out.end(), [&](const Move &a, const Move &b) {
    double x = down ? a.change : -a.change, y = down ? b.change : -b.change;
    if(x != y) return x < y;
    return a.sym < b.sym;
  });
  int keep = std::max(c.top, c.pool);   // A278: the pool, cut to the top after the dollar volume
  if(static_cast<int>(out.size()) > keep) out.resize(static_cast<size_t>(keep));
  return out;
}

data::Attempt alpaca_scan(news::Fetcher &f, const std::string &source, const GainersConfig &c, const std::string &out_root, Ts now,
                          const std::string &phase, OJ &scan) {
  std::vector<Asset> listed;
  std::string why;
  if(!assets(f, out_root + "/var/osa_sip/cache/alpaca_assets.json", listed, why)) return {false, source + ": " + why};
  std::map<std::string, Asset> names;
  for(auto &a : listed) names[a.symbol] = a;
  std::vector<std::string> syms;
  for(auto &kv : names) syms.push_back(kv.first);
  OJ snaps = OJ::object();
  for(size_t i = 0; i < syms.size(); i += 1000) {
    std::vector<std::string> part(syms.begin() + static_cast<long>(i), syms.begin() + static_cast<long>(std::min(syms.size(), i + 1000)));
    news::Response resp = f.get(sources::snapshots_request(source, part));
    if(resp.status != 200) return {false, source + ": snapshots " + err_of(resp)};
    OJ doc = OJ::parse(resp.body, nullptr, false);
    if(!doc.is_object()) return {false, source + ": snapshots: not an object"};
    for(auto it = doc.begin(); it != doc.end(); ++it) snaps[it.key()] = it.value();
  }
  std::string today = day_iso(today_et(now));
  auto ranked = movers(snaps, today, phase, c, false);
  std::vector<Move> lose;
  if(c.losers) lose = movers(snaps, today, phase, c, true);
  // the session's 1 minute bars of the movers (their dollar volume)
  std::map<std::string, std::vector<OJ>> bars;
  std::vector<std::string> want;
  std::set<std::string> seenset;
  for(auto *v : {&ranked, &lose})
    for(auto &m : *v)
      if(seenset.insert(m.sym).second) want.push_back(m.sym);
  int start_min = phase == "regular" ? 570 : phase == "post" ? cal::close_minute(cal::civil_from_days(today_et(now))) : 240;
  Ts start = cal::from_et(cal::civil_from_days(today_et(now)), start_min);
  for(size_t i = 0; i < want.size(); i += 100) {
    std::vector<std::string> part(want.begin() + static_cast<long>(i), want.begin() + static_cast<long>(std::min(want.size(), i + 100)));
    std::string token;
    for(int page = 0; page < 200; page++) {
      news::Response resp = f.get(sources::bars_request(source, part, "1Min", start, 0, "raw", token));
      if(resp.status != 200) return {false, source + ": bars " + err_of(resp)};
      std::string next;
      if(!parse_bars_page(resp.body, bars, next, why)) return {false, source + ": bars: " + why};
      token = next;
      if(token.empty()) break;
    }
  }
  auto volumes = [&](const std::string &sym, double &vol, double &dollars) {
    vol = 0;
    dollars = 0;
    for(auto &b : bars[sym]) {
      double v = jnum(b, "v"), px = jnum(b, "vw");
      if(!px) px = jnum(b, "c");
      vol += v;
      dollars += v * px;
    }
  };
  // A278: with a pool, the movers at the pool's price and dollar volume first (each side in its order), then the top
  if(c.pool > c.top)
    for(auto *v : {&ranked, &lose}) {
      std::stable_partition(v->begin(), v->end(), [&](const Move &m) {
        double vol, dollars;
        volumes(m.sym, vol, dollars);
        return m.last > 0 && m.last >= c.pool_min_price && dollars >= c.pool_min_dollar_volume;
      });
      if(static_cast<int>(v->size()) > c.top) v->resize(static_cast<size_t>(c.top));
    }
  OJ seen = OJ::array(), losers = OJ::array(), barsj = OJ::object();
  for(auto &kv : bars) barsj[kv.first] = kv.second;
  std::string src_name = source == "alpaca_iex" ? "Alpaca IEX gainers" : "Alpaca SIP gainers";
  for(auto &m : ranked) {
    double vol, dollars;
    volumes(m.sym, vol, dollars);
    const Asset &a = names[m.sym];
    OJ r = OJ::object();
    r["Ticker"] = m.sym;
    r["Company"] = a.name;
    r["Price"] = pyround(m.last, 4);
    r["Change"] = pyround(m.change, 4);
    r["Dollar_Volume"] = static_cast<long long>(std::nearbyint(dollars));
    r["Spread_Pct"] = m.has_spread ? OJ(pyround(m.spread, 2)) : OJ(nullptr);
    r["Exchange"] = a.exchange.empty() ? OJ(nullptr) : OJ(a.exchange);
    r["Passed"] = dollars >= c.min_dollar_volume;
    r["Volume"] = vol;
    r["Reference_Close"] = m.ref;
    r["Source"] = src_name;
    seen.push_back(r);
  }
  int rank = 1;
  for(auto &m : lose) {
    double vol, dollars;
    volumes(m.sym, vol, dollars);
    const Asset &a = names[m.sym];
    OJ r = OJ::object();
    r["Rank"] = rank++;
    r["Ticker"] = m.sym;
    r["Company"] = a.name;
    r["Price"] = pyround(m.last, 4);
    r["Change"] = pyround(m.change, 4);
    r["Reference_Close"] = m.ref;
    r["Volume"] = vol;
    r["Dollar_Volume"] = static_cast<long long>(std::nearbyint(dollars));
    r["Spread_Pct"] = m.has_spread ? OJ(pyround(m.spread, 2)) : OJ(nullptr);
    r["Exchange"] = a.exchange.empty() ? OJ(nullptr) : OJ(a.exchange);
    r["Passed"] = dollars >= c.min_dollar_volume;
    losers.push_back(r);
  }
  scan = OJ::object();
  scan["scanned"] = snaps.size();
  scan["seen"] = seen;
  scan["losers"] = losers;
  scan["bars"] = barsj;
  scan["error"] = "";
  return {true, ""};
}

data::Attempt yahoo_scan(news::Fetcher &f, const GainersConfig &c, OJ &scan) {
  OJ seen = OJ::array(), losers = OJ::array();
  size_t scanned = 0;
  for(const char *screen : {"day_gainers", "day_losers"}) {
    bool down = std::string(screen) == "day_losers";
    if(down && !c.losers) continue;
    news::Response resp = f.get(sources::yahoo_screen_request(screen, 100));
    std::vector<OJ> quotes;
    std::string why;
    if(resp.status != 200 || !parse_screen(resp.body, quotes, why))
      return {false, std::string("yfinance ") + screen + ": " + (resp.status != 200 ? err_of(resp) : why)};
    scanned += quotes.size();
    std::vector<OJ> rows;
    // ranked by move (the biggest first; the losers the most down first), as the Alpaca scan ranks
    std::stable_sort(quotes.begin(), quotes.end(), [&](const OJ &a, const OJ &b) {
      double x = jnum(a, "regularMarketChangePercent"), y = jnum(b, "regularMarketChangePercent");
      return down ? x < y : x > y;
    });
    for(auto &q : quotes) {
      std::string sym = jstr(q, "symbol");
      double price = jnum(q, "regularMarketPrice"), ch = jnum(q, "regularMarketChangePercent") / 100, prev = jnum(q, "regularMarketPreviousClose");
      double vol = jnum(q, "regularMarketVolume");
      if(!valid_symbol(sym) || !(price > 0) || price < c.min_price || (down ? ch > -c.min_change : ch < c.min_change)) continue;
      double dollars = price * vol;
      OJ r = OJ::object();
      if(down) r["Rank"] = static_cast<int>(rows.size()) + 1;
      r["Ticker"] = sym;
      std::string co = jstr(q, "longName");
      r["Company"] = co.empty() ? jstr(q, "shortName") : co;
      r["Price"] = pyround(price, 4);
      r["Change"] = pyround(ch, 4);
      if(down) r["Reference_Close"] = prev;
      r["Dollar_Volume"] = static_cast<long long>(std::nearbyint(dollars));
      r["Spread_Pct"] = nullptr;
      r["Exchange"] = jstr(q, "fullExchangeName").empty() ? OJ(nullptr) : OJ(jstr(q, "fullExchangeName"));
      r["Passed"] = dollars >= c.min_dollar_volume;
      if(!down) {
        r["Volume"] = vol;
        r["Reference_Close"] = prev;
        r["Source"] = "Yahoo day_gainers";
      } else {
        r["Volume"] = vol;
      }
      rows.push_back(r);
      if(static_cast<int>(rows.size()) >= c.top) break;
    }
    for(auto &r : rows) (down ? losers : seen).push_back(r);
  }
  scan = OJ::object();
  scan["scanned"] = scanned;
  scan["seen"] = seen;
  scan["losers"] = losers;
  scan["bars"] = OJ::object();
  scan["error"] = "";
  return {true, ""};
}
}  // namespace

bool tradable_assets(news::Fetcher &f, const std::string &cache, std::map<std::string, std::string> &names, std::string &why) {
  std::vector<Asset> listed;
  if(!assets(f, cache, listed, why)) return false;
  for(auto &a : listed) names[a.symbol] = a.name;
  return true;
}

std::string scan_phase(Ts now) {   // A276 (H11): the regular session ends at the calendar's close (13:00 on 12/24)
  cal::EtTime e = cal::to_et(now);
  int m = e.minute, close = cal::close_minute(e.date);
  if(m >= 240 && m < 570) return "pre";
  if(m >= 570 && m < close) return "regular";
  if(m >= close && m < cal::session_end_minute(e.date, cal::Session::Post)) return "post";   // 17:00 on an early close day
  return "closed";
}

GainersReport gainers_cycle(data::ProviderChain &chain, news::Fetcher &f, const GainersConfig &cfg, const std::string &out_root, Ts now) {
  GainersReport rep;
  std::string phase = scan_phase(now);
  rep.cycle = chain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    rep.scan = nullptr;
    if(p.name == "alpaca_sip" || p.name == "alpaca_iex") return alpaca_scan(f, p.name, cfg, out_root, now, phase, rep.scan);
    if(p.name == "yfinance") return yahoo_scan(f, cfg, rep.scan);
    return {false, p.name + ": no gainers scan for this provider"};
  });
  if(rep.cycle.ok && rep.scan.is_object()) {
    rep.scan["source"] = rep.cycle.provider;
    std::string path = out_root + "/var/osa_sip/scan/alpaca_scan.json";
    if(atomic_write(path, rep.scan.dump() + "\n")) rep.file = path;
  }
  return rep;
}

}  // namespace osa::market
