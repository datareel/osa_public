// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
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

osa_settings: the OSA settings window, native (wxWidgets), for every
SIP process manager, SIP trader and SIP trader API setting, of any SIP
model core (--core, or the Core picker).

The same tabs, groups, editors and change history as the Tk window
(python/osa_sip/osa_sip/settings_gui.py), opening at once:
  - the window reads the settings files and the change history itself
    and keeps the description of the tabs (catalog, defaults, paths) of
    the last start until the code or the core registry changes
  - a tab's widgets are made the first time it is shown
  - the checks, the save (lock, stale file refusal, backup, atomic write,
    change record), restore and the impact numbers come from the settings
    service (cpp/bin/osa_settings_service, C++ in osa_prod since
    11/23/2026): the same loaders the trader and the SIP manager read the
    files with, so a save here writes the file and the change record the
    Python Tk window of osa_public writes
  - the impact numbers have their own service process and are computed
    only while the Impact panel is shown (or for a save): the SIP
    manager's day plan never holds up the window
*/
// ----------------------------------------------------------- //
#include <wx/wx.h>
#include <wx/notebook.h>
#include <wx/splitter.h>
#include <wx/treelist.h>
#include <wx/listctrl.h>
#include <wx/spinbutt.h>
#include <wx/dcbuffer.h>
#include <wx/display.h>
#include <wx/wupdlock.h>

#include <dlfcn.h>
#include <unistd.h>
#include <sys/time.h>

#include <algorithm>
#include <cmath>
#include <ctime>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include "settings_model.h"
#include "service_client.h"
#include "view_common.h"
#include "legal_notices.h"

using namespace osaset;

const char *VersionString = "1.0";
const char *ProgramDescription = "OSA settings: SIP manager, SIP trader and SIP trader API";


// ----------------------------------------------------------- //
// Options
// ----------------------------------------------------------- //
struct Options {
  std::string window = "all", core, data_dir, manager_dir, store_dir, osa_home, python, snapshot;
  bool no_cache = false, timing = false;
};
static Options options;
static double t0 = 0;
static double Now()
{
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec + tv.tv_usec / 1e6;
}
static void Mark(const char *what)
{
  if(options.timing) fprintf(stderr, "osa_settings: %7.1f ms  %s\n", (Now() - t0) * 1000.0, what);
}

static std::string Home()
{
  const char *h = getenv("HOME");
  return h ? h : ".";
}

static std::vector<std::string> ServiceArgv()
{
  // osa_prod: the C++ settings service next to this program (cpp/bin/osa_settings_service; no Python), else the
  // checkout's
  std::string svc = options.osa_home + "/cpp/bin/osa_settings_service";
  char exe[4096];
  ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
  if(n > 0) {
    std::string mine = std::string(exe, (size_t)n);
    mine = mine.substr(0, mine.rfind('/')) + "/osa_settings_service";
    if(access(mine.c_str(), X_OK) == 0) svc = mine;
  }
  std::vector<std::string> argv = { svc };
  if(!options.core.empty()) argv.insert(argv.end(), { "--core", options.core });
  if(!options.data_dir.empty()) argv.insert(argv.end(), { "--data-dir", options.data_dir });
  if(!options.manager_dir.empty()) argv.insert(argv.end(), { "--manager-dir", options.manager_dir });
  if(!options.store_dir.empty()) argv.insert(argv.end(), { "--store-dir", options.store_dir });
  argv.insert(argv.end(), { "serve", "--window", options.window });
  return argv;
}

// ----------------------------------------------------------- //
// Look
// ----------------------------------------------------------- //
static const wxColour C_DIM(0x66, 0x66, 0x66), C_WARN(0x9a, 0x5b, 0x00), C_ERR(0xb0, 0x00, 0x20),
  C_NEW(0x0b, 0x6e, 0x4f), C_BLUE(0x2f, 0x6f, 0xb3), C_GREY(0x77, 0x77, 0x77), C_FOCUS(0xe3, 0xee, 0xfb),
  C_HELP(0x55, 0x55, 0x55);
static const char *PROFILE_COLORS[] = { "#2f6fb3", "#2a9d8f", "#e9a03b", "#9b5de5", "#e76f51", "#6c757d" };
static const char *WEEKDAY_NAMES[] = { "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun" };

// The kind of file a change record's target name is (settings_store.target_class)
static std::string Family(const std::string &name)
{
  if(name == "manager") return "manager";
  if(name.compare(0, 5, "news-") == 0) return "news";
  return "trader";
}

static wxString U(const std::string &s) { return wxString::FromUTF8(s.c_str()); }
static std::string S(const wxString &s) { return std::string(s.utf8_str()); }

// Text with styles: (text, tag) parts into a read-only rich text box
struct Part { std::string text; const char *tag; };
static void Fill(wxTextCtrl *t, const std::vector<Part> &parts)
{
  wxWindowUpdateLocker lock(t);
  t->Clear();
  wxFont base = t->GetFont();
  for(const Part &p : parts) {
    wxTextAttr a;
    a.SetTextColour(t->GetForegroundColour());
    a.SetFont(base);
    std::string tag = p.tag ? p.tag : "";
    if(tag == "h") { wxFont f = base; f.SetPointSize(base.GetPointSize() + 1); f.MakeBold(); a.SetFont(f); }
    else if(tag == "b") { wxFont f = base; f.MakeBold(); a.SetFont(f); }
    else if(tag == "dim") a.SetTextColour(C_DIM);
    else if(tag == "warn") a.SetTextColour(C_WARN);
    else if(tag == "err") a.SetTextColour(C_ERR);
    else if(tag == "new") { wxFont f = base; f.MakeBold(); a.SetFont(f); a.SetTextColour(C_NEW); }
    else if(tag == "mono") a.SetFont(wxFont(wxFontInfo(base.GetPointSize() - 1).Family(wxFONTFAMILY_TELETYPE)));
    t->SetDefaultStyle(a);
    t->AppendText(U(p.text));
  }
  t->SetInsertionPoint(0);
  t->ShowPosition(0);
}

static wxTextCtrl *RichBox(wxWindow *parent, bool wrap = true)
{
  return new wxTextCtrl(parent, wxID_ANY, "", wxDefaultPosition, wxDefaultSize,
                        wxTE_MULTILINE | wxTE_READONLY | wxTE_RICH2 | (wrap ? wxTE_WORDWRAP : wxTE_DONTWRAP));
}

static wxStaticText *Label(wxWindow *parent, const std::string &text, const wxColour &c = wxNullColour, bool bold = false)
{
  wxStaticText *l = new wxStaticText(parent, wxID_ANY, U(text));
  if(c.IsOk()) l->SetForegroundColour(c);
  if(bold) { wxFont f = l->GetFont(); f.MakeBold(); l->SetFont(f); }
  return l;
}

static std::vector<std::string> Strings(const ojson &a)
{
  std::vector<std::string> out;
  if(a.is_array()) for(const auto &x : a) out.push_back(x.is_string() ? x.get<std::string>() : PyDumps(x));
  return out;
}

class SettingsFrame;

// ----------------------------------------------------------- //
// Row dialog and table editor (the manager's schedule, anchors, profiles)
// ----------------------------------------------------------- //
struct Col { std::string name, kind; int width; };
using ChoicesFn = std::function<std::vector<std::string>()>;

class ArgsEditor : public wxPanel {
public:
  ArgsEditor(wxWindow *parent, const ojson &known, const ojson &value, std::function<void(const ojson &)> on_change)
    : wxPanel(parent), known_(known), value_(value.is_array() ? value : ojson::array()), on_change_(on_change)
  {
    wxBoxSizer *row = new wxBoxSizer(wxHORIZONTAL);
    list_ = new wxListCtrl(this, wxID_ANY, wxDefaultPosition, wxSize(320, 110), wxLC_REPORT | wxLC_SINGLE_SEL);
    list_->AppendColumn("option", wxLIST_FORMAT_LEFT, 200);
    list_->AppendColumn("value", wxLIST_FORMAT_LEFT, 100);
    row->Add(list_, 1, wxEXPAND);
    wxBoxSizer *form = new wxBoxSizer(wxVERTICAL);
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 4, 6);
    wxArrayString opts;
    for(auto it = known_.begin(); it != known_.end(); ++it) opts.Add(U(it.key()));
    opts.Sort();
    opt_ = new wxComboBox(this, wxID_ANY, "", wxDefaultPosition, wxSize(230, -1), opts);
    val_ = new wxTextCtrl(this, wxID_ANY, "", wxDefaultPosition, wxSize(120, -1));
    g->Add(Label(this, "option"), 0, wxALIGN_CENTER_VERTICAL); g->Add(opt_);
    g->Add(Label(this, "value"), 0, wxALIGN_CENTER_VERTICAL); g->Add(val_);
    form->Add(g);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    wxButton *put = new wxButton(this, wxID_ANY, "Add / update");
    wxButton *rem = new wxButton(this, wxID_ANY, "Remove");
    b->Add(put); b->Add(rem, 0, wxLEFT, 4);
    form->Add(b, 0, wxTOP, 4);
    help_ = Label(this, "", C_HELP);
    help_->Wrap(360);
    form->Add(help_, 0, wxTOP, 4);
    row->Add(form, 0, wxLEFT, 6);
    SetSizer(row);
    put->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Put(); });
    rem->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Remove(); });
    opt_->Bind(wxEVT_COMBOBOX, [this](wxCommandEvent &) { Describe(); });
    opt_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { Describe(); });
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) {
      auto pairs = ArgsToPairs(value_, known_);
      long i = e.GetIndex();
      if(i >= 0 && i < (long)pairs.size()) { opt_->ChangeValue(U(pairs[i].first)); val_->ChangeValue(U(pairs[i].second)); Describe(); }
    });
    Show_();
  }
  const ojson &Value() const { return value_; }

private:
  void Show_()
  {
    list_->DeleteAllItems();
    long i = 0;
    for(const auto &p : ArgsToPairs(value_, known_)) {
      list_->InsertItem(i, U(p.first));
      list_->SetItem(i, 1, U(p.second));
      i++;
    }
  }
  void SetHelp(const std::string &text) { help_->SetLabel(U(text)); help_->Wrap(360); GetParent()->Layout(); }
  void Describe()
  {
    std::string k = S(opt_->GetValue());
    auto it = known_.find(k);
    if(it == known_.end()) { SetHelp(k.empty() ? "" : "Not an analyzer option."); return; }
    std::string extra;
    std::vector<std::string> ch = Strings(it->value("choices", ojson::array()));
    if(!ch.empty()) {
      extra = " Choices: ";
      for(size_t i = 0; i < ch.size(); i++) extra += (i ? ", " : "") + ch[i];
      extra += ".";
    }
    if(!it->value("takes_value", false)) extra += " (a switch: no value)";
    SetHelp(it->value("help", std::string()) + extra);
  }
  void Put()
  {
    std::string k = Trim(S(opt_->GetValue())), v = Trim(S(val_->GetValue()));
    auto it = known_.find(k);
    if(it == known_.end()) { SetHelp((k.empty() ? std::string("(empty)") : k) + " is not an osa_sip_analyzer.py option"); return; }
    bool takes = it->value("takes_value", false);
    if(takes && v.empty()) { SetHelp(k + " needs a value"); return; }
    if(!takes) v.clear();
    auto pairs = ArgsToPairs(value_, known_);
    std::vector<std::pair<std::string, std::string>> out;
    for(auto &p : pairs) if(p.first != k) out.push_back(p);
    out.push_back({ k, v });
    value_ = PairsToArgs(out);
    Show_();
    if(on_change_) on_change_(value_);
  }
  void Remove()
  {
    long i = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    if(i < 0) return;
    auto pairs = ArgsToPairs(value_, known_);
    if(i >= (long)pairs.size()) return;
    pairs.erase(pairs.begin() + i);
    value_ = PairsToArgs(pairs);
    Show_();
    if(on_change_) on_change_(value_);
  }
  ojson known_, value_;
  std::function<void(const ojson &)> on_change_;
  wxListCtrl *list_;
  wxComboBox *opt_;
  wxTextCtrl *val_;
  wxStaticText *help_;
};

class RowDialog : public wxDialog {
public:
  RowDialog(wxWindow *parent, const std::string &title, const std::vector<Col> &cols, const ojson &row,
            const std::string &help, const ojson &known, ChoicesFn choices)
    : wxDialog(parent, wxID_ANY, U(title), wxDefaultPosition, wxDefaultSize, wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER),
      cols_(cols)
  {
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    if(!help.empty()) { wxStaticText *h = Label(this, help, C_HELP); h->Wrap(460); top->Add(h, 0, wxALL, 10); }
    wxFlexGridSizer *g = new wxFlexGridSizer(2, 6, 8);
    g->AddGrowableCol(1, 1);
    for(size_t i = 0; i < cols.size(); i++) {
      const Col &c = cols[i];
      ojson v = i < row.size() ? row[i] : ojson();
      g->Add(Label(this, c.name), 0, wxALIGN_CENTER_VERTICAL);
      Field f;
      if(c.kind == "bool") { f.check = new wxCheckBox(this, wxID_ANY, ""); f.check->SetValue(v.is_boolean() && v.get<bool>()); g->Add(f.check); }
      else if(c.kind.rfind("choice:", 0) == 0) {
        f.choice = new wxChoice(this, wxID_ANY);
        for(const std::string &x : choices ? choices() : std::vector<std::string>()) f.choice->Append(U(x));
        if(v.is_string()) f.choice->SetStringSelection(U(v.get<std::string>()));
        g->Add(f.choice, 1, wxEXPAND);
      }
      else if(c.kind == "args") {
        f.args = new ArgsEditor(this, known, v, nullptr);
        g->Add(f.args, 1, wxEXPAND);
      }
      else {
        std::string text = v.is_null() ? "" : (v.is_number_float() ? FormatG(v.get<double>()) : ToText("text", v));
        f.text = new wxTextCtrl(this, wxID_ANY, U(text), wxDefaultPosition, wxSize(240, -1));
        g->Add(f.text, 1, wxEXPAND);
      }
      fields_.push_back(f);
    }
    top->Add(g, 1, wxEXPAND | wxLEFT | wxRIGHT, 10);
    error_ = Label(this, "", C_ERR);
    top->Add(error_, 0, wxALL, 10);
    wxStdDialogButtonSizer *b = new wxStdDialogButtonSizer();
    wxButton *ok = new wxButton(this, wxID_OK, "OK");
    b->AddButton(ok);
    b->AddButton(new wxButton(this, wxID_CANCEL, "Cancel"));
    b->Realize();
    top->Add(b, 0, wxEXPAND | wxALL, 10);
    SetSizerAndFit(top);
    ok->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Ok(); });
    CentreOnParent();
  }
  ojson result;

