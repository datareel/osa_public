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

OSA monitor: the regression control tab (human error correction). For
each regression model (sip, sip_trader) it shows the corrections in
force and sets the owner's override in
~/osa_data/db/regression/<model>/human.json (else the old
var/osa_regression/<model>/human.json until the migration; the reader is
python/osa_sip/osa_sip/regression/human.py): apply on or off, sessions
off, strength 0-100 %, and freeze on the current fit (copied to
frozen.json). Every change is confirmed and recorded in
~/osa_data/db/monitor/human_actions.jsonl (else the old var/osa_monitor one).
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_REGRESSION_CONTROL_HPP__
#define __OSAMON_REGRESSION_CONTROL_HPP__

#include <wx/wx.h>

#include <algorithm>
#include <functional>
#include <string>

#include "nlohmann/json.hpp"

namespace osamon {

class RegressionControlPanel : public wxScrolledWindow {
public:
  RegressionControlPanel(wxWindow *parent, const std::string &data_root, const std::string &osa_home,
                         std::function<std::string()> mode, const std::string &api = "webull");
  void UpdateState();           // re-reads the corrections and the overrides
  void SetApi(const std::string &api) { api_ = api; UpdateState(); }   // the broker whose fits it shows
  void SetRoot(const std::string &root) { root_ = root; UpdateState(); }   // a SIP model core's data root

private:
  struct Model {
    std::string name, title;    // sip / SIP model, sip_trader / SIP trader
    wxStaticText *fit, *state;
    wxCheckBox *apply, *off[3], *freeze;
    wxSlider *strength;
    wxStaticText *strength_label;
  };
  void Build(Model &m, wxSizer *s);
  void Save(Model &m, const std::string &what, std::function<void(nlohmann::json &)> change);
  std::string Dir(const Model &m) const;            // var/osa_regression/<model>: this node's fits
  std::string Override(const Model &m, const std::string &name) const;   // db/regression/<model>/<name>, else var/
  std::string FitText(const Model &m) const;
  int WrapWidth() const { return std::max(200, GetClientSize().GetWidth() - 24); }   // text wraps inside the panel

  std::string root_, home_, api_;
  std::function<std::string()> mode_;
  Model models_[2];
  wxTextCtrl *reason_;
  wxStaticText *note_;
  bool ok_ = false;
};

} // namespace osamon

#endif // __OSAMON_REGRESSION_CONTROL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
