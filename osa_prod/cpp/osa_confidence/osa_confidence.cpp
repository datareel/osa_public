// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/30/2026
// Date Last Modified: 10/30/2026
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

osa_confidence: the SIP confidence model in real time (personal, 2026-10-30:
"CPP GUIs for realtime confidence model monitoring"). Reads, read only,
every 5 seconds (only the files that changed):

  screeners/sip/validation/sip_confidence.json       the confidence model
      (validated picks, confidence score, calibration by score band,
      patterns, plans; rebuilt by osa_sip_validate.sh at 05:32 and 16:35)
  screeners/sip/validation/sip_session_scores.json   the session scores
      (today's pre-market, day and after-hours lists replayed on their bars,
      live until each session is final; osa_sip_session_scores.sh, hourly)

The model scores the SIP picks themselves against market bars, so it is the
same for every broker. "Score sessions now" runs osa_sip_session_scores.sh
(what cron runs hourly) for fresh live numbers.

  osa_confidence [--data=DIR] [--osa-home=DIR] [--snapshot=FILE.png]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <math.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#include "command_runner.h"
#include "score_widgets.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.10";
const char *ProgramDescription = "OSA monitor: SIP confidence model";

static const char *PHASES[3] = { "pre", "regular", "post" };
static const char *PHASE_NAMES[3] = { "Pre-market", "Day", "After hours" };
static const wxColour SERIES[4] = { wxColour(0x7b, 0x5e, 0xd6), wxColour(0x2a, 0x78, 0xd6), wxColour(0xe0, 0x8a, 0x1e),
                                    wxColour(0x55, 0x55, 0x55) };

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  bool production = true;
  std::string side = "long";   // long, or short (the short side's own validation files)
  std::string root = DefaultDataRoot();
  std::string osa_home = DefaultOsaHome();
  std::string snapshot;
};
static Options options;

// A key of a JSON object, or null (safe on null and non-objects: a core may have no files yet)
static json Get(const json &j, const char *k) { return j.is_object() && j.contains(k) ? j[k] : json(); }
static bool GetBool(const json &j, const char *k) { json v = Get(j, k); return v.is_boolean() && v.get<bool>(); }

static std::string Dir() { return options.root + "/screeners/sip/validation"; }

// The two files, re-read when they change
struct ConfState {
  json conf, scores;
  time_t conf_mtime = 0, scores_mtime = 0, loaded = 0;
  bool Load() {
    bool changed = false;
    std::string file = Dir() + (options.side == "short" ? "/sip_confidence_short.json" : "/sip_confidence.json");
    time_t m = FileMtime(file);
    if(m != conf_mtime) { conf = ReadJsonFile(file); conf_mtime = m; changed = true; }
    m = FileMtime(Dir() + "/sip_session_scores.json");
    if(m != scores_mtime) { scores = ReadJsonFile(Dir() + "/sip_session_scores.json"); scores_mtime = m; changed = true; }
    loaded = time(nullptr);
    return changed;
  }
  std::vector<std::string> Days() const {     // newest first
    std::vector<std::string> d;
    if(scores.is_object() && scores.contains("days") && scores["days"].is_object())
      for(auto it = scores["days"].begin(); it != scores["days"].end(); ++it) d.push_back(it.key());
    std::sort(d.rbegin(), d.rend());
    return d;
  }
  json Day(const std::string &day) const {
    return scores.is_object() && scores.contains("days") && scores["days"].contains(day) ? scores["days"][day] : json();
  }
};

static std::string Pct(const json &j, const char *k, bool sign = false)
{
  if(!j.is_object() || !j.contains(k) || !j[k].is_number()) return "-";
  return Fmt(sign ? "%+.1f%%" : "%.0f%%", j[k].get<double>() * 100);
}
static std::string Num(const json &j, const char *k, const char *fmt)
{
  if(!j.is_object() || !j.contains(k) || !j[k].is_number()) return "-";
  return Fmt(fmt, j[k].get<double>());
}
static wxColour ScoreColour(const json &j, const char *k = "score")
{
  if(!j.is_object() || !j.contains(k) || !j[k].is_number()) return pal.muted;
  double s = j[k].get<double>();
  return s >= 60 ? pal.up : (s >= 40 ? pal.warn : pal.down);
}
static double Age(time_t mtime) { return mtime ? (time(nullptr) - mtime) / 60.0 : 1e9; }

