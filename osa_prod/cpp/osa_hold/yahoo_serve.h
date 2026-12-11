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

// yahoo_serve.h: the per-ticker reads of a run through two child readers that speak one JSON-lines protocol:
// cpp/bin/osa_ticker_reader (Alpaca, Finviz Elite, SEC EDGAR; the owner 2026-11-20: "replace yfinance with Alpaca and
// Finviz") and python/osa_yahoo/ticker_serve.py (yfinance: "yfinance is the backup"); the data feeds switch picks the
// order (struct YahooServe below). One JSON line each way, one throttle per child. <PREFIX>_RECORD=DIR writes every
// answer to DIR/<SYMBOL>.jsonl; <PREFIX>_REPLAY=DIR answers from those files (no child, no network: the tests).
// Used by cpp/bin/osa_tam_report (OSA_TAM_*) and cpp/bin/osa_fam_hold (OSA_FAM_*).
//
// NOTICE: Rules based estimate from public market data. It is not financial advice.

#ifndef OSA_HOLD_YAHOO_SERVE_H
#define OSA_HOLD_YAHOO_SERVE_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <ctime>
#include <fstream>
#include <map>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

#include "data_feeds.h"
#include "hold_fmt.h"

namespace hold {

// a child process: one JSON line each way. A write to a child that died returns an error (SIGPIPE is ignored for
// the process); a read waits at most `timeout` seconds, then the child is killed (SIGKILL) and reaped.
struct ServeChild {
  pid_t pid = -1;
  int in = -1, out = -1;                     // our writing end, our reading end
  std::string buf;                           // bytes read past the last line
  bool start(const std::vector<std::string> &argv) {
    stop();
    signal(SIGPIPE, SIG_IGN);
    int a[2], b[2];
    if(pipe2(a, O_CLOEXEC) != 0) return false;
    if(pipe2(b, O_CLOEXEC) != 0) { ::close(a[0]); ::close(a[1]); return false; }
    pid = fork();
    if(pid < 0) { ::close(a[0]); ::close(a[1]); ::close(b[0]); ::close(b[1]); pid = -1; return false; }
    if(pid == 0) {
      ::dup2(a[0], 0); ::dup2(b[1], 1);
      std::vector<char *> v;
      for(auto &s : argv) v.push_back(const_cast<char *>(s.c_str()));
      v.push_back(nullptr);
      execvp(v[0], v.data());
      _exit(127);
    }
    ::close(a[0]); ::close(b[1]);
    in = a[1]; out = b[0];
    buf.clear();
    return true;
  }
  bool alive() const { return pid > 0 && in >= 0 && out >= 0; }
  bool send(const J &j) {
    if(!alive()) return false;
    std::string line = j.dump() + "\n";
    size_t off = 0;
    while(off < line.size()) {
      ssize_t k = ::write(in, line.data() + off, line.size() - off);
      if(k < 0 && errno == EINTR) continue;
      if(k <= 0) return false;             // EPIPE: the child is gone
      off += (size_t)k;
    }
    return true;
  }
  // the next line as JSON; nullopt when the child closed its end, timed out (then killed) or answered no JSON
  std::optional<J> recv(double timeout) {
    if(!alive()) return std::nullopt;
    auto t0 = std::chrono::steady_clock::now();
    for(;;) {
      size_t nl = buf.find('\n');
      if(nl != std::string::npos) {
        std::string line = buf.substr(0, nl);
        buf.erase(0, nl + 1);
        try { return loads(line); } catch(const std::exception &) { kill(); return std::nullopt; }
      }
      double left = timeout - std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      if(left <= 0) { kill(); return std::nullopt; }
      struct pollfd pf = {out, POLLIN, 0};
      int r = ::poll(&pf, 1, (int)std::min(left * 1000.0, 1000.0) + 1);
      if(r < 0 && errno == EINTR) continue;
      if(r < 0) { kill(); return std::nullopt; }
      if(r == 0) continue;
      char tmp[65536];
      ssize_t k = ::read(out, tmp, sizeof tmp);
      if(k < 0 && errno == EINTR) continue;
      if(k <= 0) { kill(); return std::nullopt; }   // EOF: the child exited
      buf.append(tmp, (size_t)k);
    }
  }
  void kill() {
    if(pid > 0) ::kill(pid, SIGKILL);
    close_fds();
    reap();
  }
  void close_fds() {
    if(in >= 0) { ::close(in); in = -1; }
    if(out >= 0) { ::close(out); out = -1; }
  }
  void reap() { if(pid > 0) { int st; while(waitpid(pid, &st, 0) < 0 && errno == EINTR) {} pid = -1; } }
  // a polite stop: quit, then at most 10 s for it to exit, then SIGKILL
  void stop() {
    if(pid <= 0) { close_fds(); return; }
    send(J{{"quit", true}});
    close_fds();
    for(int i = 0; i < 100; i++) {
      int st;
      pid_t r = waitpid(pid, &st, WNOHANG);
      if(r == pid || (r < 0 && errno != EINTR)) { pid = -1; return; }
      usleep(100000);
    }
    ::kill(pid, SIGKILL);
    reap();
  }
  ~ServeChild() { stop(); }
};

// the two readers: cpp/bin/osa_ticker_reader (Alpaca, Finviz Elite, SEC EDGAR) and python/osa_yahoo/ticker_serve.py
// (yfinance). The data feeds switch (osa_fetch/data_feeds.h: $OSA_DATA/flags/data_feeds, OSA_DATA_FEEDS; read again
// when the flag file changes) picks the order: paid = the C++ reader first, the Python one the backup; free = the
// Python one first, the C++ reader the backup for the statements (SEC EDGAR) only. A request the first reader fails
// (an error answer, no answer, a dead child) or answers empty (no upgrades, no statement, no news, no expirations, a
// chain with no implied volatility...) is asked of the backup, which is started only when first needed. Info and
// profile answers lacking keys that tam_data.h / fam_fund.h score with get those keys (only those) from one backup
// request; the short interest (sharesShort, sharesShortPriorMonth, dateShortInterest) always comes from one source.
// The backup gets a short timeout (OSA_YAHOO_BACKUP_TIMEOUT, default 60 s) and one try: after it failed once (no
// answer or an error) it is not asked again in the run while the first reader works. Each answer's source and each
// key fill go to stderr (one line, no keys). OSA_YAHOO_SOURCE=cpp | python forces one reader (no backup: the tests);
// OSA_TICKER_READER=PATH is the C++ reader (default: osa_ticker_reader next to the running program).
struct YahooServe {
  struct Source {
    std::string name;                        // "cpp" | "python"
    ServeChild child;
    int failed_in_row = 0;
    bool given_up = false, tried = false, start_failed = false;
    bool backup_off = false;                 // failed once as the backup: not asked again in the run
  };
  Source cpp, python;
  std::string record, replay, py, feeds = "paid", force;
  J init = J::object();
  // a request's longest wait: the child's retries and the sources' own timeouts fit well inside it
  // (OSA_YAHOO_SERVE_TIMEOUT seconds, default 600; the tests set a short one); the backup's (and a key fill's) is short
  double timeout = 600, backup_timeout = 60;
  int restarts = 0;                          // children started after the first one (restarts, a backup started)
  bool quiet = false;                        // OSA_YAHOO_SERVE_QUIET=1: no source lines
  std::map<std::string, std::map<std::string, J>> replayed;     // symbol -> key -> answer
  J throttle = J::object();
  long long feeds_mtime = -2;                // the flag file's mtime when the mode was read (-1: no file)
  static std::string module() { const char *m = std::getenv("OSA_YAHOO_SERVE_MODULE"); return m && *m ? m : "osa_yahoo.ticker_serve"; }
  // this program's own checkout: <repo>/cpp/bin/<program> (never another checkout's binaries)
  static fs::path self_dir() { std::error_code ec; fs::path s = fs::read_symlink("/proc/self/exe", ec); return ec ? fs::path() : s.parent_path(); }
  static std::string reader_path() {
    const char *e = std::getenv("OSA_TICKER_READER");
    if(e && *e) return e;
    return (self_dir() / "osa_ticker_reader").string();
  }
  static std::string repo_dir() {
    const char *o = std::getenv("OSA_REPO");
    if(o && *o) return o;
    fs::path d = self_dir();
    return d.empty() ? std::string() : d.parent_path().parent_path().string();
  }
  static long long flag_mtime() {
    struct stat st;
    return stat((osafeeds::data_dir() + "/flags/data_feeds").c_str(), &st) == 0 ? (long long)st.st_mtime : -1;
  }
  Source &primary() { return force == "python" ? python : force == "cpp" ? cpp : feeds == "free" ? python : cpp; }
  Source *backup(const std::string &op) {
    if(!force.empty()) return nullptr;
    if(feeds == "free") return (op == "balance" || op == "income") ? &cpp : nullptr;
    return &python;
  }
  bool launch(Source &s, double wait) {
    s.tried = true;
    std::vector<std::string> argv = s.name == "cpp" ? std::vector<std::string>{reader_path(), "--feed", feeds} : std::vector<std::string>{py, "-m", module()};
    if(!s.child.start(argv)) { s.start_failed = true; return false; }
    if(!s.child.send(init)) { s.child.kill(); s.start_failed = true; return false; }
    auto ok = s.child.recv(wait);
    if(!(ok && ok->is_object() && ok->value("ready", false))) { s.child.kill(); s.start_failed = true; return false; }
    s.start_failed = false;
    return true;
  }
  // env_prefix: <prefix>_RECORD=DIR / <prefix>_REPLAY=DIR
  bool start(const std::string &python_exe, int retries, double retry_wait, double request_delay, const std::string &env_prefix) {
    const char *r = std::getenv((env_prefix + "_RECORD").c_str()), *p = std::getenv((env_prefix + "_REPLAY").c_str());
    record = r && *r ? r : ""; replay = p && *p ? p : "";
    if(!replay.empty()) return true;
    const char *t = std::getenv("OSA_YAHOO_SERVE_TIMEOUT");
    if(t && *t) { try { timeout = std::max(1.0, std::stod(t)); } catch(...) {} }
    const char *bt = std::getenv("OSA_YAHOO_BACKUP_TIMEOUT");
    if(bt && *bt) { try { backup_timeout = std::max(1.0, std::stod(bt)); } catch(...) {} }
    backup_timeout = std::min(backup_timeout, timeout);
    const char *q = std::getenv("OSA_YAHOO_SERVE_QUIET");
    quiet = q && *q && std::string(q) != "0";
    const char *f = std::getenv("OSA_YAHOO_SOURCE");
    force = f && (std::string(f) == "cpp" || std::string(f) == "python") ? f : "";
    feeds_mtime = flag_mtime();
    feeds = osafeeds::read_mode(osafeeds::data_dir());
    cpp.name = "cpp"; python.name = "python";
    // the Python child imports osa_yahoo from this checkout's python/ ($OSA_REPO, else the program's own repo)
    const char *pp = std::getenv("PYTHONPATH");
    std::string want = repo_dir() + "/python";
    std::string cur = pp ? pp : "";
    if(cur.find(want) == std::string::npos) setenv("PYTHONPATH", (cur.empty() ? want : want + ":" + cur).c_str(), 1);
    py = python_exe;
    init = J{{"retries", retries}, {"wait", retry_wait}, {"request_delay", request_delay}};
    if(launch(primary(), timeout)) return true;
    if(!force.empty()) return false;
    // the first reader did not start (not built, never ready): the backup serves what it can
    primary().given_up = true;
    Source &b = &primary() == &cpp ? python : cpp;
    return launch(b, timeout);
  }
  // the feeds flag changed (a --follow process runs for hours): read the mode again; a new mode stops both children
  // (each starts again on its next request, the C++ one with the new --feed)
  void check_feeds() {
    if(!force.empty()) return;
    long long m = flag_mtime();
    if(m == feeds_mtime) return;
    feeds_mtime = m;
    std::string now = osafeeds::read_mode(osafeeds::data_dir());
    if(now == feeds) return;
    note("-", "feeds", "data feeds " + feeds + " -> " + now);
    feeds = now;
    for(Source *s : {&cpp, &python}) { s->child.stop(); s->given_up = s->backup_off = false; s->failed_in_row = 0; }
  }
  static std::string key_of(const J &req) {
    std::string k = req.value("op", "");
    for(const char *f : {"period", "interval", "expiration"}) if(req.contains(f)) k += " " + req[f].get<std::string>();
    return k;
  }
  fs::path file(const std::string &dir, const std::string &symbol) const {
    std::string n = symbol;
    if(!n.empty() && n[0] == '^') n = "IDX_" + n.substr(1);
    return fs::path(dir) / (n + ".jsonl");
  }
  // the raw answer; a failure throws YahooError with the reader's class name and message
  struct YahooError : std::runtime_error { std::string type; YahooError(std::string t, const std::string &m) : std::runtime_error(m), type(std::move(t)) {} };
  // one request to one reader: a child that died, hung (killed after `wait`) or answered no JSON is started again
  // and asked once more (`tries`). After 3 requests in a row failed like that, that reader gives up for the run
  // (every later request to it fails at once), so a dead source never holds a run for hours.
  std::optional<J> exchange(Source &s, const J &req, double wait, int tries = 2) {
    if(s.given_up) return std::nullopt;
    for(int attempt = 0; attempt < tries; attempt++) {
      if(!s.child.alive()) { restarts++; if(!launch(s, wait)) continue; }
      if(s.child.send(req)) if(auto a = s.child.recv(wait)) { s.failed_in_row = 0; return a; }
      s.child.kill();
    }
    if(++s.failed_in_row >= 3) s.given_up = true;
    return std::nullopt;
  }
  // an answer with nothing in it, which the backup may have
  static bool empty_answer(const std::string &op, const J &a) {
    auto none = [&](const char *k) { return !a.contains(k) || a[k].is_null() || (a[k].is_array() && a[k].empty()) || (a[k].is_object() && a[k].empty()); };
    if(op == "upgrades") return none("upgrades") || !a["upgrades"].contains("rows") || a["upgrades"]["rows"].empty();
    if(op == "balance" || op == "income") return none("statement") || !a["statement"].contains("index") || a["statement"]["index"].empty();
    if(op == "news") return none("news");
    if(op == "options") return none("expirations");
    if(op == "calendar") return none("calendar") || !a["calendar"].contains("Earnings Date");
    if(op == "profile") return none("info");
    if(op == "info") {
      if(none("info")) return true;
      for(auto it = a["info"].begin(); it != a["info"].end(); ++it) if(it.value().is_object() && !it.value().value("v", J()).is_null()) return false;
      return true;
    }
    if(op == "chain") {                      // no rows, or no contract with an implied volatility (a same-day expiration)
      for(const char *k : {"calls", "puts"}) {
        if(!(a.contains(k) && a[k].is_object() && a[k].contains("rows") && a[k].contains("columns"))) continue;
        const J &cols = a[k]["columns"];
        size_t iv = cols.size();
        for(size_t i = 0; i < cols.size(); i++) if(cols[i] == "impliedVolatility") iv = i;
        for(auto &r : a[k]["rows"]) {
          if(iv == cols.size()) return false;
          if(r.is_array() && iv < r.size() && r[iv].is_number() && r[iv].get<double>() > 0) return false;
        }
      }
      return true;
    }
    return false;
  }
  // the keys a score reads, as groups of yfinance aliases (a group is missing when every alias is): info for
  // tam_data.h's short squeeze check, profile for fam_fund.h's extract() values that fam_score / assess / is_fund use
  // (display-only keys such as city, website, targetHighPrice are not asked for). The short interest group of info
  // is filled whole or not at all (one source for the three).
  static const std::vector<std::vector<std::string>> &fill_groups(const std::string &op) {
    static const std::vector<std::vector<std::string>> info = {
      {"sharesShort", "sharesShortPriorMonth", "dateShortInterest"}, {"floatShares"}, {"averageVolume"}, {"shortPercentOfFloat"}, {"shortRatio"}};
    static const std::vector<std::vector<std::string>> profile = {
      {"currentPrice", "regularMarketPrice", "previousClose"}, {"longName", "shortName"}, {"trailingEps", "epsTrailingTwelveMonths"},
      {"forwardEps", "epsForward"}, {"forwardPE"}, {"trailingPegRatio", "pegRatio"}, {"priceToBook"}, {"bookValue"}, {"enterpriseToEbitda"},
      {"returnOnEquity"}, {"profitMargins"}, {"revenueGrowth"}, {"earningsGrowth", "earningsQuarterlyGrowth"}, {"freeCashflow"},
      {"operatingCashflow"}, {"currentRatio"}, {"totalCash"}, {"totalDebt"}, {"ebitda"}, {"marketCap"}, {"targetMeanPrice"},
      {"recommendationMean"}, {"debtToEquity"}, {"exchange"}, {"industry"}, {"quoteType"}};
    static const std::vector<std::vector<std::string>> none;
    return op == "info" ? info : op == "profile" ? profile : none;
  }
  static bool key_missing(const std::string &op, const J &m, const std::string &k) {
    if(!m.is_object() || !m.contains(k) || m[k].is_null()) return true;
    if(op == "info") return !m[k].is_object() || jget(m[k], "v").is_null();
    return m[k].is_string() && m[k].get<std::string>().empty();
  }
  // the groups to fill: info's short interest group when any of the three is missing (all three are then taken from
  // the backup), any other group when every alias is missing
  static std::vector<size_t> missing_groups(const std::string &op, const J &m) {
    std::vector<size_t> out;
    auto &g = fill_groups(op);
    for(size_t i = 0; i < g.size(); i++) {
      bool whole = op == "info" && i == 0, any = false, all = true;
      for(auto &k : g[i]) { bool miss = key_missing(op, m, k); any |= miss; all &= miss; }
      if(whole ? any : all) out.push_back(i);
    }
    return out;
  }
  static std::string label(const Source &s) { return s.name == "cpp" ? "osa_ticker_reader (Alpaca / Finviz Elite / SEC EDGAR)" : "ticker_serve (yfinance)"; }
  void note(const std::string &symbol, const std::string &key, const std::string &text) {
    if(quiet) return;
    time_t t = time(nullptr); struct tm l; localtime_r(&t, &l); char b[32]; strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &l);
    std::fprintf(stderr, "%s INFO    [ticker_reader] %s %s: %s\n", b, symbol.c_str(), key.c_str(), text.c_str());
  }
  // a request to the backup: the short timeout, one try; a failure (no answer, an error) turns it off for the run
  // (unless the first reader is gone, when the backup is all there is)
  std::optional<J> ask_backup(Source &b, const J &req, bool first_gone) {
    if(b.backup_off && !first_gone) return std::nullopt;
    auto a = exchange(b, req, first_gone ? timeout : backup_timeout, first_gone ? 2 : 1);
    if(!first_gone && (!a || !a->is_object() || a->contains("error"))) {
      b.backup_off = true;
      note("-", "backup", label(b) + " failed (" + (a && a->is_object() && a->contains("error") ? py_str((*a)["error"]) : std::string("no answer")) +
                          "): not asked again in this run");
    }
    return a;
  }
  J ask(const J &req) {
    std::string symbol = req.value("symbol", ""), key = key_of(req), op = req.value("op", "");
    J ans;
    if(!replay.empty()) {
      if(!replayed.count(symbol)) {
        auto &m = replayed[symbol];
        std::ifstream in(file(replay, symbol));
        std::string line;
        while(std::getline(in, line)) if(!line.empty()) { J x = loads(line); m[x["key"].get<std::string>()] = x["answer"]; }
      }
      auto &m = replayed[symbol];
      auto it = m.find(key);
      ans = it == m.end() ? J{{"error", "'" + key + "'"}, {"type", "KeyError"}} : it->second;
    } else {
      check_feeds();
      std::vector<Source *> order = {&primary()};
      if(Source *b = backup(op)) if(b != order[0]) order.push_back(b);
      std::optional<J> empty_one, error_one;
      std::string why;
      bool all_given_up = true;
      for(size_t i = 0; i < order.size() && ans.is_null(); i++) {
        Source &s = *order[i];
        bool first_gone = order[0]->given_up;
        if(i > 0 && s.backup_off && !first_gone) { why += (why.empty() ? "" : "; ") + s.name + ": off after a failure"; continue; }
        auto a = i == 0 ? exchange(s, req, timeout) : ask_backup(s, req, first_gone);
        if(!s.given_up) all_given_up = false;
        if(!a || !a->is_object()) { why += (why.empty() ? "" : "; ") + s.name + ": no answer"; continue; }
        J got = *a;
        if(got.contains("throttle")) { throttle = got["throttle"]; got.erase("throttle"); }
        if(got.contains("error")) {
          if(!error_one) error_one = got;
          why += (why.empty() ? "" : "; ") + s.name + ": " + got.value("type", "") + " " + py_str(got["error"]);
          continue;
        }
        if(empty_answer(op, got) && i + 1 < order.size()) {
          if(!empty_one) empty_one = got;
          why += (why.empty() ? "" : "; ") + s.name + ": empty";
          continue;
        }
        ans = got;
        note(symbol, key, label(s) + (why.empty() ? "" : " (backup after " + why + ")"));
        // info / profile: the score keys this reader lacks, from one backup request (only those keys)
        if(i + 1 < order.size() && ans.contains("info") && ans["info"].is_object()) {
          auto groups = missing_groups(op, ans["info"]);
          Source &b = *order[i + 1];
          if(!groups.empty() && !(b.backup_off && !order[0]->given_up)) {
            auto f = ask_backup(b, req, false);
            if(f && f->is_object() && !f->contains("error") && f->contains("info") && (*f)["info"].is_object()) {
              const J &fi = (*f)["info"];
              std::string filled;
              for(size_t gi : groups) {
                auto &g = fill_groups(op)[gi];
                bool whole = op == "info" && gi == 0;
                if(whole) {                  // the short interest: all three from the backup, or none
                  bool ok = true;
                  for(auto &k : g) ok &= !key_missing(op, fi, k);
                  if(!ok) continue;
                }
                for(auto &k : g) if(!key_missing(op, fi, k)) { ans["info"][k] = fi[k]; filled += (filled.empty() ? "" : " ") + k; }
              }
              note(symbol, key, filled.empty() ? "no missing score key in " + label(b) : "keys from " + label(b) + ": " + filled);
            } else note(symbol, key, "missing score keys not filled (" + label(b) + ")");
          }
        }
      }
      if(ans.is_null()) {
        if(empty_one) { ans = *empty_one; note(symbol, key, "empty from every reader (" + why + ")"); }
        else if(error_one) { ans = *error_one; note(symbol, key, "failed on every reader (" + why + ")"); }
        else {
          note(symbol, key, "no reader answered (" + why + ")");
          throw YahooError("RuntimeError", all_given_up ? "the Yahoo reader gave up (3 requests in a row with no answer)"
                                                        : "the Yahoo child stopped or did not answer within " + std::to_string((int)timeout) + " s");
        }
      }
      if(!record.empty()) {
        std::error_code ec;
        fs::create_directories(record, ec);
        std::ofstream out(file(record, symbol), std::ios::app);
        out << J{{"key", key}, {"answer", ans}}.dump() << "\n";
      }
    }
    if(ans.contains("error")) throw YahooError(ans.value("type", "RuntimeError"), py_str(ans["error"]));
    return ans;
  }
  void stop() { if(replay.empty()) { cpp.child.stop(); python.child.stop(); } }
};

}  // namespace hold

#endif
