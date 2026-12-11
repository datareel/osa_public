// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 11/30/2026
// Date Last Modified: 11/30/2026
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

The TAM / FAM manual trade window (personal 11/30/2026: "we need to code manual traders for TAM and FAM"): the owner's
own buys and sells in a dev hold core's virtual account (the personal TAM / FAM cores). The window has no ticket logic
of its own: automate/osa_hold_manual.py writes the tickets (buy / sell / cancel) and reads the view (status, quote);
the hold trader (cpp/osa_trader/hold_trader.h) places and manages them on its passes. Virtual only: holds are never
paper or live. Buy with no stop and no target = buy and hold.

  osa_hold_manual_trade [--model=tam|fam] [--core=NAME] [--ticker=SYM] [--osa-home=DIR] [--data=DIR] [--dark]

NOTICE: Rules based automation from public market data. It is not financial advice.
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/spinctrl.h>
#include <wx/tokenzr.h>

#include <stdlib.h>

#include <algorithm>
#include <filesystem>
#include <iostream>
#include <map>
#include <string>
#include <vector>

#include "command_runner.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "1.0";
const char *ProgramDescription = "OSA TAM / FAM manual trades (C++)";

struct Options {
  std::string model = "tam", core = "personal", ticker;
  std::string osa_home = DefaultOsaHome();
  std::string data = DefaultDataRoot();
  bool dark = false;
  std::string snapshot;      // --snapshot=FILE: tests: save the window as a PNG after 10 s and quit
};
static Options options;

static std::vector<std::string> Manual(const std::vector<std::string> &args)
{
  std::vector<std::string> argv{ "env", "OSAdata=" + options.data, "python3", options.osa_home + "/automate/osa_hold_manual.py" };
  argv.insert(argv.end(), args.begin(), args.end());
  return argv;
}

static json JsonOf(const std::string &out)
{
  size_t b = out.find('{');
  if(b == std::string::npos) return json();
  json j = json::parse(out.substr(b), nullptr, false);
  return j.is_discarded() ? json() : j;
}

static std::string Upper(std::string s)
{
  for(char &c : s) c = (char)toupper((unsigned char)c);
  s.erase(std::remove_if(s.begin(), s.end(), [](char c) { return isspace((unsigned char)c); }), s.end());
  return s;
}

static bool Number(const wxString &s, double &v)
{
  std::string t = s.ToStdString();
  if(t.empty()) return false;
  char *end = nullptr;
  v = strtod(t.c_str(), &end);
  return end && *end == '\0' && v > 0;
}

// the dev hold cores of a model: the folders under <data>/cores/hold/<model>
static std::vector<std::string> Cores(const std::string &model)
{
  std::vector<std::string> out;
  std::error_code ec;
  for(std::filesystem::directory_iterator it(options.data + "/cores/hold/" + model, ec), end; !ec && it != end; it.increment(ec))
    if(it->is_directory(ec)) out.push_back(it->path().filename().string());
  std::sort(out.begin(), out.end());
  return out;
}

class HoldManualFrame : public wxFrame {
public:
  HoldManualFrame() : wxFrame(nullptr, wxID_ANY, "OSA TAM / FAM manual trades") {
    SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);

