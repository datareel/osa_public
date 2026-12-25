// SPDX-License-Identifier: GPL-3.0-or-later
// ready.h: `osa ready`, the daily readiness check (docs/readiness.md; CHANGELOG A27, D23). Run by the manager's job
// premarket_ready at 03:30 and 09:00 ET on trading days (shipped disabled), or by hand. Each check gives one or more
// rows PASS / WARN / FAIL / SKIP with a one-line reason; it tests what the processes do, not only that files exist:
//    1 cores         every core.json through the manager's own loader (CoreHost, no file written)
//    2 regime        today's market regime (the one regime function; read, not kept)
//    3 inputs        the old OSA's bars cache, each day core's plan rows for today's Session_Day, the old OSA's news store,
//                    the OOA options feed, every data service status file ($OSA_PROD_DATA/services/<s>/status.json,
//                    schema service_status/1) and osa_prod's news/status.json
//    4 ai_login  the AI command-line tool's login as the manager runs it for AI cores (`<tool> auth status`: no model call)
//    5 scorecard     yesterday's daily report written; no core had every entry refused
//    6 memory        the trade_memory store (OODB check, or the JSONL readable)
//    7 disk          free space on the data root
//    8 manager       the manager's lock held, its status fresh, etc/jobs.json valid
//    9 replication   only when etc/replication.json is enabled (else SKIP "replication off"); never an ssh
//   10 live          paper / live cores: keys in the manager's environment (names only), live_limits, the switch;
//                    the broker probe is SKIP "broker probes off" until the owner's go
//   11 keys          every key osa_prod uses or will use, paid first then free (etc/ready.json "providers"), the four broker
//                    adapters' keys (brokerapi key_check; one row per broker and mode from the "broker" group of
//                    providers: SKIP unless a paper / live core names it, FAIL on a required key missing), the
//                    the AI tool login, the site upload and backup node ssh keys (existence and permissions only): set /
//                    missing, never a value; each process's own logs scanned for auth errors and fallbacks; one live
//                    probe per provider, OFF (see feeds owner)
//   12 feeds_owner   $OSA_PROD_DATA/etc/feeds_owner.json (feeds_owner/1; missing = the old OSA): PASS when the old OSA owns
//                    the feeds and no osa_prod fetcher job is enabled; FAIL when one is (that would duplicate the feeds).
//                    While the old OSA owns them the data-provider probes cannot run, whatever etc/ready.json says.
//   13 site         the /stocks files of the site export ($OSA_PROD_DATA/website/staging/ocacore/, the list from
//                    src/export site_export_files): missing, not valid or older than site_max_age_min (45) in the
//                    export's hours = FAIL once the site_export job is enabled (before the switch: WARN, and
//                    the old OSA's own osa_cores.json is read for comparison, read only). Scope "site" (A150): a FAIL
//                    is shown and alerted, it never holds the PROD core
//   14 site_pages    the LIVE /stocks pages (etc/ready.json site_pages: the site's base URL + paths): one plain GET per
//                    page with the system curl (fixed argv, no shell; no JavaScript, so no analytics hit), browser-like
//                    User-Agent / Accept / Accept-Language; FAIL when there is no answer or it is not 200, WARN on a
//                    stale update stamp or the page's own warning (trading days only). Only in the 09:00 run
//                    (--site-at 09:00, the job's command) or with --site. Scope "site": its FAIL does not hold the PROD
//                    core (the website is an output, not a trading input). Code: ready_site.cpp
//   15 audit_anchor  the daily anchoring of the audit seals (etc/audit_anchor.json): off = SKIP; on: WARN when the
//                    ots client is not installed, the git signing key or repo is missing, the job is off or a day's
//                    anchor failed (never a FAIL: anchoring never stops trading). No process is started.
//   16 feed_probe    today's live feed probe (osa_services providers check --probe, job feed_probe 03:40 and 08:55:
//                    var/ready/feed_probe_<day>.json): PASS when it exists, ran after 03:30 ET (feed_probe_after) and
//                    has 0 FAIL (WARN rows: WARN); missing, held, too early or with a FAIL is a FAIL from 03:40
//                    (feed_probe_due) on, a WARN before (the 03:30 run). SKIP while the old OSA owns the feeds or on a
//                    non-trading day. The check reads the file only; the probe itself makes the live calls.
//   17 feeds         the feeds registry (etc/feeds.json, docs/data_providers.md "The feeds registry"): lists the
//                    disabled providers with their reasons; WARN when the data root's copy is refused; FAIL
//                    (feeds_paid:<chain>) when a chain's every paid provider is disabled while a free one runs, or every
//                    broker account is disabled while a paper / live core needs one.
// A row has a scope: "system", "prod" (the production core) or "dev:<core>". A284: no row blocks any core; a FAIL
// shows on the run and raises one alert (ready_fail:<day>). Nothing here makes a market-data or broker call, reads a key value or a key file's contents;
// the one network call is check 14's GET of the owner's own website pages.
#ifndef OSA_READY_H
#define OSA_READY_H

