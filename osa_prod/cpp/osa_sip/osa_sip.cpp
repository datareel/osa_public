// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/01/2026
// Date Last Modified: 11/24/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
// ----------------------------------------------------------- //
/*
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

osa_sip: the stocks in play page (ocacore.com/stocks/sip/) as a
native window (personal, 2026-11-01: "a C++ GUI that looks exactly like the
SIP webpage with the same charts and tabs"). Read only, from the same
files the website shows (screeners/sip/reports):

  Pre-market / Day / After-hours / Overnight top 10   sip_daytrade_top10_<phase>.csv
      with each session's chart charts/sip_daytrade_summary_<phase>.png
  Blended                                             sip_daytrade_top10.csv and
      charts/sip_daytrade_summary.png
  Pre-market / Intraday / After-hours gainers         sip_movers_<phase>.csv

The tabs follow the clock as the page does: the live session first
(overnight 8 PM - 4 AM ET on Sunday to Thursday nights; outside the
sessions the after-hours list), then the others in time order, Blended,
then the gainers. Each session tab says whether its list is the active
session's or the last one, from the run stamp the website reads. The
files are checked every 5 seconds and re-read when they change (the page
reloads every 5 minutes). Double-click (or Enter on) a ticker to open the
manual order window with it (cpp/bin/osa_manual_trade, else the Tk one).

The chart pane shows the session's chart, the selected pick's candles, or
(2026-11-24) the selected pick's forecast cone: osa_sip_cone's chart of
the pick (forecast/charts/sip_forecast_<TICKER>_<phase>.png, the newest
cone run of the tab's session) and, in the pick's detail, the cone in
words from that run's sip_forecast_<stamp>.json (internal, not advice).

  osa_sip [--data=DIR] [--osa-home=DIR] [--snapshot=FILE.png] [--dump] [--dump-cone]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/filename.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/config.h>
#include <wx/splitter.h>
#include <wx/stdpaths.h>

#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <time.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <regex>
#include <sstream>
#include <string>
#include <vector>

#include "chart_panel.h"
#include "command_runner.h"
#include "score_widgets.h"
#include "tech_check.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"
#include "nlohmann/json.hpp"

using namespace osamon;

const char *VersionString = "0.12";
const char *ProgramDescription = "OSA monitor: stocks in play (the SIP page)";

struct Options {
  std::string root = DefaultDataRoot();
  std::string osa_home = DefaultOsaHome();
  std::string snapshot;
  bool dump = false, dump_cone = false;
  int select = 0;                     // --select=N: row N of the first tab selected at start
  std::string test_trade;             // --test-trade=ROW:long|short[:PRICE]: print the order window's command, exit
  std::string test_click;             // --test-click=IX,IY[,short]: a click on that PNG pixel of the first tab's chart
  std::string chart;                  // --chart=session|pick|cone: the chart pane to start with (not saved)
  bool chart_only = false;            // --chart-only: start with the table hidden (not saved)
  std::string test_menu;
  std::string test_hover;             // --test-hover=PRICE: the pick chart's crosshair there once its candles are in              // --test-menu=ROW[:PRICE]: print the right-click menu of that pick, open nothing
};
static Options options;

static std::string Reports() { return options.root + "/screeners/sip/reports"; }
// The full copies of the public lists: var/internal (proc/internal until the 2026-11-02n migration copied it)
static std::string Internal() { return osadb::Pick(options.root + "/var/internal", options.root + "/proc/internal"); }

// ----------------------------------------------------------- //
// The page's sessions and tabs (sip/index.php)
// ----------------------------------------------------------- //

struct Session { const char *key, *name, *list_label, *gainers_label; int start, end; };
static const Session SESSIONS[4] = {
  { "pre", "pre-market", "Pre-market top 10", "Pre-market gainers", 240, 570 },
  { "regular", "intraday", "Day top 10", "Intraday gainers", 570, 960 },
  { "post", "after-hours", "After-hours top 10", "After-hours gainers", 960, 1200 },
  { "night", "overnight", "Overnight top 10", "", 1200, 240 },
};

static struct tm Eastern(time_t t)
{
  // the website's clock: America/New_York (the workstation runs on Eastern time; TZ wins when set)
  struct tm lt;
  localtime_r(&t, &lt);
  return lt;
}

static bool InNight(const struct tm &d)
{
  int m = d.tm_hour * 60 + d.tm_min, wd = d.tm_wday;          // 0 = Sunday
  return (m >= 1200 && (wd == 0 || (wd >= 1 && wd <= 4))) || (m < 240 && wd >= 1 && wd <= 5);
}

static std::string EveningOf(time_t t)
{
  struct tm d = Eastern(t);
  if(d.tm_hour * 60 + d.tm_min < 240) { t -= 24 * 3600; d = Eastern(t); }
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &d);
  return buf;
}

// osa_sip_session_order(): the live session first, then the others in time order
static std::vector<int> SessionOrder(time_t now)
{
  struct tm d = Eastern(now);
  int m = d.tm_hour * 60 + d.tm_min, first = 2;
  if(InNight(d)) first = 3;
  else if(d.tm_wday >= 1 && d.tm_wday <= 5) {
    for(int i = 0; i < 3; i++) if(m >= SESSIONS[i].start && m < SESSIONS[i].end) first = i;
  }
  std::vector<int> out;
  for(int k = 0; k < 4; k++) out.push_back((first + k) % 4);
  return out;
}

// The run stamp the screener writes first in a fragment (<!-- osa-sip-run phase=pre epoch=... -->), else the
// file's time; 0 when the fragment is missing
static time_t RunTime(const std::string &fragment)
{
  std::ifstream in(fragment);
  if(!in) return 0;
  std::string line;
  std::getline(in, line);
  std::smatch m;
  if(std::regex_search(line, m, std::regex("osa-sip-run phase=\\w+ epoch=(\\d+)"))) return (time_t)atoll(m[1].str().c_str());
  return FileMtime(fragment);
}

static std::string StampText(time_t t)
{
  struct tm d = Eastern(t);
  char buf[64];
  strftime(buf, sizeof(buf), "%a %b %e, %Y %l:%M %p ET", &d);
  std::string s = buf;
  for(size_t p; (p = s.find("  ")) != std::string::npos;) s.erase(p, 1);
  return s;
}

// osa_sip_session_status(): "Active <name> session, as of ..." or "Last <name> session, from ..."
static std::string SessionStatus(const Session &s, time_t run, time_t now, bool *active)
{
  if(!run) { *active = false; return ""; }
  auto in = [&](time_t t) {
    struct tm d = Eastern(t);
    if(std::string(s.key) == "night") return InNight(d);
    int m = d.tm_hour * 60 + d.tm_min;
    return d.tm_wday >= 1 && d.tm_wday <= 5 && m >= s.start && m < s.end;
  };
  bool same = std::string(s.key) == "night" ? EveningOf(run) == EveningOf(now)
                                            : EveningOf(run + 4 * 3600) == EveningOf(now + 4 * 3600);
  *active = in(now) && in(run) && same;
  return (*active ? "Active " : "Last ") + std::string(s.name) + " session, " + (*active ? "as of " : "from ") + StampText(run);
}

// ----------------------------------------------------------- //
// The tables: the cards' fields (session lists), the web table (overnight) and the gainers columns
// ----------------------------------------------------------- //

struct Col { const char *title; int width; const char *key; char kind; };   // kind: i int, s text, m money, p pct, n number
// Ticker first (design rule 2026-11-01); 'T' = the technical gate (techcheck.py), 'Q' = the score's news / technical points
static const std::vector<Col> LIST_COLS = {
  {"Ticker", 8, "Ticker", 's'}, {"#", 4, "DT_Rank", 'i'}, {"Score", -6, "Day_Trade_Score", 'n'},
  {"Tech", 10, "", 'T'}, {"News / tech pts", -14, "", 'Q'},
  {"Price", -9, "Reference_Price", 'm'}, {"Move", -8, "Session_Move", 'p'}, {"Buy", -9, "Buy_Start", 'm'},
  {"Add", -9, "Add_Price", 'm'}, {"Stop", -9, "Stop_Exit", 'm'}, {"Target 1", -9, "Sell_Target_1", 'm'},
  {"Target 2", -9, "Sell_Target_2", 'm'}, {"Target 3", -9, "Sell_Target_3", 'm'}, {"Peak", -9, "Sell_Target_4", 'm'},
  {"R:R", -6, "Reward_Risk", 'n'}, {"Company", 30, "Company", 's'} };
static const std::vector<Col> NIGHT_COLS = {
  {"Ticker", 8, "Ticker", 's'}, {"#", 4, "DT_Rank", 'i'}, {"Score", -6, "Night_Score", 'i'},
  {"Tech", 10, "", 'T'}, {"News / tech pts", -14, "", 'Q'},
  {"Run prob", -8, "Run_Prob", 'P'}, {"News", 50, "", 'N'}, {"Price", -9, "Reference_Price", 'm'},
  {"Move", -8, "Session_Move", 'p'}, {"Buy", -9, "Buy_Start", 'm'}, {"Stop", -9, "Stop_Exit", 'm'},
  {"Target 1", -9, "Sell_Target_1", 'm'}, {"Target 2", -9, "Sell_Target_2", 'm'} };
static const std::vector<Col> MOVERS_COLS = {      // report_movers.MOVERS_COLUMNS
  {"Ticker", 8, "Ticker", 's'}, {"#", 4, "Rank", 'i'}, {"Change", -8, "Change", 'p'}, {"Price", -9, "Price", 'm'},
  {"Rel. volume", -10, "Rel_Volume", 'n'}, {"Gap", -8, "Gap", 'p'}, {"Avg volume", -11, "Avg_Volume", 'b'},
  {"Market cap", -11, "Market_Cap", 'b'}, {"Company", 34, "Company", 's'} };
static const std::vector<Col> POST_COLS = {        // report_movers.POST_COLUMNS
  {"Ticker", 8, "Ticker", 's'}, {"#", 4, "Rank", 'i'}, {"After-hours change", -17, "Change", 'p'},
  {"After-hours price", -16, "Price", 'm'}, {"After-hours volume", -17, "AH_Volume", 'b'}, {"Day change", -10, "Day_Change", 'p'},
  {"Avg volume", -11, "Avg_Volume", 'b'}, {"Market cap", -11, "Market_Cap", 'b'}, {"Company", 30, "Company", 's'} };

static std::string Cell(const CsvRow &r, const Col &c)
{
  std::string raw = c.key[0] ? CsvStr(r, c.key) : std::string();
  if(c.kind == 'N') {
    std::string rating = CsvStr(r, "News_Hot_Rating"), title = CsvStr(r, "News_Hot_Title"), rule = CsvStr(r, "News_Hot_Rule");
    if(title.empty() && !rule.empty() && rule.compare(0, 7, "no rule") != 0) title = "(" + rule + ")";
    return rating.empty() ? CsvStr(r, "Sources") : rating + ": " + title;
  }
  if(c.kind == 'T') {
    std::string pass = CsvStr(r, "Tech_Pass"), n = CsvStr(r, "Tech_Passed");
    if(pass.empty()) return "n/a";
    return (pass == "True" ? "pass " : "refused ") + n;
  }
  if(c.kind == 'Q') {
    std::string news = CsvStr(r, "News_Points"), tech = CsvStr(r, "Tech_Points");
    if(news.empty() && tech.empty()) return "";
    char buf[48];
    snprintf(buf, sizeof(buf), "%.0f / %.0f", atof(news.c_str()), atof(tech.c_str()));
    return buf;
  }
  if(c.kind == 's') return raw;
  if(raw.empty() || raw == "nan" || raw == "NaN") return "";
  double v = atof(raw.c_str());
  char buf[48];
  switch(c.kind) {
    case 'i': snprintf(buf, sizeof(buf), "%.0f", v); break;
    case 'm': snprintf(buf, sizeof(buf), fabs(v) >= 1 ? "%.2f" : "%.4f", v); break;
    case 'p': snprintf(buf, sizeof(buf), "%+.1f%%", 100 * v); break;
    case 'P': snprintf(buf, sizeof(buf), "%.0f%%", 100 * v); break;
    case 'b': {
      const char *u = ""; double x = v;
      if(fabs(x) >= 1e12) { x /= 1e12; u = "T"; } else if(fabs(x) >= 1e9) { x /= 1e9; u = "B"; }
      else if(fabs(x) >= 1e6) { x /= 1e6; u = "M"; } else if(fabs(x) >= 1e3) { x /= 1e3; u = "K"; }
      snprintf(buf, sizeof(buf), *u ? "%.2f%s" : "%.0f%s", x, u); break;
    }
    default: snprintf(buf, sizeof(buf), "%.1f", v);
  }
  return buf;
}

// One tab: what the page shows in it
struct View {
  std::string key, label, csv, chart, fragment;   // files under reports/
  const Session *session = nullptr;               // the session lists
  const std::vector<Col> *cols = nullptr;
  std::vector<CsvRow> rows;
  time_t csv_mtime = 0, chart_mtime = 0, run = 0;

  // The list to read: its full copy (news columns included) - the night list's internal file, else the public
  // file's internal twin (var/internal/screeners/sip/reports/..., proc/internal before 2026-11-02n); the public file
  // under reports/ has no news
  // (it goes to the website), so it is read only on an install from before the twins.
  std::string CsvPath() const {
    std::string full = session && std::string(session->key) == "night"
                         ? osadb::Pick(options.root + "/var/osa_sip/night", options.root + "/proc/osa_sip/night") +
                               "/sip_daytrade_top10_night_full.csv"
                         : Internal() + "/screeners/sip/reports/" + csv;
    return FileMtime(full) ? full : Reports() + "/" + csv;
  }

  bool Load() {     // true when anything changed
    std::string path = CsvPath();
    time_t m = FileMtime(path), c = chart.empty() ? 0 : FileMtime(Reports() + "/charts/" + chart);
    time_t r = fragment.empty() ? m : RunTime(Reports() + "/" + fragment);
    if(m == csv_mtime && c == chart_mtime && r == run) return false;
    rows = ReadCsvFile(path);
    csv_mtime = m; chart_mtime = c; run = r;
    return true;
  }
  bool Exists() const { return FileMtime(Reports() + "/" + (fragment.empty() ? csv : fragment)) != 0; }
};

// The page's tabs in its order (the session lists that exist, Blended, the gainers that exist)
static std::vector<View> PageViews(time_t now)
{
  std::vector<View> out;
  std::vector<int> order = SessionOrder(now);
  for(int i : order) {
    const Session &s = SESSIONS[i];
    View v;
    v.key = std::string("dt-") + s.key; v.label = s.list_label; v.session = &s;
    v.csv = std::string("sip_daytrade_top10_") + s.key + ".csv";
    v.fragment = std::string("sip_daytrade_") + s.key + ".inc.html";
    v.chart = std::string("sip_daytrade_summary_") + s.key + ".png";
    v.cols = std::string(s.key) == "night" ? &NIGHT_COLS : &LIST_COLS;
    if(v.Exists()) out.push_back(v);
  }
  View blended;
  blended.key = "daytrade"; blended.label = out.empty() ? "Day trade top 10" : "Blended";
  blended.csv = "sip_daytrade_top10.csv"; blended.fragment = "sip_report.inc.html"; blended.chart = "sip_daytrade_summary.png";
  blended.cols = &LIST_COLS;
  out.push_back(blended);
  for(int i : order) {
    const Session &s = SESSIONS[i];
    if(!*s.gainers_label) continue;
    View v;
    v.key = s.key; v.label = s.gainers_label;
    v.csv = std::string("sip_movers_") + s.key + ".csv";
    v.fragment = std::string("sip_movers_") + s.key + ".inc.html";
    v.cols = std::string(s.key) == "post" ? &POST_COLS : &MOVERS_COLS;
    if(v.Exists()) out.push_back(v);
  }
  return out;
}

static std::vector<std::vector<std::string>> TableRows(const View &v)
{
  std::vector<std::vector<std::string>> rows;
  for(const CsvRow &r : v.rows) {
    std::vector<std::string> row;
    for(const Col &c : *v.cols) row.push_back(Cell(r, c));
    rows.push_back(row);
  }
  return rows;
}

// The selected pick: the technical gate's checks, the score's news and technical points, the verdict, the trader's
// last technical refusal and the news (internal: this window is a desktop app, never the website)
static std::string PickDetail(const CsvRow &r)
{
  std::string t = CsvStr(r, "Ticker"), out = t + "   " + TechText(r);
  std::string refused = LastTechRefusal(options.root, t);
  out += "Trader: " + (refused.empty() ? std::string("no technical refusal today") : "refused " + refused) + "\n";
  if(!NewsConfigured(options.root)) out += std::string(NewsNotConfigured()) + "\n";
  else {
    std::string rating = CsvStr(r, "News_Hot_Rating"), title = CsvStr(r, "News_Hot_Title");
    if(title.empty()) title = CsvStr(r, "Latest_News");
    std::string rule = CsvStr(r, "News_Hot_Rule");
    out += "News: " + (rating.empty() && title.empty() ? std::string("none on the list") :
                       rating + (rule.empty() ? "" : " (" + rule + ")") + (title.empty() ? "" : "  " + title)) + "\n";
  }
  return out;
}

// ----------------------------------------------------------- //
// The forecast cone (osa_sip_cone's files, read only): the run's forecasts
// forecast/sip_forecast_<stamp>.json and each pick's chart
// forecast/charts/sip_forecast_<TICKER>_<phase>.png (the newest run of
// that phase with the pick draws it). Internal only: never on the website.
// ----------------------------------------------------------- //

static std::string ForecastDir() { return Internal() + "/screeners/sip/reports/forecast"; }

static const char *ConePhaseName(const std::string &phase)
{
  return phase == "pre" ? "pre-market" : phase == "regular" ? "day" : phase == "post" ? "after-hours" : "?";
}

// The cone's run files, newest first (sip_forecast_YYYYmmdd_HHMMSS.json), at most `limit`
static std::vector<std::string> ConeRunFiles(size_t limit)
{
  std::vector<std::string> out;
  static const std::regex name("sip_forecast_\\d{8}_\\d{6}\\.json");
  std::error_code ec;
  for(std::filesystem::directory_iterator it(ForecastDir(), ec), end; !ec && it != end; it.increment(ec)) {
    std::string s = it->path().filename().string();
    if(std::regex_match(s, name)) out.push_back(s);
  }
  std::sort(out.rbegin(), out.rend());
  if(out.size() > limit) out.resize(limit);
  return out;
}

// One run file, parsed once (kept while its time is the same)
static const nlohmann::json &ConeRun(const std::string &file)
{
  static std::map<std::string, std::pair<time_t, nlohmann::json>> cache;
  std::string path = ForecastDir() + "/" + file;
  time_t m = FileMtime(path);
  auto it = cache.find(file);
  if(it != cache.end() && it->second.first == m) return it->second.second;
  std::ifstream in(path);
  nlohmann::json doc = in ? nlohmann::json::parse(in, nullptr, false) : nlohmann::json();
  if(doc.is_discarded() || !doc.is_object()) doc = nlohmann::json::object();
  cache[file] = { m, doc };
  return cache[file].second;
}

// The newest forecast of a ticker (in a run of `phase` when given) within the last 160 runs (about two days):
// the run and the pick, or false
static const size_t CONE_RUNS = 160;
static bool ConeFind(const std::string &ticker, const std::string &phase, nlohmann::json &run, nlohmann::json &pick)
{
  if(ticker.empty()) return false;
  for(const std::string &f : ConeRunFiles(CONE_RUNS)) {
    const nlohmann::json &doc = ConeRun(f);
    if(!phase.empty() && doc.value("phase", std::string()) != phase) continue;
    if(!doc.contains("picks") || !doc["picks"].is_array()) continue;
    for(const auto &p : doc["picks"])
      if(p.is_object() && p.value("ticker", std::string()) == ticker) { run = doc; pick = p; return true; }
  }
  return false;
}

static std::string ConePrice(double v) { char b[32]; snprintf(b, sizeof b, v >= 1 ? "%.2f" : "%.4f", v); return b; }
static std::string ConePct(double v) { char b[32]; snprintf(b, sizeof b, "%.0f%%", 100 * v); return b; }
static bool ConeNum(const nlohmann::json &o, const char *k, double &v)
{
  if(!o.is_object() || !o.contains(k) || !o[k].is_number()) return false;
  v = o[k].get<double>();
  return std::isfinite(v);
}

static std::string ConeHhmm(const std::string &t) { return t.size() >= 16 ? t.substr(11, 5) : t; }

// The plain-words cone of one pick (the chart's label, in words): three lines
static std::string ConeText(const nlohmann::json &run, const nlohmann::json &f)
{
  std::string stamp = run.value("stamp", std::string()), phase = run.value("phase", std::string());
  std::string when = stamp.size() == 15 ? stamp.substr(0, 4) + "-" + stamp.substr(4, 2) + "-" + stamp.substr(6, 2) + " " +
                                              stamp.substr(9, 2) + ":" + stamp.substr(11, 2) : stamp;
  std::string origin = f.value("origin_time", std::string());
  double p0 = 0;
  ConeNum(f, "origin_price", p0);
  std::string out = "Forecast cone: " + std::string(ConePhaseName(phase)) + " run " + when + ", from " +
                    (origin.size() >= 16 ? origin.substr(11, 5) : origin) + " at " + ConePrice(p0) +
                    (f.value("baseline", true) ? "  (baseline: " + (f.contains("note") && f["note"].is_string() ? f["note"].get<std::string>()
                                                                                                         : std::string("no fitted model for this pick")) + ")"
                                               : "  (" + std::string(f.value("model", std::string()) == "spike" ? "spike cone" : "model") + " fit " +
                                                     run.value("model_fit_date", std::string("?")) + ")") + "\n";
  // the SIP class spike cone (11/25): the spike, the charts turning up and the latest Level 2 read
  if(f.contains("spike") && f["spike"].is_object()) {
    const auto &sp = f["spike"];
    double run_pct = 0, off = 0, vx = 0, age = 0;
    ConeNum(sp, "run_pct", run_pct); ConeNum(sp, "off_high_pct", off); ConeNum(sp, "volume_x", vx); ConeNum(sp, "age_min", age);
    char b[200];
    snprintf(b, sizeof b, "  spike from %s: %d min old, up %.1f%%, %.1f%% off its high, volume %.0fx; daily/4h turning up: %s\n",
             ConeHhmm(sp.value("start", std::string())).c_str(), (int)age, run_pct, off, vx, f.value("turn", std::string("?")).c_str());
    out += b;
    double sp_si = 0, sp_cx = 0, sq = 0;
    std::string sl;
    if(ConeNum(sp, "short_pct_float", sp_si)) { char c[64]; snprintf(c, sizeof c, "short interest %.1f%% of float", sp_si); sl += c; }
    if(ConeNum(sp, "shorts_traded_x", sp_cx)) { char c[64]; snprintf(c, sizeof c, ", %.1fx the shorted shares traded since the spike", sp_cx); sl += c; }
    if(ConeNum(f, "p_squeeze", sq)) sl += (sl.empty() ? "" : "; ") + std::string("squeeze leg (10%+ over the spike high in 4 h) ") + ConePct(sq);
    if(!sl.empty()) out += "  " + sl + "\n";
    if(f.contains("options") && f["options"].is_object()) {
      const auto &o = f["options"];
      std::string ol = "options: " + o.value("tag", std::string("?"));
      double r = 0;
      if(ConeNum(o, "call_put_ratio", r)) { char c[32]; snprintf(c, sizeof c, " (call/put %.2f)", r); ol += c; }
      if(o.contains("near_expiry") && o["near_expiry"].is_object()) {
        const auto &ne = o["near_expiry"];
        double ks = 0, kd = 0;
        ol += "; this week's expiry " + ne.value("tag", std::string("?"));
        if(ConeNum(ne, "busiest_strike", ks) && ConeNum(ne, "strike_vs_price_pct", kd)) { char c[64]; snprintf(c, sizeof c, ", busiest strike %g (%+.1f%%)", ks, kd); ol += c; }
      }
      if(o.contains("oi") && o["oi"].is_object() && o["oi"].contains("change") && o["oi"]["change"].is_string())
        ol += "; open interest " + o["oi"]["change"].get<std::string>();
      if(f.contains("options_lean") && f["options_lean"].is_string()) ol += "; lean " + f["options_lean"].get<std::string>();
      out += "  " + ol + "\n";
    }
  }
  if(f.contains("level2") && f["level2"].is_object()) {
    const auto &l2 = f["level2"];
    out += "  Level 2 (" + ConeHhmm(l2.value("time", std::string())) + "): full book " + l2.value("full_book", std::string("?")) +
           ", near the price " + l2.value("imbalance", std::string("?")) + ", spread " + l2.value("spread", std::string("?")) +
           (l2.contains("tape_side") && l2["tape_side"].is_string() ? ", tape " + l2["tape_side"].get<std::string>() : std::string()) +
           (f.contains("rebound_confirmed") && f["rebound_confirmed"].is_boolean() ? (f["rebound_confirmed"].get<bool>() ? "; rebound CONFIRMED" : "; rebound not confirmed") : "") + "\n";
  }
  const nlohmann::json *last = nullptr;
  int last_h = 0;
  if(f.contains("horizons") && f["horizons"].is_object())
    for(int h : {5, 15, 30, 60, 120, 240}) {
      std::string k = std::to_string(h);
      if(!f["horizons"].contains(k)) continue;
      const auto &ho = f["horizons"][k];
      double q;
      if(ho.is_object() && !ho.value("cut", true) && ConeNum(ho, "q10", q)) { last = &ho; last_h = h; }
    }
  if(last) {
    double q10 = 0, q25 = 0, q50 = 0, q75 = 0, q90 = 0, up = 0;
    ConeNum(*last, "q10", q10); ConeNum(*last, "q25", q25); ConeNum(*last, "q50", q50);
    ConeNum(*last, "q75", q75); ConeNum(*last, "q90", q90); ConeNum(*last, "p_up", up);
    out += "  " + (last_h >= 120 ? std::to_string(last_h / 60) + " h" : std::to_string(last_h) + " min") + " ahead: 80% between " + ConePrice(q10) + " and " + ConePrice(q90) +
           ", 50% between " + ConePrice(q25) + " and " + ConePrice(q75) + ", median " + ConePrice(q50) +
           ", chance up " + ConePct(up) + "\n";
  }
  else out += "  no horizon fits before the session end\n";
  std::string odds;
  double v;
  if(ConeNum(f, "p_t1_first", v)) odds += "  T1 before the stop " + ConePct(v);
  if(ConeNum(f, "p_new_high", v)) odds += (f.value("model", std::string()) == "spike" ? "  new spike high within 1 h " : "  new session high ") + ConePct(v);
  if(ConeNum(f, "worst_dip_pct", v)) { char b[48]; snprintf(b, sizeof b, "  worst dip %.1f%%", v); odds += b; }
  if(ConeNum(f, "window_min", v) && v > 0) odds += "  over the next " + std::to_string((int)v) + " min";
  out += odds.empty() ? std::string("  no odds (too close to the session end)\n") : "  " + odds.substr(2) + "\n";
  return out;
}

// The cone of a tab's pick: the tab's session runs (pre, day, after-hours), any session's for Blended; overnight
// has no cone
static std::string ConePhaseOf(const Session *s) { return s ? (std::string(s->key) == "night" ? "-" : s->key) : ""; }

static std::string ConeDetail(const std::string &ticker, const std::string &phase, std::string *png = nullptr)
{
  if(png) png->clear();
  if(phase == "-") return "Forecast cone: none overnight (the cone runs in the pre-market, day and after-hours sessions)\n";
  nlohmann::json run, pick;
  if(!ConeFind(ticker, phase, run, pick))
    return "Forecast cone: none for " + ticker + " in the last " + std::to_string(CONE_RUNS) + " cone runs" +
           (phase.empty() ? "" : std::string(" of the ") + ConePhaseName(phase) + " session") + "\n";
  if(png) *png = ForecastDir() + "/charts/sip_forecast_" + ticker + "_" + run.value("phase", std::string()) + ".png";
  return ConeText(run, pick);
}

// --dump-cone: each session's newest cone run with its picks (the same text in osa_public's Tk window)
static int DumpCone()
{
  std::vector<std::string> files = ConeRunFiles(CONE_RUNS);
  for(const char *phase : {"pre", "regular", "post"}) {
    const nlohmann::json *doc = nullptr;
    for(const std::string &f : files) {
      const nlohmann::json &d = ConeRun(f);
      if(d.value("phase", std::string()) == phase) { doc = &d; break; }
    }
    if(!doc || !doc->contains("picks") || !(*doc)["picks"].is_array()) {
      printf("== Forecast cone, %s: no run\n", ConePhaseName(phase));
      continue;
    }
    printf("== Forecast cone, %s (%zu)  run %s\n", ConePhaseName(phase), (*doc)["picks"].size(),
           doc->value("stamp", std::string()).c_str());
    for(const auto &p : (*doc)["picks"]) {
      if(!p.is_object()) continue;
      printf("%s\n%s", p.value("ticker", std::string()).c_str(), ConeText(*doc, p).c_str());
    }
  }
  return 0;
}

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

// A PNG scaled to the panel's width, as the page's chart image: the chart fills the pane's width (up to 1.5x) and
// scrolls when it is taller than the pane, so the labels stay readable; it is never shrunk to fit the height
class SessionChart : public wxScrolled<wxPanel> {
public:
  explicit SessionChart(wxWindow *parent) : wxScrolled<wxPanel>(parent, wxID_ANY) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetScrollRate(0, 20);
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC dc(this);
      dc.SetBackground(wxBrush(pal.bg)); dc.Clear();
      if(!img_.IsOk()) {
        if(!message_.empty()) {
          dc.SetFont(UiFont(10));
          dc.SetTextForeground(pal.muted);
          dc.DrawText(wxString::FromUTF8(message_), 16, 16);
        }
        return;
      }
      Layout_();
      if(!scaled_.IsOk() || scaled_.GetWidth() != w_ || scaled_.GetHeight() != h_)
        scaled_ = wxBitmap(img_.Scale(w_, h_, wxIMAGE_QUALITY_HIGH));
      DoPrepareDC(dc);
      dc.DrawBitmap(scaled_, x0_, y0_);
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Layout_(); Refresh(); e.Skip(); });
    // A click on a pick's row (the chart's click map): the hover shows the price under the mouse, a left click
    // starts a Buy long ticket at it and a right click a Sell short one (after the double-click time, so a
    // double-click still only enlarges); the frame opens the order window, nothing is sent from here
    Bind(wxEVT_MOTION, [this](wxMouseEvent &e) {
      std::string t, what; double price = 0;
      bool hit = Hit(e.GetPosition(), t, price, what);
      SetCursor(hit ? wxCursor(wxCURSOR_CROSS) : wxNullCursor);
      if(on_hover) on_hover(hit ? wxString::FromUTF8(t + " " + Price(price) + " (" + what + "): click = Buy long, "
                                                     "right-click = more (sell held, sell short)") : wxString());
      e.Skip();
    });
    Bind(wxEVT_LEAVE_WINDOW, [this](wxMouseEvent &e) { if(on_hover) on_hover(wxString()); e.Skip(); });
    click_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) {
      if(on_pick && !pending_ticker_.empty()) on_pick(pending_ticker_, pending_price_, "long");
      pending_ticker_.clear();
    });
    Bind(wxEVT_LEFT_UP, [this](wxMouseEvent &e) {
      std::string t, what; double price = 0;
      if(Hit(e.GetPosition(), t, price, what)) {
        pending_ticker_ = t; pending_price_ = price;
        int ms = wxSystemSettings::GetMetric(wxSYS_DCLICK_MSEC);
        click_timer_.StartOnce(ms > 0 && ms < 1000 ? ms + 50 : 450);
      }
      e.Skip();
    });
    Bind(wxEVT_RIGHT_UP, [this](wxMouseEvent &e) {
      std::string t, what; double price = 0;
      if(Hit(e.GetPosition(), t, price, what) && on_menu) on_menu(t, price, e.GetPosition());
      e.Skip();
    });
    // double-click: the chart at full size in its own scrollable window (like the page's click-to-enlarge)
    Bind(wxEVT_LEFT_DCLICK, [this](wxMouseEvent &) {
      click_timer_.Stop();
      pending_ticker_.clear();
      if(!img_.IsOk()) return;
      wxFrame *f = new wxFrame(wxGetTopLevelParent(this), wxID_ANY, "OSA stocks in play - chart",
                               wxDefaultPosition, wxSize(std::min(img_.GetWidth() + 30, 1600), std::min(img_.GetHeight() + 50, 1000)));
      wxScrolledWindow *sw = new wxScrolledWindow(f);
      sw->SetScrollRate(10, 10);
      wxStaticBitmap *bmp = new wxStaticBitmap(sw, wxID_ANY, wxBitmap(img_));
      wxBoxSizer *bs = new wxBoxSizer(wxVERTICAL);
      bs->Add(bmp, 0, wxALL, 4);
      sw->SetSizer(bs);
      sw->FitInside();
      f->Show();
    });
    SetToolTip("Scroll for the rest of the chart; double-click to see it at full size");
  }
  std::function<void(const std::string &, double, const std::string &)> on_pick;   // ticker, price, long|short
  std::function<void(const std::string &, double, const wxPoint &)> on_menu;      // the right-click menu
  std::function<void(const wxString &)> on_hover;

  // The chart's click map (charts.click_map, written beside the chart's internal twin): used only when it was
  // written with this PNG (same size, not older than it); without one a click does nothing
  void LoadClickMap(const std::string &json_path, const std::string &png_path) {
    rows_.clear();
    if(!img_.IsOk() || json_path.empty() || FileMtime(json_path) + 5 < FileMtime(png_path)) return;
    std::ifstream in(json_path);
    nlohmann::json doc = nlohmann::json::parse(in, nullptr, false);
    if(doc.is_discarded() || doc.value("width", 0) != img_.GetWidth() || doc.value("height", 0) != img_.GetHeight()) return;
    for(const auto &r : doc.value("rows", nlohmann::json::array())) {
      ClickRow c;
      c.ticker = r.value("ticker", "");
      c.y0 = r.value("y0", 0.0); c.y1 = r.value("y1", 0.0);
      if(r.contains("scale") && r["scale"].is_object()) {
        const auto &sc = r["scale"];
        c.scale = true;
        c.x0 = sc.value("x0", 0.0); c.p0 = sc.value("p0", 0.0); c.x1 = sc.value("x1", 0.0); c.p1 = sc.value("p1", 0.0);
        if(c.x1 - c.x0 < 1) c.scale = false;
      }
      for(const auto &l : r.value("levels", nlohmann::json::array()))
        c.levels.push_back({ l.value("name", ""), l.value("price", 0.0), l.value("x", 0.0) });
      if(!c.ticker.empty() && c.y1 > c.y0) rows_.push_back(c);
    }
  }
  bool HasClickMap() const { return !rows_.empty(); }

  // The pick and price at a point of the panel: on an overnight ladder the price under the mouse (to the tick),
  // elsewhere the nearest level (buy, T1) within 30 pixels of the PNG
  bool Hit(const wxPoint &client, std::string &ticker, double &price, std::string &what) const {
    double ix, iy;
    if(rows_.empty() || !ToImage(client, ix, iy)) return false;
    for(const ClickRow &c : rows_) {
      if(iy < c.y0 || iy > c.y1) continue;
      if(c.scale && ix >= c.x0 - 15 && ix <= c.x1 + 15) {
        double p = c.p0 + (std::min(std::max(ix, c.x0), c.x1) - c.x0) / (c.x1 - c.x0) * (c.p1 - c.p0);
        double tick = p >= 1 ? 0.01 : 0.0001;
        price = std::round(p / tick) * tick;
        ticker = c.ticker;
        what = "price";
        for(const auto &l : c.levels)                           // on a level's tick: exactly that level
          if(std::abs(ix - std::get<2>(l)) <= 3) { price = std::get<1>(l); what = std::get<0>(l); }
        return price > 0;
      }
      double best = 31;
      for(const auto &l : c.levels) {
        double d = std::abs(ix - std::get<2>(l));
        if(d < best && std::get<1>(l) > 0) { best = d; price = std::get<1>(l); what = std::get<0>(l); ticker = c.ticker; }
      }
      return best < 31;
    }
    return false;
  }
  // A pixel of the PNG as a point of the panel's client area (the inverse of ToImage; --test-click)
  wxPoint FromImage(double ix, double iy) const {
    return CalcScrolledPosition(wxPoint((int)std::lround(ix * k_ + x0_), (int)std::lround(iy * k_ + y0_)));
  }
  static std::string Price(double p) {
    char buf[32];
    snprintf(buf, sizeof buf, p >= 1 ? "%.2f" : "%.4f", p);
    return buf;
  }
  // A point in the panel's client area as a pixel of the PNG (false: outside the chart)
  bool ToImage(const wxPoint &client, double &ix, double &iy) const {
    if(!img_.IsOk() || k_ <= 0) return false;
    wxPoint u = CalcUnscrolledPosition(client);
    ix = (u.x - x0_) / k_; iy = (u.y - y0_) / k_;
    return ix >= 0 && iy >= 0 && ix < img_.GetWidth() && iy < img_.GetHeight();
  }
  void SetImage(const std::string &path) {
    img_ = wxImage();
    scaled_ = wxBitmap();
    if(!path.empty() && FileMtime(path)) img_.LoadFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
    Layout_();
    Refresh();
  }
  bool HasImage() const { return img_.IsOk(); }
  void SetMessage(const std::string &m) { message_ = m; Refresh(); }   // shown when there is no image
  const wxImage &Image() const { return img_; }

private:
  // the scale (fit to the width, at most 1.5x), the scaled size, its offset and the scroll area
  void Layout_() {
    wxSize sz = GetClientSize();
    if(!img_.IsOk() || sz.x < 10) { k_ = 0; SetVirtualSize(sz); return; }
    k_ = std::min(1.5, (double)sz.x / img_.GetWidth());
    w_ = std::max(1, (int)(img_.GetWidth() * k_)); h_ = std::max(1, (int)(img_.GetHeight() * k_));
    x0_ = std::max(0, (sz.x - w_) / 2); y0_ = std::max(0, (sz.y - h_) / 2);
    SetVirtualSize(sz.x, std::max(sz.y, h_));
  }
  struct ClickRow {
    std::string ticker;
    double y0 = 0, y1 = 0;
    bool scale = false;
    double x0 = 0, p0 = 0, x1 = 0, p1 = 0;
    std::vector<std::tuple<std::string, double, double>> levels;     // name, price, x
  };
  std::vector<ClickRow> rows_;
  wxTimer click_timer_;
  std::string pending_ticker_;
  double pending_price_ = 0;
  wxImage img_;
  wxBitmap scaled_;
  std::string message_;
  double k_ = 0;
  int w_ = 1, h_ = 1, x0_ = 0, y0_ = 0;
};

class SipFrame : public wxFrame {
public:
  SipFrame() : wxFrame(nullptr, wxID_ANY, "OSA stocks in play", wxDefaultPosition, wxSize(1400, 980)) {
    pal.Load();
    SetBackgroundColour(pal.bg);
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    note_ = new wxStaticText(root, wxID_ANY,
      "Pre-market, Day, After-hours and Overnight top 10 are each session's own list, ranked and levelled from how "
      "stocks trade in that session; the live session comes first. Blended is the full report with the next "
      "session's curated list. Gainers lists show the stocks up the most this session by percent change (a screen, "
      "not a buy list). Double-click a ticker to open the manual order window.");
    note_->SetForegroundColour(pal.muted);
    top->Add(note_, 0, wxEXPAND | wxALL, 8);
    root->Bind(wxEVT_SIZE, [this](wxSizeEvent &e) {     // the page's note wraps to the window
      note_->SetLabel(note_->GetLabel());
      note_->Wrap(std::max(300, e.GetSize().x - 24));
      e.Skip();
    });
    book_ = new wxNotebook(root, wxID_ANY);
    top->Add(book_, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 6);
    root->SetSizer(top);
    status_ = CreateStatusBar(2);
    status_->SetStatusWidths(2, std::vector<int>{-3, -2}.data());
    chart_only_ = options.chart_only || wxConfig("osa_sip").ReadBool("chart_only", false);
    pick_chart_ = options.chart.empty() ? wxConfig("osa_sip").ReadBool("pick_chart", false) : options.chart == "pick";
    cone_chart_ = !pick_chart_ && (options.chart.empty() ? wxConfig("osa_sip").ReadBool("cone_chart", false) : options.chart == "cone");
    Rebuild();
    book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) { e.Skip(); CallAfter([this]() { PollPickBars(true); }); });
    bars_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { PollPickBars(); });
    bars_timer_.Start(5000);
    account_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { RefreshAccount(); });
    account_timer_.Start(60000);
    RefreshAccount();
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { Poll(); });
    timer_.Start(5000);
    OpenSize(this, wxSize(1400, 980));
  }

  // --snapshot: the first tab (its status, chart and table) drawn into a PNG
  bool Snapshot(const std::string &path) {
    if(pages_.empty()) return false;
    Page &p = pages_[0];
    int w = 1300, chart_h = 0;
    wxImage img = p.chart->Image();
    if(img.IsOk()) { double k = std::min(1.0, (double)(w - 20) / img.GetWidth()); chart_h = (int)(img.GetHeight() * k); }
    int rows = (int)views_[0].rows.size(), h = 60 + chart_h + 30 + 22 * (rows + 1) + 20;
    wxBitmap bmp(w, h);
    {
      wxMemoryDC dc(bmp);
      dc.SetBackground(wxBrush(pal.bg)); dc.Clear();
      wxFont title = UiFont(13, true), body = UiFont(9), bold = UiFont(9, true);
      Text(dc, views_[0].label, 10, 8, pal.accent, title);
      Text(dc, p.status->GetLabel().ToStdString(), 10, 34, pal.text2, body);
      int y = 60;
      if(img.IsOk()) {
        dc.DrawBitmap(wxBitmap(img.Scale(w - 20, chart_h, wxIMAGE_QUALITY_HIGH)), 10, y);
        y += chart_h + 10;
      }
      int x = 10;
      std::vector<int> xs;
      for(const Col &c : *views_[0].cols) { xs.push_back(x); x += std::abs(c.width) * 8 + 6; }
      for(size_t i = 0; i < views_[0].cols->size(); i++) Text(dc, (*views_[0].cols)[i].title, xs[i], y, pal.text2, bold);
      y += 22;
      for(const auto &r : TableRows(views_[0])) {
        for(size_t i = 0; i < r.size() && i < xs.size(); i++) Text(dc, osamon::Fit(dc, r[i], std::abs((*views_[0].cols)[i].width) * 8, body), xs[i], y, pal.text, body);
        y += 22;
      }
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

  void Select(long idx) {
    if(pages_.empty() || idx >= pages_[0].table->GetItemCount()) return;
    book_->SetSelection(0);
    pages_[0].table->SetItemState(idx, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED,
                                  wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED);
    ShowDetail(idx);
  }
  // --test-click=IX,IY[,short]: the PNG pixel as a point of the panel (its scaling and scroll), then the click path
  void TestClick(const std::string &spec) {
    if(pages_.empty()) return;
    double ix = atof(spec.c_str()), iy = 0;
    size_t c = spec.find(',');
    if(c != std::string::npos) iy = atof(spec.c_str() + c + 1);
    std::string side = spec.find(",short") != std::string::npos ? "short" : "long";
    SessionChart *chart = pages_[0].chart;
    std::string t, what; double price = 0;
    std::cout << "click map: " << (chart->HasClickMap() ? "yes" : "no") << "\n";
    if(!chart->Hit(chart->FromImage(ix, iy), t, price, what)) { std::cout << "click: nothing\n" << std::flush; return; }
    std::cout << "click: " << t << " " << SessionChart::Price(price) << " (" << what << ") " << side << "\n" << std::flush;
    PickFromChart(t, price, side);
  }

  // --test-trade=ROW:long|short[:PRICE] on the first tab
  void TestTrade(const std::string &spec) {
    long row = atol(spec.c_str()) - 1;
    size_t c = spec.find(':');
    std::string side = c == std::string::npos ? "long" : spec.substr(c + 1);
    double price = -1;
    size_t c2 = side.find(':');
    if(c2 != std::string::npos) { price = atof(side.substr(c2 + 1).c_str()); side.erase(c2); }
    Select(row);
    if(side == "short" && !pages_.empty()) std::cout << "sell short enabled: " << (pages_[0].sell_short->IsEnabled() ? "yes" : "no") << "\n";
    OpenManual(row, side, price);
  }

private:
  struct Page {
    wxPanel *panel;
    wxStaticText *status;
    wxSplitterWindow *split;
    SessionChart *chart;
    ScoreTable *table;
    wxTextCtrl *detail;
    wxButton *buy = nullptr, *sell_short = nullptr;
    bool short_ok = true;               // the overnight session has no short selling
    bool placed = false;
    // the chart pane: the session chart (PNG) or the selected pick's own candles (osamon chart panel);
    // Chart only unsplits the table away (both remembered, every tab the same)
    wxPanel *upper = nullptr, *lower = nullptr;
    osamon::ChartPanel *pick_chart = nullptr;
    wxChoice *chart_kind = nullptr;
    wxCheckBox *chart_only = nullptr;
    std::string cone_png;               // the forecast cone chart shown (Forecast cone view), its time
    time_t cone_mtime = 0;
  };

  void Rebuild() {
    time_t now = time(nullptr);
    std::vector<View> views = PageViews(now);
    std::string keys, old;
    for(const View &v : views) keys += v.key + "|";
    for(const View &v : views_) old += v.key + "|";
    if(keys == old && !pages_.empty()) return;
    std::string shown = book_->GetSelection() >= 0 && (size_t)book_->GetSelection() < views_.size()
                        ? views_[(size_t)book_->GetSelection()].key : std::string();
    book_->DeleteAllPages();
    pages_.clear();
    views_ = views;
    for(View &v : views_) {
      Page p;
      p.panel = new wxPanel(book_);
      p.panel->SetBackgroundColour(pal.bg);
      wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
      p.status = new wxStaticText(p.panel, wxID_ANY, "");
      wxBoxSizer *head = new wxBoxSizer(wxHORIZONTAL);
      head->Add(p.status, 1, wxALIGN_CENTER_VERTICAL);
      p.chart_kind = new wxChoice(p.panel, wxID_ANY);
      p.chart_kind->Append("Session chart");
      p.chart_kind->Append("Pick chart (candles)");
      p.chart_kind->Append("Forecast cone");
      p.chart_kind->SetSelection(ChartKind());
      p.chart_kind->SetToolTip("The session's chart, the selected pick's own candles with its plan (entry, targets, "
                               "stop) and a crosshair readout (a click opens the chart trading window), or the selected "
                               "pick's forecast cone: the next 5 to 60 minutes' price range from osa_sip_cone, its odds "
                               "and plan levels (internal, not advice)");
      head->Add(p.chart_kind, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
      p.chart_only = new wxCheckBox(p.panel, wxID_ANY, "Chart only");
      p.chart_only->SetValue(chart_only_);
      p.chart_only->SetForegroundColour(pal.text);
      p.chart_only->SetToolTip("Hide the table: the chart fills the tab (remembered)");
      head->Add(p.chart_only, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
      s->Add(head, 0, wxEXPAND | wxALL, 6);
      // chart above, table and the selected pick's detail below, split by a sash the user can move: the chart
      // scales into its pane, so the table always has room for the whole list
      p.split = new wxSplitterWindow(p.panel, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3DSASH);
      p.split->SetMinimumPaneSize(120);
      p.split->SetSashGravity(0.5);
      p.upper = new wxPanel(p.split);
      p.upper->SetBackgroundColour(pal.bg);
      p.chart = new SessionChart(p.upper);
      p.pick_chart = new osamon::ChartPanel(p.upper);
      wxBoxSizer *us = new wxBoxSizer(wxVERTICAL);
      us->Add(p.chart, 1, wxEXPAND);
      us->Add(p.pick_chart, 1, wxEXPAND);
      p.upper->SetSizer(us);
      wxPanel *lower = new wxPanel(p.split);
      p.lower = lower;
      lower->SetBackgroundColour(pal.bg);
      wxBoxSizer *ls = new wxBoxSizer(wxVERTICAL);
      std::vector<std::pair<std::string, int>> cols;
      for(const Col &c : *v.cols) cols.push_back({c.title, c.width});
      // Buy long / Sell short: the manual order window (paper) for the selected pick, filled in from its levels;
      // the window checks the ticket and asks to confirm, nothing is sent from here (as osa_news's buttons)
      wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
      p.buy = new wxButton(lower, wxID_ANY, "Buy long");
      p.sell_short = new wxButton(lower, wxID_ANY, "Sell short");
      p.buy->SetToolTip("Open the manual order window (paper) with the selected pick on Buy: its buy, stop and Target 1 "
                        "filled in. Nothing is sent until you check and confirm the ticket there (double-click does the same)");
      p.short_ok = !(v.session && std::string(v.session->key) == "night");
      p.sell_short->SetToolTip(p.short_ok ? "Open the manual order window (paper) on Sell short for the selected pick: "
                                            "a margin account with allow_short only (the short gate; a cash account is "
                                            "refused with the reason). Nothing is sent until you check and confirm there"
                                          : "No short selling in the overnight session (8 PM - 4 AM): overnight trading is "
                                            "long only, limit orders");
      EnableTrade(p.buy, false, pal.up);
      EnableTrade(p.sell_short, false, pal.down);
      bar->Add(p.buy, 0, wxALIGN_CENTER_VERTICAL);
      bar->Add(p.sell_short, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
      wxStaticText *paper = new wxStaticText(lower, wxID_ANY, "Paper account: opens the manual order window filled in; "
                                                              "it checks the ticket and asks you to confirm before sending");
      paper->SetForegroundColour(pal.muted);
      bar->Add(paper, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
      ls->Add(bar, 0, wxEXPAND | wxTOP, 4);
      p.table = new ScoreTable(lower, cols);
      p.table->SetFont(UiFont(9.5));
      ls->Add(p.table, 3, wxEXPAND | wxTOP, 4);
      p.detail = new wxTextCtrl(lower, wxID_ANY, "", wxDefaultPosition, wxDefaultSize,
                                wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxBORDER_THEME);
      p.detail->SetFont(UiFont(9));
      p.detail->SetMinSize(wxSize(-1, 6 * (p.detail->GetCharHeight() + 3) + 12));   // six lines at any font size
      p.detail->SetValue(v.session ? "Select a pick to see its technical check, its news and technical points, "
                                     "and the trader's last refusal." : "");
      ls->Add(p.detail, 0, wxEXPAND | wxTOP, 4);
      lower->SetSizer(ls);
      p.split->SplitHorizontally(p.upper, lower);
      size_t at = pages_.size();
      p.split->Bind(wxEVT_SIZE, [this, at](wxSizeEvent &e) {     // first real size: place the sash once
        e.Skip();
        if(at < pages_.size() && !pages_[at].placed && e.GetSize().y >= 300) {
          pages_[at].placed = true;
          CallAfter([this, at]() { if(at < pages_.size()) PlaceSash(pages_[at], views_[at]); });
        }
      });
      s->Add(p.split, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 6);
      p.panel->SetSizer(s);
      p.table->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &e) { OpenManual(e.GetIndex(), "long"); });
      p.table->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) { ShowDetail(e.GetIndex()); });
      p.buy->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { OpenManual(Selected(), "long"); });
      p.chart->on_pick = [this](const std::string &t, double price, const std::string &side) { PickFromChart(t, price, side); };
      p.chart->on_hover = [this](const wxString &text) { status_->SetStatusText(text, 1); };
      p.chart->on_menu = [this](const std::string &t, double price, const wxPoint &where) {
        TradeMenu(t, price, CurrentPage() ? CurrentPage()->chart : nullptr, where); };
      p.pick_chart->tag_text = [this](double price, bool) { return PlanReadout(price); };
      p.pick_chart->on_order = [this](double price, const std::string &want, double stop) { PickChartOrder(price, want, stop); };
      p.pick_chart->on_menu = [this](double price, const wxPoint &where) {
        long row = Selected();
        Page *pg = CurrentPage();
        if(row >= 0 && pg) TradeMenu(SelectedTicker(), SnapPrice(price), pg->pick_chart, where);
      };
      p.chart_kind->Bind(wxEVT_CHOICE, [this](wxCommandEvent &e) {
        pick_chart_ = e.GetSelection() == 1;
        cone_chart_ = e.GetSelection() == 2;
        wxConfig("osa_sip").Write("pick_chart", pick_chart_);
        wxConfig("osa_sip").Write("cone_chart", cone_chart_);
        ApplyChartView();
        PollPickBars(true);
      });
      p.chart_only->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &e) {
        chart_only_ = e.IsChecked();
        wxConfig("osa_sip").Write("chart_only", chart_only_);
        ApplyChartView();
      });
      p.sell_short->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { OpenManual(Selected(), "short"); });
      book_->AddPage(p.panel, wxString::FromUTF8(v.label));
      pages_.push_back(p);
      v.csv_mtime = v.chart_mtime = v.run = -1;       // load below
    }
    for(size_t i = 0; i < views_.size(); i++) if(views_[i].key == shown) book_->SetSelection(i);
    ApplyChartView();
    Poll(true);
  }

  void Poll(bool force = false) {
    Rebuild();                  // the clock may have moved the live session (the tab order) or a list appeared
    time_t now = time(nullptr);
    for(size_t i = 0; i < views_.size(); i++) {
      View &v = views_[i];
      Page &p = pages_[i];
      if(v.Load() || force) {
        p.table->SetRows(TableRows(v));
        SizeColumns(p.table);
        if(cone_chart_) ShowCone(p, v, true);
        else SessionImage(p, v);
        PlaceSash(p, v);
        p.panel->Layout();
      }
      if(cone_chart_ && !force && (int)i == book_->GetSelection()) ShowCone(p, v);   // a new cone run
      std::string st;
      if(v.session) {
        bool active = false;
        st = SessionStatus(*v.session, v.run, now, &active);
        p.status->SetForegroundColour(active ? pal.up : pal.muted);
        if(std::string(v.session->key) == "night")
          st += (st.empty() ? "" : "   ") + std::string("Overnight (8:00 PM to 4:00 AM ET, Sunday to Thursday nights): only "
                "stocks with an overnight session, limit orders only.");
      } else if(v.run) {
        st = "Updated " + StampText(v.run);
        p.status->SetForegroundColour(pal.muted);
      }
      p.status->SetLabel(wxString::FromUTF8(st));
    }
    time_t last = 0;
    for(const View &v : views_) last = std::max(last, v.run);
    status_->SetStatusText(wxString::FromUTF8(Reports() + "   checked " + StampText(now) + " (every 5 s, read only)"), 0);
    status_->SetStatusText(wxString::FromUTF8(last ? "last update " + StampText(last) : "no SIP lists yet"), 1);
  }

  // Columns as wide as their header and their widest cell (the list's own font)
  static void SizeColumns(ScoreTable *t) {
    wxClientDC dc(t);
    dc.SetFont(t->GetFont());
    for(int c = 0; c < t->GetColumnCount(); c++) {
      wxListItem head;
      head.SetMask(wxLIST_MASK_TEXT);
      t->GetColumn(c, head);
      int w = dc.GetTextExtent(head.GetText()).x;
      for(long r = 0; r < t->GetItemCount(); r++) w = std::max(w, dc.GetTextExtent(t->GetItemText(r, c)).x);
      t->SetColumnWidth(c, std::min(w + 18, 520));
    }
  }

  // The sash: the table gets room for its rows (at least 3) and the detail, the chart the rest
  static void PlaceSash(Page &p, const View &v) {
    int h = p.split->GetClientSize().y;
    if(h < 300) return;
    // the whole list when it fits, but the chart keeps at least 60 % (the list scrolls on a small or large-font screen)
    int row = p.table->GetCharHeight() + 10;
    int need = (int)(std::max<size_t>(v.rows.size(), 3) + 2) * row + p.detail->GetMinSize().y + 16;
    p.split->SetSashPosition(p.chart->HasImage() || p.pick_chart->IsShown() ? std::max(h * 60 / 100, h - need) : 120);
  }

  void ShowDetail(long idx) {
    {
      int pg = book_->GetSelection();
      if(pg >= 0 && (size_t)pg < pages_.size()) {
        Page &pp = pages_[(size_t)pg];
        bool row = idx >= 0 && (size_t)pg < views_.size() && (size_t)idx < views_[(size_t)pg].rows.size();
        EnableTrade(pp.buy, row, pal.up);
        EnableTrade(pp.sell_short, row && pp.short_ok, pal.down);
      }
    }
    int page = book_->GetSelection();
    if(page < 0 || (size_t)page >= views_.size() || idx < 0 || (size_t)idx >= views_[(size_t)page].rows.size()) return;
    const View &v = views_[(size_t)page];
    if(!v.session && v.key != "daytrade") return;       // gainers lists: a screen, no gate
    std::string t = CsvStr(v.rows[(size_t)idx], "Ticker");
    pages_[(size_t)page].detail->SetValue(wxString::FromUTF8(PickDetail(v.rows[(size_t)idx]) + ConeDetail(t, ConePhaseOf(v.session))));
    if(cone_chart_) ShowCone(pages_[(size_t)page], v, true);
    PollPickBars(true);
  }

  // A trade button on or off: its colour only when it can be used (a coloured label looks clickable)
  static void EnableTrade(wxButton *b, bool on, const wxColour &colour) {
    b->Enable(on);
    b->SetForegroundColour(on ? colour : pal.muted);
  }

  // A price picked on the chart: the pick's row selected, then its order window at that price
  void PickFromChart(const std::string &ticker, double price, const std::string &side) {
    int page = book_->GetSelection();
    if(page < 0 || (size_t)page >= views_.size()) return;
    const auto &rows = views_[(size_t)page].rows;
    for(size_t i = 0; i < rows.size(); i++) {
      if(CsvStr(rows[i], "Ticker") != ticker) continue;
      pages_[(size_t)page].table->SetItemState((long)i, wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED,
                                               wxLIST_STATE_SELECTED | wxLIST_STATE_FOCUSED);
      ShowDetail((long)i);
      OpenManual((long)i, side, price, true);
      return;
    }
    status_->SetStatusText(wxString::FromUTF8(ticker + " is not in this list any more"), 1);
  }

  // The selected row of the shown tab (-1: none)
  long Selected() const {
    int page = book_->GetSelection();
    if(page < 0 || (size_t)page >= pages_.size()) return -1;
    return pages_[(size_t)page].table->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
  }

  // The manual order window (paper) for a row, as its own process: Buy long fills in the ticker, the first buy
  // (the row's buy, or a price picked on the chart), the stop and Target 1; Sell short opens it on the short side,
  // a margin account only (the short gate; the window greys it with the reason). It starts filled in, nothing more: osa_sip never places
  // an order, the window checks the ticket and asks to confirm.
  void OpenManual(long idx, const std::string &side, double price = -1, bool chart = false, double stop_at = 0) {
    int page = book_->GetSelection();
    if(page < 0 || (size_t)page >= views_.size() || idx < 0 || (size_t)idx >= views_[(size_t)page].rows.size()) {
      status_->SetStatusText("Select a pick first", 1);
      return;
    }
    if(side == "short" && !pages_[(size_t)page].short_ok) {
      status_->SetStatusText("No short selling in the overnight session", 1);
      return;
    }
    const auto &row = views_[(size_t)page].rows[(size_t)idx];
    std::string ticker = CsvStr(row, "Ticker");
    if(ticker.empty()) return;
    std::string prefill;
    auto add = [&prefill](const std::string &k, const std::string &v) {
      if(v.empty() || atof(v.c_str()) <= 0) return;
      prefill += (prefill.empty() ? "" : ",") + k + "=" + v;
    };
    std::string at = price > 0 ? PriceText(SnapPrice(price)) : std::string();
    if(side == "long") {
      add("first", price > 0 ? at : CsvStr(row, "Buy_Start"));
      add("stop", stop_at > 0 ? PriceText(stop_at) : CsvStr(row, "Stop_Exit"));
      add("target_first", CsvStr(row, "Sell_Target_1"));
    }
    else if(price > 0) add("first", at);
    if(side == "short" && stop_at > 0) add("stop", PriceText(stop_at));       // a short or a sell at the chart's price (the window's own stop %)
    if(side == "sell") prefill += std::string(prefill.empty() ? "" : ",") + "unit=% of free shares,amount=100";
    if(chart) {                                 // from a chart: the chart trading window, filled in, never sent
      std::vector<std::string> argv = ChartTradeArgv(ticker, side, prefill, "paper", options.root);
      if(argv.empty()) { status_->SetStatusText("ERROR - no osa_manual_trade next to this program", 1); return; }
      std::string cmd;
      for(const std::string &a : argv) cmd += (cmd.empty() ? "" : " ") + a;
      if(!options.test_trade.empty() || !options.test_click.empty()) {
        std::cout << "order window: " << cmd << "\n" << std::flush;
        return;
      }
      long pid = OpenChartTrade(ticker, side, prefill, "paper", options.root);
      status_->SetStatusText(wxString::FromUTF8(pid > 0 ? "chart trade " + ticker + " (" + side + "): window pid " + std::to_string(pid)
                                                        : "ERROR - cannot start osa_manual_trade"), 1);
      return;
    }
    std::string exe_dir = wxFileName(wxStandardPaths::Get().GetExecutablePath()).GetPath().ToStdString();
    std::vector<std::string> argv;
    std::string cpp = exe_dir + "/osa_manual_trade";
    if(FileMtime(cpp)) {
      argv = { cpp, "--mode=paper", "--ticker=" + ticker, "--side=" + side };
      if(!prefill.empty()) argv.push_back("--prefill=" + prefill);
      if(options.root != DefaultDataRoot()) argv.push_back("--data=" + options.root);
    }   // osa_prod has no Tk window (osa_public's osa_manual_trade_gui.sh): the C++ window only
    if(argv.empty()) { status_->SetStatusText("ERROR - no manual order window next to this program", 1); return; }
    std::string cmd;
    for(const std::string &a : argv) cmd += (cmd.empty() ? "" : " ") + a;
    if(!options.test_trade.empty() || !options.test_click.empty()) {   // tests: the command only, nothing started
      std::cout << "order window: " << cmd << "\n" << std::flush;
      return;
    }
    std::vector<const char *> args;
    for(const std::string &a : argv) args.push_back(a.c_str());
    args.push_back(nullptr);
    long pid = wxExecute(args.data(), wxEXEC_ASYNC);
    std::string what = side == "long" ? "Buy long " : "Sell short ";
    status_->SetStatusText(wxString::FromUTF8(pid > 0 ? what + ticker + ": order window pid " + std::to_string(pid)
                                                      : "ERROR - cannot start " + argv[0]), 1);
  }




  // ---- the chart pane: session chart / pick chart, Chart only ----

  Page *CurrentPage() {
    int pg = book_->GetSelection();
    return pg >= 0 && (size_t)pg < pages_.size() ? &pages_[(size_t)pg] : nullptr;
  }
  const CsvRow *SelectedRow() const {
    int pg = book_->GetSelection();
    long r = Selected();
    if(pg < 0 || (size_t)pg >= views_.size() || r < 0 || (size_t)r >= views_[(size_t)pg].rows.size()) return nullptr;
    return &views_[(size_t)pg].rows[(size_t)r];
  }
  std::string SelectedTicker() const { const auto *r = SelectedRow(); return r ? CsvStr(*r, "Ticker") : std::string(); }

  void ApplyChartView() {
    for(Page &p : pages_) {
      p.chart_kind->SetSelection(ChartKind());
      p.chart_only->SetValue(chart_only_);
      p.chart->Show(!pick_chart_);
      p.pick_chart->Show(pick_chart_);
      size_t at = &p - &pages_[0];
      if(at < views_.size()) {
        if(cone_chart_) ShowCone(p, views_[at], true);
        else if(!p.cone_png.empty()) { p.cone_png.clear(); SessionImage(p, views_[at]); }
      }
      p.upper->Layout();
      if(chart_only_ && p.split->IsSplit()) p.split->Unsplit(p.lower);
      else if(!chart_only_ && !p.split->IsSplit()) {
        p.lower->Show();
        p.split->SplitHorizontally(p.upper, p.lower);
        if(at < views_.size()) PlaceSash(p, views_[at]);
      }
      p.panel->Layout();
    }
  }

  int ChartKind() const { return pick_chart_ ? 1 : cone_chart_ ? 2 : 0; }

  // The session's chart (the page's PNG) with its click map
  void SessionImage(Page &p, const View &v) {
    p.chart->SetMessage("");
    p.chart->SetImage(v.chart.empty() ? "" : Reports() + "/charts/" + v.chart);
    if(!v.chart.empty())
      p.chart->LoadClickMap(Internal() + "/screeners/sip/reports/charts/" +
                            v.chart.substr(0, v.chart.size() - 4) + ".json", Reports() + "/charts/" + v.chart);
  }

  // Forecast cone: the selected pick's cone chart (osa_sip_cone's PNG of the newest run with it) in the chart pane;
  // read again when the pick or the file changes (every 5 s), no click map (a picture, nothing to trade from)
  void ShowCone(Page &p, const View &v, bool force = false) {
    size_t at = &p - &pages_[0];
    long r = at < pages_.size() ? p.table->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED) : -1;
    std::string t = r >= 0 && (size_t)r < v.rows.size() ? CsvStr(v.rows[(size_t)r], "Ticker") : std::string();
    std::string png, msg;
    if(t.empty()) msg = "Select a pick to see its forecast cone";
    else if(!v.session && v.key != "daytrade") msg = "No forecast cone for the gainers lists (a screen, not picks)";
    else {
      std::string text = ConeDetail(t, ConePhaseOf(v.session), &png);
      if(png.empty() || !FileMtime(png)) {
        msg = text.substr(0, text.find('\n'));
        if(!png.empty()) msg += " (no chart drawn for it)";
        png.clear();
      }
    }
    time_t m = png.empty() ? 0 : FileMtime(png);
    if(!force && png == p.cone_png && m == p.cone_mtime && !png.empty()) return;
    p.cone_png = png.empty() ? std::string("-") : png;      // "-": the cone view is on, nothing to draw
    p.cone_mtime = m;
    p.chart->SetMessage(msg);
    p.chart->SetImage(png);
    p.chart->LoadClickMap("", "");
  }

  // The selected pick's candles (osa_trader.sh manual-bars, read-only), every 5 s while the pick chart shows
  void PollPickBars(bool now = false) {
    Page *p = CurrentPage();
    if(!pick_chart_ || !p) return;
    std::string t = SelectedTicker();
    if(t.empty()) { p->pick_chart->SetData(osamon::ChartData()); p->pick_chart->SetMessage("Select a pick to see its candles"); return; }
    if(bars_runner_.Busy()) return;
    if(now && p->pick_chart->Data().ticker != t) {
      osamon::ChartData empty; empty.ticker = t;
      p->pick_chart->SetData(empty);
      p->pick_chart->SetMessage("loading " + t + " candles ...");
    }
    PickLines(*p);
    std::vector<std::string> argv = { options.osa_home + "/automate/osa_trader.sh", "manual-bars", "--mode", "paper",
                                      "--ticker", t, "--interval", "5m", "--log-level", "ERROR" };
    bars_runner_.Run(argv, "", [this, t](int rc, const std::string &out, const std::string &) {
      Page *pg = CurrentPage();
      if(!pg || t != SelectedTicker()) return;
      osamon::ChartData d = osamon::ParseChartData(FirstJson(out));
      if(d.ticker.empty()) { d.ticker = t; d.error = "no candles (exit " + std::to_string(rc) + ")"; }
      pg->pick_chart->SetMessage("");
      if(!(d.candles.empty() && !pg->pick_chart->Data().candles.empty() && pg->pick_chart->Data().ticker == t))
        pg->pick_chart->SetData(d);
      if(!options.test_hover.empty() && !d.candles.empty()) pg->pick_chart->SetHover(atof(options.test_hover.c_str()));
    });
  }

  // The pick's plan on its chart: entry, add, targets, stop
  void PickLines(Page &p) {
    const auto *r = SelectedRow();
    std::vector<osamon::ChartPanel::Line> lines;
    if(r) {
      wxColour pick(0x3b, 0x7d, 0xd8), target(0x1f, 0x9d, 0x63), stop(0xd9, 0x4a, 0x2b);
      auto num = [&](const char *k) { return atof(CsvStr(*r, k).c_str()); };
      lines.push_back({ num("Buy_Start"), "plan start", pick, false });
      if(num("Add_Price") > 0 && num("Add_Price") != num("Buy_Start")) lines.push_back({ num("Add_Price"), "add", pick, true });
      lines.push_back({ num("Sell_Target_1"), "T1", target, true });
      lines.push_back({ num("Sell_Target_2"), "T2", target, true });
      lines.push_back({ num("Sell_Target_3"), "T3", target, true });
      lines.push_back({ num("Stop_Exit"), "stop", stop, true });
    }
    p.pick_chart->SetLines(lines);
  }

  // The crosshair readout: % from the plan start, the position against the stop, T1, the pick's windows
  std::string PlanReadout(double price) {
    const auto *r = SelectedRow();
    if(!r || !(price > 0)) return "";
    double p = SnapPrice(price);
    double start = atof(CsvStr(*r, "Buy_Start").c_str()), stop = atof(CsvStr(*r, "Stop_Exit").c_str()),
           t1 = atof(CsvStr(*r, "Sell_Target_1").c_str());
    std::string s = PriceText(p);
    char buf[96];
    if(start > 0) { snprintf(buf, sizeof buf, "  %+.1f%% from plan start %s", (p / start - 1) * 100, PriceText(start).c_str()); s += buf; }
    if(stop > 0) {
      snprintf(buf, sizeof buf, p > stop ? "  |  %.1f%% over the stop %s" : "  |  UNDER the stop %s (%.1f%%)",
               p > stop ? (p / stop - 1) * 100 : 0.0, PriceText(stop).c_str());
      if(p <= stop) snprintf(buf, sizeof buf, "  |  UNDER the stop %s (%.1f%%)", PriceText(stop).c_str(), (p / stop - 1) * 100);
      s += buf;
    }
    if(t1 > 0) { snprintf(buf, sizeof buf, "  |  T1 %s %+.1f%%", PriceText(t1).c_str(), (t1 / p - 1) * 100); s += buf; }
    std::string w = CsvStr(*r, "Entry_Window"), pk = CsvStr(*r, "Peak_Window");
    if(!w.empty()) s += "  |  entry " + w;
    if(!pk.empty()) s += ", peak " + pk;
    return s;
  }

  // A click on the pick chart: the chart trading window filled in at that price (Shift = Sell short, a drag = the
  // stop at the release); nothing is sent from here
  void PickChartOrder(double price, const std::string &want, double stop) {
    std::string t = SelectedTicker();
    if(t.empty()) return;
    std::string side = want == "SHORT" || (stop > 0 && stop > price) ? "short" : "long";
    Page *pg = CurrentPage();
    if(side == "short" && pg && !pg->short_ok) { status_->SetStatusText("No short selling in the overnight session", 1); return; }
    OpenManual(Selected(), side, price, true, stop > 0 ? SnapPrice(stop) : 0);
  }

  // The right-click menu of both charts: Buy long, Sell held shares (when the account holds free shares), Sell short
  // (gated by the short gate: greyed with the reason on a cash account); each opens the chart trading window
  void TradeMenu(const std::string &t, double price, wxWindow *at, const wxPoint &where) {
    if(!at || t.empty()) return;
    Page *pg = CurrentPage();
    std::string px = PriceText(SnapPrice(price));
    wxMenu menu;
    wxMenuItem *title = menu.Append(wxID_ANY, wxString::FromUTF8(t + " at " + px + " (opens the chart trading window)"));
    title->Enable(false);
    menu.AppendSeparator();
    wxMenuItem *buy = menu.Append(wxID_ANY, wxString::FromUTF8("Buy long at $" + px));
    int free = FreeShares(t);
    wxMenuItem *sell = nullptr;
    if(free > 0) sell = menu.Append(wxID_ANY, wxString::FromUTF8("Sell held shares at $" + px + " (" + std::to_string(free) + " free)"));
    bool gate = acct_.is_object() && acct_.contains("short") && acct_["short"].value("allowed", false);
    std::string why = !acct_.is_object() ? "account not read" :
                      acct_.contains("short") ? acct_["short"].value("why", std::string()) : "the trader has no short gate";
    if(pg && !pg->short_ok) { gate = false; why = "no short selling overnight"; }
    wxMenuItem *shrt = menu.Append(wxID_ANY, wxString::FromUTF8("Sell short at $" + px + (gate ? "" : "  (not available: " + why + ")")));
    shrt->Enable(gate);
    menu.Bind(wxEVT_MENU, [this, t, price](wxCommandEvent &) { PickFromChart(t, price, "long"); }, buy->GetId());
    if(sell) menu.Bind(wxEVT_MENU, [this, t, price](wxCommandEvent &) { PickFromChart(t, price, "sell"); }, sell->GetId());
    menu.Bind(wxEVT_MENU, [this, t, price](wxCommandEvent &) { PickFromChart(t, price, "short"); }, shrt->GetId());
    if(!options.test_menu.empty()) {                // tests: print the menu, open nothing
      for(wxMenuItem *i : menu.GetMenuItems())
        if(!i->IsSeparator()) std::cout << "menu: " << i->GetItemLabelText() << (i->IsEnabled() ? "" : " [greyed]") << "\n";
      std::cout << std::flush;
      return;
    }
    at->PopupMenu(&menu, where);
  }

  // The paper account (osa_trader.sh manual-status, read-only): free shares and the short gate for the menus
  void RefreshAccount() {
    if(acct_runner_.Busy()) return;
    acct_runner_.Run({ options.osa_home + "/automate/osa_trader.sh", "manual-status", "--mode", "paper", "--log-level", "ERROR" }, "",
                     [this](int, const std::string &out, const std::string &) {
      nlohmann::json v = FirstJson(out);
      if(v.is_object()) acct_ = v;
      if(!options.test_menu.empty()) CallAfter([this]() { TestMenu(); Close(true); });
    });
  }
  int FreeShares(const std::string &t) const {
    if(!acct_.is_object()) return 0;
    auto n = [&](const char *k) { return acct_.contains(k) && acct_[k].is_object() ? (int)JNum(acct_[k], t.c_str()) : 0; };
    return std::max(0, n("positions") - n("auto_held") - n("tickets_selling"));
  }
  static nlohmann::json FirstJson(const std::string &out) {
    size_t pos = 0;
    while(pos < out.size()) {
      size_t nl = out.find('\n', pos);
      std::string line = out.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
      if(!line.empty() && line[0] == '{') {
        nlohmann::json j = nlohmann::json::parse(line, nullptr, false);
        if(!j.is_discarded()) return j;
      }
      if(nl == std::string::npos) break;
      pos = nl + 1;
    }
    return nlohmann::json();
  }
  // --test-menu=ROW[:PRICE]: once the account is read, the right-click menu of the first tab's pick ROW, printed
  void TestMenu() {
    if(pages_.empty()) return;
    long row = atol(options.test_menu.c_str()) - 1;
    size_t c = options.test_menu.find(':');
    Select(row);
    const auto *r = SelectedRow();
    if(!r) { std::cout << "menu: no row\n" << std::flush; return; }
    double price = c == std::string::npos ? atof(CsvStr(*r, "Buy_Start").c_str()) : atof(options.test_menu.c_str() + c + 1);
    TradeMenu(CsvStr(*r, "Ticker"), price, pages_[0].chart, wxPoint(10, 10));
  }

  bool chart_only_ = false, pick_chart_ = false, cone_chart_ = false;
  wxTimer bars_timer_, account_timer_;
  CommandRunner bars_runner_, acct_runner_;
  nlohmann::json acct_;

  wxStaticText *note_;
  wxNotebook *book_;
  wxStatusBar *status_;
  std::vector<View> views_;
  std::vector<Page> pages_;
  wxTimer timer_;
};

class SipApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    SipFrame *f = new SipFrame();
    f->Show();
    if(options.select > 0) CallAfter([f]() { f->Select(options.select - 1); });
    if(!options.test_trade.empty()) CallAfter([f]() { f->TestTrade(options.test_trade); f->Close(true); });
    if(!options.test_click.empty()) {           // after the first layout, so the chart has its scale
      wxTimer *t = new wxTimer();
      t->Bind(wxEVT_TIMER, [f, t](wxTimerEvent &) { f->TestClick(options.test_click); f->Close(true); delete t; });
      t->StartOnce(1500);
    }
    if(!options.snapshot.empty()) {
      CallAfter([f]() {
        bool ok = f->Snapshot(options.snapshot);
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        f->Close(true);
      });
    }
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(SipApp);

// --dump: the tabs in the page's order with their rows (no window, no display needed)
static int Dump()
{
  time_t now = time(nullptr);
  for(View &v : PageViews(now)) {
    v.Load();
    std::string st;
    if(v.session) { bool active = false; st = SessionStatus(*v.session, v.run, now, &active); }
    printf("== %s (%zu)%s%s\n", v.label.c_str(), v.rows.size(), st.empty() ? "" : "  ", st.c_str());
    for(size_t i = 0; i < v.cols->size(); i++) printf("%s%s", i ? "\t" : "", (*v.cols)[i].title);
    printf("\n");
    for(const auto &r : TableRows(v)) {
      for(size_t i = 0; i < r.size(); i++) printf("%s%s", i ? "\t" : "", r[i].c_str());
      printf("\n");
    }
  }
  return 0;
}

int main(int argc, char **argv)
{
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_sip [--data=DIR] [--osa-home=DIR] [--snapshot=FILE.png] [--dump] [--dump-cone]\n"
                << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
                << "  --osa-home=DIR     osa_prod checkout (its automate/osa_trader.sh)\n"
                << "  --snapshot=FILE    write the first tab (status, chart, table) to a PNG file and exit\n"
                << "  --dump             print the tabs in the page's order with their rows and exit (no window)\n"
                << "  --dump-cone        print each session's newest forecast cone run, pick by pick, and exit\n"
                << "  --select=N         select row N (1 = first) of the first tab at start (its detail shown)\n"
                << "  --test-trade=ROW:long|short[:PRICE]  print the order window command for that row of the first tab\n"
                << "                     as Buy long / Sell short would start it (nothing started), then exit\n"
                << "  --test-click=IX,IY[,short]  click that pixel of the first tab's chart PNG (through the window's\n"
                << "                     scaling): print the pick, price and order window command (nothing started), exit\n"
                << "  --test-menu=ROW[:PRICE]  once the paper account is read, print the right-click menu of that pick, exit\n"
                << "  --chart=session|pick|cone  the chart pane to start with; --chart-only  the table hidden (the View\n"
                << "                     choices in the window are remembered, these are not)\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.root = v;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--snapshot") options.snapshot = v;
    else if(a == "--dump") options.dump = true;
    else if(a == "--dump-cone") options.dump_cone = true;
    else if(a == "--select") options.select = atoi(v.c_str());
    else if(a == "--test-trade") options.test_trade = v;
    else if(a == "--test-click") options.test_click = v;
    else if(a == "--test-menu") options.test_menu = v;
    else if(a == "--chart") {
      if(v != "session" && v != "pick" && v != "cone") { std::cerr << "ERROR - --chart is session, pick or cone\n"; return 1; }
      options.chart = v;
    }
    else if(a == "--chart-only") options.chart_only = true;
    else if(a == "--test-hover") options.test_hover = v;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  if(options.dump) return Dump();
  if(options.dump_cone) return DumpCone();
  // Started on the cone (the launcher's OSA Forecast Cone): its own task bar entry, osa_sip_cone.desktop
  // (glib's g_set_prgname, looked up so the program links without the GTK development files)
  if(options.chart == "cone")
    if(void *fn = dlsym(RTLD_DEFAULT, "g_set_prgname")) ((void (*)(const char *))fn)("osa_sip_cone");
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
