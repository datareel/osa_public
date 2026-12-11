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

OSA monitor: colours, number formats and drawing helpers shared by the views
*/
// ----------------------------------------------------------- //
#include "view_common.h"

#include <wx/filename.h>
#include <wx/stdpaths.h>

#include <math.h>

#include <algorithm>
#include <stdio.h>

#include <wx/display.h>
#include <wx/iconbndl.h>
#include <wx/mstream.h>
#include <wx/settings.h>
#include <wx/artprov.h>
#include <wx/statbmp.h>

#include "osa_icon_png.h"

namespace osamon {

Palette pal;

void OpenSize(wxTopLevelWindow *w, const wxSize &want)
{
  w->Layout();
  wxSize best = w->GetBestSize();
  wxSize size(std::max(best.x, want.x), std::max(best.y, want.y));
  int d = wxDisplay::GetFromWindow(w);
  wxRect area = wxDisplay(d == wxNOT_FOUND ? 0 : (unsigned)d).GetClientArea();
  if(size.x >= area.width - 20 || size.y >= area.height - 20) {
    w->SetSize(area.GetSize());
    w->Maximize();                    // a small screen: all of it
  }
  else {
    w->SetSize(size);
    w->Centre();
  }
}

static int ShowMessage(wxWindow *parent, const wxString &title, const wxString &text, const wxString &yes,
                       const wxString &no, MsgKind kind, const wxColour &yes_colour)
{
  wxDialog dlg(parent, wxID_ANY, title, wxDefaultPosition, wxDefaultSize, wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER);
  wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);
  wxBoxSizer *head = new wxBoxSizer(wxHORIZONTAL);
  const char *art = kind == MsgKind::error ? wxART_ERROR : (kind == MsgKind::warning ? wxART_WARNING : wxART_INFORMATION);
  head->Add(new wxStaticBitmap(&dlg, wxID_ANY, wxArtProvider::GetBitmapBundle(art, wxART_MESSAGE_BOX)), 0,
            wxALIGN_CENTER_VERTICAL | wxRIGHT, 12);
  wxStaticText *heading = new wxStaticText(&dlg, wxID_ANY, title);
  heading->SetFont(UiFont(12, true));
  head->Add(heading, 0, wxALIGN_CENTER_VERTICAL);
  top->Add(head, 0, wxALL, 14);

  // the text in a read-only text box: GTK wraps it at the box's real width and it scrolls if long
  wxTextCtrl *body = new wxTextCtrl(&dlg, wxID_ANY, text, wxDefaultPosition, wxDefaultSize,
                                    wxTE_MULTILINE | wxTE_READONLY | wxTE_WORDWRAP | wxBORDER_NONE);
  body->SetBackgroundColour(dlg.GetBackgroundColour());
  body->SetFont(UiFont(10.5));
  int d = wxDisplay::GetFromWindow(parent ? parent : &dlg);
  wxRect area = wxDisplay(d == wxNOT_FOUND ? 0 : (unsigned)d).GetClientArea();
  int cw = body->GetCharWidth(), ch = body->GetCharHeight();
  int width = std::min(area.width * 8 / 10, std::max(560, cw * 72));
  // lines the text needs at that width, counted generously (GTK draws wider than wx measures)
  int per_line = std::max(20, (width - 40) / std::max(1, cw) * 8 / 10), lines = 0;
  for(const wxString &para : wxSplit(text, '\n', 0)) lines += 1 + (int)para.length() / per_line;
  int height = std::min(area.height * 6 / 10, (lines + 1) * (ch + ch / 6));
  body->SetMinSize(wxSize(width, height));
  top->Add(body, 1, wxEXPAND | wxLEFT | wxRIGHT, 14);

