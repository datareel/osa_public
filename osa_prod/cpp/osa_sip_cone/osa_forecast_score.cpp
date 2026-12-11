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
// osa_forecast_score: scoring the forecast cone, in C++ for osa_prod (the production twin of osa_public's
// python/osa_sip/osa_sip/forecast/score.py, `osa_forecast.sh score`; the Python file stays the development version).
//
// Every forecast in proc/osa_forecast/<day>/forecasts.jsonl is scored once the bars cover its horizon (the newest run
// input bars of the day, proc/osa_forecast/inputs/<stamp>/bars_5m.csv, or a --bars folder), one line per horizon and
// one for the plan odds in scores.jsonl. Each scored horizon moves its session's band factors in
// var/osa_forecast/calibration.json a small step toward 50% / 80% coverage (adaptive conformal inference), and
// proc/osa_forecast/forecast_scores.json keeps the Calibration Score per session for today, 5 and 10 days:
//   Coverage 40 (20 per band), Skill 40 (the 10-90% interval score against the baseline cone), Direction 20 (the
//   Brier score of "Target 1 before the stop"); a session with no scored plan odds is scored on 80, scaled to 100.
// Then osa_forecast_db --once ingests the database (when built beside it).
//
//   osa_forecast_score [--data DIR] [--day YYYY-MM-DD] [--bars DIR ...] [--no-db]
//
// The files are byte-equal to the Python's (the 'updated' times aside); stdout: the per session "today" lines.
// ----------------------------------------------------------- //
#include <stdexcept>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <dirent.h>
#include <fcntl.h>

#include <cmath>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "cone_model.h"
#include "reg_py.h"

using J = reg::J;

static const double GAMMA = 0.02;
static const double CAL_MIN = 0.5, CAL_MAX = 2.5;
static const char *TAU_KEYS[5] = {"q10", "q25", "q50", "q75", "q90"};
static const double TAUS[5] = {0.10, 0.25, 0.50, 0.75, 0.90};
static const char *SESSIONS[3] = {"pre", "regular", "post"};

static std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? v : d; }
static bool exists(const std::string &p) { struct stat st; return ::stat(p.c_str(), &st) == 0; }
static int session_start(const std::string &s) { return s == "pre" ? 240 : s == "regular" ? 570 : 960; }

static std::string dumps_sorted(const J &v) {        // json.dumps(v, sort_keys=True): ', ' / ': '
  if(v.is_object()) {
    std::vector<std::string> keys;
    for(auto it = v.begin(); it != v.end(); ++it) keys.push_back(it.key());
    std::sort(keys.begin(), keys.end());
    std::string o = "{";
    for(size_t i = 0; i < keys.size(); i++) {
      if(i) o += ", ";
      reg::dump_string(o, keys[i]);
      o += ": " + dumps_sorted(v[keys[i]]);
    }
    return o + "}";
  }
  if(v.is_array()) {
    std::string o = "[";
    for(size_t i = 0; i < v.size(); i++) o += (i ? ", " : "") + dumps_sorted(v[i]);
    return o + "]";
  }
  std::string o;
  reg::dump_value(o, v, 0, true);
  return o;
}

static std::vector<J> read_jsonl(const std::string &path) {
  std::vector<J> out;
  std::ifstream f(path);
  std::string line;
  while(std::getline(f, line)) {
    std::string t = reg::strip(line);
    if(t.empty()) continue;
    J v;
    if(reg::loads(t, v)) out.push_back(v);
  }
  return out;
}
static J load_json(const std::string &path) {
  std::ifstream f(path);
  if(!f) return J();
  std::stringstream ss;
  ss << f.rdbuf();
  J v;
  return reg::loads(ss.str(), v) ? v : J();
}
static void makedirs(const std::string &d) {
  std::string cur;
  for(size_t i = 0; i < d.size(); i++) {
    cur += d[i];
    if(d[i] == '/' && i) ::mkdir(cur.c_str(), 0755);
  }
  ::mkdir(d.c_str(), 0755);
}
static void write_atomic(const std::string &path, const std::string &text) {
  makedirs(path.substr(0, path.rfind('/')));
  std::string tmp = path + ".tmp." + std::to_string(getpid());
  // a failed write (disk full) never renames a truncated file over the good one (review 11/20)
  bool ok;
  { std::ofstream f(tmp, std::ios::binary); f << text; f.flush(); ok = (bool)f; }
  if(!ok || ::rename(tmp.c_str(), path.c_str()) != 0) {
    ::unlink(tmp.c_str());
    throw std::runtime_error("cannot write " + path);
  }
}
static std::string now_iso() {
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  char b[32];
  strftime(b, sizeof b, "%Y-%m-%dT%H:%M:%S", &l);
  return b;
}
static std::string today_iso() {
  time_t t = time(nullptr);
  struct tm l;
  localtime_r(&t, &l);
  char b[16];
  strftime(b, sizeof b, "%Y-%m-%d", &l);
  return b;
}
static std::vector<std::string> list_dir(const std::string &d) {
  std::vector<std::string> out;
  DIR *dir = opendir(d.c_str());
  if(!dir) return out;
  while(struct dirent *e = readdir(dir)) {
    std::string n = e->d_name;
    if(n != "." && n != "..") out.push_back(n);
  }
  closedir(dir);
  std::sort(out.begin(), out.end());
  return out;
}
static double num(const J &v) { return reg::to_float(v, "value"); }
static std::string hhmm(int m) { char b[16]; snprintf(b, sizeof b, "%02d:%02d", m / 60, m % 60); return b; }
static int minute_of(const std::string &t) { return atoi(t.substr(11, 2).c_str()) * 60 + atoi(t.substr(14, 2).c_str()); }

