// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/23/2026
// Date Last Modified: 11/23/2026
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

osa_journal_app: the OSA Journal window in C++ for osa_prod (the twin of osa_public's Tk window,
python/osa_sip/osa_sip/journal_app.py; personal 11/23/2026: every window in PROD and DEV). The trading journal of
one model (core): every fill by date and time with its round trip, plan, entry type, technicals, patterns,
toxicity and news, the day and to-date results by account and entry type, a loss review per losing trade,
notes, and the Word / Claude exports. Read only on the trading data: the data come from cpp/bin/osa_journal
view (journal_view.h); a note goes through osa_journal note (journal/notes/<day>.json).

  osa_journal_app [--core NAME|public|all] [--day YYYY-MM-DD] [--data DIR] [--dump] [--snapshot FILE.png]

It opens by model like the cockpit (a picker; --core skips it). Refreshes every 60 s while a session is open
(04:00-20:00 ET, weekdays).
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/spinctrl.h>
#include <wx/splitter.h>

#include <dlfcn.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <ctime>
#include <functional>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "command_runner.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using json = nlohmann::ordered_json;
using osamon::CommandRunner;
using osamon::SetOsaIcons;
using osamon::Ask;

const char *VersionString = "1.0";
const char *ProgramDescription = "OSA Journal (C++)";

struct Options {
  std::string core, day, data, snapshot;
  bool dump = false;
};
static Options options;

// (id, heading, width, right aligned, shown by default) - journal_app.COLUMNS
struct Col { const char *id, *head; int width; bool right, shown; };
static const std::vector<Col> COLUMNS = {
  { "day", "Date", 86, false, true }, { "clock", "Time ET", 68, false, true }, { "account", "Account / core", 130, false, true },
  { "ticker", "Ticker", 62, false, true }, { "side", "Side", 70, false, true }, { "qty", "Shares", 74, true, true },
  { "price", "Fill", 74, true, true }, { "value", "$ value", 92, true, true }, { "entry_type", "Entry type", 120, false, true },
  { "leg", "Order", 90, false, true }, { "plan", "Plan buy / stop / T1 / T2", 190, false, true },
  { "exit_reason", "Exit reason", 150, false, true }, { "net", "Trip P&L", 92, true, true }, { "net_pct", "Trip %", 70, true, true },
  { "r_multiple", "R", 50, true, true }, { "hold_min", "Held min", 66, true, true }, { "vwap", "VWAP", 66, true, false },
  { "ema9", "EMA9", 66, true, false }, { "ema20", "EMA20", 66, true, false }, { "sma50", "SMA50", 66, true, false },
  { "macd_hist", "MACD hist", 76, true, false }, { "macd_slope", "MACD slope", 76, true, false }, { "rsi", "RSI", 50, true, false },
  { "from_hod", "% from HOD", 80, true, false }, { "rel_vol", "Rel vol", 60, true, false }, { "patterns", "Patterns", 220, false, true },
  { "toxicity", "Tox", 44, true, true }, { "news", "News", 120, false, true }, { "book", "Level 2 book", 360, false, true },
  { "drv_technical", "Tech", 48, true, true }, { "drv_fundamentals", "Fund", 48, true, true }, { "drv_news", "NewsS", 52, true, true },
  { "drv_cone", "Cone", 48, true, true }, { "drv_learned", "Learn", 50, true, true }, { "drv_instinct", "Instinct", 60, true, true },
  { "drv_intuition", "Intuit", 52, true, true }, { "drv_discipline", "Discip", 54, true, true },
};

// ---- formats (journal_view.money / signed_money / pct / num)
static bool Num(const json &v, double &out) { if(v.is_number()) { out = v.get<double>(); return true; } return false; }
static std::string Grouped(double v, int places)
{
  char b[64];
  snprintf(b, sizeof b, "%.*f", places, std::fabs(v));
  std::string s = b, ip = s.substr(0, s.find('.')), fp = s.find('.') == std::string::npos ? "" : s.substr(s.find('.'));
  std::string o;
  for(size_t i = 0; i < ip.size(); i++) { if(i && (ip.size() - i) % 3 == 0) o += ','; o += ip[i]; }
  return (v < 0 ? "-" : "") + o + fp;
}
static std::string Money(const json &v) { double x; if(!Num(v, x)) return ""; return (x < 0 ? "-$" : "$") + Grouped(std::fabs(x), 2); }
static std::string SignedMoney(const json &v)
{
  double x;
  if(!Num(v, x)) return "";
  return std::string(x > 0 ? "+" : x < 0 ? "-" : "") + "$" + Grouped(std::fabs(x), 2);
}
static std::string Pct(const json &v, bool frac = true)
{
  double x;
  if(!Num(v, x)) return "";
  char b[32];
  snprintf(b, sizeof b, "%+.2f%%", frac ? x * 100 : x);
  return b;
}
static std::string NumText(const json &v, int places = 4)
{
  double x;
  if(!Num(v, x)) return "";
  if(!places) return Grouped(x, 0);
  std::string s = Grouped(x, places);
  while(!s.empty() && s.back() == '0') s.pop_back();
  if(!s.empty() && s.back() == '.') s.pop_back();
  return s;
}
static std::string Str(const json &v)
{
  if(v.is_null()) return "";
  if(v.is_string()) return v.get<std::string>();
  if(v.is_number_float()) { char b[32]; snprintf(b, sizeof b, "%g", v.get<double>()); return b; }
  return v.dump();
}
static std::string S(const json &o, const char *k) { return o.is_object() && o.contains(k) && o[k].is_string() ? o[k].get<std::string>() : ""; }