  wxBoxSizer *buttons = new wxBoxSizer(wxHORIZONTAL);
  buttons->AddStretchSpacer(1);
  wxButton *no_b = new wxButton(&dlg, wxID_NO, no.empty() ? wxString("OK") : no);
  buttons->Add(no_b, 0, wxLEFT, 8);
  if(!yes.empty()) {
    wxButton *yes_b = new wxButton(&dlg, wxID_YES, yes);
    if(yes_colour.IsOk()) { yes_b->SetBackgroundColour(yes_colour); yes_b->SetForegroundColour(*wxWHITE); }
    buttons->Add(yes_b, 0, wxLEFT, 8);
    yes_b->Bind(wxEVT_BUTTON, [&dlg](wxCommandEvent &) { dlg.EndModal(wxID_YES); });
  }
  no_b->Bind(wxEVT_BUTTON, [&dlg](wxCommandEvent &) { dlg.EndModal(wxID_NO); });
  top->Add(buttons, 0, wxEXPAND | wxALL, 14);
  dlg.SetEscapeId(wxID_NO);
  dlg.SetAffirmativeId(wxID_NO);   // Enter never sends
  dlg.SetSizerAndFit(top);
  no_b->SetDefault();
  no_b->SetFocus();
  dlg.CentreOnParent();
  return dlg.ShowModal();
}

wxChoice *BrokerChoice(wxWindow *parent, const std::string &api)
{
  wxChoice *c = new wxChoice(parent, wxID_ANY);
  for(size_t i = 0; i < 5; i++) {
    c->Append(wxString::FromUTF8(std::string(BROKERS[i].title) + (BROKERS[i].built ? "" : " (framework)")));
    if(api == BROKERS[i].api) c->SetSelection((int)i);
  }
  if(c->GetSelection() < 0) c->SetSelection(0);
  c->SetToolTip("The broker: each one trades in parallel with its own trading profile, ledgers and kill switch");
  return c;
}

wxChoice *CoreChoice(wxWindow *parent, const std::string &main_root, const std::string &current,
                     std::vector<CoreInfo> &cores)
{
  cores = LoadCores(main_root);
  wxChoice *c = new wxChoice(parent, wxID_ANY);
  for(size_t i = 0; i < cores.size(); i++) {
    c->Append(wxString::FromUTF8(cores[i].Label()));
    if(cores[i].name == current || (current.empty() && cores[i].production)) c->SetSelection((int)i);
  }
  if(c->GetSelection() < 0) c->SetSelection(0);
  c->SetToolTip("The SIP model core: production runs on the main data; each dev core has its own data, "
                "trading profiles, ledgers and kill switches (virtual: a simulated account)");
  return c;
}

wxChoice *SideChoice(wxWindow *parent, const std::string &side, bool with_night)
{
  wxChoice *c = new wxChoice(parent, wxID_ANY);
  c->Append("Long");
  c->Append("Short");
  if(with_night) c->Append("Overnight");
  c->SetSelection(side == "short" ? 1 : side == "night" && with_night ? 2 : 0);
  c->SetToolTip(with_night ? "Long: the SIP trader's buys. Short: the short trader. Overnight: the night trader (8 PM - "
                             "4 AM ET, its own ledger of the evening)"
                           : "Long: the SIP trader's buys. Short: the short trader (short sales, its own ledger and validation)");
  return c;
}

std::string BrokerApi(const wxChoice *choice)
{
  int i = choice->GetSelection();
  return BROKERS[i >= 0 && i < 5 ? i : 0].api;
}

bool Ask(wxWindow *parent, const wxString &title, const wxString &text, const wxString &yes,
         const wxString &no, MsgKind kind, const wxColour &yes_colour)
{
  return ShowMessage(parent, title, text, yes, no, kind, yes_colour) == wxID_YES;
}

void Tell(wxWindow *parent, const wxString &title, const wxString &text, MsgKind kind)
{
  ShowMessage(parent, title, text, "", "OK", kind, wxNullColour);
}