// fit.day_bars: {SYMBOL: bars of the day} from <dir>/<day>.csv and the newest <dir>/<YYYYmmdd>_*/bars_5m.csv; a
// later source fills a symbol the earlier lacked or had fewer bars of
static cone::BarMap day_bars(const std::vector<std::string> &dirs, const std::string &day) {
  cone::BarMap out;
  std::string compact;
  for(char c : day) if(c != '-') compact += c;
  for(auto &d : dirs) {
    std::vector<std::string> cands = {d + "/" + day + ".csv"};
    if(exists(d + "/" + day + ".csv.gz")) std::fprintf(stderr, "WARNING %s/%s.csv.gz: gzip bars are not read here\n", d.c_str(), day.c_str());
    std::vector<std::string> runs;
    for(auto &n : list_dir(d))
      if(n.rfind(compact + "_", 0) == 0 && exists(d + "/" + n + "/bars_5m.csv")) runs.push_back(d + "/" + n + "/bars_5m.csv");
    if(!runs.empty()) cands.push_back(runs.back());
    for(auto &c : cands) {
      if(!exists(c)) continue;
      for(auto &kv : cone::read_bars(c)) {
        std::vector<cone::Bar> mine;
        for(auto &b : kv.second) if(b.date == day) mine.push_back(b);
        if(!mine.empty() && mine.size() > out[kv.first].size()) out[kv.first] = mine;
      }
    }
  }
  for(auto it = out.begin(); it != out.end();) it = it->second.empty() ? out.erase(it) : std::next(it);
  return out;
}

static double pinball(double y, double q, double tau) {
  double d = y - q;
  return reg::py_max(tau * d, (tau - 1) * d);
}
static double interval_score(double y, double lo, double hi, double alpha = 0.2) {
  double s = hi - lo;
  if(y < lo) s += 2 / alpha * (lo - y);
  else if(y > hi) s += 2 / alpha * (y - hi);
  return s;
}

