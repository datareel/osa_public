// SPDX-License-Identifier: GPL-3.0-or-later
#include "regime.h"

#include "json_get.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

namespace fs = std::filesystem;

namespace osa {

const char *regime_name(RegimeLabel r) {
  switch(r) {
    case RegimeLabel::Bull: return "bull";
    case RegimeLabel::Neutral: return "neutral";
    case RegimeLabel::Bear: return "bear";
    default: return "unknown";
  }
}

bool parse_regime(const std::string &s, RegimeLabel &out) {
  if(s == "bull") out = RegimeLabel::Bull;
  else if(s == "neutral") out = RegimeLabel::Neutral;
  else if(s == "bear") out = RegimeLabel::Bear;
  else if(s == "unknown") out = RegimeLabel::Unknown;
  else return false;
  return true;
}

J Regime::to_json() const {
  return J{{"schema", "regime/1"}, {"day", day}, {"regime", regime_name(label)}, {"asof", asof}, {"close", close},
           {"sma", sma}, {"high", high}, {"drawdown_pct", drawdown_pct}, {"sessions", sessions}, {"why", why}};
}

Regime Regime::from_json(const J &j) {
  Regime r;
  // typed reads (A141): a null (a NaN is written as null) or another type is the default, never a throw
  parse_regime(json_text(j, "regime", "unknown"), r.label);
  r.day = json_text(j, "day");
  r.asof = json_text(j, "asof");
  r.close = json_number(j, "close");
  r.sma = json_number(j, "sma");
  r.high = json_number(j, "high");
  r.drawdown_pct = json_number(j, "drawdown_pct");
  r.sessions = static_cast<int>(json_whole(j, "sessions"));
  r.why = json_text(j, "why");
  return r;
}

Regime classify_regime(const std::vector<std::pair<std::string, double>> &closes, const cal::Date &day, const RegimeParams &p) {
  Regime r;
  r.day = cal::iso(day);
  std::map<std::string, double> by;
  for(const auto &c : closes)
    if(c.first < r.day && c.second > 0) by[c.first] = c.second;   // before the day only
  std::vector<double> v;
  for(const auto &kv : by) v.push_back(kv.second);
  r.sessions = static_cast<int>(v.size());
  if(static_cast<int>(v.size()) < p.ma_days) {
    r.why = "fewer than " + std::to_string(p.ma_days) + " daily closes before the day";
    return r;
  }
  r.asof = by.rbegin()->first;
  r.close = v.back();
  double sum = 0;
  for(size_t i = v.size() - p.ma_days; i < v.size(); i++) sum += v[i];
  r.sma = sum / p.ma_days;
  size_t from = v.size() > 252 ? v.size() - 252 : 0;
  r.high = *std::max_element(v.begin() + static_cast<long>(from), v.end());
  r.drawdown_pct = r.high > 0 ? (r.high - r.close) / r.high * 100.0 : 0;
  double up = r.sma * (1 + p.band_pct / 100.0), dn = r.sma * (1 - p.band_pct / 100.0);
  char buf[160];
  if(p.bear_drawdown_pct > 0 && r.drawdown_pct >= p.bear_drawdown_pct) {
    r.label = RegimeLabel::Bear;
    snprintf(buf, sizeof buf, "close %.2f is %.1f%% under the high %.2f (bear at %.0f%%)", r.close, r.drawdown_pct, r.high, p.bear_drawdown_pct);
  } else if(r.close > up) {
    r.label = RegimeLabel::Bull;
    snprintf(buf, sizeof buf, "close %.2f over the %d day average %.2f", r.close, p.ma_days, r.sma);
  } else if(r.close < dn) {
    r.label = RegimeLabel::Bear;
    snprintf(buf, sizeof buf, "close %.2f under the %d day average %.2f", r.close, p.ma_days, r.sma);
  } else {
    r.label = RegimeLabel::Neutral;
    snprintf(buf, sizeof buf, "close %.2f within %.2f%% of the %d day average %.2f", r.close, p.band_pct, p.ma_days, r.sma);
  }
  r.why = buf;
  return r;
}

namespace {
// A131: the feed day folders with a bars.jsonl at or before day, newest first
std::vector<std::string> feed_days_desc(const fs::path &feed, const std::string &dayiso) {
  std::vector<std::string> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(feed, ec)) {
    std::string n = e.path().filename().string();
    cal::Date d;
    if(!e.is_directory() || !cal::parse_date(n, d) || dayiso < n || !fs::exists(e.path() / "bars.jsonl")) continue;
    out.push_back(n);
  }
  std::sort(out.rbegin(), out.rend());
  return out;
}
// A131: a day file that should hold a year of daily bars but has fewer than this many before the day (a feed that
// did not write the history into the new day's file) is filled from the older day files, at most this many of them;
// a newer file's bar of a date wins
constexpr int kFallbackBars = 20;
constexpr size_t kFallbackFiles = 3;
bool daily_kind(const std::string &line) {
  return line.find("\"k\": \"d\"") != std::string::npos || line.find("\"k\":\"d\"") != std::string::npos;
}
}  // namespace

