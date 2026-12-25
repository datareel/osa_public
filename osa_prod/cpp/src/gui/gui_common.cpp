// SPDX-License-Identifier: GPL-3.0-or-later
// gui_common.cpp: see gui_common.h (ArmSnapshot and the list helpers adapted from ooa_prod's cpp/src/gui/gui_common.cpp)
#include "gui_common.h"

#include <dlfcn.h>

#include <cstdio>
#include <cstdlib>
#include <iostream>

#include "gui_model.h"
#include "gui_model_pages.h"
#include "view_common.h"

namespace osagui {

bool WindowOptions::Parse(int argc, char **argv, const char *program, const char *description, int &exit_code) {
  data = default_data_dir();
  osa_data = default_osa_data_dir();
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    std::size_t eq = a.find('=');
    if(eq != std::string::npos) {
      v = a.substr(eq + 1);
      a.erase(eq);
    }
    if(a == "--data") data = v;
    else if(a == "--osa-data") osa_data = v;
    else if(a == "--core") core = v;
    else if(a == "--day") day = v;
    else if(a == "--snapshot") snapshot = v;
    else if(a == "--symbol") symbol = v;
    else if(a == "--tab") tab = std::atoi(v.c_str());
    else if(a == "--snapshot-delay") snapshot_delay_ms = std::atoi(v.c_str());
    else if(a == "--help" || a == "-?" || a == "--version") {
      std::cout << description << "\nUsage: " << program
                << " [--data=DIR] [--osa-data=DIR] [--core=NAME] [--day=YYYY-MM-DD] [--tab=N] [--symbol=SYM]\n"
                   "       [--snapshot=FILE.png]\n"
                   "  --data=DIR        the osa_prod data dir (default $OSA_PROD_DATA, else osa_prod_data in the home folder)\n"
                   "  --osa-data=DIR    the old OSA's data, read only (default $OSA_DATA, else osa_data in the home folder)\n"
                   "  --core=NAME       the core shown first\n"
                   "  --day=YYYY-MM-DD  the day shown first (default: the core's newest day)\n"
                   "  --tab=N           the page shown first (0 = the first)\n"
                   "  --symbol=SYM      the ticker shown first (the manual trade ticket, the news filter)\n"
                   "  --snapshot=FILE   write the window to a PNG once it has its data, then exit\n"
                   "Virtual trading only: no window talks to a broker or a data service.\n";
      exit_code = 0;
      return false;
    } else {
      std::cerr << "ERROR - Unknown argument " << argv[i] << "\n";
      exit_code = 1;
      return false;
    }
  }
  return true;
}

void ArmSnapshot(wxFrame *frame, const std::string &file, int delay_ms, std::function<bool()> ready) {
  wxTimer *t = new wxTimer(frame);
  auto started = new wxLongLong(wxGetLocalTimeMillis());
  frame->Bind(wxEVT_TIMER, [=](wxTimerEvent &ev) {
    if(ev.GetTimer().GetId() != t->GetId()) {
      ev.Skip();
      return;
    }
    if(wxGetLocalTimeMillis() - *started < delay_ms || (!ready() && wxGetLocalTimeMillis() - *started < 30000)) return;
    t->Stop();
    wxYield();
    bool ok = false;
    void *get_window = dlsym(RTLD_DEFAULT, "gtk_widget_get_window");
    void *from_window = dlsym(RTLD_DEFAULT, "gdk_pixbuf_get_from_window");
    void *save = dlsym(RTLD_DEFAULT, "gdk_pixbuf_save");
    if(get_window && from_window && save && frame->GetHandle()) {
      void *gw = ((void *(*)(void *))get_window)(frame->GetHandle());
      wxSize cs = frame->GetSize();
      void *pix = gw ? ((void *(*)(void *, int, int, int, int))from_window)(gw, 0, 0, cs.x, cs.y) : nullptr;
      if(pix) ok = ((int (*)(void *, const char *, const char *, void **, ...))save)(pix, file.c_str(), "png", nullptr, nullptr) != 0;
    }
    if(!ok) {
      wxRect r = frame->GetScreenRect();
      wxScreenDC sdc;
      wxBitmap bmp(r.width, r.height);
      wxMemoryDC m(bmp);
      m.Blit(0, 0, r.width, r.height, &sdc, r.x, r.y);
      m.SelectObject(wxNullBitmap);
      ok = bmp.SaveFile(file, wxBITMAP_TYPE_PNG);
    }
    std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << file << "\n";
    std::fflush(nullptr);
    std::_Exit(ok ? 0 : 1);
  });
  t->Start(250);
}

void ListColumns(wxListCtrl *l, const std::vector<std::pair<std::string, int>> &cols) {
  for(std::size_t i = 0; i < cols.size(); i++) {
    bool left = i == 0 || (!cols[i].first.empty() && cols[i].first[0] == '<');
    std::string name = !cols[i].first.empty() && cols[i].first[0] == '<' ? cols[i].first.substr(1) : cols[i].first;
    l->InsertColumn(i, wxString::FromUTF8(name), left ? wxLIST_FORMAT_LEFT : wxLIST_FORMAT_RIGHT, cols[i].second);
  }
}

