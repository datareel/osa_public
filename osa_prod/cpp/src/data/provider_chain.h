// SPDX-License-Identifier: GPL-3.0-or-later
// provider_chain.h: the one provider chain every osa_prod data service uses (docs/data_providers.md).
//
// Owner rule: the paid data providers are the primary data, free sources are the backup. For each data type
// (quotes, screener, fundamentals, news, options) etc/providers.json lists a chain: paid providers first, then free
// ones. A chain cycle tries the providers in that order and stops at the first that answers; a provider that fails
// rests on a short backoff (probe_sec * 2^(n-1), at most probe_cap_sec), so the primary is probed again within
// minutes and the service returns to it as soon as it answers.
//
// Lesson (the old OSA, 11/23 - 12/14): a paid feed fell back to a free one for three weeks with only an INFO log line.
// So here a fallback from a paid primary is:
//   logged      $OSA_PROD_DATA/services/<service>/events.jsonl and stderr
//   shown       $OSA_PROD_DATA/services/<service>/status.json (schema service_status/1, read by the readiness check
//               and the cockpit) and chain.json (every provider's state)
//   counted     level_of(status): FAIL (a free-only chain on fallback is a WARN)
//   alerted     once on the change and once each US Eastern day while it lasts, through the one alert path
//               (var/alerts.jsonl, AlertLog)
//
// Owner rule: one poller per provider ("we cannot duplicate the feeds or they will get capped"). Before any fetch
// the chain reads the takeover flag $OSA_PROD_DATA/etc/feeds_owner.json ({"schema": "feeds_owner/1", "owner":
// "old_osa" | "osa"}, set by the owner by hand). Missing or bad means the old OSA. While the old OSA owns the feeds every
// osa_prod fetch is refused, even when its job is enabled, and the status says so (level HELD).
//
// Records: every record a service keeps carries its source (the provider's name): tag_records() for JSON records;
// a news item carries it as its "api".
#ifndef OSA_PROVIDER_CHAIN_H
#define OSA_PROVIDER_CHAIN_H

#include <functional>
#include <map>
#include <string>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa::data {

// ---- config: etc/providers.json ----
struct ProviderSpec {
  std::string name;    // [a-z][a-z0-9_]*: the record tag and the key record name (never a host)
  std::string title;   // for people
  bool paid = false;
  std::string note;
};
struct ChainConfig {
  std::string service;                    // quotes | screener | fundamentals | news | options | calendar
  std::string data_type;                  // the data type of etc/providers.json (kept when a job renames service);
                                          // "" = taken from service. Its feeds stack: feed_stack_of (feeds_registry.h)
  std::string description;
  std::vector<ProviderSpec> chain;        // paid first, then free
  std::vector<std::string> supplements;   // always polled beside the chain (no paid alternative; news: halts, SEC)
  int probe_sec = 60;                     // a failed provider's first rest
  int probe_cap_sec = 300;                // its longest rest (the primary is probed at least this often)
  // "first" (the default): a cycle stops at the first provider that answers; a fallback from a paid primary is a
  // FAIL. "all" (news, the owner 12/15: "every cycle, like the old OSA"): every PAID provider that is not resting is asked
  // each cycle and their items merged; the service is ok while any answered, a paid provider that failed (or is
  // resting after a failure) makes it a FAIL naming that provider (alert provider_failed:<service>:<name>). The free
  // providers after them are backups only: asked, in order, only when no paid provider answered this cycle; landing
  // on one is the fallback FAIL (mode fallback, alert provider_fallback:<service>). None answering is the hard fail
  // (down).
  std::string poll = "first";
  // The level of the "down" alert (poll "first"): "error" (a FAIL, pushed to the phone) or "warn" (in the alert log
  // and status only). Not read from etc/providers.json: the news supplements set it (news_service.cpp
  // poll_supplement, A114): a free supplement that does not answer (an HTTP 429 from a free company news site) is a WARN, as
  // in the old OSA; nasdaq_halts stays a FAIL.
  std::string down_level = "error";
  bool poll_all() const { return poll == "all"; }
  const ProviderSpec &primary() const { return chain.front(); }
  const ProviderSpec *find(const std::string &name) const;
};
struct ProvidersConfig {
  std::map<std::string, ChainConfig> services;
};
const std::vector<std::string> &service_names();   // the data types, in order (quotes .. options, calendar)
// Check and load (unknown keys, credential keys, host names, a free provider before a paid one, bad ranges: refused)
bool load_providers(const J &file, ProvidersConfig &out, std::vector<std::string> &errs);
bool load_providers_file(const std::string &path, ProvidersConfig &out, std::vector<std::string> &errs);
// $OSA_PROD_DATA/etc/providers.json when it exists, else the repo's etc/providers.json
std::string providers_path(const std::string &prod_data, const std::string &repo_dir);

