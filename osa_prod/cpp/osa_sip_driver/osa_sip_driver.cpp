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
// osa_sip_driver: one SIP run in C++, from the screens to the published
// lists (the production twin of the Python run's glue: cli.main +
// cli.production_cpp + pipeline.run with every C++ switch on, which stays
// the development version and the reference).
//
//   osa_sip_driver [the analyzer's options] [TICKER ...]
//   osa_sip_driver --print-settings [options]    the settings record a run
//        would use now (the run script's options + the records), printed
//   osa_sip_driver --shadow-of RUN [options]     a production candidate's
//        shadow run (data_mode shadow): production's run folder RUN
//        (var/osa_sip_run_cpp/driver/<stamp>) re-scored with this core's
//        options and model params, published under this core's root; no data
//        calls (production's screens, bars and records of that run)
//   osa_sip_driver --finviz-picks-run [--feed on|off] [--check on|off] [options]
//        the Finviz hot picks feed and check by hand against the newest
//        driver run folder (finviz_picks run; the token from the environment)
//   osa_sip_driver --finviz-picks-replay [--day YYYYMMDD] [--from HHMM] [--to HHMM] [--work DIR] [--no-lists] [--json]
//        the feed on the day's recorded driver run folders, offline (finviz_picks replay; writes only under --work)
//   osa_sip_driver --offline DIR [options]       a run on recorded inputs
//        (no network: DIR = a recorded inputs folder, offline.json and the
//        screens / entries / bar files, kept from an earlier export), the
//        outputs under --data-dir (a scratch folder): the parity gate
//
// The run (each step logged to logs/osa_sip_run_<stamp>.log):
//   1. lock screeners/sip/.osa_sip.lock (busy: exit 3), progress file
//   2. settings: the generated defaults + the options; the records
//      (driver_records.h): model params, day trade ETFs, premium list,
//      employees, crowdfunding, market regime (osa_market_regime for-run);
//      the ETFs and premium names join the run's tickers
//   3. screens: osa_fetch screens (universe + gainers, one call; after hours
//      two), the Alpaca scan's side files (cockpit gainers / losers, the
//      shared 1 minute bar cache); the universe from --source: auto (Finviz,
//      then Nasdaq, then Yahoo), finviz, nasdaq, yahoo, seed or none (the
//      free screens need no Finviz Elite token: osa_fetch free_screens.h)
//   4. news hot list, hot picks, select (sip_run_select.h)
//   5. daily bars: osa_fetch bars (the run's history, 1d)
//   6. the direct news fetch of the symbols the news manager does not cover
//      (driver_news.h)
//   7. the inputs gather (sip_inputs.h, in process) -> osa_sip_run --stage
//      pool -> intraday bars (osa_fetch bars, the Finviz quote store for a
//      request that came back empty) -> osa_sip_run --stage html --data:
//      the publish (+ the forecast cone osa_sip_run starts)
//   8. the early upload of the lists, production.jsonl, the Finviz hot
//      picks feed (default off) and the Finviz check (driver_finviz_check.h)
// Exit: 0 ok, 1 failed (nothing published), 2 published with failed
// tickers, 3 another run holds the lock, 64 usage, 130 stopped.
// ----------------------------------------------------------- //
#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <atomic>
#include <cstdarg>
#include <cstdio>
#include <filesystem>
#include <iostream>

#include "sip_inputs.h"
#include "sip_run_csv.h"
#include "driver_records.h"
#include "driver_news.h"
#include "bar_cache.h"
#include "flatten_price.h"
#include "fillcheck.h"
#include "manual_view.h"
#include "toxicity.h"
#include "yahoo_child.h"
#include "sip_public.h"
#include "driver_finviz_check.h"
#include "../osa_macro/macro.h"

std::string sipinputs::py_float_repr(double x) { return siprun::py_repr(x); }

namespace {

using sipdriver::ojson;
namespace fs = std::filesystem;

const int EXIT_OK = 0, EXIT_FAILED = 1, EXIT_PARTIAL = 2, EXIT_BUSY = 3, EXIT_NO_SCORE = 5, EXIT_USAGE = 64, EXIT_CANCELLED = 130;

std::atomic<bool> g_stop{false};
void on_signal(int) { g_stop = true; }

struct Cancelled : std::runtime_error { using std::runtime_error::runtime_error; };
void check_stop(const std::string &where) { if(g_stop) throw Cancelled(where); }

std::string env_or(const char *k, const std::string &d = "") { const char *v = getenv(k); return v && *v ? std::string(v) : d; }
std::string lower(std::string s) { for(auto &c : s) c = (char)std::tolower((unsigned char)c); return s; }
bool env_off(const char *k) { std::string v = lower(sipdriver::pstrip(env_or(k))); return v == "off" || v == "0" || v == "no" || v == "false"; }
std::string read_word(const std::string &path) {
  bool ok;
  std::string t = sipdriver::slurp_file(path, ok);
  return ok ? lower(sipdriver::pstrip(t)) : "";
}

// ---- the run log (logsetup: '%(asctime)s %(levelname)-7s [%(name)s] %(message)s') ----
struct Log {
  FILE *run = nullptr, *all = nullptr;
  bool console = true;
  void open(const std::string &dir, const std::string &stamp) {
    std::error_code ec;
    fs::create_directories(dir, ec);
    run = fopen((dir + "/osa_sip_run_" + stamp + ".log").c_str(), "a");
    all = fopen((dir + "/osa_sip.log").c_str(), "a");
  }
  void write(const char *level, const std::string &name, const std::string &msg) {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char ts[32];
    strftime(ts, sizeof(ts), "%Y-%m-%d %H:%M:%S", &l);
    char lv[16];
    snprintf(lv, sizeof(lv), "%-7s", level);
    std::string line = std::string(ts) + " " + lv + " [" + name + "] " + msg + "\n";
    for(FILE *f : {run, all}) if(f) { fputs(line.c_str(), f); fflush(f); }
    if(console) { fputs(line.c_str(), stderr); fflush(stderr); }
  }
  void info(const std::string &m, const std::string &n = "osa_sip.driver") { write("INFO", n, m); }
  void warn(const std::string &m, const std::string &n = "osa_sip.driver") { write("WARNING", n, m); }
  void error(const std::string &m, const std::string &n = "osa_sip.driver") { write("ERROR", n, m); }
} LOG;

std::string fmt(const char *f, ...) {
  char b[4096];
  va_list ap;
  va_start(ap, f);
  vsnprintf(b, sizeof(b), f, ap);
  va_end(ap);
  return b;
}

// ---- a child process: argv, extra environment, stdout / stderr into files, a time limit ----
struct Proc { int rc = -1; bool timed_out = false; std::string out, err; double sec = 0; };

Proc run_proc(const std::vector<std::string> &argv, double timeout, const std::map<std::string, std::string> &env_add = {},
              const std::string &stdin_file = "") {
  Proc p;
  auto t0 = std::chrono::steady_clock::now();
  char out_t[] = "/tmp/osa_sip_driver_outXXXXXX", err_t[] = "/tmp/osa_sip_driver_errXXXXXX";
  int fo = mkstemp(out_t), fe = mkstemp(err_t);
  if(fo < 0 || fe < 0) { p.err = "mkstemp failed"; return p; }
  pid_t pid = fork();
  if(pid == 0) {
    dup2(fo, 1); dup2(fe, 2);
    if(!stdin_file.empty()) { int fi = ::open(stdin_file.c_str(), O_RDONLY); if(fi >= 0) dup2(fi, 0); }
    else { int fi = ::open("/dev/null", O_RDONLY); if(fi >= 0) dup2(fi, 0); }
    for(auto &kv : env_add) setenv(kv.first.c_str(), kv.second.c_str(), 1);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execv(a[0], a.data());
    _exit(127);
  }
  int st = 0;
  while(true) {
    pid_t r = waitpid(pid, &st, WNOHANG);
    if(r == pid) break;
    double el = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    if(r < 0 || el > timeout || g_stop) {
      kill(pid, SIGTERM);
      for(int i = 0; i < 20 && waitpid(pid, &st, WNOHANG) == 0; i++) usleep(100000);
      if(waitpid(pid, &st, WNOHANG) == 0) { kill(pid, SIGKILL); waitpid(pid, &st, 0); }
      p.timed_out = el > timeout;
      break;
    }
    usleep(20000);
  }
  p.rc = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
  bool ok;
  p.out = sipdriver::slurp_file(out_t, ok);
  p.err = sipdriver::slurp_file(err_t, ok);
  close(fo); close(fe);
  unlink(out_t); unlink(err_t);
  p.sec = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  return p;
}

std::string tail(const std::string &s, size_t n = 300) {
  std::string t = sipdriver::pstrip(s);
  return t.size() > n ? t.substr(t.size() - n) : t;
}

bool spit(const std::string &path, const std::string &text) {
  std::error_code ec;
  fs::create_directories(fs::path(path).parent_path(), ec);
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  {
    std::ofstream f(tmp, std::ios::binary);
    if(!f) return false;
    f << text;
    if(!f) return false;
  }
  return rename(tmp.c_str(), path.c_str()) == 0;
}

// alpaca_gainers._write_json / write_snapshot: a dot temp + rename
bool spit_dot(const std::string &path, const std::string &text) {
  std::error_code ec;
  fs::path p(path);
  fs::create_directories(p.parent_path(), ec);
  std::string tmp = (p.parent_path() / ("." + p.filename().string() + "." + std::to_string(getpid()) + ".tmp")).string();
  {
    std::ofstream f(tmp, std::ios::binary);
    if(!f) return false;
    f << text;
    if(!f) return false;
  }
  return rename(tmp.c_str(), path.c_str()) == 0;
}

// ---- progress (osa_sip/progress.py) ----
void progress(const std::string &stage) {
  std::string path = env_or("OSA_SIP_PROGRESS_FILE");
  if(path.empty()) return;
  ojson s = ojson::object();
  s["stage"] = stage; s["pid"] = (long long)getpid(); s["time"] = (double)std::chrono::duration<double>(
      std::chrono::system_clock::now().time_since_epoch()).count();
  std::string tmp = path + "." + std::to_string(getpid()) + ".tmp";
  std::ofstream f(tmp);
  if(!f) return;
  f << sipinputs::py_dumps(s);
  f.close();
  rename(tmp.c_str(), path.c_str());
}

// ---- the paths (config.Paths, var_paths.pick) ----
std::string pick(const std::string &nw, const std::string &old) {
  if(sipdriver::file_exists(nw)) return nw;
  if(sipdriver::file_exists(old)) return old;
  return nw;
}
struct Paths {
  std::string root;
  std::string sip() const { return root + "/screeners/sip"; }
  std::string reports() const { return sip() + "/reports"; }
  std::string logs() const { return root + "/logs"; }
  std::string var() const { return root + "/var"; }
  std::string all_stocks() const { return root + "/all_stocks"; }
  std::string market_data() const { return pick(root + "/var/stock_market_data", root + "/proc/stock_market_data"); }
  std::string sip_cache() const { return pick(root + "/var/osa_sip/cache", root + "/proc/osa_sip/cache"); }
  std::string gainers_archive() const { return pick(root + "/var/osa_sip/finviz_gainers", root + "/proc/osa_sip/finviz_gainers"); }
  std::string runcpp() const { return root + "/var/osa_sip_run_cpp"; }
};

// ---- bars: osa_fetch lines -> the run inputs folder's lines (run_inputs.bar_lines of the frame cpp_fetch builds) ----
struct Bars {
  bool verbatim = false;                              // offline: the recorded lines as they are
  ojson rec_sources = ojson::object(), rec_naive = ojson::object();   // offline: the recorded ones
  std::string lines;                                  // bars.jsonl
  ojson sources = ojson::object(), naive = ojson::object(), errors = ojson::object();
  std::set<std::string> answered;                     // symbols with bars for the request just read
};

std::string bar_line(const ojson &x, const std::string &period, const std::string &interval) {
  bool minute = interval.empty() || interval.back() != 'd';
  ojson l = ojson::object();
  l["k"] = minute ? "m" : "d";
  l["s"] = x["s"];
  if(minute) l["ts"] = x["ts"];
  else l["d"] = x["d"];
  auto f = [&](const char *k) -> ojson {
    if(!x.contains(k) || x[k].is_null()) return nullptr;
    double v = x[k].get<double>();
    return std::isnan(v) ? ojson(nullptr) : ojson(v);
  };
  l["o"] = f("o"); l["h"] = f("h"); l["l"] = f("l"); l["c"] = f("c");
  l["v"] = x.contains("v") && !x["v"].is_null() ? ojson((double)(long long)x["v"].get<double>()) : ojson(nullptr);   // int(x['v'])
  l["f"] = 1; l["p"] = period; l["i"] = interval;
  return sipinputs::py_dumps(l);
}

// osa_fetch bars output: {symbol: [lines]} + its summary line; false when the run failed (`why`)
bool read_fetch_lines(const std::string &text, std::map<std::string, std::vector<ojson>> &per, ojson &summary, std::string &why) {
  std::stringstream ss(text);
  std::string line;
  std::vector<ojson> lines;
  while(std::getline(ss, line)) {
    if(sipdriver::pstrip(line).empty()) continue;
    try { lines.push_back(ojson::parse(line)); } catch(...) { why = "an unreadable line"; return false; }
  }
  if(lines.empty() || !lines.back().is_object() || !lines.back().contains("missing")) { why = "osa_fetch bars: no summary line"; return false; }
  summary = lines.back();
  lines.pop_back();
  for(auto &x : lines) per[x.value("s", "")].push_back(x);
  return true;
}

void add_bars(Bars &b, const std::vector<std::string> &symbols, const std::map<std::string, std::vector<ojson>> &per,
              const std::string &period, const std::string &interval, bool prepost) {
  b.answered.clear();
  for(auto &s : symbols) {
    auto it = per.find(s);
    std::string key = s + "|" + period + "|" + interval;
    if(it == per.end() || it->second.empty()) continue;
    for(auto &x : it->second) { b.lines += b.verbatim ? sipinputs::py_dumps(x) : bar_line(x, period, interval); b.lines += '\n'; }
    b.sources[key] = b.verbatim && b.rec_sources.contains(key) ? b.rec_sources[key] : ojson("alpaca_sip");
    if(!interval.empty() && interval.back() == 'd')                              // Alpaca daily frames are naive
      b.naive[key] = b.verbatim && b.rec_naive.contains(key) ? b.rec_naive[key] : ojson(true);
    b.answered.insert(s);
  }
  (void)prepost;
}

// ---- the run ----
struct Run {
  Paths paths;
  std::string repo, bin;
  sipdriver::Options opt;
  sipdriver::RunNow now;
  std::string phase, stamp, offline, screens_from;   // screens_from: a test run's recorded screens
  std::string shadow_of;                              // a candidate's shadow run: production's driver run folder
  ojson st;                                           // the settings record
  std::vector<std::string> tickers;
  bool print_settings = false;
  std::string fv_run;                                 // --finviz-picks-run: '' off, else the feed / check modes
  ojson rec = ojson::object();                        // production.jsonl
  std::vector<std::string> failed_tickers;

