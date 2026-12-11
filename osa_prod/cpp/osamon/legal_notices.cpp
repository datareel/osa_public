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

// legal_notices.cpp - Help > About / Legal Notices for every OSA window (see legal_notices.h)
#include "legal_notices.h"

#include <wx/filename.h>
#include <wx/stdpaths.h>

#include "legal_notices_text.h"   // generated: OSA_NOTICE_TEXT, OSA_VERSION_TEXT

namespace osamon {

const char *OsaNoticeText() { return OSA_NOTICE_TEXT; }
const char *OsaVersionText() { return OSA_VERSION_TEXT; }

std::string LegalSummaryText()
{
  return "Open Stock Analysis (OSA) is free software: you can redistribute it and/or modify it under the terms of "
         "the GNU General Public License as published by the Free Software Foundation, either version 3 of the "
         "License, or (at your option) any later version, with the additional terms in NOTICE (below).\n\n"
         "It comes with ABSOLUTELY NO WARRANTY. It is not financial advice: it is only for data analysis.\n\n"
         "The full license text is in the file LICENSE (https://www.gnu.org/licenses/gpl-3.0.html). The vendored "
         "DataReel library is GNU LGPL v3 or later (COPYING.LESSER); the other third-party components and their "
         "licenses are in THIRD_PARTY_NOTICES.txt. OSA is released as source code only: this program was built "
         "from the osa_prod repository (README.md, Build and test).";
}

static wxString ProgramName()
{
  return wxFileName(wxStandardPaths::Get().GetExecutablePath()).GetName();
}

void ShowLegalNotices(wxWindow *parent)
{
  wxDialog dlg(parent, wxID_ANY, "About / Legal Notices", wxDefaultPosition, wxDefaultSize,
               wxDEFAULT_DIALOG_STYLE | wxRESIZE_BORDER);
  wxBoxSizer *top = new wxBoxSizer(wxVERTICAL);

  wxString version = wxString::FromUTF8(OSA_VERSION_TEXT).Trim().Trim(false);
  wxStaticText *title = new wxStaticText(&dlg, wxID_ANY, ProgramName() + " - Open Stock Analysis (OSA) " + version);
  wxFont bold = title->GetFont();
  bold.SetWeight(wxFONTWEIGHT_BOLD);
  bold.SetPointSize(bold.GetPointSize() + 2);
  title->SetFont(bold);
  top->Add(title, 0, wxLEFT | wxRIGHT | wxTOP, 14);
  top->Add(new wxStaticText(&dlg, wxID_ANY, "Copyright (C) 2022-2026 DataReel Software Development"), 0,
           wxLEFT | wxRIGHT | wxTOP, 14);

  wxStaticText *summary = new wxStaticText(&dlg, wxID_ANY, wxString::FromUTF8(LegalSummaryText()));
  summary->Wrap(dlg.FromDIP(620));
  top->Add(summary, 0, wxALL, 14);

  wxTextCtrl *notice = new wxTextCtrl(&dlg, wxID_ANY, wxString::FromUTF8(OSA_NOTICE_TEXT), wxDefaultPosition,
                                      dlg.FromDIP(wxSize(640, 320)), wxTE_MULTILINE | wxTE_READONLY);
  notice->SetFont(wxFont(wxFontInfo(9).Family(wxFONTFAMILY_TELETYPE)));
  top->Add(notice, 1, wxEXPAND | wxLEFT | wxRIGHT, 14);

  wxStdDialogButtonSizer *buttons = dlg.CreateStdDialogButtonSizer(wxOK);
  top->Add(buttons, 0, wxEXPAND | wxALL, 10);
  dlg.SetSizerAndFit(top);
  dlg.CentreOnParent();
  dlg.ShowModal();
}

void AddLegalNoticesMenu(wxFrame *frame)
{
  wxMenuBar *bar = frame->GetMenuBar();
  if(!bar) {
    bar = new wxMenuBar;
    frame->SetMenuBar(bar);
  }
  int at = bar->FindMenu("Help");
  wxMenu *help = at == wxNOT_FOUND ? nullptr : bar->GetMenu(at);
  if(!help) {
    help = new wxMenu;
    bar->Append(help, "&Help");
  }
  wxMenuItem *item = help->Append(wxID_ABOUT, "&About / Legal Notices...",
                                  "The OSA version, its license (GNU GPL v3 or later) and NOTICE");
  frame->Bind(wxEVT_MENU, [frame](wxCommandEvent &) { ShowLegalNotices(frame); }, item->GetId());
}

}  // namespace osamon