static std::string Cell(const json &r, const std::string &col)
{
  json v = r.contains(col) ? r[col] : json();
  bool open = S(r, "result") == "Open";
  if(col == "side") return S(r, "side") == "BUY" ? "\xe2\x96\xb2 BUY" : "\xe2\x96\xbc " + S(r, "kind");
  if(col == "qty") return NumText(v, 0);
  if(col == "price" || col == "vwap" || col == "ema9" || col == "ema20" || col == "sma50") return NumText(v);
  if(col == "value") return Money(v);
  if(col == "net") return open ? "open" : SignedMoney(v);
  if(col == "net_pct") return open ? "" : Pct(v);
  if(col == "plan") {
    const json &p = r.contains("plan") ? r["plan"] : json();
    if(!p.is_object() || p.empty()) return "";
    std::string s;
    for(const char *k : { "buy", "stop", "t1", "t2" }) { std::string t = NumText(p.contains(k) ? p[k] : json()); s += (s.empty() ? "" : " / ") + (t.empty() ? "-" : t); }
    return s;
  }
  if(col == "leg") { std::string s = S(r, "leg") + " " + S(r, "order_type"); return s == " " ? "" : (s[0] == ' ' ? s.substr(1) : s.back() == ' ' ? s.substr(0, s.size() - 1) : s); }
  if(col == "macd_hist" || col == "macd_slope") { double x; if(!Num(v, x)) return ""; char b[32]; snprintf(b, sizeof b, "%+.4f", x); return b; }
  if(col == "rsi" || col == "rel_vol") { double x; if(!Num(v, x)) return ""; char b[32]; snprintf(b, sizeof b, "%.1f", x); return b; }
  if(col == "from_hod") return Pct(v, false);
  if(col.rfind("drv_", 0) == 0) { double x; if(!Num(v, x)) return ""; char b[16]; snprintf(b, sizeof b, "%.0f", x); return b; }
  return Str(v);
}

struct Stats { long trades = 0, closed = 0, wins = 0, losses = 0; double net = 0, aw = 0, al = 0; bool has_wr = false, has_po = false; double wr = 0, po = 0; };
static Stats StatsOf(const std::vector<json> &trips)
{
  Stats s;
  std::vector<double> w, l;
  for(auto &t : trips) {
    s.trades++;
    double n = 0;
    Num(t.contains("net") ? t["net"] : json(), n);
    s.net += n;
    if(S(t, "result") == "Open") continue;
    s.closed++;
    (n > 0 ? w : l).push_back(n);
  }
  s.wins = (long)w.size(); s.losses = (long)l.size();
  s.net = std::round(s.net * 100) / 100;
  for(double x : w) s.aw += x;
  for(double x : l) s.al += x;
  if(!w.empty()) s.aw /= (double)w.size();
  if(!l.empty()) s.al /= (double)l.size();
  if(s.closed) { s.has_wr = true; s.wr = (double)s.wins / (double)s.closed; }
  if(!w.empty() && !l.empty() && s.al != 0 && s.aw != 0) { s.has_po = true; s.po = s.aw / -s.al; }
  return s;
}
static std::string StatsLine(const std::string &label, const Stats &s)
{
  char b[256];
  std::string wr = s.has_wr ? Pct(json(s.wr)) : "-";
  char po[16] = "-";
  if(s.has_po) snprintf(po, sizeof po, "%.2f", s.po);
  snprintf(b, sizeof b, "%-30s %4ld trades  %13s  win %8s  payoff %6s", label.c_str(), s.trades, SignedMoney(json(s.net)).c_str(), wr.c_str(), po);
  return b;
}

static bool SessionOpen()
{
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  int wd = (l.tm_wday + 6) % 7, m = l.tm_hour * 60 + l.tm_min;
  return wd < 5 && m >= 4 * 60 && m < 20 * 60;
}

static std::string BinDir()
{
  char exe[4096];
  ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
  if(n <= 0) return ".";
  std::string p(exe, (size_t)n);
  return p.substr(0, p.rfind('/'));
}
static std::string Journal() { return BinDir() + "/osa_journal"; }
static std::string Repo() { return BinDir() + "/../.."; }
static std::vector<std::string> DataArgs() { return options.data.empty() ? std::vector<std::string>{} : std::vector<std::string>{ "--data", options.data }; }

