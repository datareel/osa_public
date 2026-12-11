// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/29/2026
// Date Last Modified: 10/29/2026
// Copyright (c) 2001-2026 DataReel Software Development
// SPDX-License-Identifier: GPL-3.0-or-later
// ----------------------------------------------------------- //
// ------------- Program Description and Details ------------- //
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

OSA monitor: background commands
*/
// ----------------------------------------------------------- //
#include "command_runner.h"

#include <wx/log.h>
#include <wx/stream.h>

#include <exception>

namespace osamon {

CommandRunner::CommandRunner()
{
  timer_.Bind(wxEVT_TIMER, [this](wxTimerEvent &) { Drain(); });
  Bind(wxEVT_END_PROCESS, &CommandRunner::OnEnd, this);
}

CommandRunner::~CommandRunner()
{
  timer_.Stop();
  if(process_) { process_->Detach(); process_ = nullptr; }
}

void CommandRunner::Run(const std::vector<std::string> &argv, const std::string &input, Done done)
{
  queue_.push_back({argv, input, done});
  if(!process_) Start();
}

void CommandRunner::Start()
{
  while(!queue_.empty() && !process_) {
    job_ = queue_.front();
    queue_.pop_front();
    out_.clear(); err_.clear();
    std::vector<const char *> argv;
    for(const std::string &s : job_.argv) argv.push_back(s.c_str());
    argv.push_back(nullptr);
    process_ = new wxProcess(this);
    process_->Redirect();
    long pid = wxExecute(argv.data(), wxEXEC_ASYNC, process_);
    if(pid <= 0) {
      delete process_; process_ = nullptr;
      if(job_.done) job_.done(-1, "", "could not start " + job_.argv[0]);
      continue;
    }
    wxOutputStream *in = process_->GetOutputStream();
    if(in) {
      if(!job_.input.empty()) in->Write(job_.input.data(), job_.input.size());
      process_->CloseOutput();      // end of stdin
    }
    timer_.Start(50);
  }
}

static void ReadAvailable(wxInputStream *in, std::string &to)
{
  if(!in) return;
  char buf[8192];
  while(in->CanRead()) {
    in->Read(buf, sizeof(buf));
    size_t n = in->LastRead();
    if(n == 0) break;
    to.append(buf, n);
  }
}

void CommandRunner::Drain()
{
  if(!process_) { timer_.Stop(); return; }
  ReadAvailable(process_->GetInputStream(), out_);
  ReadAvailable(process_->GetErrorStream(), err_);
}

void CommandRunner::OnEnd(wxProcessEvent &e)
{
  if(!process_) return;
  timer_.Stop();
  // the rest of the output, up to the end of the pipes
  for(wxInputStream *in : { process_->GetInputStream(), process_->GetErrorStream() }) {
    if(!in) continue;
    std::string &to = in == process_->GetInputStream() ? out_ : err_;
    char buf[8192];
    while(true) {
      in->Read(buf, sizeof(buf));
      size_t n = in->LastRead();
      if(n == 0) break;
      to.append(buf, n);
    }
  }
  delete process_;
  process_ = nullptr;
  Job job = job_;
  std::string out = out_, err = err_;
  try {
    if(job.done) job.done(e.GetExitCode(), out, err);
  }
  catch(const std::exception &error) {     // a bad answer must never close the window
    wxLogWarning("%s: %s", wxString::FromUTF8(job.argv.empty() ? "" : job.argv.back()), error.what());
  }
  if(!process_) Start();
}

} // namespace osamon
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
