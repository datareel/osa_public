// SPDX-License-Identifier: GPL-3.0-or-later
// osa_manual_trade: the osa_prod manual trade window (the old OSA's osa_manual_trade + osa_hold_manual_trade in one window)
// for any core (sip_rules, ai_trader, tam_rules, fam_rules). VIRTUAL ONLY.
//
// The window never talks to a broker and has no order logic of its own. A ticket (buy / sell / flatten / cancel / new
// levels, or one of the owner's controls: pause, resume, block, unblock, size; A485,
// shares or dollars, limit or marketable, stop, target, note) is checked (build_manual_request: a known core with a
// virtual run mode, a buy needs a positive size and a stop under its limit or the last price) and written as ONE
// request file, atomically, to <data>/cores/<core>/manual/requests/<id>.json (manual_order/1). The manager picks it
// up on its next cycle, runs it through the core's normal risk gate and moves it to manual/done/<id>.json with its
// result. The window lists the pending requests, the answered ones and the journal's manual fills.
//
// A hold core (TAM / FAM) takes sell (the whole position, at the next open; no part sale), cancel (a plan or ticket
// still waiting for its entry), flatten and, on a tam_rules / fam_rules core in virtual with hold.manual_buys true,
// a buy ticket: whole shares at a limit, an optional stop under it, targets over it and the days to buy (default 5).
// Buy is off for any other hold core, as the manager refuses it. The core's waiting tickets (hold/book.json
// "tickets") and its manual positions are listed with the positions.
//
//   osa_manual_trade [--data=DIR] [--core=NAME] [--symbol=SYM] [--snapshot=FILE.png]
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <cstdlib>
#include <ctime>
#include <random>

#include "gui_common.h"
#include "gui_model.h"
#include "calendar.h"
#include "manual_check.h"
#include "view_common.h"

using namespace osagui;

namespace {

WindowOptions g_opt;

double Value(wxTextCtrl *t, bool &ok) {
  std::string s = t->GetValue().utf8_string();
  while(!s.empty() && s.back() == ' ') s.pop_back();
  while(!s.empty() && s.front() == ' ') s.erase(0, 1);
  if(s.empty()) return 0;
  char *e = nullptr;
  double d = std::strtod(s.c_str(), &e);
  if(!e || *e) {
    ok = false;
    return 0;
  }
  return d;
}

class ManualFrame : public wxFrame {
public:
  ManualFrame() : wxFrame(nullptr, wxID_ANY, "OSA Manual Trade (VIRTUAL ONLY)") {
    SetOsaIcons(this);
    AddOsaHelpMenu(this);
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *rs = new wxBoxSizer(wxVERTICAL);
    wxStaticText *banner = new wxStaticText(root, wxID_ANY,
                                            "VIRTUAL ONLY - this window writes a request file; the manager runs it through the "
                                            "core's own risk gate on its next cycle. No broker, no real money.",
                                            wxDefaultPosition, wxDefaultSize, wxALIGN_CENTRE_HORIZONTAL | wxST_NO_AUTORESIZE);
    banner->SetFont(UiFont(11, true));
    banner->SetBackgroundColour(pal.accent);
    banner->SetForegroundColour(*wxWHITE);
    rs->Add(banner, 0, wxEXPAND | wxALL, 4);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    core_ = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(180, -1));
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    info_ = new wxStaticText(root, wxID_ANY, "");
    info_->SetForegroundColour(pal.text2);
    bar->Add(info_, 1, wxALIGN_CENTER_VERTICAL);
    rs->Add(bar, 0, wxEXPAND | wxALL, 6);
    controls_ = new wxStaticText(root, wxID_ANY, "");   // A485: what you hold back by hand now
    controls_->SetForegroundColour(pal.down);
    rs->Add(controls_, 0, wxEXPAND | wxLEFT | wxRIGHT | wxBOTTOM, 6);