  std::string main_data() const { return env_or("OSA_CORE_MAIN_DATA", paths.root); }

  void records() {
    std::string data = main_data();
    // model params
    sipdriver::ModelParams mp = sipdriver::read_model_params(sipdriver::params_file(env_or("OSAvar", paths.var())));
    st["model_params"] = mp.error.empty() ? mp.params : ojson(nullptr);
    if(!(mp.version.is_number() && mp.version.get<double>() == 0) || !mp.error.empty())
      LOG.info("model params: version " + (mp.version.is_string() ? mp.version.get<std::string>() : mp.version.dump()) + " from " + mp.file +
               (mp.error.empty() ? "" : " (refused: " + mp.error + "; the defaults)"), "osa_sip.pipeline");
    if(!mp.unknown.empty()) {
      std::string u;
      for(auto &k : mp.unknown) u += (u.empty() ? "" : ", ") + k;
      LOG.warn("model params " + mp.file + ": unknown keys " + u + " ignored", "osa_sip.model_params");
    }
    // the ETF rule, employees, crowdfunding
    st["etf_effective"] = sipdriver::effective_record(data + "/var/osa_sip_run_cpp/etf_effective.json", now);
    st["etf_overrides"] = sipdriver::load_overrides(etf_overrides_file());
    int n = 0;
    ojson emp = sipdriver::employees_record(data, now, n);
    st["employees_effective"] = n ? emp : ojson(nullptr);
    LOG.info(fmt("employees: %d symbols with a count (%.2f s, files only)", n, emp["seconds"].get<double>()), "osa_sip.employees");
    ojson cf = sipdriver::crowdfunding_record(data, now, n);
    st["crowdfunding_effective"] = n ? cf : ojson(nullptr);
    LOG.info(fmt("crowdfunding: %d symbols in the cache (%.2f s, file only)", n, cf["seconds"].get<double>()), "osa_sip.crowdfunding");
    ojson sip = sipdriver::sip_of(st);
    std::vector<std::string> etfs = sipdriver::fresh_list(st["etf_effective"], sip["etf_max_age_hours"].get<double>(),
                                                          sip["etf_allowlist"], sip["etf_denylist"]);
    LOG.info("day trade ETFs: " + join(etfs) + " (list " + gen_or(st["etf_effective"], "-") + age_note(st["etf_effective"]) + ")",
             "osa_sip.pipeline");
    if(!sip.contains("etf_add_to_run") || sip["etf_add_to_run"].get<bool>()) add_tickers(etfs);
    // the premium list
    st["premium_effective"] = sipdriver::effective_record(data + "/var/osa_sip_run_cpp/premium_effective.json", now);
    std::vector<std::string> listed = premium_listed(sip);
    LOG.info("premium names: " + join(listed) + " (list " + gen_or(st["premium_effective"], "seeds") + age_note(st["premium_effective"]) + ")",
             "osa_sip.pipeline");
    double spots = sip.value("premium_spots", 3.0), reserved = sip.value("premium_spots_reserved", 0.0);
    if(sip.value("premium_add_to_run", true) && (spots > 0 || reserved > 0))
      add_tickers(sipdriver::fresh_list(st["premium_effective"], sip["premium_max_age_hours"].get<double>(), sip["premium_allowlist"],
                                        sip["premium_denylist"]));
    // the market regime (osa_market_regime for-run), written back when a live price moved it
    if(sipdriver::regime_sip_mode(data + "/var") != "off" && shadow_of.empty()) regime(data);    // a shadow: production's record
    LOG.info("market regime: " + describe_regime(st["market_regime"]), "osa_sip.pipeline");
    // the day's macro events (cpp/osa_macro/macro.h; pipeline.macro_record): the list columns Macro_Event /
    // Macro_Surprise and the optional pre-market score factor read it (a shadow: production's record, in its inputs)
    if(shadow_of.empty()) {
      osa_macro::When w;
      w.day = osa_macro::days_from_civil(now.y, now.mo, now.d);
      w.sec = now.h * 3600.0 + now.mi * 60.0 + now.s + now.us / 1e6;
      st["macro_record"] = osa_macro::run_record(w, st.contains("macro_list_events") ? st["macro_list_events"] : ojson("true"),
                                                 st.contains("macro_pre_score_factor") ? st["macro_pre_score_factor"] : ojson(1.0));
      const ojson &mr = st["macro_record"];
      if(osa_macro::truthy(mr["tag"]) || osa_macro::truthy(mr["error"]))
        LOG.info("macro events: " + (osa_macro::truthy(mr["tag"]) ? mr["tag"].get<std::string>() : std::string("none")) +
                 (osa_macro::truthy(mr["error"]) ? " (" + mr["error"].get<std::string>() + ")" : std::string("")), "osa_sip.pipeline");
    }
  }

  std::string etf_overrides_file() const {
    std::string e = env_or("OSA_SIP_ETF_OVERRIDES");
    if(!e.empty()) return e;
    return repo + "/data/sip/etf_leverage_overrides.json";               // osa_prod's own (no Python tree)
  }

  static std::string join(const std::vector<std::string> &v) {
    std::string s;
    for(auto &x : v) s += (s.empty() ? "" : ", ") + x;
    return s.empty() ? "none" : s;
  }
  static std::string gen_or(const ojson &r, const std::string &d) {
    return r.contains("generated") && r["generated"].is_string() && !r["generated"].get<std::string>().empty() ? r["generated"].get<std::string>() : d;
  }
  static std::string age_note(const ojson &r) {
    if(r.contains("error") && r["error"].is_string() && !r["error"].get<std::string>().empty()) return ", " + r["error"].get<std::string>();
    if(r.contains("age_hours") && r["age_hours"].is_number()) return fmt(", %.1f h old", r["age_hours"].get<double>());
    return "";
  }
  void add_tickers(const std::vector<std::string> &add) {
    for(auto &t : add) if(std::find(tickers.begin(), tickers.end(), t) == tickers.end()) tickers.push_back(t);
  }
  // premium_policy.listed: the fresh list or the seeds, + the allowlist - the denylist
  std::vector<std::string> premium_listed(const ojson &sip) {
    const ojson &r = st["premium_effective"];
    std::vector<std::string> src, out;
    if(sipdriver::effective_fresh(r, sip["premium_max_age_hours"].get<double>())) for(auto &t : r["selected"]) src.push_back(t.get<std::string>());
    else for(auto &t : sip["premium_seed"]) src.push_back(t.get<std::string>());
    for(auto &t : sip["premium_allowlist"]) src.push_back(t.get<std::string>());
    for(auto &t : src) if(std::find(out.begin(), out.end(), t) == out.end() && !sipdriver::has(sip["premium_denylist"], t)) out.push_back(t);
    return out;
  }

  void regime(const std::string &data) {
    std::string b = bin + "/osa_market_regime";
    char off[8];
    struct tm l;
    time_t t = (time_t)std::floor(now.epoch);
    localtime_r(&t, &l);
    strftime(off, sizeof(off), "%z", &l);
    std::string o = off;
    std::string iso = now.iso_seconds() + o.substr(0, 3) + ":" + o.substr(3);
    Proc p = run_proc({b, "for-run", "--data", data, "--now", iso}, 20);
    if(p.rc != 0) { LOG.warn("market regime not read: osa_market_regime exit " + std::to_string(p.rc) + ": " + tail(p.err)); return; }
    ojson r;
    try { r = ojson::parse(p.out); } catch(...) { LOG.warn("market regime not read: unreadable output"); return; }
    if(r.is_null()) return;
    st["market_regime"] = r;
    // market_regime.write when a live price moved it (json.dumps(indent=1, sort_keys=True)): osa_market_regime prints
    // the record sorted by key, its last_source 'live ...' when the 1 minute cache had a fresh price
    if(r.contains("last_source") && r["last_source"].is_string() && r["last_source"].get<std::string>().rfind("live ", 0) == 0 && offline.empty() &&
       !print_settings) {
      bool ok;
      std::string cur = sipdriver::slurp_file(data + "/var/market_regime/regime.json", ok);
      std::string text = sipinputs::py_dumps(r, 1) + "\n";
      if(!ok || cur != text) {
        std::string path = data + "/var/market_regime/regime.json", tmp = data + "/var/market_regime/regime.json.tmp";
        std::ofstream f(tmp);
        if(f) { f << text; f.close(); if(rename(tmp.c_str(), path.c_str()) != 0) LOG.warn("market regime not written"); }
      }
    }
  }

  static std::string describe_regime(const ojson &r) {
    if(!r.is_object()) return "none (no regime file)";
    std::string s = r.value("state", "?");
    double dd = r.contains("drawdown_pct") && r["drawdown_pct"].is_number() ? r["drawdown_pct"].get<double>() : 0;
    std::string hc = r.contains("high_close") ? (r["high_close"].is_number() ? siprun::py_repr(r["high_close"].get<double>()) : r["high_close"].dump()) : "?";
    std::string out = s + fmt(": S&P 500 %.1f%% under its high (", dd) + hc + " on " + r.value("high_date", "?") + "), since " + r.value("since", "?");
    if(r.value("override", "auto") != "auto") out += " (override)";
    return out;
  }

  // ---- 3. screens ----
  struct Screens { std::string dir, universe, gainers; ojson scan; bool ok = false; std::string error; };

  Screens screens_call(const std::string &flag, const std::string &work) {
    Screens s;
    s.dir = work;
    std::error_code ec;
    fs::create_directories(work, ec);
    ojson settings = st;                                // dataclasses.asdict(settings) minus the token
    if(!spit(work + "/settings.json", sipinputs::py_dumps(settings))) { s.error = "cannot write the screens settings"; return s; }
    std::vector<std::string> cmd = {bin + "/osa_fetch", "screens", "--phase", phase, "--settings", work + "/settings.json",
                                    "--market-dir", paths.market_data(), "--asset-cache", paths.sip_cache() + "/alpaca_assets.json",
                                    "--out", work + "/out", "--now", std::to_string((long long)now.epoch)};
    if(!flag.empty()) cmd.push_back(flag);
    if(flag != "--universe-only") { cmd.push_back("--gainers-archive"); cmd.push_back(paths.gainers_archive()); }
    cmd.push_back("--watchlists"); cmd.push_back(paths.sip() + "/watchlists");        // --source seed's default list
    std::map<std::string, std::string> env;
    if(!opt.finviz_auth.empty()) env["FINVIZ_AUTH_TOKEN"] = opt.finviz_auth;
    Proc p = run_proc(cmd, 600, env);
    if(p.rc != 0) { s.error = "osa_fetch screens exit " + std::to_string(p.rc) + (p.timed_out ? " (time limit)" : "") + ": " + tail(p.err, 200); return s; }
    ojson info;
    if(osafetch::read_ojson(work + "/out/screens.json", info) && info.contains("log") && info["log"].is_array())
      for(auto &l : info["log"]) LOG.info("C++ screens: " + (l.is_string() ? l.get<std::string>() : l.dump()), "osa_sip.cpp_fetch");
    s.universe = work + "/out/universe.csv";
    s.gainers = work + "/out/gainers.csv";
    ojson scan;
    if(osafetch::read_ojson(work + "/out/alpaca_scan.json", scan)) s.scan = scan;
    s.ok = true;
    return s;
  }

  static size_t csv_rows(const std::string &path) {
    siprun::Table t;
    std::string err;
    if(!siprun::read_csv(path, t, err)) return 0;
    return t.size();
  }

