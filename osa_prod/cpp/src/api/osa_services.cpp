// SPDX-License-Identifier: GPL-3.0-or-later
// osa_services: the osa_prod data services (docs/port_inventory.md). Every command runs once and exits; every job that
// calls it is in etc/jobs.json, disabled until the owner's takeover. Built so far:
//   osa_services news ...        the news service (cpp/src/data/news, docs/news_service.md)
//   osa_services market ...      the market data service (cpp/src/data/market, docs/market_data.md)
//   osa_services sip ...         the SIP plan producer (cpp/src/data/sip, docs/sip_plan.md)
//   osa_services hold ...        the TAM / FAM plan runs (cpp/src/data/hold, docs/hold_plans.md)
//   osa_services lists ...       the list builders (cpp/src/data/lists, docs/lists.md)
//   osa_services providers ...   the provider chains (cpp/src/data/provider_chain.h, docs/data_providers.md):
//     show    the chain of each data type (etc/providers.json, checked) and the feeds owner
//     check   the readiness count: each service's status.json as PASS / WARN / FAIL / HELD / NONE; exit 1 on a FAIL
//     check --probe   one small read-only live call per feed (cpp/src/data/probe/feed_probe.h, job feed_probe)
#include "repo_dir.h"
#include <cstring>
#include <string>
#include <iostream>

#include "cli_table.h"
#include "feed_probe.h"
#include "hold_cli.h"
#include "json_io.h"
#include "lists_cli.h"
#include "market_cli.h"
#include "news_cli.h"
#include "feeds_registry.h"
#include "provider_chain.h"
#include "sip_cli.h"
#include "sip_gather.h"

namespace {
// the checkout read (A212: $OSA_REPO, this program's checkout, the build path), once per run
const char *repo_c() { static const std::string r = osa::repo_dir(); return r.c_str(); }
int providers_main(int argc, char **argv) {
  using namespace osa::data;
  std::string cmd = argc >= 1 ? argv[0] : "";
  std::string prod_root = osa::data_root();
  if(cmd == "show") {
    ProvidersConfig cfg;
    std::vector<std::string> errs;
    std::string path = providers_path(prod_root, repo_c());
    if(!load_providers_file(path, cfg, errs)) {
      std::cerr << path << " refused:\n";
      for(auto &e : errs) std::cerr << "  " << e << "\n";
      return 1;
    }
    std::cout << "providers: " << path << "\n";
    if(!prod_root.empty()) {
      FeedsOwner o = read_feeds_owner(prod_root);
      std::cout << "feeds owner: " << o.owner << (o.from_file ? "" : " (default: no etc/feeds_owner.json)")
                << (o.error.empty() ? "" : " " + o.error) << "\n";
    }
    FeedsRegistry reg = feeds_now(prod_root, repo_c());   // etc/feeds.json: a disabled provider is marked, never asked
    std::cout << "feeds registry: " << (reg.error().empty() ? "ok" : reg.error()) << "\n";
    for(const auto &name : service_names()) {
      const ChainConfig &c = cfg.services[name];
      std::string stack = feed_stack_of(name);
      auto off = [&](const std::string &n) { return reg.enabled(stack, n) ? "" : " DISABLED"; };
      std::cout << name << ":";
      for(const auto &p : c.chain) std::cout << " " << p.name << (p.paid ? "(paid)" : "(free)") << off(p.name);
      if(!c.supplements.empty()) {
        std::cout << "  + always:";
        for(const auto &s : c.supplements) std::cout << " " << s << off(s);
      }
      std::cout << "\n";
    }
    for(const auto &g : paid_gaps(cfg, reg)) std::cout << "FAIL: " << g.text() << "\n";
    return 0;
  }
  if(cmd == "check" && argc >= 2 && std::strcmp(argv[1], "--probe") == 0)
    return osa::probe::probe_main(argc - 1, argv + 1, prod_root, repo_c());
  if(cmd == "check") {
    if(prod_root.empty()) {
      std::cerr << "osa_services providers: $OSA_PROD_DATA is not set\n";
      return 2;
    }
    int n[6] = {0, 0, 0, 0, 0, 0};
    for(const auto &r : read_service_rows(prod_root)) {
      n[static_cast<int>(r.level)]++;
      std::cout << "  " << level_name(r.level) << "  " << row_text(r) << "\n";
    }
    std::cout << "providers: " << n[0] << " PASS, " << n[1] << " WARN, " << n[2] << " FAIL, " << n[3] << " HELD, " << n[4]
              << " NONE" << (n[5] ? ", " + std::to_string(n[5]) + " DISABLED" : std::string()) << "\n";
    return n[2] ? 1 : 0;
  }
  std::cerr << "usage: osa_services providers show|check [--probe] (docs/data_providers.md)\n";
  return 64;
}
}  // namespace

