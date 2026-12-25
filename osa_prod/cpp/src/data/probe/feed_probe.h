// SPDX-License-Identifier: GPL-3.0-or-later
// feed_probe.h: the daily live feed probe, `osa_services providers check --probe` (docs/data_providers.md "The feed
// probe", docs/readiness.md check 16). Owner rule (12/15): "the daily readiness check [should] test all the feeds as it
// should do every day before the premarket starts". `providers check` alone only reads each service's status.json
// (passive); the probe makes ONE small read-only live call per feed and says whether the feed answers now.
//
// The plan (plan_probes): one probe per feed, each feed once even when it is in several chains:
//   - every provider of every chain in etc/providers.json, and the supplements (paid and free);
//   - every news source registered in the news service (news::source_names(); a source added there later (a new paid
//     news API on its own branch) is probed with no change here: its own requests() names its one request);
//   - the e-mail source: the IMAP login and one read-only SEARCH (EXAMINE, never SELECT; nothing marked or moved);
//   - the broker's Level 2 depth read: `osa broker depth-shadow` when its switch is at view or above, else SKIP with
//     the reason.
// A feed disabled in etc/feeds.json (feeds_registry.h probe_skip) is SKIP "disabled: <reason>", never asked; a
// chain's service line starts at its first enabled provider (all disabled: DISABLED; every paid one disabled: FAIL).
// A feed with no probe on this build is a WARN row ("no probe"), never silently left out.
//
// Every live call goes through the provider HTTP layer the services use (a news::Fetcher: CurlFetcher with LiveKeys,
// keys by record name only, values never printed; Yahoo through YahooGate), wrapped by the shared rate limiter (A88:
// data::live_rate_gate in osa_services's probe command), so the probe is spaced with every other caller of a provider.
//
// Levels: a row is PASS (answered, the body is the feed's answer), WARN (a free backup or supplement failed, a slow
// answer, or no probe), FAIL (a paid feed failed, or a chain's only provider failed), SKIP (not run, with the reason).
// Each chain also gets a service line: a paid primary that failed is a FAIL even when a backup answered ("answered
// only through its backup"). Exit 1 on any FAIL.
//
// Guard (owner rule, one poller per provider): the probe calls a provider only when osa_prod owns the feeds
// ($OSA_PROD_DATA/etc/feeds_owner.json) and the job feed_probe is enabled; otherwise every row is SKIP and the file
// says held. Files: $OSA_PROD_DATA/var/ready/feed_probe_<day>.json (schema feed_probe/1, the day's newest run); a FAIL
// raises the alert feed_probe:<day> (error) on the one alert path.
#ifndef OSA_FEED_PROBE_H
#define OSA_FEED_PROBE_H

#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "json_io.h"
#include "news_email_source.h"
#include "news_source.h"
#include "provider_chain.h"
#include "types.h"

