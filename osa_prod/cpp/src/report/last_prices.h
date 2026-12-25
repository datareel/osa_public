// SPDX-License-Identifier: GPL-3.0-or-later
// The last price a core itself traded on: the last bar close of each symbol in a day folder's inputs.jsonl (the windows,
// the trade report).
#pragma once
#include <map>
#include <string>
#include <vector>

#include "types.h"

namespace osa {

struct LastPrice {
  double price = 0;
  Ts t = 0;
  std::string at;   // HH:MM:SS ET
};
// A symbol with no bar is left out. The last tail_bytes of the file are read first
std::map<std::string, LastPrice> last_bar_prices(const std::string &day_folder, const std::vector<std::string> &symbols,
                                                 size_t tail_bytes = 262144);

}  // namespace osa
