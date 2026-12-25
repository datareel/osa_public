// SPDX-License-Identifier: GPL-3.0-or-later
// osa_cockpit: the osa_prod cockpit (the old OSA's osa_cockpit + osa_trades + osa_journal_app in one window). Virtual only.
//   Cores     a card per core: realized today, cash, positions, working orders, fills, refusals, the scorecard (day,
//             week, red streaks, go-live gate; docs/reports.md), health flags and
//             config status; the manager's state, the positions (shorts too, each with its last price and open P&L) and working
//             orders of every core, the alert log
//   Trades    one core's fills and round trips of a day, long and short, and those carried in from an earlier day
//   Journal   one core's day: orders, fills, cancels, refusals, the model's decisions (refusals and memory records
//             included) and config changes, by time; the selected record in full
//   Settings  one core's core.json in a form or as raw JSON. Check and Save run the SAME loader the manager uses
//             (load_core_config); a refused text is not written and the reasons are shown; a good one is written
//             atomically and the manager applies it on its next cycle (nothing is restarted). Disable / Enable core
//             set "enabled".
//   Hold      a TAM / FAM core's book: positions and their stops, targets and legs, working DAY orders, the plan book
//             it reads, closed plans, the daily-fallback flag (the old OSA's hold pages)
//   Picks     the hot picks; Add / Remove append one request through picks.h, as `osa_services lists picks` does
//   Report    `osa report daily`: each core's scorecard line, gate, regime and alerts, the report text
//   System    readiness (`osa ready`), the data services, the alert log, the audit trail and its verify
//   Memory    an AI core's memory versions and their notes (read only; a rollback is the owner's CLI command)
// It reads osa_prod's files under the data dir (gui_model.h, gui_model_pages.h have the list), every 5 seconds; its writes
// are core.json through the loader, a picks request and the kill switch (the HALT button: at once, no question; Resume
// asks for the word), which `osa broker halt` writes too. It talks to no broker and no data service.
//
//   osa_cockpit [--data=DIR] [--osa-data=DIR] [--core=NAME] [--day=YYYY-MM-DD] [--tab=N] [--snapshot=FILE.png]
#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <ctime>
#include <cmath>
#include <iostream>
#include <map>

#include "gui_common.h"
#include "gui_model.h"
#include "gui_model_pages.h"
#include "view_common.h"

using namespace osagui;
using osa::CoreConfig;

namespace {

WindowOptions g_opt;

std::string signed_money(double v) { return (v > 0.005 ? "+" : "") + money(v); }

// ---------------- the cards ----------------
class CardsPanel : public wxScrolledWindow {
public:
  explicit CardsPanel(wxWindow *parent) : wxScrolledWindow(parent, wxID_ANY) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetScrollRate(0, 16);
    Bind(wxEVT_PAINT, &CardsPanel::OnPaint, this);
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Relayout(); e.Skip(); });
    Bind(wxEVT_LEFT_UP, [this](wxMouseEvent &e) {
      wxPoint p = CalcUnscrolledPosition(e.GetPosition());
      for(std::size_t i = 0; i < rects_.size(); i++)
        if(rects_[i].Contains(p) && on_pick) on_pick(cards_[i].name);
    });
  }
  void SetCards(std::vector<CoreCard> cards, const std::string &selected) {
    cards_ = std::move(cards);
    selected_ = selected;
    Relayout();
    Refresh();
  }
  std::function<void(const std::string &)> on_pick;

