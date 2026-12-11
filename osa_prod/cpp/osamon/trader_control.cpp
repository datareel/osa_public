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

OSA monitor: the trader control panel
*/
// ----------------------------------------------------------- //
#include "trader_control.h"
#include "view_common.h"
#include "human_controls.h"

#include <stdlib.h>
#include <time.h>

#include <wx/listctrl.h>
#include <wx/sstream.h>
#include <wx/textdlg.h>
#include <wx/txtstrm.h>

#include <algorithm>
#include <filesystem>
#include <map>
#include <fstream>
#include <sstream>

namespace osamon {

// Retry while a trader run holds the lock: every 2 s for up to 3 minutes
const int RETRY_MS = 2000;
const int MAX_TRIES = 90;
const char *LOCK_BUSY = "another trader run holds the lock";

std::string DefaultOsaHome()
{
  // osa_prod is the only home of the C++ windows (personal 11/23/2026): $OSA_REPO, else ~/git/osa_prod
  const char *env = getenv("OSA_REPO");
  if(env && *env) return env;
  const char *home = getenv("HOME");
  return std::string(home ? home : ".") + "/git/osa_prod";
}

KillFile ReadKillFile(const std::string &path)
{
  KillFile k;
  k.path = path;
  std::error_code ec;
  if(!std::filesystem::exists(path, ec)) return k;
  k.present = true;
  std::ifstream in(path);
  std::stringstream ss;
  ss << in.rdbuf();
  json j = json::parse(ss.str(), nullptr, false);
  if(j.is_object()) {
    k.reason = JStr(j, "reason"); k.category = JStr(j, "category");
    k.time = JStr(j, "time"); k.auto_reset_at = JStr(j, "auto_reset_at");
  }
  if(k.category.empty()) k.category = "manual";
  return k;
}

std::string KillFile::Text() const
{
  if(!present) return "clear";
  std::string t = "TRIPPED " + (time.length() >= 16 ? time.substr(11, 5) : time) + ": " +
                  (reason.empty() ? "kill file present" : reason) + " [" + category;
  t += auto_reset_at.empty() || auto_reset_at == "null" ? ", clear by hand]" : ", auto reset " + auto_reset_at + "]";
  return t;
}

static std::string NowIso()
{
  time_t now = time(nullptr);
  struct tm lt;
  localtime_r(&now, &lt);
  char buf[32];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%S", &lt);
  return buf;
}

TraderControlPanel::TraderControlPanel(wxWindow *parent, const std::string &data_root, const std::string &osa_home,
                                       std::function<std::string()> mode, const std::string &api)
  : wxPanel(parent, wxID_ANY), root_(data_root), home_(osa_home), api_(api), mode_(mode)
{
  SetBackgroundColour(pal.surface);
  wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
  wxStaticText *title = new wxStaticText(this, wxID_ANY, "Trader control (human bias)");
  title->SetFont(UiFont(10.5, true));
  title->SetForegroundColour(pal.text);
  s->Add(title, 0, wxALL, 8);

  auto label = [this](const char *t) {
    wxStaticText *l = new wxStaticText(this, wxID_ANY, t);
    l->SetForegroundColour(pal.muted);
    l->SetFont(UiFont(8.5));
    return l;
  };
  s->Add(label("This broker and mode's kill switch"), 0, wxLEFT | wxRIGHT, 8);
  mode_kill_ = new wxStaticText(this, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
  s->Add(mode_kill_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);
  s->Add(label("Every-mode, every-broker kill switch (trading/KILL)"), 0, wxLEFT | wxRIGHT, 8);
  all_kill_ = new wxStaticText(this, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
  s->Add(all_kill_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);

  s->Add(label("Reason (recorded with the action)"), 0, wxLEFT | wxRIGHT, 8);
  reason_ = new wxTextCtrl(this, wxID_ANY, "");
  reason_->SetHint("why: news, halt, bad fills, ...");
  s->Add(reason_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);

  actions_ = {
    { "Stop new buys (kill)",
      "Trips this mode's kill switch: no new buys, every working entry order is cancelled. Exit orders "
      "(targets and stops) stay, so held positions are still managed. Stays until you remove it.",
      { "kill", "--mode", "@MODE", "--reason", "@REASON" }, true },
    { "Kill and sell everything",
      "Trips this mode's kill switch and flattens: cancels every order the trader owns, then sells every "
      "position it holds (market in the regular session, a limit just under the last price outside it).",
      { "kill", "--mode", "@MODE", "--flatten", "--reason", "@REASON" }, true },
    { "Flatten now (no kill)",
      "Cancels the trader's orders and sells what it holds, WITHOUT the kill switch: the next cycle can "
      "buy again from the current list. Use the kill buttons to stop buying too.",
      { "flatten", "--mode", "@MODE" }, false },
    { "Remove kill (resume)",
      "Clears this mode's kill switch: the next cycle trades again within the trader's own limits.",
      { "unkill", "--mode", "@MODE" }, false },
    { "Kill every mode",
      "Trips the every-mode kill switch (trading/KILL): no mode buys until it is removed. It cancels no "
      "orders; use the mode buttons for that.",
      { "kill", "--reason", "@REASON" }, true },
    { "Remove every-mode kill",
      "Clears the every-mode kill switch (trading/KILL). Each mode's own switch stays as it is.",
      { "unkill" }, false },
  };
  for(size_t i = 0; i < actions_.size(); i++) {
    wxButton *b = new wxButton(this, wxID_ANY, wxString::FromUTF8(actions_[i].label));
    if(i < 3 || i == 4) b->SetForegroundColour(pal.down);
    b->Bind(wxEVT_BUTTON, [this, i](wxCommandEvent &) { Ask(actions_[i]); });
    buttons_.push_back(b);
    s->Add(b, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 6);
    if(i == 2 || i == 3) s->AddSpacer(6);
  }
  // Human controls: entry pauses here, the ticker controls from a lane's right-click menu
  s->AddSpacer(4);
  s->Add(label("Pause new entries today (human bias)"), 0, wxLEFT | wxRIGHT, 8);
  wxBoxSizer *pauses = new wxBoxSizer(wxHORIZONTAL);
  const char *names[4] = { "all", "pre", "regular", "post" };
  const char *labels[4] = { "all", "pre", "regular", "post" };
  for(int i = 0; i < 4; i++) {
    pause_[i] = new wxCheckBox(this, wxID_ANY, labels[i]);
    pause_[i]->SetForegroundColour(pal.text);
    const char *n = names[i];
    pause_[i]->Bind(wxEVT_CHECKBOX, [this, n, i](wxCommandEvent &) { SetPause(n, pause_[i]->GetValue()); });
    pauses->Add(pause_[i], 0, wxRIGHT, 6);
  }
  s->Add(pauses, 0, wxLEFT | wxRIGHT | wxBOTTOM, 8);
  s->Add(label("Ticker controls (right-click a lane)"), 0, wxLEFT | wxRIGHT, 8);
  human_state_ = new wxStaticText(this, wxID_ANY, "none", wxDefaultPosition, wxDefaultSize, wxST_NO_AUTORESIZE);
  human_state_->SetForegroundColour(pal.text2);
  s->Add(human_state_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);
  s->Add(label("Commands today (done only when the trader's ledger says so)"), 0, wxLEFT | wxRIGHT | wxTOP, 8);
  commands_ = new wxListCtrl(this, wxID_ANY, wxDefaultPosition, wxSize(-1, 96), wxLC_REPORT | wxLC_NO_HEADER);
  auto tw = [this](const char *t) { return GetTextExtent(t).GetWidth() + 14; };   // columns sized to the font
  commands_->InsertColumn(0, "Time", wxLIST_FORMAT_LEFT, tw("00:00"));
  commands_->InsertColumn(1, "Ticker", wxLIST_FORMAT_LEFT, tw("WWWW"));
  commands_->InsertColumn(2, "Action", wxLIST_FORMAT_LEFT, tw("cancel_buys"));
  commands_->InsertColumn(3, "Status", wxLIST_FORMAT_LEFT, 240);
  s->Add(commands_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);
  human_note_ = new wxStaticText(this, wxID_ANY, "");
  human_note_->SetForegroundColour(pal.warn);
  human_note_->SetFont(UiFont(8));
  s->Add(human_note_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);

  busy_ = new wxStaticText(this, wxID_ANY, "");
  busy_->SetForegroundColour(pal.warn);
  s->Add(busy_, 0, wxEXPAND | wxALL, 8);
  log_ = new wxTextCtrl(this, wxID_ANY, "", wxDefaultPosition, wxSize(-1, 120),
                        wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxTE_WORDWRAP);
  log_->SetFont(UiFont(8.5));
  s->Add(log_, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 8);
  wxStaticText *note = new wxStaticText(this, wxID_ANY,
    wxString::FromUTF8("Runs " + home_ + "/automate/osa_trader.sh"));
  note->SetForegroundColour(pal.muted);
  note->SetFont(UiFont(8));
  note->Wrap(WrapWidth());
  s->Add(note, 0, wxLEFT | wxRIGHT | wxBOTTOM, 8);
  SetSizer(s);

  retry_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { Run(); });
  Bind(wxEVT_END_PROCESS, &TraderControlPanel::OnEnd, this);
  UpdateState();
}

void TraderControlPanel::UpdateState()
{
  std::string mode = mode_();
  KillFile m = ReadKillFile(BrokerOwnDir(root_, api_) + "/KILL_" + mode), a = ReadKillFile(root_ + "/trading/KILL");
  const Broker *b = FindBroker(api_);
  std::string who = (b ? std::string(b->title) : api_) + " " + mode;
  bool framework = b && !b->built && mode != "dry_run";   // a framework still runs dry runs
  wxString mt = wxString::FromUTF8(who + ": " + (framework ? "framework only (not built yet)" : m.Text())), at = wxString::FromUTF8(a.Text());
  if(mode_kill_->GetLabel() != mt) { mode_kill_->SetLabel(mt); mode_kill_->Wrap(WrapWidth()); }
  if(all_kill_->GetLabel() != at) { all_kill_->SetLabel(at); all_kill_->Wrap(WrapWidth()); }
  mode_kill_->SetForegroundColour(m.present ? pal.down : pal.up);
  all_kill_->SetForegroundColour(a.present ? pal.down : pal.up);

  human_ok_ = TraderHasHumanControls(home_);
  nlohmann::json doc = LoadHumanControls(HumanPath(), Today());
  const char *names[4] = { "all", "pre", "regular", "post" };
  for(int i = 0; i < 4; i++) {
    bool on = doc["pause_entries"].value(names[i], false);
    if(pause_[i]->GetValue() != on) pause_[i]->SetValue(on);
    pause_[i]->Enable(human_ok_);
  }
  wxString hs = wxString::FromUTF8(HumanSummary(doc));
  if(human_state_->GetLabel() != hs) { human_state_->SetLabel(hs); human_state_->Wrap(WrapWidth()); }
  wxString note = human_ok_ ? wxString() :
    wxString::FromUTF8("Not read by the installed trader yet:\nneeds branch human-controls.");
  if(human_note_->GetLabel() != note) { human_note_->SetLabel(note); human_note_->Wrap(WrapWidth()); }
  Layout();
}

std::string TraderControlPanel::HumanPath() const
{
  return HumanDir(root_, api_, mode_());
}

bool TraderControlPanel::Confirm(const std::string &title, const std::string &what)
{
  std::string mode = mode_();
  std::string text = title + "\n\nAccount: " + (mode == "live" ? "LIVE (real money)" : mode) + "\n\n" + what +
                     "\n\nThe trader reads it in its next pass (about 30 s while something is held or working, "
                     "else the next 5 minute cycle).\nFile: " + HumanPath();
  wxMessageDialog dlg(this, wxString::FromUTF8(text), "Confirm human control", wxYES_NO | wxNO_DEFAULT |
                      (mode == "live" ? wxICON_WARNING : wxICON_QUESTION));
  dlg.SetYesNoLabels("Apply", "Cancel");
  return dlg.ShowModal() == wxID_YES;
}

void TraderControlPanel::SetPause(const char *session, bool on)
{
  std::string which = std::string(session) == "all" ? "all sessions" : std::string("the ") + session + " session";
  std::string what = on ? "No new entries in " + which + " today. Working buys, held positions and exits are left alone."
                        : "New entries in " + which + " allowed again (within the trader's own limits).";
  if(!human_ok_ || !Confirm(on ? "Pause new entries" : "Resume new entries", what)) { UpdateState(); return; }
  nlohmann::json doc = LoadHumanControls(HumanPath(), Today());
  doc["pause_entries"][session] = on;
  std::string reason = reason_->GetValue().ToStdString();
  if(on && !reason.empty()) doc["pause_entries"]["reason"] = reason;
  std::string error;
  bool ok = SaveHumanControls(HumanPath(), doc, error);
  RecordHuman(on ? "pause_entries" : "resume_entries", "", session, ok);
  Log(NowIso().substr(11) + "  " + (on ? "pause " : "resume ") + which + (ok ? "" : ": " + error), ok ? pal.up : pal.down);
  UpdateState();
}

void TraderControlPanel::SetTicker(const std::string &ticker, const char *key, const nlohmann::json &value,
                                   const std::string &what)
{
  if(!human_ok_ || !Confirm(ticker + ": " + what, what + " (today only; never more size or a looser limit).")) return;
  nlohmann::json doc = LoadHumanControls(HumanPath(), Today());
  nlohmann::json &t = doc["tickers"][ticker];
  if(!t.is_object()) t = nlohmann::json::object();
  t[key] = value;
  std::string reason = reason_->GetValue().ToStdString();
  if(!reason.empty()) t["reason"] = reason;
  // a ticker back at its defaults leaves the file
  if(!t.value("block", false) && t.value("size_factor", 1.0) >= 1 && t.value("buy_offset_pct", 0.0) == 0)
    doc["tickers"].erase(ticker);
  std::string error;
  bool ok = SaveHumanControls(HumanPath(), doc, error);
  RecordHuman(std::string("set_") + key, ticker, value.dump(), ok);
  Log(NowIso().substr(11) + "  " + ticker + ": " + what + (ok ? "" : ": " + error), ok ? pal.up : pal.down);
  UpdateState();
}

void TraderControlPanel::Command(const std::string &ticker, const std::string &action, const std::string &what,
                                 const nlohmann::json &extra)
{
  std::string title = action;
  for(char &c : title) if(c == '_') c = ' ';
  if(!human_ok_ || !Confirm(ticker + ": " + title, what)) return;
  std::string id, error;
  bool ok = WriteHumanCommand(HumanPath(), ticker, action, reason_->GetValue().ToStdString(), id, error, extra);
  RecordHuman(action, ticker, id, ok);
  if(ok) sent_.push_back({ id, ticker, action, NowIso() });
  Log(NowIso().substr(11) + "  " + ticker + ": " + action + (ok ? " sent, waiting for the trader (" + id + ")" : ": " + error),
      ok ? pal.text2 : pal.down);
}

void TraderControlPanel::TickerMenu(wxWindow *at, const Lane &lane)
{
  const std::string ticker = lane.ticker;
  bool held = lane.Held() > 0, working_buys = lane.WorkingBuys() > 0;
  nlohmann::json doc = LoadHumanControls(HumanPath(), Today());
  nlohmann::json t = doc["tickers"].contains(ticker) ? doc["tickers"][ticker] : nlohmann::json::object();
  bool blocked = t.value("block", false);
  double size = t.value("size_factor", 1.0), offset = t.value("buy_offset_pct", 0.0);
  wxMenu menu;
  wxMenuItem *title = menu.Append(wxID_ANY, wxString::FromUTF8(ticker + (human_ok_ ? "" : " (trader update needed)")));
  title->Enable(false);
  menu.AppendSeparator();
  int id = 1000;
  std::vector<std::function<void()>> acts;
  // the chart trading view of the ticker (osa_manual_trade --view=chart): opens it, nothing is sent from here
  if(!ChartTradeArgv(ticker).empty()) {
    menu.Append(id++, wxString::FromUTF8("Chart trade " + ticker + " (manual order window, chart only)"));
    std::string mode = mode_ ? mode_() : std::string("paper"), root = core_.empty() ? root_ : std::string();
    acts.push_back([=]() { OpenChartTrade(ticker, "", "", mode, root); });
    menu.AppendSeparator();
  }
  auto add = [&](wxMenu &m, const std::string &label, bool enable, std::function<void()> f) {
    wxMenuItem *item = m.Append(id++, wxString::FromUTF8(label));
    item->Enable(enable && human_ok_);
    acts.push_back(f);
  };
  add(menu, blocked ? "Unblock new entries" : "Block new entries today", true, [=]() {
    SetTicker(ticker, "block", !blocked, blocked ? "allow new entries again" : "no new entry today"); });
  wxMenu *sizes = new wxMenu, *offsets = new wxMenu;
  for(double f : { 0.75, 0.5, 0.25 }) {
    add(*sizes, Fmt("x%.2g", f) + (size == f ? "  (now)" : ""), size != f, [=]() {
      SetTicker(ticker, "size_factor", f, "new entries sized " + Fmt("x%.2g", f)); });
  }
  add(*sizes, "back to full size", size < 1, [=]() { SetTicker(ticker, "size_factor", 1.0, "new entries at full size"); });
  for(double o : { -0.5, -1.0, -2.0 }) {
    add(*offsets, Fmt("%.1f%%", o) + (offset == o ? "  (now)" : ""), offset != o, [=]() {
      SetTicker(ticker, "buy_offset_pct", o, "new entry buys priced " + Fmt("%.1f%%", o) + " lower"); });
  }
  add(*offsets, "back to the trader's price", offset != 0, [=]() {
    SetTicker(ticker, "buy_offset_pct", 0.0, "new entry buys at the trader's price"); });
  menu.AppendSubMenu(sizes, "Size new entries down");
  menu.AppendSubMenu(offsets, "Buy lower");
  menu.AppendSeparator();

  // One order at a time: every working entry buy (pending), and the held trade's stop
  for(const Order &o : lane.orders) {
    if(o.side != "BUY" || o.purpose != "entry" || !o.Working()) continue;
    wxMenu *om = new wxMenu;
    std::string cid = o.client_order_id, leg = o.leg;
    double limit = o.limit_price;
    add(*om, "Cancel this buy", true, [=]() {
      Command(ticker, "cancel_order", "Cancels the pending buy " + leg + " (" + Fmt("%.0f", o.quantity) + " @ " +
              Fmt("%.2f", limit) + "). The other orders stay.", { {"order", cid} }); });
    add(*om, "Reprice lower...", o.order_type == "LIMIT", [=]() {
      wxString v = wxGetTextFromUser(wxString::FromUTF8("New limit for " + leg + " (under " + Fmt("%.2f", limit) + "):"),
                                     "Reprice buy", wxString::FromUTF8(Fmt("%.2f", limit * 0.99)), at);
      double p = 0;
      if(v.empty() || !v.ToDouble(&p)) return;
      if(p <= 0 || p >= limit) { wxMessageBox("A buy only moves lower.", "Reprice buy"); return; }
      Command(ticker, "reprice_buy", "Moves the pending buy " + leg + " from " + Fmt("%.2f", limit) + " to " +
              Fmt("%.2f", p) + ".", { {"order", cid}, {"price", p} }); });
    menu.AppendSubMenu(om, wxString::FromUTF8("Pending " + leg + ": buy " + Fmt("%.0f", o.quantity) + " @ " +
                                             Fmt("%.2f", limit)));
  }
  if(held) {
    double stop = 0;
    for(const Order &o : lane.orders) if(o.order_type == "STOP_LOSS" && o.Working()) stop = std::max(stop, o.stop_price);
    auto it = lane.levels.find("Stop_Exit");
    if(stop <= 0 && it != lane.levels.end()) stop = it->second;
    double last = lane.last_price;
    add(menu, "Raise the stop... (now " + Fmt("%.2f", stop) + (last > 0 ? ", last " + Fmt("%.2f", last) : "") + ")", true, [=]() {
      wxString v = wxGetTextFromUser(wxString::FromUTF8("New stop for " + ticker + " (above " + Fmt("%.2f", stop) +
                                     (last > 0 ? ", under the last " + Fmt("%.2f", last) : "") + "):"), "Raise stop",
                                     wxString::FromUTF8(Fmt("%.2f", last > 0 ? (stop + last) / 2 : stop * 1.01)), at);
      double p = 0;
      if(v.empty() || !v.ToDouble(&p)) return;
      if(p <= stop || (last > 0 && p >= last)) { wxMessageBox("A stop only moves up, and stays under the last price.", "Raise stop"); return; }
      Command(ticker, "raise_stop", "Raises the stop from " + Fmt("%.2f", stop) + " to " + Fmt("%.2f", p) +
              " (the resting stop orders are replaced; the watched stop moves too).", { {"price", p} }); });
  }
  menu.AppendSeparator();
  add(menu, "Cancel working buys", working_buys, [=]() {
    Command(ticker, "cancel_buys", "Cancels the ticker's working entry buys now. It is not entered again today."); });
  add(menu, "Sell now", held, [=]() {
    Command(ticker, "sell_now", "Cancels the ticker's orders and sells what the trader holds with a marketable limit "
                                "order, kept marketable until it fills. Shares the trader did not buy are never sold."); });
  int chosen = at->GetPopupMenuSelectionFromUser(menu);
  if(chosen >= 1000 && chosen < 1000 + (int)acts.size()) acts[(size_t)(chosen - 1000)]();
}

void TraderControlPanel::UpdateCommands(const std::vector<TraderEvent> &events)
{
  struct Row { std::string time, ticker, action, status; int order; };
  std::map<std::string, Row> rows;
  int n = 0;
  for(const auto &s : sent_) rows[s[0]] = { s[3].substr(11, 5), s[1], s[2], "sent, waiting for the trader", n++ };
  for(const TraderEvent &ev : events) {
    if(ev.event != "human") continue;
    std::string id = JStr(ev.data, "id"), status = JStr(ev.data, "status"), result = JStr(ev.data, "result");
    Row &r = rows[id];
    if(r.ticker.empty()) { r = { ev.time.size() >= 16 ? ev.time.substr(11, 5) : ev.time, ev.ticker, JStr(ev.data, "action"), "", n++ }; }
    r.status = status == "started" ? "started (working)" : status + (result.empty() ? "" : ": " + result);
  }
  std::vector<Row> list;
  for(auto &kv : rows) list.push_back(kv.second);
  std::sort(list.begin(), list.end(), [](const Row &a, const Row &b) { return a.order > b.order; });   // newest first
  commands_->Freeze();
  commands_->DeleteAllItems();
  long i = 0;
  for(const Row &r : list) {
    long item = commands_->InsertItem(i++, wxString::FromUTF8(r.time));
    commands_->SetItem(item, 1, wxString::FromUTF8(r.ticker));
    commands_->SetItem(item, 2, wxString::FromUTF8(r.action));
    commands_->SetItem(item, 3, wxString::FromUTF8(r.status));
    bool done = r.status.compare(0, 4, "done") == 0, expired = r.status.compare(0, 7, "expired") == 0;
    commands_->SetItemTextColour(item, done ? pal.up : (expired ? pal.down : pal.warn));
  }
  if(list.empty()) commands_->InsertItem(0, "none");
  commands_->Thaw();
}

void TraderControlPanel::RecordHuman(const std::string &action, const std::string &ticker, const std::string &detail,
                                     bool ok)
{
  json j = { {"time", NowIso()}, {"action", action}, {"mode", mode_()}, {"ticker", ticker}, {"detail", detail},
             {"reason", reason_->GetValue().ToStdString()}, {"rc", ok ? 0 : 1}, {"file", HumanPath()},
             {"user", getenv("USER") ? getenv("USER") : ""} };
  AppendHumanAction(root_, j);           // db/monitor/human_actions.jsonl, else the old var/osa_monitor one
}

void TraderControlPanel::Log(const std::string &line, const wxColour &c)
{
  if(c.IsOk()) log_->SetDefaultStyle(wxTextAttr(c));
  else log_->SetDefaultStyle(wxTextAttr(pal.text2));
  log_->AppendText(wxString::FromUTF8(line + "\n"));
}

bool TraderControlPanel::TestRun(size_t i)
{
  if(i >= actions_.size() || mode_() != "dry_run" || home_ == DefaultOsaHome()) return false;
  Ask(actions_[i], true);
  return true;
}

void TraderControlPanel::Ask(const Action &a, bool confirmed)
{
  if(process_ || retry_.IsRunning()) return;
  std::string mode = mode_();
  std::string reason = reason_->GetValue().ToStdString();
  if(a.needs_reason && reason.empty()) reason = "monitor";
  reason = "human: " + reason;
  std::string script = home_ + "/automate/osa_trader.sh";
  std::error_code ec;
  if(!std::filesystem::exists(script, ec)) {
    wxMessageBox(wxString::FromUTF8("The trader script is not there:\n" + script), "OSA trader control", wxICON_ERROR);
    return;
  }
  argv_ = { script };
  std::string shown = script;
  bool uses_mode = false;
  for(const std::string &arg : a.args) if(arg == "@MODE") uses_mode = true;
  std::vector<std::string> args = a.args;
  if(uses_mode && api_ != "webull") args.insert(args.begin() + 1, { "--api", api_ });   // the broker's own switches
  if(!core_.empty()) args.insert(args.begin() + 1, { "--core", core_ });   // a dev core's own root and switches
  for(const std::string &arg : args) {
    std::string v = arg == "@MODE" ? mode : (arg == "@REASON" ? reason : arg);
    argv_.push_back(v);
    shown += " " + (v.find(' ') != std::string::npos ? "\"" + v + "\"" : v);
  }
  const Broker *b = FindBroker(api_);
  std::string target = (core_.empty() ? std::string() : "core " + core_ + ": ") +
                       (uses_mode ? std::string(b ? b->title : api_.c_str()) + " " + (mode == "live" ? "LIVE (real money)" : mode)
                                  : "every mode of every broker");
  std::string text = a.label + "\n\nAccount: " + target + "\n\n" + a.what + "\n\nCommand:\n" + shown;
  wxMessageDialog dlg(this, wxString::FromUTF8(text), "Confirm trader action", wxYES_NO | wxNO_DEFAULT |
                      (mode == "live" && uses_mode ? wxICON_WARNING : wxICON_QUESTION));
  dlg.SetYesNoLabels("Run it", "Cancel");
  if(!confirmed && dlg.ShowModal() != wxID_YES) return;
  action_label_ = a.label; action_mode_ = uses_mode ? mode : "all"; action_reason_ = a.needs_reason ? reason : "";
  tries_ = 0;
  Log(NowIso().substr(11) + "  " + a.label + " (" + target + ")", pal.text);
  Run();
}

void TraderControlPanel::Run()
{
  tries_++;
  for(wxButton *b : buttons_) b->Disable();
  busy_->SetLabel(tries_ == 1 ? "running..." : wxString::Format("a trader run holds the lock: try %d", tries_));
  std::vector<const char *> argv;
  for(const std::string &s : argv_) argv.push_back(s.c_str());
  argv.push_back(nullptr);
  process_ = new wxProcess(this);
  process_->Redirect();
  long pid = wxExecute(argv.data(), wxEXEC_ASYNC, process_);
  if(pid <= 0) {
    delete process_; process_ = nullptr;
    Log("ERROR - could not start " + argv_[0], pal.down);
    busy_->SetLabel("");
    for(wxButton *b : buttons_) b->Enable();
  }
}

static std::string ReadAll(wxInputStream *in)
{
  std::string out;
  if(!in) return out;
  char buf[4096];
  while(in->CanRead() || !in->Eof()) {
    in->Read(buf, sizeof(buf));
    size_t n = in->LastRead();
    if(n == 0) break;
    out.append(buf, n);
  }
  return out;
}

void TraderControlPanel::OnEnd(wxProcessEvent &e)
{
  if(!process_) return;
  std::string out = ReadAll(process_->GetInputStream()), err = ReadAll(process_->GetErrorStream());
  int rc = e.GetExitCode();
  delete process_;
  process_ = nullptr;
  if(out.find(LOCK_BUSY) != std::string::npos && tries_ < MAX_TRIES) {
    retry_.StartOnce(RETRY_MS);
    return;
  }
  busy_->SetLabel("");
  for(wxButton *b : buttons_) b->Enable();
  std::string text = out;
  // The trader logs to stderr too: keep its warnings and errors
  std::istringstream es(err);
  for(std::string line; std::getline(es, line);) {
    if(line.find("WARNING") != std::string::npos || line.find("ERROR") != std::string::npos) text += line + "\n";
  }
  while(!text.empty() && (text.back() == '\n' || text.back() == ' ')) text.pop_back();
  if(out.find(LOCK_BUSY) != std::string::npos) text = "gave up: the lock was busy for " + std::to_string(MAX_TRIES * RETRY_MS / 1000) + " s";
  Log((rc == 0 ? "done: " : "rc " + std::to_string(rc) + ": ") + (text.empty() ? "(no output)" : text), rc == 0 ? pal.up : pal.down);
  Record(rc, text);
  UpdateState();
  if(on_done) on_done();
}

void TraderControlPanel::Record(int rc, const std::string &output)
{
  json j = { {"time", NowIso()}, {"action", action_label_}, {"mode", action_mode_}, {"reason", action_reason_},
             {"command", argv_}, {"rc", rc}, {"output", output.substr(0, 2000)}, {"tries", tries_},
             {"user", getenv("USER") ? getenv("USER") : ""} };
  AppendHumanAction(root_, j);           // db/monitor/human_actions.jsonl, else the old var/osa_monitor one
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