long ListSelected(wxListCtrl *l) { return l->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED); }

void ListFill(wxListCtrl *l, const std::vector<std::vector<std::string>> &rows) {
  long sel = ListSelected(l);
  wxString key = sel >= 0 ? l->GetItemText(sel) : wxString();
  l->Freeze();
  if((long)rows.size() != l->GetItemCount()) {
    l->DeleteAllItems();
    for(std::size_t i = 0; i < rows.size(); i++) l->InsertItem(i, "");
  }
  for(std::size_t i = 0; i < rows.size(); i++)
    for(std::size_t c = 0; c < rows[i].size() && (int)c < l->GetColumnCount(); c++)
      if(l->GetItemText(i, c) != wxString::FromUTF8(rows[i][c])) l->SetItem(i, c, wxString::FromUTF8(rows[i][c]));
  if(!key.empty())
    for(std::size_t i = 0; i < rows.size(); i++)
      if(!rows[i].empty() && wxString::FromUTF8(rows[i][0]) == key) {
        l->SetItemState(i, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
        break;
      }
  l->Thaw();
}

void PollEvery(wxFrame *frame, int ms, std::function<void()> fn) {
  wxTimer *t = new wxTimer(frame);
  frame->Bind(wxEVT_TIMER, [t, fn](wxTimerEvent &ev) {
    if(ev.GetTimer().GetId() != t->GetId()) {
      ev.Skip();
      return;
    }
    fn();
  });
  t->Start(ms);
}

void ChoiceFill(wxChoice *c, const std::vector<std::string> &items, const std::string &fallback) {
  std::string cur = ChoiceText(c);
  if(cur.empty()) cur = fallback;
  bool same = c->GetCount() == items.size();
  for(std::size_t i = 0; same && i < items.size(); i++) same = c->GetString(i).utf8_string() == items[i];
  if(!same) {
    c->Clear();
    for(const std::string &s : items) c->Append(wxString::FromUTF8(s));
  }
  int at = cur.empty() ? wxNOT_FOUND : c->FindString(wxString::FromUTF8(cur), true);
  if(at == wxNOT_FOUND && !items.empty()) at = 0;
  if(at != wxNOT_FOUND && c->GetSelection() != at) c->SetSelection(at);
}

void DayFill(wxChoice *c, const std::vector<std::string> &days, const std::string &fallback) {
  bool newest = c->GetSelection() == 0;
  std::string cur = ChoiceText(c);
  ChoiceFill(c, days, fallback);
  if(newest && !days.empty() && days.front() > cur) c->SetSelection(0);
}

std::string ChoiceText(wxChoice *c) {
  int s = c->GetSelection();
  return s == wxNOT_FOUND ? std::string() : c->GetString(s).utf8_string();
}

TablePage::TablePage(wxWindow *parent, bool with_bar) : wxPanel(parent, wxID_ANY) {
  wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
  wxBoxSizer *top = new wxBoxSizer(wxHORIZONTAL);
  if(with_bar) {
    bar = new wxBoxSizer(wxHORIZONTAL);
    top->Add(bar, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 10);
  }
  note_ = new wxStaticText(this, wxID_ANY, "");
  top->Add(note_, 1, wxALIGN_CENTER_VERTICAL);
  s->Add(top, 0, wxEXPAND | wxALL, 6);
  wxSplitterWindow *split = new wxSplitterWindow(this, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE);
  list = new wxListCtrl(split, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_SINGLE_SEL);
  detail = new wxTextCtrl(split, wxID_ANY, "", wxDefaultPosition, wxDefaultSize, wxTE_MULTILINE | wxTE_READONLY);
  detail->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
  split->SplitHorizontally(list, detail, -170);
  split->SetSashGravity(1.0);
  split->SetMinimumPaneSize(60);
  s->Add(split, 1, wxEXPAND);
  SetSizer(s);
  list->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) {
    long i = e.GetIndex();
    detail->SetValue(i >= 0 && i < (long)details_.size() ? wxString::FromUTF8(details_[i]) : wxString());
    e.Skip();
  });
}

void TablePage::Set(const InfoTable &t) {
  std::vector<std::string> names;
  for(const auto &c : t.cols) names.push_back(c.first);
  if(names != cols_) {
    list->ClearAll();
    ListColumns(list, t.cols);
    cols_ = names;
  }
  note_->SetLabel(wxString::FromUTF8(t.note));
  note_->SetForegroundColour(t.warn ? pal.warn : pal.text2);
  details_ = t.details;
  ListFill(list, t.rows);
  long sel = ListSelected(list);
  if(sel >= 0 && sel < (long)details_.size()) {
    wxString d = wxString::FromUTF8(details_[sel]);
    if(detail->GetValue() != d) detail->SetValue(d);
  }
}

std::string TablePage::Cell(long row, int col) const {
  return row >= 0 && row < list->GetItemCount() ? list->GetItemText(row, col).utf8_string() : std::string();
}

}  // namespace osagui
