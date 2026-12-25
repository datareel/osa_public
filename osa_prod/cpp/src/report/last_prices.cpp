// SPDX-License-Identifier: GPL-3.0-or-later
#include "last_prices.h"

#include <fstream>
#include <set>

#include "calendar.h"
#include "json_io.h"

namespace osa {

std::map<std::string, LastPrice> last_bar_prices(const std::string &day_folder, const std::vector<std::string> &symbols,
                                                 size_t tail_bytes) {
  std::map<std::string, LastPrice> out;
  std::set<std::string> want(symbols.begin(), symbols.end());
  if(want.empty()) return out;
  std::string path = day_folder + "/inputs.jsonl";
  // the end of the file first (the newest minutes), the whole file only when a symbol is not in them: the windows ask
  // every few seconds and a day's file is megabytes
  for(size_t span = tail_bytes;; span = 0) {
    std::ifstream in(path, std::ios::binary);
    if(!in) return out;
    in.seekg(0, std::ios::end);
    long long size = static_cast<long long>(in.tellg());
    long long from = span > 0 && size > static_cast<long long>(span) ? size - static_cast<long long>(span) : 0;
    std::string text(static_cast<size_t>(size - from), '\0');
    in.seekg(from);
    in.read(&text[0], static_cast<std::streamsize>(text.size()));
    size_t end = text.rfind('\n');   // after it: a line still being written
    while(end != std::string::npos && out.size() < want.size()) {
      size_t nl = end == 0 ? std::string::npos : text.rfind('\n', end - 1);
      if(nl == std::string::npos && from > 0) break;   // the first line of a tail is cut
      size_t begin = nl == std::string::npos ? 0 : nl + 1;
      J r = J::parse(text.substr(begin, end - begin), nullptr, false);
      if(r.is_object() && r.contains("type") && r["type"] == "minute" && r.contains("bars") && r["bars"].is_array())
        for(const J &b : r["bars"])
          if(b.is_array() && b.size() >= 6 && b[0].is_string() && b[1].is_number_integer() && b[5].is_number_integer() &&
             want.count(b[0].get<std::string>())) {
            LastPrice &l = out[b[0].get<std::string>()];
            Ts t = b[1].get<Ts>();
            if(t >= l.t) l = LastPrice{dollars(b[5].get<long long>()), t, cal::et_iso(t).substr(11, 8)};
          }
      if(nl == std::string::npos) break;
      end = nl;
    }
    if(from == 0 || out.size() == want.size()) return out;
    out.clear();
  }
}

}  // namespace osa
