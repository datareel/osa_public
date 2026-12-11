// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/01/2026
// Date Last Modified: 11/01/2026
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

osa_learn: the news learning database, read only (personal, 2026-11-01: "a
new learning database that studies trends based on what happened and
what we missed", "a news analysis database that keeps key words and
phrases that trigger ups and downs"). Shows, for the days asked:

  Runners     each day's runners and dumps: when they moved, how far,
              and whether the news stack caught them (and how early)
  Misses      the runners the stack missed and why (no news, wrong
              rating, late, not the subject, gate block)
  Catalysts   the news by rating rule: how many ran, the mean move
  Phrases     the key words and phrases that come before ups and downs
              (phrases/ranked.json: top_up / top_down)
  Sources     the bars sources of the instant checks (Alpaca SIP, Yahoo,
              the Yahoo shadow): catch rate, false alarms, lag

The records come from the learning database, read directly (a DataReel
OODB: the published copy in $OSA_DATA/db/news_learn_ingest, else the working one
in $OSAvar/osa_learn: osa_ingest/osa_learn_db.h, read only, the
commit block's seqlock and version); without the database (or another
version, or the writer busy) the learn job's JSONL
(<learn>/runners/<day>.jsonl) is read, and the window says which. Re-read every minute when the learn files change.

  osa_learn [--data=DIR] [--learn=DIR] [--var=DIR] [--db=DIR] [--days=N] [--day=YYYY-MM-DD]
            [--snapshot=FILE.png] [--dump]
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/notebook.h>

#include <math.h>
#include <stdio.h>
#include <time.h>

#include <algorithm>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "osa_learn_db.h"
#include "score_widgets.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.10";
const char *ProgramDescription = "OSA monitor: news learning database";

struct Options {
  std::string data = DefaultDataRoot();
  std::string learn;        // the learn job's output (default $OSA_LEARN_OUT or <data>/learn)
  std::string var;          // the database's var root (default $OSAvar or <data>/var)
  std::string db;           // the published databases (default $OSAdb or <data>/db): db/news_learn first
  int days = 30;            // the days read (back from the newest)
  std::string day;          // the day shown first (default: the newest)
  std::string snapshot;
  bool dump = false;
  std::string bin_dir;      // this program's folder (osa_learn_ingest is next to it)
};
static Options options;

// The learning database read: db/news_learn_ingest (published), else an old db/news_learn copy, else var/osa_learn
static std::string LearnDir() { return osadb::learn::LearnReadDir(options.db, options.var); }

static std::string Env(const char *k) { const char *v = getenv(k); return v ? v : ""; }

static std::string S(const json &r, const char *k) { return JStr(r, k); }
static bool Has(const json &r, const char *k) { return r.is_object() && r.contains(k) && !r[k].is_null(); }
static std::string Pct(const json &r, const char *k) { return Has(r, k) ? Fmt("%+.1f%%", JNum(r, k)) : "-"; }
static std::string Num1(const json &r, const char *k) { return Has(r, k) ? Fmt("%.1f", JNum(r, k)) : "-"; }

static std::string DaysBack(const std::string &day, int n)
{
  struct tm t = {};
  if(sscanf(day.c_str(), "%d-%d-%d", &t.tm_year, &t.tm_mon, &t.tm_mday) != 3) return day;
  t.tm_year -= 1900; t.tm_mon -= 1; t.tm_mday -= n; t.tm_hour = 12;
  mktime(&t);
  char buf[16];
  strftime(buf, sizeof(buf), "%Y-%m-%d", &t);
  return buf;
}

// ----------------------------------------------------------- //
// The records
// ----------------------------------------------------------- //

struct LearnState {
  std::vector<std::string> days;                 // the days with records, oldest first
  std::map<std::string, std::vector<json>> by_day;
  json ranked;                                   // phrases/ranked.json
  std::string source;                            // "database" or "JSONL (...)"
  std::string newest;
  time_t stamp = 0, loaded = 0;

  // The newest change of the learn files (the runners folder, ranked.json, the database's commit block)
  time_t Stamp() const {
    time_t m = std::max(FileMtime(options.learn + "/runners"), FileMtime(options.learn + "/phrases/ranked.json"));
    return std::max(m, FileMtime(LearnDir() + "/commit.bin"));
  }

  // The newest day of the learn JSONL (the query range ends there)
  std::string NewestDay() const {
    std::string best;
    std::error_code ec;
    for(const auto &e : std::filesystem::directory_iterator(options.learn + "/runners", ec)) {
      std::string n = e.path().filename().string();
      if(n.size() == 16 && n.compare(10, 6, ".jsonl") == 0) best = std::max(best, n.substr(0, 10));
    }
    return best;
  }

  // The learning database, read directly (osa_learn_db.h: learn.gxd, by_day.btx, the commit block's seqlock and
  // version); false with the reason when it can't answer (no database, another version, the writer busy)
  bool FromDatabase(const std::string &from, const std::string &to, std::vector<json> &out, std::string &why) {
    osadb::learn::Reader reader;
    osadb::learn::Query q;
    q.from = from; q.to = to;
    std::vector<std::string> lines;
    if(reader.Run(LearnDir(), q, lines, &why) != 0) return false;
    for(const std::string &line : lines) {
      json r = json::parse(line, nullptr, false);
      if(r.is_object()) out.push_back(std::move(r));
    }
    return true;
  }

  // The learn job's JSONL, the first record of each day and key (as the database keeps it)
  void FromJsonl(const std::string &from, const std::string &to, std::vector<json> &out) {
    std::set<std::string> seen;
    std::vector<std::string> files;
    std::error_code ec;
    for(const auto &e : std::filesystem::directory_iterator(options.learn + "/runners", ec)) {
      std::string n = e.path().filename().string();
      if(n.size() == 16 && n.substr(0, 10) >= from && n.substr(0, 10) <= to) files.push_back(e.path().string());
    }
    std::sort(files.begin(), files.end());
    for(const std::string &f : files) {
      std::ifstream in(f);
      std::string line;
      while(std::getline(in, line)) {
        json r = json::parse(line, nullptr, false);
        if(!r.is_object()) continue;
        std::string key = S(r, "key");
        if(!seen.insert(key.empty() ? line : S(r, "day") + "|" + key).second) continue;   // a key is unique in its day
        out.push_back(r);
      }
    }
  }

  // Re-reads when the learn files changed; true when it did
  bool Load(bool force = false) {
    time_t s = Stamp();
    loaded = time(nullptr);
    if(!force && s == stamp) return false;
    stamp = s;
    newest = NewestDay();
    std::string to = newest.empty() ? Today() : newest, from = DaysBack(to, options.days - 1);
    std::vector<json> recs;
    std::string why;
    if(FromDatabase(from, to, recs, why)) source = "database " + LearnDir();
    else { recs.clear(); FromJsonl(from, to, recs); source = "JSONL " + options.learn + "/runners (" + why + ")"; }
    by_day.clear();
    for(json &r : recs) by_day[S(r, "day")].push_back(std::move(r));
    days.clear();
    for(const auto &kv : by_day) if(!kv.first.empty()) days.push_back(kv.first);
    ranked = ReadJsonFile(options.learn + "/phrases/ranked.json");
    return true;
  }

  // The records of a day ("" = every day), of the given types
  std::vector<const json *> Of(const std::string &day, std::initializer_list<const char *> types) const {
    std::vector<const json *> out;
    for(const auto &kv : by_day) {
      if(!day.empty() && kv.first != day) continue;
      for(const json &r : kv.second) {
        std::string t = S(r, "type");
        for(const char *w : types) if(t == w) { out.push_back(&r); break; }
      }
    }
    return out;
  }
};

// ----------------------------------------------------------- //
// The tables (also --dump)
// ----------------------------------------------------------- //

using Rows = std::vector<std::vector<std::string>>;

static void RunnerRows(const LearnState &st, const std::string &day, Rows &rows, std::vector<wxColour> &colours)
{
  for(const json *p : st.Of(day, { "runner", "dump" })) {
    const json &r = *p;
    bool runner = S(r, "type") == "runner", caught = Has(r, "caught") && r["caught"].is_boolean() && r["caught"].get<bool>();
    std::string by = S(r, "caught_by");
    rows.push_back({ S(r, "day"), S(r, "symbol"), S(r, "session"), S(r, "label"), Pct(r, "peak_pct"), Pct(r, "extreme_pct"),
                     S(r, "first5_et"), S(r, "first10_et"), S(r, "peak_et"),
                     runner ? (caught ? "yes" + (by.empty() ? "" : " (" + by + ")") : "no") : "-",
                     Num1(r, "lead_min"), S(r, "m15_news_rating"), S(r, "ledger_status"), Money(JNum(r, "dollars")),
                     S(r, "price_bucket") });
    colours.push_back(!runner ? pal.down : caught ? pal.up : pal.text);
  }
}

static void MissRows(const LearnState &st, const std::string &day, Rows &rows, std::vector<wxColour> &colours)
{
  for(const json *p : st.Of(day, { "miss", "false_alarm" })) {
    const json &r = *p;
    bool miss = S(r, "type") == "miss";
    rows.push_back({ S(r, "day"), S(r, "symbol"), S(r, "session"), miss ? "missed runner" : "false alarm",
                     miss ? S(r, "reason") : S(r, "rating") + " / " + S(r, "rule"), miss ? S(r, "stage") : S(r, "source"),
                     Pct(r, miss ? "peak_pct" : "max_up_close"), miss ? S(r, "detail") : S(r, "title"),
                     S(r, "price_bucket") });
    colours.push_back(miss ? pal.down : pal.warn);
  }
}

struct Tally { int n = 0, ran = 0; double move = 0; int moves = 0; std::set<std::string> symbols; };

static void CatalystRows(const LearnState &st, const std::string &day, Rows &rows, std::vector<wxColour> &colours)
{
  std::map<std::string, Tally> by;
  for(const json *p : st.Of(day, { "news" })) {
    const json &r = *p;
    Tally &t = by[S(r, "rating") + "|" + S(r, "rule")];
    t.n++;
    t.ran += JNum(r, "runner") > 0;
    if(Has(r, "path_up_60")) { t.move += JNum(r, "path_up_60"); t.moves++; }
    t.symbols.insert(S(r, "symbol"));
  }
  std::vector<std::pair<std::string, Tally>> v(by.begin(), by.end());
  std::sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.second.n > b.second.n; });
  for(const auto &kv : v) {
    size_t bar = kv.first.find('|');
    const Tally &t = kv.second;
    rows.push_back({ kv.first.substr(0, bar), kv.first.substr(bar + 1), std::to_string(t.n), std::to_string(t.symbols.size()),
                     std::to_string(t.ran), Fmt("%.1f%%", 100.0 * t.ran / std::max(1, t.n)),
                     t.moves ? Fmt("%+.1f%%", t.move / t.moves) : "-" });
    colours.push_back(t.ran * 5 >= t.n && t.n >= 5 ? pal.up : pal.text);
  }
}

