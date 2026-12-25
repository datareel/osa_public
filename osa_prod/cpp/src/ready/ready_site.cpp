// SPDX-License-Identifier: GPL-3.0-or-later
// ready_site.cpp: check 14 of `osa ready` (ready.h, docs/readiness.md), the LIVE /stocks pages of the owner's own
// website. One plain GET per configured page per run with the system curl: a fixed argv through execvp (no shell, so
// nothing in the config is ever interpolated), -q so no .curlrc is read, no redirect followed, http / https only. No
// JavaScript runs, so the site's analytics never count it. The host's request filter answers 406 to a bare client, so
// the request carries a browser-like User-Agent, Accept and Accept-Language (etc/ready.json site_pages). This is
// not a market-data feed (CTest no_market_data_feeds checks the base URL names no market-data host).
#include "ready.h"

#include <fcntl.h>
#include <signal.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <regex>
#include <set>
#include <thread>

#include "calendar.h"

namespace osa {

static constexpr size_t kBodyCap = 4u << 20;   // the body kept (the rest is drained)
static constexpr int kWatchdogExtra = 3;       // seconds past curl's own --max-time before the process is killed
static constexpr int kSiteRunWindowMin = 30;   // --site-at HH:MM: the run that starts within this many minutes after

// ---------------------------------------------------------------- config

static bool header_text_ok(const std::string &s) {
  if(s.empty() || s.size() > 300) return false;
  for(unsigned char ch : s)
    if(ch < 0x20 || ch > 0x7e) return false;
  return true;
}

bool load_site_pages(const J &j, SitePagesConfig &out, std::vector<std::string> &errs) {
  size_t before = errs.size();
  const std::string w = "site_pages";
  if(!j.is_object()) return errs.push_back(w + ": an object"), false;
  static const std::set<std::string> keys{"description", "base_url", "timeout_sec", "user_agent", "accept", "accept_language", "pages"};
  for(auto it = j.begin(); it != j.end(); ++it)
    if(!keys.count(it.key())) errs.push_back(w + ": unknown key \"" + it.key() + "\"");
  SitePagesConfig c;
  if(j.contains("base_url")) {
    if(!j["base_url"].is_string()) errs.push_back(w + ".base_url: a string");
    else c.base_url = j["base_url"].get<std::string>();
  }
  static const std::regex kBase("^https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$");
  if(!c.base_url.empty() && !std::regex_match(c.base_url, kBase))
    errs.push_back(w + ".base_url: \"https://<host>\" (no path, no trailing /)");
  if(j.contains("timeout_sec")) {
    if(!j["timeout_sec"].is_number_integer() || j["timeout_sec"].get<int>() < 1 || j["timeout_sec"].get<int>() > 60)
      errs.push_back(w + ".timeout_sec: 1 to 60");
    else c.timeout_sec = j["timeout_sec"].get<int>();
  }
  for(auto kv : {std::make_pair("user_agent", &c.user_agent), std::make_pair("accept", &c.accept),
                 std::make_pair("accept_language", &c.accept_language)}) {
    if(!j.contains(kv.first)) continue;
    if(!j[kv.first].is_string() || !header_text_ok(j[kv.first].get<std::string>()))
      errs.push_back(w + "." + kv.first + ": printable text, 1 to 300 characters");
    else *kv.second = j[kv.first].get<std::string>();
  }
  static const std::regex kPath("^/[A-Za-z0-9._~/-]{0,200}$");
  std::set<std::string> seen;
  if(j.contains("pages")) {
    if(!j["pages"].is_array()) errs.push_back(w + ".pages: a list");
    else
      for(const J &p : j["pages"]) {
        if(!p.is_object()) {
          errs.push_back(w + ".pages: objects");
          continue;
        }
        std::string pw = w + ".pages[" + p.value("path", std::string("?")) + "]";
        bool bad = false;
        for(auto it = p.begin(); it != p.end(); ++it)
          if(it.key() != "path" && it.key() != "max_age_min" && it.key() != "site_msgs" && it.key() != "description") {
            errs.push_back(pw + ": unknown key \"" + it.key() + "\"");
            bad = true;
          }
        SitePage sp;
        sp.path = p.value("path", "");
        if(!std::regex_match(sp.path, kPath) || sp.path.find("..") != std::string::npos) {
          errs.push_back(pw + ".path: \"/stocks/...\" (no query, no ..)");
          bad = true;
        } else if(!seen.insert(sp.path).second) {
          errs.push_back(pw + ": listed twice (one GET per page per run)");
          bad = true;
        }
        if(p.contains("max_age_min")) {
          if(!p["max_age_min"].is_number_integer() || p["max_age_min"].get<int>() < 0 || p["max_age_min"].get<int>() > 10080) {
            errs.push_back(pw + ".max_age_min: 0 to 10080");
            bad = true;
          } else {
            sp.max_age_min = p["max_age_min"].get<int>();
          }
        }
        if(p.contains("site_msgs")) {
          if(!p["site_msgs"].is_boolean()) {
            errs.push_back(pw + ".site_msgs: true or false");
            bad = true;
          } else {
            sp.site_msgs = p["site_msgs"].get<bool>();
          }
        }
        if(!bad) c.pages.push_back(sp);
      }
  }
  if(c.pages.size() > 20) errs.push_back(w + ".pages: at most 20 (a few GETs a day)");
  if(errs.size() != before) return false;
  out = c;
  return true;
}

// ---------------------------------------------------------------- the GET

static std::string curl_error(int code) {
  switch(code) {
  case 6: return "could not resolve the host";
  case 7: return "could not connect";
  case 28: return "timed out";
  case 35: case 51: case 58: case 59: case 60: case 77: case 80: case 83: case 90: case 91: return "TLS error";
  case 47: return "too many redirects";
  case 52: return "empty reply";
  case 56: return "connection reset";
  case 63: return "page larger than the limit";
  default: return "curl error";
  }
}

SiteGet site_get(const std::string &curl_bin, const std::string &url, const SitePagesConfig &c) {
  SiteGet g;
  int pfd[2];
  if(::pipe(pfd) != 0) {
    g.why = "pipe failed";
    return g;
  }
  // the whole command: fixed options, then the config's three header texts and the URL as single arguments
  std::vector<std::string> args{curl_bin,
                                "-q",   // first: no .curlrc
                                "--silent",
                                "--max-time", std::to_string(c.timeout_sec),
                                "--connect-timeout", std::to_string(std::min(c.timeout_sec, 10)),
                                "--max-redirs", "0",
                                "--proto", "=https,http",
                                "--max-filesize", std::to_string(kBodyCap),
                                "--user-agent", c.user_agent,
                                "--header", "Accept: " + c.accept,
                                "--header", "Accept-Language: " + c.accept_language,
                                "--output", "-",
                                "--write-out", "\\n%{http_code}",
                                "--url", url};
  pid_t pid = ::fork();
  if(pid < 0) {
    ::close(pfd[0]);
    ::close(pfd[1]);
    g.why = "fork failed";
    return g;
  }
  if(pid == 0) {
    ::setpgid(0, 0);
    int nul = ::open("/dev/null", O_RDWR);
    if(nul >= 0) {
      ::dup2(nul, 0);
      ::dup2(nul, 2);
    }
    ::dup2(pfd[1], 1);
    ::close(pfd[0]);
    std::vector<char *> a;
    for(std::string &s : args) a.push_back(s.data());
    a.push_back(nullptr);
    ::execvp(a[0], a.data());
    ::_exit(127);
  }
  ::close(pfd[1]);
  ::fcntl(pfd[0], F_SETFL, O_NONBLOCK);
  std::string out, tail;   // out: up to the cap; tail: the last bytes (the status code written after the body)
  size_t total = 0;
  auto take = [&](const char *b, size_t n) {
    total += n;
    if(out.size() < kBodyCap + 16) out.append(b, std::min(n, kBodyCap + 16 - out.size()));
    tail.append(b, n);
    if(tail.size() > 64) tail.erase(0, tail.size() - 64);
  };
  int status = 0;
  bool done = false;
  auto until = std::chrono::steady_clock::now() + std::chrono::seconds(c.timeout_sec + kWatchdogExtra);
  char buf[16384];
  while(!done) {
    ssize_t n;
    while((n = ::read(pfd[0], buf, sizeof buf)) > 0) take(buf, static_cast<size_t>(n));
    if(::waitpid(pid, &status, WNOHANG) == pid) done = true;
    else if(std::chrono::steady_clock::now() > until) {
      ::kill(-pid, SIGKILL);
      ::waitpid(pid, &status, 0);
      g.timed_out = true;
      done = true;
    } else {
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
  }
  ssize_t n;
  while((n = ::read(pfd[0], buf, sizeof buf)) > 0) take(buf, static_cast<size_t>(n));
  ::close(pfd[0]);
  g.ran = true;
  if(g.timed_out) {
    g.why = "timed out after " + std::to_string(c.timeout_sec) + " s (killed)";
    return g;
  }
  g.exit = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + (WIFSIGNALED(status) ? WTERMSIG(status) : 0);
  if(g.exit == 127) {
    g.ran = false;
    g.why = "curl not found (" + curl_bin + ")";
    return g;
  }
  // the status code: the digits after the last newline
  size_t nl = tail.rfind('\n');
  std::string code = nl == std::string::npos ? std::string() : tail.substr(nl + 1);
  if(!code.empty() && code.size() <= 3 && code.find_first_not_of("0123456789") == std::string::npos) g.http = std::stoi(code);
  if(total == out.size()) {   // all of it kept: drop the "\n<code>" curl wrote after the body
    size_t cut = out.rfind('\n');
    if(cut != std::string::npos) out.erase(cut);
  }
  if(out.size() > kBodyCap) out.resize(kBodyCap);
  g.body = std::move(out);
  if(g.exit == 28) g.why = "timed out after " + std::to_string(c.timeout_sec) + " s";
  else if(g.exit != 0) g.why = curl_error(g.exit) + " (curl exit " + std::to_string(g.exit) + ")";
  return g;
}

// ---------------------------------------------------------------- reading the page

long long trading_seconds(Ts from, Ts to) {
  if(to <= from) return 0;
  long long total = 0;
  long d0 = cal::days_from_civil(cal::to_et(from).date), d1 = cal::days_from_civil(cal::to_et(to).date);
  for(long z = d0; z <= d1 && z - d0 < 400; z++) {
    cal::Date d = cal::civil_from_days(z);
    if(!cal::is_trading_day(d)) continue;
    Ts a = std::max(from, cal::from_et(d, 0)), b = std::min(to, cal::from_et(cal::civil_from_days(z + 1), 0));
    if(b > a) total += b - a;
  }
  return total;
}

int site_page_stamp(const std::string &body, Ts &out, std::string *text) {
  static const std::regex kStamp("<p class=\"osa-update-time\">\\s*([^<]*?)\\s*</p>");
  std::smatch m;
  if(!std::regex_search(body, m, kStamp)) return 0;
  std::string s = m[1].str();
  if(text) *text = s.substr(0, 80);
  // "Monday, December 14, 2026 9:01:02 AM EST" (PHP date('l, F j, Y g:i:s A T'), the site's zone US Eastern)
  static const std::regex kWhen("^[A-Za-z]+, ([A-Za-z]+) ([0-9]{1,2}), ([0-9]{4}) ([0-9]{1,2}):([0-9]{2})(:([0-9]{2}))? (AM|PM)( [A-Z]{2,5})?$");
  std::smatch t;
  if(!std::regex_match(s, t, kWhen)) return -1;
  static const char *const months[] = {"January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"};
  int mon = 0;
  for(int i = 0; i < 12; i++)
    if(t[1].str() == months[i]) mon = i + 1;
  int h = std::stoi(t[4].str()), mi = std::stoi(t[5].str()), sec = t[7].matched ? std::stoi(t[7].str()) : 0;
  if(mon == 0 || h < 1 || h > 12 || mi > 59 || sec > 59) return -1;
  if(t[8].str() == "AM" && h == 12) h = 0;
  if(t[8].str() == "PM" && h != 12) h += 12;
  cal::Date d{std::stoi(t[3].str()), mon, std::stoi(t[2].str())};
  if(d.d < 1 || d.d > 31) return -1;
  out = cal::from_et(d, h * 60 + mi, sec);
  return 1;
}

static std::string age_words(long long sec) {
  if(sec < 120) return std::to_string(sec) + " s";
  if(sec < 7200) return std::to_string(sec / 60) + " min";
  return std::to_string(sec / 3600) + " h " + std::to_string((sec % 3600) / 60) + " min";
}

ReadyRow site_page_row(const SitePage &p, const std::string &url, const SiteGet &g, Ts now, const SitePagesConfig &c) {
  ReadyRow r("site");
  r.check = 14;
  r.id = "site_page:" + p.path;
  r.name = "site page " + p.path;
  (void)c;
  if(!g.ran || g.timed_out || g.exit != 0) {
    r.status = "FAIL";
    r.reason = "GET " + url + ": no answer: " + (g.why.empty() ? std::string("curl failed") : g.why);
    return r;
  }
  if(g.http != 200) {
    r.status = "FAIL";
    r.reason = "GET " + url + ": HTTP " + (g.http ? std::to_string(g.http) : std::string("?"));
    if(g.http == 406 || g.http == 403) r.reason += " (the host's request filter refused it: check user_agent / accept / accept_language)";
    else if(g.http >= 300 && g.http < 400) r.reason += " (a redirect, not followed: list the page's own URL in etc/ready.json)";
    return r;
  }
  std::string head = "HTTP 200, " + std::to_string((g.body.size() + 1023) / 1024) + " KB";
  bool trading = cal::is_trading_day(cal::to_et(now).date);
  std::vector<std::string> warns;
  std::string info;
  if(p.max_age_min > 0) {
    Ts at = 0;
    std::string text;
    int s = site_page_stamp(g.body, at, &text);
    if(s == 0) warns.push_back("no update stamp on the page");
    else if(s < 0) warns.push_back("update time \"" + text + "\"");
    else {
      long long age = trading_seconds(at, now);
      info = "updated " + text + " (" + age_words(age) + " old in trading-day time)";
      if(age > p.max_age_min * 60LL) warns.push_back("stale: " + info + ", limit " + std::to_string(p.max_age_min) + " min");
    }
  }
  if(p.site_msgs) {
    static const std::regex kMsg("class=\"osa-msg osa-msg-(warning|error)\"[^>]*>\\s*<strong>([^<]{0,80})</strong>");
    for(std::sregex_iterator it(g.body.begin(), g.body.end(), kMsg), end; it != end; ++it)
      warns.push_back("the page says " + (*it)[1].str() + ": " + (*it)[2].str());
  }
  if(warns.empty() || !trading) {
    r.status = "PASS";
    r.reason = head + (info.empty() ? "" : "; " + info);
    if(!warns.empty()) r.reason += "; not a trading day, freshness not judged";
    return r;
  }
  r.status = "WARN";
  r.reason = head;
  for(const std::string &w : warns) r.reason += "; " + w;
  return r;
}

// ---------------------------------------------------------------- in the run

std::vector<ReadyRow> site_page_rows(const SitePagesConfig &c, const ReadyOptions &o) {
  std::vector<ReadyRow> out;
  auto skip = [&](const std::string &why) {
    ReadyRow r("site");
    r.check = 14;
    r.id = "site_pages";
    r.name = "site pages";
    r.status = "SKIP";
    r.reason = why;
    out.push_back(r);
    return out;
  };
  if(c.base_url.empty() || c.pages.empty()) return skip("no site_pages base_url / pages in etc/ready.json");
  int minute = cal::to_et(o.now).minute;
  bool due = o.site_live || (o.site_at >= 0 && minute >= o.site_at && minute < o.site_at + kSiteRunWindowMin);
  if(!due) return skip("the live pages are read only in the " + (o.site_at >= 0 ? cal::hhmm(o.site_at) : std::string("09:00")) +
                       " run (--site-at) or with --site");
  for(const SitePage &p : c.pages) {   // one GET per page, no retry
    std::string url = c.base_url + p.path;
    out.push_back(site_page_row(p, url, site_get(o.curl_bin, url, c), o.now, c));
  }
  return out;
}

}  // namespace osa