    // the header: model, core, the virtual banner
    wxBoxSizer *head = new wxBoxSizer(wxHORIZONTAL);
    head->Add(Label(root, "Model"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 6);
    model_ = new wxChoice(root, wxID_ANY);
    model_->Append("TAM");
    model_->Append("FAM");
    model_->SetSelection(options.model == "fam" ? 1 : 0);
    head->Add(model_, 0, wxRIGHT, 16);
    head->Add(Label(root, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 6);
    core_ = new wxChoice(root, wxID_ANY);
    head->Add(core_, 0, wxRIGHT, 16);
    wxStaticText *banner = new wxStaticText(root, wxID_ANY, "VIRTUAL: no real money (holds are never paper or live)");
    banner->SetForegroundColour(pal.text2);
    head->Add(banner, 1, wxALIGN_CENTER_VERTICAL);
    wxButton *refresh = new wxButton(root, wxID_ANY, "Refresh");
    head->Add(refresh, 0);
    top->Add(head, 0, wxEXPAND | wxALL, 10);

    wxBoxSizer *body = new wxBoxSizer(wxHORIZONTAL);
    // the order ticket
    wxPanel *ticket = new wxPanel(root);
    ticket->SetBackgroundColour(pal.surface);
    wxBoxSizer *ts = new wxBoxSizer(wxVERTICAL);
    side_ = new wxNotebook(ticket, wxID_ANY);
    side_->AddPage(new wxPanel(side_), "Buy");
    side_->AddPage(new wxPanel(side_), "Sell");
    ts->Add(side_, 0, wxEXPAND | wxALL, 8);
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 8, 10);
    g->AddGrowableCol(1);
    g->Add(Label(ticket, "Symbol"), 0, wxALIGN_CENTER_VERTICAL);
    wxBoxSizer *sym = new wxBoxSizer(wxHORIZONTAL);
    ticker_ = new wxTextCtrl(ticket, wxID_ANY, options.ticker, wxDefaultPosition, wxSize(110, -1), wxTE_PROCESS_ENTER);
    sym->Add(ticker_, 0, wxRIGHT, 6);
    wxButton *quote = new wxButton(ticket, wxID_ANY, "Quote");
    sym->Add(quote, 0, wxRIGHT, 10);
    last_ = new wxStaticText(ticket, wxID_ANY, "--");
    last_->SetFont(UiFont(16, true));
    last_->SetForegroundColour(pal.text);
    sym->Add(last_, 0, wxALIGN_CENTER_VERTICAL);
    g->Add(sym, 1, wxEXPAND);
    g->Add(Label(ticket, "Shares"), 0, wxALIGN_CENTER_VERTICAL);
    shares_ = new wxSpinCtrl(ticket, wxID_ANY, "100", wxDefaultPosition, wxSize(170, -1), wxSP_ARROW_KEYS, 1, 10000000, 100);
    g->Add(shares_, 0);
    g->Add(Label(ticket, "Limit price"), 0, wxALIGN_CENTER_VERTICAL);
    limit_ = new wxTextCtrl(ticket, wxID_ANY, "", wxDefaultPosition, wxSize(130, -1));
    g->Add(limit_, 0);
    g->Add(Label(ticket, "Stop (optional)"), 0, wxALIGN_CENTER_VERTICAL);
    stop_ = new wxTextCtrl(ticket, wxID_ANY, "", wxDefaultPosition, wxSize(130, -1));
    g->Add(stop_, 0);
    g->Add(Label(ticket, "Sell targets (optional)"), 0, wxALIGN_CENTER_VERTICAL);
    targets_ = new wxTextCtrl(ticket, wxID_ANY, "", wxDefaultPosition, wxSize(200, -1));
    targets_->SetHint("e.g. 55, 60");
    g->Add(targets_, 0);
    g->Add(Label(ticket, "Buy by (trading days)"), 0, wxALIGN_CENTER_VERTICAL);
    days_ = new wxSpinCtrl(ticket, wxID_ANY, "5", wxDefaultPosition, wxSize(170, -1), wxSP_ARROW_KEYS, 1, 60, 5);
    g->Add(days_, 0);
    ts->Add(g, 0, wxEXPAND | wxLEFT | wxRIGHT, 12);
    estimate_ = new wxStaticText(ticket, wxID_ANY, "");
    estimate_->SetForegroundColour(pal.text2);
    ts->Add(estimate_, 0, wxALL, 12);
    order_ = new wxButton(ticket, wxID_ANY, "Buy", wxDefaultPosition, wxSize(-1, 40));
    order_->SetFont(UiFont(12, true));
    ts->Add(order_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 12);
    wxStaticText *help = new wxStaticText(ticket, wxID_ANY,
      "No stop and no target = buy and hold: it sells only on your Sell.\n"
      "Sell sells every share of your ticket at market on the trader's next pass.\n"
      "The trader works the tickets on its passes (every hour in the session).");
    help->SetForegroundColour(pal.muted);
    ts->Add(help, 0, wxALL, 12);
    ticket->SetSizer(ts);
    body->Add(ticket, 0, wxEXPAND | wxRIGHT, 10);

    // the account: cash, positions, tickets
    wxBoxSizer *rs = new wxBoxSizer(wxVERTICAL);
    account_ = new wxStaticText(root, wxID_ANY, "account not read yet");
    account_->SetForegroundColour(pal.text2);
    rs->Add(account_, 0, wxBOTTOM, 6);
    rs->Add(Label(root, "Positions"), 0, wxBOTTOM, 4);
    positions_ = new wxListCtrl(root, wxID_ANY, wxDefaultPosition, wxSize(560, 170), wxLC_REPORT | wxLC_SINGLE_SEL);
    const char *pc[] = { "Symbol", "Shares", "Cost", "Average", "Last", "P/L", "Kind" };
    int pw[] = { 80, 70, 90, 80, 80, 90, 70 };
    for(int i = 0; i < 7; i++) positions_->InsertColumn(i, pc[i], i ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT, pw[i]);
    rs->Add(positions_, 1, wxEXPAND | wxBOTTOM, 8);
    rs->Add(Label(root, "Manual tickets"), 0, wxBOTTOM, 4);
    tickets_ = new wxListCtrl(root, wxID_ANY, wxDefaultPosition, wxSize(560, 170), wxLC_REPORT | wxLC_SINGLE_SEL);
    const char *tc[] = { "Symbol", "Shares", "Limit", "Stop", "Targets", "Buy by", "Status" };
    int tw[] = { 70, 60, 70, 65, 110, 90, 190 };
    for(int i = 0; i < 7; i++) tickets_->InsertColumn(i, tc[i], wxLIST_FORMAT_LEFT, tw[i]);
    rs->Add(tickets_, 1, wxEXPAND | wxBOTTOM, 8);
    wxBoxSizer *acts = new wxBoxSizer(wxHORIZONTAL);
    wxButton *sell = new wxButton(root, wxID_ANY, "Sell selected position");
    wxButton *cancel = new wxButton(root, wxID_ANY, "Cancel selected ticket");
    acts->Add(sell, 0, wxRIGHT, 8);
    acts->Add(cancel, 0);
    rs->Add(acts, 0);
    body->Add(rs, 1, wxEXPAND);
    top->Add(body, 1, wxEXPAND | wxLEFT | wxRIGHT, 10);
    status_ = new wxStaticText(root, wxID_ANY, "");
    status_->SetForegroundColour(pal.muted);
    top->Add(status_, 0, wxALL, 10);
    root->SetSizer(top);

    model_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { FillCores(); Refresh(); });
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Refresh(); });
    refresh->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Refresh(); });
    quote->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Quote(); });
    ticker_->Bind(wxEVT_TEXT_ENTER, [this](wxCommandEvent &) { Quote(); });
    side_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &) { SideChanged(); });
    for(wxWindow *w : std::vector<wxWindow *>{ limit_, stop_, targets_ }) w->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { Estimate(); });
    shares_->Bind(wxEVT_SPINCTRL, [this](wxSpinEvent &) { Estimate(); });
    order_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Order(); });
    sell->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { SellSelected(); });
    cancel->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { CancelSelected(); });
    positions_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &) { SellSelected(); });
    timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { Refresh(); });
    timer_.Start(60000);

    FillCores();
    SideChanged();
    OpenSize(this, wxSize(1080, 640));
    Refresh();
    if(!options.ticker.empty()) Quote();
    if(!options.snapshot.empty()) {
      snap_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) {
        wxClientDC src(this);
        wxSize sz = GetClientSize();
        wxBitmap bmp(sz.x, sz.y);
        wxMemoryDC mem(bmp);
        mem.Blit(0, 0, sz.x, sz.y, &src, 0, 0);
        mem.SelectObject(wxNullBitmap);
        bmp.SaveFile(options.snapshot, wxBITMAP_TYPE_PNG);
        Close(true);
      });
      snap_.StartOnce(10000);
    }
  }

