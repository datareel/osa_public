// SPDX-License-Identifier: GPL-3.0-or-later
// night_provider.cpp: the overnight list's live reads from osa_prod's own files (night_provider.h, A154).
#include "night_provider.h"

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <memory>
#include <set>

#include "json_io.h"
#include "news_hot.h"
#include "news_hot_list.h"
#include "provider_chain.h"
#include "sip_analyze.h"
#include "sip_daytrade.h"

namespace osa::lists::night {

namespace fs = std::filesystem;

namespace {

// the newest day folder (YYYY-MM-DD) under dir at or before day; "" when none
std::string newest_day_dir(const std::string &dir, const std::string &day) {
  std::string best;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    cal::Date d;
    if(n.size() != 10 || !cal::parse_date(n, d) || !e.is_directory(ec)) continue;
    if(n <= day && n > best) best = n;
  }
  return best.empty() ? "" : dir + "/" + best;
}

J read_doc(const std::string &path) {
  std::string text;
  if(!read_text(path, text)) return J();
  J j = J::parse(text, nullptr, false);
  return j.is_discarded() ? J() : j;
}

double num_of(const J &o, const char *k) {
  auto it = o.find(k);
  return it != o.end() && it->is_number() ? it->get<double>() : 0.0;
}

// the daily read of one stock, analyzed once per run
struct Daily {
  bool done = false;
  J row;   // sip::model::analyze's row as plain json ({} without bars)
};

}  // namespace

