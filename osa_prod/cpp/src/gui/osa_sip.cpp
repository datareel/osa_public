// SPDX-License-Identifier: GPL-3.0-or-later
// osa_sip: the osa_prod SIP window (the old OSA's osa_sip + osa_validation + osa_picks_app + osa_confidence in one window).
// Read only.
//   Plan rows    the SIP plan rows a osa_prod core saw that day (its inputs.jsonl "rows", in the order seen) with the
//                model's last decision about each ticker, whether it was entered and the day's P&L in it
//   SIP lists    the old OSA's SIP report CSVs that osa_prod consumes (sip_daytrade_top10*.csv of the core's osa_core:
//                the production root, or <osa data>/cores/<osa_core>/), the selected pick's every column (the
//                picks view: technical checks, refusal, toxicity, warnings)
//   Validation   the old OSA's sip_validation_<day>.csv (the picks replayed on their bars) and _trader.csv
//   Confidence   the SIP confidence model (`osa_services sip confidence`, sip_confidence/2 under osa_prod's output root): the
//                0-100 level, each pick's confidence with its bucket and sample, the calibration by score band, the
//                buckets and the plans; a note while there is no file yet
// the old OSA's files are read from --osa-data ($OSA_DATA), never written; nothing is fetched (no refresh
// buttons, no cone view, no trade menu). Re-read every 5 seconds.
//
//   osa_sip [--data=DIR] [--osa-data=DIR] [--core=NAME] [--day=YYYY-MM-DD] [--snapshot=FILE.png]
#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>

#include <ctime>
#include <filesystem>

#include "calendar.h"
#include "gui_common.h"
#include "gui_model.h"
#include "gui_model_pages.h"
#include "view_common.h"

using namespace osagui;

