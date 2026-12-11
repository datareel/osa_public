/*
Copyright (c) 2022-2026 DataReel Software Development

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
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// ----------------------------------------------------------- //
// osa_news_vector: the news story vectors of frozen spec v1
// (news_vector_spec.h) from JSON lines, for the parity test against
// python/osa_news/osa_news/vectors.py and for checking by hand.
//   osa_news_vector --spec                 the spec ids, dimensions and feature names (JSON)
//   osa_news_vector < in.jsonl > out.txt   each line {"branch": "market" | "world", "in": {...}} ->
//                                          "<dim> <float32 bits as 8 hex digits> ..." (one line each)
// ----------------------------------------------------------- //
#include <cstring>
#include <iostream>
#include <string>

#include "nlohmann/json.hpp"
#include "news_vector_spec.h"

using json = nlohmann::json;

static double num(const json &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_number() ? it->get<double>() : newsvec::NaN;    // a bool or a string: not known
}
static std::string str(const json &j, const char *k) {
  auto it = j.find(k);
  return it != j.end() && it->is_string() ? it->get<std::string>() : std::string();
}
static std::vector<std::string> strs(const json &j, const char *k) {
  std::vector<std::string> out;
  auto it = j.find(k);
  if(it != j.end() && it->is_array()) for(auto &x : *it) if(x.is_string()) out.push_back(x.get<std::string>());
  return out;
}

int main(int argc, char **argv) {
  if(argc > 1 && !strcmp(argv[1], "--spec")) {
    json j = {{"market", {{"spec", newsvec::spec_id("market")}, {"dim", newsvec::MARKET_DIM()}, {"features", newsvec::market_features()}}},
              {"world", {{"spec", newsvec::spec_id("world")}, {"dim", newsvec::WORLD_DIM()}, {"features", newsvec::world_features()}}}};
    std::cout << j.dump() << "\n";
    return 0;
  }
  if(argc > 1) { std::cerr << "usage: osa_news_vector [--spec] < lines.jsonl\n"; return 64; }
  std::string line;
  while(std::getline(std::cin, line)) {
    json j = json::parse(line, nullptr, false);
    if(!j.is_object() || !j.contains("in") || !j["in"].is_object()) { std::cout << "error\n"; continue; }
    const json &in = j["in"];
    std::vector<float> v;
    if(str(j, "branch") == "world") {
      newsvec::WorldInput w;
      w.title = str(in, "title"); w.category = str(in, "category"); w.session = str(in, "session");
      w.scheduled = in.contains("scheduled") && in["scheduled"].is_boolean() && in["scheduled"].get<bool>();
      w.regions = strs(in, "regions"); w.surprise = num(in, "surprise"); w.sources = num(in, "sources");
      w.et_minutes = num(in, "et_minutes"); w.spy_move_pct = num(in, "spy_move_pct");
      w.qqq_move_pct = num(in, "qqq_move_pct"); w.vixy_move_pct = num(in, "vixy_move_pct");
      v = newsvec::world_vector(w);
    } else {
      newsvec::MarketInput m;
      m.title = str(in, "title"); m.rating = str(in, "rating"); m.kind = str(in, "kind"); m.session = str(in, "session");
      m.tags = strs(in, "tags"); m.sources = num(in, "sources"); m.et_minutes = num(in, "et_minutes");
      m.prior_move_pct = num(in, "prior_move_pct"); m.gap_pct = num(in, "gap_pct"); m.rvol = num(in, "rvol");
      m.float_shares = num(in, "float_shares"); m.price = num(in, "price");
      v = newsvec::market_vector(m);
    }
    std::string out = std::to_string(v.size());
    char b[12];
    for(float f : v) { uint32_t u; memcpy(&u, &f, 4); snprintf(b, sizeof(b), " %08x", u); out += b; }
    std::cout << out << "\n";
  }
  return 0;
}
