// SPDX-License-Identifier: GPL-3.0-or-later
// sip_gather_cli.cpp: `osa_services sip gather` (sip_gather.h; docs/sip_plan.md "The run inputs")
#include <algorithm>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <map>
#include <memory>
#include <set>
#include <thread>

#include "alerts.h"
#include "chart_retention.h"

#include "json_io.h"
#include "market_fetch.h"
#include "market_hourly.h"
#include "market_screener.h"
#include "market_yahoo.h"
#include "news_fetch_live.h"
#include "news_keys.h"
#include "output_root.h"
#include "provider_chain.h"
#include "rate_limit.h"
#include "screeners.h"
#include "sip_gather.h"
#include "sip_movers_check.h"
#include "sip_picks_feed.h"
#include "sip_py_json.h"
#include "sip_run.h"
#include "sources/sources.h"

namespace fs = std::filesystem;

namespace osa::market::gather {

namespace {
int usage() {
  std::cerr << "usage: osa_services sip gather [--live] [--run] [--charts] [--no-pool] [--now UTC_SECONDS] [--core NAME] [--settings FILE]\n"
               "                            [--out DIR] [--recorded DIR]      (docs/sip_plan.md)\n";
  return 64;
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
bool main_core(const std::string &c) { return c.empty() || c == "main" || c == "public"; }
}  // namespace

int sip_gather_main(int argc, char **argv, const char *repo_dir) {
  std::map<std::string, std::string> opt;
  for(int i = 0; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--live" || a == "--run" || a == "--charts" || a == "--no-pool") opt[a] = "1";
    else if(a.rfind("--", 0) == 0 && i + 1 < argc) opt[a] = argv[++i];
    else return usage();
  }
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services sip gather: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  std::string jobs = prod_root + "/etc/jobs.json";
  if(!fs::exists(jobs)) jobs = std::string(repo_dir) + "/etc/jobs.json";
  std::string core = opt.count("--core") ? opt["--core"] : "";
  std::string out_root = opt.count("--out") ? opt["--out"] : read_output_root(prod_root).root;
  std::string osa = env("OSA_DATA"), home = env("HOME");
  if(!output_allowed(prod_root, out_root, osa) || (!home.empty() && !output_allowed(prod_root, out_root, home + "/osa_data"))) {
    std::cerr << "osa_services sip gather: refused: " << out_root << " is the old OSA's data root (osa_prod writes staging until the takeover)\n";
    return 2;
  }
  std::string data = out_root + (main_core(core) ? std::string() : "/cores/" + core);
  Ts now = opt.count("--now") ? static_cast<Ts>(std::atoll(opt["--now"].c_str())) : static_cast<Ts>(std::time(nullptr));

  // the settings: --settings, else $OSA_PROD_DATA/etc/sip_gather.json, else the repo's etc/sip_gather.json
  std::string sfile = opt.count("--settings") ? opt["--settings"] : prod_root + "/etc/sip_gather.json";
  if(!opt.count("--settings") && !fs::exists(sfile)) sfile = std::string(repo_dir) + "/etc/sip_gather.json";
  std::string text;
  OJ st = read_text(sfile, text) ? OJ::parse(text, nullptr, false) : OJ();
  if(!st.is_object()) {
    std::cerr << "osa_services sip gather: cannot read the settings " << sfile << "\n";
    return 2;
  }
  st.erase("_comment");
  Roots roots{out_root, osa, prod_root};
  // the effective lists (osa_prod's list builders write them under the output root; the old OSA's until the takeover)
  for(const char *n : {"etf_effective", "premium_effective"})
    st[n] = effective_record(roots.first(std::string("var/osa_sip_run_cpp/") + n + ".json"), now);

  // the fetcher: recorded answers (a replay), else the live fetcher under the feeds-owner guard
  RecordedFetcher recorded;
  news::DisabledFetcher disabled;
  news::LiveKeys keys(prod_root, repo_dir);
  news::CurlFetcher curl(keys, 60, "osa_market/1.0");
  std::unique_ptr<data::RateGate> rate;
  news::Fetcher *f = &disabled;
  bool replay = opt.count("--recorded") > 0;
  if(replay) {
    std::string why;
    if(!recorded.load(opt["--recorded"], &why)) {
      std::cerr << "--recorded needs a DIR with index.tsv: " << why << "\n";
      return 64;
    }
    f = &recorded;
  } else {
    std::string why;
    if(!live_allowed(prod_root, jobs, "sip_gather", opt.count("--live") > 0, why)) {
      std::cerr << "sip gather is disabled: " << why << "\n";
      return 2;
    }
    curl.set_cookie_file(prod_root + "/var/yahoo/cookies.txt");   // its folder is made on use (CurlFetcher::set_cookie_file)
    rate = data::live_rate_gate(curl, prod_root, repo_dir);   // the shared provider rate limits (data/rate_limit.h)
    f = rate.get();
  }
  YahooGate gate(*f, YahooLimits{}, replay ? std::function<void(double)>() : [](double s) {
    std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(s * 1000)));
  });
  f = &gate;
  data::ProvidersConfig pcfg;
  std::vector<std::string> perrs;
  if(!data::load_providers_file(data::providers_path(prod_root, repo_dir), pcfg, perrs)) {
    std::cerr << "etc/providers.json refused\n";
    return 2;
  }
  auto chain_of = [&](const std::string &type, const std::string &service) {
    data::ChainConfig c = pcfg.services[type];
    c.service = service;
    return c;
  };
  RunClock clock = run_clock(now);
  std::string dir = data + "/var/osa_sip_run_cpp/driver/" + clock.stamp;
  screens::Settings S{st};

