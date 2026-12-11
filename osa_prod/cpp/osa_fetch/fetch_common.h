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
// fetch_common.h: the C++ data fetchers' shared pieces:
//   secret()       an API key from the environment only (loaded from
//                  the encrypted secrets database by osa_keys.sh);
//   http_get()     one HTTPS GET with libcurl; keys go as headers,
//                  never in a URL, an argv or a log; error texts redact them;
//   market days    the NYSE calendar (osa_hold/market_days.py).
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_COMMON_H
#define OSA_FETCH_COMMON_H

#include <fcntl.h>
#include <unistd.h>
#include <cerrno>
#include <filesystem>
#include <curl/curl.h>
#include <sys/stat.h>

#include <cstdlib>
#include <ctime>
#include <fstream>
#include <functional>
#include <map>
#include <optional>
#include <mutex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace osafetch {

struct FetchError : std::runtime_error { using std::runtime_error::runtime_error; };

inline std::string trim(const std::string &s) {
  size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
  return a == std::string::npos ? "" : s.substr(a, b - a + 1);
}

inline std::map<std::string, std::string> read_env_file(const std::string &path) {
  std::map<std::string, std::string> out;
  struct stat st;
  if(stat(path.c_str(), &st) != 0) return out;
  if(st.st_mode & (S_IRWXG | S_IRWXO)) return out;               // readable by others: not read
  std::ifstream f(path);
  std::string line;
  while(std::getline(f, line)) {
    line = trim(line);
    if(line.empty() || line[0] == '#' || line.find('=') == std::string::npos) continue;
    if(line.rfind("export ", 0) == 0) line = trim(line.substr(7));
    std::string k = trim(line.substr(0, line.find('='))), v = trim(line.substr(line.find('=') + 1));
    if(v.size() >= 2 && v.front() == v.back() && (v[0] == '"' || v[0] == '\'')) v = v.substr(1, v.size() - 2);
    if(!k.empty() && !v.empty()) out[k] = v;
  }
  return out;
}

// the key from the environment only: the wrappers load it from the encrypted secrets database (automate/osa_keys.sh;
// the owner 2026-11-03: "Nothing is in plain text"); no key file is read
inline std::string secret(const std::string &name) {
  const char *e = std::getenv(name.c_str());
  return e ? trim(e) : std::string();
}

inline std::string redact(std::string text, const std::vector<std::string> &secrets) {
  for(auto &s : secrets) {
    if(s.empty()) continue;
    size_t p;
    while((p = text.find(s)) != std::string::npos) text.replace(p, s.size(), "<redacted>");
  }
  return text;
}

inline std::string urlencode(const std::string &s) {
  static const char *hex = "0123456789ABCDEF";
  std::string o;
  for(unsigned char c : s) {
    if(std::isalnum(c) || c == '-' || c == '_' || c == '.' || c == '~') o += (char)c;
    else if(c == ' ') o += '+';
    else { o += '%'; o += hex[c >> 4]; o += hex[c & 15]; }
  }
  return o;
}
inline std::string query(const std::vector<std::pair<std::string, std::string>> &q) {
  std::string o;
  for(auto &kv : q) o += (o.empty() ? "" : "&") + urlencode(kv.first) + "=" + urlencode(kv.second);
  return o;
}

static size_t _write_cb(char *p, size_t s, size_t n, void *ud) { ((std::string *)ud)->append(p, s * n); return s * n; }

