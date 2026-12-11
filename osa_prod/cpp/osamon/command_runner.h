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

OSA monitor: run a command in the background (argv, optional text on
its stdin) and get its exit code and output in the GUI thread. Output is
read while the command runs, so a large answer never fills the pipe.
One command at a time per runner; later ones wait in a queue.
*/
// ----------------------------------------------------------- //
#ifndef __OSAMON_COMMAND_RUNNER_HPP__
#define __OSAMON_COMMAND_RUNNER_HPP__

#include <wx/wx.h>
#include <wx/process.h>

#include <deque>
#include <functional>
#include <string>
#include <vector>

namespace osamon {

class CommandRunner : public wxEvtHandler {
public:
  using Done = std::function<void(int rc, const std::string &out, const std::string &err)>;
  CommandRunner();
  ~CommandRunner() override;
  void Run(const std::vector<std::string> &argv, const std::string &input, Done done);
  bool Busy() const { return process_ != nullptr || !queue_.empty(); }

private:
  struct Job { std::vector<std::string> argv; std::string input; Done done; };
  void Start();
  void Drain();
  void OnEnd(wxProcessEvent &e);
  std::deque<Job> queue_;
  Job job_;
  wxProcess *process_ = nullptr;
  std::string out_, err_;
  wxTimer timer_;
};

} // namespace osamon

#endif // __OSAMON_COMMAND_RUNNER_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