// every command osa_services runs: `osa_services help` and the usage text print this table, and main() refuses a command
// whose first two words are not in it (cli_table.h; CTest cli_help checks every dispatched word is here)
const osa::cli::Command kCommands[] = {
    {"news poll", "--source NAME --live [--watch FILE] [--once | --for SEC] | --chain --live [--watch FILE]", "one news poll (docs/news_service.md)"},
    {"news check", "[--staging DIR] [--watch FILE]", "the news service's checks, the watch list and the 90 day item retention"},
    {"news watch", "", "build the news watch list now (news/watch_input.json)"},
    {"news sec-tickers", "--live [--max-age-hours H] [--force]", "refresh the SEC ticker table news/sec/company_tickers.json"},
    {"news status", "", "each source's status and the chain"},
    {"news replay", "--recorded DIR [--enable all|a,b] [--staging DIR]", "a recorded poll, no network"},
    {"news view", "SYMBOL [--hours H]", "a symbol's recent items"},
    {"news hot", "minute|boats|runners [--live] [--now T]", "the news/hot files OTT reads (docs/news_service.md)"},
    {"news hot list", "--live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]", "the news hot list from osa_prod's news store (A155, docs/news_service.md)"},
    {"news backcheck", "--from T --to T [--live | --recorded DIR] [--sources a,b] [--volume-vs DAY] [--json]",
     "ask every source again for a window: the news_reliable gate"},
    {"news event", "--text \"what happened\" [--symbols A,B] [--kind K]", "put an event on the news bus: the AI day cores are asked at once (docs/news_service.md)"},
    {"news stream", "--live", "the live news stream, a service of the manager (docs/news_service.md)"},
    {"news feed", "[options as osa_news.sh feed]", "the news feed OTT and OOA read (automate/osa_news.sh feed)"},
    {"news calendar", "[fetch|set|show] ... (--help)", "the economic and earnings calendar (docs/news_service.md \"The calendar\")"},
    {"news facts", "[--live] [--out DIR] ... (--help)", "the nightly facts cache (docs/news_service.md \"The facts cache\")"},
    {"market feed", "--live [--once] [--symbols A,B]", "the market feed (docs/market_data.md)"},
    {"market quotes", "--live", "the SIP quote poller"},
    {"market history", "--live --model tam|fam --start-1d DAY [--start-60m DAY] (--symbols A,B | --symbols-file F) [--out FILE]",
     "the TAM / FAM bar history"},
    {"market info-table", "--live", "the info table refresh"},
    {"market screener", "--live", "the screener chain: the Finviz Elite tables, the universe file"},
    {"market fundamentals", "--live [--symbols A,B]", "the fundamentals chain: the profile table, inputs.json"},
    {"market fam-fundamentals", "--live [--symbols A,B] [--no-pool] [--max-age-h H]",
     "the FAM company fundamentals cache (var/osa_fam/fundamentals)"},
    {"market gainers", "--live", "the gainers scan (alpaca_scan.json, alpaca_gainers.json)"},
    {"market snapshots", "--live --feed sip|boats [--symbols A,B]", "the live quote snapshots for the news hot path"},
    {"market tam-report", "--live [--symbols A,B] [--profiles DIR] [--extra FILE,FILE] [--ooa-data DIR]",
     "the TAM report (all_stocks/: bars, options, summary CSVs, each stock's pages and charts, the summary page)"},
    {"market replay", "feed|quotes|history|info-table|screener|fundamentals|fam-fundamentals|gainers|snapshots|tam-report|splits|runners|hourly-bars --recorded DIR --now EPOCH [...]",
     "a recorded run, no network"},
    {"market splits", "--live", "the splits and cash dividends around now of the hold models' stocks and the held ones"},
    {"market runners", "--live [--core NAME]", "the runner_shorts core's list of the day with its borrow quotes (docs/edge_cores.md)"},
    {"market hour-marks", "[--snapshots DIR]", "the whole market's day volume at each hour, from the live snapshots (no request)"},
    {"market hourly-bars", "--live [--days N] [--top N] [--snapshots DIR] [--assets FILE]", "the half hour bar store of the common stocks (outside the session)"},
    {"market hv-picks", "--live", "the hourly volume picks of the newest half hour (sel_universe hourly_volume)"},
    {"market tech-bars", "--live [--symbols A,B] [--lists-root DIR] [--max N]", "the technical entry checks' bars before the day of each new stock of the day's lists (docs/tech_checks.md)"},
    {"market hv-picks-check", "--day DAY --at HHMM[,HHMM] --prior-close FILE [--assets FILE]", "the hourly volume picks of a stored day from the bar store alone (no request)"},
    {"market status", "", "the market services' status"},
    {"market keys", "", "the key store record names the sources need (never a value)"},
    {"sip gather", "[--live] [--run] [--charts] [--no-pool] [--now UTC_SECONDS] [--core NAME] [--settings FILE] [--out DIR] [--recorded DIR]",
     "the SIP run inputs (screens, daily and intraday bars, profiles, news) into the output root's driver folder; --run: the plan"},
    {"sip run", "(--inputs DIR | --latest) [--core NAME] [--data DIR] [--work DIR] [--corrections FILE] [--no-archive] [--charts]",
     "the SIP plan producer (docs/sip_plan.md)"},
    {"sip cores", "(--inputs DIR | --latest) [--data DIR] [--force] [--dry-run] [--now UTC_SECONDS]",
     "each core's own SIP lists (cores/<osa_core>/screeners/sip/reports) from one production run, no fetch (docs/sip_plan.md)"},
    {"sip compare", "--expected FILE --got FILE", "two plan CSVs, same or the first difference"},
    {"sip one-entry", "--in FILE --out FILE", "a list the old OSA published, in the one-entry form (the website preview; never under the old OSA's data)"},
    {"sip pages", "--from DIR --out DIR [--one-entry] [--regime FILE]",
     "the site pages from lists already published under DIR (the website preview, docs/sip_pages.md; never under the old OSA's data)"},
    {"sip charts prune", "[--core NAME] [--data DIR] [--days N] [--dry-run] [--now UTC_SECONDS]", "the SIP chart retention rule (docs/sip_charts.md)"},
    {"sip validate", "[--close] [--day D] [--data DIR]", "outcomes of the day, then the SIP confidence files (docs/sip_confidence.md)"},
    {"sip session_scores", "[--day D] [--data DIR]", "outcomes of today (+3 days), then the session scores"},
    {"sip outcomes", "[--day D] [--now UTC] [--data DIR] [--bars DIR] [--out DIR]", "the plan outcome records of a day"},
    {"sip confidence", "[--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now UTC]", "the confidence files from the outcome store"},
    {"sip seed-outcomes", "[--osa-data DIR] [--out DIR]", "seed the outcome store from the old OSA's records (read only; once, at takeover)"},
    {"sip confidence-compare", "[--osa-data DIR]", "old_osa's recorded scores next to osa_prod's (writes nothing)"},
    {"sip fast-gainers", "[--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F] [--now UTC_SECONDS]",
     "the fast gainers pass"},
    {"hold tam|fam compare|promote", "CORE [--apply] [--force]",
     "a test core next to the main one, and its parameters made the main ones (shown only without --apply; docs/hold_plans.md)"},
    {"hold tam|fam run|follow|watchlists",
     "[--core NAME] [--now ISO] [--bars FILE] [--hot FILE|none] [--params FILE] [--osa-data DIR] [--core-in DIR] [--out DIR] "
     "[--user NAME] [--no-watchlists] [--log FILE] [TICKER ...]",
     "the TAM / FAM plan runs (docs/hold_plans.md)"},
    {"lists build", "etf|premium|asset_names [--bars FILE] [--answers DIR] [--live] [--now EPOCH] [--staging DIR] [--osa-data DIR]",
     "a list builder (docs/lists.md)"},
    {"lists show", "LIST [--staging DIR]", "a built list"},
    {"lists status", "", "the list builders' status"},
    {"lists picks add|remove|list|expire",
     "TICKER [--reason TEXT] [--expires day|pre|regular|post|ISO] [--size-factor F] [--sessions pre,regular,post] [--priority N] "
     "[--side long|short] [--id ID] [--all] [--user NAME] [--json] [--staging DIR] [--now ISO]",
     "the hand picks"},
    {"lists night build|show",
     "[--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force] [--staging DIR] [--osa-data DIR]",
     "the overnight list"},
    {"providers show", "", "each data type's chain and the feeds owner (docs/data_providers.md)"},
    {"providers check", "[--probe [--symbol S] [--now UTC_SECONDS]]",
     "each service's status as PASS / WARN / FAIL / HELD / NONE / DISABLED (etc/feeds.json); --probe: one live read per feed (var/ready/feed_probe_<day>.json); exit 1 on a FAIL"},
    {"repo-dir", "", "the checkout this program reads cores/ and etc/ from, and why (env | program | build; A212)"},
    {"help", "", "this list"},
};