// ----------------------------------------------------------- //
// Header cards
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const ConfState &st)
{
  int pad = 10, n = 5, w = std::max(180, (size.x - pad * (n + 1)) / n), x = pad, y = 8, h = HEADER_HEIGHT - 16;
  const json &c = st.conf;
  json conf = c.is_object() ? Get(c, "confidence") : json(), all = c.is_object() ? Get(c, "overall") : json();
  if(conf.is_object())
    Card(dc, x, y, w, h, "Confidence model", Num(conf, "score", "%.1f") + "  " + JStr(conf, "label"), ScoreColour(conf),
         { JStr(conf, "basis"), GetBool(conf, "provisional") ? "provisional (small sample)" : "from " +
           JStr(c, "first_day") + " to " + JStr(c, "last_day"), Num(c, "days", "%.0f") + " days, " + Num(c, "records", "%.0f") + " picks" },
         pal.border);
  else Card(dc, x, y, w, h, "Confidence model", "not built yet", pal.muted, { "osa_sip_validate.sh writes it" }, pal.border);
  x += w + pad;
  Card(dc, x, y, w, h, "Validated picks (all days)", Pct(all, "win_rate") + " win rate",
       all.is_object() && JNum(all, "expectancy") > 0 ? pal.up : pal.down,
       { Num(all, "wins", "%.0f") + " wins of " + Num(all, "taken", "%.0f") + " taken (" + Num(all, "picks", "%.0f") + " picks)",
         "avg win " + Pct(all, "avg_win", true) + ", avg loss " + Pct(all, "avg_loss", true),
         "expectancy " + Pct(all, "expectancy", true) + " a trade" }, pal.border);
  x += w + pad;
  std::vector<std::string> days = st.Days();
  json today = days.empty() ? json() : st.Day(days.front());
  json comb = today.is_object() ? Get(today, "combined") : json();
  bool live = days.size() && days.front() == Today();
  Card(dc, x, y, w, h, live ? "Today combined (live)" : "Last day combined" + (days.empty() ? "" : " " + days.front()),
       comb.is_object() && comb["score"].is_number() ? Num(comb, "score", "%.1f") : "no score yet", ScoreColour(comb),
       { Num(comb, "taken", "%.0f") + " taken of " + Num(comb, "picks", "%.0f") + ", " + Num(comb, "wins", "%.0f") + " won",
         "avg result " + Pct(comb, "avg_result", true) + ", net " + (comb.is_object() ? Money(JNum(comb, "net_dollars"), true) : "-"),
         JStr(comb, "status") }, pal.border);
  x += w + pad;
  json av = st.scores.is_object() ? Get(st.scores, "averages") : json();
  std::vector<std::string> lines;
  for(int i = 0; i < 3; i++) {
    json a = av.is_object() ? Get(av, PHASES[i]) : json();
    lines.push_back(std::string(PHASE_NAMES[i]) + ": " + Num(a, "avg_score", "%.1f") + " (" + Num(a, "days", "%.0f") + " d, " +
                    Num(a, "taken", "%.0f") + " taken)");
  }
  json ad = av.is_object() ? Get(av, "day") : json();
  Card(dc, x, y, w, h, "Session score averages", Num(ad, "avg_score", "%.1f") + " combined", ScoreColour(ad, "avg_score"), lines, pal.border);
  x += w + pad;
  double sa = Age(st.scores_mtime), ca = Age(st.conf_mtime);
  // scores are written hourly at :12 from 5 to 20 on weekdays: older than 75 min in those hours is late
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  bool hours = lt.tm_wday >= 1 && lt.tm_wday <= 5 && lt.tm_hour >= 6 && lt.tm_hour <= 20;
  wxColour c2 = !st.scores_mtime ? pal.down : (hours && sa > 75 ? pal.warn : pal.up);
  Card(dc, x, y, w, h, "Updated", st.scores.is_object() ? "scores " + JStr(st.scores, "updated").substr(11) : "no scores",
       c2, { st.scores_mtime ? Fmt("session scores %.0f min ago", sa) : std::string("no session scores file"),
             st.conf_mtime ? Fmt("confidence model %.1f h ago", ca / 60) : std::string("no confidence model file"),
             "re-read every 5 s (only on change)" }, pal.border);
}

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

