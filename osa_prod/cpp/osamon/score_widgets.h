// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/30/2026
// Date Last Modified: 10/30/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ---------- Include File Description and Details  ---------- //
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

OSA monitor: the pieces the SIP confidence and validation windows share
(header only): JSON and CSV files read with NaN as null, a painted panel,
a striped table sized in characters, and a grouped bar chart.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_SCORE_WIDGETS_HPP__
#define __OSAMON_SCORE_WIDGETS_HPP__

#include <wx/wx.h>
#include <wx/dcbuffer.h>
#include <wx/dcgraph.h>
#include <wx/listctrl.h>

#include <math.h>
#include <sys/stat.h>

#include <algorithm>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "view_common.h"

namespace osamon {

// A JSON file; NaN (Python's json writes it) reads as null. Null when missing or bad.
inline json ReadJsonFile(const std::string &path)
{
  std::ifstream in(path);
  if(!in) return json();
  std::stringstream ss;
  ss << in.rdbuf();
  std::string t = ss.str();
  for(size_t p = 0; (p = t.find("NaN", p)) != std::string::npos;) t.replace(p, 3, "null");
  json j = json::parse(t, nullptr, false);
  return j.is_discarded() ? json() : j;
}

// A CSV file as rows of name -> text (quoted fields with commas and "" inside)
typedef std::map<std::string, std::string> CsvRow;
inline std::vector<CsvRow> ReadCsvFile(const std::string &path)
{
  std::ifstream in(path);
  std::vector<CsvRow> rows;
  if(!in) return rows;
  std::stringstream ss;
  ss << in.rdbuf();
  std::string t = ss.str();
  std::vector<std::vector<std::string>> table(1);
  std::string field;
  bool quoted = false;
  for(size_t i = 0; i < t.size(); i++) {
    char c = t[i];
    if(quoted) {
      if(c == '"' && i + 1 < t.size() && t[i + 1] == '"') { field += '"'; i++; }
      else if(c == '"') quoted = false;
      else field += c;
    }
    else if(c == '"') quoted = true;
    else if(c == ',') { table.back().push_back(field); field.clear(); }
    else if(c == '\n' || c == '\r') {
      if(c == '\r' && i + 1 < t.size() && t[i + 1] == '\n') i++;
      table.back().push_back(field); field.clear();
      table.emplace_back();
    }
    else field += c;
  }
  if(!field.empty() || !table.back().empty()) table.back().push_back(field);
  if(table.empty()) return rows;
  const std::vector<std::string> &head = table[0];
  for(size_t r = 1; r < table.size(); r++) {
    if(table[r].size() < 2) continue;
    CsvRow row;
    for(size_t c = 0; c < head.size() && c < table[r].size(); c++) row[head[c]] = table[r][c];
    rows.push_back(row);
  }
  return rows;
}

inline double CsvNum(const CsvRow &r, const char *key, double dflt = 0)
{
  auto it = r.find(key);
  if(it == r.end() || it->second.empty()) return dflt;
  char *end = nullptr;
  double v = strtod(it->second.c_str(), &end);
  return end && end != it->second.c_str() ? v : dflt;
}
inline std::string CsvStr(const CsvRow &r, const char *key)
{
  auto it = r.find(key);
  return it == r.end() ? std::string() : it->second;
}

// A file's modification time (0 when missing): the windows re-read only what changed
inline time_t FileMtime(const std::string &path)
{
  struct stat st;
  return stat(path.c_str(), &st) == 0 ? st.st_mtime : 0;
}

template <class F>
class PaintPanel : public wxPanel {
public:
  PaintPanel(wxWindow *parent, int height, F draw) : wxPanel(parent, wxID_ANY), draw_(draw) {
    SetBackgroundStyle(wxBG_STYLE_PAINT);
    SetMinSize(wxSize(-1, height));
    Bind(wxEVT_PAINT, [this](wxPaintEvent &) {
      wxAutoBufferedPaintDC pdc(this);
      wxGCDC dc(pdc);
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(pal.bg));
      dc.DrawRectangle(GetClientRect());
      draw_(dc, GetClientSize());
    });
    Bind(wxEVT_SIZE, [this](wxSizeEvent &e) { Refresh(); e.Skip(); });
  }
private:
  F draw_;
};

// A report table: widths in characters (a bigger font never cuts them), negative = right aligned;
// every other row light blue (personal, 2026-10-29: striped rows are easier to read)
class ScoreTable : public wxListCtrl {
public:
  ScoreTable(wxWindow *parent, const std::vector<std::pair<std::string, int>> &columns)
    : wxListCtrl(parent, wxID_ANY, wxDefaultPosition, wxDefaultSize, wxLC_REPORT | wxLC_HRULES | wxLC_SINGLE_SEL) {
    int cw = GetCharWidth();
    for(size_t i = 0; i < columns.size(); i++) {
      int w = columns[i].second;
      InsertColumn((long)i, wxString::FromUTF8(columns[i].first), w < 0 ? wxLIST_FORMAT_RIGHT : wxLIST_FORMAT_LEFT,
                   abs(w) * cw);
    }
  }
  void SetRows(const std::vector<std::vector<std::string>> &rows, const std::vector<wxColour> &colours = {}) {
    Freeze();
    long top = GetItemCount() ? GetTopItem() : 0;
    DeleteAllItems();
    wxColour band = wxSystemSettings::GetAppearance().IsDark() ? wxColour(0x1c, 0x2a, 0x3a) : wxColour(0xdc, 0xeb, 0xfb);
    for(size_t r = 0; r < rows.size(); r++) {
      long item = InsertItem((long)r, wxString::FromUTF8(rows[r].empty() ? "" : rows[r][0]));
      for(size_t c = 1; c < rows[r].size(); c++) SetItem(item, (long)c, wxString::FromUTF8(rows[r][c]));
      if(r < colours.size() && colours[r].IsOk()) SetItemTextColour(item, colours[r]);
      if(r % 2) SetItemBackgroundColour(item, band);
    }
    if(top > 0 && top < GetItemCount()) EnsureVisible(std::min<long>(GetItemCount() - 1, top + GetCountPerPage() - 1));
    Thaw();
  }
};