private:
  struct Field { wxTextCtrl *text = nullptr; wxCheckBox *check = nullptr; wxChoice *choice = nullptr; ArgsEditor *args = nullptr; };
  void Ok()
  {
    ojson row = ojson::array();
    for(size_t i = 0; i < cols_.size(); i++) {
      const Col &c = cols_[i];
      const Field &f = fields_[i];
      std::string err;
      if(f.check) row.push_back(f.check->GetValue());
      else if(f.args) row.push_back(f.args->Value());
      else if(f.choice) {
        std::string v = S(f.choice->GetStringSelection());
        if(v.empty()) { Error(c.name + " must not be empty"); return; }
        row.push_back(v);
      }
      else {
        std::string v = Trim(S(f.text->GetValue()));
        ojson parsed;
        if(c.kind == "nint") {
          if(v.empty()) { row.push_back(nullptr); continue; }
          if(!FromText("int", v, parsed, err)) { Error(err); return; }
        }
        else if(c.kind == "int" || c.kind == "float" || c.kind == "time") {
          if(!FromText(c.kind, v, parsed, err)) { Error(err); return; }
        }
        else {
          if(v.empty()) { Error(c.name + " must not be empty"); return; }
          parsed = v;
        }
        row.push_back(parsed);
      }
    }
    result = row;
    EndModal(wxID_OK);
  }
  void Error(const std::string &e) { error_->SetLabel(U(e)); error_->Wrap(460); Layout(); Fit(); }
  std::vector<Col> cols_;
  std::vector<Field> fields_;
  wxStaticText *error_;
};

class TableEditor : public wxPanel {
public:
  using OnChange = std::function<void(const ojson &rows)>;
  TableEditor(wxWindow *parent, const std::vector<Col> &cols, const ojson &rows, OnChange on_change, int height,
              const std::string &help, const ojson &known, ChoicesFn choices = nullptr)
    : wxPanel(parent), cols_(cols), rows_(rows), on_change_(on_change), help_(help), known_(known), choices_(choices)
  {
    wxBoxSizer *row = new wxBoxSizer(wxHORIZONTAL);
    list_ = new wxListCtrl(this, wxID_ANY, wxDefaultPosition, wxSize(-1, 24 + height * 22), wxLC_REPORT | wxLC_SINGLE_SEL);
    for(const Col &c : cols) list_->AppendColumn(U(c.name), wxLIST_FORMAT_LEFT, c.width);
    row->Add(list_, 1, wxEXPAND);
    wxBoxSizer *b = new wxBoxSizer(wxVERTICAL);
    for(const char *name : { "Add", "Edit", "Delete", "Up", "Down" }) {
      wxButton *btn = new wxButton(this, wxID_ANY, name, wxDefaultPosition, wxSize(80, -1));
      b->Add(btn, 0, wxBOTTOM, 2);
      std::string n = name;
      btn->Bind(wxEVT_BUTTON, [this, n](wxCommandEvent &) { Do(n); });
    }
    row->Add(b, 0, wxLEFT, 4);
    SetSizer(row);
    list_->Bind(wxEVT_LIST_ITEM_ACTIVATED, [this](wxListEvent &) { Do("Edit"); });
    Show_(-1);
  }

private:
  std::string Cell(const Col &c, const ojson &v)
  {
    if(c.kind == "bool") return v.is_boolean() && v.get<bool>() ? "yes" : "no";
    if(c.kind == "args") { std::string s; for(const std::string &x : Strings(v)) s += (s.empty() ? "" : " ") + x; return s; }
    if(v.is_null()) return "";
    if(v.is_number_float()) return PyFloat(v.get<double>());
    return ToText("text", v);
  }
  void Show_(long select)
  {
    list_->DeleteAllItems();
    for(size_t i = 0; i < rows_.size(); i++) {
      list_->InsertItem((long)i, "");
      for(size_t c = 0; c < cols_.size(); c++)
        list_->SetItem((long)i, (int)c, U(Cell(cols_[c], c < rows_[i].size() ? rows_[i][c] : ojson())));
    }
    if(select >= 0 && select < (long)rows_.size()) list_->SetItemState(select, wxLIST_STATE_SELECTED, wxLIST_STATE_SELECTED);
  }
  long Sel() const { return list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED); }
  void Changed(long select) { Show_(select); if(on_change_) on_change_(rows_); }
  void Do(const std::string &what)
  {
    long i = Sel();
    if(what == "Add") {
      ojson blank = ojson::array();
      for(const Col &c : cols_) {
        if(c.kind == "bool") blank.push_back(false);
        else if(c.kind == "int") blank.push_back(1);
        else if(c.kind == "float") blank.push_back(1.0);
        else if(c.kind == "args") blank.push_back(ojson::array());
        else if(c.kind == "nint") blank.push_back(nullptr);
        else if(c.kind == "time") blank.push_back("09:30");
        else blank.push_back("");
      }
      RowDialog d(this, "Add a row", cols_, blank, help_, known_, choices_);
      if(d.ShowModal() == wxID_OK) { rows_.push_back(d.result); Changed((long)rows_.size() - 1); }
    }
    else if(what == "Edit" && i >= 0) {
      RowDialog d(this, "Edit the row", cols_, rows_[i], help_, known_, choices_);
      if(d.ShowModal() == wxID_OK) { rows_[i] = d.result; Changed(i); }
    }
    else if(what == "Delete" && i >= 0) { rows_.erase(rows_.begin() + i); Changed(std::min(i, (long)rows_.size() - 1)); }
    else if(what == "Up" && i > 0) { std::swap(rows_[i - 1], rows_[i]); Changed(i - 1); }
    else if(what == "Down" && i >= 0 && i + 1 < (long)rows_.size()) { std::swap(rows_[i + 1], rows_[i]); Changed(i + 1); }
  }
  std::vector<Col> cols_;
  ojson rows_;
  OnChange on_change_;
  std::string help_;
  ojson known_;
  ChoicesFn choices_;
  wxListCtrl *list_;
};

// ----------------------------------------------------------- //
// Impact drawings
// ----------------------------------------------------------- //
// The trading day of the saved settings next to the edited one, one line per window
class TimelineCanvas : public wxPanel {
public:
  struct Seg { std::string name, kind; double a, b; };
  explicit TimelineCanvas(wxWindow *parent) : wxPanel(parent, wxID_ANY, wxDefaultPosition, wxSize(-1, 120))
  {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    Bind(wxEVT_PAINT, &TimelineCanvas::OnPaint, this);
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
  void Set(const std::vector<std::pair<std::string, std::vector<Seg>>> &rows)
  {
    rows_ = rows;
    wxClientDC dc(this);
    dc.SetFont(Small());
    int line = dc.GetCharHeight();
    int band = line + 4, head = line + 6;
    int h = line + 6 + 4;
    for(auto &r : rows_) h += head + band * (int)r.second.size() + 4;
    if(GetMinSize().y != h) { SetMinSize(wxSize(-1, h)); GetParent()->Layout(); }
    Refresh();
  }

private:
  wxFont Small() const { wxFont f = GetFont(); f.SetPointSize(std::max(8, f.GetPointSize() - 1)); return f; }
  void OnPaint(wxPaintEvent &)
  {
    wxAutoBufferedPaintDC dc(this);
    dc.SetBackground(*wxWHITE_BRUSH);
    dc.Clear();
    wxFont small = Small(), bold = GetFont().Bold();
    dc.SetFont(small);
    int line = dc.GetCharHeight();
    int band = line + 4, head = line + 6;
    int x0 = 0;
    for(auto &r : rows_) for(auto &s : r.second) x0 = std::max(x0, dc.GetTextExtent(U(s.name)).x);
    if(x0 == 0) x0 = dc.GetTextExtent("Flatten").x;
    x0 += 12;
    int width = GetClientSize().x, height = GetClientSize().y;
    int x1 = width - 12, top = line + 6;
    double lo = 4 * 60, hi = 20 * 60;
    auto X = [&](double m) { return (int)(x0 + (x1 - x0) * (m - lo) / (hi - lo)); };
    int label_w = dc.GetTextExtent("20:00").x + 16, step = 8;
    for(int h : { 1, 2, 4, 8 }) if((x1 - x0) * h / 16 >= label_w) { step = h; break; }
    dc.SetTextForeground(wxColour(0x55, 0x55, 0x55));
    for(int hour = 4; hour <= 20; hour += step) {
      dc.SetPen(wxPen(wxColour(0xee, 0xee, 0xee)));
      dc.DrawLine(X(hour * 60), top, X(hour * 60), height);
      wxString t = wxString::Format("%d:00", hour);
      int tw = dc.GetTextExtent(t).x;
      dc.DrawText(t, hour == 20 ? X(hour * 60) - tw : X(hour * 60) - tw / 2, 3);
    }
    dc.SetPen(wxPen(wxColour(0x99, 0x99, 0x99), 1, wxPENSTYLE_SHORT_DASH));
    for(int edge : { 9 * 60 + 30, 16 * 60 }) dc.DrawLine(X(edge), top, X(edge), height);
    int y = top;
    for(auto &r : rows_) {
      dc.SetFont(bold);
      dc.SetTextForeground(*wxBLACK);
      dc.DrawText(U(r.first), 4, y + 2);
      y += head;
      dc.SetFont(small);
      for(auto &s : r.second) {
        wxColour c = s.kind == "entry" ? wxColour("#2a9d8f") : s.kind == "manage" ? wxColour("#a8c5e6")
                   : s.kind == "flatten" ? wxColour("#d62828") : wxColour("#d9d9d9");
        dc.SetPen(*wxTRANSPARENT_PEN);
        dc.SetBrush(wxBrush(c));
        int xa = X(s.a), xb = std::max(X(s.b), xa + 4);
        dc.DrawRectangle(xa, y + 2, xb - xa, band - 4);
        dc.SetTextForeground(wxColour(0x33, 0x33, 0x33));
        wxSize ts = dc.GetTextExtent(U(s.name));
        dc.DrawText(U(s.name), x0 - 6 - ts.x, y + (band - ts.y) / 2);
        y += band;
      }
      y += 4;
    }
  }
  std::vector<std::pair<std::string, std::vector<Seg>>> rows_;
};

// The simulated day of SIP runs, saved above edited
class PlanCanvas : public wxPanel {
public:
  struct Run { double start, end; std::string profile; bool stopped; };
  explicit PlanCanvas(wxWindow *parent) : wxPanel(parent, wxID_ANY, wxDefaultPosition, wxSize(-1, 120))
  {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    Bind(wxEVT_PAINT, &PlanCanvas::OnPaint, this);
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
  void Set(const std::vector<std::pair<std::string, std::vector<Run>>> &rows, const std::vector<std::pair<std::string, std::string>> &anchors,
           const std::vector<std::string> &order)
  {
    rows_ = rows; anchors_ = anchors; order_ = order;
    wxClientDC dc(this);
    dc.SetFont(Small());
    int line = dc.GetCharHeight(), bar = std::max(18, line + 6);
    int h = line + 6 + (int)rows_.size() * (bar + line) + 8 + line + 6;
    if(GetMinSize().y != h) { SetMinSize(wxSize(-1, h)); GetParent()->Layout(); }
    Refresh();
  }
  void Clear() { rows_.clear(); anchors_.clear(); order_.clear(); Refresh(); }

private:
  wxFont Small() const { wxFont f = GetFont(); f.SetPointSize(std::max(8, f.GetPointSize() - 1)); return f; }
  void OnPaint(wxPaintEvent &)
  {
    wxAutoBufferedPaintDC dc(this);
    dc.SetBackground(*wxWHITE_BRUSH);
    dc.Clear();
    if(rows_.empty()) return;
    wxFont small = Small(), bold = GetFont().Bold();
    dc.SetFont(small);
    int line = dc.GetCharHeight();
    dc.SetFont(bold);
    int x0 = 60;
    for(auto &r : rows_) x0 = std::max(x0, dc.GetTextExtent(U(r.first)).x + 12);
    dc.SetFont(small);
    int width = GetClientSize().x;
    int x1 = width - 12, top = line + 6, bar = std::max(18, line + 6);
    int legend_y = top + (int)rows_.size() * (bar + line) + 8;
    double lo = 4 * 60, hi = 20 * 60 + 45;
    auto X = [&](double m) { return (int)(x0 + (x1 - x0) * (m - lo) / (hi - lo)); };
    int label_w = dc.GetTextExtent("20:00").x + 16, step = 8;
    for(int h : { 1, 2, 4, 8 }) if((x1 - x0) * h / 16.75 >= label_w) { step = h; break; }
    dc.SetTextForeground(wxColour(0x55, 0x55, 0x55));
    for(int hour = 4; hour <= 20; hour += step) {
      dc.SetPen(wxPen(wxColour(0xee, 0xee, 0xee)));
      dc.DrawLine(X(hour * 60), top, X(hour * 60), legend_y - 4);
      wxString t = wxString::Format("%d:00", hour);
      dc.DrawText(t, X(hour * 60) - dc.GetTextExtent(t).x / 2, 3);
    }
    dc.SetPen(wxPen(wxColour("#d62828"), 1, wxPENSTYLE_SHORT_DASH));
    for(auto &a : anchors_) {
      int m = HhmmMinutes(a.second);
      if(m >= 0) dc.DrawLine(X(m), top, X(m), legend_y - 4);
    }
    std::map<std::string, wxColour> colors;
    for(size_t i = 0; i < order_.size(); i++) colors[order_[i]] = wxColour(PROFILE_COLORS[i % 6]);
    int y = top + 4;
    for(auto &r : rows_) {
      dc.SetFont(bold);
      dc.SetTextForeground(*wxBLACK);
      dc.DrawText(U(r.first), 4, y + (bar - dc.GetCharHeight()) / 2);
      for(auto &run : r.second) {
        auto c = colors.find(run.profile);
        dc.SetBrush(wxBrush(c == colors.end() ? wxColour("#888888") : c->second));
        dc.SetPen(run.stopped ? wxPen(wxColour("#d62828")) : wxPen(*wxWHITE));
        int xa = X(run.start), xb = std::max(X(run.end), xa + 1);
        dc.DrawRectangle(xa, y, xb - xa, bar);
      }
      y += bar + line;
    }
    dc.SetFont(small);
    int lx = x0;
    for(const std::string &p : order_) {
      dc.SetPen(*wxTRANSPARENT_PEN);
      dc.SetBrush(wxBrush(colors[p]));
      dc.DrawRectangle(lx, legend_y, line - 2, line - 2);
      dc.SetTextForeground(*wxBLACK);
      dc.DrawText(U(p), lx + line + 2, legend_y - 1);
      lx += line + dc.GetTextExtent(U(p)).x + 18;
    }
    dc.SetTextForeground(wxColour("#d62828"));
    dc.DrawText("red dashes: anchors", lx + 4, legend_y - 1);
  }
  std::vector<std::pair<std::string, std::vector<Run>>> rows_;
  std::vector<std::pair<std::string, std::string>> anchors_;
  std::vector<std::string> order_;
};

// ----------------------------------------------------------- //
// The save dialog: the edits, the checks, what changes, and the note
// ----------------------------------------------------------- //
class SaveDialog : public wxDialog {
public:
  SaveDialog(wxWindow *parent, const Describe &d, const Target &t, const std::vector<Change> &changes,
             const std::vector<Change> &set_changes, const std::vector<std::string> &errors,
             const std::vector<std::string> &warnings, const std::string &apply_note, bool impact)
    : wxDialog(parent, wxID_ANY, U("Save " + t.title + " settings"), wxDefaultPosition, wxDefaultSize,
               wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER),
      d_(d), t_(t), changes_(changes), set_changes_(set_changes), errors_(errors), warnings_(warnings), note_(apply_note)
  {
    impact_state_ = impact ? "Working out what that changes..." : "";
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    top->Add(Label(this, "Write " + t.path, wxNullColour, true), 0, wxALL, 10);
    text_ = RichBox(this);
    text_->SetMinSize(wxSize(700, 360));
    top->Add(text_, 1, wxEXPAND | wxLEFT | wxRIGHT, 10);
    top->Add(Label(this, "Why are you making this change? (required, kept in the change history)"), 0, wxLEFT | wxRIGHT | wxTOP, 10);
    noteBox_ = new wxTextCtrl(this, wxID_ANY, "", wxDefaultPosition, wxSize(-1, 64), wxTE_MULTILINE);
    top->Add(noteBox_, 0, wxEXPAND | wxLEFT | wxRIGHT, 10);
    if(!warnings.empty()) {
      ack_ = new wxCheckBox(this, wxID_ANY, "I read the warnings");
      top->Add(ack_, 0, wxLEFT | wxRIGHT | wxTOP, 10);
    }
    error_ = Label(this, "", C_ERR);
    top->Add(error_, 0, wxLEFT | wxRIGHT | wxTOP, 10);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    b->AddStretchSpacer(1);
    wxButton *save = new wxButton(this, wxID_OK, "Save");
    wxButton *cancel = new wxButton(this, wxID_CANCEL, "Cancel");
    b->Add(save, 0, wxRIGHT, 4);
    b->Add(cancel);
    if(!errors.empty()) save->Disable();
    top->Add(b, 0, wxEXPAND | wxALL, 10);
    SetSizerAndFit(top);
    SetSize(wxSize(760, 660));
    CentreOnParent();
    save->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Ok(); });
    noteBox_->SetFocus();
    Draw();
  }
  void SetImpact(const ojson &compare, const std::string &error)
  {
    compare_ = compare;
    impact_state_ = error;
    Draw();
  }
  std::string note;

private:
  void Draw()
  {
    std::vector<Part> p;
    if(!errors_.empty()) {
      p.push_back({ "Not valid: this can't be saved\n", "err" });
      for(const std::string &e : errors_) p.push_back({ "  \xe2\x80\xa2 " + e + "\n", "err" });
      p.push_back({ "\n", nullptr });
    }
    p.push_back({ "Changes\n", "h" });
    std::set<std::string> keys;
    for(const Change &c : changes_) {
      keys.insert(c.key);
      const Spec *s = d_.FindSpec(t_, c.key);
      std::string kind = s ? s->kind : "";
      p.push_back({ "  " + (s ? s->label : c.key) + " (" + c.key + "): ", "b" });
      p.push_back({ Summary(kind, c.old_v, true) + " \xe2\x86\x92 ", nullptr });
      p.push_back({ Summary(kind, c.new_v, true) + "\n", "new" });
    }
    for(const Change &c : set_changes_) {
      if(keys.count(c.key)) continue;
      p.push_back({ "  " + c.key + ": " + (c.new_v.is_null() ? "removed from the file" : "written to the file") +
                    " (same value as the default)\n", "dim" });
    }
    if(compare_.is_array() && !compare_.empty()) {
      p.push_back({ "\nWhat that changes\n", "h" });
      for(const auto &c : compare_) {
        p.push_back({ "  " + c[0].get<std::string>() + ": ", nullptr });
        p.push_back({ c[1].get<std::string>() + " \xe2\x86\x92 ", "dim" });
        p.push_back({ c[2].get<std::string>() + "\n", "new" });
      }
    }
    else if(!impact_state_.empty()) p.push_back({ "\n" + impact_state_ + "\n", "dim" });
    if(!warnings_.empty()) {
      p.push_back({ "\nWarnings\n", "h" });
      for(const std::string &w : warnings_) p.push_back({ "  \xe2\x80\xa2 " + w + "\n", "warn" });
    }
    p.push_back({ "\n" + note_ + "\n", "dim" });
    p.push_back({ "The old file is backed up and the change is recorded in the change history.\n", "dim" });
    Fill(text_, p);
  }
  void Ok()
  {
    std::string n = Trim(S(noteBox_->GetValue()));
    if(n.empty()) { error_->SetLabel("Write a short note saying why."); Layout(); return; }
    if(ack_ && !ack_->GetValue()) { error_->SetLabel("Read the warnings and tick the box."); Layout(); return; }
    note = n;
    EndModal(wxID_OK);
  }
  const Describe &d_;
  const Target &t_;
  std::vector<Change> changes_, set_changes_;
  std::vector<std::string> errors_, warnings_;
  std::string note_, impact_state_;
  ojson compare_;
  wxTextCtrl *text_, *noteBox_;
  wxCheckBox *ack_ = nullptr;
  wxStaticText *error_;
};

