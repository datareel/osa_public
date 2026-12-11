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

osa_validation: the SIP day trade validation in real time (personal,
2026-10-30: "day trade validation monitoring in real time"). Reads, read
only, every 5 seconds (only the files that changed):

  screeners/sip/validation/sip_validation_<day>.csv          each day's picks
      replayed on their bars (outcome, net, targets, the trader's result)
  screeners/sip/validation/sip_validation_<day>_trader.csv   the trader's
      round trips of that day
  screeners/sip/validation/sip_session_scores.json           today, live:
      each session's list replayed on its bars so far

Today is validated live from the session scores (hourly, or "Score today
now"); a day is validated in full at 16:35 and again at 05:32 the next
morning (osa_sip_validate.sh). The picks are the SIP model's, so the
validation is the same for every broker; the trader columns are the SIP
trader's own results (WeBull).

  osa_validation [--data=DIR] [--osa-home=DIR] [--day=YYYY-MM-DD] [--snapshot=FILE.png]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/notebook.h>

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
const char *ProgramDescription = "OSA monitor: SIP day trade validation";

static const char *PHASES[3] = { "pre", "regular", "post" };
static const char *PHASE_NAMES[3] = { "Pre-market", "Day", "After hours" };
static const wxColour MODEL_C(0x2a, 0x78, 0xd6), TRADER_C(0xe0, 0x8a, 0x1e);

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  bool production = true;
  std::string side = "long";   // long, or short (the short side's own validation files)
  std::string root = DefaultDataRoot();
  std::string osa_home = DefaultOsaHome();
  std::string day;          // empty: today (live)
  std::string snapshot;
};
static Options options;

// A key of a JSON object, or null (safe on null and non-objects: a core may have no files yet)
static json Get(const json &j, const char *k) { return j.is_object() && j.contains(k) ? j[k] : json(); }
static bool GetBool(const json &j, const char *k) { json v = Get(j, k); return v.is_boolean() && v.get<bool>(); }

static std::string Dir() { return options.root + "/screeners/sip/validation"; }

// One validated day: the picks and the trader's round trips
struct DayFiles {
  std::vector<CsvRow> picks, trader;
  time_t picks_mtime = 0, trader_mtime = 0;
  double model_net = 0, trader_net = 0;
  int taken = 0, wins = 0, trader_trades = 0, trader_wins = 0;
};

struct ValState {
  std::map<std::string, DayFiles> days;     // every validated day
  json scores;                              // the session scores (today, live)
  time_t scores_mtime = 0, loaded = 0;

  // Re-reads the files that changed; true when anything did
  bool Load() {
    bool changed = false;
    std::error_code ec;
    std::map<std::string, bool> seen;
    for(const auto &e : std::filesystem::directory_iterator(Dir(), ec)) {
      std::string n = e.path().filename().string();
      if(n.compare(0, 15, "sip_validation_") || n.size() < 29 || n.compare(n.size() - 4, 4, ".csv")) continue;
      std::string day = n.substr(15, 10), kind = n.substr(25, n.size() - 29);   // "", "_trader" or "_short"
      if(day.size() != 10 || day[4] != '-' || day[7] != '-') continue;
      bool trader = kind == "_trader";
      if(options.side == "short" ? kind != "_short" : (kind != "" && !trader)) continue;   // the side's own files
      seen[day] = true;
      DayFiles &d = days[day];
      time_t m = FileMtime(e.path().string());
      if(trader ? m == d.trader_mtime : m == d.picks_mtime) continue;
      (trader ? d.trader : d.picks) = ReadCsvFile(e.path().string());
      (trader ? d.trader_mtime : d.picks_mtime) = m;
      Sum(d);
      changed = true;
    }
    for(auto it = days.begin(); it != days.end();) {
      if(!seen.count(it->first)) { it = days.erase(it); changed = true; } else ++it;
    }
    time_t m = FileMtime(Dir() + "/sip_session_scores.json");
    if(m != scores_mtime) { scores = ReadJsonFile(Dir() + "/sip_session_scores.json"); scores_mtime = m; changed = true; }
    loaded = time(nullptr);
    return changed;
  }
  static void Sum(DayFiles &d) {
    d.model_net = d.trader_net = 0;
    d.taken = d.wins = d.trader_trades = d.trader_wins = 0;
    for(const CsvRow &r : d.picks) {
      d.model_net += CsvNum(r, "Net_Dollars");
      if(CsvStr(r, "Entered") == "True") {
        d.taken++;
        if(CsvStr(r, "Outcome").compare(0, 3, "Win") == 0) d.wins++;
      }
    }
    for(const CsvRow &r : d.trader) {
      d.trader_net += CsvNum(r, "Net");
      d.trader_trades++;
      if(CsvStr(r, "Result") == "Win") d.trader_wins++;
    }
  }
  json Today() const {
    std::string t = osamon::Today();
    if(options.side == "short") return json();     // the session scores are the long side's
    return scores.is_object() && scores.contains("days") && scores["days"].contains(t) ? scores["days"][t] : json();
  }
};

static wxColour OutcomeColour(const std::string &out)
{
  return out.compare(0, 3, "Win") == 0 ? pal.up : (out.compare(0, 4, "Loss") == 0 ? pal.down : pal.muted);
}
static std::string PctText(double v) { return std::isnan(v) ? "-" : Fmt("%+.1f%%", v * 100); }
static std::string CsvPct(const CsvRow &r, const char *k)
{
  return CsvStr(r, k).empty() ? "-" : PctText(CsvNum(r, k));
}

// ----------------------------------------------------------- //
// Header cards
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const ValState &st, const std::string &shown)
{
  int pad = 10, n = 4, w = std::max(200, (size.x - pad * (n + 1)) / n), x = pad, y = 8, h = HEADER_HEIGHT - 16;
  json today = st.Today(), comb = today.is_object() ? Get(today, "combined") : json();
  if(comb.is_object()) {
    double net = JNum(comb, "net_dollars");
    std::vector<std::string> lines;
    lines.push_back(Fmt("%.0f", JNum(comb, "taken")) + " taken of " + Fmt("%.0f", JNum(comb, "picks")) + ", " +
                    Fmt("%.0f", JNum(comb, "wins")) + " won");
    std::string sess;
    for(int i = 0; i < 3; i++) {
      json s = Get(today["sessions"], PHASES[i]);
      if(s.is_object() && JStr(s, "status") != "waiting") sess += std::string(sess.empty() ? "" : ", ") + PHASE_NAMES[i] + " " + JStr(s, "status");
    }
    lines.push_back(sess.empty() ? "no session scored yet" : sess);
    lines.push_back("scored " + JStr(today, "updated").substr(11));
    Card(dc, x, y, w, h, "Today, live (" + osamon::Today() + ")", Money(net, true), net >= 0 ? pal.up : pal.down, lines, pal.border);
  }
  else Card(dc, x, y, w, h, "Today, live", "not scored yet", pal.muted, { "the first session scores at :12 of the hour" }, pal.border);
  x += w + pad;
  auto it = st.days.find(shown);
  if(it == st.days.end() && !st.days.empty()) it = std::prev(st.days.end());
  if(it != st.days.end()) {
    const DayFiles &d = it->second;
    Card(dc, x, y, w, h, "Validated " + it->first, Money(d.model_net, true), d.model_net >= 0 ? pal.up : pal.down,
         { std::to_string(d.taken) + " taken of " + std::to_string(d.picks.size()) + " picks, " + std::to_string(d.wins) + " won",
           d.taken ? Fmt("win rate %.0f%%", 100.0 * d.wins / d.taken) : std::string("no trade taken"),
           "model: 1000 shares a pick" }, pal.border);
    x += w + pad;
    Card(dc, x, y, w, h, "SIP trader " + it->first, d.trader_trades ? Money(d.trader_net, true) : "no trades",
         d.trader_trades ? (d.trader_net >= 0 ? pal.up : pal.down) : pal.muted,
         { std::to_string(d.trader_trades) + " round trips, " + std::to_string(d.trader_wins) + " won",
           "its own sizes and exits (paper)" }, pal.border);
    x += w + pad;
  }
  else { x += 2 * (w + pad); }
  double model = 0, trader = 0;
  int taken = 0, wins = 0;
  for(const auto &kv : st.days) { model += kv.second.model_net; trader += kv.second.trader_net; taken += kv.second.taken; wins += kv.second.wins; }
  Card(dc, x, y, w, h, "All validated days (" + std::to_string(st.days.size()) + ")", Money(model, true), model >= 0 ? pal.up : pal.down,
       { std::to_string(taken) + " taken, " + std::to_string(wins) + " won" + (taken ? Fmt(" (%.0f%%)", 100.0 * wins / taken) : std::string()),
         "SIP trader " + Money(trader, true) }, pal.border);
}

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

