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

// osa_tam_report: the OSA TAM detailed reports in C++ (osa_public python/osa_tam: osa_tam_analyzer.py and
// osa_tam_watchlist_report.py; the Python stays the development version and the reference).
// automate/osa_tam_watchlists.sh runs it.
//
//   osa_tam_report analyze [TICKER ...] [--tickers-file FILE] [--data-dir DIR] [--interval 1d|1wk|1h|30m|15m|5m]
//                  [--period P] [--adx-threshold X] [--score-threshold N] [--confirm-bars N] [--fresh-bars N]
//                  [--horizon N] [--plot-bars N] [--option-days N] [--max-expirations N] [--unusual-volume N]
//                  [--bullish-pc X] [--bearish-pc X] [--near-days N] [--rate X] [--news-days N] [--analyst-days N]
//                  [--keep-runs N] [--request-delay S] [--retries N] [--retry-wait S] [--pause S] [--replace-summary]
//                  [--no-charts] [--log-level DEBUG|INFO|WARNING|ERROR] [--site-url URL] [--version]
//                  [--now "YYYY-MM-DD HH:MM:SS"]
//        every ticker's trend, forecast, options, gamma and short squeeze checks, its CSV files and report page, the
//        all-stocks summary (osa_tam_analyzer.py, the same options and defaults), all in C++ (tam_data.h); only the
//        raw Yahoo reads are yfinance, python/osa_yahoo/ticker_serve.py (one child for the run). The run lock is
//        <data dir>/.osa_tam.lock (storage.run_lock)
//        exit: 0 all tickers done, 2 some failed, 1 all failed, 3 another run is in progress, 64 bad arguments
//
//   osa_tam_report watchlists --manifest FILE [--run-info TEXT] [--data-dir DIR] [--now "YYYY-MM-DD HH:MM:SS"]
//        every watch list report of the manifest (<report .html> TAB <name> TAB <tickers>) and one index page per
//        reports folder, from all_stocks/summary_reports/all_stocks_summary.csv
//   osa_tam_report watchlists --name NAME --output PAGE.html [TICKER ...] [-f FILE] [--data-dir DIR] [--now ...]
//        one watch list's report (osa_tam_watchlist_report.py without --manifest)
// Exit codes: 0 written, 1 no all-stocks summary yet, 2 some pages failed, 64 usage error.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#include <charconv>
#include <ctime>
#include <iostream>

#include <sys/file.h>

#include "tam_data.h"
#include "hold_cli.h"

namespace fs = std::filesystem;
using hold::J;
using hold::fixed;
using hold::num;

// repr(float) (osa_sip_run/sip_run_csv.h py_repr)
static std::string repr_float(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);
  bool neg = s[0] == '-';
  if(neg) s.erase(0, 1);
  size_t e = s.find('e');
  std::string mant = s.substr(0, e);
  int exp = std::stoi(s.substr(e + 1));
  std::string digits;
  for(char ch : mant) if(ch != '.') digits += ch;
  std::string out;
  if(exp >= -4 && exp < 16) {
    if(exp >= 0) {
      if((int)digits.size() <= exp + 1) out = digits + std::string((size_t)(exp + 1 - (int)digits.size()), '0') + ".0";
      else out = digits.substr(0, (size_t)exp + 1) + "." + digits.substr((size_t)exp + 1);
    } else out = "0." + std::string((size_t)(-exp - 1), '0') + digits;
  } else {
    out = digits.substr(0, 1);
    if(digits.size() > 1) out += "." + digits.substr(1);
    char eb[16];
    snprintf(eb, sizeof(eb), "e%c%02d", exp < 0 ? '-' : '+', std::abs(exp));
    out += eb;
  }
  return neg ? "-" + out : out;
}
std::string sipinputs::py_float_repr(double x) { return repr_float(x); }

static int usage(const char *why) {
  std::cerr << "usage: osa_tam_report analyze [TICKER ...] [--tickers-file FILE] [--data-dir DIR] [--interval I] [--period P] [tuning options]\n"
               "                      [--keep-runs N] [--request-delay S] [--retries N] [--retry-wait S] [--pause S] [--replace-summary]\n"
               "                      [--no-charts] [--log-level LEVEL] [--site-url URL] [--version] [--now ...]\n";
  std::cerr << "       osa_tam_report watchlists --manifest FILE [--run-info TEXT] [--data-dir DIR] [--now \"YYYY-MM-DD HH:MM:SS\"]\n";
  std::cerr << "       osa_tam_report watchlists --name NAME --output PAGE.html [TICKER ...] [-f FILE] [--data-dir DIR] [--now ...]\n";
  if(why) std::cerr << "error: " << why << "\n";
  return 64;
}

