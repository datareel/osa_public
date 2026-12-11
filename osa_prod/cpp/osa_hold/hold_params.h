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

// hold_params.h: a TAM / FAM core's live parameters (2026-11-18, the models with cores): the model's settings
// and rule numbers in $OSA_DATA/var/osa_hold/<model>/<core>/params.json ({"params": {name: number}} or the names at the
// top level), read at the start of every run, so a change applies from the next run with nothing restarted. A name
// left out keeps its built-in value (the osa_public Python development version's); an unknown name or a value that
// is not a number refuses the whole file (logged): the run goes on with the built-in values. OSA_HOLD_PARAMS names
// another file (tests).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_PARAMS_H
#define OSA_HOLD_PARAMS_H

#include "hold_fmt.h"

namespace hold {

struct Params {
  J values = J::object();          // name -> number (the built-in values, then the file's)
  std::string file, error;         // the file read ('' none); why it was refused ('' ok)
  bool from_file = false;

  double get(const char *k) const {
    auto it = values.find(k);
    if(it == values.end() || !it->is_number()) throw std::runtime_error(std::string("no parameter ") + k);
    return it->get<double>();
  }
  int geti(const char *k) const { return (int)std::llround(get(k)); }

  static fs::path default_path(const fs::path &root, const std::string &model, const std::string &core) {
    if(const char *e = std::getenv("OSA_HOLD_PARAMS"); e && *e) return e;
    return root / "var" / "osa_hold" / model / core / "params.json";
  }

  // the built-in values, then the file's (a bad file: the built-in values, error set)
  static Params load(const J &defaults, const fs::path &path) {
    Params p;
    p.values = defaults;
    p.file = path.string();
    std::string text;
    if(!read_file(p.file, text)) { p.file.clear(); return p; }
    J doc;
    try { doc = loads(text); } catch(const std::exception &e) { p.error = std::string("unreadable: ") + e.what(); return p; }
    if(doc.is_object() && doc.contains("params") && doc["params"].is_object()) doc = doc["params"];
    if(!doc.is_object()) { p.error = "not a JSON object"; return p; }
    J merged = defaults;
    for(auto it = doc.begin(); it != doc.end(); ++it) {
      if(!it.key().empty() && it.key()[0] == '_') continue;               // _comment, _changed ...
      if(!defaults.contains(it.key())) { p.error = "unknown parameter " + it.key(); return p; }
      if(!it.value().is_number() || !std::isfinite(it.value().get<double>())) { p.error = "parameter " + it.key() + " is not a number"; return p; }
      merged[it.key()] = it.value();
    }
    p.values = merged;
    p.from_file = true;
    return p;
  }

  // what the run log says
  std::string describe() const {
    if(!error.empty()) return "params " + file + " REFUSED (" + error + "): the built-in values";
    if(!from_file) return "params: the built-in values (no params file)";
    return "params: " + file;
  }
};

}  // namespace hold

#endif
