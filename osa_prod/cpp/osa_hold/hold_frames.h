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

// hold_frames.h: pandas.DataFrame(list of dicts).to_csv(index=False) as the TAM / FAM runs write their CSV files
// (run.py levels_frame / candidates_frame, storage.atomic_write_csv with the public frame and its internal twin).
// Columns in order of first appearance; a column's type as pandas infers it (ints with a gap become floats, bools with
// a gap objects); floats as repr, missing as ''; csv quoting as the csv module's QUOTE_MINIMAL.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_FRAMES_H
#define OSA_HOLD_FRAMES_H

#include "hold_plans.h"

namespace hold {

struct Frame {
  std::vector<std::string> cols;
  std::vector<J> rows;                 // objects
  bool empty() const { return rows.empty(); }
};

inline Frame frame_of(const std::vector<J> &records) {
  Frame f;
  std::set<std::string> seen;
  for(auto &r : records) for(auto it = r.begin(); it != r.end(); ++it) if(seen.insert(it.key()).second) f.cols.push_back(it.key());
  f.rows = records;
  return f;
}

inline std::string csv_field(const std::string &s, bool only) {
  bool q = s.find_first_of(",\"\n\r") != std::string::npos || (only && s.empty());
  if(!q) return s;
  std::string o = "\"";
  for(char c : s) { if(c == '"') o += "\"\""; else o += c; }
  return o + "\"";
}

inline bool isnan_j(const J &v) { return v.is_number_float() && std::isnan(v.get<double>()); }

inline std::string to_csv(const Frame &f) {
  if(f.cols.empty()) return "\n";
  enum Kind { OBJ, FLT, INT, BOOL };
  std::vector<Kind> kind;
  for(auto &c : f.cols) {
    bool any = false, all_num = true, any_float = false, any_null = false, all_bool = true;
    for(auto &r : f.rows) {
      const J &v = jget(r, c.c_str());
      if(v.is_null() || isnan_j(v)) { any_null = true; if(isnan_j(v)) any_float = true; continue; }
      any = true;
      if(!(v.is_number() && !v.is_boolean())) all_num = false;
      if(v.is_number_float()) any_float = true;
      if(!v.is_boolean()) all_bool = false;
    }
    if(!any) kind.push_back(any_float ? FLT : OBJ);
    else if(all_num) kind.push_back((any_float || any_null) ? FLT : INT);
    else if(all_bool && !any_null) kind.push_back(BOOL);
    else kind.push_back(OBJ);
  }
  bool only = f.cols.size() == 1;
  std::string out;
  for(size_t i = 0; i < f.cols.size(); i++) out += (i ? "," : "") + csv_field(f.cols[i], only);
  out += "\n";
  for(auto &r : f.rows) {
    for(size_t i = 0; i < f.cols.size(); i++) {
      const J &v = jget(r, f.cols[i].c_str());
      std::string s;
      if(v.is_null() || isnan_j(v)) s = "";
      else if(kind[i] == FLT) s = py_repr(v.get<double>());
      else if(kind[i] == INT) s = std::to_string(v.get<long long>());
      else s = py_str(v);
      out += (i ? "," : "") + csv_field(s, only);
    }
    out += "\n";
  }
  return out;
}

// storage.public_frame: no news columns, no news catalyst rows, no banned words in the text cells
inline std::string public_cell(const std::string &v) {
  if(!std::regex_search(v, public_banned())) return v;
  std::string out, cur;
  std::vector<std::string> parts;
  size_t s = 0;
  while(true) { size_t e = v.find("; ", s); parts.push_back(v.substr(s, e == std::string::npos ? std::string::npos : e - s)); if(e == std::string::npos) break; s = e + 2; }
  bool first = true;
  for(auto &p : parts) if(!std::regex_search(p, public_banned())) { out += (first ? "" : "; ") + p; first = false; }
  return out;
}
inline Frame public_frame(const Frame &f) {
  Frame o;
  for(auto &c : f.cols) if(!std::regex_search(c, public_banned())) o.cols.push_back(c);
  bool has_type = std::find(f.cols.begin(), f.cols.end(), "Type") != f.cols.end();
  for(auto &r : f.rows) {
    if(has_type) {
      std::string t = py_str(jget(r, "Type"));
      for(auto &ch : t) ch = (char)std::tolower((unsigned char)ch);
      if(t.rfind("news", 0) == 0) continue;
    }
    J x = J::object();
    for(auto &c : o.cols) {
      if(!r.contains(c)) continue;
      const J &v = r[c];
      x[c] = v.is_string() ? J(public_cell(v.get<std::string>())) : v;
    }
    o.rows.push_back(x);
  }
  return o;
}
// storage.atomic_write_csv: the whole frame to the internal twin, the public frame to the file
inline void atomic_write_csv(const Frame &f, const fs::path &path) {
  if(is_public(path)) {
    if(auto twin = internal_twin(path)) atomic_write(*twin, to_csv(f));
    atomic_write(path, to_csv(public_frame(f)));
    return;
  }
  atomic_write(path, to_csv(f));
}

inline const char *NEWS_COLUMNS[] = {"News_Count", "News_Tags", "Latest_News", "Latest_News_Time", "News_Sources"};

// run.levels_frame: one line per stock with its plan's levels, dates and warnings; with a macro line (hold_run.h
// MacroHooks::line) a last Macro column holds it on every line
inline Frame levels_frame(const std::vector<std::pair<const J *, const J *>> &items, const std::string &macro = "") {
  std::vector<J> out;
  for(auto &it : items) {
    const J *row = it.first, *plan = it.second;
    if(!row && !plan) continue;
    J none = J::object();
    const J &r = row ? *row : none;
    const J &p = plan ? *plan : none;
    J rec = J::object();
    rec["Ticker"] = row ? r["Product"] : p["product"];
    rec["Name"] = truthy(jget(r, "Name")) ? r["Name"] : truthy(jget(p, "name")) ? p["name"] : J("");
    rec["Score"] = jget(r, "Score"); rec["Rating"] = jget(r, "Rating");
    J price = row ? jget(r, "Price") : jget(jget(p, "meta"), "last_price");
    rec["Price"] = price;
    if(plan) {
      auto a = action(p, num(price));
      rec["Status"] = a.first; rec["Action"] = a.second; rec["Issued"] = p["issued"]; rec["Entry_Low"] = p["entry_low"]; rec["Entry_High"] = p["entry_high"];
      rec["Entry_By"] = p["entry_by"]; rec["Entry_Weight"] = p["entry_weight"]; rec["Entered"] = p["entered"];
      auto avg = average_cost(p);
      rec["Average_Cost"] = avg ? J(*avg) : J();
      rec["Held"] = p["held"]; rec["Stop"] = p["current_stop"]; rec["Stop_Rule"] = p["stop_rule"]; rec["Time_Stop"] = p["time_stop"]; rec["Max_Hold"] = p["max_hold"];
      rec["Result_Pct"] = active(p) ? result(p, num(price)) : p["result_pct"];
      int i = 1;
      for(auto &add : p["adds"]) {
        std::string k = "Add_" + std::to_string(i++);
        rec[k] = add["price"]; rec[k + "_Weight"] = add["weight"]; rec[k + "_Filled"] = add["filled"];
      }
      i = 1;
      for(auto &t : p["targets"]) {
        std::string k = "Sell_" + std::to_string(i++);
        rec[k] = t["price"]; rec[k + "_Part"] = t["part"]; rec[k + "_ETA"] = t["eta"]; rec[k + "_Hit"] = t["hit"];
      }
      std::string w;
      bool first = true;
      for(auto it2 = p["warnings"].begin(); it2 != p["warnings"].end(); ++it2) {
        const J &x = it2.value();
        w += (first ? "" : " | ") + sv(x, "level") + " since " + sv(x, "since").substr(0, 16) + ": " + sv(x, "text");
        first = false;
      }
      rec["Warnings"] = w;
    }
    for(const char *k : NEWS_COLUMNS) if(row && r.contains(k)) rec[k] = r[k];
    out.push_back(rec);
  }
  Frame f = frame_of(out);
  if(!macro.empty() && !out.empty()) {
    if(std::find(f.cols.begin(), f.cols.end(), "Macro") == f.cols.end()) f.cols.push_back("Macro");
    for(auto &r : f.rows) r["Macro"] = macro;
  }
  return f;
}

}  // namespace hold

#endif
