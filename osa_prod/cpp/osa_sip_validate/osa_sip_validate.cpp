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
// osa_sip_validate: the C++ twin of the day trade validation and the
// confidence refresh (python/osa_sip/osa_sip/pipeline.run_validation +
// run_confidence: validate.py, short_validate.py, report_validation.py,
// confidence.py), which stay the reference and the development version.
// The same files byte for byte:
//   validation/learning.jsonl, learning_short.jsonl, sip_confidence_short.json
//   validation/sip_validation_<day>.csv (+ its var/internal twin), archive/sip_validation_<day>_<stamp>.csv,
//     sip_validation_<day>_trader.csv (+ twin), sip_validation_<day>_short.csv (+ twin)
//   validation/sip_validation_latest.inc.html, sip_validation_<day>.inc.html, the _public copies,
//     sip_validation_latest.html; archive pruned to 60 runs (older runs moved to archive/history)
//   validation/sip_confidence.json, sip_confidence.inc.html, sip_confidence.html; css/osa_sip.css
//
// osa_prod (moved from osa_public cpp/osa_sip_validate); automate/osa_sip_validate.sh runs it.
// The trader replay is the C++ trader's (osa_prod cpp/bin/osa_trader, next to this program; OSA_TRADER_BIN overrides):
//   osa_trader replay --data-dir D --day D --mode M --now ISO [--replay-from HH:MM] [--record DIR | --inputs DIR] --out FILE
// which writes the ReplayResult the reports need as JSON (osa_public's `osa_sip.validate_cpp replay` is the Python
// reference). Its children are cpp/bin/osa_trader (replay, fills) and osa_prod's python/osa_yahoo (the Yahoo bars
// backup); nothing from osa_public.
// The fill check runs in C++ (`osa_trader fills`) when the day has a paper or live ledger
// (<data>/trading/webull/<mode>/<day>.jsonl); the report's Fill check section is rendered here.
// The day's 5 minute bars: one Alpaca SIP request for every pick (00:00-24:00 ET, 5Min, adjustment all, the
// provider's 4:00-20:00 window); a symbol Alpaca does not answer (or every symbol after an Alpaca error, or with
// OSA_MARKET_DATA=yahoo) through the day bars children: cpp/bin/osa_market_reader day (Alpaca + Finviz, C++) first and
// osa_prod's yfinance child (python/osa_yahoo yahoo_child day) as its backup, or the other way round in free mode
// (cpp/osa_fetch/data_feeds.h).
//
//   osa_sip_validate --data DIR --day YYYY-MM-DD [--shares N] [--now ISO] [--trader-replay paper|live|off]
//                    [--replay-from HH:MM] [--confidence-lookback N] [--request-delay S] [--python PY]
//                    [--record DIR | --inputs DIR]
//   osa_sip_validate --data DIR --confidence [--confidence-lookback N] [--now ISO]
//                    the confidence model alone (osa_sip_analyzer.py --confidence): rebuilt from validation/learning.jsonl,
//                    sip_confidence.json / .inc.html / .html written, exit 0; no list, no bars, no network
//
// Exit 0 validated, 10 nothing validated (no list, no bars), 130 stopped (SIGINT / SIGTERM / $OSA_CANCEL_FILE before
// anything was written), 1 an error, 2 usage (no Python fallback).
//
// NOTICE: Output is a rules based estimate from past bars. It is not financial advice.
// ----------------------------------------------------------- //

#include <cctype>
#include <signal.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "../osa_managers/market_calendar.h"
#include "alpaca_bars.h"
#include "sip_run_io.h"
#include "sip_run_select.h"
#include "sip_run_score.h"
#include "sip_run_html.h"
#include "py_json.h"
#include "validate_py.h"

namespace sipinputs { std::string py_float_repr(double x) { return siprun::py_repr(x); } }

namespace fs = std::filesystem;
using namespace sv;
using siprun::get;
using siprun::truthy;
using opt = std::optional<double>;

static std::string dumps(const json &j, int indent = -1) { return sipinputs::py_dumps(j, indent); }

// ------------------------------------------------------------------------------------------------- tools
static void logline(const char *level, const std::string &msg) {
  struct timeval tv; gettimeofday(&tv, nullptr);
  struct tm l; time_t t = tv.tv_sec; localtime_r(&t, &l);
  char b[64]; strftime(b, sizeof(b), "%Y-%m-%d %H:%M:%S", &l);
  fprintf(stderr, "%s,%03d %s osa_sip.validate: %s\n", b, (int)(tv.tv_usec / 1000), level, msg.c_str());
}
static std::string read_text(const fs::path &p) {
  std::ifstream f(p, std::ios::binary);
  if(!f) throw std::runtime_error("cannot read " + p.string());
  std::stringstream ss; ss << f.rdbuf(); return ss.str();
}
// storage.atomic_write_text: a temp file in the folder, chmod 644, rename; public files get public_text
static bool is_public(const fs::path &p) {
  std::vector<std::string> parts;
  for(auto &x : p) parts.push_back(x.string());
  for(auto &x : parts) if(x == "archive" || x == "proc") return false;
  for(size_t i = 0; i < parts.size(); i++) if(parts[i] == "var" && !(i == 1 && parts[0] == "/")) return false;
  return true;
}
static void atomic_write(const fs::path &path, std::string text) {
  std::string ext = path.extension().string();
  for(auto &c : ext) c = (char)std::tolower((unsigned char)c);
  if(is_public(path) && (ext == ".html" || ext == ".htm" || ext == ".json" || ext == ".csv" || ext == ".txt" || ext == ".md"))
    text = public_text(text);
  fs::create_directories(path.parent_path());
  std::string tmpl = (path.parent_path() / ("." + path.filename().string() + ".XXXXXX")).string();
  std::vector<char> buf(tmpl.begin(), tmpl.end());
  buf.push_back(0);
  int fd = mkstemp(buf.data());
  if(fd < 0) throw std::runtime_error("cannot write " + path.string());
  size_t off = 0;
  while(off < text.size()) {
    ssize_t w = write(fd, text.data() + off, text.size() - off);
    if(w <= 0) { close(fd); unlink(buf.data()); throw std::runtime_error("write failed " + path.string()); }
    off += (size_t)w;
  }
  close(fd);
  chmod(buf.data(), 0644);
  if(rename(buf.data(), path.c_str()) != 0) { unlink(buf.data()); throw std::runtime_error("rename failed " + path.string()); }
}
// storage.internal_twin: <root>/var/internal/<path under root> (proc/internal when only that exists)
static fs::path internal_twin(const fs::path &path) {
  std::vector<fs::path> parts(path.begin(), path.end());
  for(size_t i = 0; i < parts.size(); i++) {
    std::string p = parts[i].string();
    if(p == "screeners" || p == "profiles" || (p == "data" && i + 1 < parts.size() && parts[i + 1] == "fam")) {
      fs::path root;
      for(size_t k = 0; k < i; k++) root /= parts[k];
      fs::path nw = root / "var" / "internal", old = root / "proc" / "internal";
      fs::path base = (fs::exists(nw) || !fs::exists(old)) ? nw : old;
      for(size_t k = i; k < parts.size(); k++) base /= parts[k];
      return base;
    }
  }
  return {};
}
// storage.atomic_write_csv: the whole frame to the twin, the public frame to the file
static void write_csv(const siprun::Table2 &t, const fs::path &path) {
  if(is_public(path)) {
    fs::path twin = internal_twin(path);
    if(!twin.empty()) atomic_write(twin, siprun::to_csv(t));
    atomic_write(path, siprun::to_csv(siprun::public_table(t)));
    return;
  }
  atomic_write(path, siprun::to_csv(t));
}

static std::atomic<bool> g_cancel{false};
static void on_signal(int) { if(g_cancel.load()) _exit(130); g_cancel = true; }
static bool cancel_requested() {
  if(g_cancel.load()) return true;
  const char *p = std::getenv("OSA_CANCEL_FILE");
  return p && *p && fs::exists(p);
}
struct Cancelled : std::runtime_error { using std::runtime_error::runtime_error; };

static std::string iso_day(int64_t d) { int y, m, dd; osafetch::ymd_of(d, y, m, dd); char b[16]; snprintf(b, sizeof(b), "%04d-%02d-%02d", y, m, dd); return b; }
static int64_t parse_day(const std::string &s) {
  int y, m, d;
  if(sscanf(s.c_str(), "%d-%d-%d", &y, &m, &d) != 3) throw std::runtime_error("bad date " + s);
  return osafetch::dnum(y, m, d);
}
static std::string ymd8(int64_t d) { std::string s = iso_day(d); return s.substr(0, 4) + s.substr(5, 2) + s.substr(8, 2); }

// ------------------------------------------------------------------------------------------------- the clock
struct Clock { int y, mo, d, H, M, S, us; };            // datetime.datetime.now(): naive local (US Eastern)
static Clock parse_clock(const std::string &s) {
  Clock c{0, 0, 0, 0, 0, 0, 0};
  if(sscanf(s.c_str(), "%d-%d-%d", &c.y, &c.mo, &c.d) != 3) throw std::runtime_error("bad --now " + s);
  if(s.size() > 10) {
    sscanf(s.c_str() + 11, "%d:%d:%d", &c.H, &c.M, &c.S);
    size_t dot = s.find('.', 11);
    if(dot != std::string::npos) {
      std::string f;
      for(size_t i = dot + 1; i < s.size() && isdigit((unsigned char)s[i]); i++) f += s[i];
      while(f.size() < 6) f += '0';
      c.us = std::stoi(f.substr(0, 6));
    }
  }
  return c;
}
static Clock clock_now() {
  struct timeval tv; gettimeofday(&tv, nullptr);
  struct tm l; time_t t = tv.tv_sec; localtime_r(&t, &l);
  return {l.tm_year + 1900, l.tm_mon + 1, l.tm_mday, l.tm_hour, l.tm_min, l.tm_sec, (int)tv.tv_usec};
}
static std::string fmt_clock(const Clock &c, const char *f) {
  char b[64]; snprintf(b, sizeof(b), f, c.y, c.mo, c.d, c.H, c.M, c.S); return b;
}
static std::string clock_iso(const Clock &c) {
  std::string s = fmt_clock(c, "%04d-%02d-%02dT%02d:%02d:%02d");
  if(c.us) { char u[16]; snprintf(u, sizeof(u), ".%06d", c.us); s += u; }
  return s;
}

// ------------------------------------------------------------------------------------------------- options
struct Opts {
  fs::path data, record, replay;
  int64_t day = 0;
  int shares = 1000;
  Clock now{};
  std::string trader_mode = "paper", replay_from, python, request_delay = "2.0";
  int lookback = 0;
  fs::path repo;
} O;

// ------------------------------------------------------------------------------------------------- bars
struct Bar { int64_t t; double o, h, l, c; int64_t v; };
struct Answer { bool error = false; std::string why; std::vector<Bar> bars; };   // bars sorted, 4:00-20:00 ET
static std::map<std::string, std::string> g_recorded;    // file -> text

static void et_of(int64_t t, int64_t &day, int &minute) {
  struct tm l; time_t x = (time_t)t; localtime_r(&x, &l);
  day = osafetch::dnum(l.tm_year + 1900, l.tm_mon + 1, l.tm_mday);
  minute = l.tm_hour * 60 + l.tm_min;
}

