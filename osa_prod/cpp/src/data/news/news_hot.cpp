// SPDX-License-Identifier: GPL-3.0-or-later
// news_hot.cpp: the old OSA's 1-minute trigger, after-hours watch, overnight scan, gap plan and runner detector
// (cpp/osa_news_hot/pm_trigger.h, runners.h), writing the same files (news_hot.h).
#include "news_hot.h"
#include "news_hot_list.h"

#include <dirent.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <regex>
#include <set>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "news_contract.h"
#include "output_root.h"
#include "picks.h"
#include "news_email_source.h"
#include "news_service.h"

namespace osa::news::hot {

namespace fs = std::filesystem;

namespace {

double num(const OJ &c, const char *k, double d) { return c.is_object() && c.contains(k) && c[k].is_number() ? c[k].get<double>() : d; }
double fnum(const OJ &v) { return v.is_number() ? v.get<double>() : v.is_boolean() ? (v.get<bool>() ? 1.0 : 0.0) : 0.0; }
std::string sor(const OJ &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }
bool truthy(const OJ &v) {
  if(v.is_null()) return false;
  if(v.is_boolean()) return v.get<bool>();
  if(v.is_number()) return v.get<double>() != 0;
  if(v.is_string() || v.is_array() || v.is_object()) return !v.empty();
  return true;
}
const OJ &get(const OJ &o, const char *k) {
  static const OJ none;
  return o.is_object() && o.contains(k) ? o[k] : none;
}
std::string head(const std::string &t, size_t n) {   // the first n code points
  size_t i = 0, count = 0;
  while(i < t.size() && count < n) {
    unsigned char c = static_cast<unsigned char>(t[i]);
    i += c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : 4;
    count++;
  }
  return t.substr(0, std::min(i, t.size()));
}
std::string fmt(const char *f, double v) {
  char b[64];
  std::snprintf(b, sizeof b, f, v);
  return b;
}
double round4(double x) { return std::round(x * 10000) / 10000; }
// Python's round(x, nd): the correctly rounded decimal of the exact binary value
double py_round(double x, int nd) {
  if(!std::isfinite(x)) return x;
  char b[512];
  std::snprintf(b, sizeof b, "%.*f", nd, x);
  double r = std::strtod(b, nullptr);
  return r == 0 ? std::copysign(0.0, x) : r;
}
std::string fmt_k(double d) {
  char b[32];
  std::snprintf(b, sizeof b, d >= 1e6 ? "$%.1fM" : "$%.0fK", d >= 1e6 ? d / 1e6 : d / 1e3);
  return b;
}
std::string fmt_pct(double x) { return fmt("%+.0f%%", x * 100); }
// "2026-12-14T23:45:24[.ffff]Z" -> seconds; 0 when not a time
Ts parse_utc(const std::string &s) {
  if(s.size() < 19) return 0;
  Ts t = 0;
  return cal::parse_time(s.substr(0, 19) + "Z", t) ? t : 0;
}
std::string iso(Ts t) { return iso_utc(t); }
std::string day_of(const cal::Date &d) { return cal::iso(d); }
cal::Date add_days(const cal::Date &d, long n) { return cal::civil_from_days(cal::days_from_civil(d) + n); }
bool load(const std::string &path, OJ &out) {
  std::string t;
  if(!read_text(path, t)) return false;
  try {
    out = OJ::parse(t);
    return true;
  } catch(...) {
    return false;
  }
}
bool write(const std::string &path, const std::string &text) { return atomic_write(path, text); }
bool append_line(const std::string &path, const std::string &line) {
  FileMark m;
  return locked_read_append(path, m, [&](const std::string &, bool) { return line + "\n"; });
}
std::string hot_dir(const std::string &root) { return root + "/news/hot"; }
std::string watch_dir(const std::string &root) { return hot_dir(root) + "/ah_watch"; }

// the newest ah_watch file prefix + "YYYY-MM-DD.json" dated before (or at) day; "" when none
std::string newest(const std::string &root, const std::string &prefix, const std::string &day, bool or_equal) {
  std::string best, dir = watch_dir(root);
  DIR *d = ::opendir(dir.c_str());
  if(!d) return "";
  while(auto *de = ::readdir(d)) {
    std::string n = de->d_name;
    if(n.size() != prefix.size() + 15 || n.rfind(prefix, 0) != 0 || n.substr(n.size() - 5) != ".json") continue;
    std::string dd = n.substr(prefix.size(), 10);
    if(dd[4] != '-' || !std::isdigit(static_cast<unsigned char>(dd[0]))) continue;
    if((or_equal ? dd <= day : dd < day) && dd > best) best = dd;
  }
  ::closedir(d);
  return best.empty() ? "" : dir + "/" + prefix + best + ".json";
}

std::string new_id(double now) {
  static std::atomic<unsigned> seq{0};
  char b[64];
  std::snprintf(b, sizeof b, "%lld-%d-%u", static_cast<long long>(now * 1000), static_cast<int>(::getpid()), seq++);
  return b;
}
// bus.h publish: one events.jsonl line and the wake file
bool publish(const std::string &root, double now, const std::string &kind, const std::vector<std::string> &syms,
             const std::string &rating, const std::string &title, const std::string &source) {
  std::string id = new_id(now);
  std::string dir = root + "/news/bus";
  bool ok = append_line(dir + "/events.jsonl", bus_line(id, iso(static_cast<Ts>(now)), now, kind, syms, rating, title, source,
                                                        "osa_news_hot"));
  return write(dir + "/wake", wake_text(now, id, kind, syms)) && ok;
}

void py_indent(const OJ &v, std::string &o, int level) {
  std::string pad(static_cast<size_t>(level + 1), ' '), end(static_cast<size_t>(level), ' ');
  if(v.is_object() && !v.empty()) {
    o += "{\n";
    bool first = true;
    for(auto it = v.begin(); it != v.end(); ++it) {
      if(!first) o += ",\n";
      first = false;
      o += pad + OJ(it.key()).dump(-1, ' ', true, OJ::error_handler_t::replace) + ": ";
      py_indent(it.value(), o, level + 1);
    }
    o += "\n" + end + "}";
  } else if(v.is_array() && !v.empty()) {
    o += "[\n";
    for(size_t i = 0; i < v.size(); i++) {
      if(i) o += ",\n";
      o += pad;
      py_indent(v[i], o, level + 1);
    }
    o += "\n" + end + "]";
  } else o += py_dumps(v);
}

}  // namespace

std::string py_dumps_indent1(const OJ &v) {
  std::string o;
  py_indent(v, o, 0);
  return o;
}

// ---------------------------------------------------------------- market files
bool parse_snapshots(const std::string &text, std::map<std::string, Snap> &out) {
  OJ doc;
  try {
    doc = OJ::parse(text);
  } catch(...) {
    return false;
  }
  if(!doc.is_object()) return false;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    if(!it->is_object()) continue;
    const OJ &tr = get(*it, "latestTrade"), &daily = get(*it, "dailyBar"), &prev = get(*it, "prevDailyBar");
    Snap s;
    s.last = num(tr, "p", 0);
    s.last_t = parse_utc(sor(tr, "t"));
    std::string dt = sor(daily, "t");
    s.daily_day = dt.substr(0, 10);
    s.daily_t = parse_utc(dt);
    s.daily_c = num(daily, "c", 0);
    s.daily_v = num(daily, "v", 0);
    s.daily_vw = num(daily, "vw", 0);
    s.prev_c = num(prev, "c", 0);
    out[it.key()] = s;
  }
  return true;
}

