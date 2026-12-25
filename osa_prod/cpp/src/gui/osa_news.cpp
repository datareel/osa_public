// SPDX-License-Identifier: GPL-3.0-or-later
// osa_news: the osa_prod news window (the old OSA's osa_news: one items view, no news database tabs, no trade buttons).
//   Items    every item of a day, newest first, coloured by its rating (explode, up_lot, up_little green; down_little,
//            down_lot, dumped red); hot list items in bold with their check's verdict. Filters: rating, source (news
//            API), session (pre-market, day, after hours, overnight), ticker, hot only. The selected item in full
//            below: title, time, symbols, publisher, sources, rating and its rule, summary, link, and a hot item's
//            check. Double-click (or Enter) opens the manual trade window (osa_manual_trade) with the item's ticker
//            (an item about several tickers asks which) for the core picked here; that window has its own checks
//            and confirmation, and this one never writes anything.
//   Sources  the news service: news/status.json, every source's status file, the news chain's service status
// The day's file is osa_prod's news store (news/items/<day>.jsonl) or, until the takeover, the old OSA's
// (db/news/store/<day>/news.jsonl), read only and only what was appended since the last read (every 2 seconds);
// the hot list is the old OSA's news/hot/hot_list.json. It talks to no broker and no data service and fetches nothing.
//
//   osa_news [--data=DIR] [--osa-data=DIR] [--core=NAME] [--day=YYYY-MM-DD] [--symbol=SYM] [--tab=N] [--snapshot=FILE.png]
#include <wx/wx.h>
#include <wx/choicdlg.h>
#include <wx/listctrl.h>
#include <wx/notebook.h>
#include <wx/splitter.h>
#include <wx/stdpaths.h>

#include <ctime>
#include <set>

#include "gui_common.h"
#include "gui_model.h"
#include "gui_model_pages.h"
#include "launcher_config.h"
#include "view_common.h"

using namespace osagui;