static void PhraseRows(const LearnState &st, Rows &rows, std::vector<wxColour> &colours)
{
  for(const char *side : { "top_up", "top_down" }) {
    json list = st.ranked.is_object() && st.ranked.contains(side) ? st.ranked[side] : json();
    if(!list.is_array()) continue;
    bool up = std::string(side) == "top_up";
    for(const json &r : list) {
      std::string rules;
      if(Has(r, "rules") && r["rules"].is_array())
        for(const json &x : r["rules"]) if(x.is_array() && !x.empty() && x[0].is_string())
          rules += (rules.empty() ? "" : ", ") + x[0].get<std::string>();
      rows.push_back({ up ? "up" : "down", S(r, "phrase"), Fmt("%.0f", JNum(r, "n")), Fmt("%.0f", JNum(r, "symbols")),
                       Fmt("%.0f", JNum(r, up ? "up" : "down")), Fmt("%.3f", JNum(r, up ? "p_up" : "p_down")),
                       Fmt("%.2f", JNum(r, up ? "lift_up" : "lift_down")), Pct(r, "mean_move"), Num1(r, "mean_lead5_min"),
                       Has(r, "rating_agrees") ? Fmt("%.0f%%", 100 * JNum(r, "rating_agrees")) : "-", rules });
      colours.push_back(up ? pal.up : pal.down);
    }
  }
}