Bars parse_bars_json(const std::string &text) {
  Bars out;
  OJ a;
  try {
    a = OJ::parse(text);
  } catch(...) {
    return out;
  }
  if(!a.is_array()) return out;
  for(auto &b : a) {
    Bar x;
    x.t = parse_utc(sor(b, "t"));
    if(!x.t) continue;
    x.o = num(b, "o", 0);
    x.h = num(b, "h", 0);
    x.l = num(b, "l", 0);
    x.c = num(b, "c", 0);
    x.v = num(b, "v", 0);
    x.vw = num(b, "vw", 0);
    out.push_back(x);
  }
  std::sort(out.begin(), out.end(), [](const Bar &a2, const Bar &b2) { return a2.t < b2.t; });
  return out;
}

Ts FileMarket::newest_file(const std::string &feed, Ts now, std::string &path) const {
  std::string dir = snaps_ + "/" + feed;
  Ts best_t = 0;
  std::error_code ec;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::string n = e.path().filename().string();
    if(n.size() < 6 || n.substr(n.size() - 5) != ".json") continue;
    Ts t = std::atoll(n.c_str());
    if(t > 0 && t <= now && t > best_t) best_t = t, path = e.path().string();
  }
  return best_t;
}

Ts FileMarket::newest_snapshot(const std::string &feed, Ts now) {
  if(snaps_.empty()) return -1;
  std::string p;
  return newest_file(feed, now, p);
}

bool FileMarket::snapshots(const std::string &feed, Ts now, std::map<std::string, Snap> &out, std::string &why) {
  if(snaps_.empty()) {
    why = "no live snapshots: the market data port supplies them (osa_prod makes no market data call of its own)";
    return false;
  }
  std::string dir = snaps_ + "/" + feed, best;
  Ts best_t = newest_file(feed, now, best);
  std::string text;
  if(best.empty() || !read_text(best, text)) {
    why = "no " + feed + " snapshots at or before " + iso(now) + " in " + dir;
    return false;
  }
  if(max_age_sec > 0 && now - best_t > max_age_sec) {
    why = "the newest " + feed + " snapshots (" + iso(best_t) + ") are older than " + std::to_string(max_age_sec) + " s";
    return false;
  }
  if(!parse_snapshots(text, out)) {
    why = "unreadable snapshots " + best;
    return false;
  }
  return true;
}

std::map<std::string, Bars> FileMarket::bars(const std::vector<std::string> &symbols, Ts from, Ts now) {
  std::map<std::string, Bars> out;
  if(bars_.empty()) return out;
  cal::Date d0 = cal::to_et(from).date, d1 = cal::to_et(now).date;
  for(auto &sym : symbols) {
    Bars v;
    for(cal::Date d = d0; !(d1 < d); d = add_days(d, 1)) {
      std::string text;
      if(!read_text(bars_ + "/" + day_of(d) + "/" + sym + ".json", text)) continue;
      for(auto &b : parse_bars_json(text))
        if(b.t >= from && b.t + 60 <= now) v.push_back(b);
    }
    if(!v.empty()) out[sym] = v;
  }
  return out;
}

std::map<std::string, std::string> FileMarket::names() {
  std::map<std::string, std::string> out;
  OJ a;
  if(!assets_.empty() && load(assets_, a) && a.is_object())
    for(auto it = a.begin(); it != a.end(); ++it)
      if(it->is_string()) out[it.key()] = it->get<std::string>();
  return out;
}

// ---------------------------------------------------------------- the 1-minute trigger
OJ defaults() {
  return OJ::parse(R"({"pm_trigger_sec": 60, "pm_windows": "04:00-09:30,16:00-20:00",
    "pm_min_move": 0.05, "pm_min_day_move": 0.05, "pm_lookback_min": 10, "pm_volume_x": 3.0, "pm_min_dollars": 25000,
    "pm_min_price": 0, "pm_max_quote_age_min": 15, "pm_candidates_max": 400, "pm_refire_pct": 0.15,
    "pm_refire_min": 10, "pm_max_per_symbol": 3, "pm_skip_funds": true, "pm_moving_min_day": 0.10,
    "pm_moving_min_dollars": 50000, "pm_boats_sec": 300, "pm_boats_min_dollars": 25000,
    "pm_gap_plan": true, "pm_gap_plan_at": "04:01", "pm_gap_plan_top": 8, "pm_gap_min_move": 0.10,
    "pm_gap_min_dollars": 25000, "pm_pick": true, "pm_max_picks_per_hour": 30, "pm_max_fires_per_pass": 5})");
}

Eval evaluate(const Bars &bars, double last, double ref, Ts session_start, Ts now, const OJ &cfg) {
  Eval e;
  if(ref <= 0 || last <= 0) return e;
  double lookback = num(cfg, "pm_lookback_min", 10) * 60;
  Ts wstart = now - static_cast<Ts>(lookback);
  double ref_recent = 0, prior_v = 0, recent_v = 0;
  for(auto &b : bars) {
    if(b.t < session_start) continue;
    double px = b.vw > 0 ? b.vw : b.c;
    e.dollars += b.v * px;
    e.high = std::max(e.high, b.c);
    if(b.t < wstart) {
      ref_recent = b.c;
      prior_v += b.v;
    } else {
      recent_v += b.v;
      e.recent_dollars += b.v * px;
    }
  }
  e.high = std::max(e.high, last);
  if(ref_recent <= 0) ref_recent = ref;   // no print before the lookback: the move is the gap itself
  e.day = last / ref - 1;
  e.recent = last / ref_recent - 1;
  double prior_min = static_cast<double>(wstart - session_start) / 60.0;
  if(prior_min < 5) e.ratio = 99;   // the session just opened: every print is new volume
  else e.ratio = recent_v / std::max(prior_v / prior_min * (lookback / 60.0), 1.0);
  e.trigger = last > 0 && last >= num(cfg, "pm_min_price", 0) && e.day >= num(cfg, "pm_min_day_move", 0.05) &&
              e.recent >= num(cfg, "pm_min_move", 0.05) && e.ratio >= num(cfg, "pm_volume_x", 3.0) &&
              e.recent_dollars >= num(cfg, "pm_min_dollars", 25000);
  e.moving = e.day >= num(cfg, "pm_moving_min_day", 0.10) && e.dollars >= num(cfg, "pm_moving_min_dollars", 50000);
  return e;
}

std::string window_of(const std::string &windows, int minute, const cal::Date &day) {
  const int close = day.y ? cal::close_minute(day) : 16 * 60, end = day.y ? cal::session_end_minute(day, cal::Session::Post) : 20 * 60;
  std::stringstream ss(windows);
  std::string w;
  while(std::getline(ss, w, ',')) {
    size_t d = w.find('-');
    if(d == std::string::npos) continue;
    int a = cal::parse_hhmm(strip(w.substr(0, d))), b = cal::parse_hhmm(strip(w.substr(d + 1)));
    if(a < 0 || b <= a) continue;
    std::string phase = a < 9 * 60 + 30 ? "pre" : a >= 16 * 60 ? "post" : "regular";
    // A446: an early close day (13:00, the after-hours session to 17:00): the post window starts at that close, a regular
    // one ends there; 13:00 to 16:00 was taken as the regular session
    if(phase == "post") a -= 16 * 60 - close, b = std::min(b, end);
    if(phase == "regular") b = std::min(b, close);
    if(a <= minute && minute < b) return phase;
  }
  return "";
}