#include <functional>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

#include "json_io.h"
#include "types.h"

namespace osa {

struct ProviderKey {
  std::string name;              // the key's NAME (never a value)
  std::string from = "key_store";   // key_store: the key store record the service reads (set when etc/key_map.json maps
                                    // the record to this variable, A153); env: the environment of `process`
  std::string record;            // key_store: "news/<source>"
  std::string process = "manager";   // env: manager (the manager's own environment, which its jobs inherit) | self
};

struct Provider {
  std::string name, title;
  std::string group = "news";    // news | data | alerts | ai | broker
  std::string broker, mode;      // group broker: the account (brokerapi name) and paper | live; its keys must be
                                 // exactly brokerapi::keys_for(broker, mode) (names; required ones from there)
  bool paid = false;
  std::vector<ProviderKey> keys;
  std::string job;               // the osa_prod job that uses it ("" = no osa_prod process uses it yet)
  std::vector<std::string> logs; // that process's logs, relative to $OSA_PROD_DATA ("{day}" = today)
  std::string status_file;       // a per-source status file (relative; its last_error is scanned too)
  std::string log_tag;           // a shared log (the news chain's): only lines holding this text count for it
  std::vector<std::string> backup;   // providers that back it up ([] = nothing: a free failure is a FAIL)
  bool quota_tight = false;      // probed only before 05:00 (the 03:30 run) or with --quota-probes
  std::vector<std::string> probe;    // the one cheap live probe (argv; exit 0 = a fresh real answer); [] = none
  std::string note;
  std::string feed;              // its entry in etc/feeds.json ("news/<name>", "market/<name>"); group broker: broker/<broker>
                                 // when empty. Disabled there: the row is DISABLED, its keys are not checked, no probe
  std::string feed_id() const { return !feed.empty() ? feed : group == "broker" && !broker.empty() ? "broker/" + broker : ""; }
};

struct SshKey {
  std::string name, path;        // path: "$HOME/..." allowed; "" = not configured
  std::string used_by;           // site_upload | backup_node
};

struct ServiceHours {
  int interval_sec = 300;        // the service's interval; stale after 3 x
  int from = 4 * 60, to = 20 * 60;   // its hours (ET minutes, trading days); staleness is judged only inside them
  // A229: a nightly service (its job runs once on trading days at nightly_at, ET minutes; -1 = none) is judged by
  // that run, not by interval / hours: stale when its status was not written since the last trading day's run that
  // is due (nightly_at + grace_min before now), at any hour and over weekends and holidays
  int nightly_at = -1;
  int grace_min = 60;
  // A230: alert only: a FAIL of this service (its status row, its chain and feeds in the feed probe) is shown as a
  // WARN and never blocks the PROD core; the chain itself still alerts (provider_down:<service>)
  bool alert_only = false;
};

// Check 14: the live /stocks pages
struct SitePage {
  std::string path;              // "/stocks/sip/status.php": absolute, no query, no ..
  int max_age_min = 0;           // > 0: the page's first update stamp (<p class="osa-update-time">) older than this, counted
                                 // in trading-day time only (US Eastern), is a WARN; 0 = no stamp check
  bool site_msgs = false;        // the page's own warning / error box (osa-msg-warning|error) is a WARN
};

struct SitePagesConfig {
  std::string base_url;          // "https://<site>" (no path); "" = check 14 is a SKIP
  int timeout_sec = 20;          // curl --max-time (the process is killed 3 s later if it still runs)
  std::string user_agent = "Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 Firefox/128.0";
  std::string accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8";
  std::string accept_language = "en-US,en;q=0.9";
  std::vector<SitePage> pages;   // each path once (a duplicate is refused): one GET per page per run
};

struct ReadyConfig {
  bool live_probes = false;      // data-provider probes (also never while the old OSA owns the feeds)
  bool broker_probes = false;    // broker reachability (owner's go; no network call from ready)
  std::string first_broker;      // the owner's first broker for paper, then live: its paper key names are checked before any core uses it
  double disk_fail_gb = 10, disk_warn_gb = 25;
  int bars_max_age_min = 20, news_max_age_min = 60, ooa_max_age_min = 30;
  int ooa_from = 9 * 60 + 30, ooa_to = 16 * 60 + 15;
  int ai_timeout_sec = 60;
  int site_max_age_min = 45, site_from = 4 * 60, site_to = 20 * 60 + 15;   // the site export's hours (ET, trading days)
  int feed_probe_after = 3 * 60 + 30;   // check 16: a probe run before this ET minute is not today's
  int feed_probe_due = 3 * 60 + 40;     // check 16: from this ET minute a missing or failed probe is a FAIL (before: WARN)
  std::vector<std::string> fetcher_job_prefixes{"news_source_"};
  std::string auth_patterns = "\\b(401|403)\\b|unauthori[sz]ed|forbidden|invalid (api )?key|not logged in|auth(entication)? (failed|error)|missing (api )?key|no (auth )?token";
  std::string fallback_patterns = "fall(ing)? ?back|fallback";
  std::map<std::string, ServiceHours> services;
  std::vector<Provider> providers;
  std::vector<SshKey> ssh_keys;
  SitePagesConfig site_pages;
};

// The config file: $OSA_PROD_DATA/etc/ready.json, else the repo's etc/ready.json. Unknown keys and wrong kinds are
// refused (errs; the defaults stay).
bool load_ready_config(const J &j, ReadyConfig &out, std::vector<std::string> &errs);
std::string ready_config_path(const std::string &prod_data, const std::string &repo);

// A202: a row names its scope when it is made; there is no default. An unnamed scope defaulted to "system" and let a
// dev AI core's key:ai FAIL hold the PROD core on 12/21 (A159 fixed that row; this makes the slip a compile error).
bool valid_ready_scope(const std::string &scope);   // system | prod | site | dev:<core>
struct ReadyRow {
  explicit ReadyRow(std::string sc) : scope(std::move(sc)) {}
  int check = 0;
  std::string id, name, status, reason;   // status PASS | WARN | FAIL | SKIP | DISABLED (a feed not used: etc/feeds.json)
  std::string scope;                      // system | prod | dev:<core> | site (checks 13, 14: never block)
  // A497: the facts a row's level came from, for the readiness rules script (automate/osa_ready_policy.py);
  // null: none (not written). A provider row (check 11 key:<provider>): provider, group, paid, used, bad, disabled,
  // backed (A284's backup lists, the C++ level's reason) and reason_base (the reason before the level's suffix)
  J facts;
  // A284 (owner 12/23: "From this point on the rediness rules do not block anything"): no row blocks; a FAIL is a
  // line of the run and an alert (write_ready), and every core keeps trading
  bool blocks() const { return false; }
  J to_json() const;
};

// ---- pure parts (tested on their own) ----
// The feeds owner: "old_osa" (default, also for a missing file) or "osa"; why: a bad file
std::string read_feeds_owner(const std::string &prod_data, std::string *why = nullptr);
// A data service's status file (service_status/1) at now: FAIL paid fallback / stale / not ok, WARN a free primary
// on its fallback; paid: the provider names etc/ready.json marks paid (a paid primary on a fallback is a FAIL too)
// The site export's files in `staging` (check 13): one row per file. enforce: osa_prod publishes /stocks (its site_export
// job is on): a problem is a FAIL, else a WARN. Age is judged only in the export's hours on a trading day.
std::vector<ReadyRow> site_rows(const std::string &staging, const std::vector<std::string> &files, Ts now, bool enforce,
                                const ReadyConfig &cfg);
// leftover: osa::data::feed_test_leftover() for this status (written while osa_prod owned the feeds, read while it does
// not): a WARN "from the feed test at <time>, not current", never a FAIL (A95)
ReadyRow service_status_row(const std::string &service, const J &st, Ts now, const ReadyConfig &cfg,
                            const std::set<std::string> &paid, const std::string &leftover = "");
// Lines of `files` that match `re`: a file whose name has the day in it counts every line, any other only the lines
// that carry the day ("YYYY-MM-DD"); example: the first matching line (cut to 120 characters). tag: only lines for
// one source; a tag "source":"<name>" on a JSON line (the news chain's one line a cycle for every source) matches
// `re` against that source's own part only (source_part_of_line, A228), so another source's 401 is not counted
int scan_lines(const std::vector<std::string> &files, const std::string &day, const std::string &re, std::string *example = nullptr,
               const std::string &tag = "");
// the part of a JSON log line written by the source a "source":"<name>" tag names: the text values of its objects
// ("source" = name) and the "<name>: ..." strings of its arrays ("" when the source is not on the line); false when the tag is not of
// that form or the line is not a JSON object (the whole line is then taken)
bool source_part_of_line(const std::string &line, const std::string &tag, std::string &part);
// The variable names set (non-empty) in an environment block ("A=1\0B=\0" -> {A}); values are dropped at once
std::set<std::string> env_names_from_block(const std::string &block);

// Check 14. One GET of `url` with the system curl (`curl_bin`, run with execvp and a fixed argv: no shell, no .curlrc,
// no redirect followed, http / https only); the body is kept up to 4 MB.
struct SiteGet {
  bool ran = false;              // curl started (false: not found / fork failed; why says so)
  bool timed_out = false;        // killed after timeout_sec + 3 (curl's own --max-time is exit 28)
  int exit = -1;                 // curl's exit status
  int http = 0;                  // the HTTP status (curl --write-out %{http_code}); 0 = no answer
  std::string body, why;
};
SiteGet site_get(const std::string &curl_bin, const std::string &url, const SitePagesConfig &c);
// The row for one page's answer at `now`: FAIL no answer / not 200; WARN (trading days only) a stale or missing update
// stamp (max_age_min) or the page's own warning box (site_msgs); else PASS. Scope "site".
ReadyRow site_page_row(const SitePage &p, const std::string &url, const SiteGet &g, Ts now, const SitePagesConfig &c);
// The page's first update stamp ("Monday, December 14, 2026 9:01:02 AM EST", US Eastern): 1 read into out, 0 none on
// the page, -1 there but not a time ("Unknown")
int site_page_stamp(const std::string &body, Ts &out, std::string *text = nullptr);
// Seconds from `from` to `to` that fall on trading days (US Eastern); 0 when to <= from
long long trading_seconds(Ts from, Ts to);
// etc/ready.json "site_pages" (unknown keys, a bad base URL or path, a duplicate path, header text with a control
// character: errs)
bool load_site_pages(const J &j, SitePagesConfig &out, std::vector<std::string> &errs);

// Check 16: today's feed probe file in prod_data at now; owner: the feeds owner; job_on: the job feed_probe is enabled
ReadyRow feed_probe_row(const std::string &prod_data, Ts now, const std::string &owner, bool job_on, const ReadyConfig &cfg);

struct AiLogin {
  bool ran = false, ok = false;
  std::string reason;
};
// `<bin> auth status --json` with no API key variable (the manager hands none to the tool), a time limit, the
// answer's loggedIn / authMethod only (never an account name or address)
AiLogin ai_login(const std::string &bin, int timeout_sec);

struct ReadyOptions {
  std::string prod_data, osa_data, ooa_data, repo;
  Ts now = 0;
  bool quota_probes = false;
  std::set<std::string> only;                 // check ids (empty: all)
  std::string ai_cli;   // the AI command-line tool (OSA_AI_CLI); "" = none configured
  std::string proc_root = "/proc";
  // check 14 (the live site pages): fetched only with site_live (--site) or when the run starts within 30 minutes
  // after site_at (ET minute; --site-at HH:MM, the job's 09:00 run); else a SKIP row
  bool site_live = false;
  int site_at = -1;
  std::string curl_bin = "curl";
  // tests: the AI login answer instead of running the tool
  std::function<AiLogin()> ai_login_probe;
};

// Check 14 in a run: a SKIP row unless o.site_live or the run is the site_at run, else one GET and one row per page
std::vector<ReadyRow> site_page_rows(const SitePagesConfig &c, const ReadyOptions &o);

// Every check; the result (schema ready/1). Writes nothing (check 14 reads the live site, nothing else).
J run_ready(const ReadyOptions &o);
std::string render_ready_text(const J &run);
// The run's files: var/ready/<day>_<HHMM>.json and var/ready/latest.json; a blocking FAIL raises the alert
// ready_fail:<day> (error) on the one alert path. false with why.
bool write_ready(const std::string &prod_data, const J &run, std::string *why = nullptr);

}  // namespace osa

#endif