  // cpp_fetch.write_scan_side_files
  void scan_side_files(const ojson &scan) {
    if(!scan.is_object()) return;
    bool scan_err = scan.contains("error") && !scan["error"].is_null() &&
                    !(scan["error"].is_string() && sipdriver::pstrip(scan["error"].get<std::string>()).empty()) &&
                    !(scan["error"].is_boolean() && !scan["error"].get<bool>());
    if(scan_err) {
      LOG.warn("C++ gainers: the Alpaca scan failed (" + (scan["error"].is_string() ? scan["error"].get<std::string>() : scan["error"].dump()) +
               "): the Finviz gainers only", "osa_sip.cpp_fetch");
      return;
    }
    bool seen = scan.contains("seen") && osafetch::truthy(scan["seen"]), losers = scan.contains("losers") && osafetch::truthy(scan["losers"]);
    if(!seen && !losers) return;
    std::string today = now.day();
    if(!st.contains("bar_cache") || osafetch::truthy(st["bar_cache"])) {
      try {
        if(scan.contains("bars") && scan["bars"].is_object())
          for(auto it = scan["bars"].begin(); it != scan["bars"].end(); ++it) bar_cache_put(today, it.key(), it.value());
        bar_cache_prune(today);
      } catch(const std::exception &e) { LOG.warn(std::string("C++ gainers: bar cache not updated (") + e.what() + ")", "osa_sip.cpp_fetch"); }
    }
    static const char *SEEN_KEYS[] = {"Ticker", "Company", "Price", "Change", "Dollar_Volume", "Spread_Pct", "Exchange", "Passed"};
    static const char *LOSER_KEYS[] = {"Rank", "Ticker", "Company", "Price", "Change", "Reference_Close", "Volume", "Dollar_Volume",
                                       "Spread_Pct", "Exchange", "Passed"};
    auto ordered = [](const ojson &row, const char *const *keys, size_t n) {
      ojson o = ojson::object();
      std::set<std::string> ks;
      for(size_t i = 0; i < n; i++) { ks.insert(keys[i]); if(row.contains(keys[i])) o[keys[i]] = row[keys[i]]; }
      for(auto it = row.begin(); it != row.end(); ++it) if(!ks.count(it.key())) o[it.key()] = it.value();
      return o;
    };
    long long scanned = scan.contains("scanned") && scan["scanned"].is_number() ? (long long)scan["scanned"].get<double>() : 0;
    std::map<std::string, std::string> SESSION = {{"pre", "pre"}, {"regular", "regular"}, {"post", "post"}, {"closed", "overnight"}};
    std::string session = SESSION.count(phase) ? SESSION[phase] : (phase.empty() ? "overnight" : phase);
    auto utc_now = []() {
      time_t t = time(nullptr);
      struct tm g;
      gmtime_r(&t, &g);
      char b[40];
      strftime(b, sizeof(b), "%Y-%m-%dT%H:%M:%S+00:00", &g);
      return std::string(b);
    };
    std::string local = now.generated().substr(0, 19);
    ojson mdv = st["alpaca_gainers_min_dollar_volume"];
    // alpaca_gainers.write_snapshot
    try {
      ojson rows = ojson::array();
      if(seen) for(auto &r : scan["seen"]) rows.push_back(ordered(r, SEEN_KEYS, 8));
      ojson doc = ojson::object();
      doc["at"] = utc_now(); doc["local"] = local; doc["phase"] = phase; doc["scanned"] = scanned; doc["min_dollar_volume"] = mdv;
      doc["rows"] = rows;
      spit_dot(paths.sip() + "/gainers/alpaca_gainers.json", sipinputs::py_dumps(doc));
      ojson day = doc;
      day["session"] = session; day["side"] = "gainers";
      spit_dot(paths.sip() + "/gainers/history/" + now.day() + "/alpaca_gainers_" + session + ".json", sipinputs::py_dumps(day));
    } catch(const std::exception &e) { LOG.warn(std::string("Alpaca gainers: snapshot not written (") + e.what() + ")", "osa_sip.alpaca_gainers"); }
    // alpaca_gainers.write_losers (each row with its toxicity score)
    if(losers) {
      try {
        long long today_days = (long long)std::floor((now.epoch + (double)osafetch::et_offset((int64_t)now.epoch)) / 86400.0);
        ojson rows = ojson::array();
        for(auto &r0 : scan["losers"]) {
          ojson r = ordered(r0, LOSER_KEYS, 11);
          r["Toxicity"] = otr::toxicity::score(r, "", today_days).first;
          r["Session"] = session;
          rows.push_back(r);
        }
        ojson doc = ojson::object();
        doc["at"] = utc_now(); doc["local"] = local; doc["phase"] = phase; doc["session"] = session; doc["side"] = "losers";
        doc["scanned"] = scanned; doc["min_dollar_volume"] = mdv; doc["rows"] = rows;
        spit_dot(paths.sip() + "/losers/alpaca_losers_" + session + ".json", sipinputs::py_dumps(doc));
        spit_dot(paths.sip() + "/losers/history/" + now.day() + "/alpaca_losers_" + session + ".json", sipinputs::py_dumps(doc));
      } catch(const std::exception &e) { LOG.warn(std::string("Alpaca losers: snapshot not written (") + e.what() + ")", "osa_sip.alpaca_gainers"); }
    }
  }

  // bar_cache.put: the day's file merged by timestamp (a newer copy of a minute wins), sorted
  void bar_cache_put(const std::string &day, const std::string &symbol, const ojson &bars) {
    if(!bars.is_array() || bars.empty()) return;
    // the symbol (a key of the vendor's answer) becomes a file name: no '/', no leading '.' (security review S3)
    bool safe = !symbol.empty() && symbol.size() <= 20 && symbol[0] != '.';
    for(unsigned char ch : symbol) if(!(std::isalnum(ch) || ch == '.' || ch == '-' || ch == '^' || ch == '=' || ch == '_')) safe = false;
    if(!safe) { LOG.warn("bar cache: not a ticker, not cached: " + std::to_string(symbol.size()) + " byte symbol", "osa_sip.bar_cache"); return; }
    std::string dir = paths.sip_cache() + "/bars1m/" + day, path = dir + "/" + symbol + ".json";
    std::map<std::string, ojson> merged;
    ojson cur;
    if(osafetch::read_ojson(path, cur) && cur.is_array())
      for(auto &r : cur) if(r.is_object() && r.contains("t") && osafetch::truthy(r["t"])) merged[r["t"].is_string() ? r["t"].get<std::string>() : r["t"].dump()] = r;
    for(auto &b : bars) {
      if(!b.is_object() || !b.contains("t") || !osafetch::truthy(b["t"])) continue;
      ojson o = ojson::object();
      for(const char *k : {"t", "o", "h", "l", "c", "v", "vw"}) o[k] = b.contains(k) ? b[k] : ojson(nullptr);
      merged[b["t"].is_string() ? b["t"].get<std::string>() : b["t"].dump()] = o;
    }
    ojson rows = ojson::array();
    for(auto &kv : merged) rows.push_back(kv.second);
    spit_dot(path, sipinputs::py_dumps(rows));
  }
  void bar_cache_prune(const std::string &today) {
    std::string root = paths.sip_cache() + "/bars1m";
    std::vector<std::string> days;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) if(e.is_directory()) days.push_back(e.path().filename().string());
    std::sort(days.begin(), days.end());
    // 12/07/2026 (SIP review): 30 days, not 3, so gate and exit replays have enough sessions (about 11 MB a day);
    // OSA_BARS1M_KEEP_DAYS overrides (at least 3: the trader's frame reads span 3 days)
    size_t KEEP = 30;
    if(const char *e = getenv("OSA_BARS1M_KEEP_DAYS")) { long v = atol(e); if(v >= 3) KEEP = (size_t)v; }
    (void)today;
    if(days.size() > KEEP) for(size_t i = 0; i + KEEP < days.size(); i++) fs::remove_all(root + "/" + days[i], ec);
  }

  // ---- 4. hot list + picks ----
  ojson read_hot() {
    ojson hot = ojson::array();
    std::string mode = lower(sipdriver::pstrip(env_or("OSA_SIP_NEWS", "stack")));
    if(mode != "stack" && mode != "yahoo" && mode != "off") mode = "stack";
    if(mode != "stack" || !(st.contains("news_hot") && osafetch::truthy(st["news_hot"]))) return hot;
    double max_age = st.contains("news_hot_max_age_min") && st["news_hot_max_age_min"].is_number() ? st["news_hot_max_age_min"].get<double>() : 240;
    try { for(auto &e : osafetch::read_hot(main_data(), max_age, now.epoch)) hot.push_back(e); }
    catch(const std::exception &e) { LOG.warn(std::string("news hot list not read: ") + e.what(), "osa_sip.pipeline"); }
    return hot;
  }

  // picks.for_run: active.json's picks still active at the run's time (manual first, priority, oldest, ticker)
  ojson read_picks() {
    ojson out = ojson::array();
    std::string v = lower(sipdriver::pstrip(env_or("OSA_SIP_PICKS")));
    if(v == "off" || v == "0" || v == "no") return out;
    std::string dir = paths.root + "/picks";
    struct stat rq, ac;
    if(stat((dir + "/requests.jsonl").c_str(), &rq) != 0) return out;
    if(stat((dir + "/active.json").c_str(), &ac) != 0) { LOG.warn("hot picks: no active.json beside requests.jsonl: none this run", "osa_sip.picks"); return out; }
    if((double)rq.st_mtim.tv_sec + rq.st_mtim.tv_nsec / 1e9 > (double)ac.st_mtim.tv_sec + ac.st_mtim.tv_nsec / 1e9 + 1e-6)
      LOG.warn("hot picks: requests.jsonl is newer than active.json (a writer stopped before its fold): active.json as it is", "osa_sip.picks");
    ojson doc;
    if(!osafetch::read_ojson(dir + "/active.json", doc) || !doc.is_object() || !doc.contains("picks") || !doc["picks"].is_array()) return out;
    std::string now_iso = now.iso();
    std::vector<ojson> act;
    for(auto &p : doc["picks"])
      if(p.is_object()) {
        std::string e = p.contains("expires_at") && p["expires_at"].is_string() ? p["expires_at"].get<std::string>() : "";
        if(e > now_iso) act.push_back(p);
      }
    std::stable_sort(act.begin(), act.end(), siprun::pick_before);
    for(auto &p : act) out.push_back(p);
    return out;
  }

  // ---- 5. bars ----
  bool fetch_bars(const std::vector<std::string> &symbols, const std::string &period, const std::string &interval, bool prepost,
                  std::map<std::string, std::vector<ojson>> &per, std::string &why, const std::string &offline_file = "") {
    if(symbols.empty()) return true;
    ojson summary;
    if(!offline.empty()) {
      bool ok;
      std::string text = sipdriver::slurp_file(offline + "/" + offline_file, ok);
      if(!ok) { why = "no " + offline_file; return false; }
      std::map<std::string, std::vector<ojson>> all;
      std::stringstream ss(text);
      std::string line;
      while(std::getline(ss, line)) {
        if(sipdriver::pstrip(line).empty()) continue;
        ojson x = ojson::parse(line);
        all[x.value("s", "")].push_back(x);
      }
      for(auto &s : symbols) if(all.count(s)) per[s] = all[s];
      return true;
    }
    std::string list;                                   // osa_fetch reads the file word by word
    for(auto &s : symbols) list += s + "\n";
    std::string sf = work + "/symbols_" + interval + ".txt";
    spit(sf, list);
    std::vector<std::string> cmd = {bin + "/osa_fetch", "bars", "--period", period, "--interval", interval, "--symbols-file", sf};
    if(prepost) cmd.push_back("--prepost");
    Proc p = run_proc(cmd, 300);
    if(p.rc != 0) { why = "osa_fetch bars exit " + std::to_string(p.rc) + ": " + tail(p.err, 200); return false; }
    if(!read_fetch_lines(p.out, per, summary, why)) return false;
    std::string serr = summary.contains("error") ? (summary["error"].is_string() ? summary["error"].get<std::string>()
                                                    : summary["error"].is_null() ? "" : summary["error"].dump()) : "";
    if(!sipdriver::pstrip(serr).empty() && serr != "{}" && serr != "[]")
      LOG.warn("C++ bars " + period + " " + interval + ": " + tail(summary["error"].is_string() ? summary["error"].get<std::string>() : summary["error"].dump(), 200),
               "osa_sip.cpp_fetch");
    size_t got = 0;
    for(auto &s : symbols) if(per.count(s) && !per[s].empty()) got++;
    LOG.info(fmt("C++ bars %s %s%s: %zu of %zu symbols in %.1f s", period.c_str(), interval.c_str(), prepost ? " +ext" : "", got, symbols.size(), p.sec),
             "osa_sip.cpp_fetch");
    return true;
  }

  std::string work;