  // 1. the screens: the screener chain (finviz_elite paid, yfinance_screens day_gainers the backup)
  OJ scan;
  {
    std::string p = out_root + "/var/osa_sip/scan/alpaca_scan.json", t;
    std::error_code ec;
    auto mt = fs::last_write_time(p, ec);
    bool fresh = !ec && (replay || std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - mt).count() <= 600);
    if(fresh && read_text(p, t)) scan = OJ::parse(t, nullptr, false);
    if(scan.is_discarded()) scan = OJ();
  }
  std::string table_dir = roots.first("var/stock_market_data");
  ExportTally etally;
  ExportRetry eretry;   // the old OSA's finviz_retries / finviz_retry_wait for a non-429 failure (a 429 is the gate's)
  if(!replay) {
    eretry.retries = static_cast<int>(S.num("finviz_retries", 3));
    eretry.wait_sec = S.num("finviz_retry_wait", 60.0);
    eretry.deadline = data::job_deadline();
  }
  screens::Exporter ex = finviz_exporter(*f, etally, eretry);
  Screens sc;
  bool have = false;
  std::string partial;   // a usable partial Finviz answer: the failed exports (a WARN, not a fallback)
  data::ProviderChain schain(chain_of("screener", "sip_screens"), prod_root);
  // the owner 12/23, one active screener (core/screeners.h): this stage's exports and Yahoo screens are the rules
  // screener's own requests; they are sent only while the rules screener holds the lease. With an AI screener in use
  // the stage sends nothing: the universe is the saved tables' rows (data, market_screener) for the AI's picks
  std::string lease_why;
  bool rules_lease = replay || screener_lease(repo_dir, prod_root, "rules", now, &lease_why);
  ScreenResult ai_screen;
  bool ai_screened = false;
  if(!rules_lease) {
    ActiveScreener act = active_screener(load_screeners(repo_dir, prod_root), prod_root, now);
    std::string rwhy;
    ai_screened = act.name != "rules" && read_screen(prod_root, act.name, ai_screen, &rwhy);
    sc = compose_screens(S, clock.phase, nullptr, nullptr, table_dir, out_root, now, scan);
    have = true;
    sc.log.push_back("screens: no screener request (" + lease_why + ")");
    if(ai_screened) {
      std::set<std::string> picked;
      for(const ScreenPick &k : ai_screen.picks) picked.insert(k.symbol);
      auto keep = [&](screens::DFrame &fr) {
        std::vector<OJ> rows;
        for(OJ &r : fr.rows)
          if(picked.count(screens::cstr(r, "Ticker"))) rows.push_back(std::move(r));
        fr.rows.swap(rows);
      };
      size_t had = sc.universe.rows.size();
      keep(sc.universe);
      keep(sc.gainers);
      sc.log.push_back("screens: " + ai_screen.screener + "'s screen of " + ai_screen.time + ": " + std::to_string(ai_screen.picks.size()) +
                       " picks, " + std::to_string(sc.universe.rows.size()) + " of them in the saved tables (of " + std::to_string(had) +
                       " rows); a pick not in them is not scored (no table row)");
    }
  }
  data::CycleReport scyc = !rules_lease ? data::CycleReport{} : schain.run(now, [&](const data::ProviderSpec &p) -> data::Attempt {
    if(p.name == "finviz_elite") {
      Screens s = compose_screens(S, clock.phase, &ex, nullptr, table_dir, out_root, now, scan);
      bool usable = screens_usable(s);
      if(!have || usable) {
        sc = s;
        have = true;
      }
      // the old OSA's rule: a failed table is logged and the run goes on; a partial answer is the answer (not a
      // fallback, no chain rest). Every asked export failing, or an empty universe, is the failure.
      if(usable && s.failed > 0) partial = exports_error(s, etally);
      return usable ? data::Attempt{true, ""}
                    : data::Attempt{false, exports_error(s, etally) + (s.universe.rows.empty() ? "; an empty universe" : "")};
    }
    if(p.name == "yfinance_screens") {
      news::Response resp = f->get(sources::yahoo_screen_request("day_gainers", static_cast<int>(S.num("yahoo_count", 100))));
      std::vector<OJ> quotes;
      std::string why;
      if(resp.status != 200) {   // the real error (YahooGate's no crumb / request cap, a curl error), not "HTTP 0"
        std::string e = resp.status ? "HTTP " + std::to_string(resp.status) : (resp.error.empty() ? "no answer" : resp.error);
        if(resp.status && !resp.error.empty()) e += " (" + resp.error.substr(0, 160) + ")";
        return data::Attempt{false, e};
      }
      if(!parse_screen(resp.body, quotes, why)) return data::Attempt{false, why};
      sc = compose_screens(S, clock.phase, nullptr, &quotes, table_dir, out_root, now, scan);
      have = true;
      return data::Attempt{true, ""};
    }
    // A440 (H13): Finviz does not answer: the gainers of the Alpaca scan (its own job, at most 10 minutes old) and the
    // universe of the saved tables or of the screener chain's file
    if((p.name == "alpaca_sip" || p.name == "alpaca_iex") && scan.is_object() && scan.value("source", "") == p.name) {
      Screens s = compose_screens(S, clock.phase, nullptr, nullptr, table_dir, out_root, now, scan);
      if(s.universe.rows.empty()) return data::Attempt{false, "an empty universe"};
      sc = s;
      have = true;
      return data::Attempt{true, ""};
    }
    return data::Attempt{false, "no gainers screen"};
  });
  if(scyc.held) {
    std::cerr << "sip gather: held (the old OSA owns the feeds)\n";
    return 2;
  }
  if(!have) sc = compose_screens(S, clock.phase, nullptr, nullptr, table_dir, out_root, now, scan);
  auto [ucsv, udt] = screens::frame_csv(sc.universe);
  auto [gcsv, gdt] = screens::frame_csv(sc.gainers);
  std::string sdir = dir + "/screens/out", err;
  fs::create_directories(sdir);
  OJ slog = OJ{{"universe", sc.universe.rows.size()}, {"gainers", sc.gainers.rows.size()}, {"source", S.text("source", "auto")}, {"log", sc.log}};
  bool ok = atomic_write(sdir + "/universe.csv", ucsv) && atomic_write(sdir + "/universe_dtypes.json", udt) &&
            atomic_write(sdir + "/gainers.csv", gcsv) && atomic_write(sdir + "/gainers_dtypes.json", gdt) &&
            atomic_write(sdir + "/screens.json", slog.dump(1) + "\n") && (!scan.is_object() || atomic_write(sdir + "/alpaca_scan.json", scan.dump() + "\n"));
  if(!ok) {
    std::cerr << "sip gather: cannot write the screens to " << sdir << "\n";
    return 1;
  }

  // 2. the inputs: the daily bars and the intraday pool through the quotes chain (alpaca_sip paid, yfinance backup)
  data::ProviderChain qchain(chain_of("quotes", "quotes_sip_gather"), prod_root);
  SourceTally tally;
  BarsFn bars = [&](const BarsQuery &q) {
    std::vector<std::string> names;
    for(auto &p : qchain.usable(now))
      if(std::find(sources::bar_source_names().begin(), sources::bar_source_names().end(), p.name) != sources::bar_source_names().end())
        names.push_back(p.name);
    BarsResult r = fetch_bars(*f, names, q);
    tally.add(r);
    return r;
  };
  Options o;
  o.roots = roots;
  o.clock = clock;
  o.settings = st;
  o.tickers = run_tickers(st);
  o.dir = dir;
  o.universe_csv = ucsv;
  o.universe_dtypes = udt;
  o.gainers_csv = gcsv;
  o.gainers_dtypes = gdt;
  o.table_dir = table_dir;
  o.regime_file = prod_root + "/regime/" + cal::iso(cal::to_et(now).date) + ".json";
  // the newest hourly volume picks (market_hourly.h; job market_hv_picks): their stocks get bars with the run's
  // (settings hv_picks false: none; hv_picks_max_age_min: picks older than this are not used)
  if(!replay && !(st.contains("hv_picks") && st["hv_picks"].is_boolean() && !st["hv_picks"].get<bool>())) {
    int age = st.contains("hv_picks_max_age_min") && st["hv_picks_max_age_min"].is_number() ? st["hv_picks_max_age_min"].get<int>() : 35;
    o.hv_picks = newest_hv_picks(prod_root, now, age);
  }
  Result g = gather(o, bars);
  if(g.ok && !opt.count("--no-pool")) pool(o, bars, g);
  // the active AI screener's screen goes with the run's inputs (sip_io.h screen.json: its picks are list candidates,
  // and sel_order screen_rank orders by them); recorded with the inputs, so a replay sees the same screen
  if(g.ok && ai_screened && !g.inputs.empty()) {
    std::string werr;
    if(!atomic_write(g.inputs + "/screen.json", ai_screen.json().dump(1) + "\n", &werr))
      std::cerr << "sip gather: WARN cannot write the screen to the inputs: " << werr << "\n";
  }
  data::CycleReport qcyc = tally.any() ? qchain.record(now, tally.attempts()) : data::CycleReport{};
  g.summary["screens"] = OJ{{"level", data::level_name(scyc.level)}, {"provider", scyc.provider}, {"event", scyc.event}, {"log", sc.log}};
  if(!partial.empty() && scyc.provider == "finviz_elite") {
    g.summary["screens"]["partial"] = partial;   // WARN: the run goes on with the exports that answered
    std::cerr << "sip gather: WARN screens partial: " << partial << " (the run goes on; the old OSA's rule)\n";
  }
  g.summary["bars_chain"] = OJ{{"level", data::level_name(qcyc.level)}, {"provider", qcyc.provider}, {"event", qcyc.event}};
  if(!g.error.empty()) g.summary["error"] = g.error;
  atomic_write(dir + "/gather.json", g.summary.dump(1) + "\n");
  {   // A259 (H9): a stale or missing profile table is said, not silent (the cores score without float/sector/earnings)
    std::string ps = g.summary.value("profile_status", std::string("ok"));
    if(ps != "ok") {
      std::string text = "sip gather: WARN the Finviz profile table is " + ps;
      if(g.summary.contains("profile_age_min")) text += " (" + std::to_string(g.summary["profile_age_min"].get<long>()) + " minutes old)";
      if(g.summary.contains("profile_why")) text += ": " + g.summary["profile_why"].get<std::string>();
      text += "; check the market_fundamentals job";
      std::cerr << text << "\n";
      AlertLog alog(out_root + "/var/alerts.jsonl");
      alog.set_source("osa_data_sip_gather");
      alog.raise("sip_gather_profile_" + ps, ps == "missing" ? "error" : "warn", text, now);
    }
  }
  OJ rep = OJ{{"inputs", g.inputs}, {"ok", g.ok}, {"symbols", g.summary.value("symbols", 0)}, {"entries", g.summary.value("entries", 0)},
              {"pool", g.pool.size()}, {"screens", data::level_name(scyc.level)}, {"bars", data::level_name(qcyc.level)}};
  if(g.summary["screens"].contains("partial")) rep["screens_partial"] = g.summary["screens"]["partial"];
  if(!g.ok) {
    std::cerr << "sip gather: " << g.error << "\n";
    std::cout << rep.dump(1) << "\n";
    return 1;
  }
  int rc = scyc.ok && (qcyc.ok || !tally.any()) ? 0 : 1;
  // the driver folder keeps the newest 20 runs (as the old OSA's driver does): ~6 MB a run; with the replay archive on,
  // an older run stays until automate/osa_replay_archive.sh runs has copied it (its .archived marker)
  prune_driver_runs(data + "/var/osa_sip_run_cpp/driver", 20, replay_archive_root());
  if(opt.count("--run")) {
    sip::RunOptions ro;
    ro.inputs = g.inputs;
    ro.data_root = data;
    ro.now_utc = now;
    std::string pwhy;
    if(!sip::apply_plan_settings(ro, prod_root, repo_dir, pwhy)) {   // etc/sip_plan.json: one entry after the takeover (D20)
      std::cerr << "osa_services sip gather: " << pwhy << "\n";
      return 1;
    }
    if(opt.count("--charts")) {   // as `sip run --charts` (docs/sip_charts.md): etc/charts.json
      charts::ChartsConfig cc;
      std::string cwhy;
      if(!charts::load_charts_config(prod_root, cc, cwhy)) {
        std::cerr << "osa_services sip gather: " << cwhy << "\n";
        return 2;
      }
      ro.charts = true;
      ro.chart_dpi = cc.dpi;
      ro.chart_archive = cc.archive_copies && ro.archive;
      ro.plan_charts = cc.plan_charts;
    }
    sip::RunResult pr = sip::run_plan(ro);
    rep["run"] = OJ{{"rc", pr.rc}, {"stamp", pr.stamp}, {"scored", pr.scored}, {"legacy_columns", ro.legacy_columns}, {"files", pr.files}};
    if(pr.rc != 0) {
      rep["run"]["error"] = pr.error;
      rc = pr.rc;
    } else if(!replay && main_core(core)) {
      // the Finviz hot picks feed after the published run (A196; the old OSA's finviz_check() after each run, never in
      // an offline replay): the session's top tradable gainers of this run's screen become finviz:<screen> picks
      OJ fo = after_run(out_root, data, sc.gainers, clock.phase, st, g.inputs, now);
      rep["picks_feed"] = fo;
      if(fo.contains("error")) std::cerr << "sip gather: WARN Finviz hot picks feed failed: " << fo["error"].get<std::string>() << "\n";
      // the top movers check (A429): what this run did with the session's top gainers. A failure never fails the run
      MoversInput mi{out_root, data, g.inputs, prod_root + "/var/sip/fast_gainers/wake.json", clock.phase, pr.stamp, now};
      OJ mc = movers_check(mi, sc.gainers, st);
      if(mc.contains("error")) std::cerr << "sip gather: WARN top movers check: " << mc["error"].get<std::string>() << "\n";
      else if(mc.contains("counts")) rep["movers_check"] = OJ{{"counts", mc["counts"]}, {"not_listed", mc["missing_top10"]}, {"warn", mc["warn"]}};
    }
  }
  std::cout << rep.dump(1) << "\n";
  return rc;
}

}  // namespace osa::market::gather
