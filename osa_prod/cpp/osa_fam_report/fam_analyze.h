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

// fam_analyze.h: the OSA FAM standalone analyzer in C++ (osa_public python/osa_fam/osa_fam_analyzer.py: cli.main and
// pipeline.run; the Python is the development version and the reference): score each company given (fetch + report,
// nothing from the fundamentals cache), write its report and CSV files under <data>/fam/<TICKER>, then the
// fundamentals summary (merged with earlier runs unless --replace-summary). ETFs and funds are skipped (and their
// latest report retired to the archive folder) unless --include-etfs. The company reads are fam_fund.h's Reader
// (cpp/bin/osa_ticker_reader, python/osa_yahoo/ticker_serve.py as the yfinance backup; OSA_FAM_REPLAY /
// OSA_FAM_SOURCES_REPLAY answer from recorded files: the tests); the pages are fam_report.h's.
//
//   osa_fam_report analyze [TICKER ...] [-f FILE]... [--watchlists] [--data-dir DIR] [--min-coverage X]
//                          [--replace-summary] [--retries N] [--retry-wait S] [--request-delay S] [--keep-runs N]
//                          [--log-level LEVEL] [--include-etfs] [--no-split-calendar] [--version]
//   (--finviz-auth is refused: the token comes from FINVIZ_AUTH_TOKEN only, never argv)
//   test hook: --now 'YYYY-MM-DD HH:MM:SS' (the run's time)
// Exit: 0 all tickers done, 2 some failed, 1 all failed, 3 another run is in progress, 64 bad arguments.
//
// NOTICE: Rules based estimate from public company data. It is not financial advice.

#ifndef OSA_FAM_ANALYZE_H
#define OSA_FAM_ANALYZE_H

#include <sys/file.h>
#include <fcntl.h>
#include <unistd.h>

#include <ctime>
#include <fstream>
#include <regex>

#include "fam_fund.h"
#include "fam_report.h"
#include "hold_cli.h"