int main(int argc, char **argv) {
  if(argc < 2 || !osa::cli::find(kCommands, argc, argv)) {
    osa::cli::print(std::cerr, "osa_services", kCommands, "usage:\n");
    return 64;
  }
  std::string group = argv[1];
  if(group == "repo-dir") { std::string from, r = osa::repo_dir(&from); std::cout << r << " " << from << "\n"; return 0; }
  if(group == "help") {
    osa::cli::print(std::cout, "osa_services", kCommands);
    return 0;
  }
  if(group == "news") return osa::news::news_main(argc - 2, argv + 2, repo_c());
  if(group == "hold") return osa::hdata::hold_main(argc - 2, argv + 2, repo_c());
  if(group == "sip" && argc > 2 && std::strcmp(argv[2], "gather") == 0)
    return osa::market::gather::sip_gather_main(argc - 3, argv + 3, repo_c());
  if(group == "sip") return osa::sip::sip_main(argc - 2, argv + 2, repo_c());
  if(group == "market") return osa::market::market_main(argc - 2, argv + 2, repo_c());
  if(group == "lists") return osa::lists::lists_main(argc - 2, argv + 2, repo_c());
  if(group == "providers") return providers_main(argc - 2, argv + 2);
  return 64;   // in the table but not dispatched: cli_help fails on this
}
