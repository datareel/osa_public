// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_facts.h"

#include "options_lean.h"   // short_interest_of

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <vector>

namespace osa {
namespace {

namespace fs = std::filesystem;

// one CSV line's cells ("" quoting; the plan run writes no line break inside a cell)
std::vector<std::string> cells(const std::string &line) {
  std::vector<std::string> out(1);
  bool q = false;
  for(size_t i = 0; i < line.size(); i++) {
    char c = line[i];
    if(q && c == '"' && i + 1 < line.size() && line[i + 1] == '"') out.back() += line[++i];
    else if(c == '"') q = !q;
    else if(c == ',' && !q) out.emplace_back();
    else if(c != '\r') out.back() += c;
  }
  return out;
}

void copy_text(const J &from, const char *key, J &to, const char *as) {
  if(from.contains(key) && from[key].is_string() && !from[key].get_ref<const std::string &>().empty()) to[as] = from[key];
}

double r2(double x) { return std::round(x * 100.0) / 100.0; }

// the item's symbols without parsing the whole line (most lines are about other stocks)
bool names_one(const std::string &line, const std::set<std::string> &want) {
  size_t a = line.find("\"symbols\":[");
  if(a == std::string::npos) return line.find("\"symbols\"") != std::string::npos;   // another spacing: parsed
  size_t e = line.find(']', a);
  size_t p = a + 11;
  while(p < e && e != std::string::npos) {
    size_t q1 = line.find('"', p);
    if(q1 == std::string::npos || q1 >= e) break;
    size_t q2 = line.find('"', q1 + 1);
    if(q2 == std::string::npos) break;
    if(want.count(line.substr(q1 + 1, q2 - q1 - 1))) return true;
    p = q2 + 1;
  }
  return false;
}

}  // namespace

J hold_file_facts(const std::string &osa_data, const std::string &reports_dir, const std::string &model, const std::set<std::string> &symbols) {
  J out = J::object();
  J book;
  if(read_json((fs::path(reports_dir) / (model + "_plans.json")).string(), book) && book.is_object() && book.contains("active") &&
     book["active"].is_object())
    for(const auto &kv : book["active"].items()) {
      const J &p = kv.value();
      if(!p.is_object() || !p.contains("product") || !p["product"].is_string() || !symbols.count(p["product"].get<std::string>())) continue;
      J &f = out[p["product"].get<std::string>()];
      copy_text(p, "name", f, "name");
      J plan = J::object();
      copy_text(p, "rating", plan, "rating");
      copy_text(p, "reasons", plan, "reasons");
      if(p.contains("notes") && p["notes"].is_array() && !p["notes"].empty()) plan["notes"] = p["notes"];
      if(p.contains("warnings") && p["warnings"].is_object())
        for(const auto &w : p["warnings"].items()) {
          if(!w.value().is_object()) continue;
          J x = J::object();
          for(const char *k : {"level", "text", "since"}) copy_text(w.value(), k, x, k);
          plan["warnings"][w.key()] = x;
        }
      if(p.contains("meta") && p["meta"].is_object() && p["meta"].contains("fund") && p["meta"]["fund"].is_number())
        plan["fundamentals"] = p["meta"]["fund"];
      f["plan"] = plan;
    }
  std::ifstream csv(fs::path(reports_dir) / (model + "_candidates.csv"));
  std::string line;
  std::map<std::string, size_t> col;
  while(csv && std::getline(csv, line)) {
    std::vector<std::string> c = cells(line);
    if(col.empty()) {
      for(size_t i = 0; i < c.size(); i++) col[c[i]] = i;
      if(!col.count("Ticker")) break;
      continue;
    }
    auto at = [&](const char *k) {
      auto it = col.find(k);
      return it != col.end() && it->second < c.size() ? c[it->second] : std::string();
    };
    std::string s = at("Ticker");
    if(!symbols.count(s)) continue;
    J &f = out[s];
    for(auto &k : {std::pair<const char *, const char *>{"Name", "name"}, {"Sector", "sector"}, {"Next_Earnings", "next_earnings"}})
      if(!at(k.first).empty()) f[k.second] = at(k.first);
  }
  J inputs;
  if(read_json((fs::path(osa_data) / "market" / "inputs" / "inputs.json").string(), inputs) && inputs.is_object() &&
     inputs.contains("symbols") && inputs["symbols"].is_object())
    for(const std::string &s : symbols) {
      auto it = inputs["symbols"].find(s);
      if(it == inputs["symbols"].end() || !it->is_object()) continue;
      J &f = out[s];
      if(!f.contains("name")) copy_text(*it, "longName", f, "name");
      if(!f.contains("sector")) copy_text(*it, "sector", f, "sector");
      copy_text(*it, "industry", f, "industry");
      J si = short_interest_of(inputs, s);
      if(!si.is_null()) f["short_interest"] = si;
      if(f.is_null()) out.erase(s);
    }
  return out;
}

J hold_news(const std::string &prod_data, const std::set<std::string> &symbols, const cal::Date &day, Ts now) {
  std::map<std::string, std::vector<std::pair<Ts, J>>> found;
  long z = cal::days_from_civil(day);
  for(int back = 0; back < kHoldNewsDays && !prod_data.empty(); back++) {
    std::ifstream f(fs::path(prod_data) / "news" / "items" / (cal::iso(cal::civil_from_days(z - back)) + ".jsonl"));
    std::string line;
    while(f && std::getline(f, line)) {
      if(!names_one(line, symbols)) continue;
      J i = J::parse(line, nullptr, false);   // a torn last line is not JSON yet
      if(!i.is_object() || !i.contains("symbols") || !i["symbols"].is_array() || !i.contains("title") || !i["title"].is_string()) continue;
      auto when = [&](const char *k) {   // the store's UTC text, 0 when it is not one
        int y, mo, d, h, mi, s;
        if(!i.contains(k) || !i[k].is_string() ||
           std::sscanf(i[k].get_ref<const std::string &>().c_str(), "%d-%d-%dT%d:%d:%d", &y, &mo, &d, &h, &mi, &s) != 6)
          return Ts(0);
        return static_cast<Ts>(cal::days_from_civil(cal::Date{y, mo, d})) * 86400 + h * 3600 + mi * 60 + s;
      };
      Ts t = when("time");
      if(t <= 0 || t > now || when("fetched") > now) continue;
      J x{{"time", cal::et_iso(t)}, {"title", i["title"]}, {"tickers", i["symbols"].size()}};
      for(const char *k : {"publisher", "kind", "rating"}) copy_text(i, k, x, k);
      if(i.contains("tags") && i["tags"].is_array() && !i["tags"].empty()) x["tags"] = i["tags"];
      for(const J &s : i["symbols"])
        if(s.is_string() && symbols.count(s.get<std::string>())) found[s.get<std::string>()].push_back({t, x});
    }
  }
  J out = J::object();
  for(auto &kv : found) {
    std::stable_sort(kv.second.begin(), kv.second.end(), [](const auto &a, const auto &b) { return a.first > b.first; });
    if(kv.second.size() > kHoldNewsPerTicker) kv.second.resize(kHoldNewsPerTicker);
    J a = J::array();
    for(const auto &x : kv.second) a.push_back(x.second);
    out[kv.first] = a;
  }
  return out;
}

J hold_price_facts(const std::function<bool(const cal::Date &, Bar &)> &bar, const cal::Date &day, Px last) {
  std::vector<Bar> past;   // the finished days before `day`, newest first
  long z = cal::days_from_civil(day);
  for(long n = z - 1; n > z - 45 && past.size() < 21; n--) {
    cal::Date d = cal::civil_from_days(n);
    Bar b;
    if(cal::is_trading_day(d) && bar(d, b) && b.c > 0) past.push_back(b);
  }
  if(past.empty()) return J();
  if(last <= 0) last = past.front().c;
  J out = J::object();
  auto change = [&](size_t days, const char *key) {
    if(past.size() >= days) out[key] = r2((static_cast<double>(last) / static_cast<double>(past[days - 1].c) - 1.0) * 100.0);
  };
  change(1, "change_1d_pct");
  change(5, "change_5d_pct");
  change(20, "change_20d_pct");
  if(past.size() >= 21) {   // the 20 days before the last finished one
    double sum = 0;
    for(size_t i = 1; i < 21; i++) sum += static_cast<double>(past[i].v);
    if(sum > 0) {
      out["avg_volume_20d"] = std::llround(sum / 20.0);
      out["volume_ratio"] = r2(static_cast<double>(past[0].v) * 20.0 / sum);
    }
  }
  return out;
}

}  // namespace osa