// The journal of one model (detail_lines of journal_view.py)
static void DetailLines(const json &trip, std::vector<std::pair<std::string, std::string>> &out)
{
  if(!trip.is_object() || trip.empty()) { out.push_back({ "No round trip for this fill.\n", "dim" }); return; }
  const json &p = trip.contains("plan") ? trip["plan"] : json::object();
  auto g = [&](const char *k) { return p.is_object() && p.contains(k) ? p[k] : json(); };
  out.push_back({ S(trip, "ticker") + "  " + S(trip, "account") + "  " + S(trip, "entry_type") + "\n", "h" });
  out.push_back({ S(trip, "result") + "  " + SignedMoney(trip["net"]) + " (" + Pct(trip["net_pct"]) + ")  " + NumText(trip["shares"], 0) +
                  " shares  avg buy " + NumText(trip["avg_buy"]) + "  avg sell " + NumText(trip["avg_sell"]) + "\n", "b" });
  out.push_back({ "plan: buy " + NumText(g("buy")) + "  stop " + NumText(g("stop")) + "  T1 " + NumText(g("t1")) + "  T2 " + NumText(g("t2")) +
                  "   R " + (trip["r_multiple"].is_null() ? std::string("-") : Str(trip["r_multiple"])) +
                  "   held " + (trip["hold_min"].is_null() ? std::string("-") : Str(trip["hold_min"])) + " min\n", "" });
  out.push_back({ "entry " + (trip["entry_time"].is_null() ? std::string("-") : Str(trip["entry_time"])) + "   exit " +
                  (trip["exit_time"].is_null() ? std::string("-") : Str(trip["exit_time"])) + "   exit: " +
                  (S(trip, "exit_reason").empty() ? std::string("-") : S(trip, "exit_reason")) + "\n", "" });
  const json &m = trip.contains("mtf") ? trip["mtf"] : json();
  if(m.is_object() && !m.empty()) {
    out.push_back({ "\nIndicator checklist at entry (1m / 5m / 15m / 4h)\n", "h" });
    std::string line = "  ";
    for(const char *tf : { "1m", "5m", "15m", "4h" }) {
      if(!m.contains(tf)) { line += std::string(tf) + " na   "; continue; }
      const json &x = m[tf];
      line += std::string(tf) + " " + Str(x.value("s", json())) + "/" + Str(x.value("n", json())) + " " + Str(x.value("l", json())) + "   ";
    }
    out.push_back({ line + "\n", "mono" });
    if(m.contains("align")) out.push_back({ "  align " + Str(m["align"]) + "/4 bull, " + Str(m.value("bear", json())) + "/4 bear\n", "" });
  }
  const json &drv = trip.contains("drivers") ? trip["drivers"] : json();
  if(drv.is_object() && drv.contains("scores") && drv["scores"].is_object()) {
    out.push_back({ "\nTrade drivers (0-100, 50 = neutral or unknown)\n", "h" });
    std::string line = "  ";
    for(auto it = drv["scores"].begin(); it != drv["scores"].end(); ++it) line += it.key() + " " + Str(it.value()) + "   ";
    out.push_back({ line + "\n", "mono" });
    const json &parts = drv.contains("parts") ? drv["parts"] : json();
    if(parts.is_object())
      for(auto it = parts.begin(); it != parts.end(); ++it) {
        if(!it.value().is_object() || it.value().empty()) continue;
        std::string p2;
        for(auto jt = it.value().begin(); jt != it.value().end(); ++jt) if(!jt.value().is_null()) p2 += (p2.empty() ? "" : ", ") + jt.key() + " " + Str(jt.value());
        if(!p2.empty()) out.push_back({ "  " + it.key() + ": " + p2 + "\n", "dim" });
      }
  }
  const json &rev = trip.contains("review") ? trip["review"] : json();
  if(!rev.is_object() || rev.empty()) { out.push_back({ "\nNo loss review (only losing round trips get one).\n", "dim" }); return; }
  if(rev.contains("likely_cause") && !rev["likely_cause"].is_null()) {
    out.push_back({ "\nLikely cause\n", "h" });
    std::string c;
    if(rev["likely_cause"].is_array()) for(auto &x : rev["likely_cause"]) c += (c.empty() ? "" : "; ") + Str(x);
    else c = Str(rev["likely_cause"]);
    out.push_back({ c + "\n", "err" });
  }
  for(auto [label, key] : std::vector<std::pair<std::string, std::string>>{ { "Technicals at entry", "tech_entry" }, { "Technicals at exit", "tech_exit" } }) {
    if(!rev.contains(key) || !rev[key].is_object() || rev[key].empty()) continue;
    out.push_back({ "\n" + label + "\n", "h" });
    std::string s;
    for(auto it = rev[key].begin(); it != rev[key].end(); ++it) if(!it.value().is_null()) s += (s.empty() ? "" : "   ") + it.key() + " " + Str(it.value());
    out.push_back({ s + "\n", "mono" });
  }
  for(auto [label, key] : std::vector<std::pair<std::string, std::string>>{ { "Patterns at entry", "patterns_entry" }, { "Patterns at exit", "patterns_exit" } }) {
    if(!rev.contains(key) || !rev[key].is_array() || rev[key].empty()) continue;
    out.push_back({ "\n" + label + "\n", "h" });
    for(auto &i : rev[key]) {
      if(!i.is_object()) continue;
      std::string ref = i.contains("book_ref") && !i["book_ref"].is_null() && Str(i["book_ref"]) != "" ? "  [" + Str(i["book_ref"]) + "]" : "";
      out.push_back({ "  " + Str(i.value("tf", json())) + " " + Str(i.value("name", json())) + " (" + Str(i.value("direction", json())) + ", " +
                      Str(i.value("verdict", json())) + ")" + ref + "\n", S(i, "direction") == "short" ? "err" : "" });
    }
  }
  if(!S(trip, "book_entry").empty() || !S(trip, "book_exit").empty()) {
    out.push_back({ "\nLevel 2 book\n", "h" });
    if(!S(trip, "book_entry").empty()) out.push_back({ "  entry: " + S(trip, "book_entry") + "\n", "" });
    if(!S(trip, "book_exit").empty()) out.push_back({ "  exit: " + S(trip, "book_exit") + "\n", "" });
  }
  if(rev.contains("toxicity") && !rev["toxicity"].is_null()) {
    out.push_back({ "\nToxicity\n", "h" });
    out.push_back({ "  " + Str(rev["toxicity"]) + "  " + Str(rev.value("toxicity_reasons", json(""))) + "\n", "" });
  }
  if(rev.contains("news") && rev["news"].is_array() && !rev["news"].empty()) {
    out.push_back({ "\nNews (internal)\n", "h" });
    for(auto &n : rev["news"]) {
      std::string src = S(n, "source").empty() ? S(n, "api") : S(n, "source"), head = S(n, "headline").empty() ? S(n, "title") : S(n, "headline");
      out.push_back({ "  " + S(n, "time") + "  " + src + "  [" + (S(n, "rating").empty() ? "-" : S(n, "rating")) + "]  " + head + "\n", "" });
    }
  }
  if(rev.contains("after") && rev["after"].is_object() && !rev["after"].empty()) {
    out.push_back({ "\nAfter the exit\n", "h" });
    std::string s;
    for(auto it = rev["after"].begin(); it != rev["after"].end(); ++it) if(!it.value().is_null()) s += (s.empty() ? "" : "   ") + it.key() + " " + Str(it.value());
    out.push_back({ "  " + s + "\n", "" });
  }
  if(rev.contains("events") && rev["events"].is_array() && !rev["events"].empty()) {
    out.push_back({ "\nOrder events\n", "h" });
    for(auto &e : rev["events"]) out.push_back({ "  " + S(e, "time") + "  " + S(e, "event") + "  " + Str(e.value("detail", json(""))) + "\n", "dim" });
  }
}