inline double NiceStep(double range, int ticks)
{
  double raw = range / std::max(1, ticks), mag = pow(10, floor(log10(raw > 0 ? raw : 1)));
  for(double m : { 1.0, 2.0, 2.5, 5.0, 10.0 }) if(m * mag >= raw) return m * mag;
  return 10 * mag;
}

// Bars by category (x labels), one bar per series in each category; NaN values are left out.
// A dashed line at `base`; values labelled above the bars when there is room.
struct BarSeries { std::string name; wxColour colour; std::vector<double> values; };
inline void DrawBars(wxDC &dc, const wxRect &r, const std::string &title, const std::vector<std::string> &labels,
                     const std::vector<BarSeries> &series, double base, const char *fmt)
{
  dc.SetPen(wxPen(pal.border, 1)); dc.SetBrush(wxBrush(pal.surface));
  dc.DrawRoundedRectangle(r, 8);
  wxFont small = UiFont(8), head = UiFont(9, true);
  Text(dc, title, r.x + 12, r.y + 8, pal.text2, head);
  int lx = r.x + r.width - 12;
  for(auto it = series.rbegin(); it != series.rend(); ++it) {   // legend, right aligned
    int w = TextWidth(dc, it->name, small);
    lx -= w;
    Text(dc, it->name, lx, r.y + 9, it->colour, small);
    lx -= 14;
    dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(it->colour)); dc.DrawRectangle(lx, r.y + 11, 10, 9);
    lx -= 10;
  }
  int left = r.x + 56, right = r.x + r.width - 14, top = r.y + 34, bottom = r.y + r.height - 24;
  double lo = base, hi = base;
  bool any = false;
  for(const BarSeries &s : series) for(double v : s.values) if(!std::isnan(v)) { lo = std::min(lo, v); hi = std::max(hi, v); any = true; }
  if(!any || labels.empty() || right - left < 40) { Text(dc, "no data yet", left, top + 10, pal.muted, UiFont(9)); return; }
  if(hi - lo < 1e-9) hi = lo + 1;
  double step = NiceStep(hi - lo, 4);
  lo = floor(lo / step) * step; hi = ceil(hi / step) * step;
  auto Y = [&](double v) { return bottom - (int)((v - lo) / (hi - lo) * (bottom - top)); };
  for(double v = lo; v <= hi + step / 2; v += step) {
    dc.SetPen(wxPen(pal.grid, 1)); dc.DrawLine(left, Y(v), right, Y(v));
    std::string l = Fmt(fmt, v);
    Text(dc, l, left - 6 - TextWidth(dc, l, small), Y(v) - 7, pal.muted, small);
  }
  dc.SetPen(wxPen(pal.text2, 1, wxPENSTYLE_SHORT_DASH)); dc.DrawLine(left, Y(base), right, Y(base));
  int n = (int)labels.size(), ns = std::max<int>(1, (int)series.size());
  double slot = (double)(right - left) / n;
  int bw = std::max(2, (int)(slot * 0.8 / ns));
  for(int i = 0; i < n; i++) {
    int x0 = left + (int)(slot * i + slot * 0.1);
    for(int k = 0; k < ns; k++) {
      if(i >= (int)series[k].values.size() || std::isnan(series[k].values[i])) continue;
      double v = series[k].values[i];
      int y0 = Y(base), y1 = Y(v), x = x0 + k * bw;
      dc.SetPen(*wxTRANSPARENT_PEN); dc.SetBrush(wxBrush(series[k].colour));
      dc.DrawRectangle(x, std::min(y0, y1), bw - 1, std::max(1, abs(y1 - y0)));
      if(bw >= 26) {
        std::string l = Fmt(fmt, v);
        int tw = TextWidth(dc, l, small);
        Text(dc, l, x + (bw - tw) / 2, v >= base ? y1 - 14 : y1 + 2, pal.text2, small);
      }
    }
    std::string l = labels[i];
    int tw = TextWidth(dc, l, small);
    if(slot >= tw + 4 || i % std::max(1, (int)((tw + 8) / slot) + 1) == 0)
      Text(dc, l, left + (int)(slot * i + (slot - tw) / 2), bottom + 5, pal.muted, small);
  }
}

} // namespace osamon

#endif // __OSAMON_SCORE_WIDGETS_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