void Palette::Load()
{
  bool dark = wxSystemSettings::GetAppearance().IsDark();
  if(dark) {
    bg = wxColour(0x12, 0x12, 0x11); surface = wxColour(0x1a, 0x1a, 0x19); surface2 = wxColour(0x23, 0x23, 0x21);
    border = wxColour(0x33, 0x32, 0x2f); text = wxColour(0xf0, 0xef, 0xec); text2 = wxColour(0xc3, 0xc2, 0xb7);
    muted = wxColour(0x8f, 0x8e, 0x86); accent = wxColour(0x39, 0x87, 0xe5); up = wxColour(0x4c, 0xc0, 0x4c);
    down = wxColour(0xef, 0x6b, 0x5e); warn = wxColour(0xf0, 0xc0, 0x60); live = wxColour(0xff, 0x3b, 0x30);
    held = wxColour(0x16, 0x3a, 0x16); working = wxColour(0x1d, 0x33, 0x52);
    pre = wxColour(0x1e, 0x1c, 0x26); post = wxColour(0x26, 0x1e, 0x1c); grid = wxColour(0x2b, 0x2b, 0x29);
  }
  else {
    bg = wxColour(0xf6, 0xf5, 0xf1); surface = wxColour(0xfc, 0xfc, 0xfb); surface2 = wxColour(0xf0, 0xef, 0xea);
    border = wxColour(0xe2, 0xe0, 0xd8); text = wxColour(0x0b, 0x0b, 0x0b); text2 = wxColour(0x52, 0x51, 0x4e);
    muted = wxColour(0x8a, 0x88, 0x80); accent = wxColour(0x2a, 0x78, 0xd6); up = wxColour(0x0b, 0x7a, 0x0b);
    down = wxColour(0xc0, 0x39, 0x2b); warn = wxColour(0x8a, 0x5a, 0x00); live = wxColour(0xd0, 0x10, 0x10);
    held = wxColour(0xd6, 0xef, 0xd6); working = wxColour(0xdb, 0xe8, 0xf8);
    pre = wxColour(0xee, 0xec, 0xf4); post = wxColour(0xf4, 0xee, 0xea); grid = wxColour(0xe6, 0xe4, 0xdd);
  }
  buy = accent; sell = wxColour(0xe0, 0x8a, 0x1e); cancel = muted; refused = muted; stop = down;
}

wxColour StateColour(const std::string &state)
{
  if(state == "Held") return pal.up;
  if(state == "Exiting") return pal.sell;
  if(state == "Working") return pal.accent;
  if(state == "Closed") return pal.text2;
  if(state == "Candidate") return pal.warn;
  return pal.muted;
}

std::string Fmt(const char *fmt, double v)
{
  char buf[64];
  snprintf(buf, sizeof(buf), fmt, v);
  return buf;
}

std::string Money(double v, bool sign)
{
  char buf[64];
  double a = fabs(v);
  if(a >= 1000000) snprintf(buf, sizeof(buf), "%s$%.2fM", v < 0 ? "-" : (sign ? "+" : ""), a / 1000000);
  else {
    char digits[48];
    snprintf(digits, sizeof(digits), "%.2f", a);
    std::string d = digits, grouped;
    size_t dot = d.find('.');
    std::string whole = d.substr(0, dot);
    for(size_t i = 0; i < whole.length(); i++) {
      grouped += whole[i];
      size_t left = whole.length() - i - 1;
      if(left > 0 && left % 3 == 0) grouped += ',';
    }
    snprintf(buf, sizeof(buf), "%s$%s%s", v < 0 ? "-" : (sign && v > 0 ? "+" : ""), grouped.c_str(),
             d.substr(dot).c_str());
  }
  return buf;
}

double JNum(const json &j, const char *key, double dflt)
{
  if(!j.is_object()) return dflt;
  auto it = j.find(key);
  if(it == j.end() || !it->is_number()) return dflt;
  return it->get<double>();
}

std::string JStr(const json &j, const char *key)
{
  if(!j.is_object()) return std::string();
  auto it = j.find(key);
  if(it == j.end() || it->is_null()) return std::string();
  if(it->is_string()) return it->get<std::string>();
  return it->dump();
}


wxFont UiFont(double points, bool bold)
{
  wxFont f = wxSystemSettings::GetFont(wxSYS_DEFAULT_GUI_FONT);
  f.SetFractionalPointSize(points);
  if(bold) f.SetWeight(wxFONTWEIGHT_BOLD);
  return f;
}

