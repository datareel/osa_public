// SPDX-License-Identifier: GPL-3.0-or-later
// market_hourly.cpp: see market_hourly.h
#include "market_hourly.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <map>
#include <regex>
#include <set>

#include "market_bars.h"
#include "market_fetch.h"

namespace fs = std::filesystem;

namespace osa::market {

namespace {

constexpr int kOpenMin = 570;   // 09:30 ET

std::string hh(int hour) {
  char b[4];
  std::snprintf(b, sizeof b, "%02d", hour);
  return b;
}
double num(const J &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_number() ? o[k].get<double>() : 0; }
std::string day_of(const J &bar) {   // a daily bar's day: "2026-12-23T05:00:00Z" -> "2026-12-23"
  if(!bar.is_object() || !bar.contains("t") || !bar["t"].is_string()) return "";
  std::string t = bar["t"].get<std::string>();
  return t.size() >= 10 ? t.substr(0, 10) : "";
}

// the snapshot files of a folder: epoch -> path, oldest first
std::map<Ts, std::string> snapshot_files(const std::string &dir) {
  std::map<Ts, std::string> out;
  std::error_code ec;
  for(fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
    std::string n = it->path().filename().string();
    if(n.size() < 6 || n.substr(n.size() - 5) != ".json") continue;
    std::string stem = n.substr(0, n.size() - 5);
    if(stem.empty() || stem.find_first_not_of("0123456789") != std::string::npos) continue;
    out[static_cast<Ts>(std::stoll(stem))] = it->path().string();
  }
  return out;
}

// the day files of a folder (<YYYY-MM-DD>.json), oldest first
std::vector<std::string> day_files(const std::string &dir) {
  std::vector<std::string> out;
  std::error_code ec;
  for(fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
    std::string n = it->path().filename().string();
    cal::Date d;
    if(n.size() == 15 && n.substr(10) == ".json" && cal::parse_date(n.substr(0, 10), d)) out.push_back(n.substr(0, 10));
  }
  std::sort(out.begin(), out.end());
  return out;
}
void prune_days(const std::string &dir, size_t keep) {
  std::vector<std::string> d = day_files(dir);
  std::error_code ec;
  for(size_t i = 0; i + keep < d.size(); i++) fs::remove(dir + "/" + d[i] + ".json", ec);
}

// the day's tests and every mark's volume_basis, from the marks themselves
void settle_bases(J &doc, const cal::Date &day, const HourMarksConfig &cfg) {
  J &marks = doc["marks"];
  int close_hour = cal::close_minute(day) / 60;
  // premarket_test: a mark before 09:30 whose daily bar is today's with volume; "regular_only" once the last
  // premarket mark (09:00) has none; "pending" before that; "unknown" with no premarket mark
  J pre = {{"result", "unknown"}};
  bool any_pre = false;
  for(int h = cfg.first_hour; h * 60 < kOpenMin; h++) {
    if(!marks.contains(hh(h))) continue;
    const J &m = marks[hh(h)];
    any_pre = true;
    if(m.value("with_volume", 0) >= cfg.min_evidence) {
      pre = {{"result", "incl_ext"}, {"hour", h}, {"snapshot", m["snapshot"]}, {"snapshot_et", m["snapshot_et"]},
             {"today_bars", m.value("with_today", 0)}, {"with_volume", m.value("with_volume", 0)}};
      break;
    }
    pre = {{"result", (h + 1) * 60 > kOpenMin - 30 ? "regular_only" : "pending"}, {"hour", h}, {"snapshot", m["snapshot"]},
           {"snapshot_et", m["snapshot_et"]}, {"today_bars", m.value("with_today", 0)}, {"with_volume", m.value("with_volume", 0)}};
  }
  if(!any_pre) pre = {{"result", "unknown"}, {"why", "no premarket mark"}};
  doc["premarket_test"] = pre;
  // postmarket_test: the first two marks in a row after the close; the day volume grew for enough stocks
  J post = {{"result", "unknown"}, {"why", "no two marks in a row after the close"}};
  for(int h = close_hour + 1; h < cfg.last_hour; h++) {
    if(!marks.contains(hh(h)) || !marks.contains(hh(h + 1))) continue;
    const J &a = marks[hh(h)]["values"], &b = marks[hh(h + 1)]["values"];
    int compared = 0, grew = 0;
    for(auto it = a.begin(); it != a.end(); ++it) {
      double v0 = it.value()[0].get<double>();
      if(!(v0 > 0) || !b.contains(it.key())) continue;
      compared++;
      if(b[it.key()][0].get<double>() > v0) grew++;
    }
    bool ext = grew >= cfg.min_evidence && grew * 100 >= compared;
    post = {{"result", ext ? "incl_ext" : "regular_only"}, {"from_hour", h}, {"to_hour", h + 1}, {"compared", compared}, {"grew", grew}};
    break;
  }
  doc["postmarket_test"] = post;
  std::string pre_r = pre["result"], post_r = post["result"];
  for(auto it = marks.begin(); it != marks.end(); ++it) {
    J &m = it.value();
    int h = m.value("hour", 0);
    std::string basis;
    if(h * 60 < kOpenMin) basis = m.value("with_volume", 0) >= cfg.min_evidence ? "incl_ext" : "regular_only";   // its own reading
    else if(h <= close_hour) basis = pre_r == "incl_ext" || pre_r == "regular_only" ? pre_r : "unknown";
    else basis = post_r == "incl_ext" ? "incl_ext" : post_r == "regular_only" ? "regular_only" : "unknown";
    m["volume_basis"] = basis;
  }
}

}  // namespace

J mark_values(const J &snap, const cal::Date &day, int *with_today, int *with_volume) {
  J out = J::object();
  int wt = 0, wv = 0;
  std::string d = cal::iso(day);
  if(snap.is_object())
    for(auto it = snap.begin(); it != snap.end(); ++it) {
      const J &s = it.value();
      if(!s.is_object() || !valid_symbol(it.key())) continue;   // "_source" and the like
      const J db = s.contains("dailyBar") ? s["dailyBar"] : J();
      bool today = day_of(db) == d;
      double p = num(s.contains("latestTrade") ? s["latestTrade"] : J(), "p");
      if(!(p > 0)) continue;
      double v = today ? num(db, "v") : 0;
      double pc = today ? num(s.contains("prevDailyBar") ? s["prevDailyBar"] : J(), "c") : num(db, "c");
      if(today) wt++;
      if(v > 0) wv++;
      out[it.key()] = J::array({std::llround(v), p, pc});
    }
  if(with_today) *with_today = wt;
  if(with_volume) *with_volume = wv;
  return out;
}

std::string hour_marks_path(const std::string &prod_data, const std::string &day) { return prod_data + "/market/hourly/marks/" + day + ".json"; }

HourMarksReport hour_marks_cycle(const std::string &snap_dir, const std::string &marks_dir, Ts now, const HourMarksConfig &cfg) {
  HourMarksReport rep;
  cal::EtTime et = cal::to_et(now);
  rep.day = cal::iso(et.date);
  if(!cal::is_trading_day(et.date)) {
    rep.skipped = rep.day + " is not a trading day";
    return rep;
  }
  if(et.minute < cfg.first_hour * 60 + cfg.settle_min) {
    rep.skipped = "before the first mark";
    return rep;
  }
  std::string path = marks_dir + "/" + rep.day + ".json";
  J doc;
  if(!read_json(path, doc) || !doc.is_object() || doc.value("schema", "") != "hour_marks/1" || doc.value("day", "") != rep.day)
    doc = {{"schema", "hour_marks/1"}, {"day", rep.day}, {"source", "market/snapshots/sip"}, {"missed", J::array()}, {"marks", J::object()}};
  std::map<Ts, std::string> files = snapshot_files(snap_dir);
  bool changed = false;
  std::set<int> missed;
  for(const J &m : doc["missed"]) missed.insert(m.get<int>());
  for(int h = cfg.first_hour; h <= cfg.last_hour; h++) {
    if(doc["marks"].contains(hh(h)) || missed.count(h)) continue;
    Ts at = cal::from_et(et.date, h * 60);
    if(now < at + cfg.settle_min * 60) break;
    Ts best = 0;
    for(auto it = files.lower_bound(at - cfg.window_min * 60); it != files.end() && it->first <= at + cfg.window_min * 60; ++it)
      if(!best || std::llabs(it->first - at) < std::llabs(best - at)) best = it->first;
    if(!best) {
      if(now > at + cfg.window_min * 60) {
        missed.insert(h);
        rep.missed.push_back(h);
        changed = true;
      }
      continue;
    }
    J snap;
    std::string why;
    if(!read_json(files[best], snap, &why) || !snap.is_object()) {
      rep.error = files[best] + ": " + why;   // tried again next pass (or missed past the window)
      continue;
    }
    int wt = 0, wv = 0;
    J values = mark_values(snap, et.date, &wt, &wv);
    doc["marks"][hh(h)] = {{"hour", h}, {"snapshot", best}, {"snapshot_et", cal::et_iso(best)},
                           {"provider", snap.contains("_source") && snap["_source"].is_string() ? snap["_source"] : J("")},
                           {"symbols", values.size()}, {"with_today", wt}, {"with_volume", wv}, {"values", values}};
    rep.marked.push_back(h);
    changed = true;
  }
  if(!changed) return rep;
  doc["missed"] = J(std::vector<int>(missed.begin(), missed.end()));
  settle_bases(doc, et.date, cfg);
  std::string why;
  if(!atomic_write(path, doc.dump() + "\n", &why)) {
    rep.error = "cannot write " + path + ": " + why;
    return rep;
  }
  rep.file = path;
  prune_days(marks_dir, 30);
  return rep;
}

// ---- 2. the half hour bar store ----

news::Response PacedFetcher::get(const news::Request &r) {
  std::string why;
  if(!lim_.acquire(deadline_, why)) {
    limited_++;
    news::Response x(0, "", why);
    x.rate_limited = true;
    return x;
  }
  news::Response x = inner_.get(r);
  lim_.record(x.status);
  return x;
}

int slot_of_minute(int m) { return m < 240 || m >= 1200 ? -1 : (m - 240) / 30; }
std::string hourly_bars_dir(const std::string &prod_data) { return prod_data + "/market/hourly/bars"; }

HourlyBarsReport hourly_bars_cycle(news::Fetcher &f, const std::string &snap_dir, const std::string &bars_dir, Ts now,
                                   const HourlyBarsConfig &cfg, double deadline) {
  HourlyBarsReport rep;
  cal::EtTime et = cal::to_et(now);
  if(cal::is_trading_day(et.date) && et.minute >= kOpenMin - 5 && et.minute < cal::close_minute(et.date) + 5) {
    rep.skipped = "the regular session (the store asks nothing from 09:25 to 5 minutes after the close)";
    return rep;
  }
  // the days: today once its bars are whole (20:05 ET), then the trading days before it
  std::vector<cal::Date> days;
  long d0 = cal::days_from_civil(et.date);
  if(cal::is_trading_day(et.date) && et.minute >= 1205) days.push_back(et.date);
  for(long d = d0 - 1; static_cast<int>(days.size()) < cfg.days && d > d0 - 3 * cfg.days - 10; d--) {
    cal::Date x = cal::civil_from_days(d);
    if(cal::is_trading_day(x)) days.push_back(x);
  }
  std::set<std::string> have;
  for(auto &d : day_files(bars_dir)) have.insert(d);
  std::vector<cal::Date> todo;
  for(auto it = days.rbegin(); it != days.rend(); ++it)
    if(!have.count(cal::iso(*it))) todo.push_back(*it);   // the oldest first
  if(todo.empty()) {
    rep.skipped = "every day is stored";
    return rep;
  }
  // the stocks: the common stocks of the newest snapshot (the busiest `symbols` of them when set)
  std::string kwhy;
  std::map<std::string, int> kinds = stock_kinds(cfg.assets_file, kwhy);
  if(kinds.empty()) {
    rep.error = "no asset list to tell the common stocks: " + kwhy;
    return rep;
  }
  std::map<Ts, std::string> files = snapshot_files(snap_dir);
  J snap;
  if(files.empty() || !read_json(files.rbegin()->second, snap) || !snap.is_object()) {
    rep.error = "no snapshot to choose the stocks from (" + snap_dir + ")";
    return rep;
  }
  std::vector<std::pair<double, std::string>> rank;
  for(auto it = snap.begin(); it != snap.end(); ++it) {
    const J &s = it.value();
    if(!s.is_object() || !valid_symbol(it.key()) || !s.contains("prevDailyBar")) continue;
    auto kd = kinds.find(it.key());
    if(kd == kinds.end() || kd->second != 0) continue;
    double usd = num(s["prevDailyBar"], "c") * num(s["prevDailyBar"], "v");
    if(usd > 0) rank.push_back({-usd, it.key()});
  }
  std::sort(rank.begin(), rank.end());
  if(cfg.symbols > 0 && static_cast<int>(rank.size()) > cfg.symbols) rank.resize(static_cast<size_t>(cfg.symbols));
  std::vector<std::string> syms;
  for(auto &r : rank) syms.push_back(r.second);
  std::sort(syms.begin(), syms.end());
  rep.symbols = static_cast<int>(syms.size());
  std::error_code ec;
  fs::create_directories(bars_dir, ec);
  int done = 0;
  for(const cal::Date &day : todo) {
    if(done >= cfg.max_days_per_run) break;
    if(deadline > 0 && static_cast<double>(std::time(nullptr)) + 120 > deadline) {   // job_deadline: UTC seconds
      rep.skipped = "the job's time is up; the rest next run";
      break;
    }
    BarsQuery q;
    q.symbols = syms;
    q.timeframe = "30Min";
    q.start = cal::from_et(day, 240);
    q.end = cal::from_et(day, 1200);
    q.adjustment = "raw";
    q.frame = Frame::Minute;
    q.lo = 240;
    q.hi = 1200;
    q.chunk = cfg.chunk;
    q.now = now;
    BarsResult r = fetch_bars(f, {"alpaca_sip"}, q);
    rep.requests += r.requests;
    if(r.failed > 0) {
      rep.failed.push_back(cal::iso(day));
      rep.error = cal::iso(day) + ": " + std::to_string(r.failed) + " requests failed: " + r.error;
      break;   // a day is written whole or not at all; the next run asks again
    }
    J out = J::object(), closes = J::object();
    long dn = cal::days_from_civil(day);
    for(auto &kv : r.bars) {
      std::vector<double> v(kSlots, 0), c(kSlots, NAN);
      bool any = false;
      for(const RawBar &b : kv.second) {
        if(b.day != dn) continue;
        int k = slot_of_minute(cal::to_et(b.t).minute);
        if(k < 0 || !(b.v > 0)) continue;
        v[static_cast<size_t>(k)] += b.v;
        c[static_cast<size_t>(k)] = b.c;   // bars come oldest first: the slot's last close
        any = true;
      }
      if(!any) continue;
      J a = J::array(), cl = J::array();
      for(int i = 0; i < kSlots; i++) {
        a.push_back(std::llround(v[static_cast<size_t>(i)]));
        cl.push_back(std::isnan(c[static_cast<size_t>(i)]) ? J(nullptr) : J(c[static_cast<size_t>(i)]));
      }
      out[kv.first] = a;
      closes[kv.first] = cl;
    }
    J doc = {{"schema", "halfhour_bars/1"}, {"day", cal::iso(day)}, {"timeframe", "30Min"}, {"first_slot", "04:00"}, {"slot_min", 30},
             {"source", "alpaca_sip"}, {"asked", syms.size()}, {"with_bars", out.size()}, {"symbols", out}, {"closes", closes}};
    std::string why;
    if(!atomic_write(bars_dir + "/" + cal::iso(day) + ".json", doc.dump() + "\n", &why)) {
      rep.error = "cannot write " + bars_dir + ": " + why;
      break;
    }
    rep.filled.push_back(cal::iso(day));
    done++;
  }
  prune_days(bars_dir, static_cast<size_t>(cfg.days) + 5);
  return rep;
}

// ---- 3. common stocks ----

int stock_kind(const std::string &sym, const std::string &name, const std::string &exchange) {
  static const std::regex fund(
      R"(\b(ETF|ETN|Fund|Funds|ProShares|iShares|Direxion|SPDR|Vanguard|Index|Portfolio|Strategy Shares|Notes|Shares Trust|Trust Units|VelocityShares|GraniteShares|Bull|Bear|2X|3X|1X|Income Trust|Municipal|Closed)\b)",
      std::regex::icase | std::regex::ECMAScript);
  static const std::regex bad(R"(\b(Warrants?|Rights?|Units?|Preferred|Preference|Depositary Shares, each|Debentures?|Senior Notes|Acquisition Corp)\b)",
                              std::regex::icase | std::regex::ECMAScript);
  char last = sym.empty() ? 0 : sym.back();
  if(std::regex_search(name, bad) || (sym.find('.') != std::string::npos && last != 'A' && last != 'B') ||
     (sym.size() == 5 && std::string("WRUPZ").find(last) != std::string::npos))
    return 2;
  if(std::regex_search(name, fund) || exchange == "ARCA" || exchange == "BATS") return 1;
  return 0;
}

std::map<std::string, int> stock_kinds(const std::string &file, std::string &why) {
  std::map<std::string, int> out;
  J a;
  if(file.empty()) { why = "no asset list named"; return out; }
  if(!read_json(file, a, &why) || !a.is_array()) {
    if(why.empty()) why = file + ": not a list";
    return out;
  }
  auto sv = [](const J &o, const char *k) { return o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : std::string(); };
  for(const J &x : a) {
    if(!x.is_object()) continue;
    std::string sym = sv(x, "symbol");
    if(sym.empty()) continue;
    out[sym] = stock_kind(sym, sv(x, "name"), sv(x, "exchange"));
  }
  if(out.empty()) why = file + ": no stocks";
  return out;
}

// ---- 4. the hourly volume picks ----

namespace {
double r6(double x) { return std::round(x * 1e6) / 1e6; }
std::string hhmm(int minute) {
  char b[8];
  std::snprintf(b, sizeof b, "%02d%02d", minute / 60, minute % 60);
  return b;
}
}  // namespace

J hv_picks_compute(const HvToday &today, int k, const std::vector<J> &days, const std::map<std::string, double> &prior_close,
                   const std::map<std::string, double> &day_volume, const std::map<std::string, int> &kinds, const HvPicksConfig &cfg) {
  J out = {{"schema", "hv_picks/1"}, {"slot", k}, {"store_days", days.size()}, {"picks", J::array()}, {"x_score", J::object()}};
  if(k < 1 || k > kSlots) { out["why"] = "no finished slot"; return out; }
  int a = std::max(k - 2, 0), a2 = std::max(k - 4, 0);
  // the stored days: per stock the slots' sums (now, before) and the day totals
  struct Norm { double h = 0, hp = 0, total = 0; int present = 0; };
  std::map<std::string, Norm> nm;
  int nd = 0;
  for(const J &d : days) {
    if(nd >= cfg.lookback) break;
    if(!d.is_object() || !d.contains("symbols") || !d["symbols"].is_object()) continue;
    nd++;
    for(auto it = d["symbols"].begin(); it != d["symbols"].end(); ++it) {
      const J &v = it.value();
      if(!v.is_array() || v.size() < static_cast<size_t>(kSlots)) continue;
      Norm &n = nm[it.key()];
      double tot = 0;
      for(int i = 0; i < kSlots; i++) {
        double x = v[static_cast<size_t>(i)].is_number() ? v[static_cast<size_t>(i)].get<double>() : 0;
        tot += x;
        if(i >= a && i < k) n.h += x;
        if(i >= a2 && i < a) n.hp += x;
      }
      n.total += tot;
      n.present++;
    }
  }
  out["store_days"] = nd;
  if(nd < cfg.min_days) { out["why"] = "the bar store has " + std::to_string(nd) + " days (needs " + std::to_string(cfg.min_days) + ")"; return out; }
  struct Row { double gr; std::string sym; J j; };
  std::vector<Row> picked;
  int universe = 0;
  for(auto &kv : today.vol) {
    const std::string &sym = kv.first;
    auto kd = kinds.find(sym);
    if(kd == kinds.end() || kd->second != 0) continue;
    auto ni = nm.find(sym);
    if(ni == nm.end() || ni->second.present < cfg.min_days) continue;
    double av = ni->second.total / ni->second.present;
    if(!(av >= cfg.min_avg_volume)) continue;
    universe++;
    const std::vector<double> &v = kv.second;
    double H = 0, Hp = 0;
    for(int i = a; i < k; i++) H += v[static_cast<size_t>(i)];
    for(int i = a2; i < a; i++) Hp += v[static_cast<size_t>(i)];
    double h = ni->second.h / nd, hp = ni->second.hp / nd;
    double rel = H / std::max(h, cfg.norm_floor), relp = Hp / std::max(hp, cfg.norm_floor);
    double gr = rel / std::max(relp, cfg.prev_rel_floor);
    double p = NAN;
    auto ci = today.close.find(sym);
    if(ci != today.close.end())
      for(int i = k - 1; i >= 0; i--)
        if(std::isfinite(ci->second[static_cast<size_t>(i)])) { p = ci->second[static_cast<size_t>(i)]; break; }
    auto pi = prior_close.find(sym);
    double pc = pi == prior_close.end() ? NAN : pi->second;
    double mv = p / pc - 1, usd = H * p;
    if(!std::isfinite(p) || !std::isfinite(mv)) continue;
    if(usd >= cfg.min_dollars && std::isfinite(gr)) out["x_score"][sym] = r6(100 * gr / (gr + 1));
    if(!(usd >= cfg.min_dollars) || !(rel >= cfg.min_rel) || !(mv >= cfg.min_change) || !(mv <= cfg.max_change)) continue;
    auto dv = day_volume.find(sym);
    J r = {{"symbol", sym}, {"shares", std::llround(H)}, {"normal", r6(h)}, {"rel", r6(rel)}, {"shares_prev", std::llround(Hp)},
           {"normal_prev", r6(hp)}, {"rel_prev", r6(relp)}, {"growth", r6(gr)}, {"price", p}, {"prior_close", pc},
           {"change", r6(mv)}, {"dollars", std::llround(usd)}, {"avg_volume", std::llround(av)},
           {"day_volume", dv == day_volume.end() ? J(nullptr) : J(std::llround(dv->second))}};
    picked.push_back({gr, sym, r});
  }
  std::stable_sort(picked.begin(), picked.end(), [](const Row &x, const Row &y) { return x.gr > y.gr; });   // symbol order on ties
  out["universe"] = universe;
  out["passed"] = picked.size();
  for(size_t i = 0; i < picked.size() && static_cast<int>(i) < cfg.top; i++) {
    picked[i].j["rank"] = static_cast<int>(i) + 1;
    out["picks"].push_back(picked[i].j);
  }
  return out;
}

std::string hv_picks_dir(const std::string &prod_data, const std::string &day) { return prod_data + "/market/hourly/picks/" + day; }

HvPicksReport hv_picks_cycle(news::Fetcher &f, const std::string &prod_data, const std::string &out_root, Ts now, const HvPicksConfig &cfg) {
  HvPicksReport rep;
  cal::EtTime et = cal::to_et(now);
  std::string day = cal::iso(et.date);
  if(!cal::is_trading_day(et.date)) { rep.skipped = day + " is not a trading day"; return rep; }
  int secs = static_cast<int>((now - cal::from_et(et.date, 0)) % 60);
  // the newest half hour b with b + settle <= now, 04:30 .. 20:00
  int b = ((et.minute * 60 + secs - cfg.settle_sec) / 60) / 30 * 30;
  if(b < 270) { rep.skipped = "before the first half hour (04:30 ET)"; return rep; }
  if(b > 1200) b = 1200;
  std::string dir = hv_picks_dir(prod_data, day), path = dir + "/" + hhmm(b) + ".json";
  std::error_code ec;
  if(fs::exists(path, ec)) { rep.skipped = hhmm(b) + " is made"; return rep; }
  if(et.minute * 60 + secs - b * 60 > 25 * 60) { rep.skipped = hhmm(b) + " is past (more than 25 minutes)"; return rep; }
  // the stored days before today, the newest first
  std::vector<J> days;
  std::vector<std::string> ds = day_files(hourly_bars_dir(prod_data));
  for(auto it = ds.rbegin(); it != ds.rend() && static_cast<int>(days.size()) < cfg.lookback; ++it) {
    if(*it >= day) continue;
    J d;
    if(read_json(hourly_bars_dir(prod_data) + "/" + *it + ".json", d) && d.is_object() && d.contains("symbols")) days.push_back(std::move(d));
  }
  if(static_cast<int>(days.size()) < cfg.min_days) {
    rep.error = "the bar store has " + std::to_string(days.size()) + " days before " + day + " (needs " + std::to_string(cfg.min_days) + ")";
    return rep;
  }
  std::string kwhy;
  std::map<std::string, int> kinds = stock_kinds(out_root + "/var/osa_sip/cache/alpaca_assets.json", kwhy);
  if(kinds.empty()) { rep.error = "no asset list: " + kwhy; return rep; }
  // the stocks asked: the common stocks with bars on every needed stored day and the mean day volume
  std::map<std::string, std::pair<double, int>> tot;
  for(const J &d : days)
    for(auto it = d["symbols"].begin(); it != d["symbols"].end(); ++it) {
      if(!it.value().is_array()) continue;
      double t = 0;
      for(const J &x : it.value()) if(x.is_number()) t += x.get<double>();
      auto &e = tot[it.key()];
      e.first += t;
      e.second++;
    }
  std::vector<std::string> syms;
  for(auto &kv : tot) {
    auto kd = kinds.find(kv.first);
    if(kd == kinds.end() || kd->second != 0 || kv.second.second < cfg.min_days) continue;
    if(kv.second.first / kv.second.second >= cfg.min_avg_volume) syms.push_back(kv.first);
  }
  rep.universe = static_cast<int>(syms.size());
  // the prior close and the day volume: the newest snapshot (split-adjusted by market/splits.json's splits of today)
  std::map<std::string, double> pc, dv;
  {
    std::map<Ts, std::string> files = snapshot_files(out_root + "/market/snapshots/sip");
    J snap;
    if(!files.empty() && files.rbegin()->first > now - 600 && read_json(files.rbegin()->second, snap) && snap.is_object())
      for(auto it = snap.begin(); it != snap.end(); ++it) {
        const J &x = it.value();
        if(!x.is_object()) continue;
        const J db = x.contains("dailyBar") ? x["dailyBar"] : J();
        bool td = day_of(db) == day;
        double c = td ? num(x.contains("prevDailyBar") ? x["prevDailyBar"] : J(), "c") : num(db, "c");
        if(c > 0) pc[it.key()] = c;
        if(td && num(db, "v") > 0) dv[it.key()] = num(db, "v");
      }
    J sp;
    if(read_json(out_root + "/market/splits.json", sp) && sp.is_object() && sp.contains("splits") && sp["splits"].is_array())
      for(const J &x : sp["splits"]) {
        if(!x.is_object() || x.value("ex_date", "") != day) continue;
        std::string sym = x.value("symbol", "");
        double o = num(x, "old_rate"), n = num(x, "new_rate");
        auto it = pc.find(sym);
        if(it != pc.end() && o > 0 && n > 0) it->second *= o / n;
      }
  }
  if(pc.empty()) { rep.error = "no snapshot of the last 10 minutes for the prior closes"; return rep; }
  // today's 30 minute bars of the last two hours (the four slots before b)
  int k = slot_of_minute(b - 1) + 1;
  BarsQuery q;
  q.symbols = syms;
  q.timeframe = "30Min";
  q.start = cal::from_et(et.date, std::max(240, b - 120));
  q.end = cal::from_et(et.date, b) - 60;
  q.adjustment = "raw";
  q.frame = Frame::Minute;
  q.lo = 240;
  q.hi = 1200;
  q.chunk = cfg.chunk;
  q.now = now;
  BarsResult r = fetch_bars(f, {"alpaca_sip"}, q);
  rep.requests = r.requests;
  if(r.failed > 0) { rep.error = std::to_string(r.failed) + " requests failed: " + r.error; return rep; }
  HvToday td;
  long dn = cal::days_from_civil(et.date);
  for(auto &kv : r.bars) {
    std::vector<double> v(kSlots, 0), c(kSlots, NAN);
    for(const RawBar &x : kv.second) {
      if(x.day != dn) continue;
      int s = slot_of_minute(cal::to_et(x.t).minute);
      if(s < 0 || s >= k || !(x.v > 0)) continue;
      v[static_cast<size_t>(s)] += x.v;
      c[static_cast<size_t>(s)] = x.c;
    }
    td.vol[kv.first] = v;
    td.close[kv.first] = c;
  }
  J doc = hv_picks_compute(td, k, days, pc, dv, kinds, cfg);
  doc["day"] = day;
  doc["at"] = hhmm(b).substr(0, 2) + ":" + hhmm(b).substr(2);
  doc["made"] = cal::et_iso(now);
  doc["requests"] = r.requests;
  doc["asked"] = syms.size();
  doc["with_bars"] = r.bars.size();
  fs::create_directories(dir, ec);
  std::string why;
  if(!atomic_write(path, doc.dump() + "\n", &why)) { rep.error = "cannot write " + path + ": " + why; return rep; }
  rep.file = path;
  rep.picks = static_cast<int>(doc["picks"].size());
  // keep cfg.keep_days days of picks
  std::vector<std::string> all;
  for(fs::directory_iterator it(prod_data + "/market/hourly/picks", ec), end; !ec && it != end; it.increment(ec)) {
    cal::Date d;
    std::string n = it->path().filename().string();
    if(n.size() == 10 && cal::parse_date(n, d)) all.push_back(n);
  }
  std::sort(all.begin(), all.end());
  for(size_t i = 0; i + static_cast<size_t>(cfg.keep_days) < all.size(); i++) {
    for(fs::directory_iterator it(prod_data + "/market/hourly/picks/" + all[i], ec), end; !ec && it != end; it.increment(ec))
      if(it->path().extension() == ".json") fs::remove(it->path(), ec);
    fs::remove(prod_data + "/market/hourly/picks/" + all[i], ec);
  }
  return rep;
}

J hv_picks_from_store(const std::string &prod_data, const std::string &day, int b, const std::map<std::string, double> &prior_close,
                      const std::map<std::string, int> &kinds, const HvPicksConfig &cfg) {
  J t;
  if(!read_json(hourly_bars_dir(prod_data) + "/" + day + ".json", t) || !t.is_object() || !t.contains("symbols"))
    return J{{"why", "no stored day " + day}};
  std::vector<J> days;
  std::vector<std::string> ds = day_files(hourly_bars_dir(prod_data));
  for(auto it = ds.rbegin(); it != ds.rend() && static_cast<int>(days.size()) < cfg.lookback; ++it) {
    if(*it >= day) continue;
    J d;
    if(read_json(hourly_bars_dir(prod_data) + "/" + *it + ".json", d) && d.is_object() && d.contains("symbols")) days.push_back(std::move(d));
  }
  int k = slot_of_minute(b - 1) + 1;
  HvToday td;
  for(auto it = t["symbols"].begin(); it != t["symbols"].end(); ++it) {
    std::vector<double> v(kSlots, 0), c(kSlots, NAN);
    const J &cl = t.contains("closes") && t["closes"].contains(it.key()) ? t["closes"][it.key()] : J();
    for(int i = 0; i < k && i < kSlots; i++) {
      v[static_cast<size_t>(i)] = it.value()[static_cast<size_t>(i)].get<double>();
      if(cl.is_array() && cl[static_cast<size_t>(i)].is_number()) c[static_cast<size_t>(i)] = cl[static_cast<size_t>(i)].get<double>();
    }
    td.vol[it.key()] = v;
    td.close[it.key()] = c;
  }
  J doc = hv_picks_compute(td, k, days, prior_close, {}, kinds, cfg);
  doc["day"] = day;
  doc["at"] = hhmm(b).substr(0, 2) + ":" + hhmm(b).substr(2);
  return doc;
}

J newest_hv_picks(const std::string &prod_data, Ts now, int max_age_min) {
  cal::EtTime et = cal::to_et(now);
  std::string dir = hv_picks_dir(prod_data, cal::iso(et.date));
  std::error_code ec;
  std::string best;
  for(fs::directory_iterator it(dir, ec), end; !ec && it != end; it.increment(ec)) {
    std::string n = it->path().filename().string();
    if(n.size() != 9 || n.substr(4) != ".json" || n.find_first_not_of("0123456789") != 4) continue;
    int mm = std::stoi(n.substr(0, 2)) * 60 + std::stoi(n.substr(2, 2));
    if(mm > et.minute || et.minute - mm > max_age_min) continue;
    if(n > best) best = n;
  }
  if(best.empty()) return nullptr;
  J d;
  if(!read_json(dir + "/" + best, d) || !d.is_object() || d.value("schema", "") != "hv_picks/1") return nullptr;
  return d;
}

}  // namespace osa::market