std::vector<std::pair<std::string, double>> load_daily_closes(const std::string &osa_data, const cal::Date &day, const std::string &symbol) {
  std::vector<std::pair<std::string, double>> out;
  fs::path feed = fs::path(osa_data) / "market" / "feed";
  std::string dayiso = cal::iso(day), s1 = "\"s\": \"" + symbol + "\"", s2 = "\"s\":\"" + symbol + "\"";
  std::vector<std::string> days = feed_days_desc(feed, dayiso);
  std::map<std::string, double> by;   // date -> close (the newest file's)
  for(size_t i = 0; i < days.size() && i <= kFallbackFiles; i++) {
    std::map<std::string, double> file;   // the last line of a date in this file
    std::ifstream in((feed / days[i] / "bars.jsonl").string());
    std::string line;
    while(std::getline(in, line)) {
      if(line.find(s1) == std::string::npos && line.find(s2) == std::string::npos) continue;
      if(!daily_kind(line)) continue;
      J j = J::parse(line, nullptr, false);
      if(!j.is_object() || json_text(j, "k") != "d" || json_text(j, "s") != symbol || !j.contains("c") || !j["c"].is_number()) continue;
      file[json_text(j, "d")] = j["c"].get<double>();
    }
    for(const auto &kv : file) by.emplace(kv.first, kv.second);   // a newer file's date is kept
    int before = 0;
    for(const auto &kv : by) before += kv.first < dayiso;
    if(before >= kFallbackBars) break;
  }
  for(const auto &kv : by) out.emplace_back(kv.first, kv.second);
  return out;
}

Regime market_regime(const std::string &osa_data, const std::string &prod_data, const cal::Date &day, const RegimeParams &p) {
  std::string path = prod_data.empty() ? std::string() : (fs::path(prod_data) / "regime" / (cal::iso(day) + ".json")).string();
  J j;
  if(!path.empty() && read_json(path, j) && json_text(j, "schema") == "regime/1") return Regime::from_json(j);
  Regime r = classify_regime(load_daily_closes(osa_data, day), day, p);
  if(!path.empty() && r.label != RegimeLabel::Unknown) atomic_write(path, r.to_json().dump(1) + "\n");
  return r;
}

bool daily_stats_of(const std::vector<std::array<double, 4>> &v, DailyStats &out) {
  if(v.size() < 15) return false;
  double sum = 0;
  for(size_t i = v.size() - 14; i < v.size(); i++) {
    double h = v[i][1], l = v[i][2], pc = v[i - 1][3];
    sum += std::max({h - l, std::fabs(h - pc), std::fabs(l - pc)});
  }
  out.atr = sum / 14.0;
  out.prior_high = v.back()[1];
  out.prior_low = v.back()[2];
  out.prior_close = v.back()[3];
  return true;
}