static std::vector<J> score_forecast(const J &f, const std::vector<cone::Bar> &bars) {
  std::vector<J> out;
  std::string day = reg::py_str(f["day"]);
  int end0 = minute_of(reg::py_str(f["origin_time"]));
  J p0j = f["origin_price"];
  double p0 = num(p0j);
  std::vector<cone::Bar> mine;
  for(auto &b : bars) if(b.date == day) mine.push_back(b);
  if(mine.empty()) return out;
  int last_end = mine.back().end;
  const J &hz = f.contains("horizons") && f["horizons"].is_object() ? f["horizons"] : J::object();
  bool baseline = f.contains("baseline") && reg::truthy(f["baseline"]);
  for(auto it = hz.begin(); it != hz.end(); ++it) {
    const J &node = it.value();
    if(!node.contains("cut") || reg::truthy(node["cut"])) continue;
    int h = std::stoi(it.key());
    int t = end0 + h;
    if(last_end < t) continue;
    const cone::Bar *last = nullptr;
    for(auto &b : mine) if(end0 < b.end && b.end <= t) last = &b;
    J price = last ? J(last->c) : p0j;
    double pr = num(price), sig = num(node["sigma"]);
    double z = std::log(pr / p0) / sig;
    double qz[5], bz[5];
    for(int k = 0; k < 5; k++) qz[k] = std::log(num(node[TAU_KEYS[k]]) / p0) / sig;
    for(int k = 0; k < 5; k++) bz[k] = std::log(num(node["base"][k]) / p0) / sig;
    long long rank = 0;
    for(double q : qz) if(z > q) rank++;
    std::vector<double> pb;
    for(int k = 0; k < 5; k++) pb.push_back(pinball(z, qz[k], TAUS[k]));
    J s = J::object();
    s["type"] = "score";
    s["id"] = reg::py_str(f["id"]) + "|" + std::to_string(h);
    s["forecast_id"] = f["id"];
    s["day"] = day;
    s["ticker"] = f["ticker"];
    s["session"] = f["session"];
    s["event_time"] = day + " " + hhmm(t);
    s["horizon"] = h;
    s["price"] = price;
    s["z"] = z;
    s["rank"] = rank;
    s["in50"] = (qz[1] <= z && z <= qz[3]) ? 1 : 0;
    s["in80"] = (qz[0] <= z && z <= qz[4]) ? 1 : 0;
    s["base_in80"] = (bz[0] <= z && z <= bz[4]) ? 1 : 0;
    s["pinball"] = reg::py_sum(pb) / 5;
    s["interval"] = interval_score(z, qz[0], qz[4]);
    s["base_interval"] = interval_score(z, bz[0], bz[4]);
    s["baseline"] = baseline;
    out.push_back(s);
  }
  double win = f.contains("window_min") && reg::truthy(f["window_min"]) ? num(f["window_min"]) : 0;
  if(win >= cone::BAR_MIN && last_end >= end0 + win) {
    std::vector<const cone::Bar *> window, before;
    std::string sess = reg::py_str(f["session"]);
    for(auto &b : mine) if(end0 < b.end && b.end <= end0 + win) window.push_back(&b);
    int ss = session_start(sess);
    for(auto &b : mine) if(ss <= b.start && b.end <= end0) before.push_back(&b);
    J line = J::object();
    line["type"] = "score";
    line["id"] = reg::py_str(f["id"]) + "|plan";
    line["forecast_id"] = f["id"];
    line["day"] = day;
    line["ticker"] = f["ticker"];
    line["session"] = f["session"];
    line["event_time"] = day + " " + hhmm(end0 + (int)win);
    line["horizon"] = "plan";
    line["window_min"] = f["window_min"];
    line["baseline"] = baseline;
    double lo = p0;
    bool first = true;
    for(auto *b : window) { if(first || b->l < lo) lo = b->l; first = false; }
    if(!window.empty() && p0 < lo) lo = p0;
    line["dip_pct"] = 100.0 * (1 - lo / p0);
    line["worst_dip_pct"] = f.contains("worst_dip_pct") ? f["worst_dip_pct"] : J();
    double high = p0;
    first = true;
    for(auto *b : before) { if(first || b->h > high) high = b->h; first = false; }
    if(!before.empty() && p0 > high) high = p0;
    long long nh = 0;
    for(auto *b : window) if(b->h > high) nh = 1;
    line["new_high"] = nh;
    line["p_new_high"] = f.contains("p_new_high") ? f["p_new_high"] : J();
    const J &lv = f.contains("levels") && f["levels"].is_object() ? f["levels"] : J::object();
    J t1 = lv.contains("t1") ? lv["t1"] : J(), stop = lv.contains("stop") ? lv["stop"] : J();
    if(reg::truthy(t1) && reg::truthy(stop) && num(t1) > p0 && p0 > num(stop)) {
      long long hit = 0;
      for(auto *b : window) {
        if(b->l <= num(stop)) break;
        if(b->h >= num(t1)) { hit = 1; break; }
      }
      line["t1_first"] = hit;
      line["p_t1_first"] = f.contains("p_t1_first") ? f["p_t1_first"] : J();
    }
    out.push_back(line);
  }
  return out;
}

static void update_calibration(J &cal, const std::vector<J> &lines) {
  if(!cal.is_object()) cal = J::object();
  for(auto &s : lines) {
    if(s["horizon"] == J("plan") || (s.contains("baseline") && reg::truthy(s["baseline"]))) continue;
    std::string sess = reg::py_str(s["session"]), h = reg::py_str(s["horizon"]);
    if(!cal.contains(sess)) cal[sess] = J::object();
    if(!cal[sess].contains(h)) cal[sess][h] = J{{"c50", 1.0}, {"c80", 1.0}};
    J &node = cal[sess][h];
    for(auto key : {std::make_pair("c50", 0.5), std::make_pair("c80", 0.8)}) {
      long long hit = s[key.first == std::string("c50") ? "in50" : "in80"].get<long long>();
      double c = node.contains(key.first) ? num(node[key.first]) : 1.0;
      c = c * std::exp(GAMMA * (double(1 - hit) - (1 - key.second)));
      node[key.first] = reg::py_min(CAL_MAX, reg::py_max(CAL_MIN, c));
    }
    node["n"] = (node.contains("n") ? node["n"].get<long long>() : 0LL) + 1;
  }
  cal["updated"] = now_iso();
}