// ----------------------------------------------------------- //
// The frame's interface for the tabs
// ----------------------------------------------------------- //
class Host {
public:
  virtual ~Host() {}
  virtual const Describe &Desc() const = 0;
  virtual void Ask(bool impact, ojson req, std::function<void(const ojson &)> reply) = 0;
  virtual void RefreshStatus() = 0;
  virtual void HistoryChanged() = 0;
  virtual const ojson &Status() const = 0;
  virtual std::string OsaHome() const = 0;
};

// ----------------------------------------------------------- //
// One settings file
// ----------------------------------------------------------- //
class ConfigTab : public wxPanel {
public:
  ConfigTab(wxWindow *parent, Host *host, const Target &t)
    : wxPanel(parent), host_(host), d_(host->Desc()), t_(t)
  {
    specs_ = d_.Specs(t_);
    for(const Spec *s : specs_) spec_[s->key] = s;
    loaded_ = ReadSettingsFile(t_.path, t_.kind == "trader" || t_.kind == "account");
    overrides_ = loaded_.overrides;
    Recompute(true);
    check_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { RequestCheck(); });
    impact_timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { if(ImpactVisible()) RequestImpact(); });
  }
  const Target &T() const { return t_; }
  const Loaded &Disk() const { return loaded_; }
  bool Built() const { return built_; }
  int Unsaved() const
  {
    std::set<std::string> keys;
    for(auto it = overrides_.begin(); it != overrides_.end(); ++it) keys.insert(it.key());
    for(auto it = loaded_.overrides.begin(); it != loaded_.overrides.end(); ++it) keys.insert(it.key());
    int n = 0;
    for(const std::string &k : keys) if(IsEdited(k)) n++;
    return n;
  }
  int InvalidCount() const { return (int)invalid_.size(); }

  // The widgets are made the first time the tab is shown
  void EnsureBuilt()
  {
    if(built_) return;
    built_ = true;
    wxWindowUpdateLocker lock(this);
    Build();
    if(!groups_.empty()) ShowGroup(groups_[0]->id);
    RefreshAll();
    Layout();
    Mark(("tab built: " + t_.name).c_str());
    RequestCheck();
  }

  void PollDisk()
  {
    std::string now = FileSha(t_.path);
    if(now == loaded_.sha) return;
    if(!Unsaved()) Reload(false);
    else if(built_) {
      notice_->SetLabel(U("\xe2\x9a\xa0 The file changed on disk since it was loaded. Your edits can't be saved over it: "
                          "Reload from disk (your edits are lost) or redo them."));
      Layout();
    }
  }

  void Reload(bool ask)
  {
    if(ask && Unsaved() && !osamon::Ask(this, "Reload", "Reload the file from disk and lose your edits?", "Reload"))
      return;
    loaded_ = ReadSettingsFile(t_.path, t_.kind == "trader" || t_.kind == "account");
    overrides_ = loaded_.overrides;
    invalid_.clear();
    Recompute(true);
    if(built_) { ShowGroup(group_, true); RefreshAll(); }
    host_->RefreshStatus();
    RequestCheck();
  }

  void StatusArrived() { if(built_) RefreshBanner(); }

  // The change history's restore (HistoryTab): the save dialog, then the service's restore
  void Restore(const ojson &rec, const std::string &side)
  {
    ojson target_overrides = rec.value(side, ojson::object());
    Loaded now = ReadSettingsFile(t_.path, t_.kind == "trader" || t_.kind == "account");
    std::vector<Change> changes = Diff(Effective(t_, now.overrides), Effective(t_, target_overrides));
    if(changes.empty()) { osamon::Tell(this, "Restore", "The file already has those settings."); return; }
    std::vector<Change> set_changes = Diff(now.overrides, target_overrides);
    ojson req = { { "cmd", "check" }, { "target", t_.name }, { "overrides", target_overrides } };
    wxBeginBusyCursor();
    host_->Ask(false, req, [this, rec, side, changes, set_changes](const ojson &a) {
      wxEndBusyCursor();
      if(!a.value("ok", false)) { osamon::Tell(this, "Restore", "The check could not run: " + U(a.value("error", std::string())), osamon::MsgKind::error); return; }
      SaveDialog dlg(this, d_, t_, changes, set_changes, Strings(a["errors"]), Strings(a["warnings"]), ApplyNote(), false);
      if(dlg.ShowModal() != wxID_OK) return;
      ojson r = { { "cmd", "restore" }, { "target", t_.name }, { "change_id", rec.value("id", std::string()) }, { "side", side },
                  { "note", dlg.note }, { "expected_sha", loaded_.sha } };
      host_->Ask(false, r, [this](const ojson &x) { AfterSave(x); });
    });
  }