static double Median(std::vector<double> v)
{
  if(v.empty()) return NAN;
  std::sort(v.begin(), v.end());
  return v.size() % 2 ? v[v.size() / 2] : (v[v.size() / 2 - 1] + v[v.size() / 2]) / 2;
}

// The instant checks by bars source (trends.source_tables): checks, ran within 2 h, flagged by the 5 minute volume
// (>= 5x), caught, catch rate, false alarms, median lag
static void SourceRows(const LearnState &st, const std::string &day, Rows &rows, std::vector<wxColour> &colours)
{
  struct Side { int checks = 0, ran = 0, flagged = 0, caught = 0, provisional = 0; std::vector<double> lags; };
  std::map<std::string, Side> by;
  auto add = [](Side &s, const json &c, const json &va, const json &lag) {
    bool ran = Has(c, "ran") && c["ran"].is_boolean() && c["ran"].get<bool>();
    bool flagged = va.is_number() && va.get<double>() >= 5.0;
    s.checks++; s.ran += ran; s.flagged += flagged; s.caught += flagged && ran;
    s.provisional += Has(c, "provisional") && c["provisional"].is_boolean() && c["provisional"].get<bool>();
    if(lag.is_number()) s.lags.push_back(lag.get<double>());
  };
  for(const json *p : st.Of(day, { "check" })) {
    const json &c = *p;
    add(by["primary: " + S(c, "source")], c, Has(c, "va5") ? c["va5"] : json(), Has(c, "lag_sec") ? c["lag_sec"] : json());
    if(Has(c, "shadow_va5") || Has(c, "shadow_lag_sec"))
      add(by["shadow: yahoo"], c, Has(c, "shadow_va5") ? c["shadow_va5"] : json(),
          Has(c, "shadow_lag_sec") ? c["shadow_lag_sec"] : json());
  }
  for(const auto &kv : by) {
    const Side &s = kv.second;
    double lag = Median(s.lags);
    rows.push_back({ kv.first, std::to_string(s.checks), std::to_string(s.provisional), std::to_string(s.ran),
                     std::to_string(s.flagged), std::to_string(s.caught),
                     s.ran ? Fmt("%.0f%%", 100.0 * s.caught / s.ran) : "-", std::to_string(s.flagged - s.caught),
                     isnan(lag) ? "-" : Fmt("%.0f s", lag) });
    colours.push_back(pal.text);
  }
  // the news by publisher: how much of it came before a runner
  std::map<std::string, Tally> pub;
  for(const json *p : st.Of(day, { "news" })) {
    Tally &t = pub[S(*p, "source") + " / " + S(*p, "publisher")];
    t.n++; t.ran += JNum(*p, "runner") > 0;
  }
  std::vector<std::pair<std::string, Tally>> v(pub.begin(), pub.end());
  std::sort(v.begin(), v.end(), [](const auto &a, const auto &b) { return a.second.n > b.second.n; });
  for(const auto &kv : v) {
    rows.push_back({ "news: " + kv.first, std::to_string(kv.second.n), "", std::to_string(kv.second.ran), "", "",
                     Fmt("%.0f%%", 100.0 * kv.second.ran / std::max(1, kv.second.n)), "", "" });
    colours.push_back(pal.muted);
  }
}