static double band_points(double cov, double target) {
  double err = std::fabs(cov - target) * 100;
  return 20.0 * reg::py_max(0.0, reg::py_min(1.0, 1 - (err - 5) / 15));
}

static J calibration_score(const std::vector<J> &lines) {
  std::vector<const J *> hz, plan;
  for(auto &s : lines) {
    bool is_plan = s.contains("horizon") && s["horizon"] == J("plan");
    if(!is_plan) hz.push_back(&s);
    else if(s.contains("t1_first") && s.contains("p_t1_first") && !s["p_t1_first"].is_null()) plan.push_back(&s);
  }
  J out = J::object();
  out["n"] = (long long)hz.size();
  out["plan_n"] = (long long)plan.size();
  if(hz.empty()) { out["score"] = nullptr; return out; }
  auto mean_int = [](const std::vector<const J *> &v, const char *k) {
    long long t = 0;
    for(auto *s : v) t += (*s)[k].get<long long>();
    return double(t) / double(v.size());
  };
  auto mean_f = [](const std::vector<const J *> &v, const char *k) {
    std::vector<double> x;
    for(auto *s : v) x.push_back(num((*s)[k]));
    return reg::py_sum(x) / double(v.size());
  };
  double c50 = mean_int(hz, "in50"), c80 = mean_int(hz, "in80");
  double isc = mean_f(hz, "interval"), bis = mean_f(hz, "base_interval");
  double skill = bis > 0 ? 1 - isc / bis : 0.0;
  double pts = band_points(c50, 0.5) + band_points(c80, 0.8) + 40.0 * reg::py_max(0.0, reg::py_min(1.0, skill / 0.2));
  out["cover50"] = c50;
  out["cover80"] = c80;
  out["interval_skill"] = skill;
  std::map<std::string, std::vector<const J *>> by_h;
  for(auto *s : hz) by_h[reg::py_str((*s)["horizon"])].push_back(s);
  J bh = J::object();
  for(auto &kv : by_h) bh[kv.first] = J{{"n", (long long)kv.second.size()}, {"cover50", mean_int(kv.second, "in50")}, {"cover80", mean_int(kv.second, "in80")}};
  out["by_horizon"] = bh;
  if(!plan.empty()) {
    double rate = mean_int(plan, "t1_first");
    std::vector<double> br, bb;
    for(auto *s : plan) {
      double p = num((*s)["p_t1_first"]), t = double((*s)["t1_first"].get<long long>());
      br.push_back(std::pow(p - t, 2.0));
      bb.push_back(std::pow(rate - t, 2.0));
    }
    double brier = reg::py_sum(br) / double(plan.size()), base = reg::py_sum(bb) / double(plan.size());
    double bss = base > 0 ? 1 - brier / base : 0.0;
    out["t1_rate"] = rate;
    out["brier_t1"] = brier;
    out["brier_t1_base"] = base;
    out["brier_skill"] = bss;
    pts += 20.0 * reg::py_max(0.0, reg::py_min(1.0, bss / 0.1));
    out["score"] = reg::py_round(pts, 1);
  } else {
    out["score"] = reg::py_round(pts * 100 / 80, 1);
  }
  return out;
}

static J report_scores(const std::string &data, const std::string &day) {
  std::string root = data + "/proc/osa_forecast";
  std::vector<std::string> days;
  for(auto &d : list_dir(root))
    if(d.size() == 10 && d <= day && exists(root + "/" + d + "/scores.jsonl")) days.push_back(d);
  J out = J::object();
  out["day"] = day;
  out["updated"] = now_iso();
  out["sessions"] = J::object();
  std::map<std::string, std::vector<J>> cache;
  for(const char *sess : SESSIONS) {
    J node = J::object();
    for(auto w : {std::make_pair("today", 1), std::make_pair("5d", 5), std::make_pair("10d", 10)}) {
      std::vector<std::string> use(days.size() > size_t(w.second) ? days.end() - w.second : days.begin(), days.end());
      std::vector<J> lines;
      for(auto &d : use) {
        if(!cache.count(d)) cache[d] = read_jsonl(root + "/" + d + "/scores.jsonl");
        for(auto &s : cache[d]) if(s.contains("session") && s["session"] == J(sess)) lines.push_back(s);
      }
      J r = calibration_score(lines);
      J du = J::array();
      for(auto &d : use) du.push_back(d);
      r["days"] = du;
      node[w.first] = r;
    }
    out["sessions"][sess] = node;
  }
  std::string text;
  reg::dump_value(text, out, 0, true);
  write_atomic(root + "/forecast_scores.json", text + "\n");
  return out;
}

