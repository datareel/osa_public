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

// tam_write.h: the CSV files of the OSA TAM detailed reports as pandas writes them: frames with pandas' column types
// (DataFrame(list of dicts) inference, pd.concat's common types, DataFrame.round on the number columns only),
// to_csv(index=False, lineterminator='\n'), the public frame of storage.atomic_write_csv (no news columns or rows, no
// banned words in the text cells), prune_runs (older runs moved to archive/) and merge_summary.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_TAM_WRITE_H
#define OSA_TAM_WRITE_H

#include "tam_analyze.h"

namespace tam {

// Frame (tam_core.h) with one more kind: datetimes as pandas prints them (the option chains' lastTradeDate)
inline const Kind DT = (Kind)99;

inline bool is_int_v(const J &v) { return v.is_number_integer() || v.is_number_unsigned(); }

// pd.DataFrame(records): columns in order of first appearance, pandas' type per column
inline Frame frame_of(const std::vector<J> &records) {
  Frame f;
  std::set<std::string> seen;
  for(auto &r : records) for(auto it = r.begin(); it != r.end(); ++it) if(seen.insert(it.key()).second) f.cols.push_back(it.key());
  for(auto &c : f.cols) {
    bool any = false, all_int = true, all_num = true, all_bool = true, any_missing = false;
    for(auto &r : records) {
      const J &v = jget(r, c.c_str());
      if(!r.contains(c) || missing(v)) { any_missing = true; if(isnum(v)) { all_int = false; any = true; } continue; }
      any = true;
      if(!is_int_v(v)) all_int = false;
      if(!isnum(v)) all_num = false;
      if(!v.is_boolean()) all_bool = false;
    }
    Kind k;
    if(!any) k = Kind::OBJ;
    else if(all_num && all_int && !any_missing) k = Kind::INT;
    else if(all_num) k = Kind::FLT;
    else if(all_bool && !any_missing) k = Kind::BOOL;
    else k = Kind::OBJ;
    // a column of NaN floats only: float64
    bool only_nan = true;
    for(auto &r : records) { const J &v = jget(r, c.c_str()); if(!(v.is_number_float() && std::isnan(v.get<double>()))) only_nan = false; }
    if(only_nan && !records.empty()) k = Kind::FLT;
    f.kind.push_back(k);
  }
  for(auto &r : records) {
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      const J &v = jget(r, f.cols[i].c_str());
      if(f.kind[i] == Kind::FLT) o[f.cols[i]] = missing(v) ? J(NAN) : J(v.get<double>());
      else o[f.cols[i]] = r.contains(f.cols[i]) ? v : J(NAN);
    }
    f.rows.push_back(o);
  }
  return f;
}

// DataFrame.round(d) on the number columns (int and float, not bool)
inline Frame round_numbers(Frame f, int d) {
  for(size_t i = 0; i < f.cols.size(); i++)
    if(f.kind[i] == Kind::FLT) for(auto &r : f.rows) { J &v = r[f.cols[i]]; if(v.is_number_float()) v = np_round(v.get<double>(), d); }
  return f;
}

inline std::string csv_field(const std::string &s, bool only) {
  bool q = s.find_first_of(",\"\n\r") != std::string::npos || (only && s.empty());
  if(!q) return s;
  std::string o = "\"";
  for(char c : s) { if(c == '"') o += "\"\""; else o += c; }
  return o + "\"";
}

inline std::string cell_text(const J &v, Kind k) {
  if(missing(v)) return "";
  if(k == Kind::FLT) return v.is_number() ? py_repr(v.get<double>()) : py_str(v);
  if(k == Kind::INT) return py_str(v);
  if(k == Kind::BOOL) return v.get<bool>() ? "True" : "False";
  return py_str(v);
}

inline std::string to_csv(const Frame &f) {
  if(f.cols.empty()) return "\n";
  bool only = f.cols.size() == 1;
  std::string out;
  for(size_t i = 0; i < f.cols.size(); i++) out += (i ? "," : "") + csv_field(f.cols[i], only);
  out += "\n";
  for(auto &r : f.rows) {
    for(size_t i = 0; i < f.cols.size(); i++) out += (i ? "," : "") + csv_field(cell_text(jget(r, f.cols[i].c_str()), f.kind[i]), only);
    out += "\n";
  }
  return out;
}

