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
// osa_news_calendar: the news database's calendar branch input in
// C++ (the port of osa_public python/osa_news/osa_news/calendar):
// scheduled macro releases, FOMC meetings and company earnings, one
// JSONL file per scheduled ET day,
// <db>/news/calendar/<YYYY-MM-DD>/calendar.jsonl, which
// cpp/bin/osa_news_db turns into CalendarDay / CalendarEntry objects.
//
//   osa_news_calendar fetch [--out DIR] [--days N] [--sources fomc,bea,census,bls_file,finnhub,finnhub_economic,fred]
//   osa_news_calendar set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear)
//                     [--symbol S] [--kind K] [--note TEXT] [--out DIR]
//   osa_news_calendar show DAY [--out DIR]
//
// Test options of fetch / set (PROD only): --now WHEN (UTC 'YYYY-MM-DDTHH:MM:SSZ' or epoch seconds), --replay DIR
// (every answer from recorded files, no network), --record DIR (live, and each answer saved there). A recorded
// answer is <DIR>/<key>.body (or <key>.status "403 Forbidden" for a refused one); the key is the URL without its
// scheme and its api_key parameter, every character but [A-Za-z0-9._-] as '_'. OSA_NEWS_CALENDAR_REQUEST_LOG=FILE
// appends each request's key to FILE.
//
// Keys come from the environment only (automate/osa_keys.sh news: FINNHUB_API_KEY, FRED_API_KEY); FRED is skipped
// without its key. BLS's schedule is never requested (bls.gov refuses automated clients): a person saves it into
// <out>/inputs/ (bls.ics, or a release page such as cpi.htm). Run a few times a day at most
// (automate/osa_news_calendar.sh, cron 05:45 / 12:45 / 18:45).
// ----------------------------------------------------------- //

#include <sys/stat.h>
#include <sys/time.h>
#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <curl/curl.h>

#include "cal_entries.h"
#include "cal_json.h"
#include "cal_sources.h"

using namespace osacal;

static const char *PROG = "osa_news.calendar";
static const std::vector<std::string> ALL = {"fomc", "bea", "census", "bls_file", "finnhub", "finnhub_economic", "fred"};

// ---------------------------------------------------------------- logging (Python's '%(asctime)s %(name)s %(message)s')
static void log_line(const std::string &msg) {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  struct tm t;
  time_t s = tv.tv_sec;
  localtime_r(&s, &t);
  char b[64];
  strftime(b, sizeof b, "%Y-%m-%d %H:%M:%S", &t);
  fprintf(stderr, "%s,%03d osa_news.calendar %s\n", b, (int)(tv.tv_usec / 1000), msg.c_str());
  fflush(stderr);
}

static std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? std::string(v) : std::string();
}
// Secrets.get: the key from the environment only, stripped
static std::string secret(const std::string &name) { return py_strip(env(name.c_str())); }

static std::string default_out() {
  std::string db = env("OSAdb");
  if(db.empty()) {
    std::string data = env("OSA_DATA");
    if(data.empty()) data = env("HOME") + "/osa_data";
    db = data + "/db";
  }
  return db + "/news/calendar";
}

// ---------------------------------------------------------------- HTTP: live (libcurl), recorded, replayed
static std::string urlencode(const std::string &s) {        // urllib.parse.quote_plus
  static const char *hex = "0123456789ABCDEF";
  std::string o;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') o += (char)c;
    else if(c == ' ') o += '+';
    else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
  }
  return o;
}
static std::string full_url(const std::string &url, const Params &params) {
  if(params.empty()) return url;
  std::string q;
  for(auto &kv : params) q += (q.empty() ? "" : "&") + urlencode(kv.first) + "=" + urlencode(kv.second);
  return url + (url.find('?') != std::string::npos ? "&" : "?") + q;
}
// host + path, never the query (where keys go)
static std::string host_path(const std::string &url) {
  std::string u = url;
  size_t s = u.find("://");
  if(s != std::string::npos) u = u.substr(s + 3);
  size_t q = u.find_first_of("?#");
  return q == std::string::npos ? u : u.substr(0, q);
}
// the recorded answer's key: the URL without its scheme and api_key parameter, [A-Za-z0-9._-] kept, the rest '_'
static std::string answer_key(const std::string &url) {
  std::string u = url;
  size_t s = u.find("://");
  if(s != std::string::npos) u = u.substr(s + 3);
  size_t q = u.find('?');
  if(q != std::string::npos) {
    std::string base = u.substr(0, q), query = u.substr(q + 1), kept;
    std::stringstream ss(query);
    std::string part;
    while(std::getline(ss, part, '&')) {
      if(part.rfind("api_key=", 0) == 0) continue;
      kept += (kept.empty() ? "" : "&") + part;
    }
    u = kept.empty() ? base : base + "?" + kept;
  }
  std::string o;
  for(char c : u) o += (std::isalnum((unsigned char)c) || c == '.' || c == '_' || c == '-') ? c : '_';
  return o;
}