static std::string self_bin() {
  char buf[4096];
  ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
  if(n <= 0) return "";
  buf[n] = 0;
  std::string p = buf;
  return p.substr(0, p.rfind('/'));
}

static int ingest_db(const std::string &data, const std::string &var) {
  std::string prog = self_bin() + "/osa_forecast_db";
  if(!exists(prog)) return -1;
  std::vector<std::string> argv = {prog, "--once", "--data", data};
  if(!var.empty()) { argv.push_back("--var"); argv.push_back(var); }
  pid_t pid = fork();
  if(pid == 0) {
    int fd = ::open("/dev/null", O_WRONLY);
    if(fd >= 0) { dup2(fd, 1); dup2(fd, 2); }
    alarm(60);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execv(a[0], a.data());
    _exit(127);
  }
  int st = 0;
  if(pid > 0) waitpid(pid, &st, 0);
  return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

static int real_main(int argc, char **argv) {
  std::string data, day, var;
  std::vector<std::string> extra;
  bool no_db = false;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&](std::string &x) { if(i + 1 >= argc) { std::fprintf(stderr, "usage: %s needs a value\n", a.c_str()); exit(64); } x = argv[++i]; };
    if(a == "--data") val(data);
    else if(a == "--day") val(day);
    else if(a == "--bars") { std::string d; val(d); extra.push_back(d); }
    else if(a == "--var") val(var);
    else if(a == "--no-db") no_db = true;
    else { std::fprintf(stderr, "usage: osa_forecast_score [--data DIR] [--day YYYY-MM-DD] [--bars DIR ...] [--no-db]\n"); return 64; }
  }
  if(data.empty()) data = env_or("OSA_DATA", env_or("HOME") + "/osa_data");
  if(day.empty()) day = today_iso();
  std::string root = data + "/proc/osa_forecast", ddir = root + "/" + day;
  std::vector<J> forecasts = read_jsonl(ddir + "/forecasts.jsonl");
  std::string spath = ddir + "/scores.jsonl";
  std::set<std::string> done;
  for(auto &s : read_jsonl(spath)) if(s.contains("id")) done.insert(reg::py_str(s["id"]));
  std::vector<J> fresh;
  if(!forecasts.empty()) {
    std::vector<std::string> dirs = {root + "/inputs"};
    for(auto &e : extra) dirs.push_back(e);
    cone::BarMap bars = day_bars(dirs, day);
    static const std::vector<cone::Bar> none;
    for(auto &f : forecasts) {
      auto it = bars.find(reg::py_str(f["ticker"]));
      for(auto &s : score_forecast(f, it == bars.end() ? none : it->second)) {
        std::string id = reg::py_str(s["id"]);
        if(done.count(id)) continue;
        done.insert(id);
        fresh.push_back(s);
      }
    }
  }
  if(!fresh.empty()) {
    makedirs(ddir);
    std::ofstream fh(spath, std::ios::app | std::ios::binary);
    for(auto &s : fresh) fh << dumps_sorted(s) << "\n";
    fh.close();
    std::string cpath = data + "/var/osa_forecast/calibration.json";
    J cal = load_json(cpath);
    if(!cal.is_object()) cal = J::object();
    update_calibration(cal, fresh);
    std::string text;
    reg::dump_value(text, cal, 0, true);
    write_atomic(cpath, text + "\n");
  }
  J report = report_scores(data, day);
  if(!no_db) ingest_db(data, var);
  std::fprintf(stderr, "%s: %zu new score lines, %zu forecasts\n", day.c_str(), fresh.size(), forecasts.size());
  for(const char *s : SESSIONS) {
    const J &t = report["sessions"][s]["today"];
    if(t.contains("n") && t["n"].get<long long>() > 0) {
      char pad[16];
      snprintf(pad, sizeof pad, "%-8s", s);
      std::string sc = t["score"].is_null() ? "None" : reg::py_str(t["score"]);
      std::printf("%s today n=%lld score %s 25-75%% %.0f%% 10-90%% %.0f%%\n", pad, t["n"].get<long long>(), sc.c_str(),
                  num(t["cover50"]) * 100, num(t["cover80"]) * 100);
    }
  }
  return 0;
}

// an error (a failed write) ends the run with exit 1 and one line, never an abort (review 11/20)
int main(int argc, char **argv) {
  try { return real_main(argc, argv); }
  catch(const std::exception &e) { std::fprintf(stderr, "osa_forecast_score: %s\n", e.what()); return 1; }
}