// ---- the feeds owner flag ----
extern const char *const kFeedsHeld;   // "old_osa owns the feeds (one poller per provider)"
struct FeedsOwner {
  std::string owner = "old_osa";      // "old_osa" | "osa"
  bool from_file = false;
  std::string error;                   // why a file that is there was not taken (then the owner is the old OSA)
  bool osa() const { return owner == "osa"; }
};
FeedsOwner read_feeds_owner(const std::string &prod_data);
// A service status written while osa_prod owned the feeds (a feed test, or a takeover since undone), read while osa_prod does not
// own them: not current. Returns "from the feed test at <updated>, not current" for such a status, else "" (also
// whenever osa_prod owns the feeds now: then the normal rules, staleness included, apply). Who owned the feeds at the write
// is the status's own "feeds_owner" when it has one, else its chain.json's (written with it). CHANGELOG A95.
std::string feed_test_leftover(const std::string &prod_data, const std::string &service, const J &status, bool osa_owns_now);

// ---- state and status ----
struct ProviderState {
  int failures_in_row = 0;
  Ts last_try = 0, last_ok = 0, last_fail = 0, next_try = 0;
  std::string last_error;
  std::string alert_day;   // poll "all": the US Eastern day of this provider's last provider_failed alert
};
struct ChainState {
  std::string mode;            // "" (never ran) | primary | fallback | down | held
  std::string current;         // the provider that answered the last cycle ("" when none)
  Ts last_ok = 0, since = 0;   // since: when the mode began
  std::string last_error;
  std::string alert_day;       // the US Eastern day of the last fallback / down alert
  std::string paid_alert_day;  // the US Eastern day of the last "every paid provider disabled" alert
  std::map<std::string, ProviderState> providers;
};
std::string service_dir(const std::string &prod_data, const std::string &service);
std::string service_status_path(const std::string &prod_data, const std::string &service);

enum class Level { Pass, Warn, Fail, Held, None, Disabled };
const char *level_name(Level l);   // PASS WARN FAIL HELD NONE DISABLED
// The readiness level of a status.json: NONE (missing / not service_status/1), DISABLED (every provider of the chain
// is disabled in etc/feeds.json: the service is not used), HELD (feeds owned by the old OSA), FAIL (nothing answered, a
// paid primary fell back, every paid provider is disabled, or in a poll "all" chain a paid provider failed), WARN (a
// free primary fell back, or a free provider of a poll "all" chain failed), PASS
Level level_of(const J &status);

struct Attempt {
  bool ok = false;
  std::string error;
};
struct CycleReport {
  bool held = false;
  bool ok = false;
  std::string provider;              // who answered ("" when none)
  std::vector<std::string> tried;    // "name: ok" / "name: error" / "name: resting until ..."
  std::string event;                 // "" | fallback | down | recovered | held | failed (poll "all": a provider failed)
                                     // | disabled | paid_disabled
  std::vector<std::string> disabled; // the providers skipped as disabled (etc/feeds.json): not tried, not a failure
  bool paid_disabled = false;        // the chain has paid providers and every one is disabled (a FAIL)
  bool alerted = false;
  Level level = Level::None;
  J status;
};