namespace {

WindowOptions g_opt;

const char *kRatings[] = {"explode", "up_lot", "up_little", "down_little", "down_lot", "dumped"};

// The items list: virtual (a day has thousands of items). It keeps its own copy of the rows: the tail's vector moves
// when items arrive, so a kept pointer into it would be read after it was freed
class ItemsList : public wxListCtrl {
public:
  explicit ItemsList(wxWindow *parent)
      : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_VIRTUAL | wxLC_SINGLE_SEL) {
    ListColumns(this, {{"<Time (ET)", 150}, {"<Symbols", 110}, {"<Rating", 90}, {"<Hot", 90}, {"<Source", 110}, {"<Title", 820}});
    hot_font_ = GetFont().Bold();
  }
  void SetRows(const std::vector<const NewsRow *> &rows) {
    std::string keep = SelectedId();
    rows_.clear();
    rows_.reserve(rows.size());
    for(const NewsRow *r : rows) rows_.push_back(*r);
    SetItemCount(static_cast<long>(rows_.size()));
    long sel = -1;
    for(std::size_t i = 0; i < rows_.size() && !keep.empty(); i++)
      if(rows_[i].id == keep) sel = static_cast<long>(i);
    for(long i = ListSelected(this); i >= 0; i = GetNextItem(i, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED))
      SetItemState(i, 0, wxLIST_STATE_SELECTED);
    if(sel >= 0) SetItemState(sel, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
    Refresh();
  }
  const NewsRow *Row(long i) const { return i >= 0 && i < (long)rows_.size() ? &rows_[i] : nullptr; }
  std::string SelectedId() const {
    const NewsRow *r = Row(ListSelected(const_cast<ItemsList *>(this)));
    return r ? r->id : "";
  }

private:
  wxString OnGetItemText(long item, long col) const override {
    const NewsRow *r = Row(item);
    if(!r) return "";
    switch(col) {
      case 0: return wxString::FromUTF8(r->time);
      case 1: return wxString::FromUTF8(join(r->symbols, " "));
      case 2: return wxString::FromUTF8(r->rating);
      case 3: return wxString::FromUTF8(r->hot ? (r->hot_verdict.empty() ? "hot" : r->hot_verdict) : "");
      case 4: return wxString::FromUTF8(join(r->apis.empty() ? std::vector<std::string>{r->api} : r->apis, " "));
      default: return wxString::FromUTF8(r->title);
    }
  }
  wxItemAttr *OnGetItemAttr(long item) const override {
    const NewsRow *r = Row(item);
    if(!r) return nullptr;
    wxColour c = r->rating.rfind("up", 0) == 0 || r->rating == "explode" ? pal.up
                 : r->rating.rfind("down", 0) == 0 || r->rating == "dumped" ? pal.down
                                                                            : pal.text;
    attr_.SetTextColour(c);
    attr_.SetFont(r->hot ? hot_font_ : GetFont());
    return &attr_;
  }
  std::vector<NewsRow> rows_;
  mutable wxItemAttr attr_;
  wxFont hot_font_;
};

class NewsFrame : public wxFrame {
public:
  NewsFrame() : wxFrame(nullptr, wxID_ANY, "OSA News (read only)") {
    SetOsaIcons(this);
    AddOsaHelpMenu(this);
    SetBackgroundColour(pal.bg);
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *rs = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    auto label = [&](const char *t) { bar->Add(new wxStaticText(root, wxID_ANY, t), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4); };
    auto choice = [&](const char *t, int w) {
      label(t);
      wxChoice *c = new wxChoice(root, wxID_ANY, wxDefaultPosition, wxSize(w, -1));
      bar->Add(c, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
      c->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Filter(); });
      return c;
    };
    day_ = choice("Day", 130);
    day_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { Reload(); });
    rating_ = choice("Rating", 120);
    rating_->Append("any");
    for(const char *r : kRatings) rating_->Append(r);
    rating_->SetSelection(0);
    api_ = choice("Source", 120);
    session_ = choice("Session", 110);
    for(const char *s : {"any", "pre", "day", "after", "overnight"}) session_->Append(s);
    session_->SetSelection(0);
    label("Ticker");
    ticker_ = new wxTextCtrl(root, wxID_ANY, wxString::FromUTF8(g_opt.symbol), wxDefaultPosition, wxSize(80, -1));
    ticker_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { Filter(); });
    bar->Add(ticker_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
    hot_ = new wxCheckBox(root, wxID_ANY, "Hot only");
    hot_->Bind(wxEVT_CHECKBOX, [this](wxCommandEvent &) { Filter(); });
    bar->Add(hot_, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 14);
    core_ = choice("Trade core", 150);
    rs->Add(bar, 0, wxEXPAND | wxALL, 6);
    status_ = new wxStaticText(root, wxID_ANY, "");
    status_->SetForegroundColour(pal.text2);
    rs->Add(status_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);

    book_ = new wxNotebook(root, wxID_ANY);
    wxSplitterWindow *split = new wxSplitterWindow(book_, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
    list_ = new ItemsList(split);
    detail_ = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY | wxTE_AUTO_URL);
    split->SplitHorizontally(list_, detail_, -230);
    split->SetSashGravity(1.0);
    book_->AddPage(split, "Items");
    sources_ = new TablePage(book_);
    book_->AddPage(sources_, "Sources");
    rs->Add(book_, 1, wxEXPAND | wxALL, 4);
    root->SetSizer(rs);

    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) {
      const NewsRow *r = list_->Row(e.GetIndex());
      detail_->SetValue(r ? wxString::FromUTF8(news_detail(*r)) : wxString());
    });
    list_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &e) { Trade(list_->Row(e.GetIndex())); });
    book_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) {
      if(book_->GetSelection() == 1) sources_->Set(read_news_sources(g_opt.data, time(nullptr)));
      e.Skip();
    });
    PollEvery(this, 2000, [this] { Poll(); });
    if(g_opt.tab > 0 && g_opt.tab < (int)book_->GetPageCount()) book_->SetSelection(g_opt.tab);
    OpenSize(this, wxSize(1500, 900));
    ChoiceFill(core_, list_cores(g_opt.data), !g_opt.core.empty() ? g_opt.core : production_core(g_opt.data));
    Reload();
  }
  bool HasData() const { return loaded_; }