static const std::vector<std::pair<std::string, int>> RUNNER_COLS = {
  {"Day", 11}, {"Ticker", 8}, {"Session", 8}, {"Label", 15}, {"Peak", -8}, {"Extreme", -8}, {"+5%", 6}, {"+10%", 6},
  {"Peak at", 7}, {"Caught", 18}, {"Lead min", -8}, {"News 15 min", 11}, {"Trader", 9}, {"Dollars", -13}, {"Price", 7} };
static const std::vector<std::pair<std::string, int>> MISS_COLS = {
  {"Day", 11}, {"Ticker", 8}, {"Session", 8}, {"Kind", 13}, {"Reason", 22}, {"Stage", 10}, {"Move", -8}, {"Detail", 60},
  {"Price", 7} };
static const std::vector<std::pair<std::string, int>> CATALYST_COLS = {
  {"Rating", 11}, {"Rule", 32}, {"News", -7}, {"Tickers", -8}, {"Ran", -6}, {"Ran %", -7}, {"Mean up 60 min", -14} };
static const std::vector<std::pair<std::string, int>> PHRASE_COLS = {
  {"Side", 6}, {"Phrase", 36}, {"N", -6}, {"Tickers", -8}, {"Hits", -6}, {"P", -7}, {"Lift", -6}, {"Mean move", -10},
  {"Lead 5% min", -11}, {"Rating agrees", -13}, {"Rules", 40} };
