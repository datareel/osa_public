// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_plans.h"

#include "hold_facts.h"

#include <memory>
#include <mutex>
#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <sstream>

namespace fs = std::filesystem;

namespace osa {

namespace {

bool time_field(const J &j, const char *k, Ts &out, bool optional) {
  if(!j.contains(k) || j[k].is_null() || (j[k].is_string() && j[k].get<std::string>().empty())) {
    out = 0;
    return optional;
  }
  return j[k].is_string() && cal::parse_time(j[k].get<std::string>(), out);
}

bool price_field(const J &j, const char *k, Px &out) {
  if(!j.contains(k) || !j[k].is_number()) return false;
  double d = j[k].get<double>();
  if(!std::isfinite(d) || d <= 0) return false;
  out = px(d);
  return true;
}

double num_or(const J &j, const char *k, double d) {
  return j.contains(k) && j[k].is_number() ? j[k].get<double>() : d;
}

std::string str_or(const J &j, const char *k) {
  return j.contains(k) && j[k].is_string() ? j[k].get<std::string>() : std::string();
}

long long mtime_ns(const std::string &p) {
  struct stat st {};
  if(::stat(p.c_str(), &st) != 0) return -1;
  return static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
}

}  // namespace

Ts hold_no_end() { return cal::from_et(cal::Date{2099, 12, 31}, 960); }

std::string hold_stop_check(const J &v) {
  if(!v.is_string()) return "";
  const std::string &s = v.get_ref<const std::string &>();
  return s == "every_bar" ? "low" : s == "week_end" ? "weekly_close" : "";
}

bool parse_hold_plan(const J &j, HoldPlan &p, std::string *why) {
  auto bad = [&](const std::string &w) {
    if(why) *why = (j.is_object() && j.contains("id") && j["id"].is_string() ? j["id"].get<std::string>() + ": " : "") + w;
    return false;
  };
  if(!j.is_object()) return bad("a plan must be an object");
  HoldPlan x;
  x.id = str_or(j, "id");
  x.symbol = str_or(j, "product");
  if(x.id.empty() || x.symbol.empty()) return bad("no id or product");
  x.model = str_or(j, "model");
  x.ai = str_or(j, "source") == "ai";
  x.manual = j.contains("manual") && j["manual"].is_boolean() && j["manual"].get<bool>();
  x.is_short = x.ai && str_or(j, "side") == "short";
  if(x.is_short) x.borrow = str_or(j, "borrow");
  const bool own_levels = x.ai || x.manual;   // the stop and the targets are optional
  if(!time_field(j, "issued", x.issued, false)) return bad("issued is not a time");
  if(!time_field(j, "entry_by", x.entry_by, false)) return bad("entry_by is not a time");
  if(!time_field(j, "max_hold", x.max_hold, false)) return bad("max_hold is not a time");
  if(!time_field(j, "time_stop", x.time_stop, true)) return bad("time_stop is not a time");
  if(!time_field(j, "closed", x.closed, true)) return bad("closed is not a time");
  if(!price_field(j, "entry_high", x.entry_high)) return bad("no entry_high");
  if(!price_field(j, "stop", x.stop) && !(own_levels && (!j.contains("stop") || j["stop"].is_null() || (j["stop"].is_number() && j["stop"].get<double>() == 0))))
    return bad("no stop");
  price_field(j, "entry_low", x.entry_low);
  x.score = num_or(j, "score", 0);
  x.rating = str_or(j, "rating");
  x.entry_weight = num_or(j, "entry_weight", 0.5);
  if(!(x.entry_weight > 0 && x.entry_weight <= 1)) return bad("entry_weight must be over 0 and at most 1");
  if(j.contains("adds") && j["adds"].is_array())
    for(const J &a : j["adds"]) {
      HoldAdd ad;
      if(!price_field(a, "price", ad.price)) return bad("an add has no price");
      ad.weight = num_or(a, "weight", 0);
      if(!(ad.weight > 0 && ad.weight <= 1)) return bad("an add weight must be over 0 and at most 1");
      x.adds.push_back(ad);
    }
  if(!own_levels && (!j.contains("targets") || !j["targets"].is_array() || j["targets"].empty())) return bad("no targets");
  if(j.contains("targets") && j["targets"].is_array())
  for(const J &t : j["targets"]) {
    HoldTarget tg;
    if(!price_field(t, "price", tg.price) && !(x.ai && t.is_object() && num_or(t, "price", -1) == 0)) return bad("a target has no price");   // 0: a target the AI took away
    tg.part = num_or(t, "part", 1);
    if(!(tg.part > 0 && tg.part <= 1)) return bad("a target part must be over 0 and at most 1");
    x.targets.push_back(tg);
  }
  x.stop_rule = str_or(j, "stop_rule");
  x.breakeven_after = j.contains("breakeven_after") && !j["breakeven_after"].is_null() &&
                      !(j["breakeven_after"].is_number() && j["breakeven_after"].get<double>() == 0) &&
                      !(j["breakeven_after"].is_boolean() && !j["breakeven_after"].get<bool>());
  x.status = str_or(j, "status");
  x.close_reason = str_or(j, "close_reason");
  if(x.is_short ? x.stop > 0 && x.stop <= x.entry_high : x.stop >= x.entry_high)
    return bad(x.is_short ? "the stop of a short is not over its entry" : "the stop is not under entry_high");
  if(x.ai) {
    double sh = num_or(j, "shares", 0);
    x.shares = std::isfinite(sh) && sh > 0 ? static_cast<Qty>(std::min(sh, 1e9)) : 0;
    double dl = num_or(j, "dollars", 0);
    x.dollars_size = std::isfinite(dl) && dl > 0 ? dl : 0;
    x.setup = str_or(j, "setup");
    x.reason = str_or(j, "reason");
  }
  if(x.manual) {
    double sh = num_or(j, "shares", 0);
    if(!(std::isfinite(sh) && sh >= 1 && sh <= 1e9 && sh == std::floor(sh))) return bad("a manual ticket needs whole shares >= 1");
    x.shares = static_cast<Qty>(sh);
    x.reason = str_or(j, "reason");
  }
  if(j.contains("splits") && j["splits"].is_array())
    for(const J &d : j["splits"])
      if(d.is_string()) x.splits.push_back(d.get<std::string>());
  p = x;
  return true;
}

bool split_hold_plan(HoldPlan &p, const Split &s) {
  if(!s.ok() || p.symbol != s.symbol || cal::iso(cal::to_et(p.issued).date) >= s.ex_date) return false;
  if(std::find(p.splits.begin(), p.splits.end(), s.ex_date) != p.splits.end()) return false;
  p.entry_low = split_px(p.entry_low, s);
  p.entry_high = split_px(p.entry_high, s);
  p.stop = split_px(p.stop, s);
  for(HoldAdd &a : p.adds) a.price = split_px(a.price, s);
  for(HoldTarget &t : p.targets) t.price = split_px(t.price, s);
  if(p.shares > 0) p.shares = std::max<Qty>(split_qty(p.shares, s), 1);
  p.splits.push_back(s.ex_date);
  return true;
}

J hold_plan_json(const HoldPlan &p) {
  J adds = J::array(), targets = J::array();
  for(const HoldAdd &a : p.adds) adds.push_back(J{{"price", dollars(a.price)}, {"weight", a.weight}});
  for(const HoldTarget &t : p.targets) targets.push_back(J{{"price", dollars(t.price)}, {"part", t.part}});
  J j{{"id", p.id},
      {"model", p.model},
      {"product", p.symbol},
      {"issued", cal::et_iso(p.issued)},
      {"score", p.score},
      {"entry_high", dollars(p.entry_high)},
      {"entry_by", cal::et_iso(p.entry_by)},
      {"entry_weight", p.entry_weight},
      {"adds", adds},
      {"stop", dollars(p.stop)},
      {"stop_rule", p.stop_rule},
      {"targets", targets},
      {"time_stop", p.time_stop ? J(cal::et_iso(p.time_stop)) : J(nullptr)},
      {"max_hold", cal::et_iso(p.max_hold)},
      {"breakeven_after", p.breakeven_after ? J(1) : J(nullptr)},
      {"status", p.status},
      {"closed", p.closed ? J(cal::et_iso(p.closed)) : J(nullptr)},
      {"close_reason", p.close_reason}};
  if(p.entry_low) j["entry_low"] = dollars(p.entry_low);
  if(!p.rating.empty()) j["rating"] = p.rating;
  if(p.ai) {
    j["source"] = "ai";
    if(p.is_short) j["side"] = "short";
    if(!p.borrow.empty()) j["borrow"] = p.borrow;
    j["stop"] = p.stop ? J(dollars(p.stop)) : J(nullptr);
    if(p.shares) j["shares"] = p.shares;
    if(p.dollars_size > 0) j["dollars"] = p.dollars_size;
    j["setup"] = p.setup;
    j["reason"] = p.reason;
  }
  if(p.manual) {
    j["manual"] = true;
    j["shares"] = p.shares;
    j["reason"] = p.reason;
  }
  if(!p.splits.empty()) j["splits"] = p.splits;
  return j;
}

std::vector<HoldPlan> parse_plan_book(const J &book, std::vector<std::string> *errors) {
  std::vector<HoldPlan> out;
  auto one = [&](const J &j) {
    HoldPlan p;
    std::string why;
    if(parse_hold_plan(j, p, &why)) out.push_back(p);
    else if(errors) errors->push_back(why);
  };
  if(!book.is_object()) return out;
  if(book.contains("active") && book["active"].is_object())
    for(const J &p : book["active"]) one(p);
  if(book.contains("closed") && book["closed"].is_array())
    for(const J &p : book["closed"]) one(p);
  return out;
}

Bar daily_bar(const cal::Date &d, double o, double h, double l, double c, std::int64_t v) {
  return Bar{cal::from_et(d, 570), px(o), px(h), px(l), px(c), v};
}

std::map<std::string, Bar> parse_daily_rows(const J &rows) {
  std::map<std::string, Bar> out;
  if(!rows.is_array()) return out;
  for(const J &r : rows) {
    if(!r.is_array() || r.size() < 5 || !r[0].is_string()) continue;
    cal::Date d;
    if(!cal::parse_date(r[0].get<std::string>(), d)) continue;
    bool ok = true;
    for(int i = 1; i <= 4; i++) ok = ok && r[i].is_number() && r[i].get<double>() > 0;
    if(!ok) continue;
    std::int64_t v = r.size() > 5 && r[5].is_number() ? static_cast<std::int64_t>(r[5].get<double>()) : 0;
    out[cal::iso(d)] = daily_bar(d, r[1].get<double>(), r[2].get<double>(), r[3].get<double>(), r[4].get<double>(), v);
  }
  return out;
}

std::map<std::string, Bar> parse_daily_csv(const std::string &text) {
  std::map<std::string, Bar> out;
  std::istringstream in(text);
  std::string line;
  std::vector<std::string> head;
  auto split = [](const std::string &s) {
    std::vector<std::string> v;
    std::string cur;
    for(char c : s) {
      if(c == ',') {
        v.push_back(cur);
        cur.clear();
      } else if(c != '\r') {
        cur += c;
      }
    }
    v.push_back(cur);
    return v;
  };
  if(!std::getline(in, line)) return out;
  head = split(line);
  auto col = [&](const char *n) {
    auto it = std::find(head.begin(), head.end(), n);
    return it == head.end() ? -1 : static_cast<int>(it - head.begin());
  };
  int cd = col("Date"), co = col("Open"), ch = col("High"), cl = col("Low"), cc = col("Close"), cv = col("Volume");
  if(cd < 0 || co < 0 || ch < 0 || cl < 0 || cc < 0) return out;
  while(std::getline(in, line)) {
    std::vector<std::string> f = split(line);
    int need = std::max({cd, co, ch, cl, cc});
    if(static_cast<int>(f.size()) <= need) continue;
    cal::Date d;
    if(!cal::parse_date(f[cd], d)) continue;
    char *e = nullptr;
    double o = std::strtod(f[co].c_str(), &e), h = std::strtod(f[ch].c_str(), &e), l = std::strtod(f[cl].c_str(), &e),
           c = std::strtod(f[cc].c_str(), &e);
    if(!(o > 0 && h > 0 && l > 0 && c > 0)) continue;
    std::int64_t v = cv >= 0 && cv < static_cast<int>(f.size()) ? static_cast<std::int64_t>(std::strtod(f[cv].c_str(), &e)) : 0;
    out[cal::iso(d)] = daily_bar(d, o, h, l, c, v);
  }
  return out;
}

static std::shared_ptr<FeedBars> shared_feed(const std::string &osa_data) {
  static std::mutex lock;
  static std::map<std::string, std::weak_ptr<FeedBars>> open;   // closed with the last source that uses it
  std::lock_guard<std::mutex> hold(lock);
  std::shared_ptr<FeedBars> f = open[osa_data].lock();
  if(!f) open[osa_data] = f = std::make_shared<FeedBars>(osa_data);
  return f;
}

OsaHoldSource::OsaHoldSource(std::string osa_data, std::string model, std::string osa_core)
    : osa_(std::move(osa_data)), model_(std::move(model)), feed_(shared_feed(osa_)) {
  fs::path root = osa_core.empty() ? fs::path(osa_) : fs::path(osa_) / "cores" / "hold" / model_ / osa_core;
  plans_ = (root / "screeners" / model_ / "reports" / (model_ + "_plans.json")).string();
}

bool OsaHoldSource::plans(std::vector<HoldPlan> &out, std::string *why) {
  J book;
  if(!read_json(plans_, book, why)) return false;
  if(!book.is_object() || !book.contains("active")) {
    if(why) *why = plans_ + ": not a plan book (no \"active\")";
    return false;
  }
  out = parse_plan_book(book);
  return true;
}

J OsaHoldSource::facts(const std::set<std::string> &symbols) {
  return hold_file_facts(osa_, fs::path(plans_).parent_path().string(), model_, symbols);
}

void OsaHoldSource::load_latest() {
  std::string p = (fs::path(osa_) / "var" / "osa_hold" / model_ / "bars_latest.json").string();
  long long mt = mtime_ns(p);
  if(mt == latest_mtime_) return;
  latest_mtime_ = mt;
  latest_.clear();
  J j;
  if(mt < 0 || !read_json(p, j) || !j.is_object() || !j.contains("1d") || !j["1d"].is_object()) return;
  for(auto it = j["1d"].begin(); it != j["1d"].end(); ++it) latest_[it.key()] = parse_daily_rows(it.value());
}

bool OsaHoldSource::bar(const std::string &symbol, const cal::Date &day, Bar &out) {
  load_latest();
  std::string d = cal::iso(day);
  auto it = latest_.find(symbol);
  if(it != latest_.end()) {
    auto b = it->second.find(d);
    if(b != it->second.end()) {
      out = b->second;
      return true;
    }
  }
  // the symbol's newest all_stocks bars CSV (the file names sort by their stamp)
  std::string best;
  std::error_code ec;
  std::string prefix = symbol + "_bars_";
  for(const auto &e : fs::directory_iterator(fs::path(osa_) / "all_stocks" / symbol, ec)) {
    std::string n = e.path().filename().string();
    if(n.rfind(prefix, 0) == 0 && n.size() > 4 && n.compare(n.size() - 4, 4, ".csv") == 0 && n > best) best = n;
  }
  if(best.empty()) return false;
  auto &c = csv_[symbol];
  if(c.first != best) {
    std::string text;
    if(!read_text((fs::path(osa_) / "all_stocks" / symbol / best).string(), text)) return false;
    c.first = best;
    c.second = parse_daily_csv(text);
  }
  auto b = c.second.find(d);
  if(b == c.second.end()) return false;
  out = b->second;
  return true;
}

bool parse_feed_line(const std::string &line, const cal::Date &day, std::string &symbol, Bar &out, bool *final) {
  if(line.find("\"k\": \"m\"") == std::string::npos && line.find("\"k\":\"m\"") == std::string::npos) return false;
  J j;
  try {
    j = J::parse(line);
  } catch(...) {
    return false;   // a torn last line: read again when it is whole
  }
  if(!j.is_object() || !j.contains("k") || !j["k"].is_string() || j["k"] != "m" || !j.contains("s") || !j["s"].is_string() || !j.contains("ts") ||
     !j["ts"].is_number())
    return false;
  Ts t = static_cast<Ts>(j["ts"].get<double>());
  cal::EtTime et = cal::to_et(t);
  if(!(et.date == day) || et.minute < 240 || et.minute >= cal::session_end_minute(day, cal::Session::Post)) return false;
  double v[4];
  const char *k[4] = {"o", "h", "l", "c"};
  for(int i = 0; i < 4; i++) {
    if(!j.contains(k[i]) || !j[k[i]].is_number()) return false;
    v[i] = j[k[i]].get<double>();
    if(!std::isfinite(v[i]) || v[i] <= 0) return false;
  }
  std::int64_t vol = j.contains("v") && j["v"].is_number() ? static_cast<std::int64_t>(j["v"].get<double>()) : 0;
  symbol = j["s"].get<std::string>();
  if(final) *final = !j.contains("f") || !j["f"].is_number() || j["f"].get<double>() != 0;   // a line without it: a whole bar
  out = Bar{t, px(v[0]), px(v[1]), px(v[2]), px(v[3]), vol};
  return true;
}

void FeedBars::refresh(const cal::Date &day) {
  std::string d = cal::iso(day);
  if(d != day_) {
    day_ = d;
    offset_ = 0;
    bars_.clear();
    forming_.clear();
  }
  std::string path = (fs::path(osa_) / "market" / "feed" / d / "bars.jsonl").string();
  std::error_code ec;
  auto size = fs::file_size(path, ec);
  if(ec || static_cast<long long>(size) <= offset_) return;
  std::ifstream f(path, std::ios::binary);
  if(!f) return;
  f.seekg(offset_);
  std::string line, sym;
  long long pos = offset_;
  while(std::getline(f, line)) {
    if(f.eof()) break;   // no newline yet: a line still being written
    pos += static_cast<long long>(line.size()) + 1;
    Bar b;
    bool final = true;
    if(!parse_feed_line(line, day, sym, b, &final)) continue;
    bars_[sym][b.t] = b;   // a later line for the same bar replaces it
    if(final) forming_[sym].erase(b.t);
    else forming_[sym].insert(b.t);
  }
  offset_ = pos;
}

bool FeedBars::bars5(const std::string &symbol, const cal::Date &day, Ts until, std::vector<Bar> &out, bool final_only) {
  refresh(day);
  out.clear();
  auto it = bars_.find(symbol);
  if(it == bars_.end()) return false;
  for(const auto &kv : it->second)
    if(kv.first + 300 <= until && (!final_only || kv.first + 300 + kBarSettled <= until || !forming_[symbol].count(kv.first)))
      out.push_back(kv.second);
  return !out.empty();
}

}  // namespace osa