// ----------------------------------------------------------- //
// the window
// ----------------------------------------------------------- //
class JournalFrame : public wxFrame {
public:
  JournalFrame(const std::string &core, const std::string &day) : wxFrame(nullptr, wxID_ANY, "OSA Journal"), core_(core), day_(day)
  {
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    for(auto &c : COLUMNS) if(c.shown) shown_.push_back(c.id);
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    auto btn = [&](const wxString &l, std::function<void()> fn, int w = -1) {
      wxButton *b = new wxButton(root, wxID_ANY, l, wxDefaultPosition, wxSize(w, -1));
      b->Bind(wxEVT_BUTTON, [fn](wxCommandEvent &) { fn(); });
      return b;
    };
    bar->Add(btn("<", [this]() { Step(-1); }, 40), 0, wxALIGN_CENTER_VERTICAL);
    day_ctrl_ = new wxTextCtrl(root, wxID_ANY, wxString::FromUTF8(day_), wxDefaultPosition, wxSize(110, -1), wxTE_PROCESS_ENTER);
    day_ctrl_->Bind(wxEVT_TEXT_ENTER, [this](wxCommandEvent &) { Refresh(); });
    bar->Add(day_ctrl_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 2);
    bar->Add(btn(">", [this]() { Step(1); }, 40), 0, wxALIGN_CENTER_VERTICAL);
    bar->Add(new wxStaticText(root, wxID_ANY, " days shown "), 0, wxALIGN_CENTER_VERTICAL);
    days_back_ = new wxSpinCtrl(root, wxID_ANY, "1", wxDefaultPosition, wxSize(90, -1), wxSP_ARROW_KEYS, 1, 60, 1);
    days_back_->Bind(wxEVT_SPINCTRL, [this](wxSpinEvent &) { Refresh(); });
    bar->Add(days_back_, 0, wxALIGN_CENTER_VERTICAL);
    bar->Add(btn("Refresh", [this]() { Refresh(); }), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->Add(new wxStaticText(root, wxID_ANY, "  ticker "), 0, wxALIGN_CENTER_VERTICAL);
    ticker_ = new wxTextCtrl(root, wxID_ANY, "", wxDefaultPosition, wxSize(80, -1), wxTE_PROCESS_ENTER);
    ticker_->Bind(wxEVT_TEXT_ENTER, [this](wxCommandEvent &) { Render(); });
    bar->Add(ticker_, 0, wxALIGN_CENTER_VERTICAL);
    bar->Add(new wxStaticText(root, wxID_ANY, "  entry type "), 0, wxALIGN_CENTER_VERTICAL);
    etype_ = new wxChoice(root, wxID_ANY);
    etype_->Append("all");
    etype_->SetSelection(0);
    etype_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Render(); });
    bar->Add(etype_, 0, wxALIGN_CENTER_VERTICAL);
    result_ = new wxChoice(root, wxID_ANY);
    for(const char *r : { "all", "winners", "losers", "open" }) result_->Append(r);
    result_->SetSelection(0);
    result_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Render(); });
    bar->Add(result_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    losses_ = new wxCheckBox(root, wxID_ANY, "Losses only");
    losses_->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &) { Render(); });
    bar->Add(losses_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->Add(btn("Columns...", [this]() { ChooseColumns(); }), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    bar->AddStretchSpacer();
    bar->Add(btn("Export to Word", [this]() { ExportWord(); }), 0, wxALIGN_CENTER_VERTICAL);
    bar->Add(btn("Export for Claude", [this]() { ExportClaude(); }), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    bar->Add(btn("Switch model", [this]() { Switch(); }), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    top->Add(bar, 0, wxEXPAND | wxALL, 6);
    summary_ = new wxTextCtrl(root, wxID_ANY, "", wxDefaultPosition, wxSize(-1, 130), wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxTE_DONTWRAP);
    summary_->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
    top->Add(summary_, 0, wxEXPAND | wxLEFT | wxRIGHT, 6);
    wxSplitterWindow *split = new wxSplitterWindow(root, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3D);
    list_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &) { ShowDetail(); });
    list_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &) { OpenDetail(); });
    list_->Bind(wxEVT_LIST_COL_CLICK, [this](wxListEvent &e) { SortBy(e.GetColumn()); });
    wxPanel *bottom = new wxPanel(split);
    wxBoxSizer *bs = new wxBoxSizer(wxHORIZONTAL);
    detail_ = new wxTextCtrl(bottom, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2);
    bs->Add(detail_, 1, wxEXPAND);
    wxBoxSizer *ns = new wxBoxSizer(wxVERTICAL);
    ns->Add(new wxStaticText(bottom, wxID_ANY, "Notes for this trade"), 0);
    note_ = new wxTextCtrl(bottom, wxID_ANY, "", wxDefaultPosition, wxSize(320, -1), wxTE_MULTILINE);
    ns->Add(note_, 1, wxEXPAND | wxTOP, 2);
    wxButton *save = new wxButton(bottom, wxID_ANY, "Save note");
    save->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { SaveNote(); });
    ns->Add(save, 0, wxALIGN_RIGHT | wxTOP, 2);
    bs->Add(ns, 0, wxEXPAND | wxLEFT, 6);
    bottom->SetSizer(bs);
    split->SplitHorizontally(list_, bottom, 520);
    split->SetMinimumPaneSize(80);
    top->Add(split, 1, wxEXPAND | wxALL, 6);
    root->SetSizer(top);
    CreateStatusBar();
    SetTitle(wxString::FromUTF8("OSA Journal: " + core_));
    SetSize(wxSize(1600, 950));
    Centre();
    Columns();
    Refresh();
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(SessionOpen()) Refresh(); });
    timer_.Start(60000);
  }
  bool ready = false;