static const std::vector<std::pair<std::string, int>> SOURCE_COLS = {
  {"Source", 40}, {"Checks", -8}, {"Provisional", -11}, {"Ran", -6}, {"Flagged 5x", -10}, {"Caught", -8},
  {"Catch rate", -10}, {"False alarms", -12}, {"Median lag", -10} };

static void DumpTable(const char *name, const std::vector<std::pair<std::string, int>> &cols, const Rows &rows)
{
  printf("== %s (%zu)\n", name, rows.size());
  for(size_t i = 0; i < cols.size(); i++) printf("%s%s", i ? "\t" : "", cols[i].first.c_str());
  printf("\n");
  for(const auto &r : rows) {
    for(size_t i = 0; i < r.size(); i++) printf("%s%s", i ? "\t" : "", r[i].c_str());
    printf("\n");
  }
}

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

const int HEADER_HEIGHT = 124;

static void DrawHeader(wxDC &dc, const wxSize &size, const LearnState &st, const std::string &day)
{
  int pad = 10, n = 4, w = std::max(200, (size.x - pad * (n + 1)) / n), x = pad, y = 8, h = HEADER_HEIGHT - 16;
  auto runners = st.Of(day, { "runner" }), misses = st.Of(day, { "miss" });
  int caught = 0;
  std::vector<double> leads;
  for(const json *r : runners) {
    if(Has(*r, "caught") && (*r)["caught"].is_boolean() && (*r)["caught"].get<bool>()) caught++;
    if(Has(*r, "lead_min")) leads.push_back(JNum(*r, "lead_min"));
  }
  std::map<std::string, int> reasons;
  for(const json *m : misses) reasons[S(*m, "reason")]++;
  std::vector<std::pair<int, std::string>> top;
  for(const auto &kv : reasons) top.push_back({ -kv.second, kv.first });
  std::sort(top.begin(), top.end());
  double lead = Median(leads);
  std::string when = day.empty() ? std::to_string(st.days.size()) + " days" : day;

  Card(dc, x, y, w, h, "Runners (" + when + ")", std::to_string(runners.size()), pal.text,
       { std::to_string(st.Of(day, { "dump" }).size()) + " dumps", std::to_string(st.Of(day, { "surge" }).size()) + " volume surges",
         std::to_string(st.Of(day, { "news" }).size()) + " news items measured" }, pal.border);
  x += w + pad;
  Card(dc, x, y, w, h, "Caught by the news stack", runners.empty() ? "-" : Fmt("%.0f%%", 100.0 * caught / runners.size()),
       caught * 2 >= (int)runners.size() ? pal.up : pal.down,
       { std::to_string(caught) + " of " + std::to_string(runners.size()) + " runners",
         isnan(lead) ? "no lead time yet" : "median lead " + Fmt("%.0f min", lead) + " before the +5%" }, pal.border);
  x += w + pad;
  std::vector<std::string> lines;
  for(size_t i = 0; i < top.size() && i < 3; i++) lines.push_back(top[i].second + " " + std::to_string(-top[i].first));
  Card(dc, x, y, w, h, "Missed", std::to_string(misses.size()), misses.empty() ? pal.up : pal.down,
       lines.empty() ? std::vector<std::string>{ "nothing missed" } : lines, pal.border);
  x += w + pad;
  Card(dc, x, y, w, h, "False alarms", std::to_string(st.Of(day, { "false_alarm" }).size()), pal.warn,
       { std::to_string(st.Of(day, { "check" }).size()) + " instant checks",
         st.source.compare(0, 8, "database") == 0 ? "from the learning database" : "from the JSONL (no database)" }, pal.border);
}

