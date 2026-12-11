// ------------------------------- //
// -------- Start of File -------- //
// ------------------------------- //
// ----------------------------------------------------------- //
// C++ Source Code File
// C++ Compiler Used: GNU
// Produced By: DataReel Software Development Team
// File Creation Date: 10/31/2026
// Date Last Modified: 10/31/2026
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

osa_settings: the settings service process, see service_client.h
*/
// ----------------------------------------------------------- //
#include "service_client.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <cstring>

namespace osaset {

static void NonBlocking(int fd) { fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK); }

bool ServiceClient::Start()
{
  if(pid_ > 0) return true;
  if(argv_.empty()) { error_ = "no settings service command"; return false; }
  signal(SIGPIPE, SIG_IGN);
  int pin[2], pout[2], perr[2];
  if(pipe(pin) != 0) { error_ = strerror(errno); return false; }
  if(pipe(pout) != 0) { close(pin[0]); close(pin[1]); error_ = strerror(errno); return false; }
  if(pipe(perr) != 0) { close(pin[0]); close(pin[1]); close(pout[0]); close(pout[1]); error_ = strerror(errno); return false; }
  std::vector<char *> argv;
  for(std::string &s : argv_) argv.push_back(&s[0]);
  argv.push_back(nullptr);
  pid_t pid = fork();
  if(pid < 0) {
    error_ = strerror(errno);
    for(int fd : { pin[0], pin[1], pout[0], pout[1], perr[0], perr[1] }) close(fd);
    return false;
  }
  if(pid == 0) {
    dup2(pin[0], 0); dup2(pout[1], 1); dup2(perr[1], 2);
    for(int fd : { pin[0], pin[1], pout[0], pout[1], perr[0], perr[1] }) close(fd);
    signal(SIGPIPE, SIG_DFL);
    execvp(argv[0], argv.data());
    fprintf(stderr, "cannot start %s: %s\n", argv[0], strerror(errno));
    _exit(127);
  }
  close(pin[0]); close(pout[1]); close(perr[1]);
  in_ = pin[1]; out_ = pout[0]; err_ = perr[0];
  fcntl(in_, F_SETFD, FD_CLOEXEC); fcntl(out_, F_SETFD, FD_CLOEXEC); fcntl(err_, F_SETFD, FD_CLOEXEC);
  NonBlocking(in_); NonBlocking(out_); NonBlocking(err_);
  pid_ = pid;
  error_.clear();
  return true;
}

void ServiceClient::Send(ojson request, Reply reply)
{
  if(pid_ <= 0) {
    if(restarts_ >= 3 || !Start()) {
      ojson a = { { "ok", false }, { "error", "the settings service is not running: " + (error_.empty() ? StderrTail() : error_) } };
      if(reply) reply(a);
      return;
    }
  }
  long id = next_id_++;
  request["id"] = id;
  waiting_[id] = reply;
  outbuf_ += request.dump() + "\n";
  Write();
}

void ServiceClient::Write()
{
  while(!outbuf_.empty() && in_ >= 0) {
    ssize_t n = write(in_, outbuf_.data(), outbuf_.size());
    if(n > 0) { outbuf_.erase(0, (size_t)n); continue; }
    if(n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) return;
    Died("cannot write to the settings service");
    return;
  }
}

void ServiceClient::Poll()
{
  if(pid_ <= 0) return;
  Write();
  char buf[65536];
  while(err_ >= 0) {
    ssize_t n = read(err_, buf, sizeof(buf));
    if(n > 0) { errbuf_.append(buf, (size_t)n); if(errbuf_.size() > 16384) errbuf_.erase(0, errbuf_.size() - 8192); continue; }
    if(n == 0) { close(err_); err_ = -1; }
    break;
  }
  bool eof = false;
  while(out_ >= 0) {
    ssize_t n = read(out_, buf, sizeof(buf));
    if(n > 0) { inbuf_.append(buf, (size_t)n); continue; }
    if(n == 0) eof = true;
    break;
  }
  size_t nl;
  while((nl = inbuf_.find('\n')) != std::string::npos) {
    std::string line = inbuf_.substr(0, nl);
    inbuf_.erase(0, nl + 1);
    ojson a = ojson::parse(line, nullptr, false);
    if(!a.is_object() || !a.contains("id") || !a["id"].is_number_integer()) continue;   // not an answer
    auto it = waiting_.find(a["id"].get<long>());
    if(it == waiting_.end()) continue;
    Reply r = it->second;
    waiting_.erase(it);
    if(r) r(a);
  }
  if(eof) Died("the settings service stopped");
}

bool ServiceClient::Wait(int ms)
{
  if(pid_ <= 0 || out_ < 0) return false;
  struct pollfd p[2] = { { out_, POLLIN, 0 }, { err_, POLLIN, 0 } };
  int n = poll(p, err_ >= 0 ? 2 : 1, ms);
  Poll();
  return n > 0;
}

std::string ServiceClient::StderrTail() const
{
  std::string s = errbuf_;
  while(!s.empty() && (s.back() == '\n' || s.back() == ' ')) s.pop_back();
  size_t cut = s.size() > 1500 ? s.size() - 1500 : 0;
  return s.substr(cut);
}

void ServiceClient::Died(const std::string &why)
{
  // keep what it wrote to stderr: it says why
  if(err_ >= 0) {
    char buf[8192];
    ssize_t n;
    while((n = read(err_, buf, sizeof(buf))) > 0) errbuf_.append(buf, (size_t)n);
  }
  Stop();
  restarts_++;
  error_ = why + (StderrTail().empty() ? "" : ": " + StderrTail());
  std::map<long, Reply> waiting;
  waiting.swap(waiting_);
  for(auto &w : waiting) {
    ojson a = { { "ok", false }, { "error", error_ } };
    if(w.second) w.second(a);
  }
}

void ServiceClient::Stop()
{
  if(in_ >= 0) {
    const char *quit = "{\"cmd\": \"quit\"}\n";
    if(write(in_, quit, strlen(quit)) < 0) { /* already gone */ }
    close(in_); in_ = -1;
  }
  if(out_ >= 0) { close(out_); out_ = -1; }
  if(err_ >= 0) { close(err_); err_ = -1; }
  if(pid_ > 0) {
    // the service ends at the end of its stdin; a stuck one is stopped
    int status = 0;
    for(int i = 0; i < 20; i++) {
      if(waitpid(pid_, &status, WNOHANG) == pid_) { pid_ = -1; break; }
      usleep(10000);
    }
    if(pid_ > 0) { kill(pid_, SIGTERM); waitpid(pid_, &status, 0); }
    pid_ = -1;
  }
  outbuf_.clear();
  inbuf_.clear();
}

} // namespace osaset
// ----------------------------------------------------------- //
// ------------------------------- //
// --------- End of File --------- //
// ------------------------------- //