private:
  void Reload() {
    std::vector<std::string> days = news_days(g_opt.data, g_opt.osa_data);
    std::string today = today_et(time(nullptr));
    if(days.empty() || days.front() != today) days.insert(days.begin(), today);
    DayFill(day_, days, g_opt.day.empty() ? today : g_opt.day);
    g_opt.day.clear();
    tail_.open(g_opt.data, g_opt.osa_data, ChoiceText(day_));
    tail_.refresh();
    tail_.refresh_hot(g_opt.osa_data);
    Filter();
    loaded_ = true;
  }
  void Poll() {
    if(day_->GetSelection() == 0 && ChoiceText(day_) < today_et(time(nullptr))) {   // left open overnight: today's items
      Reload();
      return;
    }
    bool changed = tail_.refresh();
    changed = tail_.refresh_hot(g_opt.osa_data) || changed;
    if(tail_.path().empty()) {   // the day's file may start later
      tail_.open(g_opt.data, g_opt.osa_data, ChoiceText(day_));
      changed = tail_.refresh() || changed;
    }
    if(changed) Filter();
    if(book_->GetSelection() == 1) sources_->Set(read_news_sources(g_opt.data, time(nullptr)));
    ChoiceFill(core_, list_cores(g_opt.data));
  }
  void Filter() {
    std::set<std::string> apis;
    for(const NewsRow &r : tail_.items()) {
      apis.insert(r.api);
      for(const std::string &a : r.apis) apis.insert(a);
    }
    std::vector<std::string> al{"any"};
    for(const std::string &a : apis)
      if(!a.empty()) al.push_back(a);
    ChoiceFill(api_, al, "any");
    NewsFilter f;
    auto any = [](const std::string &s) { return s == "any" ? std::string() : s; };
    f.rating = any(ChoiceText(rating_));
    f.api = any(ChoiceText(api_));
    f.session = any(ChoiceText(session_));
    f.ticker = ticker_->GetValue().Upper().Trim().Trim(false).utf8_string();
    f.hot_only = hot_->GetValue();
    std::vector<const NewsRow *> rows = filter_news(tail_.items(), f);
    int hot = 0;
    for(const NewsRow &r : tail_.items()) hot += r.hot;
    std::string st = tail_.path().empty()
                         ? "no news file for " + ChoiceText(day_) + " (osa_prod news/items or the old OSA's news store)"
                         : std::to_string(rows.size()) + " of " + std::to_string(tail_.items().size()) + " items, " + std::to_string(hot) +
                               " hot   " + tail_.source() + ": " + tail_.path() +
                               (tail_.bad_lines() ? "   " + std::to_string(tail_.bad_lines()) + " lines not items" : "");
    InfoTable src = read_news_sources(g_opt.data, time(nullptr));
    status_->SetLabel(wxString::FromUTF8(st + "\n" + src.note));
    status_->SetForegroundColour(src.warn ? pal.warn : pal.text2);
    status_->GetParent()->Layout();
    list_->SetRows(rows);
  }
  // The manual trade window for the item's ticker (the window's own checks and confirmation decide anything)
  void Trade(const NewsRow *r) {
    if(!r || r->symbols.empty()) return;
    std::string sym = r->symbols.front();
    if(r->symbols.size() > 1) {
      wxArrayString a;
      for(const std::string &s : r->symbols) a.Add(wxString::FromUTF8(s));
      int i = wxGetSingleChoiceIndex("Which ticker?", "Manual trade", a, 0, this);
      if(i < 0) return;
      sym = r->symbols[i];
    }
    std::string dir = wxPathOnly(wxStandardPaths::Get().GetExecutablePath()).utf8_string();
    auto q = [](const std::string &s) { return "'" + s + "'"; };
    osalaunch::App app;
    app.name = "osa_manual_trade";
    app.command = q(dir + "/osa_manual_trade") + " " + q("--data=" + g_opt.data) + " " + q("--osa-data=" + g_opt.osa_data) + " " +
                  q("--core=" + ChoiceText(core_)) + " " + q("--symbol=" + sym);
    std::string err;
    if(osalaunch::Launch(app, err) < 0)
      Tell(this, "Manual trade", wxString::FromUTF8("Cannot open the manual trade window: " + err), MsgKind::error);
  }

  wxChoice *day_, *rating_, *api_, *session_, *core_;
  wxTextCtrl *ticker_, *detail_;
  wxCheckBox *hot_;
  wxStaticText *status_;
  wxNotebook *book_;
  ItemsList *list_;
  TablePage *sources_;
  NewsTail tail_;
  bool loaded_ = false;
};

}  // namespace

class NewsApp : public wxApp {
public:
  bool OnInit() override {
    wxInitAllImageHandlers();
    SetAppName("osa_news");
    pal.Load();
    NewsFrame *f = new NewsFrame();
    f->Show();
    if(!g_opt.snapshot.empty()) ArmSnapshot(f, g_opt.snapshot, g_opt.snapshot_delay_ms, [f] { return f->HasData(); });
    return true;
  }
};

wxIMPLEMENT_APP_NO_MAIN(NewsApp);

int main(int argc, char **argv) {
  int code = 0;
  if(!g_opt.Parse(argc, argv, "osa_news",
                  "OSA News: a day's news items, the hot list and the news sources (read only; double-click opens the "
                  "manual trade window)",
                  code))
    return code;
  int one = 1;
  return wxEntry(one, argv);
}
