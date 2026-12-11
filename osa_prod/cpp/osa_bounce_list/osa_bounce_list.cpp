/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// osa_bounce_list: the multi-day bounce prospects (the owner,
// 2026-11-24): premium stocks after one or more losing days or a
// big one-day drop, carried for several days until they bounce or
// break down, handed off daily to the SIP picks, the TAM and the FAM
// models.
//
//   osa_bounce_list refresh [--data ROOT] [--osa-fetch BIN]
//       the nightly list (after the premium list): the premium universe
//       (var/osa_sip_run_cpp/premium_effective.json, every scored
//       stock) on 6 months of daily bars (osa_fetch bars 6mo 1d):
//         a prospect   2+ losing closes in a row down 3%+ together, or
//                      a one-day drop of 4%+ (and 1.5x its ATR %), not
//                      more than 30% under its 100 day average (no collapse)
//         kept         up to 5 sessions while it has not bounced (a
//                      close over the day before's high) and has not
//                      broken down (15%+ under its close when added)
//       writes var/osa_bounce/prospects.json (+ .csv) and the watch
//       list profiles/<user>/watchlists/bounce.txt (PROC:YES: TAM and
//       FAM process it)
//   osa_bounce_list picks [--data ROOT] [--top N] [--picks BIN]
//       the morning hand-off to the SIP: the N best prospects as hot
//       picks for the regular session (osa_sip_picks add ... --expires
//       day --sessions regular); the trader buys them only on a
//       confirmed turn (confirm_entry: a pullback-high break over the
//       VWAP), never on the way down
//
// NOTICE: rules based automation from public market data, not
// financial advice.
// ----------------------------------------------------------- //
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace fs = std::filesystem;
using json = nlohmann::ordered_json;

namespace {

std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  if(!f) return "";
  std::ostringstream s;
  s << f.rdbuf();
  return s.str();
}
json read_json(const std::string &p) {
  std::string s = slurp(p);
  if(s.empty()) return json();
  try { return json::parse(s); } catch(...) { return json(); }
}
bool write_atomic(const std::string &p, const std::string &body) {
  std::error_code ec;
  fs::create_directories(fs::path(p).parent_path(), ec);
  std::string tmp = p + ".tmp";
  { std::ofstream f(tmp, std::ios::binary | std::ios::trunc); if(!f) return false; f << body; if(!f) return false; }
  fs::rename(tmp, p, ec);
  return !ec;
}
std::string today_iso() {
  std::time_t t = std::time(nullptr);
  std::tm lt{};
  localtime_r(&t, &lt);
  char b[16];
  std::strftime(b, sizeof b, "%Y-%m-%d", &lt);
  return b;
}
std::string fmt(const char *f, double v) { char b[64]; std::snprintf(b, sizeof b, f, v); return b; }
std::string shell_quote(const std::string &s) {
  std::string o = "'";
  for(char c : s) { if(c == '\'') o += "'\\''"; else o += c; }
  return o + "'";
}

struct Bar { std::string d; double o, h, l, c; };

// the daily bars of many symbols through osa_fetch (one JSON line per bar)
std::map<std::string, std::vector<Bar>> fetch(const std::string &bin, const std::vector<std::string> &syms, const std::string &tmpdir) {
  std::map<std::string, std::vector<Bar>> out;
  std::string list = tmpdir + "/bounce_symbols.txt";
  { std::ofstream f(list); for(auto &s : syms) f << s << "\n"; }
  std::string cmd = shell_quote(bin) + " bars --period 6mo --interval 1d --symbols-file " + shell_quote(list) + " 2>/dev/null";
  FILE *p = popen(cmd.c_str(), "r");
  if(!p) return out;
  char buf[4096];
  std::string line;
  while(fgets(buf, sizeof buf, p)) {
    line += buf;
    if(line.empty() || line.back() != '\n') continue;
    try {
      json j = json::parse(line);
      if(j.is_object() && j.contains("s") && j.contains("c") && j["c"].is_number())
        out[j["s"].get<std::string>()].push_back({j.value("d", ""), j.value("o", 0.0), j.value("h", 0.0), j.value("l", 0.0), j["c"].get<double>()});
    } catch(...) {}
    line.clear();
  }
  pclose(p);
  for(auto &kv : out) std::sort(kv.second.begin(), kv.second.end(), [](const Bar &a, const Bar &b) { return a.d < b.d; });
  return out;
}

double sma(const std::vector<Bar> &b, size_t n) {
  if(b.size() < n) return NAN;
  double s = 0;
  for(size_t i = b.size() - n; i < b.size(); i++) s += b[i].c;
  return s / n;
}
double atr_pct(const std::vector<Bar> &b, size_t n = 14) {
  if(b.size() < n + 1) return NAN;
  double s = 0;
  for(size_t i = b.size() - n; i < b.size(); i++) {
    double tr = std::max({b[i].h - b[i].l, std::fabs(b[i].h - b[i - 1].c), std::fabs(b[i].l - b[i - 1].c)});
    s += tr;
  }
  return 100.0 * (s / n) / b.back().c;
}

