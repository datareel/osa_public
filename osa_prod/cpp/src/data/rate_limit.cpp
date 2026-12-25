// SPDX-License-Identifier: GPL-3.0-or-later
#include "rate_limit.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <regex>
#include <set>
#include <thread>

#include "calendar.h"

namespace fs = std::filesystem;

namespace osa::data {

const HostLimit *RateLimits::find(const std::string &name) const {
  auto it = hosts.find(name);
  return it == hosts.end() ? nullptr : &it->second;
}

namespace {
bool good_name(const std::string &n) {
  if(n.empty() || n.size() > 40 || !std::islower(static_cast<unsigned char>(n[0]))) return false;
  for(char c : n)
    if(!std::islower(static_cast<unsigned char>(c)) && !std::isdigit(static_cast<unsigned char>(c)) && c != '-') return false;
  return true;
}
std::string lower(std::string s) {
  for(auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}
double real_clock() {
  return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}
void real_sleep(double s) {
  if(s > 0) std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(std::ceil(s * 1000))));
}
std::string when(double t) { return cal::et_iso(static_cast<Ts>(std::ceil(t))) + " ET"; }
std::string secs(double s) {
  char b[32];
  std::snprintf(b, sizeof b, s < 10 ? "%.1f" : "%.0f", s);
  return b;
}
}  // namespace

bool parse_rate_limits(const J &j, RateLimits &out, std::vector<std::string> &errs) {
  out = RateLimits{};
  if(!j.is_object()) {
    errs.push_back("not a JSON object");
    return false;
  }
  for(auto it = j.begin(); it != j.end(); ++it)
    if(it.key() != "schema" && it.key() != "description" && it.key() != "providers") errs.push_back("unknown key " + it.key());
  if(j.value("schema", std::string()) != "rate_limits/1") errs.push_back("schema must be rate_limits/1");
  if(!j.contains("providers") || !j["providers"].is_object()) {
    errs.push_back("providers must be an object");
    return false;
  }
  static const std::set<std::string> keys = {"min_interval_sec", "backoff_base_sec", "backoff_cap_sec", "retries_after_block",
                                             "max_wait_sec", "rate_per_min", "note"};
  for(auto it = j["providers"].begin(); it != j["providers"].end(); ++it) {
    const std::string &n = it.key();
    const J &p = it.value();
    if(!good_name(n)) {
      errs.push_back("provider name " + n + ": a domain label ([a-z][a-z0-9-]*), never a host");
      continue;
    }
    if(!p.is_object()) {
      errs.push_back(n + ": not an object");
      continue;
    }
    HostLimit h;
    h.name = n;
    bool ok = true;
    for(auto k = p.begin(); k != p.end(); ++k)
      if(!keys.count(k.key())) {
        errs.push_back(n + ": unknown key " + k.key());
        ok = false;
      }
    auto num = [&](const char *k, double lo, double hi, double &v) {
      if(!p.contains(k)) return;
      if(!p[k].is_number() || p[k].get<double>() < lo || p[k].get<double>() > hi) {
        errs.push_back(n + ": " + k + " must be a number in [" + secs(lo) + ", " + secs(hi) + "]");
        ok = false;
        return;
      }
      v = p[k].get<double>();
    };
    auto inum = [&](const char *k, int lo, int hi, int &v) {
      if(!p.contains(k)) return;
      if(!p[k].is_number_integer() || p[k].get<long long>() < lo || p[k].get<long long>() > hi) {
        errs.push_back(n + ": " + k + " must be an integer in [" + std::to_string(lo) + ", " + std::to_string(hi) + "]");
        ok = false;
        return;
      }
      v = p[k].get<int>();
    };
    num("min_interval_sec", 0, 600, h.min_interval_sec);
    if(p.contains("rate_per_min")) {   // the old OSA's form: N requests a minute, spaced evenly (60 / N s apart)
      double rpm = 0;
      num("rate_per_min", 0.1, 6000, rpm);
      if(p.contains("min_interval_sec")) {
        errs.push_back(n + ": rate_per_min or min_interval_sec, not both");
        ok = false;
      } else if(rpm > 0) {
        h.min_interval_sec = 60.0 / rpm;
      }
    }
    inum("backoff_base_sec", 1, 3600, h.backoff_base_sec);
    inum("backoff_cap_sec", 1, 86400, h.backoff_cap_sec);
    inum("retries_after_block", 0, 10, h.retries_after_block);
    inum("max_wait_sec", 0, 7200, h.max_wait_sec);
    if(h.backoff_cap_sec < h.backoff_base_sec) {
      errs.push_back(n + ": backoff_cap_sec below backoff_base_sec");
      ok = false;
    }
    if(ok) out.hosts[n] = h;
  }
  return errs.empty();
}