std::map<std::string, Fired> fired_from(const std::string &pm_triggers, const std::string &day) {
  std::map<std::string, Fired> out;
  std::ifstream in(pm_triggers);
  std::string line;
  while(std::getline(in, line)) {
    OJ f;
    try {
      f = OJ::parse(line);
    } catch(...) {
      continue;
    }
    Ts t = parse_utc(sor(f, "time"));
    std::string sym = sor(f, "symbol");
    if(!t || sym.empty() || et_day(t) != day) continue;
    Fired &x = out[sym];
    x.n = std::max(x.n + 1, static_cast<int>(num(f, "n", 0)));
    x.price = num(f, "last", 0);
    x.t = t;
  }
  return out;
}

bool may_fire(const std::map<std::string, Fired> &fired, const std::string &sym, double last, Ts now, const OJ &cfg) {
  auto it = fired.find(sym);
  if(it == fired.end()) return true;
  const Fired &f = it->second;
  return f.n < static_cast<int>(num(cfg, "pm_max_per_symbol", 3)) && last >= f.price * (1 + num(cfg, "pm_refire_pct", 0.15)) &&
         now - f.t >= static_cast<Ts>(num(cfg, "pm_refire_min", 10) * 60);
}

OJ load_facts(const std::string &path) {
  OJ d;
  if(!load(path, d) || !d.is_object()) return OJ::object();
  const OJ &s = get(d, "symbols");
  return s.is_object() ? s : OJ::object();
}

OJ store_catalyst(const std::string &items_dir, const std::string &sym, const std::string &since, Ts now) {
  OJ best = OJ::object();
  best["score"] = 0.0;
  double top = -10;
  // the old OSA news_for: the stock's items of the last 4 days, newest first (one per id: its last line)
  std::map<std::string, Item> by_id;
  std::vector<std::string> order;
  Ts start = now - 4 * 86400;
  cal::Date d0 = cal::to_et(start).date, d1 = cal::to_et(now).date;
  for(cal::Date d = d0; !(d1 < d); d = add_days(d, 1)) {
    std::ifstream in(items_dir + "/" + day_of(d) + ".jsonl");
    std::string line;
    while(std::getline(in, line)) {
      if(line.find("\"" + sym + "\"") == std::string::npos) continue;
      Item i;
      if(!from_line(line, i) || i.time < start || i.time > now || i.fetched > now) continue;   // a replay: the store at now
      if(!by_id.count(i.id)) order.push_back(i.id);
      by_id[i.id] = i;
    }
  }
  std::vector<const Item *> items;
  for(auto &id : order) items.push_back(&by_id[id]);
  std::stable_sort(items.begin(), items.end(), [](const Item *a, const Item *b) { return a->time > b->time; });
  for(const Item *i : items) {
    std::string t = i->time_text.empty() ? iso(i->time) : i->time_text;
    if(t < since) continue;
    bool only_nasdaq = !i->apis.empty();
    for(auto &a : i->apis)
      if(a != "nasdaq") only_nasdaq = false;
    if(only_nasdaq || i->kind == "halt") continue;   // a volatility halt is not a catalyst
    bool about = false;
    for(auto &x : i->subjects)
      if(x.is_string() && x.get<std::string>() == sym) about = true;
    // A257: no subjects (osa_prod's store writes []): about_by_text on the item's symbols and title; before this the gap
    // plan's catalyst was 0.0 on every entry (12/21, 12/22) with real news in the store
    if(i->subjects.empty()) about = about_by_text(i->symbols, i->title, sym);
    if(!about) continue;
    double sc = 0.5;
    if(i->rating == "explode" || i->rating == "up_lot") sc = 3;
    else if(i->rating == "up_little" && i->rating_rule.find("no rule") == std::string::npos) sc = 2;
    else if(i->kind == "press_release") sc = 1.5;
    if(i->rating_rule == "offering" || i->rating == "dumped") sc = -2;
    if(sc > top) {
      top = sc;
      best["score"] = sc;
      best["title"] = head(i->title, 120);
      best["rating"] = i->rating;
      best["rule"] = i->rating_rule;
      best["time"] = t;
    }
  }
  return best;
}