int refresh(const std::string &data, const std::string &fetch_bin) {
  json prem = read_json(data + "/var/osa_sip_run_cpp/premium_effective.json");
  if(!prem.is_object() || !prem.contains("stocks") || !prem["stocks"].is_object()) {
    std::cerr << "osa_bounce_list: no premium list (var/osa_sip_run_cpp/premium_effective.json)\n";
    return 1;
  }
  std::vector<std::string> syms;
  for(auto it = prem["stocks"].begin(); it != prem["stocks"].end(); ++it) syms.push_back(it.key());
  std::string dir = data + "/var/osa_bounce";
  std::error_code ec;
  fs::create_directories(dir, ec);
  auto bars = fetch(fetch_bin, syms, dir);
  if(bars.empty()) { std::cerr << "osa_bounce_list: no daily bars from " << fetch_bin << "\n"; return 1; }
  json old = read_json(dir + "/prospects.json");
  std::map<std::string, json> prev;
  if(old.is_object() && old.contains("prospects"))
    for(auto &p : old["prospects"]) prev[p.value("ticker", "")] = p;
  std::string today = today_iso();
  json keep = json::array(), gone = json::array();
  for(auto &sym : syms) {
    auto it = bars.find(sym);
    if(it == bars.end() || it->second.size() < 30) continue;
    const auto &b = it->second;
    size_t n = b.size();
    std::string last_day = b.back().d;
    int streak = 0;
    for(size_t i = n - 1; i > 0 && b[i].c < b[i - 1].c; i--) streak++;
    double drop_streak = streak ? 100.0 * (b[n - 1 - streak].c - b.back().c) / b[n - 1 - streak].c : 0.0;
    double drop_day = 100.0 * (b[n - 2].c - b.back().c) / b[n - 2].c;
    double atrp = atr_pct(b), s100 = sma(b, 100), s50 = sma(b, 50);
    bool sound = std::isnan(s100) ? (std::isnan(s50) || b.back().c > s50 * 0.7) : b.back().c > s100 * 0.7;   // not a collapse (a correction is fine)
    bool new_hit = sound && ((streak >= 2 && drop_streak >= 3.0) || (drop_day >= 4.0 && (std::isnan(atrp) || drop_day >= 1.5 * atrp)));
    auto pv = prev.find(sym);
    if(pv != prev.end()) {                           // carried: bounced, broken down, aged out, or kept
      json p = pv->second;
      double base = p.value("added_close", b.back().c);
      double prev_high = b[n - 2].h;
      int days = p.value("sessions", 0) + (p.value("last_day", "") != last_day ? 1 : 0);
      std::string why;
      if(b.back().c > prev_high && streak == 0) why = "bounced (close " + fmt("%.2f", b.back().c) + " over the day before's high " + fmt("%.2f", prev_high) + ")";
      else if(base > 0 && 100.0 * (base - b.back().c) / base >= 15.0) why = "broke down (" + fmt("%.1f", 100.0 * (base - b.back().c) / base) + "% under its close when added)";
      else if(days > 5) why = "aged out (5 sessions)";
      p["sessions"] = days; p["last_day"] = last_day; p["close"] = b.back().c; p["streak"] = streak;
      p["drop_streak_pct"] = std::round(drop_streak * 100) / 100; p["drop_day_pct"] = std::round(drop_day * 100) / 100;
      if(!why.empty()) { p["left"] = today; p["why_left"] = why; gone.push_back(p); }
      else keep.push_back(p);
      continue;
    }
    if(!new_hit) continue;
    const json &ps = prem["stocks"][sym];
    double score = std::max(drop_streak, drop_day) + (ps.value("in", false) ? 2.0 : 0.0);
    json p = {{"ticker", sym}, {"added", today}, {"added_close", b.back().c}, {"last_day", last_day}, {"sessions", 0},
              {"close", b.back().c}, {"streak", streak}, {"drop_streak_pct", std::round(drop_streak * 100) / 100},
              {"drop_day_pct", std::round(drop_day * 100) / 100}, {"atr_pct", std::isnan(atrp) ? json() : json(std::round(atrp * 100) / 100)},
              {"sma100", std::isnan(s100) ? json() : json(std::round(s100 * 100) / 100)}, {"premium_in", ps.value("in", false)},
              {"market_cap", ps.value("market_cap", json())}, {"score", std::round(score * 100) / 100},
              {"why", streak >= 2 && drop_streak >= 3.0 ? std::to_string(streak) + " losing days, -" + fmt("%.1f", drop_streak) + "%"
                                                       : "one-day drop -" + fmt("%.1f", drop_day) + "%"}};
    keep.push_back(p);
  }
  std::vector<json> ks(keep.begin(), keep.end());
  std::stable_sort(ks.begin(), ks.end(), [](const json &a, const json &b) { return a.value("score", 0.0) > b.value("score", 0.0); });
  json out = {{"generated", today}, {"universe", (long)syms.size()}, {"with_bars", (long)bars.size()}, {"prospects", ks}, {"left_today", gone}};
  write_atomic(dir + "/prospects.json", out.dump(1) + "\n");
  std::string csv = "Ticker,Added,Sessions,Close,Streak,Drop_Streak_Pct,Drop_Day_Pct,ATR_Pct,Score,Why\n";
  for(auto &p : ks)
    csv += p.value("ticker", "") + "," + p.value("added", "") + "," + std::to_string(p.value("sessions", 0)) + "," + fmt("%.2f", p.value("close", 0.0)) + "," +
           std::to_string(p.value("streak", 0)) + "," + fmt("%.2f", p.value("drop_streak_pct", 0.0)) + "," + fmt("%.2f", p.value("drop_day_pct", 0.0)) + "," +
           (p["atr_pct"].is_number() ? fmt("%.2f", p["atr_pct"].get<double>()) : "") + "," + fmt("%.2f", p.value("score", 0.0)) + ",\"" + p.value("why", "") + "\"\n";
  write_atomic(dir + "/prospects.csv", csv);
  // the TAM / FAM hand-off: a processed watch list in every profile
  std::string wl = "# NAME:Bounce prospects\n# PROC:YES\n# premium stocks after losing days (osa_bounce_list, " + today + ")\n";
  for(auto &p : ks) wl += p.value("ticker", "") + "\n";
  if(fs::is_directory(data + "/profiles", ec))
    for(auto &e : fs::directory_iterator(data + "/profiles", ec))
      if(fs::is_directory(e.path() / "watchlists", ec)) write_atomic((e.path() / "watchlists" / "bounce.txt").string(), wl);
  std::cout << "bounce list " << today << ": " << ks.size() << " prospects (" << gone.size() << " left today) from " << bars.size()
            << " premium stocks with bars:";
  for(size_t i = 0; i < ks.size() && i < 10; i++) std::cout << " " << ks[i].value("ticker", "");
  std::cout << "\n";
  return 0;
}

