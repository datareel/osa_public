// SPDX-License-Identifier: GPL-3.0-or-later
// gui_common.h: what the osa_prod windows share besides view_common (wxWidgets 3.3, the static build):
//   WindowOptions  --data=DIR (default $OSA_PROD_DATA or <home>/osa_prod_data), --osa-data=DIR (the old OSA's files, read
//                  only: $OSA_DATA or <home>/osa_data), --core=NAME, --day=YYYY-MM-DD, --snapshot=FILE (write
//                  the window to a PNG once it has its data, then exit: the headless check), --tab=N (the page
//                  shown first), --help
//   ArmSnapshot    the snapshot (ooa_prod's: the window's own pixels through GTK, looked up with dlsym)
//   ListColumns / ListFill / ListSelected   report-view wxListCtrl helpers (rows of strings, selection kept)
//   PollTimer      the 5 s re-read of the files
//   TablePage      a page of one InfoTable (gui_model_pages.h): a note line, an optional bar, the list, the selected
//                  row's detail text
#ifndef OSA_GUI_COMMON_H
#define OSA_GUI_COMMON_H

#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/splitter.h>

#include <functional>
#include <string>
#include <utility>
#include <vector>

namespace osagui {

struct InfoTable;

struct WindowOptions {
  std::string data, osa_data, core, day, snapshot;
  std::string symbol;   // --symbol=SYM: the ticker a window starts with (the manual trade ticket, the news filter)
  int snapshot_delay_ms = 2500;
  int tab = 0;   // --tab=N: the page shown first (0 = the first)
  // Parse argv; false (after printing usage) when the program should exit with `exit_code`
  bool Parse(int argc, char **argv, const char *program, const char *description, int &exit_code);
};

// Write the frame to `file` once ready() says it has its data (checked every 250 ms after delay_ms), then end the
// program with exit code 0 (1 when the PNG could not be written)
void ArmSnapshot(wxFrame *frame, const std::string &file, int delay_ms, std::function<bool()> ready);

// Columns once (a name starting with '<' is a left-aligned text column; the first column is always left), then rows
void ListColumns(wxListCtrl *l, const std::vector<std::pair<std::string, int>> &cols);
void ListFill(wxListCtrl *l, const std::vector<std::vector<std::string>> &rows);
long ListSelected(wxListCtrl *l);

// A timer calling fn every ms milliseconds on the frame
void PollEvery(wxFrame *frame, int ms, std::function<void()> fn);

// A wxChoice's items replaced, the selection kept by text (else `fallback`, else the first)
void ChoiceFill(wxChoice *c, const std::vector<std::string> &items, const std::string &fallback = "");
std::string ChoiceText(wxChoice *c);
// The same for a list of days, newest first: a window that shows the newest day moves to a new one when it starts (a
// window left open overnight is not stuck on yesterday); an older day picked by hand stays
void DayFill(wxChoice *c, const std::vector<std::string> &days, const std::string &fallback = "");

// One InfoTable on a page: the note above (orange when it warns), `bar` (may be null) for the page's own controls,
// the list, and the selected row's detail below. Set() keeps the selection (by the first column).
class TablePage : public wxPanel {
public:
  TablePage(wxWindow *parent, bool with_bar = false);
  void Set(const InfoTable &t);
  wxBoxSizer *bar = nullptr;   // the page's controls (with_bar), on the note's line
  wxListCtrl *list = nullptr;
  wxTextCtrl *detail = nullptr;
  long Selected() const { return ListSelected(list); }
  std::string Cell(long row, int col) const;

private:
  wxStaticText *note_ = nullptr;
  std::vector<std::string> details_, cols_;
};

}  // namespace osagui

#endif
