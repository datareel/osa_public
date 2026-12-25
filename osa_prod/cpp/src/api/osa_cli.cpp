// SPDX-License-Identifier: GPL-3.0-or-later
// osa: the C++ engine's command line (osa_public cpp/). Every command runs once and exits (no loop, no feed, no order outside the
// virtual account). The full, current list is the kCommands table below (`osa help`); the notes here describe
// the main ones:
//   osa check CORE_JSON                                  validate a core file (exit 0 good, 1 refused)
//   osa check --contracts [ROOT]                         the files OTT / OOA read from OSA: missing or too old
//                                                         (default ROOT: etc/output_root.json once handed over, else
//                                                         $OSA_DATA; read only; exit 1 on any)
//   osa cores ROOT                                       one read of ROOT/cores: every core and its state (writes nothing)
//   osa replay --core CORE_JSON --fixture DIR --day YYYY-MM-DD [--out DIR] [--prompts DIR] [--recorded]
//                                                         one recorded day on the virtual broker; prints the summary
//   osa replay day --data ROOT --now T [--osa-data DIR] [--ooa-data DIR]
//                                                         A499: a copied day replayed by the restart path, no AI calls
//   osa manager run | ensure | stop | status | help      the osa_prod manager (src/manager/sip_manager.h): `run` loops in
//                                                         the foreground, `ensure` starts it in the background when
//                                                         it is not running (the crontab's only line), `stop` ends it.
//                                                         --group all|rules|ai (A210; default all, every core): the
//                                                         rules and the AI cores in two processes (docs/manager_jobs.md
//                                                         "Two managers"); stop / status with no --group: both.
//                                                         $OSA_PROD_DATA (data), $OSA_DATA (the old OSA's files,
//                                                         read-only) and $OSA_REPO (default: this build's repo).
//   osa export site [--now T] [--print]                  the ocacore.com /stocks file: $OSA_PROD_DATA/website/staging/
//                                                         ocacore/osa_cores.json (src/export/site_export.h); --print
//                                                         prints it and writes nothing. T: ET "YYYY-MM-DDTHH:MM[:SS]"
//                                                         or "...Z" (UTC). Uploading is automate/osa_upload.sh.
//   osa status [--core NAME] [--brief]                   every core on one page (src/admin/core_admin.h; read only)
//   osa core create | preset | preset-save, osa journal export   docs/core_admin.md
//   osa core promote NAME                                the PROD checks of $OSA_PROD_DATA/cores/NAME (core.json, the
//                                                         owner's etc/live_limits.json, the core within them, the
//                                                         model's tests) and, all passed, the dated promotion record.
//                                                         It never turns live on (etc/live_switch.json is the owner's).
//   osa core gate NAME                                   what the core would run on now (virtual broker or its
//                                                         broker account at paper / live) and why (writes nothing)
//   osa core promote NAME [--override REASON]           also checks the core's declared regime against the day's
//                                                         market regime (--override: promote anyway, the reason is
//                                                         recorded) and the go-live gate record (var/gate.json)
//   osa broker halt [REASON] | resume --confirm RESUME | status
//                                                         the kill switch $OSA_PROD_DATA/brokers/HALT (docs/live_path.md);
//                                                         status also shows the broker network switch (on / off, why)
//   osa broker depth-shadow [--symbols A,B] [--dry-run]  the Level 2 shadow read (api_depth.h, A90): recorded as
//                                                         buckets only, never a decision input; off unless every switch is on
//   osa broker watchlist [--core NAME] [--force] [--dry-run]  a SIP core's picks to its broker watch list
//                                                         (api_watchlist.h, A211): watch list calls only, never an order
//   osa broker check [--api A] [--mode paper|live]       the key NAMES each broker account needs and whether this
//                                                         environment has them (never a value); groups: the key store
//                                                         group of each
//   osa memory seed|export|migrate|use|check|repair|backup|status   trade_memory's store (memory_cmd below; docs/memory_store.md)
//   osa memory repl status|apply|send|check|promote           the memory databases' replication (memory_repl below; A26)
//   osa report daily [--day D] [--json] [--out DIR | --apply]
//                                                         the daily report (docs/reports.md), read only: printed;
//                                                         --out DIR writes the report, the gate files and the PROD
//                                                         alerts into DIR only (a dry run of the day end); --apply
//                                                         does what the manager does at the day end (reports/, each
//                                                         core's var/gate.json, PROD alerts to var/alerts.jsonl)
//   osa core clear-pause NAME                            clear the production core's held auto pause (audited)
//   osa ready release --why R [--waive ID]               release today's PROD readiness hold (a newer run passed; A156)
//   osa ready write                                      a ready/1 run on stdin written as osa ready writes its own: the
//                                                         readiness rules script's levels (automate/osa_ready_policy.py, A497)
//   osa report gate CORE                                 the core's gate status (var/gate.json) and what promote
//                                                         would say about it (gate and regime; read only)
//   osa ready [--now T] [--print] [--json] [--sip] [--only IDS] [--quota-probes] [--site | --site-at HH:MM]
//                                                         the daily readiness check (src/ready/ready.h,
//                                                         docs/readiness.md): one PASS / WARN / FAIL / SKIP row per
//                                                         check; writes var/ready/<day>_<HHMM>.json + latest.json and
//                                                         alerts on a FAIL that blocks; --print writes nothing.
//                                                         Exit 0 no FAIL, 1 a FAIL, 64 bad options.
//   osa audit verify [--day D | --all] | seal | emit TYPE [JSON] | anchor [--day D] | anchor-verify --day D [--ots]
//                                                         the audit trail $OSA_PROD_DATA/audit (docs/audit.md): verify
//                                                         the hash chain (OK, or the first broken line), seal the days
//                                                         before today, emit a hook event from a script
#include "core_admin.h"
#include "repo_dir.h"
#include <fcntl.h>
#include <signal.h>
#include <sys/file.h>
#include <unistd.h>

#include <cstdio>
#include <ctime>
#include <algorithm>
#include <filesystem>
#include <iterator>
#include <set>
#include <iostream>
#include <map>
#include <regex>
#include <string>

#include <chrono>

#include <sys/stat.h>

#include "alerts.h"
#include "api_depth.h"
#include "api_watchlist.h"
#include "api_https.h"
#include "api_registry.h"
#include "cli_table.h"
#include "audit.h"
#include "ready_guard.h"
#include "audit_chain.h"
#include "audit_anchor.h"
#include "broker_switches.h"
#include "ai_memory.h"
#include "ai_memory_edit.h"
#include "core_host.h"
#include "live_limits.h"
#include "daily_report.h"
#include "feeds_registry.h"
#include "health.h"
#include "watchdog.h"
#include "node_check.h"
#include "job_check.h"
#include "output_root.h"
#include "site_export.h"
#include "trade_report.h"
#include "alert_push.h"
#include "trader_report.h"
#include "output_root.h"
#include "provider_chain.h"
#include "regime.h"
#include "level2_book.h"
#include "runner.h"
#include "sip_manager.h"
#include "hold_manager.h"
#include "memory_repl.h"
#include "ready.h"

using namespace osa;

static bool cmd_is_report_daily(int argc, char **argv) {
  return argc >= 3 && std::string(argv[1]) == "report" && std::string(argv[2]) == "daily";
}

// every command osa runs: `osa help` and the usage text print this table, and main() refuses a command whose first
// two words are not in it (cli_table.h; CTest cli_help checks every dispatched word is here)
static const cli::Command kCommands[] = {
    {"check", "CORE_JSON | --contracts [ROOT]", "validate a core file (exit 0 good, 1 refused); --contracts: the files OTT / OOA read from OSA, missing or too old"},
    {"cores", "ROOT", "every core under ROOT/cores and its state (writes nothing)"},
    {"level2 label", "--day YYYY-MM-DD", "Level 2: each book read of the day with the price then and 30 / 60 min later (docs/level2.md)"},
    {"replay", "--core CORE_JSON --fixture DIR --day YYYY-MM-DD [--out DIR] [--prompts DIR] [--recorded]",
     "one recorded day on the virtual broker; prints the summary"},
    {"replay day", "--data ROOT --now YYYY-MM-DDTHH:MM [--osa-data DIR] [--ooa-data DIR]",
     "A499: a copied day replayed by the manager's restart path in a scratch root, no AI calls (automate/osa_day_diff.py)"},
    {"manager run", "[--group all|rules|ai]", "the osa_prod manager in the foreground (docs/manager_jobs.md; default all: every core)"},
    {"manager ensure", "[--group all|rules|ai]", "start the manager in the background unless it runs"},
    {"manager stop", "[--group all|rules|ai] [--wait SEC]", "stop the running manager (no --group: both groups)"},
    {"manager status", "[--group all|rules|ai]", "running or not, and the last status file (no --group: both groups)"},
    {"manager help", "", "the manager's commands"},
    {"ready", "[--now T] [--print] [--json] [--sip] [--only IDS] [--quota-probes] [--site | --site-at HH:MM]",
     "the readiness check (docs/readiness.md)"},
    {"ready release", "--why REASON [--waive CHECK_ID ...] [--now T]",
     "release today's PROD readiness hold once a newer run passes (logged, audited; A156)"},
    {"ready write", "", "a ready/1 run on stdin written as osa ready writes its own (the readiness rules script, A497)"},
    {"export site", "[--now T] [--print]", "the ocacore.com /stocks file (docs/osa_outputs.md)"},
    {"order", "buy | sell | cancel | flatten | flatten-all | list ...", "manual orders, and one step to sell every position of every core (docs/core_admin.md)"},
    {"status", "[--core NAME] [--brief]", "every core on one page: manager, HALT, readiness, positions, P&L (docs/core_admin.md)"},
    {"core create", "NAME --from CORE [--description TEXT]", "a new core from another one, disabled and virtual (docs/core_admin.md)"},
    {"core preset", "NAME --preset PRESET [--apply]", "a saved set of settings laid over a core; without --apply what would change"},
    {"core preset-save", "PRESET --from CORE [--description TEXT]", "a core's settings saved as a preset"},
    {"journal export", "--day D [--core NAME] [--packets] [--out DIR]", "a day's trades as a Word file, or one packet per trade"},
    {"journal losses", "[--day D] [--write]", "why each losing trade of a day lost: plan, fills, chart, news, likely cause"},
    {"core promote", "NAME [--override REASON]", "the PROD checks and, all passed, the promotion record"},
    {"core gate", "NAME", "what the core would run on now and why (writes nothing)"},
    {"core clear-pause", "NAME", "clear the production core's held auto pause (audited)"},
    {"broker halt", "[REASON]", "the kill switch on (docs/live_path.md)"},
    {"broker resume", "--confirm RESUME", "the kill switch off"},
    {"broker status", "", "the kill switch's state and the broker network switch"},
    {"broker depth-shadow", "[--symbols A,B] [--dry-run]", "the Level 2 shadow read (docs/brokers.md): buckets only, never a decision input"},
    {"broker watchlist", "[--core NAME] [--force] [--dry-run]", "a SIP core's picks to its broker watch list (docs/lists.md): watch list calls only"},
    {"broker check", "[--api A] [--mode paper|live]", "the key NAMES each broker account needs, present or missing"},
    {"broker groups", "[--api A] [--mode paper|live]", "the key store group of each broker account"},
    {"memory seed", "[CORE...]", "trade_memory from the old OSA's ledgers (read only; docs/memory_store.md)"},
    {"memory export", "[--out FILE]", "the store as JSON lines"},
    {"memory migrate", "[--from FILE] [--to DIR]", "JSONL -> OODB (idempotent)"},
    {"memory use", "jsonl|oodb", "the store's backend (memory/store.json)"},
    {"memory check", "[--db DIR]", "the OODB against its data file"},
    {"memory repair", "[--db DIR] [--dry-run] [--stamp S]", "rebuild the OODB from its records"},
    {"memory backup", "--out DIR [--db DIR] | --prune [--dir DIR] [--days N] [--today D] [--purge]",
     "a consistent copy of the OODB, or the dated backups' retention"},
    {"memory status", "", "the backend and the store's counts (JSON)"},
    {"memory ai-migrate", "CORE --to oodb|files [--stamp S]", "move an AI core's memory between files and the OODB (manager stopped)"},
    {"memory repl status|apply|send|check|promote", "[--db NAME] [--config F | --to-dir D | --to-cmd CMD] [--max-lag N] [--apply]",
     "the memory databases' replication (docs/memory_replication.md)"},
    {"report daily", "[--day D] [--json] [--out DIR | --apply]", "the daily report (docs/reports.md)"},
    {"report gate", "CORE", "the core's gate status and what promote would say"},
    {"report memory", "", "what enforce would have saved or cost over the stored days"},
    {"report trader", "[--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]",
     "every SIP trader page file: page, public copy, standalone, CSVs, headline (docs/reports.md)"},
    {"repo-dir", "", "the checkout this program reads cores/, etc/ and automate/ from, and why (env | program | build; A212)"},
    {"report trades", "[--send] [--force] [--why] [--now T]", "the trade and P/L report to the owner (docs/reports.md)"},
    {"alerts push", "[--print] [--now T]", "the FAIL alerts of var/alerts.jsonl to the owner's phone (docs/health.md \"Phone alerts\")"},
    {"jobs check", "[--day D] [--lists] [--print] [--now T]",
     "did the day's jobs run on schedule, are the SIP lists fresh (docs/health.md \"The job check\")"},
    {"regime", "YYYY-MM-DD [--keep]", "the market regime for a day (--keep: regime/<day>.json)"},
    {"daily", "YYYY-MM-DD [SYMBOL...]", "the daily stats before a day (ATR(14), prior high/low/close)"},
    {"ai memory versions|show", "CORE [--notes]", "an AI core's memory versions, or its current context (--notes: the notes text only)"},
    {"ai memory edit", "CORE --notes FILE", "replace the AI core's notes with FILE as a new version, source owner (A286; hot: the manager saves it on its next cycle)"},
    {"ai memory review", "CORE", "review the last day of a TAM or FAM AI core again (A490; the manager runs it on its next cycle)"},
    {"ai memory rollback", "CORE VERSION", "make an older version current (a copy)"},
    {"ai memory seed", "CORE [--from OSA_DATA] [--dry-run] [--again]", "a new version from the old OSA's notes and lessons"},
    {"audit verify", "[--day D | --all]", "the audit trail's hash chain (docs/audit.md)"},
    {"audit seal", "", "seal the days before today"},
    {"audit emit", "TYPE [JSON]", "a hook event from a script"},
    {"audit anchor", "[--day D]", "anchor the sealed days' seal hashes (off by default; docs/audit.md \"Anchoring\")"},
    {"audit anchor-verify", "--day D [--ots]", "a day's seal against every stored anchor"},
    {"feeds list", "[--json]", "every provider of the market, news and broker stacks: in use or disabled, why, since (etc/feeds.json)"},
    {"feeds enable", "PROVIDER", "use the provider again (PROVIDER or STACK/PROVIDER; audited)"},
    {"feeds disable", "PROVIDER --reason TEXT",
     "tell the API stack the feed is no longer used: skipped, not probed, no key loaded (audited; warns when no paid one is left)"},
    {"calendar is-trading-day", "YYYY-MM-DD", "exit 0 a trading day, 1 not"},
    {"help", "", "this list"},
};