class ValFrame : public wxFrame {
public:
  ValFrame() : wxFrame(nullptr, wxID_ANY, "OSA SIP day trade validation", wxDefaultPosition, wxSize(1500, 940)) {
    pal.Load();
    SetBackgroundColour(pal.bg);
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    st_.Load();
    shown_ = options.day;
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    auto header = [this](wxDC &dc, const wxSize &sz) { DrawHeader(dc, sz, st_, shown_); };
    header_ = new PaintPanel<decltype(header)>(root, HEADER_HEIGHT, header);
    top->Add(header_, 0, wxEXPAND);

    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    day_ = new wxChoice(root, wxID_ANY);
    bar->Add(new wxStaticText(root, wxID_ANY, "Day"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    bar->Add(day_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    core_ = CoreChoice(root, options.main_root, options.core, cores_);
    side_ = SideChoice(root, options.side);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(side_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    auto reopen = [this]() {
      const CoreInfo &c = cores_[core_->GetSelection()];
      options.core = c.name; options.root = c.root; options.production = c.production; options.side = SideOf(side_);
      st_ = ValState();
      st_.Load();
      Fill();
    };
    core_->Bind(wxEVT_CHOICE, [reopen](wxCommandEvent &) { reopen(); });
    side_->Bind(wxEVT_CHOICE, [reopen](wxCommandEvent &) { reopen(); });
    score_now_ = new wxButton(root, wxID_ANY, "Score today now");
    score_now_->SetToolTip("Runs osa_sip_session_scores.sh (what cron runs every hour at :12): today's lists replayed "
                           "on their bars so far, and the website upload");
    bar->Add(score_now_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    note_ = new wxStaticText(root, wxID_ANY, "Today is scored live by session; a day is validated in full at 16:35 and 05:32.");
    note_->SetForegroundColour(pal.muted);
    bar->Add(note_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);

    auto chart = [this](wxDC &dc, const wxSize &sz) { DrawNetChart(dc, wxRect(10, 4, sz.x - 20, sz.y - 8)); };
    chart_ = new PaintPanel<decltype(chart)>(root, 250, chart);
    top->Add(chart_, 0, wxEXPAND);

    book_ = new wxNotebook(root, wxID_ANY);
    picks_ = new ScoreTable(book_, {{"Session", 11}, {"Rank", -5}, {"Ticker", 8}, {"Score", -7}, {"Risk", 9}, {"Outcome", 15},
                                    {"Net %", -8}, {"Net $", -10}, {"Entry", -8}, {"Exit", 24}, {"Targets", -8},
                                    {"Max up", -8}, {"Max down", -9}, {"Trader", 20}, {"Trader $", -10}, {"Why", 70}});
    trader_ = new ScoreTable(book_, {{"Ticker", 8}, {"Session", 12}, {"Entry", 10}, {"Exit mode", 10}, {"Result", 8},
                                     {"Net $", -10}, {"Net %", -8}, {"Shares", -8}, {"Cost", -11}, {"Avg buy", -9},
                                     {"Avg sell", -9}, {"Exits", 16}});
    book_->AddPage(picks_, "Picks");
    book_->AddPage(trader_, "SIP trader round trips");
    top->Add(book_, 1, wxEXPAND | wxALL, 6);
    root->SetSizer(top);
    status_ = CreateStatusBar();

    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      int i = day_->GetSelection();
      shown_ = i <= 0 ? std::string() : day_->GetString(i).ToStdString();
      Fill();
    });
    score_now_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { ScoreNow(); });
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(st_.Load()) Fill(); else UpdateStatus(); header_->Refresh(); });
    Fill();
    timer_.Start(5000);
    OpenSize(this, wxSize(1500, 940));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1400, GetClientSize().GetWidth());
    wxBitmap bmp(w, HEADER_HEIGHT + 260);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg)); dc.DrawRectangle(0, 0, w, HEADER_HEIGHT + 260);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), st_, shown_);
      DrawNetChart(dc, wxRect(10, HEADER_HEIGHT + 4, w - 20, 250));
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  void DrawNetChart(wxDC &dc, const wxRect &r) {
    std::vector<std::string> labels;
    std::vector<BarSeries> series = { { "SIP picks (model, 1000 shares)", MODEL_C, {} }, { "SIP trader", TRADER_C, {} } };
    std::vector<std::string> days;
    for(const auto &kv : st_.days) days.push_back(kv.first);
    if(days.size() > 15) days.erase(days.begin(), days.end() - 15);
    for(const std::string &d : days) {
      const DayFiles &f = st_.days.at(d);
      labels.push_back(d.substr(5));
      series[0].values.push_back(f.model_net);
      series[1].values.push_back(f.trader_trades ? f.trader_net : NAN);
    }
    json comb = Get(st_.Today(), "combined");
    if(comb.is_object() && (days.empty() || days.back() != Today())) {
      labels.push_back("today");
      series[0].values.push_back(JNum(comb, "net_dollars"));
      series[1].values.push_back(NAN);
    }
    DrawBars(dc, r, "Net by day: the validated SIP picks against the SIP trader (today: live session scores)", labels, series, 0, "%.0f");
  }

  void Fill() {
    // the day list: today (live) first, then every validated day, newest first
    std::string keep = shown_;
    day_->Clear();
    day_->Append("Today (live)");
    for(auto it = st_.days.rbegin(); it != st_.days.rend(); ++it) day_->Append(it->first);
    int sel = keep.empty() ? 0 : day_->FindString(keep);
    day_->SetSelection(sel == wxNOT_FOUND ? 0 : sel);
    if(sel == wxNOT_FOUND) shown_.clear();

    std::vector<std::vector<std::string>> rows;
    std::vector<wxColour> colours;
    if(shown_.empty()) {          // today: each session's replayed list, live
      json day = st_.Today();
      for(int i = 0; i < 3; i++) {
        json s = day.contains("sessions") ? Get(day["sessions"], PHASES[i]) : json();
        if(!s.is_object() || !s.contains("trades")) continue;
        for(const json &t : s["trades"]) {
          std::string out = JStr(t, "Outcome");
          rows.push_back({ PHASE_NAMES[i] + std::string(JStr(s, "status") == "live" ? " (live)" : ""),
                           Fmt("%.0f", JNum(t, "Rank")), JStr(t, "Ticker"), "-", "-", out,
                           Get(t, "Net_Pct").is_number() ? PctText(Get(t, "Net_Pct").get<double>()) : "-",
                           Money(JNum(t, "Net_Dollars"), true), "-", "", Fmt("%.0f", JNum(t, "Targets_Hit")), "-", "-", "", "",
                           JStr(t, "Why") });
          colours.push_back(OutcomeColour(out));
        }
      }
      trader_->SetRows({}, {});
      book_->SetPageText(1, "SIP trader round trips (validated days)");
    }
    else {
      const DayFiles &d = st_.days[shown_];
      for(const CsvRow &r : d.picks) {
        std::string out = CsvStr(r, "Outcome");
        std::string trader = CsvStr(r, "Trader_Result");
        rows.push_back({ CsvStr(r, "Trader_Session"), CsvStr(r, "DT_Rank"),   // the session the trader took it in
                         CsvStr(r, "Ticker"), CsvStr(r, "Day_Trade_Score"), CsvStr(r, "Collapse_Risk"), out,
                         CsvPct(r, "Net_Pct"), Money(CsvNum(r, "Net_Dollars"), true), CsvStr(r, "Average_Entry"),
                         CsvStr(r, "Exit_Reason"), CsvStr(r, "Targets_Hit"), CsvPct(r, "Max_Up_Pct"), CsvPct(r, "Max_Down_Pct"),
                         trader, CsvStr(r, "Trader_Net").empty() ? "-" : Money(CsvNum(r, "Trader_Net"), true), CsvStr(r, "Why") });
        colours.push_back(OutcomeColour(out));
      }
      std::vector<std::vector<std::string>> trows;
      std::vector<wxColour> tcol;
      for(const CsvRow &r : d.trader) {
        trows.push_back({ CsvStr(r, "Ticker"), CsvStr(r, "Session"), CsvStr(r, "Entry"), CsvStr(r, "Exit_Mode"),
                          CsvStr(r, "Result"), Money(CsvNum(r, "Net"), true), CsvPct(r, "Net_Pct"), CsvStr(r, "Shares"),
                          Money(CsvNum(r, "Cost")), CsvStr(r, "Avg_Buy"), CsvStr(r, "Avg_Sell"), CsvStr(r, "Exits") });
        tcol.push_back(CsvStr(r, "Result") == "Win" ? pal.up : (CsvStr(r, "Result") == "Loss" ? pal.down : pal.text));
      }
      trader_->SetRows(trows, tcol);
      book_->SetPageText(1, "SIP trader round trips (" + std::to_string(d.trader.size()) + ")");
    }
    picks_->SetRows(rows, colours);
    book_->SetPageText(0, "Picks (" + std::to_string(rows.size()) + ")");
    header_->Refresh();
    chart_->Refresh();
    UpdateStatus();
  }

  void UpdateStatus() {
    char buf[32];
    struct tm lt;
    localtime_r(&st_.loaded, &lt);
    strftime(buf, sizeof(buf), "%H:%M:%S", &lt);
    status_->SetStatusText(wxString::FromUTF8(Dir() + "   checked " + buf + " (every 5 s, read only)   " +
                                              std::to_string(st_.days.size()) + " validated days" +
                                              (runner_.Busy() ? "   scoring today ..." : "")));
  }

  void ScoreNow() {
    std::string script = options.osa_home + "/automate/osa_sip_session_scores.sh";
    if(!std::filesystem::exists(script)) {
      Tell(this, "Score today now", wxString::FromUTF8("The scorer is not there:\n" + script), MsgKind::error);
      return;
    }
    score_now_->Disable();
    note_->SetLabel("Scoring today's sessions (osa_sip_session_scores.sh): about a minute ...");
    UpdateStatus();
    std::vector<std::string> argv = { script };
    if(!options.production) argv.insert(argv.end(), { "--core", options.core });   // the dev core's own scores
    runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) {
      score_now_->Enable();
      note_->SetLabel(wxString::FromUTF8(rc == 0 ? "Scored: today's picks below are the fresh ones." :
                                         "The scorer ended with exit " + std::to_string(rc) + ": " +
                                         (err.empty() ? out : err).substr(0, 300)));
      note_->SetForegroundColour(rc == 0 ? pal.up : pal.down);
      if(st_.Load()) Fill();
    });
  }

  ValState st_;
  std::string shown_;       // the day shown ("" = today, live)
  wxPanel *header_, *chart_;
  wxChoice *day_;
  wxNotebook *book_;
  ScoreTable *picks_, *trader_;
  wxButton *score_now_;
  wxStaticText *note_;
  wxStatusBar *status_;
  wxChoice *core_, *side_;
  std::vector<CoreInfo> cores_;
  CommandRunner runner_;
  wxTimer timer_;
};

class ValApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    ValFrame *f = new ValFrame();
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

wxIMPLEMENT_APP_NO_MAIN(ValApp);

int main(int argc, char **argv)
{
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_validation [--data=DIR] [--core=NAME] [--side=long|short] [--osa-home=DIR] [--day=YYYY-MM-DD] [--snapshot=FILE.png]\n"
                << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
                << "  --osa-home=DIR     osa_prod checkout whose scorer \"Score today now\" runs\n"
                << "  --day=YYYY-MM-DD   a validated day to open on (default: today, live)\n"
                << "  --snapshot=FILE    write the header and chart to a PNG file and exit\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") options.main_root = v;
    else if(a == "--core") options.core = v;
    else if(a == "--side") options.side = v;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--day") options.day = v;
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