private:
  std::string DayText() const { return day_ctrl_->GetValue().ToStdString(); }
  void Columns()
  {
    list_->ClearAll();
    cols_.clear();
    for(auto &c : COLUMNS) {
      if(std::find(shown_.begin(), shown_.end(), c.id) == shown_.end()) continue;
      list_->AppendColumn(c.head, c.right ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT, c.width);
      cols_.push_back(c.id);
    }
  }
  void Refresh()
  {
    std::vector<std::string> argv = { Journal(), "view", "--day", DayText(), "--days", std::to_string(days_back_->GetValue()), "--core", core_ };
    for(auto &a : DataArgs()) argv.push_back(a);
    SetStatusText("reading the journal...");
    runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) {
      json j = json::parse(out, nullptr, false);
      if(rc || j.is_discarded()) { SetStatusText(wxString::FromUTF8("osa_journal view failed (exit " + std::to_string(rc) + "): " + err.substr(0, 300))); ready = true; return; }
      data_ = j;
      days_.clear();
      for(auto &d : j["days"]) days_.push_back(d.get<std::string>());
      std::set<std::string> types;
      for(auto &t : j["trips"]) types.insert(S(t, "entry_type"));
      wxString keep = etype_->GetStringSelection();
      etype_->Clear();
      etype_->Append("all");
      for(auto &t : types) etype_->Append(wxString::FromUTF8(t));
      if(!keep.empty() && etype_->FindString(keep) != wxNOT_FOUND) etype_->SetStringSelection(keep); else etype_->SetSelection(0);
      Render();
      RenderSummary();
    });
  }
  void RenderSummary()
  {
    std::string day = DayText();
    std::vector<json> today;
    for(auto &t : data_["trips"]) if(S(t, "day") == day) today.push_back(t);
    std::vector<std::string> argv = { Journal(), "totals", "--day", day, "--core", core_ };
    for(auto &a : DataArgs()) argv.push_back(a);
    runner_.Run(argv, "", [this, today, day](int rc, const std::string &out, const std::string &) {
      std::vector<std::pair<std::string, int>> lines;   // text, 0 plain / 1 up / -1 down / 2 heading
      lines.push_back({ core_ + "  " + day, 2 });
      auto add = [&](const std::string &label, const Stats &s) { lines.push_back({ StatsLine(label, s), s.net > 0 ? 1 : s.net < 0 ? -1 : 0 }); };
      add("day, all", StatsOf(today));
      json all = json::parse(out, nullptr, false);
      std::vector<json> to_date;
      if(!rc && all.is_array()) for(auto &x : all) to_date.push_back({ { "result", x[0] }, { "net", x[1] } });
      add("to date, all", StatsOf(to_date));
      std::map<std::string, std::vector<json>> by_a, by_t;
      for(auto &t : today) { by_a[S(t, "account")].push_back(t); by_t[S(t, "entry_type")].push_back(t); }
      for(auto &kv : by_a) add("day  " + kv.first, StatsOf(kv.second));
      for(auto &kv : by_t) add("day  type " + kv.first, StatsOf(kv.second));
      summary_->Clear();
      for(auto &l : lines) {
        wxTextAttr a(l.second == 1 ? wxColour(0x0b, 0x6e, 0x4f) : l.second == -1 ? wxColour(0xb0, 0x00, 0x20) : GetForegroundColour());
        if(l.second == 2) a.SetFontWeight(wxFONTWEIGHT_BOLD);
        summary_->SetDefaultStyle(a);
        summary_->AppendText(wxString::FromUTF8(l.first + "\n"));
      }
      summary_->ShowPosition(0);
      ready = true;
    });
  }
  std::vector<json> Filtered()
  {
    std::vector<json> out;
    std::string tk = ticker_->GetValue().Upper().Trim().Trim(false).ToStdString();
    std::string want = result_->GetStringSelection().ToStdString(), et = etype_->GetStringSelection().ToStdString();
    for(auto &r : data_.value("rows", json::array())) {
      std::string res = S(r, "result");
      if(losses_->GetValue() && res != "Loss") continue;
      if((want == "winners" && res != "Win") || (want == "losers" && res != "Loss") || (want == "open" && res != "Open")) continue;
      if(!tk.empty() && S(r, "ticker") != tk) continue;
      if(!et.empty() && et != "all" && S(r, "entry_type") != et) continue;
      out.push_back(r);
    }
    return out;
  }
  void Render(std::vector<json> rows = {}, bool given = false)
  {
    if(!given) rows = Filtered();
    rows_ = rows;
    list_->Freeze();
    list_->DeleteAllItems();
    index_.clear();
    double running = 0, sub = 0;
    std::string day;
    std::set<std::string> counted;
    long line = 0;
    auto subtotal = [&](const std::string &d, double v) {
      long i = list_->InsertItem(line++, wxString::FromUTF8(d));
      for(size_t c = 0; c < cols_.size(); c++) {
        if(cols_[c] == "account") list_->SetItem(i, (long)c, "day subtotal");
        if(cols_[c] == "net") list_->SetItem(i, (long)c, wxString::FromUTF8(SignedMoney(json(v))));
      }
      list_->SetItemBackgroundColour(i, wxColour(0xee, 0xf1, 0xf5));
      index_.push_back(-1);
    };
    for(size_t n = 0; n < rows.size(); n++) {
      const json &r = rows[n];
      if(S(r, "day") != day) {
        if(!day.empty()) subtotal(day, sub);
        day = S(r, "day");
        sub = 0;
        long i = list_->InsertItem(line++, wxString::FromUTF8(day));
        list_->SetItemBackgroundColour(i, wxColour(0xd9, 0xe2, 0xf3));
        wxFont f = list_->GetFont();
        f.SetWeight(wxFONTWEIGHT_BOLD);
        list_->SetItemFont(i, f);
        index_.push_back(-1);
      }
      std::string key = S(r, "key");
      double net = 0;
      if(!key.empty() && !counted.count(key) && S(r, "result") != "Open" && Num(r.contains("net") ? r["net"] : json(), net)) {
        counted.insert(key);
        sub += net;
        running += net;
      }
      long i = list_->InsertItem(line++, wxString::FromUTF8(Cell(r, cols_[0])));
      for(size_t c = 1; c < cols_.size(); c++) list_->SetItem(i, (long)c, wxString::FromUTF8(Cell(r, cols_[c])));
      std::string res = S(r, "result");
      if(res == "Win") list_->SetItemTextColour(i, wxColour(0x0b, 0x6e, 0x4f));
      else if(res == "Loss") list_->SetItemTextColour(i, wxColour(0xb0, 0x00, 0x20));
      else if(res == "Open") list_->SetItemTextColour(i, wxColour(0x77, 0x77, 0x77));
      if(S(r, "side") == "BUY") { wxFont f = list_->GetFont(); f.SetWeight(wxFONTWEIGHT_BOLD); list_->SetItemFont(i, f); }
      index_.push_back((long)n);
    }
    if(!day.empty()) subtotal(day, sub);
    list_->Thaw();
    SetStatusText(wxString::FromUTF8(std::to_string(rows.size()) + " fills   running total " + SignedMoney(json(running)) + "   data " +
                                     S(data_, "data") + "   " + (SessionOpen() ? "auto refresh on" : "session closed")));
  }
  void SortBy(int col)
  {
    if(col < 0 || col >= (int)cols_.size()) return;
    std::string c = cols_[(size_t)col];
    sort_desc_ = sort_col_ == c ? !sort_desc_ : false;
    sort_col_ = c;
    auto rows = Filtered();
    std::stable_sort(rows.begin(), rows.end(), [&](const json &a, const json &b) {
      json x = a.contains(c) ? a[c] : json(), y = b.contains(c) ? b[c] : json();
      if(x.is_null() != y.is_null()) return y.is_null() != sort_desc_;
      bool lt = x.is_number() && y.is_number() ? x.get<double>() < y.get<double>() : Str(x) < Str(y);
      bool gt = x.is_number() && y.is_number() ? x.get<double>() > y.get<double>() : Str(x) > Str(y);
      return sort_desc_ ? gt : lt;
    });
    Render(rows, true);
  }
  const json *Selected()
  {
    long i = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    if(i < 0 || i >= (long)index_.size() || index_[(size_t)i] < 0) return nullptr;
    return &rows_[(size_t)index_[(size_t)i]];
  }
  const json *TripOf(const json &r)
  {
    for(auto &t : data_["trips"]) if(S(t, "key") == S(r, "key")) return &t;
    return nullptr;
  }
  void Fill(wxTextCtrl *t, const std::vector<std::pair<std::string, std::string>> &parts)
  {
    t->Clear();
    for(auto &p : parts) {
      wxTextAttr a(p.second == "err" ? wxColour(0xb0, 0x00, 0x20) : p.second == "dim" ? wxColour(0x77, 0x77, 0x77) : GetForegroundColour());
      if(p.second == "h" || p.second == "b") a.SetFontWeight(wxFONTWEIGHT_BOLD);
      if(p.second == "mono") a.SetFontFamily(wxFONTFAMILY_TELETYPE);
      t->SetDefaultStyle(a);
      t->AppendText(wxString::FromUTF8(p.first));
    }
    t->ShowPosition(0);
  }
  void ShowDetail()
  {
    const json *r = Selected();
    std::vector<std::pair<std::string, std::string>> parts;
    note_->Clear();
    if(!r) { Fill(detail_, parts); return; }
    const json *t = TripOf(*r);
    DetailLines(t ? *t : json(), parts);
    Fill(detail_, parts);
    const json &notes = data_["notes"];
    std::string day = S(*r, "day"), key = S(*r, "key");
    if(!key.empty() && notes.contains(day) && notes[day].contains(key)) note_->SetValue(wxString::FromUTF8(S(notes[day][key], "text")));
  }
  void OpenDetail()
  {
    const json *r = Selected();
    if(!r) return;
    const json *t = TripOf(*r);
    wxFrame *f = new wxFrame(this, wxID_ANY, wxString::FromUTF8(S(*r, "ticker") + " " + S(*r, "account") + " " + S(*r, "day")), wxDefaultPosition, wxSize(900, 700));
    wxTextCtrl *tx = new wxTextCtrl(f, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2);
    std::vector<std::pair<std::string, std::string>> parts;
    DetailLines(t ? *t : json(), parts);
    Fill(tx, parts);
    f->Show();
  }
  void SaveNote()
  {
    const json *r = Selected();
    if(!r || S(*r, "key").empty()) { SetStatusText("select a fill of a round trip first"); return; }
    std::string day = S(*r, "day"), key = S(*r, "key"), text = note_->GetValue().ToStdString(wxConvUTF8);
    std::vector<std::string> argv = { Journal(), "note", "--day", day, "--key", key, "--text", text };
    for(auto &a : DataArgs()) argv.push_back(a);
    runner_.Run(argv, "", [this, day, key, text](int rc, const std::string &out, const std::string &err) {
      if(rc) { SetStatusText(wxString::FromUTF8("note not saved: " + err.substr(0, 200))); return; }
      data_["notes"][day][key] = { { "text", text } };
      SetStatusText(wxString::FromUTF8("note saved: " + out.substr(out.find(' ') + 1)));
    });
  }
  void Step(int n)
  {
    std::string d = DayText();
    if(!days_.empty()) {
      auto it = std::find(days_.begin(), days_.end(), d);
      long i;
      if(it == days_.end()) {
        i = 0;
        for(size_t k = 0; k < days_.size(); k++) if(days_[k] <= d) i = (long)k;
      }
      else i = it - days_.begin();
      i = std::max(0L, std::min((long)days_.size() - 1, i + n));
      day_ctrl_->SetValue(wxString::FromUTF8(days_[(size_t)i]));
    }
    Refresh();
  }
  void ChooseColumns()
  {
    wxArrayString names;
    wxArrayInt sel;
    for(size_t i = 0; i < COLUMNS.size(); i++) {
      names.Add(COLUMNS[i].head);
      if(std::find(shown_.begin(), shown_.end(), COLUMNS[i].id) != shown_.end()) sel.Add((int)i);
    }
    wxMultiChoiceDialog d(this, "Columns shown", "Columns", names);
    d.SetSelections(sel);
    if(d.ShowModal() != wxID_OK) return;
    shown_.clear();
    for(int i : d.GetSelections()) shown_.push_back(COLUMNS[(size_t)i].id);
    if(shown_.empty()) shown_ = { "day", "clock", "ticker" };
    Columns();
    Render();
  }
  void Exported(int rc, const std::string &out, const std::string &err)
  {
    std::string path, last;
    size_t p = out.rfind("OUTPUT ");
    if(p != std::string::npos) { path = out.substr(p + 7); while(!path.empty() && (path.back() == '\n' || path.back() == ' ')) path.pop_back(); }
    if(rc == 0 && !path.empty()) {
      SetStatusText(wxString::FromUTF8("written: " + path));
      if(Ask(this, "Exported", wxString::FromUTF8(path), "Open folder", "Close")) {
        std::string folder = path.substr(0, path.rfind('/'));
        wxExecute(wxString::FromUTF8("xdg-open '" + folder + "'"), wxEXEC_ASYNC);
      }
      return;
    }
    std::string msg = err;
    while(!msg.empty() && msg.back() == '\n') msg.pop_back();
    msg = msg.substr(msg.rfind('\n') == std::string::npos ? 0 : msg.rfind('\n') + 1);
    if(msg.empty()) msg = rc == 2 ? "no trades or data for that day / core" : "failed";
    SetStatusText(wxString::FromUTF8("export: " + msg + " (exit " + std::to_string(rc) + ")"));
  }
  void ExportWord()
  {
    std::string script = Repo() + "/automate/osa_journal_export.sh";
    std::vector<std::string> argv = { script, "--day", DayText(), "--core", core_ == "all" ? "all" : core_ };
    SetStatusText("exporting the day to Word...");
    runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) { Exported(rc, out, err); });
  }
  void ExportClaude()
  {
    const json *r = Selected();
    std::vector<std::string> argv = { Journal(), "packet" };
    if(r && !S(*r, "key").empty()) {
      const json *t = TripOf(*r);
      std::string d = t && !S(*t, "entry_time").empty() ? S(*t, "entry_time").substr(0, 10) : S(*r, "day");
      argv.insert(argv.end(), { "--trade", S(*r, "key"), "--day", d });
    }
    else argv.insert(argv.end(), { "--day", DayText(), "--losses" });
    argv.insert(argv.end(), { "--core", core_ });
    for(auto &a : DataArgs()) argv.push_back(a);
    SetStatusText("writing the trade packets...");
    runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) { Exported(rc, out, err.empty() ? out : err); });
  }
  void Switch();

  std::string core_, day_;
  json data_ = json::object();
  std::vector<std::string> days_, shown_, cols_;
  std::vector<json> rows_;
  std::vector<long> index_;
  std::string sort_col_;
  bool sort_desc_ = false;
  wxTextCtrl *day_ctrl_, *ticker_, *summary_, *detail_, *note_;
  wxSpinCtrl *days_back_;
  wxChoice *etype_, *result_;
  wxCheckBox *losses_;
  wxListCtrl *list_;
  wxTimer timer_;
  CommandRunner runner_;
};

