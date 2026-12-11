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

// osa_tam_swing: the OSA TAM swing trades in C++ (osa_public python/osa_tam/osa_tam_swing_trades.py over
// python/osa_hold; the Python stays the development version and the reference). automate/run_osa_tam_model.sh runs it.
//
//   osa_tam_swing --follow [--no-watchlists] [--user NAME] [--data-dir DIR] [--log-level LEVEL]
//        moves the active plans on the latest hourly bars and writes the pages again (every hour of the session)
//   osa_tam_swing [TICKER ...] [--top N] [--min-score S] [--pool N] [--pool-source auto|tables|elite|nasdaq|seed] [--keep-runs N]
//                 [--no-watchlists] [--user NAME] [--watchlists-only]
//        the full run: the stock pool, every stock scored, the top 10 plans, every watch list, the pages
// Test hooks: --now ISO (the clock), --bars-file FILE (canned bars {"1d": {sym: [[YYYY-MM-DD, o, h, l, c, v]]},
// "60m": {sym: [[UTC s, ...]]}} instead of Yahoo).
// Exit codes: 0 done, 2 done but some stocks failed, 1 nothing analyzed, 3 another run is in progress, 64 bad arguments.
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#include <sys/wait.h>

#include <charconv>

#include "hold_run.h"
#include "tam_model.h"
#include "pyjson.h"
#include "yahoo_child.h"
#include "hold_cli.h"
#include "hold_pool_sources.h"