namespace famanalyze {

using hold::J;
namespace fs = std::filesystem;

constexpr int EXIT_OK = 0, EXIT_FAILED = 1, EXIT_PARTIAL = 2, EXIT_BUSY = 3, EXIT_USAGE = 64;

inline const char *USAGE =
    "usage: osa_fam_analyzer.py [-h] [-f TICKERS_FILE] [--watchlists] [--data-dir DATA_DIR] [--min-coverage MIN_COVERAGE]\n"
    "                           [--replace-summary] [--retries RETRIES] [--retry-wait RETRY_WAIT] [--request-delay SECONDS]\n"
    "                           [--keep-runs KEEP_RUNS] [--log-level {DEBUG,INFO,WARNING,ERROR}] [--finviz-auth TOKEN]\n"
    "                           [--include-etfs] [--no-split-calendar] [--version]\n"
    "                           [tickers ...]\n";

// cli.main's own checks: the usage, then "error: ..."; argparse's (bad options): the usage, then "<prog>: error: ..."
inline int usage(const std::string &why) {
  std::cerr << USAGE;
  if(!why.empty()) std::cerr << "error: " << why << "\n";
  return EXIT_USAGE;
}
inline int parse_error(const std::string &why) {
  std::cerr << USAGE << "osa_fam_analyzer.py: error: " << why << "\n";
  return EXIT_USAGE;
}

// config.normalize_ticker: upper case, ^[A-Z0-9][A-Z0-9.\-=^]{0,19}$
inline std::optional<std::string> normalize_ticker(const std::string &text) {
  std::string s = holdcli::strip(text);
  for(auto &c : s) c = (char)std::toupper((unsigned char)c);
  static const std::regex re("^[A-Z0-9][A-Z0-9.\\-=^]{0,19}$");
  if(!std::regex_match(s, re)) return std::nullopt;
  return s;
}

// Python repr of a str (the ValueError text: invalid ticker symbol: 'x')
inline std::string py_repr_str(const std::string &s) {
  char q = s.find('\'') != std::string::npos && s.find('"') == std::string::npos ? '"' : '\'';
  std::string o(1, q);
  for(unsigned char c : s) {
    if(c == '\\') o += "\\\\";
    else if(c == (unsigned char)q) { o += '\\'; o += (char)c; }
    else if(c == '\n') o += "\\n";
    else if(c == '\t') o += "\\t";
    else if(c == '\r') o += "\\r";
    else if(c < 0x20 || c == 0x7f) { char b[8]; snprintf(b, sizeof b, "\\x%02x", c); o += b; }
    else o += (char)c;
  }
  return o + q;
}

// the run's log (logsetup.setup_logging): logs/osa_fam.log (every run), logs/osa_fam_run_<stamp>.log (this run), the
// console at --log-level; '%(asctime)s %(levelname)-7s [%(name)s] %(message)s'
struct Logger {
  std::ofstream all, run;
  std::string level = "INFO";
  bool ready = false;                    // before setup_logging (the watch lists): Python's last resort handler
  void out(const std::string &lv, const std::string &who, const std::string &m) {
    if(!ready) { if(lv == "WARNING" || lv == "ERROR") std::cerr << m << "\n" << std::flush; return; }
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
    char lb[16];
    snprintf(lb, sizeof lb, "%-7s", lv.c_str());
    std::string line = std::string(b) + " " + lb + " [" + who + "] " + m + "\n";
    if(all) all << line << std::flush;
    if(run) run << line << std::flush;
    static const std::map<std::string, int> R = {{"DEBUG", 10}, {"INFO", 20}, {"WARNING", 30}, {"ERROR", 40}};
    auto a = R.find(lv), c = R.find(level);
    if(a != R.end() && c != R.end() && a->second < c->second) return;
    std::cerr << line << std::flush;
  }
};

// watchlists.py (the analyzer's own rules): every .txt under <data>/profiles/*/watchlists (an 'archive' folder below
// watchlists skipped), a "# PROC:NO" line skips the file, # starts a comment, words split on spaces and commas,
// invalid symbols skipped with a warning
inline std::vector<std::string> read_watchlist(const fs::path &path, Logger &lg, bool *ok = nullptr) {
  std::string text;
  if(!hold::read_file(path.string(), text)) { if(ok) *ok = false; return {}; }
  if(ok) *ok = true;
  std::string t2;
  for(char c : text) if(c != '\r') t2 += c;
  std::vector<std::string> lines;
  {
    std::istringstream ss(t2);
    std::string line;
    while(std::getline(ss, line)) lines.push_back(line);
  }
  for(auto &line : lines) {
    std::string u;
    for(char c : holdcli::strip(line)) if(c != ' ') u += (char)std::toupper((unsigned char)c);
    if(u == "#PROC:NO") { lg.out("INFO", "osa_fam.watchlists", path.string() + ": # PROC:NO, skipped"); return {}; }
  }
  std::vector<std::string> out;
  for(auto &line : lines) {
    std::string body = line.substr(0, line.find('#'));
    for(auto &c : body) if(c == ',') c = ' ';
    std::istringstream ws(body);
    std::string w;
    while(ws >> w) {
      auto t = normalize_ticker(w);
      if(!t) { lg.out("WARNING", "osa_fam.watchlists", path.string() + ": skipping invalid ticker " + py_repr_str(w)); continue; }
      out.push_back(*t);
    }
  }
  return out;
}

inline std::vector<std::string> watchlist_tickers(const fs::path &profiles, Logger &lg) {
  std::vector<fs::path> files;
  std::error_code ec;
  if(fs::is_directory(profiles, ec))
    for(auto &u : fs::directory_iterator(profiles, ec)) {
      fs::path wl = u.path() / "watchlists";
      if(!u.is_directory() || !fs::is_directory(wl, ec)) continue;
      for(auto &e : fs::recursive_directory_iterator(wl, ec)) {
        if(!e.is_regular_file() || e.path().extension() != ".txt") continue;
        fs::path rel = e.path().lexically_relative(profiles);
        std::vector<std::string> parts;
        for(auto &x : rel) parts.push_back(x.string());
        bool arch = false;
        for(size_t i = 2; i + 1 < parts.size(); i++) if(parts[i] == "archive") arch = true;
        if(!arch) files.push_back(e.path());
      }
    }
  std::sort(files.begin(), files.end());
  std::vector<std::string> out;
  for(auto &f : files)
    for(auto &t : read_watchlist(f, lg)) if(std::find(out.begin(), out.end(), t) == out.end()) out.push_back(t);
  return out;
}

// pipeline.retire_fund: the latest pages of a ticker that is a fund move to its archive folder
inline void retire_fund(const famr::Paths &p, const std::string &symbol) {
  std::string name = tam::ticker_dir_name(symbol);
  fs::path folder = p.ticker(symbol);
  std::error_code ec;
  for(auto page : {folder / (name + ".html"), folder / (name + ".inc.html")})
    if(fs::exists(page, ec)) {
      fs::create_directories(folder / "archive", ec);
      fs::rename(page, folder / "archive" / page.filename(), ec);
    }
}

// pipeline.merge_summary's earlier rows: the old summary's tickers not in this run whose report still exists (funds
// dropped unless include_etfs); then this run's rows. A damaged summary starts a new one (warning).
inline std::vector<J> merge_input(const famr::Paths &p, const std::vector<J> &rows, bool replace, bool include_etfs, Logger &lg) {
  std::vector<J> out;
  fs::path path = p.summary() / "fam_summary.csv";
  std::error_code ec;
  if(!replace && fs::exists(path, ec)) {
    try {
      std::string text;
      if(!hold::read_file(path.string(), text)) throw std::runtime_error("cannot read the file");
      tam::Frame old = tam::read_csv(text, {"Ticker"});
      if(old.index("Ticker") < 0) throw std::runtime_error("KeyError: 'Ticker'");
      std::set<std::string> now;
      for(auto &r : rows) now.insert(hold::py_str(r["Ticker"]));
      for(auto &r : old.rows) {
        std::string t = hold::py_str(hold::jget(r, "Ticker"));
        if(now.count(t)) continue;
        if(!fs::exists(p.ticker(t) / (tam::ticker_dir_name(t) + ".html"), ec)) continue;
        if(!include_etfs && hold::famfund::is_fund(r)) continue;
        out.push_back(r);
      }
    } catch(const std::exception &e) {
      out.clear();
      lg.out("WARNING", "osa_fam.pipeline", "could not read " + path.string() + " (" + e.what() + "), starting a new summary");
    }
  }
  for(auto &r : rows) out.push_back(r);
  return out;
}

inline int analyze(int argc, char **argv) {
  std::vector<std::string> words, files;
  bool watch = false, replace = false, include_etfs = false, no_split = false;
  std::string data_dir, level = "INFO", now_text;
  double min_coverage = 0.5, retry_wait = 2.0, request_delay = 2.0;
  int retries = 3, keep_runs = 10;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::optional<std::string> { if(i + 1 >= argc) return std::nullopt; return std::string(argv[++i]); };
    std::optional<std::string> v;
    auto need = [&]() -> bool { v = val(); return v.has_value(); };
    if(a == "-f" || a == "--tickers-file") { if(!need()) return parse_error("argument -f/--tickers-file: expected one argument"); files.push_back(*v); }
    else if(a == "--watchlists") watch = true;
    else if(a == "--data-dir") { if(!need()) return parse_error("argument --data-dir: expected one argument"); data_dir = *v; }
    else if(a == "--min-coverage" || a == "--retry-wait" || a == "--request-delay") {
      if(!need()) return parse_error("argument " + a + ": expected one argument");
      auto x = holdcli::py_float(*v);
      if(!x) return parse_error("argument " + a + ": invalid float value: '" + *v + "'");
      (a == "--min-coverage" ? min_coverage : a == "--retry-wait" ? retry_wait : request_delay) = *x;
    }
    else if(a == "--retries" || a == "--keep-runs") {
      if(!need()) return parse_error("argument " + a + ": expected one argument");
      auto x = holdcli::py_int(*v);
      if(!x || *x < INT32_MIN || *x > INT32_MAX) return parse_error("argument " + a + ": invalid int value: '" + *v + "'");
      (a == "--retries" ? retries : keep_runs) = (int)*x;
    }
    else if(a == "--replace-summary") replace = true;
    else if(a == "--log-level") {
      if(!need()) return parse_error("argument --log-level: expected one argument");
      level = *v;
      // argparse (Python 3.12+): the choices without quotes
      if(holdcli::check_choice(a, level, holdcli::log_levels()) != "") return parse_error("argument --log-level: invalid choice: '" + level + "' (choose from DEBUG, INFO, WARNING, ERROR)");
    }
    // a token on the command line shows in ps and /proc/<pid>/cmdline: PROD takes it from FINVIZ_AUTH_TOKEN only
    // (osa_keys.sh finviz; security review S5); the usage keeps the option for parity with the Python
    // (also --finviz-auth=TOKEN, which would otherwise come back in the "unrecognized arguments" error text)
    else if(a == "--finviz-auth" || a.rfind("--finviz-auth=", 0) == 0) return parse_error("argument --finviz-auth: not taken on the command line (it shows in ps): set FINVIZ_AUTH_TOKEN (osa_keys.sh finviz)");
    else if(a == "--include-etfs") include_etfs = true;
    else if(a == "--no-split-calendar") no_split = true;
    else if(a == "--now") { if(!need()) return parse_error("argument --now: expected one argument"); now_text = *v; }
    else if(a == "--version") { std::cout << "osa_fam_analyzer.py " << holdcli::VERSION << "\n"; return EXIT_OK; }
    else if(a == "-h" || a == "--help") { std::cout << USAGE; return EXIT_OK; }
    else if(!a.empty() && a[0] != '-') words.push_back(a);
    else return parse_error("unrecognized arguments: " + a);
  }
  if(data_dir.empty()) {
    const char *e = std::getenv("OSA_DATA");
    if(!e || !*e) e = std::getenv("OSAdata");
    const char *h = std::getenv("HOME");
    data_dir = e && *e ? e : std::string(h ? h : "") + "/osa_data";
  }
  famr::Paths paths{fs::path(data_dir)};
  Logger lg;
  lg.level = level;
  // the tickers: the words, the files, the watch lists (cli.main: ValueError / OSError = usage)
  std::vector<std::string> tickers;
  for(auto &w : words) {
    auto t = normalize_ticker(w);
    if(!t) return usage("invalid ticker symbol: " + py_repr_str(w));
    tickers.push_back(*t);
  }
  for(auto &f : files) {
    bool ok;
    auto got = read_watchlist(f, lg, &ok);
    if(!ok) return usage("[Errno 2] No such file or directory: " + py_repr_str(f));
    tickers.insert(tickers.end(), got.begin(), got.end());
  }
  if(watch) { auto got = watchlist_tickers(paths.root / "profiles", lg); tickers.insert(tickers.end(), got.begin(), got.end()); }
  {
    std::vector<std::string> once;
    for(auto &t : tickers) if(std::find(once.begin(), once.end(), t) == once.end()) once.push_back(t);
    tickers = once;
  }
  if(request_delay < 0) return usage("--request-delay cannot be negative");
  if(tickers.empty()) return usage("give ticker symbols, --tickers-file or --watchlists (with tickers in them)");
  // the Finviz token: FINVIZ_AUTH_TOKEN from the environment only (never argv)