static std::string redact(std::string text, const std::vector<std::string> &secrets) {
  for(auto &s : secrets) {
    if(s.size() < 4) continue;
    for(const std::string &x : {s, urlencode(s)}) {
      size_t p;
      while((p = text.find(x)) != std::string::npos) text.replace(p, x.size(), "<redacted>");
    }
  }
  return text;
}

static size_t write_cb(char *p, size_t s, size_t n, void *ud) {
  auto *b = (std::string *)ud;
  if(b->size() + s * n > (size_t)20 * 1024 * 1024 + 1) return 0;          // MAX_BYTES
  b->append(p, s * n);
  return s * n;
}
static size_t header_cb(char *p, size_t s, size_t n, void *ud) {
  std::string line(p, s * n);
  if(line.rfind("HTTP/", 0) == 0) {                   // the status line of each answer (a redirect's too)
    size_t a = line.find(' ');
    size_t b = a == std::string::npos ? a : line.find(' ', a + 1);
    std::string reason = b == std::string::npos ? "" : line.substr(b + 1);
    while(!reason.empty() && (reason.back() == '\r' || reason.back() == '\n')) reason.pop_back();
    *(std::string *)ud = reason;
  }
  return s * n;
}

struct Http {
  std::vector<std::string> secrets;
  std::string replay, record, request_log;
  double gap = 2.0;                                    // RateLimit(30): 30 requests a minute, spaced evenly
  std::chrono::steady_clock::time_point next_at{};
  CURL *c = nullptr;

  void note(const std::string &key) {
    if(request_log.empty()) return;
    std::ofstream f(request_log, std::ios::app);
    f << key << "\n";
  }
  static std::string slurp(const std::string &p) {
    std::ifstream f(p, std::ios::binary);
    std::stringstream ss;
    ss << f.rdbuf();
    return ss.str();
  }

  std::string get(const std::string &url0, const std::vector<std::pair<std::string, std::string>> &headers, const Params &params) {
    std::string url = full_url(url0, params), key = answer_key(url), where = host_path(url);
    note(key);
    if(!replay.empty()) {
      std::string base = replay + "/" + key;
      struct stat st;
      if(stat((base + ".status").c_str(), &st) == 0) {
        std::string s = py_strip(slurp(base + ".status"));
        int code = atoi(s.c_str());
        throw HttpError(redact("HTTP " + s + " from " + where, secrets), code);
      }
      if(stat((base + ".body").c_str(), &st) != 0) throw HttpError("no answer from " + where + ": no recorded answer", 0);
      return slurp(base + ".body");
    }
    auto now = std::chrono::steady_clock::now();
    if(next_at > now) std::this_thread::sleep_until(next_at);
    next_at = std::max(now, next_at) + std::chrono::milliseconds((int)(gap * 1000));
    if(!c) { curl_global_init(CURL_GLOBAL_DEFAULT); c = curl_easy_init(); }
    if(!c) throw HttpError("no answer from " + where + ": curl init failed", 0);
    curl_easy_reset(c);
    std::string body, reason;
    struct curl_slist *h = nullptr;
    h = curl_slist_append(h, "Accept-Encoding: gzip, deflate");
    bool secret_hdr = false;
    for(auto &kv : headers) {
      h = curl_slist_append(h, (kv.first + ": " + kv.second).c_str());
      secret_hdr = true;                              // every header this program sends carries a key
    }
    curl_easy_setopt(c, CURLOPT_URL, url.c_str());
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    curl_easy_setopt(c, CURLOPT_USERAGENT, USER_AGENT);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, write_cb);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &body);
    curl_easy_setopt(c, CURLOPT_HEADERFUNCTION, header_cb);
    curl_easy_setopt(c, CURLOPT_HEADERDATA, &reason);
    curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, 20000L);
    curl_easy_setopt(c, CURLOPT_HTTP_VERSION, (long)CURL_HTTP_VERSION_1_1);
    curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "gzip, deflate");
    // redirects: never with a key header (the key would go to the new host); https only, at most 10 (urllib's)
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, secret_hdr ? 0L : 1L);
    curl_easy_setopt(c, CURLOPT_MAXREDIRS, 10L);