class LearnFrame : public wxFrame {
public:
  LearnFrame() : wxFrame(nullptr, wxID_ANY, "OSA news learning", wxDefaultPosition, wxSize(1500, 940)) {
    pal.Load();
    SetBackgroundColour(pal.bg);
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    st_.Load(true);
    shown_ = options.day.empty() ? (st_.days.empty() ? "" : st_.days.back()) : options.day;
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
    note_ = new wxStaticText(root, wxID_ANY, "Read only. The learn job writes the records after each session; "
                                             "phrases are ranked over every day learned.");
    note_->SetForegroundColour(pal.muted);
    bar->Add(note_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    top->Add(bar, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);

    book_ = new wxNotebook(root, wxID_ANY);
    runners_ = new ScoreTable(book_, RUNNER_COLS);
    misses_ = new ScoreTable(book_, MISS_COLS);
    catalysts_ = new ScoreTable(book_, CATALYST_COLS);
    phrases_ = new ScoreTable(book_, PHRASE_COLS);
    sources_ = new ScoreTable(book_, SOURCE_COLS);
    book_->AddPage(runners_, "Runners");
    book_->AddPage(misses_, "Misses");
    book_->AddPage(catalysts_, "Catalysts");
    book_->AddPage(phrases_, "Phrases");
    book_->AddPage(sources_, "Sources");
    top->Add(book_, 1, wxEXPAND | wxALL, 6);
    root->SetSizer(top);
    status_ = CreateStatusBar();

    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {
      int i = day_->GetSelection();
      shown_ = i <= 0 ? std::string() : day_->GetString(i).ToStdString();
      Fill();
    });
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(st_.Load()) Fill(); else UpdateStatus(); });
    Fill();
    timer_.Start(60000);
    OpenSize(this, wxSize(1500, 940));
  }

  bool Snapshot(const std::string &path) {
    int w = std::max(1400, GetClientSize().GetWidth());
    wxBitmap bmp(w, HEADER_HEIGHT);
    {
      wxMemoryDC mdc(bmp);
      wxGCDC dc(mdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg)); dc.DrawRectangle(0, 0, w, HEADER_HEIGHT);
      DrawHeader(dc, wxSize(w, HEADER_HEIGHT), st_, shown_);
    }
    return bmp.ConvertToImage().SaveFile(wxString::FromUTF8(path), wxBITMAP_TYPE_PNG);
  }

private:
  void Fill() {
    std::string keep = shown_;
    day_->Clear();
    day_->Append(wxString::FromUTF8("Every day (" + std::to_string(st_.days.size()) + ")"));
    for(auto it = st_.days.rbegin(); it != st_.days.rend(); ++it) day_->Append(*it);
    int sel = keep.empty() ? 0 : day_->FindString(keep);
    day_->SetSelection(sel == wxNOT_FOUND ? 0 : sel);
    if(sel == wxNOT_FOUND) shown_.clear();
    auto put = [this](int page, ScoreTable *t, const char *name, auto fill) {
      Rows rows;
      std::vector<wxColour> colours;
      fill(rows, colours);
      t->SetRows(rows, colours);
      book_->SetPageText(page, wxString::FromUTF8(std::string(name) + " (" + std::to_string(rows.size()) + ")"));
    };
    put(0, runners_, "Runners", [this](Rows &r, std::vector<wxColour> &c) { RunnerRows(st_, shown_, r, c); });
    put(1, misses_, "Misses", [this](Rows &r, std::vector<wxColour> &c) { MissRows(st_, shown_, r, c); });
    put(2, catalysts_, "Catalysts", [this](Rows &r, std::vector<wxColour> &c) { CatalystRows(st_, shown_, r, c); });
    put(3, phrases_, "Phrases", [this](Rows &r, std::vector<wxColour> &c) { PhraseRows(st_, r, c); });
    put(4, sources_, "Sources", [this](Rows &r, std::vector<wxColour> &c) { SourceRows(st_, shown_, r, c); });
    header_->Refresh();
    UpdateStatus();
  }

  void UpdateStatus() {
    char buf[32];
    struct tm lt;
    localtime_r(&st_.loaded, &lt);
    strftime(buf, sizeof(buf), "%H:%M:%S", &lt);
    status_->SetStatusText(wxString::FromUTF8(st_.source + "   checked " + buf + " (every minute, read only)   " +
                                              std::to_string(st_.days.size()) + " days"));
  }

  LearnState st_;
  std::string shown_;       // the day shown ("" = every day read)
  wxPanel *header_;
  wxChoice *day_;
  wxNotebook *book_;
  ScoreTable *runners_, *misses_, *catalysts_, *phrases_, *sources_;
  wxStaticText *note_;
  wxStatusBar *status_;
  wxTimer timer_;
};

