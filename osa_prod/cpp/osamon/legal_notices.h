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

// legal_notices.h - Help > About / Legal Notices for every OSA window (GNU GPL v3 section 7(b) of NOTICE: an
// interactive program shows the NOTICE). One helper for all the wx windows: the NOTICE text and the OSA version are
// built into the program at configure time (cmake reads the repo's NOTICE and version.txt into
// <build>/generated/legal_notices_text.h), so a window shows the notice that shipped with it.
//
//   osamon::AddLegalNoticesMenu(frame)   adds Help > About / Legal Notices (a Help menu, and a menu bar when the
//                                        window has none); call it after the window's own SetMenuBar, if any
//   osamon::ShowLegalNotices(parent)     the dialog: program, version, copyright, the license summary and NOTICE
#ifndef __OSAMON_LEGAL_NOTICES_HPP__
#define __OSAMON_LEGAL_NOTICES_HPP__

#include <wx/wx.h>

#include <string>

namespace osamon {

const char *OsaNoticeText();      // the repo's NOTICE file, as built
const char *OsaVersionText();     // the repo's version.txt, as built
std::string LegalSummaryText();   // the short license summary shown above NOTICE

void ShowLegalNotices(wxWindow *parent);
void AddLegalNoticesMenu(wxFrame *frame);

}  // namespace osamon

#endif  // __OSAMON_LEGAL_NOTICES_HPP__