  // ---- a candidate's shadow run (data_mode shadow; the Python version: the analyzer's --snapshot) ----
  // Production's inputs of that run (screens, selection, daily + intraday bars, news, picks, profile) with this
  // core's settings record: its own options (core.json sip_settings / lists via the run script) and model params
  // (its var/osa_core_engine/<core>/params.json), production's records of the run (ETFs, employees, crowdfunding,
  // premium list, market regime). Lists sized past production's pool get no intraday bars for the extra names.
  int shadow_go() {
    std::string data = paths.root;
    stamp = now.stamp();
    LOG.open(paths.logs(), stamp);
    LOG.info("OSA SIP C++ driver, shadow of production's run " + shadow_of + ", log " + paths.logs() + "/osa_sip_run_" + stamp + ".log", "osa_sip");
    ojson pmeta;
    if(!osafetch::read_ojson(shadow_of + "/inputs/meta.json", pmeta) || !pmeta.is_object() || !sipdriver::file_exists(shadow_of + "/out/lists.json")) {
      LOG.error("shadow: " + shadow_of + " is not a complete production run (inputs/meta.json, out/lists.json)");
      return EXIT_FAILED;
    }
    work = paths.runcpp() + "/driver/" + stamp;
    std::error_code ec;
    if(fs::weakly_canonical(work, ec) == fs::weakly_canonical(shadow_of, ec)) { LOG.error("shadow: the run folder is this core's own"); return EXIT_FAILED; }
    fs::remove_all(work, ec);
    fs::create_directories(work, ec);
    phase = siprun::session_phase(now.iso());
    rec["stamp"] = stamp; rec["runner"] = "cpp"; rec["driver"] = "cpp"; rec["shadow_of"] = fs::path(shadow_of).filename().string();
    auto t_run = std::chrono::steady_clock::now();
    auto secs = [&](std::chrono::steady_clock::time_point a) { return sipdriver::py_round(std::chrono::duration<double>(std::chrono::steady_clock::now() - a).count(), 2); };
    records();                      // this core's model params (its own file) and the records of now (replaced below)
    // production's settings record of that run, with what this core's own options change laid over it (an option
    // left at its default keeps production's value), its model params when it has its own params file (else
    // production's), production's records of the run (ETFs, employees, crowdfunding, premium list, market regime)
    ojson base = pmeta.contains("settings") && pmeta["settings"].is_object() ? pmeta["settings"] : ojson::object();
    sipdriver::Options d0 = sipdriver::parse_options({}, repo);
    std::vector<std::string> own;
    for(auto it = opt.settings.begin(); it != opt.settings.end(); ++it)
      if(!d0.settings.contains(it.key()) || d0.settings[it.key()] != it.value()) { base[it.key()] = it.value(); own.push_back(it.key()); }
    bool own_params = sipdriver::file_exists(sipdriver::params_file(env_or("OSAvar", paths.var())));
    if(own_params) base["model_params"] = st["model_params"];
    st = base;
    std::string ol;
    for(auto &k : own) ol += (ol.empty() ? "" : ", ") + k;
    LOG.info("shadow settings: production's run, this core's own: " + (ol.empty() ? std::string("none") : ol) + "; model params: " +
             (own_params ? "this core's" : "production's"), "osa_sip");
    check_stop("before the copy");
    std::string inputs = work + "/inputs";
    fs::copy(shadow_of + "/inputs", inputs, fs::copy_options::recursive, ec);
    if(ec) { LOG.error("shadow: cannot copy " + shadow_of + "/inputs: " + ec.message()); return EXIT_FAILED; }
    pmeta["settings"] = st;
    if(!spit(inputs + "/meta.json", sipinputs::py_dumps(pmeta, 1) + "\n")) { LOG.error("shadow: cannot write " + inputs + "/meta.json"); return EXIT_FAILED; }
    progress("reports");
    auto tpub = std::chrono::steady_clock::now();
    std::vector<std::string> cmd = {bin + "/osa_sip_run", "--inputs", inputs, "--out", work + "/out", "--stage", "html", "--data", data};
    if(st.contains("charts") && st["charts"].is_boolean() && !st["charts"].get<bool>()) cmd.push_back("--no-charts");
    double limit = std::atof(env_or("OSA_SIP_RUN_TIMEOUT", "120").c_str());
    Proc pub = run_proc(cmd, limit > 0 ? limit : 120);
    rec["cpp_sec"] = secs(tpub);
    if(pub.rc != 0) {
      rec["published"] = "none";
      rec["why"] = pub.rc == 4 ? "no stock was scored: nothing published (the trader keeps the last published list): " + tail(pub.err, 300)
                               : "osa_sip_run failed: exit " + std::to_string(pub.rc) + (pub.timed_out ? " (time limit)" : "") + ": " + tail(pub.err, 400);
      if(pub.rc == 4) {          // a run that scored nothing is a finished run (exit 5): no 2-min retries (recheck 11/20)
        LOG.warn("shadow: nothing published - " + rec["why"].get<std::string>(), "osa_sip");
        rec["no_score"] = true;
        record();
        return EXIT_NO_SCORE;       // finished, nothing scored: the manager's slot is done, not an ok run (review round 3)
      }
      LOG.error("shadow: NOTHING PUBLISHED - " + rec["why"].get<std::string>(), "osa_sip");
      record();
      return EXIT_FAILED;
    }
    rec["published"] = "cpp";
    ojson failed;
    if(osafetch::read_ojson(work + "/out/failed.json", failed) && failed.is_object())
      for(auto it = failed.begin(); it != failed.end(); ++it) failed_tickers.push_back(it.key());
    if(sippublic::enabled()) {
      sippublic::log_fn = [](const std::string &lv, const std::string &m) { if(lv == "WARNING") LOG.warn(m, "osa_sip.public"); else LOG.info(m, "osa_sip.public"); };
      try {
        std::string status = data + "/var/osa_sip_public_status.json";
        sippublic::write_from_csv(paths.reports(), status);
        sippublic::write_report_pages(paths.reports(), status);
      } catch(const std::exception &e) {
        LOG.error(std::string("public fragments not written: ") + e.what(), "osa_sip.runner");
      }
    }
    early_upload();          // OSA_UPLOAD=0 for a candidate without web.upload
    rec["run_sec"] = secs(t_run);
    record();
    LOG.info(fmt("shadow run %s finished: published by C++ in %.1f s (%zu failed tickers)", stamp.c_str(), secs(t_run), failed_tickers.size()), "osa_sip");
    prune_work();
    return failed_tickers.empty() ? EXIT_OK : EXIT_PARTIAL;
  }

  // ---- the whole run ----
  int go() {
    if(!shadow_of.empty()) return shadow_go();
    std::string data = paths.root;
    stamp = now.stamp();
    LOG.open(paths.logs(), stamp);
    LOG.info("OSA SIP C++ driver, log " + paths.logs() + "/osa_sip_run_" + stamp + ".log", "osa_sip");
    work = paths.runcpp() + "/driver/" + stamp;
    std::error_code ec;
    fs::remove_all(work, ec);
    fs::create_directories(work, ec);
    phase = siprun::session_phase(now.iso());
    rec["stamp"] = stamp; rec["runner"] = "cpp"; rec["driver"] = "cpp";
    auto t_run = std::chrono::steady_clock::now();
    auto secs = [&](std::chrono::steady_clock::time_point a) { return sipdriver::py_round(std::chrono::duration<double>(std::chrono::steady_clock::now() - a).count(), 2); };

    // 2. the records (offline: the recorded settings as they are)
    if(offline.empty()) records();
    if(print_settings) { std::cout << sipinputs::py_dumps(st, 1) << "\n"; return EXIT_OK; }

    // 3. screens
    check_stop("before the universe");
    progress("universe");
    Screens sc;
    auto t0 = std::chrono::steady_clock::now();
    if(!offline.empty() || !screens_from.empty()) {
      std::string d = offline.empty() ? screens_from : offline;
      sc.ok = true; sc.universe = d + "/universe.csv"; sc.gainers = d + "/gainers.csv";
      if(!screens_from.empty()) LOG.warn("screens from " + d + " (a test run: no Finviz requests)");
    } else {
      // the candidate source (universe.build_universe, osa_fetch free_screens.h): auto = Finviz, then Nasdaq, then
      // Yahoo; finviz / nasdaq / yahoo / seed alone; none = no universe (the tickers, gainers, hot list and picks)
      std::string source = st.value("source", "auto");
      static const std::set<std::string> SOURCES = {"auto", "finviz", "nasdaq", "yahoo", "seed", "none"};
      if(!SOURCES.count(source)) {
        LOG.error("no universe: --source '" + source + "' is not auto, finviz, nasdaq, yahoo, seed or none");
        return EXIT_FAILED;
      }
      if(osafeeds::free_mode()) LOG.info("data feeds free: the screens make no Finviz Elite request (--source " + source +
                                         (source == "auto" ? ": Nasdaq, then Yahoo)" : ")"), "osa_sip.universe");
      else if(opt.finviz_auth.empty() && (source == "auto" || source == "finviz"))
        LOG.warn("Finviz Elite token not set (FINVIZ_AUTH_TOKEN): no Finviz download" +
                 std::string(source == "auto" ? "; the universe falls back to Nasdaq, then Yahoo" : "") + " (free data: --source nasdaq | yahoo | seed)",
                 "osa_sip.universe");
      bool both = phase != "post" && !(st.contains("separate_finviz_exports") && osafetch::truthy(st["separate_finviz_exports"]));
      sc = screens_call(both ? "" : "--universe-only", work + "/screens");
      if(!sc.ok) { LOG.error("C++ universe failed: " + sc.error); return EXIT_FAILED; }
      size_t nu = csv_rows(sc.universe);
      if(nu == 0 && source != "none") { LOG.error("C++ universe failed: osa_fetch screens: an empty universe (source " + source + ")"); return EXIT_FAILED; }
      LOG.info(fmt("C++ universe: %zu stocks in %.1f s", nu, secs(t0)) + " (source " + source + ")", "osa_sip.pipeline");
      check_stop("before the gainers");
      progress("gainers");
      auto t1 = std::chrono::steady_clock::now();
      if(!both) {
        Screens g = screens_call("--gainers-only", work + "/screens_gainers");
        if(!g.ok) { LOG.error("C++ gainers failed: " + g.error); return EXIT_FAILED; }
        sc.gainers = g.gainers;
        sc.scan = g.scan;
      }
      scan_side_files(sc.scan);
      LOG.info(fmt("C++ gainers (%s): %zu rows in %.1f s", phase.c_str(), csv_rows(sc.gainers), secs(t1)), "osa_sip.pipeline");
    }
    rec["screens_sec"] = secs(t0);

    // 4. hot list, picks, select
    ojson hot, picks;
    if(!offline.empty()) {
      if(!osafetch::read_ojson(offline + "/hot_entries.json", hot) || !hot.is_array()) hot = ojson::array();
      if(!osafetch::read_ojson(offline + "/picks_entries.json", picks) || !picks.is_array()) picks = ojson::array();
    } else { hot = read_hot(); picks = read_picks(); }
    if(!picks.empty()) {
      std::string l;
      for(auto &p : picks) l += (l.empty() ? "" : ", ") + p.value("ticker", "?") + " " + p.value("source", "?");
      LOG.info(fmt("hot picks: %zu active (", picks.size()) + l + ")", "osa_sip.pipeline");
    }
    siprun::RunInputs in;
    in.meta = ojson::object();
    in.meta["tickers"] = ojson::array();
    for(auto &t : tickers) in.meta["tickers"].push_back(t);
    in.settings = st;
    in.now = now.iso(); in.stamp = stamp; in.phase = phase;
    std::string err;
    if(!siprun::read_csv(sc.universe, in.universe, err) || !siprun::read_csv(sc.gainers, in.gainers, err)) {
      LOG.error("the screens could not be read back: " + err);
      return EXIT_FAILED;
    }
    in.news_hot = hot;
    in.picks = picks;
    siprun::Selection sel = siprun::select(in);
    for(size_t r = 0; r < in.universe.size(); r++) if(in.universe.has("Ticker")) screened.insert(in.universe.cell(r, "Ticker"));
    for(size_t r = 0; r < in.gainers.size(); r++) if(in.gainers.has("Ticker")) screened.insert(in.gainers.cell(r, "Ticker"));
    run_hot = hot;
    // employees / crowdfunding: only the names this run can analyze
    std::vector<std::string> names = sel.symbols;
    for(auto &t : tickers) names.push_back(t);
    for(size_t r = 0; r < in.gainers.size(); r++) if(in.gainers.has("Ticker")) names.push_back(in.gainers.cell(r, "Ticker"));
    for(auto &h : hot) if(h.is_object() && h.contains("symbol") && h["symbol"].is_string()) names.push_back(h["symbol"].get<std::string>());
    for(auto &p : picks) if(p.is_object() && p.contains("ticker") && p["ticker"].is_string()) names.push_back(p["ticker"].get<std::string>());
    if(offline.empty()) {
      sipdriver::restrict_record(st["employees_effective"], names);
      sipdriver::restrict_record(st["crowdfunding_effective"], names);
    }
    LOG.info(fmt("run %s: %zu stocks pass the pre-screen, analyzing %zu", stamp.c_str(), in.universe.size(), sel.symbols.size()), "osa_sip.pipeline");

    // 5. daily bars
    check_stop("before the downloads");
    progress("bars");
    std::string history = st.value("history", "1y");
    Bars bars;
    ojson rec_errors = ojson::object();
    if(!offline.empty()) {
      bars.verbatim = true;
      osafetch::read_ojson(offline + "/bar_sources.json", bars.rec_sources);
      osafetch::read_ojson(offline + "/bar_naive.json", bars.rec_naive);
      osafetch::read_ojson(offline + "/bar_errors.json", rec_errors);
      if(!bars.rec_sources.is_object()) bars.rec_sources = ojson::object();
      if(!bars.rec_naive.is_object()) bars.rec_naive = ojson::object();
      if(!rec_errors.is_object()) rec_errors = ojson::object();
    }
    std::map<std::string, std::vector<ojson>> per;
    std::string why;
    auto t_bars = std::chrono::steady_clock::now();
    if(!fetch_bars(sel.symbols, history, "1d", false, per, why, "bars_daily.jsonl")) {
      LOG.error("daily bars failed: " + why);
      return EXIT_FAILED;
    }
    add_bars(bars, sel.symbols, per, history, "1d", false);
    {
      std::vector<std::string> missing;
      for(auto &s : sel.symbols) if(!bars.answered.count(s)) missing.push_back(s);
      std::set<std::string> got = offline.empty() ? yahoo_fill(bars, missing, history, "1d") : std::set<std::string>();
      for(auto &s : missing)
        if(!got.count(s)) {
          std::string k = history + "|1d|0";
          bars.errors[s] = ojson::object();
          bars.errors[s][k] = rec_errors.contains(s) && rec_errors[s].contains(k) ? rec_errors[s][k] : ojson("no daily bars (Alpaca SIP and Yahoo)");
        }
    }
    rec["daily_bars_sec"] = secs(t_bars);
    check_stop("after the downloads");

    // 6. the direct news fetch
    std::string cache = env_off("OSA_SIP_CACHE") ? "" : paths.sip_cache();
    if(offline.empty() && !cache.empty() && lower(env_or("OSA_SIP_NEWS", "stack")) == "stack") {
      auto tn = std::chrono::steady_clock::now();
      osafetch::NewsCoverage cov(main_data(), now.epoch);
      std::vector<std::string> need;
      double clock = (double)time(nullptr);
      for(auto &s : sel.symbols) if(!cov.covered(s) && !sipdriver::news_cache_fresh(cache, s, clock)) need.push_back(s);
      if(!need.empty()) {
        sipdriver::NewsFetchResult nr;
        auto got = sipdriver::fetch_direct(need, main_data(), nr);
        double fetched = (double)std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
        for(auto &kv : got) sipdriver::news_cache_put(cache, kv.first, kv.second, fetched);
        std::string apis, failed;
        for(auto &l : nr.lines) apis += (apis.empty() ? "" : ", ") + l;
        for(auto &kv : nr.failed) failed += (failed.empty() ? "" : ", ") + kv.first + ": " + kv.second;
        LOG.info(fmt("news direct fetch: %d symbols, %d items from ", nr.asked, nr.items) + (apis.empty() ? "no API" : apis) +
                 (failed.empty() ? "" : "; failed: " + failed), "osa_sip.news_source");
        LOG.info(fmt("news: fetched %zu of %zu symbols directly (the news manager does not cover them)", need.size(), sel.symbols.size()),
                 "osa_sip.pipeline");
        rec["news_direct"] = ojson{{"symbols", (long long)need.size()}, {"items", nr.items}, {"sec", sipdriver::py_round(nr.seconds, 2)}};
      }
    }
    check_stop("after the news");

    // the Finviz profile table (profile_source.load_tables): downloaded when there is no fresh one
    if(offline.empty()) profile_table();

    // 7. gather -> pool -> intraday bars -> publish
    std::string inputs = work + "/inputs";
    ojson rq = gather_request(sc, bars, picks, hot, cache);
    sipinputs::Request req;
    if(!sipinputs::parse_request(rq, req, err)) { LOG.error("gather request: " + err); return EXIT_FAILED; }
    auto tg = std::chrono::steady_clock::now();
    sipinputs::Gathered g;
    try { g = sipinputs::gather(req, inputs); } catch(const std::exception &e) { g.error = e.what(); }
    if(!g.error.empty()) { LOG.error("inputs gather failed: " + g.error); return EXIT_FAILED; }
    spit(work + "/gather.json", sipinputs::py_dumps(g.summary, 1) + "\n");     // the dev side's snapshot reads it
    rec["inputs_gather"] = ojson{{"mode", "cpp"}, {"published_from", "cpp"}, {"cpp_sec", secs(tg)}};
    LOG.info(fmt("inputs gather: %s entries, %s s", g.summary.value("entries", ojson(0)).dump().c_str(), g.summary.value("seconds", ojson(0)).dump().c_str()),
             "osa_sip.inputs_cpp");
    if(g.summary.contains("profile_why")) LOG.warn("profile: " + g.summary["profile_why"].get<std::string>(), "osa_sip.inputs_cpp");
    check_stop("before the bar pool");
    auto tp = std::chrono::steady_clock::now();
    Proc pp = run_proc({bin + "/osa_sip_run", "--inputs", inputs, "--out", work + "/pool", "--stage", "pool"}, 60);
    ojson pool;
    if(pp.rc != 0 || !osafetch::read_ojson(work + "/pool/pool.json", pool)) {
      LOG.error("osa_sip_run --stage pool failed: exit " + std::to_string(pp.rc) + ": " + tail(pp.err));
      return EXIT_FAILED;
    }
    std::vector<std::string> requests;
    for(auto &t : pool.value("requests", ojson::array())) if(t.is_string()) requests.push_back(t.get<std::string>());
    std::string period = st.value("intraday_period", "5d"), interval = st.value("intraday_interval", "5m");
    per.clear();
    if(!fetch_bars(requests, period, interval, true, per, why, "bars_intraday.jsonl")) {
      LOG.warn("intraday bars failed (" + why + "): the lists get none");
      per.clear();
    }
    add_bars(bars, requests, per, period, interval, true);
    std::vector<std::string> empty_req;
    {
      std::vector<std::string> missing;
      for(auto &s : requests) if(!bars.answered.count(s)) missing.push_back(s);
      std::set<std::string> got = offline.empty() ? yahoo_fill(bars, missing, period, interval) : std::set<std::string>();
      for(auto &s : missing) if(!got.count(s)) empty_req.push_back(s);
    }
    // the Finviz quote store's bars for a request with none (quotes.resolve_bars, bars_source auto | finviz)
    std::string bsrc = st.value("bars_source", "auto");
    if(bsrc == "auto" || bsrc == "finviz") {
      std::vector<std::string> want = bsrc == "finviz" ? requests : empty_req;
      if(offline.empty()) for(auto &s : want) quote_bars(bars, s, interval, data);
      else {                                             // the recorded quote-store bars
        std::map<std::string, std::vector<ojson>> fv;
        std::string w2;
        if(fetch_bars(want, "finviz", interval, true, fv, w2, "bars_finviz.jsonl"))
          for(auto &s : want) if(fv.count(s) && !fv[s].empty()) {
            for(auto &x : fv[s]) { bars.lines += sipinputs::py_dumps(x); bars.lines += '\n'; }
            std::string key = s + "|finviz|" + interval;
            bars.sources[key] = bars.rec_sources.contains(key) ? bars.rec_sources[key] : ojson("finviz");
          }
      }
    }
    LOG.info(fmt("C++ bar pool: %zu tickers in %.2f s, %zu requested, %zu without Alpaca bars", pool.value("pool", ojson::array()).size(),
                 secs(tp), requests.size(), empty_req.size()), "osa_sip.pipeline");
    // the pool's bars into the inputs folder: the gather copied the daily lines (bars.lines up to here); the intraday
    // lines and their sources go after them, as the Python run records them
    {
      bool ok;
      std::string lines = sipdriver::slurp_file(inputs + "/bars.jsonl", ok);
      ojson srcs;
      if(!osafetch::read_ojson(inputs + "/bar_sources.json", srcs) || !srcs.is_object()) srcs = ojson::object();
      for(auto it = bars.sources.begin(); it != bars.sources.end(); ++it) if(!srcs.contains(it.key())) srcs[it.key()] = it.value();
      if(!ok || bars.lines.size() < lines.size() || bars.lines.compare(0, lines.size(), lines) != 0) {
        LOG.error("bars: the gather's daily lines are not the driver's");
        return EXIT_FAILED;
      }
      if(!spit(inputs + "/bars.jsonl", bars.lines) || !spit(inputs + "/bar_sources.json", sipinputs::py_dumps(srcs) + "\n")) {
        LOG.error("cannot write the pool's bars into " + inputs);
        return EXIT_FAILED;
      }
    }
    rec["pool"] = ojson{{"tickers", pool.value("pool", ojson::array()).size()}, {"requested", requests.size()}, {"sec", secs(tp)}};

    check_stop("before the outputs");
    progress("reports");
    auto tpub = std::chrono::steady_clock::now();
    std::vector<std::string> cmd = {bin + "/osa_sip_run", "--inputs", inputs, "--out", work + "/out", "--stage", "html", "--data", data};
    if(st.contains("charts") && st["charts"].is_boolean() && !st["charts"].get<bool>()) cmd.push_back("--no-charts");
    double limit = std::atof(env_or("OSA_SIP_RUN_TIMEOUT", "120").c_str());
    Proc pub = run_proc(cmd, limit > 0 ? limit : 120);
    rec["cpp_sec"] = secs(tpub);
    if(pub.rc != 0) {
      rec["published"] = "none";
      rec["why"] = pub.rc == 4 ? "no stock was scored: nothing published (the trader keeps the last published list): " + tail(pub.err, 300)
                               : "osa_sip_run failed: exit " + std::to_string(pub.rc) + (pub.timed_out ? " (time limit)" : "") + ": " + tail(pub.err, 400);
      if(pub.rc == 4) {          // a run that scored nothing is a finished run (exit 5): no 2-min retries (recheck 11/20)
        LOG.warn("runner cpp: nothing published - " + rec["why"].get<std::string>(), "osa_sip");
        rec["no_score"] = true;
        record();
        return EXIT_NO_SCORE;       // finished, nothing scored: the manager's slot is done, not an ok run (review round 3)
      }
      LOG.error("runner cpp: NOTHING PUBLISHED - " + rec["why"].get<std::string>(), "osa_sip");
      record();
      return EXIT_FAILED;
    }
    rec["published"] = "cpp";
    ojson lists;
    if(osafetch::read_ojson(work + "/out/lists.json", lists) && lists.contains("premium_regime") && osafetch::truthy(lists["premium_regime"])) {
      rec["premium_regime"] = lists["premium_regime"];
      LOG.info("runner cpp: premium regime: " + (lists["premium_regime"].is_string() ? lists["premium_regime"].get<std::string>() : lists["premium_regime"].dump()),
               "osa_sip.runner");
    }
    ojson failed;
    if(osafetch::read_ojson(work + "/out/failed.json", failed) && failed.is_object())
      for(auto it = failed.begin(); it != failed.end(); ++it) failed_tickers.push_back(it.key());
    // the open website's copies (no vendor data): public.py's pages from the published CSVs
    if(sippublic::enabled()) {
      sippublic::log_fn = [](const std::string &lv, const std::string &m) { if(lv == "WARNING") LOG.warn(m, "osa_sip.public"); else LOG.info(m, "osa_sip.public"); };
      try {
        std::string status = data + "/var/osa_sip_public_status.json";
        std::vector<std::string> a = sippublic::write_from_csv(paths.reports(), status), b = sippublic::write_report_pages(paths.reports(), status);
        ojson pub = ojson::array();
        for(auto &x : a) pub.push_back(x);
        for(auto &x : b) pub.push_back(x);
        rec["public"] = pub;
      } catch(const std::exception &e) {
        rec["public_error"] = e.what();
        LOG.error(std::string("public fragments not written: ") + e.what(), "osa_sip.runner");
      }
    }
    if(offline.empty()) early_upload();
    rec["run_sec"] = secs(t_run);
    record();
    LOG.info(fmt("run %s finished: published by C++ in %.1f s (%zu failed tickers)", stamp.c_str(), secs(t_run), failed_tickers.size()), "osa_sip");
    // 8. the Finviz check (osa_sip_finviz_check, when built): never fails the run
    if(offline.empty()) finviz_check();
    prune_work();
    return failed_tickers.empty() ? EXIT_OK : EXIT_PARTIAL;
  }