int picks(const std::string &data, const std::string &picks_bin, int top) {
  json pr = read_json(data + "/var/osa_bounce/prospects.json");
  if(!pr.is_object() || !pr.contains("prospects")) { std::cerr << "osa_bounce_list: no prospects yet\n"; return 1; }
  int n = 0;
  for(auto &p : pr["prospects"]) {
    if(n >= top) break;
    std::string t = p.value("ticker", "");
    if(t.empty()) continue;
    std::string cmd = shell_quote(picks_bin) + " add " + shell_quote(t) + " --reason " + shell_quote("bounce prospect: " + p.value("why", "")) +
                      " --expires day --sessions regular --user bounce 2>&1";
    FILE *f = popen(cmd.c_str(), "r");
    if(!f) continue;
    char buf[512];
    std::string outp;
    while(fgets(buf, sizeof buf, f)) outp += buf;
    int rc = pclose(f);
    std::cout << t << ": " << (rc == 0 ? "picked" : "not picked") << " " << outp.substr(0, 160) << (outp.empty() || outp.back() == '\n' ? "" : "\n");
    if(rc == 0) n++;
  }
  std::cout << "bounce picks: " << n << " added\n";
  return 0;
}

}  // namespace

int main(int argc, char **argv) {
  if(argc < 2 || std::string(argv[1]) == "-h" || std::string(argv[1]) == "--help") {
    std::cout << "usage: osa_bounce_list refresh [--data ROOT] [--osa-fetch BIN] | picks [--data ROOT] [--top N] [--picks BIN]\n";
    return argc < 2 ? 2 : 0;
  }
  std::string cmd = argv[1], data, fbin, pbin;
  int top = 3;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--data" && i + 1 < argc) data = argv[++i];
    else if(a == "--osa-fetch" && i + 1 < argc) fbin = argv[++i];
    else if(a == "--picks" && i + 1 < argc) pbin = argv[++i];
    else if(a == "--top" && i + 1 < argc) top = std::atoi(argv[++i]);
    else { std::cerr << "osa_bounce_list: unknown option " << a << "\n"; return 2; }
  }
  if(data.empty()) { const char *e = std::getenv("OSA_DATA"); data = e && *e ? e : std::string(std::getenv("HOME") ? std::getenv("HOME") : ".") + "/osa_data"; }
  std::string self = fs::path(argv[0]).parent_path().string();
  if(fbin.empty()) fbin = self + "/osa_fetch";
  if(pbin.empty()) pbin = self + "/osa_sip_picks";
  if(cmd == "refresh") return refresh(data, fbin);
  if(cmd == "picks") return picks(data, pbin, top);
  std::cerr << "osa_bounce_list: unknown command " << cmd << "\n";
  return 2;
}
