// SPDX-License-Identifier: GPL-3.0-or-later
#include "market_snapshots.h"

#include <algorithm>
#include <filesystem>
#include <map>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "market_bars.h"
#include "market_gainers.h"
#include "market_yahoo.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market {

namespace {
double jnum(const OJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_number() ? o[k].get<double>() : 0; }
std::string err_of(const news::Response &r) { return r.status ? "HTTP " + std::to_string(r.status) : r.error; }

data::Attempt alpaca_snaps(news::Fetcher &f, const std::string &source, const std::string &feed, const std::string &out_root, OJ &doc,
                           OJ &names_doc) {
  std::map<std::string, std::string> names;
  std::string why;
  if(!tradable_assets(f, out_root + "/var/osa_sip/cache/alpaca_assets.json", names, why)) return {false, source + ": " + why};
  std::vector<std::string> syms;
  names_doc = OJ::object();
  for(auto &kv : names) {
    syms.push_back(kv.first);
    names_doc[kv.first] = kv.second;
  }
  doc = OJ::object();
  for(size_t i = 0; i < syms.size(); i += 1000) {
    std::vector<std::string> part(syms.begin() + static_cast<long>(i), syms.begin() + static_cast<long>(std::min(syms.size(), i + 1000)));
    news::Response resp = f.get(sources::snapshots_request(source, part, source == "alpaca_sip" ? feed : ""));
    if(resp.status != 200) return {false, source + ": snapshots " + err_of(resp)};
    OJ part_doc = OJ::parse(resp.body, nullptr, false);
    if(!part_doc.is_object()) return {false, source + ": snapshots: not an object"};
    for(auto it = part_doc.begin(); it != part_doc.end(); ++it)
      if(it.value().is_object()) doc[it.key()] = it.value();
  }
  if(doc.empty()) return {false, source + ": no snapshots"};
  return {true, ""};
}

data::Attempt yahoo_snaps(news::Fetcher &f, const SnapshotsConfig &c, const std::vector<std::string> &watch, OJ &doc) {
  doc = OJ::object();
  std::string fails;
  for(auto &screen : c.yahoo_screens) {
    news::Response resp = f.get(sources::yahoo_screen_request(screen, c.yahoo_count));
    std::vector<OJ> rows;
    std::string why;
    if(resp.status != 200 || !parse_screen(resp.body, rows, why)) {
      fails += (fails.empty() ? "" : "; ") + screen + ": " + (resp.status != 200 ? err_of(resp) : why);
      if(resp.status == 429 || resp.status == 0) break;   // the gate stops after a refusal: no point asking again
      continue;
    }
    for(auto &q : rows) {
      std::string sym = q.value("symbol", "");
      OJ s = yahoo_snapshot(q);
      if(valid_symbol(sym) && !s.is_null()) doc[sym] = s;
    }
  }
  std::vector<std::string> rest;
  for(auto &s : watch)
    if(valid_symbol(s) && !doc.contains(s) && static_cast<int>(rest.size()) < c.yahoo_quote_max) rest.push_back(s);
  for(size_t i = 0; i < rest.size(); i += 50) {
    std::vector<std::string> part(rest.begin() + static_cast<long>(i), rest.begin() + static_cast<long>(std::min(rest.size(), i + 50)));
    news::Response resp = f.get(sources::yahoo_quote_request(part));
    std::vector<OJ> rows;
    std::string why;
    if(resp.status != 200 || !parse_quotes(resp.body, rows, why)) {
      fails += (fails.empty() ? "" : "; ") + std::string("quote: ") + (resp.status != 200 ? err_of(resp) : why);
      break;
    }
    for(auto &q : rows) {
      std::string sym = q.value("symbol", "");
      OJ s = yahoo_snapshot(q);
      if(valid_symbol(sym) && !s.is_null()) doc[sym] = s;
    }
  }
  if(doc.empty()) return {false, "yfinance: " + (fails.empty() ? std::string("no quotes") : fails)};
  return {true, ""};
}

void prune(const std::string &dir, int keep) {
  std::vector<std::string> files;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() > 5 && n.substr(n.size() - 5) == ".json" && n.find_first_not_of("0123456789") == n.size() - 5) files.push_back(n);
  }
  std::sort(files.begin(), files.end(), [](const std::string &a, const std::string &b) { return std::stoll(a) > std::stoll(b); });
  for(size_t i = static_cast<size_t>(std::max(keep, 1)); i < files.size(); i++) fs::remove(dir + "/" + files[i], ec);
}
}  // namespace

