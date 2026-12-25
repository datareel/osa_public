// SPDX-License-Identifier: GPL-3.0-or-later
// edge_rules.h: model edge_rules, a PRIVATE CORE STUB in this public copy. The edge cores' rules are private and are
// not published (docs/edge_cores.md). The stub keeps the interface the runner and the SIP manager call: EdgeInput and
// make_edge_strategy, whose model watches nothing, places no order and reports "private core stub" in its status.
// The public tree's guard (python/tests/guards/test_private_stubs.py) fails if real logic comes back here.
#ifndef OSA_EDGE_RULES_H
#define OSA_EDGE_RULES_H

#include <functional>
#include <memory>
#include <string>

#include "json_io.h"
#include "strategy.h"

namespace osa {

constexpr const char *EDGE_STUB = "private core stub";

// A setup's input file as its day used it: keep() records the first use ("edge_input"); a replay gets it back (have)
struct EdgeInput {
  bool have = false;
  J content;
  std::string why;
  std::function<void(const J &content, const std::string &why)> keep;
  void used(const J &c, const std::string &w);   // the first use only
};

class PrivateEdgeStub : public Strategy {
public:
  explicit PrivateEdgeStub(std::string setup) : setup_(std::move(setup)) {}
  std::string name() const override { return "edge_stub"; }
  J status() const override;

private:
  std::string setup_;
};

// The model of an edge_rules core (the stub: every setup alike; the input is not read)
std::unique_ptr<Strategy> make_edge_strategy(const std::string &setup, const std::string &dir, const std::string &day,
                                             EdgeInput input = {});

}  // namespace osa

#endif