#if LIBCURL_VERSION_NUM >= 0x075500
    curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS_STR, "https");
#else
    curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS, (long)CURLPROTO_HTTPS);
#endif
    curl_easy_setopt(c, CURLOPT_IPRESOLVE, (long)CURL_IPRESOLVE_V4);
    CURLcode rc = curl_easy_perform(c);
    long status = 0;
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    curl_slist_free_all(h);
    if(rc == CURLE_WRITE_ERROR) throw HttpError("answer from " + where + " larger than 20971520 bytes", 0);
    if(rc != CURLE_OK) throw HttpError(redact("no answer from " + where + ": " + curl_easy_strerror(rc), secrets), 0);
    if(status >= 300 || status < 200) {
      std::string st = std::to_string(status) + (reason.empty() ? "" : " " + reason);
      if(!record.empty()) save(record + "/" + key + ".status", st + "\n");
      throw HttpError(redact("HTTP " + st + " from " + where, secrets), (int)status);
    }
    if(!record.empty()) save(record + "/" + key + ".body", body);
    return body;
  }
  static void save(const std::string &path, const std::string &text) {
    std::error_code ec;
    std::filesystem::create_directories(std::filesystem::path(path).parent_path(), ec);
    std::ofstream f(path, std::ios::binary | std::ios::trunc);
    f << text;
  }
};

// ---------------------------------------------------------------- the command line (argparse's behaviour)
[[noreturn]] static void usage_error(const std::string &msg) {
  fprintf(stderr, "usage: %s [-h] {fetch,set,show} ...\n%s: error: %s\n", PROG, PROG, msg.c_str());
  exit(2);
}

static bool parse_now(const std::string &s, Now &now) {
  if(s.empty()) return false;
  if(std::all_of(s.begin(), s.end(), [](char c) { return isdig(c) || c == '.'; })) {
    now.us = (int64_t)(strtod(s.c_str(), nullptr) * US + 0.5);
    return true;
  }
  try { now.us = parse_utc(s) * US; return true; } catch(...) { return false; }
}
static Now real_now() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return Now{(int64_t)tv.tv_sec * US + tv.tv_usec};
}

struct Args {
  std::string cmd, out, sources, symbol, kind, note, now_s, replay, record;
  int days = 30;
  std::vector<std::string> pos, moved_to;
  bool postponed = false, cancelled = false, clear = false, has_actual = false, has_moved = false;
  double actual = 0;
};

