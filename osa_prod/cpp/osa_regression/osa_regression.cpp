// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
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

osa_regression: the monitor of the two regression models (SIP and the SIP
trader). Reads, read only, every 5 seconds:

  var/osa_regression/<model>/corrections.json    the fit in force
  var/osa_regression/<model>/history/*.json      every earlier fit
  db/regression/<model>/human.json               the owner's override (else
                                                 the old var/osa_regression/<model>/human.json)
  screeners/sip/validation/learning.jsonl        the SIP model's picks and outcomes
  trading/<api>/<mode>/YYYY-MM-DD.jsonl          the trader's corrections lines

and shows, per model: the fit's age and host, the override in force, each
session's numbers and corrections, the corrections over time, the findings,
the SIP model's predicted score against the outcome and its features. The
Regressions panel on the right sets the overrides (with a confirmation).

  osa_regression [--data=DIR] [--osa-home=DIR] [--mode=paper|live] [--api=webull]
                 [--snapshot=FILE.png]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <math.h>
#include <stdio.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "human_controls.h"
#include "regression_control.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.10";
const char *ProgramDescription = "OSA monitor: regression models";

static const char *PHASES[3] = { "pre", "regular", "post" };
static const char *PHASE_NAMES[3] = { "Pre-market", "Day", "After hours" };

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  bool production = true;
  std::string root = DefaultDataRoot();
  std::string osa_home = DefaultOsaHome();
  std::string mode = "paper";
  std::string api = "webull";
  std::string snapshot;
};
static Options options;

// ----------------------------------------------------------- //
// Data
// ----------------------------------------------------------- //

// JSON from a file; NaN (Python writes it) read as null
static json ReadJsonFile(const std::string &path)
{
  std::ifstream in(path);
  if(!in) return json();
  std::stringstream ss;
  ss << in.rdbuf();
  std::string t = ss.str();
  for(size_t p = 0; (p = t.find("NaN", p)) != std::string::npos;) t.replace(p, 3, "null");
  json j = json::parse(t, nullptr, false);
  return j.is_discarded() ? json() : j;
}

// Seconds since 1970 of an ISO time with or without its UTC offset (without: local time)
static double EpochOf(const std::string &iso)
{
  struct tm t = {};
  if(iso.size() < 19 || sscanf(iso.c_str(), "%d-%d-%dT%d:%d:%d", &t.tm_year, &t.tm_mon, &t.tm_mday,
                              &t.tm_hour, &t.tm_min, &t.tm_sec) != 6) return 0;
  t.tm_year -= 1900; t.tm_mon -= 1;
  size_t z = iso.find_first_of("+-", 19);
  if(z == std::string::npos) { t.tm_isdst = -1; return (double)mktime(&t); }
  int oh = 0, om = 0;
  sscanf(iso.c_str() + z + 1, "%d:%d", &oh, &om);
  double off = (oh * 3600 + om * 60) * (iso[z] == '-' ? -1 : 1);
  return (double)timegm(&t) - off;
}

struct FitRecord { double t = 0; json doc; };

struct ModelData {
  std::string name;               // sip, sip_trader
  json current, human;
  std::vector<FitRecord> history;       // oldest first (the current fit last)
  std::string trader_source;      // sip_trader: the trader's last corrections line today
};

struct LearnRow { double score = 0, net = 0; std::string session, day; bool win = false; };

struct RegState {
  ModelData sip, trader;
  std::vector<LearnRow> learning;
  time_t loaded = 0;

  std::string Dir(const std::string &model) const { return options.root + "/var/osa_regression/" + model; }

  void LoadModel(ModelData &m) {
    m.current = ReadJsonFile(Dir(m.name) + "/corrections.json");
    m.human = ReadJsonFile(osamon::RegressionOverrideFile(options.root, m.name, "human.json"));   // db/, else var/
    m.history.clear();
    std::vector<std::string> files;
    std::error_code ec;
    for(auto it = std::filesystem::directory_iterator(Dir(m.name) + "/history", ec);
        !ec && it != std::filesystem::directory_iterator(); it.increment(ec))
      if(it->path().extension() == ".json") files.push_back(it->path().string());
    std::sort(files.begin(), files.end());
    for(const std::string &f : files) {
      json d = ReadJsonFile(f);
      if(!d.is_object()) continue;
      double t = EpochOf(JStr(d, "generated"));
      if(t > 0) m.history.push_back({ t, d });
    }
    if(m.current.is_object()) {
      double t = EpochOf(JStr(m.current, "generated"));
      if(t > 0 && (m.history.empty() || m.history.back().t < t)) m.history.push_back({ t, m.current });
    }
  }

  void Load() {
    sip.name = "sip"; trader.name = "sip_trader";
    LoadModel(sip);
    LoadModel(trader);
    learning.clear();
    std::ifstream in(options.root + "/screeners/sip/validation/learning.jsonl");
    for(std::string line; std::getline(in, line);) {
      for(size_t p = 0; (p = line.find("NaN", p)) != std::string::npos;) line.replace(p, 3, "null");
      json r = json::parse(line, nullptr, false);
      if(!r.is_object() || !r.value("entered", false) || !r.contains("net_pct") || !r["net_pct"].is_number()) continue;
      LearnRow lr;
      lr.score = JNum(r, "predicted_score");
      lr.net = r["net_pct"].get<double>();
      lr.day = JStr(r, "session_day");
      lr.win = JStr(r, "outcome") == "Win";
      std::string s = r.contains("features") ? JStr(r["features"], "Sessions") : std::string();
      lr.session = s.find("Pre-market") == 0 ? "pre" : (s.find("After") != std::string::npos && s.find("Market") == std::string::npos ? "post" : "regular");
      learning.push_back(lr);
    }
    // what the trader applied: its last corrections line today
    trader.trader_source.clear();
    std::ifstream led(TraderEventFile(options.root, options.api, options.mode, Today()));
    for(std::string line; std::getline(led, line);) {
      if(line.find("\"corrections\"") == std::string::npos) continue;
      json r = json::parse(line, nullptr, false);
      if(r.is_object() && JStr(r, "event") == "corrections")
        trader.trader_source = ClockText(ClockSeconds(JStr(r, "time")), false) + "  " + JStr(r, "source");
    }
    loaded = time(nullptr);
  }

  // The trader fit of the shown mode
  json TraderFit(const json &doc) const {
    if(!doc.is_object() || !doc.contains("apis") || !doc["apis"].contains(options.api)) return json();
    const json &a = doc["apis"][options.api];
    return a.contains(options.mode) ? a[options.mode] : json();
  }
};

static std::string OverrideText(const json &h)
{
  if(!h.is_object()) return "none: applied as fitted";
  if(h.value("apply", true) == false) return "OFF (by you)";
  std::vector<std::string> parts;
  if(h.value("freeze", false)) parts.push_back("frozen on " + JStr(h, "frozen_generated").substr(0, 16));
  double s = JNum(h, "strength", 1.0);
  if(s < 1) parts.push_back(Fmt("strength %.0f%%", s * 100));
  std::string off;
  if(h.contains("phases_off") && h["phases_off"].is_array())
    for(const json &p : h["phases_off"]) if(p.is_string()) off += (off.empty() ? "" : ", ") + p.get<std::string>();
  if(!off.empty()) parts.push_back("off in " + off);
  std::string out;
  for(size_t i = 0; i < parts.size(); i++) out += (i ? ", " : "") + parts[i];
  return out.empty() ? "none: applied as fitted" : out;
}

// ----------------------------------------------------------- //
// Charts
// ----------------------------------------------------------- //

static const wxColour SERIES[3] = { wxColour(0x7b, 0x5e, 0xd6), wxColour(0x2a, 0x78, 0xd6), wxColour(0xe0, 0x8a, 0x1e) };

struct Series { std::string name; wxColour colour; std::vector<std::pair<double, double>> points; };

static double NiceStep(double range, int ticks)
{
  double raw = range / std::max(1, ticks), mag = pow(10, floor(log10(raw > 0 ? raw : 1)));
  for(double m : { 1.0, 2.0, 2.5, 5.0, 10.0 }) if(m * mag >= raw) return m * mag;
  return 10 * mag;
}

// Lines over time (x = epoch seconds); a dashed line at `base`
static void DrawTimeChart(wxDC &dc, const wxRect &r, const std::string &title, const std::vector<Series> &series,
                          double base, const char *fmt)
{
  dc.SetPen(wxPen(pal.border, 1)); dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(r, 8);
  wxFont small = UiFont(8), head = UiFont(9, true);
  Text(dc, title, r.x + 12, r.y + 8, pal.text2, head);
  int lx = r.x + r.width - 12;
  for(auto it = series.rbegin(); it != series.rend(); ++it) {   // legend, right aligned
    int w = TextWidth(dc, it->name, small);
    lx -= w;
    Text(dc, it->name, lx, r.y + 9, it->colour, small);
    lx -= 12;
    dc.SetPen(wxPen(it->colour, 2)); dc.DrawLine(lx, r.y + 16, lx + 9, r.y + 16);
    lx -= 10;
  }
  int left = r.x + 56, right = r.x + r.width - 14, top = r.y + 32, bottom = r.y + r.height - 24;
  double t0 = 1e300, t1 = -1e300, lo = base, hi = base;
  for(const Series &s : series) for(const auto &p : s.points) {
    t0 = std::min(t0, p.first); t1 = std::max(t1, p.first); lo = std::min(lo, p.second); hi = std::max(hi, p.second);
  }
  if(t0 > t1 || right - left < 40) { Text(dc, "no fits yet", left, top + 10, pal.muted, UiFont(9)); return; }
  if(t1 - t0 < 3600) t1 = t0 + 3600;
  if(hi - lo < 1e-6) { hi += 0.5; lo -= 0.5; }
  double pad = (hi - lo) * 0.1;
  lo -= pad; hi += pad;
  double step = NiceStep(hi - lo, 4);
  lo = floor(lo / step) * step; hi = ceil(hi / step) * step;
  auto X = [&](double t) { return left + (int)((t - t0) / (t1 - t0) * (right - left)); };
  auto Y = [&](double v) { return bottom - (int)((v - lo) / (hi - lo) * (bottom - top)); };
  for(double v = lo; v <= hi + step / 2; v += step) {
    dc.SetPen(wxPen(pal.grid, 1)); dc.DrawLine(left, Y(v), right, Y(v));
    std::string l = Fmt(fmt, v);
    Text(dc, l, left - 6 - TextWidth(dc, l, small), Y(v) - 7, pal.muted, small);
  }
  dc.SetPen(wxPen(pal.text2, 1, wxPENSTYLE_SHORT_DASH)); dc.DrawLine(left, Y(base), right, Y(base));
  // time labels: days, or hours within one day
  bool one_day = t1 - t0 < 86400 * 1.5;
  for(int i = 0; i <= 4; i++) {
    double t = t0 + (t1 - t0) * i / 4;
    time_t tt = (time_t)t;
    struct tm lt;
    localtime_r(&tt, &lt);
    char buf[32];
    strftime(buf, sizeof(buf), one_day ? "%H:%M" : "%m-%d %H:%M", &lt);
    int w = TextWidth(dc, buf, small), x = X(t) - w / 2;
    x = std::max(left, std::min(x, right - w));
    Text(dc, buf, x, bottom + 5, pal.muted, small);
  }
  for(const Series &s : series) {
    if(s.points.empty()) continue;
    std::vector<wxPoint> pts;
    for(size_t i = 0; i < s.points.size(); i++) {   // steps: a correction holds until the next fit
      if(i) pts.push_back(wxPoint(X(s.points[i].first), Y(s.points[i - 1].second)));
      pts.push_back(wxPoint(X(s.points[i].first), Y(s.points[i].second)));
    }
    dc.SetPen(wxPen(s.colour, 2));
    if(pts.size() > 1) dc.DrawLines((int)pts.size(), pts.data());
    dc.SetBrush(wxBrush(s.colour)); dc.DrawCircle(pts.back(), 3);
  }
}

// Predicted score against the net % of each entered pick, one colour per session, and the mean per score band
static void DrawScatter(wxDC &dc, const wxRect &r, const std::vector<LearnRow> &rows)
{
  dc.SetPen(wxPen(pal.border, 1)); dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(r, 8);
  wxFont small = UiFont(8), head = UiFont(9, true);
  Text(dc, "SIP picks: predicted score (across) vs result (entered picks)", r.x + 12, r.y + 8, pal.text2, head);
  int lx = r.x + r.width - 12;
  for(int i = 2; i >= 0; i--) {
    int w = TextWidth(dc, PHASE_NAMES[i], small);
    lx -= w; Text(dc, PHASE_NAMES[i], lx, r.y + 9, SERIES[i], small);
    lx -= 12; dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(SERIES[i])); dc.DrawCircle(lx + 4, r.y + 16, 4);
    lx -= 10;
  }
  int left = r.x + 56, right = r.x + r.width - 14, top = r.y + 32, bottom = r.y + r.height - 28;
  if(rows.empty() || right - left < 40) { Text(dc, "no learning rows yet", left, top + 10, pal.muted, UiFont(9)); return; }
  double s0 = 1e9, s1 = -1e9, lo = 0, hi = 0;
  for(const LearnRow &x : rows) { s0 = std::min(s0, x.score); s1 = std::max(s1, x.score); lo = std::min(lo, x.net); hi = std::max(hi, x.net); }
  s0 = floor(s0 / 10) * 10; s1 = std::max(ceil(s1 / 10) * 10, s0 + 10);
  lo = std::max(lo, -0.3); hi = std::min(hi, 0.5);
  double step = NiceStep(hi - lo, 4);
  lo = floor(lo / step) * step; hi = ceil(hi / step) * step;
  auto X = [&](double s) { return left + (int)((s - s0) / (s1 - s0) * (right - left)); };
  auto Y = [&](double v) { v = std::min(std::max(v, lo), hi); return bottom - (int)((v - lo) / (hi - lo) * (bottom - top)); };
  for(double v = lo; v <= hi + step / 2; v += step) {
    dc.SetPen(wxPen(fabs(v) < step / 1000 ? pal.text2 : pal.grid, 1)); dc.DrawLine(left, Y(v), right, Y(v));
    std::string l = Fmt("%+.0f%%", v * 100);
    Text(dc, l, left - 6 - TextWidth(dc, l, small), Y(v) - 7, pal.muted, small);
  }
  for(double s = s0; s <= s1 + 0.5; s += 10) {
    std::string l = Fmt("%.0f", s);
    Text(dc, l, X(s) - TextWidth(dc, l, small) / 2, bottom + 5, pal.muted, small);
  }
  for(const LearnRow &x : rows) {
    int i = x.session == "pre" ? 0 : (x.session == "post" ? 2 : 1);
    wxColour c = SERIES[i];
    dc.SetPen(wxPen(c, 1));
    dc.SetBrush(wxBrush(wxColour(c.Red(), c.Green(), c.Blue(), 150)));
    dc.DrawCircle(X(x.score), Y(x.net), 4);
  }
  // the mean of each 10 point band: what the score promises vs what came
  std::vector<wxPoint> mean;
  for(double s = s0; s < s1; s += 10) {
    double sum = 0; int n = 0;
    for(const LearnRow &x : rows) if(x.score >= s && x.score < s + 10) { sum += x.net; n++; }
    if(n) mean.push_back(wxPoint(X(s + 5), Y(sum / n)));
  }
  dc.SetPen(wxPen(pal.text, 2));
  if(mean.size() > 1) dc.DrawLines((int)mean.size(), mean.data());
  for(const wxPoint &p : mean) { dc.SetBrush(wxBrush(pal.text)); dc.DrawCircle(p, 3); }
}

template <class F>
class PaintPanel : public wxPanel {
public:
  PaintPanel(wxWindow *parent, int height, F draw) : wxPanel(parent, wxID_ANY), draw_(draw) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(-1, height));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg));
      dc.DrawRectangle(GetClientRect());
      draw_(dc, GetClientSize());
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
private:
  F draw_;
};

// ----------------------------------------------------------- //
// Header cards
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const RegState &st)
{
  dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg));
  dc.DrawRectangle(0, 0, size.x, size.y);
  int pad = 10, n = 4, w = std::max(200, (size.x - pad * (n + 1)) / n), x = pad, y = 8, h = HEADER_HEIGHT - 16;
  double now = (double)time(nullptr);
  for(const ModelData *m : { &st.sip, &st.trader }) {
    std::string title = m->name == "sip" ? "SIP model regression" : "SIP trader regression";
    if(!m->current.is_object()) { Card(dc, x, y, w, h, title, "no fit yet", pal.muted, {}, pal.border); x += w + pad; continue; }
    double age = (now - EpochOf(JStr(m->current, "generated"))) / 60;
    wxColour c = age > 36 * 60 ? pal.down : (age > 30 ? pal.warn : pal.up);
    std::string value = age < 90 ? Fmt("fit %.0f min ago", age) : Fmt("fit %.1f h ago", age / 60);
    std::vector<std::string> lines = { "at " + JStr(m->current, "generated").substr(0, 16) + " on " + JStr(m->current, "host"),
                                       std::to_string(m->history.size()) + " fits kept" };
    if(age > 36 * 60) lines.push_back("older than 36 h: not applied");
    Card(dc, x, y, w, h, title, value, c, lines, pal.border);
    x += w + pad;
  }
  std::string so = OverrideText(st.sip.human), to = OverrideText(st.trader.human);
  bool any = so.compare(0, 4, "none") || to.compare(0, 4, "none");
  Card(dc, x, y, w, h, "Your overrides", any ? "in force" : "none", any ? pal.warn : pal.up,
       { "SIP: " + so, "SIP trader: " + to }, pal.border);
  x += w + pad;
  Card(dc, x, y, w, h, "Trader applied (" + options.mode + ", today)",
       st.trader.trader_source.empty() ? "no cycle yet" : st.trader.trader_source.substr(0, 5), pal.text,
       { st.trader.trader_source.size() > 7 ? st.trader.trader_source.substr(7) : std::string("") }, pal.border);
}

// ----------------------------------------------------------- //
// Tables
// ----------------------------------------------------------- //

class Table : public wxListCtrl {
public:
  Table(wxWindow *parent, const std::vector<std::pair<std::string, int>> &columns)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_HRULES) {
    int cw = GetCharWidth();
    for(size_t i = 0; i < columns.size(); i++) {
      int w = columns[i].second;
      InsertColumn((long)i, wxString::FromUTF8(columns[i].first), w < 0 ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT,
                   abs(w) * cw);   // widths in characters, so a bigger font never cuts them
    }
  }
  void SetRows(const std::vector<std::vector<std::string>> &rows, const std::vector<wxColour> &colours = {}) {
    Freeze();
    DeleteAllItems();
    for(size_t r = 0; r < rows.size(); r++) {
      long item = InsertItem((long)r, wxString::FromUTF8(rows[r].empty() ? "" : rows[r][0]));
      for(size_t c = 1; c < rows[r].size(); c++) SetItem(item, (long)c, wxString::FromUTF8(rows[r][c]));
      if(r < colours.size() && colours[r].IsOk()) SetItemTextColour(item, colours[r]);
    }
    Thaw();
  }
};

static std::string P(const json &j, const char *k, const char *fmt, double mult = 1)
{
  if(!j.is_object() || !j.contains(k) || !j[k].is_number()) return "-";
  return Fmt(fmt, j[k].get<double>() * mult);
}

static void FillFindings(Table *t, const json &doc)
{
  std::vector<std::vector<std::string>> rows;
  std::vector<wxColour> colours;
  if(doc.is_object() && doc.contains("findings"))
    for(const json &f : doc["findings"]) {
      std::string sev = JStr(f, "severity");
      rows.push_back({ sev, JStr(f, "area"), JStr(f, "text") });
      colours.push_back(sev == "high" ? pal.down : (sev == "medium" ? pal.warn : pal.text2));
    }
  t->SetRows(rows, colours);
}

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

class RegFrame : public wxFrame {
public:
  RegFrame() : wxFrame(nullptr, wxID_ANY, "OSA regression models", wxDefaultPosition, wxSize(1600, 980)) {
    pal.Load();
    SetBackgroundColour(pal.bg);
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    st_.Load();
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    auto header = [this](wxDC &dc, const wxSize &sz) { DrawHeader(dc, sz, st_); };
    header_ = new PaintPanel<decltype(header)>(root, HEADER_HEIGHT, header);
    top->Add(header_, 0, wxEXPAND);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);      // the broker whose trader the SIP trader tab shows
    broker_ = BrokerChoice(root, options.api);
    core_ = CoreChoice(root, options.main_root, options.core, cores_);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(new wxStaticText(root, wxID_ANY, "Broker"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(broker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {   // another SIP model core: its own regression fits
      const CoreInfo &c = cores_[core_->GetSelection()];
      options.core = c.name; options.root = c.root; options.production = c.production;
      options.mode = c.production ? "paper" : c.run_mode;
      control_->SetRoot(c.root);
      st_ = RegState();
      st_.Load();
      Fill();
    });
    top->Add(bar, 0, wxTOP, 4);
    broker_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      options.api = BrokerApi(broker_);
      control_->SetApi(options.api);
      st_.Load();
      Fill();
    });

    wxBoxSizer *body = new wxBoxSizer(wxHORIZONTAL);
    wxNotebook *book = new wxNotebook(root, wxID_ANY);
    book->AddPage(BuildSip(book), "SIP model");
    book->AddPage(BuildTrader(book), "SIP trader");
    body->Add(book, 1, wxEXPAND | wxALL, 6);
    control_ = new RegressionControlPanel(root, options.root, options.osa_home, []() { return options.mode; }, options.api);
    control_->SetMinSize(wxSize(std::max(340, control_->GetCharWidth() * 46), -1));
    body->Add(control_, 0, wxEXPAND | wxTOP | wxBOTTOM | wxRIGHT, 6);
    top->Add(body, 1, wxEXPAND);
    root->SetSizer(top);
    status_ = CreateStatusBar();
    Fill();
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { st_.Load(); Fill(); control_->UpdateState(); });
    timer_.Start(5000);
    OpenSize(this, wxSize(1600, 980));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1400, GetClientSize().GetWidth());
    wxBitmap bmp(w, HEADER_HEIGHT + 2 * 260);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg)); dc.DrawRectangle(0, 0, w, HEADER_HEIGHT + 520);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), st_);
      DrawTimeChart(dc, wxRect(10, HEADER_HEIGHT + 6, w / 2 - 15, 248), "SIP score corrections by session (points)",
                    SipSeries("score_offset", 1), 0, "%+.1f");
      DrawScatter(dc, wxRect(w / 2 + 5, HEADER_HEIGHT + 6, w / 2 - 15, 248), st_.learning);
      DrawTimeChart(dc, wxRect(10, HEADER_HEIGHT + 266, w / 2 - 15, 248), "SIP trader size factor by session",
                    TraderSeries("size_factor"), 1, "x%.2f");
      DrawTimeChart(dc, wxRect(w / 2 + 5, HEADER_HEIGHT + 266, w / 2 - 15, 248), "SIP trader score floor raise",
                    TraderSeries("floor_raise"), 0, "%+.1f");
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  std::vector<Series> SipSeries(const char *key, double mult) const {
    std::vector<Series> out;
    for(int i = 0; i < 3; i++) {
      Series s{ PHASE_NAMES[i], SERIES[i], {} };
      for(const FitRecord &f : st_.sip.history)
        if(f.doc.contains("phases") && f.doc["phases"].contains(PHASES[i]))
          s.points.push_back({ f.t, JNum(f.doc["phases"][PHASES[i]], key) * mult });
      out.push_back(s);
    }
    return out;
  }
  std::vector<Series> TraderSeries(const char *key) const {
    std::vector<Series> out;
    for(int i = 0; i < 3; i++) {
      Series s{ PHASE_NAMES[i], SERIES[i], {} };
      for(const FitRecord &f : st_.trader.history) {
        json fit = st_.TraderFit(f.doc);
        if(fit.is_object() && fit.contains("phases") && fit["phases"].contains(PHASES[i]))
          s.points.push_back({ f.t, JNum(fit["phases"][PHASES[i]], key, key[0] == 's' ? 1.0 : 0.0) });
      }
      out.push_back(s);
    }
    return out;
  }

  wxWindow *BuildSip(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    p->SetBackgroundColour(pal.bg);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    auto charts = [this](wxDC &dc, const wxSize &sz) {
      int w = (sz.x - 30) / 2;
      DrawTimeChart(dc, wxRect(10, 6, w, sz.y - 12), "Score corrections by session (points)", SipSeries("score_offset", 1), 0, "%+.1f");
      DrawScatter(dc, wxRect(20 + w, 6, w, sz.y - 12), st_.learning);
    };
    sip_charts_ = new PaintPanel<decltype(charts)>(p, 260, charts);
    s->Add(sip_charts_, 0, wxEXPAND);
    auto charts2 = [this](wxDC &dc, const wxSize &sz) {
      int w = (sz.x - 30) / 2;
      DrawTimeChart(dc, wxRect(10, 6, w, sz.y - 12), "Buy distance factor by session (1 = as planned)",
                    SipSeries("dip_factor", 1), 1, "x%.2f");
      DrawTimeChart(dc, wxRect(20 + w, 6, w, sz.y - 12), "Target distance factor by session", SipSeries("target_factor", 1), 1, "x%.2f");
    };
    sip_charts2_ = new PaintPanel<decltype(charts2)>(p, 220, charts2);
    s->Add(sip_charts2_, 0, wxEXPAND);
    wxNotebook *tabs = new wxNotebook(p, wxID_ANY);
    sip_sessions_ = new Table(tabs, { {"Session", 12}, {"Picks", -6}, {"Entered", -8}, {"Won", -6}, {"Promised", -9},
                                      {"Avg net", -8}, {"T1 hit", -7}, {"Stopped", -8}, {"No entry", -9}, {"Score", -7},
                                      {"Buy", -6}, {"Targets", -8}, {"Stop", -6} });
    sip_features_ = new Table(tabs, { {"Feature (day picks)", 22}, {"Points per sd", -14}, {"Coefficient", -12},
                                      {"Mean", -10}, {"Sd", -10} });
    sip_findings_ = new Table(tabs, { {"Severity", 9}, {"Area", 18}, {"Finding", 110} });
    tabs->AddPage(sip_sessions_, "Sessions");
    tabs->AddPage(sip_findings_, "Findings");
    tabs->AddPage(sip_features_, "Features");
    s->Add(tabs, 1, wxEXPAND | wxALL, 6);
    p->SetSizer(s);
    return p;
  }

  wxWindow *BuildTrader(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    p->SetBackgroundColour(pal.bg);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    auto charts = [this](wxDC &dc, const wxSize &sz) {
      int w = (sz.x - 30) / 2;
      DrawTimeChart(dc, wxRect(10, 6, w, sz.y - 12), "Size factor by session (" + options.mode + ")", TraderSeries("size_factor"), 1, "x%.2f");
      DrawTimeChart(dc, wxRect(20 + w, 6, w, sz.y - 12), "Score floor raise by session", TraderSeries("floor_raise"), 0, "%+.1f");
    };
    trader_charts_ = new PaintPanel<decltype(charts)>(p, 260, charts);
    s->Add(trader_charts_, 0, wxEXPAND);
    auto charts2 = [this](wxDC &dc, const wxSize &sz) {
      DrawTimeChart(dc, wxRect(10, 6, sz.x - 20, sz.y - 12), "Buy limit offset by session (% toward the market)",
                    TraderSeries("entry_offset_pct"), 0, "%+.2f");
    };
    trader_charts2_ = new PaintPanel<decltype(charts2)>(p, 220, charts2);
    s->Add(trader_charts2_, 0, wxEXPAND);
    wxNotebook *tabs = new wxNotebook(p, wxID_ANY);
    trader_sessions_ = new Table(tabs, { {"Mode", 8}, {"Session", 12}, {"Fit", 8}, {"Attempts", -9}, {"Trades", -7},
                                         {"Won", -6}, {"Avg net", -8}, {"Filled", -7}, {"Missed winners", -15},
                                         {"Buy offset", -11}, {"Size", -7}, {"Floor", -7} });
    trader_findings_ = new Table(tabs, { {"Severity", 9}, {"Area", 24}, {"Finding", 104} });
    tabs->AddPage(trader_sessions_, "Sessions");
    tabs->AddPage(trader_findings_, "Findings");
    s->Add(tabs, 1, wxEXPAND | wxALL, 6);
    p->SetSizer(s);
    return p;
  }

  void Fill() {
    // SIP sessions
    std::vector<std::vector<std::string>> rows;
    const json &sd = st_.sip.current;
    for(int i = 0; i < 3; i++) {
      if(!sd.is_object() || !sd.contains("phases") || !sd["phases"].contains(PHASES[i])) continue;
      const json &f = sd["phases"][PHASES[i]];
      rows.push_back({ PHASE_NAMES[i], P(f, "n_picks", "%.0f"), P(f, "n_entered", "%.0f"), P(f, "win_rate", "%.0f%%", 100),
                       P(f, "promised_win_rate", "%.0f%%", 100), P(f, "avg_net_pct", "%+.2f%%", 100), P(f, "t1_rate", "%.0f%%", 100),
                       P(f, "stop_rate", "%.0f%%", 100), P(f, "no_entry_rate", "%.0f%%", 100), P(f, "score_offset", "%+.1f"),
                       P(f, "dip_factor", "x%.2f"), P(f, "target_factor", "x%.2f"), P(f, "stop_factor", "x%.2f") });
    }
    sip_sessions_->SetRows(rows);
    rows.clear();
    std::vector<wxColour> colours;
    if(sd.is_object() && sd.contains("phases") && sd["phases"].contains("regular") && sd["phases"]["regular"].contains("features")) {
      const json &ff = sd["phases"]["regular"]["features"];
      std::vector<std::pair<double, std::string>> order;
      for(auto it = ff.begin(); it != ff.end(); ++it) order.push_back({ -fabs(JNum(it.value(), "points_per_sd")), it.key() });
      std::sort(order.begin(), order.end());
      for(const auto &o : order) {
        const json &f = ff[o.second];
        double pts = JNum(f, "points_per_sd");
        rows.push_back({ o.second, Fmt("%+.2f", pts), P(f, "coef", "%+.4f"), P(f, "mean", "%.3f"), P(f, "sd", "%.3f") });
        colours.push_back(pts > 0 ? pal.up : pal.down);
      }
    }
    sip_features_->SetRows(rows, colours);
    FillFindings(sip_findings_, sd);
    // SIP trader sessions, each mode
    rows.clear(); colours.clear();
    const json &td = st_.trader.current;
    if(td.is_object() && td.contains("apis") && td["apis"].contains(options.api)) {
      const json &a = td["apis"][options.api];
      for(auto it = a.begin(); it != a.end(); ++it) {
        const json &m = it.value();
        for(int i = 0; i < 3; i++) {
          if(!m.contains("phases") || !m["phases"].contains(PHASES[i])) continue;
          const json &f = m["phases"][PHASES[i]];
          rows.push_back({ it.key(), PHASE_NAMES[i], m.value("active", false) ? "active" : "too few", P(f, "attempts", "%.0f"),
                           P(f, "trades", "%.0f"), P(f, "win_rate", "%.0f%%", 100), P(f, "avg_net_pct", "%+.2f%%", 100),
                           P(f, "fill_rate", "%.0f%%", 100), P(f, "missed_winner_rate", "%.0f%%", 100),
                           P(f, "entry_offset_pct", "%+.2f%%"), P(f, "size_factor", "x%.3f"), P(f, "floor_raise", "%+.1f") });
          colours.push_back(it.key() == options.mode ? pal.text : pal.muted);
        }
      }
    }
    trader_sessions_->SetRows(rows, colours);
    FillFindings(trader_findings_, td);
    for(wxWindow *w : std::initializer_list<wxWindow *>{ header_, sip_charts_, sip_charts2_, trader_charts_, trader_charts2_ }) w->Refresh();
    char buf[32];
    struct tm lt;
    localtime_r(&st_.loaded, &lt);
    strftime(buf, sizeof(buf), "%H:%M:%S", &lt);
    status_->SetStatusText(wxString::FromUTF8(options.root + "/var/osa_regression   read " + buf + " (every 5 s, read only)   " +
                                              std::to_string(st_.learning.size()) + " entered SIP picks"));
  }

  RegState st_;
  wxPanel *header_, *sip_charts_, *sip_charts2_, *trader_charts_, *trader_charts2_;
  Table *sip_sessions_, *sip_features_, *sip_findings_, *trader_sessions_, *trader_findings_;
  RegressionControlPanel *control_;
  wxStatusBar *status_;
  wxChoice *broker_ = nullptr, *core_ = nullptr;
  std::vector<CoreInfo> cores_;
  wxTimer timer_;
};

class RegApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    RegFrame *f = new RegFrame();
    f->Show();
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

wxIMPLEMENT_APP_NO_MAIN(RegApp);

int main(int argc, char **argv)
{
  bool mode_given = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_regression [--data=DIR] [--core=NAME] [--osa-home=DIR] [--mode=paper|live|virtual] [--api=webull] [--snapshot=FILE.png]\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.main_root = v;
    else if(a == "--core") options.core = v;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--mode") { options.mode = v; mode_given = true; }
    else if(a == "--api") options.api = v;
    else if(a == "--snapshot") options.snapshot = v;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  {
    CoreInfo c = FindCore(options.main_root, options.core);     // the core's own data root
    options.core = c.name; options.root = c.root; options.production = c.production;
    if(!mode_given && !c.production) options.mode = c.run_mode;
  }
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
