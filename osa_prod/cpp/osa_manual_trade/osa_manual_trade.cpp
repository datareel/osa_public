// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 11/04/2026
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

osa_manual_trade: the manual trade window in C++ (the Tk one is
python/osa_sip/osa_sip/manual_gui.py). Enter a trade with your own
parameters and the SIP trader places and manages it, outside its limits:

  New trade   buy (scale in: a ladder of limit buys, an optional stop and a
              ladder of sell targets) or sell shares held (scale out). The
              right side shows every order, the cost, the stop's risk and the
              warnings (live, kill switch, session, capital reserve, free
              shares, limits far from the price).
  Tickets     every ticket, what it did (its manual ledger lines); cancel one.
  HALT        (header, red) every live and paper switch of every broker off at
              once (osa_trader.sh halt all --mode all), no confirm, then the
              live trader's kill cancels its working orders and trips the
              live kill switch (KILL_live). To resume live: osa_trader.sh
              unkill --mode live, then the switch with its typed confirm
              (docs/safeguards.md); paper needs only its switch confirm.

The window never talks to the broker. The ticket logic is the trader's own
(broker/manual_form.py, the same as the Tk window): osa_sip_manual_trade.py
check / submit / tickets / history / cancel with JSON, the account through
osa_trader.sh manual-status, and osa_trader.sh manual places a
ticket at once (retried while a cycle holds the trader lock).

  osa_manual_trade [--mode=paper|dry_run|live] [--data=DIR] [--osa-home=DIR]
                   [--ticker=SYM] [--side=long|short] [--view=ticket|chart]

--ticker and --side (osa_news: Buy long / Sell short) only fill the form;
nothing is sent without the Send button and its confirmation. A short
ticket (Sell short) needs a margin account with allow_short: the short
gate of the SIP trader (broker/short_trader.py) refuses a cash account,
and the Sell short tab is greyed with the reason.

View > Chart only (Ctrl+K, --view=chart, 2026-11-04): the candlestick
chart fills the window under a thin bar (ticker, PAPER / VIRTUAL / LIVE,
last price, size, Armed). While Armed, a left click is a buy long limit at
that price (a sell short over the last price), Shift+click or the
right-click menu a sell short limit, a drag an entry at the press and its
stop at the release. A click never sends: it fills the form, the ticket is
checked by osa_sip_manual_trade.py check and the usual confirm dialog
opens; Esc cancels. Armed is off at start and after every confirm dialog;
a click more than the fat-finger limit (10 %) from the last price is
refused.
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/spinctrl.h>
#include <wx/collpane.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/splitter.h>
#include <wx/settings.h>
#include <wx/wrapsizer.h>
#include <wx/config.h>

#include <stdlib.h>

#include <filesystem>
#include <map>
#include <set>
#include <iostream>
#include <string>
#include <vector>

#include "chart_panel.h"
#include "command_runner.h"
#include "trader_control.h"
#include "trader_model.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osamon;

const char *VersionString = "0.12";
const char *ProgramDescription = "OSA manual trades (C++)";

static const char *MODES[4] = { "paper", "dry_run", "live", "virtual" };
const int LOCK_RETRY_MS = 2000, LOCK_TRIES = 60;

struct Options {
  std::string main_root = DefaultDataRoot();   // --data: the main OSA data root (the production core's)
  std::string core;         // the SIP model core ("" = production); root is its data root
  bool production = true;
  std::string root = DefaultDataRoot();
  std::string osa_home = DefaultOsaHome();
  std::string mode = "paper";
  std::string api = "webull";   // the broker the tickets go to (each has its own tickets, profile and switches)
  std::map<std::string, std::string> prefill;   // --prefill=ticker=RUN,first=9.8,... (form fields to start with)
  bool test_send = false;       // tests: send the prefilled ticket without the dialog (dry_run, another checkout)
  bool dark = false;            // --dark: the dark trading look instead of the desktop's light theme
  bool chart_view = false;      // --view=chart: start in the chart only view
  // tests and screenshots of the chart view (dry_run or virtual with another checkout only): start armed,
  // put the crosshair at a price (":shift" = Shift held), click a price once the chart and the account are in
  // (":short" = Shift+click, ":stop=S" = a drag from the price to S)
  bool test_armed = false;
  std::string test_hover, test_click;
};
static Options options;

// The fat-finger limit of a chart click (wxConfig osa_manual_trade/fat_finger_pct), % from the last price
static const double FAT_FINGER_PCT = 10.0;
static const int BARS_POLL_MS = 5000, CHART_ACCOUNT_MS = 60000;

static std::vector<std::string> TraderScript(const std::string &command, const std::string &mode,
                                             const std::vector<std::string> &extra = {})
{
  std::vector<std::string> argv = { options.osa_home + "/automate/osa_trader.sh", command, "--mode", mode };
  if(options.api != "webull") argv.insert(argv.end(), { "--api", options.api });
  if(!options.production) argv.insert(argv.end(), { "--core", options.core });
  argv.insert(argv.end(), extra.begin(), extra.end());
  argv.insert(argv.end(), { "--log-level", "ERROR" });
  return argv;
}

// The ticket tools: osa_prod's C++ trader (automate/osa_trader.sh manual-check / manual-submit / manual-tickets /
// manual-history --ticket ID / manual-cancel --ticket ID), the twins of osa_public's osa_sip_manual_trade.py
static std::vector<std::string> ManualScript(const std::string &command, const std::string &mode,
                                             const std::vector<std::string> &extra = {})
{
  std::vector<std::string> args;
  if(!extra.empty()) args = { "--ticket", extra[0] };
  return TraderScript("manual-" + command, mode, args);
}

// The hot picks CLI (automate/osa_sip_picks.sh -> cpp/bin/osa_sip_picks): a dev core's own picks under its root
static std::vector<std::string> PicksScript(const std::vector<std::string> &args)
{
  std::vector<std::string> argv = { options.osa_home + "/automate/osa_sip_picks.sh", "--data-dir", options.root };
  argv.insert(argv.end(), args.begin(), args.end());
  return argv;
}

// The first line of the output that is a JSON object
static json JsonOf(const std::string &out)
{
  size_t pos = 0;
  while(pos < out.size()) {
    size_t nl = out.find('\n', pos);
    std::string line = out.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
    size_t b = line.find_first_not_of(" \t\r");
    if(b != std::string::npos && (line[b] == '{' || line[b] == '[')) {
      json j = json::parse(line, nullptr, false);
      if(!j.is_discarded()) return j;
    }
    if(nl == std::string::npos) break;
    pos = nl + 1;
  }
  json j = json::parse(out, nullptr, false);
  return j.is_discarded() ? json() : j;
}

static std::string Num2(double v) { return Fmt("%.2f", v); }

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //

// A flat button drawn by hand (GTK themes ignore button colours): the Buy / Sell tabs, the order button,
// the - / + steppers and the quick size buttons
class FlatButton : public wxPanel {
public:
  FlatButton(wxWindow *parent, const wxString &label, const wxColour &fill, const wxSize &size,
             double points = 10, bool bold = true)
    : wxPanel(parent, wxID_ANY, wxDefaultPosition, size), label_(label), fill_(fill), points_(points), bold_(bold) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetFont(UiFont(points_, bold_));
    wxSize t = GetTextExtent(label_);   // never smaller than its label at a large font
    SetMinSize(wxSize(std::max(size.x, t.x + 28), std::max(size.y, t.y + 10)));
    SetCursor(wxCursor(wxCURSOR_HAND));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      wxSize sz = GetClientSize();
      dc.SetPen(*wxTRANSPARENT_PEN);
      dc.SetBrush(wxBrush(GetParent()->GetBackgroundColour()));
      dc.DrawRectangle(0, 0, sz.x, sz.y);
      wxColour fill = !IsEnabled() ? pal.surface2 : (on_ ? fill_ : pal.surface2);
      if(hover_ && IsEnabled()) fill = fill.ChangeLightness(on_ ? 112 : 125);
      dc.SetBrush(wxBrush(fill));
      dc.SetPen(on_ ? *wxTRANSPARENT_PEN : wxPen(pal.border, 1));
      dc.DrawRoundedRectangle(0, 0, sz.x, sz.y, 6);
      dc.SetFont(UiFont(points_, bold_));
      dc.SetTextForeground(!IsEnabled() ? pal.muted : (on_ ? *wxWHITE : (outline_ ? fill_ : pal.text)));
      wxSize t = dc.GetTextExtent(label_);
      int x = align_ < 0 ? 14 : (align_ > 0 ? sz.x - t.x - 14 : (sz.x - t.x) / 2);
      dc.DrawText(label_, x, (sz.y - t.y) / 2);
    });
    Bind(wxEVT_ENTER_WINDOW, [this](wxMouseEvent &) { hover_ = true; Refresh(); });
    Bind(wxEVT_LEAVE_WINDOW, [this](wxMouseEvent &) { hover_ = false; Refresh(); });
    Bind(wxEVT_LEFT_UP, [this](wxMouseEvent &) { if(IsEnabled() && on_click) on_click(); });
  }
  void SetOn(bool on) { if(on_ != on) { on_ = on; Refresh(); } }
  void SetFill(const wxColour &c) { fill_ = c; Refresh(); }
  void SetLabelText(const wxString &s) { if(label_ != s) { label_ = s; Refresh(); } }
  void SetOutline(bool o) { outline_ = o; Refresh(); }
  void SetAlign(int a) { align_ = a; Refresh(); }   // -1 left, 0 centre, 1 right
  bool Enable(bool enable = true) override { bool r = wxPanel::Enable(enable); Refresh(); return r; }
  std::function<void()> on_click;

private:
  wxString label_;
  wxColour fill_;
  double points_;
  bool bold_, on_ = true, hover_ = false, outline_ = false;
  int align_ = 0;
};

static const wxColour BUY_GREEN(0x1f, 0xb3, 0x73);
static const wxColour SELL_RED(0xe6, 0x45, 0x4b);
static const wxColour SHORT_RED(0xb8, 0x2e, 0x5c);

class ManualFrame : public wxFrame {
public:
  ManualFrame() : wxFrame(nullptr, wxID_ANY, "OSA manual trades: the SIP trader places them for you",
                          wxDefaultPosition, wxSize(1400, 900)) {
    pal.Load();
    SetOsaIcons(this);
    SetFont(UiFont(9));
    scale_ = std::max(1.0, GetTextExtent("0000000000").GetWidth() / 70.0);
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    root->SetBackgroundColour(pal.bg);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);