// Atomic file write (review fix N1/N3): a temp file in the same folder, written whole, flushed to disk (fsync) and
// renamed over the target, so a reader never sees a half-written file and a failed write leaves the old file in place
// (Python storage.atomic_write_*). false on any error (the temp file is removed).
inline bool atomic_write_file(const std::string &path, const std::string &body) {
  namespace fs = std::filesystem;
  std::error_code ec;
  fs::path p(path);
  if(p.has_parent_path()) fs::create_directories(p.parent_path(), ec);
  std::string tmp = (p.has_parent_path() ? p.parent_path().string() + "/" : std::string()) + "." +
                    p.filename().string() + ".tmp." + std::to_string((long)::getpid());
  int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
  if(fd < 0) return false;
  const char *d = body.data();
  size_t left = body.size();
  while(left) {
    ssize_t n = ::write(fd, d, left);
    if(n < 0) { if(errno == EINTR) continue; ::close(fd); ::unlink(tmp.c_str()); return false; }
    d += n; left -= (size_t)n;
  }
  if(::fsync(fd) != 0) { ::close(fd); ::unlink(tmp.c_str()); return false; }
  if(::close(fd) != 0) { ::unlink(tmp.c_str()); return false; }
  if(::rename(tmp.c_str(), path.c_str()) != 0) { ::unlink(tmp.c_str()); return false; }
  return true;
}

// optional hooks around http_get (unset in every program but cpp/bin/osa_ticker_reader: its throttle and its recorded
// test fixtures). pre: a body to answer with (no request), or nullopt to go on; post: the body of a good answer.
inline std::function<std::optional<std::string>(const std::string &)> &http_get_pre() {
  static std::function<std::optional<std::string>(const std::string &)> f; return f;
}
inline std::function<void(const std::string &, const std::string &)> &http_get_post() {
  static std::function<void(const std::string &, const std::string &)> f; return f;
}

// One HTTPS GET; returns the body; throws FetchError ("HTTP 403: ...", "timeout ...") with the secrets redacted
inline std::string http_get(const std::string &url, const std::vector<std::string> &headers, double timeout_sec,
                            const std::vector<std::string> &secrets = {}, long *status_out = nullptr) {
  // one request at a time: the handle below is shared (the trader's toxicity pulls call this from worker threads)
  static std::mutex mu;
  std::lock_guard<std::mutex> lk(mu);
  if(http_get_pre()) if(auto b = http_get_pre()(url)) { if(status_out) *status_out = 200; return *b; }
  static bool init = false;
  if(!init) { curl_global_init(CURL_GLOBAL_DEFAULT); init = true; }
  // one handle for the process: its connection (and TLS session) is reused by the next request to the same host
  static CURL *c = curl_easy_init();
  if(!c) throw FetchError("curl init failed");
  curl_easy_reset(c);
  std::string body;
  struct curl_slist *h = nullptr;
  for(auto &x : headers) h = curl_slist_append(h, x.c_str());
  curl_easy_setopt(c, CURLOPT_URL, url.c_str());
  curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
  curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, _write_cb);
  curl_easy_setopt(c, CURLOPT_WRITEDATA, &body);
  curl_easy_setopt(c, CURLOPT_TIMEOUT_MS, (long)(timeout_sec * 1000));
  // redirects (review fix N4, corrected 11/05): never when a header carries a secret (the Alpaca key headers would go
  // to the new host); a request without secret headers (Finviz: the token is in the query, a User-Agent header only)
  // follows https redirects (elite.finviz.com/export.ashx answers 301 -> /export since 11/04); at most 5
  bool secret_hdr = false;
  for(auto &x : headers) {
    std::string l = x.substr(0, x.find(':'));
    for(auto &ch : l) ch = (char)std::tolower((unsigned char)ch);
    if(l.find("key") != std::string::npos || l.find("secret") != std::string::npos ||
       l.find("auth") != std::string::npos || l.find("token") != std::string::npos || l.rfind("apca-", 0) == 0)
      secret_hdr = true;
  }
  curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, secret_hdr ? 0L : 1L);
  curl_easy_setopt(c, CURLOPT_MAXREDIRS, 5L);
#if LIBCURL_VERSION_NUM >= 0x075500
  curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS_STR, "https");
#else
  curl_easy_setopt(c, CURLOPT_REDIR_PROTOCOLS, (long)CURLPROTO_HTTPS);