class ConfFrame : public wxFrame {
public:
  ConfFrame() : wxFrame(nullptr, wxID_ANY, "OSA SIP confidence model", wxDefaultPosition, wxSize(1500, 940)) {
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

    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    core_ = CoreChoice(root, options.main_root, options.core, cores_);
    side_ = SideChoice(root, options.side);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(side_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    auto reopen = [this]() {
      const CoreInfo &c = cores_[core_->GetSelection()];
      options.core = c.name; options.root = c.root; options.production = c.production; options.side = SideOf(side_);
      st_ = ConfState();
      st_.Load();
      Fill();
    };
    core_->Bind(wxEVT_CHOICE, [reopen](wxCommandEvent &) { reopen(); });
    side_->Bind(wxEVT_CHOICE, [reopen](wxCommandEvent &) { reopen(); });
    score_now_ = new wxButton(root, wxID_ANY, "Score sessions now");
    score_now_->SetToolTip("Runs osa_sip_session_scores.sh (what cron runs every hour at :12): today's sessions "
                           "replayed on their bars so far, and the website upload");
    bar->Add(score_now_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    note_ = new wxStaticText(root, wxID_ANY, "The model scores the SIP picks against market bars: one model for every broker "
                                             "(session scores are for the long side).");
    note_->SetForegroundColour(pal.muted);
    bar->Add(note_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);

    book_ = new wxNotebook(root, wxID_ANY);
    book_->AddPage(BuildToday(book_), "Today (live)");
    book_->AddPage(BuildSessions(book_), "Session scores by day");
    book_->AddPage(BuildCalibration(book_), "Calibration");
    book_->AddPage(BuildPatterns(book_), "Patterns and plans");
    top->Add(book_, 1, wxEXPAND | wxALL, 6);
    root->SetSizer(top);
    status_ = CreateStatusBar();

    score_now_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { ScoreNow(); });
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(st_.Load()) Fill(); else UpdateStatus(); header_->Refresh(); });
    Fill();
    timer_.Start(5000);
    OpenSize(this, wxSize(1500, 940));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1400, GetClientSize().GetWidth());
    wxBitmap bmp(w, HEADER_HEIGHT + 2 * 270);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg)); dc.DrawRectangle(0, 0, w, HEADER_HEIGHT + 540);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), st_);
      DrawSessionChart(dc, wxRect(10, HEADER_HEIGHT + 6, w - 20, 258));
      DrawCalibrationChart(dc, wxRect(10, HEADER_HEIGHT + 276, w - 20, 258));
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  // ---- pages ----
  wxWindow *BuildToday(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    today_sessions_ = new ScoreTable(p, {{"Session", 13}, {"Status", 9}, {"List at", 8}, {"Picks", -6}, {"Taken", -6},
                                         {"Wins", -6}, {"Win rate", -9}, {"Avg result", -11}, {"Net $", -11}, {"Score", -7},
                                         {"Updated", 17}});
    today_sessions_->SetMinSize(wxSize(-1, 6 * today_sessions_->GetCharHeight() + 30));
    today_trades_ = new ScoreTable(p, {{"Session", 12}, {"Rank", -5}, {"Ticker", 8}, {"Outcome", 16}, {"Net %", -8},
                                       {"Net $", -10}, {"Targets", -8}, {"Stopped", 8}, {"Why", 90}});
    s->Add(today_sessions_, 0, wxEXPAND | wxALL, 4);
    s->Add(today_trades_, 1, wxEXPAND | wxALL, 4);
    p->SetSizer(s);
    return p;
  }
  wxWindow *BuildSessions(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    auto chart = [this](wxDC &dc, const wxSize &sz) { DrawSessionChart(dc, wxRect(6, 6, sz.x - 12, sz.y - 12)); };
    session_chart_ = new PaintPanel<decltype(chart)>(p, 280, chart);
    days_ = new ScoreTable(p, {{"Day", 11}, {"Pre-market", -11}, {"Day", -9}, {"After hours", -12}, {"Combined", -10},
                               {"Taken", -7}, {"Wins", -6}, {"Win rate", -9}, {"Net $", -11}, {"Status", 12}});
    s->Add(session_chart_, 0, wxEXPAND);
    s->Add(days_, 1, wxEXPAND | wxALL, 4);
    p->SetSizer(s);
    return p;
  }
  wxWindow *BuildCalibration(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    auto chart = [this](wxDC &dc, const wxSize &sz) { DrawCalibrationChart(dc, wxRect(6, 6, sz.x - 12, sz.y - 12)); };
    calib_chart_ = new PaintPanel<decltype(chart)>(p, 280, chart);
    calib_ = new ScoreTable(p, {{"Score band", 12}, {"Picks", -7}, {"Taken", -7}, {"Wins", -6}, {"Win rate", -9},
                                {"Avg win", -9}, {"Avg loss", -9}, {"Expectancy", -11}, {"Avg $", -10}});
    s->Add(calib_chart_, 0, wxEXPAND);
    s->Add(calib_, 1, wxEXPAND | wxALL, 4);
    p->SetSizer(s);
    return p;
  }
  wxWindow *BuildPatterns(wxWindow *parent) {
    wxSplitterWindow *sp = new wxSplitterWindow(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    patterns_ = new ScoreTable(sp, {{"Pattern", 14}, {"Group", 22}, {"Picks", -7}, {"Taken", -7}, {"Wins", -6},
                                    {"Win rate", -9}, {"Avg win", -9}, {"Avg loss", -9}, {"Expectancy", -11}, {"Avg $", -10}});
    plans_ = new wxTextCtrl(sp, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_WORDWRAP);
    plans_->SetFont(UiFont(10));
    sp->SplitHorizontally(patterns_, plans_, -160);
    sp->SetSashGravity(1.0);
    sp->SetMinimumPaneSize(80);
    return sp;
  }

  // ---- charts ----
  void DrawSessionChart(wxDC &dc, const wxRect &r) {
    std::vector<std::string> days = st_.Days();
    std::reverse(days.begin(), days.end());               // oldest first, the last 10
    if(days.size() > 10) days.erase(days.begin(), days.end() - 10);
    std::vector<std::string> labels;
    std::vector<BarSeries> series = { { "Pre-market", SERIES[0], {} }, { "Day", SERIES[1], {} },
                                      { "After hours", SERIES[2], {} }, { "Combined", SERIES[3], {} } };
    for(const std::string &d : days) {
      labels.push_back(d.substr(5));
      json day = st_.Day(d);
      for(int i = 0; i < 4; i++) {
        json s = i < 3 ? (day.contains("sessions") ? Get(day["sessions"], PHASES[i]) : json()) : Get(day, "combined");
        series[i].values.push_back(s.is_object() && s["score"].is_number() ? s["score"].get<double>() : NAN);
      }
    }
    DrawBars(dc, r, "Session scores by day (0-100: win rate 55 + average result 30 + Target 1 hit 15)", labels, series, 0, "%.0f");
  }
  void DrawCalibrationChart(wxDC &dc, const wxRect &r) {
    std::vector<std::string> labels;
    std::vector<BarSeries> series = { { "Win rate %", SERIES[1], {} }, { "Expectancy % (x10)", SERIES[2], {} } };
    if(st_.conf.is_object() && st_.conf.contains("calibration"))
      for(const json &b : st_.conf["calibration"]) {
        labels.push_back("score " + JStr(b, "band") + " (" + Num(b, "taken", "%.0f") + ")");
        series[0].values.push_back(Get(b, "win_rate").is_number() ? Get(b, "win_rate").get<double>() * 100 : NAN);
        series[1].values.push_back(Get(b, "expectancy").is_number() ? Get(b, "expectancy").get<double>() * 1000 : NAN);
      }
    DrawBars(dc, r, "Calibration: do higher SIP scores win more? (taken trades in brackets)", labels, series, 0, "%.0f");
  }

  // ---- filling ----
  void Fill() {
    // today's (or the last) day: each session and its replayed trades
    std::vector<std::string> days = st_.Days();
    json day = days.empty() ? json() : st_.Day(days.front());
    std::vector<std::vector<std::string>> rows, trows;
    std::vector<wxColour> colours, tcolours;
    for(int i = 0; i < 3; i++) {
      json s = day.contains("sessions") ? Get(day["sessions"], PHASES[i]) : json();
      if(!s.is_object()) continue;
      std::string status = JStr(s, "status");
      rows.push_back({ PHASE_NAMES[i], status, JStr(s, "list_time"), Num(s, "picks", "%.0f"), Num(s, "taken", "%.0f"),
                       Num(s, "wins", "%.0f"), Pct(s, "win_rate"), Pct(s, "avg_result", true),
                       s["net_dollars"].is_number() ? Money(s["net_dollars"].get<double>(), true) : "-", Num(s, "score", "%.1f"),
                       JStr(s, "updated") });
      colours.push_back(status == "waiting" ? pal.muted : ScoreColour(s));
      if(s.contains("trades"))
        for(const json &t : s["trades"]) {
          std::string out = JStr(t, "Outcome");
          trows.push_back({ PHASE_NAMES[i], Num(t, "Rank", "%.0f"), JStr(t, "Ticker"), out, Pct(t, "Net_Pct", true),
                            Get(t, "Net_Dollars").is_number() ? Money(Get(t, "Net_Dollars").get<double>(), true) : "-",
                            Num(t, "Targets_Hit", "%.0f"), GetBool(t, "Stopped") ? "yes" : "", JStr(t, "Why") });
          tcolours.push_back(out.compare(0, 3, "Win") == 0 ? pal.up : (out.compare(0, 4, "Loss") == 0 ? pal.down : pal.muted));
        }
    }
    json comb = Get(day, "combined");
    if(comb.is_object()) {
      rows.push_back({ "Combined", JStr(comb, "status"), "", Num(comb, "picks", "%.0f"), Num(comb, "taken", "%.0f"),
                       Num(comb, "wins", "%.0f"), Pct(comb, "win_rate"), Pct(comb, "avg_result", true),
                       comb["net_dollars"].is_number() ? Money(comb["net_dollars"].get<double>(), true) : "-",
                       Num(comb, "score", "%.1f"), JStr(day, "updated") });
      colours.push_back(ScoreColour(comb));
    }
    today_sessions_->SetRows(rows, colours);
    today_trades_->SetRows(trows, tcolours);
    book_->SetPageText(0, days.size() && days.front() == Today() ? "Today (live)" : "Last day " + (days.empty() ? "" : days.front()));

    // every day's session scores
    rows.clear(); colours.clear();
    for(const std::string &d : days) {
      json dd = st_.Day(d), cb = Get(dd, "combined");
      std::vector<std::string> r = { d };
      for(int i = 0; i < 3; i++) {
        json s = dd.contains("sessions") ? Get(dd["sessions"], PHASES[i]) : json();
        r.push_back(Num(s, "score", "%.1f"));
      }
      r.insert(r.end(), { Num(cb, "score", "%.1f"), Num(cb, "taken", "%.0f"), Num(cb, "wins", "%.0f"), Pct(cb, "win_rate"),
                          cb.is_object() && cb["net_dollars"].is_number() ? Money(cb["net_dollars"].get<double>(), true) : "-",
                          JStr(cb, "status") });
      rows.push_back(r);
      colours.push_back(ScoreColour(cb));
    }
    days_->SetRows(rows, colours);

    // calibration and patterns
    rows.clear(); colours.clear();
    auto group_row = [](const json &b, const std::string &first, const std::string &second) {
      std::vector<std::string> r;
      if(!first.empty()) r.push_back(first);
      r.insert(r.end(), { second, Num(b, "picks", "%.0f"), Num(b, "taken", "%.0f"), Num(b, "wins", "%.0f"), Pct(b, "win_rate"),
                          Pct(b, "avg_win", true), Pct(b, "avg_loss", true), Pct(b, "expectancy", true),
                          Get(b, "avg_dollars").is_number() ? Money(Get(b, "avg_dollars").get<double>(), true) : "-" });
      return r;
    };
    auto exp_colour = [](const json &b) {
      return !Get(b, "expectancy").is_number() ? pal.muted : (Get(b, "expectancy").get<double>() > 0 ? pal.up : pal.down);
    };
    if(st_.conf.is_object() && st_.conf.contains("calibration"))
      for(const json &b : st_.conf["calibration"]) { rows.push_back(group_row(b, "", JStr(b, "band"))); colours.push_back(exp_colour(b)); }
    calib_->SetRows(rows, colours);
    rows.clear(); colours.clear();
    if(st_.conf.is_object() && st_.conf.contains("patterns") && st_.conf["patterns"].is_object())
      for(auto it = st_.conf["patterns"].begin(); it != st_.conf["patterns"].end(); ++it)
        for(const json &b : it.value()) { rows.push_back(group_row(b, it.key(), JStr(b, "group"))); colours.push_back(exp_colour(b)); }
    patterns_->SetRows(rows, colours);
    std::string plans;
    if(st_.conf.is_object() && st_.conf.contains("plans"))
      for(const json &p : st_.conf["plans"]) if(p.is_string()) plans += "• " + p.get<std::string>() + "\n\n";
    plans_->SetValue(wxString::FromUTF8(plans.empty() ? "No plans yet." : "What the model suggests\n\n" + plans));

    for(wxWindow *w : std::initializer_list<wxWindow *>{ header_, session_chart_, calib_chart_ }) w->Refresh();
    UpdateStatus();
  }

  void UpdateStatus() {
    char buf[32];
    struct tm lt;
    localtime_r(&st_.loaded, &lt);
    strftime(buf, sizeof(buf), "%H:%M:%S", &lt);
    status_->SetStatusText(wxString::FromUTF8(Dir() + "   checked " + buf + " (every 5 s, read only)" +
                                              (runner_.Busy() ? "   scoring the sessions ..." : "")));
  }

  void ScoreNow() {
    std::string script = options.osa_home + "/automate/osa_sip_session_scores.sh";
    if(!std::filesystem::exists(script)) {
      Tell(this, "Score sessions now", wxString::FromUTF8("The scorer is not there:\n" + script), MsgKind::error);
      return;
    }
    score_now_->Disable();
    note_->SetLabel("Scoring today's sessions (osa_sip_session_scores.sh): about a minute ...");
    UpdateStatus();
    std::vector<std::string> argv = { script };
    if(!options.production) argv.insert(argv.end(), { "--core", options.core });   // the dev core's own scores
    runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) {
      score_now_->Enable();
      note_->SetLabel(wxString::FromUTF8(rc == 0 ? "Scored: the numbers below are the fresh ones." :
                                         "The scorer ended with exit " + std::to_string(rc) + ": " +
                                         (err.empty() ? out : err).substr(0, 300)));
      note_->SetForegroundColour(rc == 0 ? pal.up : pal.down);
      if(st_.Load()) Fill();
    });
  }

  ConfState st_;
  wxPanel *header_, *session_chart_, *calib_chart_;
  wxNotebook *book_;
  ScoreTable *today_sessions_, *today_trades_, *days_, *calib_, *patterns_;
  wxTextCtrl *plans_;
  wxButton *score_now_;
  wxStaticText *note_;
  wxStatusBar *status_;
  wxChoice *core_, *side_;
  std::vector<CoreInfo> cores_;
  CommandRunner runner_;
  wxTimer timer_;
};

class ConfApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    ConfFrame *f = new ConfFrame();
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

wxIMPLEMENT_APP_NO_MAIN(ConfApp);

int main(int argc, char **argv)
{
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_confidence [--data=DIR] [--core=NAME] [--side=long|short] [--osa-home=DIR] [--snapshot=FILE.png]\n"
                << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
                << "  --osa-home=DIR     osa_prod checkout whose scorer \"Score sessions now\" runs\n"
                << "  --snapshot=FILE    write the header and charts to a PNG file and exit\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.main_root = v;
    else if(a == "--core") options.core = v;
    else if(a == "--side") options.side = v;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--snapshot") options.snapshot = v;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  {
    CoreInfo c = FindCore(options.main_root, options.core);     // the core's own data root
    options.core = c.name; options.root = c.root; options.production = c.production;
  }
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