    // Quote header: account, ticker, last price, account numbers
    wxPanel *head = new wxPanel(root);
    head->SetBackgroundColour(pal.surface);
    wxBoxSizer *hs = new wxBoxSizer(wxHORIZONTAL);
    mode_ = new wxChoice(head, wxID_ANY);
    for(const char *m : MODES) mode_->Append(m);
    for(int i = 0; i < 4; i++) if(options.mode == MODES[i]) mode_->SetSelection(i);
    hs->Add(mode_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    broker_ = BrokerChoice(head, options.api);
    hs->Add(broker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    core_ = CoreChoice(head, options.main_root, options.core, cores_);
    hs->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) {   // another SIP model core: its own tickets and account
      const CoreInfo &c = cores_[core_->GetSelection()];
      options.core = c.name; options.root = c.root; options.production = c.production;
      std::string m = c.production ? "paper" : c.run_mode;
      for(int i = 0; i < 4; i++) if(m == MODES[i]) mode_->SetSelection(i);
      ModeChanged();
    });
    broker_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { options.api = BrokerApi(broker_); ModeChanged(); });
    ticker_ = new wxTextCtrl(head, wxID_ANY, "", wxDefaultPosition, wxSize(W(120), -1), wxTE_PROCESS_ENTER);
    ticker_->SetFont(UiFont(15, true));
    ticker_->SetHint("Symbol");
    hs->Add(ticker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 14);
    FlatButton *quote = new FlatButton(head, "Quote", pal.accent, wxSize(70, 30), 9.5);
    quote->SetOn(false);
    hs->Add(quote, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 6);
    quote_ = new wxStaticText(head, wxID_ANY, "--");
    quote_->SetFont(UiFont(18, true));
    quote_->SetForegroundColour(pal.text);
    hs->Add(quote_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    banner_ = new wxStaticText(head, wxID_ANY, "");
    banner_->SetFont(UiFont(9.5, true));
    hs->Add(banner_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 18);
    hs->AddStretchSpacer(1);
    FlatButton *refresh = new FlatButton(head, "Refresh", pal.accent, wxSize(80, 30), 9.5);
    refresh->SetOn(false);
    hs->Add(refresh, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    // HALT (docs/safeguards.md): the switch-level kill switch, every live and paper switch of every broker off at
    // once (osa_trader.sh halt all --mode all), no confirm: turning off never needs one. Its own runner, so it never
    // waits behind a ticket check. The live kill it runs trips KILL_live: resuming live is osa_trader.sh unkill
    // --mode live, then osa_trader.sh switch ... --on --confirm "..."
    FlatButton *halt = new FlatButton(head, "HALT", pal.down, wxSize(80, 30), 10.5);
    halt->SetToolTip("Turn every live and paper switch off now (no confirm), then cancel the live trader's working "
                     "orders (its kill: cancels pass every switch level, no new order is sent). The kill trips the "
                     "live kill switch (KILL_live): to resume live run osa_trader.sh unkill --mode live, then turn "
                     "the switch on with its typed confirm.");
    hs->Add(halt, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    wxBoxSizer *hv = new wxBoxSizer(wxVERTICAL);
    hv->Add(hs, 0, wxEXPAND | wxTOP, 8);
    account_ = new wxPanel(head);
    account_->SetBackgroundColour(pal.surface);
    account_->SetSizer(new wxBoxSizer(wxVERTICAL));
    SetAccountText("account not read yet");
    hv->Add(account_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP | wxBOTTOM, 10);
    head->SetSizer(hv);
    top->Add(head, 0, wxEXPAND | wxBOTTOM, 6);

    // Order ticket on the left, the order summary and the books on the right
    wxBoxSizer *body = new wxBoxSizer(wxHORIZONTAL);
    body->Add(BuildTicket(root), 0, wxEXPAND | wxLEFT | wxBOTTOM, 6);
    wxSplitterWindow *right = new wxSplitterWindow(root, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    right->SetBackgroundColour(pal.bg);
    preview_ = new wxTextCtrl(right, wxID_ANY, "", wxDefaultPosition, wxDefaultSize,
                              wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | wxBORDER_NONE);
    preview_->SetBackgroundColour(pal.surface);
    wxNotebook *book = new wxNotebook(right, wxID_ANY);
    book->AddPage(BuildPositions(book), "Positions");
    book->AddPage(BuildTickets(book), "Manual tickets");
    right->SplitHorizontally(preview_, book, 380);
    right->SetMinimumPaneSize(160);
    right->SetSashGravity(0.5);
    body->Add(right, 1, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 6);
    top->Add(body, 1, wxEXPAND);
    root->SetSizer(top);
    status_ = CreateStatusBar();
    root_ = root;
    chart_page_ = BuildChartPage(this);
    wxBoxSizer *frame_sizer = new wxBoxSizer(wxVERTICAL);
    frame_sizer->Add(root_, 1, wxEXPAND);
    frame_sizer->Add(chart_page_, 1, wxEXPAND);
    SetSizer(frame_sizer);
    chart_page_->Hide();

    // View: the order ticket, or the chart only (Ctrl+K switches)
    wxMenuBar *bar = new wxMenuBar;
    wxMenu *view = new wxMenu;
    view_ticket_ = view->AppendRadioItem(wxID_ANY, "&Ticket", "The order ticket, the order summary and the books");
    view_chart_ = view->AppendRadioItem(wxID_ANY, "&Chart only", "The candlestick chart fills the window: trade by clicking the chart");
    view->AppendSeparator();
    wxMenuItem *toggle = view->Append(wxID_ANY, "Switch view\tCtrl+K", "Ticket <-> Chart only");
    bar->Append(view, "&View");
    // Picks: the manual hot picks (picks.py; the SIP run analyzes them and holds them list spots)
    wxMenu *pm = new wxMenu;
    wxMenuItem *add_pick = pm->Append(wxID_ANY, "&Add hot pick...\tCtrl+H", "A hot pick for the SIP run (not a ticket)");
    wxMenuItem *list_picks = pm->Append(wxID_ANY, "&List hot picks", "Every active hot pick, manual and from the feeds");
    bar->Append(pm, "&Picks");
    SetMenuBar(bar);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    Bind(wxEVT_MENU, [this](wxCommandEvent &) { AddHotPick(); }, add_pick->GetId());
    Bind(wxEVT_MENU, [this](wxCommandEvent &) { ListHotPicks(); }, list_picks->GetId());
    Bind(wxEVT_MENU, [this](wxCommandEvent &) { ShowView(false); }, view_ticket_->GetId());
    Bind(wxEVT_MENU, [this](wxCommandEvent &) { ShowView(true); }, view_chart_->GetId());
    Bind(wxEVT_MENU, [this](wxCommandEvent &) { ShowView(!chart_shown_); }, toggle->GetId());
    // Esc: cancels an armed chart (the confirm dialog takes its own Esc)
    Bind(wxEVT_CHAR_HOOK, [this](wxKeyEvent &e) {
      if(e.GetKeyCode() == WXK_ESCAPE && chart_shown_ && armed_) { SetArmed(false); Say("disarmed"); return; }
      e.Skip();
    });
    bars_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { PollBars(); });
    chart_account_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(chart_shown_ && !runner_.Busy()) RefreshAccount(""); });

    mode_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { ModeChanged(); });
    refresh->on_click = [this]() { RefreshAccount(Ticker()); };
    halt->on_click = [this]() { Halt(); };
    quote->on_click = [this]() { Quote(); };
    ticker_->Bind(wxEVT_TEXT_ENTER, [this](wxCommandEvent &) { Quote(); });
    ticker_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { check_timer_.StartOnce(350); });
    check_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { Check(); });
    retry_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { WorkNow(); });
    tickets_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { RefreshTickets(); });
    tickets_timer_.Start(15000);
    ModeChanged();
    OpenSize(this, wxSize(1500, 980));
    if(options.chart_view) ShowView(true);
  }