static std::string now_text() {
  time_t t = time(nullptr);
  struct tm lt;
  localtime_r(&t, &lt);
  char b[32];
  strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &lt);
  return b;
}

// the words of a tickers file: '#' starts a comment, commas or white space between the symbols
static void file_words(const std::string &text, std::vector<std::string> &words) {
  std::istringstream in(text);
  std::string line;
  while(std::getline(in, line)) {
    line = line.substr(0, line.find('#'));
    std::replace(line.begin(), line.end(), ',', ' ');
    std::istringstream ws(line);
    std::string w;
    while(ws >> w) words.push_back(w);
  }
}

static int watchlists(int argc, char **argv) {
  std::string manifest, run_info, data_dir, now, name, output, tickers_file;
  std::vector<std::string> words;
  bool have_name = false, have_output = false, have_file = false;
  hold::public_check().logger = "osa_tam.storage";
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { usage(("argument " + a + ": expected one argument").c_str()); std::exit(64); } return argv[++i]; };
    if(a == "--manifest") manifest = val();
    else if(a == "--run-info") run_info = val();
    else if(a == "--data-dir") data_dir = val();
    else if(a == "--now") now = val();
    else if(a == "--name") { name = val(); have_name = true; }
    else if(a == "--output") { output = val(); have_output = true; }
    else if(a == "-f" || a == "--tickers-file") { tickers_file = val(); have_file = true; }
    else if(!a.empty() && a[0] != '-') words.push_back(a);
    else return usage(("unrecognized argument " + a).c_str());
  }
  if(data_dir.empty()) { const char *e = std::getenv("OSA_DATA"); data_dir = e && *e ? e : std::string(std::getenv("HOME")) + "/osa_data"; }
  tam::Paths paths{fs::weakly_canonical(fs::absolute(data_dir))};
  if(manifest.empty()) {
    // one watch list (watchlist.main without --manifest)
    if(!have_name || name.empty() || !have_output || output.empty()) { std::cerr << "error: --name and --output are required (or use --manifest)\n"; return 64; }
    if(have_file) {
      std::string text;
      if(!hold::read_file(tickers_file, text)) { std::cerr << "error: cannot read " << tickers_file << "\n"; return 64; }
      file_words(text, words);
    }
    std::vector<std::string> tickers;
    for(auto &w : words) {
      auto t = tam::normalize_ticker(w);
      if(!t) { std::cerr << "error: invalid ticker symbol: '" << w << "'\n"; return 64; }
      if(std::find(tickers.begin(), tickers.end(), *t) == tickers.end()) tickers.push_back(*t);
    }
    if(tickers.empty()) { std::cerr << "error: no tickers\n"; return 64; }
    if(output.size() < 5 || output.compare(output.size() - 5, 5, ".html") != 0) { std::cerr << "error: --output must end in .html\n"; return 64; }
    std::error_code ec;
    if(!fs::exists(paths.summary() / tam::SUMMARY_CSV, ec)) {
      std::cerr << "error: no summary yet: " << (paths.summary() / tam::SUMMARY_CSV).string() << " (run osa_tam_analyzer.py first)\n";
      return 1;
    }
    std::string out = output;
    if(out.rfind("~/", 0) == 0) { const char *h = std::getenv("HOME"); out = std::string(h ? h : "") + out.substr(1); }
    fs::path page = fs::weakly_canonical(fs::absolute(out));
    bool index_link = fs::exists(page.parent_path() / "index.html", ec);
    int found = 0;
    try {
      tam::Frame summary = tam::read_summary(paths);
      found = tam::write_watchlist_report(paths, name, tickers, page, now.empty() ? now_text() : now, summary, index_link);
    } catch(const std::exception &e) {            // the Python raises (exit 1): a banned word with OSA_PUBLIC_STRICT=1, a write
      std::cerr << "error: " << e.what() << "\n";
      return 1;
    }
    std::cout << page.string() << "  (" << found << " of " << tickers.size() << " tickers)\n";
    return 0;
  }
  if(have_name || have_output || have_file || !words.empty()) { std::cerr << "error: --manifest cannot be combined with --name, --output or tickers\n"; return 64; }
  std::vector<tam::WatchList> lists;
  try { lists = tam::read_manifest(manifest); }
  catch(const std::exception &e) { std::cerr << "error: " << e.what() << "\n"; return 64; }
  std::error_code ec;
  if(!fs::exists(paths.summary() / tam::SUMMARY_CSV, ec)) {
    std::cerr << "error: no summary yet: " << (paths.summary() / tam::SUMMARY_CSV).string() << " (run osa_tam_analyzer.py first)\n";
    return 1;
  }
  return tam::run_manifest(paths, lists, run_info, now.empty() ? now_text() : now);
}