std::string snapshots_service(const std::string &feed) { return "quotes_snapshots_" + feed; }

std::string snapshots_skip(const std::string &feed, Ts now) {
  if(feed == "sip") return scan_phase(now) != "closed" ? "" : "outside the sip session (sip 04:00-20:00 ET)";
  if(cal::overnight_open(now)) return "";
  cal::EtTime e = cal::to_et(now);
  if(e.minute >= cal::OVERNIGHT_END_MIN && e.minute < cal::OVERNIGHT_START_MIN)
    return "no overnight session now (the overnight venue trades 20:00-04:00 ET before a trading day)";
  return "no overnight session: " + cal::iso(cal::overnight_day(now)) +
         " is not a trading day (the overnight venue trades 20:00-04:00 ET only before a trading day)";
}

OJ yahoo_snapshot(const OJ &q) {
  double price = jnum(q, "regularMarketPrice");
  Ts t = static_cast<Ts>(jnum(q, "regularMarketTime"));
  if(price <= 0 || t <= 0) return nullptr;
  double last = price;
  Ts last_t = t;
  for(auto pt : {std::make_pair("preMarketPrice", "preMarketTime"), std::make_pair("postMarketPrice", "postMarketTime")}) {
    double p = jnum(q, pt.first);
    Ts pt_t = static_cast<Ts>(jnum(q, pt.second));
    if(p > 0 && pt_t > last_t) {
      last = p;
      last_t = pt_t;
    }
  }
  // the daily bar's time: its day's ET midnight in UTC, as Alpaca stamps it
  Ts day0 = cal::from_et(cal::civil_from_days(et_day(t)), 0);
  OJ s = OJ::object();
  s["latestTrade"] = OJ{{"p", last}, {"t", iso_utc(last_t)}};
  s["dailyBar"] = OJ{{"t", iso_utc(day0)}, {"c", price}, {"v", jnum(q, "regularMarketVolume")}};
  double prev = jnum(q, "regularMarketPreviousClose");
  if(prev > 0) s["prevDailyBar"] = OJ{{"c", prev}};
  return s;
}

SnapshotsReport snapshots_cycle(data::ProviderChain &chain, news::Fetcher &f, const SnapshotsConfig &cfg, const std::string &out_root,
                                const std::string &feed, const std::vector<std::string> &watch, Ts now) {
  SnapshotsReport rep;
  OJ doc, names;
  rep.cycle = chain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    doc = nullptr;
    names = nullptr;
    if(p.name == "alpaca_sip") return alpaca_snaps(f, p.name, feed, out_root, doc, names);
    if(feed == "boats") return {false, p.name + ": no overnight venue snapshots (feed boats is alpaca_sip only)"};
    if(p.name == "alpaca_iex") return alpaca_snaps(f, p.name, feed, out_root, doc, names);
    if(p.name == "yfinance") return yahoo_snaps(f, cfg, watch, doc);
    return {false, p.name + ": no snapshots from this provider"};
  });
  if(!rep.cycle.ok || !doc.is_object()) return rep;
  rep.symbols = doc.size();
  doc["_source"] = rep.cycle.provider;
  std::string dir = out_root + "/market/snapshots/" + feed;
  std::string path = dir + "/" + std::to_string(now) + ".json";
  if(atomic_write(path, doc.dump() + "\n")) rep.file = path;
  if(names.is_object() && !names.empty()) atomic_write(out_root + "/market/snapshots/assets.json", names.dump() + "\n");
  prune(dir, cfg.keep);
  return rep;
}

}  // namespace osa::market
