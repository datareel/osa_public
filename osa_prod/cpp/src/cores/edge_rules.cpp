// SPDX-License-Identifier: GPL-3.0-or-later
// edge_rules.cpp: the PRIVATE CORE STUB of model edge_rules (edge_rules.h). No rule is published here.
#include "edge_rules.h"

namespace osa {

void EdgeInput::used(const J &c, const std::string &w) {
  if(have) return;
  have = true;
  content = c;
  why = w;
  if(keep) keep(content, why);
}

J PrivateEdgeStub::status() const { return J{{"setup", setup_}, {"stub", EDGE_STUB}}; }

std::unique_ptr<Strategy> make_edge_strategy(const std::string &setup, const std::string &, const std::string &, EdgeInput) {
  return std::make_unique<PrivateEdgeStub>(setup);
}

}  // namespace osa