bool provider_planner(const std::string &prod_data, const std::string &out_root, Ts now, NightPlanner &out, std::string &why) {
  out = NightPlanner();
  data::FeedsOwner o = data::read_feeds_owner(prod_data);
  if(!o.osa()) {   // one poller per provider: the guard before anything else (D24)
    why = std::string(data::kFeedsHeld) + (o.error.empty() ? "" : "; " + o.error);
    return false;
  }
  auto snaps = std::make_shared<std::map<std::string, news::hot::Snap>>();
  news::hot::FileMarket m("", out_root + "/market/snapshots", "");
  m.max_age_sec = SNAPSHOT_MAX_AGE_SEC;
  std::string swhy;
  if(!m.snapshots("boats", now, *snaps, swhy)) {
    why = "no overnight view: " + swhy;
    return false;
  }
  const Ts evening_start = cal::from_et(cal::civil_from_days(evening_of(now)), cal::OVERNIGHT_START_MIN);
  const std::string sday = cal::iso(cal::civil_from_days(session_day(now)));
  const std::string mtf = newest_day_dir(out_root + "/var/osa_sip/cache/mtf", sday);
  const std::string htf = newest_day_dir(out_root + "/var/osa_sip/cache/htf", cal::iso(cal::to_et(now).date));
  auto dailies = std::make_shared<std::map<std::string, Daily>>();

  out.view = [snaps, evening_start](const std::vector<std::string> &tickers) {
    View v;
    for(auto &t : tickers) {
      auto it = snaps->find(t);
      v.supported[t] = it != snaps->end();
      if(it != snaps->end() && it->second.last > 0 && it->second.last_t >= evening_start) v.quotes[t] = it->second.last;
    }
    return v;
  };
  out.after_hours = [mtf](const std::string &t) -> J {
    if(mtf.empty()) return J::object();
    J recs = read_doc(mtf + "/" + t + ".json");
    if(!recs.is_array()) return J::object();
    std::vector<IntradayBar> bars;
    for(auto &r : recs) {
      Ts ts = 0;
      if(!r.is_object() || !r.contains("t") || !r["t"].is_string() || !cal::parse_time(r["t"].get<std::string>(), ts)) continue;
      cal::EtTime e = cal::to_et(ts);
      IntradayBar b;
      b.day = cal::days_from_civil(e.date);
      b.minute = e.minute;
      b.o = num_of(r, "o"), b.h = num_of(r, "h"), b.l = num_of(r, "l"), b.c = num_of(r, "c"), b.v = num_of(r, "v");
      if(b.c > 0) bars.push_back(b);
    }
    std::stable_sort(bars.begin(), bars.end(),
                     [](const IntradayBar &a, const IntradayBar &b) { return a.day != b.day ? a.day < b.day : a.minute < b.minute; });
    J ah = after_hours_from_bars(bars);
    if(!ah.empty()) ah["Bars_Source"] = "1 minute cache";
    return ah;
  };
  auto daily_of = [htf, dailies](const std::string &t) -> const J & {
    Daily &d = (*dailies)[t];
    if(d.done) return d.row;
    d.done = true;
    d.row = J::object();
    if(htf.empty()) return d.row;
    J doc = read_doc(htf + "/" + t + ".json");
    if(!doc.is_object() || !doc.contains("daily") || !doc["daily"].is_array()) return d.row;
    sip::model::Bars b;
    for(auto &r : doc["daily"]) {
      if(!r.is_object() || !r.contains("t") || !r["t"].is_string()) continue;
      std::string day = r["t"].get<std::string>().substr(0, 10);
      double o = num_of(r, "o"), h = num_of(r, "h"), l = num_of(r, "l"), c = num_of(r, "c");
      if(o <= 0 || c <= 0 || h < l) continue;
      b.push(day, o, h, l, c, num_of(r, "v"));
    }
    std::string awhy;
    sip::model::json row = sip::model::analyze(t, b, sip::model::Inputs(), sip::model::Params(), awhy);
    if(!row.is_object()) return d.row;
    J plain = J::parse(row.dump(), nullptr, false);
    if(plain.is_object()) d.row = plain;
    return d.row;
  };
  out.daily = [daily_of](const std::string &t) -> J {
    const J &d = daily_of(t);
    J o = J::object();
    for(const char *k : {"RSI_14", "ADR_Pct", "Direction"})
      if(d.contains(k) && !d[k].is_null()) o[k] = d[k];
    return o;
  };
  out.levels = [daily_of](const J &row) -> J {
    sip::json r = sip::json::parse(row.dump());
    std::string t = row.contains("Ticker") && row["Ticker"].is_string() ? row["Ticker"].get<std::string>() : "";
    const J &d = daily_of(t);
    for(const char *k : {"Dip_P40", "Runup_P50"})
      if(d.contains(k) && d[k].is_number()) r[k] = d[k].get<double>();
    sip::json lv = sip::session_levels(r, "post");
    J o = J::parse(lv.dump(), nullptr, false);
    if(!o.is_object()) return J::object();
    if(!o.contains("Plan_Problem")) o.erase("Reference_Source");   // build() names the reference (overnight quote / after-hours close)
    return o;
  };
  return true;
}

J store_hot_doc(const std::string &items_dir, const std::string &facts_file, Ts now) {
  news::OJ facts = news::OJ::object();
  std::string text;
  if(!facts_file.empty() && read_text(facts_file, text)) {
    news::OJ f = news::OJ::parse(text, nullptr, false);
    if(f.is_object()) facts = f;
  }
  J doc = J::parse(news::hot::build_hot_list(items_dir, facts, now).dump(), nullptr, false);
  return doc.is_object() ? doc : J{{"items", J::array()}};
}

std::map<std::string, std::vector<std::string>> overnight_movers(const std::string &out_root, long evening) {
  std::map<std::string, std::vector<std::string>> out;
  std::string day = cal::iso(cal::civil_from_days(evening));
  J doc = read_doc(out_root + "/news/hot/ah_watch/overnight_" + day + ".json");
  if(!doc.is_object() || doc.value("evening", "") != day || !doc.contains("symbols") || !doc["symbols"].is_object()) return out;
  for(auto it = doc["symbols"].begin(); it != doc["symbols"].end(); ++it)
    if(ticker_ok(it.key())) out[it.key()].push_back("overnight mover");
  return out;
}

}  // namespace osa::lists::night