static int usage() {
  cli::print(std::cerr, "osa", kCommands, "usage:\n");
  return 64;
}

static volatile sig_atomic_t g_stop = 0;
static void on_term(int) { g_stop = 1; }

static std::string env_or(const char *k, const std::string &d) {
  const char *v = std::getenv(k);
  return v && *v ? std::string(v) : d;
}

// A210: one manager's files. The rules group keeps every name of before (ready, the GUI, the takeover probe and a
// rollback to an older binary see the files they know); the ai group has its own; all (the default) uses the rules
// names and also holds manager_ai.lock, so it never runs beside either group's manager.
struct ManagerFiles {
  std::string lock, pid, status, log;
};
static ManagerFiles manager_files(const std::string &prod_data, bool ai) {
  std::string var = prod_data + "/var", sfx = ai ? "_ai" : "";
  return ManagerFiles{var + "/manager" + sfx + ".lock", var + "/manager" + sfx + ".pid", var + "/manager" + sfx + "_status.json",
                      prod_data + "/logs/osa_manager" + sfx + ".log"};
}
static bool lock_busy(const std::string &lockp) {
  int fd = ::open(lockp.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(fd < 0) return true;
  bool busy = ::flock(fd, LOCK_EX | LOCK_NB) != 0;
  ::close(fd);
  return busy;
}
// the longest AI call the ai group's manager may be in when told to stop: the largest timeout_sec of the AI cores
static int ai_stop_wait_sec(const std::string &prod_data) {
  namespace fs = std::filesystem;
  int worst = 300;
  std::error_code ec;
  bool any = false;
  for(const auto &e : fs::directory_iterator(fs::path(prod_data) / "cores", ec)) {
    CoreConfig c;
    std::vector<std::string> errs;
    if(!e.is_directory() || !load_core_file((e.path() / "core.json").string(), c, errs) || !is_ai_model(c.model)) continue;
    worst = any ? std::max(worst, c.ai.timeout_sec) : c.ai.timeout_sec;
    any = true;
  }
  return worst + 30;
}
// the process groups of a process's children (an AI call runs the AI CLI in its own group)
static std::set<pid_t> child_groups(pid_t parent) {
  namespace fs = std::filesystem;
  std::set<pid_t> out;
  std::error_code ec;
  for(const auto &e : fs::directory_iterator("/proc", ec)) {
    std::string n = e.path().filename().string();
    if(n.empty() || n.find_first_not_of("0123456789") != std::string::npos) continue;
    std::string t;
    if(!read_text(e.path().string() + "/stat", t)) continue;
    size_t r = t.rfind(')');
    if(r == std::string::npos) continue;
    char st = 0;
    long ppid = 0, pgrp = 0;
    if(std::sscanf(t.c_str() + r + 1, " %c %ld %ld", &st, &ppid, &pgrp) == 3 && ppid == parent && pgrp > 1) out.insert(static_cast<pid_t>(pgrp));
  }
  return out;
}

// A418: the phone alerts sent by `manager ensure` itself, for when the manager's own alert_push job can't run
static void push_alerts_from_ensure(const std::string &prod_data) {
  AlertPushOptions o;
  o.prod_data = prod_data;
  o.now = static_cast<Ts>(::time(nullptr));
  NotifyConfig nc = load_notify(prod_data);
  ScriptAlertSender sender(osa::repo_dir() + "/osa_prod/automate/osa_alert_push.sh", prod_data);
  run_alert_push(o, nc, sender, std::cout);
}

static int manager(int argc, char **argv) {
  namespace fs = std::filesystem;
  std::string sub = argc >= 3 ? argv[2] : "help";
  ManagerGroup group = ManagerGroup::All;
  bool group_given = false;
  int wait_sec = -1;
  for(int i = 3; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--group" && i + 1 < argc && parse_manager_group(argv[i + 1], group)) group_given = true, i++;
    else if(k == "--wait" && i + 1 < argc && std::atoi(argv[i + 1]) > 0) wait_sec = std::atoi(argv[++i]);
    else return usage();
  }
  std::string home = env_or("HOME", "");
  ManagerOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", home + "/osa_prod_data");
  o.osa_data = env_or("OSA_DATA", home + "/osa_data");
  o.ooa_data = env_or("OSA_OOA_DATA", home + "/ooa_data");   // OOA's shared options files (the options lean), read only
  o.repo = osa::repo_dir();
  // a minute is traded this long after it ends so its bars are there (OSA_LAG_SEC to change it). A180: 75 s, the
  // live crontab's value, so a start by hand or by the takeover trades as cron's does (the old 360 s default, from
  // the old OSA's 5-minute cache refresh, put such a manager 6 minutes behind)
  o.lag_sec = std::atoi(env_or("OSA_LAG_SEC", "75").c_str());
  bool ai = group == ManagerGroup::Ai;
  ManagerFiles mf = manager_files(o.prod_data, ai), main_f = manager_files(o.prod_data, false), ai_f = manager_files(o.prod_data, true);
  std::string var = o.prod_data + "/var", lockp = mf.lock, pidp = mf.pid, statusp = mf.status, logp = mf.log;
  std::error_code ec;
  fs::create_directories(var, ec);
  fs::create_directories(o.prod_data + "/logs", ec);
  auto locked = [&]() { return lock_busy(lockp); };
  // an ai group manager of its own (not the all manager, which holds manager_ai.lock but writes no manager_ai.pid)
  auto ai_split = [&]() { return fs::exists(ai_f.pid) && lock_busy(ai_f.lock); };
  if(sub == "help") {
    for(const auto &c : kCommands)
      if(std::string(c.words).rfind("manager ", 0) == 0) std::cout << "osa " << c.words << (*c.args ? std::string(" ") + c.args : "") << "    " << c.what << "\n";
    return 0;
  }
  if(sub == "status") {
    // no --group: the rules (or all) manager as before, then the ai group's manager when one runs or ran
    int rc = 0;
    if(!ai) {
      std::string t;
      if(!read_text(statusp, t)) {
        std::cout << "no status yet (" << statusp << ")\n";
        rc = 1;
      } else {
        std::cout << (locked() ? "running\n" : "not running\n") << t;
      }
    }
    if(ai || (!group_given && (fs::exists(ai_f.pid) || fs::exists(ai_f.status)))) {
      std::string t;
      if(!read_text(ai_f.status, t)) {
        std::cout << "ai manager: no status yet (" << ai_f.status << ")\n";
        if(ai) rc = 1;
      } else {
        std::cout << (ai_split() ? "ai manager: running\n" : "ai manager: not running\n") << t;
      }
    }
    return rc;
  }
  if(sub == "stop") {
    // no --group: both groups (the DRCM resource and the takeover's bare `osa manager stop` stop everything)
    struct Target {
      ManagerFiles f;
      bool ai;
      pid_t pid = 0;
      int wait = 10;
    };
    std::vector<Target> ts;
    if(!ai) ts.push_back(Target{main_f, false});
    if(ai || !group_given) ts.push_back(Target{ai_f, true});
    bool any_bad = false;
    for(Target &t : ts) {
      std::string pt;
      if(t.ai && !ai_split()) continue;   // no ai manager of its own (the all manager holds the lock: stopped above)
      if(!read_text(t.f.pid, pt) || !lock_busy(t.f.lock)) continue;
      t.pid = static_cast<pid_t>(std::atol(pt.c_str()));
      t.wait = wait_sec > 0 ? wait_sec : t.ai ? ai_stop_wait_sec(o.prod_data) : 10;
      if(t.pid > 1) ::kill(t.pid, SIGTERM);
    }
    for(Target &t : ts) {
      std::string head = t.ai ? "ai manager: " : "";
      if(t.pid == 0) {
        if(!t.ai || ai) std::cout << head << "not running\n";
        continue;
      }
      for(int i = 0; i < t.wait * 10 && lock_busy(t.f.lock); i++) ::usleep(100000);
      if(t.ai && lock_busy(t.f.lock) && t.pid > 1) {
        // A210: an AI call (the daily review, a hold_ai decision) can hold the loop past the wait: the manager and its
        // children's process groups (the AI CLI) are killed; inputs.jsonl lets the next start rebuild the day
        for(pid_t g : child_groups(t.pid))
          if(g != ::getpgrp()) ::kill(-g, SIGKILL);
        ::kill(t.pid, SIGKILL);
        for(int i = 0; i < 50 && lock_busy(t.f.lock); i++) ::usleep(100000);
        bool still = lock_busy(t.f.lock);
        std::cout << head << (still ? "still running" : "killed (not stopped in " + std::to_string(t.wait) + " s)") << "\n";
        any_bad |= still;
        continue;
      }
      bool still = lock_busy(t.f.lock);
      std::cout << head << (still ? "still running\n" : "stopped\n");
      any_bad |= still;
    }
    return any_bad ? 1 : 0;
  }
  if(sub == "ensure") {
    const std::string watchp = var + (ai ? "/manager_ai_watch.json" : "/manager_watch.json");
    WatchState watch = load_watch(watchp);
    bool push = false;   // send the alerts from here: the manager's own job can't
    if(locked()) {
      if(ai && !fs::exists(pidp)) return 0;   // the all manager holds manager_ai.lock: it runs the AI cores
      // A182: the watchdog outside the loop: a running manager whose status file stops changing has a cycle that
      // never returned (nothing in the loop can alert then); cron's ensure, every minute, raises loop_hung
      HealthSettings hs;
      HealthFile hf(o.prod_data + "/etc/health.json");
      hf.reload(hs);
      Ts tnow = static_cast<Ts>(::time(nullptr));
      struct stat st {};
      long age = ::stat(statusp.c_str(), &st) == 0 ? static_cast<long>(tnow - st.st_mtime) : -1;
      long up = ::stat(pidp.c_str(), &st) == 0 ? static_cast<long>(tnow - st.st_mtime) : -1;
      std::string why = loop_hung_reason(age, up, hs);
      if(why.empty()) {
        if(watch.status_time != 0) {
          hung_over(watch);
          save_watch(watchp, watch);
        }
        struct stat ps {};
        Ts pushed = ::stat((var + "/alert_push/state.json").c_str(), &ps) == 0 ? static_cast<Ts>(ps.st_mtime) : 0;
        if(!ai && push_is_stale(pushed, tnow)) push_alerts_from_ensure(o.prod_data);
        return 0;
      }
      {
        AlertLog alerts(var + "/alerts.jsonl", hs.alert_daily_cap);
        if(ai) alerts.set_source("osa_manager_ai");
        alerts.raise(ai ? "loop_hung_ai" : "loop_hung", "error", (ai ? "ai manager: " : "") + why, tnow);
        std::cout << cal::et_iso(tnow) << " osa manager ensure" << (ai ? " --group ai" : "") << ": " << why << std::endl;
        if(ai) hs.loop_restart_sec = hs.loop_restart_sec > 0 ? std::max(hs.loop_restart_sec, 2 * ai_stop_wait_sec(o.prod_data)) : 0;   // its AI calls are long
        bool restart = hung_restart_due(watch, tnow - (age >= 0 ? age : up), hs, tnow);
        save_watch(watchp, watch);
        if(!restart) {
          push_alerts_from_ensure(o.prod_data);
          return 2;
        }
        // A418: stop it: TERM, 10 s, then KILL with its children (the AI calls, the jobs; not the jobs that survive a
        // restart). The start below rebuilds the day from inputs.jsonl
        std::string pt;
        pid_t hung = read_text(pidp, pt) ? static_cast<pid_t>(std::atol(pt.c_str())) : 0;
        if(hung > 1) {
          ::kill(hung, SIGTERM);
          for(int i = 0; i < 100 && locked(); i++) ::usleep(100000);
          if(locked()) {
            std::set<pid_t> keep = surviving_groups(o.prod_data + "/logs/jobs");
            for(pid_t g : child_groups(hung))
              if(g != ::getpgrp() && !keep.count(g)) ::kill(-g, SIGKILL);
            ::kill(hung, SIGKILL);
            for(int i = 0; i < 50 && locked(); i++) ::usleep(100000);
          }
        }
        bool still = locked();
        std::string text = std::string(ai ? "ai manager: " : "") + (still ? "hung, and it could not be stopped" : "hung, restarted by the watchdog");
        alerts.raise(ai ? "manager_restarted_ai" : "manager_restarted", "error", text, tnow);
        std::cout << cal::et_iso(tnow) << " osa manager ensure" << (ai ? " --group ai" : "") << ": " << text << std::endl;
        if(still) {
          push_alerts_from_ensure(o.prod_data);
          return 2;
        }
        push = true;
      }
    }
    {
      Ts tnow = static_cast<Ts>(::time(nullptr));
      if(crash_loop_on_start(watch, tnow)) {
        HealthSettings hs;
        HealthFile hf(o.prod_data + "/etc/health.json");
        hf.reload(hs);
        AlertLog alerts(var + "/alerts.jsonl", hs.alert_daily_cap);
        if(ai) alerts.set_source("osa_manager_ai");
        alerts.raise(ai ? "manager_crash_loop_ai" : "manager_crash_loop", "error",
                     std::string(ai ? "ai manager: " : "") + "the manager keeps ending: started " + std::to_string(watch.starts.size()) +
                         " times in 15 minutes (log " + logp + ")", tnow);
        push = true;
      }
      save_watch(watchp, watch);
    }
    pid_t pid = ::fork();
    if(pid < 0) return 1;
    if(pid > 0) {
      if(push) push_alerts_from_ensure(o.prod_data);
      return 0;
    }
    ::setsid();
    int fd = ::open(logp.c_str(), O_CREAT | O_APPEND | O_WRONLY | O_CLOEXEC, 0644);
    if(fd >= 0) {
      ::dup2(fd, 1);
      ::dup2(fd, 2);
    }
    int nul = ::open("/dev/null", O_RDONLY);
    if(nul >= 0) ::dup2(nul, 0);
    // falls through to run
  } else if(sub != "run") {
    return usage();
  }
  int lfd = ::open(lockp.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
  if(lfd < 0 || ::flock(lfd, LOCK_EX | LOCK_NB) != 0) {
    std::cerr << "osa manager: already running\n";
    return 1;
  }
  if(group == ManagerGroup::All) {   // A210: the all manager runs the AI cores too: no ai group manager beside it
    int afd = ::open(ai_f.lock.c_str(), O_CREAT | O_RDWR | O_CLOEXEC, 0644);
    if(afd < 0 || ::flock(afd, LOCK_EX | LOCK_NB) != 0) {
      ::close(lfd);
      std::cerr << "osa manager: already running (an ai group manager holds " << ai_f.lock << ")\n";
      return 1;
    }
    fs::remove(ai_f.pid, ec);      // an earlier ai group manager's pid and status: not this process's
    fs::remove(ai_f.status, ec);
  }
  atomic_write(pidp, std::to_string(::getpid()) + "\n");
  struct sigaction sa {};
  sa.sa_handler = on_term;
  sigemptyset(&sa.sa_mask);
  sigaction(SIGTERM, &sa, nullptr);
  sigaction(SIGINT, &sa, nullptr);
  CoreHost::install_sighup();
  audit::install_default(o.prod_data);   // the one writer of the day's events (docs/audit.md)
  // A215: the jobs (fork + exec, the manager's environment) read the roots this manager uses. A manager started
  // without the cron line's environment took $HOME/ooa_data for itself but gave its jobs no OSA_OOA_DATA, and the
  // TAM report said "OOA's data root is not set". Set only when missing (scheduler.h export_job_roots).
  export_job_roots(o.prod_data, o.ooa_data);
  o.group = group;
  if(ai) o.run_jobs = o.scoring = false;   // the jobs and the day end are the rules manager's
  SipManager m(o);
  std::cout << cal::et_iso(static_cast<Ts>(::time(nullptr))) << " osa manager started (pid " << ::getpid()
            << (group == ManagerGroup::All ? std::string() : std::string(", group ") + manager_group_name(group)) << ")" << std::endl;
  NodeCheck node(env_or("DRTRADE_GATE", ""), "osa_manager");   // A473: cron's node gate, asked again while it runs
  while(!g_stop) {
    Ts now = static_cast<Ts>(::time(nullptr));
    if(node.must_stop(now)) {
      const std::string text = std::string(ai ? "ai manager: " : "") + "stopped: the cluster's node gate says this computer may not trade (" +
                               std::to_string(node.refusals()) + " answers in a row); cron starts it again when it may";
      HealthSettings hs;
      HealthFile(o.prod_data + "/etc/health.json").reload(hs);
      AlertLog alerts(var + "/alerts.jsonl", hs.alert_daily_cap);
      if(ai) alerts.set_source("osa_manager_ai");
      alerts.raise(ai ? "node_not_primary_ai" : "node_not_primary", "error", text, now);
      std::cout << cal::et_iso(now) << " " << text << std::endl;
      push_alerts_from_ensure(o.prod_data);   // the job that sends the phone alerts ends with this manager
      break;
    }
    // A141: the last guard. Each core's day already catches its own exceptions (SipManager::cycle stops only that
    // core); one that still escapes is logged and the next cycle runs, so a bad file cannot crash-loop the manager
    auto t0 = std::chrono::steady_clock::now();
    try {
      for(const std::string &n : m.cycle(now)) std::cout << cal::et_iso(now) << " " << n << std::endl;
      // A182: the cycle's time, before the status is written (the status shows it); a slow one is a note, a stall
      // is alerted
      std::vector<std::string> wn;
      m.loop_tick(std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count(), now, wn);
      for(const std::string &n : wn) std::cout << cal::et_iso(now) << " " << n << std::endl;
      atomic_write(statusp, m.status(now).dump(1) + "\n");
    } catch(const std::exception &e) {
      std::cout << cal::et_iso(now) << " cycle failed: " << e.what() << std::endl;
    }
    for(int i = 0; i < 50 && !g_stop && !CoreHost::rescan_requested(); i++) ::usleep(100000);   // 5 s, or at once on SIGHUP
  }
  std::cout << cal::et_iso(static_cast<Ts>(::time(nullptr))) << " osa manager stopped" << std::endl;
  return 0;
}

// osa export site: exit 0 written (or printed), 1 nothing written (the reason is printed), 64 bad options
static int export_site(int argc, char **argv) {
  std::string data = env_or("OSA_PROD_DATA", env_or("HOME", "") + "/osa_prod_data");
  Ts now = static_cast<Ts>(::time(nullptr));
  bool print = false;
  for(int i = 3; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--print") print = true;
    else if(k == "--now" && i + 1 < argc) {
      if(!cal::parse_time(argv[++i], now)) return usage();
    } else return usage();
  }
  SiteExport ex;
  std::string why;
  bool ok;
  if(print) {
    ex = build_site_export(data, now);
    ok = ex.ok;
    why = ex.error;
    if(ok) std::cout << ex.doc.dump(1) << "\n";
  } else {
    std::string hwhy;   // A134: the trader page's kill switch badge
    std::string kill = halt_on(data, &hwhy) ? (hwhy.empty() ? std::string("halted") : hwhy) : "";
    ok = write_site_export(data, now, kill, ex, &why);
  }
  for(const std::string &n : ex.notes) std::cerr << "note: " << n << "\n";
  if(!ok) {
    std::cerr << "osa export site: " << why << "\n";
    return 1;
  }
  if(!print) std::cout << "wrote " << site_export_path(data) << " (" << ex.doc["cores"].size() << " cores)\n";
  return 0;
}

// ---------------- osa memory (trade_memory: src/cores/trade_memory.h; the OODB: src/store/record_db.h) ----------------

static std::string stamp_now() {
  std::time_t t = std::time(nullptr);
  char b[32];
  std::strftime(b, sizeof b, "%Y-%m-%d_%H%M%S", std::localtime(&t));
  return b;
}

// ---------------- osa memory repl (A26: prepared, disabled; src/store/memory_repl.h) ----------------

// $OSA_PROD_DATA/etc/replication.json (etc/replication.example.json): unknown keys refused
struct ReplConfig {
  bool enabled = false;
  std::vector<std::string> databases{"trades"};
  std::vector<std::string> command;
  int timeout_sec = 120;
  size_t batch = 500;
  uint64_t max_lag = 100;
};

static bool load_repl_config(const std::string &path, ReplConfig &c, std::string &why) {
  J j;
  if(!read_json(path, j, &why)) return false;
  if(!j.is_object()) return (why = path + ": not a JSON object"), false;
  static const std::set<std::string> keys = {"description", "enabled", "databases", "backup", "batch", "max_lag"};
  for(auto it = j.begin(); it != j.end(); ++it)
    if(!keys.count(it.key())) return (why = path + ": unknown key \"" + it.key() + "\""), false;
  try {
    c.enabled = j.value("enabled", false);
    if(j.contains("databases")) c.databases = j["databases"].get<std::vector<std::string>>();
    for(const std::string &d : c.databases)
      if(d != "*" && !valid_db_name(d)) return (why = path + ": bad database name \"" + d + "\""), false;
    if(j.contains("backup")) {
      const J &b = j["backup"];
      for(auto it = b.begin(); it != b.end(); ++it)
        if(it.key() != "command" && it.key() != "timeout_sec" && it.key() != "description")
          return (why = path + ": unknown key backup." + it.key()), false;
      c.command = b.value("command", std::vector<std::string>{});
      c.timeout_sec = b.value("timeout_sec", 120);
    }
    c.batch = j.value("batch", static_cast<size_t>(500));
    c.max_lag = j.value("max_lag", static_cast<uint64_t>(100));
  } catch(const std::exception &e) {
    return (why = path + ": " + e.what()), false;
  }
  if(c.timeout_sec < 5 || c.timeout_sec > 3600 || c.batch < 1 || c.batch > 100000) return (why = path + ": timeout_sec or batch out of range"), false;
  return true;
}

static std::vector<std::string> split_words(const std::string &s) {
  std::vector<std::string> v;
  std::string w;
  for(char c : s) {
    if(c == ' ' || c == '\t') {
      if(!w.empty()) v.push_back(w);
      w.clear();
    } else {
      w += c;
    }
  }
  if(!w.empty()) v.push_back(w);
  return v;
}

static int memory_repl(const std::string &prod_root, int argc, char **argv) {
  // osa memory repl status [--db NAME]                  this node's memory databases (JSON)
  // osa memory repl apply --db NAME                     (backup node) a batch on stdin -> memory/NAME.oodb
  // osa memory repl send  [--config F | --to-dir D | --to-cmd "CMD"] [--db NAME]
  // osa memory repl check [--config F | --to-dir D | --to-cmd "CMD"] [--db NAME] [--max-lag N]
  // osa memory repl promote [--db NAME] [--apply]       (backup node, on takeover) backup first, then primary
  if(argc < 4) return usage();
  std::string sub = argv[3];
  std::map<std::string, std::string> a;
  bool apply = false;
  for(int i = 4; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--apply") apply = true;
    else if(k.rfind("--", 0) == 0 && i + 1 < argc) a[k.substr(2)] = argv[++i];
    else return usage();
  }
  namespace fs = std::filesystem;
  std::string mem = (fs::path(prod_root) / "memory").string();
  auto local = [&](const std::string &db) { return (fs::path(mem) / (db + ".oodb")).string(); };
  std::vector<std::string> dbs;
  if(a.count("db")) {
    if(!valid_db_name(a["db"])) return usage();
    dbs.push_back(a["db"]);
  }
  auto all_dbs = [&]() {
    std::error_code ec;
    std::vector<std::string> v;
    for(auto &e : fs::directory_iterator(mem, ec))
      if(e.is_directory() && e.path().extension() == ".oodb") v.push_back(e.path().stem().string());
    std::sort(v.begin(), v.end());
    return v;
  };
  if(sub == "status") {
    if(dbs.empty()) dbs = all_dbs();
    J out = J::array();
    int rc = 0;
    for(const std::string &d : dbs) {
      DbState st;
      std::string why;
      J j = J{{"db", d}};
      if(RecordDb(local(d)).state(st, &why)) j = state_json(d, st);
      else {
        j["error"] = why;
        rc = 1;
      }
      out.push_back(j);
    }
    std::cout << (a.count("db") ? out[0] : out).dump() << "\n";
    return rc;
  }
  if(sub == "apply") {
    if(dbs.size() != 1) return usage();
    std::string text((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
    RecordDb b(local(dbs[0]));
    std::string why;
    bool ok = apply_batch(b, dbs[0], text, &why);
    DbState st;
    b.state(st, nullptr);
    std::cout << J{{"ok", ok}, {"db", dbs[0]}, {"last_seq", st.last_seq}, {"error", why}}.dump() << "\n";
    return ok ? 0 : 1;
  }
  if(sub == "promote") {
    if(dbs.empty()) dbs = all_dbs();
    std::string dest = (fs::path(prod_root) / "backup" / "memory" / ("promote-" + stamp_now())).string();
    if(!apply) std::cout << "DRY RUN (nothing changes): add --apply\n";
    int rc = 0;
    for(const std::string &d : dbs) {
      RecordDb db(local(d));
      std::string rep;
      if(!repl_promote(db, dest, apply, rep)) rc = 1;
      std::cout << rep << "\n";
    }
    return rc;
  }
  if(sub != "send" && sub != "check") return usage();
  // the target: --to-dir / --to-cmd (by hand, tests), else the config file (which must say enabled)
  ReplConfig cfg;
  std::unique_ptr<ReplTarget> target;
  if(a.count("to-dir")) {
    target = std::make_unique<DirTarget>(a["to-dir"]);
  } else if(a.count("to-cmd")) {
    target = std::make_unique<CmdTarget>(split_words(a["to-cmd"]));
  } else {
    std::string path = a.count("config") ? a["config"] : (fs::path(prod_root) / "etc" / "replication.json").string();
    std::string why;
    if(!fs::exists(path)) {
      std::cerr << "osa memory repl: no " << path << " (replication is not set up: etc/replication.example.json)\n";
      return 2;
    }
    if(!load_repl_config(path, cfg, why)) {
      std::cerr << "osa memory repl: " << why << "\n";
      return 2;
    }
    if(!cfg.enabled) {
      std::cerr << "osa memory repl: " << path << " says enabled false: nothing sent\n";
      return 2;
    }
    if(cfg.command.empty()) {
      std::cerr << "osa memory repl: " << path << ": backup.command is empty\n";
      return 2;
    }
    target = std::make_unique<CmdTarget>(cfg.command, cfg.timeout_sec);
  }
  if(a.count("max-lag")) cfg.max_lag = std::strtoull(a["max-lag"].c_str(), nullptr, 10);
  if(dbs.empty()) {
    for(const std::string &d : cfg.databases)
      if(d != "*") dbs.push_back(d);
    if(dbs.size() != cfg.databases.size())   // "*": every memory database there is, a new one included (A495)
      for(const std::string &d : all_dbs())
        if(std::find(dbs.begin(), dbs.end(), d) == dbs.end()) dbs.push_back(d);
  }
  int rc = 0;
  for(const std::string &d : dbs) {
    RecordDb db(local(d));
    if(sub == "send") {
      SendResult r = repl_send(db, *target, cfg.batch);
      J j = r.to_json();
      j["target"] = target->describe();
      j["at"] = static_cast<long long>(std::time(nullptr));
      atomic_write((fs::path(prod_root) / "var" / "repl" / (d + ".json")).string(), j.dump(1) + "\n");
      std::cout << (r.ok ? "OK   " : "FAIL ") << d << ": sent " << r.sent << " (backup " << r.backup_before << " -> " << r.backup_after
                << " of " << r.primary_last << ")" << (r.error.empty() ? "" : ": " + r.error) << "\n";
      if(!r.ok) rc = 1;
      continue;
    }
    // check: this node's database against the far one; the roles say which is the primary
    DbState mine, far;
    std::string why;
    if(!db.state(mine, &why) || !target->status(d, far, &why)) {
      std::cout << "FAIL " << d << ": " << why << "\n";
      rc = 2;
      continue;
    }
    bool here_primary = mine.role == "primary";
    const DbState &p = here_primary ? mine : far, &b = here_primary ? far : mine;
    std::string key_at;
    if(here_primary && b.last_seq && b.last_seq <= p.last_seq) {
      std::vector<DbRecord> one;
      if(db.read_after(b.last_seq - 1, 1, one, nullptr) && !one.empty()) key_at = one[0].key;
    }
    MatchResult m = repl_match(d, p, b, key_at, cfg.max_lag);
    std::cout << m.line << "\n";
    rc = std::max(rc, m.level);
  }
  return rc;
}

static int memory_cmd(int argc, char **argv) {
  // osa memory seed [CORE...]              the store from the old OSA's ledgers (read only): the day trade cores (the old OSA
  //                                         names; "public" = production; long and _short day files) and the hold
  //                                         cores (osa_prod names tam_public, fam_private, ...: the old OSA's hold books)
  // osa memory export [--out FILE]         the store as JSON lines (stdout, or FILE written atomically)
  // osa memory migrate [--from FILE] [--to DIR]   JSONL -> OODB, idempotent by record id (default: the data root's
  //                                         memory/trades.jsonl -> memory/trades.oodb); does not switch the backend
  // osa memory use jsonl|oodb              writes memory/store.json (the manager reads it when it opens the store)
  // osa memory check [--db DIR]            the OODB against its data file: exit 0 ok, 1 damaged
  // osa memory repair [--db DIR] [--dry-run] [--stamp S]   rebuild from the records; the old files to DIR/old/S/
  // osa memory backup --out DIR [--db DIR] a consistent copy of the OODB's files
  // osa memory backup --prune [--dir DIR] [--days N] [--today D] [--purge]   the retention of the dated backups
  //                                         (default dir: backup/memory; 30 days + month-end copies; lists unless --purge)
  // osa memory status                      the backend and the store's counts (JSON)
  // osa memory ai-migrate CORE --to oodb|files [--stamp S]   an AI core's memory to the other backend (A60)
  // osa report memory                      what enforce would have saved or cost over the stored days
  std::string home = env_or("HOME", "");
  std::string prod_root = env_or("OSA_PROD_DATA", home + "/osa_prod_data"), od = env_or("OSA_DATA", home + "/osa_data");
  std::string cmd = argv[1];
  if(cmd == "report") {
    auto mem = open_trade_memory(prod_root, false);
    std::cout << memory_report(prod_root, *mem).dump(1) << "\n";
    return 0;
  }
  if(argc < 3) return usage();
  std::string sub = argv[2];
  if(sub == "repl") return memory_repl(prod_root, argc, argv);
  if(sub == "ai-migrate") {
    // osa memory ai-migrate CORE --to oodb|files [--stamp S] (A60): an AI core's memory to the other backend, checked
    // the same (read_context and every version and review), store.json switched, the old data kept in
    // backup/memory/ai-<core>-<from>-<S>/. The manager must be stopped (it is the memory's writer).
    std::string core, to, stamp = stamp_now();
    for(int i = 3; i < argc; i++) {
      std::string k = argv[i];
      if(k == "--to" && i + 1 < argc) to = argv[++i];
      else if(k == "--stamp" && i + 1 < argc) stamp = argv[++i];
      else if(k.rfind("--", 0) != 0 && core.empty()) core = k;
      else return usage();
    }
    AiMemoryBackend tb;
    if(core.empty() || !valid_db_name(ai_memory_db_name(core)) || !parse_ai_memory_backend(to, tb) || !valid_db_name(stamp)) return usage();
    {
      // A210: the AI cores' memories are written by the ai group's manager (manager_ai.lock) or the all manager
      for(const std::string &lp : {prod_root + "/var/manager.lock", prod_root + "/var/manager_ai.lock"}) {
        int fd = ::open(lp.c_str(), O_RDONLY | O_CLOEXEC);
        bool running = fd >= 0 && ::flock(fd, LOCK_SH | LOCK_NB) != 0;
        if(fd >= 0) ::close(fd);
        if(running) {
          std::cerr << "osa memory ai-migrate: the manager is running (" << lp << " held): stop it first\n";
          return 1;
        }
      }
    }
    CoreConfig cfg;
    std::vector<std::string> errs;
    MemoryCaps caps;   // the core's caps when its core.json loads (the data root's, else the repo's)
    if(load_core_file(prod_root + "/cores/" + core + "/core.json", cfg, errs) ||
       load_core_file(osa::repo_dir() + "/cores/" + core + "/core.json", cfg, errs))
      caps = memory_caps(cfg.ai);
    AiMigrateResult r = migrate_ai_memory(prod_root, core, caps, tb, stamp);
    std::cout << r.to_json().dump(1) << "\n";
    return r.ok ? 0 : 1;
  }
  std::map<std::string, std::string> a;
  std::vector<std::string> words;
  bool dry = false, prune = false, purge = false;
  for(int i = 3; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--dry-run") dry = true;
    else if(k == "--prune") prune = true;
    else if(k == "--purge") purge = true;
    else if(k.rfind("--", 0) == 0 && i + 1 < argc) a[k.substr(2)] = argv[++i];
    else if(k.rfind("--", 0) == 0) return usage();
    else words.push_back(k);
  }
  MemoryBackend b;
  std::string why;
  bool good_cfg = load_memory_backend(prod_root, b, &why);
  std::string oodb = a.count("db") ? a["db"] : trade_memory_path(prod_root, MemoryBackend::Oodb);
  if(sub == "seed") {
    if(!good_cfg) std::cerr << "osa memory: " << why << "\n";
    auto mem = open_trade_memory(prod_root, true);
    if(!mem->error().empty()) {
      std::cerr << "osa memory seed: " << mem->error() << "\n";
      return 1;
    }
    SeedResult r = seed_from_old_osa(*mem, od, words);
    for(const std::string &n : r.notes) std::cout << n << "\n";
    // the hold books: the regime of a buy day only when osa_prod kept it already (<prod_data>/regime/<day>.json; else unknown)
    RegimeOfDay rg = [prod_root](const std::string &day) {
      J j;
      if(read_json((std::filesystem::path(prod_root) / "regime" / (day + ".json")).string(), j) && j.value("schema", "") == "regime/1")
        return std::string(regime_name(Regime::from_json(j).label));
      return std::string("unknown");
    };
    SeedResult h = seed_holds_from_old_osa(*mem, od, words, rg);
    for(const std::string &n : h.notes) std::cout << n << "\n";
    return 0;
  }
  if(sub == "status") {
    J j{{"backend", memory_backend_name(b)}, {"store_json_ok", good_cfg}};
    if(!good_cfg) j["store_json_error"] = why;
    TradeMemory jl(trade_memory_path(prod_root, MemoryBackend::Jsonl));
    j["jsonl"] = J{{"path", jl.path()}, {"records", jl.records().size()}};
    RecordDb db(oodb);
    DbState st;
    std::string w;
    if(!db.state(st, &w)) j["oodb"] = J{{"path", oodb}, {"error", w}};
    else j["oodb"] = J{{"path", oodb}, {"exists", st.exists}, {"role", st.role}, {"records", st.count}, {"last_seq", st.last_seq},
                       {"last_key", st.last_key}, {"journal_pending", st.journal_pending}, {"writer_running", writer_running(oodb)}};
    std::cout << j.dump(1) << "\n";
    return 0;
  }
  if(sub == "export") {
    MemoryBackend eb = b;
    if(a.count("backend") && !parse_memory_backend(a["backend"], eb)) return usage();
    std::string path = eb == MemoryBackend::Oodb ? oodb : (a.count("from") ? a["from"] : trade_memory_path(prod_root, eb));
    std::string text;
    if(!export_memory(path, eb, text, &why)) {
      std::cerr << "osa memory export: " << path << ": " << why << "\n";
      return 1;
    }
    if(!a.count("out")) {
      std::cout << text;
      return 0;
    }
    if(!atomic_write(a["out"], text, &why)) {
      std::cerr << "osa memory export: " << why << "\n";
      return 1;
    }
    std::cerr << "wrote " << a["out"] << "\n";
    return 0;
  }
  if(sub == "migrate") {
    std::string from = a.count("from") ? a["from"] : trade_memory_path(prod_root, MemoryBackend::Jsonl);
    std::string to = a.count("to") ? a["to"] : oodb;
    MigrateResult m;
    if(!std::filesystem::exists(from)) {
      // no JSONL store yet (no trade closed on this data root): an empty database, so `use oodb` can follow
      WriterClaim claim;
      std::string w;
      if(!claim.claim(to, &w) || !RecordDb(to).set_role("primary", &w)) {
        std::cerr << "osa memory migrate: " << w << "\n";
        return 1;
      }
      std::cerr << "osa memory migrate: no " << from << ": an empty database\n";
      m.ok = true;
    } else {
      m = migrate_memory(from, to);
    }
    J j = m.to_json();
    j["from"] = from;
    j["to"] = to;
    std::cout << j.dump(1) << "\n";
    return m.ok ? 0 : 1;
  }
  if(sub == "use") {
    MemoryBackend nb;
    if(words.size() != 1 || !parse_memory_backend(words[0], nb)) return usage();
    if(nb == MemoryBackend::Oodb) {
      DbState st;
      if(!RecordDb(oodb).state(st, &why) || !st.exists) {
        std::cerr << "osa memory use oodb: no good database at " << oodb << " (run osa memory migrate first)" << (why.empty() ? "" : ": " + why) << "\n";
        return 1;
      }
    }
    J j{{"backend", memory_backend_name(nb)},
        {"description", "trade_memory's store (osa memory use jsonl|oodb); the manager reads it when it opens the store"}};
    if(!atomic_write((std::filesystem::path(prod_root) / "memory" / "store.json").string(), j.dump(1) + "\n", &why)) {
      std::cerr << "osa memory use: " << why << "\n";
      return 1;
    }
    std::cout << "trade_memory backend: " << memory_backend_name(nb) << " (a running manager switches when it restarts)\n";
    return 0;
  }
  if(sub == "check") {
    DbCheck c = RecordDb(oodb).check();
    std::cout << oodb << ": " << c.summary() << "\n";
    return c.ok ? 0 : 1;
  }
  if(sub == "repair") {
    std::string rep;
    bool ok = RecordDb(oodb).repair(a.count("stamp") ? a["stamp"] : stamp_now(), dry, rep);
    std::cout << rep;
    return ok ? 0 : 1;
  }
  if(sub == "backup" && prune) {
    // A30: 30 days of backups plus each month's last backup (kept for good); --purge deletes the rest
    std::string dir = a.count("dir") ? a["dir"] : (std::filesystem::path(prod_root) / "backup" / "memory").string();
    std::string today = a.count("today") ? a["today"] : cal::iso(cal::to_et(static_cast<Ts>(std::time(nullptr))).date);
    cal::Date td;
    int days = 30;
    try {
      if(a.count("days")) days = std::stoi(a["days"]);
    } catch(...) {
      return usage();
    }
    if(!cal::parse_date(today, td) || days < 1 || days > 3650 || a.count("out")) return usage();
    std::vector<std::string> lines;
    bool ok = prune_backups(dir, today, days, purge && !dry, lines);
    for(const std::string &l : lines) std::cout << l << "\n";
    return ok ? 0 : 1;
  }
  if(sub == "backup") {
    if(!a.count("out") || purge) return usage();
    if(!RecordDb(oodb).backup_to(a["out"], &why)) {
      std::cerr << "osa memory backup: " << why << "\n";
      return 1;
    }
    std::cout << "copied " << oodb << " -> " << a["out"] << "\n";
    return 0;
  }
  return usage();
}

// osa report daily: built read only from $OSA_PROD_DATA and $OSA_DATA; printed, and with --out DIR written
// to DIR only (never into the data root)
static int report_daily(int argc, char **argv) {
  std::string home = env_or("HOME", "");
  ReportOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", home + "/osa_prod_data");
  o.osa_data = env_or("OSA_DATA", home + "/osa_data");
  bool json = false, apply = false;
  std::string out;
  for(int i = 3; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--json") json = true;
    else if(k == "--day" && i + 1 < argc) {
      cal::Date d;
      if(!cal::parse_date(argv[++i], d)) return usage();
      o.day = cal::iso(d);
    } else if(k == "--out" && i + 1 < argc) out = argv[++i];
    else if(k == "--apply") apply = true;
    else return usage();
  }
  if(apply && !out.empty()) return usage();
  if(apply) {
    AlertLog alerts(o.prod_data + "/var/alerts.jsonl");
    ApplyResult a = run_daily_scoring(o, &alerts);
    for(const std::string &n : a.notes) std::cout << n << "\n";
    return 0;
  }
  J rep = build_daily_report(o);
  std::string text = render_report_text(rep);
  if(!out.empty()) {
    std::error_code ec;
    std::filesystem::create_directories(out, ec);
    std::string day = rep.value("day", "none");
    if(!atomic_write(out + "/report_" + day + ".json", rep.dump(1) + "\n") || !atomic_write(out + "/report_" + day + ".txt", text)) {
      std::cerr << "osa report daily: cannot write to " << out << "\n";
      return 1;
    }
    AlertLog alerts(out + "/alerts.jsonl");   // the PROD alerts as they would go to the alert path
    ApplyResult a = apply_daily_report(rep, out, &alerts, static_cast<Ts>(::time(nullptr)));
    std::cerr << "wrote " << out << ": report, " << a.gates << " gate files (cores/<core>/var/gate.json), " << a.pushed
              << " PROD alerts (alerts.jsonl)\n";
  }
  std::cout << (json ? rep.dump(1) + "\n" : text);
  return 0;
}

// osa report gate CORE: the gate file and the promote checks (read only)
// A run's files, its FAIL alert and its audit lines: the one write path of `osa ready` and of `osa ready write`
// (the readiness rules script's levels, A497). false: not written (why on stderr)
static bool ready_write_run(const std::string &prod_data, const J &run, Ts now) {
  // the audit trail (docs/audit.md): the run's verdict, and a feeds-owner change since the last written run
  J prev;
  std::string prev_owner;
  if(read_json((std::filesystem::path(prod_data) / "var/ready/latest.json").string(), prev) && prev.is_object())
    prev_owner = prev.value("feeds_owner", "");
  std::string why;
  if(!write_ready(prod_data, run, &why)) {
    std::cerr << "osa ready: not written: " << why << "\n";
    return false;
  }
  audit::install_default(prod_data);
  Ts at = now ? now : static_cast<Ts>(::time(nullptr));
  audit::hook_readiness(run.value("verdict", "") != "FAIL",
                        J{{"verdict", run.value("verdict", "")}, {"blocks_prod", run.value("blocks_prod", false)}}, at);
  std::string owner = run.value("feeds_owner", "");
  if(!prev_owner.empty() && !owner.empty() && prev_owner != owner)
    audit::hook_feeds_owner_switch(prev_owner, owner, J{{"seen_by", "osa ready"}}, at);
  return true;
}

// osa ready write: a ready/1 run on stdin (the rules script's output) written as `osa ready` writes its own
// (var/ready/<day>_<HHMM>.json, latest.json, the FAIL alert, the audit lines). The run is checked first: schema
// ready/1, day YYYY-MM-DD, run HHMM, ts, verdict PASS|WARN|FAIL, checks a list of rows each with a check, an id
// and a status PASS|WARN|FAIL|SKIP|DISABLED. Exit 0 written and no FAIL, 1 written with a FAIL or not written, 64 bad
static int ready_write_cmd(const std::string &prod_data) {
  std::string text((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
  J run = J::parse(text, nullptr, false);
  static const std::set<std::string> statuses = {"PASS", "WARN", "FAIL", "SKIP", "DISABLED"};
  std::string bad;
  auto is_str = [&](const char *k) { return run.contains(k) && run[k].is_string(); };
  if(run.is_discarded() || !run.is_object()) bad = "not a JSON object";
  else if(run.value("schema", "") != "ready/1") bad = "schema is not ready/1";
  else if(!is_str("day") || !std::regex_match(run["day"].get<std::string>(), std::regex("^\\d{4}-\\d{2}-\\d{2}$"))) bad = "day is not YYYY-MM-DD";
  else if(!is_str("run") || !std::regex_match(run["run"].get<std::string>(), std::regex("^\\d{4}$"))) bad = "run is not HHMM";
  else if(!run.contains("ts") || !run["ts"].is_number_integer()) bad = "no ts";
  else if(!is_str("verdict") || (run["verdict"] != "PASS" && run["verdict"] != "WARN" && run["verdict"] != "FAIL")) bad = "verdict is not PASS, WARN or FAIL";
  else if(!run.contains("checks") || !run["checks"].is_array()) bad = "checks is not a list";
  else
    for(const J &x : run["checks"])
      if(!x.is_object() || !x.contains("check") || !x["check"].is_number_integer() || !x.contains("id") || !x["id"].is_string() ||
         !x.contains("status") || !x["status"].is_string() || !statuses.count(x["status"].get<std::string>())) {
        bad = "a row without a check, an id or a known status";
        break;
      }
  if(!bad.empty()) {
    std::cerr << "osa ready write: refused: " << bad << "\n";
    return 64;
  }
  if(!ready_write_run(prod_data, run, run["ts"].get<Ts>())) return 1;
  return run.value("verdict", "") == "FAIL" ? 1 : 0;
}

// osa ready: exit 0 no FAIL, 1 a FAIL (or the files could not be written), 64 bad options
static int ready_cmd(int argc, char **argv) {
  std::string home = env_or("HOME", "");
  ReadyOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", home + "/osa_prod_data");
  o.osa_data = env_or("OSA_DATA", home + "/osa_data");
  o.ooa_data = env_or("OSA_OOA_DATA", home + "/ooa_data");
  o.repo = osa::repo_dir();
  o.ai_cli = env_or("OSA_AI_CLI", "");   // the AI command-line tool (tests: a fake one)
  o.proc_root = env_or("OSA_READY_PROC", "/proc");
  o.curl_bin = env_or("OSA_READY_CURL", "curl");         // tests: a stub curl
  o.now = static_cast<Ts>(std::time(nullptr));
  if(argc >= 3 && std::string(argv[2]) == "release") {
    // A156: the owner's release of today's hold (docs/readiness.md "Releasing a hold")
    std::string reason;
    std::vector<std::string> waive;
    for(int i = 3; i < argc; i++) {
      std::string k = argv[i];
      if(k == "--why" && i + 1 < argc) reason = argv[++i];
      else if(k == "--waive" && i + 1 < argc) waive.push_back(argv[++i]);
      else if(k == "--now" && i + 1 < argc) {
        if(!cal::parse_time(argv[++i], o.now)) return usage();
      } else return usage();
    }
    std::string day = cal::iso(cal::to_et(o.now).date), out;
    bool ok = release_ready_hold(o.prod_data, day, o.now, reason, waive, out);
    std::cout << (ok ? "" : "refused: ") << out << "\n";
    if(ok) {
      audit::install_default(o.prod_data);
      audit::readiness_release(J{{"day", day}, {"reason", reason}, {"waive", waive}, {"result", out}}, o.now);
    }
    return ok ? 0 : 1;
  }
  if(argc == 3 && std::string(argv[2]) == "write") return ready_write_cmd(o.prod_data);   // A497: the rules script's run
  bool print = false, json = false;
  for(int i = 2; i < argc; i++) {
    std::string k = argv[i];
    if(k == "--print") print = true;
    else if(k == "--json") json = true;
    else if(k == "--quota-probes") o.quota_probes = true;
    else if(k == "--site") o.site_live = true;   // check 14 now: one GET per configured /stocks page
    else if(k == "--site-at" && i + 1 < argc) {   // check 14 only in the run that starts at HH:MM (+30 min): the job's 09:00
      o.site_at = cal::parse_hhmm(argv[++i]);
      if(o.site_at < 0) return usage();
    }
    else if(k == "--sip") o.only = {"cores", "regime", "inputs", "ai_login", "live", "feeds_owner"};   // the pre-open SIP check
    else if(k == "--now" && i + 1 < argc) {
      if(!cal::parse_time(argv[++i], o.now)) return usage();
    } else if(k == "--only" && i + 1 < argc) {
      std::string w, s = argv[++i];
      for(char ch : s + ",") {
        if(ch == ',') {
          if(!w.empty()) o.only.insert(w);
          w.clear();
        } else {
          w.push_back(ch);
        }
      }
    } else {
      return usage();
    }
  }
  J run = run_ready(o);
  std::cout << (json ? run.dump(1) + "\n" : render_ready_text(run));
  if(!print && !ready_write_run(o.prod_data, run, o.now)) return 1;
  return run.value("verdict", "") == "FAIL" ? 1 : 0;
}

static int report_gate(const std::string &core) {
  std::string home = env_or("HOME", "");
  std::string prod_root = env_or("OSA_PROD_DATA", home + "/osa_prod_data"), od = env_or("OSA_DATA", home + "/osa_data");
  GateStatus g;
  std::string why;
  if(read_gate(prod_root, core, g, &why)) std::cout << g.to_json().dump(1) << "\n";
  else std::cout << "no gate file: " << why << "\n";
  bool ok = gate_allows_promote(prod_root, core, why);
  std::cout << "promote gate check: " << (ok ? "allowed" : "refused") << " - " << why << "\n";
  return ok ? 0 : 1;
}

// osa audit verify [--day D | --all] | seal | emit TYPE [JSON] | anchor [--day D] | anchor-verify --day D [--ots]
// (docs/audit.md). emit takes the hook types a script raises (readiness_pass, readiness_fail, feeds_owner_switch,
// takeover_step); exit 1 when the event was not written. verify also checks each anchored day's stored anchor line
// against the day's seal (files only). anchor: off (no etc/audit_anchor.json, or enabled false) does nothing, exit 0;
// the sweep exits 0 after recording failures (they alert once per day), --day D exits 1 on a failure.
static int audit_cmd(int argc, char **argv) {
  std::string data = env_or("OSA_PROD_DATA", "");
  if(data.empty()) {
    std::cerr << "osa audit: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  std::string dir = data + "/audit", sub = argc >= 3 ? argv[2] : "";
  Ts now = static_cast<Ts>(::time(nullptr));
  if(sub == "verify") {
    audit::VerifyResult r;
    if(argc == 3 || (argc == 4 && std::string(argv[3]) == "--all")) r = audit::verify_all(dir);
    else if(argc == 5 && std::string(argv[3]) == "--day") r = audit::verify_day(dir, argv[4]);
    else return usage();
    if(r.ok) {   // the anchored days: the stored anchor line still matches the day's seal (docs/audit.md "Anchoring")
      std::vector<std::string> days = argc == 5 ? std::vector<std::string>{argv[4]} : audit::audit_days(dir);
      for(const std::string &d : days) {
        std::string w = audit::check_anchor_files(data, d);
        if(!w.empty()) {
          std::cout << "BROKEN anchor " << d << ": " << w << "\n";
          return 1;
        }
      }
    }
    std::cout << r.text() << "\n";
    return r.ok ? 0 : 1;
  }
  if(sub == "anchor" && (argc == 3 || (argc == 5 && std::string(argv[3]) == "--day"))) {
    audit::AnchorOptions ao;
    ao.prod_data = data;
    ao.now = now;
    if(argc == 5) ao.day = argv[4];
    audit::AnchorConfig cfg;
    std::string why;
    if(!audit::read_anchor_config(data, cfg, &why)) {
      std::cout << "FAIL " << why << "\n";
      return 1;
    }
    if(!cfg.on()) {   // off: nothing at all (no sink, no seal, no process)
      std::cout << (cfg.present ? "anchoring is off (etc/audit_anchor.json enabled false)" : "anchoring is off (no etc/audit_anchor.json)") << "\n";
      return 0;
    }
    audit::install_default(data);   // the audit_anchor events
    audit::AnchorResult r = audit::run_anchor(ao);
    audit::install(nullptr);
    for(const std::string &l : r.lines) std::cout << l << "\n";
    if(r.off) return 0;
    return r.ok || ao.day.empty() ? 0 : 1;
  }
  if(sub == "anchor-verify" && (argc == 5 || argc == 6) && std::string(argv[3]) == "--day" && (argc == 5 || std::string(argv[5]) == "--ots")) {
    audit::AnchorOptions ao;
    ao.prod_data = data;
    ao.now = now;
    ao.day = argv[4];
    ao.ots_verify = argc == 6;
    audit::AnchorResult r = audit::verify_anchor(ao);
    for(const std::string &l : r.lines) std::cout << l << "\n";
    std::cout << (r.ok ? "OK: " + ao.day + " matches its anchors" : "FAIL: " + ao.day + " does not match its anchors") << "\n";
    return r.ok ? 0 : 1;
  }
  if(sub == "seal" && argc == 3) {
    audit::ChainOptions co;
    co.dir = dir;
    co.alerts_path = data + "/var/alerts.jsonl";
    audit::JsonlChainSink s(co);
    std::string why;
    bool ok = s.seal_before(cal::iso(cal::to_et(now).date), &why);
    std::cout << (ok ? std::string("sealed: every day before today") : "not sealed: " + why) << "\n";
    return ok ? 0 : 1;
  }
  if(sub == "emit" && (argc == 4 || argc == 5)) {
    std::string type = argv[3];
    J p = argc == 5 ? J::parse(argv[4], nullptr, false) : J::object();
    if(!p.is_object()) {
      std::cerr << "osa audit emit: the payload must be a JSON object\n";
      return 64;
    }
    auto sink = std::make_shared<audit::JsonlChainSink>([&] {
      audit::ChainOptions co;
      co.dir = dir;
      co.alerts_path = data + "/var/alerts.jsonl";
      return co;
    }());
    audit::install(sink);
    if(type == audit::kReadinessPass || type == audit::kReadinessFail) audit::hook_readiness(type == audit::kReadinessPass, p, now);
    else if(type == audit::kFeedsOwnerSwitch) audit::hook_feeds_owner_switch(p.value("from", ""), p.value("to", ""), p, now);
    else if(type == audit::kTakeoverStep) audit::hook_takeover_step(p.value("step", ""), p, now);
    else {
      std::cerr << "osa audit emit: TYPE is readiness_pass, readiness_fail, feeds_owner_switch or takeover_step\n";
      return 64;
    }
    if(sink->failures() > 0) {
      std::cerr << "osa audit emit: not written (see var/alerts.jsonl)\n";
      return 1;
    }
    std::cout << "audit: " << type << "\n";
    return 0;
  }
  return usage();
}

// osa report trades [--send] [--force] [--why] [--now T]: the trade and P/L report (report/trade_report.h)
// osa feeds list | enable PROVIDER | disable PROVIDER --reason TEXT (feeds_registry.h, docs/data_providers.md "The
// feeds registry"): the one registry of the three API stacks; every change atomically to $OSA_PROD_DATA/etc/feeds.json,
// in the audit trail, and a FAIL alert when it leaves a chain (or the brokers) with no paid provider
static int feeds_cmd(int argc, char **argv) {
  std::string data = env_or("OSA_PROD_DATA", "");
  if(data.empty()) {
    std::cerr << "osa feeds: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  std::string repo = osa::repo_dir();
  std::string sub = argc >= 3 ? argv[2] : "";
  std::string name, reason;
  bool json = false, have_reason = false;
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--reason" && i + 1 < argc) {
      reason = argv[++i];
      have_reason = true;
    } else if(a == "--json") json = true;
    else if(a.rfind("--", 0) == 0 || !name.empty()) return usage();
    else name = a;
  }
  data::ProvidersConfig pc;
  std::vector<std::string> perrs;
  bool have_pc = data::load_providers_file(data::providers_path(data, repo), pc, perrs);
  auto gaps_of = [&](const data::FeedsRegistry &reg) { return have_pc ? data::paid_gaps(pc, reg) : std::vector<data::PaidGap>(); };
  if(sub == "list") {
    if(!name.empty() || have_reason) return usage();
    data::FeedsRegistry reg = data::feeds_now(data, repo);
    std::vector<data::PaidGap> gaps = gaps_of(reg);
    if(json) {
      J list = J::array(), g = J::array();
      for(const auto &e : reg.entries()) list.push_back(e.to_json());
      for(const auto &x : gaps) g.push_back(J{{"stack", x.stack}, {"chain", x.chain}, {"paid", x.paid}, {"free_left", x.free_left}});
      std::cout << J{{"schema", "feeds_list/1"}, {"file", reg.data_path()}, {"catalog", reg.repo_path()}, {"error", reg.error()},
                     {"feeds", list}, {"paid_gaps", g}}
                       .dump(1)
                << "\n";
    } else {
      std::cout << "feeds registry: " << reg.repo_path() << " (catalog), " << reg.data_path() << " (this data root's changes)\n";
      if(!reg.error().empty()) std::cout << "WARNING: " << reg.error() << "\n";
      int off = 0;
      for(const auto &e : reg.entries()) {
        std::string id = e.id();
        id.resize(std::max<size_t>(id.size(), 28), ' ');
        std::cout << "  " << id << (e.enabled ? "enabled " : "DISABLED") << "  " << (e.enabled ? "" : e.reason + " ") << "(changed "
                  << e.changed << ")\n";
        off += e.enabled ? 0 : 1;
      }
      std::cout << reg.entries().size() << " providers, " << off << " disabled\n";
      for(const auto &x : gaps) std::cout << "FAIL: " << x.text() << "\n";
    }
    return gaps.empty() && reg.error().empty() ? 0 : 1;
  }
  if(sub != "enable" && sub != "disable") return usage();
  if(name.empty()) return usage();
  bool enable = sub == "enable";
  if(enable && have_reason) {
    std::cerr << "osa feeds enable: takes no --reason\n";
    return 64;
  }
  if(!enable && (!have_reason || reason.find_first_not_of(" \t") == std::string::npos)) {
    std::cerr << "osa feeds disable: --reason TEXT is required (why the feed is no longer used)\n";
    return 64;
  }
  Ts now = static_cast<Ts>(::time(nullptr));
  std::vector<data::PaidGap> before = gaps_of(data::feeds_now(data, repo));
  data::FeedChange ch;
  std::string why;
  if(!data::set_feed(data, repo, name, enable, reason, cal::iso(cal::to_et(now).date), ch, why)) {
    std::cerr << "osa feeds " << sub << ": refused: " << why << "\n";
    return 1;
  }
  if(!ch.changed) {
    std::cout << ch.after.id() << " already " << (enable ? "enabled" : "disabled") << ": nothing changed\n";
    return 0;
  }
  std::vector<data::PaidGap> after = gaps_of(data::feeds_now(data, repo)), fresh;
  for(const auto &g : after) {
    bool had = false;
    for(const auto &b : before) had = had || (b.stack == g.stack && b.chain == g.chain);
    if(!had) fresh.push_back(g);
  }
  J gj = J::array();
  for(const auto &g : fresh) gj.push_back(g.text());
  audit::install_default(data);   // the one audit path (docs/audit.md): who changed which feed, and why
  audit::feed_change(ch.after.stack, ch.after.name, ch.after.enabled, ch.after.reason,
                     J{{"before", ch.before.to_json()}, {"after", ch.after.to_json()}, {"file", ch.path}, {"paid_gaps", gj}}, now);
  std::cout << ch.after.id() << (enable ? " enabled" : " disabled: " + ch.after.reason) << " (" << ch.path
            << "; every stack picks it up on its next cycle)\n";
  if(!fresh.empty()) {   // the last enabled paid provider of a chain (or the last broker): a FAIL, alerted
    AlertLog alerts(data + "/var/alerts.jsonl");
    for(const auto &g : fresh) {
      std::cerr << "WARNING: " << g.text() << ". Owner rule: the paid providers are the primary data (FAIL alert raised)\n";
      alerts.raise("feeds_paid_disabled:" + g.chain, "error", "osa feeds disable " + ch.after.id() + ": " + g.text() + " (FAIL)", now);
    }
  }
  return 0;
}

static int report_trades(int argc, char **argv) {
  TradeReportOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", "");
  if(o.prod_data.empty()) {
    std::cerr << "osa report trades: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  o.now = static_cast<Ts>(::time(nullptr));
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--send") o.send = true;
    else if(a == "--force") o.force = true;
    else if(a == "--why") o.why_only = true;
    else if(a == "--now" && i + 1 < argc) {
      std::string v = argv[++i];
      Ts t = 0;
      if(!v.empty() && v.find_first_not_of("0123456789") == std::string::npos) t = std::stoll(v);
      else if(!cal::parse_time(v.size() == 16 ? v + ":00" : v, t)) {
        std::cerr << "osa report trades: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n";
        return 64;
      }
      o.now = t;
    } else {
      std::cerr << "usage: osa report trades [--send] [--force] [--why] [--now YYYY-MM-DDTHH:MM|UNIX]\n";
      return 64;
    }
  }
  NotifyConfig nc = load_notify(o.prod_data);
  if(o.send && !nc.error.empty()) std::cerr << "osa report trades: " << nc.error << " (nothing can be sent)\n";
  if(o.send && nc.configured && !nc.trade_report) {
    std::cout << "trade report: off (etc/notify.json trade_report false)\n";
    return 0;
  }
  CommandSender sender(nc);
  return run_trade_report(o, sender, std::cout);
}

// osa alerts push [--print] [--now T]: the FAIL alerts to the owner's phone (manager/alert_push.h, job alert_push)
static int alerts_push(int argc, char **argv) {
  AlertPushOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", "");
  if(o.prod_data.empty()) {
    std::cerr << "osa alerts push: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  o.now = static_cast<Ts>(::time(nullptr));
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--print") o.print_only = true;
    else if(a == "--now" && i + 1 < argc) {
      std::string v = argv[++i];
      Ts t = 0;
      if(!v.empty() && v.find_first_not_of("0123456789") == std::string::npos) t = std::stoll(v);
      else if(!cal::parse_time(v.size() == 16 ? v + ":00" : v, t)) {
        std::cerr << "osa alerts push: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n";
        return 64;
      }
      o.now = t;
    } else {
      std::cerr << "usage: osa alerts push [--print] [--now YYYY-MM-DDTHH:MM|UNIX]\n";
      return 64;
    }
  }
  NotifyConfig nc = load_notify(o.prod_data);
  ScriptAlertSender sender(osa::repo_dir() + "/osa_prod/automate/osa_alert_push.sh", o.prod_data);
  return run_alert_push(o, nc, sender, std::cout);
}

// osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] [--now T]: every trader page file
// (report/trader_report.h; the old OSA's `osa_trader.sh report`)
static int report_trader(int argc, char **argv) {
  TraderReportOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", "");
  if(o.prod_data.empty()) {
    std::cerr << "osa report trader: set OSA_PROD_DATA (the data root)\n";
    return 64;
  }
  o.now = static_cast<Ts>(::time(nullptr));
  const char *usage_text = "usage: osa report trader [--mode paper|dry_run] [--core NAME] [--out ROOT] [--now YYYY-MM-DDTHH:MM|UNIX]\n";
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(i + 1 >= argc) {
      std::cerr << usage_text;
      return 64;
    }
    std::string v = argv[++i];
    if(a == "--mode") o.mode = v;
    else if(a == "--core") o.core = v;
    else if(a == "--out") o.root = v;
    else if(a == "--now") {
      Ts t = 0;
      if(!v.empty() && v.find_first_not_of("0123456789") == std::string::npos) t = std::stoll(v);
      else if(!cal::parse_time(v.size() == 16 ? v + ":00" : v, t)) {
        std::cerr << "osa report trader: --now YYYY-MM-DDTHH:MM (US Eastern) or a Unix time\n";
        return 64;
      }
      o.now = t;
    } else {
      std::cerr << usage_text;
      return 64;
    }
  }
  if(o.mode != "paper" && o.mode != "dry_run") {
    std::cerr << usage_text;
    return 64;
  }
  if(o.mode == "dry_run" && o.core.empty()) {   // the paper files are the production core's; a dry run names its core
    std::cerr << "osa report trader: --mode dry_run needs --core NAME\n";
    return 64;
  }
  // never into the old OSA's data folder before the takeover hands it over (docs/osa_outputs.md)
  std::string root = o.root.empty() ? read_output_root(o.prod_data).root : o.root;
  std::string home = env_or("HOME", "");
  if(!output_allowed(o.prod_data, root, env_or("OSA_DATA", "")) || (!home.empty() && !output_allowed(o.prod_data, root, home + "/osa_data"))) {
    std::cerr << "osa report trader: refused: " << root << " is the old OSA's data folder and the takeover has not handed it over\n";
    return 2;
  }
  std::string why;
  o.kill = halt_on(o.prod_data, &why) ? (why.empty() ? std::string("halted") : why) : "";
  o.public_copy = true;
  if(const char *pf = std::getenv("OSA_PUBLIC_FRAGMENTS")) {
    std::string v = pf;
    for(auto &c : v) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    if(v == "off" || v == "0" || v == "no" || v == "false") o.public_copy = false;
  }
  TraderReportResult r = write_trader_report(o);
  if(!r.ok) {
    std::cerr << "osa report trader: " << r.error << " (the old files stay)\n";
    return 1;
  }
  char net[64];
  std::snprintf(net, sizeof net, "%.2f", r.net);
  std::cout << "trader page written to " << r.dir << " (core " << r.core << ", " << r.written.size() << " file(s) changed): " << r.trades
            << " trades over " << r.days << " day(s), net " << net << "\n";
  return 0;
}

// osa jobs check [--day D] [--lists] [--print] [--now T]: manager/job_check.h
static int jobs_check(int argc, char **argv) {
  JobCheckOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", env_or("HOME", "") + "/osa_prod_data");
  o.osa_root = read_output_root(o.prod_data).root;
  o.now = static_cast<Ts>(::time(nullptr));
  for(int i = 3; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--lists") o.lists_only = true;
    else if(a == "--print") o.print_only = true;
    else if(a == "--day" && i + 1 < argc) o.day = argv[++i];
    else if(a == "--now" && i + 1 < argc) {
      std::string v = argv[++i];
      if(!cal::parse_time(v.size() == 16 ? v + ":00" : v, o.now)) {
        std::cerr << "osa jobs check: --now YYYY-MM-DDTHH:MM (US Eastern)\n";
        return 64;
      }
    } else {
      std::cerr << "usage: osa jobs check [--day YYYY-MM-DD] [--lists] [--print] [--now YYYY-MM-DDTHH:MM]\n";
      return 64;
    }
  }
  return run_job_check(o, std::cout);
}

// osa replay day --data ROOT --now T [--osa-data DIR] [--ooa-data DIR] (A499, docs/day_diff.md): the day copied into
// the scratch root ROOT by automate/osa_day_diff.py, replayed as a restart would replay it. The day cores
// (ROOT/cores/<core>/<day>/inputs.jsonl) go through one manager cycle at `now` (SipManager::ensure_day: the same
// code as every restart), with no jobs, no scoring, no trade_memory store and no AI call (ManagerOptions::no_ai_calls:
// the recorded replies answer, anything else is refused as under the kill switch). The hold cores
// (ROOT/hold/<core>/core.json and hold/steps.jsonl) are rebuilt from their steps (HoldCore::load, no call made).
// ROOT must not be the live data root. Prints one JSON line per note.
static int replay_day_cmd(int argc, char **argv) {
  namespace fs = std::filesystem;
  std::string root, osa_data, ooa_data;
  Ts now = 0;
  for(int i = 3; i < argc; i++) {
    std::string k = argv[i];
    if(i + 1 >= argc) return usage();
    if(k == "--data") root = argv[++i];
    else if(k == "--osa-data") osa_data = argv[++i];
    else if(k == "--ooa-data") ooa_data = argv[++i];
    else if(k == "--now") {
      if(!cal::parse_time(argv[++i], now)) return usage();
    } else return usage();
  }
  if(root.empty() || now == 0) return usage();
  std::error_code ec;
  std::string home = env_or("HOME", "");
  fs::path live = fs::weakly_canonical(env_or("OSA_LIVE_DATA", home + "/osa_prod_data"), ec);
  if(!fs::exists(fs::path(root) / "REPLAY_ROOT") || fs::weakly_canonical(root, ec) == live) {
    std::cerr << "osa replay day: " << root << " is not a scratch replay root (no REPLAY_ROOT file, or the live data root)\n";
    return 64;
  }
  auto note = [](const std::string &part, const std::string &n) { std::cout << J{{"part", part}, {"note", n}}.dump() << "\n"; };
  int rc = 0;
  // the hold cores: rebuilt from steps.jsonl (book.json is not copied)
  for(const auto &e : fs::directory_iterator(fs::path(root) / "hold", ec)) {
    if(!e.is_directory()) continue;
    CoreConfig cfg;
    std::vector<std::string> errs;
    std::string name = e.path().filename().string();
    if(!load_core_file((e.path() / "core.json").string(), cfg, errs)) {
      note(name, "refused core.json: " + (errs.empty() ? std::string("?") : errs[0]));
      rc = 1;
      continue;
    }
    HoldCore hc(name, (e.path() / "hold").string(), cfg, nullptr);
    std::vector<std::string> notes;
    hc.load(notes);
    for(const std::string &n : notes) note(name, n);
  }
  // the day cores: one manager cycle (a restart's replay of each core's day)
  if(fs::exists(fs::path(root) / "cores")) {
    ManagerOptions o;
    o.prod_data = root;
    o.osa_data = osa_data.empty() ? env_or("OSA_DATA", home + "/osa_data") : osa_data;
    o.ooa_data = ooa_data;
    o.repo = osa::repo_dir();
    o.lag_sec = std::atoi(env_or("OSA_LAG_SEC", "75").c_str());
    o.run_jobs = false;
    o.memory = false;
    o.scoring = false;
    o.no_ai_calls = true;
    SipManager m(o);
    for(const std::string &n : m.cycle(now)) note("manager", n);
  }
  return rc;
}

int main(int argc, char **argv) {
  if(argc < 2) return usage();
  if(argc == 2 && std::string(argv[1]) == "manager") return manager(argc, argv);
  if(!cli::find(kCommands, argc, argv)) return usage();
  if(std::string(argv[1]) == "repo-dir") { std::string from, r = osa::repo_dir(&from); std::cout << r << " " << from << "\n"; return 0; }
  if(std::string(argv[1]) == "audit") return audit_cmd(argc, argv);
  if(argc >= 3 && std::string(argv[1]) == "report" && std::string(argv[2]) == "trades") return report_trades(argc, argv);
  if(argc >= 3 && std::string(argv[1]) == "alerts" && std::string(argv[2]) == "push") return alerts_push(argc, argv);
  if(argc >= 3 && std::string(argv[1]) == "report" && std::string(argv[2]) == "trader") return report_trader(argc, argv);
  if(argc >= 3 && std::string(argv[1]) == "jobs" && std::string(argv[2]) == "check") return jobs_check(argc, argv);
  if(cmd_is_report_daily(argc, argv)) return report_daily(argc, argv);
  if(argc == 4 && std::string(argv[1]) == "report" && std::string(argv[2]) == "gate") return report_gate(argv[3]);
  std::string cmd = argv[1];
  if(cmd == "manager") return manager(argc, argv);
  if(cmd == "ready") return ready_cmd(argc, argv);
  if(cmd == "feeds") return feeds_cmd(argc, argv);
  if(cmd == "memory" || (cmd == "report" && argc >= 3 && std::string(argv[2]) == "memory")) return memory_cmd(argc, argv);
  if(cmd == "status") return admin::main_status(argc, argv);
  if(cmd == "order") return admin::main_order(argc, argv);
  if(cmd == "journal") return admin::main_journal(argc, argv);
  if(cmd == "core" && argc >= 3 && (std::string(argv[2]) == "create" || std::string(argv[2]) == "preset" || std::string(argv[2]) == "preset-save"))
    return admin::main_core(argc, argv);
  if(cmd == "core" && argc == 4 && std::string(argv[2]) == "clear-pause") {
    // the owner clears the production core's held auto pause (report/gate.h; audited as auto_pause_cleared)
    std::string data = env_or("OSA_PROD_DATA", "");
    if(data.empty()) {
      std::cerr << "osa core: set OSA_PROD_DATA (the data root)\n";
      return 64;
    }
    audit::install_default(data);
    std::string why;
    bool ok = clear_auto_pause(data, argv[3], static_cast<Ts>(::time(nullptr)), why);
    std::cout << (ok ? "" : "refused: ") << why << "\n";
    return ok ? 0 : 1;
  }
  if(cmd == "core" && (argc == 4 || (argc == 6 && std::string(argv[2]) == "promote" && std::string(argv[4]) == "--override")) &&
     (std::string(argv[2]) == "promote" || std::string(argv[2]) == "gate")) {
    std::string data = env_or("OSA_PROD_DATA", "");
    if(data.empty()) {
      std::cerr << "osa core: set OSA_PROD_DATA (the data root)\n";
      return 64;
    }
    std::string name = argv[3];
    Ts now = static_cast<Ts>(::time(nullptr));
    if(std::string(argv[2]) == "gate") {
      CoreConfig cfg;
      std::vector<std::string> errs;
      if(!load_core_file(data + "/cores/" + name + "/core.json", cfg, errs)) {
        for(const auto &e : errs) std::cout << "refused: " << e << "\n";
        return 1;
      }
      ProdDecision d = prod_gate(cfg, data);
      std::cout << (d.refuse ? "refused: " : d.use_broker ? "broker: " : "virtual broker: ") << d.reason << "\n";
      return d.refuse ? 1 : 0;
    }
    // the day's market regime (the old OSA's files, fixed for the day) against the core's declared regime
    PromoteOptions po;
    po.regime_known = true;
    if(argc == 6) po.override_reason = argv[5];
    if(argc == 6 && po.override_reason.find_first_not_of(" \t") == std::string::npos) {
      std::cerr << "osa core promote: --override needs a reason\n";
      return 64;
    }
    std::string home = env_or("HOME", "");
    Regime reg = market_regime(env_or("OSA_DATA", home + "/osa_data"), data, cal::to_et(now).date);
    po.market_regime = reg.label == RegimeLabel::Unknown ? "" : regime_name(reg.label);
    audit::install_default(data);
    PromoteResult r = promote_core(osa::repo_dir(), data, name, cal::iso(cal::to_et(now).date), cal::et_iso(now), po);
    for(const auto &c : r.checks) std::cout << (!c.ok ? "FAIL " : c.warn ? "WARN " : "PASS ") << c.name << ": " << c.detail << "\n";
    if(r.ok) std::cout << "promoted: " << r.record << " (live stays as the owner set it in etc/live_switch.json)\n";
    else std::cout << "not promoted\n";
    return r.ok ? 0 : 1;
  }
  if(cmd == "broker" && argc >= 3 && (std::string(argv[2]) == "check" || std::string(argv[2]) == "groups")) {
    // names only: which keys this process's environment has for each broker account; a value is never printed
    namespace ba = osa::brokerapi;
    std::string want_api, want_mode;
    for(int i = 3; i + 1 < argc; i += 2) {
      std::string k = argv[i];
      if(k == "--api") want_api = argv[i + 1];
      else if(k == "--mode") want_mode = argv[i + 1];
      else return usage();
    }
    if(!want_api.empty() && !ba::api_info(want_api)) {
      std::cerr << "osa broker: no broker '" << want_api << "' (alpaca, webull, schwab, tradestation)\n";   // no-feeds-ok: broker account names
      return 64;
    }
    ba::Mode only;
    if(!want_mode.empty() && !ba::parse_mode(want_mode, only)) {
      std::cerr << "osa broker: --mode paper or live\n";
      return 64;
    }
    bool groups = std::string(argv[2]) == "groups", missing = false;
    auto env = [](const std::string &k) {
      const char *v = std::getenv(k.c_str());
      return v ? std::string(v) : std::string();
    };
    std::string fdata = env_or("OSA_PROD_DATA", "");
    for(const auto &a : ba::apis()) {
      if(!want_api.empty() && a.name != want_api) continue;
      std::string off;
      if(!fdata.empty() && !data::feed_enabled(fdata, "broker", a.name, &off, osa::repo_dir())) {
        std::cout << a.name << ": disabled in etc/feeds.json (" << off << "): no core may use it, its keys are not checked\n";
        continue;
      }
      for(ba::Mode m : {ba::Mode::Paper, ba::Mode::Live}) {
        if(!want_mode.empty() && m != only) continue;
        std::string head = a.name + " " + ba::mode_name(m);
        if(m == ba::Mode::Paper && !a.paper) {
          std::cout << head << ": no paper account (a core on it runs virtual or live)\n";
          continue;
        }
        std::cout << head << " (key store group " << ba::key_group(a.name, m) << ")\n";
        if(groups) continue;
        for(const auto &c : ba::key_check(a.name, m, env)) {
          std::cout << "  " << (c.present ? "present " : "missing ") << c.name << (c.required ? "" : " (optional)") << ": " << c.what << "\n";
          if(c.required && !c.present) missing = true;
        }
      }
    }
    if(!groups) std::cout << (missing ? "some required keys are missing in this environment\n" : "every required key is present\n");
    return missing && !want_api.empty() ? 1 : 0;
  }
  if(cmd == "broker" && argc >= 3) {
    std::string data = env_or("OSA_PROD_DATA", "");
    if(data.empty()) {
      std::cerr << "osa broker: set OSA_PROD_DATA (the data root)\n";
      return 64;
    }
    audit::install_default(data);   // halt / resume are audit events
    std::string sub = argv[2], err, why;
    Ts now = static_cast<Ts>(::time(nullptr));
    if(sub == "halt") {
      std::string reason;
      for(int i = 3; i < argc; i++) reason += (reason.empty() ? "" : " ") + std::string(argv[i]);
      if(!set_halt(data, reason, now, err)) {
        std::cerr << "osa broker halt: " << err << "\n";
        return 1;
      }
      std::cout << "HALT on: no core opens a new entry (PROD and virtual; exits still go)\n";
      return 0;
    }
    if(sub == "resume") {
      std::string confirm = argc == 5 && std::string(argv[3]) == "--confirm" ? argv[4] : "";
      if(!clear_halt(data, confirm, now, err)) {
        std::cerr << "osa broker resume: " << err << "\n";
        return 1;
      }
      std::cout << "HALT off\n";
      return 0;
    }
    if(sub == "depth-shadow") {
      std::string home = env_or("HOME", "");
      // the feeds registry (etc/feeds.json): the Level 2 read or its broker account disabled = not used: no gate, no
      // key read, no call, nothing written
      for(const char *f : {"market/webull_l2", "broker/webull"}) {   // no-feeds-ok: registry ids (etc/feeds.json), no host
        std::string feed = f, off;
        size_t sl = feed.find('/');
        if(!data::feed_enabled(data, feed.substr(0, sl), feed.substr(sl + 1), &off)) {
          std::cout << "Level 2 read: not used: " << feed << " is disabled in etc/feeds.json (" << off << "); no call\n";
          return 0;
        }
      }
      std::vector<std::string> args(argv + 3, argv + argc);
      return brokerapi::depth_shadow_command(args, osa::repo_dir(), data, env_or("OSA_DATA", home + "/osa_data"), now,
                                             std::cout, std::cerr);
    }
    if(sub == "watchlist") {
      std::string home = env_or("HOME", "");
      // the feeds registry (etc/feeds.json): the broker account disabled = not used: no gate, no key read, no call
      std::string off;
      if(!data::feed_enabled(data, "broker", "webull", &off)) {   // no-feeds-ok: a registry id (etc/feeds.json), no host
        std::cout << "watch list push: not used: broker/webull is disabled in etc/feeds.json (" << off << "); no call\n";   // no-feeds-ok
        return 0;
      }
      std::vector<std::string> args(argv + 3, argv + argc);
      return brokerapi::watchlist_command(args, env_or("OSA_REPO", OSA_BUILD_REPO_DIR), data, env_or("OSA_DATA", home + "/osa_data"), now,
                                          std::cout, std::cerr);
    }
    if(sub == "status") {
      bool h = halt_on(data, &why);
      std::cout << (h ? "HALT on: " + why : std::string("HALT off")) << "\n";
      brokerapi::NetworkSwitch net = brokerapi::load_broker_network(osa::repo_dir(), data);
      std::cout << (net.enabled ? "broker network on: " + net.why : net.why) << " (" << brokerapi::https_library_version() << ")\n";
      return 0;
    }
  }
  if(cmd == "ai" && argc >= 5 && std::string(argv[2]) == "memory") {
    // osa ai memory versions CORE | show CORE | review CORE | rollback CORE VERSION | seed CORE (docs/ai_cores.md "Memory")
    std::string home = env_or("HOME", "");
    std::string prod_root = env_or("OSA_PROD_DATA", home + "/osa_prod_data"), sub = argv[3], core = argv[4];
    CoreConfig cfg;
    std::vector<std::string> errs;
    MemoryCaps caps;   // the core's caps when its core.json loads (the data root's, else the repo's)
    if(load_core_file(prod_root + "/cores/" + core + "/core.json", cfg, errs) ||
       load_core_file(osa::repo_dir() + "/cores/" + core + "/core.json", cfg, errs))
      caps = memory_caps(cfg.ai);
    std::string folder = ai_memory_folder(prod_root, core);
    if(sub == "review" && argc == 5) {   // A490
      if(cfg.name != core || cfg.model != ModelType::HoldAi || !cfg.ai.memory) {
        std::cerr << "osa ai memory review: " << core << " is not a TAM or FAM AI core with its memory on\n";
        return 1;
      }
      std::string why;
      if(!atomic_write(review_again_path(prod_root, core), J{{"asked", static_cast<Ts>(std::time(nullptr))}}.dump() + "\n", &why)) {
        std::cerr << "refused: " << why << "\n";
        return 1;
      }
      std::cout << "asked: the manager reviews " << core << "'s last day again on its next cycle, when no trading day is open; the new notes are a "
                   "new version (osa ai memory versions " << core << ")\n";
      return 0;
    }
    if(sub == "seed") {
      // osa ai memory seed CORE [--from OSA_DATA] [--dry-run] [--again] (A29, D48): the old OSA's playbook, notes, setups and lessons of
      // the core's osa_core, read only, saved as a new dated version (source "old_osa seed") within the caps
      std::string from = env_or("OSA_DATA", home + "/osa_data");
      bool dry = false, again = false;
      for(int i = 5; i < argc; i++) {
        std::string k = argv[i];
        if(k == "--dry-run") dry = true;
        else if(k == "--again") again = true;
        else if(k == "--from" && i + 1 < argc) from = argv[++i];
        else return usage();
      }
      if(cfg.name != core || cfg.model != ModelType::AiTrader) {
        std::cerr << "osa ai memory seed: " << core << " is not an AI core with a core.json (data root or repo)\n";
        return 1;
      }
      std::error_code ec;
      std::string rf = std::filesystem::weakly_canonical(from, ec).string(), rv = std::filesystem::weakly_canonical(prod_root, ec).string();
      if(!rf.empty() && !rv.empty() && (rf == rv || rv.rfind(rf + "/", 0) == 0)) {
        std::cerr << "osa ai memory seed: the data root " << prod_root << " is inside the old OSA root " << from << " (read only)\n";
        return 1;
      }
      // the backend store.json names (A60: files or the OODB); a dry run opens it read only (nothing made or written)
      std::vector<std::string> mnotes;
      std::unique_ptr<AiMemory> mp = open_ai_memory(prod_root, core, caps, dry, &mnotes);
      for(const std::string &n : mnotes) std::cerr << n << "\n";
      AiMemory &mem = *mp;
      // D48: the seed runs once, at the takeover; a second seed only with --again (the AI's own reviews since then
      // would be mixed with the old OSA's notes again)
      std::string seeded;
      for(const MemoryVersion &v : mem.versions())
        if(v.source == "old_osa seed") seeded = v.id;
      if(!seeded.empty() && !again) {
        std::cerr << "osa ai memory seed: " << core << " was seeded already (version " << seeded
                  << "); the seed runs once, at the takeover. Use --again to seed it again.\n";
        return 1;
      }
      std::string day = cal::iso(cal::to_et(static_cast<Ts>(std::time(nullptr))).date);
      MemorySeed seed = build_old_osa_seed(from, cfg.osa_core, caps, day, mem.notes());
      for(const J &src : seed.sources)
        std::cout << (src.value("used", false) ? "import  " : "skip    ") << src.value("path", "") << "  (" << src.value("bytes", 0L)
                  << " B, " << src.value("what", "") << (src.contains("note") ? "; " + src.value("note", "") : "") << ")\n";
      if(seed.notes.empty()) {
        std::cout << "nothing to import: " << seed.why << "\n";
        return 1;
      }
      std::cout << "new version: notes " << seed.notes.size() << " B of " << caps.max_notes_bytes << ", setups "
                << seed.setups_text.size() << " B of " << caps.max_setups_bytes << ", lessons " << seed.lessons_used << " of "
                << seed.lessons_found << ", source \"old_osa seed\", day " << day << "\n";
      if(dry) {
        std::cout << "dry run: nothing written (" << folder << ")\n";
        return 0;
      }
      if(seed.notes == mem.notes() && (seed.setups_text.empty() || J::parse(seed.setups_text) == mem.setups())) {
        std::cout << "unchanged: the current version already holds this seed\n";
        return 0;
      }
      std::string id, why;
      if(!mem.write_notes_version(day, seed.notes, seed.setups_text.empty() ? (mem.setups().is_null() ? "" : mem.setups().dump(1)) : seed.setups_text,
                                  "old_osa seed", static_cast<Ts>(std::time(nullptr)), id, &why)) {
        std::cerr << "refused: " << why << "\n";
        return 1;
      }
      std::cout << "saved version " << id << " (current) in " << folder << "\n";
      return 0;
    }
    if(!std::filesystem::exists(folder) && !std::filesystem::exists(ai_memory_db_path(prod_root, core))) {
      std::cerr << "no AI memory for " << core << " (" << folder << ")\n";
      return 1;
    }
    bool write = sub == "rollback" || sub == "edit";
    std::vector<std::string> mnotes;
    std::unique_ptr<AiMemory> mp = open_ai_memory(prod_root, core, caps, !write, &mnotes);
    for(const std::string &n : mnotes) std::cerr << n << "\n";
    AiMemory &mem = *mp;
    if(sub == "versions" && argc == 5) {
      std::string cur = mem.current_version();
      for(const MemoryVersion &v : mem.versions())
        std::cout << (v.id == cur ? "* " : "  ") << v.id << "  " << v.saved << "  " << v.source << "  notes " << v.notes_bytes
                  << " B, setups " << v.setups_bytes << " B" << (v.note.empty() ? "" : "  (" + v.note + ")") << "\n";
      return 0;
    }
    if(sub == "show" && argc == 5) {
      std::cout << mem.read_context(10).dump(1) << "\n";
      return 0;
    }
    if(sub == "show" && argc == 6 && std::string(argv[5]) == "--notes") {   // A286: the current notes text, as saved
      std::cout << mem.notes();
      if(!mem.notes().empty() && mem.notes().back() != '\n') std::cout << "\n";
      std::cerr << "version " << (mem.current_version().empty() ? std::string("none") : mem.current_version()) << "\n";
      return 0;
    }
    if(sub == "edit" && argc == 7 && std::string(argv[5]) == "--notes") {
      // A286 (owner 12/23): the owner replaces the core's notes; a new version, source "owner" (the older ones stay:
      // versions, rollback). While the manager holds the memory (OODB writer claim) the edit is queued and the manager
      // saves it on its next cycle; the next AI decision reads it (no restart)
      if(cfg.name != core || cfg.model != ModelType::AiTrader) {
        std::cerr << "osa ai memory edit: " << core << " is not a SIP AI core with a core.json (data root or repo)\n";
        return 1;
      }
      std::string text;
      if(!read_text(argv[6], text)) {
        std::cerr << "osa ai memory edit: cannot read " << argv[6] << "\n";
        return 1;
      }
      std::string bad = check_owner_notes(text, caps);
      if(!bad.empty()) {
        std::cerr << "refused: " << bad << "\n";
        return 1;
      }
      Ts now = static_cast<Ts>(std::time(nullptr));
      auto *db = dynamic_cast<OodbAiMemory *>(&mem);
      std::string id, why;
      if(db && !db->writer()) {   // the running manager is the writer: queue it
        if(!queue_owner_notes(prod_root, core, text, now, &why)) {
          std::cerr << "refused: " << why << "\n";
          return 1;
        }
        std::cout << "queued: the manager holds " << core << "'s memory; it saves the new notes (" << text.size()
                  << " B) as a version, source owner, on its next cycle (" << owner_edits_dir(prod_root, core) << ")\n";
        return 0;
      }
      if(!save_owner_notes(mem, text, now, id, &why)) {
        std::cerr << "refused: " << why << "\n";
        return 1;
      }
      std::cout << "saved version " << id << " (current, source owner, " << text.size() << " B); the older versions stay (osa ai memory versions "
                << core << ")\n";
      return 0;
    }
    if(sub == "rollback" && argc == 6) {
      audit::install_default(prod_root);
      std::string why;
      if(!mem.rollback(argv[5], static_cast<Ts>(std::time(nullptr)), &why)) {
        std::cerr << "refused: " << why << "\n";
        return 1;
      }
      std::cout << "current: " << mem.current_version() << " (a copy of " << argv[5] << ")\n";
      return 0;
    }
    return usage();
  }
  if(cmd == "level2" && argc == 5 && std::string(argv[2]) == "label" && std::string(argv[3]) == "--day") {   // docs/level2.md
    cal::Date d;
    if(!cal::parse_date(argv[4], d)) return usage();
    std::string home = std::getenv("HOME") ? std::getenv("HOME") : "";
    const char *prod_root = std::getenv("OSA_PROD_DATA"), *od = std::getenv("OSA_DATA");
    std::string prod_data = prod_root ? prod_root : home + "/osa_prod_data", osa_data = od ? od : home + "/osa_data";
    Level2LabelStats st;
    std::string why;
    int n = level2_label_day(prod_data, osa_data, d, st, why);
    if(n < 0) {
      std::cerr << "osa level2 label: " << why << "\n";
      return 1;
    }
    std::cout << "level2 label " << argv[4] << ": " << st.reads << " reads, " << st.labeled << " with a price, " << st.with_30
              << " with 30 min, " << st.with_60 << " with 60 min -> " << level2_labeled_path(prod_data, d) << "\n";
    return 0;
  }
  if(cmd == "calendar" && argc == 4 && std::string(argv[2]) == "is-trading-day") {   // exit 0 yes, 1 no, 64 bad day
    std::string d = argv[3];
    cal::Date dt;
    if(!cal::parse_date(d, dt)) return usage();
    bool t = cal::is_trading_day(dt);
    std::cout << d << (t ? " is a trading day" : " is not a trading day") << "\n";
    return t ? 0 : 1;
  }
  if(cmd == "export") return argc >= 3 && std::string(argv[2]) == "site" ? export_site(argc, argv) : usage();
  if(cmd == "help") {
    cli::print(std::cout, "osa", kCommands);
    return 0;
  }
  if(cmd == "check" && argc >= 3 && std::string(argv[2]) == "--contracts") {
    // the files OTT / OOA read from OSA: missing or older than the reader's limit (read only)
    // default: the handed-over output root (etc/output_root.json) once the takeover set it, else the old OSA's data root
    // (where the readers read until then)
    std::string root = argc >= 4 ? argv[3] : "";
    if(root.empty()) {
      std::string prod_root = env_or("OSA_PROD_DATA", env_or("HOME", "") + "/osa_prod_data");
      OutputRoot out = read_output_root(prod_root);
      root = out.handed_over ? out.root : env_or("OSA_DATA", env_or("HOME", "") + "/osa_data");
    }
    std::vector<std::string> bad = contract_file_problems(root, static_cast<Ts>(time(nullptr)));
    for(const auto &b : bad) std::cout << b << "\n";
    if(bad.empty()) std::cout << "ok: " << contract_files().size() << " contract files present and fresh under " << root << "\n";
    return bad.empty() ? 0 : 1;
  }
  if(cmd == "check" && argc == 3) {
    CoreConfig cfg;
    std::vector<std::string> errs;
    if(!load_core_file(argv[2], cfg, errs)) {
      for(const auto &e : errs) std::cout << "refused: " << e << "\n";
      return 1;
    }
    std::cout << "ok: " << cfg.name << " (" << model_name(cfg.model) << ", "
              << run_mode_name(cfg.run_mode) << ")\n";
    return 0;
  }
  if(cmd == "cores" && argc == 3) {
    CoreHost host(argv[2], false);   // a look only: no config journal or status written
    for(const auto &c : host.rescan()) std::cout << c.core << ": " << c.action << (c.detail.empty() ? "" : " - " + c.detail) << "\n";
    std::cout << "production: " << host.production() << "\n";
    return 0;
  }
  if(cmd == "regime" && argc >= 3) {
    // the market regime for a day (from the old OSA's feed files, closes before the day); --keep writes it to
    // $OSA_PROD_DATA/regime/<day>.json as the manager does
    cal::Date day;
    if(!cal::parse_date(argv[2], day)) return usage();
    bool keep = argc >= 4 && std::string(argv[3]) == "--keep";
    std::string home = env_or("HOME", "");
    Regime r = market_regime(env_or("OSA_DATA", home + "/osa_data"), keep ? env_or("OSA_PROD_DATA", home + "/osa_prod_data") : "", day);
    std::cout << r.to_json().dump(1) << "\n";
    return r.label == RegimeLabel::Unknown ? 1 : 0;
  }
  if(cmd == "daily" && argc >= 3) {
    // the daily stats (ATR(14), prior high/low/close) before a day, for the symbols named (all when none)
    cal::Date day;
    if(!cal::parse_date(argv[2], day)) return usage();
    std::string home = env_or("HOME", "");
    std::map<std::string, DailyStats> all = daily_stats(env_or("OSA_DATA", home + "/osa_data"), "", day), pick;
    for(int i = 3; i < argc; i++)
      if(all.count(argv[i])) pick[argv[i]] = all[argv[i]];
    std::cout << daily_stats_json(argc > 3 ? pick : all).dump(1) << "\n";
    return 0;
  }
  if(cmd == "replay" && argc >= 3 && std::string(argv[2]) == "day") return replay_day_cmd(argc, argv);
  if(cmd == "replay") {
    std::map<std::string, std::string> a;
    bool recorded = false;
    for(int i = 2; i < argc; i++) {
      std::string k = argv[i];
      if(k == "--recorded") recorded = true;
      else if(k.rfind("--", 0) == 0 && i + 1 < argc) a[k.substr(2)] = argv[++i];
      else return usage();
    }
    if(!a.count("core") || !a.count("fixture") || !a.count("day")) return usage();
    CoreConfig cfg;
    std::vector<std::string> errs;
    if(!load_core_file(a["core"], cfg, errs)) {
      for(const auto &e : errs) std::cout << "refused: " << e << "\n";
      return 1;
    }
    if(recorded) cfg.ai.backend = AiBackend::Recorded;
    cal::Date day;
    if(!cal::parse_date(a["day"], day)) return usage();
    FixtureSource src(a["fixture"]);
    DaySummary s = run_day(cfg, src, day, a.count("out") ? a["out"] : "", a.count("prompts") ? a["prompts"] : "");
    std::cout << s.to_json().dump(1) << "\n";
    return 0;
  }
  return usage();
}