static Args parse_args(int argc, char **argv) {
  Args a;
  a.sources = "";
  for(size_t i = 0; i < ALL.size(); i++) a.sources += (i ? "," : "") + ALL[i];
  std::vector<std::string> v(argv + 1, argv + argc);
  if(v.empty()) usage_error("the following arguments are required: cmd");
  if(v[0] == "-h" || v[0] == "--help") {
    printf("usage: %s [-h] {fetch,set,show} ...\n\n  fetch [--out DIR] [--days N] [--sources LIST]\n"
           "  set NAME DAY (--moved-to DAY [HH:MM] | --postponed | --cancelled | --actual X | --clear) [--symbol S]"
           " [--kind K] [--note TEXT] [--out DIR]\n  show DAY [--out DIR]\n"
           "  test options of fetch / set: --now WHEN, --replay DIR, --record DIR\n", PROG);
    exit(0);
  }
  a.cmd = v[0];
  if(a.cmd != "fetch" && a.cmd != "set" && a.cmd != "show")
    usage_error("argument cmd: invalid choice: '" + a.cmd + "' (choose from 'fetch', 'set', 'show')");
  int modes = 0;
  for(size_t i = 1; i < v.size(); i++) {
    std::string o = v[i], val;
    bool inl = false;
    if(o.rfind("--", 0) == 0 && o.find('=') != std::string::npos) { val = o.substr(o.find('=') + 1); o = o.substr(0, o.find('=')); inl = true; }
    auto need = [&]() -> std::string {
      if(inl) return val;
      if(i + 1 >= v.size() || (v[i + 1].rfind("-", 0) == 0 && v[i + 1].size() > 1 && !isdig(v[i + 1][1])))
        usage_error("argument " + o + ": expected one argument");
      return v[++i];
    };
    bool fs = a.cmd == "fetch" || a.cmd == "set";
    if(o == "--out") a.out = need();
    else if(o == "--days" && a.cmd == "fetch") {
      std::string d = need();
      char *end = nullptr;
      long n = strtol(d.c_str(), &end, 10);
      if(d.empty() || *end) usage_error("argument --days: invalid int value: '" + d + "'");
      a.days = (int)n;
    }
    else if(o == "--sources" && a.cmd == "fetch") a.sources = need();
    else if(o == "--now" && fs) a.now_s = need();
    else if(o == "--replay" && fs) a.replay = need();
    else if(o == "--record" && fs) a.record = need();
    else if(a.cmd == "set" && o == "--moved-to") {
      a.has_moved = true; modes++;
      if(inl) a.moved_to.push_back(val);
      while(i + 1 < v.size() && v[i + 1].rfind("-", 0) != 0) a.moved_to.push_back(v[++i]);
      if(a.moved_to.empty()) usage_error("argument --moved-to: expected at least one argument");
    }
    else if(a.cmd == "set" && o == "--postponed") { a.postponed = true; modes++; }
    else if(a.cmd == "set" && o == "--cancelled") { a.cancelled = true; modes++; }
    else if(a.cmd == "set" && o == "--clear") { a.clear = true; modes++; }
    else if(a.cmd == "set" && o == "--actual") {
      std::string x = need();
      auto f = py_num(json(x));
      if(!f && ascii_lower(py_strip(x)) != "nan") usage_error("argument --actual: invalid float value: '" + x + "'");
      a.actual = f ? *f : NAN; a.has_actual = true; modes++;
    }
    else if(a.cmd == "set" && o == "--symbol") a.symbol = need();
    else if(a.cmd == "set" && o == "--kind") {
      a.kind = need();
      if(a.kind != "" && a.kind != "macro_release" && a.kind != "central_bank" && a.kind != "earnings")
        usage_error("argument --kind: invalid choice: '" + a.kind + "' (choose from '', 'macro_release', 'central_bank', 'earnings')");
    }
    else if(a.cmd == "set" && o == "--note") a.note = need();
    else if(o.rfind("-", 0) == 0 && o.size() > 1) usage_error("unrecognized arguments: " + v[i]);
    else a.pos.push_back(v[i]);
  }
  size_t want = a.cmd == "set" ? 2 : a.cmd == "show" ? 1 : 0;
  if(a.pos.size() < want) usage_error(std::string("the following arguments are required: ") +
                                      (a.cmd == "show" ? "day" : a.pos.empty() ? "name, day" : "day"));
  if(a.pos.size() > want) usage_error("unrecognized arguments: " + a.pos[want]);
  if(a.cmd == "set") {
    if(modes == 0) usage_error("one of the arguments --moved-to --postponed --cancelled --actual --clear is required");
    if(modes > 1) usage_error("argument: not allowed with another of --moved-to --postponed --cancelled --actual --clear");
  }
  return a;
}