namespace {

OJ gap_plan(const std::string &root, const std::string &today, Ts now, const OJ &cfg, const std::map<std::string, Snap> &snaps,
            const std::map<std::string, Bars> &bars, const CatalystFn &catalyst, const FloatFn &float_of) {
  struct G {
    std::string sym;
    double ah = 0, on = 0, pre = 0, dollars = 0, last = 0;
    std::vector<std::string> from;
  };
  std::map<std::string, G> g;
  double min_move = num(cfg, "pm_gap_min_move", 0.10), min_dollars = num(cfg, "pm_gap_min_dollars", 25000);
  std::string ah_path = newest(root, "", today, false), on_path = newest(root, "overnight_", today, false);
  std::string since_day = ah_path.empty() ? today : fs::path(ah_path).stem().string();
  auto take = [&](const std::string &path, const std::string &what) {
    OJ doc;
    if(path.empty() || !load(path, doc) || !get(doc, "symbols").is_object()) return;
    for(auto it = doc["symbols"].begin(); it != doc["symbols"].end(); ++it) {
      double mv = fnum(get(it.value(), "max_day")), d = fnum(get(it.value(), "dollars"));
      if(mv < min_move || d < min_dollars) continue;
      G &x = g[it.key()];
      x.sym = it.key();
      (what == "after hours" ? x.ah : x.on) = mv;
      x.dollars = std::max(x.dollars, d);
      x.from.push_back(what);
    }
  };
  take(ah_path, "after hours");
  take(on_path, "overnight");
  // the first premarket prints: up on the previous close (the bars from 04:00 give the dollars)
  for(auto &kv : snaps) {
    const Snap &sn = kv.second;
    bool daily_today = sn.daily_day == today;
    double ref = daily_today ? sn.prev_c : sn.daily_c, last = sn.last;
    if(ref <= 0 || last <= 0 || now - sn.last_t > 900) continue;
    double chg = last / ref - 1;
    double dollars = 0;
    auto b = bars.find(kv.first);
    if(b != bars.end())
      for(auto &x : b->second) dollars += x.v * (x.vw > 0 ? x.vw : x.c);
    if(g.count(kv.first)) {
      G &x = g[kv.first];
      x.pre = chg;
      x.last = last;
      x.dollars = std::max(x.dollars, dollars);
      continue;
    }
    if(chg < min_move || dollars < min_dollars) continue;
    G &x = g[kv.first];
    x.sym = kv.first;
    x.pre = chg;
    x.last = last;
    x.dollars = dollars;
    x.from.push_back("04:00 prints");
  }
  std::vector<OJ> v;
  std::string since = since_day + "T20:00:00Z";   // 15:00 / 16:00 ET of the last session's day
  for(auto &kv : g) {
    G &x = kv.second;
    OJ r = OJ::object();
    r["symbol"] = x.sym;
    r["after_hours"] = std::round(x.ah * 1000) / 1000;
    r["overnight"] = std::round(x.on * 1000) / 1000;
    r["premarket"] = std::round(x.pre * 1000) / 1000;
    r["dollars"] = std::round(x.dollars);
    r["from"] = x.from;
    double cat = 0, flt_pts = 0;
    if(catalyst) {
      OJ c = catalyst(x.sym, since);
      cat = fnum(get(c, "score"));
      r["catalyst"] = c;
    }
    double flt = float_of ? float_of(x.sym) : 0;
    r["float"] = flt > 0 ? OJ(flt) : OJ();
    if(flt > 0) flt_pts = flt < 10e6 ? 2 : flt < 20e6 ? 1.5 : flt < 50e6 ? 1 : 0;
    double liq = std::clamp(std::log10(std::max(x.dollars, 1.0) / 25000.0), 0.0, 3.0);
    // the move that is still live: today's prints when there are some, else the after-hours / overnight high
    double mv = x.pre > 0 ? x.pre : std::max(x.ah, x.on);
    double move_pts = std::min(std::max(mv, 0.0), 1.0) * 2;
    double score = cat + flt_pts + liq + move_pts;
    r["score"] = std::round(score * 100) / 100;
    OJ pts = OJ::object();
    pts["catalyst"] = cat;
    pts["float"] = flt_pts;
    pts["dollars"] = std::round(liq * 100) / 100;
    pts["move"] = std::round(move_pts * 100) / 100;
    r["points"] = pts;
    v.push_back(r);
  }
  std::stable_sort(v.begin(), v.end(), [](const OJ &a, const OJ &b) { return fnum(a["score"]) > fnum(b["score"]); });
  OJ plan = OJ::object();
  plan["day"] = today;
  plan["made"] = iso(now);
  plan["after_hours_file"] = ah_path;
  plan["overnight_file"] = on_path;
  plan["ranked"] = v;
  OJ top = OJ::array();
  for(size_t i = 0; i < v.size() && i < static_cast<size_t>(num(cfg, "pm_gap_plan_top", 8)); i++) top.push_back(v[i]);
  plan["top"] = top;
  write(hot_dir(root) + "/gap_plan/" + today + ".json", py_dumps(plan));
  return plan;
}

void ah_watch(const std::string &root, const std::string &day, const OJ &movers, const std::map<std::string, double> &closes, Ts now) {
  std::string p = watch_dir(root) + "/" + day + ".json";
  OJ doc;
  if(!load(p, doc) || !doc.is_object()) {
    doc = OJ::object();
    doc["day"] = day;
    doc["symbols"] = OJ::object();
  }
  for(auto it = movers.begin(); it != movers.end(); ++it) {
    const OJ &m = it.value();
    OJ &r = doc["symbols"][it.key()];
    if(!r.is_object()) {
      r = OJ::object();
      r["first"] = iso(now);
      r["first_day"] = m["day"];
    }
    r["close"] = m["ref"];
    r["last"] = m["last"];
    r["day"] = m["day"];
    r["max_day"] = std::max(fnum(get(r, "max_day")), fnum(m["day"]));
    r["dollars"] = m["dollars"];
    r["seen"] = iso(now);
  }
  doc["updated"] = static_cast<double>(now);
  write(p, py_dumps(doc));
  int minute = cal::to_et(now).minute;
  std::string cp = watch_dir(root) + "/closes_" + day + ".json";
  std::error_code ec;
  if(!closes.empty() && (!fs::exists(cp, ec) || minute % 10 == 0 || minute >= 19 * 60 + 55)) {
    OJ c = OJ::object();
    for(auto &kv : closes) c[kv.first] = kv.second;
    write(cp, py_dumps(c));
  }
}

void minute_pass(PassResult &out, const std::string &root, Ts now, const OJ &cfg, Market &m, const CatalystFn &cat,
                 const FloatFn &flt, bool bus, bool picks) {
  cal::EtTime e = cal::to_et(now);
  int minute = e.minute;
  std::string phase = window_of(sor(cfg, "pm_windows"), minute, e.date);
  out.phase = phase;
  if(phase.empty()) return;
  std::string today = day_of(e.date);
  int sh = phase == "pre" ? 4 * 60 : phase == "regular" ? 9 * 60 + 30 : cal::close_minute(e.date);
  Ts session_start = cal::from_et(e.date, sh);
  std::string pm_path = hot_dir(root) + "/pm_triggers.jsonl";
  std::map<std::string, Fired> fired = fired_from(pm_path, today);
  std::map<std::string, Snap> snaps;
  if(!m.snapshots("sip", now, snaps, out.error)) return;
  out.scanned = static_cast<long>(snaps.size());
  double min_price = num(cfg, "pm_min_price", 0), min_day = num(cfg, "pm_min_day_move", 0.05);
  double max_age = num(cfg, "pm_max_quote_age_min", 15) * 60;
  struct C {
    std::string sym;
    double last, ref, day;
  };
  std::vector<C> cands;
  std::map<std::string, double> closes;   // the regular close (post) for the overnight scan
  for(auto &kv : snaps) {
    const Snap &sn = kv.second;
    bool daily_today = sn.daily_day == today;
    if(phase == "post" && daily_today && sn.daily_c > 0) closes[kv.first] = sn.daily_c;
    if(!(sn.last > 0) || sn.last < min_price || !sn.last_t || now - sn.last_t > max_age) continue;
    double ref = phase == "post" ? (daily_today ? sn.daily_c : 0) : (daily_today ? sn.prev_c : sn.daily_c);
    if(ref <= 0) continue;
    double day = sn.last / ref - 1;
    if(day < min_day) continue;
    cands.push_back({kv.first, sn.last, ref, day});
  }
  if(truthy(get(cfg, "pm_skip_funds"))) {
    // ETFs, ETNs and leveraged daily funds move with their index, not on a catalyst
    static const std::regex fund("\\b(ETF|ETN|ETFs|Fund|ProShares|Direxion|2X|3X|Daily|Leveraged|Inverse)\\b", std::regex::icase);
    std::map<std::string, std::string> names = m.names();
    cands.erase(std::remove_if(cands.begin(), cands.end(),
                               [&](const C &c) {
                                 auto it = names.find(c.sym);
                                 return it != names.end() && std::regex_search(it->second, fund);
                               }),
                cands.end());
  }
  std::sort(cands.begin(), cands.end(), [](const C &a, const C &b) { return a.day > b.day; });
  size_t cap = static_cast<size_t>(num(cfg, "pm_candidates_max", 400));
  if(cands.size() > cap) cands.resize(cap);
  out.candidates = static_cast<long>(cands.size());
  std::vector<std::string> syms;
  for(auto &c : cands) syms.push_back(c.sym);
  std::map<std::string, Bars> bars = syms.empty() ? std::map<std::string, Bars>() : m.bars(syms, session_start, now);
  OJ movers = OJ::object(), fires = OJ::array();
  for(auto &c : cands) {
    Eval ev = evaluate(bars[c.sym], c.last, c.ref, session_start, now, cfg);
    bool fire = ev.trigger && may_fire(fired, c.sym, c.last, now, cfg);
    if(!(ev.moving || ev.trigger)) continue;
    OJ r = OJ::object();
    r["day"] = round4(ev.day);
    r["last"] = c.last;
    r["ref"] = c.ref;
    r["dollars"] = std::round(ev.dollars);
    r["recent"] = round4(ev.recent);
    r["ratio"] = std::round(ev.ratio * 100) / 100;
    r["recent_dollars"] = std::round(ev.recent_dollars);
    r["high"] = ev.high;
    r["trigger"] = fire;
    movers[c.sym] = r;
    if(fire) {
      Fired &f = fired[c.sym];
      f.n += 1;
      f.price = c.last;
      f.t = now;
      OJ x = r;
      x["symbol"] = c.sym;
      x["phase"] = phase;
      x["time"] = iso(now);
      x["n"] = f.n;
      fires.push_back(x);
    }
  }
  out.movers = movers;
  out.triggers = fires;
  // A474: the stocks moving now, for the news hot list (news_hot_list.h load_movers)
  if(!write(hot_dir(root) + "/movers_1m.json", py_dumps(OJ{{"updated", static_cast<double>(now)}, {"phase", phase}, {"movers", movers}})))
    out.note = "movers_1m.json was not written";
  for(auto &f : fires) append_line(pm_path, py_dumps(f));
  // the fires, the most dollars in the lookback first (worker.h pm_apply)
  std::vector<OJ> v(fires.begin(), fires.end());
  std::stable_sort(v.begin(), v.end(), [](const OJ &a, const OJ &b) { return fnum(a["recent_dollars"]) > fnum(b["recent_dollars"]); });
  auto why_of = [&](const OJ &f) {
    return sor(f, "symbol") + " " + fmt_pct(fnum(f["recent"])) + " in " + fmt("%.0f", num(cfg, "pm_lookback_min", 10)) + " min (" +
           fmt_pct(fnum(f["day"])) + " on the day) on " + fmt("%.1f", std::min(99.0, fnum(f["ratio"]))) + "x volume, " +
           fmt_k(fnum(f["recent_dollars"])) + " traded";
  };
  if(bus) {
    // every fire on the bus (worker.h)
    for(auto &f : v)
      if(publish(root, static_cast<double>(now), "spike", {sor(f, "symbol")}, phase == "post" ? "after_hours" : "pm_trigger", why_of(f),
                 "pm_trigger_1m"))
        out.bus_events++;
  }
  // A197: the hot picks of the fires (fire_picks), at most pm_max_picks_per_hour in any hour, read back from the
  // picks folder (a restart keeps the budget; the old OSA kept it in memory)
  std::vector<OJ> pick_reqs;
  bool pick_on = picks && truthy(get(cfg, "pm_pick"));
  lists::picks::Naive pnow = lists::picks::naive_of(now);
  if(pick_on && !v.empty()) {
    size_t used = lists::picks::adds_since(lists::picks::read_requests(root + "/picks", nullptr), "manual:pm_trigger", pnow, 3600);
    for(auto &sr : fire_picks(fires, cfg, used)) {
      try {
        pick_reqs.push_back(lists::picks::hot_pick(sr.first, sr.second, "pm_trigger", pnow));
      } catch(const std::exception &e) {
        out.picks_error = head(e.what(), 200);
      }
    }
  }
  if(phase == "post") ah_watch(root, today, movers, closes, now);
  std::error_code ec;
  if(phase == "pre" && truthy(get(cfg, "pm_gap_plan")) && minute >= cal::parse_hhmm(sor(cfg, "pm_gap_plan_at")) &&
     !fs::exists(hot_dir(root) + "/gap_plan/" + today + ".json", ec)) {
    out.gap_plan = gap_plan(root, today, now, cfg, snaps, bars, cat, flt);
    std::vector<std::string> syms2;
    std::string l;
    int rank = 0;
    for(auto &r : out.gap_plan["top"]) {
      syms2.push_back(sor(r, "symbol"));
      l += (l.empty() ? "" : "; ") + sor(r, "symbol") + " " + fmt("%.1f", fnum(r["score"]));
      rank++;
      if(!pick_on) continue;
      // A197: every stock of the plan is a hot pick for the day (worker.h pm_apply, pm_pick), source manual:gap_plan
      std::string d = gap_plan_reason(rank, r);
      try {
        pick_reqs.push_back(lists::picks::hot_pick(sor(r, "symbol"), d, "gap_plan", pnow));
      } catch(const std::exception &e) {
        out.picks_error = head(e.what(), 200);
      }
    }
    if(bus && !syms2.empty() &&
       publish(root, static_cast<double>(now), "gap_plan", syms2, "gap_plan", "04:00 gap plan: " + head(l, 280), "pm_gap_plan"))
      out.bus_events++;
  }
  if(!pick_reqs.empty()) {
    try {
      lists::picks::append(root + "/picks", pick_reqs, pnow);
      for(auto &q : pick_reqs) out.picks.push_back(q["ticker"]);
    } catch(const std::exception &e) {
      out.picks_error = head(e.what(), 200);
    }
  }
}

void boats_pass(PassResult &out, const std::string &root, Ts now, const OJ &cfg, Market &m) {
  cal::EtTime e = cal::to_et(now);
  cal::Date evening = e.minute >= 16 * 60 ? e.date : add_days(e.date, -1);
  std::string eday = day_of(evening);
  out.phase = "overnight";
  // the old OSA's worker runs the overnight scan only from 20:00 to 04:00 ET (worker.h run_pm): outside it, wait
  if(e.minute >= 4 * 60 && e.minute < 20 * 60) {
    out.note = "waiting: the overnight session is 20:00-04:00 ET (no boats scan before " + cal::et_iso(cal::from_et(e.date, 20 * 60)) + ")";
    return;
  }
  // no session tonight (Friday 20:00 to Sunday 20:00, the night before a holiday): the overnight venue does not trade,
  // the snapshots job asks nothing, so old snapshots are expected; ok with a "skipped" note
  if(!cal::overnight_open(now)) {
    out.note = "skipped: no overnight session (" + cal::iso(cal::overnight_day(now)) +
               " is not a trading day; the overnight venue trades 20:00-04:00 ET only before a trading day)";
    return;
  }
  // the session's first snapshots come from the market data port's boats job a few minutes after 20:00: until
  // then (at most kBoatsWaitSec) the newest is the last session's, or there is none
  Ts start = cal::from_et(evening, 20 * 60), last_snap = m.newest_snapshot("boats", now);
  if(last_snap >= 0 && last_snap < start && now - start <= kBoatsWaitSec) {
    out.note = "waiting: no boats snapshots since the overnight session began (" + cal::et_iso(start) + ")";
    return;
  }
  std::string cp = newest(root, "closes_", eday, true);
  if(cp.empty()) {
    out.error = "no regular closes saved yet (the after-hours passes write them)";
    return;
  }
  OJ closes;
  if(!load(cp, closes) || !closes.is_object()) {
    out.error = "closes file unreadable: " + cp;
    return;
  }
  std::map<std::string, Snap> snaps;
  if(!m.snapshots("boats", now, snaps, out.error)) return;
  out.scanned = static_cast<long>(snaps.size());
  double min_move = num(cfg, "pm_gap_min_move", 0.10), min_dollars = num(cfg, "pm_boats_min_dollars", 25000);
  OJ movers = OJ::object();
  for(auto &kv : snaps) {
    if(!closes.contains(kv.first)) continue;
    const Snap &sn = kv.second;
    if(sn.last <= 0 || now - sn.last_t > 12 * 3600) continue;
    double ref = fnum(closes[kv.first]);
    double chg = ref > 0 ? sn.last / ref - 1 : 0;
    double dollars = sn.daily_v * (sn.daily_vw > 0 ? sn.daily_vw : sn.last);
    if(sn.daily_t < now - 12 * 3600) dollars = 0;
    if(chg < min_move || dollars < min_dollars) continue;
    OJ r = OJ::object();
    r["close"] = ref;
    r["last"] = sn.last;
    r["day"] = round4(chg);
    r["dollars"] = std::round(dollars);
    movers[kv.first] = r;
  }
  out.movers = movers;
  std::string p = watch_dir(root) + "/overnight_" + eday + ".json";
  OJ doc;
  if(!load(p, doc) || !doc.is_object()) {
    doc = OJ::object();
    doc["evening"] = eday;
    doc["symbols"] = OJ::object();
  }
  for(auto it = movers.begin(); it != movers.end(); ++it) {
    OJ &r = doc["symbols"][it.key()];
    if(!r.is_object()) {
      r = OJ::object();
      r["first"] = iso(now);
    }
    r["close"] = it.value()["close"];
    r["last"] = it.value()["last"];
    r["day"] = it.value()["day"];
    r["max_day"] = std::max(fnum(get(r, "max_day")), fnum(it.value()["day"]));
    r["dollars"] = it.value()["dollars"];
    r["seen"] = iso(now);
  }
  doc["updated"] = static_cast<double>(now);
  write(p, py_dumps(doc));
}

}  // namespace