private:
  static const int W = 330, GAP = 10;
  std::vector<std::string> Lines(const CoreCard &c) const {
    std::vector<std::string> l;
    l.push_back(c.model + "  " + c.run_mode + "  " + (c.enabled ? "enabled" : "DISABLED") +
                (c.hold ? "" : (c.day.empty() ? "" : "  day " + c.day)));
    if(!c.note.empty()) l.push_back(c.note);
    if(c.has_day) {
      l.push_back("cash " + money(c.cash) + "   equity " + money(c.equity) + "   open " + signed_money(c.unrealized));
      l.push_back(std::to_string(c.positions.size()) + " positions, " + std::to_string(c.working.size()) + " working orders");
      l.push_back(std::to_string(c.fills) + " fills, " + std::to_string(c.round_trips) + " round trips (" + std::to_string(c.wins) + "W " +
                  std::to_string(c.losses) + "L), " + std::to_string(c.refusals) + " refusals");
      if(!c.hold && !c.next_minute.empty()) l.push_back(c.finished ? "day finished" : "manager at " + c.next_minute);
      if(c.hold) l.push_back("last step " + (c.day.empty() ? std::string("-") : c.day));
    }
    if(!c.hold && !c.day.empty())
      for(const std::string &x : c.score.lines()) l.push_back(x);   // the scorecard: day, week, streaks, gate
    l.push_back("config: " + c.config_status);
    for(const std::string &f : c.flags) l.push_back("HEALTH: " + f);
    return l;
  }
  int Height(const CoreCard &c) const { return 50 + 15 * static_cast<int>(Lines(c).size()) + 6; }
  void Relayout() {
    int width = std::max(W + 2 * GAP, GetClientSize().x);
    int cols = std::max(1, (width - GAP) / (W + GAP));
    rects_.clear();
    int x = GAP, y = GAP, row_h = 0, col = 0;
    for(const CoreCard &c : cards_) {
      int h = Height(c);
      rects_.push_back(wxRect(x, y, W, h));
      row_h = std::max(row_h, h);
      if(++col == cols) {
        col = 0;
        x = GAP;
        y += row_h + GAP;
        row_h = 0;
      } else {
        x += W + GAP;
      }
    }
    SetVirtualSize(width, y + row_h + GAP);
  }
  void OnPaint(wxPaintEvent &) {
    wxAutoBufferedPaintDC dc(this);
    DoPrepareDC(dc);
    dc.SetBackground(wxBrush(pal.bg));
    dc.Clear();
    if(cards_.empty()) {
      Text(dc, "No cores in " + g_opt.data + "/cores", 12, 12, pal.muted, UiFont(10));
      return;
    }
    wxFont small = UiFont(8.5), big = UiFont(13, true), body = UiFont(8.5);
    for(std::size_t i = 0; i < cards_.size(); i++) {
      const CoreCard &c = cards_[i];
      wxRect r = rects_[i];
      wxColour frame = c.config_bad ? pal.down : !c.flags.empty() ? pal.warn : c.name == selected_ ? pal.accent : pal.border;
      dc.SetPen(wxPen(frame, frame == pal.border ? 1 : 2));
      dc.SetBrush(wxBrush(pal.surface));
      dc.DrawRoundedRectangle(r.x, r.y, r.width, r.height, 8);
      Text(dc, osagui::Fit(dc, c.name + (c.hold ? "  (hold)" : "") + (c.pending ? "  - edit pending" : ""), r.width - 20, small), r.x + 10, r.y + 6,
           pal.muted, small);
      // a hold core's book is one account from its start; a day core's card is one day
      std::string value = !c.has_day ? "no data" : signed_money(c.realized) + (c.hold ? " realized in all" : " realized that day");
      wxColour vc = !c.has_day ? pal.muted : c.realized > 0.005 ? pal.up : c.realized < -0.005 ? pal.down : pal.text;
      Text(dc, osagui::Fit(dc, value, r.width - 20, big), r.x + 10, r.y + 20, vc, big);
      int ly = r.y + 46;
      for(const std::string &l : Lines(c)) {
        wxColour lc = l.rfind("HEALTH", 0) == 0 ? pal.warn : (l.rfind("config: REFUSED", 0) == 0 || l.find("refused by the loader") != std::string::npos) ? pal.down : pal.text2;
        Text(dc, osagui::Fit(dc, l, r.width - 20, body), r.x + 10, ly, lc, body);
        ly += 15;
      }
    }
  }
  std::vector<CoreCard> cards_;
  std::vector<wxRect> rects_;
  std::string selected_;
};

// ---------------- the window ----------------
class CockpitFrame : public wxFrame {
public:
  CockpitFrame() : wxFrame(nullptr, wxID_ANY, "OSA Cockpit (virtual only)") {
    SetOsaIcons(this);
    AddOsaHelpMenu(this);
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *rs = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    wxStaticText *banner = new wxStaticText(root, wxID_ANY, "VIRTUAL ONLY");
    banner->SetFont(UiFont(10, true));
    banner->SetForegroundColour(pal.accent);
    bar->Add(banner, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 14);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    core_ = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(180, -1));
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    bar->Add(new wxStaticText(root, wxID_ANY, "Day"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    day_ = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(160, -1));
    bar->Add(day_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    manager_ = new wxStaticText(root, wxID_ANY, "");
    manager_->SetForegroundColour(pal.text2);
    bar->Add(manager_, 1, wxALIGN_CENTER_VERTICAL);
    halt_btn_ = new wxButton(root, wxID_ANY, "HALT");
    halt_btn_->SetToolTip("Stops every new entry of every core at once, with no question asked; working entries are cancelled, held "
                          "shares keep their stops and targets (osa broker halt)");
    halt_btn_->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Halt(); });
    bar->Add(halt_btn_, 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 8);
    rs->Add(bar, 0, wxEXPAND | wxALL, 6);
    halt_ = new wxStaticText(root, wxID_ANY, "");
    halt_->SetFont(UiFont(10, true));
    rs->Add(halt_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);
    flags_ = new wxStaticText(root, wxID_ANY, "");
    flags_->SetForegroundColour(pal.warn);
    rs->Add(flags_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);
    ready_ = new wxStaticText(root, wxID_ANY, "");
    rs->Add(ready_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);

    book_ = new wxNotebook(root, wxID_ANY);
    BuildCores();
    BuildTrades();
    BuildJournal();
    BuildSettings();
    BuildHold();
    BuildPicks();
    BuildReport();
    BuildSystem();
    BuildMemory();
    rs->Add(book_, 1, wxEXPAND | wxALL, 4);
    root->SetSizer(rs);

    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { CoreChanged(); });
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { LoadTab(); });
    book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) { LoadTab(); e.Skip(); });
    PollEvery(this, 5000, [this] { Load(); });
    if(g_opt.tab > 0 && g_opt.tab < (int)book_->GetPageCount()) book_->SetSelection(g_opt.tab);
    OpenSize(this, wxSize(1400, 860));
    Load();
    LoadSettings();
  }
  bool HasData() const { return loaded_; }