struct Logger {
  std::ofstream file;
  std::string level = "INFO";
  static int rank(const std::string &l) { return l == "DEBUG" ? 10 : l == "INFO" ? 20 : l == "WARNING" ? 30 : 40; }
  void out(const std::string &lv, const std::string &name, const std::string &msg) {
    std::string line = now_text() + " " + lv + std::string(lv.size() < 7 ? 8 - lv.size() : 1, ' ') + "[" + name + "] " + msg + "\n";
    if(file) { file << line; file.flush(); }
    if(rank(lv) >= rank(level)) { std::cerr << line; std::cerr.flush(); }
  }
};

static int analyze(int argc, char **argv) {
  tam::Settings s;
  std::vector<std::string> words;
  std::string tickers_file, data_dir, now, level = "INFO";
  bool replace = false;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { usage(("argument " + a + ": expected one argument").c_str()); std::exit(64); } return argv[++i]; };
    auto ival = [&]() -> int { std::string v = val(); auto x = holdcli::py_int(v); if(!x || *x < INT32_MIN || *x > INT32_MAX) { usage(("argument " + a + ": invalid int value: '" + v + "'").c_str()); std::exit(64); } return (int)*x; };
    auto fval = [&]() -> double { std::string v = val(); auto x = holdcli::py_float(v); if(!x) { usage(("argument " + a + ": invalid float value: '" + v + "'").c_str()); std::exit(64); } return *x; };
    if(a == "-f" || a == "--tickers-file") tickers_file = val();
    else if(a == "--data-dir") data_dir = val();
    else if(a == "--interval") s.interval = val();
    else if(a == "--period") s.period = val();
    else if(a == "--adx-threshold") s.adx_threshold = fval();
    else if(a == "--score-threshold") s.score_threshold = ival();
    else if(a == "--confirm-bars") s.confirm_bars = ival();
    else if(a == "--fresh-bars") s.fresh_bars = ival();
    else if(a == "--horizon") s.horizon = ival();
    else if(a == "--plot-bars") s.plot_bars = ival();
    else if(a == "--option-days") s.option_days = ival();
    else if(a == "--max-expirations") s.max_expirations = ival();
    else if(a == "--unusual-volume") s.unusual_volume = ival();
    else if(a == "--bullish-pc") s.bullish_pc = fval();
    else if(a == "--bearish-pc") s.bearish_pc = fval();
    else if(a == "--near-days") s.near_days = ival();
    else if(a == "--rate") s.rate = fval();
    else if(a == "--news-days") s.news_days = ival();
    else if(a == "--analyst-days") s.analyst_days = ival();
    else if(a == "--keep-runs") s.keep_runs = ival();
    else if(a == "--request-delay") s.request_delay = fval();
    else if(a == "--retries") s.retries = ival();
    else if(a == "--retry-wait") s.retry_wait = fval();
    else if(a == "--pause") s.pause = fval();
    else if(a == "--replace-summary") replace = true;
    else if(a == "--no-charts") s.charts = false;
    else if(a == "--log-level") { level = val(); std::string e = holdcli::check_choice(a, level, holdcli::log_levels()); if(!e.empty()) return usage(e.c_str()); }
    else if(a == "--site-url") s.site_url = val();
    else if(a == "--version") { std::cout << "osa_tam_report " << holdcli::VERSION << "\n"; return 0; }
    else if(a == "--now") now = val();
    else if(!a.empty() && a[0] != '-') words.push_back(a);
    else return usage(("unrecognized argument " + a).c_str());
  }
  while(!s.site_url.empty() && s.site_url.back() == '/') s.site_url.pop_back();      // args.site_url.rstrip('/')
  if(s.request_delay < 0) return usage("--request-delay cannot be negative");
  if(!tickers_file.empty()) {
    std::string text;
    if(!hold::read_file(tickers_file, text)) return usage(("cannot read " + tickers_file).c_str());
    file_words(text, words);
  }
  std::vector<std::string> tickers;
  for(auto &w : words) {
    auto t = tam::normalize_ticker(w);
    if(!t) return usage(("invalid ticker symbol: '" + w + "'").c_str());
    if(std::find(tickers.begin(), tickers.end(), *t) == tickers.end()) tickers.push_back(*t);
  }
  if(tickers.empty()) return usage("give at least one ticker symbol or --tickers-file");
  if(data_dir.empty()) { const char *e = std::getenv("OSA_DATA"); data_dir = e && *e ? e : std::string(std::getenv("HOME")) + "/osa_data"; }
  fs::path root = fs::absolute(data_dir);
  std::string nowt = now.empty() ? now_text() : now;
  std::string stamp = nowt.substr(0, 4) + nowt.substr(5, 2) + nowt.substr(8, 2) + "_" + nowt.substr(11, 2) + nowt.substr(14, 2) + nowt.substr(17, 2);
  std::error_code ec;
  for(auto d : {root / "logs", root / "all_stocks", root / "all_stocks" / tam::SUMMARY_DIR_NAME, root / "all_stocks" / tam::CSS_DIR_NAME}) fs::create_directories(d, ec);
  Logger lg;
  lg.level = level;
  fs::path run_log = root / "logs" / ("osa_tam_report_" + stamp + ".log");
  lg.file.open(run_log, std::ios::app);
  lg.out("INFO", "osa_tam", "OSA TAM detailed reports (C++), log " + run_log.string());
  tam::LogFn log = [&](const std::string &lv, const std::string &m) { lg.out(lv, "osa_tam.pipeline", m); };
  hold::public_check().logger = "osa_tam.storage";
  hold::public_check().log = [&](const std::string &lv, const std::string &who, const std::string &m) { lg.out(lv, who, m); };

  // the run lock (storage.run_lock: .osa_tam.lock in the data root)
  int lock = ::open((root / ".osa_tam.lock").c_str(), O_RDWR | O_CREAT, 0644);
  if(lock < 0 || flock(lock, LOCK_EX | LOCK_NB) != 0) { lg.out("ERROR", "osa_tam", "another run is already writing to " + root.string()); return 3; }
  if(ftruncate(lock, 0) == 0) { std::string pid = std::to_string(getpid()); if(write(lock, pid.data(), pid.size()) < 0) {} }

  tam::RunResult res;
  res.stamp = stamp; res.generated = nowt;
  hold::atomic_write(root / "all_stocks" / tam::CSS_DIR_NAME / tam::CSS_FILE, tam::stylesheet_text());
  char delay[32]; snprintf(delay, sizeof delay, "%g", s.request_delay);
  lg.out("INFO", "osa_tam.pipeline", "run " + stamp + ": " + std::to_string(tickers.size()) + " tickers, " + s.interval + " bars, " + delay +
                                     "s between data downloads, data in " + root.string());

  const char *repo_env = std::getenv("OSA_REPO");
  std::string repo = repo_env && *repo_env ? repo_env : std::string(std::getenv("HOME")) + "/git/osa_prod";
  const char *py_env = std::getenv("OSA_PYTHON");
  std::string py = py_env && *py_env ? py_env : "python3";
  std::string pp = repo + "/python";
  const char *old = std::getenv("PYTHONPATH");
  setenv("PYTHONPATH", (old && *old ? pp + ":" + old : pp).c_str(), 1);
  // the raw per-ticker reads: cpp/bin/osa_ticker_reader (Alpaca / Finviz Elite / SEC EDGAR) and the yfinance backup
  // python/osa_yahoo/ticker_serve.py, in the order of the data feeds switch (hold/yahoo_serve.h)
  tam::Yahoo yahoo;
  if(!yahoo.start(py, s)) { lg.out("ERROR", "osa_tam", "no ticker reader started (cpp/bin/osa_ticker_reader, " + py + " -m osa_yahoo.ticker_serve)"); return 1; }
  lg.out("INFO", "osa_tam.pipeline", "data feeds: " + yahoo.feeds + (yahoo.force.empty() ? "" : " (only the " + yahoo.force + " reader)"));

  for(size_t i = 0; i < tickers.size(); i++) {
    const std::string &sym = tickers[i];
    if(i && s.pause > 0) usleep((useconds_t)(s.pause * 1e6));
    auto t0 = std::chrono::steady_clock::now();
    tam::LogFn tlog = [&](const std::string &lv, const std::string &m) { lg.out(lv, "osa_tam." + sym, m); };
    J ans;
    try { ans = tam::ticker_data(yahoo, sym, s, nowt, tlog); }
    catch(const std::exception &e) { ans = J{{"symbol", sym}, {"error", std::string(e.what())}, {"error_kind", "other"}}; }
    J &a = ans;
    if(a.contains("error") && a["error"].is_string()) {
      std::string e = a["error"].get<std::string>();
      res.failed.push_back({sym, e});
      lg.out("ERROR", "osa_tam.pipeline", sym + (a["error_kind"] == "data" ? ": skipped - " : ": failed - ") + e);
      continue;
    }
    try {
      J row = tam::analyze_ticker(a, s, root, res.generated, stamp, log);
      res.rows.push_back(row);
      double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      lg.out("INFO", "osa_tam.pipeline", sym + ": done in " + fixed(secs, 1) + "s -> " + tam::latest_page(root, sym).string());
    } catch(const std::exception &e) {
      res.failed.push_back({sym, e.what()});
      lg.out("ERROR", "osa_tam.pipeline", sym + ": failed - " + e.what());
    }
  }
  if(!res.rows.empty()) {
    J scores = J::array();
    for(auto &r : res.rows) { auto v = num(r["Bullish_Score"]); scores.push_back(v ? J(*v) : J()); }
    std::vector<std::optional<double>> sv;
    for(auto &x : scores) sv.push_back(x.is_number() ? std::optional<double>(x.get<double>()) : std::nullopt);
    std::vector<long long> order = tam::summary_order(sv);
    try {
      auto [csv, html] = tam::write_summary(root, res.rows, order, stamp, res.generated, s.keep_runs, replace, log);
      res.summary_csv = csv; res.summary_html = html;
      lg.out("INFO", "osa_tam.pipeline", "summary: " + html.string());
    } catch(const std::exception &e) { lg.out("ERROR", "osa_tam.pipeline", std::string("summary failed: ") + e.what()); }
  }
  yahoo.stop();
  std::string failed;
  for(auto &f : res.failed) failed += (failed.empty() ? "" : ", ") + f.first;
  lg.out("INFO", "osa_tam.pipeline", "run " + stamp + " finished: " + std::to_string(res.rows.size()) + " ok, " + std::to_string(res.failed.size()) + " failed" +
                                     (failed.empty() ? "" : " (" + failed + ")"));
  // prune_run_logs: the newest max(keep_runs * 10, 30) run logs
  {
    std::vector<fs::path> logs;
    for(auto &e : fs::directory_iterator(root / "logs", ec)) { std::string n = e.path().filename().string(); if(n.rfind("osa_tam_report_", 0) == 0 && e.path().extension() == ".log") logs.push_back(e.path()); }
    std::sort(logs.begin(), logs.end());
    size_t keep = (size_t)std::max(s.keep_runs * 10, 30);
    if(logs.size() > keep) for(size_t i = 0; i < logs.size() - keep; i++) fs::remove(logs[i], ec);
  }
  if(!res.rows.empty()) {
    lg.out("INFO", "osa_tam", "summary page: " + res.summary_html.string());
    lg.out("INFO", "osa_tam", "on the web site: " + s.site_url + "/  and  " + s.site_url + "/ticker.php?t=" + hold::py_str(hold::jget(res.rows[0], "Ticker")));
  }
  if(res.rows.empty()) return 1;
  return res.failed.empty() ? 0 : 2;
}

int main(int argc, char **argv) {
  if(argc < 2) return usage(nullptr);
  std::string cmd = argv[1];
  if(cmd == "watchlists") return watchlists(argc, argv);
  if(cmd == "analyze") return analyze(argc, argv);
  return usage(("unknown command " + cmd).c_str());
}