// storage.public_cell / public_frame
inline std::string public_cell(const std::string &v) {
  if(!std::regex_search(v, hold::public_banned())) return v;
  std::string out;
  size_t s = 0;
  bool first = true;
  while(true) {
    size_t p = v.find("; ", s);
    std::string part = v.substr(s, p == std::string::npos ? std::string::npos : p - s);
    if(!std::regex_search(part, hold::public_banned())) { out += (first ? "" : "; ") + part; first = false; }
    if(p == std::string::npos) break;
    s = p + 2;
  }
  return out;
}
inline Frame public_frame(const Frame &in) {
  Frame f;
  for(size_t i = 0; i < in.cols.size(); i++)
    if(!std::regex_search(in.cols[i], hold::public_banned())) { f.cols.push_back(in.cols[i]); f.kind.push_back(in.kind[i]); }
  bool has_type = f.has("Type");
  for(auto &r : in.rows) {
    if(has_type) {
      const J &t = jget(r, "Type");
      std::string s = lower(missing(t) ? "nan" : py_str(t));
      if(s.rfind("news", 0) == 0) continue;
    }
    J o = J::object();
    for(size_t i = 0; i < f.cols.size(); i++) {
      J v = jget(r, f.cols[i].c_str());
      if((f.kind[i] == Kind::OBJ) && v.is_string()) v = public_cell(v.get<std::string>());
      o[f.cols[i]] = v;
    }
    f.rows.push_back(o);
  }
  return f;
}
inline void atomic_write_csv(const Frame &f, const fs::path &path) {
  if(hold::is_public(path)) {
    if(auto twin = hold::internal_twin(path)) hold::atomic_write(*twin, to_csv(f));
    hold::atomic_write(path, to_csv(public_frame(f)));
  } else hold::atomic_write(path, to_csv(f));
}

// pd.concat([a, b], ignore_index=True, sort=False): the columns of a, then b's new ones; pandas' common types
inline Kind common(Kind a, Kind b) {
  if(a == b) return a;
  if((a == Kind::INT && b == Kind::FLT) || (a == Kind::FLT && b == Kind::INT)) return Kind::FLT;
  return Kind::OBJ;
}
inline Kind with_gap(Kind k) { return k == Kind::INT ? Kind::FLT : k == Kind::BOOL ? Kind::OBJ : k; }
inline Frame concat(const Frame &a, const Frame &b) {
  Frame f;
  if(a.cols.empty() && a.rows.empty()) return b;
  f.cols = a.cols;
  for(auto &c : b.cols) if(!a.has(c)) f.cols.push_back(c);
  for(auto &c : f.cols) {
    int ia = a.index(c), ib = b.index(c);
    Kind k;
    bool a_rows = !a.rows.empty(), b_rows = !b.rows.empty();
    if(ia >= 0 && ib >= 0) k = common(a.kind[(size_t)ia], b.kind[(size_t)ib]);
    else if(ia >= 0) k = b_rows ? with_gap(a.kind[(size_t)ia]) : a.kind[(size_t)ia];
    else k = a_rows ? with_gap(b.kind[(size_t)ib]) : b.kind[(size_t)ib];
    if(ia >= 0 && ib >= 0 && !a_rows) k = b.kind[(size_t)ib];
    if(ia >= 0 && ib >= 0 && !b_rows) k = a.kind[(size_t)ia];
    f.kind.push_back(k);
  }
  auto add = [&](const Frame &src) {
    for(auto &r : src.rows) {
      J o = J::object();
      for(size_t i = 0; i < f.cols.size(); i++) {
        const std::string &c = f.cols[i];
        J v = r.contains(c) ? r[c] : J(NAN);
        if(f.kind[i] == Kind::FLT) v = missing(v) ? J(NAN) : J(v.get<double>());
        o[c] = v;
      }
      f.rows.push_back(o);
    }
  };
  add(a);
  add(b);
  return f;
}

// ---- storage.py file names and prune_runs
inline fs::path ticker_dir(const fs::path &root, const std::string &symbol) { return root / "all_stocks" / ticker_dir_name(symbol); }
inline fs::path ticker_file(const fs::path &root, const std::string &symbol, const std::string &kind, const std::string &stamp, const std::string &ext) {
  std::string n = ticker_dir_name(symbol);
  return ticker_dir(root, symbol) / (n + "_" + kind + "_" + stamp + "." + ext);
}
inline fs::path latest_page(const fs::path &root, const std::string &symbol) { std::string n = ticker_dir_name(symbol); return ticker_dir(root, symbol) / (n + ".html"); }
inline fs::path latest_fragment(const fs::path &root, const std::string &symbol) { std::string n = ticker_dir_name(symbol); return ticker_dir(root, symbol) / (n + ".inc.html"); }