private:
  wxStaticText *Label(wxWindow *p, const wxString &s) {
    wxStaticText *t = new wxStaticText(p, wxID_ANY, s);
    t->SetForegroundColour(pal.text);
    return t;
  }
  std::string Model() const { return model_->GetSelection() == 1 ? "fam" : "tam"; }
  std::string Core() const { return core_->GetSelection() >= 0 ? core_->GetStringSelection().ToStdString() : ""; }
  bool Buying() const { return side_->GetSelection() == 0; }
  void Say(const std::string &s) { status_->SetLabel(wxString::FromUTF8(s)); }

  void FillCores() {
    std::string keep = Core().empty() ? options.core : Core();
    core_->Clear();
    for(const auto &c : Cores(Model())) if(c != "main") core_->Append(c);
    int i = core_->FindString(keep);
    core_->SetSelection(i != wxNOT_FOUND ? i : (core_->GetCount() ? 0 : -1));
  }

  void SideChanged() {
    bool buy = Buying();
    order_->SetLabel(buy ? "Buy" : "Sell");
    order_->SetBackgroundColour(buy ? pal.buy : pal.sell);
    order_->SetForegroundColour(*wxWHITE);
    for(wxWindow *w : std::vector<wxWindow *>{ shares_, limit_, stop_, targets_, days_ }) w->Enable(buy);
    Estimate();
  }

  void Estimate() {
    double limit = 0, stop = 0;
    if(!Buying()) { estimate_->SetLabel("Sell: every share of the symbol's open manual ticket, at market"); return; }
    if(!Number(limit_->GetValue(), limit)) { estimate_->SetLabel("Enter a limit price"); return; }
    double cost = limit * shares_->GetValue();
    std::string s = "Estimated cost " + Money(cost);
    if(Number(stop_->GetValue(), stop) && stop < limit) s += "   risk to the stop " + Money((limit - stop) * shares_->GetValue());
    if(stop_->GetValue().IsEmpty() && targets_->GetValue().IsEmpty()) s += "   (buy and hold)";
    estimate_->SetLabel(wxString::FromUTF8(s));
  }

  void Refresh() {
    std::string m = Model(), c = Core();
    if(c.empty()) { account_->SetLabel("no dev " + m + " core: osa_hold_core.sh init " + m + " NAME"); return; }
    Say("reading the " + m + " " + c + " account ...");
    runner_.Run(Manual({ "status", m, c }), "", [this, m, c](int rc, const std::string &out, const std::string &err) {
      if(m != Model() || c != Core()) return;
      json v = JsonOf(out);
      if(!v.is_object()) { Say("not read (exit " + std::to_string(rc) + "): " + (err.empty() ? out : err)); return; }
      view_ = v;
      Fill();
      for(const auto &p : v.value("positions", json::array()))      // the held symbols' last prices for the P/L
        if(!quotes_.count(JStr(p, "ticker"))) QuoteOnly(JStr(p, "ticker"));
      Say("read at " + JStr(v, "time").substr(11, 5) + " ET");
    });
  }

  void Fill() {
    double cash = JNum(view_, "cash", -1), held = 0;
    positions_->DeleteAllItems();
    long row = 0;
    for(const auto &p : view_.value("positions", json::array())) {
      long long sh = p.value("shares", 0LL);
      std::string tk = JStr(p, "ticker");
      double cost = JNum(p, "cost"), last = quotes_.count(tk) ? quotes_[tk] : 0;
      held += cost;
      long i = positions_->InsertItem(row++, wxString::FromUTF8(tk));
      positions_->SetItem(i, 1, sh > 0 ? std::to_string(sh) : std::string(JStr(p, "status")));
      positions_->SetItem(i, 2, Money(cost));
      positions_->SetItem(i, 3, sh > 0 ? Fmt("%.2f", cost / sh) : "");
      positions_->SetItem(i, 4, last > 0 ? Fmt("%.2f", last) : "");
      positions_->SetItem(i, 5, last > 0 && sh > 0 ? Money(last * sh - cost, true) : "");
      positions_->SetItem(i, 6, p.value("manual", false) ? "manual" : "plan");
    }
    tickets_->DeleteAllItems();
    row = 0;
    for(const auto &t : view_.value("tickets", json::array())) {
      std::string tg;
      for(const auto &x : t.value("targets", json::array())) tg += (tg.empty() ? "" : ", ") + Fmt("%.2f", JNum(x, "price"));
      double stop = JNum(t, "stop");
      long i = tickets_->InsertItem(row++, wxString::FromUTF8(JStr(t, "product")));
      tickets_->SetItem(i, 1, std::to_string(t.value("shares", 0LL)));
      tickets_->SetItem(i, 2, Fmt("%.2f", JNum(t, "entry_high")));
      tickets_->SetItem(i, 3, stop > 0 ? Fmt("%.2f", stop) : "none");
      tickets_->SetItem(i, 4, tg.empty() ? "none (hold)" : wxString::FromUTF8(tg));
      tickets_->SetItem(i, 5, JStr(t, "entry_by").substr(0, 10));
      std::string st = JStr(t, "status");
      if(t.contains("closed") && !t["closed"].is_null()) { std::string c = JStr(t, "closed").substr(5, 11); if(c.size() > 5) c[5] = ' '; st += " " + c; }
      tickets_->SetItem(i, 6, wxString::FromUTF8(st));
    }
    std::string a = Model() == "fam" ? "FAM " : "TAM ";
    a += Core() + "  virtual account: cash " + (cash >= 0 ? Money(cash) : std::string("(no account yet: the trader makes it on its first pass)")) +
         "   positions at cost " + Money(held);
    account_->SetLabel(wxString::FromUTF8(a));
  }

  void Quote() {
    std::string t = Upper(ticker_->GetValue().ToStdString());
    if(t.empty()) return;
    ticker_->ChangeValue(t);
    last_->SetLabel("...");
    runner_.Run(Manual({ "quote", t }), "", [this, t](int, const std::string &out, const std::string &) {
      json v = JsonOf(out);
      double last = JNum(v, "last");
      if(last > 0) quotes_[t] = last;
      if(Upper(ticker_->GetValue().ToStdString()) != t) return;
      last_->SetLabel(last > 0 ? wxString::FromUTF8(Fmt("%.2f", last)) : wxString("--"));
      last_->GetContainingSizer()->Layout();
      if(last > 0 && limit_->GetValue().IsEmpty()) limit_->ChangeValue(Fmt("%.2f", last));
      Estimate();
      Fill();
    });
  }

  void QuoteOnly(const std::string &t) {
    quotes_[t] = 0;
    runner_.Run(Manual({ "quote", t }), "", [this, t](int, const std::string &out, const std::string &) {
      double last = JNum(JsonOf(out), "last");
      if(last > 0) { quotes_[t] = last; Fill(); }
    });
  }

  void Run(const std::vector<std::string> &args, const std::string &what) {
    Say(what + " ...");
    runner_.Run(Manual(args), "", [this, what](int rc, const std::string &out, const std::string &err) {
      std::string text = out.empty() ? err : out;
      if(rc != 0) Tell(this, "Not done", wxString::FromUTF8(what + ": " + text), MsgKind::error);
      Say(what + (rc == 0 ? ": done. " : ": refused. ") + text.substr(0, 200));
      Refresh();
    });
  }

  void Order() {
    std::string m = Model(), c = Core(), t = Upper(ticker_->GetValue().ToStdString());
    if(c.empty() || t.empty()) { Tell(this, "Order", "Pick a core and enter a symbol", MsgKind::warning); return; }
    if(!Buying()) { Sell(t); return; }
    double limit = 0, stop = 0;
    if(!Number(limit_->GetValue(), limit)) { Tell(this, "Order", "Enter a limit price", MsgKind::warning); return; }
    std::vector<std::string> args{ "buy", m, c, t, std::to_string(shares_->GetValue()), Fmt("%.4f", limit), "--days", std::to_string(days_->GetValue()) };
    std::string desc = "Buy " + std::to_string(shares_->GetValue()) + " " + t + " at " + Fmt("%.2f", limit) + " (" +
                       Money(limit * shares_->GetValue()) + ") in the " + m + " " + c + " virtual account";
    if(!stop_->GetValue().IsEmpty()) {
      if(!Number(stop_->GetValue(), stop) || stop >= limit) { Tell(this, "Order", "The stop must be a price under the limit", MsgKind::warning); return; }
      args.push_back("--stop");
      args.push_back(Fmt("%.4f", stop));
      desc += ", stop " + Fmt("%.2f", stop);
    }
    wxStringTokenizer tk(targets_->GetValue(), ", ");
    std::string tdesc;
    while(tk.HasMoreTokens()) {
      double x = 0;
      wxString s = tk.GetNextToken();
      if(s.IsEmpty()) continue;
      if(!Number(s, x) || x <= limit) { Tell(this, "Order", "Each sell target must be a price over the limit", MsgKind::warning); return; }
      args.push_back("--target");
      args.push_back(Fmt("%.4f", x));
      tdesc += (tdesc.empty() ? "" : ", ") + Fmt("%.2f", x);
    }
    desc += tdesc.empty() ? "" : ", targets " + tdesc;
    if(stop <= 0 && tdesc.empty()) desc += " (buy and hold)";
    if(!Ask(this, "Confirm the buy", wxString::FromUTF8(desc + "?"), "Buy")) return;
    Run(args, "buy " + t);
  }

  void Sell(const std::string &t) {
    if(!Ask(this, "Confirm the sell", wxString::FromUTF8("Sell every share of " + t + " (" + Model() + " " + Core() +
                                                          ") at market on the trader's next pass?"), "Sell"))
      return;
    Run({ "sell", Model(), Core(), t }, "sell " + t);
  }

  void SellSelected() {
    long i = positions_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    if(i < 0) { Tell(this, "Sell", "Select a position first", MsgKind::warning); return; }
    if(positions_->GetItemText(i, 6) != "manual") {
      Tell(this, "Sell", "That position is the model's plan: only your manual positions sell here", MsgKind::warning);
      return;
    }
    Sell(positions_->GetItemText(i).ToStdString());
  }

  void CancelSelected() {
    long i = tickets_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    if(i < 0) { Tell(this, "Cancel", "Select a ticket first", MsgKind::warning); return; }
    std::string t = tickets_->GetItemText(i).ToStdString();
    if(!Ask(this, "Cancel the ticket", wxString::FromUTF8("Cancel the unfilled buy of " + t + "?"), "Cancel ticket")) return;
    Run({ "cancel", Model(), Core(), t }, "cancel " + t);
  }

  wxChoice *model_, *core_;
  wxNotebook *side_;
  wxTextCtrl *ticker_, *limit_, *stop_, *targets_;
  wxSpinCtrl *shares_, *days_;
  wxStaticText *last_, *estimate_, *account_, *status_;
  wxButton *order_;
  wxListCtrl *positions_, *tickets_;
  CommandRunner runner_;
  wxTimer timer_, snap_;
  json view_ = json::object();
  std::map<std::string, double> quotes_;
};

class HoldManualApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    pal.Load();
    HoldManualFrame *f = new HoldManualFrame();
    f->Show();
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(HoldManualApp);

int main(int argc, char **argv)
{
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_hold_manual_trade [--model=tam|fam] [--core=NAME] [--ticker=SYM] [--osa-home=DIR] [--data=DIR] [--dark]\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--model") {
      if(v != "tam" && v != "fam") { std::cerr << "ERROR - --model is tam or fam\n"; return 1; }
      options.model = v;
    }
    else if(a == "--core") options.core = v;
    else if(a == "--ticker") options.ticker = Upper(v);
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--data") options.data = v;
    else if(a == "--dark") options.dark = true;
    else if(a == "--snapshot") options.snapshot = v;
    else { std::cerr << "ERROR - Unknown option " << a << " (--help)\n"; return 1; }
  }
  if(options.dark) setenv("GTK_THEME", "Adwaita:dark", 0);   // the dark trading look (GTK_THEME set by the user wins)
  int one = 1;
  return wxEntry(one, argv);
}
