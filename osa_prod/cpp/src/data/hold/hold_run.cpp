// SPDX-License-Identifier: GPL-3.0-or-later
#include "hold_run.h"

#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <regex>
#include <set>
#include <sstream>

#include "hold_famreport.h"
#include "json_io.h"

namespace osa::hdata {

namespace fs = std::filesystem;

// ---- the bars file
bool BarsFile::load(const std::string &path, std::string &why) {
  std::string text;
  if(!read_file(path, text)) {
    why = "cannot read the bars file " + path;
    return false;
  }
  J doc;
  try {
    doc = py_loads(text);
  } catch(const std::exception &e) {
    why = "the bars file " + path + " is not JSON: " + e.what();
    return false;
  }
  for(const char *iv : {"1d", "60m"}) {
    const J &m = jget(doc, iv);
    if(!m.is_object()) continue;
    auto &dst = std::string(iv) == "1d" ? daily : hourly;
    for(auto it = m.begin(); it != m.end(); ++it) {
      std::vector<std::array<double, 6>> rows;
      for(const auto &r : it.value()) {
        if(!r.is_array() || r.size() < 6) continue;
        double t;
        if(std::string(iv) == "1d") {
          int64_t d;
          if(!r[0].is_string() || !parse_day(r[0].get<std::string>(), d)) continue;
          t = static_cast<double>(d);
        } else {
          if(!r[0].is_number()) continue;
          t = r[0].get<double>();
        }
        auto f = [](const J &x) { return x.is_number() ? x.get<double>() : NAN; };
        rows.push_back({t, f(r[1]), f(r[2]), f(r[3]), f(r[4]), f(r[5])});
      }
      if(!rows.empty()) dst[it.key()] = rows;
    }
  }
  return true;
}

std::vector<std::string> BarsFile::adjust(const std::vector<Split> &splits) {
  std::vector<std::string> changed;
  for(const Split &s : splits) {
    int64_t ex;
    if(!s.ok() || !parse_day(s.ex_date, ex)) continue;
    bool any = false;
    for(auto *m : {&daily, &hourly}) {
      auto it = m->find(s.symbol);
      if(it == m->end()) continue;
      auto &rows = it->second;
      auto day = [&](const std::array<double, 6> &r) { return m == &daily ? static_cast<int64_t>(r[0]) : et_day(static_cast<Us>(r[0]) * US); };
      std::sort(rows.begin(), rows.end(), [](const auto &a, const auto &b) { return a[0] < b[0]; });
      const std::array<double, 6> *last = nullptr, *first = nullptr;   // around the ex date, with prices
      for(const auto &r : rows) {
        if(!(r[4] > 0) || !(r[1] > 0)) continue;
        if(day(r) < ex) last = &r;
        else if(!first) first = &r;
      }
      if(!last || !first || before_split_scale((*first)[1], (*last)[4], s)) continue;   // no bar yet, or adjusted
      for(auto &r : rows)
        if(day(r) < ex) {
          for(int k = 1; k <= 4; k++) r[k] = split_price(r[k], s);
          r[5] *= s.ratio();
          any = true;
        }
    }
    if(any) changed.push_back(s.symbol);
  }
  return changed;
}

bool BarsFile::trades_since(const std::string &symbol, const std::string &from) const {
  int64_t d;
  if(!parse_day(from, d)) return false;
  auto a = daily.find(symbol);
  if(a != daily.end())
    for(const auto &r : a->second)
      if(static_cast<int64_t>(r[0]) >= d) return true;
  auto b = hourly.find(symbol);
  if(b != hourly.end())
    for(const auto &r : b->second)
      if(et_day(static_cast<Us>(r[0]) * US) >= d) return true;
  return false;
}

namespace {

// ---- the run log
struct Log {
  std::ofstream f;
  void out(const std::string &lv, const std::string &who, const std::string &m) {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
    char lb[16];
    snprintf(lb, sizeof lb, "%-7s", lv.c_str());
    std::string line = std::string(b) + " " + lb + " [" + who + "] " + m + "\n";
    if(f) f << line << std::flush;
    if(lv != "DEBUG" && lv != "INFO") std::cerr << line;
  }
};

// ---- the news hot list: its items fresh within `hours` of now (none when hours is 0 or there is no file)
std::vector<J> hot_items(const std::string &file, int hours, Us now) {
  std::vector<J> res;
  if(!hours || file.empty()) return res;
  std::string text;
  if(!read_file(file, text)) return res;
  J doc;
  try {
    doc = py_loads(text);
  } catch(const std::exception &) {
    return res;
  }
  const J &items = jget(doc, "items");
  if(!truthy(items) || !items.is_array()) return res;
  double now_s = static_cast<double>(now) / 1e6;
  for(const auto &e : items) {
    std::string pub = sv(e, "published"), fa = sv(e, "fresh_at");
    std::string ft = std::max(pub, fa);
    auto ts = parse(ft);
    if(!ts || ft.empty()) continue;
    double age = now_s - static_cast<double>(*ts) / 1e6;
    if(age > hours * 60 * 60 || (age < 0 && fa == ft)) continue;
    res.push_back(e);
  }
  return res;
}
// the up names of hot items (explode / up_lot), as the full run adds them to its pool
std::vector<std::string> hot_up_names(const std::vector<J> &items) {
  std::vector<std::string> out;
  for(const auto &e : items) {
    std::string r = truthy(jget(e, "rating_after")) ? sv(e, "rating_after") : sv(e, "rating");
    if(r == "explode" || r == "up_lot") out.push_back(sv(e, "symbol"));
  }
  return out;
}

// ---- the bars of a run
struct HoldData {
  const BarsFile *bars = nullptr;
  Us now = 0;
  std::map<std::string, DailyBars> daily_;
  std::map<std::string, std::vector<HBar>> hourly_;
  Log *log = nullptr;

  void prefetch_daily(const std::vector<std::string> &symbols) {
    std::vector<std::string> want;
    std::set<std::string> seen;
    for(const auto &s : symbols)
      if(!daily_.count(s) && seen.insert(s).second) want.push_back(s);
    if(want.empty()) return;
    int n = 0;
    for(const auto &s : want) {
      DailyBars d;
      auto it = bars->daily.find(s);
      if(it != bars->daily.end()) {
        std::map<int64_t, std::array<double, 5>> by;   // dedup keep last, sorted
        for(const auto &r : it->second)
          if(r[4] == r[4]) by[static_cast<int64_t>(r[0])] = {r[1], r[2], r[3], r[4], r[5]};
        for(const auto &kv : by) {
          d.day.push_back(kv.first);
          d.o.push_back(kv.second[0]);
          d.h.push_back(kv.second[1]);
          d.l.push_back(kv.second[2]);
          d.c.push_back(kv.second[3]);
          d.v.push_back(kv.second[4]);
        }
      }
      if(d.size()) n++;
      daily_[s] = d;
    }
    log->out("INFO", "hold.data", "daily bars: " + std::to_string(n) + " of " + std::to_string(want.size()) + " symbols");
  }

  // (closed daily bars, the latest price): a bar of today before 16:00 ET is still forming
  std::pair<DailyBars, double> daily(const std::string &symbol, int days) {
    if(!daily_.count(symbol)) prefetch_daily({symbol});
    const DailyBars &all = daily_[symbol];
    if(!all.size()) throw DataError("no daily bars");
    int64_t first = et_day(now - static_cast<Us>(days) * DAY_US);
    DailyBars b;
    for(size_t i = 0; i < all.size(); i++)
      if(all.day[i] >= first) {
        b.day.push_back(all.day[i]);
        b.o.push_back(all.o[i]);
        b.h.push_back(all.h[i]);
        b.l.push_back(all.l[i]);
        b.c.push_back(all.c[i]);
        b.v.push_back(all.v[i]);
      }
    if(!b.size()) throw DataError("no daily bars");
    double price = b.c.back();
    if(close_at(b.day.back()) > now) {
      b.day.pop_back();
      b.o.pop_back();
      b.h.pop_back();
      b.l.pop_back();
      b.c.pop_back();
      b.v.pop_back();
    }
    if(!b.size()) throw DataError("no closed daily bars");
    return {b, price};
  }