private:
  // -- values --
  void Recompute(bool saved)
  {
    eff_ = Effective(t_, overrides_);
    if(saved) saved_eff_ = Effective(t_, loaded_.overrides);
  }
  ojson Value(const std::string &key) const { auto it = eff_.find(key); return it == eff_.end() ? ojson() : *it; }
  bool IsEdited(const std::string &key) const
  {
    auto a = overrides_.find(key), b = loaded_.overrides.find(key);
    bool ha = a != overrides_.end(), hb = b != loaded_.overrides.end();
    if(ha != hb) return true;
    return ha && !Same(*a, *b);
  }
  std::string ApplyNote() const
  {
    const ojson &st = host_->Status();
    if(st.contains("apply_notes") && st["apply_notes"].contains(t_.name)) return st["apply_notes"][t_.name].get<std::string>();
    return t_.apply_note;
  }

  void SetValue(const std::string &key, const ojson &v)
  {
    invalid_.erase(key);
    overrides_[key] = v;
    Recompute(false);
    AfterEdit(key);
  }
  void SetInvalid(const std::string &key, const std::string &message)
  {
    invalid_[key] = message;
    AfterEdit(key);
  }
  void ResetKey(const std::string &key)
  {
    invalid_.erase(key);
    overrides_.erase(key);
    Recompute(false);
    AfterEdit(key);
    ShowGroup(group_, true);
  }
  void AfterEdit(const std::string &key)
  {
    RefreshTreeRow(key);
    RefreshRow(key);
    RefreshPending();
    RefreshAbout(key);
    host_->RefreshStatus();
    check_timer_.StartOnce(300);
    impact_stale_ = true;
    impact_timer_.StartOnce(500);
  }

  // -- layout --
  void Build()
  {
    groups_ = d_.Groups(t_);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    banner_ = Label(this, "", wxNullColour, true);
    bar->Add(banner_, 1, wxALIGN_CENTER_VERTICAL);
    if(t_.kind == "manager") {
      wxButton *b = new wxButton(this, wxID_ANY, "Reload the manager");
      b->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { ReloadManager(); });
      bar->Add(b, 0, wxRIGHT, 12);
    }
    else if(t_.kind == "news") {
      wxButton *b = new wxButton(this, wxID_ANY, "Reload the news manager");
      b->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { ReloadNewsManager(); });
      bar->Add(b, 0, wxRIGHT, 12);
    }
    for(const char *name : { "Reload from disk", "Discard edits", "Check", "Save..." }) {
      wxButton *b = new wxButton(this, wxID_ANY, U(std::string(name) == "Save..." ? "Save\xe2\x80\xa6" : name));
      std::string n = name;
      b->Bind(wxEVT_BUTTON, [this, n](wxCommandEvent &) {
        if(n == "Reload from disk") Reload(true);
        else if(n == "Discard edits") Discard();
        else if(n == "Check") CheckNow();
        else Save();
      });
      bar->Add(b, 0, wxLEFT, 4);
    }
    top->Add(bar, 0, wxEXPAND | wxALL, 6);
    notice_ = Label(this, "", C_WARN);
    top->Add(notice_, 0, wxEXPAND | wxLEFT | wxRIGHT, 8);

    wxSplitterWindow *outer = new wxSplitterWindow(this, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3DSASH);
    wxSplitterWindow *inner = new wxSplitterWindow(outer, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3DSASH);
    outer->SetMinimumPaneSize(160);
    inner->SetMinimumPaneSize(200);

    // left: find + the list
    wxPanel *left = new wxPanel(outer);
    wxBoxSizer *ls = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *fr = new wxBoxSizer(wxHORIZONTAL);
    fr->Add(Label(left, "Find"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
    search_ = new wxTextCtrl(left, wxID_ANY);
    fr->Add(search_, 1);
    ls->Add(fr, 0, wxEXPAND | wxBOTTOM, 4);
    tree_ = new wxTreeListCtrl(left, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxTL_SINGLE);
    tree_->AppendColumn("Setting", 210);
    tree_->AppendColumn("Value", 120);
    tree_->AppendColumn("", 40);
    ls->Add(tree_, 1, wxEXPAND);
    wxStaticText *legend = Label(left, "set = in the file   \xe2\x97\x8f = edited, not saved   \xe2\x9c\x96 = not valid", C_HELP);
    ls->Add(legend, 0, wxTOP, 2);
    left->SetSizer(ls);
    search_->Bind(wxEVT_TEXT, [this](wxCommandEvent &) { RefreshTree(); });
    tree_->Bind(wxEVT_TREELIST_SELECTION_CHANGED, [this](wxTreeListEvent &e) { TreeSelect(e.GetItem()); });

    // middle: the group form
    wxPanel *mid = new wxPanel(inner);
    wxBoxSizer *ms = new wxBoxSizer(wxVERTICAL);
    group_title_ = Label(mid, "", wxNullColour, true);
    { wxFont f = group_title_->GetFont(); f.SetPointSize(f.GetPointSize() + 2); group_title_->SetFont(f); }
    group_about_ = Label(mid, "", wxColour(0x44, 0x44, 0x44));
    ms->Add(group_title_, 0, wxBOTTOM, 2);
    ms->Add(group_about_, 0, wxEXPAND | wxBOTTOM, 4);
    form_ = new wxScrolledWindow(mid, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxVSCROLL);
    form_->SetScrollRate(0, 16);
    form_sizer_ = new wxBoxSizer(wxVERTICAL);
    form_->SetSizer(form_sizer_);
    ms->Add(form_, 1, wxEXPAND);
    mid->SetSizer(ms);
    mid->Bind(wxEVT_SIZE, [this](wxSizeEvent &e) {
      int w = std::max(200, e.GetSize().x - 20);
      if(std::abs(w - about_wrap_) > 8) { about_wrap_ = w; WrapAbout(); }
      e.Skip();
    });

    // right: about / impact / checks / edits / file
    right_ = new wxNotebook(inner, wxID_ANY);
    about_ = RichBox(right_);
    right_->AddPage(about_, "About this setting");
    if(t_.kind == "trader" || t_.kind == "account" || t_.kind == "manager") {
      impact_page_ = new wxPanel(right_);
      BuildImpact(impact_page_);
      right_->AddPage(impact_page_, "Impact");
    }
    checks_ = RichBox(right_);
    right_->AddPage(checks_, "Checks");
    pending_ = RichBox(right_);
    right_->AddPage(pending_, "Edits");
    preview_ = RichBox(right_, false);
    right_->AddPage(preview_, "File to write");
    right_->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) {
      if(impact_page_ && right_->GetPage(e.GetSelection()) == impact_page_ && impact_stale_) RequestImpact();
      e.Skip();
    });

    inner->SplitVertically(mid, right_);
    inner->SetSashGravity(0.5);
    outer->SplitVertically(left, inner);
    outer->SetSashGravity(0.2);
    // first real size: list 27%, form 38%, panels 35% (like the Tk window's pane weights)
    outer->Bind(wxEVT_SIZE, [this, outer, inner](wxSizeEvent &e) {
      e.Skip();
      int w = e.GetSize().x;
      if(sashes_set_ || w < 400) return;
      sashes_set_ = true;
      CallAfter([outer, inner, w]() {
        outer->SetSashPosition(w * 27 / 100);
        inner->SetSashPosition(w * 38 / 100);
      });
    });
    top->Add(outer, 1, wxEXPAND | wxALL, 4);
    SetSizer(top);
  }

  void BuildImpact(wxPanel *p)
  {
    wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    if(t_.kind == "manager") {
      bar->Add(Label(p, "Plan for"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
      day_ = new wxTextCtrl(p, wxID_ANY, "", wxDefaultPosition, wxSize(110, -1));
      bar->Add(day_, 0, wxRIGHT, 4);
      bar->Add(Label(p, "(YYYY-MM-DD, empty = next run day)", C_HELP), 0, wxALIGN_CENTER_VERTICAL);
    }
    else {
      bar->Add(Label(p, "Numbers for account"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 4);
      account_ = new wxChoice(p, wxID_ANY);
      for(const char *m : { "paper", "live", "dry_run" }) {
        auto it = d_.accounts.find(m);
        account_->Append(U(it == d_.accounts.end() ? m : it->second));
        modes_.push_back(m);
      }
      account_->SetSelection(0);
      if(!t_.shared) {
        for(size_t i = 0; i < modes_.size(); i++) if(modes_[i] == t_.mode) account_->SetSelection((int)i);
        account_->Disable();
      }
      account_->Bind(wxEVT_CHOICE, [this](wxCommandEvent &) { impact_user_mode_ = true; RequestImpact(); });
      bar->Add(account_, 0, wxRIGHT, 8);
      s->Add(bar, 0, wxEXPAND | wxALL, 2);
      bar = new wxBoxSizer(wxHORIZONTAL);
      bar->Add(Label(p, "Example price $"), 0, wxALIGN_CENTER_VERTICAL);
      price_ = new wxTextCtrl(p, wxID_ANY, "5.00", wxDefaultPosition, wxSize(70, -1));
      bar->Add(price_, 0, wxRIGHT, 4);
      bar->Add(Label(p, "stop $"), 0, wxALIGN_CENTER_VERTICAL);
      stop_ = new wxTextCtrl(p, wxID_ANY, "4.75", wxDefaultPosition, wxSize(70, -1));
      bar->Add(stop_, 0);
    }
    wxButton *upd = new wxButton(p, wxID_ANY, "Update");
    upd->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { RequestImpact(); });
    bar->Add(upd, 0, wxLEFT, 6);
    s->Add(bar, 0, wxEXPAND | wxALL, 2);
    if(t_.kind != "manager") {
      who_ = Label(p, "", C_BLUE);
      s->Add(who_, 0, wxEXPAND | wxLEFT | wxRIGHT, 2);
      timeline_ = new TimelineCanvas(p);
      s->Add(timeline_, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    }
    else {
      plan_ = new PlanCanvas(p);
      s->Add(plan_, 0, wxEXPAND | wxTOP | wxBOTTOM, 4);
    }
    impact_text_ = RichBox(p);
    s->Add(impact_text_, 1, wxEXPAND);
    p->SetSizer(s);
    Fill(impact_text_, { { "Open this panel to work out what the settings do (it is computed only while shown).\n", "dim" } });
  }

  void WrapAbout()
  {
    auto it = std::find_if(groups_.begin(), groups_.end(), [this](const Group *g) { return g->id == group_; });
    if(it == groups_.end()) return;
    group_about_->SetLabel(U((*it)->about));
    group_about_->Wrap(about_wrap_ > 0 ? about_wrap_ : 520);
    for(auto &r : rows_) RefreshRow(r.first);      // the label again, wrapped at the new width
    if(group_about_->GetParent()) group_about_->GetParent()->Layout();
  }

  // -- the list --
  void RefreshTree()
  {
    wxWindowUpdateLocker lock(tree_);
    std::set<std::string> open;
    for(auto &g : group_items_) if(tree_->IsExpanded(g.second)) open.insert(g.first);
    tree_->DeleteAllItems();
    key_items_.clear();
    group_items_.clear();
    item_group_.clear();
    std::string q = osaset::Lower(Trim(S(search_->GetValue())));
    for(const Group *g : groups_) {
      std::vector<const Spec *> match;
      for(const Spec &s : g->settings)
        if(q.empty() || osaset::Lower(s.key + s.label + s.help + s.impact).find(q) != std::string::npos) match.push_back(&s);
      if(match.empty()) continue;
      wxTreeListItem gi = tree_->AppendItem(tree_->GetRootItem(), U(g->name));
      group_items_[g->id] = gi;
      item_group_[gi.GetID()] = g->id;
      for(const Spec *s : match) {
        wxTreeListItem it = tree_->AppendItem(gi, U(s->label));
        key_items_[s->key] = it;
        RefreshTreeRow(s->key);
      }
      if(!q.empty() || open.count(g->id) || g->id == group_) tree_->Expand(gi);
    }
  }
  void RefreshTreeRow(const std::string &key)
  {
    auto it = key_items_.find(key);
    if(it == key_items_.end() || !spec_.count(key)) return;
    tree_->SetItemText(it->second, 1, U(Summary(spec_[key]->kind, Value(key))));
    std::string state = invalid_.count(key) ? "\xe2\x9c\x96" : IsEdited(key) ? "\xe2\x97\x8f" : overrides_.contains(key) ? "set" : "";
    tree_->SetItemText(it->second, 2, U(state));
  }
  void TreeSelect(wxTreeListItem item)
  {
    if(!item.IsOk() || in_select_) return;
    for(auto &k : key_items_) if(k.second == item) {
      std::string key = k.first, gid;
      for(const Group *g : groups_) for(const Spec &s : g->settings) if(s.key == key) gid = g->id;
      if(gid != group_) ShowGroup(gid);
      Focus(key);
      return;
    }
    auto g = item_group_.find(item.GetID());
    if(g != item_group_.end()) ShowGroup(g->second);
  }

  // -- the group form --
  struct Row {
    wxPanel *frame = nullptr;
    wxStaticText *badge = nullptr, *deflt = nullptr, *error = nullptr;
  };
  void Focus(const std::string &key)
  {
    focus_key_ = key;
    RefreshAbout(key);
    for(auto &r : rows_) {
      bool on = r.first == key, was = r.second.frame->GetBackgroundColour() == C_FOCUS;
      if(on != was) { r.second.frame->SetBackgroundColour(on ? C_FOCUS : wxNullColour); r.second.frame->Refresh(); }
    }
    auto it = rows_.find(key);
    if(it != rows_.end()) {
      int ppu = 16;
      wxPoint p = it->second.frame->GetPosition();
      int x, y;
      form_->CalcUnscrolledPosition(p.x, p.y, &x, &y);
      int vy;
      form_->GetViewStart(nullptr, &vy);
      int view_h = form_->GetClientSize().y;
      if(y < vy * ppu || y > vy * ppu + view_h - 40) form_->Scroll(-1, std::max(0, (y - 10) / ppu));
    }
  }
  void ShowGroup(const std::string &id, bool keep_scroll = false)
  {
    auto it = std::find_if(groups_.begin(), groups_.end(), [&](const Group *g) { return g->id == id; });
    if(it == groups_.end()) return;
    const Group *g = *it;
    int vy = 0;
    form_->GetViewStart(nullptr, &vy);
    wxWindowUpdateLocker lock(form_);
    group_ = id;
    group_title_->SetLabel(U(g->name));
    form_sizer_->Clear(true);
    rows_.clear();
    for(const Spec &s : g->settings) {
      Row r = MakeRow(form_, s);
      rows_[s.key] = r;
      form_sizer_->Add(r.frame, 0, wxEXPAND | wxALL, 2);
    }
    WrapAbout();
    form_->FitInside();
    form_->Layout();
    form_->Scroll(0, keep_scroll ? vy : 0);
    if(!focus_key_.empty() && rows_.count(focus_key_)) Focus(focus_key_);
  }

  Row MakeRow(wxWindow *parent, const Spec &s)
  {
    Row r;
    r.frame = new wxPanel(parent);
    wxBoxSizer *v = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *head = new wxBoxSizer(wxHORIZONTAL);
    wxStaticText *label = Label(r.frame, s.label, wxNullColour, true);
    head->Add(label, 0, wxALIGN_CENTER_VERTICAL);
    head->Add(Label(r.frame, "  " + s.key, C_GREY), 0, wxALIGN_CENTER_VERTICAL);
    head->AddStretchSpacer(1);
    // made with its longest text, so the row keeps room for any state (Tk: width 12)
    r.badge = new wxStaticText(r.frame, wxID_ANY, U("\xe2\x97\x8f set in file  "), wxDefaultPosition, wxDefaultSize,
                               wxST_NO_AUTORESIZE | wxALIGN_RIGHT);
    head->Add(r.badge, 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 8);
    wxButton *reset = new wxButton(r.frame, wxID_ANY, "Reset to default", wxDefaultPosition, wxDefaultSize, wxBU_EXACTFIT);
    std::string key = s.key;
    reset->Bind(wxEVT_BUTTON, [this, key](wxCommandEvent &) { CallAfter([this, key]() { ResetKey(key); }); });
    head->Add(reset, 0);
    v->Add(head, 0, wxEXPAND);
    wxBoxSizer *body = new wxBoxSizer(wxHORIZONTAL);
    bool wide = s.kind == "windows" || s.kind == "anchors" || s.kind == "profiles" || s.kind == "args" || s.kind == "json"
             || s.kind == "profile_minutes" || s.kind == "profile_order" || s.kind == "dates";
    wxWindow *ed = MakeEditor(r.frame, s);
    body->Add(ed, wide ? 1 : 0, wxEXPAND);
    if(!s.unit.empty()) body->Add(Label(r.frame, s.unit), 0, wxALIGN_CENTER_VERTICAL | wxLEFT, 4);
    v->Add(body, 0, wxEXPAND | wxTOP, 2);
    r.deflt = Label(r.frame, "", C_HELP);
    v->Add(r.deflt, 0, wxEXPAND);
    r.error = Label(r.frame, "", C_ERR);
    v->Add(r.error, 0, wxEXPAND);
    r.frame->SetSizer(v);
    auto focus = [this, key](wxMouseEvent &e) { Focus(key); e.Skip(); };
    r.frame->Bind(wxEVT_LEFT_DOWN, focus);
    label->Bind(wxEVT_LEFT_DOWN, focus);
    RefreshRow(s.key, &r);
    return r;
  }

  void FocusOnChildren(wxWindow *w, const std::string &key)
  {
    w->Bind(wxEVT_SET_FOCUS, [this, key](wxFocusEvent &e) { if(focus_key_ != key) Focus(key); e.Skip(); });
    for(wxWindow *c : w->GetChildren()) FocusOnChildren(c, key);
  }

  wxWindow *MakeEditor(wxWindow *parent, const Spec &s)
  {
    std::string key = s.key, kind = s.kind;
    ojson value = Value(key);
    const ojson &known = d_.analyzer_options;
    wxWindow *w = nullptr;
    if(kind == "bool") {
      wxCheckBox *c = new wxCheckBox(parent, wxID_ANY, "on");
      c->SetValue(value.is_boolean() && value.get<bool>());
      c->Bind(wxEVT_CHECKBOX, [this, key, c](wxCommandEvent &) { SetValue(key, c->GetValue()); });
      w = c;
    }
    else if(kind == "choice") {
      wxChoice *c = new wxChoice(parent, wxID_ANY);
      for(const std::string &x : s.choices) c->Append(U(x));
      if(value.is_string()) c->SetStringSelection(U(value.get<std::string>()));
      c->Bind(wxEVT_CHOICE, [this, key, c](wxCommandEvent &) { SetValue(key, S(c->GetStringSelection())); });
      w = c;
    }
    else if(kind == "float" || kind == "int" || kind == "time" || kind == "date" || kind == "symbols" || kind == "text"
            || kind == "ints" || kind == "sessions") {
      wxPanel *p = new wxPanel(parent);
      wxBoxSizer *h = new wxBoxSizer(wxHORIZONTAL);
      int chars = kind == "symbols" || kind == "text" ? 50 : kind == "ints" || kind == "sessions" ? 30 : kind == "time" ? 8 : 14;
      wxTextCtrl *t = new wxTextCtrl(p, wxID_ANY, U(ToText(kind, value)));
      t->SetMinSize(wxSize(t->GetCharWidth() * chars + 16, -1));
      h->Add(t, kind == "symbols" || kind == "text" ? 1 : 0);
      t->Bind(wxEVT_TEXT, [this, key, kind, t](wxCommandEvent &) { Typed(key, kind, S(t->GetValue())); });
      if(kind == "float" || kind == "int") {
        wxSpinButton *sb = new wxSpinButton(p, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_VERTICAL | wxSP_ARROW_KEYS);
        sb->SetRange(-1000000, 1000000);
        sb->SetValue(0);
        const Spec *sp = &s;
        auto step = [this, key, kind, t, sp, sb](int dir) {
          ojson cur;
          std::string err;
          double v = FromText(kind, S(t->GetValue()), cur, err) ? cur.get<double>() : (Value(key).is_number() ? Value(key).get<double>() : 0);
          double inc = kind == "int" ? 1 : StepFor(ojson(v));
          v += dir * inc;
          if(sp->has_min) v = std::max(v, sp->min);
          if(sp->has_max) v = std::min(v, sp->max);
          if(kind == "int") v = std::round(v);
          else v = std::round(v * 1e9) / 1e9;
          t->ChangeValue(U(kind == "int" ? std::to_string((long long)v) : FormatG(v)));
          Typed(key, kind, S(t->GetValue()));
          sb->SetValue(0);
        };
        sb->Bind(wxEVT_SPIN_UP, [step](wxSpinEvent &) { step(1); });
        sb->Bind(wxEVT_SPIN_DOWN, [step](wxSpinEvent &) { step(-1); });
        h->Add(sb, 0, wxLEFT, 2);
      }
      p->SetSizer(h);
      w = p;
    }
    else if(kind == "weekdays") {
      wxPanel *p = new wxPanel(parent);
      wxBoxSizer *h = new wxBoxSizer(wxHORIZONTAL);
      auto boxes = std::make_shared<std::vector<wxCheckBox *>>();
      std::set<int64_t> on;
      if(value.is_array()) for(const auto &d : value) if(d.is_number_integer()) on.insert(d.get<int64_t>());
      for(int i = 0; i < 7; i++) {
        wxCheckBox *c = new wxCheckBox(p, wxID_ANY, WEEKDAY_NAMES[i]);
        c->SetValue(on.count(i) > 0);
        boxes->push_back(c);
        h->Add(c, 0, wxRIGHT, 6);
        c->Bind(wxEVT_CHECKBOX, [this, key, boxes](wxCommandEvent &) {
          ojson days = ojson::array();
          for(int j = 0; j < 7; j++) if((*boxes)[j]->GetValue()) days.push_back(j);
          SetValue(key, days);
        });
      }
      p->SetSizer(h);
      w = p;
    }
    else if(kind == "ratings" || kind == "checks") {
      // one box per item (catalog NEWS_RATINGS / TECH_CHECKS order), the value = the checked ones in that order
      wxPanel *p = new wxPanel(parent);
      wxBoxSizer *h = new wxBoxSizer(wxHORIZONTAL);
      auto boxes = std::make_shared<std::vector<std::pair<std::string, wxCheckBox *>>>();
      std::set<std::string> on;
      if(value.is_array()) for(const auto &r : value) if(r.is_string()) on.insert(r.get<std::string>());
      auto items = d_.kind_lists.find(kind);
      for(const std::string &r : items == d_.kind_lists.end() ? std::vector<std::string>() : items->second) {
        wxCheckBox *c = new wxCheckBox(p, wxID_ANY, U(r));
        c->SetValue(on.count(r) > 0);
        boxes->push_back({ r, c });
        h->Add(c, 0, wxRIGHT, 6);
        c->Bind(wxEVT_CHECKBOX, [this, key, boxes](wxCommandEvent &) {
          ojson list = ojson::array();
          for(auto &b : *boxes) if(b.second->GetValue()) list.push_back(b.first);
          SetValue(key, list);
        });
      }
      p->SetSizer(h);
      w = p;
    }
    else if(kind == "json") {
      // the Tk window's json editor: json.dumps(value, indent=1); the setting's own rules (catalog.json_check) are
      // the service's check (the Checks panel and the save)
      wxTextCtrl *t = new wxTextCtrl(parent, wxID_ANY, U(PyDumps(value, 1)), wxDefaultPosition, wxSize(-1, 160),
                                     wxTE_MULTILINE | wxHSCROLL);
      t->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
      t->Bind(wxEVT_TEXT, [this, key, t](wxCommandEvent &) {
        std::string text = Trim(S(t->GetValue()));
        ojson v = ojson::parse(text.empty() ? std::string("{}") : text, nullptr, false);
        if(v.is_discarded()) { SetInvalid(key, "not valid JSON"); return; }
        if(!Same(v, Value(key)) || invalid_.count(key)) SetValue(key, v);
      });
      w = t;
    }
    else if(kind == "dates") {
      wxPanel *p = new wxPanel(parent);
      wxBoxSizer *h = new wxBoxSizer(wxHORIZONTAL);
      std::string text;
      for(const std::string &x : Strings(value)) text += (text.empty() ? "" : "\n") + x;
      wxTextCtrl *t = new wxTextCtrl(p, wxID_ANY, U(text), wxDefaultPosition, wxSize(140, 100), wxTE_MULTILINE);
      h->Add(t, 0);
      h->Add(Label(p, "One date per line (YYYY-MM-DD).\nSorted when saved.", C_HELP), 0, wxLEFT, 6);
      t->Bind(wxEVT_TEXT, [this, key, t](wxCommandEvent &) {
        std::string all = S(t->GetValue());
        std::replace(all.begin(), all.end(), ',', '\n');
        std::vector<std::string> items, bad;
        size_t a = 0;
        while(a <= all.size()) {
          size_t b = all.find('\n', a);
          if(b == std::string::npos) b = all.size();
          std::string x = Trim(all.substr(a, b - a));
          if(!x.empty()) { items.push_back(x); if(!IsDate(x)) bad.push_back(x); }
          a = b + 1;
        }
        if(!bad.empty()) {
          std::string msg = "not a date YYYY-MM-DD: ";
          for(size_t i = 0; i < bad.size(); i++) msg += (i ? ", " : "") + bad[i];
          SetInvalid(key, msg);
          return;
        }
        if(items == Strings(Value(key)) && !invalid_.count(key)) return;
        std::set<std::string> sorted(items.begin(), items.end());
        ojson out = ojson::array();
        for(const std::string &x : sorted) out.push_back(x);
        SetValue(key, out);
      });
      p->SetSizer(h);
      w = p;
    }
    else if(kind == "windows") {
      ojson rows = value.is_array() ? value : ojson::array();
      w = new TableEditor(parent, { { "from", "time", 70 }, { "to", "time", 70 }, { "every N min", "int", 100 } }, rows,
                          [this, key](const ojson &r) { SetValue(key, r); }, 7,
                          "Runs start at from, from + N, ... up to (not at) to. US Eastern.", known);
    }
    else if(kind == "anchors") {
      ojson rows = ojson::array();
      if(value.is_array()) for(const auto &a : value) {
        if(!a.is_object()) continue;
        rows.push_back({ a.value("name", ojson()), a.value("at", ojson()), a.value("finish_before", false),
                         a.value("preempt", false), a.contains("publish_within_min") ? a["publish_within_min"] : ojson() });
      }
      w = new TableEditor(parent, { { "name", "text", 120 }, { "at", "time", 60 }, { "finish_before", "bool", 100 },
                                    { "preempt", "bool", 70 }, { "publish_within_min", "nint", 130 } }, rows,
                          [this, key](const ojson &r) {
                            ojson out = ojson::array();
                            for(const auto &x : r)
                              out.push_back({ { "name", x[0] }, { "at", x[1] }, { "finish_before", x[2] }, { "preempt", x[3] },
                                              { "publish_within_min", x[4] } });
                            SetValue(key, out);
                          }, 4,
                          "finish_before: earlier runs end before 'at'. preempt: a run still going is stopped. "
                          "publish_within_min: empty = the richest profile.", known);
    }
    else if(kind == "profiles") {
      ojson rows = ojson::array();
      if(value.is_object()) for(auto it = value.begin(); it != value.end(); ++it) rows.push_back({ it.key(), it.value() });
      w = new TableEditor(parent, { { "profile", "text", 90 }, { "analyzer options", "args", 380 } }, rows,
                          [this, key](const ojson &r) {
                            ojson out = ojson::object();
                            for(const auto &x : r) out[x[0].get<std::string>()] = x[1];
                            SetValue(key, out);
                          }, 4,
                          "Options added to run_osa_sip_model.sh's defaults for runs of this profile. "
                          "Pick an option to see what it does.", known);
    }
    else if(kind == "profile_order") {
      ojson rows = ojson::array();
      for(const std::string &p : Strings(value)) rows.push_back({ p });
      w = new TableEditor(parent, { { "profile", "choice:profiles", 140 } }, rows,
                          [this, key](const ojson &r) {
                            ojson out = ojson::array();
                            for(const auto &x : r) out.push_back(x[0]);
                            SetValue(key, out);
                          }, 4, "Richest first. Use Up / Down to change the order.", known,
                          [this]() {
                            std::vector<std::string> out;
                            ojson p = Value("profiles");
                            if(p.is_object()) for(auto it = p.begin(); it != p.end(); ++it) out.push_back(it.key());
                            return out;
                          });
    }
    else if(kind == "profile_minutes") {
      ojson rows = ojson::array();
      if(value.is_object()) for(auto it = value.begin(); it != value.end(); ++it) rows.push_back({ it.key(), it.value() });
      w = new TableEditor(parent, { { "profile", "text", 100 }, { "minutes", "float", 90 } }, rows,
                          [this, key](const ojson &r) {
                            ojson out = ojson::object();
                            for(const auto &x : r) out[x[0].get<std::string>()] = x[1];
                            SetValue(key, out);
                          }, 4, "", known);
    }
    else if(kind == "args") {
      w = new ArgsEditor(parent, known, value, [this, key](const ojson &v) { SetValue(key, v); });
    }
    else w = Label(parent, PyDumps(value));
    FocusOnChildren(w, key);
    return w;
  }

  void Typed(const std::string &key, const std::string &kind, const std::string &text)
  {
    if(text == ToText(kind, Value(key)) && !invalid_.count(key)) return;
    ojson v;
    std::string err;
    if(!FromText(kind, text, v, err)) { SetInvalid(key, err); return; }
    const Spec *s = spec_[key];
    std::string range = RangeError(*s, v);
    SetValue(key, v);
    if(!range.empty()) {      // kept (the service's check refuses the save), shown at once
      auto r = rows_.find(key);
      if(r != rows_.end()) r->second.error->SetLabel(U(range));
    }
  }

  void RefreshRow(const std::string &key, Row *row = nullptr)
  {
    Row *r = row;
    if(!r) { auto it = rows_.find(key); if(it == rows_.end()) return; r = &it->second; }
    const Spec *s = spec_[key];
    ojson d = t_.defaults.contains(key) ? t_.defaults[key] : ojson();
    ojson saved = saved_eff_.contains(key) ? saved_eff_[key] : ojson();
    std::string text = "Default " + Summary(s->kind, d);
    if(!Same(saved, d)) text += "  \xc2\xb7  saved " + Summary(s->kind, saved);
    if(!s->live.empty() && t_.shared) text += "  \xc2\xb7  live mode uses " + s->live + " instead";
    r->deflt->SetLabel(U(text));
    r->deflt->Wrap(std::max(200, (about_wrap_ > 0 ? about_wrap_ : 520) - 20));
    if(invalid_.count(key)) { r->badge->SetLabel("not valid"); r->badge->SetForegroundColour(C_ERR); }
    else if(IsEdited(key)) { r->badge->SetLabel(U("\xe2\x97\x8f edited")); r->badge->SetForegroundColour(C_WARN); }
    else if(overrides_.contains(key)) { r->badge->SetLabel("set in file"); r->badge->SetForegroundColour(C_BLUE); }
    else { r->badge->SetLabel("default"); r->badge->SetForegroundColour(C_GREY); }
    std::string err = invalid_.count(key) ? invalid_[key] : "";
    if(err.empty() && Value(key).is_number()) err = RangeError(*s, Value(key));
    r->error->SetLabel(U(err));
    r->frame->Layout();
  }

  // -- right panels --
  void RefreshAbout(const std::string &key)
  {
    if(!built_ || !spec_.count(key)) return;
    const Spec &s = *spec_[key];
    std::vector<Part> p = { { s.label + "\n", "h" }, { s.key, "dim" },
                            { "   (" + s.kind + (s.unit.empty() ? "" : ", " + s.unit) + ")\n\n", "dim" },
                            { "What it is\n", "b" }, { s.help + "\n\n", nullptr } };
    if(!s.impact.empty()) { p.push_back({ "What changing it does\n", "b" }); p.push_back({ s.impact + "\n\n", nullptr }); }
    if(!s.caution.empty()) { p.push_back({ "Careful: ", "warn" }); p.push_back({ s.caution + "\n\n", "warn" }); }
    if(!s.live.empty() && t_.shared) p.push_back({ "Live mode replaces it with " + s.live + ".\n\n", "dim" });
    std::vector<std::string> rng;
    if(s.has_min) rng.push_back("lowest " + FormatG(s.min));
    if(s.has_max) rng.push_back("highest " + FormatG(s.max));
    if(!s.choices.empty()) {
      std::string c = "one of ";
      for(size_t i = 0; i < s.choices.size(); i++) c += (i ? ", " : "") + s.choices[i];
      rng.push_back(c);
    }
    if(!rng.empty()) {
      std::string a = "Allowed: ";
      for(size_t i = 0; i < rng.size(); i++) a += (i ? ", " : "") + rng[i];
      p.push_back({ a + "\n", "dim" });
    }
    p.push_back({ "Default: ", "b" });
    p.push_back({ Summary(s.kind, t_.defaults.contains(key) ? t_.defaults[key] : ojson(), true) + "\n", nullptr });
    p.push_back({ "Saved:   ", "b" });
    p.push_back({ Summary(s.kind, saved_eff_.contains(key) ? saved_eff_[key] : ojson(), true) + "\n", nullptr });
    p.push_back({ "Now:     ", "b" });
    p.push_back({ Summary(s.kind, Value(key), true) + "\n", IsEdited(key) ? "new" : nullptr });
    if(invalid_.count(key)) p.push_back({ "\n" + invalid_[key] + "\n", "err" });
    Fill(about_, p);
  }

  void RefreshPending()
  {
    if(!built_) return;
    std::vector<Change> changes = Diff(saved_eff_, eff_);
    std::vector<Part> p;
    if(!invalid_.empty()) {
      p.push_back({ "Not valid (fix before saving)\n", "err" });
      for(auto &i : invalid_) p.push_back({ "  " + i.first + ": " + i.second + "\n", "err" });
      p.push_back({ "\n", nullptr });
    }
    if(changes.empty() && invalid_.empty()) p.push_back({ "No edits. The settings match the file on disk.\n", "dim" });
    for(const Change &c : changes) {
      const Spec *s = spec_.count(c.key) ? spec_[c.key] : nullptr;
      std::string kind = s ? s->kind : "";
      p.push_back({ s ? s->label : c.key, "b" });
      p.push_back({ "  " + c.key + "\n", "dim" });
      p.push_back({ "   " + Summary(kind, c.old_v, true) + "  \xe2\x86\x92  ", nullptr });
      p.push_back({ Summary(kind, c.new_v, true) + "\n", "new" });
    }
    std::string resets;
    for(auto it = loaded_.overrides.begin(); it != loaded_.overrides.end(); ++it)
      if(!overrides_.contains(it.key())) resets += (resets.empty() ? "" : ", ") + it.key();
    if(!resets.empty()) p.push_back({ "\nBack to the default (removed from the file): " + resets + "\n", "dim" });
    Fill(pending_, p);
    // the file a save writes (the service's text replaces it when its check answers: the same text)
    Fill(preview_, { { Render(t_, overrides_, loaded_.comments), "mono" } });
  }

  void RefreshBanner()
  {
    std::string text = t_.title + ": " + t_.path + (d_.live_paths ? "   (LIVE)" : "");
    wxColour colour = d_.live_paths ? C_ERR : C_BLUE;
    const ojson &st = host_->Status();
    if(t_.kind == "trader" || t_.kind == "account") {
      std::string running;
      if(st.contains("cron_modes")) for(const auto &m : st["cron_modes"]) {
        std::string mode = m.get<std::string>();
        auto it = d_.accounts.find(mode);
        running += (running.empty() ? "" : ", ") + (it == d_.accounts.end() ? mode : it->second);
      }
      if(!st.contains("cron_modes")) running = "(reading the crontab...)";
      else if(running.empty()) running = "no account";
      if(t_.shared)
        text += "\nUsed by every account. Trading now from the crontab: " + running + ". Live replaces the live_* limits and the goal with its own.";
      else if(t_.mode == "live")
        text += "\nRead ONLY by the live trader: real money. Trading now from the crontab: " + running + ".";
      else
        text += "\nRead only by the paper (and dry run) trader. Trading now from the crontab: " + running + ".";
      colour = t_.mode == "live" ? C_ERR : C_BLUE;
      if(who_) {
        std::string who = t_.shared ? (st.contains("who_reads") ? st["who_reads"].get<std::string>() : "") : ApplyNote();
        who_->SetLabel(U(who));
        who_->Wrap(std::max(300, impact_page_ ? impact_page_->GetClientSize().x - 20 : 500));
      }
      if(account_ && t_.shared && !impact_user_mode_ && st.contains("cron_modes")) {   // the crontab's first account
        for(const auto &m : st["cron_modes"]) {
          auto f = std::find(modes_.begin(), modes_.end(), m.get<std::string>());
          if(f != modes_.end()) { account_->SetSelection((int)(f - modes_.begin())); break; }
        }
      }
    }
    else if(t_.kind == "api") {
      text += t_.implemented ? "\nRead by the paper AND the live trader each time a run connects to this API."
                             : "\nA framework in the API stack, not built yet: no trading through it until its broker code is written.";
      colour = t_.implemented ? C_ERR : C_DIM;
    }
    banner_->SetLabel(U(text));
    banner_->SetForegroundColour(colour);
    std::vector<std::string> notes;
    if(!loaded_.error.empty()) notes.push_back("\xe2\x9a\xa0 " + loaded_.error);
    if(!loaded_.exists) notes.push_back("The file does not exist yet: every setting is at its default. Saving creates it.");
    if(ChangedOutside())
      notes.push_back("\xe2\x9a\xa0 The file was changed outside this window since its last recorded save "
                      "(the change history doesn't have that edit).");
    std::string n;
    for(size_t i = 0; i < notes.size(); i++) n += (i ? "\n" : "") + notes[i];
    notice_->SetLabel(U(n));
    Layout();
  }

  bool ChangedOutside() const
  {
    // ChangeStore.changed_outside: the newest of the last 50 records of this tab, for this file
    std::vector<ojson> h = ReadHistory(d_.store_log);
    int seen = 0;
    for(const ojson &r : h) {
      if(r.value("target", std::string()) != t_.name) continue;
      if(++seen > 50) break;
      if(r.value("file", std::string()) != t_.path) continue;
      return r.value("sha_after", std::string()) != loaded_.sha;
    }
    return false;
  }

  void RefreshAll()
  {
    RefreshTree();
    RefreshPending();
    RefreshAbout(!focus_key_.empty() ? focus_key_ : (!specs_.empty() ? specs_[0]->key : ""));
    RefreshBanner();
    Fill(checks_, { { "Checking with the programs' own rules...\n", "dim" } });
    impact_stale_ = true;
    if(ImpactVisible()) RequestImpact();
    host_->RefreshStatus();
  }

  // -- the service --
  void RequestCheck()
  {
    if(!built_) return;
    long gen = ++check_gen_;
    if(!invalid_.empty()) {
      std::vector<Part> p = { { "Not valid (fix before saving)\n", "err" } };
      for(auto &i : invalid_) p.push_back({ "  " + i.first + ": " + i.second + "\n", "err" });
      Fill(checks_, p);
      right_->SetPageText(PageIndex(checks_), "Checks: not valid");
      return;
    }
    ojson req = { { "cmd", "check" }, { "target", t_.name }, { "overrides", overrides_ } };
    host_->Ask(false, req, [this, gen](const ojson &a) {
      if(gen != check_gen_) return;           // an older edit's answer
      std::vector<Part> p;
      if(!a.value("ok", false)) {
        p.push_back({ "The checks could not run: " + a.value("error", std::string()) + "\n", "err" });
        Fill(checks_, p);
        right_->SetPageText(PageIndex(checks_), "Checks: not run");
        return;
      }
      std::vector<std::string> errors = Strings(a["errors"]), warnings = Strings(a["warnings"]);
      if(errors.empty() && warnings.empty()) p.push_back({ "The edited settings pass every check the programs make.\n", "new" });
      if(!errors.empty()) {
        p.push_back({ "Not valid: a save is refused\n", "err" });
        for(auto &e : errors) p.push_back({ "  \xe2\x80\xa2 " + e + "\n", "err" });
      }
      if(!warnings.empty()) {
        p.push_back({ (errors.empty() ? "" : "\n") + std::string("Warnings\n"), "h" });
        for(auto &w : warnings) p.push_back({ "  \xe2\x80\xa2 " + w + "\n", "warn" });
      }
      p.push_back({ "\nThe same checks as a save and as the programs reading the file (the settings service, updated "
                    "after every edit).\n", "dim" });
      Fill(checks_, p);
      right_->SetPageText(PageIndex(checks_), errors.empty() ? (warnings.empty() ? "Checks" : "Checks: warnings") : "Checks: not valid");
      if(a.contains("text") && a["text"].is_string()) Fill(preview_, { { a["text"].get<std::string>(), "mono" } });
      Mark(("check answered: " + t_.name).c_str());
    });
  }
  int PageIndex(wxWindow *page) const
  {
    for(size_t i = 0; i < right_->GetPageCount(); i++) if(right_->GetPage(i) == page) return (int)i;
    return 0;
  }
  bool ImpactVisible() const
  {
    return built_ && impact_page_ && right_->GetCurrentPage() == impact_page_ && IsShownOnScreen();
  }
  std::string Mode() const
  {
    if(!t_.shared) return t_.mode;
    int i = account_ ? account_->GetSelection() : 0;
    return i >= 0 && i < (int)modes_.size() ? modes_[i] : "paper";
  }
  ojson ImpactRequest() const
  {
    ojson req = { { "cmd", "impact" }, { "target", t_.name }, { "saved", loaded_.overrides }, { "edited", overrides_ } };
    if(t_.kind == "manager") req["day"] = day_ ? S(day_->GetValue()) : "";
    else {
      double price = 5.0, stop = 4.75;
      std::string e;
      ojson v;
      if(price_ && FromText("float", S(price_->GetValue()), v, e)) price = v.get<double>();
      if(stop_ && FromText("float", S(stop_->GetValue()), v, e)) stop = v.get<double>();
      req["price"] = price;
      req["stop"] = stop;
      req["mode"] = Mode();
    }
    return req;
  }
  void RequestImpact()
  {
    if(!impact_page_) return;
    impact_stale_ = false;
    if(!invalid_.empty()) {
      Fill(impact_text_, { { t_.kind == "manager" ? "Fix the settings marked not valid to see the day plan.\n"
                                                  : "Fix the settings marked not valid to see their impact.\n", "err" } });
      return;
    }
    long gen = ++impact_gen_;
    if(t_.kind == "manager") Fill(impact_text_, { { "Simulating the day of SIP runs...\n", "dim" } });
    host_->Ask(true, ImpactRequest(), [this, gen](const ojson &a) {
      if(gen != impact_gen_) return;
      ShowImpact(a);
      Mark(("impact answered: " + t_.name).c_str());
    });
  }
  void ShowImpact(const ojson &a)
  {
    if(!a.value("ok", false)) { Fill(impact_text_, { { "Impact not available: " + a.value("error", std::string()) + "\n", "err" } }); return; }
    if(a.contains("error")) { Fill(impact_text_, { { a["error"].get<std::string>() + "\n", "err" } }); return; }
    std::vector<Part> p;
    if(t_.kind == "manager") {
      if(a.contains("invalid")) {
        p.push_back({ "Not valid, so there is no day plan:\n", "err" });
        for(auto &e : Strings(a["invalid"])) p.push_back({ "  \xe2\x80\xa2 " + e + "\n", "err" });
        Fill(impact_text_, p);
        plan_->Clear();
        return;
      }
      p = { { "Simulated day of SIP runs", "h" }, { "   (saved \xe2\x86\x92 edited where they differ)\n\n", "dim" } };
      AddRows(p, a["rows"], "MISSED", "err");
      p.push_back({ "\nRun times come from the manager's run history (", "dim" });
      p.push_back({ a.value("history_file", std::string()), "dim" });
      p.push_back({ "), the same estimates the manager uses. Edited runs:\n\n", "dim" });
      p.push_back({ a.value("runs_text", std::string()) + "\n", "mono" });
      Fill(impact_text_, p);
      std::vector<std::pair<std::string, std::vector<PlanCanvas::Run>>> rows;
      for(const char *side : { "runs_saved", "runs_edited" }) {
        std::vector<PlanCanvas::Run> runs;
        for(const auto &r : a.value(side, ojson::array()))
          runs.push_back({ r.value("start", 0.0), r.value("end", 0.0), r.value("profile", std::string()), r.value("stopped", false) });
        rows.push_back({ std::string(side) == "runs_saved" ? "saved" : "edited", runs });
      }
      std::vector<std::pair<std::string, std::string>> anchors;
      for(const auto &x : a.value("anchors", ojson::array())) anchors.push_back({ x[0].get<std::string>(), x[1].get<std::string>() });
      plan_->Set(rows, anchors, Strings(a.value("profile_order", ojson::array())));
      return;
    }
    std::string mode = a.value("mode", std::string("paper"));
    auto acc = d_.accounts.find(mode);
    p = { { "What these settings do for the " + (acc == d_.accounts.end() ? mode : acc->second) + " account", "h" },
          { "   (saved \xe2\x86\x92 edited where they differ)\n", "dim" },
          { "Ledger read (read-only): " + a.value("ledger_dir", std::string()) + "\n", "dim" } };
    if(mode == "live" && t_.shared) p.push_back({ "Live numbers apply the live_* limits and the live goal over the shared settings.\n", "warn" });
    else if(mode == "live")
      p.push_back({ "Live always trades full size in every session with positions by market conditions, never more "
                    "exposure than its positions at full size.\n", "warn" });
    AddRows(p, a["rows"], "", "warn");
    p.push_back({ "\nAGBRF reads the past ledgers of the chosen mode (read-only). The example trade sizes one full position "
                  "the way the trader does: the smaller of risk / (price - stop) and position cost / price, with AGBRF's "
                  "risk for today.\n", "dim" });
    Fill(impact_text_, p);
    std::vector<std::pair<std::string, std::vector<TimelineCanvas::Seg>>> rows;
    for(const char *side : { "timeline_saved", "timeline_edited" }) {
      if(!a.contains(side) || !a[side].is_array()) continue;
      std::vector<TimelineCanvas::Seg> segs;
      for(const auto &r : a[side]) segs.push_back({ r[0].get<std::string>(), r[3].get<std::string>(), r[1].get<double>(), r[2].get<double>() });
      rows.push_back({ std::string(side) == "timeline_saved" ? "saved" : "edited", segs });
    }
    timeline_->Set(rows);
  }
  // [label, saved text, edited text, changed, flag]; a new section where the label's first word changes
  void AddRows(std::vector<Part> &p, const ojson &rows, const char *, const char *flag_tag)
  {
    std::string section;
    bool trader = t_.kind != "manager";
    for(const auto &r : rows) {
      std::string k = r[0].get<std::string>();
      if(trader) {
        size_t c = k.find(':');
        std::string head = c != std::string::npos ? k.substr(0, c) : k.substr(0, k.find(' '));
        if(head != section) { section = head; p.push_back({ "\n", nullptr }); }
      }
      if(r[3].get<bool>()) {
        p.push_back({ k + ": ", "b" });
        p.push_back({ r[1].get<std::string>() + " \xe2\x86\x92 ", "dim" });
        p.push_back({ r[2].get<std::string>() + "\n", "new" });
      }
      else {
        p.push_back({ k + ": ", nullptr });
        p.push_back({ r[2].get<std::string>() + "\n", r[4].get<bool>() ? flag_tag : nullptr });
      }
    }
  }

  // -- actions --
  void CheckNow()
  {
    std::vector<std::string> errors;
    for(auto &i : invalid_) errors.push_back(i.first + ": " + i.second);
    if(!errors.empty()) {
      std::string t = "Not valid:\n\n";
      for(auto &e : errors) t += "\xe2\x80\xa2 " + e + "\n";
      osamon::Tell(this, "Check", U(t), osamon::MsgKind::error);
      return;
    }
    ojson req = { { "cmd", "check" }, { "target", t_.name }, { "overrides", overrides_ } };
    wxBeginBusyCursor();
    host_->Ask(false, req, [this](const ojson &a) {
      wxEndBusyCursor();
      if(!a.value("ok", false)) { osamon::Tell(this, "Check", "The check could not run: " + U(a.value("error", std::string())), osamon::MsgKind::error); return; }
      std::vector<std::string> e = Strings(a["errors"]), w = Strings(a["warnings"]);
      if(!e.empty()) {
        std::string t = "Not valid:\n\n";
        for(auto &x : e) t += "\xe2\x80\xa2 " + x + "\n";
        osamon::Tell(this, "Check", U(t), osamon::MsgKind::error);
      }
      else if(!w.empty()) {
        std::string t = "Valid, with warnings:\n\n";
        for(auto &x : w) t += "\xe2\x80\xa2 " + x + "\n";
        osamon::Tell(this, "Check", U(t), osamon::MsgKind::warning);
      }
      else osamon::Tell(this, "Check", "The settings are valid.");
    });
  }

  void Discard()
  {
    int n = Unsaved();
    if(n && !osamon::Ask(this, "Discard edits", wxString::Format("Discard %d edit(s)?", n), "Discard")) return;
    overrides_ = loaded_.overrides;
    invalid_.clear();
    Recompute(false);
    ShowGroup(group_);
    RefreshAll();
    RequestCheck();
  }

  void Save()
  {
    if(!invalid_.empty()) {
      std::string t = "Fix the settings marked not valid first:\n\n";
      for(auto &i : invalid_) t += "\xe2\x80\xa2 " + i.first + ": " + i.second + "\n";
      osamon::Tell(this, "Save", U(t), osamon::MsgKind::error);
      return;
    }
    std::vector<Change> changes = Diff(saved_eff_, eff_);
    std::vector<Change> set_changes = Diff(loaded_.overrides, overrides_);
    if(changes.empty() && set_changes.empty() && loaded_.exists) { osamon::Tell(this, "Save", "Nothing to save: no edits."); return; }
    ojson req = { { "cmd", "check" }, { "target", t_.name }, { "overrides", overrides_ } };
    ojson saving = overrides_;
    std::string sha = loaded_.sha;
    wxBeginBusyCursor();
    host_->Ask(false, req, [this, changes, set_changes, saving, sha](const ojson &a) {
      wxEndBusyCursor();
      if(!a.value("ok", false)) {
        osamon::Tell(this, "Save", "The checks could not run, so nothing was saved: " + U(a.value("error", std::string())), osamon::MsgKind::error);
        return;
      }
      bool impact = impact_page_ != nullptr;
      SaveDialog dlg(this, d_, t_, changes, set_changes, Strings(a["errors"]), Strings(a["warnings"]), ApplyNote(), impact);
      auto open = std::make_shared<bool>(true);
      if(impact) {
        host_->Ask(true, ImpactRequest(), [&dlg, open](const ojson &x) {
          if(!*open) return;
          if(!x.value("ok", false) || x.contains("error")) dlg.SetImpact(ojson(), "");
          else dlg.SetImpact(x.value("compare", ojson::array()), "");
        });
      }
      int rc = dlg.ShowModal();
      *open = false;
      if(rc != wxID_OK) return;
      ojson s = { { "cmd", "save" }, { "target", t_.name }, { "overrides", saving }, { "note", dlg.note }, { "expected_sha", sha } };
      wxBeginBusyCursor();
      host_->Ask(false, s, [this](const ojson &x) { wxEndBusyCursor(); AfterSave(x); });
    });
  }

  void AfterSave(const ojson &a)
  {
    if(!a.value("ok", false)) { osamon::Tell(this, "Not saved", U(a.value("error", std::string())), osamon::MsgKind::error); return; }
    if(!a.value("saved", false)) { osamon::Tell(this, "Not saved", U(a.value("reason", std::string())), osamon::MsgKind::error); return; }
    loaded_ = ReadSettingsFile(t_.path, t_.kind == "trader" || t_.kind == "account");
    overrides_ = loaded_.overrides;
    invalid_.clear();
    Recompute(true);
    ShowGroup(group_, true);
    RefreshAll();
    RequestCheck();
    host_->HistoryChanged();
    const ojson &rec = a["record"];
    std::string backup = rec.value("backup", std::string());
    std::string msg = "Saved " + t_.path + "\n\nBackup of the old file: " + (backup.empty() ? "(none: new file)" : backup) +
                      "\nChange recorded in " + a.value("log", d_.store_log) + "\n\n" + a.value("apply_note", ApplyNote());
    osamon::Tell(this, "Saved", U(msg));
    if(t_.kind == "manager" &&
       osamon::Ask(this, "Reload the SIP manager", "Tell the running SIP manager to reload its settings now?\n\n"
                   "(No: it keeps the old settings until the next reload or restart.)", "Reload", "No"))
      ReloadManager();
    if(t_.kind == "news" &&
       osamon::Ask(this, "Reload the news manager", "Tell the running news manager to reload its settings now?\n\n"
                   "(No: it keeps the old settings until the next reload or restart.)", "Reload", "No"))
      ReloadNewsManager();
  }

  // osa_news_manager.sh reload (the Tk window's NewsTab.reload_news_manager)
  void ReloadNewsManager()
  {
    std::string script = host_->OsaHome() + "/automate/osa_news_manager.sh";
    wxArrayString out, err;
    wxBusyCursor busy;
    long rc = wxExecute("'" + U(script) + "' reload", out, err, wxEXEC_SYNC);
    std::string text;
    for(auto &l : out) text += S(l) + "\n";
    for(auto &l : err) text += S(l) + "\n";
    text = Trim(text);
    if(text.empty()) text = "exit " + std::to_string(rc);
    osamon::Tell(this, "News manager", U(text));
  }

  void ReloadManager()
  {
    std::string script = host_->OsaHome() + "/automate/osa_sip_manager.sh";
    wxExecuteEnv env;
    wxGetEnvMap(&env.env);
    env.env["OSA_SIP_MANAGER_DIR"] = U(d_.manager_dir);
    wxArrayString out, err;
    wxBusyCursor busy;
    long rc = wxExecute("'" + U(script) + "' reload", out, err, wxEXEC_SYNC, &env);
    std::string text;
    for(auto &l : out) text += S(l) + "\n";
    for(auto &l : err) text += S(l) + "\n";
    text = Trim(text);
    if(text.empty()) text = "exit " + std::to_string(rc);
    osamon::Tell(this, "SIP manager", U(text));
  }

  Host *host_;
  const Describe &d_;
  const Target &t_;
  std::vector<const Spec *> specs_;
  std::map<std::string, const Spec *> spec_;
  std::vector<const Group *> groups_;
  Loaded loaded_;
  ojson overrides_, eff_, saved_eff_;
  std::map<std::string, std::string> invalid_;
  bool built_ = false, impact_stale_ = true, in_select_ = false, impact_user_mode_ = false, sashes_set_ = false;
  std::string group_, focus_key_;
  int about_wrap_ = 0;
  long check_gen_ = 0, impact_gen_ = 0;
  wxTimer check_timer_, impact_timer_;
  // widgets
  wxStaticText *banner_ = nullptr, *notice_ = nullptr, *group_title_ = nullptr, *group_about_ = nullptr, *who_ = nullptr;
  wxTextCtrl *search_ = nullptr, *about_ = nullptr, *checks_ = nullptr, *pending_ = nullptr, *preview_ = nullptr,
             *impact_text_ = nullptr, *day_ = nullptr, *price_ = nullptr, *stop_ = nullptr;
  wxTreeListCtrl *tree_ = nullptr;
  std::map<std::string, wxTreeListItem> key_items_, group_items_;
  std::map<void *, std::string> item_group_;
  wxScrolledWindow *form_ = nullptr;
  wxBoxSizer *form_sizer_ = nullptr;
  std::map<std::string, Row> rows_;
  wxNotebook *right_ = nullptr;
  wxPanel *impact_page_ = nullptr;
  wxChoice *account_ = nullptr;
  std::vector<std::string> modes_;
  TimelineCanvas *timeline_ = nullptr;
  PlanCanvas *plan_ = nullptr;
};

// ----------------------------------------------------------- //
// The change history
// ----------------------------------------------------------- //
class HistoryList : public wxListCtrl {
public:
  HistoryList(wxWindow *parent) : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize,
                                              wxLC_REPORT | wxLC_VIRTUAL | wxLC_SINGLE_SEL) {}
  std::vector<const ojson *> rows;
  wxString OnGetItemText(long item, long col) const override
  {
    if(item < 0 || item >= (long)rows.size()) return "";
    const ojson &r = *rows[item];
    switch(col) {
      case 0: { std::string t = r.value("time", std::string()); std::replace(t.begin(), t.end(), 'T', ' '); return U(t); }
      case 1: return U(r.value("target", std::string()));
      case 2: return U(r.value("user", std::string()));
      case 3: return U(r.value("action", std::string()));
      case 4: {
        std::string keys;
        for(const auto &c : r.value("changes", ojson::array())) keys += (keys.empty() ? "" : ", ") + c.value("key", std::string());
        return U(keys.empty() ? "(no value change)" : keys);
      }
      default: { std::string n = r.value("note", std::string()); std::replace(n.begin(), n.end(), '\n', ' '); return U(n); }
    }
  }
};

class HistoryTab : public wxPanel {
public:
  HistoryTab(wxWindow *parent, Host *host, std::function<ConfigTab *(const std::string &)> find_tab)
    : wxPanel(parent), host_(host), d_(host->Desc()), find_tab_(find_tab) {}
  void EnsureBuilt()
  {
    if(built_) return;
    built_ = true;
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    bar->Add(Label(this, "Every save is recorded in " + d_.store_log + "; old files are kept in " + d_.store_backups), 1,
             wxALIGN_CENTER_VERTICAL);
    wxButton *refresh = new wxButton(this, wxID_ANY, "Refresh");
    refresh->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Refresh_(); });
    bar->Add(refresh);
    top->Add(bar, 0, wxEXPAND | wxALL, 6);
    wxSplitterWindow *sp = new wxSplitterWindow(this, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxSP_LIVE_UPDATE | wxSP_3DSASH);
    list_ = new HistoryList(sp);
    int widths[] = { 150, 140, 80, 140, 280, 420 };
    const char *names[] = { "time", "target", "user", "action", "changes", "note" };
    for(int i = 0; i < 6; i++) list_->AppendColumn(names[i], wxLIST_FORMAT_LEFT, widths[i]);
    wxPanel *lower = new wxPanel(sp);
    wxBoxSizer *ls = new wxBoxSizer(wxVERTICAL);
    wxBoxSizer *b = new wxBoxSizer(wxHORIZONTAL);
    wxButton *before = new wxButton(lower, wxID_ANY, "Restore the settings from before this change");
    wxButton *after = new wxButton(lower, wxID_ANY, "Restore the settings this change saved");
    b->Add(before, 0, wxRIGHT, 4);
    b->Add(after);
    ls->Add(b, 0, wxBOTTOM, 4);
    detail_ = RichBox(lower);
    ls->Add(detail_, 1, wxEXPAND);
    lower->SetSizer(ls);
    sp->SplitHorizontally(list_, lower, 300);
    sp->SetMinimumPaneSize(80);
    top->Add(sp, 1, wxEXPAND | wxALL, 4);
    SetSizer(top);
    list_->Bind(wxEVT_LIST_ITEM_SELECTED, [this](wxListEvent &e) { ShowRecord(e.GetIndex()); });
    before->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Restore("before"); });
    after->Bind(wxEVT_BUTTON, [this](wxCommandEvent &) { Restore("after"); });
    Refresh_();
    Layout();
  }
  void Refresh_()
  {
    if(!built_) return;
    records_ = ReadHistory(d_.store_log);
    list_->rows.clear();
    std::set<std::string> own(d_.history_targets.begin(), d_.history_targets.end());
    for(const ojson &r : records_)
      if(!d_.has_history_targets || own.count(r.value("target", std::string()))) list_->rows.push_back(&r);
    list_->SetItemCount((long)list_->rows.size());
    list_->Refresh();
    Fill(detail_, { { "Pick a change to see it.\n", "dim" } });
  }