private:
  // The account lines: each item ("settled cash $...") is its own label in a wrap sizer, so a line that
  // does not fit the header's width moves its last items down instead of running off the window
  void SetAccountText(const std::string &text, const wxColour &colour = wxNullColour) {
    account_->Freeze();
    account_->DestroyChildren();
    wxSizer *col = account_->GetSizer();
    col->Clear(false);
    size_t pos = 0;
    while(pos <= text.size()) {
      size_t nl = text.find('\n', pos);
      std::string line = text.substr(pos, nl == std::string::npos ? std::string::npos : nl - pos);
      wxWrapSizer *row = new wxWrapSizer(wxHORIZONTAL);
      size_t a = 0;
      while(a < line.size()) {
        size_t b = line.find("   ", a);         // items are 3 or more spaces apart
        std::string item = line.substr(a, b == std::string::npos ? std::string::npos : b - a);
        if(!item.empty()) {
          wxStaticText *t = new wxStaticText(account_, wxID_ANY, wxString::FromUTF8(item));
          t->SetFont(UiFont(9));
          t->SetForegroundColour(colour.IsOk() ? colour : pal.text2);
          if(item.size() > 80) t->Wrap(std::max(300, account_->GetParent()->GetClientSize().GetWidth() * 8 / 10));   // an error message
          row->Add(t, 0, wxRIGHT, 16);
        }
        if(b == std::string::npos) break;
        a = line.find_first_not_of(' ', b);
        if(a == std::string::npos) break;
      }
      col->Add(row, 0, wxEXPAND);
      if(nl == std::string::npos) break;
      pos = nl + 1;
    }
    account_->Thaw();
    if(account_->GetParent()->GetParent()) account_->GetParent()->GetParent()->Layout();
  }
  // Fixed widths at the default font, scaled up for a larger one
  int W(int base) const { return (int)(base * scale_); }

  std::string Mode() const { return MODES[mode_->GetSelection() < 0 ? 0 : mode_->GetSelection()]; }

  static wxStaticText *Label(wxWindow *p, const char *t, bool head = false) {
    wxStaticText *l = new wxStaticText(p, wxID_ANY, t);
    l->SetForegroundColour(head ? pal.text : pal.text2);
    l->SetFont(head ? UiFont(10, true) : UiFont(9));
    return l;
  }

  // A number field with - and + beside it (step: the price tick or 1 share)
  wxTextCtrl *Stepper(wxWindow *p, wxSizer *s, const char *value, double step, int decimals, int width = 110) {
    wxBoxSizer *row = new wxBoxSizer(wxHORIZONTAL);
    FlatButton *minus = new FlatButton(p, "-", pal.text2, wxSize(30, 30), 12);
    minus->SetOn(false);
    wxTextCtrl *t = new wxTextCtrl(p, wxID_ANY, value, wxDefaultPosition, wxSize(W(width), -1), wxTE_CENTRE);
    t->SetFont(UiFont(11));
    FlatButton *plus = new FlatButton(p, "+", pal.text2, wxSize(30, 30), 11);
    plus->SetOn(false);
    auto bump = [t, step, decimals](double sign) {
      double v = 0;
      t->GetValue().ToDouble(&v);
      v = std::max(0.0, v + sign * step);
      t->SetValue(wxString::Format("%.*f", decimals, v));
    };
    minus->on_click = [bump]() { bump(-1); };
    plus->on_click = [bump]() { bump(1); };
    row->Add(minus, 0, wxALIGN_CENTER_VERTICAL);
    row->Add(t, 0, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 4);
    row->Add(plus, 0, wxALIGN_CENTER_VERTICAL);
    s->Add(row, 0, wxEXPAND);
    return t;
  }

  // ---- the order ticket ----

  wxWindow *BuildTicket(wxWindow *parent) {
    // the fields scroll; the order button and the estimated total stay at the bottom
    wxPanel *outer = new wxPanel(parent);
    outer->SetBackgroundColour(pal.surface);
    wxScrolledWindow *p = new wxScrolledWindow(outer, wxID_ANY, wxDefaultPosition, wxSize(400, -1));
    p->SetScrollRate(0, 10);
    p->SetBackgroundColour(pal.surface);
    p->SetMinSize(wxSize(400, -1));
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    const int PAD = 14;
    auto choice = [&](wxWindow *in, std::initializer_list<const char *> items) {
      wxChoice *c = new wxChoice(in, wxID_ANY);
      for(const char *i : items) c->Append(i);
      c->SetSelection(0);
      return c;
    };
    // Two fields side by side, each a label over a control
    auto pair = [&](const char *l1, wxWindow *a, const char *l2, wxWindow *b) {
      wxFlexGridSizer *g = new wxFlexGridSizer(2, 4, 12);
      g->AddGrowableCol(0, 1); g->AddGrowableCol(1, 1);
      g->Add(Label(p, l1), 0); g->Add(Label(p, l2), 0);
      g->Add(a, 1, wxEXPAND); g->Add(b, 1, wxEXPAND);
      s->Add(g, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    };

    // Ticker line: symbol, last price
    wxBoxSizer *tl = new wxBoxSizer(wxHORIZONTAL);
    symbol_ = new wxStaticText(p, wxID_ANY, "--");
    symbol_->SetFont(UiFont(12, true));
    symbol_->SetForegroundColour(pal.text);
    last_label_ = new wxStaticText(p, wxID_ANY, "");
    last_label_->SetFont(UiFont(11));
    last_label_->SetForegroundColour(pal.text2);
    tl->Add(symbol_, 0, wxALIGN_CENTER_VERTICAL);
    tl->Add(last_label_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 10);
    s->Add(tl, 0, wxLEFT | wxRIGHT | wxTOP, PAD);
    held_ = new wxStaticText(p, wxID_ANY, "");
    held_->SetForegroundColour(pal.muted);
    held_->SetFont(UiFont(8.5));
    s->Add(held_, 0, wxLEFT | wxRIGHT | wxTOP, PAD);
    s->GetItem(held_)->SetBorder(4);

    // Side: Buy / Sell
    s->Add(Label(p, "Side"), 0, wxLEFT | wxRIGHT | wxTOP, PAD);
    wxBoxSizer *tabs = new wxBoxSizer(wxHORIZONTAL);
    buy_tab_ = new FlatButton(p, "Buy", BUY_GREEN, wxSize(120, 40), 11.5, false);
    sell_tab_ = new FlatButton(p, "Sell", SELL_RED, wxSize(120, 40), 11.5, false);
    short_tab_ = new FlatButton(p, "Sell short", SHORT_RED, wxSize(120, 40), 11.5, false);
    sell_tab_->SetOn(false);
    short_tab_->SetOn(false);
    tabs->Add(buy_tab_, 1, wxRIGHT, 3);
    tabs->Add(sell_tab_, 1, wxRIGHT, 3);
    tabs->Add(short_tab_, 1);
    s->Add(tabs, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    s->GetItem(tabs)->SetBorder(4);
    buy_tab_->on_click = [this]() { SetSide("BUY"); };
    sell_tab_->on_click = [this]() { SetSide("SELL"); };
    short_tab_->on_click = [this]() { SetSide("SHORT"); };

    // Order type | Quantity
    type_ = choice(p, { "LIMIT", "MARKET" });
    wxPanel *qp = new wxPanel(p);
    qp->SetBackgroundColour(pal.surface);
    wxBoxSizer *qs = new wxBoxSizer(wxHORIZONTAL);
    amount_ = new wxTextCtrl(qp, wxID_ANY, "100");
    unit_ = choice(qp, { "shares", "dollars" });
    qs->Add(amount_, 1, wxEXPAND);
    qs->Add(unit_, 0, wxLEFT, 4);
    qp->SetSizer(qs);
    pair("Order Type", type_, "Quantity", qp);
    wxBoxSizer *quick = new wxBoxSizer(wxHORIZONTAL);
    quick->AddStretchSpacer(1);
    const char *quick_labels[4] = { "25%", "50%", "75%", "100%" };
    for(int i = 0; i < 4; i++) {
      FlatButton *b = new FlatButton(p, quick_labels[i], pal.accent, wxSize(44, 22), 8, false);
      b->SetOn(false);
      int pct = (i + 1) * 25;
      b->on_click = [this, pct]() { QuickSize(pct); };
      quick_.push_back(b);
      quick->Add(b, 0, wxLEFT, 4);
    }
    s->Add(quick, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    s->GetItem(quick)->SetBorder(6);

    // Limit price
    s->Add(Label(p, "Limit Price"), 0, wxLEFT | wxRIGHT | wxTOP, PAD);
    wxBoxSizer *pl = new wxBoxSizer(wxHORIZONTAL);
    first_ = new wxTextCtrl(p, wxID_ANY, "");
    pl->Add(first_, 1, wxEXPAND);
    FlatButton *use_last = new FlatButton(p, "Last", pal.accent, wxSize(54, 30), 9);
    use_last->SetOn(false);
    use_last->SetOutline(true);
    pl->Add(use_last, 0, wxLEFT, 4);
    s->Add(pl, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    s->GetItem(pl)->SetBorder(4);

    // Time-in-Force | Trading Hours
    duration_ = choice(p, { "DAY", "GTC" });
    hours_ = choice(p, { "Regular hours only", "Include Extended Hours" });
    pair("Time-in-Force", duration_, "Trading Hours", hours_);

    // Stop-Loss Order | Take-Profit Order, with their estimated P&L
    wxFlexGridSizer *br = new wxFlexGridSizer(2, 4, 12);
    br->AddGrowableCol(0, 1); br->AddGrowableCol(1, 1);
    stop_loss_ = new wxCheckBox(p, wxID_ANY, "Stop-Loss Order");
    take_profit_ = new wxCheckBox(p, wxID_ANY, "Take-Profit Order");
    for(wxCheckBox *c : { stop_loss_, take_profit_ }) { c->SetForegroundColour(pal.text); c->SetFont(UiFont(10)); }
    br->Add(stop_loss_, 0); br->Add(take_profit_, 0);
    br->Add(Label(p, "Stop Price"), 0); br->Add(Label(p, "Limit Price"), 0);
    // each price with its distance from the limit: set from the limit price until you type a price yourself
    auto priced = [&](wxTextCtrl *&price, wxTextCtrl *&pct, const char *dflt, const char *tip) {
      wxBoxSizer *r = new wxBoxSizer(wxHORIZONTAL);
      price = new wxTextCtrl(p, wxID_ANY, "", wxDefaultPosition, wxSize(W(90), -1));
      pct = new wxTextCtrl(p, wxID_ANY, dflt, wxDefaultPosition, wxSize(W(44), -1), wxTE_RIGHT);
      pct->SetToolTip(tip);
      r->Add(price, 1, wxEXPAND);
      r->Add(pct, 0, wxLEFT, 4);
      wxStaticText *u = new wxStaticText(p, wxID_ANY, "%");
      u->SetForegroundColour(pal.text2);
      r->Add(u, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 2);
      br->Add(r, 1, wxEXPAND);
    };
    priced(stop_, stop_pct_, "3", "The stop this % under the limit price (set when you enter the price)");
    priced(target_first_, tp_pct_, "6", "The take-profit this % over the limit price (set when you enter the price)");
    stop_pnl_ = new wxStaticText(p, wxID_ANY, "Est. P&&L: --");
    tp_pnl_ = new wxStaticText(p, wxID_ANY, "Est. P&&L: --");
    for(wxStaticText *t : { stop_pnl_, tp_pnl_ }) { t->SetForegroundColour(pal.muted); t->SetFont(UiFont(8.5)); }
    br->Add(stop_pnl_, 0); br->Add(tp_pnl_, 0);
    s->Add(br, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD + 4);

    // Scale in / out: a ladder of orders (folded away until needed)
    ladder_ = new wxCollapsiblePane(p, wxID_ANY, "Scale in / out (a ladder of orders)");
    wxWindow *lp = ladder_->GetPane();
    lp->SetBackgroundColour(pal.surface);
    wxFlexGridSizer *lg = new wxFlexGridSizer(2, 6, 8);
    auto lrow = [&](const char *label, wxSizer *ctl) { lg->Add(Label(lp, label), 0, wxALIGN_CENTER_VERTICAL); lg->Add(ctl, 0); };
    wxBoxSizer *r1 = new wxBoxSizer(wxHORIZONTAL);
    tranches_ = new wxSpinCtrl(lp, wxID_ANY, "1", wxDefaultPosition, wxSize(W(80), -1), wxSP_ARROW_KEYS, 1, 9, 1);
    weight_ = choice(lp, { "even", "more at better prices" });
    r1->Add(tranches_, 0); r1->Add(weight_, 0, wxLEFT, 4);
    lrow("Orders", r1);
    wxBoxSizer *r2 = new wxBoxSizer(wxHORIZONTAL);
    step_ = new wxTextCtrl(lp, wxID_ANY, "1", wxDefaultPosition, wxSize(W(60), -1));
    step_kind_ = choice(lp, { "%", "$" });
    step_help_ = new wxStaticText(lp, wxID_ANY, "");
    step_help_->SetForegroundColour(pal.muted);
    r2->Add(step_, 0); r2->Add(step_kind_, 0, wxLEFT, 4); r2->Add(step_help_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
    lrow("Step", r2);
    wxBoxSizer *r3 = new wxBoxSizer(wxHORIZONTAL);
    targets_ = new wxSpinCtrl(lp, wxID_ANY, "1", wxDefaultPosition, wxSize(W(80), -1), wxSP_ARROW_KEYS, 1, 9, 1);
    target_step_ = new wxTextCtrl(lp, wxID_ANY, "2", wxDefaultPosition, wxSize(W(60), -1));
    target_kind_ = choice(lp, { "%", "$" });
    r3->Add(targets_, 0); r3->Add(target_step_, 0, wxLEFT, 4); r3->Add(target_kind_, 0, wxLEFT, 4);
    lrow("Take-profit orders, step", r3);
    target_weight_ = choice(lp, { "even", "more at better prices" });
    target_weight_->Hide();
    wxBoxSizer *lps = new wxBoxSizer(wxVERTICAL);
    lps->Add(lg, 0, wxALL, 6);
    lp->SetSizer(lps);
    s->Add(ladder_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    ladder_->Bind(wxEVT_COLLAPSIBLEPANE_CHANGED, [p](wxCollapsiblePaneEvent &) { p->FitInside(); p->Layout(); });

    s->Add(Label(p, "Note"), 0, wxLEFT | wxRIGHT | wxTOP, PAD);
    note_ = new wxTextCtrl(p, wxID_ANY, "");
    s->Add(note_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    s->GetItem(note_)->SetBorder(4);
    p->SetSizer(s);
    // as wide as its widest row at this font (it scrolls only up and down), plus the scroll bar
    int tw = std::max(400, s->GetMinSize().GetWidth() + wxSystemSettings::GetMetric(wxSYS_VSCROLL_X, p) + 4);
    p->SetMinSize(wxSize(tw, -1));
    p->SetSize(wxSize(tw, -1));

    // The order button and the estimated total, outside the scrolled fields
    send_ = nullptr;
    wxBoxSizer *foot = new wxBoxSizer(wxVERTICAL);
    order_ = new FlatButton(outer, "Buy", BUY_GREEN, wxSize(360, 44), 12, false);
    foot->Add(order_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    order_->on_click = [this]() { Send(); };
    wxBoxSizer *tot = new wxBoxSizer(wxHORIZONTAL);
    wxStaticText *tl2 = new wxStaticText(outer, wxID_ANY, "Estimated Total");
    tl2->SetForegroundColour(pal.text2);
    total_ = new wxStaticText(outer, wxID_ANY, "--");
    total_->SetForegroundColour(pal.text);
    total_->SetFont(UiFont(10, true));
    tot->Add(tl2, 0); tot->AddStretchSpacer(1); tot->Add(total_, 0);
    foot->Add(tot, 0, wxEXPAND | wxLEFT | wxRIGHT | wxTOP, PAD);
    FlatButton *clear = new FlatButton(outer, "Clear", pal.text2, wxSize(360, 26), 9, false);
    clear->SetOn(false);
    foot->Add(clear, 0, wxEXPAND | wxALL, PAD);
    wxBoxSizer *os = new wxBoxSizer(wxVERTICAL);
    os->Add(p, 1, wxEXPAND);
    os->Add(foot, 0, wxEXPAND);
    outer->SetSizer(os);
    clear->on_click = [this]() {
      for(wxTextCtrl *t : { ticker_, first_, stop_, target_first_, note_ }) t->ChangeValue("");
      tranches_->SetValue(1); targets_->SetValue(1);
      stop_loss_->SetValue(false); take_profit_->SetValue(false);
      stop_typed_ = tp_typed_ = false;
      check_timer_.StartOnce(50);
    };

    // every change re-checks the ticket (after a short pause)
    auto changed = [this](wxCommandEvent &) { check_timer_.StartOnce(350); };
    for(wxTextCtrl *t : { amount_, first_, step_, stop_, target_first_, target_step_, note_ }) t->Bind(wxEVT_TEXT, changed);
    for(wxChoice *c : { type_, unit_, weight_, step_kind_, target_kind_, duration_, hours_ }) c->Bind(wxEVT_CHOICE, changed);
    tranches_->Bind(wxEVT_SPINCTRL, [this](wxSpinEvent &) { check_timer_.StartOnce(350); });
    targets_->Bind(wxEVT_SPINCTRL, [this](wxSpinEvent &) { check_timer_.StartOnce(350); });
    for(wxCheckBox *c : { stop_loss_, take_profit_ }) c->Bind(wxEVT_CHECKBOX, changed);
    // typing a price ticks its box and keeps it (the limit price no longer moves it)
    stop_->Bind(wxEVT_TEXT, [this](wxCommandEvent &e) { stop_typed_ = !stop_->IsEmpty(); if(stop_typed_) stop_loss_->SetValue(true); e.Skip(); });
    target_first_->Bind(wxEVT_TEXT, [this](wxCommandEvent &e) {
      tp_typed_ = !target_first_->IsEmpty(); if(tp_typed_) take_profit_->SetValue(true); e.Skip(); });
    // the limit price (or a % change) sets the stop and the take-profit that were not typed
    first_->Bind(wxEVT_TEXT, [this](wxCommandEvent &e) { Bracket(); e.Skip(); });
    stop_pct_->Bind(wxEVT_TEXT, [this](wxCommandEvent &e) { stop_typed_ = false; Bracket(); check_timer_.StartOnce(350); e.Skip(); });
    tp_pct_->Bind(wxEVT_TEXT, [this](wxCommandEvent &e) { tp_typed_ = false; Bracket(); check_timer_.StartOnce(350); e.Skip(); });
    use_last->on_click = [this]() {
      double v = LastOf(Ticker());
      if(v > 0) first_->SetValue(Num2(v)); else Quote();
    };

    SideChanged();
    for(const auto &kv : options.prefill) if(kv.first == "side" && (kv.second == "SELL" || kv.second == "SHORT")) {
      side_ = kv.second; SideChanged();             // the side first: the brackets of a price follow it
    }
    for(const auto &kv : options.prefill) {
      const std::string &k = kv.first, &v = kv.second;
      if(k == "ticker") ticker_->ChangeValue(v);
      else if(k == "first") { first_->ChangeValue(v); Bracket(); }
      else if(k == "amount") amount_->ChangeValue(v);
      else if(k == "stop") { stop_->ChangeValue(v); stop_loss_->SetValue(true); stop_typed_ = true; }
      else if(k == "step") step_->ChangeValue(v);
      else if(k == "tranches") { tranches_->SetValue(atoi(v.c_str())); ladder_->Expand(); }
      else if(k == "targets") targets_->SetValue(std::max(1, atoi(v.c_str())));
      else if(k == "unit") { int u = unit_->FindString(wxString::FromUTF8(v)); if(u >= 0) unit_->SetSelection(u); }
      else if(k == "target_first") { target_first_->ChangeValue(v); take_profit_->SetValue(true); tp_typed_ = true; }
      else if(k == "side" && (v == "SELL" || v == "SHORT")) { side_ = v; SideChanged(); }
    }
    return outer;
  }

  // Stop and take-profit from the limit price: stop pct under it, take-profit pct over it (a buy; a short
  // the other way round: the stop over it, the cover target under it).
  // A price you typed yourself is kept; ChangeValue does not count as typing.
  void Bracket() {
    double price = 0, sp = 0, tp = 0;
    if(!first_->GetValue().ToDouble(&price) || price <= 0) return;
    double dir = Shorting() ? -1 : 1;
    if(!stop_typed_ && stop_pct_->GetValue().ToDouble(&sp) && sp > 0 && sp < 100) {
      stop_->ChangeValue(wxString::FromUTF8(PriceText(SnapPrice(price * (1 - dir * sp / 100)))));
      stop_loss_->SetValue(true);
    }
    if((Buying() || Shorting()) && !tp_typed_ && tp_pct_->GetValue().ToDouble(&tp) && tp > 0 && tp < 100) {
      target_first_->ChangeValue(wxString::FromUTF8(PriceText(SnapPrice(price * (1 + dir * tp / 100)))));
      take_profit_->SetValue(true);
    }
  }

  void SetSide(const std::string &side) {
    if(side_ != side) { side_ = side; SideChanged(); if(side != "SELL") Bracket(); }
    check_timer_.StartOnce(50);
  }

  // Quick size: a share of the free shares (sell) or of the free settled cash at the limit (buy)
  void QuickSize(int pct) {
    std::string t = Ticker();
    if(side_ == "SELL") {
      int free = FreeShares(t);
      if(free < 0) { Say("read the account first"); return; }
      unit_->SetSelection(0);
      amount_->SetValue(std::to_string(free * pct / 100));
      return;
    }
    if(!view_.is_object()) { Say("read the account first"); return; }
    const json cash = view_.value("cash", json::object());
    double free = JNum(cash, "settled") - JNum(view_, "auto_working_buys") - JNum(view_, "manual_working_buys");
    unit_->SetSelection(1);                 // dollars
    amount_->SetValue(wxString::Format("%.0f", std::max(0.0, free * pct / 100)));
  }

  // ---- positions ----

  // Striped rows (light blue every other row), on unless turned off; the choice is remembered
  wxCheckBox *StripeBox(wxWindow *p) {
    wxCheckBox *c = new wxCheckBox(p, wxID_ANY, "Striped rows");
    c->SetValue(striped_);
    c->SetForegroundColour(pal.text);
    c->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &e) {
      striped_ = e.IsChecked();
      for(wxCheckBox *b : stripe_boxes_) b->SetValue(striped_);
      wxConfig("osa_manual_trade").Write("striped_rows", striped_);
      Stripe(positions_);
      Stripe(list_);
    });
    stripe_boxes_.push_back(c);
    return c;
  }
  void Stripe(wxListCtrl *l) {
    if(!l) return;
    wxColour band = wxSystemSettings::GetAppearance().IsDark() ? wxColour(0x1c, 0x2a, 0x3a) : wxColour(0xdc, 0xeb, 0xfb);
    for(long i = 0; i < l->GetItemCount(); i++)
      l->SetItemBackgroundColour(i, striped_ && i % 2 ? band : l->GetBackgroundColour());
  }

  wxWindow *BuildPositions(wxWindow *parent) {
    striped_ = wxConfig("osa_manual_trade").ReadBool("striped_rows", true);
    wxPanel *pp = new wxPanel(parent);
    pp->SetBackgroundColour(pal.surface);
    wxBoxSizer *ps = new wxBoxSizer(wxVERTICAL);
    ps->Add(StripeBox(pp), 0, wxALL, 6);
    positions_ = new wxListCtrl(pp, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_HRULES | wxLC_SINGLE_SEL);
    const char *cols[] = { "Symbol", "Account", "SIP trader", "Manual tickets", "Free to sell", "Last" };
    int widths[] = { 90, 90, 90, 125, 100, 90 };
    for(int i = 0; i < 6; i++) positions_->InsertColumn(i, cols[i], i ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT, W(widths[i]));
    positions_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &e) {   // double click: trade it
      ticker_->SetValue(positions_->GetItemText(e.GetIndex(), 0));
      side_ = "SELL"; SideChanged(); Quote();
    });
    ps->Add(positions_, 1, wxEXPAND);
    pp->SetSizer(ps);
    return pp;
  }

  void FillPositions() {
    positions_->DeleteAllItems();
    if(!view_.is_object()) return;
    const json pos = view_.value("positions", json::object()), autoh = view_.value("auto_held", json::object()),
               tick = view_.value("tickets_selling", json::object());
    std::set<std::string> names;
    for(const json *j : { &pos, &autoh, &tick }) for(auto it = j->begin(); it != j->end(); ++it) names.insert(it.key());
    long i = 0;
    for(const std::string &t : names) {
      long item = positions_->InsertItem(i++, wxString::FromUTF8(t));
      positions_->SetItem(item, 1, Fmt("%.0f", JNum(pos, t.c_str())));
      positions_->SetItem(item, 2, Fmt("%.0f", JNum(autoh, t.c_str())));
      positions_->SetItem(item, 3, Fmt("%.0f", JNum(tick, t.c_str())));
      positions_->SetItem(item, 4, std::to_string(FreeShares(t)));
      positions_->SetItem(item, 5, LastOf(t) > 0 ? wxString::FromUTF8(Num2(LastOf(t))) : wxString("-"));
    }
    Stripe(positions_);
  }

  std::string Ticker() const {
    std::string t = ticker_->GetValue().ToStdString();
    for(char &c : t) c = (char)toupper((unsigned char)c);
    t.erase(0, t.find_first_not_of(' '));
    t.erase(t.find_last_not_of(' ') + 1);
    return t;
  }
  bool Buying() const { return side_ == "BUY"; }
  bool Shorting() const { return side_ == "SHORT"; }
  std::string SideLabel() const { return Buying() ? "Buy" : Shorting() ? "Sell short" : "Sell"; }
  wxColour SideColour() const { return Buying() ? BUY_GREEN : Shorting() ? SHORT_RED : SELL_RED; }

  void SideChanged() {
    buy_tab_->SetOn(Buying());
    sell_tab_->SetOn(side_ == "SELL");
    short_tab_->SetOn(Shorting());
    order_->SetFill(SideColour());
    order_->SetLabelText(SideLabel());
    unit_->Clear();
    unit_->Append("shares");
    unit_->Append(side_ == "SELL" ? "% of free shares" : "dollars");
    unit_->SetSelection(0);
    for(wxWindow *w : std::initializer_list<wxWindow *>{ targets_, target_first_, target_step_, target_kind_, take_profit_ })
      w->Enable(side_ != "SELL");
    if(side_ == "SELL") take_profit_->SetValue(false);     // a sell scales out with its own orders
    take_profit_->SetLabel(Shorting() ? "Cover Target" : "Take-Profit Order");
    step_help_->SetLabel(Buying() ? "each lower" : "each higher");
    step_help_->SetToolTip(Buying() ? "Each tranche is this much lower than the one before: it adds as the price drops."
                         : Shorting() ? "Each short sale is this much higher than the one before: it adds as the price rises."
                                      : "Each tranche is this much higher than the one before: it sells as the price rises.");
    Layout();
  }

  json Form() const {
    return { {"side", side_}, {"ticker", Ticker()},
             {"order_type", type_->GetSelection() == 1 ? "MARKET" : "LIMIT"},
             {"amount", amount_->GetValue().ToStdString()}, {"unit", unit_->GetStringSelection().ToStdString()},
             {"tranches", std::to_string(tranches_->GetValue())}, {"first", first_->GetValue().ToStdString()},
             {"step", step_->GetValue().ToStdString()}, {"step_kind", step_kind_->GetStringSelection().ToStdString()},
             {"weight", weight_->GetSelection() == 1 ? "heavier" : "even"},
             {"stop", stop_loss_->GetValue() ? stop_->GetValue().ToStdString() : std::string()},
             {"targets", side_ != "SELL" && take_profit_->GetValue() ? std::to_string(targets_->GetValue()) : std::string("0")},
             {"target_first", target_first_->GetValue().ToStdString()},
             {"target_step", target_step_->GetValue().ToStdString()},
             {"target_kind", target_kind_->GetStringSelection().ToStdString()},
             {"target_weight", target_weight_->GetSelection() == 1 ? "heavier" : "even"},
             {"extended", hours_->GetSelection() == 1}, {"duration", duration_->GetSelection() == 1 ? "gtc" : "day"},
             {"note", note_->GetValue().ToStdString()} };
  }
  json Request() const {
    double last = LastOf(Ticker());
    return { {"form", Form()}, {"last", last > 0 ? json(last) : json()}, {"view", view_.is_object() ? view_ : json::object()} };
  }

  double LastOf(const std::string &t) const {
    auto it = last_.find(t);
    return it == last_.end() ? 0 : it->second;
  }
  int FreeShares(const std::string &t) const {
    if(!view_.is_object()) return -1;
    int pos = (int)JNum(view_.value("positions", json::object()), t.c_str());
    int autoh = (int)JNum(view_.value("auto_held", json::object()), t.c_str());
    int tickets = (int)JNum(view_.value("tickets_selling", json::object()), t.c_str());
    return std::max(pos - autoh - tickets, 0);
  }

  void Check() {
    if(checking_) { check_again_ = true; return; }
    checking_ = true;
    std::string t = Ticker();
    quote_->SetLabel(LastOf(t) > 0 ? wxString::FromUTF8(Num2(LastOf(t))) : wxString("--"));
    symbol_->SetLabel(t.empty() ? wxString("--") : wxString::FromUTF8(t));
    last_label_->SetLabel(LastOf(t) > 0 ? wxString::FromUTF8(Num2(LastOf(t))) : wxString());
    // labels that grew: lay them out again, so the price never runs into its neighbours
    symbol_->GetContainingSizer()->Layout();
    quote_->GetContainingSizer()->Layout();
    if(view_.is_object() && !t.empty()) {
      int pos = (int)JNum(view_.value("positions", json::object()), t.c_str());
      int autoh = (int)JNum(view_.value("auto_held", json::object()), t.c_str());
      held_->SetLabel(wxString::Format("account holds %d, SIP trader %d: %d free to sell", pos, autoh, FreeShares(t)));
    }
    else held_->SetLabel("");
    runner_.Run(ManualScript("check", Mode()), Request().dump(), [this](int rc, const std::string &out, const std::string &err) {
      checking_ = false;
      ShowPreview(JsonOf(out), rc, err);
      if(check_again_) { check_again_ = false; Check(); }
    });
  }

  // mono: the order and target rows, so their columns line up
  void Put(const std::string &s, const wxColour &c, bool bold = false, bool mono = false) {
    wxTextAttr a(c);
    if(mono) a.SetFont(wxFont(wxFontInfo(9.5).Family(wxFONTFAMILY_TELETYPE)));
    else a.SetFont(UiFont(bold ? 10 : 9.5, bold));
    preview_->SetDefaultStyle(a);
    preview_->AppendText(wxString::FromUTF8(s));
  }

  // A ticket that is not ready shows no total, no P&L and a plain order button (never the last good one's)
  void ClearSummary() {
    order_->SetLabelText(SideLabel());
    total_->SetLabel("--");
    stop_pnl_->SetLabel("Est. P&&L: --"); stop_pnl_->SetForegroundColour(pal.muted);
    tp_pnl_->SetLabel("Est. P&&L: --"); tp_pnl_->SetForegroundColour(pal.muted);
    total_->GetParent()->Layout();
  }

  void ShowPreview(const json &r, int rc, const std::string &err) {
    preview_->Freeze();
    preview_->Clear();
    if(!r.is_object() || (r.contains("error") && !r.contains("preview"))) ClearSummary();
    if(!r.is_object()) {
      Put("Not checked\n", pal.down, true);
      Put((err.empty() ? "no answer from osa_sip_manual_trade.py check (exit " + std::to_string(rc) + ")" : err.substr(0, 1500)) + "\n", pal.down);
      preview_->Thaw();
      return;
    }
    if(r.contains("error") && !r.contains("preview")) {
      Put("Not ready\n", pal.text, true);
      Put(JStr(r, "error") + "\n", pal.down);
      preview_->Thaw();
      return;
    }
    const json &p = r["preview"];
    std::string side = JStr(p, "side");
    std::string head = side + " " + std::to_string((int)JNum(p, "shares")) + " " + p.value("ticker", "?") + "  (" +
                       (JStr(p, "order_type") == "MARKET" ? std::string("market") :
                        std::to_string(p["orders"].size()) + " limit tranche(s)") + ", " +
                       (p.value("extended", false) ? "extended hours too" : "9:30-16:00 only") + ", " +
                       (JStr(p, "duration") == "gtc" ? "until cancelled" : "today only") + ")\n";
    Put(head, pal.text, true);
    Put("\nOrders\n", pal.text, true);
    int i = 1;
    for(const json &o : p["orders"]) {
      char buf[160];
      std::string price = o["price"].is_null() ? std::string("market") : PriceText(o["price"].get<double>());
      snprintf(buf, sizeof(buf), "  %d. %-5s %6d @ %8s   %12s\n", i++, side == "BUY" ? "buy" : side == "SHORT" ? "short" : "sell",
               (int)JNum(o, "shares"),
               price.c_str(), o["value"].is_null() ? "?" : Money(o["value"].get<double>()).c_str());
      Put(buf, pal.text2, false, true);
    }
    if(side == "BUY") {
      std::string line = "  cost " + Money(JNum(p, "cost"));
      if(p.contains("average") && !p["average"].is_null()) line += ", average " + Num2(p["average"].get<double>()) + " with every tranche filled";
      Put(line + "\n", pal.text2);
      if(p.contains("targets") && !p["targets"].empty()) {
        Put("\nScale out: sell targets for the shares that fill\n", pal.text, true);
        i = 1;
        for(const json &t : p["targets"]) {
          char buf[160];
          snprintf(buf, sizeof(buf), "  %d. sell %6d @ %8.2f  %s\n", i++, (int)JNum(t, "shares"), JNum(t, "price"),
                   t["gain"].is_null() ? "" : Money(t["gain"].get<double>(), true).c_str());
          Put(buf, pal.text2, false, true);
        }
      }
      if(p.contains("stop") && !p["stop"].is_null()) {
        std::string s = "\nStop " + Num2(p["stop"].get<double>());
        if(!p["risk"].is_null()) s += ": risk " + Money(p["risk"].get<double>()) + " with every tranche filled";
        Put(s + "\n", pal.text, true);
      }
    }
    else if(side == "SHORT") {
      std::string line = "  proceeds about " + Money(JNum(p, "proceeds"));
      if(p.contains("average") && !p["average"].is_null()) line += ", average " + PriceText(p["average"].get<double>()) + " with every short sale filled";
      Put(line + " (borrowed shares: a margin account)\n", pal.text2);
      if(p.contains("targets") && !p["targets"].empty()) {
        Put("\nCover targets: buys for the shares sold short\n", pal.text, true);
        i = 1;
        for(const json &t : p["targets"]) {
          char buf[160];
          snprintf(buf, sizeof(buf), "  %d. cover %6d @ %8s  %s\n", i++, (int)JNum(t, "shares"), PriceText(JNum(t, "price")).c_str(),
                   t["gain"].is_null() ? "" : Money(t["gain"].get<double>(), true).c_str());
          Put(buf, pal.text2, false, true);
        }
      }
      if(p.contains("stop") && !p["stop"].is_null()) {
        std::string st = "\nStop (buy to cover) " + PriceText(p["stop"].get<double>());
        if(!p["risk"].is_null()) st += ": risk " + Money(p["risk"].get<double>()) + " with every short sale filled";
        Put(st + "\n", pal.text, true);
      }
    }
    else {
      Put("  proceeds about " + Money(JNum(p, "proceeds")) + " (unsettled until the next trading day)\n", pal.text2);
      if(p.contains("stop") && !p["stop"].is_null()) Put("\nStop " + Num2(p["stop"].get<double>()) + " for the shares not sold yet\n", pal.text, true);
    }
    Put("\nOutside the SIP trader limits: ", pal.text, true);
    Put("does not count toward its orders, positions, exposure, AGBRF caps or capital floor, is never flattened at "
        "the end of the day.\n", pal.muted);
    if(!r["errors"].empty()) {
      Put("\nCannot send\n", pal.down, true);
      for(const json &e : r["errors"]) Put("  • " + e.get<std::string>() + "\n", pal.down);
    }
    if(!r["warnings"].empty()) {
      Put("\nWarnings\n", pal.warn, true);
      for(const json &w : r["warnings"]) Put("  • " + w.get<std::string>() + "\n", pal.warn);
    }
    preview_->ShowPosition(0);
    preview_->Thaw();
    last_check_ = r;
    // the order button, the estimated total and the bracket's estimated P&L
    order_->SetLabelText(wxString::FromUTF8(std::string(side == "BUY" ? "Buy " : side == "SHORT" ? "Sell short " : "Sell ") + JStr(p, "ticker")));
    double total = side == "BUY" ? JNum(p, "cost") : JNum(p, "proceeds");
    total_->SetLabel(total > 0 ? wxString::FromUTF8(Money(total)) : wxString("--"));
    double risk = JNum(p, "risk"), gain = 0;
    if(p.contains("targets") && p["targets"].is_array()) for(const json &t : p["targets"]) gain += JNum(t, "gain");
    stop_pnl_->SetLabel(risk > 0 ? wxString::FromUTF8("Est. P&&L: " + Money(-risk, true)) : wxString("Est. P&&L: --"));
    stop_pnl_->SetForegroundColour(risk > 0 ? pal.down : pal.muted);
    tp_pnl_->SetLabel(gain != 0 ? wxString::FromUTF8("Est. P&&L: " + Money(gain, true)) : wxString("Est. P&&L: --"));
    tp_pnl_->SetForegroundColour(gain > 0 ? pal.up : pal.muted);
    total_->GetParent()->Layout();
  }

  // ---- account ----

  bool LiveViewOnly() const { return Mode() == "live"; }   // live trading is off in code for this version

  void ModeChanged() {
    std::string m = Mode();
    bool live = m == "live";
    banner_->SetLabel(live ? "LIVE: real money (view only: live trading is not enabled in code)" : wxString::FromUTF8(m + ": no real money"));
    banner_->SetForegroundColour(live ? pal.live : pal.text2);
    order_->Enable(!LiveViewOnly());
    SetArmed(false);                                   // another account: never armed from the last one
    short_allowed_ = false;
    short_why_ = "account not read yet";
    if(badge_) UpdateBadge();
    view_ = json();
    RefreshAccount("");
    RefreshTickets();
    check_timer_.StartOnce(50);
  }

  void Quote() {
    std::string t = Ticker();
    if(t.empty()) return;
    quote_->SetLabel("...");
    quote_->GetContainingSizer()->Layout();
    RefreshAccount(t);
  }

  void RefreshAccount(const std::string &quote) {
    std::string mode = Mode();
    Say("reading the " + mode + " account ...");
    std::vector<std::string> extra;
    if(!quote.empty()) extra = { "--quote", quote };
    runner_.Run(TraderScript("manual-status", mode, extra), "", [this, mode](int rc, const std::string &out, const std::string &err) {
      if(mode != Mode()) return;
      json v = JsonOf(out);
      if(!v.is_object()) {
        short_allowed_ = false;
        short_why_ = "account not read";
        short_tab_->Enable(false);
        std::string why = out.empty() ? err : out;
        if(why.size() > 300) why = why.substr(why.size() - 300);
        SetAccountText("Account not read (exit " + std::to_string(rc) + "): " + why, pal.down);
        Say("account not read");
        check_timer_.StartOnce(50);
        return;
      }
      view_ = v;
      // the short gate (broker/short_trader.py short_gate): Sell short greyed with the reason when refused
      const json gate = v.value("short", json());
      short_allowed_ = gate.is_object() && gate.value("allowed", false);
      short_why_ = gate.is_object() ? JStr(gate, "why") : std::string("this trader has no short gate (older checkout)");
      short_tab_->Enable(short_allowed_);
      short_tab_->SetToolTip(wxString::FromUTF8(short_allowed_ ? "Sell short: a margin account (stop required)"
                                                               : "Sell short not available: " + short_why_));
      UpdateChartLines();
      UpdateChartNote();
      ChartTestHooks();
      for(auto it = v["quotes"].begin(); v.contains("quotes") && it != v["quotes"].end(); ++it)
        if(it->is_number() && it->get<double>() > 0) last_[it.key()] = it->get<double>();
      const json cash = v.value("cash", json::object());
      double settled = JNum(cash, "settled");
      double committed = JNum(v, "auto_working_buys") + JNum(v, "manual_working_buys");
      double floor = JNum(v, "reserve_floor"), free = settled - committed;
      bool low = free < floor;
      std::string held;
      for(auto it = v["auto_held"].begin(); v.contains("auto_held") && it != v["auto_held"].end(); ++it)
        held += (held.empty() ? "" : ", ") + it.key() + " " + Fmt("%.0f", it->get<double>());
      std::string kill = JStr(v, "kill");
      std::string text = mode + "  session " + JStr(v, "session") + "  at " + (JStr(v, "time").size() >= 16 ? JStr(v, "time").substr(11, 5) : std::string()) +
        " ET     settled cash " + Money(settled) + "   unsettled " + Money(JNum(cash, "unsettled")) +
        "   working buys: SIP " + Money(JNum(v, "auto_working_buys")) + ", manual " +
        Money(JNum(v, "manual_working_buys")) + "   free settled " + Money(free) + "   capital reserve " +
        Money(floor) + (low ? "   RESERVES LOW" : "") + "\npositions " + std::to_string(v.value("positions", json::object()).size()) +
        "   SIP trader holds " + (held.empty() ? std::string("nothing") : held) + (kill.empty() ? "" : "   KILL SWITCH: " + kill);
      SetAccountText(text, low || !kill.empty() ? pal.down : pal.text2);
      Say("account read");
      FillPositions();
      if(options.test_send && !test_sent_) { test_sent_ = true; Send(true); }
      check_timer_.StartOnce(50);
    });
  }

  // ---- send and work ----

  void Send(bool confirmed = false) {
    if(LiveViewOnly()) { Tell(this, "Live", "Live trading is not enabled in code: live is view only."); return; }
    std::string mode = Mode();
    if(confirmed && (mode != "dry_run" || options.osa_home == DefaultOsaHome())) {
      std::cerr << "ERROR - --test-send works only on dry_run with another checkout\n";
      return;
    }
    runner_.Run(ManualScript("check", mode), Request().dump(), [this, mode, confirmed](int, const std::string &out, const std::string &) {
      json r = JsonOf(out);
      if(!r.is_object() || r.contains("error")) {
        SetArmed(false);
        Tell(this, "Not ready", wxString::FromUTF8(r.is_object() ? JStr(r, "error") : "the ticket could not be checked"), MsgKind::warning);
        return;
      }
      if(!r["errors"].empty()) {
        std::string e;
        for(const json &x : r["errors"]) e += x.get<std::string>() + "\n";
        SetArmed(false);
        Tell(this, "Cannot send", wxString::FromUTF8(e), MsgKind::error);
        return;
      }
      const json &t = r["ticket"];
      std::string text = mode + ": " + JStr(t, "side") + " " + std::to_string((int)JNum(r["preview"], "shares")) + " " +
                         JStr(t, "ticker") + " in " + std::to_string(t["tranches"].size()) + " order(s)";
      if(!t["stop"].is_null()) text += ", stop " + Num2(t["stop"].get<double>());
      if(!t["targets"].empty()) text += ", " + std::to_string(t["targets"].size()) + " sell target(s)";
      text += ".";
      if(!r["warnings"].empty()) {
        text += "\n\nWarnings:";
        for(const json &w : r["warnings"]) text += "\n• " + w.get<std::string>();
      }
      text += "\n\nSend it to the SIP trader?";
      std::string tside = JStr(t, "side");
      bool buy = tside == "BUY";
      bool go = confirmed || Ask(this, "Send manual trade", wxString::FromUTF8(text),
                                 buy ? "Send buy" : tside == "SHORT" ? "Send short" : "Send sell", "Cancel",
                                 r["warnings"].empty() ? MsgKind::info : MsgKind::warning,
                                 buy ? BUY_GREEN : tside == "SHORT" ? SHORT_RED : SELL_RED);
      SetArmed(false);                                 // the chart is disarmed after every confirm dialog
      if(!go) { Say("not sent"); return; }
      runner_.Run(ManualScript("submit", mode), Request().dump(), [this, mode](int rc, const std::string &out2, const std::string &err) {
        json s = JsonOf(out2);
        if(rc != 0 || !s.is_object() || !s.value("ok", false)) {
          Tell(this, "Not sent", wxString::FromUTF8(s.is_object() && s.contains("error") ? JStr(s, "error") : (out2.empty() ? err : out2)), MsgKind::error);
          return;
        }
        Say("ticket " + JStr(s, "id") + " written; placing it");
        RefreshTickets();
        tries_ = 0;
        WorkNow();
      });
    });
  }

  void WorkNow() {
    std::string mode = Mode();
    if(LiveViewOnly()) return;
    tries_++;
    Say(tries_ == 1 ? "working the manual tickets ..." : "a trader cycle holds the lock: try " + std::to_string(tries_));
    runner_.Run(TraderScript("manual", mode), "", [this](int rc, const std::string &out, const std::string &err) {
      if(out.find("holds the lock") != std::string::npos && tries_ < LOCK_TRIES) { retry_timer_.StartOnce(LOCK_RETRY_MS); return; }
      run_output_ = out + (rc == 0 ? "" : "\n(exit " + std::to_string(rc) + ")" + (err.empty() ? "" : "\n" + err.substr(0, 800)));
      if(options.test_send) std::cerr << "test send: manual run rc " << rc << ": " << out << "\n";
      Say(run_output_.substr(0, run_output_.find('\n')));
      RefreshTickets();
      RefreshAccount("");
    });
  }

  // ---- tickets ----

  wxWindow *BuildTickets(wxWindow *parent) {
    wxPanel *p = new wxPanel(parent);
    p->SetBackgroundColour(pal.surface);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    wxButton *refresh = new wxButton(p, wxID_ANY, "Refresh");
    wxButton *work = new wxButton(p, wxID_ANY, "Work the tickets now");
    wxButton *cancel = new wxButton(p, wxID_ANY, "Cancel the ticket");
    show_closed_ = new wxCheckBox(p, wxID_ANY, "Show finished tickets");
    show_closed_->SetValue(true);
    show_closed_->SetForegroundColour(pal.text);
    for(wxWindow *w : std::initializer_list<wxWindow *>{ refresh, work, cancel, show_closed_, StripeBox(p) }) bar->Add(w, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 8);
    s->Add(bar, 0, wxALL, 6);
    wxSplitterWindow *split = new wxSplitterWindow(p, wxID_ANY);
    list_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL | wxLC_HRULES);
    const char *cols[] = { "id", "created", "side", "ticker", "shares", "status", "bought", "avg buy", "sold", "avg sell",
                           "held", "open", "good for", "note" };
    int widths[] = { 70, 140, 45, 65, 60, 110, 60, 70, 60, 70, 50, 45, 80, 300 };
    for(int i = 0; i < 14; i++) list_->InsertColumn(i, cols[i], wxLIST_FORMAT_LEFT, W(widths[i]));
    detail_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2);
    detail_->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
    split->SplitHorizontally(list_, detail_, 300);
    s->Add(split, 1, wxEXPAND | wxALL, 4);
    p->SetSizer(s);
    refresh->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { RefreshTickets(); });
    work->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { tries_ = 0; WorkNow(); });
    cancel->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { CancelTicket(); });
    show_closed_->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &) { RefreshTickets(); });
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &) { ShowTicket(); });
    return p;
  }

  std::string Selected() const {
    long i = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    return i < 0 ? std::string() : list_->GetItemText(i, 0).ToStdString();
  }

  void RefreshTickets() {
    std::string mode = Mode();
    runner_.Run(ManualScript("tickets", mode), "", [this, mode](int, const std::string &out, const std::string &) {
      if(mode != Mode()) return;
      json rows = JsonOf(out);
      if(!rows.is_array()) return;
      std::string keep = Selected();
      list_->Freeze();
      list_->DeleteAllItems();
      long n = 0;
      for(const json &r : rows) {
        std::string status = JStr(r, "status");
        bool final = status == "done" || status == "ended" || status == "cancelled" || status == "refused";
        if(final && !show_closed_->GetValue()) continue;
        if(r.value("cancel_requested", false) && !final) status += " (cancelling)";
        auto opt = [](const json &v) { return v.is_null() ? std::string() : (v.is_number() ? Fmt("%.2f", v.get<double>()) : v.dump()); };
        std::vector<std::string> cells = { JStr(r, "id"), JStr(r, "created").substr(0, 16), JStr(r, "side"),
          JStr(r, "ticker"), std::to_string((int)JNum(r, "shares")), status, std::to_string((int)JNum(r, "bought")),
          opt(r.value("avg_buy", json())), std::to_string((int)JNum(r, "sold")), opt(r.value("avg_sell", json())),
          std::to_string((int)JNum(r, "held")), std::to_string((int)JNum(r, "open_orders")),
          JStr(r, "duration") == "gtc" ? "until cancelled" : "today",
          JStr(r, "note").empty() ? JStr(r, "reason") : JStr(r, "note") };
        for(char &c : cells[1]) if(c == 'T') c = ' ';
        long item = list_->InsertItem(n++, wxString::FromUTF8(cells[0]));
        for(size_t c = 1; c < cells.size(); c++) list_->SetItem(item, (long)c, wxString::FromUTF8(cells[c]));
        if(status == "refused") list_->SetItemTextColour(item, pal.down);
        else if(final) list_->SetItemTextColour(item, pal.muted);
        if(cells[0] == keep) list_->SetItemState(item, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
      }
      Stripe(list_);
      list_->Thaw();
      if(keep.empty()) ShowTicket();
    });
  }

  void ShowTicket() {
    std::string id = Selected();
    std::string head = run_output_.empty() ? "" : "Last run\n" + run_output_ + "\n\n";
    if(id.empty()) { detail_->SetValue(wxString::FromUTF8(head + "Pick a ticket to see what it did.")); return; }
    runner_.Run(ManualScript("history", Mode(), { id }), "", [this, id, head](int, const std::string &out, const std::string &) {
      json h = JsonOf(out);
      std::string text = head + "Ticket " + id + "\n";
      if(h.is_object() && h["ticket"].is_object()) {
        const json &t = h["ticket"];
        if(t.contains("warnings") && !t["warnings"].empty()) {
          text += "Warnings when it was sent\n";
          for(const json &w : t["warnings"]) text += "  • " + w.get<std::string>() + "\n";
        }
        text += "\nManual ledger\n";
        for(const json &r : h["lines"]) {
          std::string rest;
          if(JStr(r, "event") == "placed" && r.contains("intent")) {
            const json &i = r["intent"];
            double price = JNum(i, "limit_price") > 0 ? JNum(i, "limit_price") : JNum(i, "stop_price");
            rest = JStr(i, "side") + " " + JStr(i, "leg") + " " + JStr(i, "order_type") + " x" +
                   std::to_string((int)JNum(i, "quantity")) + " " + (price > 0 ? Num2(price) : "") + " " + JStr(i, "client_order_id");
          }
          else {
            json c = r;
            for(const char *k : { "time", "event", "ticket", "ticker" }) c.erase(k);
            rest = c.dump();
          }
          std::string tm = JStr(r, "time");
          text += "  " + (tm.size() >= 16 ? tm.substr(5, 11) : tm) + "  " + JStr(r, "event") + "  " + rest + "\n";
        }
        if(h["lines"].empty()) text += "  nothing yet: the next run places it\n";
        text += "\nAs entered\n" + t.dump(2) + "\n";
      }
      else text += "not found\n";
      detail_->SetValue(wxString::FromUTF8(text));
    });
  }

  void CancelTicket() {
    std::string id = Selected();
    if(id.empty()) return;
    if(!Ask(this, "Cancel ticket", wxString::FromUTF8("Cancel ticket " + id + "? Its working orders are cancelled; shares already bought "
                                                    "stay in the account."), "Cancel ticket", "Keep it")) return;
    runner_.Run(ManualScript("cancel", Mode(), { id }), "", [this](int, const std::string &out, const std::string &) {
      Say(out.substr(0, out.find('\n')));
      RefreshTickets();
      tries_ = 0;
      WorkNow();
    });
  }

  // ---- the chart only view ----

  wxPanel *BuildChartPage(wxWindow *parent) {
    wxPanel *page = new wxPanel(parent);
    page->SetBackgroundColour(pal.bg);
    wxBoxSizer *col = new wxBoxSizer(wxVERTICAL);
    wxPanel *bar = new wxPanel(page);
    bar->SetBackgroundColour(pal.surface);
    wxBoxSizer *bs = new wxBoxSizer(wxHORIZONTAL);
    chart_ticker_ = new wxTextCtrl(bar, wxID_ANY, "", wxDefaultPosition, wxSize(W(100), -1), wxTE_PROCESS_ENTER);
    chart_ticker_->SetFont(UiFont(12, true));
    chart_ticker_->SetHint("Symbol");
    bs->Add(chart_ticker_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
    badge_ = new wxStaticText(bar, wxID_ANY, " PAPER ", wxDefaultPosition, wxDefaultSize, wxALIGN_CENTRE_HORIZONTAL);
    badge_->SetFont(UiFont(9.5, true));
    bs->Add(badge_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
    chart_last_ = new wxStaticText(bar, wxID_ANY, "--");
    chart_last_->SetFont(UiFont(13, true));
    chart_last_->SetForegroundColour(pal.text);
    bs->Add(chart_last_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    wxStaticText *sl = new wxStaticText(bar, wxID_ANY, "Size");
    sl->SetForegroundColour(pal.text2);
    bs->Add(sl, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 16);
    long size = wxConfig("osa_manual_trade").ReadLong("chart_size", 100);
    chart_size_ = new wxTextCtrl(bar, wxID_ANY, wxString::Format("%ld", size), wxDefaultPosition, wxSize(W(70), -1), wxTE_RIGHT);
    chart_size_->SetToolTip("The shares of a chart click (remembered)");
    bs->Add(chart_size_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    wxStaticText *su = new wxStaticText(bar, wxID_ANY, "sh");
    su->SetForegroundColour(pal.text2);
    bs->Add(su, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 3);
    interval_ = new wxChoice(bar, wxID_ANY);
    for(const char *iv : { "1m", "5m", "15m" }) interval_->Append(iv);
    interval_->SetSelection(1);
    bs->Add(interval_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    armed_btn_ = new FlatButton(bar, "Arm", SELL_RED, wxSize(96, 30), 10);
    armed_btn_->SetOn(false);
    armed_btn_->SetOutline(true);
    armed_btn_->SetToolTip("Clicks on the chart act only while armed (off at start and after every confirm dialog; Esc disarms)");
    bs->Add(armed_btn_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    chart_note_ = new wxStaticText(bar, wxID_ANY, "");
    chart_note_->SetFont(UiFont(8.5));
    chart_note_->SetForegroundColour(pal.muted);
    bs->Add(chart_note_, 1, wxALIGN_CENTER_VERTICAL | wxLEFT, 12);
    FlatButton *ticket = new FlatButton(bar, "Ticket", pal.accent, wxSize(70, 30), 9.5);
    ticket->SetOn(false);
    ticket->SetToolTip("Back to the order ticket (Ctrl+K)");
    bs->Add(ticket, 0, wxALIGN_CENTER_VERTICAL | wxLEFT | wxRIGHT, 8);
    wxBoxSizer *bv = new wxBoxSizer(wxVERTICAL);
    bv->Add(bs, 0, wxEXPAND | wxTOP | wxBOTTOM, 5);
    bar->SetSizer(bv);
    col->Add(bar, 0, wxEXPAND);
    chart_ = new ChartPanel(page);
    col->Add(chart_, 1, wxEXPAND | wxALL, 4);
    page->SetSizer(col);

    chart_ticker_->Bind(wxEVT_TEXT_ENTER, [this](wxCommandEvent &) { ChartTickerChanged(); });
    chart_ticker_->Bind(wxEVT_KILL_FOCUS, [this](wxFocusEvent &e) { ChartTickerChanged(); e.Skip(); });
    chart_size_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) {
      long v = 0;
      if(chart_size_->GetValue().ToLong(&v) && v > 0) wxConfig("osa_manual_trade").Write("chart_size", v);
      chart_->Refresh();
    });
    interval_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { PollBars(true); });
    armed_btn_->on_click = [this]() {
      if(!armed_ && LiveViewOnly()) { Tell(this, "Live", "Live trading is not enabled in code: live is view only."); return; }
      SetArmed(!armed_);
      Say(armed_ ? "ARMED: a click on the chart fills an order and opens the confirm dialog" : "disarmed");
    };
    ticket->on_click = [this]() { ShowView(false); };
    chart_->tag_text = [this](double price, bool shift) { return ChartTag(price, shift); };
    chart_->on_order = [this](double price, const std::string &want, double stop) { ChartOrder(price, want, stop); };
    chart_->on_menu = [this](double price, const wxPoint &where) { ChartMenu(price, where); };
    return page;
  }

  void ShowView(bool chart) {
    chart_shown_ = chart;
    if(chart) {
      chart_ticker_->ChangeValue(wxString::FromUTF8(Ticker()));
      UpdateBadge();
    }
    else SetArmed(false);
    root_->Show(!chart);
    chart_page_->Show(chart);
    (chart ? view_chart_ : view_ticket_)->Check(true);
    Layout();
    if(chart) {
      PollBars(true);
      bars_timer_.Start(BARS_POLL_MS);
      chart_account_timer_.Start(CHART_ACCOUNT_MS);
      chart_->SetFocus();
    }
    else { bars_timer_.Stop(); chart_account_timer_.Stop(); }
  }

  void ChartTickerChanged() {
    std::string t = chart_ticker_->GetValue().ToStdString();
    for(char &c : t) c = (char)toupper((unsigned char)c);
    t.erase(0, t.find_first_not_of(' '));
    t.erase(t.find_last_not_of(' ') + 1);
    if(t == Ticker() && !chart_->Data().ticker.empty()) return;
    if(!t.empty() && (t.size() > 12 || t.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-") != std::string::npos)) {
      Say("bad ticker " + t);
      return;
    }
    SetArmed(false);                                   // a new symbol: never armed from the last one
    ticker_->SetValue(wxString::FromUTF8(t));          // the ticket follows (and re-checks)
    PollBars(true);
    if(!t.empty()) RefreshAccount("");
  }

  int ChartSize() const {
    long v = 0;
    return chart_size_->GetValue().ToLong(&v) && v > 0 ? (int)v : 0;
  }
  double FatFingerPct() const {
    double v = wxConfig("osa_manual_trade").ReadDouble("fat_finger_pct", FAT_FINGER_PCT);
    return v > 0 ? v : FAT_FINGER_PCT;
  }
  double StopPct() const {
    double v = 0;
    return stop_pct_->GetValue().ToDouble(&v) && v > 0 && v < 100 ? v : 0;
  }

  void UpdateBadge() {
    std::string m = Mode();
    std::string text = m == "dry_run" ? "DRY RUN" : m == "virtual" ? "VIRTUAL" : m == "live" ? "LIVE" : "PAPER";
    badge_->SetLabel(wxString::FromUTF8(" " + text + " "));
    badge_->SetBackgroundColour(m == "live" ? pal.live : m == "paper" ? pal.accent : pal.surface2);
    badge_->SetForegroundColour(m == "live" || m == "paper" ? *wxWHITE : pal.text);
    armed_btn_->Enable(!LiveViewOnly());
    armed_btn_->SetToolTip(LiveViewOnly() ? "Live is view only: live trading is not enabled in code"
                                          : "Clicks on the chart act only while armed (off at start and after every confirm dialog; Esc disarms)");
    UpdateChartNote();
    badge_->GetParent()->Layout();
  }

  void UpdateChartNote() {
    if(!chart_note_) return;
    std::string note;
    if(LiveViewOnly()) note = "LIVE: view only (live trading is not enabled in code)";
    else if(!short_allowed_) note = "Sell short: not available" + (short_why_.empty() ? std::string() : " (" + short_why_ + ")");
    if(!chart_->Data().source.empty())
      note += std::string(note.empty() ? "" : "   ") + chart_->Data().interval + " candles, " + chart_->Data().source;
    chart_note_->SetLabel(wxString::FromUTF8(note));
    chart_note_->SetForegroundColour(!short_allowed_ || LiveViewOnly() ? pal.down : pal.muted);
  }

  void SetArmed(bool on) {
    armed_ = on && !LiveViewOnly();
    if(!armed_btn_) return;
    armed_btn_->SetOn(armed_);
    armed_btn_->SetOutline(!armed_);
    armed_btn_->SetLabelText(armed_ ? "ARMED" : "Arm");
    chart_->SetArmed(armed_);
  }

  // The candles: osa_trader.sh manual-bars (read-only, lock free), every BARS_POLL_MS while the chart shows
  void PollBars(bool now = false) {
    std::string t = Ticker();
    if(!chart_shown_ && !now) return;
    if(t.empty()) { chart_->SetData(ChartData()); chart_->SetMessage("Enter a ticker"); return; }
    if(bars_runner_.Busy()) { bars_again_ = now; return; }
    std::string iv = interval_->GetStringSelection().ToStdString();
    if(now && (chart_->Data().ticker != t || chart_->Data().interval != iv)) {
      ChartData empty; empty.ticker = t; empty.interval = iv;
      chart_->SetData(empty);
      chart_->SetMessage("loading " + t + " " + iv + " candles ...");
    }
    std::string mode = Mode();
    bars_runner_.Run(TraderScript("manual-bars", mode, { "--ticker", t, "--interval", iv }), "",
                     [this, t, iv](int rc, const std::string &out, const std::string &err) {
      if(t != Ticker()) { if(bars_again_) { bars_again_ = false; PollBars(true); } return; }
      ChartData d = ParseChartData(JsonOf(out));
      if(d.ticker.empty()) {
        d.ticker = t; d.interval = iv;
        d.error = "no candles (exit " + std::to_string(rc) + ")" + (err.empty() ? "" : ": " + err.substr(err.size() > 200 ? err.size() - 200 : 0));
      }
      chart_->SetMessage("");
      if(d.candles.empty() && !chart_->Data().candles.empty() && chart_->Data().ticker == t && chart_->Data().interval == iv)
        Say("candles not refreshed: " + d.error);      // keep the last good candles on a failed poll
      else chart_->SetData(d);
      if(d.last > 0) {
        last_[t] = d.last;
        chart_last_->SetLabel(wxString::FromUTF8(PriceText(d.last)));
        chart_last_->GetParent()->Layout();
      }
      UpdateChartLines();
      UpdateChartNote();
      ChartTestHooks();
      if(bars_again_) { bars_again_ = false; PollBars(true); }
    });
  }

  // Overlays: the SIP pick's levels from the current session's list, the account's working orders, positions
  void UpdateChartLines() {
    std::string t = Ticker();
    std::vector<ChartPanel::Line> lines;
    wxDateTime now = wxDateTime::Now();
    PickLevels lv = ReadPickLevels(options.root, t, SessionOf(now.GetHour() * 3600 + now.GetMinute() * 60));
    wxColour pick(0x3b, 0x7d, 0xd8), target(0x1f, 0x9d, 0x63), stop(0xd9, 0x4a, 0x2b);
    if(lv.found) {
      lines.push_back({ lv.entry, "SIP entry", pick, false });
      if(lv.add > 0 && lv.add != lv.entry) lines.push_back({ lv.add, "SIP add", pick, true });
      lines.push_back({ lv.t1, "T1", target, true });
      lines.push_back({ lv.t2, "T2", target, true });
      lines.push_back({ lv.t3, "T3", target, true });
      lines.push_back({ lv.stop, "SIP stop", stop, true });
    }
    if(view_.is_object() && view_.contains("working_orders") && view_["working_orders"].is_array()) {
      for(const json &o : view_["working_orders"]) {
        if(JStr(o, "ticker") != t) continue;
        std::string side = JStr(o, "side"), type = JStr(o, "order_type");
        double price = type == "STOP_LOSS" ? JNum(o, "stop") : JNum(o, "price");
        std::string what = JStr(o, "by") + " " + (type == "STOP_LOSS" ? std::string("stop") : side == "BUY" ? "buy" :
                           side == "SHORT" ? "short" : "sell") + " " + std::to_string((int)JNum(o, "quantity"));
        lines.push_back({ price, what, type == "STOP_LOSS" ? stop : side == "BUY" ? BUY_GREEN : SELL_RED, type == "STOP_LOSS" });
      }
    }
    if(view_.is_object() && view_.contains("averages") && view_["averages"].contains(t)) {
      for(const json &a : view_["averages"][t]) {
        int n = (int)JNum(a, "shares");
        lines.push_back({ JNum(a, "average"), JStr(a, "by") + (n < 0 ? " avg short " : " avg long ") + std::to_string(abs(n)),
                          wxColour(0x8a, 0x4f, 0xd0), false });
      }
    }
    chart_->SetLines(lines);
  }

  // The crosshair tag: the order a click there would fill in
  std::string ChartTag(double price, bool shift) {
    double last = LastOf(Ticker());
    if(last <= 0) return "";
    double p = SnapPrice(price);
    std::string side = shift || p >= last ? "SHORT" : "BUY";
    if(side == "SHORT" && !short_allowed_) return "Sell short: not available" + (short_why_.empty() ? std::string() : " (" + short_why_ + ")");
    double dist = fabs(p / last - 1) * 100;
    if(dist > FatFingerPct()) return Fmt("%.1f%% from the last price: refused (fat-finger limit)", dist);
    return GlideTag(p, last, ChartSize(), DefaultStop(p, side, StopPct()), shift ? "SHORT" : "");
  }

  ClickSettings ChartSettings() const {
    ClickSettings cs;
    cs.armed = armed_;
    cs.fat_finger_pct = FatFingerPct();
    cs.shares = ChartSize();
    cs.short_allowed = short_allowed_;
    cs.short_why = short_why_;
    return cs;
  }

  // A click (or drag, or menu pick) on the chart: never sends; it fills the form, then Send() checks the ticket
  // with osa_sip_manual_trade.py check and opens the confirm dialog
  void ChartOrder(double price, const std::string &want, double stop) {
    ClickOrder o = ClickToOrder(price, LastOf(Ticker()), want, stop, ChartSettings());
    if(!o.ok) {
      Say(o.why);
      if(armed_) chart_->SetMessage("");
      chart_note_->SetLabel(wxString::FromUTF8(o.why));
      chart_note_->SetForegroundColour(armed_ ? pal.down : pal.muted);
      return;
    }
    if(LiveViewOnly()) { Tell(this, "Live", "Live trading is not enabled in code: live is view only."); return; }
    side_ = o.side;
    SideChanged();
    type_->SetSelection(0);                            // LIMIT
    unit_->SetSelection(0);                            // shares
    amount_->ChangeValue(std::to_string(o.shares));
    tranches_->SetValue(1);
    duration_->SetSelection(0);                        // DAY
    // outside 9:30-16:00 a chart order trades the extended session (limit orders only)
    wxDateTime now = wxDateTime::Now();
    hours_->SetSelection(SessionOf(now.GetHour() * 3600 + now.GetMinute() * 60) == "regular" ? 0 : 1);
    take_profit_->SetValue(false);                     // a chart order is an entry and its stop
    tp_typed_ = true;
    target_first_->ChangeValue("");
    first_->ChangeValue(wxString::FromUTF8(PriceText(o.price)));
    if(o.stop > 0) {
      stop_->ChangeValue(wxString::FromUTF8(PriceText(o.stop)));
      stop_loss_->SetValue(true);
      stop_typed_ = true;
    }
    else {
      stop_typed_ = false;
      stop_->ChangeValue("");
      stop_loss_->SetValue(false);
      Bracket();                                       // the default stop % of the ticket (Stop-Loss %)
    }
    tp_typed_ = false;
    take_profit_->SetValue(false);
    Say(std::string(o.side == "BUY" ? "Buy long" : "Sell short") + " LMT " + PriceText(o.price) + " x " +
        std::to_string(o.shares) + ": checking the ticket ...");
    Send();
  }

  // Sell the free held shares at a chart price: the same armed and fat-finger rules as a buy click, then the
  // form, the check and the confirm dialog
  void ChartSell(double price) {
    ClickOrder o = ClickToOrder(price, LastOf(Ticker()), "BUY", 0, ChartSettings());
    int free = FreeShares(Ticker());
    if(o.ok && free <= 0) { o.ok = false; o.why = "no free shares of " + Ticker() + " to sell"; }
    if(!o.ok) { Say(o.why); chart_note_->SetLabel(wxString::FromUTF8(o.why)); chart_note_->SetForegroundColour(pal.down); return; }
    side_ = "SELL";
    SideChanged();
    type_->SetSelection(0);
    unit_->SetSelection(0);
    amount_->ChangeValue(std::to_string(free));
    tranches_->SetValue(1);
    duration_->SetSelection(0);
    wxDateTime now = wxDateTime::Now();
    hours_->SetSelection(SessionOf(now.GetHour() * 3600 + now.GetMinute() * 60) == "regular" ? 0 : 1);
    stop_typed_ = true;
    stop_->ChangeValue("");
    stop_loss_->SetValue(false);
    first_->ChangeValue(wxString::FromUTF8(PriceText(o.price)));
    Say("Sell " + std::to_string(free) + " " + Ticker() + " LMT " + PriceText(o.price) + ": checking the ticket ...");
    Send();
  }

  void ChartMenu(double price, const wxPoint &where) {
    double last = LastOf(Ticker());
    double p = SnapPrice(price);
    int n = ChartSize();
    wxMenu menu;
    std::string arm = armed_ ? "" : "  (arm first)";
    wxMenuItem *buy = menu.Append(wxID_ANY, wxString::FromUTF8("Buy long LMT " + PriceText(p) + " x " + std::to_string(n) + arm));
    wxMenuItem *shrt = menu.Append(wxID_ANY, wxString::FromUTF8("Sell short LMT " + PriceText(p) + " x " + std::to_string(n) +
                                   (short_allowed_ ? arm : "  (not available: " + short_why_ + ")")));
    buy->Enable(armed_ && last > 0);
    shrt->Enable(armed_ && last > 0 && short_allowed_);
    int free = FreeShares(Ticker());
    wxMenuItem *sell = nullptr;
    if(free > 0) {                                     // shares the account holds and nobody else is selling
      sell = menu.Append(wxID_ANY, wxString::FromUTF8("Sell held shares LMT " + PriceText(p) + " x " + std::to_string(free) + arm));
      sell->Enable(armed_ && last > 0);
      menu.Bind(wxEVT_MENU, [this, price](wxCommandEvent &) { ChartSell(price); }, sell->GetId());
    }
    menu.AppendSeparator();
    wxMenuItem *toggle = menu.Append(wxID_ANY, armed_ ? "Disarm" : "Arm");
    toggle->Enable(!LiveViewOnly());
    menu.Bind(wxEVT_MENU, [this, price](wxCommandEvent &) { ChartOrder(price, "BUY", 0); }, buy->GetId());
    menu.Bind(wxEVT_MENU, [this, price](wxCommandEvent &) { ChartOrder(price, "SHORT", 0); }, shrt->GetId());
    menu.Bind(wxEVT_MENU, [this](wxCommandEvent &) { SetArmed(!armed_); }, toggle->GetId());
    chart_->PopupMenu(&menu, where);
  }

  // --test-armed / --test-hover / --test-click: once the chart and the account are in (dry_run or virtual
  // with another checkout only, checked in main)
  void ChartTestHooks() {
    if(test_hooks_done_ || chart_->Data().candles.empty() || !view_.is_object()) return;
    test_hooks_done_ = true;
    if(options.test_armed) SetArmed(true);
    auto parse = [](const std::string &spec, double &price, std::string &want, double &stop, bool &shift) {
      price = atof(spec.c_str());
      shift = spec.find(":shift") != std::string::npos;
      want = spec.find(":short") != std::string::npos ? "SHORT" : "";
      size_t s = spec.find(":stop=");
      stop = s == std::string::npos ? 0 : atof(spec.c_str() + s + 6);
    };
    double price = 0, stop = 0;
    std::string want;
    bool shift = false;
    if(!options.test_hover.empty()) {
      parse(options.test_hover, price, want, stop, shift);
      chart_->SetHover(price, -1, shift);
    }
    if(!options.test_click.empty()) {
      parse(options.test_click, price, want, stop, shift);
      CallAfter([this, price, want, stop]() { ChartOrder(price, want, stop); });
    }
  }

  void Say(const std::string &s) { status_->SetStatusText(wxString::FromUTF8(s)); }

  // HALT: every switch off (live and paper, every broker), no confirm; the answer in the status bar and the preview
  void Halt() {
    Say("HALT: turning every switch off, then cancelling working live orders (trips KILL_live) ...");
    std::vector<std::string> argv = { options.osa_home + "/automate/osa_trader.sh", "halt", "all", "--mode", "all",
                                      "--by", "osa_manual_trade", "--reason", "HALT button (manual trade window)" };
    halt_runner_.Run(argv, "", [this](int rc, const std::string &out, const std::string &err) {
      std::string first = out.substr(0, out.find('\n'));
      Say(rc == 0 ? first + " (resume live: osa_trader.sh unkill --mode live, then the switch confirm)"
                  : "HALT: exit " + std::to_string(rc) + ": " + (first.empty() ? err.substr(0, 200) : first));
      if(preview_) preview_->SetValue(wxString::FromUTF8(out + (err.empty() ? "" : "\n" + err)));
      if(rc != 0) wxMessageBox(wxString::FromUTF8("HALT ended with code " + std::to_string(rc) + ":\n" + out + err),
                               "HALT", wxOK | wxICON_WARNING, this);
      RefreshAccount("");
    });
  }

  // Picks > Add hot pick: ticker (the form's), reason, until, size factor -> osa_sip_picks.sh add
  void AddHotPick() {
    wxDialog dlg(this, wxID_ANY, "Add hot pick");
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 6, 8);
    wxTextCtrl *t = new wxTextCtrl(&dlg, wxID_ANY, wxString::FromUTF8(Ticker()));
    wxTextCtrl *why = new wxTextCtrl(&dlg, wxID_ANY, "", wxDefaultPosition, wxSize(360, -1));
    wxArrayString until; for(const char *u : { "day", "pre", "regular", "post" }) until.Add(u);
    wxComboBox *exp = new wxComboBox(&dlg, wxID_ANY, "day", wxDefaultPosition, wxDefaultSize, until);
    wxTextCtrl *size = new wxTextCtrl(&dlg, wxID_ANY, "1.0");
    for(auto &kv : std::vector<std::pair<const char *, wxWindow *>>{ { "Ticker", t }, { "Reason", why },
          { "Until (day 20:00, pre 9:30, regular 16:00, post 20:00, or an ISO time)", exp }, { "Size factor 0.1-1", size } }) {
      g->Add(new wxStaticText(&dlg, wxID_ANY, kv.first), 0, wxALIGN_CENTER_VERTICAL);
      g->Add(kv.second, 1, wxEXPAND);
    }
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    top->Add(g, 1, wxALL | wxEXPAND, 10);
    top->Add(dlg.CreateButtonSizer(wxOK | wxCANCEL), 0, wxALL | wxEXPAND, 8);
    dlg.SetSizerAndFit(top);
    if(dlg.ShowModal() != wxID_OK) return;
    std::vector<std::string> args = { "add", t->GetValue().Upper().Trim().Trim(false).ToStdString(),
                                      "--reason", why->GetValue().ToStdString(), "--expires", exp->GetValue().ToStdString(),
                                      "--size-factor", size->GetValue().ToStdString() };
    runner_.Run(PicksScript(args), "", [this](int rc, const std::string &out, const std::string &err) {
      std::string text = rc == 0 ? out : (err.empty() ? out : err);
      while(!text.empty() && (text.back() == '\n' || text.back() == '\r')) text.pop_back();
      Say(rc == 0 ? text : "hot pick refused: " + text);
      if(rc != 0) wxMessageBox(wxString::FromUTF8(text), "Hot pick", wxOK | wxICON_ERROR, this);
    });
  }

  void ListHotPicks() {
    runner_.Run(PicksScript({ "list" }), "", [this](int, const std::string &out, const std::string &err) {
      wxMessageBox(wxString::FromUTF8(out.empty() ? err : out), "Hot picks", wxOK, this);
    });
  }

  wxChoice *mode_, *type_, *unit_, *weight_, *step_kind_, *target_weight_, *target_kind_, *duration_;
  wxPanel *account_;
  wxChoice *broker_, *core_;
  std::vector<CoreInfo> cores_;
  wxStaticText *banner_, *quote_, *held_, *step_help_;
  double scale_ = 1.0;
  wxTextCtrl *ticker_, *amount_, *first_, *step_, *stop_, *target_first_, *target_step_, *note_, *preview_, *detail_;
  wxSpinCtrl *tranches_, *targets_;
  wxCheckBox *show_closed_;
  bool striped_ = true;
  std::vector<wxCheckBox *> stripe_boxes_;
  wxButton *send_ = nullptr;
  FlatButton *buy_tab_, *sell_tab_, *order_;
  wxChoice *hours_;
  wxCheckBox *stop_loss_, *take_profit_;
  wxStaticText *symbol_, *last_label_, *stop_pnl_, *tp_pnl_, *total_;
  wxCollapsiblePane *ladder_;
  wxTextCtrl *stop_pct_, *tp_pct_;
  bool stop_typed_ = false, tp_typed_ = false;
  std::vector<FlatButton *> quick_;
  wxListCtrl *positions_ = nullptr;
  std::string side_ = "BUY";                            // BUY, SELL or SHORT (sell short)
  // the chart only view
  wxPanel *root_ = nullptr, *chart_page_ = nullptr;
  ChartPanel *chart_ = nullptr;
  wxTextCtrl *chart_ticker_ = nullptr, *chart_size_ = nullptr;
  wxStaticText *badge_ = nullptr, *chart_last_ = nullptr, *chart_note_ = nullptr;
  wxChoice *interval_ = nullptr;
  FlatButton *armed_btn_ = nullptr, *short_tab_ = nullptr;
  wxMenuItem *view_ticket_ = nullptr, *view_chart_ = nullptr;
  bool chart_shown_ = false, armed_ = false, bars_again_ = false, test_hooks_done_ = false;
  bool short_allowed_ = false;                          // manual-status 'short': may this account sell short
  std::string short_why_ = "account not read yet";
  wxTimer bars_timer_, chart_account_timer_;
  CommandRunner bars_runner_;                           // the candles never wait behind a ticket check
  wxListCtrl *list_ = nullptr;
  wxStatusBar *status_;
  wxTimer check_timer_, retry_timer_, tickets_timer_;
  CommandRunner runner_;
  CommandRunner halt_runner_;                           // HALT never waits behind another command
  json view_, last_check_;
  std::map<std::string, double> last_;
  bool checking_ = false, check_again_ = false, test_sent_ = false, sash_set_ = false;
  int tries_ = 0;
  std::string run_output_;
};

class ManualApp : public wxApp {
public:
  bool OnInit() override {
    ManualFrame *f = new ManualFrame();
    f->Show();
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(ManualApp);

// The production checkout (~/git/osa_prod, the cron's): the chart's test hooks never run against it, even
// when OSA_REPO points elsewhere
static bool LiveCheckout(const std::string &home)
{
  const char *h = getenv("HOME");
  if(!h) return true;
  std::error_code ec, ec2;
  std::filesystem::path a = std::filesystem::weakly_canonical(home, ec),
                        b = std::filesystem::weakly_canonical(std::string(h) + "/git/osa_prod", ec2);
  return ec || ec2 || a == b;
}

int main(int argc, char **argv)
{
  bool mode_given = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    if(eq != std::string::npos) { v = a.substr(eq + 1); a.erase(eq); }
    if(a == "--help" || a == "-?") {
      std::cout << ProgramDescription << " version " << VersionString << "\n"
                << "Usage: osa_manual_trade [--mode=paper|dry_run|live] [--data=DIR] [--osa-home=DIR] [--dark]\n"
                << "                        [--ticker=SYM] [--side=long|short]   (fill the form only: nothing is sent)\n"
                << "                        [--view=ticket|chart]                (chart: the chart only view, Ctrl+K switches)\n";
      return 0;
    }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--mode") { options.mode = v; mode_given = true; }
    else if(a == "--api") options.api = v;
    else if(a == "--data") options.main_root = v;
    else if(a == "--core") options.core = v;
    else if(a == "--osa-home") options.osa_home = v;
    else if(a == "--test-send") options.test_send = true;
    else if(a == "--dark") options.dark = true;
    else if(a == "--view") {
      if(v != "ticket" && v != "chart") { std::cerr << "ERROR - --view is ticket or chart\n"; return 1; }
      options.chart_view = v == "chart";
    }
    else if(a == "--test-armed") options.test_armed = true;
    else if(a == "--test-hover") options.test_hover = v;
    else if(a == "--test-click") options.test_click = v;
    else if(a == "--ticker") {
      for(char &c : v) c = (char)toupper((unsigned char)c);
      if(v.empty() || v.size() > 12 || v.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-") != std::string::npos) {
        std::cerr << "ERROR - Bad ticker " << v << "\n";
        return 1;
      }
      options.prefill["ticker"] = v;
    }
    else if(a == "--side") {
      if(v == "long") options.prefill.erase("side");
      else if(v == "short") options.prefill["side"] = "SHORT";
      else if(v == "sell") options.prefill["side"] = "SELL";     // sell held shares (osa_sip's chart menu)
      else { std::cerr << "ERROR - --side is long, short or sell\n"; return 1; }
    }
    else if(a == "--prefill") {
      size_t p = 0;
      while(p < v.size()) {
        size_t c = v.find(',', p), e = v.find('=', p);
        std::string item = v.substr(p, c == std::string::npos ? std::string::npos : c - p);
        if(e != std::string::npos && e < p + item.size()) options.prefill[v.substr(p, e - p)] = v.substr(e + 1, p + item.size() - e - 1);
        if(c == std::string::npos) break;
        p = c + 1;
      }
    }
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; return 1; }
  }
  std::error_code ec;
  if(!std::filesystem::exists(options.osa_home + "/cpp/bin/osa_trader", ec))
    std::cerr << "WARNING - " << options.osa_home << " has no cpp/bin/osa_trader: "
              << "the ticket checks will fail until it is built\n";
  // the chart's tests and screenshots arm and click by themselves: only on a sandbox (dry_run or virtual, with
  // another checkout than the live one), never on paper or live
  if((options.test_armed || !options.test_hover.empty() || !options.test_click.empty()) &&
     (!(options.mode == "dry_run" || options.mode == "virtual") || LiveCheckout(options.osa_home))) {
    std::cerr << "ERROR - --test-armed / --test-hover / --test-click work only on dry_run or virtual with another checkout\n";
    return 1;
  }
  if(!options.test_click.empty()) options.test_armed = true;
  if(!getenv("TZ")) setenv("TZ", "America/New_York", 1);   // the chart's sessions are ET hours
  if(options.dark) setenv("GTK_THEME", "Adwaita:dark", 0);   // the dark trading look (GTK_THEME set by the user wins)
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