std::string fire_reason(const OJ &f, const OJ &cfg) {
  return "1-min trigger: " + sor(f, "symbol") + " " + fmt_pct(fnum(get(f, "recent"))) + " in " + fmt("%.0f", num(cfg, "pm_lookback_min", 10)) +
         " min (" + fmt_pct(fnum(get(f, "day"))) + " on the day) on " + fmt("%.1f", std::min(99.0, fnum(get(f, "ratio")))) + "x volume, " +
         fmt_k(fnum(get(f, "recent_dollars"))) + " traded";
}

std::vector<std::pair<std::string, std::string>> fire_picks(const OJ &fires, const OJ &cfg, size_t used_last_hour) {
  std::vector<std::pair<std::string, std::string>> out;
  if(!truthy(get(cfg, "pm_pick")) || !fires.is_array()) return out;
  std::vector<OJ> v(fires.begin(), fires.end());
  std::stable_sort(v.begin(), v.end(), [](const OJ &a, const OJ &b) { return fnum(get(a, "recent_dollars")) > fnum(get(b, "recent_dollars")); });
  double per_pass = num(cfg, "pm_max_fires_per_pass", 5), per_hour = num(cfg, "pm_max_picks_per_hour", 30);
  size_t used = used_last_hour;
  for(size_t i = 0; i < v.size(); i++) {
    if(sor(v[i], "phase") == "post") continue;   // the after-hours watch: no pick (it still counts in i, as the old OSA's loop)
    if(!(static_cast<double>(i) < per_pass) || !(static_cast<double>(used) < per_hour)) continue;
    used++;
    out.push_back({sor(v[i], "symbol"), fire_reason(v[i], cfg)});
  }
  return out;
}