private:
  const ojson *Selected() const
  {
    long i = list_->GetNextItem(-1, wxLIST_NEXT_ALL, wxLIST_STATE_SELECTED);
    return i >= 0 && i < (long)list_->rows.size() ? list_->rows[i] : nullptr;
  }
  void ShowRecord(long i)
  {
    if(i < 0 || i >= (long)list_->rows.size()) return;
    const ojson &rec = *list_->rows[i];
    std::string target = rec.value("target", std::string());
    const Target *t = d_.FindTarget(target);
    std::string time = rec.value("time", std::string());
    std::replace(time.begin(), time.end(), 'T', ' ');
    std::vector<Part> p = { { time + "  " + target + "  by " + rec.value("user", std::string()) + "@" + rec.value("host", std::string()) + "\n", "h" },
                            { rec.value("file", std::string()) + "\n", "dim" }, { rec.value("action", std::string()) + "\n\n", "dim" },
                            { "Note\n", "b" }, { rec.value("note", std::string()) + "\n\n", nullptr }, { "Changes\n", "b" } };
    for(const auto &c : rec.value("changes", ojson::array())) {
      std::string key = c.value("key", std::string());
      const Spec *s = t ? d_.FindSpec(*t, key) : nullptr;
      if(!s) for(const Target &x : d_.targets) if((s = d_.FindSpec(x, key)) && Family(x.name) == Family(target)) break;
      std::string kind = s ? s->kind : "";
      p.push_back({ "  " + (s ? s->label : key) + " (" + key + "): ", nullptr });
      p.push_back({ Summary(kind, c.value("old", ojson()), true) + " \xe2\x86\x92 ", "dim" });
      p.push_back({ Summary(kind, c.value("new", ojson()), true) + "\n", "new" });
    }
    std::vector<std::string> w = Strings(rec.value("warnings", ojson::array()));
    if(!w.empty()) {
      p.push_back({ "\nWarnings at the time\n", "b" });
      for(auto &x : w) p.push_back({ "  \xe2\x80\xa2 " + x + "\n", "warn" });
    }
    std::string backup = rec.value("backup", std::string());
    p.push_back({ "\nBackup of the file before: ", "b" });
    p.push_back({ (backup.empty() ? "(none: new file)" : backup) + "\n", nullptr });
    p.push_back({ "\nSettings in the file after\n", "b" });
    p.push_back({ PyDumps(rec.value("after", ojson()), 2) + "\n", "mono" });
    Fill(detail_, p);
  }
  void Restore(const std::string &side)
  {
    const ojson *rec = Selected();
    if(!rec) return;
    std::string target = rec->value("target", std::string());
    ConfigTab *tab = find_tab_(target);
    if(!tab || tab->T().path != rec->value("file", std::string())) {
      std::string where = target.rfind("api-", 0) == 0 ? "SIP Trader API Settings" : target.rfind("trader", 0) == 0 ? "SIP Trader Settings"
                        : target == "manager" ? "SIP Settings" : "";
      osamon::Tell(this, "Restore", U("This change was to " + rec->value("file", std::string()) + ", which is not the file open here." +
                                      (where.empty() ? "" : "\n\nRestore it from the " + where + " window.")), osamon::MsgKind::error);
      return;
    }
    if(tab->Unsaved()) {
      osamon::Tell(this, "Restore", U("The " + tab->T().title + " tab has unsaved edits: save or discard them first."), osamon::MsgKind::error);
      return;
    }
    tab->Restore(*rec, side);
  }
  Host *host_;
  const Describe &d_;
  std::function<ConfigTab *(const std::string &)> find_tab_;
  bool built_ = false;
  std::vector<ojson> records_;
  HistoryList *list_ = nullptr;
  wxTextCtrl *detail_ = nullptr;
};