int main(int argc, char **argv) {
  setenv("TZ", "America/New_York", 1);               // sources.ET: every day and HH:MM here is Eastern
  tzset();
  Args a = parse_args(argc, argv);
  std::string out = a.out.empty() ? default_out() : a.out;
  CalendarStore store(out);
  auto warn = [](const std::string &m) { log_line(m); };
  Now now = real_now();
  if(!a.now_s.empty() && !parse_now(a.now_s, now)) usage_error("argument --now: 'YYYY-MM-DDTHH:MM:SSZ' or epoch seconds");

  try {
    if(a.cmd == "set") {
      std::string action = a.has_moved ? "moved" : a.postponed ? "postponed" : a.cancelled ? "cancelled" : a.has_actual ? "actual" : "clear";
      std::vector<std::string> to = a.moved_to;
      to.push_back(""); to.push_back("");
      if(a.has_moved && a.moved_to.size() > 2) usage_error("--moved-to DAY [HH:MM]");
      ojson req;
      try {
        req = manual_request(a.pos[0], a.pos[1], action, now, to[0], to[1], a.has_actual ? json(a.actual) : json(), a.kind,
                             a.symbol, a.note);
      } catch(const ValueErr &e) { usage_error(e.what()); }
      append_manual(out, req);
      auto written = update(store, {}, now, !env("FRED_API_KEY").empty(), nullptr, load_manual(out), warn);
      ojson dw = ojson::object();
      for(auto &w : written) dw[w.first] = w.second;
      ojson res;
      res["set"] = req;
      res["days_written"] = dw;
      printf("%s\n", py_dumps(res, false).c_str());
      return 0;
    }
    if(a.cmd == "show") {
      DayState s = store.load(a.pos[0]);
      std::vector<json> es;
      for(auto &id : s.order) es.push_back(s.m[id]);
      auto key = [](const json &e) {
        return std::make_pair(truthy(get(e, "time")) ? py_strv(e["time"]) : std::string("z"), py_strv(e.at("name")));
      };
      std::stable_sort(es.begin(), es.end(), [&](const json &x, const json &y) { return key(x) < key(y); });
      for(auto &e : es) printf("%s\n", py_dumps(e, false).c_str());
      return 0;
    }

    // fetch
    std::vector<std::string> keys = {secret("FINNHUB_API_KEY"), secret("FRED_API_KEY")};
    Http http;
    for(auto &k : keys) if(!k.empty()) http.secrets.push_back(k);
    http.replay = a.replay;
    http.record = a.record;
    http.request_log = env("OSA_NEWS_CALENDAR_REQUEST_LOG");
    HttpGet get_fn = [&](const std::string &u, const std::vector<std::pair<std::string, std::string>> &h, const Params &p) {
      return http.get(u, h, p);
    };
    SecretGet sec = [](const std::string &n) { return secret(n); };
    struct tm lt = et_tm(now.sec());
    Date today{lt.tm_year + 1900, lt.tm_mon + 1, lt.tm_mday};
    bool fred_on = !secret("FRED_API_KEY").empty();
    if(!fred_on)
      log_line("FRED_API_KEY is not set: no BLS release dates (CPI, PPI, jobs, JOLTS) and no actuals; past macro "
               "releases stay 'unconfirmed'");
    std::vector<json> raws;
    std::vector<std::string> failed, not_on_plan;
    std::stringstream ss(a.sources);
    std::string name;
    while(std::getline(ss, name, ',')) {
      if(name.empty()) continue;
      try {
        json got = fetch_source(get_fn, name, sec, today, a.days, out + "/inputs", warn);
        log_line(name + ": " + std::to_string(got.size()) + " entries");
        for(auto &x : got) raws.push_back(x);
      } catch(const NotOnPlan &e) {
        not_on_plan.push_back(name);
        log_line(std::string(e.what()) + " (the official schedules stand alone)");
      } catch(const std::exception &e) {                  // HttpError, ValueErr (a bad page or answer)
        failed.push_back(name);
        log_line(name + ": " + e.what());
      }
      if(name != "bls_file" && a.replay.empty()) std::this_thread::sleep_for(std::chrono::seconds(1));
    }
    std::string lo = iso(add_days(today, -a.days)), hi = iso(add_days(today, a.days));
    std::vector<json> kept;
    for(auto &r : raws) {
      std::string d = py_strv(r.at("day"));
      if(lo <= d && d <= hi) kept.push_back(r);
    }
    Actuals actuals;
    if(fred_on) actuals = [&](const json &e) { return fetch_fred_actual(get_fn, sec, py_strv(e.at("name")), py_strv(e.at("day"))); };
    auto written = update(store, kept, now, fred_on, actuals, load_manual(out), warn);
    ojson dw = ojson::object();
    for(auto &w : written) dw[w.first] = w.second;
    ojson res;
    res["entries"] = (int64_t)kept.size();
    res["days_written"] = dw;
    res["failed"] = failed;
    res["not_on_plan"] = not_on_plan;
    res["fred"] = fred_on;
    printf("%s\n", py_dumps(res, false).c_str());
    return !failed.empty() && kept.empty() ? 1 : 0;
  } catch(const std::exception &e) {
    log_line(std::string("ERROR ") + e.what());
    return 1;
  }
}