static std::map<std::string, Answer> answers_from_lines(const std::string &text) {
  std::map<std::string, Answer> out;
  std::istringstream ss(text);
  std::string line;
  while(std::getline(ss, line)) {
    if(line.find_first_not_of(" \t\r") == std::string::npos) continue;
    json x = parse_py_json(line);
    Answer &a = out[x["s"].get<std::string>()];
    if(x.contains("error")) { a.error = true; a.why = x["error"].get<std::string>(); continue; }
    if(!x.contains("ts")) continue;                                  // {s, empty}
    a.bars.push_back({x["ts"].get<int64_t>(), x["o"].get<double>(), x["h"].get<double>(), x["l"].get<double>(),
                      x["c"].get<double>(), x["v"].get<int64_t>()});
  }
  for(auto &kv : out) if(!kv.second.bars.empty()) kv.second.error = false;
  return out;
}
static std::string lines_of(const std::string &s, const Answer &a) {
  if(a.error) return dumps(json{{"s", s}, {"error", a.why}}) + "\n";
  if(a.bars.empty()) return dumps(json{{"s", s}, {"empty", true}}) + "\n";
  std::string out;
  for(auto &b : a.bars) {
    json x = json::object();
    x["s"] = s; x["ts"] = b.t; x["o"] = b.o; x["h"] = b.h; x["l"] = b.l; x["c"] = b.c; x["v"] = b.v;
    out += dumps(x) + "\n";
  }
  return out;
}

static std::string python_exe() {
  if(!O.python.empty()) return O.python;
  const char *p = std::getenv("OSA_PYTHON");
  return p && *p ? p : "python3";
}

// a child process (argv: osa_trader replay / fills), cwd /; returns its exit code (-1 when it could not start)
static int run_child(const std::vector<std::string> &argv) {
  pid_t pid = fork();
  if(pid < 0) return -1;
  if(pid == 0) {
    if(chdir("/") != 0) _exit(127);
    std::vector<char *> a;
    for(auto &s : argv) a.push_back(const_cast<char *>(s.c_str()));
    a.push_back(nullptr);
    execvp(a[0], a.data());
    _exit(127);
  }
  int st = 0;
  while(waitpid(pid, &st, 0) < 0) { if(errno != EINTR) return -1; }
  return WIFEXITED(st) ? WEXITSTATUS(st) : 128 + (WIFSIGNALED(st) ? WTERMSIG(st) : 0);
}

static fs::path temp_file(const char *what) {
  char b[256]; snprintf(b, sizeof(b), "/tmp/osa_sip_validate_%s_%d_XXXXXX", what, (int)getpid());
  int fd = mkstemp(b);
  if(fd >= 0) close(fd);
  return b;
}

// The Yahoo backup of the day bars (YahooProvider.history_day(symbol, day, '5m')) for the symbols Alpaca did not
// answer: cpp/bin/osa_market_reader day SYMBOL DAY 5m, then osa_prod's own vendor child (python/osa_yahoo/yahoo_child.py
// day SYMBOL DAY 5m, yfinance) when it fails (free mode: yfinance first), one a symbol,
// 60 s each; no osa_public code (the owner 11/19: the code bases are split: osa_prod runs C++ and its vendor bridges only)
static fs::path prod_repo() {
  const char *r = std::getenv("OSA_REPO");
  if(r && *r) return r;
  std::error_code ec;
  return fs::read_symlink("/proc/self/exe", ec).parent_path().parent_path().parent_path();     // <repo>/cpp/bin/X
}
// The children in the data feeds switch's order (data_feeds.h): paid = cpp/bin/osa_market_reader (Alpaca + Finviz, C++)
// first and the yfinance child as its backup; free = yfinance first; OSA_YAHOO_CHILD_SOURCE=reader|yfinance forces one
static std::vector<std::string> day_child_order() {
  const char *f = std::getenv("OSA_YAHOO_CHILD_SOURCE");
  std::string forced = f ? f : "";
  if(forced == "reader" || forced == "yfinance") return {forced};
  if(osafeeds::mode() == "free") return {"yfinance", "reader"};
  return {"reader", "yfinance"};
}
static fs::path market_reader_bin() {
  const char *e = std::getenv("OSA_MARKET_READER");
  if(e && *e) return e;
  std::error_code ec;
  return fs::read_symlink("/proc/self/exe", ec).parent_path() / "osa_market_reader";
}
static std::map<std::string, Answer> python_bars(const std::vector<std::string> &symbols) {
  std::map<std::string, Answer> out;
  for(auto &s : symbols) {
    bool safe = !s.empty();
    for(unsigned char c : s) if(!(std::isalnum(c) || c == '.' || c == '-' || c == '^' || c == '=')) safe = false;
    if(!safe) { Answer bad; bad.error = true; bad.why = "not a ticker"; out[s] = bad; continue; }   // never into the shell
    json doc;
    std::string why;
    time_t t0 = std::time(nullptr);                 // one 60 s budget a symbol, shared by both children
    auto orderv = day_child_order();
    for(size_t ci = 0; ci < orderv.size(); ci++) {
      const std::string &src = orderv[ci];
      long left = 60 - (long)(std::time(nullptr) - t0);
      if(left < 2) { why += (why.empty() ? "" : "; ") + std::string("out of time"); break; }
      // the reader's share is 40 % when yfinance follows
      long budget = src == "reader" && ci + 1 < orderv.size() ? std::min(left, 24L) : left;
      std::string lim = std::to_string(budget);
      fs::path tmp = temp_file("ybars");
      std::string cmd = src == "reader"
          ? "cd / && OSA_MARKET_READER_DEADLINE=" + std::to_string((long long)std::time(nullptr) + budget) + " timeout " + lim + " '" +
            market_reader_bin().string() + "' day '" + s + "' " + iso_day(O.day) + " 5m > '" + tmp.string() + "' 2>/dev/null"
          : "cd / && PYTHONPATH='" + (prod_repo() / "python").string() + "' timeout " + lim + " " + python_exe() +
            " -m osa_yahoo.yahoo_child day '" + s + "' " + iso_day(O.day) + " 5m > '" + tmp.string() + "' 2>/dev/null";
      int rc = std::system(cmd.c_str());
      std::string text;
      try { text = read_text(tmp); } catch(const std::exception &) {}
      std::error_code ec; fs::remove(tmp, ec);
      doc = text.empty() ? json() : parse_py_json(text.substr(0, text.find('\n')));
      if(!doc.is_object()) { why += (why.empty() ? "" : "; ") + src + " answered no JSON (exit " + std::to_string(rc) + ")"; continue; }
      if(doc.contains("error")) { why += (why.empty() ? "" : "; ") + src + ": " + (doc["error"].is_string() ? doc["error"].get<std::string>() : std::string("error")); doc = json(); continue; }
      if(src != orderv.front()) logline("INFO", s + " day bars from the backup child (" + src + "): " + why);
      break;
    }
    Answer a;
    if(!doc.is_object()) { a.error = true; a.why = why.empty() ? "no child answered" : why; out[s] = a; continue; }
    if(doc.contains("bars") && doc["bars"].is_array())
      for(auto &r : doc["bars"]) {
        // a bar with a null / NaN price is skipped, a null volume is 0 (recheck 11/20: a null threw out of the run)
        if(!r.is_array() || r.size() < 6) continue;
        bool ok = true;
        for(int k = 0; k < 5; k++) if(!r[k].is_number() || r[k].get<double>() != r[k].get<double>()) ok = false;
        if(!ok) continue;
        double v = r[5].is_number() ? r[5].get<double>() : 0.0;
        a.bars.push_back({(int64_t)r[0].get<double>(), r[1].get<double>(), r[2].get<double>(), r[3].get<double>(), r[4].get<double>(),
                          v != v ? (int64_t)0 : (int64_t)v});
      }
    out[s] = a;
  }
  return out;
}

// provider.history_day(symbol, day, '5m') for every symbol
static std::map<std::string, Answer> day_bars(const std::vector<std::string> &symbols) {
  std::map<std::string, Answer> out;
  if(!O.replay.empty()) {
    fs::path p = O.replay / "bars_day.jsonl";
    auto all = answers_from_lines(fs::exists(p) ? read_text(p) : std::string());
    for(auto &s : symbols) out[s] = all.count(s) ? all[s] : Answer();
    return out;
  }
  std::vector<std::string> rest;
  const char *md = std::getenv("OSA_MARKET_DATA");
  std::string mode = md ? md : "";
  for(auto &c : mode) c = (char)std::tolower((unsigned char)c);
  std::string key = osafetch::secret("APCA_API_KEY_ID"), sec = osafetch::secret("APCA_API_SECRET_KEY");
  std::vector<std::string> ask;
  std::map<std::string, std::string> names;
  for(auto &s : symbols) { std::string a = osafetch::alpaca_symbol(s); if(a.empty()) rest.push_back(s); else { names[a] = s; ask.push_back(a); } }
  if(mode == "yahoo" || key.empty() || sec.empty() || ask.empty()) {
    for(auto &kv : names) rest.push_back(kv.second);
  } else {
    int64_t start = osafetch::et_epoch(O.day, 0, 0), end = osafetch::et_epoch(O.day + 1, 0, 0);
    std::map<std::string, std::map<int64_t, Bar>> keyed;
    try {
      for(size_t i = 0; i < ask.size(); i += 100) {
        std::string syms;
        for(size_t k = i; k < std::min(ask.size(), i + 100); k++) syms += (k > i ? "," : "") + ask[k];
        std::string token;
        for(int page = 0; page < 200; page++) {
          std::vector<std::pair<std::string, std::string>> q = {{"symbols", syms}, {"timeframe", "5Min"},
            {"start", osafetch::iso_utc(start)}, {"limit", "10000"}, {"feed", "sip"}, {"adjustment", "all"}, {"sort", "asc"},
            {"end", osafetch::iso_utc(end)}};
          if(!token.empty()) q.push_back({"page_token", token});
          std::string body = osafetch::http_get(std::string(osafetch::BARS_URL) + "?" + osafetch::query(q),
                                                {"APCA-API-KEY-ID: " + key, "APCA-API-SECRET-KEY: " + sec, "Accept: application/json"},
                                                30, {key, sec});
          nlohmann::json doc = nlohmann::json::parse(body);
          if(doc.contains("bars") && doc["bars"].is_object())
            for(auto it = doc["bars"].begin(); it != doc["bars"].end(); ++it) {
              if(!it->is_array()) continue;
              for(auto &r : *it) {
                struct tm tm{};
                std::string ts = r.value("t", "");
                if(!strptime(ts.c_str(), "%Y-%m-%dT%H:%M:%S", &tm)) continue;
                Bar b{(int64_t)timegm(&tm), r.value("o", 0.0), r.value("h", 0.0), r.value("l", 0.0), r.value("c", 0.0),
                      r.contains("v") && r["v"].is_number() ? (int64_t)r["v"].get<double>() : 0};
                int64_t d; int m; et_of(b.t, d, m);
                if(m >= 240 && m < 1200) keyed[it.key()][b.t] = b;        // the provider's 4:00-20:00, the last kept
              }
            }
          token = doc.contains("next_page_token") && doc["next_page_token"].is_string() ? doc["next_page_token"].get<std::string>() : "";
          if(token.empty()) break;
        }
      }
      for(auto &kv : names) {
        auto it = keyed.find(kv.first);
        if(it == keyed.end() || it->second.empty()) { rest.push_back(kv.second); continue; }
        Answer a;
        for(auto &e : it->second) a.bars.push_back(e.second);
        out[kv.second] = a;
      }
    } catch(const std::exception &e) {
      logline("WARNING", "Alpaca day bars: " + osafetch::redact(e.what(), {key, sec}) + ": the Yahoo backup for all");
      out.clear();
      rest.clear();
      for(auto &s : symbols) rest.push_back(s);
    }
  }
  if(!rest.empty()) {
    logline("INFO", std::to_string(rest.size()) + " symbol(s) through the backup children (osa_market_reader, osa_yahoo)");
    auto py = python_bars(rest);
    for(auto &kv : py) out[kv.first] = kv.second;
  }
  if(!O.record.empty()) {
    std::string &t = g_recorded["bars_day.jsonl"];
    std::set<std::string> done;
    for(auto &s : symbols) if(done.insert(s).second) t += lines_of(s, out[s]);
  }
  return out;
}

