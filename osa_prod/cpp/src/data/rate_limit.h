// SPDX-License-Identifier: GPL-3.0-or-later
// rate_limit.h: the shared rate limiter of the rate-limited providers (docs/data_providers.md "Rate limits").
//
// osa_prod's data jobs run as separate processes (the news chain and its sources, the screener, the fundamentals, the
// info table, the SIP gather, the quote tables, the calendar). A provider counts their requests together, so the
// spacing and a block after HTTP 429 are shared through files, one per provider:
//
//   $OSA_PROD_DATA/var/rate_limits/<name>.json        {"next_at", "blocked_until", "strikes", "last_http", ...}
//   $OSA_PROD_DATA/var/rate_limits/<name>.json.lock   the flock every reader and writer holds (json_io with_lock)
//
// <name> is the provider's domain label: the part of the request's host before its top-level domain
// (elite.<name>.com and <name>.com are one provider). The limits are settings: etc/rate_limits.json in the data
// root, else the repo's (provider names only, no hosts, no keys). A request to a host with no entry passes untouched.
//
//   - spacing: a request waits until next_at; taking the slot moves next_at to now + min_interval_sec;
//   - a 429 blocks the provider for every caller until blocked_until: Retry-After (seconds or an HTTP date), else a
//     block length the answer's body names ("try again in 60 seconds"), else backoff_base_sec * 2^(strikes-1) up to
//     backoff_cap_sec. Nothing is sent to the provider before blocked_until: no retry during the block;
//   - after the block the 429'd request is sent again, at most retries_after_block times;
//   - a deadline (a manager job's timeout: $OSA_JOB_DEADLINE, set by the scheduler) or max_wait_sec: a wait that
//     would pass it is not started; the request answers "rate limited: ..." at once (Response.rate_limited).
#ifndef OSA_DATA_RATE_LIMIT_H
#define OSA_DATA_RATE_LIMIT_H

#include <functional>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "json_io.h"
#include "news_source.h"

namespace osa::data {

struct HostLimit {
  std::string name;               // the provider's domain label ([a-z][a-z0-9-]*)
  double min_interval_sec = 2.0;  // between two requests to the provider, over every process (or rate_per_min: 60 / N)
  int backoff_base_sec = 60;      // the block after a 429 with no Retry-After, doubled per 429 in a row
  int backoff_cap_sec = 900;      // the longest such block
  int retries_after_block = 0;    // a 429'd request is sent again after the block this many times
  int max_wait_sec = 900;         // the longest wait for a slot when there is no deadline
};
struct RateLimits {
  std::map<std::string, HostLimit> hosts;
  const HostLimit *find(const std::string &name) const;
};

// Check and load ("schema": "rate_limits/1"; unknown keys, bad names and out-of-range values are refused)
bool parse_rate_limits(const J &j, RateLimits &out, std::vector<std::string> &errs);
bool load_rate_limits_file(const std::string &path, RateLimits &out, std::vector<std::string> &errs);
// $OSA_PROD_DATA/etc/rate_limits.json when it exists, else <repo>/etc/rate_limits.json
std::string rate_limits_path(const std::string &prod_data, const std::string &repo_dir);
std::string rate_state_dir(const std::string &prod_data);

std::string url_host(const std::string &url);       // "https://a.b.invalid:443/x?y" -> "a.b.invalid"
std::string domain_label(const std::string &host);  // "a.b.invalid" -> "b", "b.io" -> "b", "" when none

// Retry-After: delta seconds or an HTTP date (RFC 7231) -> seconds from now; -1 when absent or unreadable
int parse_retry_after(const std::string &value, double now);
// a block length a 429 body names ("blocked 60 s", "try again in 2 minutes", "retry after 30 seconds"); -1 none
int parse_body_block(const std::string &body);

struct LimiterState {
  double next_at = 0, blocked_until = 0, last_429_at = 0;
  int strikes = 0, last_http = 0;
  std::string reason;   // why the last block was set
};

// One provider's shared state. clock: UTC seconds (tests: a fake clock); sleep: waits that many seconds.
class HostLimiter {
public:
  using Clock = std::function<double()>;
  using Sleep = std::function<void(double)>;
  HostLimiter(std::string state_dir, HostLimit lim, Clock clock = nullptr, Sleep sleep = nullptr);
  // wait for this request's slot (spacing and any block); false with why ("rate limited: ...") when the wait would
  // pass deadline (UTC s, 0 = none) or max_wait_sec. waited: the seconds slept.
  bool acquire(double deadline, std::string &why, double *waited = nullptr);
  // an answer: a 429 sets blocked_until for every caller (block_sec >= 0: that length, else the exponential
  // backoff) and returns it; any other answer below 500 clears the 429 count. Returns the block end (0: none).
  double record(int status, int block_sec = -1);
  LimiterState state() const;
  const HostLimit &limit() const { return lim_; }
  std::string path() const;

private:
  std::string dir_;
  HostLimit lim_;
  Clock clock_;
  Sleep sleep_;
};

// The fetcher every live provider fetch goes through: requests to a provider in the limits take their slot first;
// every other request passes untouched. note: where the gate says what happened (a block set, a request refused);
// the live gate writes it to stderr (the job's log).
class RateGate : public news::Fetcher {
public:
  RateGate(news::Fetcher &inner, RateLimits limits, std::string state_dir, double deadline = 0, HostLimiter::Clock clock = nullptr,
           HostLimiter::Sleep sleep = nullptr, std::function<void(const std::string &)> note = nullptr);
  news::Response get(const news::Request &r) override;
  // a source's own per-label pacing (Fetcher::pace: Alpaca news' rate_per_min) goes to the wrapped fetcher
  void pace(const news::Request &r, int rate_per_min) override { inner_.pace(r, rate_per_min); }
  double clock_sec() const override { return inner_.clock_sec(); }
  int limited() const { return limited_; }            // requests answered "rate limited"
  int blocks() const { return blocks_; }              // 429 answers seen
  const std::string &last_limited() const { return last_; }
  double deadline() const { return deadline_; }

private:
  HostLimiter &limiter(const HostLimit &h);
  news::Fetcher &inner_;
  RateLimits limits_;
  std::string dir_;
  double deadline_;
  HostLimiter::Clock clock_;
  HostLimiter::Sleep sleep_;
  std::function<void(const std::string &)> note_;
  std::map<std::string, std::unique_ptr<HostLimiter>> lims_;
  int limited_ = 0, blocks_ = 0;
  std::string last_;
};

// a manager job's deadline: $OSA_JOB_DEADLINE (UTC s, the scheduler sets it from timeout_sec) less margin_sec; 0 none
double job_deadline(double margin_sec = 15);
// the live gate: the limits of rate_limits_path (a bad file is reported on stderr; the repo's file is used, else
// none), the state under rate_state_dir, the job's deadline, notes on stderr, the real clock
std::unique_ptr<RateGate> live_rate_gate(news::Fetcher &inner, const std::string &prod_data, const std::string &repo_dir);

}  // namespace osa::data

#endif