// The cockpit's model picker: production preselected, cores turned off shown as off ("" = cancelled)
static std::string PickCore(wxWindow *parent)
{
  std::vector<std::string> argv = { Journal(), "view", "--day", "1970-01-01", "--core", "public" };
  for(auto &a : DataArgs()) argv.push_back(a);
  std::string cmd;
  for(auto &a : argv) cmd += "'" + a + "' ";
  FILE *p = popen(cmd.c_str(), "r");
  std::string out;
  char buf[65536];
  size_t n;
  while(p && (n = fread(buf, 1, sizeof buf, p)) > 0) out.append(buf, n);
  if(p) pclose(p);
  json j = json::parse(out, nullptr, false);
  wxArrayString labels;
  std::vector<std::string> names;
  if(!j.is_discarded() && j.contains("cores"))
    for(auto &c : j["cores"]) {
      std::string nm = c[0], lab = !c[1].get<bool>() ? nm + " (off)" : nm == "public" ? nm + " (production)" : nm;
      labels.Add(wxString::FromUTF8(lab));
      names.push_back(nm);
    }
  else { labels.Add("public (production)"); names.push_back("public"); }
  labels.Add("all (every account and core)");
  names.push_back("all");
  wxSingleChoiceDialog d(parent, "Model (core):", "OSA Journal: choose a model", labels);
  d.SetSelection(0);
  if(d.ShowModal() != wxID_OK) return "";
  return names[(size_t)d.GetSelection()];
}