// the validation day's regular close minute: 960, or the early close (780 on 11/27) from the SIP manager's
// early_closes (review 11/20: the 13:00-16:00 after-hours bars counted as the session)
static int day_close_minute() {
  static const osacal::Closes c = osacal::from_env();
  return osacal::close_minute(iso_day(O.day), c);
}
// validate.regular_session: the 9:30-16:00 bars of the day (9:30 to the early close on an early close day)
static std::vector<Bar> regular_session(const Answer &a) {
  std::vector<Bar> out;
  int close = day_close_minute();
  for(auto &b : a.bars) { int64_t d; int m; et_of(b.t, d, m); if(d == O.day && m >= 570 && m < close) out.push_back(b); }
  std::stable_sort(out.begin(), out.end(), [](const Bar &x, const Bar &y) { return x.t < y.t; });
  return out;
}

// ------------------------------------------------------------------------------------------------- simulate
static json jopt(const opt &v) { return v ? json(*v) : json(nullptr); }
static double pymin(double a, double b) { return b < a ? b : a; }
static double pymax(double a, double b) { return b > a ? b : a; }
static std::string f2(double v) { return siprun::fmtf(v, 2); }

// `plan.get(a) or plan.get(b)`
static json or_get(const Row &r, const char *a, const char *b) { const json &x = get(r, a); return truthy(x) ? x : get(r, b); }

static json simulate(const Row &plan, const std::vector<Bar> &session, int shares) {
  opt buy1 = siprun::f(get(plan, "Buy_Start")), buy2 = siprun::f(or_get(plan, "Add_Price", "Buy_Average_Down"));
  opt stop0 = siprun::f(get(plan, "Stop_Exit"));
  std::vector<double> targets;
  for(int i = 1; i <= 4; i++) { opt t = siprun::f(get(plan, "Sell_Target_" + std::to_string(i))); if(t) targets.push_back(*t); }
  json out = json::object();
  out["Entered"] = false; out["Stopped"] = false; out["Shares_Filled"] = 0; out["Average_Entry"] = nullptr;
  out["Net_Dollars"] = 0.0; out["Net_Pct"] = nullptr; out["Exit_Reason"] = "no session data"; out["Targets_Hit"] = 0;
  out["Max_Up_Pct"] = nullptr; out["Max_Down_Pct"] = nullptr; out["Session_Open"] = nullptr; out["Session_High"] = nullptr;
  out["Session_Low"] = nullptr; out["Session_Close"] = nullptr;
  if(session.empty() || !buy1 || !stop0) return out;
  int leg = shares / 2, quarter = std::max(1, shares / 4);
  struct Leg { bool has; double level; int qty; };
  std::vector<Leg> legs = {{true, *buy1, leg}};
  if(buy2) legs.push_back({true, *buy2, shares - leg});
  long long filled = 0, position = 0;
  double cost = 0.0, proceeds = 0.0, stop = *stop0;
  int hits = 0;
  std::vector<double> remaining = targets;
  bool has_avg = false, stopped = false, has_reason = false;
  double avg = 0;
  std::string reason;
  double hi = session[0].h, lo = session[0].l;
  for(auto &b : session) { hi = std::max(hi, b.h); lo = std::min(lo, b.l); }
  out["Session_Open"] = nextday::py_round(session[0].o, 4); out["Session_High"] = nextday::py_round(hi, 4);
  out["Session_Low"] = nextday::py_round(lo, 4); out["Session_Close"] = nextday::py_round(session.back().c, 4);
  for(auto &b : session) {
    for(auto &L : legs)
      if(L.has && b.l <= L.level) {
        double fill = pymin(L.level, b.o);
        filled += L.qty; cost += fill * L.qty; position += L.qty;
        L = {false, 0, 0};
      }
    has_avg = filled > 0;
    if(has_avg) avg = cost / (double)filled;
    if(position > 0 && has_avg && b.l <= stop) {
      double fill = pymin(stop, b.o);
      proceeds += fill * (double)position;
      position = 0; stopped = true; has_reason = true; reason = "stopped at " + f2(stop);
      break;
    }
    if(position > 0)
      while(!remaining.empty() && b.h >= remaining[0]) {
        double target = remaining[0];
        remaining.erase(remaining.begin());
        long long sell = std::min((long long)quarter, position);
        proceeds += target * (double)sell;
        position -= sell;
        hits++;
        if(hits >= 2 && has_avg) stop = pymax(stop, avg);
        if(position <= 0) { has_reason = true; reason = "hit " + std::to_string(hits) + " of " + std::to_string(targets.size()) + " targets"; break; }
      }
  }
  if(position > 0) {
    double close = session.back().c;
    proceeds += close * (double)position;
    if(!has_reason) { has_reason = true; reason = hits ? std::to_string(hits) + " target(s), rest closed at " + f2(close) : "closed at the bell " + f2(close); }
    position = 0;
  }
  double net = proceeds - cost;
  bool avg_truthy = has_avg && avg != 0;
  out["Entered"] = filled > 0; out["Stopped"] = stopped; out["Shares_Filled"] = filled;
  out["Average_Entry"] = avg_truthy ? json(nextday::py_round(avg, 4)) : json(nullptr);
  out["Net_Dollars"] = nextday::py_round(net, 2);
  out["Net_Pct"] = cost != 0 ? json(nextday::py_round(net / cost, 4)) : json(nullptr);
  out["Targets_Hit"] = hits;
  out["Exit_Reason"] = has_reason && !reason.empty() ? reason : (!filled ? "never dipped to the start price" : "held");
  out["Max_Up_Pct"] = avg_truthy ? json(nextday::py_round(out["Session_High"].get<double>() / avg - 1, 4)) : json(nullptr);
  out["Max_Down_Pct"] = avg_truthy ? json(nextday::py_round(out["Session_Low"].get<double>() / avg - 1, 4)) : json(nullptr);
  return out;
}

static std::pair<std::string, std::string> classify(const json &sim) {
  if(!sim["Entered"].get<bool>()) return {"No entry", "Price never dipped to the start position, so no trade was taken"};
  int hits = sim["Targets_Hit"].get<int>();
  if(sim["Stopped"].get<bool>()) {
    double net = sim["Net_Pct"].get<double>();     // a stop means shares filled, so a cost
    return {"Loss (stopped)", "Stopped out for " + siprun::pct(net, 1, true) + " after " + std::to_string(hits) + " target(s)"};
  }
  if(sim["Net_Pct"].is_null()) return {"No result", sim["Exit_Reason"].get<std::string>()};
  double net = sim["Net_Pct"].get<double>();
  if(net > 0.002) {
    std::string peak = hits >= 4 ? "hit every target" : hits ? "hit " + std::to_string(hits) + " of 4 targets" : "closed in profit";
    return {"Win", peak + ", " + siprun::pct(net, 1, true) + " on the shares filled"};
  }
  if(net < -0.002) return {"Loss", "closed down " + siprun::pct(net, 1, true) + " (" + std::to_string(hits) + " target(s) hit)"};
  return {"Breakeven", "about flat (" + siprun::pct(net, 1, true) + ")"};
}

// ------------------------------------------------------------------------------------------------- the lists
static const std::regex STAMP_RE("_(\\d{8})_(\\d{6})\\.csv$");
struct ListFile { std::string stamp; fs::path path; };

static fs::path reports() { return O.data / "screeners" / "sip" / "reports"; }
static fs::path validation() { return O.data / "screeners" / "sip" / "validation"; }

// validate.archived_lists (the blended list's runs), oldest run first; a copy in archive wins over history's
static std::vector<ListFile> archived_lists(int64_t day, const std::regex &pattern, int days_before = 4) {
  std::string first = ymd8(day - days_before), last = ymd8(day);
  std::map<std::string, fs::path> found;
  for(fs::path folder : {reports() / "archive" / "history", reports() / "archive"}) {
    if(!fs::is_directory(folder)) continue;
    for(auto &e : fs::directory_iterator(folder)) {
      std::string n = e.path().filename().string();
      if(n.rfind("sip_daytrade_top10_", 0) != 0 || n.size() < 4 || n.substr(n.size() - 4) != ".csv") continue;
      std::smatch m;
      if(std::regex_search(n, m, STAMP_RE) && first <= m[1].str() && m[1].str() <= last && std::regex_match(n, pattern))
        found[n] = e.path();
    }
  }
  std::vector<ListFile> out;
  for(auto &kv : found) { std::smatch m; std::regex_search(kv.first, m, STAMP_RE); out.push_back({m[1].str() + m[2].str(), kv.second}); }
  std::stable_sort(out.begin(), out.end(), [](const ListFile &a, const ListFile &b) { return a.stamp < b.stamp; });
  return out;
}

static bool has_day(const Frame &f, const std::string &day) {
  for(auto &r : f.rows) { const json &v = get(r, "Session_Day"); if(siprun::py_obj_str(siprun::is_nan(v) ? json("nan") : v) == day) return true; }
  return false;
}
static std::string day_str(const json &v) { return siprun::is_nan(v) ? "nan" : siprun::py_obj_str(v); }
static std::vector<Row> for_day(const Frame &f, const std::string &day) {
  std::vector<Row> out;
  for(auto &r : f.rows) if(day_str(get(r, "Session_Day")) == day) out.push_back(r);
  return out;
}
static bool has_col(const Frame &f, const char *c) { return std::find(f.cols.begin(), f.cols.end(), c) != f.cols.end(); }

// validate.find_list_for_day: the newest list for the day made at or before its 9:30 open, else any list for it
static bool find_list_for_day(std::vector<Row> &out) {
  std::string di = iso_day(O.day), cutoff = ymd8(O.day) + "093000";
  static const std::regex blended("sip_daytrade_top10_\\d{8}_\\d{6}\\.csv");
  auto archive = archived_lists(O.day, blended);
  std::string best_stamp;
  Frame best;
  bool have = false;
  for(auto &lf : archive) {
    Frame f;
    try { f = read_frame(read_text(lf.path), "Ticker"); } catch(const std::exception &) { continue; }
    if(!has_col(f, "Session_Day") || !has_day(f, di)) continue;
    if(lf.stamp > cutoff) continue;
    if(!have || lf.stamp > best_stamp) { best_stamp = lf.stamp; best = f; have = true; }
  }
  if(have) { out = for_day(best, di); return true; }
  std::vector<fs::path> files;
  for(auto &lf : archive) files.push_back(lf.path);
  fs::path current = reports() / "sip_daytrade_top10.csv";
  if(fs::exists(current)) files.push_back(current);
  for(auto it = files.rbegin(); it != files.rend(); ++it) {
    Frame f;
    try { f = read_frame(read_text(*it), "Ticker"); } catch(const std::exception &) { continue; }
    if(has_col(f, "Session_Day") && has_day(f, di)) { out = for_day(f, di); return true; }
  }
  return false;
}

