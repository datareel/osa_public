// SPDX-License-Identifier: GPL-3.0-or-later
#include "tam_frame.h"

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <map>
#include <regex>

#include "../../core/pandas_csv.h"
#include "hold_py.h"

namespace osa::tamr {

bool Frame::has(const std::string &c) const { return std::find(cols.begin(), cols.end(), c) != cols.end(); }
int Frame::index(const std::string &c) const {
  auto it = std::find(cols.begin(), cols.end(), c);
  return it == cols.end() ? -1 : static_cast<int>(it - cols.begin());
}

const J &jget(const J &o, const char *k) { return hdata::jget(o, k); }
bool isnum(const J &v) { return v.is_number() && !v.is_boolean(); }
bool missing(const J &v) { return v.is_null() || (v.is_number_float() && std::isnan(v.get<double>())); }
std::string py_str(const J &v) { return hdata::py_str(v); }
std::optional<double> num(const J &v) {
  double x;
  if(v.is_boolean()) x = v.get<bool>() ? 1.0 : 0.0;
  else if(v.is_number()) x = v.get<double>();
  else if(v.is_string()) {
    std::string t = v.get<std::string>();
    size_t a = t.find_first_not_of(" \t\n"), b = t.find_last_not_of(" \t\n");
    if(a == std::string::npos) return std::nullopt;
    t = t.substr(a, b - a + 1);
    char *end = nullptr;
    x = std::strtod(t.c_str(), &end);
    if(!end || *end) return std::nullopt;
  } else return std::nullopt;
  if(!std::isfinite(x)) return std::nullopt;
  return x;
}
double py_round(double x, int d) {
  if(!std::isfinite(x)) return x;
  char b[512];
  std::snprintf(b, sizeof b, "%.*f", d, x);
  double r = std::strtod(b, nullptr);
  if(r == 0 && std::signbit(x)) r = -0.0;
  return r;
}
double np_round(double x, int d) {
  if(!std::isfinite(x)) return x;
  double f = std::pow(10.0, d);
  return std::nearbyint(x * f) / f;
}
std::string fixed(double v, int dec) { return hdata::fixed(v, dec); }
std::string lower(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

bool parse_int(const std::string &s, long long &out) {
  size_t a = s.find_first_not_of(' '), b = s.find_last_not_of(' ');
  if(a == std::string::npos) return false;
  std::string t = s.substr(a, b - a + 1);
  size_t i = (t[0] == '+' || t[0] == '-') ? 1 : 0;
  if(i >= t.size()) return false;
  for(size_t k = i; k < t.size(); k++)
    if(!std::isdigit(static_cast<unsigned char>(t[k]))) return false;
  errno = 0;
  out = std::strtoll(t.c_str(), nullptr, 10);
  return errno == 0;
}
bool parse_float(const std::string &s, double &out) {
  size_t a = s.find_first_not_of(' '), b = s.find_last_not_of(' ');
  if(a == std::string::npos) return false;
  std::string t = s.substr(a, b - a + 1);
  if(t == "inf" || t == "Inf" || t == "+inf" || t == "+Inf" || t == "Infinity" || t == "+Infinity") { out = INFINITY; return true; }
  if(t == "-inf" || t == "-Inf" || t == "-Infinity") { out = -INFINITY; return true; }
  if(t == "nan" || t == "NaN" || t == "-nan" || t == "+nan") { out = NAN; return true; }
  return hdata::pandas_xstrtod(t, out);
}

Frame read_csv(const std::string &text, const std::set<std::string> &str_cols) {
  Frame f;
  auto rows = hdata::csv_rows(text);
  if(rows.empty()) return f;
  f.cols = rows[0];
  size_t n = f.cols.size();
  std::vector<std::vector<std::string>> body;
  std::vector<std::vector<bool>> miss_of;
  for(size_t r = 1; r < rows.size(); r++) {
    auto &row = rows[r];
    if(row.size() == 1 && row[0].empty() && n > 1) continue;   // a blank line
    std::vector<std::string> cells(n);
    std::vector<bool> miss(n, true);
    for(size_t c = 0; c < n && c < row.size(); c++) {
      cells[c] = row[c];
      miss[c] = row[c].empty();
    }
    body.push_back(cells);
    miss_of.push_back(miss);
  }
  f.kind.assign(n, Kind::OBJ);
  std::vector<bool> boolobj(n, false);
  for(size_t c = 0; c < n; c++) {
    if(str_cols.count(f.cols[c])) continue;
    bool any_missing = false, ints = true, floats = true, bools = true, any = false;
    for(size_t r = 0; r < body.size(); r++) {
      if(miss_of[r][c]) {
        any_missing = true;
        continue;
      }
      any = true;
      const std::string &s = body[r][c];
      long long iv;
      double dv;
      if(ints && !parse_int(s, iv)) ints = false;
      if(floats && !parse_float(s, dv)) floats = false;
      if(bools && !(s == "True" || s == "False" || s == "TRUE" || s == "FALSE" || s == "true" || s == "false")) bools = false;
    }
    if(!any) f.kind[c] = Kind::FLT;
    else if(ints) f.kind[c] = any_missing ? Kind::FLT : Kind::INT;
    else if(floats) f.kind[c] = Kind::FLT;
    else if(bools && !any_missing) f.kind[c] = Kind::BOOL;
    else {
      f.kind[c] = Kind::OBJ;
      boolobj[c] = bools;
    }
  }
  for(size_t r = 0; r < body.size(); r++) {
    J o = J::object();
    for(size_t c = 0; c < n; c++) {
      const std::string &s = body[r][c];
      if(miss_of[r][c]) {
        o[f.cols[c]] = f.kind[c] == Kind::OBJ || f.kind[c] == Kind::FLT ? J(NAN) : J();
        continue;
      }
      switch(f.kind[c]) {
        case Kind::INT: {
          long long v;
          parse_int(s, v);
          o[f.cols[c]] = v;
          break;
        }
        case Kind::FLT: {
          double v;
          parse_float(s, v);
          o[f.cols[c]] = v;
          break;
        }
        case Kind::BOOL: o[f.cols[c]] = (s == "True" || s == "TRUE" || s == "true"); break;
        default: o[f.cols[c]] = boolobj[c] ? J(s == "True" || s == "TRUE" || s == "true") : J(s); break;
      }
    }
    f.rows.push_back(o);
  }
  return f;
}

namespace {
bool is_int_v(const J &v) { return v.is_number_integer() || v.is_number_unsigned(); }
}  // namespace

Frame frame_of(const std::vector<J> &records) {
  Frame f;
  std::set<std::string> seen;
  for(auto &r : records)
    for(auto it = r.begin(); it != r.end(); ++it)
      if(seen.insert(it.key()).second) f.cols.push_back(it.key());
  for(auto &c : f.cols) {
    bool any = false, all_int = true, all_num = true, all_bool = true, any_missing = false;
    for(auto &r : records) {
      const J &v = jget(r, c.c_str());
      if(!r.contains(c) || missing(v)) {
        any_missing = true;
        if(isnum(v)) {
          all_int = false;
          any = true;
        }
        continue;
      }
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
    bool only_nan = true;
    for(auto &r : records) {
      const J &v = jget(r, c.c_str());
      if(!(v.is_number_float() && std::isnan(v.get<double>()))) only_nan = false;
    }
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

Frame round_numbers(Frame f, int d) {
  for(size_t i = 0; i < f.cols.size(); i++)
    if(f.kind[i] == Kind::FLT)
      for(auto &r : f.rows) {
        J &v = r[f.cols[i]];
        if(v.is_number_float()) v = np_round(v.get<double>(), d);
      }
  return f;
}

std::string to_csv(const Frame &f) {
  if(f.cols.empty()) return "\n";
  pandas::Table<J> t;
  t.rows = f.rows.size();
  for(size_t i = 0; i < f.cols.size(); i++) {
    pandas::Column<J> c;
    c.name = f.cols[i];
    c.dtype = f.kind[i] == Kind::INT ? pandas::DType::Int : f.kind[i] == Kind::FLT ? pandas::DType::Float
            : f.kind[i] == Kind::BOOL ? pandas::DType::Bool : pandas::DType::Object;
    for(auto &r : f.rows) {
      J v = jget(r, f.cols[i].c_str());
      if(c.dtype == pandas::DType::Float && v.is_number() && !v.is_boolean()) v = J(v.get<double>());
      if(c.dtype == pandas::DType::Int && v.is_number_float() && !std::isnan(v.get<double>())) v = J(static_cast<long long>(v.get<double>()));
      c.cells.push_back(v);
    }
    t.cols.push_back(std::move(c));
  }
  std::string out = pandas::to_csv(t);
  // the csv module quotes an empty field when it is the only column (pandas_csv.h writes it bare)
  if(f.cols.size() == 1) {
    std::string fixed_out, line;
    size_t a = 0;
    while(a < out.size()) {
      size_t b = out.find('\n', a);
      line = out.substr(a, b - a);
      fixed_out += (line.empty() ? std::string("\"\"") : line) + "\n";
      a = b + 1;
    }
    out = fixed_out;
  }
  return out;
}

namespace {
Kind common(Kind a, Kind b) {
  if(a == b) return a;
  if((a == Kind::INT && b == Kind::FLT) || (a == Kind::FLT && b == Kind::INT)) return Kind::FLT;
  return Kind::OBJ;
}
Kind with_gap(Kind k) { return k == Kind::INT ? Kind::FLT : k == Kind::BOOL ? Kind::OBJ : k; }
}  // namespace

Frame concat(const Frame &a, const Frame &b) {
  if(a.cols.empty() && a.rows.empty()) return b;
  Frame f;
  f.cols = a.cols;
  for(auto &c : b.cols)
    if(!a.has(c)) f.cols.push_back(c);
  bool a_rows = !a.rows.empty(), b_rows = !b.rows.empty();
  for(auto &c : f.cols) {
    int ia = a.index(c), ib = b.index(c);
    Kind k;
    if(ia >= 0 && ib >= 0) k = common(a.kind[static_cast<size_t>(ia)], b.kind[static_cast<size_t>(ib)]);
    else if(ia >= 0) k = b_rows ? with_gap(a.kind[static_cast<size_t>(ia)]) : a.kind[static_cast<size_t>(ia)];
    else k = a_rows ? with_gap(b.kind[static_cast<size_t>(ib)]) : b.kind[static_cast<size_t>(ib)];
    if(ia >= 0 && ib >= 0 && !a_rows) k = b.kind[static_cast<size_t>(ib)];
    if(ia >= 0 && ib >= 0 && !b_rows) k = a.kind[static_cast<size_t>(ia)];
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

std::string ticker_dir_name(const std::string &symbol) {
  std::string o;
  for(char c : symbol) {
    if(c == '^') o += "IDX_";
    else o += c;
  }
  return o;
}
fs::path ticker_dir(const fs::path &root, const std::string &symbol) { return root / "all_stocks" / ticker_dir_name(symbol); }
fs::path ticker_file(const fs::path &root, const std::string &symbol, const std::string &kind, const std::string &stamp, const std::string &ext) {
  std::string n = ticker_dir_name(symbol);
  return ticker_dir(root, symbol) / (n + "_" + kind + "_" + stamp + "." + ext);
}
fs::path latest_page(const fs::path &root, const std::string &symbol) {
  std::string n = ticker_dir_name(symbol);
  return ticker_dir(root, symbol) / (n + ".html");
}

int prune_runs(const fs::path &dir, int keep) {
  std::error_code ec;
  if(keep <= 0 || !fs::is_directory(dir, ec)) return 0;
  static const std::regex re("_(\\d{8}_\\d{6})\\.(csv|png|html)$");
  std::map<std::string, std::vector<fs::path>> by;
  for(auto &e : fs::directory_iterator(dir, ec)) {
    std::smatch m;
    std::string n = e.path().filename().string();
    if(std::regex_search(n, m, re) && e.is_regular_file(ec)) by[m[1]].push_back(e.path());
  }
  if(static_cast<int>(by.size()) <= keep) return 0;
  fs::path store = dir / "archive";
  fs::create_directories(store, ec);
  int moved = 0, i = 0, old = static_cast<int>(by.size()) - keep;
  for(auto &kv : by) {
    if(i++ >= old) break;
    for(auto &p : kv.second)
      if(std::rename(p.c_str(), (store / p.filename()).c_str()) == 0) moved++;
  }
  return moved;
}

namespace {
bool has_report(const fs::path &root, const std::string &t) {
  std::error_code ec;
  if(fs::exists(latest_page(root, t), ec)) return true;
  std::string prefix = ticker_dir_name(t) + "_summary_";
  for(auto &e : fs::directory_iterator(ticker_dir(root, t), ec))
    if(e.path().filename().string().rfind(prefix, 0) == 0) return true;
  return false;
}
std::optional<double> score_of(const J &r) {
  const J &v = jget(r, "Bullish_Score");
  if(isnum(v)) {
    double x = v.get<double>();
    if(std::isnan(x)) return std::nullopt;
    return x;
  }
  double x;
  if(v.is_string() && parse_float(v.get<std::string>(), x) && !std::isnan(x)) return x;
  return std::nullopt;
}
}  // namespace

Frame merge_summary(const fs::path &root, const std::vector<J> &rows, bool replace, const std::function<void(const std::string &)> &warn) {
  Frame now = frame_of(rows);
  fs::path sp = root / "all_stocks" / "summary_reports" / "all_stocks_summary.csv";
  Frame merged = now;
  std::error_code ec;
  if(!replace && fs::exists(sp, ec)) {
    std::string text;
    if(!hdata::read_file(sp.string(), text)) warn("could not read " + sp.string() + " (cannot read), starting a new summary");
    else {
      Frame old = read_csv(text, {"Ticker"});
      std::set<std::string> fresh;
      for(auto &r : rows) fresh.insert(py_str(jget(r, "Ticker")));
      Frame keep = old;
      keep.rows.clear();
      if(old.has("Ticker"))
        for(auto &r : old.rows) {
          std::string t = py_str(jget(r, "Ticker"));
          if(fresh.count(t) || !has_report(root, t)) continue;
          keep.rows.push_back(r);
        }
      if(!keep.rows.empty()) merged = concat(keep, now);
    }
  }
  int bi = merged.index("Bullish_Score");
  if(bi >= 0 && merged.kind[static_cast<size_t>(bi)] == Kind::OBJ) {
    merged.kind[static_cast<size_t>(bi)] = Kind::FLT;
    for(auto &r : merged.rows) {
      auto s = score_of(r);
      r["Bullish_Score"] = s ? J(*s) : J(NAN);
    }
  }
  std::stable_sort(merged.rows.begin(), merged.rows.end(), [&](const J &a, const J &b) {
    auto sa = score_of(a), sb = score_of(b);
    if(sa && sb && *sa != *sb) return *sa > *sb;
    if(sa.has_value() != sb.has_value()) return sa.has_value();
    return py_str(jget(a, "Ticker")) < py_str(jget(b, "Ticker"));
  });
  int ri = merged.index("Rank");
  if(ri >= 0) {
    merged.cols.erase(merged.cols.begin() + ri);
    merged.kind.erase(merged.kind.begin() + ri);
    for(auto &r : merged.rows) r.erase("Rank");
  }
  merged.cols.insert(merged.cols.begin(), "Rank");
  merged.kind.insert(merged.kind.begin(), Kind::INT);
  for(size_t i = 0; i < merged.rows.size(); i++) {
    J o = J::object();
    o["Rank"] = static_cast<long long>(i + 1);
    for(auto it = merged.rows[i].begin(); it != merged.rows[i].end(); ++it) o[it.key()] = it.value();
    merged.rows[i] = o;
  }
  return merged;
}

bool write_file(const fs::path &path, const std::string &text) {
  std::error_code ec;
  fs::create_directories(path.parent_path(), ec);
  std::string tmpl = (path.parent_path() / ("." + path.filename().string() + ".XXXXXX")).string();
  std::vector<char> b(tmpl.begin(), tmpl.end());
  b.push_back(0);
  int fd = mkstemp(b.data());
  if(fd < 0) return false;
  size_t off = 0;
  while(off < text.size()) {
    ssize_t n = ::write(fd, text.data() + off, text.size() - off);
    if(n <= 0) {
      ::close(fd);
      unlink(b.data());
      return false;
    }
    off += static_cast<size_t>(n);
  }
  ::close(fd);
  chmod(b.data(), 0644);
  if(std::rename(b.data(), path.c_str()) != 0) {
    unlink(b.data());
    return false;
  }
  return true;
}

}  // namespace osa::tamr