private:
  // ---- the kill switch (A403): stopping never waits, starting again asks for the word ----
  void Halt() {
    std::string err;
    bool ok;
    if(!read_halt(g_opt.data).on) {
      ok = halt_all(g_opt.data, "the cockpit's HALT button", time(nullptr), err);
    } else {
      wxString w = wxGetTextFromUser("Every core may open new entries again.\n\nType RESUME to lift the HALT:", "Lift the HALT", "", this);
      if(w.empty()) return;
      ok = resume_all(g_opt.data, w.Trim().Trim(false).utf8_string(), time(nullptr), err);
    }
    if(!ok) Tell(this, "HALT", wxString::FromUTF8("Not changed: " + err), MsgKind::error);
    ShowHalt();
  }
  void ShowHalt() {
    HaltView h = read_halt(g_opt.data);
    halt_->SetLabel(wxString::FromUTF8(h.on ? h.line : ""));
    halt_->SetForegroundColour(pal.down);
    halt_->Show(h.on);
    halt_btn_->SetLabel(h.on ? "Resume..." : "HALT");
    halt_->GetParent()->Layout();
  }

  // ---- pages ----
  void BuildCores() {
    wxPanel *p = new wxPanel(book_);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    wxSplitterWindow *split = new wxSplitterWindow(p, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    cards_ = new CardsPanel(split);
    cards_->on_pick = [this](const std::string &c) {
      ChoiceFill(core_, list_cores(g_opt.data), c);
      core_->SetStringSelection(wxString::FromUTF8(c));
      CoreChanged();
    };
    wxSplitterWindow *lower = new wxSplitterWindow(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    held_ = new wxListCtrl(lower, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(held_, {{"Core", 120}, {"<Symbol", 80}, {"<What", 140}, {"Shares", 70}, {"Price", 80}, {"Stop", 80}, {"Last", 80},
                        {"Open P&L", 90}, {"Cost", 100}, {"<Placed / price of", 120}});
    alerts_ = new wxListCtrl(lower, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(alerts_, {{"Time (ET)", 165}, {"<Level", 60}, {"<Alert", 520}});
    lower->SplitVertically(held_, alerts_, 760);
    split->SplitHorizontally(cards_, lower, 420);
    split->SetSashGravity(0.6);
    s->Add(split, 1, wxEXPAND);
    p->SetSizer(s);
    book_->AddPage(p, "Cores");
  }
  void BuildTrades() {
    wxPanel *p = new wxPanel(book_);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    trades_note_ = new wxStaticText(p, wxID_ANY, "");
    s->Add(trades_note_, 0, wxALL, 6);
    wxSplitterWindow *split = new wxSplitterWindow(p, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    trips_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(trips_, {{"Symbol", 80}, {"<Side", 55}, {"<Opened", 165}, {"<Closed", 165}, {"Shares", 70}, {"Avg buy", 90}, {"Avg sell", 90},
                         {"P&L", 100}, {"<Exit", 120}});
    fills_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(fills_, {{"Time (ET)", 165}, {"<Symbol", 80}, {"<Side", 60}, {"Shares", 70}, {"Price", 90}, {"<What", 110}, {"<Tag", 120}});
    split->SplitHorizontally(trips_, fills_, 300);
    s->Add(split, 1, wxEXPAND);
    p->SetSizer(s);
    book_->AddPage(p, "Trades");
  }
  void BuildJournal() {
    wxPanel *p = new wxPanel(book_);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    b->Add(new wxStaticText(p, wxID_ANY, "Show"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    jfilter_ = new wxChoice(p, wxID_ANY);
    for(const char *f : {"everything", "journal", "decision", "memory", "config", "refusals only"}) jfilter_->Append(f);
    jfilter_->SetSelection(0);
    b->Add(jfilter_, 0, wxRIGHT, 10);
    b->Add(new wxStaticText(p, wxID_ANY, "Symbol"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    jsymbol_ = new wxTextCtrl(p, wxID_ANY, wxString::FromUTF8(g_opt.symbol), wxDefaultPosition, wxSize(90, -1));
    jsymbol_->SetToolTip("One ticker's flow through the day: its plan rows, decisions, orders, fills and refusals");
    b->Add(jsymbol_, 0, wxRIGHT, 10);
    jnote_ = new wxStaticText(p, wxID_ANY, "");
    b->Add(jnote_, 1, wxALIGN_CENTER_VERTICAL);
    s->Add(b, 0, wxEXPAND | wxALL, 6);
    wxSplitterWindow *split = new wxSplitterWindow(p, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    journal_ = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(journal_, {{"Time (ET)", 165}, {"<Source", 80}, {"<Kind", 110}, {"<Symbol", 80}, {"<What", 760}});
    jdetail_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
    jdetail_->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
    split->SplitHorizontally(journal_, jdetail_, -180);
    split->SetSashGravity(1.0);
    s->Add(split, 1, wxEXPAND);
    p->SetSizer(s);
    jfilter_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { LoadJournal(); });
    jsymbol_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { LoadJournal(); });
    journal_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) {
      long i = e.GetIndex();
      if(i >= 0 && i < (long)jrows_.size()) jdetail_->SetValue(wxString::FromUTF8(jrows_[i].raw.dump(2)));
    });
    book_->AddPage(p, "Journal");
  }
  void BuildSettings() {
    wxPanel *p = new wxPanel(book_);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    set_head_ = new wxStaticText(p, wxID_ANY, "");
    s->Add(set_head_, 0, wxEXPAND | wxALL, 6);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    auto button = [&](const char *label, const char *tip, std::function<void()> fn) {
      wxButton *x = new wxButton(p, wxID_ANY, label);
      x->SetToolTip(tip);
      x->Bind(wxEVT_BUTTON, [fn](wxCommandEvent &) { fn(); });
      b->Add(x, 0, wxRIGHT, 6);
      return x;
    };
    button("Check", "Run the manager's loader on the text (nothing is written)", [this] { Check(); });
    button("Save", "Check, then write core.json atomically: the manager applies it on its next cycle", [this] { Save(); });
    button("Reload", "Read core.json again (edits not saved are lost)", [this] { if(DropEdits("read core.json again")) LoadSettings(); });
    button("Disable core", "enabled = false: no new entries from the next cycle (held shares keep their exits)", [this] { SetEnabled(false); });
    button("Enable core", "enabled = true: the core trades again from the next cycle", [this] { SetEnabled(true); });
    s->Add(b, 0, wxLEFT | wxRIGHT | wxBOTTOM, 6);
    wxSplitterWindow *split = new wxSplitterWindow(p, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    edit_book_ = new wxNotebook(split, wxID_ANY);
    form_ = new wxScrolledWindow(edit_book_, wxID_ANY);
    form_->SetScrollRate(0, 16);
    edit_book_->AddPage(form_, "Form");
    raw_ = new wxTextCtrl(edit_book_, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_DONTWRAP);
    raw_->SetFont(wxFont(wxFontInfo(10).Family(wxFONTFAMILY_TELETYPE)));
    edit_book_->AddPage(raw_, "Raw JSON");
    result_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
    split->SplitHorizontally(edit_book_, result_, -140);
    split->SetSashGravity(1.0);
    s->Add(split, 1, wxEXPAND);
    p->SetSizer(s);
    // the form and the raw text follow each other when the page changes; a page whose text can't be read is not left
    // (its edits would be lost, and Save would write the older text)
    edit_book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGING, [this](wxBookCtrlEvent &e) {
      if(e.GetEventObject() != edit_book_) { e.Skip(); return; }
      std::string text;
      std::vector<std::string> errs;
      if(e.GetOldSelection() == 1 && !J::parse(raw_->GetValue().utf8_string(), nullptr, false).is_object()) {
        Result("The raw text is not valid JSON: fix it, or Reload, before the form can show it", true);
        e.Veto();
      } else if(e.GetOldSelection() == 0 && !FormText(text, errs)) {
        Result("The form has values that do not parse:\n" + join(errs, "\n"), true);
        e.Veto();
      } else {
        e.Skip();
      }
    });
    edit_book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) {
      if(e.GetEventObject() != edit_book_) { e.Skip(); return; }
      if(e.GetSelection() == 1) {
        std::string text;
        std::vector<std::string> errs;
        if(FormText(text, errs)) raw_->SetValue(wxString::FromUTF8(text));
        else Result("The form has values that do not parse:\n" + join(errs, "\n"), true);
      } else {
        J j = J::parse(raw_->GetValue().utf8_string(), nullptr, false);
        if(j.is_object()) BuildForm(j);
        else Result("The raw text is not valid JSON: the form shows the last valid text", true);
      }
      e.Skip();
    });
    book_->AddPage(p, "Settings");
  }

  // A choice on a TablePage's bar, with its label
  wxChoice *BarChoice(TablePage *pg, const char *label, int width) {
    pg->bar->Add(new wxStaticText(pg, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    wxChoice *c = new wxChoice(pg, wxID_ANY, wxDefaultPosition, wxSize(width, -1));
    pg->bar->Add(c, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 8);
    c->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { LoadTab(); });
    return c;
  }

  void BuildHold() {
    wxPanel *p = new wxPanel(book_);
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    b->Add(new wxStaticText(p, wxID_ANY, "Hold core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    hcore_ = new wxChoice(p, wxID_ANY, wxDefaultPosition, wxSize(180, -1));
    hcore_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { LoadHold(); });
    b->Add(hcore_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    hhead_ = new wxStaticText(p, wxID_ANY, "");
    b->Add(hhead_, 1, wxALIGN_CENTER_VERTICAL);
    s->Add(b, 0, wxEXPAND | wxALL, 6);
    hfallback_ = new wxStaticText(p, wxID_ANY, "");
    hfallback_->SetForegroundColour(pal.warn);
    s->Add(hfallback_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);
    wxNotebook *nb = new wxNotebook(p, wxID_ANY);
    hpos_ = new TablePage(nb);
    horders_ = new TablePage(nb);
    hplans_ = new TablePage(nb);
    hclosed_ = new TablePage(nb);
    nb->AddPage(hpos_, "Positions and stops");
    nb->AddPage(horders_, "Working orders");
    nb->AddPage(hplans_, "Plan book");
    nb->AddPage(hclosed_, "Closed");
    s->Add(nb, 1, wxEXPAND | wxALL, 4);
    p->SetSizer(s);
    book_->AddPage(p, "Hold");
  }
  void LoadHold() {
    ChoiceFill(hcore_, hold_cores(g_opt.data), Core());
    HoldView h = read_hold(g_opt.data, g_opt.osa_data, ChoiceText(hcore_));
    if(ChoiceText(hcore_).empty()) h.head = "no hold cores (tam_rules, fam_rules, hold_ai) in " + g_opt.data + "/cores";
    hhead_->SetLabel(wxString::FromUTF8(h.head));
    hfallback_->SetLabel(wxString::FromUTF8(h.fallback.empty() ? "daily fallback: none (every symbol had its 5-minute bars)" : "DAILY FALLBACK: " + h.fallback));
    hfallback_->SetForegroundColour(h.fallback.empty() ? pal.text2 : pal.warn);
    h.positions.note = "Sales, cancels and flatten go through the manual trade window (hold cores: whole positions)";
    hpos_->Set(h.positions);
    horders_->Set(h.orders);
    hplans_->Set(h.plans);
    hclosed_->Set(h.closed);
  }

  void BuildPicks() {
    picks_ = new TablePage(book_, true);
    auto text = [&](const char *label, int w, const char *hint) {
      picks_->bar->Add(new wxStaticText(picks_, wxID_ANY, label), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
      wxTextCtrl *t = new wxTextCtrl(picks_, wxID_ANY, "", wxDefaultPosition, wxSize(w, -1));
      t->SetHint(hint);
      picks_->bar->Add(t, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 8);
      return t;
    };
    pticker_ = text("Ticker", 80, "ABC");
    preason_ = text("Reason", 200, "why (optional)");
    picks_->bar->Add(new wxStaticText(picks_, wxID_ANY, "Until"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    pexpires_ = new wxChoice(picks_, wxID_ANY);
    for(const char *e : {"day", "pre", "regular", "post"}) pexpires_->Append(e);
    pexpires_->SetSelection(0);
    picks_->bar->Add(pexpires_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 8);
    psize_ = text("Size x", 50, "1.0");
    wxButton *add = new wxButton(picks_, wxID_ANY, "Add");
    add->SetToolTip("osa_services lists picks add: one request line; the SIP plan producer reads the active picks");
    wxButton *rem = new wxButton(picks_, wxID_ANY, "Remove");
    rem->SetToolTip("osa_services lists picks remove: the ticker (or the selected pick) is dropped and kept out of the feeds");
    picks_->bar->Add(add, 0, wxRIGHT, 4);
    picks_->bar->Add(rem, 0, wxRIGHT, 4);
    add->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Pick(true); });
    rem->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Pick(false); });
    picks_->list->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) {
      pticker_->SetValue(wxString::FromUTF8(picks_->Cell(e.GetIndex(), 0)));
      e.Skip();
    });
    book_->AddPage(picks_, "Picks");
  }
  void Pick(bool add) {
    PickAsk a;
    a.ticker = pticker_->GetValue().Upper().Trim().Trim(false).utf8_string();
    a.reason = preason_->GetValue().utf8_string();
    a.expires = ChoiceText(pexpires_);
    std::string sf = psize_->GetValue().Trim().Trim(false).utf8_string();
    if(!sf.empty()) a.size_factor = std::atof(sf.c_str());
    if(a.ticker.empty()) {
      Tell(this, "Hot picks", "Give a ticker (or select a pick to remove)", MsgKind::warning);
      return;
    }
    if(g_opt.snapshot.empty() &&
       !Ask(this, add ? "Add hot pick" : "Remove hot pick",
            wxString::FromUTF8((add ? "Add " : "Remove ") + a.ticker + " (until " + a.expires + ")?\n\nOne request line in " +
                               picks_folder(g_opt.data) + ", as `osa_services lists picks " + (add ? "add" : "remove") + "` writes it."),
            add ? "Add" : "Remove"))
      return;
    std::string msg;
    bool ok = add ? picks_add(g_opt.data, a, time(nullptr), msg) : picks_remove(g_opt.data, a, time(nullptr), msg);
    Tell(this, "Hot picks", wxString::FromUTF8(msg), ok ? MsgKind::info : MsgKind::error);
    picks_->Set(read_picks(g_opt.data, time(nullptr)));
  }

  void BuildReport() {
    report_ = new TablePage(book_, true);
    rday_ = BarChoice(report_, "Report of", 130);
    book_->AddPage(report_, "Report");
  }
  void LoadReport() {
    ChoiceFill(rday_, report_days(g_opt.data));
    ReportView r = read_report(g_opt.data, ChoiceText(rday_));
    r.cores.note = r.head;
    report_->Set(r.cores);
    if(ListSelected(report_->list) < 0 && report_->list->GetItemCount() > 0)
      report_->list->SetItemState(0, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
  }

  void BuildSystem() {
    wxNotebook *nb = new wxNotebook(book_, wxID_ANY);
    sready_ = new TablePage(nb);
    sservices_ = new TablePage(nb);
    salerts_ = new TablePage(nb);
    saudit_ = new TablePage(nb, true);
    aday_ = BarChoice(saudit_, "Day", 130);
    wxButton *verify = new wxButton(saudit_, wxID_ANY, "Verify chain");
    verify->SetToolTip("osa audit verify --all: checks every day file's hash chain (read only)");
    saudit_->bar->Add(verify, 0, wxRIGHT, 8);
    averify_ = new wxStaticText(saudit_, wxID_ANY, "");
    saudit_->bar->Add(averify_, 0, wxALIGN_CENTER_VERTICAL);
    verify->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Verify(); });
    nb->AddPage(sready_, "Readiness");
    nb->AddPage(sservices_, "Data services");
    nb->AddPage(salerts_, "Alerts");
    nb->AddPage(saudit_, "Audit");
    book_->AddPage(nb, "System");
  }
  void Verify() {
    std::string r = audit_verify(g_opt.data);
    averify_->SetLabel(wxString::FromUTF8(r));
    averify_->SetForegroundColour(r.rfind("BROKEN", 0) == 0 ? pal.down : pal.up);
    saudit_->Layout();
  }
  void LoadSystem() {
    sready_->Set(read_readiness(g_opt.data, time(nullptr)));
    sservices_->Set(read_services(g_opt.data));
    salerts_->Set(read_alert_table(g_opt.data));
    ChoiceFill(aday_, audit_day_list(g_opt.data));
    saudit_->Set(read_audit(g_opt.data, ChoiceText(aday_)));
    if(!verified_ && !g_opt.snapshot.empty()) {   // the headless check shows the verify line too
      Verify();
      verified_ = true;
    }
  }

  void BuildMemory() {
    memory_ = new TablePage(book_, true);
    mcore_ = BarChoice(memory_, "AI core", 180);
    book_->AddPage(memory_, "Memory");
  }
  void LoadMemory() {
    ChoiceFill(mcore_, memory_cores(g_opt.data), Core());
    memory_->Set(read_memory_versions(g_opt.data, ChoiceText(mcore_)));
  }

  // ---- loading ----
  std::string Core() { return ChoiceText(core_); }
  std::string Day() { return ChoiceText(day_); }
  void CoreChanged() {
    if(Core() != set_core_ && !DropEdits("show another core")) core_->SetStringSelection(wxString::FromUTF8(set_core_));
    FillDays();
    LoadTab();
    if(Core() != set_core_) LoadSettings();
  }
  // The settings page holds text that is not in core.json (compared as JSON, so a change of layout alone is no edit)
  bool Dirty() {
    std::string text;
    std::vector<std::string> errs;
    if(edit_book_->GetSelection() == 1) text = raw_->GetValue().utf8_string();
    else if(!FormText(text, errs)) return true;
    J a = J::parse(text, nullptr, false), b = J::parse(opened_, nullptr, false);
    if(a.is_discarded() || b.is_discarded()) return text != opened_ && !(opened_.empty() && a == J::object());
    return a != b;
  }
  // true: nothing is lost, or the owner said so
  bool DropEdits(const std::string &todo) {
    if(!g_opt.snapshot.empty() || !Dirty()) return true;
    return Ask(this, "Edits not saved", wxString::FromUTF8("The settings of " + set_core_ + " have edits that are not saved. Drop them and " + todo + "?"),
               "Drop the edits");
  }

  void FillDays() {
    std::string c = Core();
    std::vector<std::string> days;
    if(!c.empty() && fs_hold(c)) days = {"hold"};
    else days = core_days(g_opt.data, c);
    if(days.empty()) days = {today_et(time(nullptr))};
    DayFill(day_, days, g_opt.day);
    g_opt.day.clear();
  }
  bool fs_hold(const std::string &c) {
    J raw;
    osa::read_json(core_file(g_opt.data, c), raw);
    std::string m = raw.is_object() ? raw.value("model", "") : "";
    return m == "tam_rules" || m == "fam_rules" || m == "hold_ai";
  }

  void Load() {
    Ts now = time(nullptr);
    mgr_ = read_manager(g_opt.data, now);
    std::vector<std::string> cores = list_cores(g_opt.data);
    std::string first = !g_opt.core.empty() ? g_opt.core : production_core(g_opt.data);
    g_opt.core.clear();
    ChoiceFill(core_, cores, first);
    FillDays();   // the picked day stays; the newest day moves on with the calendar
    bool warn = false;
    std::string m = manager_line(mgr_, warn);
    manager_->SetLabel(wxString::FromUTF8(m + "   data " + g_opt.data));
    manager_->SetForegroundColour(warn ? pal.warn : pal.text2);
    ShowHalt();
    std::vector<std::string> dflags = data_service_flags(g_opt.data);   // a paid fallback is shown here (docs/data_providers.md)
    std::string fl = mgr_.flags.empty() ? "" : "Health: " + join(mgr_.flags, "   |   ");
    if(!dflags.empty()) fl += (fl.empty() ? "" : "      ") + std::string("Data: ") + join(dflags, "   |   ");
    flags_->SetLabel(wxString::FromUTF8(fl));
    ReadyView rv = read_ready(g_opt.data, now);   // the readiness check's newest run (docs/readiness.md)
    ready_->SetLabel(wxString::FromUTF8(rv.line));
    ready_->SetForegroundColour(rv.verdict == "FAIL" || rv.blocks_prod ? pal.warn : pal.text2);
    LoadTab();
    loaded_ = true;
  }

  void LoadTab() {
    switch(book_->GetSelection()) {
      case 0: LoadCores(); break;
      case 1: LoadTrades(); break;
      case 2: LoadJournal(); break;
      case 3: SettingsHead(); break;
      case 4: LoadHold(); break;
      case 5: picks_->Set(read_picks(g_opt.data, time(nullptr))); break;
      case 6: LoadReport(); break;
      case 7: LoadSystem(); break;
      case 8: LoadMemory(); break;
      default: break;
    }
  }

  void LoadCores() {
    std::vector<CoreCard> cards;
    std::vector<std::vector<std::string>> held;
    std::string today = today_et(time(nullptr));
    for(const std::string &c : list_cores(g_opt.data)) {
      // today's day when the core has one, else its newest
      std::vector<std::string> days = core_days(g_opt.data, c);
      std::string d = !days.empty() && days.front() == today ? today : "";
      CoreCard card = read_core_card(g_opt.data, c, d, mgr_);
      for(const PositionRow &p : card.positions)
        held.push_back({c, p.symbol, p.state == "waiting" ? "waiting (hold plan)" : p.state == "short" ? "sold short" : p.state,
                        std::to_string(p.shares), num(p.avg, 4), p.stop > 0 ? num(p.stop, 4) : "", p.last > 0 ? num(p.last, 4) : "",
                        std::isnan(p.open_pnl) ? "" : signed_money(p.open_pnl), money(p.cost), p.last_at});
      for(const OrderRow &o : card.working)
        held.push_back({c, o.symbol, "working " + o.side + " " + o.type + " (" + o.purpose + ")", std::to_string(o.qty),
                        o.limit > 0 ? num(o.limit, 4) : "", o.stop > 0 ? num(o.stop, 4) : "", "", "", "", o.placed});
      cards.push_back(std::move(card));
    }
    cards_->SetCards(std::move(cards), Core());
    if(held.empty()) held.push_back({"", "", "no positions and no working orders", "", "", "", "", "", "", ""});
    ListFill(held_, held);
    std::vector<std::vector<std::string>> al;
    for(const AlertRow &a : read_alerts(g_opt.data, 200)) al.push_back({a.time, a.level, a.text});
    if(al.empty()) al.push_back({"", "", "no alerts"});
    ListFill(alerts_, al);
  }

  std::string Folder() {
    return Day() == "hold" ? g_opt.data + "/cores/" + Core() + "/hold" : day_folder(g_opt.data, Core(), Day());
  }

  void LoadTrades() {
    DayTrades t = read_day_trades(Folder(), Day() == "hold");
    std::vector<std::vector<std::string>> trips, fills;
    for(const TripRow &r : t.trips)
      trips.push_back({r.symbol, r.side, r.opened, r.open ? "(held)" : r.closed, std::to_string(r.shares), r.avg_buy > 0 ? num(r.avg_buy, 4) : "",
                       r.avg_sell > 0 ? num(r.avg_sell, 4) : "", r.open && r.pnl == 0 ? "" : signed_money(r.pnl), r.exit});
    for(auto it = t.fills.rbegin(); it != t.fills.rend(); ++it)
      fills.push_back({it->time, it->symbol, it->side, std::to_string(it->qty), num(it->price, 4), it->purpose, it->tag});
    ListFill(trips_, trips);
    ListFill(fills_, fills);
    std::size_t closed = 0;
    for(const TripRow &r : t.trips)
      if(!r.open) closed++;
    std::string note = Core() + " " + Day() + ": " + std::to_string(closed) + " round trips closed, " +
                       std::to_string(t.trips.size() - closed) + " open, realized " +
                       signed_money(t.realized) + " (" + std::to_string(t.wins) + " won, " + std::to_string(t.losses) + " lost), " +
                       std::to_string(t.fills.size()) + " fills" + (t.note.empty() ? "" : "   - " + t.note);
    trades_note_->SetLabel(wxString::FromUTF8(note));
  }

  void LoadJournal() {
    std::vector<JournalRow> all = read_core_journal(g_opt.data, Core(), Day());
    std::string f = ChoiceText(jfilter_);
    std::string sym = jsymbol_->GetValue().Upper().Trim().Trim(false).utf8_string();
    jrows_.clear();
    for(auto it = all.rbegin(); it != all.rend(); ++it) {   // newest first
      if(f == "refusals only" && it->kind != "refused") continue;
      if(f != "everything" && f != "refusals only" && it->source != f) continue;
      if(!sym.empty() && it->symbol != sym) continue;
      jrows_.push_back(*it);
    }
    std::vector<std::vector<std::string>> rows;
    for(const JournalRow &r : jrows_) rows.push_back({r.time, r.source, r.kind, r.symbol, r.text});
    ListFill(journal_, rows);
    jnote_->SetLabel(wxString::FromUTF8(all.empty() ? "no journal for " + Core() + " " + Day()
                                                    : std::to_string(jrows_.size()) + " of " + std::to_string(all.size()) + " records, newest first"));
  }

  // ---- settings ----
  void SettingsHead() {
    CoreCard c = read_core_card(g_opt.data, Core(), "", mgr_);
    set_head_->SetLabel(wxString::FromUTF8(core_file(g_opt.data, Core()) + "\nconfig: " + c.config_status +
                                           "\nA saved file is checked by the manager's own loader and applied on its next cycle; nothing is restarted."));
    set_head_->SetForegroundColour(c.config_bad ? pal.down : pal.text);
    set_head_->GetParent()->Layout();
  }

  void LoadSettings() {
    opened_.clear();
    set_core_ = Core();
    osa::read_text(core_file(g_opt.data, Core()), opened_);
    raw_->SetValue(wxString::FromUTF8(opened_));
    J j = J::parse(opened_, nullptr, false);
    BuildForm(j.is_object() ? j : J::object());
    base_ = j.is_object() ? j : J::object();
    SettingsHead();
    Result(opened_.empty() ? "No core.json for " + Core() : "Loaded " + core_file(g_opt.data, Core()), false);
  }

  void BuildForm(const J &j) {
    form_->DestroyChildren();
    fields_ = form_fields(j);
    controls_.clear();
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 4, 10);
    g->AddGrowableCol(1);
    for(const FormField &f : fields_) {
      g->Add(new wxStaticText(form_, wxID_ANY, wxString::FromUTF8(f.key)), 0, wxALIGN_CENTER_VERTICAL);
      wxWindow *w;
      if(f.kind == FormField::Bool) {
        wxCheckBox *cb = new wxCheckBox(form_, wxID_ANY, "");
        cb->SetValue(f.value == "true");
        w = cb;
      } else {
        w = new wxTextCtrl(form_, wxID_ANY, wxString::FromUTF8(f.value), wxDefaultPosition, wxSize(f.key == "description" ? 700 : 240, -1));
      }
      g->Add(w, 1, f.key == "description" ? wxEXPAND : 0);
      controls_.push_back(w);
    }
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    s->Add(g, 0, wxEXPAND | wxALL, 8);
    form_->SetSizer(s);
    form_->FitInside();
    form_->Layout();
    base_ = j;
  }

  bool FormText(std::string &text, std::vector<std::string> &errs) {
    for(std::size_t i = 0; i < fields_.size() && i < controls_.size(); i++) {
      if(fields_[i].kind == FormField::Bool) fields_[i].value = static_cast<wxCheckBox *>(controls_[i])->GetValue() ? "true" : "false";
      else fields_[i].value = static_cast<wxTextCtrl *>(controls_[i])->GetValue().utf8_string();
    }
    J out;
    if(!apply_form(base_, fields_, out, errs)) return false;
    text = out.dump(2);
    return true;
  }

  bool EditedText(std::string &text) {
    if(edit_book_->GetSelection() == 1) {
      text = raw_->GetValue().utf8_string();
      return true;
    }
    std::vector<std::string> errs;
    if(!FormText(text, errs)) {
      Result("Not written: the form has values that do not parse:\n" + join(errs, "\n"), true);
      return false;
    }
    return true;
  }

  void Result(const std::string &s, bool bad) {
    result_->SetForegroundColour(bad ? pal.down : pal.text);
    result_->SetValue(wxString::FromUTF8(s));
  }

  void Check() {
    std::string text;
    if(!EditedText(text)) return;
    CheckResult r = check_core_text(set_core_, text);
    if(r.ok) Result("The loader accepts it (model " + std::string(osa::model_name(r.cfg.model)) + ", " +
                    (r.cfg.enabled ? "enabled" : "disabled") + "). Nothing written yet: Save writes it.", false);
    else Result("The loader refuses it (it would not be applied; the core would keep its last good config):\n" + join(r.errors, "\n"), true);
  }

  void Save() {
    std::string text;
    if(!EditedText(text)) return;
    CheckResult r = check_core_text(set_core_, text);
    if(!r.ok) {
      Result("Not written. The loader refuses it:\n" + join(r.errors, "\n"), true);
      return;
    }
    if(g_opt.snapshot.empty() &&
       !Ask(this, "Save core.json", wxString::FromUTF8("Write " + core_file(g_opt.data, set_core_) +
                                                      "?\n\nThe manager applies it on its next cycle (virtual trading; nothing is restarted)."),
            "Save"))
      return;
    SaveResult s = save_core_text(g_opt.data, set_core_, text, opened_);
    if(!s.ok) {
      Result("Not written:\n" + join(s.errors, "\n"), true);
      return;
    }
    LoadSettings();
    Result("Written " + s.path + ". The manager applies it on its next cycle.", false);
  }

  void SetEnabled(bool on) {
    if(!DropEdits(on ? "enable the core" : "disable the core")) return;
    if(g_opt.snapshot.empty() &&
       !Ask(this, on ? "Enable core" : "Disable core",
            wxString::FromUTF8("Set enabled = " + std::string(on ? "true" : "false") + " in " + set_core_ + "'s core.json?\n\n" +
                               (on ? "The core trades again from the manager's next cycle."
                                   : "From the next cycle: no new entries, working entries cancelled; shares held keep their exits.")),
            on ? "Enable" : "Disable"))
      return;
    SaveResult s = set_core_enabled(g_opt.data, set_core_, on);
    LoadSettings();
    if(s.ok) Result(std::string(on ? "Enabled" : "Disabled") + ": written " + s.path + "; applies on the manager's next cycle.", false);
    else Result("Not written:\n" + join(s.errors, "\n"), true);
    LoadCores();
  }

  wxChoice *core_, *day_, *jfilter_, *hcore_, *pexpires_, *rday_, *aday_, *mcore_;
  wxStaticText *hhead_, *hfallback_, *averify_;
  wxTextCtrl *jsymbol_, *pticker_, *preason_, *psize_;
  TablePage *hpos_, *horders_, *hplans_, *hclosed_, *picks_, *report_, *sready_, *sservices_, *salerts_, *saudit_, *memory_;
  bool verified_ = false;
  wxButton *halt_btn_;
  wxStaticText *halt_, *manager_, *flags_, *ready_, *trades_note_, *jnote_, *set_head_;
  wxNotebook *book_, *edit_book_;
  CardsPanel *cards_;
  wxListCtrl *held_, *alerts_, *trips_, *fills_, *journal_;
  wxTextCtrl *jdetail_, *raw_, *result_;
  wxScrolledWindow *form_;
  std::vector<FormField> fields_;
  std::vector<wxWindow *> controls_;
  std::vector<JournalRow> jrows_;
  J base_ = J::object();
  std::string opened_, set_core_;   // core.json as read for the settings page, and whose it is
  ManagerView mgr_;
  bool loaded_ = false;
};

}  // namespace

class CockpitApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    SetAppName("osa_cockpit");
    pal.Load();
    CockpitFrame *f = new CockpitFrame();
    f->Show();
    if(!g_opt.snapshot.empty()) ArmSnapshot(f, g_opt.snapshot, g_opt.snapshot_delay_ms, [f] { return f->HasData(); });
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(CockpitApp);

int main(int argc, char **argv) {
  int code = 0;
  if(!g_opt.Parse(argc, argv, "osa_cockpit",
                  "OSA Cockpit: every core's cards, trades, journal, settings, hold books, picks, report, system and AI memory "
                  "(virtual only)", code))
    return code;
  int one = 1;
  return wxEntry(one, argv);
}