void Text(wxDC &dc, const std::string &s, int x, int y, const wxColour &c, const wxFont &f)
{
  dc.SetFont(f);
  dc.SetTextForeground(c);
  dc.DrawText(wxString::FromUTF8(s), x, y);
}

int TextWidth(wxDC &dc, const std::string &s, const wxFont &f)
{
  dc.SetFont(f);
  return dc.GetTextExtent(wxString::FromUTF8(s)).GetWidth();
}

// Text cut with "..." to fit width
std::string Fit(wxDC &dc, const std::string &s, int width, const wxFont &f)
{
  if(TextWidth(dc, s, f) <= width) return s;
  std::string t = s;
  while(!t.empty() && TextWidth(dc, t + "...", f) > width) t.pop_back();
  return t + "...";
}

void Pill(wxDC &dc, const std::string &s, int x, int y, const wxColour &c, const wxFont &f)
{
  int w = TextWidth(dc, s, f) + 14, h = dc.GetCharHeight() + 4;
  dc.SetPen(wxPen(c, 1));
  dc.SetBrush(wxBrush(wxColour(c.Red(), c.Green(), c.Blue(), 40)));
  dc.DrawRoundedRectangle(x, y, w, h, h / 2.0);
  Text(dc, s, x + 7, y + 2, c, f);
}

// A card: label line, big value, up to three small lines
void Card(wxDC &dc, int x, int y, int w, int h, const std::string &label, const std::string &value,
                 const wxColour &value_colour, const std::vector<std::string> &lines, const wxColour &frame)
{
  dc.SetPen(wxPen(frame, frame == pal.border ? 1 : 2));
  dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(x, y, w, h, 8);
  wxFont small = UiFont(8.5), big = UiFont(13, true), body = UiFont(8.5);
  Text(dc, label, x + 10, y + 6, pal.muted, small);
  Text(dc, Fit(dc, value, w - 20, big), x + 10, y + 20, value_colour, big);
  int ly = y + 46;
  for(const std::string &l : lines) {
    Text(dc, Fit(dc, l, w - 20, body), x + 10, ly, pal.text2, body);
    ly += 15;
  }
}

void SetOsaIcons(wxTopLevelWindow *win)
{
  if(!wxImage::FindHandler(wxBITMAP_TYPE_PNG)) wxImage::AddHandler(new wxPNGHandler);
  wxIconBundle icons;
  for(const IconPng &png : OSA_ICON_PNGS) {
    wxMemoryInputStream in(png.data, png.size);
    wxImage img(in, wxBITMAP_TYPE_PNG);
    if(!img.IsOk()) continue;
    wxIcon icon;
    icon.CopyFromBitmap(wxBitmap(img));
    icons.AddIcon(icon);
  }
  if(!icons.IsEmpty()) win->SetIcons(icons);
}

std::vector<std::string> ChartTradeArgv(const std::string &ticker, const std::string &side, const std::string &prefill,
                                        const std::string &mode, const std::string &data_root)
{
  std::string dir = wxFileName(wxStandardPaths::Get().GetExecutablePath()).GetPath().ToStdString();
  std::string exe = dir + "/osa_manual_trade";
  if(!wxFileName::FileExists(wxString::FromUTF8(exe))) return {};
  std::vector<std::string> argv = { exe, "--view=chart", "--mode=" + (mode.empty() ? std::string("paper") : mode),
                                    "--ticker=" + ticker };
  if(!side.empty()) argv.push_back("--side=" + side);
  if(!prefill.empty()) argv.push_back("--prefill=" + prefill);
  if(!data_root.empty() && data_root != DefaultDataRoot()) argv.push_back("--data=" + data_root);
  return argv;
}

long OpenChartTrade(const std::string &ticker, const std::string &side, const std::string &prefill,
                    const std::string &mode, const std::string &data_root)
{
  std::vector<std::string> argv = ChartTradeArgv(ticker, side, prefill, mode, data_root);
  if(argv.empty()) return 0;
  std::vector<const char *> args;
  for(const std::string &a : argv) args.push_back(a.c_str());
  args.push_back(nullptr);
  return wxExecute(args.data(), wxEXEC_ASYNC);
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