void JournalFrame::Switch()
{
  std::string c = PickCore(this);
  if(c.empty() || c == core_) return;
  core_ = c;
  SetTitle(wxString::FromUTF8("OSA Journal: " + core_));
  Refresh();
}

class JournalApp : public wxApp {
public:
  bool OnInit() override
  {
    wxInitAllImageHandlers();
    SetAppName("osa_prod_journal");
    osamon::pal.Load();
    std::string core = options.core;
    if(core.empty()) { core = PickCore(nullptr); if(core.empty()) return false; }
    std::string day = options.day;
    if(day.empty()) {
      time_t t = time(nullptr);
      char b[16];
      strftime(b, sizeof b, "%Y-%m-%d", localtime(&t));
      day = b;
    }
    JournalFrame *f = new JournalFrame(core, day);
    f->Show();
    if(!options.snapshot.empty()) {
      snap_.Bind(wxEVT_TIMER, [this, f](wxTimerEvent &) {
        if(!f->ready) return;
        snap_.Stop();
        wxYield();
        bool ok = false;   // GTK: the window's own pixels (a screen grab is black on Wayland)
        void *get_window = dlsym(RTLD_DEFAULT, "gtk_widget_get_window"), *from_window = dlsym(RTLD_DEFAULT, "gdk_pixbuf_get_from_window"),
             *save = dlsym(RTLD_DEFAULT, "gdk_pixbuf_save");
        if(get_window && from_window && save && f->GetHandle()) {
          void *gw = ((void *(*)(void *))get_window)(f->GetHandle());
          wxSize cs = f->GetSize();
          void *pix = gw ? ((void *(*)(void *, int, int, int, int))from_window)(gw, 0, 0, cs.x, cs.y) : nullptr;
          if(pix) ok = ((int (*)(void *, const char *, const char *, void **, ...))save)(pix, options.snapshot.c_str(), "png", nullptr, nullptr) != 0;
        }
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        exit_code = ok ? 0 : 1;
        f->Destroy();
      });
      snap_.Start(1000);
    }
    return true;
  }
  int OnExit() override { return exit_code; }
  int exit_code = 0;
  wxTimer snap_;
};