  // the run's time: FILE_STAMP_FORMAT / TIMESTAMP_FORMAT
  std::string generated;
  if(!now_text.empty()) generated = now_text.substr(0, 19);
  else {
    time_t t = time(nullptr);
    struct tm l;
    localtime_r(&t, &l);
    char b[32];
    strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
    generated = b;
  }
  if(generated.size() != 19) return usage("--now 'YYYY-MM-DD HH:MM:SS'");
  std::string stamp = generated.substr(0, 4) + generated.substr(5, 2) + generated.substr(8, 2) + "_" + generated.substr(11, 2) + generated.substr(14, 2) + generated.substr(17, 2);
  std::error_code ec;
  fs::path logs = paths.root / "logs";
  fs::create_directories(logs, ec);
  lg.all.open(logs / "osa_fam.log", std::ios::app);
  fs::path run_log = logs / ("osa_fam_run_" + stamp + ".log");
  lg.run.open(run_log, std::ios::app);
  lg.ready = true;
  lg.out("INFO", "osa_fam", std::string("OSA FAM ") + holdcli::VERSION + ", log " + run_log.string());

  // storage.run_lock: fam/.osa_fam.lock
  fs::create_directories(paths.fam(), ec);
  int lock = ::open((paths.fam() / ".osa_fam.lock").c_str(), O_RDWR | O_CREAT, 0644);
  if(lock < 0 || flock(lock, LOCK_EX | LOCK_NB) != 0) { lg.out("ERROR", "osa_fam", "another FAM run is in progress in " + paths.fam().string()); return EXIT_BUSY; }
  if(ftruncate(lock, 0) == 0) { std::string pid = std::to_string(getpid()); if(write(lock, pid.data(), pid.size()) < 0) {} }

