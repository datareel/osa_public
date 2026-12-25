// SPDX-License-Identifier: GPL-3.0-or-later
// dir_fetcher: recorded answers for the list sources (tests and replays; no network)
#include <cstdlib>

#include "list_sources.h"

namespace osa::lists {

Response DirFetcher::get(const Request &r) {
  asked.push_back(r);
  int k = ++seq_[r.label];
  std::string base = dir_ + "/" + r.label + "." + std::to_string(k);
  Response out;
  if(!read_text(base + ".json", out.body)) {
    out.error = "no recorded answer " + r.label + "." + std::to_string(k);
    return out;
  }
  std::string st;
  out.status = read_text(base + ".status", st) ? std::atoi(st.c_str()) : 200;
  return out;
}

}  // namespace osa::lists