bool load_rate_limits_file(const std::string &path, RateLimits &out, std::vector<std::string> &errs) {
  J j;
  std::string why;
  if(!read_json(path, j, &why)) {
    errs.push_back(path + ": " + why);
    out = RateLimits{};
    return false;
  }
  return parse_rate_limits(j, out, errs);
}

std::string rate_limits_path(const std::string &prod_data, const std::string &repo_dir) {
  std::string p = prod_data + "/etc/rate_limits.json";
  if(!prod_data.empty() && fs::exists(p)) return p;
  return repo_dir + "/etc/rate_limits.json";
}

std::string rate_state_dir(const std::string &prod_data) { return prod_data + "/var/rate_limits"; }

std::string url_host(const std::string &url) {
  size_t s = url.find("://");
  size_t b = s == std::string::npos ? 0 : s + 3;
  size_t e = url.find_first_of("/?#", b);
  std::string h = url.substr(b, e == std::string::npos ? std::string::npos : e - b);
  size_t at = h.rfind('@');
  if(at != std::string::npos) h = h.substr(at + 1);
  size_t colon = h.find(':');
  if(colon != std::string::npos) h = h.substr(0, colon);
  return lower(h);
}

std::string domain_label(const std::string &host) {
  size_t last = host.rfind('.');
  if(last == std::string::npos || last == 0) return "";
  size_t prev = host.rfind('.', last - 1);
  return host.substr(prev == std::string::npos ? 0 : prev + 1, last - (prev == std::string::npos ? 0 : prev + 1));
}

int parse_retry_after(const std::string &value, double now) {
  std::string v = value;
  while(!v.empty() && std::isspace(static_cast<unsigned char>(v.back()))) v.pop_back();
  size_t b = 0;
  while(b < v.size() && std::isspace(static_cast<unsigned char>(v[b]))) b++;
  v = v.substr(b);
  if(v.empty()) return -1;
  if(std::all_of(v.begin(), v.end(), [](char c) { return std::isdigit(static_cast<unsigned char>(c)); })) {
    if(v.size() > 6) return 86400;
    return std::min(std::atoi(v.c_str()), 86400);
  }
  // an HTTP date: "Wed, 21 Oct 2015 07:28:00 GMT" (IMF-fixdate)
  struct tm t {};
  const char *end = strptime(v.c_str(), "%a, %d %b %Y %H:%M:%S GMT", &t);
  if(!end || *end) return -1;
  double at = static_cast<double>(timegm(&t));
  double d = std::ceil(at - now);
  return d <= 0 ? 0 : static_cast<int>(std::min(d, 86400.0));
}

int parse_body_block(const std::string &body) {
  static const std::regex re(R"((blocked|try again in|retry after|retry in|wait)\D{0,20}?(\d{1,5})\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes)\b)",
                             std::regex::icase);
  std::string head = body.substr(0, 4096);
  std::smatch m;
  if(!std::regex_search(head, m, re)) return -1;
  int n = std::atoi(m[2].str().c_str());
  std::string unit = lower(m[3].str());
  if(unit[0] == 'm') n *= 60;
  return std::min(n, 86400);
}

// ---- HostLimiter ----
HostLimiter::HostLimiter(std::string state_dir, HostLimit lim, Clock clock, Sleep sleep)
    : dir_(std::move(state_dir)), lim_(std::move(lim)), clock_(clock ? std::move(clock) : Clock(real_clock)),
      sleep_(sleep ? std::move(sleep) : Sleep(real_sleep)) {}