  // profile_source.load_tables + download: the widened export (osa_fetch profile) when no profile table is fresh; the
  // outcome in var/osa_sip_run_cpp/profile_state.json. The narrow fallback export is the Python version's only.
  void profile_table() {
    std::string prof = lower(sipdriver::pstrip(env_or("OSA_SIP_PROFILE")));
    if(prof.empty()) prof = read_word(paths.runcpp() + "/profile." + env_or("OSA_CORE", "public"));
    if(prof.empty()) prof = lower(st.value("profile_source", "yahoo"));
    if(prof != "finviz") return;
    double max_age = st.value("finviz_max_age", 4.0);
    auto fresh = [&]() { return sipinputs::latest_finviz_file(paths.market_data(), "profile", max_age, std::max(now.epoch, (double)time(nullptr)), 0); };
    std::string before = fresh();
    if(!before.empty()) return;
    if(opt.finviz_auth.empty()) { LOG.warn("Finviz profile: no fresh profile table and no download here: no Elite token", "osa_sip.profile_source"); return; }
    std::string wide = lower(sipdriver::pstrip(env_or("OSA_SIP_PROFILE_WIDE")));
    bool wide_on = (wide == "on" || wide == "1" || wide == "yes") ? true : (wide == "off" || wide == "0" || wide == "no") ? false
                   : !sipdriver::file_exists(paths.runcpp() + "/profile_wide.off");
    long long floor = 5000;
    if(!env_or("OSA_SIP_PROFILE_MIN_ROWS").empty()) floor = std::atoll(env_or("OSA_SIP_PROFILE_MIN_ROWS").c_str());
    ojson state = ojson::object();
    state["at"] = (double)time(nullptr); state["wide_on"] = wide_on; state["min_rows"] = floor; state["tries"] = ojson::array();
    std::string path, error;
    long long rows = 0;
    int rc = -1;
    if(wide_on) {
      LOG.info("Finviz: downloading the profile table (osa_fetch profile, the widened export)", "osa_sip.profile_source");
      Proc p = run_proc({bin + "/osa_fetch", "profile", "--market-dir", paths.market_data(), "--now", std::to_string((long long)now.epoch)}, 180,
                        {{"FINVIZ_AUTH_TOKEN", opt.finviz_auth}});
      rc = p.rc;
      error = p.rc == 0 ? "" : tail(p.err, 200);
      path = fresh();
      if(!path.empty()) {
        bool ok;
        std::string t = sipdriver::slurp_file(path, ok);
        for(size_t a = 0, b; a < t.size(); a = b + 1) { b = t.find('\n', a); if(b == std::string::npos) b = t.size(); if(!sipdriver::pstrip(t.substr(a, b - a)).empty()) rows++; }
        rows = std::max(0LL, rows - 1);
      }
      state["tries"].push_back(ojson{{"kind", "wide"}, {"rc", rc}, {"error", error}, {"file", path}, {"rows", rows}});
    }
    if(!path.empty() && rows >= floor) {
      state["ok"] = true; state["kind"] = "wide"; state["file"] = path; state["rows"] = rows;
      LOG.info(fmt("Finviz profile: %lld tickers", rows), "osa_sip.profile_source");
    } else {
      state["ok"] = false; state["kind"] = wide_on ? "wide" : "narrow"; state["file"] = path; state["rows"] = rows;
      LOG.error(std::string("Finviz profile: ") + (wide_on ? fmt("the widened export gave %lld rows (exit %d%s)", rows, rc, error.empty() ? "" : (", " + error).c_str())
                                                          : "the widened export is off (profile_wide.off) and the narrow export is not in the C++ driver") +
                ": profile fields come from the fallback feeds only", "osa_sip.profile_source");
    }
    spit(paths.runcpp() + "/profile_state.json", sipinputs::py_dumps(state, 1));
  }

