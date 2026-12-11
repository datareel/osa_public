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

OSA monitor: the trader control panel (human bias and human error
correction). Every action runs one of the SIP trader's own commands
(automate/osa_trader.sh kill, unkill, flatten) of the installed
osa_prod checkout, after a confirmation that shows the exact command.
A command that finds a trader run holding the lock is retried until the
lock is free. Every action is recorded in
~/osa_data/db/monitor/human_actions.jsonl (else the old var/osa_monitor one).
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_TRADER_CONTROL_HPP__
#define __OSAMON_TRADER_CONTROL_HPP__

#include <wx/wx.h>
#include <wx/listctrl.h>
#include <wx/process.h>

#include <algorithm>
#include <array>
#include <functional>

#include "nlohmann/json.hpp"
#include "trader_model.h"
#include <string>
#include <vector>

namespace osamon {

// One kill file of the trader (trading/KILL or trading/KILL_<mode>)
struct KillFile {
  bool present = false;
  std::string path, reason, category, time, auto_reset_at;
  std::string Text() const;     // one line for the panel
};
KillFile ReadKillFile(const std::string &path);

std::string DefaultOsaHome();   // $OSA_REPO or ~/git/osa_prod

class TraderControlPanel : public wxPanel {
public:
  TraderControlPanel(wxWindow *parent, const std::string &data_root, const std::string &osa_home,
                     std::function<std::string()> mode, const std::string &api = "webull");
  // The menu of one ticker's controls (block, size, buy offset, cancel buys, sell now), at the mouse
  void TickerMenu(wxWindow *at, const Lane &lane);
  void UpdateState();           // re-reads the kill files (call when the view polls)
  void SetApi(const std::string &api) { api_ = api; sent_.clear(); UpdateState(); }   // the broker it controls
  const std::string &Api() const { return api_; }
  // The SIP model core it controls: its data root, and for a dev core "--core NAME" on every command
  void SetCore(const std::string &name, const std::string &root, bool production) {
    core_ = production ? std::string() : name; root_ = root; sent_.clear(); UpdateState();
  }
  std::function<void()> on_done;   // after each command, so the view can re-read its files
  // Tests only: run action i without the confirmation. Refused unless the mode is dry_run and the
  // checkout is not the default one, so it can never act on paper or live trading.
  bool TestRun(size_t i);
  size_t ActionCount() const { return actions_.size(); }
  // The trader's human lines of today: a command shows done only once the ledger says so
  void UpdateCommands(const std::vector<TraderEvent> &events);

private:
  struct Action {
    std::string label, what;    // button label, what it does (shown in the confirmation)
    std::vector<std::string> args;   // osa_trader.sh arguments; @MODE and @REASON are replaced
    bool needs_reason;
  };
  void Ask(const Action &a, bool confirmed = false);
  void Run();
  void OnEnd(wxProcessEvent &e);
  void Log(const std::string &line, const wxColour &c = wxNullColour);
  void Record(int rc, const std::string &output);
  // Human controls (trading/<api>/<mode>/human): change one with a confirmation, then save it
  bool Confirm(const std::string &title, const std::string &what);
  void SetPause(const char *session, bool on);
  void SetTicker(const std::string &ticker, const char *key, const nlohmann::json &value, const std::string &what);
  void Command(const std::string &ticker, const std::string &action, const std::string &what,
               const nlohmann::json &extra = nlohmann::json::object());
  void RecordHuman(const std::string &action, const std::string &ticker, const std::string &detail, bool ok);
  std::string HumanPath() const;
  int WrapWidth() const { return std::max(200, GetClientSize().GetWidth() - 24); }   // text wraps inside the panel

  std::string root_, home_, api_, core_;   // core_: a dev core's name ("" for the production core)
  wxCheckBox *pause_[4];
  wxStaticText *human_state_, *human_note_;
  wxListCtrl *commands_;
  std::vector<std::array<std::string, 4>> sent_;   // commands this window wrote: id, ticker, action, time
  bool human_ok_ = false;
  std::function<std::string()> mode_;
  std::vector<Action> actions_;
  std::vector<wxButton *> buttons_;
  wxStaticText *mode_kill_, *all_kill_, *busy_;
  wxTextCtrl *reason_, *log_;
  wxTimer retry_;
  wxProcess *process_ = nullptr;
  std::vector<std::string> argv_;   // the running command
  std::string action_label_, action_mode_, action_reason_;
  int tries_ = 0;
};

} // namespace osamon

#endif // __OSAMON_TRADER_CONTROL_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