// --dump: the tables as text (no window, no display needed)
static int Dump()
{
  LearnState st;
  st.Load(true);
  std::string day = options.day;
  printf("osa_learn: %s, %zu days (%s .. %s), shown: %s\n", st.source.c_str(), st.days.size(),
         st.days.empty() ? "-" : st.days.front().c_str(), st.days.empty() ? "-" : st.days.back().c_str(),
         day.empty() ? "every day" : day.c_str());
  Rows rows;
  std::vector<wxColour> c;
  RunnerRows(st, day, rows, c); DumpTable("Runners", RUNNER_COLS, rows); rows.clear();
  MissRows(st, day, rows, c); DumpTable("Misses", MISS_COLS, rows); rows.clear();
  CatalystRows(st, day, rows, c); DumpTable("Catalysts", CATALYST_COLS, rows); rows.clear();
  PhraseRows(st, rows, c); DumpTable("Phrases", PHRASE_COLS, rows); rows.clear();
  SourceRows(st, day, rows, c); DumpTable("Sources", SOURCE_COLS, rows);
  return 0;
}

class LearnApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    LearnFrame *f = new LearnFrame();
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

wxIMPLEMENT_APP_NO_MAIN(LearnApp);

int main(int argc, char **argv)
{
  std::string data_arg;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_learn [--data=DIR] [--learn=DIR] [--var=DIR] [--db=DIR] [--days=N] [--day=YYYY-MM-DD] [--snapshot=FILE.png] [--dump]\n"
                << "  --data=DIR         OSA data root (default $OSA_DATA or ~/osa_data)\n"
                << "  --learn=DIR        the learn job's output (default $OSA_LEARN_OUT or <data>/learn)\n"
                << "  --var=DIR          the learning database's var root (default $OSAvar or <data>/var)\n"
                << "  --db=DIR           the published databases (default <--var>/../db, <--data>/db, $OSAdb or <data>/db): DIR/news_learn first\n"
                << "  --days=N           days read, back from the newest (default 30)\n"
                << "  --day=YYYY-MM-DD   the day shown first (default the newest)\n"
                << "  --snapshot=FILE    write the header to a PNG file and exit\n"
                << "  --dump             print the tables as text and exit (no window)\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--data") { options.data = v; data_arg = v; }
    else if(a == "--learn") options.learn = v;
    else if(a == "--var") options.var = v;
    else if(a == "--db") options.db = v;
    else if(a == "--days") options.days = std::max(1, atoi(v.c_str()));
    else if(a == "--day") options.day = v;
    else if(a == "--snapshot") options.snapshot = v;
    else if(a == "--dump") options.dump = true;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  if(options.learn.empty()) options.learn = Env("OSA_LEARN_OUT").empty() ? options.data + "/learn" : Env("OSA_LEARN_OUT");
  std::string var_arg = options.var;
  if(options.var.empty()) options.var = Env("OSAvar").empty() ? options.data + "/var" : Env("OSAvar");
  if(options.db.empty()) options.db = osadb::DbRootFor("", var_arg, data_arg, options.data);
  std::error_code ec;
  std::filesystem::path self = std::filesystem::read_symlink("/proc/self/exe", ec);
  options.bin_dir = (ec ? std::filesystem::absolute(argv[0], ec) : self).parent_path().string();
  if(options.dump) return Dump();
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