  // the Yahoo backup (the Python provider's fallback after Alpaca): one yfinance child a symbol, 60 s for all of them
  std::set<std::string> yahoo_fill(Bars &b, const std::vector<std::string> &symbols, const std::string &period, const std::string &interval) {
    std::set<std::string> got;
    if(symbols.empty()) return got;
    auto t0 = std::chrono::steady_clock::now();
    bool daily = !interval.empty() && interval.back() == 'd';
    for(auto &s : symbols) {
      double left = 60 - std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      if(left < 5 || g_stop) { LOG.warn("Yahoo backup: out of time, " + std::to_string(symbols.size() - got.size()) + " symbols without bars"); break; }
      ojson doc;
      try { doc = otr::yahoo_child::run({"bars", s, period, interval}, std::min(30.0, left)); } catch(const std::exception &e) {
        LOG.warn("Yahoo backup " + s + " " + period + " " + interval + ": " + e.what(), "osa_sip.cpp_fetch");
        continue;
      }
      if(!doc.contains("bars") || !doc["bars"].is_array() || doc["bars"].empty()) continue;
      for(auto &r : doc["bars"]) {
        ojson l = ojson::object();
        l["k"] = daily ? "d" : "m"; l["s"] = s;
        double ts = r[0].get<double>();
        if(daily) {
          time_t t = (time_t)std::floor(ts);
          struct tm lt;
          localtime_r(&t, &lt);
          char d[16];
          strftime(d, sizeof(d), "%Y-%m-%d", &lt);
          l["d"] = d;
        } else l["ts"] = (long long)std::floor(ts);
        auto v = [](const ojson &x) { return x.is_number() && !std::isnan(x.get<double>()) ? ojson(x.get<double>()) : ojson(nullptr); };
        l["o"] = v(r[1]); l["h"] = v(r[2]); l["l"] = v(r[3]); l["c"] = v(r[4]); l["v"] = v(r[5]);
        l["f"] = 1; l["p"] = period; l["i"] = interval;
        b.lines += sipinputs::py_dumps(l); b.lines += '\n';
      }
      std::string key = s + "|" + period + "|" + interval;
      b.sources[key] = "yahoo";
      if(daily) b.naive[key] = false;                    // Yahoo's daily frames are US Eastern
      got.insert(s);
    }
    LOG.info(fmt("Yahoo backup %s %s: %zu of %zu symbols", period.c_str(), interval.c_str(), got.size(), symbols.size()), "osa_sip.cpp_fetch");
    return got;
  }

  // quotes.finviz_bars of the run's day as the lines of a (symbol, 'finviz', interval) request
  void quote_bars(Bars &b, const std::string &sym, const std::string &interval, const std::string &qdata) {
    int im = 5;
    if(interval.size() > 1 && interval.back() == 'm') im = std::max(1, std::atoi(interval.c_str()));
    else if(interval.size() > 1 && interval.back() == 'h') im = 60 * std::max(1, std::atoi(interval.c_str()));
    otr::manual_view::FinvizBars fb;
    try { fb = otr::manual_view::finviz_bars(qdata, sym, now.iso(), 1, im); } catch(...) { return; }
    if(fb.bars.empty()) return;
    for(size_t i = 0; i < fb.bars.size(); i++) {
      // the bar's ET wall time -> its epoch (tz-aware ET index: int(t.timestamp()))
      double et = fb.bars.t[i];
      time_t w = (time_t)std::floor(et);
      struct tm g;
      gmtime_r(&w, &g);
      g.tm_isdst = -1;
      time_t utc = mktime(&g);
      ojson l = ojson::object();
      l["k"] = "m"; l["s"] = sym; l["ts"] = (long long)utc;
      auto v = [](double x) { return std::isnan(x) ? ojson(nullptr) : ojson(x); };
      l["o"] = v(fb.bars.o[i]); l["h"] = v(fb.bars.h[i]); l["l"] = v(fb.bars.l[i]); l["c"] = v(fb.bars.c[i]); l["v"] = v(fb.bars.v[i]);
      l["f"] = 1; l["p"] = "finviz"; l["i"] = interval;
      b.lines += sipinputs::py_dumps(l); b.lines += '\n';
    }
    b.sources[sym + "|finviz|" + interval] = fb.extrapolated ? "finviz (extrapolated)" : "finviz";
  }

  ojson gather_request(const Screens &sc, const Bars &bars, const ojson &picks, const ojson &hot, const std::string &cache) {
    // the bars folder the gather copies (bars.jsonl, bar_sources / bar_naive / bar_errors)
    std::string bd = work + "/bars";
    spit(bd + "/bars.jsonl", bars.lines);
    spit(bd + "/bar_sources.json", sipinputs::py_dumps(bars.sources) + "\n");
    spit(bd + "/bar_naive.json", sipinputs::py_dumps(bars.naive) + "\n");
    spit(bd + "/bar_errors.json", sipinputs::py_dumps(bars.errors, 1) + "\n");
    spit(work + "/picks_entries.json", sipinputs::py_dumps(picks));
    spit(work + "/hot_entries.json", sipinputs::py_dumps(hot));
    ojson r = ojson::object();
    r["now"] = now.iso(); r["stamp"] = stamp; r["phase"] = phase;
    r["tickers"] = ojson::array();
    for(auto &t : tickers) r["tickers"].push_back(t);
    r["settings"] = st;
    r["universe"] = sc.universe; r["gainers"] = sc.gainers;
    r["bars_dir"] = bd;
    std::string nm = lower(sipdriver::pstrip(env_or("OSA_SIP_NEWS", "stack")));
    r["news_data"] = main_data(); r["news_mode"] = (nm == "yahoo" || nm == "off") ? nm : "stack";
    r["data"] = paths.root; r["regression"] = !env_off("OSA_REGRESSION");
    r["all_stocks"] = paths.all_stocks(); r["market_dir"] = paths.market_data();
    r["picks_entries"] = work + "/picks_entries.json";
    r["hot_entries"] = work + "/hot_entries.json";          // the hot list the select used (read once)
    if(!offline.empty()) {
      ojson o;
      if(osafetch::read_ojson(offline + "/offline.json", o) && o.is_object())
        for(auto it = o.begin(); it != o.end(); ++it) r[it.key()] = it.value();   // profile, profile_at/until, yahoo, news_items, ...
      r["feeds_off"] = true;
      r["news_cache"] = "";
    } else {
      std::string prof = lower(sipdriver::pstrip(env_or("OSA_SIP_PROFILE")));
      if(prof.empty()) prof = read_word(paths.runcpp() + "/profile." + env_or("OSA_CORE", "public"));
      if(prof.empty()) prof = lower(st.value("profile_source", "yahoo"));
      r["profile"] = (prof == "finviz" || prof == "yahoo") ? prof : "yahoo";
      r["feeds_file"] = paths.runcpp() + "/feeds.json";
      r["repo"] = repo;
      r["feed_python"] = env_or("OSA_PYTHON", "python3");
      r["cache_write"] = true;
      std::string fv = lower(sipdriver::pstrip(env_or("OSA_SIP_INPUTS_FEEDS")));
      bool feeds = fv == "on" || fv == "1" || fv == "yes" || fv == "true" ||
                   (!(fv == "off" || fv == "0" || fv == "no" || fv == "false") && sipdriver::file_exists(paths.runcpp() + "/feeds.on"));
      if(!feeds) r["feeds_off"] = true;
      r["news_cache"] = cache;
    }
    return r;
  }

  void early_upload() {
    if(env_or("OSA_UPLOAD", "1") == "0" || env_off("OSA_SIP_EARLY_UPLOAD")) return;
    std::string script = repo + "/automate/osa_upload.sh";
    if(!sipdriver::file_exists(script)) return;
    std::string logf = paths.logs() + "/osa_sip_early_upload.log";
    pid_t pid = fork();
    if(pid == 0) {
      setsid();
      int fd = ::open(logf.c_str(), O_WRONLY | O_CREAT | O_APPEND, 0644);
      if(fd >= 0) { dup2(fd, 1); dup2(fd, 2); }
      int fi = ::open("/dev/null", O_RDONLY);
      if(fi >= 0) dup2(fi, 0);
      execl("/bin/bash", "bash", "-c", "source \"$1\" && osa_upload \"$2\" screeners/sip --exclude=archive", "osa_early_upload",
            script.c_str(), paths.reports().c_str(), (char *)nullptr);
      _exit(127);
    }
    if(pid > 0) LOG.info("runner cpp: early upload of the lists started (pid " + std::to_string(pid) + ", log " + logf + ")", "osa_sip.runner");
  }

