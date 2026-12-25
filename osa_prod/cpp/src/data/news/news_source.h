// SPDX-License-Identifier: GPL-3.0-or-later
// news_source.h: a news source (one class per live source, cpp/src/data/news/sources/), the HTTP fetch behind an
// interface, and each source's status file with its backoff.
//
// A source only builds its requests and parses a response body into items; it never fetches. The fetch is a
// Fetcher: DisabledFetcher (the default: every request answers "fetch disabled"), RecordedFetcher (tests and
// replays: recorded bodies) or the live CurlFetcher (news_fetch_live.h), which is built only for a source whose job
// in etc/jobs.json is enabled. All of them are disabled until the owner's takeover.
//
// Status: $OSA_PROD_DATA/news/status/<source>.json (atomic write): the last try and success, the items and new items,
// failures in a row, the last error and HTTP status, the next try, and per request label (a wire feed, or the
// source's host) a block after HTTP 401/403/429/5xx. The block is exponential: base * 2^(failures - 1), at most
// cap; any other failure waits the poll interval. A poll never runs before next_try, so there is no tight retry.
#ifndef OSA_NEWS_SOURCE_H
#define OSA_NEWS_SOURCE_H

#include <map>
#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "json_io.h"
#include "news_item.h"

namespace osa::news {

using Params = std::vector<std::pair<std::string, std::string>>;

// One HTTP GET. A value "{key:<field>}" in params or headers is filled by the live fetcher from the key store
// record key_record (drsecrets / EPDB: keys never appear in osa_prod files, status files or logs).
struct Request {
  std::string source;
  std::string label;                 // what a block applies to: the source's host, or one feed of it
  std::string url;                   // scheme, host and path (no query)
  Params params, headers;
  std::string key_record;            // "news/<source>"; "" = no key
  std::vector<std::string> symbols;  // what the request asked about (per-symbol and batch sources)
  Ts since = 0;                      // items older than this are not wanted
  int timeout_sec = 0;               // the longest this request may take, connect included (0: the fetcher's default)
  int connect_timeout_sec = 0;       // the longest the connect may take (0: the same as the request's timeout)
};

struct Response {
  Response() = default;
  Response(int s, std::string b, std::string e = "") : status(s), body(std::move(b)), error(std::move(e)) {}
  int status = 0;        // HTTP status; 0 = no answer (transport error, or the fetch is disabled)
  std::string body;
  std::string error;     // why there is no answer
  std::string retry_after;   // the answer's Retry-After header ("" none; the live fetcher fills it)
  bool rate_limited = false; // the shared rate limiter (data/rate_limit.h) held the request back or gave up after a 429
};

class Fetcher {
public:
  virtual ~Fetcher() = default;
  virtual Response get(const Request &r) = 0;
  // Before each request of a source with settings.rate_per_min > 0: the live fetcher waits so that one label gets
  // at most that many requests a minute (the old OSA's per-API rate_per_min pacing). Recorded and scripted fetchers do
  // not wait. Used where the shared rate limiter (data/rate_limit.h, one entry per provider domain) cannot be: Alpaca
  // news (60 a minute) shares its domain with the Alpaca market data, which a shared "alpaca" entry would space too.
  // The other paid news sources are spaced by the shared limiter (etc/rate_limits.json), not here.
  virtual void pace(const Request &, int /*rate_per_min*/) {}
  // the seconds clock a poll's budget and deadline are measured on (A247): monotonic, the wait of pace() and of the
  // shared rate limiter included; test fetchers answer a fake clock
  virtual double clock_sec() const;
};

// The fetcher of every build until the takeover: nothing leaves the machine
class DisabledFetcher : public Fetcher {
public:
  Response get(const Request &) override { return Response{0, "", "fetch disabled (news sources are off until the takeover)"}; }
};

enum class SourceKind { MarketWide, PerSymbol, Batch };
const char *kind_name(SourceKind k);

struct ParseResult {
  bool ok = true;
  std::string error;
  std::vector<Item> items;
};

struct SourceSettings {
  int poll_sec = 60;
  int slow_poll_sec = 0;        // A477: the poll interval while the market is closed (0: poll_sec; the old OSA's slow_poll_sec)
  int max_requests_per_day = 0; // A477: the most requests in a US Eastern day (0: no budget; the old OSA's)
  int max_symbols = 0;          // per-symbol / batch: the most symbols one poll asks about (0: all)
  int batch_size = 1;
  int lookback_hours = 72;      // since = now - lookback
  int backoff_base_sec = 60;    // the first block after a 403 / 429 / 5xx
  int backoff_cap_sec = 3600;   // the longest
  int stale_min = 30;           // 04:00-20:00 on a trading day (A275; was the regular session only): no success for this long is an alert
  int alert_after_failures = 3; // this many failed polls in a row is an alert
  int rate_per_min = 0;         // the most requests a minute to one label (0: no pacing; Fetcher::pace)
  int request_timeout_sec = 0;  // each request's hard timeout (0: the fetcher's default, 30 s)
  int poll_deadline_sec = 0;    // the whole poll's hard deadline, wall clock: no request starts after it (0: none)
  int poll_budget_sec = 0;      // the poll's time budget (A247): no request starts after it, the rest of the watch list is
                                // asked by the next polls (rotation); a planned stop, not an error (0: none)
  int auth_rest_sec = 0;        // after a 401 / 403 (the key refused): the label rests this long, one try per rest, not
                                // the short backoff (A247; 0: the backoff as for a 429 / 5xx)
  int auth_rest_cap_sec = 0;    // > 0: each 401 / 403 in a row doubles the rest (auth_rest_sec, 2x, 4x ...), at most this
                                // long, so a key refused for days is tried a few times a day, not every half hour (0: flat)
  int quota_status = 0;         // > 0: the HTTP status that means "the plan's daily quota is used up" (Marketaux: 402). It
                                // spends the day's budget: no request until the next US Eastern day (day_from_min), one
                                // WARN (news_quota_<source>), not counted as a failed poll
  int day_from_min = 0;         // the US Eastern minutes of the day the source is polled in, [from, to): outside them
  int day_to_min = 1440;        // nothing is asked and the next try is the window's next start (a small daily budget is
                                // spent in the useful hours, not overnight)
  bool rotate_symbols = true;   // per-symbol / batch: walk the watch list across polls (false: always its top)
  int pages = 1;                // A254: the most pages one request may read (a source with next_page; the old OSA's Alpaca: 2)
};

class NewsSource {
public:
  virtual ~NewsSource() = default;
  virtual std::string name() const = 0;
  virtual std::string title() const = 0;
  virtual SourceKind kind() const = 0;
  // the requests of one poll (symbols: the watch list for per-symbol and batch sources, already cut to max_symbols)
  virtual std::vector<Request> requests(const std::vector<std::string> &symbols, Ts since, Ts now) const = 0;
  // the items of one answer (ok false with why when the body is not the source's answer)
  virtual ParseResult parse(const Request &req, const std::string &body, Ts now) const = 0;
  // where the source keeps reference data under the osa_prod data root (SEC: the CIK -> ticker table)
  virtual void set_data_root(const std::string &) {}
  // A254: the request for the page after this answer (false: none); asked while settings.pages allows and the
  // poll's budget lasts
  virtual bool next_page(const Request &, const std::string & /*body*/, Request & /*next*/) const { return false; }
  SourceSettings settings;
};

std::unique_ptr<NewsSource> make_source(const std::string &name);
const std::vector<std::string> &source_names();   // the live sources, in poll order

// ---- status ----
struct LabelBlock {
  Ts until = 0;
  int failures = 0;
  int http = 0;
};
struct SourceStatus {
  std::string source;
  std::string day;               // US Eastern day the *_today counts are for
  Ts last_try = 0, last_success = 0, last_error_at = 0, last_items_at = 0, last_new_at = 0, next_try = 0;
  int last_items = 0, last_new = 0, last_http = 0, failures_in_row = 0, symbol_offset = 0;
  long polls_today = 0, errors_today = 0, items_today = 0, new_today = 0, requests_today = 0;
  std::string last_error;
  std::string quota_day;         // the US Eastern day the plan's daily quota answer (settings.quota_status) came; "" none
  std::map<std::string, LabelBlock> blocked;
  // A274 (H15): the failures in a row of each request label (a feed of the source), any failure (HTTP or a bad
  // answer), cleared by its next good answer; and its last error. One good feed no longer hides another's failures
  std::map<std::string, int> label_fails;
  std::map<std::string, std::string> label_error;
};
J status_json(const SourceStatus &s);
SourceStatus status_from_json(const J &j);
std::string status_path(const std::string &prod_data, const std::string &source);
SourceStatus load_status(const std::string &prod_data, const std::string &source);
bool save_status(const std::string &prod_data, const SourceStatus &s, std::string *why = nullptr);

// the block after the n-th failure in a row (n >= 1): base * 2^(n-1), at most cap
int backoff_sec(int failures, int base, int cap);
// HTTP statuses that block a label: 401, 403, 429, 5xx
bool blocking_status(int http);
bool auth_status(int http);   // 401 / 403: the key refused (A247)

// URL query text (application/x-www-form-urlencoded, as Python's urlencode)
std::string url_encode(const std::string &s);
std::string full_url(const Request &r);   // url?k=v&... (the {key:...} placeholders left as they are)

}  // namespace osa::news

#endif