bool daily_stats_htf(const std::string &osa_data, const cal::Date &day, const std::string &sym, DailyStats &out) {
  if(osa_data.empty() || sym.empty() || sym.find('/') != std::string::npos || sym[0] == '.') return false;
  std::string dayiso = cal::iso(day);
  fs::path base = fs::path(osa_data) / "var" / "osa_sip" / "cache" / "htf";
  for(int back = 0; back <= 5; back++) {
    cal::Date d = cal::civil_from_days(cal::days_from_civil(day) - back);
    J j;
    if(!read_json((base / cal::iso(d) / (sym + ".json")).string(), j) || !j.is_object() || !j.contains("daily") ||
       !j["daily"].is_array())
      continue;
    std::map<std::string, std::array<double, 4>> by_date;
    for(const J &b : j["daily"]) {
      if(!b.is_object()) continue;
      std::string t = json_text(b, "t");
      if(t.size() < 10) continue;
      std::string date = t.substr(0, 10);   // 04:00Z / 05:00Z: the session's own date
      if(date >= dayiso) continue;          // before the day only (the file holds the day's bar too)
      bool whole = true;
      for(const char *k : {"o", "h", "l", "c"}) whole = whole && b.contains(k) && b[k].is_number();
      if(!whole) continue;
      by_date[date] = {b["o"].get<double>(), b["h"].get<double>(), b["l"].get<double>(), b["c"].get<double>()};
    }
    if(by_date.empty()) continue;
    std::vector<std::array<double, 4>> v;
    for(const auto &x : by_date) v.push_back(x.second);
    DailyStats st;
    if(!daily_stats_of(v, st)) {   // a new listing: the prior levels, no ATR
      st.prior_high = v.back()[1];
      st.prior_low = v.back()[2];
      st.prior_close = v.back()[3];
    }
    st.asof = by_date.rbegin()->first;
    if(!(st.prior_close > 0)) continue;
    out = st;
    return true;
  }
  return false;
}

std::map<std::string, double> adv20_from_hourly_store(const std::string &dir, const cal::Date &day, int days) {
  std::map<std::string, double> out;
  const std::string dayiso = cal::iso(day);
  std::vector<std::string> names;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator(dir, ec)) {
    const std::string n = e.path().filename().string();
    cal::Date d;
    if(n.size() == 15 && n.substr(10) == ".json" && cal::parse_date(n.substr(0, 10), d) && n.substr(0, 10) < dayiso) names.push_back(n);
  }
  std::sort(names.begin(), names.end());
  if(days <= 0 || static_cast<int>(names.size()) < days) return out;
  names.erase(names.begin(), names.end() - days);
  for(const std::string &n : names) {
    J j;
    if(!read_json((fs::path(dir) / n).string(), j) || !j.is_object() || !j.contains("symbols") || !j["symbols"].is_object())
      return {};   // a stored day that cannot be read: not known for anyone (never a wrong small mean)
    const J none = J::object();
    const J &closes = j.contains("closes") && j["closes"].is_object() ? j["closes"] : none;
    for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it) {
      if(!it.value().is_array()) continue;
      const J *c = closes.contains(it.key()) && closes[it.key()].is_array() ? &closes[it.key()] : nullptr;
      double dv = 0;
      for(size_t k = 0; k < it.value().size(); k++) {
        const J &v = it.value()[k];
        if(!v.is_number() || !c || k >= c->size() || !(*c)[k].is_number()) continue;
        dv += v.get<double>() * (*c)[k].get<double>();
      }
      out[it.key()] += dv;   // present: counted (a day without the stock adds nothing: 0)
    }
  }
  for(auto &kv : out) kv.second /= days;
  return out;
}

J daily_stats_json(const std::map<std::string, DailyStats> &m) {
  J j = J::object();
  for(const auto &kv : m)
  {
    j[kv.first] = J{{"atr", kv.second.atr}, {"prior_high", kv.second.prior_high}, {"prior_low", kv.second.prior_low},
                    {"prior_close", kv.second.prior_close}, {"asof", kv.second.asof}};
    if(kv.second.adv20 > 0) j[kv.first]["adv20"] = kv.second.adv20;   // only when known (older files: none)
  }
  return J{{"schema", "daily_stats/1"}, {"symbols", j}};
}

std::map<std::string, DailyStats> daily_stats_from_json(const J &j) {
  std::map<std::string, DailyStats> m;
  if(!j.is_object() || !j.contains("symbols") || !j["symbols"].is_object()) return m;
  for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it) {
    DailyStats d;
    d.atr = json_number(it.value(), "atr");
    d.prior_high = json_number(it.value(), "prior_high");
    d.prior_low = json_number(it.value(), "prior_low");
    d.prior_close = json_number(it.value(), "prior_close");
    d.asof = json_text(it.value(), "asof");
    if(it.value().contains("adv20") && it.value()["adv20"].is_number()) d.adv20 = it.value()["adv20"].get<double>();
    if(!(d.adv20 > 0)) d.adv20 = 0;
    m[it.key()] = d;
  }
  return m;
}