// short_validate.find_short_list
static bool find_short_list(std::vector<Row> &out) {
  static const std::regex re("^sip_daytrade_short_top10_(\\d{8})_(\\d{6})\\.csv$");
  struct F { std::string when; std::vector<std::string> parts; fs::path p; };
  std::vector<F> found;
  for(fs::path folder : {reports() / "archive", reports() / "archive" / "history"}) {
    if(!fs::is_directory(folder)) continue;
    for(auto &e : fs::directory_iterator(folder)) {
      std::string n = e.path().filename().string();
      std::smatch m;
      if(std::regex_match(n, m, re)) {
        F f{m[1].str() + m[2].str(), {}, e.path()};
        for(auto &x : e.path()) f.parts.push_back(x.string());
        found.push_back(f);
      }
    }
  }
  auto lt = [](const F &a, const F &b) { return a.when != b.when ? a.when < b.when : a.parts < b.parts; };
  std::sort(found.begin(), found.end(), lt);
  std::string cutoff = ymd8(O.day) + "093000", d8 = ymd8(O.day), first = ymd8(O.day - 4);
  std::vector<F> same, before;
  for(auto &f : found) {
    if(f.when.substr(0, 8) == d8) same.push_back(f);
    if(f.when <= cutoff && f.when.substr(0, 8) >= first) before.push_back(f);
  }
  const F *pick = !before.empty() ? &before.back() : !same.empty() ? &same.front() : nullptr;
  if(!pick) return false;
  Frame fr;
  try { fr = read_frame(read_text(pick->p)); } catch(const std::exception &) { return false; }
  out = has_col(fr, "Session_Day") ? for_day(fr, iso_day(O.day)) : fr.rows;
  return true;
}

// ------------------------------------------------------------------------------------------------- learning
static json features_of(const Row &pick) {
  static const char *FEATURES[] = {"Day_Trade_Score", "Collapse_Risk", "Sessions", "Warning_Count", "RVOL", "ATR_Pct",
                                   "Runup_P70", "Gain_To_Peak_Pct", "Reward_Risk", "AH_Change", "PM_Change",
                                   "Earnings_Timing", "Regression_Adj"};
  json f = json::object();
  for(auto k : FEATURES) f[k] = get(pick, k);
  const json &w = get(pick, "Warnings");
  if(truthy(w)) {
    std::string s = truthy(w) ? (w.is_string() ? w.get<std::string>() : siprun::py_obj_str(siprun::is_nan(w) ? json("nan") : w)) : "";
    f["Warning_Count"] = (int64_t)std::count(s.begin(), s.end(), ';') + 1;
  } else f["Warning_Count"] = 0;
  return f;
}