// ----------------------------------------------------------- //
// The window
// ----------------------------------------------------------- //
class SettingsFrame : public wxFrame, public Host {
public:
  SettingsFrame() : wxFrame(nullptr, wxID_ANY, "OSA settings")
  {
    osamon::SetOsaIcons(this);
    osamon::AddLegalNoticesMenu(this);   // Help > About / Legal Notices
    svc_argv_ = ServiceArgv();
    main_ = std::make_unique<ServiceClient>(svc_argv_);
    impact_ = std::make_unique<ServiceClient>(svc_argv_);
    main_->Start();
    Mark("settings service started");
    poll_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { PollServices(); });
    poll_.Start(20);
    disk_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { for(ConfigTab *t : tabs_) t->PollDisk(); });
    status_bar_ = CreateStatusBar();
    cache_ = CachePath(svc_argv_);
    ojson cached;
    bool have = !options.no_cache && LoadCachedDescribe(cache_, cached);
    if(have) { cached_ = cached; Mark("description from the cache"); }
    else {
      loading_ = new wxPanel(this);
      wxBoxSizer *s = new wxBoxSizer(wxVERTICAL);
      s->AddStretchSpacer(1);
      s->Add(Label(loading_, "Reading the settings..."), 0, wxALIGN_CENTER);
      s->AddStretchSpacer(1);
      loading_->SetSizer(s);
    }
    main_->Send({ { "cmd", "describe" } }, [this](const ojson &a) { CallAfter([this, a]() { Described(a); }); });
    if(have) BuildFrom(cached);
    SetSize(wxSize(1500, 900));
    Centre();
    Bind(wxEVT_CLOSE_WINDOW, &SettingsFrame::OnClose, this);
  }
  ~SettingsFrame() override { poll_.Stop(); disk_.Stop(); }

  // Host
  const Describe &Desc() const override { return desc_; }
  const ojson &Status() const override { return status_; }
  std::string OsaHome() const override { return options.osa_home; }
  void Ask(bool impact, ojson req, std::function<void(const ojson &)> reply) override
  {
    ServiceClient *svc = impact ? impact_.get() : main_.get();
    if(impact && !impact_->Alive()) { impact_->Start(); Mark("impact service started"); }
    // answers run after the poll returns: a dialog opened by one never runs inside the reader
    svc->Send(req, [this, reply](const ojson &a) { CallAfter([reply, a]() { reply(a); }); });
  }
  void RefreshStatus() override
  {
    if(!status_bar_) return;
    std::string text;
    for(ConfigTab *t : tabs_) {
      int n = t->Unsaved(), bad = t->InvalidCount();
      if(!n && !bad) continue;
      text += (text.empty() ? "" : "     ") + t->T().title + ": " + std::to_string(n) + " unsaved edit(s)" +
              (bad ? ", " + std::to_string(bad) + " not valid" : "");
    }
    if(text.empty()) text = "No unsaved edits";
    text += "     change history: " + desc_.store_log;
    if(!svc_error_.empty()) text += "     SETTINGS SERVICE: " + svc_error_;
    status_bar_->SetStatusText(U(text));
  }
  void HistoryChanged() override { if(history_) history_->Refresh_(); }

  bool snapshot_ready = false;

