// SPDX-License-Identifier: GPL-3.0-or-later
// news_service.h: the osa_prod news data service: one poll of one source (fetch -> parse -> store -> status), the
// staleness check (per source and overall, alerts with a daily cap, $OSA_PROD_DATA/news/status.json for NewsView and
// the CLI), and the replay of recorded responses with a simulated clock (tests, coverage against the old OSA).
// Nothing here loops or sleeps: the manager's jobs (etc/jobs.json news_source_<name>, news_check) call one poll or
// one check and the program exits. Every time is a parameter (now), so a replay is exact.
#ifndef OSA_NEWS_SERVICE_H
#define OSA_NEWS_SERVICE_H

#include <map>
#include <functional>
#include <string>
#include <vector>

#include "news_source.h"
#include "news_store.h"
#include "provider_chain.h"

namespace osa::news {

// The symbols the per-symbol and batch sources ask about, best first (a watch file in the old OSA's news/watch.json
// shape: {"symbols": {SYM: {"tier": n, "sources": [...]}}}; tier, then name)
std::vector<std::string> load_watch(const std::string &path);

struct PollReport {
  std::string source;
  bool ran = false;
  std::string skipped;            // why it did not run (not due, no symbols)
  int requests = 0, ok = 0, failed = 0, blocked = 0, items = 0;
  AddStats added;
  std::string error;              // the last error of this poll
  std::string cut;                // the poll stopped at its time budget (A247): "budget N s: asked K of M requests"
  double secs = 0;                // the poll's time, pacing waits included (A247; the per-source timing in the job log)
  bool quota = false;             // the provider said the plan's daily quota is used up (settings.quota_status): a WARN,
                                  // the source rests to the next day; not a failed poll (the job exits 0)
};

// One poll of src at now (watch: the watch list for per-symbol and batch sources). Never runs before the
// status's next_try; a 401/403/429/5xx blocks its request label with an exponential backoff (a 401 / 403 for
// settings.auth_rest_sec when set, A247); no request starts after settings.poll_budget_sec (A247).
PollReport poll_source(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data, const std::vector<std::string> &watch,
                       Ts now);

// One recorded answer, applied as a poll of one request (the replay)
struct Recorded {
  Ts t = 0;
  std::string source, label;
  std::vector<std::string> symbols;
  int status = 200;
  std::string body, error;
};
PollReport apply_response(NewsSource &src, const Request &req, const Response &resp, Store &store, const std::string &prod_data, Ts now);

struct StaleSettings {
  int overall_stale_min = 30;   // in the regular session: no new item from any source this long = stale
  int daily_cap = 3;            // alerts per key per day
  int status_max_age_min = 15;  // NewsView: a status.json older than this = stale
};
struct StaleReport {
  bool market_hours = false;
  bool stale = false;
  std::string reason;
  Ts last_new_any = 0, last_success_any = 0;
  std::map<std::string, std::string> problems;   // source -> what is wrong
  int alerts_written = 0;
};
// The check of the enabled sources at now: writes news/status.json and raises the alerts
StaleReport check_staleness(const std::string &prod_data, const std::vector<std::string> &enabled, Ts now,
                            const StaleSettings &s = StaleSettings());

// The replay of a recorded folder (index.jsonl: {"t", "source", "label", "symbols", "status", "body": file, "error"})
// into prod_data, with the staleness check every check_every_sec of simulated time over the enabled sources
struct ReplaySummary {
  int responses = 0, new_items = 0, merged = 0, duplicates = 0, failures = 0, alerts = 0;
  std::map<std::string, int> new_by_source;
};
bool load_recorded(const std::string &dir, std::vector<Recorded> &out, std::string *why);
ReplaySummary replay(const std::vector<Recorded> &rec, const std::string &prod_data, const std::vector<std::string> &enabled,
                     int check_every_sec = 300);

// The jobs file's enabled sources (etc/jobs.json: news_source_<name> with "enabled": true)
std::vector<std::string> enabled_sources(const std::string &jobs_json);
// One job's "enabled" (false when the job or the file is missing)
bool job_enabled(const std::string &jobs_json, const std::string &name);

// ---- the provider chain (docs/data_providers.md) ----
// The company news sources are one chain (etc/providers.json services.news: the three paid sources, in the old OSA's
// order); the free company news sources and the market-wide sources with no paid alternative (halts, SEC, wires)
// are its supplements and keep their own jobs. The news chain polls all (ChainConfig::poll "all", the owner 12/15:
// "every cycle, like the old OSA"): one poll (job news_chain, a manager job, never cron) asks every chain source that is not
// resting, one after another, each paced by its provider's rate limit; their items are merged in the store (dedupe:
// news_store.h, the source id per source, then the old OSA's item id = the normalized headline + the US Eastern day,
// which merges the same story from two sources and unions its symbols; never the URL). A paid source that fails is
// a FAIL naming it (alert provider_failed:news:<name>) even while the others answer; none answering is the hard
// fail (provider_down:news). A provider "answers" when its poll got an answer, or when it is not due yet and its
// last poll was good. A chain provider's 401/403/429/5xx block is capped at the chain's probe_cap_sec. Before any
// fetch the chain checks the feeds owner flag (only osa_prod fetches; the old OSA's poller keeps the feeds until the owner
// switches it).
struct ChainPoll {
  data::CycleReport cycle;
  std::vector<PollReport> polls;
};
ChainPoll poll_chain(data::ProviderChain &chain, Fetcher &f, Store &store, const std::string &prod_data,
                     const std::vector<std::string> &watch, Ts now);
// One poll of a supplement (a source with no paid alternative: halts, SEC, wires) as a chain of its own, the
// service "news_<source>" (services/news_<source>/status.json): the same feeds owner guard, and a source that
// fails is shown (ok false, last_error), counted FAIL and alerted once (on the change, then once a day), not per poll.
ChainPoll poll_supplement(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data,
                          const std::vector<std::string> &watch, Ts now);
// A supplement whose poll_sec is under a minute (nasdaq_halts 20 s, sec and wires 30 s: the old OSA's poll_sec, A113)
// is polled again within one run of its every-minute job: after each poll the run sleeps until the source's next_try
// and polls again while that is within budget_sec of the run's start (0: one poll). clock / sleep_for are the wall
// clock and the sleep (tests pass a fake pair). polls: every poll's report; cycle: the last one's.
ChainPoll poll_supplement_repeat(NewsSource &src, Fetcher &f, Store &store, const std::string &prod_data,
                                 const std::vector<std::string> &watch, int budget_sec, const std::function<Ts()> &clock,
                                 const std::function<void(int)> &sleep_for);
// The run budget of poll_supplement_repeat for a source: 40 s (the job runs each minute; the last poll ends before the next run) when poll_sec < 60, else 0
int repeat_budget_sec(const NewsSource &src);
// The sources the staleness check watches: the enabled supplements, and when the news_chain job is enabled every
// chain source (poll "all"), or only the chain's current provider (poll "first": a backup that is not polled while
// the primary answers is not stale)
std::vector<std::string> watched_sources(const std::string &jobs_json, const data::ChainConfig &news, const std::string &prod_data);

// the e-mail reader's news/status/email.json after one poll (A248; news_cli `poll --source email`)
void record_email_status(const std::string &prod_data, bool ok, const std::string &error, int items, int new_items, Ts now,
                         int poll_sec = 120);

}  // namespace osa::news

#endif
