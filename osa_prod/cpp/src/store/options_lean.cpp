// SPDX-License-Identifier: GPL-3.0-or-later
#include "options_lean.h"

#include <sys/stat.h>

#include <algorithm>
#include <cmath>
#include <filesystem>

#include "calendar.h"

namespace osa {

namespace {

const std::vector<std::string> &bull_flags() {
  static const std::vector<std::string> v = {"heavy_call_volume", "call_buying_at_ask", "otm_call_buying", "near_expiry_calls"};
  return v;
}
const std::vector<std::string> &bear_flags() {
  static const std::vector<std::string> v = {"heavy_put_volume", "put_buying_at_ask", "near_expiry_puts"};
  return v;
}

bool has(const std::vector<std::string> &v, const std::string &s) { return std::find(v.begin(), v.end(), s) != v.end(); }

long long whole(const J &o, const char *k) {
  if(!o.contains(k) || !o[k].is_number()) return 0;
  double d = o[k].get<double>();
  return std::isfinite(d) && d > 0 ? static_cast<long long>(std::llround(d)) : 0;
}

bool number(const J &o, const char *k, double &out) {
  if(!o.contains(k) || !o[k].is_number() || o[k].is_boolean()) return false;
  out = o[k].get<double>();
  return std::isfinite(out);
}

double r2(double x) { return std::round(x * 100) / 100; }

OptionsLean absent(const std::string &why) {
  OptionsLean l;
  l.why = why;
  return l;
}

long long mtime_ns(const std::string &p) {
  struct stat st{};
  if(::stat(p.c_str(), &st) != 0) return -1;
  return static_cast<long long>(st.st_mtim.tv_sec) * 1000000000LL + st.st_mtim.tv_nsec;
}

}  // namespace

J OptionsLean::to_json() const {
  J j{{"lean", lean}, {"why", why}};
  if(!present()) return j;
  j["near_call_volume"] = near_call_volume;
  j["near_put_volume"] = near_put_volume;
  j["near_call_put_ratio"] = near_call_put_ratio;
  j["call_volume"] = call_volume;
  j["put_volume"] = put_volume;
  j["flags"] = flags;
  j["short_interest"] = short_interest;
  j["age_sec"] = age_sec;
  return j;
}

OptionsLean OptionsLean::from_json(const J &j) {
  OptionsLean l;
  if(!j.is_object()) return absent("not recorded");
  std::string lean = j.value("lean", std::string("absent"));
  if(lean != "bullish" && lean != "bearish" && lean != "neutral") lean = "absent";
  l.lean = lean;
  l.why = j.contains("why") && j["why"].is_string() ? j["why"].get<std::string>() : "";
  l.near_call_volume = whole(j, "near_call_volume");
  l.near_put_volume = whole(j, "near_put_volume");
  l.call_volume = whole(j, "call_volume");
  l.put_volume = whole(j, "put_volume");
  double r = 0;
  if(number(j, "near_call_put_ratio", r)) l.near_call_put_ratio = r;
  if(j.contains("flags") && j["flags"].is_array())
    for(const J &f : j["flags"])
      if(f.is_string()) l.flags.push_back(f.get<std::string>());
  l.short_interest = j.contains("short_interest") ? j["short_interest"] : J();
  l.age_sec = j.contains("age_sec") && j["age_sec"].is_number_integer() ? j["age_sec"].get<long long>() : -1;
  return l;
}

std::string lean_label(const std::vector<std::string> &flags, std::string *why) {
  int bull = 0, bear = 0;
  for(const std::string &f : bull_flags()) bull += has(flags, f) ? 1 : 0;
  for(const std::string &f : bear_flags()) bear += has(flags, f) ? 1 : 0;
  int net = bull - bear;
  std::string lean = net >= 2 ? "bullish" : net <= -2 ? "bearish" : "neutral";
  if(why) *why = std::to_string(bull) + " bullish, " + std::to_string(bear) + " bearish flags (net " + std::to_string(net) + ")";
  return lean;
}

J short_interest_of(const J &inputs, const std::string &sym) {
  if(!inputs.is_object() || !inputs.contains("symbols") || !inputs["symbols"].is_object()) return J();
  const J &all = inputs["symbols"];
  auto it = all.find(sym);
  if(it == all.end() || !it->is_object()) return J();
  double pct = 0, ratio = 0;
  bool hp = number(*it, "shortPercentOfFloat", pct), hr = number(*it, "shortRatio", ratio);
  if(!hp && !hr) return J();
  J out{{"short_pct_of_float", hp ? J(r2(pct * 100)) : J()}, {"days_to_cover", hr ? J(r2(ratio)) : J()}};
  if(inputs.contains("updated") && inputs["updated"].is_string()) out["as_of"] = inputs["updated"];
  return out;
}

OptionsLean read_options_lean(const std::string &feed_dir, const J &osa_inputs, const std::string &sym, Ts now, int max_age_sec) {
  if(feed_dir.empty()) return absent("no options feed folder (OSA_OOA_DATA not set)");
  if(sym.empty() || sym.find('/') != std::string::npos || sym.find("..") != std::string::npos) return absent("bad ticker");
  std::string day = cal::iso(cal::to_et(now).date);
  std::string path = (std::filesystem::path(feed_dir) / "activity" / day / (sym + ".json")).string();
  J doc;
  std::string err;
  std::error_code ec;
  if(!std::filesystem::exists(path, ec)) return absent("no activity file for " + day);
  if(!read_json(path, doc, &err) || !doc.is_object()) return absent("activity file unreadable");
  if(doc.value("schema", "") != "ooa_options_activity/1") return absent("activity file of another schema");
  double epoch = 0;
  if(!number(doc, "epoch", epoch)) return absent("activity file without a time");
  long long age = static_cast<long long>(now) - static_cast<long long>(epoch);
  if(age > max_age_sec) return absent("stale: " + std::to_string(age) + " s old");
  if(age < -60) return absent("activity file from the future (" + std::to_string(-age) + " s)");
  OptionsLean l;
  l.age_sec = std::max<long long>(age, 0);
  l.near_call_volume = whole(doc, "near_call_volume");
  l.near_put_volume = whole(doc, "near_put_volume");
  l.call_volume = whole(doc, "call_volume");
  l.put_volume = whole(doc, "put_volume");
  l.near_call_put_ratio = l.near_put_volume > 0 ? r2(static_cast<double>(l.near_call_volume) / l.near_put_volume)
                                                : (l.near_call_volume > 0 ? 99.0 : 0.0);
  if(doc.contains("flags") && doc["flags"].is_array())
    for(const J &f : doc["flags"])
      if(f.is_string()) l.flags.push_back(f.get<std::string>());
  l.lean = lean_label(l.flags, &l.why);
  l.short_interest = short_interest_of(osa_inputs, sym);
  return l;
}

FileOptionsLeanSource::FileOptionsLeanSource(std::string feed_dir, std::string osa_inputs_path, std::string record)
    : feed_(std::move(feed_dir)), inputs_path_(std::move(osa_inputs_path)), record_(std::move(record)) {
  if(record_.empty()) return;
  for(const J &r : read_jsonl(record_))
    if(r.value("type", "") == "options_lean" && r.contains("t") && r["t"].is_number_integer() && r.contains("symbol") &&
       r["symbol"].is_string())
      seen_[{r["symbol"].get<std::string>(), r["t"].get<Ts>()}] = OptionsLean::from_json(r.value("lean", J()));
}

void FileOptionsLeanSource::reload_inputs() {
  if(inputs_path_.empty()) return;
  long long m = mtime_ns(inputs_path_);
  if(m != inputs_mtime_) {
    inputs_mtime_ = m;
    J j;
    inputs_ = m >= 0 && read_json(inputs_path_, j) ? j : J();
  }
}

void FileOptionsLeanSource::poll(const std::set<std::string> &syms, Ts wall) {
  polled_ = true;
  if(feed_.empty()) return;
  reload_inputs();
  std::string day = cal::iso(cal::to_et(wall).date);
  for(const std::string &sym : syms) {
    if(sym.empty() || sym.find('/') != std::string::npos || sym.find("..") != std::string::npos) continue;
    std::string path = (std::filesystem::path(feed_) / "activity" / day / (sym + ".json")).string();
    long long mt = mtime_ns(path);
    if(mt < 0) continue;
    auto fm = file_mtime_.find(path);
    if(fm != file_mtime_.end() && fm->second == mt) continue;
    J doc;
    if(!read_json(path, doc) || !doc.is_object()) continue;   // torn: the next cycle reads it again
    double epoch = 0;
    if(!number(doc, "epoch", epoch)) continue;
    file_mtime_[path] = mt;
    Ts e = static_cast<Ts>(epoch);
    if(e > wall + 60) continue;   // a clock ahead of ours: not a reading of the past
    OptionsLean l = read_options_lean(feed_, inputs_, sym, e);   // read at its own epoch: age 0, the same checks
    if(!l.present()) continue;
    std::vector<Reading> &h = history_[sym];
    if(!h.empty() && h.back().epoch >= e) continue;   // the same (or an older) version
    h.push_back(Reading{e, l});
    if(h.size() > 400) h.erase(h.begin(), h.begin() + static_cast<long>(h.size() - 400));
  }
}

OptionsLean FileOptionsLeanSource::get(const std::string &sym, Ts now) {
  auto key = std::make_pair(sym, now);
  auto it = seen_.find(key);
  if(it != seen_.end()) return it->second;
  reload_inputs();
  OptionsLean l;
  if(!polled_) l = read_options_lean(feed_, inputs_, sym, now);
  else if(feed_.empty()) l = absent("no options feed folder (OSA_OOA_DATA not set)");
  else {
    // A200: the newest reading written at or before `now` (never one from after the minute)
    const Reading *best = nullptr;
    auto h = history_.find(sym);
    if(h != history_.end())
      for(const Reading &r : h->second)
        if(r.epoch <= now) best = &r;
    if(!best) l = absent(h == history_.end() ? "no activity file read for " + sym : "no reading of the activity file at or before this minute");
    else if(now - best->epoch > OPTIONS_LEAN_MAX_AGE_SEC) l = absent("stale: " + std::to_string(now - best->epoch) + " s old");
    else {
      l = best->lean;
      l.age_sec = now - best->epoch;
    }
  }
  seen_[key] = l;
  if(!record_.empty()) append_jsonl(record_, J{{"type", "options_lean"}, {"t", now}, {"symbol", sym}, {"lean", l.to_json()}});
  return l;
}

OptionsLean FixedOptionsLeanSource::get(const std::string &sym, Ts) {
  auto it = m_.find(sym);
  return it == m_.end() ? absent("no lean for " + sym) : it->second;
}

}  // namespace osa