  // hourly bars that end after since, up to now
  std::vector<HBar> hourly_since(const std::string &symbol, Us since) {
    if(!hourly_.count(symbol)) {
      std::map<Us, HBar> by;
      auto it = bars->hourly.find(symbol);
      if(it != bars->hourly.end())
        for(const auto &r : it->second)
          if(r[4] == r[4]) {
            Us t = static_cast<Us>(r[0]) * US;
            by[t] = HBar{t, r[1], r[2], r[3], r[4], r[5]};
          }
      std::vector<HBar> v;
      for(const auto &kv : by) v.push_back(kv.second);
      hourly_[symbol] = v;
    }
    std::vector<HBar> out;
    for(const auto &b : hourly_[symbol])
      if(bar_end(b.t) > since && b.t <= now) out.push_back(b);
    return out;
  }
};

// ---- profiles: users and their watch lists (profiles.py)
bool name_ok(const std::string &n) {
  static const std::regex re("^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$");
  return std::regex_match(n, re);
}
std::optional<std::string> normalize_ticker(const std::string &t) {
  std::string s = t;
  size_t a = s.find_first_not_of(" \t\r\n\f\v"), b = s.find_last_not_of(" \t\r\n\f\v");
  s = a == std::string::npos ? "" : s.substr(a, b - a + 1);
  for(auto &c : s) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  if(!std::regex_match(s, re)) return std::nullopt;
  return s;
}
std::vector<std::string> users(const fs::path &root) {
  std::vector<std::string> names;
  const char *d = std::getenv("OSAdefault_profile");
  std::string def = d && *d ? d : "openstock";
  names.push_back(name_ok(def) ? def : "openstock");
  std::string text;
  if(read_file((root / "etc" / "profiles.dat").string(), text)) {
    std::istringstream ss(text);
    std::string line;
    while(std::getline(ss, line)) {
      std::string w = line.substr(0, line.find('#'));
      size_t a = w.find_first_not_of(" \t\r"), b = w.find_last_not_of(" \t\r");
      if(a != std::string::npos) names.push_back(w.substr(a, b - a + 1));
    }
  }
  std::error_code ec;
  if(fs::is_directory(root / "profiles", ec)) {
    std::vector<std::string> dirs;
    for(const auto &e : fs::directory_iterator(root / "profiles", ec))
      if(e.is_directory()) dirs.push_back(e.path().filename().string());
    std::sort(dirs.begin(), dirs.end());
    for(auto &x : dirs) names.push_back(x);
  }
  std::vector<std::string> out;
  for(auto &n : names)
    if(name_ok(n) && std::find(out.begin(), out.end(), n) == out.end()) out.push_back(n);
  return out;
}
std::optional<WatchList> read_watchlist(const fs::path &path, const std::string &user, const std::string &stem) {
  WatchList wl;
  wl.user = user;
  wl.stem = stem;
  wl.name = path.stem().string();
  for(auto &c : wl.name)
    if(c == '_') c = ' ';
  std::string text, t2;
  read_file(path.string(), text);
  for(char c : text)
    if(c != '\r') t2 += c;
  std::istringstream ss(t2);
  std::string line;
  static const std::regex hdr(R"(^#\s*(NAME|PROC)\s*:\s*(.*)$)", std::regex::icase);
  while(std::getline(ss, line)) {
    size_t a = line.find_first_not_of(" \t\f\v"), b = line.find_last_not_of(" \t\f\v");
    std::string tx = a == std::string::npos ? "" : line.substr(a, b - a + 1);
    if(!tx.empty() && tx[0] == '#') {
      std::smatch m;
      if(std::regex_match(tx, m, hdr)) {
        std::string k = m[1].str();
        for(auto &c : k) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        std::string v = m[2].str();
        size_t va = v.find_first_not_of(" \t"), vb = v.find_last_not_of(" \t");
        v = va == std::string::npos ? "" : v.substr(va, vb - va + 1);
        std::string vu = v;
        for(auto &c : vu) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        if(k == "NAME" && !v.empty()) wl.name = v;
        else if(k == "PROC" && !v.empty() && vu.rfind("NO", 0) == 0) return std::nullopt;
      }
      continue;
    }
    std::string body = tx.substr(0, tx.find('#'));
    for(auto &c : body)
      if(c == ',') c = ' ';
    std::istringstream ws(body);
    std::string w;
    while(ws >> w) {
      auto t = normalize_ticker(w);
      if(!t) {
        wl.bad.push_back(w);
        continue;
      }
      if(std::find(wl.products.begin(), wl.products.end(), *t) == wl.products.end()) wl.products.push_back(*t);
    }
  }
  return wl;
}
std::vector<WatchList> watchlists(const fs::path &root, const std::string &only_user, Log &log) {
  std::vector<WatchList> out;
  for(const auto &user : users(root)) {
    if(!only_user.empty() && user != only_user) continue;
    fs::path folder = root / "profiles" / user / "watchlists";
    std::error_code ec;
    if(!fs::is_directory(folder, ec)) continue;
    std::vector<fs::path> files;
    for(const auto &e : fs::recursive_directory_iterator(folder, ec))
      if(e.is_regular_file() && e.path().extension() == ".txt") files.push_back(e.path());
    std::sort(files.begin(), files.end());
    std::set<std::string> seen;
    for(const auto &p : files) {
      fs::path rel = p.lexically_relative(folder);
      std::vector<std::string> parts;
      for(const auto &x : rel) parts.push_back(x.string());
      bool arch = false;
      for(size_t i = 0; i + 1 < parts.size(); i++) {
        std::string l = parts[i];
        for(auto &c : l) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        if(l == "archive") arch = true;
      }
      if(arch) continue;
      std::string stem = p.stem().string();
      if(seen.count(stem) && parts.size() > 1) stem = parts[parts.size() - 2] + "_" + stem;
      if(!name_ok(stem) || seen.count(stem)) {
        log.out("WARNING", "hold.profiles", "skipping watch list " + rel.string() + ": use letters, digits, _ . - in a unique file name");
        continue;
      }
      seen.insert(stem);
      auto wl = read_watchlist(p, user, stem);
      if(!wl) continue;
      if(!wl->bad.empty()) {
        std::string b;
        for(size_t i = 0; i < wl->bad.size(); i++) b += (i ? ", " : "") + wl->bad[i];
        log.out("WARNING", "hold.profiles", "watch list " + rel.string() + ": ignored " + b);
      }
      if(!wl->products.empty()) out.push_back(*wl);
    }
  }
  return out;
}

// ---- CSV files as pandas writes a DataFrame of dicts (run.py levels_frame / candidates_frame)
struct Frame {
  std::vector<std::string> cols;
  std::vector<J> rows;
};
Frame frame_of(const std::vector<J> &records) {
  Frame f;
  std::set<std::string> seen;
  for(const auto &r : records)
    for(auto it = r.begin(); it != r.end(); ++it)
      if(seen.insert(it.key()).second) f.cols.push_back(it.key());
  f.rows = records;
  return f;
}
bool isnan_j(const J &v) { return v.is_number_float() && std::isnan(v.get<double>()); }
std::string to_csv(const Frame &f) {
  if(f.cols.empty()) return "\n";
  enum Kind { OBJ, FLT, INT, BOOL };
  std::vector<Kind> kind;
  for(const auto &c : f.cols) {
    bool any = false, all_num = true, any_float = false, any_null = false, all_bool = true;
    for(const auto &r : f.rows) {
      const J &v = jget(r, c.c_str());
      if(v.is_null() || isnan_j(v)) {
        any_null = true;
        if(isnan_j(v)) any_float = true;
        continue;
      }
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
  for(const auto &r : f.rows) {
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
// storage.public_frame: no columns or "; " parts with a banned word
std::string public_cell(const std::string &v) {
  if(!public_banned(v)) return v;
  std::vector<std::string> parts;
  size_t s = 0;
  while(true) {
    size_t e = v.find("; ", s);
    parts.push_back(v.substr(s, e == std::string::npos ? std::string::npos : e - s));
    if(e == std::string::npos) break;
    s = e + 2;
  }
  std::string out;
  bool first = true;
  for(const auto &p : parts)
    if(!public_banned(p)) {
      out += (first ? "" : "; ") + p;
      first = false;
    }
  return out;
}
Frame public_frame(const Frame &f) {
  Frame o;
  for(const auto &c : f.cols)
    if(!public_banned(c)) o.cols.push_back(c);
  for(const auto &r : f.rows) {
    J x = J::object();
    for(const auto &c : o.cols) {
      if(!r.contains(c)) continue;
      const J &v = r[c];
      x[c] = v.is_string() ? J(public_cell(v.get<std::string>())) : v;
    }
    o.rows.push_back(x);
  }
  return o;
}

Frame levels_frame(const std::vector<Item> &items) {
  std::vector<J> out;
  for(const auto &it : items) {
    const J *row = it.first, *plan = it.second;
    if(!row && !plan) continue;
    J none = J::object();
    const J &r = row ? *row : none;
    const J &p = plan ? *plan : none;
    J rec = J::object();
    rec["Ticker"] = row ? r["Product"] : p["product"];
    rec["Name"] = truthy(jget(r, "Name")) ? r["Name"] : truthy(jget(p, "name")) ? p["name"] : J("");
    rec["Score"] = jget(r, "Score");
    rec["Rating"] = jget(r, "Rating");
    J price = row ? jget(r, "Price") : jget(jget(p, "meta"), "last_price");
    rec["Price"] = price;
    if(plan) {
      auto a = action(p, num(price));
      rec["Status"] = a.first;
      rec["Action"] = a.second;
      rec["Issued"] = p["issued"];
      rec["Entry_Low"] = p["entry_low"];
      rec["Entry_High"] = p["entry_high"];
      rec["Entry_By"] = p["entry_by"];
      rec["Entry_Weight"] = p["entry_weight"];
      rec["Entered"] = p["entered"];
      auto avg = average_cost(p);
      rec["Average_Cost"] = avg ? J(*avg) : J();
      rec["Held"] = p["held"];
      rec["Stop"] = p["current_stop"];
      rec["Stop_Rule"] = p["stop_rule"];
      rec["Time_Stop"] = p["time_stop"];
      rec["Max_Hold"] = p["max_hold"];
      rec["Result_Pct"] = active(p) ? result(p, num(price)) : p["result_pct"];
      int i = 1;
      for(const auto &add : p["adds"]) {
        std::string k = "Add_" + std::to_string(i++);
        rec[k] = add["price"];
        rec[k + "_Weight"] = add["weight"];
        rec[k + "_Filled"] = add["filled"];
      }
      i = 1;
      for(const auto &t : p["targets"]) {
        std::string k = "Sell_" + std::to_string(i++);
        rec[k] = t["price"];
        rec[k + "_Part"] = t["part"];
        rec[k + "_ETA"] = t["eta"];
        rec[k + "_Hit"] = t["hit"];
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
    out.push_back(rec);
  }
  return frame_of(out);
}

// ---- the run
class Runner {
 public:
  RunConfig cfg;
  Model &m;
  fs::path out, in, dir, reports, archive;
  Us now;
  HoldData data;
  Log &log;
  J ctx = J::object();
  std::map<std::string, J> rows;
  std::vector<std::string> rows_order;
  std::vector<std::pair<std::string, std::string>> failed;
  std::vector<std::string> picks;
  std::map<std::string, DailyBars> daily_of;
  std::map<std::string, J> snaps;
  std::optional<std::vector<J>> hot;
  std::map<std::string, std::vector<J>> users_;
  std::vector<std::string> users_order;
  std::string stamp, generated, source;
  bool follow_mode = false;
  std::vector<std::string> written;
  std::vector<std::string> late_hot;   // A240
  std::vector<Split> splits;             // A433: those whose ex date has come
  std::set<std::string> short_history;   // A244: failed for too short a daily history (recent listings)

  Runner(const RunConfig &c, Model &model, const BarsFile &bars, Log &lg) : cfg(c), m(model), now(c.now), log(lg) {
    out = cfg.out_root;
    in = cfg.core_in;
    dir = out / "screeners" / m.key;
    reports = dir / "reports";
    archive = reports / "archive";
    data.bars = &bars;
    data.now = now;
    data.log = &log;
    stamp = strf(now, "%Y%m%d_%H%M%S");
    generated = strf(now, "%Y-%m-%d %H:%M:%S");
  }

  // ---- writing: atomic, under the output root; a public file gets the public text check (logged)
  void write(const fs::path &path, const std::string &text_in) {
    fs::path rel = path.lexically_relative(out);
    bool pub = true;
    std::vector<std::string> parts;
    for(const auto &x : rel) parts.push_back(x.string());
    for(const auto &x : parts)
      if(x == "archive" || x == "proc" || x == "var") pub = false;
    std::string ext = path.extension().string();
    std::string text = text_in;
    if(pub && (ext == ".html" || ext == ".json" || ext == ".csv")) {
      std::string warn;
      text = public_text(text, rel.string(), warn);
      if(!warn.empty()) log.out("WARNING", "hold.storage", warn);
    }
    std::string why;
    if(!osa::atomic_write(path.string(), text, &why)) throw std::runtime_error("cannot write " + rel.string() + ": " + why);
    written.push_back(rel.string());
  }
  // <root>/var/internal/<path under root> for a file under screeners / profiles (storage.internal_twin)
  fs::path twin(const fs::path &path) const { return out / "var" / "internal" / path.lexically_relative(out); }
  void write_csv(const Frame &f, const fs::path &path) {
    bool pub = true;
    for(const auto &x : path.lexically_relative(out))
      if(x == "archive" || x == "var" || x == "proc") pub = false;
    if(pub) {
      write(twin(path), to_csv(f));
      write(path, to_csv(public_frame(f)));
      return;
    }
    write(path, to_csv(f));
  }
  // a file of the core: the output root's when it has one, else the old OSA's (the state osa_prod starts from)
  std::string state_file(const fs::path &rel) const {
    std::error_code ec;
    if(fs::exists(out / rel, ec)) return (out / rel).string();
    return (in / rel).string();
  }
  J load_json(const std::string &p) {
    std::string text;
    if(!read_file(p, text)) return J::object();
    try {
      return py_loads(text);
    } catch(const std::exception &) {
      return J::object();
    }
  }
  // A436: a damaged book stops the run (the job fails and alerts, the hold cores keep their positions). Read as empty,
  // as before, the run wrote an empty book over it and the cores saw every plan gone
  J load_book_of(const fs::path &rel) {
    std::string why;
    J b = load_book(state_file(rel), &why);
    if(!why.empty()) {
      log.out("ERROR", "hold.plans", why + ": nothing is written; restore it from a copy, or remove it to start empty");
      throw std::runtime_error(why);
    }
    return b;
  }

  bool failed_has(const std::string &t) const {
    for(const auto &f : failed)
      if(f.first == t) return true;
    return false;
  }
  void set_row(const std::string &t, const J &r) {
    if(!rows.count(t)) rows_order.push_back(t);
    rows[t] = r;
  }
  const J *row_of(const std::string &t) const {
    auto it = rows.find(t);
    return it == rows.end() ? nullptr : &it->second;
  }

  const J *analyze(const std::string &t, bool with_snap) {
    auto it = rows.find(t);
    if(it != rows.end()) return &it->second;
    if(failed_has(t)) return nullptr;
    try {
      auto dp = data.daily(t, m.history_days);
      if(static_cast<int>(dp.first.size()) < m.min_bars) {
        if(dp.first.size() > 0) short_history.insert(t);   // A244: a recent listing, not missing data
        throw DataError("only " + std::to_string(dp.first.size()) + " daily bars, need at least " + std::to_string(m.min_bars));
      }
      J snap = with_snap && snaps.count(t) ? snaps[t] : J::object();
      J row = m.analyze(t, dp.first, dp.second, snap, ctx);
      daily_of[t] = dp.first;
      set_row(t, row);
      char b[160];
      std::snprintf(b, sizeof b, "%s: %s score %.0f, %s", t.c_str(), m.product.c_str(), row["Score"].get<double>(), sv(row, "Rating").c_str());
      log.out("INFO", "hold.run", b);
      return &rows[t];
    } catch(const DataError &e) {
      failed.push_back({t, e.what()});
      log.out("WARNING", "hold.run", t + ": skipped - " + e.what());
    } catch(const std::exception &e) {
      failed.push_back({t, std::string("Exception: ") + e.what()});
      log.out("ERROR", "hold.run", t + ": failed (" + e.what() + ")");
    }
    return nullptr;
  }
  void analyze_all(const std::vector<std::string> &in_t, bool with_snap) {
    std::vector<std::string> tickers;
    std::set<std::string> seen;
    for(const auto &t : in_t)
      if(seen.insert(t).second && !rows.count(t)) tickers.push_back(t);
    if(tickers.empty()) return;
    data.prefetch_daily(tickers);
    m.prepare(tickers);
    for(const auto &t : tickers) analyze(t, with_snap);
  }

  // ---- the news hot list: down_lot / dumped events after a plan was issued (event risk warnings)
  std::vector<J> read_hot() { return hot_items(cfg.hot_file, m.news_hot_hours, now); }
  std::vector<Warning> news_warnings(const J &plan, double price) {
    std::vector<Warning> res;
    if(!hot) hot = read_hot();
    for(const auto &e : *hot) {
      std::string rating = truthy(jget(e, "rating_after")) ? sv(e, "rating_after") : sv(e, "rating");
      if(sv(e, "symbol") != sv(plan, "product") || (rating != "down_lot" && rating != "dumped")) continue;
      auto published = parse(sv(e, "published"));
      if(!published || *published <= when(plan["issued"])) continue;
      std::string id = sv(e, "id");
      res.push_back({"event_" + id.substr(0, 8), rating == "dumped" ? "SELL" : "TRIM", rating == "dumped" ? "Event risk: sell now" : "Event risk: take some off",
                     *published, price});
    }
    return res;
  }

  // brings one active plan up to now
  void follow(J &plan) {
    std::string t = sv(plan, "product");
    const J *row = analyze(t, false);
    std::optional<double> price = row ? num(jget(*row, "Price")) : std::nullopt;
    std::vector<HBar> bars = data.hourly_since(t, bars_since(plan));
    if(!bars.empty()) price = bars.back().c;
    if(!plan.contains("meta") || !plan["meta"].is_object()) plan["meta"] = J::object();
    J &meta = plan["meta"];
    if(!price) {
      if(!meta.contains("no_data_since")) meta["no_data_since"] = iso(now);
      if(trading_days_between(when(meta["no_data_since"]), now) >= 10) {
        close(plan, "No price data since " + fmt_time(meta["no_data_since"]) + " (delisted, halted or renamed?): closed at the last known price",
              num(jget(meta, "last_price")), now, "CLOSED");
      } else {
        std::string up = m.key;
        for(auto &c : up) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        log.out("WARNING", "hold.run", t + ": no price this run, the " + up + " plan is left as it is");
      }
      return;
    }
    meta.erase("no_data_since");
    // A433: a split since the plan was issued puts its prices at the new scale, once the stock's prices are (the first
    // bar on the ex date; before it, when the bars already carry the split). Else the plan and its prices are both
    // still of before the split, and stay so this run
    for(const Split &s : splits) {
      if(s.symbol != t || !split_due(plan, s)) continue;
      auto known = num(jget(meta, "last_price"));
      if(!known) known = num(jget(plan, "issued_price"));
      if(!data.bars->trades_since(t, s.ex_date) && (!known || before_split_scale(*price, *known, s))) continue;
      split_plan(plan, s, now);
      log.out("INFO", "hold.run", t + ": the plan's prices adjusted for the split of " + s.ex_date);
    }
    meta["last_price"] = *price;
    std::optional<std::vector<Warning>> warnings;
    if(!(follow_mode || !row || !row->contains("_last"))) warnings = m.warnings(*row, &plan, ctx);
    std::optional<std::vector<std::pair<int64_t, double>>> weekly;
    if(row && m.weekly_stop && daily_of.count(t)) weekly = m.weekly(daily_of[t]);
    track(plan, bars, now);
    if(weekly) weekly_stop(plan, *weekly);
    auto news = news_warnings(plan, *price);
    if(!warnings && !news.empty()) {
      std::vector<Warning> w;
      for(auto it = plan["warnings"].begin(); it != plan["warnings"].end(); ++it) {
        if(it.key().rfind("news_", 0) == 0 || it.key().rfind("event_", 0) == 0) continue;
        w.push_back({it.key(), sv(it.value(), "level"), sv(it.value(), "text"), parse(sv(it.value(), "since")), std::nullopt});
      }
      warnings = w;
    }
    if(warnings) {
      auto all = *warnings;
      all.insert(all.end(), news.begin(), news.end());
      apply_warnings(plan, all, now, *price);
    }
    time_checks(plan, now, *price);
    if(active(plan)) plan["checked"] = iso(now);
  }

  bool eligible(const J *row) const { return row && m.rates_plan(*row); }

  const J *issue(J &book, const J &row) {
    std::string t = sv(row, "Product");
    if(cooling(book, t, now)) return nullptr;
    for(const Split &s : splits)   // A433: on the ex date before the first trade nothing says which scale the price is at
      if(s.symbol == t && s.ex_date == strf(now, "%Y-%m-%d") && !data.bars->trades_since(t, s.ex_date)) {
        log.out("INFO", "hold.run", t + ": no plan before the first trade after its split of " + s.ex_date);
        return nullptr;
      }
    Levels lv = m.levels(row);
    if(!lv.ok) return nullptr;
    double price = row["Price"].get<double>();
    J plan = new_plan(m.key, t, now, price, row, lv);
    apply_warnings(plan, m.warnings(row, &plan, ctx), now, price);
    if(!active(plan)) {
      log.out("INFO", "hold.run", t + ": no plan, " + sv(plan, "close_reason"));
      return nullptr;
    }
    book["active"][t] = plan;
    log.out("INFO", "hold.run", t + ": new " + m.key + " plan, entry " + fixed(plan["entry_low"].get<double>(), 2) + "-" +
                                    fixed(plan["entry_high"].get<double>(), 2) + " by " + sv(plan, "entry_by").substr(0, 16));
    return &book["active"][t];
  }

  // follows the book's plans and issues plans for tickers (in order); keep_waiting false cancels a waiting plan whose
  // stock is not in tickers
  void run_book(J &book, const std::vector<std::string> &tickers, bool keep_waiting, bool do_issue) {
    std::vector<std::string> keys;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) keys.push_back(it.key());
    std::set<std::string> tset(tickers.begin(), tickers.end());
    for(const auto &k : keys) {
      J &plan = book["active"][k];
      follow(plan);
      if(follow_mode) continue;
      if(sv(plan, "status") == "WAITING" && !keep_waiting && !tset.count(sv(plan, "product")))
        close(plan, "Cancelled: no longer in the top 10 before the entry", std::nullopt, now, "CANCELLED");
      else if(sv(plan, "status") == "WAITING" && !eligible(row_of(sv(plan, "product"))))
        close(plan, "Cancelled: the model no longer rates it a buy", std::nullopt, now, "CANCELLED");
    }
    retire(book, now);
    if(!do_issue) return;
    for(const auto &t : tickers) {
      const J *row = row_of(t);
      if(!book["active"].contains(t) && eligible(row)) issue(book, *row);
    }
  }

  // links to a stock's detailed reports when their pages exist (the TAM technical report, the FAM company report)
  Links links_from(const fs::path &folder) {
    fs::path o = out, i = in;
    return [o, i, folder](const std::string &ticker) { return report_links(o, i, folder, ticker); };
  }

  fs::path report_dir(const std::string &user) const { return out / "profiles" / user / "reports" / m.key; }
  fs::path report_rel(const std::string &user) const { return fs::path("profiles") / user / "reports" / m.key; }

  // A224: the web host's copy of a page with vendor table columns (FAM: market cap, forward P/E): rendered again with
  // those columns and the card's "cap" fact left out. "" when the model has no vendor column (TAM): nothing to write
  template <class Render> std::string vendor_free_copy(Render render) {
    if(m.vendor_columns.empty()) return "";
    std::vector<Col3> all = m.table_columns, kept;
    for(const auto &c : all)
      if(std::find(m.vendor_columns.begin(), m.vendor_columns.end(), c.key) == m.vendor_columns.end()) kept.push_back(c);
    m.table_columns = kept;
    m.vendor_free = true;
    std::string html = render();
    m.table_columns = all;
    m.vendor_free = false;
    return html;
  }

  void write_watchlist(const WatchList &wl, J &book) {
    fs::path folder = report_dir(wl.user);
    std::map<std::string, std::string> fl;
    for(const auto &f : failed)
      if(!fl.count(f.first)) fl[f.first] = f.second;
    std::string html = render_watchlist(m, wl, rows, book, fl, generated, ctx, links_from(folder));
    write(folder / (wl.stem + ".inc.html"), html);
    // A224: <stem>_derived.inc.html, sent to the web host as <stem>.inc.html (automate/osa_upload.sh profiles)
    std::string derived = vendor_free_copy([&] { return render_watchlist(m, wl, rows, book, fl, generated, ctx, links_from(folder)); });
    if(!derived.empty()) write(folder / (wl.stem + "_derived.inc.html"), derived);
    write(folder / (wl.stem + ".html"),
          standalone_page(wl.name + " " + m.title, html, "../../../../screeners/" + m.key + "/css/" + css_file_name(), m.description, m.product));
    std::vector<Item> items;
    for(const auto &t : wl.products) items.push_back({row_of(t), book["active"].contains(t) ? &book["active"][t] : nullptr});
    write_csv(levels_frame(items), folder / (wl.stem + ".csv"));
    J tick = J::array();
    for(const auto &t : wl.products) tick.push_back(t);
    long buys = 0;
    for(const auto &t : wl.products)
      if(row_of(t) && m.rates_plan(*row_of(t))) buys++;
    if(!users_.count(wl.user)) users_order.push_back(wl.user);
    users_[wl.user].push_back(J{{"stem", wl.stem},
                                {"name", wl.name},
                                {"tickers", tick},
                                {"generated", generated},
                                {"plans", static_cast<long long>(book["active"].size())},
                                {"buys", buys}});
  }
  void write_users() {
    for(const auto &u : users_order) {
      J lists = J::array();
      for(const auto &l : users_[u]) lists.push_back(l);
      write(report_dir(u) / "watchlists.json", py_dumps(J{{"user", u}, {"model", m.key}, {"generated", generated}, {"lists", lists}}, 1));
    }
  }

  fs::path rows_rel() const { return fs::path("var") / "internal" / "screeners" / m.key / "reports" / (m.key + "_rows.json"); }
  fs::path summary_rel() const { return fs::path("screeners") / m.key / "reports" / (m.key + "_summary.json"); }
  fs::path book_rel() const { return fs::path("screeners") / m.key / "reports" / (m.key + "_plans.json"); }

  void write_top(J &book, const std::vector<std::string> &pool) {
    std::vector<std::string> pool_keys;
    std::set<std::string> seen;
    for(const auto &t : pool)
      if(rows.count(t) && seen.insert(t).second) pool_keys.push_back(t);
    std::vector<Item> pk, still;
    for(const auto &t : picks) pk.push_back({row_of(t), book["active"].contains(t) ? &book["active"][t] : nullptr});
    std::set<std::string> pickset(picks.begin(), picks.end());
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it)
      if(!pickset.count(it.key())) still.push_back({row_of(it.key()), &it.value()});
    std::set<std::string> poolset(pool.begin(), pool.end());
    std::vector<std::pair<std::string, std::string>> fl;
    for(const auto &f : failed)
      if(poolset.count(f.first)) fl.push_back(f);
    std::vector<const J *> pool_rows;
    for(const auto &t : pool_keys) pool_rows.push_back(&rows[t]);
    auto by_score = [](const J *a, const J *b) {
      double sa = (*a)["Score"].get<double>(), sb = (*b)["Score"].get<double>();
      if(sa != sb) return sa > sb;
      return py_str((*a)["Product"]) < py_str((*b)["Product"]);
    };
    std::vector<const J *> sorted_rows = pool_rows;
    std::stable_sort(sorted_rows.begin(), sorted_rows.end(), by_score);
    std::string html = render_top(m, pk, still, book["closed"], sorted_rows, pool_rows.size(), fl, generated, ctx, links_from(reports));
    write(reports / (m.key + "_top10.inc.html"), html);
    // A224: fam_top10_derived.inc.html, sent to the web host as fam_top10.inc.html (set fam_reports)
    std::string derived = vendor_free_copy(
        [&] { return render_top(m, pk, still, book["closed"], sorted_rows, pool_rows.size(), fl, generated, ctx, links_from(reports)); });
    if(!derived.empty()) write(reports / (m.key + "_top10_derived.inc.html"), derived);
    write(reports / (m.key + "_top10_public.inc.html"), render_top_public(m, pk, still, book["closed"], generated, pool_rows, pool_rows.size()));
    write(reports / (m.key + "_top10.html"), standalone_page(m.title, html, std::string("../css/") + css_file_name(), m.description, m.product));
    write(archive / (m.key + "_top10_" + stamp + ".html"),
          standalone_page(m.title + " " + generated.substr(0, 16), html, std::string("../../css/") + css_file_name(), m.description, m.product));
    std::vector<Item> items(pk.begin(), pk.end());
    items.insert(items.end(), still.begin(), still.end());
    Frame top = levels_frame(items);
    write_csv(top, reports / (m.key + "_top10.csv"));
    write_csv(top, archive / (m.key + "_top10_" + stamp + ".csv"));
    if(!follow_mode) {
      std::vector<const J *> cr = pool_rows;
      std::stable_sort(cr.begin(), cr.end(), by_score);
      std::vector<J> recs;
      for(const J *r : cr) {
        J x = J::object();
        for(auto it = r->begin(); it != r->end(); ++it)
          if(it.key().empty() || it.key()[0] != '_') x[it.key() == "Product" ? std::string("Ticker") : it.key()] = it.value();
        recs.push_back(x);
      }
      Frame cand = frame_of(recs);
      write_csv(cand, reports / (m.key + "_candidates.csv"));
      // A224: <m>_candidates_public.csv, sent to the web host as <m>_candidates.csv: without the vendor's values as
      // received (FAM: market cap, forward P/E, the analyst mean target)
      if(!m.vendor_columns.empty()) {
        std::vector<J> pubrecs;
        for(const auto &x : recs) {
          J y = J::object();
          for(auto it = x.begin(); it != x.end(); ++it)
            if(it.key() != "Target_Mean" && std::find(m.vendor_columns.begin(), m.vendor_columns.end(), it.key()) == m.vendor_columns.end())
              y[it.key()] = it.value();
          pubrecs.push_back(y);
        }
        write_csv(frame_of(pubrecs), reports / (m.key + "_candidates_public.csv"));
      }
      write_csv(cand, archive / (m.key + "_candidates_" + stamp + ".csv"));
    }
    J summary = J::object();
    summary["model"] = m.key;
    summary["generated"] = generated;
    summary["kind"] = follow_mode ? "follow" : "full";
    summary["analyzed"] = static_cast<long long>(pool_rows.size());
    summary["failed"] = static_cast<long long>(fl.size());
    summary["universe"] = !source.empty() ? J(source) : (truthy(jget(ctx, "pool_source")) ? ctx["pool_source"] : J(""));
    J t10 = J::array();
    for(const auto &t : picks) t10.push_back(t);
    summary["top10"] = t10;
    summary["active_plans"] = static_cast<long long>(book["active"].size());
    long open = 0;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it)
      if(sv(it.value(), "status") == "OPEN") open++;
    summary["open_positions"] = open;
    summary["closed_plans"] = static_cast<long long>(book["closed"].size());
    J pl = J::array();
    for(const auto &t : pool) pl.push_back(t);
    summary["pool"] = pl;
    if(follow_mode) {
      J old = load_json(state_file(summary_rel()));
      summary["full_run"] = truthy(jget(old, "full_run")) ? old["full_run"] : jget(old, "generated");
    } else summary["full_run"] = generated;
    write(out / summary_rel(), py_dumps(clean_for_json(summary), 1));
  }

  std::vector<std::pair<std::string, J>> prepare() {
    write(dir / "css" / css_file_name(), stylesheet_text());
    ctx = m.context([this](const std::string &t, int days) { return data.daily(t, days); });
    auto cands = m.universe(ctx);
    hot = read_hot();
    source = sv(ctx, "pool_source");
    for(const auto &c : cands) {
      J &sn = snaps[c.first];
      if(sn.is_null()) sn = J::object();
      for(auto it = c.second.begin(); it != c.second.end(); ++it) sn[it.key()] = it.value();
    }
    return cands;
  }

  // FAM: the company reports and the fundamentals summary (osa_fam_hold's after_run), from the fundamentals cache at
  // any age, before the pages so they link to them
  void fam_reports(const std::vector<std::string> &tickers_in, const J &book) {
    if(m.key != "fam") return;
    // A218: and the TAM cards' companies (the TAM top page links each card's company report)
    std::vector<std::string> tickers = tickers_in;
    for(const auto &t : card_symbols(out.string(), in.string(), "tam"))
      if(std::find(tickers.begin(), tickers.end(), t) == tickers.end()) tickers.push_back(t);
    std::map<std::string, J> funds;
    for(const auto &t : tickers) {
      if(funds.count(t)) continue;
      std::string text, name = t;
      for(size_t i = 0; (i = name.find('^', i)) != std::string::npos;) name.replace(i, 1, "IDX_");
      if(!read_file(cfg.osa_root + "/var/osa_fam/fundamentals/" + name + ".json", text)) continue;
      try {
        funds[t] = py_loads(text);
      } catch(const std::exception &) {
      }
    }
    std::set<std::string> pub(picks.begin(), picks.end());
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) pub.insert(it.key());
    try {
      int n = famr::after_run(
          out, tickers, funds, pub, stamp, generated, 10, [this](const fs::path &p, const std::string &t) { write(p, t); },
          [this](const std::string &w) { log.out("WARNING", "hold.famreport", w); });
      log.out("INFO", "hold.famreport", "company reports: " + std::to_string(n) + " written");
    } catch(const std::exception &e) {
      log.out("WARNING", "hold.famreport", std::string("company reports not written: ") + e.what());
    }
  }

  void run_watchlists(bool after_full, const std::function<void(const std::vector<std::string> &)> &before_write = nullptr) {
    (void)after_full;
    std::vector<std::tuple<WatchList, fs::path, J>> books;
    for(auto &wl : watchlists(in, cfg.only_user, log)) {
      fs::path rel = report_rel(wl.user) / (wl.stem + "_plans.json");
      books.emplace_back(wl, rel, load_book_of(rel));
    }
    std::vector<std::string> tickers;
    for(auto &b : books) {
      for(const auto &t : std::get<0>(b).products) tickers.push_back(t);
      for(auto it = std::get<2>(b)["active"].begin(); it != std::get<2>(b)["active"].end(); ++it) tickers.push_back(it.key());
    }
    analyze_all(tickers, true);
    if(before_write) before_write(tickers);
    for(auto &b : books) {
      run_book(std::get<2>(b), std::get<0>(b).products, true, true);
      write(out / std::get<1>(b), book_text(std::get<2>(b)));
      write_watchlist(std::get<0>(b), std::get<2>(b));
      log.out("INFO", "hold.run",
              "watch list " + std::get<0>(b).user + "/" + std::get<0>(b).stem + ": " + std::to_string(std::get<0>(b).products.size()) + " stocks, " +
                  std::to_string(std::get<2>(b)["active"].size()) + " active plans");
    }
    write_users();
  }

  void save_rows(bool merge) {
    J saved = merge ? load_json(state_file(rows_rel())) : J::object();
    if(!saved.is_object()) saved = J::object();
    saved.erase("_ctx");
    for(const auto &t : rows_order) {
      J x = J::object();
      for(auto it = rows[t].begin(); it != rows[t].end(); ++it)
        if(it.key() != "_daily" && it.key() != "_news") x[it.key()] = it.value();
      saved[t] = x;
    }
    J c = J::object();
    for(auto it = ctx.begin(); it != ctx.end(); ++it)
      if(it.key().empty() || it.key()[0] != '_') c[it.key()] = it.value();
    saved["_ctx"] = c;
    write(out / rows_rel(), py_dumps(clean_for_json(saved)));
  }

  // storage.prune_runs: the files of the newest `keep` run stamps stay; older ones move to archive/history
  void prune_runs(const fs::path &d, int keep) {
    std::error_code ec;
    if(keep <= 0 || !fs::is_directory(d, ec)) return;
    static const std::regex STAMP(R"(_(\d{8}_\d{6})\.(csv|png|html)$)");
    std::map<std::string, std::vector<fs::path>> by;
    for(const auto &e : fs::directory_iterator(d, ec)) {
      std::smatch mm;
      std::string n = e.path().filename().string();
      if(e.is_regular_file() && std::regex_search(n, mm, STAMP)) by[mm[1].str()].push_back(e.path());
    }
    if(static_cast<int>(by.size()) <= keep) return;
    fs::create_directories(d / "history", ec);
    size_t old = by.size() - static_cast<size_t>(keep), i = 0;
    for(const auto &kv : by) {
      if(i++ >= old) break;
      for(const auto &p : kv.second) {
        fs::rename(p, d / "history" / p.filename(), ec);
        if(ec) log.out("WARNING", "hold.storage", "could not archive " + p.filename().string());
      }
    }
  }

  void full_run() {
    auto cands = prepare();
    J book = load_book_of(book_rel());
    std::vector<std::string> hot_up = hot_up_names(*hot);
    // A240: the day's frozen hot up names, as the nightly data jobs fetched them; a name that joined the hot list after
    // the freeze is left for the next night (its bars and fundamentals were never fetched), never failed. A245: TAM
    // too, by its freeze period (the day and am / pm)
    if(!cfg.hot_freeze_file.empty()) {
      HotFreeze fz;
      std::string period = freeze_period(cfg.model, now);
      if(!period.empty() && read_hot_freeze(cfg.hot_freeze_file, fz) && fz.period() == period) {
        std::vector<std::string> frozen = fz.names();
        std::set<std::string> fs_(frozen.begin(), frozen.end()), in_pool;
        for(const auto &c : cands) in_pool.insert(c.first);
        for(const auto &x : cfg.extra) in_pool.insert(x);
        for(const auto &x : hot_up)
          if(!fs_.count(x) && !in_pool.count(x) && std::find(late_hot.begin(), late_hot.end(), x) == late_hot.end()) late_hot.push_back(x);
        std::string lj;
        for(const auto &x : late_hot) lj += " " + x;
        log.out("INFO", "hold.run", "news hot list frozen at " + fz.frozen_at + ": " + std::to_string(frozen.size()) + " name(s)" +
                                        (fz.carried.empty() ? "" : " (" + std::to_string(fz.carried.size()) + " carried from the last night)") +
                                        (late_hot.empty() ? "" : "; joined later, analyzed next night:" + lj));
        hot_up = frozen;
      } else
        log.out("INFO", "hold.run", "no news hot list freeze for " + (period.empty() ? "this hour" : period) + ": the live hot list");
    }
    if(!hot_up.empty()) {
      std::vector<std::string> u;
      std::set<std::string> se;
      for(const auto &x : hot_up)
        if(se.insert(x).second) u.push_back(x);
      std::string j;
      for(size_t i = 0; i < u.size(); i++) j += (i ? " " : "") + u[i];
      log.out("INFO", "hold.run", "news hot list: " + std::to_string(hot_up.size()) + " candidate(s): " + j);
    }
    std::vector<std::string> pool;
    {
      std::set<std::string> se;
      for(const auto &c : cands)
        if(se.insert(c.first).second) pool.push_back(c.first);
      for(const auto &x : cfg.extra)
        if(se.insert(x).second) pool.push_back(x);
      for(const auto &x : hot_up)
        if(se.insert(x).second) pool.push_back(x);
    }
    log.out("INFO", "hold.run", m.product + " run " + stamp + ": " + std::to_string(cands.size()) + " candidates (" + (source.empty() ? "no pool" : source) +
                                    "), " + std::to_string(book["active"].size()) + " active plans");
    std::vector<std::string> all = pool;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it) all.push_back(it.key());
    analyze_all(all, true);
    std::vector<const J *> ranked;
    for(const auto &t : pool) {
      const J *r = row_of(t);
      if(r && eligible(r) && !cooling(book, t, now)) ranked.push_back(r);
    }
    std::stable_sort(ranked.begin(), ranked.end(), [](const J *a, const J *b) {
      double x = (*a)["Score"].get<double>(), y = (*b)["Score"].get<double>();
      if(x != y) return x > y;
      return py_str((*a)["Product"]) < py_str((*b)["Product"]);
    });
    picks.clear();
    for(size_t i = 0; i < ranked.size() && static_cast<int>(i) < m.top; i++) picks.push_back(py_str((*ranked[i])["Product"]));
    run_book(book, picks, false, true);
    std::vector<std::string> kept;
    for(const auto &t : picks)
      if(book["active"].contains(t)) kept.push_back(t);
    picks = kept;
    for(size_t i = static_cast<size_t>(m.top); i < ranked.size(); i++) {
      if(static_cast<int>(picks.size()) >= m.top) break;
      std::string t = py_str((*ranked[i])["Product"]);
      if(!book["active"].contains(t)) issue(book, *ranked[i]);
      if(book["active"].contains(t)) picks.push_back(t);
    }
    write(out / book_rel(), book_text(book));
    std::vector<std::string> shown = picks;
    for(auto it = book["active"].begin(); it != book["active"].end(); ++it)
      if(std::find(shown.begin(), shown.end(), it.key()) == shown.end()) shown.push_back(it.key());
    if(cfg.watchlists)
      run_watchlists(true, [&](const std::vector<std::string> &wl) {
        std::vector<std::string> all = shown;
        all.insert(all.end(), wl.begin(), wl.end());
        fam_reports(all, book);
      });
    else fam_reports(shown, book);
    write_top(book, pool);
    save_rows(false);
    prune_runs(archive, m.keep_runs);
  }

  void watchlists_only() {
    prepare();
    run_watchlists(false);
    save_rows(true);
  }

  void follow_run() {
    follow_mode = true;
    write(dir / "css" / css_file_name(), stylesheet_text());
    J saved = load_json(state_file(rows_rel()));
    J summary = load_json(state_file(summary_rel()));
    ctx = truthy(jget(saved, "_ctx")) ? saved["_ctx"] : J::object();
    if(saved.is_object()) saved.erase("_ctx");
    J book = load_book_of(book_rel());
    std::vector<std::tuple<WatchList, fs::path, J>> wl_books;
    if(cfg.watchlists)
      for(auto &wl : watchlists(in, cfg.only_user, log)) {
        fs::path rel = report_rel(wl.user) / (wl.stem + "_plans.json");
        wl_books.emplace_back(wl, rel, load_book_of(rel));
      }
    std::vector<J *> books = {&book};
    for(auto &w : wl_books) books.push_back(&std::get<2>(w));
    std::vector<std::string> act;
    std::set<std::string> seen;
    size_t total = 0;
    for(J *b : books)
      for(auto it = (*b)["active"].begin(); it != (*b)["active"].end(); ++it) {
        total++;
        if(seen.insert(it.key()).second) act.push_back(it.key());
      }
    log.out("INFO", "hold.run", m.product + " follow run " + stamp + ": " + std::to_string(total) + " active plans");
    analyze_all(act, false);
    if(saved.is_object())
      for(auto it = saved.begin(); it != saved.end(); ++it)
        if(!rows.count(it.key())) set_row(it.key(), it.value());
    run_book(book, {}, true, false);
    write(out / book_rel(), book_text(book));
    for(const auto &t : jget(summary, "top10").is_array() ? summary["top10"] : J::array())
      if(book["active"].contains(py_str(t))) picks.push_back(py_str(t));
    for(auto &w : wl_books) {
      run_book(std::get<2>(w), {}, true, false);
      write(out / std::get<1>(w), book_text(std::get<2>(w)));
      write_watchlist(std::get<0>(w), std::get<2>(w));
    }
    write_users();
    std::vector<std::string> pool;
    for(const auto &t : jget(summary, "pool").is_array() ? summary["pool"] : J::array()) pool.push_back(py_str(t));
    write_top(book, pool);
  }
};

int run_lock(const fs::path &dir, const std::string &name) {
  std::error_code ec;
  fs::create_directories(dir, ec);
  fs::path p = dir / ("." + name + ".lock");
  int fd = open(p.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(fd < 0) return -1;
  if(flock(fd, LOCK_EX | LOCK_NB) != 0) {
    ::close(fd);
    return -2;
  }
  return fd;
}

}  // namespace

MissVerdict judge_missing(const std::vector<std::string> &missing, size_t analyzed, const std::map<std::string, int> &before) {
  MissVerdict v;
  if(missing.empty()) return v;
  std::string names, stuck;
  for(const std::string &t : missing) {
    auto it = before.find(t);
    int n = (it == before.end() ? 0 : it->second) + 1;
    v.streaks[t] = n;
    names += " " + t;
    if(n >= kHoldMissFailRuns) stuck += " " + t + " (" + std::to_string(n) + " runs)";
  }
  const size_t most = kHoldMissWarnMax(analyzed);
  if(missing.size() > most) {
    v.rc = 2;
    v.text = std::to_string(missing.size()) + " stocks not analyzed for missing data (over " + std::to_string(most) + " of " +
             std::to_string(analyzed) + " analyzed: an outage):" + names + ": exit 2";
  } else if(!stuck.empty()) {
    v.rc = 2;
    v.text = "missing data " + std::to_string(kHoldMissFailRuns) + " full runs in a row:" + stuck + ": exit 2";
  } else {
    v.text = std::to_string(missing.size()) + " of " + std::to_string(analyzed + missing.size()) +
             " stocks not analyzed for missing data (a WARN; a FAIL after " + std::to_string(kHoldMissFailRuns) +
             " full runs in a row or over " + std::to_string(most) + " in one run):" + names;
  }
  return v;
}

RunResult run_hold(const RunConfig &cfg) {
  RunResult res;
  auto model = make_model(cfg.model);
  if(!model) {
    res.rc = 64;
    res.error = "unknown model " + cfg.model + " (tam or fam)";
    return res;
  }
  Log log;
  if(!cfg.log_file.empty()) {
    std::error_code ec;
    fs::create_directories(fs::path(cfg.log_file).parent_path(), ec);
    log.f.open(cfg.log_file, std::ios::app);
  }
  HoldParams prm;
  std::string why;
  if(!HoldParams::load(cfg.model == "tam" ? tam_param_fields() : fam_param_fields(), cfg.params_file, prm, why)) {
    res.rc = 1;
    res.error = "params refused: " + why;
    log.out("ERROR", "hold.run", res.error);
    return res;
  }
  model->use_params(prm);
  model->in.osa_root = cfg.osa_root;
  model->in.seed_file = cfg.seed_file;
  model->in.now = cfg.now;
  model->in.log = [&log](const std::string &lv, const std::string &m) { log.out(lv, "hold.pool", m); };
  log.out("INFO", "hold.run", model->product + " " + cfg.core + " (" + (cfg.mode == RunConfig::Follow ? "follow" : cfg.mode == RunConfig::Full ? "full" : "watch lists") +
                                  ") at " + iso(cfg.now) + ", " + (prm.file.empty() ? std::string("built-in params") : "params " + prm.file));
  BarsFile bars;
  if(!bars.load(cfg.bars_file, why)) {
    res.rc = 1;
    res.error = why;
    log.out("ERROR", "hold.run", why);
    return res;
  }
  std::vector<Split> splits;   // A433
  if(!cfg.splits_file.empty()) {
    if(!load_splits(cfg.splits_file, splits, &why)) log.out("WARNING", "hold.run", "no splits file, no plan is adjusted for a split: " + why);
    const std::string today = strf(cfg.now, "%Y-%m-%d");
    splits.erase(std::remove_if(splits.begin(), splits.end(), [&](const Split &s) { return s.ex_date > today; }), splits.end());
    for(const std::string &t : bars.adjust(splits)) log.out("INFO", "hold.run", t + ": the bars of before its split put at the new scale");
  }
  int lock = run_lock(fs::path(cfg.out_root) / "screeners" / cfg.model, "osa_" + cfg.model + "_plans");
  if(lock == -2) {
    res.rc = 3;
    res.error = "another " + model->product + " plan run is in progress in " + cfg.out_root;
    log.out("ERROR", "hold.run", res.error);
    return res;
  }
  Runner r(cfg, *model, bars, log);
  r.splits = splits;
  try {
    if(cfg.mode == RunConfig::Follow) r.follow_run();
    else if(cfg.mode == RunConfig::WatchlistsOnly) r.watchlists_only();
    else r.full_run();
  } catch(const std::exception &e) {
    res.rc = 1;
    res.error = std::string("run failed: ") + e.what();
    log.out("ERROR", "hold.run", res.error);
    if(lock >= 0) ::close(lock);
    res.written = r.written;
    return res;
  }
  if(lock >= 0) ::close(lock);
  res.analyzed = r.rows.size();
  res.failed = r.failed.size();
  res.picks = r.picks;
  res.written = r.written;
  res.late_hot = r.late_hot;
  std::string j;
  for(size_t i = 0; i < r.picks.size(); i++) j += (i ? " " : "") + r.picks[i];
  log.out("INFO", "hold.run", model->product + " run " + r.stamp + " finished: " + std::to_string(r.rows.size()) + " analyzed, " +
                                  std::to_string(r.failed.size()) + " failed, top " + std::to_string(r.picks.size()) + ": " + j);
  if(r.rows.empty()) {
    res.rc = 1;
    res.error = "no stock could be analyzed";
    return res;
  }
  // A244: a run whose only failures are stocks with too short a history (recent listings: SPCX, SKHY, CBRS, ANT on
  // 12/22) succeeded (exit 0) with a warning; any other failure (no bars, no fundamentals, an error) is exit 2
  res.short_history = r.short_history.size();
  bool only_short = !r.failed.empty() && std::all_of(r.failed.begin(), r.failed.end(), [&](const auto &f) { return r.short_history.count(f.first) > 0; });
  if(only_short) {
    std::string names;
    for(const auto &f : r.failed) names += " " + f.first;
    log.out("WARNING", "hold.run", "only too-short-history stocks were skipped (recent listings, analyzed once they have " +
                                       std::to_string(model->min_bars) + " daily bars):" + names + ": exit 0");
  }
  // 12/24: the stocks missing data (not a recent listing): a WARN naming them, a FAIL only for an outage (judge_missing)
  for(const auto &f : r.failed)
    if(!r.short_history.count(f.first)) res.missing.push_back(f.first);
  std::map<std::string, int> before;
  const bool keep_streak = !cfg.miss_file.empty() && cfg.mode == RunConfig::Full;
  if(keep_streak) {
    osa::J m;
    if(osa::read_json(cfg.miss_file, m) && m.is_object() && m.contains("streaks") && m["streaks"].is_object())
      for(auto it = m["streaks"].begin(); it != m["streaks"].end(); ++it)
        if(it.value().is_number_integer()) before[it.key()] = it.value().get<int>();
  }
  MissVerdict mv = judge_missing(res.missing, r.rows.size(), before);
  if(keep_streak) {
    osa::J st = osa::J::object();
    for(const auto &kv : mv.streaks) st[kv.first] = kv.second;
    std::error_code mk;
    fs::create_directories(fs::path(cfg.miss_file).parent_path(), mk);
    osa::atomic_write(cfg.miss_file, osa::J{{"schema", "hold_missing/1"}, {"model", cfg.model}, {"core", cfg.core}, {"streaks", st}}.dump() + "\n");
  }
  res.miss_text = mv.text;
  if(!mv.text.empty()) log.out(mv.rc ? "ERROR" : "WARNING", "hold.run", mv.text);
  res.rc = mv.rc;
  (void)only_short;
  // the FAM update time the website shows (run_osa_fam_model.sh: the main core's full run, epoch seconds at its end)
  if(cfg.model == "fam" && cfg.core == "main" && cfg.mode == RunConfig::Full) {
    std::string rel = "all_stocks/osa_fam_last_update.txt";
    if(osa::atomic_write((fs::path(cfg.out_root) / rel).string(), std::to_string(static_cast<long long>(time(nullptr))) + "\n", &why))
      res.written.push_back(rel);
    else log.out("ERROR", "hold.run", "could not write " + rel + ": " + why);
  }
  return res;
}


// ---- the symbols a model's bars file must cover
CorePaths core_paths(const std::string &prod_root, const std::string &osa_root, const std::string &output_root, const std::string &model,
                     const std::string &core) {
  CorePaths p;
  fs::path sub = core == "main" ? fs::path() : fs::path("cores") / "hold" / model / core;
  p.core_in = (fs::path(osa_root) / sub).string();
  p.out_root = (fs::path(output_root) / sub).string();
  fs::path mine = fs::path(prod_root) / "etc" / "hold" / model / core / "params.json";
  std::error_code ec;
  p.params_file = !prod_root.empty() && fs::exists(mine, ec) ? mine.string() : (fs::path(osa_root) / "var" / "osa_hold" / model / core / "params.json").string();
  return p;
}

std::vector<std::pair<std::string, std::string>> report_links(const fs::path &o, const fs::path &i, const fs::path &folder, const std::string &ticker) {
  std::vector<std::pair<std::string, std::string>> res;
  std::string name = ticker;
  for(size_t p; (p = name.find('^')) != std::string::npos;) name.replace(p, 1, "IDX_");
  for(const auto &lr : std::vector<std::pair<std::string, std::string>>{{"Technical report", "all_stocks/" + name + "/" + name + ".html"},
                                                                        {"Fundamentals report", "fam/" + name + "/" + name + ".html"}}) {
    std::error_code ec;
    if(fs::is_regular_file(o / lr.second, ec) || fs::is_regular_file(i / lr.second, ec))
      res.push_back({lr.first, fs::path(o / lr.second).lexically_relative(folder).string()});
  }
  return res;
}

std::vector<std::string> card_symbols(const std::string &output_root, const std::string &osa_root, const std::string &model) {
  std::vector<std::string> out;
  if(model != "tam" && model != "fam") return out;
  fs::path rel = fs::path("screeners") / model / "reports" / (model + "_plans.json");
  std::error_code ec;
  fs::path f = fs::path(output_root) / rel;
  if(output_root.empty() || !fs::exists(f, ec)) f = fs::path(osa_root) / rel;
  if(osa_root.empty() && output_root.empty()) return out;
  J b = load_book(f.string());
  const J &a = jget(b, "active");
  if(a.is_object())
    for(auto it = a.begin(); it != a.end(); ++it) {
      auto n = normalize_ticker(it.key());
      if(n && std::find(out.begin(), out.end(), *n) == out.end()) out.push_back(*n);
    }
  return out;
}

std::string hold_symbols_file(const std::string &prod_root, const std::string &model) { return prod_root + "/market/hold_symbols_" + model + ".txt"; }

SymbolsResult hold_model_symbols(const SymbolsConfig &c) {
  SymbolsResult r;
  std::set<std::string> all, pool, plans, watch, hot, held;
  auto add = [&all](std::set<std::string> &part, const std::string &t) {
    auto n = normalize_ticker(t);
    if(!n) return;
    part.insert(*n);
    all.insert(*n);
  };
  std::set<std::string> none;
  add(none, "SPY");   // both models' context (the market trend)
  Log quiet;          // the watch list warnings: the plan runs log them
  int hot_hours = 0;
  for(const auto &core : c.cores) {
    if(!name_ok(core)) {
      r.notes.push_back("core " + core + ": not a core name");
      continue;
    }
    CorePaths p = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, core);
    std::error_code ec;
    if(core != "main" && !fs::exists(p.core_in, ec) && !fs::exists(p.out_root, ec)) {
      r.notes.push_back("core " + core + ": no " + c.model + " core");
      continue;
    }
    auto model = make_model(c.model);
    if(!model) {
      r.notes.push_back("unknown model " + c.model);
      return r;
    }
    HoldParams prm;
    std::string why;
    if(!HoldParams::load(c.model == "tam" ? tam_param_fields() : fam_param_fields(), p.params_file, prm, why)) {
      r.notes.push_back("core " + core + ": params refused (" + why + "): the built-in pool settings");
      prm = HoldParams::defaults(c.model == "tam" ? tam_param_fields() : fam_param_fields());
    }
    model->use_params(prm);
    model->in.osa_root = c.osa_root;
    model->in.seed_file = c.seed_file;
    model->in.now = c.now;
    hot_hours = std::max(hot_hours, model->news_hot_hours);
    r.cores.push_back(core);
    J ctx = J::object();
    try {
      for(const auto &x : model->universe(ctx)) add(pool, x.first);
    } catch(const std::exception &e) {
      r.notes.push_back("core " + core + ": no pool (" + e.what() + ")");
    }
    if(core == c.cores.front()) r.pool_source = sv(ctx, "pool_source");
    // a book: the output root's when it has one, else the old OSA's (as the run reads it)
    auto book_active = [&](const fs::path &rel) {
      fs::path f = fs::path(p.out_root) / rel;
      if(!fs::exists(f, ec)) f = fs::path(p.core_in) / rel;
      J b = load_book(f.string());
      const J &a = jget(b, "active");
      if(a.is_object())
        for(auto it = a.begin(); it != a.end(); ++it) add(plans, it.key());
    };
    book_active(fs::path("screeners") / c.model / "reports" / (c.model + "_plans.json"));
    for(const auto &wl : watchlists(p.core_in, "", quiet)) {
      for(const auto &t : wl.products) add(watch, t);
      book_active(fs::path("profiles") / wl.user / "reports" / c.model / (wl.stem + "_plans.json"));
    }
  }
  // A240: the frozen hot up names when there is a freeze for this period (A245: day, or day and slot), else the live
  // hot list's
  HotFreeze fz;
  std::string period = c.hot_freeze_file.empty() ? "" : freeze_period(c.model, c.now);
  if(!period.empty() && read_hot_freeze(c.hot_freeze_file, fz) && fz.period() == period) {
    r.hot_frozen = true;
    for(const auto &t : fz.names()) add(hot, t);
  } else
    for(const auto &t : hot_up_names(hot_items(c.hot_file, hot_hours, c.now))) add(hot, t);
  r.hot_names.assign(hot.begin(), hot.end());
  // A158: every symbol a osa_prod hold core of this model still holds or works (var/hold/hold_symbols.json, written by the
  // hold step, D45). A position whose model plan has ended is no longer "active" in any plan book, yet it must be
  // sold: without its daily bar its exit never fills and its stop is never checked (FBIN / HCM since 12/16).
  if(!c.prod_root.empty()) {
    osa::J hs;
    std::string why;
    if(osa::read_json(c.prod_root + "/var/hold/hold_symbols.json", hs, &why) && hs.is_object() && hs.contains("cores") &&
       hs["cores"].is_object())
      for(auto it = hs["cores"].begin(); it != hs["cores"].end(); ++it)
        if(it.key().rfind(c.model + "_", 0) == 0 && it.value().is_array())
          for(const osa::J &t : it.value())
            if(t.is_string()) add(held, t.get<std::string>());
  }
  r.symbols.assign(all.begin(), all.end());
  r.pool = pool.size();
  r.plans = plans.size();
  r.watch = watch.size();
  r.hot = hot.size();
  r.held = held.size();
  return r;
}

std::string hold_symbols_text(const SymbolsResult &r, const std::string &model, Us now) {
  std::string cores;
  for(const auto &x : r.cores) cores += (cores.empty() ? "" : ",") + x;
  std::string t = "# the " + model + " bars file's symbols (osa_services hold, " + iso(now) + "): cores " + cores + "; " +
                  std::to_string(r.symbols.size()) + " symbols: pool " + std::to_string(r.pool) + " (" +
                  (r.pool_source.empty() ? "none" : r.pool_source) + "), plans " + std::to_string(r.plans) + ", watch lists " +
                  std::to_string(r.watch) + ", news hot " + std::to_string(r.hot) + ", held " + std::to_string(r.held) + "\n";
  for(const auto &n : r.notes) t += "# " + n + "\n";
  for(const auto &s : r.symbols) t += s + "\n";
  return t;
}

// ---- A240 / A245: the hold hot list freeze (FAM, TAM)
std::vector<std::string> HotFreeze::names() const {
  std::vector<std::string> out;
  for(const auto *v : {&symbols, &carried})
    for(const auto &t : *v)
      if(std::find(out.begin(), out.end(), t) == out.end()) out.push_back(t);
  return out;
}

std::string hot_freeze_file(const std::string &prod_root, const std::string &model) { return prod_root + "/market/hold_hot_" + model + ".json"; }
std::string freeze_day(Us now) { return day_iso(et_day(now)); }
std::string HotFreeze::period() const { return slot.empty() ? day : day + " " + slot; }
std::string freeze_period(const std::string &model, Us now) {
  if(model == "fam") return freeze_day(now);
  if(model != "tam") return "";
  // A245: TAM's two nightly sets: 02:25 history -> 03:00 / 03:15 runs (am), 19:55 history -> 20:30 / 20:45 runs (pm,
  // catch-up to 22:45); the trading day's hourly history runs (follow) have none
  Wall w = wall(now);
  int m = w.H * 60 + w.M;
  if(m < 9 * 60 + 30) return freeze_day(now) + " am";
  if(m >= 17 * 60) return freeze_day(now) + " pm";
  return "";
}

namespace {
std::vector<std::string> ticker_list(const J &doc, const char *key) {
  std::vector<std::string> out;
  const J &a = jget(doc, key);
  if(a.is_array())
    for(const auto &x : a)
      if(x.is_string())
        if(auto n = normalize_ticker(x.get<std::string>()); n && std::find(out.begin(), out.end(), *n) == out.end()) out.push_back(*n);
  return out;
}
std::string hot_freeze_text(const HotFreeze &f) {
  J d = J::object();
  d["schema"] = "hold_hot_freeze/1";
  d["model"] = f.model;
  d["day"] = f.day;
  if(!f.slot.empty()) d["slot"] = f.slot;   // A245: TAM only (a FAM file is as A240 wrote it)
  d["frozen_at"] = f.frozen_at;
  d["symbols"] = f.symbols;
  d["carried"] = f.carried;
  d["late"] = f.late;
  return d.dump(1) + "\n";
}
}  // namespace

bool read_hot_freeze(const std::string &path, HotFreeze &out) {
  std::string text;
  if(path.empty() || !read_file(path, text)) return false;
  J d = J::parse(text, nullptr, false);
  if(d.is_discarded() || !d.is_object() || sv(d, "schema") != "hold_hot_freeze/1" || sv(d, "day").size() != 10) return false;
  out = HotFreeze();
  out.model = sv(d, "model");
  out.day = sv(d, "day");
  out.slot = sv(d, "slot");
  out.frozen_at = sv(d, "frozen_at");
  out.symbols = ticker_list(d, "symbols");
  out.carried = ticker_list(d, "carried");
  out.late = ticker_list(d, "late");
  return true;
}

HotFreeze freeze_hot(const SymbolsConfig &c, const std::string &path, bool &wrote, std::string &why) {
  wrote = false;
  std::string period = freeze_period(c.model, c.now), day = freeze_day(c.now);
  if(period.empty()) return HotFreeze();   // A245: no freeze period (TAM in the trading day)
  HotFreeze old;
  bool have = read_hot_freeze(path, old);
  if(have && old.period() == period) return old;   // the period's first freeze holds
  SymbolsConfig live = c;
  live.hot_freeze_file.clear();
  SymbolsResult r = hold_model_symbols(live);
  HotFreeze f;
  f.model = c.model;
  f.day = day;
  f.slot = period.size() > day.size() ? period.substr(day.size() + 1) : "";
  f.frozen_at = iso(c.now);
  f.symbols = r.hot_names;
  // the last freeze's late names (an earlier period at most 4 days old: a long break drops them), once; the periods
  // order as text (YYYY-MM-DD, then am before pm)
  auto od = parse(old.day), nd = parse(day);
  if(have && od && nd && old.period() < period && *nd >= *od && *nd - *od <= 4 * DAY_US)
    for(const auto &t : old.late)
      if(std::find(f.symbols.begin(), f.symbols.end(), t) == f.symbols.end()) f.carried.push_back(t);
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  if(osa::atomic_write(path, hot_freeze_text(f), &why)) wrote = true;
  return f;
}

bool add_late_hot(const std::string &path, const std::string &period, const std::vector<std::string> &late, std::string &why) {
  HotFreeze f;
  if(late.empty() || period.empty() || !read_hot_freeze(path, f) || f.period() != period) return false;
  bool changed = false;
  for(const auto &t : late)
    if(std::find(f.late.begin(), f.late.end(), t) == f.late.end()) {
      f.late.push_back(t);
      changed = true;
    }
  return !changed || osa::atomic_write(path, hot_freeze_text(f), &why);
}

}  // namespace osa::hdata
