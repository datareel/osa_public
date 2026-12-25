// SPDX-License-Identifier: GPL-3.0-or-later
// view_common.h: colours, number formats, drawing helpers, messages, the OSA icon and the Help menu shared by the osa_prod
// windows (adapted from ooa_prod's cpp/src/gui/view_common, itself from the old OSA's cpp/osamon).
#ifndef OSA_VIEW_COMMON_H
#define OSA_VIEW_COMMON_H

#include <wx/wx.h>

#include <string>
#include <vector>

#include "nlohmann/json.hpp"

namespace osagui {

using ojson = nlohmann::json;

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
double JNum(const ojson &j, const char *key, double dflt = 0);
std::string JStr(const ojson &j, const char *key);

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

// Messages in our own dialog instead of the GTK message box (which cuts text off at a large
// desktop font): the text wraps and scrolls, the dialog is sized to it within the screen.
// Ask returns true for the yes button; no is the default (Enter and Esc pick it).
enum class MsgKind { info, warning, error };
bool Ask(wxWindow *parent, const wxString &title, const wxString &text, const wxString &yes,
         const wxString &no = "Cancel", MsgKind kind = MsgKind::warning, const wxColour &yes_colour = wxNullColour);
void Tell(wxWindow *parent, const wxString &title, const wxString &text, MsgKind kind = MsgKind::info);

// The OSA icon (the site style OSA icon, embedded in osa_icon_png.h) on a frame's title bar and task bar entry
void SetOsaIcons(wxTopLevelWindow *win);

// Help > Legal Notices (the repo's NOTICE, embedded at build time) and Help > About OSA (version, copyright, the
// GNU GPL v3 or later, no warranty), added to the frame's menu bar (one is made when it has none)
void AddOsaHelpMenu(wxFrame *frame);

} // namespace osagui

#endif // OSA_VIEW_COMMON_H
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