std::string HostLimiter::path() const { return dir_ + "/" + lim_.name + ".json"; }

namespace {
LimiterState read_state(const std::string &path) {
  LimiterState s;
  J j;
  if(!read_json(path, j) || !j.is_object()) return s;   // none yet, or torn: a fresh state (the lock keeps it rare)
  s.next_at = j.value("next_at", 0.0);
  s.blocked_until = j.value("blocked_until", 0.0);
  s.last_429_at = j.value("last_429_at", 0.0);
  s.strikes = j.value("strikes", 0);
  s.last_http = j.value("last_http", 0);
  s.reason = j.value("reason", std::string());
  return s;
}
void write_state(const std::string &path, const LimiterState &s) {
  J j = {{"schema", "rate_limit_state/1"}, {"next_at", s.next_at},   {"blocked_until", s.blocked_until}, {"last_429_at", s.last_429_at},
         {"strikes", s.strikes},          {"last_http", s.last_http}, {"reason", s.reason}};
  if(s.blocked_until > 0) j["blocked_until_et"] = when(s.blocked_until);
  atomic_write(path, j.dump() + "\n");
}
void locked(const std::string &path, const std::function<void()> &fn) {
  if(!with_lock(path, fn)) fn();   // no lock file (a read-only data root): best effort in this process
}
}  // namespace

LimiterState HostLimiter::state() const {
  LimiterState s;
  locked(path(), [&] { s = read_state(path()); });
  return s;
}

bool HostLimiter::acquire(double deadline, std::string &why, double *waited) {
  double start = clock_(), slept = 0;
  for(;;) {
    bool got = false;
    double target = 0;
    LimiterState s;
    locked(path(), [&] {
      s = read_state(path());
      double now = clock_();
      target = std::max(s.next_at, s.blocked_until);
      if(target <= now) {
        s.next_at = now + lim_.min_interval_sec;
        write_state(path(), s);
        got = true;
      }
    });
    if(got) {
      if(waited) *waited = slept;
      return true;
    }
    bool blocked = s.blocked_until >= target && s.blocked_until > 0;
    std::string what = blocked ? lim_.name + " blocked until " + when(s.blocked_until) + (s.reason.empty() ? "" : " (" + s.reason + ")")
                               : lim_.name + " spacing (" + secs(lim_.min_interval_sec) + " s between requests)";
    if(deadline > 0 && target > deadline) {
      why = "rate limited: " + what + "; the wait ends after this job's deadline " + when(deadline) + ", request not sent";
      if(waited) *waited = slept;
      return false;
    }
    if(lim_.max_wait_sec > 0 && target - start > lim_.max_wait_sec) {
      why = "rate limited: " + what + "; the wait is over max_wait_sec " + std::to_string(lim_.max_wait_sec) + " s, request not sent";
      if(waited) *waited = slept;
      return false;
    }
    double d = target - clock_();
    if(d > 0) {
      sleep_(d);
      slept += d;
    }
  }
}

double HostLimiter::record(int status, int block_sec) {
  double until = 0;
  locked(path(), [&] {
    LimiterState s = read_state(path());
    double now = clock_();
    if(status == 429) {
      s.strikes++;
      int b = block_sec >= 0 ? block_sec
                             : static_cast<int>(std::min<double>(lim_.backoff_cap_sec, lim_.backoff_base_sec * std::pow(2.0, std::min(s.strikes - 1, 20))));
      b = std::max(b, 1);
      s.blocked_until = std::max(s.blocked_until, now + b);
      s.next_at = std::max(s.next_at, s.blocked_until);
      s.last_429_at = now;
      s.last_http = 429;
      s.reason = "HTTP 429, " + (block_sec >= 0 ? "the provider asked " + std::to_string(b) + " s"
                                                : "backoff " + std::to_string(b) + " s (429 #" + std::to_string(s.strikes) + " in a row)");
      until = s.blocked_until;
      write_state(path(), s);
    } else if(status > 0 && status < 500 && (s.strikes != 0 || s.last_http != status)) {
      s.strikes = 0;
      s.last_http = status;
      write_state(path(), s);
    }
  });
  return until;
}