std::string gap_plan_reason(int rank, const OJ &r) {
  std::string d = "gap plan #" + std::to_string(rank) + " (score " + fmt("%.1f", fnum(get(r, "score"))) + "): AH " +
                  fmt_pct(fnum(get(r, "after_hours"))) + ", overnight " + fmt_pct(fnum(get(r, "overnight"))) + ", 04:00 " +
                  fmt_pct(fnum(get(r, "premarket"))) + ", " + fmt_k(fnum(get(r, "dollars")));
  if(truthy(get(r, "float"))) d += ", float " + fmt("%.1f", fnum(get(r, "float")) / 1e6) + "M";
  std::string t = sor(get(r, "catalyst"), "title");
  if(!t.empty()) d += ", news: " + head(t, 80);
  return d;
}

PassResult pass(const std::string &root, Ts now, const OJ &cfg, const std::string &kind, Market &m, const CatalystFn &cat,
                const FloatFn &flt, bool bus, bool picks) {
  PassResult out;
  out.kind = kind;
  try {
    if(kind == "boats") boats_pass(out, root, now, cfg, m);
    else minute_pass(out, root, now, cfg, m, cat, flt, bus, picks);
  } catch(const std::exception &e) {
    out.error = head(e.what(), 300);
  }
  return out;
}

// ---------------------------------------------------------------- the runner detector
OJ runner_defaults() {
  return OJ::parse(R"({"min_gain_pct": 10.0, "min_score": 3, "low_float": 20e6, "max_candidates": 60, "hot_hours": 2.0})");
}

std::string session_phase(Ts now) {
  cal::EtTime e = cal::to_et(now);
  return e.minute < 9 * 60 + 30 ? "pre" : e.minute >= cal::close_minute(e.date) ? "post" : "regular";
}

namespace {
bool regular_minute(int m, const cal::Date &d) { return m >= 9 * 60 + 30 && m < cal::close_minute(d); }
OJ upside(double last, const OJ &facts) {
  const OJ &h = get(facts, "high52_pct");
  if(h.is_null() || last <= 0 || !(-1 < fnum(h) && fnum(h) <= 0)) return OJ();
  const OJ &p = get(facts, "price");
  if(!truthy(p)) return OJ();
  double high_then = fnum(p) / (1 + fnum(h));
  if(!(high_then != 0)) return OJ();
  return py_round((high_then / last - 1) * 100, 1);
}
}  // namespace

OJ runner_score(const Bars &bars, Ts now, const OJ &facts, const OJ &news, bool halted, const OJ &s) {
  if(bars.empty()) return OJ();
  cal::Date today_d = cal::to_et(now).date;
  std::vector<const Bar *> today, before;
  std::vector<int> tmin, bmin;
  for(auto &b : bars) {
    cal::EtTime e = cal::to_et(b.t);
    if(e.date == today_d) today.push_back(&b), tmin.push_back(e.minute);
    else if(e.date < today_d) before.push_back(&b), bmin.push_back(e.minute);
  }
  if(today.empty()) return OJ();
  double prev_close;
  const Bar *last_reg = nullptr;
  for(size_t i = 0; i < before.size(); i++)
    if(regular_minute(bmin[i], cal::to_et(before[i]->t).date)) last_reg = before[i];
  if(last_reg) prev_close = last_reg->c;
  else prev_close = !before.empty() ? before.back()->c : today.front()->o;
  std::string phase = session_phase(now);
  if(phase == "post") {
    const Bar *lr = nullptr;
    for(size_t i = 0; i < today.size(); i++)
      if(regular_minute(tmin[i], today_d)) lr = today[i];
    if(lr) prev_close = lr->c;
  }
  double last = today.back()->c;
  double gain = prev_close > 0 ? (last / prev_close - 1) * 100 : 0.0;
  std::vector<double> vol;
  for(auto *b : today) vol.push_back(std::isnan(b->v) ? 0.0 : b->v);
  double session_volume = 0;
  for(double x : vol) session_volume += x;
  int pts = 0;
  std::vector<std::string> why;
  std::string rating = sor(news, "rating");
  if(rating == "explode") pts += 2, why.push_back("explode news");
  else if(rating == "up_lot") pts += 1, why.push_back("up_lot news");
  double l15 = 0;
  for(size_t i = vol.size() - std::min<size_t>(15, vol.size()); i < vol.size(); i++) l15 += vol[i];
  double per15 = session_volume / std::max(1.0, static_cast<double>(vol.size()) / 15.0);
  const OJ &avg = get(facts, "avg_volume");
  if((vol.size() >= 30 && l15 >= 2 * per15 && 2 * per15 > 0) || (truthy(avg) && session_volume >= fnum(avg)))
    pts += 1, why.push_back("volume surge");
  if(today.size() >= 31) {
    size_t n = today.size();
    double recent = today[n - 1]->c / today[n - 16]->c - 1;
    double earlier = today[n - 16]->c / today[n - 31]->c - 1;
    if(recent > 0 && recent > earlier) pts += 1, why.push_back("accelerating (" + fmt("%+.1f", recent * 100) + "% in 15 min)");
  }
  const OJ &flt = get(facts, "float_shares");
  if(truthy(flt) && fnum(flt) < num(s, "low_float", 20e6)) pts += 1, why.push_back("low float " + fmt("%.1f", fnum(flt) / 1e6) + "M");
  if(halted && last > prev_close) pts += 1, why.push_back("up-halt");
  std::string reasons;
  for(size_t i = 0; i < why.size(); i++) reasons += (i ? "; " : "") + why[i];
  OJ o = OJ::object();
  o["Ticker"] = OJ();
  o["Runner_Score"] = pts;
  o["Runner_Reasons"] = reasons;
  o["Gain_Pct"] = py_round(gain, 2);
  o["Last"] = py_round(last, 4);
  o["Prev_Close"] = py_round(prev_close, 4);
  o["Session_Volume"] = session_volume;
  o["Volume"] = session_volume;
  o["Gainer_Change"] = py_round(gain / 100, 4);
  o["Phase"] = phase;
  o["Upside_Pct"] = upside(last, facts);
  o["runner"] = gain >= num(s, "min_gain_pct", 10) && pts >= num(s, "min_score", 3);
  return o;
}