// validate.append_learning / the short twin: a day validated again replaces its earlier records
static std::string rewrite_learning(const fs::path &path, const std::vector<json> &records, bool migrate) {
  std::set<std::string> days;
  for(auto &r : records) days.insert(r.contains("session_day") && r["session_day"].is_string() ? r["session_day"].get<std::string>() : "\x01none");
  std::string kept;
  if(fs::exists(path)) {
    std::string text = read_text(path);
    std::istringstream ss(text);
    std::string line;
    std::vector<std::string> lines;
    // str.splitlines (\n, \r\n, \r)
    size_t a = 0;
    for(size_t i = 0; i <= text.size(); i++) {
      if(i == text.size() || text[i] == '\n' || text[i] == '\r') {
        if(i < text.size() || a < i) lines.push_back(text.substr(a, i - a));
        if(i < text.size() && text[i] == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
        a = i + 1;
      }
    }
    for(auto &l : lines) {
      std::string out = l;
      if(migrate) {
        try {
          json rec = parse_py_json(l);
          if(rec.is_object()) {
            const json &sd = get(rec, "session_day");
            std::string k = sd.is_string() ? sd.get<std::string>() : sd.is_null() ? "\x01none" : "\x02other";
            if(days.count(k)) continue;
            const json &feat = get(rec, "features");
            if(feat.is_object() && feat.contains("News_Tags")) { rec["features"].erase("News_Tags"); out = dumps(rec); }
          }
        } catch(const std::exception &) {}
      } else {
        if(l.find_first_not_of(" \t\r\f\v") == std::string::npos) continue;
        json rec = parse_py_json(l);                       // the short side: a bad line raises (as Python)
        const json &sd = get(rec, "session_day");
        if(sd.is_string() && sd.get<std::string>() == iso_day(O.day)) continue;
      }
      if(out.find_first_not_of(" \t\r\n\f\v") != std::string::npos) kept += out + "\n";
    }
  }
  for(auto &r : records) kept += dumps(r) + "\n";
  return kept;
}

// ------------------------------------------------------------------------------------------------- confidence
static const double WIN = 0.002;
static json rate(const std::vector<const json *> &rows) {
  std::vector<const json *> taken;
  for(auto *r : rows) if(truthy(get(*r, "entered"))) taken.push_back(r);
  std::vector<json> nets, wins, losses, dollars;
  for(auto *r : taken) { const json &n = get(*r, "net_pct"); if(!n.is_null()) nets.push_back(n); }
  for(auto &n : nets) { double v = n.get<double>(); if(v > WIN) wins.push_back(n); if(v <= WIN) losses.push_back(n); }
  for(auto *r : taken) { const json &d = get(*r, "net_dollars"); if(!d.is_null()) dollars.push_back(d); }
  json o = json::object();
  o["picks"] = rows.size(); o["taken"] = taken.size(); o["wins"] = wins.size();
  o["win_rate"] = nets.empty() ? json(nullptr) : json(nextday::py_round((double)wins.size() / (double)nets.size(), 4));
  o["avg_win"] = wins.empty() ? json(nullptr) : py_round_j(py_mean(wins), 4);
  o["avg_loss"] = losses.empty() ? json(nullptr) : py_round_j(py_mean(losses), 4);
  o["expectancy"] = nets.empty() ? json(nullptr) : py_round_j(py_mean(nets), 4);
  o["avg_dollars"] = taken.empty() ? json(nullptr) : py_round_j(py_mean(dollars), 2);
  return o;
}
static double jd(const json &v) { return v.is_null() ? 0.0 : v.get<double>(); }   // `x or 0` (a number or None)

// a dict key of a JSON value (Python equality: 1 == 1.0, the json module's one NaN object)
static std::string gkey(const json &v) {
  if(v.is_string()) return "s" + v.get<std::string>();
  if(v.is_boolean()) return std::string("n") + (v.get<bool>() ? "1.0" : "0.0");
  if(v.is_number()) { double d = v.get<double>(); return std::isnan(d) ? "nan" : "n" + siprun::py_repr(d); }
  if(v.is_null()) return "None";
  return "o" + v.dump();
}

template <class F>
static json by_group(const std::vector<json> &recs, F key) {
  std::vector<std::string> order;
  std::map<std::string, std::pair<json, std::vector<const json *>>> groups;
  for(auto &r : recs) {
    json g = key(r);
    std::string k = gkey(g);
    if(!groups.count(k)) { order.push_back(k); groups[k].first = g; }
    groups[k].second.push_back(&r);
  }
  std::vector<json> out;
  for(auto &k : order) {
    const json &g = groups[k].first;
    if(g.is_null() || (g.is_string() && g.get<std::string>().empty())) continue;
    json row = json::object();
    row["group"] = g;
    for(auto it = rate(groups[k].second).begin(); false;) (void)it;
    json rt = rate(groups[k].second);
    for(auto it = rt.begin(); it != rt.end(); ++it) row[it.key()] = it.value();
    out.push_back(row);
  }
  std::stable_sort(out.begin(), out.end(), [](const json &a, const json &b) { return -a["taken"].get<long long>() < -b["taken"].get<long long>(); });
  return json(out);
}

static const json &feat(const json &r, const char *k) {
  static const json none;
  const json &f = get(r, "features");
  if(f.is_null()) return none;
  if(!f.is_object()) throw std::runtime_error("features is not an object");
  return get(f, k);
}

static json confidence_build(const fs::path &path, int lookback) {
  std::vector<json> records;
  if(fs::exists(path)) {
    std::string text = read_text(path);
    size_t a = 0;
    for(size_t i = 0; i <= text.size(); i++) {
      if(i == text.size() || text[i] == '\n' || text[i] == '\r') {
        std::string line = text.substr(a, i - a);
        if(i < text.size() && text[i] == '\r' && i + 1 < text.size() && text[i + 1] == '\n') i++;
        a = i + 1;
        size_t b = line.find_first_not_of(" \t\f\v"), e = line.find_last_not_of(" \t\f\v");
        if(b == std::string::npos) continue;
        try { records.push_back(parse_py_json(line.substr(b, e - b + 1))); } catch(const std::exception &) { continue; }
      }
    }
  }
  if(lookback && !records.empty()) {
    std::set<std::string, std::greater<std::string>> days;
    for(auto &r : records) { const json &d = get(r, "session_day"); if(truthy(d) && d.is_string()) days.insert(d.get<std::string>()); }
    std::set<std::string> keep;
    int n = 0;
    for(auto &d : days) { if(n++ >= lookback) break; keep.insert(d); }
    std::vector<json> k;
    for(auto &r : records) { const json &d = get(r, "session_day"); if(d.is_string() && keep.count(d.get<std::string>())) k.push_back(r); }
    records = k;
  }
  std::vector<const json *> all;
  for(auto &r : records) all.push_back(&r);
  json overall = rate(all);
  // calibration
  static const struct { double lo, hi; const char *label; } BANDS[] = {{0, 40, "0-40"}, {40, 55, "40-55"}, {55, 70, "55-70"}, {70, 101, "70+"}};
  json calib = json::array();
  for(auto &b : BANDS) {
    std::vector<const json *> band;
    for(auto &r : records) { const json &p = get(r, "predicted_score"); if(!p.is_null() && b.lo <= p.get<double>() && p.get<double>() < b.hi) band.push_back(&r); }
    if(!band.empty()) {
      json row = json::object(); row["band"] = b.label;
      json rt = rate(band);
      for(auto it = rt.begin(); it != rt.end(); ++it) row[it.key()] = it.value();
      calib.push_back(row);
    }
  }
  json pats = json::object();
  pats["collapse_risk"] = by_group(records, [](const json &r) { return feat(r, "Collapse_Risk"); });
  pats["warning"] = by_group(records, [](const json &r) { return json(truthy(feat(r, "Warning_Count")) ? "had a warning" : "no warning"); });
  pats["session"] = by_group(records, [](const json &r) {
    const json &s = feat(r, "Sessions");
    std::string t = truthy(s) ? day_str(s) : "";
    return json(t.find("Pre-market") != std::string::npos ? "pre-market" : t.find("After hours") != std::string::npos ? "after hours" : "market hours");
  });
  pats["earnings"] = by_group(records, [](const json &r) { return json(truthy(feat(r, "Earnings_Timing")) ? "earnings in play" : "no earnings"); });
  // confidence_level
  json level = json::object();
  long long taken = overall["taken"].get<long long>();
  if(!taken) {
    level["score"] = 0.0; level["label"] = "No data"; level["basis"] = "No validated trades yet"; level["sample"] = 0; level["provisional"] = true;
  } else {
    double win = truthy(overall["win_rate"]) ? overall["win_rate"].get<double>() : 0, exp = truthy(overall["expectancy"]) ? overall["expectancy"].get<double>() : 0;
    double win_part = 55 * pymin(win / 0.60, 1.0);
    double exp_part = 30 * pymax(0.0, pymin(exp / 0.015, 1.0));
    double calib_part = 0.0;
    if(calib.size() >= 2 && !calib.back()["win_rate"].is_null() && !calib.front()["win_rate"].is_null())
      calib_part = calib.back()["win_rate"].get<double>() > calib.front()["win_rate"].get<double>() ? 15.0 : 5.0;
    double raw = win_part + exp_part + calib_part;
    bool provisional = taken < 20;
    double score = provisional ? raw * ((double)taken / 20.0) : raw;
    score = nextday::py_round(pymax(0.0, pymin(100.0, score)), 1);
    std::string label = score >= 70 ? "High" : score >= 45 ? "Moderate" : score >= 20 ? "Low" : "Very low";
    if(provisional) label += " (provisional)";
    level["score"] = score; level["label"] = label; level["sample"] = taken; level["provisional"] = provisional;
    level["basis"] = std::to_string(overall["wins"].get<long long>()) + " wins in " + std::to_string(taken) + " trades" +
                     (!provisional ? std::string() : ", only " + std::to_string(taken) + " of 20 results needed for a firm read");
  }
  // plans
  json plans = json::array();
  auto p0 = [](const json &v) { return siprun::pct(v.get<double>(), 0, false); };
  for(auto &row : pats["collapse_risk"])
    if(row["group"] == "High" && row["taken"].get<long long>() >= 5 && jd(row["win_rate"]) < 0.4)
      plans.push_back("High collapse-risk picks won only " + p0(row["win_rate"]) + " of the time (" + std::to_string(row["taken"].get<long long>()) +
                      " trades): raise their day trade penalty or drop them from the list.");
  for(auto &row : pats["warning"])
    if(row["group"] == "had a warning" && row["taken"].get<long long>() >= 5 && jd(row["win_rate"]) < 0.4)
      plans.push_back("Picks with a warning won " + p0(row["win_rate"]) + ": treat a warning as a reason to skip, not just to size down.");
  const json *best = nullptr;
  for(auto &r : pats["session"]) if(r["taken"].get<long long>() >= 5 && (!best || jd(r["win_rate"]) > jd((*best)["win_rate"]))) best = &r;
  if(best)
    plans.push_back(capitalize((*best)["group"].get<std::string>()) + " trades are the strongest at " + p0((*best)["win_rate"]) + " (" +
                    std::to_string((*best)["taken"].get<long long>()) + " trades): weight the list toward them.");
  if(!calib.empty() && !calib.back()["win_rate"].is_null() && !calib.front()["win_rate"].is_null() &&
     calib.back()["win_rate"].get<double>() <= calib.front()["win_rate"].get<double>())
    plans.push_back("A higher day trade score did not win more often yet: the score needs re-weighting once there are more results.");
  if(jd(overall["avg_loss"]) < -0.02)
    plans.push_back("The average loss is " + siprun::pct(overall["avg_loss"].get<double>(), 1, false) +
                    ": tighten the stop or lean more on Scale-in entries (smaller first size, cost-per-share remediation) on the lower-conviction picks.");
  if(plans.empty()) plans.push_back("Keep collecting results: no pattern is strong enough yet to change the rules.");
  std::set<std::string> days;
  for(auto &r : records) { const json &d = get(r, "session_day"); if(truthy(d)) days.insert(d.is_string() ? d.get<std::string>() : d.dump()); }
  json m = json::object();
  m["overall"] = overall; m["confidence"] = level; m["calibration"] = calib; m["patterns"] = pats; m["plans"] = plans;
  m["days"] = days.size();
  m["first_day"] = days.empty() ? json(nullptr) : json(*days.begin());
  m["last_day"] = days.empty() ? json(nullptr) : json(*days.rbegin());
  m["records"] = records.size();
  return m;
}

// ------------------------------------------------------------------------------------------------- HTML
using siprun::Col3;
static std::string crumbs2(const std::string &title) {
  return std::string("<nav class=\"osa-crumbs\" aria-label=\"Breadcrumb\"><a href=\"") + siprun::SITE_URL + "\">" + siprun::SITE_NAME +
         "</a><span aria-hidden=\"true\">/</span><a href=\"../reports/sip_report.inc.html\">Day trade</a>"
         "<span aria-hidden=\"true\">/</span><span>" + siprun::esc_s(title) + "</span></nav>";
}
static std::string commas_int(long long v) { return siprun::commas(std::to_string(v)); }
static std::string badge_cls(const std::string &text, const std::string &cls, bool big = false) {
  if(text.empty()) return "";
  std::string classes = "osa-badge";
  if(!cls.empty()) classes += " " + cls;
  if(big) classes += " osa-big";
  return "<span class=\"" + classes + "\">" + siprun::esc_s(text) + "</span>";
}
static std::string money(const json &v) { return siprun::money(v); }
static const char *VALIDATION_TITLE = "Day trade validation";
static const char *VALIDATION_DESCRIPTION = "What the trader would have done with the previous day trade lists (a replay of the paper "
                                            "trader), and a fixed-share check of each top 10 pick";
static const char *CONFIDENCE_TITLE = "Day trade confidence";
static const char *CONFIDENCE_DESCRIPTION = "Confidence in the SIP day trade model from its validated results, patterns learned and plans";
static const std::set<std::string> PUBLIC_DROP = {"Net_Dollars", "Shares_Filled", "Average_Entry", "Trader_Net", "Net", "Shares", "Cost",
                                                  "Avg_Buy", "Avg_Sell", "Exits", "Entry"};
static std::vector<Col3> public_cols(const std::vector<Col3> &c, bool pub) {
  std::vector<Col3> o;
  for(auto &x : c) if(!(pub && PUBLIC_DROP.count(x.key))) o.push_back(x);
  return o;
}
static const std::vector<Col3> RESULT_TABLE = {
  {"DT_Rank", "#", "int"}, {"Ticker", "Ticker", "text"}, {"Day_Trade_Score", "Score", "int"}, {"Collapse_Risk", "Risk", "badge"},
  {"Outcome", "Outcome", "badge"}, {"Net_Pct", "Net %", "spct"}, {"Net_Dollars", "Net $ (1000 sh)", "money"},
  {"Shares_Filled", "Shares", "int"}, {"Average_Entry", "Avg entry", "money"}, {"Targets_Hit", "Targets", "int"},
  {"Max_Up_Pct", "Max up", "spct"}, {"Max_Down_Pct", "Max down", "spct"}, {"Exit_Reason", "Exit", "text"},
  {"Trader_Net", "Trader $", "money"}, {"Trader_Result", "Trader", "text"}};
static const std::vector<Col3> TRADER_TABLE = {
  {"Ticker", "Ticker", "text"}, {"Session", "Session", "text"}, {"Entry", "Entry", "text"}, {"Exit_Mode", "Exit mode", "text"},
  {"Result", "Result", "text"}, {"Net", "Net $", "money"}, {"Net_Pct", "Net %", "spct"}, {"Shares", "Shares", "int"},
  {"Cost", "Cost", "money"}, {"Avg_Buy", "Avg buy", "money"}, {"Avg_Sell", "Avg sell", "money"}, {"Exits", "Exits", "text"}};

struct Replay { bool have = false; std::vector<Row> trades; json total, refused; std::set<std::string> unfilled; long long lists = 0; };

static std::string trader_section(const Replay &rp, bool pub) {
  if(!rp.have) return "";
  const json &t = rp.total.is_object() ? rp.total : json::object();
  json netj = truthy(get(t, "Net")) ? get(t, "Net") : json(0.0);
  double net = netj.get<double>();
  std::string cls = net > 0 ? "osa-up" : net < 0 ? "osa-down" : "";
  std::string wr = !get(t, "Win_Rate").is_null() ? siprun::hpct(get(t, "Win_Rate"), 0) : "&ndash;";
  auto val = [&](const char *k) { return t.contains(k) ? siprun::py_obj_str(t[k]) : std::string("0"); };
  std::string stat = badge_cls(val("Trades") + " trades", "") + badge_cls(val("Wins") + " wins", "osa-buy") +
                     badge_cls("win rate " + wr, "") + badge_cls(val("Orders") + " orders", "");
  std::string note = truthy(get(t, "Note")) ? "<p class=\"osa-note\">" + siprun::esc(get(t, "Note")) + ".</p>" : "";
  return std::string("<h2>Trader replay</h2>\n<p class=\"osa-sub\">The paper trader run again over the day, every 5 minute cycle from 4:00 to the 19:50 flatten, with\n"
         "its own settings: dollar position sizing, the position and exposure caps, the refusal checks, the pre-market and\n"
         "after-hours sessions and the end of day flatten. Each cycle reads the lists that had been written by then and the bars\n"
         "that had closed; orders fill against the bars after them. No fees.</p>\n<div class=\"osa-stats\">") + stat + "\n" +
         (pub ? std::string() : "<span class=\"osa-dt-total " + cls + "\">Trader replay net: " + money(netj) + "</span>") + "</div>\n" +
         siprun::sortable_table("osa-val-trader", public_cols(TRADER_TABLE, pub), rp.trades, pub ? "Net_Pct" : "Net", true, false,
                                "The trader would not have traded this day.") + "\n" + note;
}

// the day's fill check, {mode, rows} in Python's order (paper, live): report_validation._fills_section
using Fills = std::vector<std::pair<std::string, std::vector<Row>>>;

static const std::vector<Col3> FILL_TABLE = {        // broker/report.py FILL_TABLE
  {"Day", "Day", "text"}, {"Ticker", "Ticker", "ticker"}, {"Leg", "Leg", "text"}, {"Session", "Session", "text"},
  {"Placed", "Placed", "text"}, {"Seen", "Fill seen", "text"}, {"Shares", "Shares", "int"},
  {"Order_Price", "Order price", "dec2"}, {"Fill_Price", "Fill", "dec2"}, {"Bar_Low", "Bars low", "dec2"},
  {"Bar_High", "Bars high", "dec2"}, {"Minutes_Late", "Min late", "dec2"}, {"Gap_Dollars", "Gap $", "money"},
  {"Flags", "Why", "text"}};

static std::string fills_section(const Fills &fills) {
  if(fills.empty()) return "";
  std::string out;
  for(auto &mf : fills) {
    std::vector<Row> suspect;
    PySum gap;
    for(auto &r : mf.second) {
      if(truthy(get(r, "Suspect"))) suspect.push_back(r);
      const json &g = get(r, "Gap_Dollars");
      gap.add(truthy(g) ? g : json(0));
    }
    std::string title = mf.first;
    for(size_t i = 0; i < title.size(); i++) title[i] = (char)(i ? std::tolower((unsigned char)title[i]) : std::toupper((unsigned char)title[i]));
    out += "<h3>" + siprun::esc_s(title) + " fills: " + std::to_string(mf.second.size()) + " checked, " + std::to_string(suspect.size()) +
           " suspect, gap " + money(gap.value()) + "</h3>\n" +
           siprun::sortable_table("osa-val-fills-" + mf.first, FILL_TABLE, suspect, "Seen", false, false, "No suspect fills.");
  }
  return "<h2>Fill check</h2>\n<p class=\"osa-sub\">The broker's fills of the day against the 5 minute bars: a limit filled through its price, a fill\n"
         "outside the bars' range, or one seen more than 15 minutes after the price went through, is suspect.</p>\n" + out;
}

static std::string render_validation(const std::vector<Row> &rows_in, const json &total, const std::string &generated,
                                     const std::vector<std::string> &missing, const Replay &rp, bool pub,
                                     const Fills &fills = Fills()) {
  std::string day = iso_day(O.day);
  std::string wr = !get(total, "win_rate").is_null() ? siprun::hpct(get(total, "win_rate"), 0) : "&ndash;";
  std::string net = money(get(total, "net_dollars"));
  double nd = jd(get(total, "net_dollars"));
  std::string cls = nd > 0 ? "osa-up" : nd < 0 ? "osa-down" : "";
  std::vector<Row> rows = rows_in;
  std::string stat = badge_cls(siprun::py_obj_str(total["taken"]) + " of " + siprun::py_obj_str(total["picks"]) + " traded", "") +
                     badge_cls(siprun::py_obj_str(total["wins"]) + " wins", "osa-buy") + badge_cls("win rate " + wr, "");
  std::vector<Col3> cols;
  for(auto &c : RESULT_TABLE) if(rp.have || c.key.rfind("Trader_", 0) != 0) cols.push_back(c);
  cols = public_cols(cols, pub);
  std::string plan_head = rp.have ? "<h2>Plan check: " + commas_int(O.shares) + " shares a pick</h2>" : "";
  std::string miss;
  if(!missing.empty()) {
    std::string j;
    for(size_t i = 0; i < missing.size(); i++) j += (i ? ", " : "") + missing[i];
    miss = "<p class=\"osa-note\">No intraday data for: " + siprun::esc_s(j) + ".</p>";
  }
  std::string body = crumbs2(VALIDATION_TITLE) + "\n<h1>" + siprun::esc_s(VALIDATION_TITLE) + " &mdash; " + siprun::esc_s(day) + "</h1>\n" +
    trader_section(rp, pub) + "\n" + (pub ? std::string() : fills_section(fills)) + "\n" + plan_head + "\n" +
    "<p class=\"osa-sub\">What the day trade top 10 for " + siprun::esc_s(day) + " (the list made before the open) would have returned,\n"
    "trading a fixed " + commas_int(O.shares) + " shares per pick to the plan from the 9:30 bar: buy on the dips, sell a quarter at each target,\n"
    "break-even stop after Target 2, close the rest at the bell. A check of the plan levels, not of the trader: a fixed share\n"
    "count weighs a high-priced stock far more than a cheap one. No fees or slippage. Updated " + siprun::esc_s(generated) + "</p>\n"
    "<div class=\"osa-stats\">" + stat + "\n" +
    (pub ? std::string() : "<span class=\"osa-dt-total " + cls + "\">Net on " + commas_int(O.shares) + " shares each: " + net + "</span>") + "</div>\n" +
    siprun::sortable_table("osa-val", cols, rows, "DT_Rank", false, false, "No validated trades for this day.", "Why", "Why") + "\n" +
    miss + "\n" +
    "<p class=\"osa-note\">Net % is on the shares that actually filled; a pick only trades if the price dipped to the start\n"
    "position. \"No entry\" means it never dipped. A bar that touches both the stop and a target counts as the stop\n"
    "(pessimistic). This is an estimate from past 5 minute bars, not financial advice.</p>\n" + siprun::TABLE_SCRIPT;
  return siprun::fragment("validation", body);
}

static std::string rate_table(const std::string &id, const std::string &label, const json &rows) {
  std::vector<Col3> cols = {{label, label, "text"}, {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"},
                            {"Avg win", "Avg win", "spct"}, {"Avg loss", "Avg loss", "spct"}};
  std::vector<Row> recs;
  for(auto &r : rows) {
    Row x = json::object();
    x[label] = r["group"]; x["Trades"] = r["taken"]; x["Win rate"] = r["win_rate"]; x["Avg win"] = r["avg_win"]; x["Avg loss"] = r["avg_loss"];
    recs.push_back(x);
  }
  return siprun::sortable_table(id, cols, recs, "Trades", true, false, "No data yet.");
}

static std::string render_confidence(const json &m, const std::string &generated) {
  const json &c = m["confidence"], &o = m["overall"];
  opt sc = siprun::num(c["score"]);
  double score = sc && *sc != 0 ? *sc : 0;
  std::vector<Row> calib;
  for(auto &r : m["calibration"]) {
    Row x = json::object();
    x["Score band"] = r["band"]; x["Trades"] = r["taken"]; x["Win rate"] = r["win_rate"]; x["Avg result"] = r["expectancy"];
    calib.push_back(x);
  }
  std::vector<Col3> calib_cols = {{"Score band", "Score band", "text"}, {"Trades", "Trades", "int"}, {"Win rate", "Win rate", "pct"},
                                  {"Avg result", "Avg result", "spct"}};
  std::string plans;
  for(auto &p : m["plans"]) plans += "<li>" + siprun::esc(p) + "</li>";
  auto pp = [](const json &v, int d, bool s) { return v.is_null() ? std::string("&ndash;") : siprun::hpct(v, d, s); };
  std::string first = m["first_day"].is_null() ? "" : "(" + siprun::esc_s(siprun::py_obj_str(m["first_day"])) + " to " +
                                                      siprun::esc_s(siprun::py_obj_str(m["last_day"])) + ")";
  std::string hero = std::string("<section class=\"osa-hero\">\n<div>\n<h1>") + siprun::esc_s(CONFIDENCE_TITLE) + "</h1>\n"
    "<div class=\"osa-badges\">" + badge_cls(c["label"].get<std::string>(), score >= 45 ? "osa-buy" : score >= 20 ? "osa-warn" : "osa-sell", true) + "</div>\n"
    "<p class=\"osa-why\">" + siprun::esc(c["basis"]) + ". Over " + siprun::py_obj_str(m["days"]) + " session(s)\n" + first + ",\n" +
    siprun::py_obj_str(o["taken"]) + " trades taken, win rate " + pp(o["win_rate"], 0, false) + ",\n"
    "average result " + pp(o["expectancy"], 1, true) + " per trade.</p>\n</div>\n<div class=\"osa-hero-side\">\n"
    "<div class=\"osa-ring\" style=\"--p:" + siprun::fmtf(score, 0) + "\" title=\"Confidence 0-100\">\n"
    "<div><b>" + siprun::fmtf(score, 0) + "</b><span>confidence</span></div></div>\n"
    "<span class=\"osa-muted\">Updated " + siprun::esc_s(generated) + "</span>\n</div></section>";
  const json &pat = m["patterns"];
  std::string body = crumbs2(CONFIDENCE_TITLE) + "\n" + hero + "\n<div class=\"osa-grid\">\n<section class=\"osa-card\"><h2>Overall</h2><dl class=\"osa-kv\">\n"
    "<dt>Trades taken</dt><dd>" + siprun::py_obj_str(o["taken"]) + " of " + siprun::py_obj_str(o["picks"]) + "</dd>\n"
    "<dt>Win rate</dt><dd>" + pp(o["win_rate"], 0, false) + "</dd>\n"
    "<dt>Average win</dt><dd>" + pp(o["avg_win"], 1, true) + "</dd>\n"
    "<dt>Average loss</dt><dd>" + pp(o["avg_loss"], 1, true) + "</dd>\n"
    "<dt>Expectancy / trade</dt><dd>" + pp(o["expectancy"], 2, true) + "</dd>\n"
    "<dt>Average $ / trade</dt><dd>" + money(o["avg_dollars"]) + "</dd>\n"
    "</dl></section>\n<section class=\"osa-card\"><h2>Score calibration</h2>\n"
    "<p class=\"osa-small\">Does a higher day trade score really win more often?</p>\n" +
    siprun::sortable_table("osa-calib", calib_cols, calib, "Score band", false, false, "No data yet.") + "\n</section>\n</div>\n"
    "<h2 style=\"margin-top:22px\">Patterns learned</h2>\n<div class=\"osa-grid\">\n"
    "<section class=\"osa-card\"><h2>By collapse risk</h2>" + rate_table("osa-pat-risk", "Collapse risk", pat["collapse_risk"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>Warning vs none</h2>" + rate_table("osa-pat-warn", "Group", pat["warning"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>By session</h2>" + rate_table("osa-pat-sess", "Session", pat["session"]) + "</section>\n"
    "<section class=\"osa-card\"><h2>Earnings in play</h2>" + rate_table("osa-pat-earn", "Group", pat["earnings"]) + "</section>\n"
    "</div>\n<section class=\"osa-card osa-wide\" style=\"margin-top:16px\"><h2>Plan to maximize gains and minimize losses</h2>\n"
    "<ul class=\"osa-dt-rules\">" + plans + "</ul></section>\n"
    "<p class=\"osa-note\">Rules based and explainable: every number comes from the recorded results of past day trade lists.\n"
    "A higher day trade score should win more often and the stop should cap the losses; the plans above say what the\n"
    "results suggest changing. Not financial advice.</p>\n" + siprun::TABLE_SCRIPT;
  return siprun::fragment("confidence", body);
}

// ------------------------------------------------------------------------------------------------- run
static std::vector<std::string> RESULT_COLUMNS = {
  "DT_Rank", "Session_Day", "Ticker", "Day_Trade_Score", "Collapse_Risk", "Outcome", "Net_Pct", "Net_Dollars", "Shares_Filled",
  "Average_Entry", "Exit_Reason", "Targets_Hit", "Max_Up_Pct", "Max_Down_Pct", "Reference_Price", "Buy_Start", "Add_Price",
  "Stop_Exit", "Sell_Target_1", "Sell_Target_4", "Session_Open", "Session_High", "Session_Low", "Session_Close", "Why",
  "Predicted_Peak_Pct", "Hit_Target_1", "Stopped", "Entered", "Trader_Result", "Trader_Net", "Trader_Shares", "Trader_Session"};
static const std::vector<std::string> TRADER_COLUMNS = {"Day", "Ticker", "Session", "Entry", "Exit_Mode", "Result", "Net", "Net_Pct",
                                                        "Shares", "Cost", "Avg_Buy", "Avg_Sell", "Exits"};

static void write_css() { atomic_write(O.data / "screeners" / "sip" / "css" / siprun::CSS_FILE, siprun::STYLESHEET); }

static bool public_enabled() {
  const char *v = std::getenv("OSA_PUBLIC_FRAGMENTS");
  std::string s = v ? v : "on";
  size_t b = s.find_first_not_of(" \t\r\n"), e = s.find_last_not_of(" \t\r\n");
  s = b == std::string::npos ? "" : s.substr(b, e - b + 1);
  for(auto &c : s) c = (char)std::tolower((unsigned char)c);
  return !(s == "off" || s == "0" || s == "no" || s == "false");
}

// storage.prune_runs: the files of the newest `keep` run stamps stay, older runs move to <dir>/history
static void prune_runs(const fs::path &dir, size_t keep) {
  if(!fs::is_directory(dir)) return;
  static const std::regex re("_(\\d{8}_\\d{6})\\.(csv|png|html)$");
  std::map<std::string, std::vector<fs::path>> by;
  for(auto &e : fs::directory_iterator(dir)) {
    std::smatch m;
    std::string n = e.path().filename().string();
    if(std::regex_search(n, m, re) && e.is_regular_file()) by[m[1].str()].push_back(e.path());
  }
  if(by.size() <= keep) return;
  size_t old = by.size() - keep, i = 0;
  fs::create_directories(dir / "history");
  for(auto &kv : by) {
    if(i++ >= old) break;
    for(auto &p : kv.second) {
      std::error_code ec;
      fs::rename(p, dir / "history" / p.filename(), ec);
      if(ec) logline("WARNING", "could not archive " + p.string());
    }
  }
}

static Replay trader_replay() {
  Replay rp;
  fs::path out = temp_file("replay");
  // osa_prod: the C++ trader's replay (cpp/bin/osa_trader replay, next to this program; OSA_TRADER_BIN overrides)
  std::string trader_bin;
  if(const char *tb = std::getenv("OSA_TRADER_BIN"); tb && *tb) trader_bin = tb;
  else {
    std::error_code ec;
    trader_bin = (fs::read_symlink("/proc/self/exe", ec).parent_path() / "osa_trader").string();
  }
  std::vector<std::string> argv = {trader_bin, "replay", "--data-dir", O.data.string(), "--day",
                                   iso_day(O.day), "--mode", O.trader_mode, "--now", clock_iso(O.now), "--out", out.string()};
  if(!O.replay_from.empty()) { argv.push_back("--replay-from"); argv.push_back(O.replay_from); }
  if(!O.record.empty()) { argv.push_back("--record"); argv.push_back(O.record.string()); }
  if(!O.replay.empty()) { argv.push_back("--inputs"); argv.push_back(O.replay.string()); }
  logline("INFO", "trader replay " + iso_day(O.day) + " (" + O.trader_mode + " settings): " + std::string("the C++ trader (osa_trader replay)"));
  int rc = run_child(argv);
  std::string text;
  try { text = read_text(out); } catch(const std::exception &) {}
  std::error_code ec; fs::remove(out, ec);
  if(rc != 0 || text.empty()) { logline("ERROR", "trader replay of " + iso_day(O.day) + " failed: the child exited " + std::to_string(rc)); return rp; }
  json doc = parse_py_json(text);
  if(!truthy(get(doc, "ok"))) { logline("ERROR", "trader replay of " + iso_day(O.day) + " failed: " + siprun::py_obj_str(get(doc, "error"))); return rp; }
  rp.lists = get(doc, "lists").get<long long>();
  if(!rp.lists) return rp;                                      // no archived lists: nothing to replay
  rp.have = true;
  for(auto &t : doc["trades"]) rp.trades.push_back(t);
  rp.total = doc["total"];
  rp.refused = doc["refused"];
  for(auto &u : doc["unfilled"]) rp.unfilled.insert(u.get<std::string>());
  return rp;
}

// pipeline.check_fills: osa_trader fills (the C++ fill check), only when the day has a paper or live ledger (no ledger: nothing to check)
static Fills check_fills() {
  Fills fills;
  std::string day = iso_day(O.day);
  bool any = false;
  for(const char *mode : {"paper", "live"})
    if(fs::exists(O.data / "trading" / "webull" / mode / (day + ".jsonl"))) any = true;
  if(!any) return fills;
  fs::path out = temp_file("fills");
  // the C++ fill check (osa_trader fills: fillcheck.h); no Python rollback (the owner 11/19: "there is no python fall back")
  std::vector<std::string> argv;
  {
    std::string trader_bin;
    if(const char *tb = std::getenv("OSA_TRADER_BIN"); tb && *tb) trader_bin = tb;
    else { std::error_code e2; trader_bin = (fs::read_symlink("/proc/self/exe", e2).parent_path() / "osa_trader").string(); }
    argv = {trader_bin, "fills", "--data-dir", O.data.string(), "--day", day, "--now", clock_iso(O.now), "--out", out.string()};
  }
  if(!O.record.empty()) { argv.push_back("--record"); argv.push_back(O.record.string()); }
  if(!O.replay.empty()) { argv.push_back("--inputs"); argv.push_back(O.replay.string()); }
  int rc = run_child(argv);
  std::string text;
  try { text = read_text(out); } catch(const std::exception &) {}
  std::error_code ec; fs::remove(out, ec);
  if(rc != 0 || text.empty()) { logline("ERROR", "fill check of " + day + " failed: osa_trader fills exited " + std::to_string(rc) + " (no Python fallback)"); return fills; }
  json doc = parse_py_json(text);
  if(!truthy(get(doc, "ok"))) { logline("ERROR", "fill check of " + day + " failed: " + siprun::py_obj_str(get(doc, "error"))); return fills; }
  for(auto &mf : doc["fills"]) {
    std::vector<Row> rows;
    for(auto &r : mf[1]) rows.push_back(r);
    if(!rows.empty()) fills.emplace_back(mf[0].get<std::string>(), rows);
  }
  return fills;
}

// ---- the confidence model (pipeline.run_confidence): after a validation, and alone with --confidence
static void run_confidence(const std::string &generated) {
  write_css();
  json model = confidence_build(validation() / "learning.jsonl", O.lookback);
  atomic_write(validation() / "sip_confidence.json", dumps(model, 2));
  std::string cfrag = render_confidence(model, generated);
  atomic_write(validation() / "sip_confidence.inc.html", cfrag);
  atomic_write(validation() / "sip_confidence.html",
               siprun::standalone_page(CONFIDENCE_TITLE, cfrag, std::string("../css/") + siprun::CSS_FILE, CONFIDENCE_DESCRIPTION));
  logline("INFO", "confidence " + siprun::py_obj_str(model["confidence"]["score"]) + " (" + model["confidence"]["label"].get<std::string>() +
                  ") from " + siprun::py_obj_str(model["records"]) + " records over " + siprun::py_obj_str(model["days"]) + " day(s)");
}

// --confidence (osa_sip_analyzer.py --confidence): rebuild the confidence model from the learning database and exit;
// no list, no bars, no network
static int confidence_only() {
  std::string generated = fmt_clock(O.now, "%04d-%02d-%02d %02d:%02d:%02d");
  for(fs::path p : {O.data / "screeners" / "sip" / "css", validation() / "archive"}) fs::create_directories(p);
  run_confidence(generated);
  return 0;
}

static int run() {
  std::string day = iso_day(O.day);
  std::string generated = fmt_clock(O.now, "%04d-%02d-%02d %02d:%02d:%02d"), stamp = fmt_clock(O.now, "%04d%02d%02d_%02d%02d%02d");
  for(fs::path p : {O.data / "logs", reports(), reports() / "archive", reports() / "charts", reports() / "archive" / "charts",
                    O.data / "screeners" / "sip" / "quotes", O.data / "screeners" / "sip" / "watchlists" / "archive",
                    O.data / "screeners" / "sip" / "css", validation() / "archive", O.data / "data" / "market_data"})
    fs::create_directories(p);
  // ---- validate_day: the list and the bars (nothing written before the cancel checks are past)
  std::vector<Row> picks, shorts;
  bool have_list = find_list_for_day(picks);
  bool have_shorts = find_short_list(shorts);
  std::vector<std::string> need;
  std::set<std::string> seen;
  auto ticker_of = [](const Row &p) { const json &t = get(p, "Ticker"); return siprun::is_nan(t) ? std::string("nan") : siprun::py_obj_str(t); };
  if(have_list) for(auto &p : picks) if(seen.insert(ticker_of(p)).second) need.push_back(ticker_of(p));
  if(have_shorts) for(auto &p : shorts) if(seen.insert(ticker_of(p)).second) need.push_back(ticker_of(p));
  if(cancel_requested()) throw Cancelled("stop requested (validation, between picks)");
  std::map<std::string, Answer> bars = day_bars(need);
  if(cancel_requested()) throw Cancelled("stop requested (validation, between picks)");
  write_css();
  std::vector<Row> rows;
  std::vector<std::string> missing;
  std::vector<json> records;
  if(!have_list || picks.empty()) logline("ERROR", "no day trade list found for " + day);
  else {
    for(auto &pick : picks) {
      std::string symbol = ticker_of(pick);
      const Answer &a = bars[symbol];
      if(a.error) { logline("WARNING", symbol + ": no intraday bars for " + day + ": " + a.why); missing.push_back(symbol); continue; }
      auto session = regular_session(a);
      if(session.empty()) { missing.push_back(symbol); continue; }
      json sim = simulate(pick, session, O.shares);
      auto oc = classify(sim);
      Row row = json::object();
      row["DT_Rank"] = get(pick, "DT_Rank"); row["Session_Day"] = day; row["Ticker"] = symbol;
      row["Day_Trade_Score"] = jopt(siprun::f(get(pick, "Day_Trade_Score"))); row["Collapse_Risk"] = get(pick, "Collapse_Risk");
      row["Outcome"] = oc.first; row["Why"] = oc.second; row["Predicted_Peak_Pct"] = jopt(siprun::f(get(pick, "Gain_To_Peak_Pct")));
      row["Hit_Target_1"] = sim["Targets_Hit"].get<int>() >= 1;
      row["Reference_Price"] = jopt(siprun::f(get(pick, "Reference_Price"))); row["Buy_Start"] = jopt(siprun::f(get(pick, "Buy_Start")));
      row["Add_Price"] = jopt(siprun::f(or_get(pick, "Add_Price", "Buy_Average_Down"))); row["Stop_Exit"] = jopt(siprun::f(get(pick, "Stop_Exit")));
      row["Sell_Target_1"] = jopt(siprun::f(get(pick, "Sell_Target_1"))); row["Sell_Target_4"] = jopt(siprun::f(get(pick, "Sell_Target_4")));
      for(auto it = sim.begin(); it != sim.end(); ++it) row[it.key()] = it.value();
      rows.push_back(row);
      json rec = json::object();
      rec["session_day"] = day; rec["ticker"] = symbol; rec["rank"] = get(pick, "DT_Rank"); rec["features"] = features_of(pick);
      rec["outcome"] = oc.first; rec["net_pct"] = sim["Net_Pct"]; rec["net_dollars"] = sim["Net_Dollars"];
      rec["targets_hit"] = sim["Targets_Hit"]; rec["stopped"] = sim["Stopped"]; rec["entered"] = sim["Entered"]; rec["why"] = oc.second;
      rec["predicted_score"] = jopt(siprun::f(get(pick, "Day_Trade_Score"))); rec["shares"] = O.shares;
      records.push_back(rec);
      char line[512];
      double np = sim["Net_Pct"].is_null() ? 0.0 : sim["Net_Pct"].get<double>();
      snprintf(line, sizeof(line), "  %-7s rank %s  %-14s %+6.2f%%  %s", symbol.c_str(), siprun::py_obj_str(get(pick, "DT_Rank")).c_str(),
               oc.first.c_str(), 100 * np, oc.second.c_str());
      logline("INFO", line);
    }
    if(!records.empty()) atomic_write(validation() / "learning.jsonl", rewrite_learning(validation() / "learning.jsonl", records, true));
  }
  // ---- the short list (its own files; a failure leaves the long side as it is)
  try {
    if(have_shorts && !shorts.empty()) {
      std::vector<Row> srows;
      std::vector<json> srecs;
      for(auto &pick : shorts) {
        std::string symbol = ticker_of(pick);
        const Answer &a = bars[symbol];
        if(a.error) { logline("WARNING", symbol + ": no bars for the short validation: " + a.why); continue; }
        auto session = regular_session(a);
        if(session.empty()) continue;
        const json &rj = truthy(get(pick, "Reference_Price")) ? get(pick, "Reference_Price") : get(pick, "Close");
        double ref = siprun::f(rj) ? *siprun::f(rj) : (siprun::is_nan(rj) ? NaN : throw std::runtime_error("no reference price"));
        auto mir = [&](const json &v) { opt x = siprun::f(v); if(!x && !siprun::is_nan(v)) throw std::runtime_error("bad short level"); return 2 * ref - (x ? *x : NaN); };
        auto need_key = [&](const char *k) -> const json & { if(!pick.contains(k)) throw std::runtime_error(std::string("KeyError ") + k); return pick[k]; };
        Row plan = json::object();
        plan["Buy_Start"] = mir(need_key("Short_Entry")); plan["Add_Price"] = mir(need_key("Short_Add")); plan["Stop_Exit"] = mir(need_key("Stop_Cover"));
        for(int i = 1; i <= 4; i++) plan["Sell_Target_" + std::to_string(i)] = mir(need_key(("Cover_Target_" + std::to_string(i)).c_str()));
        std::vector<Bar> mb;
        for(auto &b : session) mb.push_back({b.t, 2 * ref - b.o, 2 * ref - b.l, 2 * ref - b.h, 2 * ref - b.c, b.v});
        json sim = simulate(plan, mb, O.shares);
        for(const char *k : {"Average_Entry", "Session_Open", "Session_Close"})
          if(!sim[k].is_null()) sim[k] = nextday::py_round(2 * ref - sim[k].get<double>(), 4);
        if(!sim["Session_High"].is_null() && !sim["Session_Low"].is_null()) {
          double hi = sim["Session_High"].get<double>(), lo = sim["Session_Low"].get<double>();
          sim["Session_High"] = nextday::py_round(2 * ref - lo, 4); sim["Session_Low"] = nextday::py_round(2 * ref - hi, 4);
        }
        if(sim["Shares_Filled"].get<long long>() && truthy(sim["Average_Entry"]))
          sim["Net_Pct"] = nextday::py_round(sim["Net_Dollars"].get<double>() / (sim["Average_Entry"].get<double>() * (double)sim["Shares_Filled"].get<long long>()), 4);
        json up = sim["Max_Up_Pct"];
        sim["Max_Up_Pct"] = sim["Max_Down_Pct"]; sim["Max_Down_Pct"] = up;
        auto oc = classify(sim);
        Row row = json::object();
        row["ST_Rank"] = get(pick, "ST_Rank"); row["Side"] = "short"; row["Session_Day"] = day; row["Ticker"] = symbol;
        row["Short_Score"] = get(pick, "Short_Score"); row["Squeeze_Risk"] = get(pick, "Squeeze_Risk"); row["Outcome"] = oc.first;
        row["Why"] = oc.second; row["Hit_Target_1"] = sim["Targets_Hit"].get<int>() >= 1; row["Short_Entry"] = get(pick, "Short_Entry");
        row["Stop_Cover"] = get(pick, "Stop_Cover"); row["Cover_Target_1"] = get(pick, "Cover_Target_1");
        for(auto it = sim.begin(); it != sim.end(); ++it) row[it.key()] = it.value();
        srows.push_back(row);
        json f = json::object();
        f["Short_Score"] = get(pick, "Short_Score"); f["Squeeze_Risk"] = get(pick, "Squeeze_Risk"); f["RVOL"] = get(pick, "RVOL");
        f["ATR_Pct"] = get(pick, "ATR_Pct"); f["Reward_Risk"] = get(pick, "Reward_Risk"); f["Day_Trade_Score"] = get(pick, "Short_Score");
        f["Collapse_Risk"] = get(pick, "Squeeze_Risk");
        json rec = json::object();
        rec["session_day"] = day; rec["ticker"] = symbol; rec["rank"] = get(pick, "ST_Rank"); rec["side"] = "short"; rec["features"] = f;
        rec["outcome"] = oc.first; rec["net_pct"] = sim["Net_Pct"]; rec["net_dollars"] = sim["Net_Dollars"]; rec["targets_hit"] = sim["Targets_Hit"];
        rec["stopped"] = sim["Stopped"]; rec["entered"] = sim["Entered"]; rec["why"] = oc.second; rec["predicted_score"] = get(pick, "Short_Score");
        rec["shares"] = O.shares;
        srecs.push_back(rec);
      }
      if(!srows.empty()) {
        siprun::Table2 t = siprun::make_table(srows, siprun::columns_of(srows));
        siprun::round4(t);
        write_csv(t, validation() / ("sip_validation_" + day + "_short.csv"));
        fs::path lp = validation() / "learning_short.jsonl";
        atomic_write(lp, rewrite_learning(lp, srecs, false));
        try {
          json m = confidence_build(lp, 0);
          m["side"] = "short";
          atomic_write(validation() / "sip_confidence_short.json", dumps(m, 1));
        } catch(const std::exception &e) { logline("WARNING", std::string("short confidence model not built: ") + e.what()); }
        logline("INFO", "validated " + std::to_string(srows.size()) + " short picks for " + day);
      }
    }
  } catch(const std::exception &e) {
    logline("ERROR", "short validation of " + day + " failed: " + e.what());
  }
  bool validated = !rows.empty();
  if(!rows.empty() || !missing.empty()) {
    // ---- summary
    std::vector<const Row *> taken, wins;
    for(auto &r : rows) if(r["Entered"].get<bool>()) taken.push_back(&r);
    for(auto *r : taken) if(jd((*r)["Net_Pct"]) > 0.002) wins.push_back(r);
    PySum net, cost, sw, sl;
    for(auto *r : taken) {
      const json &nd = (*r)["Net_Dollars"];
      net.add(truthy(nd) ? nd : json(0));
      const json &ae = (*r)["Average_Entry"], &sf = (*r)["Shares_Filled"];
      json a = truthy(ae) ? ae : json(0), s = truthy(sf) ? sf : json(0);
      if(a.is_number_integer() && s.is_number_integer()) cost.add((int64_t)(a.get<long long>() * s.get<long long>()));
      else cost.add(a.get<double>() * s.get<double>());
    }
    long long nl = 0;
    for(auto *r : wins) sw.add((*r)["Net_Pct"]);
    for(auto *r : taken) if(jd((*r)["Net_Pct"]) <= 0.002) { sl.add((*r)["Net_Pct"]); nl++; }
    json total = json::object();
    json netv = net.value(), costv = cost.value();
    total["picks"] = rows.size(); total["taken"] = taken.size(); total["wins"] = wins.size();
    total["win_rate"] = taken.empty() ? json(nullptr) : json((double)wins.size() / (double)taken.size());
    total["net_dollars"] = py_round_j(netv, 2);
    total["net_pct"] = jd(costv) != 0 ? json(nextday::py_round(netv.get<double>() / costv.get<double>(), 4)) : json(nullptr);
    total["shares"] = O.shares;
    // ---- the trader replay (the C++ trader, a child), after the learning records are written (as in Python)
    Replay rp;
    if(O.trader_mode != "off") {
      try { rp = trader_replay(); }
      catch(const std::exception &e) { logline("ERROR", "trader replay of " + day + " failed: " + e.what()); rp = Replay(); }
      if(rp.have) {
        std::map<std::string, const Row *> by;
        for(auto &t : rp.trades) by[siprun::py_obj_str(get(t, "Ticker"))] = &t;
        for(auto &r : rows) {
          std::string tk = r["Ticker"].get<std::string>();
          auto it = by.find(tk);
          if(it != by.end()) {
            r["Trader_Result"] = get(*it->second, "Result"); r["Trader_Net"] = get(*it->second, "Net");
            r["Trader_Shares"] = get(*it->second, "Shares"); r["Trader_Session"] = get(*it->second, "Session");
          } else {
            json reason = rp.unfilled.count(tk) ? json("entry orders never filled") : get(rp.refused, tk);
            r["Trader_Result"] = truthy(reason) ? "not traded: " + siprun::py_obj_str(reason) : std::string("not traded");
            r["Trader_Net"] = 0.0; r["Trader_Shares"] = 0; r["Trader_Session"] = "";
          }
        }
        write_csv(siprun::make_table(rp.trades, TRADER_COLUMNS), validation() / ("sip_validation_" + day + "_trader.csv"));
      }
    }
    // ---- the CSVs, the reports, the archive
    std::vector<std::string> present = siprun::columns_of(rows), cols;
    for(auto &c : RESULT_COLUMNS) if(std::find(present.begin(), present.end(), c) != present.end()) cols.push_back(c);
    for(auto &c : present) if(std::find(cols.begin(), cols.end(), c) == cols.end()) cols.push_back(c);
    siprun::Table2 t = siprun::make_table(rows, cols);
    siprun::round4(t);
    write_csv(t, validation() / ("sip_validation_" + day + ".csv"));
    write_csv(t, validation() / "archive" / ("sip_validation_" + day + "_" + stamp + ".csv"));
    Fills fills;
    try { fills = check_fills(); }
    catch(const std::exception &e) { logline("ERROR", "fill check of " + day + " failed: " + e.what()); fills.clear(); }
    std::string frag = render_validation(rows, total, generated, missing, rp, false, fills);
    atomic_write(validation() / "sip_validation_latest.inc.html", frag);
    atomic_write(validation() / ("sip_validation_" + day + ".inc.html"), frag);
    if(public_enabled()) {
      std::string pub = render_validation(rows, total, generated, missing, rp, true);
      atomic_write(validation() / "sip_validation_latest_public.inc.html", pub);
      atomic_write(validation() / ("sip_validation_" + day + "_public.inc.html"), pub);
    }
    atomic_write(validation() / "sip_validation_latest.html",
                 siprun::standalone_page(std::string(VALIDATION_TITLE) + " " + day, frag, std::string("../css/") + siprun::CSS_FILE, VALIDATION_DESCRIPTION));
    prune_runs(validation() / "archive", 60);
    char line[256];
    snprintf(line, sizeof(line), "validated %s: %s of %s taken, %s wins, net $%.2f on %d shares each (C++)", day.c_str(),
             siprun::py_obj_str(total["taken"]).c_str(), siprun::py_obj_str(total["picks"]).c_str(),
             siprun::py_obj_str(total["wins"]).c_str(), jd(total["net_dollars"]), O.shares);
    logline("INFO", line);
  }
  if(!validated) logline("ERROR", "nothing validated for " + day + " (no list, or no intraday data)");
  run_confidence(generated);
  if(!O.record.empty()) {
    fs::create_directories(O.record);
    for(auto &kv : g_recorded) {
      std::ofstream f(O.record / kv.first, std::ios::app | std::ios::binary);
      f << kv.second;
    }
    json meta = json::object();
    meta["day"] = day; meta["now"] = clock_iso(O.now); meta["engine"] = "cpp";
    std::ofstream(O.record / "meta.json") << dumps(meta, 1);
  }
  return validated ? 0 : 10;
}

#include "session_scores.inc"

static int usage() {
  fprintf(stderr, "osa_sip_validate --data DIR --day YYYY-MM-DD [--shares N] [--now ISO] [--trader-replay paper|live|off]\n"
                  "                 [--replay-from HH:MM] [--confidence-lookback N] [--request-delay S] [--python PY]\n"
                  "                 [--record DIR | --inputs DIR]\n"
                  "osa_sip_validate --data DIR --session-scores [today|YYYY-MM-DD] [--shares N] [--now ISO] [--record DIR | --inputs DIR]\n"
                  "osa_sip_validate --data DIR --confidence [--confidence-lookback N] [--now ISO]\n");
  return 2;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);
  tzset();
  signal(SIGINT, on_signal);
  signal(SIGTERM, on_signal);
  std::string day, scores;
  bool confidence = false;
  try {
    for(int i = 1; i < argc; i++) {
      std::string a = argv[i];
      auto val = [&]() -> std::string { if(i + 1 >= argc) throw std::runtime_error("missing value"); return argv[++i]; };
      if(a == "--data" || a == "--data-dir") O.data = val();
      else if(a == "--day") day = val();
      else if(a == "--session-scores") { scores = "today"; if(i + 1 < argc && argv[i + 1][0] != '-') scores = argv[++i]; }
      else if(a == "--shares") O.shares = std::stoi(val());
      else if(a == "--now") O.now = parse_clock(val());
      else if(a == "--trader-replay") O.trader_mode = val();
      else if(a == "--replay-from") O.replay_from = val();
      else if(a == "--confidence-lookback") O.lookback = std::stoi(val());
      else if(a == "--confidence") confidence = true;
      else if(a == "--request-delay") O.request_delay = val();
      else if(a == "--python") O.python = val();
      else if(a == "--record") O.record = val();
      else if(a == "--inputs") O.replay = val();
      else return usage();
    }
  } catch(const std::exception &) { return usage(); }
  if(O.data.empty() || (day.empty() && scores.empty() && !confidence) || O.shares < 1) return usage();
  if(O.trader_mode != "paper" && O.trader_mode != "live" && O.trader_mode != "off") return usage();
  if(!O.now.y) O.now = clock_now();
  try {
    O.repo = prod_repo();      // osa_prod: no osa_public code is loaded (the owner 11/19: the code bases are split)
    if(confidence && day.empty() && scores.empty()) return confidence_only();
    if(!scores.empty()) {      // the session scores (osa_sip_analyzer.py --session-scores)
      if(scores != "today") parse_day(scores);
      return ss::run(scores);
    }
    O.day = parse_day(day);
    return run();
  } catch(const Cancelled &e) {
    logline("WARNING", std::string("validation stopped: ") + e.what() + "; nothing written");
    return 130;
  } catch(const std::exception &e) {
    logline("ERROR", (scores.empty() ? std::string("validation of ") + day : std::string("session scores")) + " (C++) failed: " + e.what());
    return 1;
  }
}