// repr(float) (osa_sip_run/sip_run_csv.h py_repr)
static std::string repr_float(double x) {
  if(std::isnan(x)) return "nan";
  if(std::isinf(x)) return x > 0 ? "inf" : "-inf";
  if(x == 0) return std::signbit(x) ? "-0.0" : "0.0";
  char buf[64];
  auto r = std::to_chars(buf, buf + sizeof(buf), x, std::chars_format::scientific);
  std::string s(buf, r.ptr);                       // [-]d[.ddd]e[+-]XX, shortest round trip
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

namespace {

using namespace hold;

std::map<std::string, RawRows> rows_of(const J &doc, const std::string &interval) {
  std::map<std::string, RawRows> out;
  if(!doc.is_object()) return out;
  for(auto it = doc.begin(); it != doc.end(); ++it) {
    RawRows rr;
    for(auto &r : it.value()) {
      if(!r.is_array() || r.size() < 6) continue;
      double t;
      if(interval == "1d") { int64_t d; if(!r[0].is_string() || !parse_day(r[0].get<std::string>(), d)) continue; t = (double)d; }
      else t = r[0].get<double>();
      auto f = [](const J &x) { return x.is_number() ? x.get<double>() : NAN; };
      rr.push_back({t, f(r[1]), f(r[2]), f(r[3]), f(r[4]), f(r[5])});
    }
    out[it.key()] = rr;
  }
  return out;
}

Fetch yahoo_fetch(double delay) {
  return [delay](const std::vector<std::string> &symbols, const std::string &interval, const std::string &start) {
    std::map<std::string, RawRows> out;
    std::vector<std::string> args = {"hold_history", interval, start, hold::fixed(delay, 1)};
    args.insert(args.end(), symbols.begin(), symbols.end());
    try {
      auto doc = otr::yahoo_child::run(args, 60.0 + 10.0 * (double)symbols.size());
      J d = J::parse(doc.dump());
      for(auto &f : jget(d, "failed").is_array() ? d["failed"] : J::array()) LOG().out("WARNING", "osa.marketdata.yfinance", "price history of " + py_str(f));
      out = rows_of(jget(d, "bars"), interval);
    } catch(const std::exception &e) {
      LOG().out("WARNING", "osa.marketdata.yfinance", std::string("price history failed: ") + e.what());
    }
    return out;
  };
}

Fetch canned_fetch(const std::string &file) {
  std::string text;
  if(!read_file(file, text)) throw std::runtime_error("cannot read " + file);
  J doc = loads(text);
  auto d = std::make_shared<std::map<std::string, std::map<std::string, RawRows>>>();
  for(const char *k : {"1d", "60m"}) (*d)[k] = rows_of(jget(doc, k), k);
  return [d](const std::vector<std::string> &symbols, const std::string &interval, const std::string &) {
    std::map<std::string, RawRows> out;
    auto &m = (*d)[interval];
    for(auto &s : symbols) { auto it = m.find(s); if(it != m.end() && !it->second.empty()) out[s] = it->second; }
    return out;
  };
}

int usage(const char *why) {
  std::cerr << "usage: osa_tam_swing --follow [--no-watchlists] [--user NAME] [--data-dir DIR] [--log-level LEVEL] [--request-delay S]\n";
  if(why) std::cerr << "error: " << why << "\n";
  return 64;
}

}  // namespace

int main(int argc, char **argv) {
  set_eastern();
  bool follow = false, no_wl = false, wl_only = false;
  std::vector<std::string> extra;
  std::optional<int> over_top, over_pool, over_keep;
  std::optional<double> over_min_score;
  TamSettings ts;
  std::string user, data_dir, level = "INFO", now_text, bars_file, record_bars;
  bool bars_fallback = false;
  double delay = 2.0;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    auto val = [&]() -> std::string { if(i + 1 >= argc) { usage(("argument " + a + ": expected one argument").c_str()); std::exit(64); } return argv[++i]; };
    auto ival = [&]() -> int { std::string v = val(); auto x = holdcli::py_int(v); if(!x || *x < INT32_MIN || *x > INT32_MAX) { usage(("argument " + a + ": invalid int value: '" + v + "'").c_str()); std::exit(64); } return (int)*x; };
    auto fval = [&]() -> double { std::string v = val(); auto x = holdcli::py_float(v); if(!x) { usage(("argument " + a + ": invalid float value: '" + v + "'").c_str()); std::exit(64); } return *x; };
    if(a == "--follow") follow = true;
    else if(a == "--no-watchlists") no_wl = true;
    else if(a == "--user") user = val();
    else if(a == "--data-dir") data_dir = val();
    else if(a == "--log-level") { level = val(); std::string e = holdcli::check_choice(a, level, holdcli::log_levels()); if(!e.empty()) return usage(e.c_str()); }
    else if(a == "--request-delay") delay = fval();
    else if(a == "--now") now_text = val();
    else if(a == "--bars-file") bars_file = val();
    else if(a == "--bars-fallback") bars_fallback = true;               // the bars file's missing symbols from Yahoo
    else if(a == "--record-bars") record_bars = val();                  // the bars fetched, for the dev cores
    else if(a == "--core") { if(val() != "main") return usage("osa_prod runs the production core only"); }
    else if(a == "--watchlists-only") wl_only = true;
    else if(a == "--top") over_top = ival();
    else if(a == "--min-score") over_min_score = fval();
    else if(a == "--pool") over_pool = ival();
    else if(a == "--pool-source") { ts.pool_source = val(); std::string e = holdcli::check_choice(a, ts.pool_source, holdcli::pool_sources()); if(!e.empty()) return usage(e.c_str()); }
    else if(a == "--version") { std::cout << "OSA TAM swing trades " << holdcli::VERSION << "\n"; return 0; }
    else if(a == "--keep-runs") over_keep = ival();
    else if(!a.empty() && a[0] != '-') { auto t = normalize_ticker(a); if(!t) return usage(("invalid ticker symbol: '" + a + "'").c_str()); extra.push_back(*t); }
    else return usage(("unrecognized argument " + a).c_str());
  }
  // cli.main's order of the checks
  if((over_top && *over_top < 1) || (over_pool && *over_pool < 1) || (over_keep && *over_keep < 1)) return usage("--top, --pool and --keep-runs must be 1 or more");
  if(delay < 0) return usage("--request-delay cannot be negative");
  if(follow && wl_only) return usage("--follow and --watchlists-only do not go together");
  if(data_dir.empty()) {
    const char *e = std::getenv("OSA_DATA");
    if(!e || !*e) e = std::getenv("OSAdata");
    data_dir = e && *e ? e : std::string(std::getenv("HOME")) + "/osa_data";
  }
  fs::path root = data_dir;
  Ts now;
  if(!now_text.empty()) { auto t = parse(now_text); if(!t) return usage("--now"); now = *t; }
  else { struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts); now = (Ts)ts.tv_sec * US + ts.tv_nsec / 1000; }
  TamModel model(ts);
  // the core's live params (hold_params.h), then the command line's options over them
  model.use_params(Params::load(tam_param_defaults(), Params::default_path(root, "tam", "main")));
  if(over_top) { model.s.top = *over_top; model.top = *over_top; }
  if(over_pool) model.s.pool = *over_pool;
  if(over_min_score) model.s.min_score = *over_min_score;
  if(over_keep) { model.s.keep_runs = *over_keep; model.keep_runs = *over_keep; }
  {
    const char *r = std::getenv("OSA_REPO");
    std::string repo = r && *r ? r : std::string(std::getenv("HOME")) + "/git/osa_prod";
    model.seed_file = fs::path(repo) / "cpp" / "osa_hold" / "seed_pool.txt";
    model.pool_log = [](const std::string &lv, const std::string &msg) { LOG().out(lv, "osa_hold.universe", msg); };
    // the screener export and the Nasdaq screener sources of the pool (hold_pool_sources.h)
    use_pool_sources(model.pool_log);
  }
  Log &lg = LOG();
  public_check().log = [](const std::string &lv, const std::string &who, const std::string &m) { LOG().out(lv, who, m); };   // the public text check
  lg.level = level;
  fs::path logs = root / "logs";
  std::error_code ec;
  fs::create_directories(logs, ec);
  std::string stamp = strf(now, "%Y%m%d_%H%M%S");
  fs::path run_log = logs / ("osa_tam_swing_run_" + stamp + ".log");
  lg.open_rotating(logs / "osa_tam_swing.log");      // logsetup: the rotating log (every run), then the run log
  lg.run.open(run_log, std::ios::app);
  lg.out("INFO", "osa_tam_swing", model.product + " (C++), log " + run_log.string());
  lg.out(model.prm.error.empty() ? "INFO" : "WARNING", "osa_tam_swing", model.prm.describe());
  int lock = run_lock(root / "screeners" / model.key, "osa_" + model.key + "_plans");
  if(lock == -2) { lg.out("ERROR", "osa_tam_swing", "another " + model.product + " plan run is in progress in " + root.string()); return 3; }
  Result res;
  try {
    Fetch fetch = bars_file.empty() ? yahoo_fetch(delay) : bars_fallback ? fallback_fetch(canned_fetch(bars_file), yahoo_fetch(delay)) : canned_fetch(bars_file);
    auto rec = std::make_shared<BarsRecorder>();
    if(!record_bars.empty()) fetch = recording_fetch(fetch, rec);
    Runner runner(model, root, fetch, now);
    if(follow) res = runner.follow_run(!no_wl, user);
    else if(wl_only) res = runner.watchlists_only(user);
    else res = runner.run(extra, !no_wl, user);
    if(!record_bars.empty()) { try { rec->save(record_bars); } catch(const std::exception &e) { lg.out("WARNING", "osa_hold.run", std::string("bars not kept for the dev cores: ") + e.what()); } }
  } catch(const std::exception &e) {
    lg.out("ERROR", "osa_tam_swing", std::string("run failed: ") + e.what());
    return 1;
  }
  // prune_run_logs: keep the newest max(keep_runs * 10, 30) run logs
  {
    std::vector<fs::path> runs;
    for(auto &e : fs::directory_iterator(logs, ec)) { std::string n = e.path().filename().string(); if(n.rfind("osa_tam_swing_run_", 0) == 0 && e.path().extension() == ".log") runs.push_back(e.path()); }
    std::sort(runs.begin(), runs.end());
    size_t keep = (size_t)std::max(model.keep_runs * 10, 30);
    if(runs.size() > keep) for(size_t i = 0; i < runs.size() - keep; i++) fs::remove(runs[i], ec);
  }
  if(res.rows.empty()) { lg.out("ERROR", "osa_tam_swing", "no stock could be analyzed"); return 1; }
  if(res.page) lg.out("INFO", "osa_tam_swing", "page: " + res.page->string());
  for(auto &w : res.watchlists) lg.out("INFO", "osa_tam_swing", "watch list " + w.first.user + "/" + w.first.stem + ": " + w.second.string());
  return res.failed.empty() ? 0 : 2;
}