std::map<std::string, DailyStats> daily_stats(const std::string &osa_data, const std::string &prod_data, const cal::Date &day) {
  std::string path = prod_data.empty() ? std::string() : (fs::path(prod_data) / "regime" / (cal::iso(day) + "_daily.json")).string();
  J j;
  if(!path.empty() && read_json(path, j) && json_text(j, "schema") == "daily_stats/1") return daily_stats_from_json(j);
  std::map<std::string, DailyStats> out;
  fs::path feed = fs::path(osa_data) / "market" / "feed";
  std::string dayiso = cal::iso(day);
  std::vector<std::string> days = feed_days_desc(feed, dayiso);
  std::map<std::string, std::map<std::string, std::array<double, 4>>> bars;
  std::map<std::string, std::map<std::string, double>> dollars;   // (volume x close) by date, when the bar has a volume
  for(size_t i = 0; i < days.size() && i <= kFallbackFiles; i++) {
    // the newest file: every symbol; an older one (A131): only the symbols still short of kFallbackBars bars
    // (a newest file with no daily bar at all: every symbol of the next one)
    bool every = bars.empty();
    std::set<std::string> shorts;
    if(!every) {
      for(const auto &kv : bars)
        if(static_cast<int>(kv.second.size()) < kFallbackBars) shorts.insert(kv.first);
      if(shorts.empty()) break;
    }
    std::map<std::string, std::map<std::string, std::array<double, 4>>> file;
    std::map<std::string, std::map<std::string, double>> fdollars;
    std::ifstream in((feed / days[i] / "bars.jsonl").string());
    std::string line;
    while(std::getline(in, line)) {
      if(!daily_kind(line)) continue;
      J b = J::parse(line, nullptr, false);
      if(!b.is_object() || json_text(b, "k") != "d") continue;
      std::string d = json_text(b, "d"), s = json_text(b, "s");
      if(d.empty() || s.empty() || d >= dayiso) continue;   // before the day only
      if(!every && !shorts.count(s)) continue;
      // the old OSA's feed file (read only): a bar with a null or missing price is skipped, never a throw (A141)
      bool whole = true;
      for(const char *k : {"o", "h", "l", "c"}) whole = whole && b.contains(k) && b[k].is_number();
      if(!whole) continue;
      file[s][d] = {b["o"].get<double>(), b["h"].get<double>(), b["l"].get<double>(), b["c"].get<double>()};
      if(b.contains("v") && b["v"].is_number() && b["v"].get<double>() >= 0) fdollars[s][d] = b["v"].get<double>() * b["c"].get<double>();
      else fdollars[s].erase(d);
    }
    for(auto &kv : file)
      for(auto &x : kv.second)
        if(bars[kv.first].emplace(x.first, x.second).second) {   // a newer file's date is kept
          auto v = fdollars[kv.first].find(x.first);
          if(v != fdollars[kv.first].end()) dollars[kv.first][x.first] = v->second;
        }
  }
  for(const auto &kv : bars) {
    std::vector<std::array<double, 4>> v;
    for(const auto &x : kv.second) v.push_back(x.second);
    DailyStats st;
    if(daily_stats_of(v, st)) {
      st.asof = kv.second.rbegin()->first;
      // adv20: the last 20 sessions, each with a volume (else not known: 0)
      const auto &dv = dollars[kv.first];
      if(kv.second.size() >= 20) {
        double sum = 0;
        int n = 0;
        for(auto it = kv.second.rbegin(); it != kv.second.rend() && n < 20; ++it, ++n) {
          auto x = dv.find(it->first);
          if(x == dv.end()) break;
          sum += x->second;
        }
        if(n == 20) st.adv20 = sum / 20.0;
      }
      out[kv.first] = st;
    }
  }
  if(!path.empty() && !out.empty()) atomic_write(path, daily_stats_json(out).dump() + "\n");
  return out;
}

}  // namespace osa
