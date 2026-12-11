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
// osa_repl_dbs.h: the production databases in the one gxObjRepl node of a host (osa_repl_hub). Each OSA database
// NAME keeps its own object classes; in the node they are the gxObjRepl databases "NAME-CLASS", so every database
// travels in the one stream on port 2073 ("NAME-CLASS"). The indexes each node builds from the objects (vectors inside the objects
// at fixed offsets) are listed here once, for both hubs. Header only.
// ----------------------------------------------------------- //
#ifndef OSA_OODB_REPL_DBS_H
#define OSA_OODB_REPL_DBS_H

#include <string>
#include <vector>

namespace osaoodb {

struct ReplDb {
  const char *name;      // the flags/replicate folder db/NAME
  const char *index;     // this database's indexes: "IX:CLASS:B:OFF:LEN" / "IX:CLASS:V:OFF:DIM" (comma separated)
};

inline const std::vector<ReplDb> &repl_dbs() {
  static const std::vector<ReplDb> v = {
    {"news", "day_objects:objects:B:8:4,day_market:story_market:B:8:4,day_world:story_world:B:8:4,"
             "vec_market:story_market:V:40:111,vec_world:story_world:V:40:99"},
    {"news_learn", "day_objects:objects:B:8:4,day_market:story_market:B:8:4,day_world:story_world:B:8:4,"
                   "vec_market:story_market:V:40:111,vec_world:story_world:V:40:99"},
    {"realtime", "rt_day:records:B:8:4,trade_day:trades:B:8:4,trade_vec:trades:V:20:43"},
    {"patterns", "pat_day:records:B:8:4,pat_setup:detections:V:20:43"},
    {"learning", "learn_day:days:V:28:12"},
    {"forecast", "cone_day:cones:B:8:4,cone_vec:cones:V:16:56"},
  };
  return v;
}

// The node's index config: every database's indexes with NAME prefixed ("NAME_IX:NAME-CLASS:...")
inline std::string node_index_config() {
  std::string out;
  for(auto &d : repl_dbs()) {
    std::string ix = d.index;
    size_t a = 0;
    while(a < ix.size()) {
      size_t b = ix.find(',', a);
      if(b == std::string::npos) b = ix.size();
      std::string one = ix.substr(a, b - a);
      size_t c1 = one.find(':'), c2 = one.find(':', c1 + 1);
      if(c1 != std::string::npos && c2 != std::string::npos) {
        if(!out.empty()) out += ',';
        out += std::string(d.name) + "_" + one.substr(0, c1) + ":" + d.name + "-" + one.substr(c1 + 1, c2 - c1 - 1) +
               one.substr(c2);
      }
      a = b + 1;
    }
  }
  return out;
}

// gxObjRepl database names take letters, digits, _ and -: "NAME-CLASS" (no OSA name or class has a -)
inline std::string node_db(const std::string &name, const std::string &cls) { return name + "-" + cls; }
inline bool split_node_db(const std::string &db, std::string &name, std::string &cls) {
  size_t d = db.find('-');
  if(d == std::string::npos) return false;
  name = db.substr(0, d);
  cls = db.substr(d + 1);
  return true;
}

}  // namespace osaoodb

#endif