class ProviderChain {
public:
  ProviderChain(ChainConfig cfg, std::string prod_data);
  const ChainConfig &config() const { return cfg_; }
  // One cycle at now: the providers in order, skipping those resting and those disabled in etc/feeds.json (re-read
  // each cycle when it changed), until one answers. The primary is the first enabled provider, so a disabled provider
  // is never a fallback. fetch is called only when osa_prod owns the feeds. Writes status.json, chain.json, events, and
  // raises the alerts.
  CycleReport run(Ts now, const std::function<Attempt(const ProviderSpec &)> &fetch);
  // For a service that fetches in parts (many symbols, many requests, one provider per part): the providers that may
  // be asked now (not resting, chain order; empty while the old OSA owns the feeds), then the cycle recorded from what
  // each provider did. A provider missing from outcomes did not answer. record() is run() over those outcomes, so the
  // status, events, alerts and backoff are the same as for a one-request service.
  std::vector<ProviderSpec> usable(Ts now) const;   // also without the disabled ones
  CycleReport record(Ts now, const std::map<std::string, Attempt> &outcomes);
  // A241: after a cycle, the provider that answered left some symbols out (a company missing from the paid export):
  // those went to `backup` (the next usable provider of the chain, "" when none could be asked), which answered
  // `answered` of them. status.json gets "partial" ({provider, paid, backup, missing, answered}); a paid provider's
  // partial answer is a FAIL (docs/data_providers.md: a fallback from a paid provider is a FAIL with an alert) and is
  // alerted as provider_partial:<service> (error); a free one's is a WARN (warn). Nothing is written when missing is empty.
  // 12/24 (Finviz Elite left SPRS and XPON out of 2 FAM stocks' worth, yfinance answered neither: paid_feeds_check
  // FAIL): a paid partial of a few symbols is a WARN naming them; it is a FAIL when more than kPartialWarnMax(asked)
  // are left out in one cycle (an outage), or a symbol no provider answered is unanswered kPartialFailRuns cycles in a
  // row (the FAM job is daily: a full day). status.json "partial" carries "fail"; the streaks are in
  // services/<service>/partial_streak.json (cleared by a cycle with nothing missing: call it with missing empty).
  // asked: how many symbols the provider was asked (0: unknown, the share rule uses 2)
  void note_partial(Ts now, const std::string &provider, const std::string &backup, const std::vector<std::string> &missing,
                    const std::vector<std::string> &answered, size_t asked = 0);
  const ChainState &state() const { return st_; }

private:
  void load();
  void save(Ts now, CycleReport &rep);
  void run_all(Ts now, const std::function<Attempt(const ProviderSpec &)> &fetch, const std::string &before,
               const std::vector<const ProviderSpec *> &on, CycleReport &rep);
  ChainConfig cfg_;
  std::string prod_data_;
  ChainState st_;
};

// The source tag on JSON records ("source": provider)
void tag_records(std::vector<J> &records, const std::string &provider);

// Every service's status, for the readiness check and the cockpit
constexpr int kPartialFailRuns = 2;
inline size_t kPartialWarnMax(size_t asked) { return asked / 50 > 2 ? asked / 50 : 2; }

struct ServiceRow {
  std::string service, provider, primary, updated, last_error;
  Level level = Level::None;
  bool ok = false, on_fallback = false, paid_fallback = false;
  std::vector<std::string> failed;   // poll "all": the providers failing (status "failed")
  bool paid_disabled = false;            // every paid provider disabled (FAIL)
  std::vector<std::string> disabled;     // the providers disabled in etc/feeds.json
  std::string leftover;                  // feed_test_leftover(): written while osa_prod owned the feeds, not current (HELD)
  std::string partial;                   // A241: "<provider> left N symbol(s) out ..." ("" = none)
};
std::vector<ServiceRow> read_service_rows(const std::string &prod_data);
std::string row_text(const ServiceRow &r);   // one line for people

}  // namespace osa::data

#endif