RunnerInputs runner_inputs(const std::string &items_dir, Ts now, const OJ &s) {
  RunnerInputs in;
  Ts start = now - static_cast<Ts>(num(s, "hot_hours", 2.0) * 3600);
  cal::Date today = cal::to_et(now).date;
  std::vector<Item> strong;
  std::set<std::string> halts;
  for(cal::Date d = cal::to_et(start).date; !(today < d); d = add_days(d, 1)) {
    std::ifstream f(items_dir + "/" + day_of(d) + ".jsonl");
    std::string line;
    while(std::getline(f, line)) {
      Item i;
      if(!from_line(line, i) || i.fetched > now) continue;   // a replay: the store at now
      if(i.kind == "halt" && d == today && i.time <= now)
        for(auto &x : i.symbols) halts.insert(x);
      if((i.rating == "explode" || i.rating == "up_lot") && i.time >= start && i.time <= now) strong.push_back(i);
    }
  }
  std::stable_sort(strong.begin(), strong.end(), [](const Item &a, const Item &b) { return a.time < b.time; });
  // the old OSA read the hot list newest first: the order is the newest item's, the item kept the oldest one's
  std::map<std::string, OJ> hot;
  std::vector<std::string> order;
  for(auto it = strong.rbegin(); it != strong.rend(); ++it) {
    std::vector<std::string> syms;
    for(auto &x : it->subjects)
      if(x.is_string()) syms.push_back(x.get<std::string>());
    if(syms.empty()) syms = it->symbols;
    std::reverse(syms.begin(), syms.end());   // one hot list entry per symbol, read from the end
    for(auto &sym : syms) {
      if(!hot.count(sym)) order.push_back(sym);
      OJ e = OJ::object();
      e["rating"] = it->rating;
      e["title"] = it->title;
      e["published"] = it->time_text.empty() ? iso(it->time) : it->time_text;
      hot[sym] = e;
    }
  }
  for(auto &sym : order) in.hot.push_back({sym, hot[sym]});
  in.halts.assign(halts.begin(), halts.end());
  return in;
}

std::set<std::string> runner_spikes_sent(const std::string &root, Ts now) {
  std::set<std::string> out;
  cal::Date day = cal::to_et(now).date;
  std::ifstream f(root + "/news/bus/events.jsonl");
  std::string line;
  while(std::getline(f, line)) {
    if(line.find("runner_detector") == std::string::npos) continue;   // most lines: no parse
    OJ e = OJ::parse(line, nullptr, false);
    if(!e.is_object() || sor(e, "kind") != "spike" || sor(e, "source") != "runner_detector" || !e["ts"].is_number()) continue;
    if(!(cal::to_et(static_cast<Ts>(e["ts"].get<double>())).date == day)) continue;
    if(e["symbols"].is_array())
      for(const OJ &s : e["symbols"])
        if(s.is_string()) out.insert(s.get<std::string>());
  }
  return out;
}

OJ detect_runners(const std::string &root, const RunnerInputs &in, const OJ &facts, const OJ &settings, Market &m, double now,
                  bool bus) {
  OJ s = runner_defaults();
  if(settings.is_object())
    for(auto it = settings.begin(); it != settings.end(); ++it) s[it.key()] = it.value();
  Ts tnow = static_cast<Ts>(now);
  auto t0 = std::chrono::steady_clock::now();
  std::vector<std::string> all, cands;
  std::map<std::string, OJ> hot;
  for(auto &h : in.hot) all.push_back(h.first), hot[h.first] = h.second;
  for(auto &h : in.halts) all.push_back(h);
  std::set<std::string> seen, halted(in.halts.begin(), in.halts.end());
  for(auto &c : all)
    if(seen.insert(c).second) cands.push_back(c);
  size_t mc = static_cast<size_t>(num(s, "max_candidates", 60));
  if(cands.size() > mc) cands.resize(mc);
  // 2 sessions of 1 minute bars: today's and the trading day before's, from 04:00 ET
  cal::Date d = cal::to_et(tnow).date, prev = add_days(d, -1);
  while(!cal::is_trading_day(prev)) prev = add_days(prev, -1);
  std::map<std::string, Bars> bars;
  std::string error;
  try {
    bars = m.bars(cands, cal::from_et(prev, 4 * 60), tnow);
  } catch(const std::exception &e) {
    error = head(std::string("Exception: ") + e.what(), 200);
  }
  std::vector<OJ> runners;
  long looked = 0;
  for(auto &sym : cands) {
    auto bi = bars.find(sym);
    auto hi = hot.find(sym);
    OJ read = runner_score(bi == bars.end() ? Bars() : bi->second, tnow, get(facts, sym.c_str()), hi == hot.end() ? OJ() : hi->second,
                           halted.count(sym) > 0, s);
    if(read.is_null()) continue;
    looked += 1;
    read["Ticker"] = sym;
    if(hi != hot.end()) {
      read["News_Hot_Rating"] = sor(hi->second, "rating");
      read["News_Hot_Title"] = sor(hi->second, "title");
      read["News_Hot_Time"] = sor(hi->second, "published");
    }
    bool is_runner = read["runner"].get<bool>();
    read.erase("runner");
    if(is_runner) runners.push_back(read);
  }
  std::stable_sort(runners.begin(), runners.end(), [](const OJ &a, const OJ &b) {
    int sa = a["Runner_Score"].get<int>(), sb = b["Runner_Score"].get<int>();
    if(sa != sb) return sa > sb;
    return fnum(a["Gain_Pct"]) > fnum(b["Gain_Pct"]);
  });
  OJ doc = OJ::object();
  doc["time"] = now;
  doc["at"] = iso(tnow);
  doc["phase"] = session_phase(tnow);
  doc["candidates"] = static_cast<long>(cands.size());
  doc["with_bars"] = looked;
  doc["runners"] = runners;
  doc["seconds"] = py_round(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), 2);
  doc["error"] = error;
  write(hot_dir(root) + "/runners.json", py_dumps_indent1(doc));
  if(bus) {   // A206: each runner on the bus once a day, highest score first (the order of the list)
    std::set<std::string> sent = runner_spikes_sent(root, tnow);
    for(const OJ &r : runners) {
      std::string sym = sor(r, "Ticker");
      if(sym.empty() || !sent.insert(sym).second) continue;
      publish(root, now, "spike", {sym}, "runner", sym + ": a runner (volume and price spike)", "runner_detector");
    }
  }
  return doc;
}

