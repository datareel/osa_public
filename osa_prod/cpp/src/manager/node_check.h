// SPDX-License-Identifier: GPL-3.0-or-later
// node_check.h: is this still the computer that should trade? (CHANGELOG A473, docs/health.md)
// Cron asks the cluster's node gate ($DRTRADE_GATE: exit 0 yes, 1 no) before it starts a manager. A manager that was
// already running never asked again, so after a fail over it could trade on beside the other computer's. The running
// manager now asks the same program each minute, as a child process it never waits for.
//   * kRefusals "no" answers in a row: stop (the caller alerts and ends the manager as `osa manager stop` does; cron
//     starts it again once the gate says yes);
//   * a gate that cannot be run, ends in another way or takes too long is no answer: it stops nothing;
//   * no gate given (a computer without a cluster): nothing is asked.
#ifndef OSA_NODE_CHECK_H
#define OSA_NODE_CHECK_H

#include <sys/types.h>

#include <string>

#include "types.h"

namespace osa {

class NodeCheck {
public:
  static constexpr int kEverySec = 60, kTimeoutSec = 50, kRefusals = 3;
  NodeCheck(std::string gate, std::string job);
  ~NodeCheck();
  NodeCheck(const NodeCheck &) = delete;
  NodeCheck &operator=(const NodeCheck &) = delete;
  // Called every cycle; never waits. true: this computer may not trade any more.
  bool must_stop(Ts now);
  int refusals() const { return refused_; }
  int no_answers() const { return no_answer_; }
  pid_t asking() const { return pid_; }   // the gate running now, 0: none

private:
  void kill_child();
  std::string gate_, job_;
  pid_t pid_ = 0;
  Ts asked_ = 0;
  int refused_ = 0, no_answer_ = 0;
};

}  // namespace osa

#endif