private:
  void PollServices()
  {
    if(polling_) return;
    polling_ = true;
    main_->Poll();
    impact_->Poll();
    polling_ = false;
    bool busy = main_->Pending() || impact_->Pending();
    int want = busy ? 20 : 250;
    if(poll_.GetInterval() != want) poll_.Start(want);
    if(!main_->Alive() && !main_->Error().empty() && svc_error_ != main_->Error()) {
      svc_error_ = main_->Error();
      RefreshStatus();
    }
  }

  void Described(const ojson &a)
  {
    Mark("description from the settings service");
    if(!a.value("ok", false)) {
      std::string e = a.value("error", std::string());
      if(!built_) {
        if(loading_) loading_->Destroy();
        loading_ = nullptr;
        osamon::Tell(this, "OSA settings", U("The settings service could not describe the settings:\n\n" + e +
                                             "\n\nCommand: " + Joined(svc_argv_)), osamon::MsgKind::error);
        Close(true);
      }
      else { svc_error_ = e; RefreshStatus(); }
      return;
    }
    ojson d = a;
    d.erase("id");
    d.erase("ok");
    SaveCachedDescribe(cache_, d);
    if(!built_) { BuildFrom(d); return; }
    if(d != cached_) {          // the code changed since the cached start: these tabs are older than the service's
      std::string why = "The settings were described differently by the service than at the last start (the code or "
                        "the cores changed). Close and open the window to see the new settings.";
      status_bar_->SetStatusText(U(why));
      osamon::Tell(this, "OSA settings", U(why), osamon::MsgKind::warning);
    }
  }

  static std::string Joined(const std::vector<std::string> &v)
  {
    std::string s;
    for(auto &x : v) s += (s.empty() ? "" : " ") + x;
    return s;
  }

  void BuildFrom(const ojson &d)
  {
    std::string error;
    if(!desc_.Parse(d, error)) { osamon::Tell(this, "OSA settings", U(error), osamon::MsgKind::error); Close(true); return; }
    built_ = true;
    wxWindowUpdateLocker lock(this);
    if(loading_) { loading_->Destroy(); loading_ = nullptr; }
    SetTitle(U(desc_.title));
    wxPanel *root = new wxPanel(this);
    wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
    CoreBar(root, top);
    wxNotebook *nb = new wxNotebook(root, wxID_ANY);
    notebooks_.push_back(nb);
    bool every = desc_.window == "all", brokers = every || desc_.window == "trader";
    wxNotebook *holder = nullptr;
    std::map<std::string, wxNotebook *> broker_nb;
    wxNotebook *news_nb = nullptr;
    for(const Target &t : desc_.targets) {
      wxNotebook *parent = nb;
      std::string tab_text = t.tab;
      if(t.kind == "trader" || t.kind == "account") {
        if(brokers) {
          if(!holder) {
            holder = new wxNotebook(nb, wxID_ANY);
            notebooks_.push_back(holder);
            nb->AddPage(holder, every ? "Trading profiles by broker" : "Brokers");
          }
          if(!broker_nb.count(t.section)) {
            wxNotebook *b = new wxNotebook(holder, wxID_ANY);
            notebooks_.push_back(b);
            auto it = desc_.api_titles.find(t.section);
            holder->AddPage(b, U("SIP trader " + (it == desc_.api_titles.end() ? t.section : it->second)));
            broker_nb[t.section] = b;
          }
          parent = broker_nb[t.section];
        }
      }
      if(t.kind == "news") {                   // the Tk window: one "News queue and hot list" tab, a page per file
        if(!news_nb) {
          news_nb = new wxNotebook(nb, wxID_ANY);
          notebooks_.push_back(news_nb);
          nb->AddPage(news_nb, "News queue and hot list");
        }
        parent = news_nb;
      }
      ConfigTab *tab = new ConfigTab(parent, this, t);
      tabs_.push_back(tab);
      parent->AddPage(tab, U(tab_text));
    }
    history_ = new HistoryTab(nb, this, [this](const std::string &name) -> ConfigTab * {
      for(ConfigTab *t : tabs_) if(t->T().name == name) return t;
      return nullptr;
    });
    nb->AddPage(history_, desc_.has_history_targets ? "Change history of these settings" : "Change history");
    for(wxNotebook *n : notebooks_)
      n->Bind(wxEVT_NOTEBOOK_PAGE_CHANGED, [this](wxBookCtrlEvent &e) { e.Skip(); CallAfter([this]() { BuildVisible(); }); });
    top->Add(nb, 1, wxEXPAND);
    root->SetSizer(top);
    if(!GetSizer()) { wxBoxSizer *fs = new wxBoxSizer(wxVERTICAL); fs->Add(root, 1, wxEXPAND); SetSizer(fs); }
    else GetSizer()->Add(root, 1, wxEXPAND);
    Layout();
    BuildVisible();
    RefreshStatus();
    Mark("window built");
    disk_.Start(5000);
    main_->Send({ { "cmd", "status" } }, [this](const ojson &a) {
      CallAfter([this, a]() {
        if(a.value("ok", false)) { status_ = a; for(ConfigTab *t : tabs_) t->StatusArrived(); }
        Mark("crontab status");
      });
    });
    // the impact service warms up (pandas, the manager) once the window is up
    CallAfter([this]() { if(!impact_->Alive()) { impact_->Start(); impact_->Send({ { "cmd", "warm" } }, nullptr); } });
    snapshot_ready = true;
  }

  // The tab on screen is made now; the others when they are first shown
  void BuildVisible()
  {
    for(ConfigTab *t : tabs_) if(!t->Built() && IsOnTop(t)) t->EnsureBuilt();
    if(history_ && IsOnTop(history_)) history_->EnsureBuilt();
  }
  bool IsOnTop(wxWindow *w)
  {
    for(wxWindow *c = w; c && c != this; c = c->GetParent()) {
      wxNotebook *nb = wxDynamicCast(c->GetParent(), wxNotebook);
      if(nb && nb->GetCurrentPage() != c) return false;
    }
    return true;
  }

  void CoreBar(wxWindow *parent, wxBoxSizer *top)
  {
    wxBoxSizer *bar = new wxBoxSizer(wxHORIZONTAL);
    if(!desc_.core_error.empty() || desc_.cores.empty()) {
      bar->Add(Label(parent, "SIP model cores: " + desc_.core_error, C_WARN), 1);
      top->Add(bar, 0, wxEXPAND | wxALL, 6);
      return;
    }
    bar->Add(Label(parent, "Core"), 0, wxALIGN_CENTER_VERTICAL | wxRIGHT, 6);
    wxChoice *c = new wxChoice(parent, wxID_ANY);
    for(size_t i = 0; i < desc_.cores.size(); i++) {
      c->Append(U(desc_.cores[i].label));
      if(desc_.cores[i].name == desc_.core_name) c->SetSelection((int)i);
    }
    bar->Add(c, 0, wxRIGHT, 8);
    bar->Add(Label(parent, desc_.core_note, desc_.core_production ? C_ERR : C_BLUE), 0, wxALIGN_CENTER_VERTICAL);
    c->Bind(wxEVT_CHOICE, [this, c](wxCommandEvent &) {
      int i = c->GetSelection();
      if(i < 0 || i >= (int)desc_.cores.size()) return;
      SwitchCore(desc_.cores[i].name, c);
    });
    top->Add(bar, 0, wxEXPAND | wxALL, 6);
  }

  // Another core: the window starts again with --core NAME on the main data (like the Tk window)
  void SwitchCore(const std::string &name, wxChoice *c)
  {
    if(name == desc_.core_name) return;
    int n = 0;
    for(ConfigTab *t : tabs_) n += t->Unsaved();
    if(n && !osamon::Ask(this, "Core", wxString::Format("%d unsaved edit(s) will be lost. Open the %s core anyway?", n, U(name)), "Open")) {
      for(size_t i = 0; i < desc_.cores.size(); i++) if(desc_.cores[i].name == desc_.core_name) c->SetSelection((int)i);
      return;
    }
    for(const std::string &v : desc_.switch_unset) unsetenv(v.c_str());
    for(auto &kv : desc_.switch_set) setenv(kv.first.c_str(), kv.second.c_str(), 1);
    std::vector<std::string> args = { self_ };
    for(size_t i = 1; i < argv_.size(); i++) {
      const std::string &a = argv_[i];
      if(a == "--core") { i++; continue; }
      if(a.rfind("--core=", 0) == 0) continue;
      args.push_back(a);
    }
    args.push_back("--core=" + name);
    main_->Stop();
    impact_->Stop();
    std::vector<char *> av;
    for(std::string &s : args) av.push_back(&s[0]);
    av.push_back(nullptr);
    execv("/proc/self/exe", av.data());
    osamon::Tell(this, "Core", "Could not start the window again for the core " + U(name), osamon::MsgKind::error);
  }

  void OnClose(wxCloseEvent &e)
  {
    int n = 0;
    for(ConfigTab *t : tabs_) n += t->Unsaved();
    if(n && e.CanVeto() && !osamon::Ask(this, "Quit", wxString::Format("%d unsaved edit(s) will be lost. Quit anyway?", n), "Quit")) {
      e.Veto();
      return;
    }
    poll_.Stop();
    disk_.Stop();
    main_->Stop();
    impact_->Stop();
    Destroy();
  }

