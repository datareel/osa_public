// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Header File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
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

osa_settings: the settings service process (osa_sip_settings.py serve).
One long running child; requests and answers are JSON lines. Poll()
reads what arrived without blocking (the window calls it from a timer)
and runs each request's callback in the caller's thread. When the
service stops, every waiting request gets {"ok": false, "error": ...}
and the next request starts it again (at most 3 restarts).
*/
// ----------------------------------------------------------- //
#ifndef __OSA_SETTINGS_SERVICE_CLIENT_HPP__
#define __OSA_SETTINGS_SERVICE_CLIENT_HPP__

#include <sys/types.h>

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "settings_model.h"

namespace osaset {

class ServiceClient {
public:
  using Reply = std::function<void(const ojson &answer)>;
  explicit ServiceClient(const std::vector<std::string> &argv) : argv_(argv) {}
  ~ServiceClient() { Stop(); }
  bool Start();                                 // false: could not start (Error() says why)
  void Send(ojson request, Reply reply);        // adds "id"
  void Poll();                                  // non-blocking
  bool Wait(int ms);                            // blocks until an answer or ms (no window yet)
  bool Pending() const { return !waiting_.empty(); }
  bool Alive() const { return pid_ > 0; }
  const std::string &Error() const { return error_; }
  std::string StderrTail() const;
  void Stop();

private:
  void Died(const std::string &why);
  void Write();
  std::vector<std::string> argv_;
  pid_t pid_ = -1;
  int in_ = -1, out_ = -1, err_ = -1;
  long next_id_ = 1;
  int restarts_ = 0;
  std::map<long, Reply> waiting_;
  std::string outbuf_, inbuf_, errbuf_, error_;
};

} // namespace osaset

#endif // __OSA_SETTINGS_SERVICE_CLIENT_HPP__
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
