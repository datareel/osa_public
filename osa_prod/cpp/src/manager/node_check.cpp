// SPDX-License-Identifier: GPL-3.0-or-later
#include "node_check.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <utility>

namespace osa {

NodeCheck::NodeCheck(std::string gate, std::string job) : gate_(std::move(gate)), job_(std::move(job)) {}

NodeCheck::~NodeCheck() { kill_child(); }

void NodeCheck::kill_child() {
  if(pid_ <= 0) return;
  ::kill(-pid_, SIGKILL);   // the gate and what it started (ssh)
  ::kill(pid_, SIGKILL);
  ::waitpid(pid_, nullptr, 0);   // returns at once after SIGKILL
  pid_ = 0;
}

bool NodeCheck::must_stop(Ts now) {
  if(gate_.empty()) return false;
  if(pid_ > 0) {
    int st = 0;
    const pid_t w = ::waitpid(pid_, &st, WNOHANG);
    if(w == 0) {
      if(now - asked_ >= 0 && now - asked_ < kTimeoutSec) return false;
      kill_child();
      no_answer_++;
    } else {
      pid_ = 0;
      if(w > 0 && WIFEXITED(st) && WEXITSTATUS(st) == 0) refused_ = no_answer_ = 0;
      else if(w > 0 && WIFEXITED(st) && WEXITSTATUS(st) == 1) refused_++, no_answer_ = 0;
      else no_answer_++;
      if(refused_ >= kRefusals) return true;
    }
  }
  if(asked_ && now >= asked_ && now - asked_ < kEverySec) return false;
  asked_ = now;
  const char *const args[] = {gate_.c_str(), job_.c_str(), nullptr};
  const pid_t p = ::fork();
  if(p == 0) {   // only calls that are safe after a fork
    ::setpgid(0, 0);
    const int nul = ::open("/dev/null", O_RDWR);
    if(nul >= 0) ::dup2(nul, 0), ::dup2(nul, 1), ::dup2(nul, 2);
    ::execv(args[0], const_cast<char *const *>(args));
    ::_exit(127);
  }
  if(p < 0) {
    no_answer_++;
    return false;
  }
  ::setpgid(p, p);   // here too: the child may not have got to it yet
  pid_ = p;
  return false;
}

}  // namespace osa