// ---------------------------------------------------------------- the CLI
int hot_main(const std::string &prod_root, const std::string &jobs, const std::map<std::string, std::string> &opt,
             const std::vector<std::string> &pos, const std::string &repo_dir) {
  auto o = [&](const char *k) {
    auto it = opt.find(k);
    return it == opt.end() ? std::string() : it->second;
  };
  std::string kind = pos.empty() ? "" : pos[0];
  if(kind == "list") {   // A155: the hot list from osa_prod's store (news_hot_list.h)
    Ts at = o("--at").empty() ? static_cast<Ts>(std::time(nullptr)) : static_cast<Ts>(std::atof(o("--at").c_str()));
    WakePickSettings w;
    HotListSettings hs;   // the re-check of the reaction watches: etc/news_hot.json "recheck" (off as shipped)
    std::string why;
    if(!load_wake_settings(prod_root, repo_dir, w, why, &hs)) {
      std::cerr << "news hot list: " << why << "\n";
      return 2;
    }
    return hot_list_main(prod_root, jobs, opt.count("--live") > 0, o("--items"), o("--facts"), o("--out"), at, w, hs, o("--bars"));
  }
  if(kind != "minute" && kind != "boats" && kind != "runners") {
    std::cerr << "usage: osa_services news hot minute|boats|runners [--recorded DIR | --live] [--at EPOCH] [--out DIR]\n"
                 "       osa_services news hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]\n";
    return 64;
  }
  bool live = opt.count("--live") > 0;
  std::string rec = o("--recorded");
  if(live == !rec.empty()) {
    std::cerr << "news hot: give --recorded DIR (recorded quotes) or --live\n";
    return 64;
  }
  std::string osa = std::getenv("OSA_DATA") ? std::getenv("OSA_DATA") : "";
  if(live) {
    std::string why, job = "news_hot_" + kind;
    if(!osa_owns_feeds(prod_root, why)) {   // one producer per file: the old OSA's hot worker writes them until the takeover
      std::cerr << "news hot refused: " << why << "\n";
      return 2;
    }
    J j;
    bool on = false;
    if(read_json(jobs, j) && j.contains("jobs"))
      for(auto &x : j["jobs"])
        if(x.value("name", "") == job) on = x.value("enabled", false);
    if(!on) {
      std::cerr << "news hot is disabled: the job " << job << " is not enabled in " << jobs << "\n";
      return 2;
    }
  }
  // recorded: DIR/bars/<day>/<SYM>.json, DIR/snapshots/<feed>/<epoch>.json, DIR/assets.json, DIR/items (a store),
  // DIR/facts.json; live: the market data port's files under the output root (market/snapshots/<feed>/,
  // market/snapshots/assets.json, the bars1m cache; the old OSA's bars1m cache, read only, when osa_prod has none yet), osa_prod's store
  std::string out_root = read_output_root(prod_root).root;
  std::string bars1m = out_root + "/var/osa_sip/cache/bars1m";
  std::error_code bec;
  if(live && !fs::is_directory(bars1m, bec) && !osa.empty()) bars1m = osa + "/var/osa_sip/cache/bars1m";
  FileMarket m(live ? bars1m : rec + "/bars", live ? out_root + "/market/snapshots" : rec + "/snapshots",
               live ? out_root + "/market/snapshots/assets.json" : rec + "/assets.json");
  if(live) m.max_age_sec = 600;
  std::string items = live ? prod_root + "/news/items" : rec + "/items";
  std::string facts_path = live ? prod_root + "/news/facts/facts.json" : rec + "/facts.json";
  std::error_code ec;
  if(live && !fs::exists(facts_path, ec) && !osa.empty()) facts_path = osa + "/news/facts/facts.json";
  OJ facts = load_facts(facts_path);
  OJ settings = OJ::object();
  OJ ov;
  if(load(prod_root + "/news/hot_settings.json", ov) && ov.is_object()) settings = ov;
  std::string root = o("--out").empty() ? read_output_root(prod_root).root : o("--out");
  double now = o("--at").empty() ? static_cast<double>(std::time(nullptr)) : std::atof(o("--at").c_str());
  Ts tnow = static_cast<Ts>(now);
  if(kind == "runners") {
    OJ doc = detect_runners(root, runner_inputs(items, tnow, settings), facts, settings, m, now);
    std::cout << J{{"at", sor(doc, "at")}, {"candidates", doc["candidates"]}, {"with_bars", doc["with_bars"]},
                   {"runners", doc["runners"].size()}, {"error", sor(doc, "error")}}
                     .dump()
              << "\n";
    return 0;
  }
  OJ cfg = defaults();
  for(auto it = settings.begin(); it != settings.end(); ++it) cfg[it.key()] = it.value();
  CatalystFn cat = [&](const std::string &sym, const std::string &since) { return store_catalyst(items, sym, since, tnow); };
  FloatFn flt = [&](const std::string &sym) {
    const OJ &f = get(get(facts, sym.c_str()), "float_shares");
    return f.is_number() ? f.get<double>() : 0.0;
  };
  // the hot picks (A197) only from a live pass: a replay writes none (the old OSA's shadow worker added none)
  PassResult r = pass(root, tnow, cfg, kind, m, cat, flt, true, live);
  J ans{{"kind", r.kind}, {"phase", r.phase}, {"scanned", r.scanned}, {"candidates", r.candidates},
        {"movers", r.movers.size()}, {"triggers", r.triggers.size()}, {"gap_plan", !r.gap_plan.is_null()},
        {"bus_events", r.bus_events}, {"error", r.error}, {"note", r.note}};
  if(!r.picks.empty()) ans["picks"] = J(r.picks);
  if(!r.picks_error.empty()) ans["picks_error"] = r.picks_error;
  // 12/24 04:00:15: the minute pass ran before the day's first snapshot (the newest was the evening's): in the first
  // kFirstSnapshotGraceMin minutes of the pre-market that is a wait, not a failure; after them a stale snapshot fails
  if(!r.error.empty() && live && kind == "minute" && cal::before_first_input(tnow, std::max<Ts>(0, m.newest_snapshot("sip", tnow)), kFirstSnapshotGraceMin)) {
    ans["waiting"] = "the day's first sip snapshot is not in yet (" + r.error + ")";
    ans["error"] = "";
    std::cout << ans.dump() << "\n";
    return 0;
  }
  std::cout << ans.dump() << "\n";
  return r.error.empty() ? 0 : 1;
}

}  // namespace osa::news::hot
