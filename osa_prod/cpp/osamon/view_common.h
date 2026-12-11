// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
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

OSA monitor: colours, number formats and drawing helpers shared by the views
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_VIEW_COMMON_HPP__
#define __OSAMON_VIEW_COMMON_HPP__

#include <wx/wx.h>

#include <string>
#include <vector>

#include "trader_model.h"

namespace osamon {

// The trader's 04:00-20:00 day, the range of every timeline
const int DAY_START = 4 * 3600;
const int DAY_END = 20 * 3600;

// Colours of the views, light or dark with the desktop (pal.Load() once at start)
struct Palette {
  wxColour bg, surface, surface2, border, text, text2, muted, accent, up, down, warn, live,
           buy, sell, cancel, refused, stop, held, working, pre, post, grid;
  void Load();
};
extern Palette pal;
wxColour StateColour(const std::string &state);   // a lane state: Held, Working, ...

// Numbers
std::string Fmt(const char *fmt, double v);      // printf of one number
std::string Money(double v, bool sign = false);  // $1,234.56, $1.23M, with + when sign
double JNum(const json &j, const char *key, double dflt = 0);
std::string JStr(const json &j, const char *key);

// A window's first size: what its contents need (at least `want`), within the screen it opens on,
// centred there, so nothing starts cut off
void OpenSize(wxTopLevelWindow *w, const wxSize &want);

// Drawing
wxFont UiFont(double points, bool bold = false);
void Text(wxDC &dc, const std::string &s, int x, int y, const wxColour &c, const wxFont &f);
int TextWidth(wxDC &dc, const std::string &s, const wxFont &f);
std::string Fit(wxDC &dc, const std::string &s, int width, const wxFont &f);   // cut with "..."
void Pill(wxDC &dc, const std::string &s, int x, int y, const wxColour &c, const wxFont &f);
// A card: label, big value, up to three small lines; frame colour pal.border for a plain card
void Card(wxDC &dc, int x, int y, int w, int h, const std::string &label, const std::string &value,
          const wxColour &value_colour, const std::vector<std::string> &lines, const wxColour &frame);

// Messages in OSA's own dialog instead of the GTK message box (which cuts text off at a large
// desktop font): the text wraps and scrolls, the dialog is sized to it within the screen.
// Ask returns true for the yes button; no is the default (Enter and Esc pick it).
enum class MsgKind { info, warning, error };
bool Ask(wxWindow *parent, const wxString &title, const wxString &text, const wxString &yes,
         const wxString &no = "Cancel", MsgKind kind = MsgKind::warning, const wxColour &yes_colour = wxNullColour);
void Tell(wxWindow *parent, const wxString &title, const wxString &text, MsgKind kind = MsgKind::info);

// The broker picker of the trader windows (every broker of the SIP trader's API stack, BROKERS):
// "WeBull", "Alpaca (framework)", ...; BrokerApi(choice) is the picked broker's api name
wxChoice *BrokerChoice(wxWindow *parent, const std::string &api);

// The SIP model core picker: every core of the registry under main_root, "public (production, paper)" first;
// cores receives the list in the choice's order. SideChoice: Long / Short (the short trader's own files).
wxChoice *CoreChoice(wxWindow *parent, const std::string &main_root, const std::string &current,
                     std::vector<CoreInfo> &cores);
wxChoice *SideChoice(wxWindow *parent, const std::string &side, bool with_night = false);
inline std::string SideOf(const wxChoice *c)
{
  return c->GetSelection() == 1 ? "short" : c->GetSelection() == 2 ? "night" : "long";
}
std::string BrokerApi(const wxChoice *choice);

// The chart trading view: osa_manual_trade --view=chart (next to this program) for a ticker, filled in only
// (side long|short|sell, prefill "first=2.05,stop=1.90", mode paper unless given). It never sends: the window
// checks the ticket and asks to confirm. ChartTradeArgv is the command (empty: no osa_manual_trade here);
// OpenChartTrade starts it, returns its pid (0: not started).
std::vector<std::string> ChartTradeArgv(const std::string &ticker, const std::string &side = "",
                                        const std::string &prefill = "", const std::string &mode = "paper",
                                        const std::string &data_root = "");
long OpenChartTrade(const std::string &ticker, const std::string &side = "", const std::string &prefill = "",
                    const std::string &mode = "paper", const std::string &data_root = "");

// The OSA icon, the ocacore.com site style tile (16 to 256 pixels), on a frame's title bar and task bar entry
void SetOsaIcons(wxTopLevelWindow *win);

} // namespace osamon

#endif // __OSAMON_VIEW_COMMON_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