public:
  std::vector<std::string> argv_;
  std::string self_;

private:
  std::vector<std::string> svc_argv_;
  std::unique_ptr<ServiceClient> main_, impact_;
  wxTimer poll_, disk_;
  bool polling_ = false, built_ = false;
  std::string cache_, svc_error_;
  ojson cached_, status_ = ojson::object();
  Describe desc_;
  wxPanel *loading_ = nullptr;
  wxStatusBar *status_bar_ = nullptr;
  std::vector<wxNotebook *> notebooks_;
  std::vector<ConfigTab *> tabs_;
  HistoryTab *history_ = nullptr;
};

// ----------------------------------------------------------- //
// Application
// ----------------------------------------------------------- //
static std::vector<std::string> g_args;

class SettingsApp : public wxApp {
public:
  bool OnInit() override
  {
    wxInitAllImageHandlers();
    SettingsFrame *f = new SettingsFrame();
    f->argv_ = g_args;
    f->self_ = g_args.empty() ? "osa_settings" : g_args[0];
    f->Show();
    Mark("window shown");
    if(!options.snapshot.empty()) {
      snap_.Bind(wxEVT_TIMER, [this, f](wxTimerEvent &) {
        if(!f->snapshot_ready) return;
        snap_.Stop();
        wxYield();
        // GTK: the window's own pixels (gdk_pixbuf_get_from_window; a screen grab is black on Wayland), looked up
        // so the program links without the GTK development files; else the screen grab
        bool ok = false;
        void *get_window = dlsym(RTLD_DEFAULT, "gtk_widget_get_window");
        void *from_window = dlsym(RTLD_DEFAULT, "gdk_pixbuf_get_from_window");
        void *save = dlsym(RTLD_DEFAULT, "gdk_pixbuf_save");
        if(get_window && from_window && save && f->GetHandle()) {
          void *gw = ((void *(*)(void *))get_window)(f->GetHandle());
          wxSize cs = f->GetSize();
          void *pix = gw ? ((void *(*)(void *, int, int, int, int))from_window)(gw, 0, 0, cs.x, cs.y) : nullptr;
          if(pix) ok = ((int (*)(void *, const char *, const char *, void **, ...))save)(pix, options.snapshot.c_str(), "png", nullptr, nullptr) != 0;
        }
        if(!ok) {
          wxRect r = f->GetScreenRect();
          wxScreenDC sdc;
          wxBitmap bmp(r.width, r.height);
          wxMemoryDC m(bmp);
          m.Blit(0, 0, r.width, r.height, &sdc, r.x, r.y);
          m.SelectObject(wxNullBitmap);
          ok = bmp.SaveFile(options.snapshot, wxBITMAP_TYPE_PNG);
        }
        std::cerr << (ok ? "Snapshot written: " : "ERROR - Cannot write ") << options.snapshot << "\n";
        exit_code = ok ? 0 : 1;
        f->Destroy();
      });
      snap_.Start(2500);
    }
    return true;
  }
  int OnExit() override { return exit_code; }
  int exit_code = 0;
  wxTimer snap_;
};

wxIMPLEMENT_APP_NO_MAIN(SettingsApp);

static void Usage()
{
  std::cout << ProgramDescription << " version " << VersionString << "\n"
            << "Usage: osa_settings [args]\n"
            << "  --window=W         all (default: every tab), sip (the SIP process manager), trader (the SIP trader,\n"
            << "                     paper and live), api (its API stack), news (the news queue and hot list),\n"
            << "                     paper, live, or history\n"
            << "  --core=NAME        the SIP model core whose settings to edit (default the production core, or\n"
            << "                     OSA_CORE; also the Core picker)\n"
            << "  --data-dir=DIR     $OSA_DATA (default ~/osa_data)\n"
            << "  --manager-dir=DIR  the SIP manager's state folder\n"
            << "  --store-dir=DIR    the change history and backups (default $OSAdb/settings)\n"
            << "  --osa-home=DIR     the osa_prod checkout (default $OSA_REPO or ~/git/osa_prod)\n"
            << "  --no-cache         describe the settings again instead of using the last start's description\n"
            << "  --timing           print the start-up times to stderr\n"
            << "  --snapshot=FILE    write the window to a PNG file once it is up, then exit\n"
            << "  --help, --version\n";
}

int main(int argc, char **argv)
{
  t0 = Now();
  for(int i = 0; i < argc; i++) g_args.push_back(argv[i]);
  std::vector<std::string> pos;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i], v;
    size_t eq = a.find('=');
    bool has = eq != std::string::npos;
    if(has) { v = a.substr(eq + 1); a.erase(eq); }
    auto value = [&]() -> std::string {
      if(has) return v;
      if(i + 1 < argc) return argv[++i];
      std::cerr << "ERROR - " << a << " needs a value\n";
      exit(1);
    };
    if(a == "--help" || a == "-?" || a == "-h") { Usage(); return 0; }
    else if(a == "--version") { std::cout << ProgramDescription << " version " << VersionString << "\n"; return 0; }
    else if(a == "--window") options.window = value();
    else if(a == "--core") options.core = value();
    else if(a == "--data-dir" || a == "--data") options.data_dir = value();
    else if(a == "--manager-dir") options.manager_dir = value();
    else if(a == "--store-dir") options.store_dir = value();
    else if(a == "--osa-home") options.osa_home = value();
    else if(a == "--snapshot") options.snapshot = value();
    else if(a == "--no-cache") options.no_cache = true;
    else if(a == "--timing") options.timing = true;
    else if(a == "gui") continue;                       // osa_settings_gui.sh gui --window W
    else { std::cerr << "ERROR - Unknown argument " << argv[i] << "\n"; Usage(); return 1; }
  }
  if(options.window == "manager") options.window = "sip";
  static const std::set<std::string> windows = { "all", "sip", "trader", "api", "news", "paper", "live", "history" };
  if(!windows.count(options.window)) { std::cerr << "ERROR - Unknown window " << options.window << "\n"; return 1; }
  if(options.osa_home.empty()) {
    const char *r = getenv("OSA_REPO");
    options.osa_home = r && *r ? r : Home() + "/git/osa_prod";
  }
  if(options.core.empty()) { const char *c = getenv("OSA_CORE"); if(c && *c) options.core = c; }
  // The task bar groups the window with its desktop file (osa_settings_sip.desktop, ...)
  // osa_prod's own names (osa_prod_settings_*): osa_public's Tk settings windows keep osa_settings_*
  static const std::map<std::string, std::string> wm = {
    { "all", "osa_prod_settings" }, { "sip", "osa_prod_settings_sip" }, { "trader", "osa_prod_settings_trader" },
    { "api", "osa_prod_settings_api" }, { "paper", "osa_prod_settings_paper" }, { "live", "osa_prod_settings_live" },
    { "news", "osa_prod_settings_news" }, { "history", "osa_prod_settings_history" } };
  // (glib's g_set_prgname, looked up so the program links without the GTK development files)
  if(void *fn = dlsym(RTLD_DEFAULT, "g_set_prgname")) ((void (*)(const char *))fn)(wm.at(options.window).c_str());
  return wxEntry(argc, argv);
}
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