  // pipeline.run
  for(auto d : {logs, paths.summary(), paths.css()}) fs::create_directories(d, ec);
  hold::atomic_write(paths.css() / famr::CSS_FILE, famr::stylesheet_text());
  lg.out("INFO", "osa_fam.pipeline", "run " + stamp + ": " + std::to_string(tickers.size()) + " tickers, data in " + paths.fam().string());
  hold::famfund::Reader reader;
  reader.retries = retries; reader.retry_wait = retry_wait; reader.request_delay = request_delay;
  reader.min_coverage = min_coverage; reader.include_etfs = include_etfs; reader.use_split_calendar = !no_split;
  const char *pyv = std::getenv("OSA_PYTHON");
  reader.py = pyv && *pyv ? pyv : "python3";
  reader.log = [&](const std::string &lv, const std::string &who, const std::string &m) { lg.out(lv, who, m); };
  hold::famfund::Day today = hold::famfund::day_of_ymd(std::stoi(generated.substr(0, 4)), std::stoi(generated.substr(5, 2)), std::stoi(generated.substr(8, 2)));
  reader.load_sources(today);
  std::vector<J> rows;
  std::vector<std::pair<std::string, std::string>> failed, skipped;
  for(auto &sym : tickers) {
    try {
      J got = reader.company(sym, today, generated);
      J row = famr::write_company(got["row"], got["checks"], got["signals"], paths, keep_runs, stamp);
      std::string tox = hold::py_str(hold::jget(row, "Toxic_Status"));
      bool has_tox = hold::famfund::truthy_v(hold::jget(row, "Toxic_Status"));
      lg.out("INFO", "osa_fam.ticker", sym + ": FAM score " + hold::py_str(hold::jget(row, "FAM_Score")) + " (" + hold::py_str(hold::jget(row, "FAM_Rating")) + ")" +
                                       (has_tox ? ", " + tox + ": " + hold::py_str(hold::jget(row, "Toxic_Reasons")) : ""));
      rows.push_back(row);
    } catch(const hold::famfund::Skipped &) {
      skipped.push_back({sym, "ETF or fund"});
      retire_fund(paths, sym);
      lg.out("INFO", "osa_fam.pipeline", sym + ": skipped - ETF or fund");
    } catch(const hold::famfund::NoProfile &e) {
      failed.push_back({sym, e.what()});
      lg.out("ERROR", "osa_fam.pipeline", sym + ": skipped - " + e.what());
    } catch(const hold::YahooServe::YahooError &e) {
      if(e.type == "DataError") { failed.push_back({sym, e.what()}); lg.out("ERROR", "osa_fam.pipeline", sym + ": skipped - " + e.what()); }
      else { failed.push_back({sym, e.type + ": " + e.what()}); lg.out("ERROR", "osa_fam.pipeline", sym + ": failed"); }
    } catch(const std::exception &e) {
      failed.push_back({sym, std::string("Exception: ") + e.what()});
      lg.out("ERROR", "osa_fam.pipeline", sym + ": failed");
    }
  }
  reader.stop();
  fs::path summary_html;
  if(!rows.empty()) {
    std::vector<J> merged = merge_input(paths, rows, replace, include_etfs, lg);
    famr::write_summary(paths, rows, stamp, generated, keep_runs, &merged);
    summary_html = paths.summary() / "fam_summary.html";
    std::vector<J> sorted = rows;
    auto key = [](const J &r) { const J &v = hold::jget(r, "FAM_Score"); double x = v.is_number() ? v.get<double>() : NAN; return std::isnan(x) ? 1.0 : -x; };
    std::stable_sort(sorted.begin(), sorted.end(), [&](const J &a, const J &b) { return key(a) < key(b); });
    for(auto &r : sorted) {
      const J &v = hold::jget(r, "FAM_Score");
      char b[96];
      snprintf(b, sizeof b, "  %-8s FAM %5.1f ", hold::py_str(hold::jget(r, "Ticker")).c_str(), v.is_number() ? v.get<double>() : NAN);
      lg.out("INFO", "osa_fam.pipeline", std::string(b) + hold::py_str(hold::jget(r, "FAM_Rating")));
    }
  }
  std::vector<std::string> toxic;
  for(auto &r : rows) if(hold::py_str(hold::jget(r, "FAM_Rating")) == "Toxic") toxic.push_back(hold::py_str(r["Ticker"]));
  auto join = [](const std::vector<std::string> &v) { std::string s; for(auto &x : v) s += (s.empty() ? "" : ", ") + x; return s; };
  std::vector<std::string> fnames;
  for(auto &f : failed) fnames.push_back(f.first);
  lg.out("INFO", "osa_fam.pipeline", "run " + stamp + " finished: " + std::to_string(rows.size()) + " ok, " + std::to_string(failed.size()) + " failed" +
                                     (failed.empty() ? "" : " (" + join(fnames) + ")") + ", " + std::to_string(skipped.size()) + " ETFs/funds skipped, " +
                                     std::to_string(toxic.size()) + " toxic" + (toxic.empty() ? "" : " (" + join(toxic) + ")"));
  // prune_run_logs: the newest max(keep_runs * 10, 30) osa_fam_run_*.log
  {
    std::vector<fs::path> runs;
    for(auto &e : fs::directory_iterator(logs, ec)) { std::string n = e.path().filename().string(); if(n.rfind("osa_fam_run_", 0) == 0 && e.path().extension() == ".log") runs.push_back(e.path()); }
    std::sort(runs.begin(), runs.end());
    size_t keep = (size_t)std::max(keep_runs * 10, 30);
    if(runs.size() > keep) for(size_t i = 0; i < runs.size() - keep; i++) fs::remove(runs[i], ec);
  }
  if(rows.empty()) return !skipped.empty() && failed.empty() ? EXIT_OK : EXIT_FAILED;
  lg.out("INFO", "osa_fam", "summary page: " + summary_html.string());
  return failed.empty() ? EXIT_OK : EXIT_PARTIAL;
}

}  // namespace famanalyze

#endif