  // --finviz-picks-run (finviz_picks.run_latest, `python3 -m osa_sip.finviz_picks run` by hand): the hot picks feed and
  // the Finviz check against the newest driver run folder (var/osa_sip_run_cpp/driver/<stamp>: its screens and hot
  // list; its published lists are the reports' internal twins), with this node's settings and records; the token
  // from the environment. Prints the check state (or why nothing was done).
  int finviz_picks_run() {
    LOG.console = true;
    std::string root = paths.runcpp() + "/driver", newest;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec))
      if(e.is_directory() && e.path().filename().string() > newest) newest = e.path().filename().string();
    if(newest.empty()) { std::cerr << "no driver run folder in " << root << ": nothing to check against\n"; return EXIT_FAILED; }
    LOG.open(paths.logs(), now.stamp());
    records();
    work = root + "/" + newest;
    stamp = newest;
    phase = siprun::session_phase(now.iso());
    for(auto f : {work + "/screens/out/universe.csv", work + "/screens/out/gainers.csv", work + "/screens_gainers/out/gainers.csv"}) {
      siprun::Table t;
      std::string err;
      if(!fs::exists(f) || !siprun::read_csv(f, t, err) || !t.has("Ticker")) continue;
      for(size_t r = 0; r < t.size(); r++) screened.insert(t.cell(r, "Ticker"));
    }
    ojson hot;
    if(osafetch::read_ojson(work + "/hot_entries.json", hot) && hot.is_array()) run_hot = hot;
    std::string state_path = paths.runcpp() + "/finviz_check_state.json";
    bool ok;
    std::string before = sipdriver::slurp_file(state_path, ok);
    if(!ok) before.clear();
    finviz_check();
    std::string after = sipdriver::slurp_file(state_path, ok);
    if(ok && after != before) std::cout << after;
    else std::cout << "nothing done (switched off, no token or no new check)\n";
    return EXIT_OK;
  }

  // --finviz-picks-replay (finviz_picks.replay, `osa_sip_finviz_picks.sh replay`): the hot picks feed on recorded runs,
  // offline (no Finviz call, nothing written outside --work). The recorded runs are the driver run folders of the day
  // (var/osa_sip_run_cpp/driver/<stamp>, the newest 20 kept) between --from and --to. For each run k: the picks the feed
  // wrote after run k-1 (from its recorded gainers) go into run k's lists (osa_sip_run --stage lists on a copy of its
  // inputs with those picks), compared with the lists that run published; then the feed runs on run k's recorded
  // gainers (the picks folder is WORK/picks_root). osa_public compares the C++ lists with its Python lists here; osa_prod
  // has no Python run, so "recorded" says whether the replayed lists equal the run's own.
  std::string rp_day, rp_from = "0000", rp_to = "2400", rp_work;
  bool rp_lists = true, rp_json = false;
  int finviz_picks_replay() {
    namespace pk = sj::picks;
    std::string root = paths.runcpp() + "/driver";
    std::vector<std::string> folders;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) {
      std::string n = e.path().filename().string();
      if(!e.is_directory() || n.size() < 13 || n.rfind(rp_day + "_", 0) != 0) continue;
      std::string hm = n.substr(9, 4);
      if(hm < rp_from || hm > rp_to || !fs::exists(e.path() / "inputs" / "meta.json")) continue;
      folders.push_back(n);
    }
    std::sort(folders.begin(), folders.end());
    std::string work = rp_work;
    if(work.empty()) {
      char t[] = "/tmp/finviz_picks_replay_XXXXXX";
      if(!mkdtemp(t)) { std::cerr << "no work folder\n"; return EXIT_FAILED; }
      work = t;
    }
    std::string proot = work + "/picks_root";
    fs::remove_all(proot, ec);
    fs::create_directories(proot, ec);
    auto tickers_of = [](const std::string &f, bool slot_only) {
      std::vector<std::string> out;
      std::ifstream in(f);
      std::string line;
      while(std::getline(in, line)) {
        if(sipdriver::pstrip(line).empty()) continue;
        ojson r;
        try { r = ojson::parse(line); } catch(...) { continue; }
        if(!r.is_object() || !r.contains("Ticker")) continue;
        if(slot_only && !(r.contains("Pick_Slot") && osafetch::truthy(r["Pick_Slot"]))) continue;
        out.push_back(siprun::py_str_of(r["Ticker"]));
      }
      return out;
    };
    auto arr = [](const std::vector<std::string> &v) { ojson a = ojson::array(); for(auto &x : v) a.push_back(x); return a; };
    auto join = [](const ojson &a) { std::string s; for(auto &x : a) s += (s.empty() ? "" : ", ") + x.get<std::string>(); return s.empty() ? std::string("-") : s; };
    ojson recs = ojson::array();
    for(auto &name : folders) {
      std::string f = root + "/" + name;
      ojson meta;
      if(!osafetch::read_ojson(f + "/inputs/meta.json", meta) || !meta.is_object()) continue;
      ojson set = meta.contains("settings") && meta["settings"].is_object() ? meta["settings"] : ojson::object();
      std::string ph = meta.value("phase", ""), now_text = meta.value("now", "");
      auto pn = pk::parse_naive(now_text.substr(0, 19));
      if(!pn) continue;
      pk::Naive pnow = *pn;
      std::string now_iso = pk::iso(pnow);
      // picks.for_run on the work picks folder (refolded from its requests) and the run's own (picks.run_picks)
      std::vector<ojson> active;
      for(auto &p : pk::fold_state(pk::read_requests(proot), pnow).first)
        if(p.is_object() && p.contains("expires_at") && p["expires_at"].is_string() && p["expires_at"].get<std::string>() > now_iso) active.push_back(p);
      std::stable_sort(active.begin(), active.end(), siprun::pick_before);
      ojson act = ojson::array();
      for(auto &p : active) act.push_back(p);
      ojson rec = ojson::object();
      rec["stamp"] = name; rec["phase"] = ph;
      rec["picks_in"] = ojson::array();
      for(auto &p : siprun::run_picks(act, ph)) rec["picks_in"].push_back(siprun::py_str_of(p["ticker"]));
      if(rp_lists && !active.empty()) {
        std::string w = work + "/" + name;
        fs::remove_all(w, ec);
        fs::create_directories(w, ec);
        fs::copy(f + "/inputs", w + "/inputs", fs::copy_options::recursive, ec);
        spit(w + "/inputs/picks.json", sipinputs::py_dumps(act));
        Proc pr = run_proc({bin + "/osa_sip_run", "--inputs", w + "/inputs", "--out", w + "/out", "--stage", "lists"}, 300);
        if(pr.rc != 0) rec["lists_error"] = tail(pr.err.empty() ? pr.out : pr.err).substr(0, 300);
        else {
          auto day = tickers_of(w + "/out/daytrade.jsonl", false), ses = tickers_of(w + "/out/session.jsonl", false);
          rec["day"] = arr(day); rec["session"] = arr(ses);
          rec["pick_slots_day"] = arr(tickers_of(w + "/out/daytrade.jsonl", true));
          rec["pick_slots_session"] = arr(tickers_of(w + "/out/session.jsonl", true));
          ojson inputs;
          std::set<std::string> recorded;
          if(osafetch::read_ojson(f + "/inputs/inputs.json", inputs) && inputs.is_object())
            for(auto it = inputs.begin(); it != inputs.end(); ++it) recorded.insert(it.key());
          std::map<std::string, ojson> rows;
          {
            std::ifstream in(w + "/out/rows.jsonl");
            std::string line;
            while(std::getline(in, line)) {
              try { ojson r = ojson::parse(line); if(r.is_object() && r.contains("Ticker")) rows[siprun::py_str_of(r["Ticker"])] = r; } catch(...) {}
            }
          }
          rec["why"] = ojson::object();
          for(auto &tj : rec["picks_in"]) {
            std::string t = tj.get<std::string>();
            bool in_day = std::find(day.begin(), day.end(), t) != day.end(), in_ses = std::find(ses.begin(), ses.end(), t) != ses.end();
            if(!recorded.count(t) && !in_day && !in_ses) {
              rec["why"][t] = "not recorded: the production run did not analyze it, so the snapshot has no bars to replay it with (a live run fetches them)";
              continue;
            }
            std::string on;
            if(in_ses) on = ph;
            if(in_day) on += (on.empty() ? "" : ", ") + std::string("day");
            if(!on.empty()) { rec["why"][t] = "listed: " + on; continue; }
            std::string why;
            auto it = rows.find(t);
            if(it != rows.end())
              for(const char *k : {"Tech_Refusal", "Tech_Reasons"}) {
                const ojson &v = it->second.contains(k) ? it->second[k] : ojson(nullptr);
                if(v.is_string() && !sipdriver::pstrip(v.get<std::string>()).empty()) { why = "technical gate: " + v.get<std::string>().substr(0, 120); break; }
              }
            rec["why"][t] = why.empty() ? "not in the list pool (no plan: price floor, too few bars or no session trade)" : why;
          }
          ojson cmpr = ojson::object();
          cmpr["day_match"] = tickers_of(f + "/out/daytrade.jsonl", false) == day;
          cmpr["session_match"] = tickers_of(f + "/out/session.jsonl", false) == ses;
          rec["recorded"] = cmpr;
        }
        fs::remove_all(w + "/data", ec);
      }
      // the feed after this run, on its recorded gainers (finviz_picks.recorded_tables; no Finviz call)
      auto table = [&](const std::string &file) {
        std::vector<std::vector<std::string>> rows = {{"Ticker", "Company", "Industry", "Country", "Price", "Change", "Volume"}};
        siprun::Table t;
        std::string err;
        if(!siprun::read_csv(file, t, err) || !t.has("Ticker")) return std::vector<std::vector<std::string>>{{"Ticker"}};
        for(size_t r = 0; r < t.size(); r++) {
          std::vector<std::string> row;
          for(auto &c : rows[0]) row.push_back(c == "Price" && !t.has("Price") ? t.cell(r, "Close") : t.cell(r, c));
          rows.push_back(row);
        }
        return rows;
      };
      std::vector<sipdriver::FvRow> gainers = sipdriver::fv_normalize(table(f + "/inputs/gainers.csv"), ph, "gainers");
      ojson sip = sipdriver::sip_of(ojson::object());
      ojson rsip = sipdriver::sip_of(set);
      for(auto it = rsip.begin(); it != rsip.end(); ++it) sip[it.key()] = it.value();
      sipdriver::FvRules rules;
      rules.p = sip;
      for(auto &t : sip["etf_pool_3x"]) rules.etf.pool.push_back(t.get<std::string>());
      for(auto &t : sip["etf_allowlist"]) rules.etf.allowlist.push_back(t.get<std::string>());
      for(auto &t : sip["etf_denylist"]) rules.etf.denylist.push_back(t.get<std::string>());
      rules.etf.overrides = set.contains("etf_overrides") && set["etf_overrides"].is_object() ? set["etf_overrides"] : ojson::object();
      rules.etf.set_allowed(set.contains("etf_effective") ? set["etf_effective"] : ojson(nullptr), sip["etf_max_age_hours"].get<double>());
      ojson hot;
      if(osafetch::read_ojson(f + "/inputs/news_hot.json", hot) && hot.is_array())
        for(auto &e : hot) {
          if(!e.is_object() || !e.contains("symbol") || !osafetch::truthy(e["symbol"])) continue;
          std::string rt = e.contains("rating_after") && osafetch::truthy(e["rating_after"]) ? e["rating_after"].get<std::string>()
                         : e.contains("rating") && osafetch::truthy(e["rating"]) ? e["rating"].get<std::string>() : "";
          if(rt == "down_lot" || rt == "dumped") rules.down[e["symbol"].get<std::string>()] = rt;
        }
      double mp = sip["finviz_picks_min_price"].get<double>();
      rules.min_price = mp >= 0 ? mp : set.value("gainers_min_price", 1.0);
      ojson fo = sipdriver::fv_feed(proot, gainers, ph, rules, pnow);
      rec["feed_wrote"] = fo["written"];
      rec["feed_removed"] = fo["removed"];
      ojson sk = ojson::object();
      int k = 0;
      for(auto it = fo["skipped"].begin(); it != fo["skipped"].end() && k < 8; ++it, ++k) sk[it.key()] = it.value();
      rec["feed_skipped"] = sk;
      recs.push_back(rec);
    }
    if(rp_json) std::cout << sipinputs::py_dumps(recs, 1) << "\n";
    else
      for(auto &x : recs) {
        std::cout << x["stamp"].get<std::string>() << " " << fmt("%-7s", x["phase"].get<std::string>().c_str()) << " picks in: " << join(x["picks_in"]) << "\n";
        if(x.contains("day")) {
          auto b = [](const ojson &v) { return std::string(v.get<bool>() ? "True" : "False"); };
          std::cout << "    " << x["phase"].get<std::string>() << " list: " << join(x["session"]) << "   pick spots: " << join(x["pick_slots_session"])
                    << ";  day list pick spots: " << join(x["pick_slots_day"]) << "   replay == recorded run: {'day_match': " << b(x["recorded"]["day_match"])
                    << ", 'session_match': " << b(x["recorded"]["session_match"]) << "}\n";
        }
        if(x.contains("lists_error")) std::cout << "    lists replay failed: " << x["lists_error"].get<std::string>() << "\n";
        if(x.contains("why")) for(auto it = x["why"].begin(); it != x["why"].end(); ++it) std::cout << "      " << fmt("%-6s", it.key().c_str()) << " " << it.value().get<std::string>() << "\n";
        std::cout << "    feed added: " << join(x["feed_wrote"]) << "; removed: " << join(x["feed_removed"]) << "\n";
      }
    std::cout << "work folder: " << work << "\n";
    return EXIT_OK;
  }

  // the feed's log words: ', '.join(written) or 'none'
  static std::string feed_written(const ojson &f) {
    std::string w;
    if(f.contains("written") && f["written"].is_array()) for(auto &t : f["written"]) w += (w.empty() ? "" : ", ") + t.get<std::string>();
    return w.empty() ? "none" : w;
  }
  // finviz_picks.after_run: the hot picks feed (default off) and the check (default on)
  std::set<std::string> screened;
  ojson run_hot = ojson::array();
  void finviz_check() {
    try {
      auto feed = sipdriver::fv_switch(paths.var(), "picks"), chk = sipdriver::fv_switch(paths.var(), "check");
      if(!feed.first && !chk.first) return;
      if(osafeeds::free_mode()) { LOG.info("Finviz picks / check: the free data feeds (no Finviz Elite), skipped", "osa_sip.finviz_picks"); return; }
      if(opt.finviz_auth.empty()) { LOG.info("Finviz picks / check: no Finviz token, skipped", "osa_sip.finviz_picks"); return; }
      auto t0 = std::chrono::steady_clock::now();
      sipdriver::FvTables tables = sipdriver::fv_fetch(phase, opt.finviz_auth, chk.first);
      // the run's published rows (the internal twin of sip_candidates.csv)
      std::string internal = pick(paths.root + "/var/internal", paths.root + "/proc/internal") + "/screeners/sip/reports/";
      std::map<std::string, siprun::Row> rows;
      try { for(auto &r : sippublic::rows_from_csv(internal + "sip_candidates.csv")) rows[siprun::py_str_of(siprun::get(r, "Ticker"))] = r; } catch(...) {}
      ojson sip = sipdriver::sip_of(st);
      sipdriver::FvRules rules;
      rules.p = sip;
      for(auto &t : sip["etf_pool_3x"]) rules.etf.pool.push_back(t.get<std::string>());
      for(auto &t : sip["etf_allowlist"]) rules.etf.allowlist.push_back(t.get<std::string>());
      for(auto &t : sip["etf_denylist"]) rules.etf.denylist.push_back(t.get<std::string>());
      rules.etf.overrides = st.contains("etf_overrides") && st["etf_overrides"].is_object() ? st["etf_overrides"] : ojson::object();
      rules.etf.set_allowed(st.contains("etf_effective") ? st["etf_effective"] : ojson(nullptr), sip["etf_max_age_hours"].get<double>());
      for(auto &e : run_hot) {
        if(!e.is_object() || !e.contains("symbol") || !osafetch::truthy(e["symbol"])) continue;
        std::string rt = e.contains("rating_after") && osafetch::truthy(e["rating_after"]) ? e["rating_after"].get<std::string>()
                       : e.contains("rating") && osafetch::truthy(e["rating"]) ? e["rating"].get<std::string>() : "";
        if(rt == "down_lot" || rt == "dumped") rules.down[e["symbol"].get<std::string>()] = rt;
      }
      for(auto &kv : rows)
        for(const char *k : {"News_Hot_Rating", "News_Rating"}) {
          const siprun::json &v = siprun::get(kv.second, k);
          if(v.is_string() && (v == "down_lot" || v == "dumped") && !rules.down.count(kv.first)) rules.down[kv.first] = v.get<std::string>();
        }
      rules.held = sipdriver::held_tickers(paths.root, now.day());
      double mp = sip["finviz_picks_min_price"].get<double>();
      rules.min_price = mp >= 0 ? mp : st.value("gainers_min_price", 1.0);
      std::map<std::string, std::string> SCREENS = {{"pre", "premarket_gainers"}, {"regular", "gainers"}, {"post", "afterhours_gainers"}};
      ojson feed_out = ojson::object();
      if(feed.first) {
        // the picks clock: the run's naive ET time
        sj::picks::Naive pnow = nh::days_from_civil(now.y, (unsigned)now.mo, (unsigned)now.d) * 86400LL + now.h * 3600LL + now.mi * 60LL + now.s;
        try { feed_out = sipdriver::fv_feed(paths.root, tables.gainers, phase, rules, pnow); }
        catch(const std::exception &e) {
          feed_out = ojson::object();
          feed_out["error"] = e.what();
          LOG.warn(std::string("Finviz hot picks feed failed: ") + e.what(), "osa_sip.finviz_picks");
        }
      } else feed_out["off"] = feed.second;
      ojson state;
      if(chk.first) {
        // the lists the run published (their internal twins): day and this session's
        std::map<std::string, std::vector<std::string>> listed;
        for(auto nf : std::vector<std::pair<std::string, std::string>>{{"day", "sip_daytrade_top10.csv"}, {phase, "sip_daytrade_top10_" + phase + ".csv"}}) {
          try {
            for(auto &r : sippublic::rows_from_csv(internal + nf.second)) {
              std::string t = siprun::py_str_of(siprun::get(r, "Ticker"));
              auto &l = listed[t];
              if(std::find(l.begin(), l.end(), nf.first) == l.end()) l.push_back(nf.first);
            }
          } catch(...) {}
        }
        long long top = (long long)sip["finviz_check_top"].get<double>();
        ojson out = ojson::array();
        for(auto side : {std::string("gainer"), std::string("loser")}) {
          const auto &frame = side == "gainer" ? tables.gainers : tables.losers;
          for(size_t i = 0; i < frame.size() && (long long)i < top; i++) {
            const auto &r = frame[i];
            std::string outcome, reason;
            if(listed.count(r.ticker)) {
              std::string j;
              for(size_t k = 0; k < listed[r.ticker].size(); k++) j += (k ? " and " : "") + listed[r.ticker][k];
              outcome = "listed"; reason = "on the " + j + " list";
            } else if(rows.count(r.ticker)) {
              const siprun::Row &a = rows[r.ticker];
              const siprun::json &sc = siprun::get(a, "SIP_Score");
              std::vector<std::string> bits = {sc.is_number() && !std::isnan(sc.get<double>()) ? "SIP score " + siprun::fmtf(sc.get<double>(), 0) : "not scored"};
              for(const char *k : {"Tech_Refusal", "Tech_Reasons"}) {
                const siprun::json &v = siprun::get(a, k);
                if(v.is_string() && !sipdriver::pstrip(v.get<std::string>()).empty()) { bits.push_back(sipdriver::pstrip(v.get<std::string>()).substr(0, 120)); break; }
              }
              std::string j;
              for(size_t k = 0; k < bits.size(); k++) j += (k ? "; " : "") + bits[k];
              outcome = "analyzed-not-listed"; reason = j;
            } else if(screened.count(r.ticker)) { outcome = "screened-not-analyzed"; reason = "in our screens, below the analysis cut"; }
            else { outcome = "missed"; reason = "not in our screens"; }
            std::string why = rules.why_not(r);
            ojson row = ojson::object();
            row["side"] = side; row["rank"] = r.rank; row["ticker"] = r.ticker;
            row["change"] = sipdriver::fv_clean(r.change); row["price"] = sipdriver::fv_clean(r.price); row["volume"] = sipdriver::fv_clean(r.volume);
            row["outcome"] = outcome; row["reason"] = reason; row["tradable"] = why.empty(); row["not_tradable"] = why;
            ojson l = ojson::array();
            if(listed.count(r.ticker)) for(auto &x : listed[r.ticker]) l.push_back(x);
            row["lists"] = l;
            out.push_back(row);
          }
        }
        // record_check
        char at[24];
        snprintf(at, sizeof(at), "%04d-%02d-%02dT%02d:%02d:%02d", now.y, now.mo, now.d, now.h, now.mi, now.s);
        ojson base = ojson::object();
        base["day"] = now.day(); base["at"] = at; base["stamp"] = stamp; base["phase"] = phase;
        std::string folder = paths.root + "/screeners/sip/validation/finviz_check";
        std::error_code ec;
        fs::create_directories(folder, ec);
        std::string day_lines, learn_lines;
        for(auto &r : out) {
          ojson d = base;
          for(auto it = r.begin(); it != r.end(); ++it) d[it.key()] = it.value();
          day_lines += sipinputs::py_dumps(d) + "\n";
          ojson l = base;
          for(const char *k : {"ticker", "side", "rank", "change", "price", "volume", "outcome", "tradable"}) l[k] = r[k];
          l["label"] = r["side"] == "loser" ? "long_avoid" : (r["tradable"].get<bool>() ? "long_candidate" : "not_tradable");
          l["source"] = "finviz";
          learn_lines += sipinputs::py_dumps(l) + "\n";
        }
        auto append = [](const std::string &path, const std::string &text) {
          if(text.empty()) return;
          FILE *h = fopen(path.c_str(), "a");
          if(h) { fputs(text.c_str(), h); fclose(h); }
        };
        append(folder + "/" + stamp.substr(0, 8) + ".jsonl", day_lines);
        append(folder + "/learning.jsonl", learn_lines);
        std::string state_path = paths.runcpp() + "/finviz_check_state.json";
        ojson prev;
        if(!osafetch::read_ojson(state_path, prev) || !prev.is_object()) prev = ojson::object();
        ojson runs = prev.value("day", ojson("")) == base["day"] && prev.contains("miss_runs") && prev["miss_runs"].is_object() ? prev["miss_runs"] : ojson::object();
        ojson missing = ojson::array(), nruns = ojson::object();
        for(auto &r : out)
          if(r["side"] == "gainer" && r["rank"].get<long long>() <= 10 && r["tradable"].get<bool>() && r["outcome"] != "listed") missing.push_back(r["ticker"]);
        for(auto &t : missing) {
          std::string k = t.get<std::string>();
          nruns[k] = (long long)(runs.contains(k) && runs[k].is_number() ? runs[k].get<double>() : 0) + 1;
        }
        ojson counts = ojson::object();
        for(auto &r : out) {
          std::string sd = r["side"].get<std::string>();
          if(!counts.contains(sd)) { counts[sd] = ojson::object(); for(const char *o : {"listed", "analyzed-not-listed", "screened-not-analyzed", "missed"}) counts[sd][o] = 0; }
          counts[sd][r["outcome"].get<std::string>()] = counts[sd][r["outcome"].get<std::string>()].get<long long>() + 1;
        }
        std::vector<std::string> warn;
        for(auto it = nruns.begin(); it != nruns.end(); ++it) if(it.value().get<long long>() >= 2) warn.push_back(it.key());
        std::sort(warn.begin(), warn.end());
        state = base;
        state["counts"] = counts; state["missing_top10"] = missing; state["miss_runs"] = nruns;
        state["warn"] = ojson::array();
        for(auto &w : warn) state["warn"].push_back(w);
        state["requests"] = tables.requests;
        state["errors"] = ojson::array();
        for(auto &e : tables.errors) state["errors"].push_back(e);
        state["feed"] = feed_out;
        spit(state_path, sipinputs::py_dumps(state, 1) + "\n");
      }
      std::string errs;
      for(auto &e : tables.errors) errs += (errs.empty() ? "" : "; ") + e;
      std::string counts_text;
      if(state.is_object() && state.contains("counts")) {
        counts_text = "{";
        bool f1 = true;
        for(auto it = state["counts"].begin(); it != state["counts"].end(); ++it) {
          counts_text += std::string(f1 ? "" : ", ") + "'" + it.key() + "': {";
          bool f2 = true;
          for(auto jt = it.value().begin(); jt != it.value().end(); ++jt) { counts_text += std::string(f2 ? "" : ", ") + "'" + jt.key() + "': " + jt.value().dump(); f2 = false; }
          counts_text += "}";
          f1 = false;
        }
        counts_text += "}";
        std::string miss;
        for(auto &t : state["missing_top10"]) miss += (miss.empty() ? "" : ", ") + t.get<std::string>();
        counts_text = "; check " + counts_text + ", not listed (tradable top 10): " + (miss.empty() ? "-" : miss);
      }
      LOG.info(fmt("Finviz %s: %d request(s) in %.1f s", SCREENS[phase].c_str(), tables.requests,
                   std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count()) + (errs.empty() ? "" : " (" + errs + ")") +
               "; feed " + (feed.first ? feed_written(feed_out) : "off (" + feed.second + ")") + counts_text, "osa_sip.finviz_picks");
    } catch(const std::exception &e) {
      LOG.warn(std::string("Finviz picks / check failed: ") + e.what(), "osa_sip.finviz_picks");
    }
  }

  void record() {
    rec["time"] = now.iso_seconds();
    std::string f = paths.runcpp() + "/production.jsonl";
    std::error_code ec;
    fs::create_directories(paths.runcpp(), ec);
    FILE *h = fopen(f.c_str(), "a");
    if(!h) { LOG.warn("production record not written: " + f); return; }
    fputs((sipinputs::py_dumps(rec) + "\n").c_str(), h);
    fclose(h);
  }

  // the driver's work folders: the newest 20 kept
  void prune_work() {
    std::string root = paths.runcpp() + "/driver";
    std::vector<std::string> d;
    std::error_code ec;
    for(auto &e : fs::directory_iterator(root, ec)) if(e.is_directory()) d.push_back(e.path().string());
    std::sort(d.begin(), d.end());
    for(size_t i = 0; i + 20 < d.size(); i++) fs::remove_all(d[i], ec);
  }
};