// ---- RateGate ----
RateGate::RateGate(news::Fetcher &inner, RateLimits limits, std::string state_dir, double deadline, HostLimiter::Clock clock,
                   HostLimiter::Sleep sleep, std::function<void(const std::string &)> note)
    : inner_(inner), limits_(std::move(limits)), dir_(std::move(state_dir)), deadline_(deadline), clock_(std::move(clock)),
      sleep_(std::move(sleep)), note_(std::move(note)) {}

HostLimiter &RateGate::limiter(const HostLimit &h) {
  auto &p = lims_[h.name];
  if(!p) p = std::make_unique<HostLimiter>(dir_, h, clock_, sleep_);
  return *p;
}

news::Response RateGate::get(const news::Request &r) {
  const HostLimit *h = limits_.find(domain_label(url_host(r.url)));
  if(!h) return inner_.get(r);
  HostLimiter &L = limiter(*h);
  auto now = [&] { return clock_ ? clock_() : real_clock(); };
  news::Response last;
  bool have429 = false;
  for(int tries = 0;; tries++) {
    std::string why;
    if(!L.acquire(deadline_, why)) {
      limited_++;
      last_ = why;
      if(note_) note_(why + " [" + r.label + "]");
      news::Response x = have429 ? last : news::Response{0, "", ""};
      x.error = why;
      x.rate_limited = true;
      return x;
    }
    news::Response resp = inner_.get(r);
    if(resp.status != 429) {
      L.record(resp.status);
      return resp;
    }
    blocks_++;
    int ra = parse_retry_after(resp.retry_after, now());
    int block = ra >= 0 ? ra : parse_body_block(resp.body);
    double until = L.record(429, block);
    if(note_)
      note_("rate limit: HTTP 429 from " + h->name + " [" + r.label + "]; every " + h->name + " caller waits until " + when(until) +
            (ra >= 0 ? " (Retry-After " + std::to_string(ra) + " s)" : block >= 0 ? " (the answer asked " + std::to_string(block) + " s)" : ""));
    if(tries >= h->retries_after_block) {
      limited_++;
      resp.rate_limited = true;
      resp.error = "rate limited: HTTP 429 from " + h->name + ", blocked until " + when(until) +
                   (h->retries_after_block ? " after " + std::to_string(h->retries_after_block) + " retries" : "");
      last_ = resp.error;
      return resp;
    }
    last = resp;
    have429 = true;
  }
}

double job_deadline(double margin_sec) {
  const char *v = std::getenv("OSA_JOB_DEADLINE");
  if(!v || !*v) return 0;
  char *end = nullptr;
  double d = std::strtod(v, &end);
  if(end == v || d <= 0) return 0;
  return d - margin_sec;
}

std::unique_ptr<RateGate> live_rate_gate(news::Fetcher &inner, const std::string &prod_data, const std::string &repo_dir) {
  RateLimits lim;
  std::vector<std::string> errs;
  std::string p = rate_limits_path(prod_data, repo_dir);
  if(!load_rate_limits_file(p, lim, errs)) {
    std::cerr << "rate limits refused (" << p << "):";
    for(auto &e : errs) std::cerr << " " << e << ";";
    std::cerr << "\n";
    std::string repo = repo_dir + "/etc/rate_limits.json";
    errs.clear();
    if(p == repo || !load_rate_limits_file(repo, lim, errs)) {
      std::cerr << "rate limits: no usable file, requests are not spaced\n";
      lim = RateLimits{};
    } else {
      std::cerr << "rate limits: using " << repo << "\n";
    }
  }
  double deadline = job_deadline();
  if(deadline > 0 && deadline <= real_clock()) deadline = 0;   // not a live job's clock (a replay): no deadline
  return std::make_unique<RateGate>(inner, lim, rate_state_dir(prod_data), deadline, nullptr, nullptr,
                                    [](const std::string &m) { std::cerr << m << "\n"; });
}

}  // namespace osa::data