// the files of the newest `keep` run stamps stay; older runs' files move to <dir>/archive. Returns the files moved.
inline int prune_runs(const fs::path &dir, int keep) {
  std::error_code ec;
  if(keep <= 0 || !fs::is_directory(dir, ec)) return 0;
  static const std::regex re("_(\\d{8}_\\d{6})\\.(csv|png|html)$");
  std::map<std::string, std::vector<fs::path>> by;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::smatch m;
    std::string n = e.path().filename().string();
    if(std::regex_search(n, m, re) && e.is_regular_file(ec)) by[m[1]].push_back(e.path());
  }
  if((int)by.size() <= keep) return 0;
  fs::path store = dir / "archive";
  fs::create_directories(store, ec);
  int moved = 0, i = 0, old = (int)by.size() - keep;
  for(auto &kv : by) {
    if(i++ >= old) break;
    for(auto &p : kv.second) { if(rename(p.c_str(), (store / p.filename()).c_str()) == 0) moved++; }
  }
  return moved;
}

// sort the rows: Bullish_Score high to low (blanks last), then Ticker A to Z, a stable sort (sort_values on two keys)
inline void sort_score_ticker(Frame &f) {
  auto score = [](const J &r) -> std::optional<double> {
    const J &v = jget(r, "Bullish_Score");
    if(isnum(v)) { double x = v.get<double>(); if(std::isnan(x)) return std::nullopt; return x; }
    if(v.is_string()) { double x; if(parse_float(v.get<std::string>(), x) && !std::isnan(x)) return x; }
    return std::nullopt;
  };
  std::stable_sort(f.rows.begin(), f.rows.end(), [&](const J &a, const J &b) {
    auto sa = score(a), sb = score(b);
    if(sa && sb && *sa != *sb) return *sa > *sb;
    if(sa.has_value() != sb.has_value()) return sa.has_value();
    return py_str(jget(a, "Ticker")) < py_str(jget(b, "Ticker"));
  });
}

// storage.merge_summary: this run's rows over the old summary (a ticker of this run replaces its old row; old rows
// stay while their report page is there), most bullish first, with a Rank column
inline Frame merge_summary(const fs::path &root, const std::vector<J> &rows, bool replace, std::function<void(const std::string &)> warn) {
  Frame now = frame_of(rows);
  fs::path sp = root / "all_stocks" / "summary_reports" / "all_stocks_summary.csv";
  Frame merged = now;
  std::error_code ec;
  if(!replace && fs::exists(sp, ec)) {
    try {
      std::string text;
      if(!hold::read_file(sp.string(), text)) throw std::runtime_error("cannot read");
      Frame old = read_csv(text, {"Ticker"});
      std::set<std::string> fresh;
      for(auto &r : rows) fresh.insert(py_str(jget(r, "Ticker")));
      Frame keep = old;
      keep.rows.clear();
      if(old.has("Ticker")) {
        for(auto &r : old.rows) {
          std::string t = py_str(jget(r, "Ticker"));
          if(fresh.count(t)) continue;
          if(!fs::exists(latest_page(root, t), ec)) continue;
          keep.rows.push_back(r);
        }
      }
      if(!keep.rows.empty()) merged = concat(keep, now);
    } catch(const std::exception &e) {
      warn("could not read " + sp.string() + " (" + e.what() + "), starting a new summary");
    }
  }
  // Bullish_Score to_numeric
  int bi = merged.index("Bullish_Score");
  if(bi >= 0 && merged.kind[(size_t)bi] == Kind::OBJ) {
    merged.kind[(size_t)bi] = Kind::FLT;
    for(auto &r : merged.rows) {
      J &v = r["Bullish_Score"];
      double x;
      if(isnum(v)) v = J(v.get<double>());
      else if(v.is_string() && parse_float(v.get<std::string>(), x)) v = J(x);
      else v = J(NAN);
    }
  }
  sort_score_ticker(merged);
  int ri = merged.index("Rank");
  if(ri >= 0) { merged.cols.erase(merged.cols.begin() + ri); merged.kind.erase(merged.kind.begin() + ri); for(auto &r : merged.rows) r.erase("Rank"); }
  merged.cols.insert(merged.cols.begin(), "Rank");
  merged.kind.insert(merged.kind.begin(), Kind::INT);
  for(size_t i = 0; i < merged.rows.size(); i++) {
    J o = J::object();
    o["Rank"] = (long long)(i + 1);
    for(auto it = merged.rows[i].begin(); it != merged.rows[i].end(); ++it) o[it.key()] = it.value();
    merged.rows[i] = o;
  }
  return merged;
}

}  // namespace tam

#endif