wxIMPLEMENT_APP_NO_MAIN(JournalApp);

// --dump: the summary and the first rows as text (journal_view.dump), no display
static int Dump()
{
  std::string core = options.core.empty() ? "public" : options.core, day = options.day;
  if(day.empty()) { time_t t = time(nullptr); char b[16]; strftime(b, sizeof b, "%Y-%m-%d", localtime(&t)); day = b; }
  std::string cmd = "'" + Journal() + "' view --day '" + day + "' --core '" + core + "'";
  if(!options.data.empty()) cmd += " --data '" + options.data + "'";
  FILE *p = popen(cmd.c_str(), "r");
  std::string out;
  char buf[65536];
  size_t n;
  while(p && (n = fread(buf, 1, sizeof buf, p)) > 0) out.append(buf, n);
  int rc = p ? pclose(p) : -1;
  json j = json::parse(out, nullptr, false);
  if(rc || j.is_discarded()) { std::cerr << "ERROR - osa_journal view failed\n"; return 1; }
  std::vector<json> trips(j["trips"].begin(), j["trips"].end());
  Stats a = StatsOf(trips);
  std::cout << "== OSA Journal " << day << " " << core << "\n";
  char po[16] = "-";
  if(a.has_po) snprintf(po, sizeof po, "%.2f", std::round(a.po * 100) / 100);
  std::cout << "trades " << a.trades << "  closed " << a.closed << "  wins " << a.wins << "  losses " << a.losses << "  net "
            << SignedMoney(json(a.net)) << "  win rate " << (a.has_wr ? Pct(json(a.wr)) : "-") << "  payoff " << po << "\n";
  std::map<std::string, std::vector<json>> by_a, by_t;
  for(auto &t : trips) { by_a[S(t, "account")].push_back(t); by_t[S(t, "entry_type")].push_back(t); }
  for(auto part : { std::make_pair("by account", &by_a), std::make_pair("by entry type", &by_t) }) {
    std::cout << "== " << part.first << "\n";
    for(auto &kv : *part.second) {
      Stats s = StatsOf(kv.second);
      char b[200];
      snprintf(b, sizeof b, "  %-24s %3ld trades  %12s  win %s", kv.first.c_str(), s.trades, SignedMoney(json(s.net)).c_str(), s.has_wr ? Pct(json(s.wr)).c_str() : "-");
      std::cout << b << "\n";
    }
  }
  std::cout << "== fills (" << j["rows"].size() << ")\n";
  int k = 0;
  for(auto &r : j["rows"]) {
    if(k++ >= 40) break;
    char b[400];
    snprintf(b, sizeof b, "  %s %s %-18s %-6s %-4s %-8s %8s @ %8s  %-16s %-4s %s", S(r, "day").c_str(), S(r, "clock").c_str(), S(r, "account").c_str(),
             S(r, "ticker").c_str(), S(r, "side").c_str(), S(r, "kind").c_str(), NumText(r["qty"], 0).c_str(), NumText(r["price"]).c_str(),
             S(r, "entry_type").c_str(), S(r, "result").c_str(), SignedMoney(r["net"]).c_str());
    std::cout << b << "\n";
  }
  return 0;
}

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_journal_app [--core=NAME|public|all] [--day=YYYY-MM-DD] [--data=DIR] [--dump] [--snapshot=FILE.png]\n";
}

int main(int argc, char **argv)
{
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);
  tzset();
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    bool has = eq != std::string::npos;
    if(has) { v = a.substr(eq + 1); a.erase(eq); }
    auto value = [&]() -> std::string { if(has) return v; if(i + 1 < argc) return argv[++i]; return ""; };
    if(a == "--help" || a == "-h") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--core") options.core = value();
    else if(a == "--day") options.day = value();
    else if(a == "--data" || a == "--data-dir") options.data = value();
    else if(a == "--snapshot") options.snapshot = value();
    else if(a == "--dump") options.dump = true;
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  if(options.dump) return Dump();
  if(void *fn = dlsym(RTLD_DEFAULT, "g_set_prgname")) ((void (*)(const char *))fn)("osa_prod_journal");
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