#endif
  curl_easy_setopt(c, CURLOPT_UNRESTRICTED_AUTH, 0L);
  curl_easy_setopt(c, CURLOPT_ACCEPT_ENCODING, "");
  curl_easy_setopt(c, CURLOPT_USERAGENT, "osa_fetch/1.0");
  // IPv4: this node's resolver times out on the AAAA lookup (5 s a request); the APIs answer on IPv4
  curl_easy_setopt(c, CURLOPT_IPRESOLVE, (long)CURL_IPRESOLVE_V4);
  CURLcode rc = curl_easy_perform(c);
  long status = 0;
  curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
  curl_slist_free_all(h);
  if(status_out) *status_out = status;
  if(rc != CURLE_OK) throw FetchError(redact(std::string(rc == CURLE_OPERATION_TIMEDOUT ? "timeout: " : "network: ") + curl_easy_strerror(rc), secrets));
  if(status >= 400) throw FetchError(redact("HTTP " + std::to_string(status) + ": " + body.substr(0, 200), secrets));
  if(status >= 300) throw FetchError("HTTP " + std::to_string(status) + ": redirect not followed");   // never an empty answer
  if(http_get_post()) http_get_post()(url, body);
  return body;
}

// -- the NYSE calendar (osa_hold/market_days.py) -------------------------------------------------------------------
inline int64_t dnum(int y, int m, int d) { struct tm t{}; t.tm_year = y - 1900; t.tm_mon = m - 1; t.tm_mday = d; t.tm_hour = 12; return (int64_t)timegm(&t) / 86400; }
inline void ymd_of(int64_t n, int &y, int &m, int &d) { time_t x = (time_t)(n * 86400 + 43200); struct tm t; gmtime_r(&x, &t); y = t.tm_year + 1900; m = t.tm_mon + 1; d = t.tm_mday; }
inline int wday(int64_t n) { return (int)((n + 3) % 7); }                     // Monday 0
inline int64_t easter(int year) {
  int a = year % 19, b = year / 100, c = year % 100, d = b / 4, e = b % 4, f = (b + 8) / 25, g = (b - f + 1) / 3;
  int h = (19 * a + b - d - g + 15) % 30, i = c / 4, k = c % 4, lv = (32 + 2 * e + 2 * i - h - k) % 7, m = (a + 11 * h + 22 * lv) / 451;
  return dnum(year, (h + lv - 7 * m + 114) / 31, (h + lv - 7 * m + 114) % 31 + 1);
}
inline int64_t nth_weekday(int y, int mo, int wd, int n) { int64_t f = dnum(y, mo, 1); return f + ((wd - wday(f)) % 7 + 7) % 7 + 7 * (n - 1); }
inline int64_t last_weekday(int y, int mo, int wd) {
  int64_t last = (mo == 12 ? dnum(y + 1, 1, 1) : dnum(y, mo + 1, 1)) - 1;
  return last - ((wday(last) - wd) % 7 + 7) % 7;
}
inline int64_t observed(int64_t d) { int w = wday(d); return w == 5 ? d - 1 : w == 6 ? d + 1 : d; }
inline std::set<int64_t> holidays(int y) {
  std::set<int64_t> s;
  int64_t ny = dnum(y, 1, 1);
  if(wday(ny) != 5) s.insert(observed(ny));
  s.insert(nth_weekday(y, 1, 0, 3)); s.insert(nth_weekday(y, 2, 0, 3)); s.insert(easter(y) - 2); s.insert(last_weekday(y, 5, 0));
  if(y >= 2022) s.insert(observed(dnum(y, 6, 19)));
  s.insert(observed(dnum(y, 7, 4))); s.insert(nth_weekday(y, 9, 0, 1)); s.insert(nth_weekday(y, 11, 3, 4)); s.insert(observed(dnum(y, 12, 25)));
  if(const char *x = std::getenv("OSA_MARKET_CLOSED")) {
    std::stringstream ss(x); std::string t;
    while(std::getline(ss, t, ',')) { t = trim(t); int a, b, c; if(sscanf(t.c_str(), "%d-%d-%d", &a, &b, &c) == 3 && a == y) s.insert(dnum(a, b, c)); }
  }
  return s;
}
inline bool is_trading_day(int64_t d) { int y, m, dd; ymd_of(d, y, m, dd); return wday(d) < 5 && !holidays(y).count(d); }

}  // namespace osafetch

#endif