namespace osa::probe {

using OJ = news::OJ;

enum class Status { Pass, Warn, Fail, Skip };
const char *status_name(Status s);   // PASS WARN FAIL SKIP

// What a probe does
enum class Kind {
  Bars,          // the bars API: 1 daily bar of one symbol (sip / iex feed)
  Table,         // the paid table export: the smallest export (the overview row of one symbol)
  YahooChart,    // the free backup's chart: one symbol, daily
  YahooScreen,   // a predefined screen, 1 row
  YahooOptions,  // one symbol's nearest option chain
  NasdaqScreen,  // the free screener: 1 row
  SecTickers,    // SEC EDGAR's ticker table
  Splits,        // the split calendar
  OptionsFiles,  // the options project's shared files (no network: it is the one options poller)
  OptionContracts, // A231: Alpaca's option contract list, 1 contract of one symbol (read only)
  News,          // a registered news source: its first request for one symbol
  Email,         // the IMAP login and one read-only SEARCH
  Calendar,      // a calendar source's one request
  Depth,         // the broker's Level 2 depth read (hook)
  None           // no probe on this build
};

struct ProbeRow {
  std::string feed;                  // the provider / source name (the row id)
  std::string title;
  std::vector<std::string> covers;   // "<service>:<provider>" chain entries (and supplements) this probe stands for
  std::string role;                  // paid primary | paid backup | free primary | free backup | supplement | source
  bool paid = false;
  bool sole = false;                 // the only provider of a chain: its failure has no backup
  Kind kind = Kind::None;
  Status status = Status::Skip;
  long latency_ms = -1;
  int http = 0;
  int requests = 0;                  // live calls made (Yahoo's session calls not counted)
  bool answered = false;             // the feed gave its real answer (a slow answer is still an answer)
  std::string reason;
  J to_json() const;
};

// The one probe per feed. cfg: etc/providers.json (checked); news_sources: the registered news sources (default
// news::source_names()); email: the e-mail source is probed (its job exists); depth: the Level 2 row is listed.
std::vector<ProbeRow> plan_probes(const data::ProvidersConfig &cfg, const std::vector<std::string> &news_sources, bool email = true,
                                  bool depth = true);

// The Level 2 hook (set in osa_services's probe command, feed_probe_cli.cpp: `osa broker depth-shadow` in its own
// process, its gate first; unset = SKIP "not on this build")
struct DepthHook {
  std::function<std::string()> switch_level;                    // off [(why)] | view | paper | live
  std::function<data::Attempt(const std::string &symbol)> read; // one read-only depth-shadow read (buckets only, no book kept)
};
// "view" or above (view, paper, live) lets the depth read run
bool depth_switch_on(const std::string &level);
// The depth read's command (A500): `osa broker depth-shadow --symbols S`. When this process has no
// broker key in its environment (key_in_env false: the feed probe job is not started with the group loaded) and
// keys_script is a file, the read runs as the depth shadow job does: bash sources the key script for the broker's
// group (its output to
// /dev/null) and execs osa, so the key reaches only the osa child, never this data program. The values are never
// on the command line: argv holds the script path, the osa path and the symbol only.
std::vector<std::string> depth_read_argv(const std::string &osa, const std::string &symbol, const std::string &keys_script,
                                         bool key_in_env);
// The key script, rename-safe (no repo path is built in): $OSA_KEYS_SCRIPT, else the script the depth shadow job
// sources in the first of jobs_files whose depth shadow job sources one (the data root's etc/jobs.json, then the
// repo's), $HOME expanded. "" when none names one or the file named is not there (the read then runs osa directly
// and fails for a missing key, visibly).
std::string depth_keys_script(const std::vector<std::string> &jobs_files = {});
// The file the job that runs `osa broker depth-shadow` sources in jobs_json ("" when none / no such job)
std::string depth_job_keys_script(const std::string &jobs_json);

struct ProbeOptions {
  std::string prod_data, ooa_data;
  Ts now = 0;
  std::string symbol = "SPY";        // the one symbol of a per-symbol probe
  long slow_ms = 15000;              // a PASS slower than this is a WARN
  int ooa_from = 9 * 60 + 30, ooa_to = 16 * 60 + 15, ooa_max_age_min = 30;   // the options files' hours (ET)
  std::string held;                  // non-empty: the guard refused (every row SKIP with this reason)
  std::string run_label;             // "HHMM" of the run (default from now)
};

struct ProbeEnv {
  news::Fetcher *fetch = nullptr;    // the provider HTTP layer (live: CurlFetcher over LiveKeys, Yahoo through YahooGate)
  std::function<std::unique_ptr<news::MailBox>(std::string &why)> open_mail;   // live: news::open_imap
  OJ email_settings;                 // $OSA_PROD_DATA/news/email/api_settings.json merged with the defaults
  DepthHook depth;                   // unset (no read): SKIP
  std::function<long()> clock_ms;    // latency clock (default: steady clock)
  std::function<void(double)> sleep; // Yahoo's pacing wait (YahooGate; unset: no wait, tests)
};

// Run the plan; the result (schema feed_probe/1): rows, services, counts, verdict. Writes nothing.
J run_probes(const data::ProvidersConfig &cfg, std::vector<ProbeRow> plan, const ProbeOptions &o, ProbeEnv &env);
std::string render_probe_text(const J &run);
std::string probe_path(const std::string &prod_data, const std::string &day);   // var/ready/feed_probe_<day>.json
// The file, and on a FAIL the alert feed_probe:<day> (error) on the one alert path
bool write_probe(const std::string &prod_data, const J &run, std::string *why = nullptr);

// `osa_services providers check --probe [--symbol S]`: the guard, the live fetcher, the plan, the file, the alert
int probe_main(int argc, char **argv, const std::string &prod_data, const char *repo_dir);

// the calendar source's probe request (feed_probe_cal.cpp, from the calendar sources' own table)
bool calendar_probe_request(const std::string &name, const std::string &day, news::Request &out);

}  // namespace osa::probe

#endif