    wxSplitterWindow *split = new wxSplitterWindow(root, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    // ---- the ticket ----
    wxPanel *tp = new wxPanel(split);
    wxBoxSizer *ts = new wxBoxSizer(wxVERTICAL);
    wxString acts[] = {"Buy", "Sell", "Flatten", "Cancel", "Short", "Stop / target", "Pause", "Resume", "Block", "Unblock", "Size %"};
    action_ = new wxRadioBox(tp, wxID_ANY, "Action", wxDefaultPosition, wxDefaultSize, 11, acts, 4);
    action_->SetItemToolTip(5, "A new stop and / or target for a held position");
    action_->SetItemToolTip(6, "No new entries of this core in the session chosen below; positions keep their exits");
    action_->SetItemToolTip(8, "No new entry in this stock");
    action_->SetItemToolTip(10, "New entries at this percent of their size (100 = full again); no symbol = every stock");
    ts->Add(action_, 0, wxEXPAND | wxALL, 6);
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 6, 8);
    g->AddGrowableCol(1);
    auto row = [&](const char *label, wxWindow *w) {
      g->Add(new wxStaticText(tp, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL);
      g->Add(w, 1, wxEXPAND);
    };
    symbol_ = new wxTextCtrl(tp, wxID_ANY, "");
    symbol_->SetHint("ABC (empty for flatten = everything)");
    row("Symbol", symbol_);
    wxBoxSizer *sz = new wxBoxSizer(wxHORIZONTAL);
    wxString units[] = {"shares", "dollars"};
    unit_ = new wxChoice(tp, wxID_ANY, wxDefaultPosition, wxDefaultSize, 2, units);
    unit_->SetSelection(0);
    size_ = new wxTextCtrl(tp, wxID_ANY, "");
    size_->SetHint("sell: empty = every share held");
    sz->Add(size_, 1, wxRIGHT, 4);
    sz->Add(unit_, 0);
    g->Add(new wxStaticText(tp, wxID_ANY, "Size"), 0, wxALIGN_CENTER_VERTICAL);
    g->Add(sz, 1, wxEXPAND);
    limit_ = new wxTextCtrl(tp, wxID_ANY, "");
    limit_->SetHint("empty = marketable");
    row("Limit", limit_);
    stop_ = new wxTextCtrl(tp, wxID_ANY, "");
    stop_->SetHint("required: under a buy, over a short");
    row("Stop", stop_);
    target_ = new wxTextCtrl(tp, wxID_ANY, "");
    target_->SetHint("optional");
    row("Target", target_);
    wxString ses[] = {"all", "pre", "regular", "post"};
    session_ = new wxChoice(tp, wxID_ANY, wxDefaultPosition, wxDefaultSize, 4, ses);
    session_->SetSelection(0);
    session_->SetToolTip("Pause / Resume: which session (a TAM or FAM core has only all)");
    row("Session", session_);
    days_ = new wxTextCtrl(tp, wxID_ANY, "");
    days_->SetHint("hold buy ticket: trading days to buy, 1-60 (empty = 5)");
    row("Days", days_);
    note_ = new wxTextCtrl(tp, wxID_ANY, "");
    row("Note", note_);
    last_ = new wxStaticText(tp, wxID_ANY, "last: -");
    row("Last price", last_);
    ts->Add(g, 0, wxEXPAND | wxALL, 6);
    wxBoxSizer *bb = new wxBoxSizer(wxHORIZONTAL);
    wxButton *check = new wxButton(tp, wxID_ANY, "Check");
    check->SetToolTip("Check the ticket (nothing is written)");
    wxButton *send = new wxButton(tp, wxID_ANY, "Send request");
    send->SetToolTip("Write the request file; the manager runs it through the core's risk gate on its next cycle");
    bb->Add(check, 0, wxRIGHT, 6);
    bb->Add(send, 0);
    ts->Add(bb, 0, wxALL, 6);
    result_ = new wxTextCtrl(tp, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
    ts->Add(result_, 1, wxEXPAND | wxALL, 6);
    tp->SetSizer(ts);

    // ---- what the core has and what was asked ----
    wxNotebook *nb = new wxNotebook(split, wxID_ANY);
    held_ = new wxListCtrl(nb, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(held_, {{"Symbol", 80}, {"<What", 170}, {"Shares", 70}, {"Price", 80}, {"Stop", 80}, {"Cost", 100}});
    nb->AddPage(held_, "Positions and orders");
    requests_ = new wxListCtrl(nb, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(requests_, {{"Id", 170}, {"<Action", 60}, {"<Symbol", 70}, {"<Size", 80}, {"<Limit", 80}, {"<Stop", 60}, {"<Target", 60},
                            {"<Status", 80}, {"<Reason", 260}, {"<At", 150}, {"<Note", 160}});
    nb->AddPage(requests_, "Requests");
    fills_ = new wxListCtrl(nb, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(fills_, {{"Time (ET)", 150}, {"<Symbol", 70}, {"<Side", 50}, {"Shares", 70}, {"Price", 80}, {"<What", 100}, {"<Tag", 90}});
    nb->AddPage(fills_, "Manual fills");
    split->SplitVertically(tp, nb, 460);
    split->SetMinimumPaneSize(300);
    rs->Add(split, 1, wxEXPAND | wxALL, 4);
    root->SetSizer(rs);

    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Load(); });
    symbol_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { ShowLast(); });
    check->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Build(false); });
    send->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Build(true); });
    held_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &e) {   // a double click: a sell ticket for it
      std::string s = held_->GetItemText(e.GetIndex(), 0).utf8_string();
      if(s.empty()) return;
      action_->SetSelection(1);
      symbol_->SetValue(wxString::FromUTF8(s));
      size_->SetValue("");
    });
    PollEvery(this, 5000, [this] { Load(); });
    OpenSize(this, wxSize(1300, 760));
    ChoiceFill(core_, list_cores(g_opt.data), !g_opt.core.empty() ? g_opt.core : production_core(g_opt.data));
    if(!g_opt.symbol.empty()) symbol_->SetValue(wxString::FromUTF8(g_opt.symbol));   // --symbol: the news window's pick
    Load();
  }
  bool HasData() const { return loaded_; }