namespace {

WindowOptions g_opt;

const char *LIST_FILES[][2] = {{"current (sip_daytrade_top10.csv)", "sip_daytrade_top10.csv"},
                               {"pre-market", "sip_daytrade_top10_pre.csv"},
                               {"regular", "sip_daytrade_top10_regular.csv"},
                               {"after hours", "sip_daytrade_top10_post.csv"},
                               {"overnight", "sip_daytrade_top10_night.csv"}};
// no Entry_Style / Add_Price (owner 12/15: no scaling in; a plan is one entry at Buy_Start, one stop, targets)
const std::vector<std::string> LIST_COLS = {"DT_Rank", "Session_Day", "Ticker", "Day_Trade_Score", "Confidence", "Buy_Start", "Stop_Exit", "Sell_Target_1", "Sell_Target_2", "Reward_Risk",
                                            "Direction", "Entry_State", "Tech_Pass", "Toxicity", "Warnings"};
const std::vector<std::string> VAL_COLS = {"DT_Rank", "Ticker", "Day_Trade_Score", "Collapse_Risk", "Outcome", "Net_Pct",
                                           "Shares_Filled", "Average_Entry", "Exit_Reason", "Targets_Hit", "Max_Up_Pct",
                                           "Max_Down_Pct", "Trader_Result", "Trader_Net"};

std::string stamp(long long t) {
  if(t <= 0) return "";
  return osa::cal::et_iso(t) + " ET";
}

// A list showing a CSV table: the wanted columns that are there, else every column
void ShowTable(wxListCtrl *l, const CsvTable &t, const std::vector<std::string> &want) {
  std::vector<std::string> cols;
  for(const std::string &c : want)
    if(t.col(c) >= 0) cols.push_back(c);
  if(cols.empty())
    for(const std::string &c : t.header)
      if(!hidden_plan_column(c)) cols.push_back(c);
  l->ClearAll();
  std::vector<std::pair<std::string, int>> spec;
  for(const std::string &c : cols)
    spec.push_back({"<" + c, c == "Warnings" || c == "Exit_Reason" || c == "Trader_Result" ? 260
                                                                                          : std::min(170, std::max(70, 9 * (int)c.size() + 16))});
  if(spec.empty()) spec.push_back({"<" + std::string("(no data)"), 400});
  ListColumns(l, spec);
  std::vector<std::vector<std::string>> rows;
  for(std::size_t r = 0; r < t.rows.size(); r++) {
    std::vector<std::string> row;
    for(const std::string &c : cols) row.push_back(shown_plan_value(c, t.get(r, c)));
    rows.push_back(row);
  }
  if(rows.empty()) rows.push_back({t.note.empty() ? "no rows" : t.note});
  ListFill(l, rows);
}

class SipFrame : public wxFrame {
public:
  SipFrame() : wxFrame(nullptr, wxID_ANY, "OSA SIP (read only)") {
    SetOsaIcons(this);
    AddOsaHelpMenu(this);
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *rs = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    wxStaticText *banner = new wxStaticText(root, wxID_ANY, "READ ONLY");
    banner->SetFont(UiFont(10, true));
    banner->SetForegroundColour(pal.accent);
    bar->Add(banner, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 14);
    bar->Add(new wxStaticText(root, wxID_ANY, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    core_ = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(180, -1));
    bar->Add(core_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    bar->Add(new wxStaticText(root, wxID_ANY, "Day"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    day_ = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(160, -1));
    bar->Add(day_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    info_ = new wxStaticText(root, wxID_ANY, "");
    info_->SetForegroundColour(pal.text2);
    bar->Add(info_, 1, wxALIGN_CENTER_VERTICAL);
    rs->Add(bar, 0, wxEXPAND | wxALL, 6);
    book_ = new wxNotebook(root, wxID_ANY);

    // plan rows
    wxPanel *pp = new wxPanel(book_);
    wxBoxSizer *ps = new wxBoxSizer(wxVERTICAL);
    plan_note_ = new wxStaticText(pp, wxID_ANY, "");
    ps->Add(plan_note_, 0, wxALL, 6);
    plan_ = new wxListCtrl(pp, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    ListColumns(plan_, {{"Seen (ET)", 90}, {"<Ticker", 70}, {"Buy", 90}, {"Stop", 90}, {"T1", 90}, {"T2", 90}, {"R/R", 60},
                        {"Score", 65}, {"<Direction", 80}, {"<Outcome", 90}, {"Entered", 75}, {"P&L", 85},
                        {"<Why", 420}});
    ps->Add(plan_, 1, wxEXPAND);
    pp->SetSizer(ps);
    book_->AddPage(pp, "Plan rows");

    // the old OSA's SIP lists
    wxPanel *lp = new wxPanel(book_);
    wxBoxSizer *ls = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *lb = new wxBoxSizer(wxHORIZONTAL);
    lb->Add(new wxStaticText(lp, wxID_ANY, "List"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    which_ = new wxChoice(lp, wxID_ANY);
    for(auto &f : LIST_FILES) which_->Append(f[0]);
    which_->SetSelection(0);
    lb->Add(which_, 0, wxRIGHT, 10);
    list_note_ = new wxStaticText(lp, wxID_ANY, "");
    lb->Add(list_note_, 1, wxALIGN_CENTER_VERTICAL);
    ls->Add(lb, 0, wxEXPAND | wxALL, 6);
    wxSplitterWindow *lsplit = new wxSplitterWindow(lp, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    list_ = new wxListCtrl(lsplit, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    pick_ = new wxTextCtrl(lsplit, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
    lsplit->SplitVertically(list_, pick_, -420);
    lsplit->SetSashGravity(1.0);
    ls->Add(lsplit, 1, wxEXPAND);
    lp->SetSizer(ls);
    book_->AddPage(lp, "SIP lists");
    which_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { last_list_.clear(); LoadLists(); });
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) { ShowPick(e.GetIndex()); });

    // validation
    wxPanel *vp = new wxPanel(book_);
    wxBoxSizer *vs = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *vb = new wxBoxSizer(wxHORIZONTAL);
    vb->Add(new wxStaticText(vp, wxID_ANY, "Validation day"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    vday_ = new wxChoice(vp, wxID_ANY, wxDefaultPosition, wxSize(130, -1));
    vb->Add(vday_, 0, wxRIGHT, 10);
    val_note_ = new wxStaticText(vp, wxID_ANY, "");
    vb->Add(val_note_, 1, wxALIGN_CENTER_VERTICAL);
    vs->Add(vb, 0, wxEXPAND | wxALL, 6);
    wxSplitterWindow *vsplit = new wxSplitterWindow(vp, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    val_ = new wxListCtrl(vsplit, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    vtrader_ = new wxListCtrl(vsplit, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
    vsplit->SplitHorizontally(val_, vtrader_, -220);
    vsplit->SetSashGravity(0.7);
    vs->Add(vsplit, 1, wxEXPAND);
    vp->SetSizer(vs);
    book_->AddPage(vp, "Validation");
    vday_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { last_val_.clear(); LoadValidation(); });

    // confidence
    wxPanel *cp = new wxPanel(book_);
    wxBoxSizer *cs = new wxBoxSizer(wxVERTICAL);
    conf_head_ = new wxStaticText(cp, wxID_ANY, "");
    conf_head_->SetFont(UiFont(10, true));
    cs->Add(conf_head_, 0, wxEXPAND | wxALL, 6);
    wxNotebook *cb = new wxNotebook(cp, wxID_ANY);
    conf_picks_ = new TablePage(cb);
    conf_calib_ = new TablePage(cb);
    conf_buckets_ = new TablePage(cb);
    conf_groups_ = new TablePage(cb);
    conf_sessions_ = new TablePage(cb);
    conf_plans_ = new wxTextCtrl(cb, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
    cb->AddPage(conf_picks_, "Picks");
    cb->AddPage(conf_calib_, "Calibration");
    cb->AddPage(conf_buckets_, "Buckets");
    cb->AddPage(conf_groups_, "Results by group");
    cb->AddPage(conf_sessions_, "Session scores");
    cb->AddPage(conf_plans_, "Plans");
    cs->Add(cb, 1, wxEXPAND | wxALL, 4);
    cp->SetSizer(cs);
    book_->AddPage(cp, "Confidence");

    rs->Add(book_, 1, wxEXPAND | wxALL, 4);
    root->SetSizer(rs);
    core_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { FillDays(); last_list_.clear(); last_val_.clear(); Load(); });
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Load(); });
    book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) { if(e.GetEventObject() == book_) Load(); e.Skip(); });
    PollEvery(this, 5000, [this] { Load(); });
    OpenSize(this, wxSize(1400, 820));
    std::string first = !g_opt.core.empty() ? g_opt.core : production_core(g_opt.data);
    ChoiceFill(core_, SipCores(), first);
    FillDays();
    if(g_opt.tab > 0 && g_opt.tab < (int)book_->GetPageCount()) book_->SetSelection(g_opt.tab);
    Load();
  }
  bool HasData() const { return loaded_; }

private:
  std::vector<std::string> SipCores() {
    std::vector<std::string> out;
    for(const std::string &c : list_cores(g_opt.data)) {
      J raw;
      osa::read_json(core_file(g_opt.data, c), raw);
      std::string m = raw.is_object() ? raw.value("model", "") : "";
      if(m != "tam_rules" && m != "fam_rules" && m != "hold_ai") out.push_back(c);   // the hold cores trade plan books, not SIP rows
    }
    return out;
  }
  std::string Core() { return ChoiceText(core_); }
  std::string Day() { return ChoiceText(day_); }
  std::string OsaCore() {
    J raw;
    osa::read_json(core_file(g_opt.data, Core()), raw);
    return raw.is_object() ? raw.value("osa_core", "") : "";
  }
  void FillDays() {
    std::vector<std::string> days = core_days(g_opt.data, Core());
    if(days.empty()) days = {today_et(time(nullptr))};
    DayFill(day_, days, g_opt.day);
    g_opt.day.clear();
  }

  void Load() {
    ChoiceFill(core_, SipCores());
    FillDays();   // a new day shows while the window stays open
    std::string oc = OsaCore();
    info_->SetLabel(wxString::FromUTF8("osa_core " + (oc.empty() ? std::string("(production root)") : oc) + "   osa data " +
                                       g_opt.osa_data + " (read only)"));
    switch(book_->GetSelection()) {
      case 0: LoadPlan(); break;
      case 1: LoadLists(); break;
      case 2: LoadValidation(); break;
      case 3: LoadConfidence(); break;
      default: break;
    }
    loaded_ = true;
  }

  void LoadConfidence() {
    ConfidenceView c = read_confidence(g_opt.data);
    conf_head_->SetLabel(wxString::FromUTF8(c.head));
    conf_head_->SetForegroundColour(c.have ? pal.text : pal.warn);
    conf_head_->GetParent()->Layout();
    conf_picks_->Set(c.picks);
    conf_calib_->Set(c.calibration);
    conf_buckets_->Set(c.buckets);
    conf_groups_->Set(c.groups);
    conf_sessions_->Set(c.sessions);
    wxString plans = wxString::FromUTF8(c.plans.empty() ? "no plans yet" : c.plans);
    if(conf_plans_->GetValue() != plans) conf_plans_->SetValue(plans);
  }

  void LoadPlan() {
    std::vector<PlanSeen> rows = read_plan_rows(g_opt.data, Core(), Day());
    std::vector<std::vector<std::string>> out;
    int entered = 0;
    for(const PlanSeen &p : rows) {
      if(p.entered) entered++;
      out.push_back({p.time, p.ticker, num(p.buy, 4), num(p.stop, 4), num(p.t1, 4), num(p.t2, 4),
                     num(p.rr, 2), num(p.score, 1), p.direction, p.outcome, p.entered ? "yes" : "",
                     p.pnl != 0 ? money(p.pnl) : "", p.why});
    }
    ListFill(plan_, out);
    plan_note_->SetLabel(wxString::FromUTF8(rows.empty() ? "No plan rows for " + Core() + " on " + Day() + " (inputs.jsonl)"
                                                         : std::to_string(rows.size()) + " plan rows seen by " + Core() + " on " +
                                                               Day() + ", " + std::to_string(entered) + " entered"));
  }

  void LoadLists() {
    int w = which_->GetSelection();
    std::string path = sip_reports_dir(g_opt.osa_data, OsaCore()) + "/" + LIST_FILES[w < 0 ? 0 : w][1];
    CsvTable t = read_csv_table(path);
    std::error_code ec;
    auto cm = std::filesystem::last_write_time(confidence_path(g_opt.data), ec);
    std::string key = path + "|" + std::to_string(t.mtime) + "|" + std::to_string(t.rows.size()) + "|" +
                      (ec ? std::string("-") : std::to_string(cm.time_since_epoch().count()));
    add_confidence_column(t, g_opt.data);   // the per-pick confidence of sip_confidence.json, by ticker
    if(key == last_list_) return;   // unchanged: keep the selection and scroll
    last_list_ = key;
    list_table_ = t;
    ShowTable(list_, t, LIST_COLS);
    pick_->SetValue("Select a pick to see all of its columns");
    list_note_->SetLabel(wxString::FromUTF8(path + (t.mtime ? "   written " + stamp(t.mtime) : "   - " + t.note)));
  }

  void ShowPick(long i) {
    if(i < 0 || i >= (long)list_table_.rows.size()) return;
    std::string s;
    for(std::size_t c = 0; c < list_table_.header.size(); c++) {
      std::string v = c < list_table_.rows[i].size() ? list_table_.rows[i][c] : "";
      v = shown_plan_value(list_table_.header[c], v);   // no scale-in columns or add zone text
      if(!v.empty()) s += list_table_.header[c] + ": " + v + "\n";
    }
    pick_->SetValue(wxString::FromUTF8(s));
  }

  void LoadValidation() {
    std::string dir = sip_validation_dir(g_opt.osa_data, OsaCore());
    std::vector<std::string> days = validation_days(dir);
    ChoiceFill(vday_, days, Day());
    std::string d = ChoiceText(vday_);
    CsvTable picks = read_csv_table(dir + "/sip_validation_" + d + ".csv");
    CsvTable trader = read_csv_table(dir + "/sip_validation_" + d + "_trader.csv");
    std::string key = dir + d + std::to_string(picks.mtime) + std::to_string(trader.mtime);
    if(key == last_val_) return;
    last_val_ = key;
    if(days.empty()) {
      picks.rows.clear();
      picks.note = "no validation files in " + dir;
    }
    ShowTable(val_, picks, VAL_COLS);
    ShowTable(vtrader_, trader, {});
    int wins = 0;
    for(std::size_t r = 0; r < picks.rows.size(); r++)
      if(picks.get(r, "Outcome") == "Win") wins++;
    val_note_->SetLabel(wxString::FromUTF8(days.empty() ? "no validation files in " + dir
                                                        : std::to_string(picks.rows.size()) + " picks, " + std::to_string(wins) +
                                                              " won; the old OSA's trader: " + std::to_string(trader.rows.size()) +
                                                              " round trips (" + dir + ")"));
  }

  wxChoice *core_, *day_, *which_, *vday_;
  wxStaticText *info_, *plan_note_, *list_note_, *val_note_, *conf_head_;
  TablePage *conf_picks_, *conf_calib_, *conf_buckets_, *conf_groups_, *conf_sessions_;
  wxTextCtrl *conf_plans_;
  wxNotebook *book_;
  wxListCtrl *plan_, *list_, *val_, *vtrader_;
  wxTextCtrl *pick_;
  CsvTable list_table_;
  std::string last_list_, last_val_;
  bool loaded_ = false;
};

}  // namespace

class SipApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    SetAppName("osa_sip");
    pal.Load();
    SipFrame *f = new SipFrame();
    f->Show();
    if(!g_opt.snapshot.empty()) ArmSnapshot(f, g_opt.snapshot, g_opt.snapshot_delay_ms, [f] { return f->HasData(); });
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(SipApp);

int main(int argc, char **argv) {
  int code = 0;
  if(!g_opt.Parse(argc, argv, "osa_sip",
                  "OSA SIP: the plan rows each core trades, the old OSA's SIP lists and validation, the confidence (read only)",
                  code))
    return code;
  int one = 1;
  return wxEntry(one, argv);
}
