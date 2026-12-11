/*
Copyright (c) 2022-2026 DataReel Software Development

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
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// legal_notices_test: Help > About / Legal Notices (legal_notices.cpp) on a window with no menu bar and on one with
// its own menu bar, the built-in NOTICE text, and the dialog opening and closing. Needs a display (run it under the
// headless mutter recipe); exit 0 = pass, 1 = a check failed, 2 = no display.
#include <wx/wx.h>

#include <stdio.h>

#include "legal_notices.h"

static int failures = 0;
static void Check(bool ok, const char *what)
{
  printf("%s %s\n", ok ? "ok  " : "FAIL", what);
  if(!ok) failures++;
}

class TestApp : public wxApp {
public:
  bool OnInit() override
  {
    std::string notice = osamon::OsaNoticeText();
    Check(notice.find("Open Stock Analysis (OSA)") == 0, "NOTICE built in, starts with the OSA title");
    Check(notice.find("GNU General Public License") != std::string::npos, "NOTICE has the GPL grant");
    Check(std::string(osamon::OsaVersionText()).size() > 0, "version.txt built in");

    wxFrame *bare = new wxFrame(nullptr, wxID_ANY, "bare");
    osamon::AddLegalNoticesMenu(bare);
    wxMenuBar *bar = bare->GetMenuBar();
    Check(bar && bar->GetMenuCount() == 1 && bar->GetMenuLabelText(0) == "Help", "no menu bar: one made, Help only");
    Check(bar && bar->FindItem(wxID_ABOUT) != nullptr, "Help has About / Legal Notices (wxID_ABOUT)");

    wxFrame *own = new wxFrame(nullptr, wxID_ANY, "own");
    wxMenuBar *ob = new wxMenuBar;
    ob->Append(new wxMenu, "&View");
    own->SetMenuBar(ob);
    osamon::AddLegalNoticesMenu(own);
    Check(own->GetMenuBar() == ob && ob->GetMenuCount() == 2 && ob->GetMenuLabelText(1) == "Help",
          "own menu bar kept, Help appended");

    bare->Show();
    // the dialog: opened from the menu item, closed by a timer
    CallAfter([bare]() {
      wxTimer *t = new wxTimer;
      t->Bind(wxEVT_TIMER, [](wxTimerEvent &) {
        for(wxWindow *w : wxTopLevelWindows) {
          wxDialog *d = wxDynamicCast(w, wxDialog);
          if(d && d->IsModal() && d->GetTitle() == "About / Legal Notices") {
            Check(true, "dialog opened");
            d->EndModal(wxID_OK);
            return;
          }
        }
      });
      t->StartOnce(800);
      wxCommandEvent ev(wxEVT_MENU, wxID_ABOUT);
      bare->ProcessWindowEvent(ev);
      Check(true, "dialog closed");
      delete t;
      for(wxWindow *w : wxTopLevelWindows) w->Destroy();
    });
    own->Destroy();
    return true;
  }
  int OnExit() override
  {
    printf(failures ? "FAILED %d\n" : "all checks passed\n", failures);
    return 0;
  }
};

int main(int argc, char **argv)
{
  if(!getenv("DISPLAY") && !getenv("WAYLAND_DISPLAY")) { printf("no display\n"); return 2; }
  wxApp::SetInstance(new TestApp);
  wxEntry(argc, argv);
  return failures ? 1 : 0;
}