int usage(const std::string &why) {
  std::cerr << "usage: osa_sip_driver [--print-settings] [--offline DIR] [the analyzer's options] [TICKER ...]\n"
               "       osa_sip_driver --finviz-picks-run [--feed on|off] [--check on|off] [the analyzer's options]\n"
               "       osa_sip_driver --finviz-picks-replay [--day YYYYMMDD] [--from HHMM] [--to HHMM] [--work DIR] [--no-lists] [--json]\n";
  if(!why.empty()) std::cerr << "error: " << why << "\n";
  return EXIT_USAGE;
}

}  // namespace

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);         // the run's market clock, as the Python run's
  tzset();
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);
  Run run;
  // the repo: OSA_REPO, else two folders above the binary (<repo>/cpp/bin/osa_sip_driver)
  std::error_code ec;
  fs::path exe = fs::canonical("/proc/self/exe", ec);
  run.bin = exe.parent_path().string();
  run.repo = env_or("OSA_REPO", exe.parent_path().parent_path().parent_path().string());
  std::vector<std::string> args;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--print-settings") run.print_settings = true;
    else if(a == "--finviz-picks-run") run.fv_run = "run";
    else if(a == "--finviz-picks-replay") run.fv_run = "replay";
    else if(run.fv_run == "replay" && (a == "--day" || a == "--from" || a == "--to" || a == "--work") && i + 1 < argc) {
      std::string v = argv[++i];
      if(a == "--work") run.rp_work = v;
      else if(a == "--day") { if(v.size() != 8 || v.find_first_not_of("0123456789") != std::string::npos) return usage("--day YYYYMMDD"); run.rp_day = v; }
      else { if(v.size() != 4 || v.find_first_not_of("0123456789") != std::string::npos) return usage(a + " HHMM"); (a == "--from" ? run.rp_from : run.rp_to) = v; }
    }
    else if(run.fv_run == "replay" && a == "--no-lists") run.rp_lists = false;
    else if(run.fv_run == "replay" && a == "--json") run.rp_json = true;
    else if((a == "--feed" || a == "--check") && i + 1 < argc) {           // with --finviz-picks-run: on | off
      std::string v = argv[++i];
      if(v != "on" && v != "off") return usage(a + " on|off");
      setenv(a == "--feed" ? "OSA_FINVIZ_PICKS" : "OSA_FINVIZ_CHECK", v.c_str(), 1);
    }
    else if(a == "--offline" && i + 1 < argc) run.offline = argv[++i];
    else if(a == "--shadow-of" && i + 1 < argc) run.shadow_of = argv[++i];
    else if(a == "--screens-from" && i + 1 < argc) run.screens_from = argv[++i];
    else if(a == "--public-only" && i + 2 < argc) {          // the public pages of a reports folder (tests)
      std::string rep = argv[i + 1], status = argv[i + 2];
      sippublic::log_fn = [](const std::string &lv, const std::string &m) { std::cerr << lv << " " << m << "\n"; };
      auto a1 = sippublic::write_from_csv(rep, status);
      auto a2 = sippublic::write_report_pages(rep, status);
      for(auto &x : a1) std::cout << x << "\n";
      for(auto &x : a2) std::cout << x << "\n";
      return EXIT_OK;
    }
    else if(a == "--help" || a == "-h") return usage("");
    else args.push_back(a);
  }
  run.opt = sipdriver::parse_options(args, run.repo);
  if(!run.opt.error.empty()) return usage(run.opt.error);
  if(run.opt.finviz_auth.empty()) run.opt.finviz_auth = env_or("FINVIZ_AUTH_TOKEN");
  run.st = run.opt.settings;
  run.tickers = run.opt.tickers;
  if(run.offline.empty() && run.shadow_of.empty() && run.st.value("source", "auto") == "none" && run.tickers.empty())
    return usage("--source none needs ticker symbols or --tickers-file");          // cli.main
  run.paths.root = !run.opt.data_dir.empty() ? run.opt.data_dir : env_or("OSA_DATA", env_or("OSAdata", env_or("HOME") + "/osa_data"));
  if(!run.offline.empty()) {
    // the recorded run: its time, settings (with every record) and tickers
    sipdriver::ojson meta;
    if(!osafetch::read_ojson(run.offline + "/offline.json", meta) || !meta.is_object()) return usage("no offline.json in " + run.offline);
    double ep = meta.value("now_epoch", 0.0);
    run.now = sipdriver::now_from_epoch(ep);
    if(meta.contains("settings")) run.st = meta["settings"];
    run.tickers.clear();
    for(auto &t : meta.value("tickers", sipdriver::ojson::array())) run.tickers.push_back(t.get<std::string>());
    meta.erase("settings"); meta.erase("tickers"); meta.erase("now_epoch");
    spit(run.offline + "/offline.json.used", sipinputs::py_dumps(meta));
  } else if(!run.shadow_of.empty()) {
    // the production run's own time (its meta.json now_ns: the epoch it ran at; now_wall_ns is the naive ET clock)
    sipdriver::ojson pm;
    if(!osafetch::read_ojson(run.shadow_of + "/inputs/meta.json", pm) || !pm.is_object() || !pm.contains("now_ns"))
      return usage("--shadow-of: no inputs/meta.json in " + run.shadow_of);
    run.now = sipdriver::now_from_epoch(pm["now_ns"].get<double>() / 1e9);
  } else if(!run.opt.now_for_tests.empty()) {
    if(!sipdriver::now_from_iso(run.opt.now_for_tests, run.now)) return usage("--now-for-tests needs an ISO time");
  } else {
    run.now = sipdriver::now_from_epoch(std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count());
  }
  if(run.fv_run == "replay") {
    if(run.rp_day.empty()) run.rp_day = run.now.stamp().substr(0, 8);        // today
    return run.finviz_picks_replay();
  }
  if(!run.fv_run.empty()) return run.finviz_picks_run();
  if(run.print_settings) {
    LOG.console = false;
    run.records();
    std::cout << sipinputs::py_dumps(run.st, 1) << "\n";
    return EXIT_OK;
  }
  // 1. the run lock
  std::string lockdir = run.paths.sip();
  fs::create_directories(lockdir, ec);
  int fd = ::open((lockdir + "/.osa_sip.lock").c_str(), O_RDWR | O_CREAT, 0644);
  if(fd < 0 || flock(fd, LOCK_EX | LOCK_NB) != 0) {
    LOG.open(run.paths.logs(), sipdriver::now_from_epoch((double)time(nullptr)).stamp());
    LOG.error("another SIP run is in progress in " + run.paths.root, "osa_sip");
    return EXIT_BUSY;
  }
  if(ftruncate(fd, 0) == 0) { std::string pid = std::to_string(getpid()); if(write(fd, pid.c_str(), pid.size()) < 0) {} }
  int rc;
  try {
    rc = run.go();
  } catch(const Cancelled &e) {
    LOG.warn(std::string("run stopped: ") + e.what() + "; nothing written", "osa_sip");
    rc = EXIT_CANCELLED;
  } catch(const std::exception &e) {
    LOG.error(std::string("run failed: ") + e.what(), "osa_sip");
    rc = EXIT_FAILED;
  }
  close(fd);
  return rc;
}