private:
  std::string Core() { return ChoiceText(core_); }
  std::string Action() {
    static const char *a[] = {"buy", "sell", "flatten", "cancel", "short", "levels", "pause", "resume", "block", "unblock", "size"};
    int i = action_->GetSelection();
    return i < 0 ? "buy" : a[i];
  }
  std::string Symbol() {
    std::string s = symbol_->GetValue().utf8_string();
    std::string out;
    for(char ch : s)
      if(ch != ' ') out += static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    return out;
  }
  LivePrice Live(const std::string &sym) { return live_price(g_opt.data, g_opt.osa_data, Core(), sym, time(nullptr)); }
  void ShowLast() {
    std::string sym = Symbol();
    LivePrice l = Live(sym);
    std::string halted = stock_halted(g_opt.data, sym, time(nullptr));
    last_->SetForegroundColour(halted.empty() ? pal.text : pal.down);
    last_->SetLabel(wxString::FromUTF8(!halted.empty() ? halted
                                       : l.price > 0   ? num(l.price, 4) + "  at " + osa::cal::et_iso(l.t).substr(11, 5) + " ET (" + l.source + ")"
                                                       : std::string("- (no price today: give a limit)")));
  }

  void Load() {
    ChoiceFill(core_, list_cores(g_opt.data));
    ManagerView mgr = read_manager(g_opt.data, time(nullptr));
    std::vector<std::string> days = core_days(g_opt.data, Core());
    std::string today = today_et(time(nullptr));
    card_ = read_core_card(g_opt.data, Core(), !days.empty() && days.front() == today ? today : "", mgr);
    int ui = card_.hold ? (card_.manual_buys ? 2 : 1) : 0;
    if(ui != hold_ui_) {   // a hold core: sell (whole position), flatten, cancel; a buy ticket only where allowed
      hold_ui_ = ui;
      bool buy = ui != 1;
      action_->Enable(0, buy);
      if(!buy && action_->GetSelection() == 0) action_->SetSelection(1);
      action_->SetItemToolTip(0, buy ? "" : wxString::FromUTF8(hold_buy_refusal(g_opt.data, Core())));
      size_->SetHint(ui == 0 ? "sell: empty = every share held"
                     : ui == 2 ? "buy: whole shares; sell: leave empty (the whole position)"
                               : "hold core: the whole position (leave empty)");
      limit_->SetHint(ui == 2 ? "required for a hold buy ticket" : "empty = marketable");
      stop_->SetHint(ui == 0 ? "required: under a buy, over a short" : "optional, under the limit");
      target_->SetHint(ui == 0 ? "optional" : "optional: prices over the limit (space separated)");
      days_->Enable(ui == 2);
      if(ui != 2) days_->SetValue("");
      unit_->Enable(ui == 0);
      if(ui != 0) unit_->SetSelection(0);
    }
    bool shorts = !card_.hold && card_.allow_short;   // Short only where the core may sell short (trade.allow_short)
    action_->Enable(4, shorts);
    if(!shorts && action_->GetSelection() == 4) action_->SetSelection(1);
    action_->SetItemToolTip(4, shorts ? "" : "this core sells nothing short (trade.allow_short)");
    info_->SetLabel(wxString::FromUTF8(card_.model + "  " + card_.run_mode + "  " + (card_.enabled ? "enabled" : "DISABLED") +
                                       (card_.has_day ? "   cash " + money(card_.cash) + "   realized " + money(card_.realized) +
                                                            (card_.hold ? "" : "   day " + card_.day)
                                                      : "   " + card_.note) +
                                       "   manager " + (mgr.running ? "running" : "NOT running: requests wait")));
    const std::vector<std::string> on = read_controls(g_opt.data, Core(), time(nullptr));
    controls_->SetLabel(wxString::FromUTF8(on.empty() ? "" : "Your controls on this core: " + join(on, "; ")));
    std::vector<std::vector<std::string>> held;
    for(const PositionRow &p : card_.positions)
      held.push_back({p.symbol, p.state + (p.manual ? " (manual)" : ""), std::to_string(p.shares), num(p.avg, 4),
                      p.stop > 0 ? num(p.stop, 4) : "", money(p.cost)});
    for(const TicketRow &t : card_.tickets) {
      std::string tg;
      for(double x : t.targets) tg += (tg.empty() ? "" : " ") + num(x, 2);
      held.push_back({t.symbol, "manual ticket, buy by " + t.entry_by.substr(0, 10) + (tg.empty() ? "" : ", targets " + tg),
                      std::to_string(t.shares), num(t.limit, 4), t.stop > 0 ? num(t.stop, 4) : "", ""});
    }
    for(const OrderRow &o : card_.working)
      held.push_back({o.symbol, "working " + o.side + " " + o.type + " (" + o.purpose + ")", std::to_string(o.qty),
                      o.limit > 0 ? num(o.limit, 4) : "", o.stop > 0 ? num(o.stop, 4) : "", ""});
    if(held.empty()) held.push_back({"", "no positions and no working orders", "", "", "", ""});
    ListFill(held_, held);
    std::vector<std::vector<std::string>> req;
    for(const ManualRow &m : read_manual(g_opt.data, Core()))
      req.push_back({m.id, m.action, m.symbol, m.size, m.limit, m.stop, m.target, m.status, m.reason, m.at, m.note});
    if(req.empty()) req.push_back({"no requests yet"});
    ListFill(requests_, req);
    std::string folder = card_.hold ? g_opt.data + "/cores/" + Core() + "/hold" : day_folder(g_opt.data, Core(), card_.day);
    std::vector<std::vector<std::string>> fills;
    if(!card_.day.empty() || card_.hold) {
      DayTrades t = read_day_trades(folder, card_.hold);
      for(auto it = t.fills.rbegin(); it != t.fills.rend(); ++it)
        if(it->tag.find("manual") != std::string::npos || it->purpose == "manual")
          fills.push_back({it->time, it->symbol, it->side, std::to_string(it->qty), num(it->price, 4), it->purpose, it->tag});
    }
    if(fills.empty()) fills.push_back({"", "", "", "", "", "", "no manual fills"});
    ListFill(fills_, fills);
    ShowLast();   // the price moves while the ticket is filled in
    loaded_ = true;
  }

  void Result(const std::string &s, bool bad) {
    result_->SetForegroundColour(bad ? pal.down : pal.text);
    result_->SetValue(wxString::FromUTF8(s));
  }

  void Build(bool send) {
    ManualOrder o;
    o.core = Core();
    o.action = Action();
    o.symbol = Symbol();
    o.note = note_->GetValue().utf8_string();
    bool ok = true;
    double size = Value(size_, ok);
    if(o.action == "size") o.percent = size;   // a percent, whatever the unit says
    else if(unit_->GetSelection() == 1) o.dollars = size;
    else {
      o.shares = static_cast<long long>(size);
      if(size != static_cast<double>(o.shares)) ok = false;
    }
    o.limit = Value(limit_, ok);
    o.stop = Value(stop_, ok);
    if(card_.hold) {   // a hold ticket: any number of targets, and the days to buy
      if(!parse_prices(target_->GetValue().utf8_string(), o.targets)) ok = false;
      double days = Value(days_, ok);
      o.days = static_cast<int>(days);
      if(days != static_cast<double>(o.days)) ok = false;
    } else {
      o.target = Value(target_, ok);
    }
    LivePrice live = Live(o.symbol);
    o.last = live.price;
    if(!ok) {
      Result("Not a number in size, limit, stop, target or days (shares and days are whole numbers)", true);
      return;
    }
    if(o.action != "buy" && o.action != "short") {   // stop, targets and days belong to an entry, a stop and a target to new levels
      o.days = 0;
      if(o.action != "levels") o.stop = o.target = 0, o.targets.clear();
      if(o.action != "sell") o.shares = 0, o.dollars = 0, o.limit = 0;
    }
    if(o.action == "pause" || o.action == "resume") {
      o.session = ChoiceText(session_);
      o.symbol.clear();
    }
    std::random_device rd;
    J req;
    std::vector<std::string> errs;
    if(!build_manual_request(g_opt.data, o, time(nullptr), rd() & 0xffff, req, errs)) {
      Result("Not sent:\n" + join(errs, "\n"), true);
      return;
    }
    std::vector<std::string> notes = ticket_notes(g_opt.data, o, live, time(nullptr));   // A464: said, never refused
    std::string look = notes.empty() ? "" : "Look at this first:\n  - " + join(notes, "\n  - ") + "\n\n";
    if(!send) {
      Result(look + "The ticket is complete. Send writes this request (the manager's risk gate decides):\n\n" + req.dump(2), false);
      return;
    }
    if(g_opt.snapshot.empty() &&
       !Ask(this, "Send manual request", wxString::FromUTF8("Write this request for core " + o.core +
                                                           "? The manager runs it through the core's risk gate on its next cycle "
                                                           "(virtual only).\n\n" + look + req.dump(2)),
            "Send"))
      return;
    std::string path, why;
    if(!write_manual_request(g_opt.data, req, path, &why)) {
      Result("Not written: " + why, true);
      return;
    }
    Result("Written " + path + "\nThe manager answers in manual/done/ on its next cycle (the Requests tab).", false);
    Load();
  }

  wxChoice *core_, *unit_, *session_;
  wxRadioBox *action_;
  wxTextCtrl *symbol_, *size_, *limit_, *stop_, *target_, *days_, *note_, *result_;
  wxStaticText *info_, *last_, *controls_;
  wxListCtrl *held_, *requests_, *fills_;
  CoreCard card_;
  bool loaded_ = false;
  int hold_ui_ = -1;   // 0 a SIP / AI core, 1 a hold core without buys, 2 a hold core that takes buy tickets
};

}  // namespace

class ManualApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    SetAppName("osa_manual_trade");
    pal.Load();
    ManualFrame *f = new ManualFrame();
    f->Show();
    if(!g_opt.snapshot.empty()) ArmSnapshot(f, g_opt.snapshot, g_opt.snapshot_delay_ms, [f] { return f->HasData(); });
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(ManualApp);

int main(int argc, char **argv) {
  int code = 0;
  if(!g_opt.Parse(argc, argv, "osa_manual_trade",
                  "OSA Manual Trade: manual order requests for one core, run by the manager through its risk gate (virtual only)",
                  code))
    return code;
  int one = 1;
  return wxEntry(one, argv);
}
