// SPDX-License-Identifier: GPL-3.0-or-later
#include "output_root.h"
#include "market_cli.h"

#include <signal.h>
#include <sys/time.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <thread>

#include "json_io.h"
#include "market_config.h"
#include "fam_fund.h"
#include "market_feed.h"
#include "market_fetch.h"
#include "market_gainers.h"
#include "market_snapshots.h"
#include "market_runners.h"
#include "market_splits.h"
#include "market_history.h"
#include "market_hourly.h"
#include "market_tech.h"
#include "market_screener.h"
#include "market_yahoo.h"
#include "provider_chain.h"
#include "rate_limit.h"
#include "../sip/sip_fast_gainers.h"
#include "../hold/hold_pool.h"
#include "../hold/hold_run.h"
#include "market_quotes.h"
#include "news_alert.h"
#include "news_fetch_live.h"
#include "news_keys.h"
#include "sources/sources.h"
#include "../tamreport/tam_inputs.h"
#include "../tamreport/tam_watchlist.h"

namespace osa::market {

namespace {
namespace fs = std::filesystem;
std::atomic<bool> g_stop{false};
void on_signal(int) { g_stop = true; }

int usage() {
  std::cerr << "usage: osa_services market feed --live [--once] [--symbols A,B] | quotes --live |\n"
               "       history --live --model tam|fam --start-1d DAY [--start-60m DAY] [--symbols A,B | --symbols-file F] [--out FILE] [--hot-freeze FILE|none] |\n"
               "       info-table --live | screener --live | fundamentals --live [--symbols A,B] | gainers --live |\n"
               "       fam-fundamentals --live [--symbols A,B] [--no-pool] [--max-age-h H] [--hot-freeze FILE|none] |\n"
               "       snapshots --live --feed sip|boats [--symbols A,B] |\n"
               "       tam-report --live [--symbols A,B] [--profiles DIR] [--extra FILE,FILE] [--ooa-data DIR] |\n"
               "       splits --live [--symbols A,B] | runners --live [--core NAME] |\n"
               "       hour-marks [--snapshots DIR] | hourly-bars --live [--days N] [--top N] [--snapshots DIR] [--assets FILE] |\n"
               "       hv-picks --live | tech-bars --live [--symbols A,B] [--lists-root DIR] [--max N] | hv-picks-check --day DAY --at HHMM[,HHMM] --prior-close FILE [--assets FILE] |\n"
               "       replay feed|quotes|history|splits|runners|info-table|screener|fundamentals|fam-fundamentals|gainers|snapshots|tam-report|hourly-bars --recorded DIR --now EPOCH [...] | status | keys\n"
               "       common: --out DIR (default $OSA_PROD_DATA/staging/osa_data), --in DIR (default $OSA_DATA, read only)\n";
  return 64;
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
std::vector<std::string> split(const std::string &s) {
  std::vector<std::string> out;
  std::stringstream ss(s);
  std::string w;
  while(std::getline(ss, w, ','))
    if(!w.empty()) out.push_back(w);
  return out;
}
std::string canon(const std::string &p) {
  std::error_code ec;
  fs::path c = fs::weakly_canonical(p, ec);
  return ec ? p : c.string();
}
bool inside(const std::string &child, const std::string &parent) {
  if(parent.empty()) return false;
  std::string c = canon(child), p = canon(parent);
  return c == p || c.rfind(p + "/", 0) == 0;
}
void save_status(const std::string &prod_root, const std::string &cmd, Ts now, const OJ &report, bool ok) {
  J prev;
  read_json(prod_root + "/market/status/" + cmd + ".json", prev);
  int fails = ok ? 0 : (prev.is_object() ? prev.value("failures_in_row", 0) : 0) + 1;
  OJ s = OJ::object();
  s["command"] = cmd;
  s["last_run"] = static_cast<long long>(now);
  if(ok) s["last_success"] = static_cast<long long>(now);
  else if(prev.is_object() && prev.contains("last_success")) s["last_success"] = prev["last_success"].get<long long>();
  s["failures_in_row"] = fails;
  s["report"] = report;
  atomic_write(prod_root + "/market/status/" + cmd + ".json", s.dump(1) + "\n");
}
Ts now_or(const std::map<std::string, std::string> &opt) {
  auto it = opt.find("--now");
  return it != opt.end() ? static_cast<Ts>(std::atoll(it->second.c_str())) : static_cast<Ts>(std::time(nullptr));
}
// A101: a hold model's symbols, worked out at the run from the files the plan runs read (every core's pool, plan
// books and watch lists, SPY, the news hot up names: hdata::hold_model_symbols), joined by the list the last plan run
// wrote ($OSA_PROD_DATA/market/hold_symbols_<model>.txt) when it is under 4 days old (a replay, --now: the file as it
// is). `market history` (the bars file) and, A216, `market fam-fundamentals` (the fundamentals cache) read the same
// set, so every stock the FAM plan run analyzes has its bars and its fundamentals.
struct ModelSymbols {
  std::vector<std::string> symbols;
  OJ info = OJ::object();
  bool none = false;   // SPY alone and nothing from the file: no pool, plan or watch list was found
};
ModelSymbols model_symbols(const std::string &model, const std::string &prod_root, const std::string &in, const std::string &out,
                           const char *repo_dir, Ts now, bool replay, const std::string &hot_freeze = "") {
  ModelSymbols ms;
  std::string osa = in.empty() ? out : in;
  hdata::SymbolsConfig sc;
  sc.model = model;
  sc.prod_root = prod_root;
  sc.osa_root = osa;
  sc.output_root = out;
  sc.seed_file = std::string(repo_dir) + "/osa_prod/cpp/src/data/hold/seed_pool.txt";
  sc.hot_file = osa + "/news/hot/hot_list.json";
  sc.now = static_cast<hdata::Us>(now) * 1000000;
  sc.hot_freeze_file = hot_freeze;
  hdata::SymbolsResult sr = hdata::hold_model_symbols(sc);
  ms.symbols = sr.symbols;
  ms.info = {{"computed", sr.symbols.size()}, {"pool", sr.pool}, {"pool_source", sr.pool_source}, {"plans", sr.plans},
             {"watch", sr.watch}, {"hot", sr.hot}, {"cores", sr.cores}};
  if(!hot_freeze.empty()) ms.info["hot_frozen"] = sr.hot_frozen;   // A240: the hot names came from the day's freeze
  if(!sr.notes.empty()) ms.info["notes"] = sr.notes;
  std::string sf = hdata::hold_symbols_file(prod_root, model), text;
  std::error_code ec;
  auto mt = std::filesystem::last_write_time(sf, ec);
  bool fresh = !ec && std::filesystem::file_time_type::clock::now() - mt < std::chrono::hours(96);
  if(replay) fresh = !ec;
  size_t before = ms.symbols.size();
  if(fresh && read_text(sf, text))
    for(auto &w : list_words(text))
      if(std::find(ms.symbols.begin(), ms.symbols.end(), w) == ms.symbols.end()) ms.symbols.push_back(w);
  ms.info["file"] = fresh ? sf : "";
  ms.info["from_file"] = ms.symbols.size() - before;
  ms.none = sr.symbols.size() <= 1 && ms.symbols.size() == before;
  return ms;
}
// A240: the hold hot list freeze file of a command: --hot-freeze FILE (none: no freeze), else the data root's for a live
// FAM (A245: or TAM) run, none for a replay
std::string freeze_path(const std::map<std::string, std::string> &opt, const std::string &prod_root, const std::string &model, bool replay) {
  auto it = opt.find("--hot-freeze");
  if(it != opt.end()) return it->second == "none" ? "" : it->second;
  return (model == "fam" || model == "tam") && !replay ? hdata::hot_freeze_file(prod_root, model) : "";
}
// A240 / A245: the model's first nightly data job freezes the hot up names of its freeze period (FAM: market
// fam-fundamentals; TAM: market history --model tam); the later jobs and the plan runs of the period use them. The
// result's "hot_freeze" block; nothing written when the period already has its freeze or has no freeze (TAM in the day)
OJ write_freeze(const std::string &model, const std::string &prod_root, const std::string &in, const std::string &out, const char *repo_dir,
                Ts now, const std::string &fz, const std::string &cmd) {
  hdata::SymbolsConfig sc;
  sc.model = model;
  sc.prod_root = prod_root;
  sc.osa_root = in.empty() ? out : in;
  sc.output_root = out;
  sc.seed_file = std::string(repo_dir) + "/osa_prod/cpp/src/data/hold/seed_pool.txt";
  sc.hot_file = sc.osa_root + "/news/hot/hot_list.json";
  sc.now = static_cast<hdata::Us>(now) * 1000000;
  bool wrote = false;
  std::string why;
  hdata::HotFreeze hf = hdata::freeze_hot(sc, fz, wrote, why);
  if(!why.empty()) std::cerr << cmd << ": cannot write the hot list freeze " << fz << ": " << why << "\n";
  OJ info = {{"file", fz}, {"day", hf.day}, {"frozen_at", hf.frozen_at}, {"written", wrote}, {"symbols", hf.symbols.size()}, {"carried", hf.carried}};
  if(model == "tam") info["period"] = hdata::freeze_period(model, sc.now);   // A245: "" = no freeze at this hour
  return info;
}
}  // namespace

int market_main(int argc, char **argv, const char *repo_dir) {
  if(argc < 1) return usage();
  std::string cmd = argv[0];
  std::map<std::string, std::string> opt;
  std::vector<std::string> pos;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--live" || a == "--once" || a == "--no-pool") opt[a] = "1";
    else if(a.rfind("--", 0) == 0 && i + 1 < argc) opt[a] = argv[++i];
    else pos.push_back(a);
  }
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services market: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  std::string jobs = prod_root + "/etc/jobs.json";
  J probe;
  if(!read_json(jobs, probe)) jobs = std::string(repo_dir) + "/etc/jobs.json";
  std::string cfg_why;
  MarketConfig cfg = load_config(prod_root, repo_dir, cfg_why);
  if(!cfg_why.empty()) std::cerr << "market config: " << cfg_why << "\n";
  std::string out = opt.count("--out") ? opt["--out"] : read_output_root(prod_root).root;
  std::string in = opt.count("--in") ? opt["--in"] : env("OSA_DATA");
  // never write into the old OSA's data root (it is live)
  std::string home = env("HOME");
  if(!output_allowed(prod_root, out, env("OSA_DATA")) || (!home.empty() && !output_allowed(prod_root, out, home + "/osa_data")) || (!in.empty() && !output_allowed(prod_root, out, in))) {
    std::cerr << "osa_services market: refusing to write into the old OSA's data root (" << out << ")\n";
    return 2;
  }

  if(cmd == "keys") {
    std::cout << sources::BARS_KEY_RECORD << ": key_id, secret_key (bars: alpaca_sip, alpaca_iex)\n"
              << sources::TABLES_KEY_RECORD << ": auth_token (quotes, info-table, fundamentals, fam-fundamentals)\n"
              << sources::SEC_KEY_RECORD << ": user_agent (fam-fundamentals: the SEC contact header)\n"
              << sources::BARS_KEY_RECORD << ": key_id, secret_key (tam-report: the option contracts and snapshots, alpaca_contracts)\n";
    return 0;
  }
  if(cmd == "status") {
    std::string why;
    bool owns = osa_owns_feeds(prod_root, why);
    OJ s = OJ::object();
    s["feeds_owner"] = owns ? "osa" : why;
    OJ j = OJ::object();
    for(const char *n : {"market_feed", "sip_quote_poller", "market_info_table", "market_history_tam", "market_history_fam", "market_screener",
                         "market_fundamentals", "market_fam_fundamentals", "market_gainers", "market_snapshots_sip", "market_snapshots_boats", "market_tam_report", "market_splits", "market_runners", "market_hour_marks", "market_hourly_bars", "market_hv_picks", "market_tech_bars"})
      j[n] = job_enabled(jobs, n);
    s["jobs_enabled"] = j;
    OJ last = OJ::object();
    for(const char *c : {"feed", "quotes", "history", "info-table", "screener", "fundamentals", "gainers", "snapshots_sip", "snapshots_boats", "tam-report", "splits", "runners", "hour-marks", "hourly-bars", "hv-picks", "tech-bars"}) {
      std::string text;
      if(read_text(prod_root + "/market/status/" + c + ".json", text)) last[c] = OJ::parse(text, nullptr, false);
    }
    s["last"] = last;
    std::cout << s.dump(1) << "\n";
    return 0;
  }

  if(cmd == "hour-marks") {   // no request: the snapshots market_snapshots_sip wrote (market_hourly.h)
    Ts now = now_or(opt);
    std::string snaps = opt.count("--snapshots") ? opt["--snapshots"] : out + "/market/snapshots/sip";
    HourMarksReport r = hour_marks_cycle(snaps, prod_root + "/market/hourly/marks", now);
    OJ j = {{"day", r.day}, {"marked", r.marked}, {"missed", r.missed}, {"file", r.file}};
    if(!r.skipped.empty()) j["skipped"] = r.skipped;
    if(!r.error.empty()) j["error"] = r.error;
    save_status(prod_root, "hour-marks", now, j, r.error.empty());
    std::cout << py_dumps(j) << "\n";
    return r.error.empty() ? 0 : 1;
  }

  if(cmd == "hv-picks-check") {   // no request: the picks of a stored day from the store alone (market_hourly.h)
    std::string day = opt["--day"];
    std::string kwhy;
    std::map<std::string, int> kinds = stock_kinds(opt.count("--assets") ? opt["--assets"] : out + "/var/osa_sip/cache/alpaca_assets.json", kwhy);
    std::map<std::string, double> pc;
    J pj;
    if(opt.count("--prior-close") && read_json(opt["--prior-close"], pj) && pj.is_object())
      for(auto it = pj.begin(); it != pj.end(); ++it) if(it.value().is_number()) pc[it.key()] = it.value().get<double>();
    if(day.empty() || kinds.empty() || pc.empty()) {
      std::cerr << "hv-picks-check --day YYYY-MM-DD --at HHMM[,HHMM...] --prior-close FILE [--assets FILE]: " << kwhy << "\n";
      return 64;
    }
    J all = J::array();
    for(auto &at : split(opt["--at"])) {
      if(at.size() != 4) continue;
      int b = std::atoi(at.substr(0, 2).c_str()) * 60 + std::atoi(at.substr(2).c_str());
      all.push_back(hv_picks_from_store(prod_root, day, b, pc, kinds));
    }
    std::cout << all.dump() << "\n";
    return 0;
  }

  bool replay = cmd == "replay";
  if(replay) {
    if(pos.empty()) return usage();
    cmd = pos[0];
    pos.erase(pos.begin());
  }
  static const std::map<std::string, std::string> job_of = {
      {"feed", "market_feed"},           {"quotes", "sip_quote_poller"},          {"history", "market_history_"},
      {"info-table", "market_info_table"}, {"screener", "market_screener"},       {"fundamentals", "market_fundamentals"},
      {"fam-fundamentals", "market_fam_fundamentals"}, {"gainers", "market_gainers"},     {"snapshots", "market_snapshots_"},
      {"tam-report", "market_tam_report"}, {"splits", "market_splits"}, {"runners", "market_runners"}, {"hourly-bars", "market_hourly_bars"},
      {"hv-picks", "market_hv_picks"}, {"tech-bars", "market_tech_bars"}};
  auto jit = job_of.find(cmd);
  if(jit == job_of.end()) return usage();
  std::string job = jit->second;
  if(cmd == "history") job += opt["--model"];   // market_history_tam / market_history_fam
  if(cmd == "snapshots") {
    if(opt["--feed"] != "sip" && opt["--feed"] != "boats") {
      std::cerr << "snapshots: --feed sip|boats\n";
      return 64;
    }
    job += opt["--feed"];   // market_snapshots_sip / market_snapshots_boats
  }

  RecordedFetcher recorded;
  news::DisabledFetcher disabled;
  news::LiveKeys keys(prod_root, repo_dir);   // drsecrets / EPDB through etc/key_map.json; read only when a live request names a key
  news::CurlFetcher curl(keys, 60, "osa_market/1.0");
  std::unique_ptr<data::RateGate> rate;
  news::Fetcher *f = &disabled;
  if(replay) {
    std::string why;
    if(!opt.count("--recorded") || !recorded.load(opt["--recorded"], &why)) {
      std::cerr << "replay needs --recorded DIR with index.tsv: " << why << "\n";
      return 64;
    }
    f = &recorded;
  } else {
    std::string why;
    if(!live_allowed(prod_root, jobs, job, opt.count("--live") > 0, why)) {
      std::cerr << "market fetch is disabled: " << why << "\n";
      return 2;
    }
    curl.set_cookie_file(prod_root + "/var/yahoo/cookies.txt");   // Yahoo's session (no key); never logged
    rate = data::live_rate_gate(curl, prod_root, repo_dir);       // the shared provider rate limits (data/rate_limit.h)
    f = rate.get();
  }
  // every Yahoo request (the free backup) is paced, capped per cycle and stopped by a 429 (market_yahoo.h)
  YahooGate gate(*f, YahooLimits{}, replay ? std::function<void(double)>() : [](double s) {
    std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(s * 1000)));
  });
  f = &gate;
  // the provider chains (etc/providers.json; docs/data_providers.md)
  data::ProvidersConfig pcfg;
  std::vector<std::string> perrs;
  if(!data::load_providers_file(data::providers_path(prod_root, repo_dir), pcfg, perrs)) {
    std::cerr << "etc/providers.json refused:\n";
    for(auto &e : perrs) std::cerr << "  " << e << "\n";
    return 2;
  }
  auto chain_of = [&](const std::string &type, const std::string &service) {
    data::ChainConfig c = pcfg.services[type];
    c.service = service;
    return c;
  };
  // the bar sources of the quotes chain usable now; while the old OSA owns the feeds (a replay) the config's bars_chain
  bool chain_mode = data::read_feeds_owner(prod_root).osa();
  auto bar_sources = [&](data::ProviderChain &ch, Ts now) {
    if(!chain_mode) return cfg.feed.bars_chain;
    std::vector<std::string> out;
    for(auto &p : ch.usable(now))
      if(std::find(sources::bar_source_names().begin(), sources::bar_source_names().end(), p.name) != sources::bar_source_names().end())
        out.push_back(p.name);
    return out;
  };
  auto record = [&](data::ProviderChain &ch, Ts now, const SourceTally &t) -> OJ {
    if(!chain_mode || !t.any()) return OJ(nullptr);
    data::CycleReport c = ch.record(now, t.attempts());
    return OJ{{"level", data::level_name(c.level)}, {"provider", c.provider}, {"event", c.event}};
  };
  auto cycle_json = [](const data::CycleReport &c) {
    return OJ{{"level", data::level_name(c.level)}, {"provider", c.provider}, {"event", c.event}, {"tried", c.tried}};
  };

  if(cmd == "screener") {
    Ts now = now_or(opt);
    data::ProviderChain chain(chain_of("screener", "screener"), prod_root);
    ScreenerReport r = screener_cycle(chain, *f, ScreenerConfig{}, out, now);
    OJ j = {{"chain", cycle_json(r.cycle)}, {"rows", r.rows}, {"files", r.files}, {"log", r.log}};
    if(!replay) save_status(prod_root, "screener", now, j, r.cycle.ok);
    std::cout << py_dumps(j) << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if(cmd == "splits") {   // A433: the splits around now of the TAM / FAM models' stocks and the held ones
    Ts now = now_or(opt);
    std::vector<std::string> syms = split(opt["--symbols"]), dropped;
    if(syms.empty()) {
      syms = held_symbols(prod_root);
      for(const char *m : {"tam", "fam"})
        for(auto &s : model_symbols(m, prod_root, in, out, repo_dir, now, replay).symbols) syms.push_back(s);
    }
    SplitsReport r = splits_cycle(*f, out, keep_valid(syms, dropped), now);
    OJ j = {{"symbols", r.symbols}, {"requests", r.requests}, {"splits", r.splits}, {"dividends", r.dividends}, {"kept", r.kept}, {"file", r.file}};
    if(!r.ok) j["error"] = r.error + ": the previous file is kept";
    if(!replay) save_status(prod_root, "splits", now, j, r.ok);
    std::cout << py_dumps(j) << "\n";
    return r.ok ? 0 : 1;
  }
  if(cmd == "runners") {   // the runner_shorts core's list of the day, with the borrow quotes
    Ts now = now_or(opt);
    std::string core = opt["--core"].empty() ? "runner_shorts" : opt["--core"];
    RunnersReport r = runners_cycle(*f, in + "/market/snapshots",
                                    prod_root + "/var/edge/" + core + "/runner_short_" + cal::iso(cal::to_et(now).date) + ".json", now);
    OJ j = {{"rows", r.rows}, {"quoted", r.quoted}, {"already_there", r.there}, {"dropped", r.dropped}, {"file", r.file}};
    if(!r.ok) j["error"] = r.error;
    if(!replay) save_status(prod_root, "runners", now, j, r.ok);
    std::cout << py_dumps(j) << "\n";
    return r.ok ? 0 : 1;
  }
  if(cmd == "tam-report") {
    // the old OSA's osa_tam_report data outputs (all_stocks/...): the bars, options and fundamentals chains
    Ts now = now_or(opt);
    const bool whole = !opt.count("--symbols");   // asked before opt["--symbols"], which adds the key
    std::vector<std::string> tlog, tickers = split(opt["--symbols"]);
    if(tickers.empty()) tickers = tamr::report_tickers(out, in, opt.count("--profiles") ? opt["--profiles"] : "", split(opt["--extra"]), &tlog);
    std::vector<std::string> dropped;
    tickers = keep_valid(tickers, dropped);
    tamr::TamRunConfig tc;
    // OOA's data root (read only): --ooa-data, $OSA_OOA_DATA, else $HOME/ooa_data as the manager, `osa ready` and
    // the feed probe take it (A215: an unset variable gave "OOA's data root is not set")
    tc.ooa_data = tamr::ooa_data_root(opt.count("--ooa-data") ? opt["--ooa-data"] : "", env("OSA_OOA_DATA"), home);
    // A231: the Alpaca option contracts (provider alpaca_contracts): etc/market.json "tam_options", the job's deadline;
    // a replay never waits
    tc.alpaca = cfg.tam_options;
    tc.deadline = replay ? 0 : data::job_deadline();
    if(replay) tc.sleep = [](double) {};
    data::ProviderChain qc(chain_of("quotes", "quotes_tam_report"), prod_root), oc(chain_of("options", "options_tam_report"), prod_root),
        fc(chain_of("fundamentals", "fundamentals_tam_report"), prod_root);
    tamr::Chains chains{qc, oc, fc};
    tamr::TamRunReport r = tamr::tam_report_run(chains, *f, tc, out, prod_root, tickers, now, [&] { gate.reset(); });
    // A431: the watch list pages and each user's index, from the summary this run just wrote (not for --symbols)
    if(r.written > 0 && whole) {
      std::string profiles = opt.count("--profiles") ? opt["--profiles"] : out + "/profiles";
      if(!fs::is_directory(profiles) && !in.empty()) profiles = in + "/profiles";
      const std::string at = sip::et_local(now);
      for(auto &p : tamr::write_watchlist_pages(out, tamr::read_watchlists(profiles), at,
                                                "Last run " + at + ": " + std::to_string(r.written) + " of " + std::to_string(r.tickers) + " tickers analyzed.",
                                                [&](const std::string &l, const std::string &m) { r.log.push_back(l + " " + m); }))
        r.files.push_back(p);
    }
    tamr::stamp_tam_update(out, r, whole, replay ? now : static_cast<Ts>(std::time(nullptr)));   // A437: the website's TAM date
    OJ cj = OJ::object();
    for(auto &kv : r.chains) cj[kv.first] = cycle_json(kv.second);
    for(auto &l : tlog) r.log.insert(r.log.begin(), l);
    OJ j = {{"chains", cj}, {"tickers", r.tickers}, {"written", r.written}, {"failed", r.failed}, {"files", r.files.size()}, {"log", r.log}};
    if(!dropped.empty()) j["dropped"] = dropped;
    if(!replay) save_status(prod_root, "tam-report", now, j, r.ok());
    std::cout << py_dumps(j) << "\n";
    return r.held ? 2 : r.ok() ? 0 : 1;
  }
  if(cmd == "gainers") {
    Ts now = now_or(opt);
    data::ProviderChain chain(chain_of("quotes", "quotes_gainers"), prod_root);
    GainersConfig gc;   // A278: the pool (off by default)
    gc.pool = cfg.gainers.pool;
    gc.pool_min_price = cfg.gainers.pool_min_price;
    gc.pool_min_dollar_volume = cfg.gainers.pool_min_dollar_volume;
    GainersReport r = gainers_cycle(chain, *f, gc, out, now);
    OJ j = {{"chain", cycle_json(r.cycle)}, {"file", r.file}};
    if(r.scan.is_object()) {
      j["scanned"] = r.scan["scanned"];
      j["seen"] = r.scan["seen"].size();
      j["losers"] = r.scan["losers"].size();
      // the gainers file OOA reads (screeners/sip/gainers/alpaca_gainers.json, the old OSA's driver document)
      std::string local = sip::et_local(now);
      sip::json scan = sip::json::parse(r.scan.dump());
      j["written"] = sip::write_gainers(out, scan, scan_phase(now) == "closed" ? "closed" : scan_phase(now), local.substr(0, 10) + "T" + local.substr(11),
                                        GainersConfig{}.min_dollar_volume, now);
      j["written_losers"] = sip::write_losers(out, scan, scan_phase(now), local.substr(0, 10) + "T" + local.substr(11),
                                              GainersConfig{}.min_dollar_volume, now);
    }
    if(!replay) save_status(prod_root, "gainers", now, j, r.cycle.ok);
    std::cout << py_dumps(j) << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if(cmd == "snapshots") {
    Ts now = now_or(opt);
    std::string feed = opt["--feed"];
    // the session of each feed: sip 04:00-20:00 ET, boats (the overnight venue) 20:00-04:00 ET before a trading day
    // (cal::overnight_open); outside it no request
    std::string skip = snapshots_skip(feed, now);
    if(!skip.empty()) {
      OJ j = {{"feed", feed}, {"skipped", skip}};
      std::cout << py_dumps(j) << "\n";
      return 0;
    }
    std::vector<std::string> watch = split(opt["--symbols"]);
    if(!in.empty()) {   // the backup's quotes: the feed's symbols besides its screens
      FeedSymbols fsy = feed_symbols(in, watch, cfg.feed.index_symbols);
      watch = fsy.symbols;
    }
    data::ProviderChain chain(chain_of("quotes", snapshots_service(feed)), prod_root);
    SnapshotsReport r = snapshots_cycle(chain, *f, SnapshotsConfig{}, out, feed, watch, now);
    OJ j = {{"chain", cycle_json(r.cycle)}, {"feed", feed}, {"symbols", r.symbols}, {"file", r.file}};
    if(!replay) save_status(prod_root, "snapshots_" + feed, now, j, r.cycle.ok);
    std::cout << py_dumps(j) << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if(cmd == "hourly-bars" || cmd == "hv-picks" || cmd == "tech-bars") {   // market_hourly.h / market_tech.h, paced by the limiter "alpaca-data"
    Ts now = now_or(opt);
    data::RateLimits rl;
    std::vector<std::string> rerrs;
    data::HostLimit hl;
    hl.name = "alpaca-data";
    hl.min_interval_sec = 60.0 / 150;
    if(data::load_rate_limits_file(data::rate_limits_path(prod_root, repo_dir), rl, rerrs) && rl.find("alpaca-data")) hl = *rl.find("alpaca-data");
    data::HostLimiter lim(data::rate_state_dir(prod_root), hl, nullptr, replay ? data::HostLimiter::Sleep([](double) {}) : nullptr);
    double deadline = data::job_deadline();
    PacedFetcher paced(*f, lim, deadline);
    if(cmd == "tech-bars") {   // the technical checks' bars before the day of each new stock of the day's lists
      TechBarsConfig tc;
      std::string lists = opt.count("--lists-root") ? opt["--lists-root"] : out;
      std::error_code ec;
      auto add_lists = [&](const fs::path &reports) {
        for(const auto &e : fs::directory_iterator(reports, ec)) {
          const std::string n = e.path().filename().string();
          if(n.rfind("sip_daytrade_top10", 0) == 0 && n.size() > 4 && n.substr(n.size() - 4) == ".csv") tc.list_files.push_back(e.path().string());
        }
      };
      add_lists(fs::path(lists) / "screeners/sip/reports");
      for(const auto &c : fs::directory_iterator(fs::path(lists) / "cores", ec)) add_lists(c.path() / "screeners/sip/reports");
      std::sort(tc.list_files.begin(), tc.list_files.end());
      tc.symbols = split(opt["--symbols"]);
      if(opt.count("--max")) tc.max_new = std::max(1, std::min(2000, std::atoi(opt["--max"].c_str())));
      TechBarsReport r = tech_bars_cycle(paced, prod_root, now, tc, deadline);
      OJ j = {{"day", r.day}, {"wanted", r.wanted}, {"written", r.written.size()}, {"failed", r.failed}, {"requests", r.requests},
              {"lists", tc.list_files.size()}, {"rate_limited", paced.limited()}};
      if(!r.skipped.empty()) j["skipped"] = r.skipped;
      if(!r.error.empty()) j["error"] = r.error;
      if(!replay) save_status(prod_root, "tech-bars", now, j, r.error.empty());
      std::cout << py_dumps(j) << "\n";
      return r.error.empty() ? 0 : 1;
    }
    if(cmd == "hv-picks") {   // the hourly volume picks of the newest half hour (once each)
      HvPicksConfig pc;
      HvPicksReport r = hv_picks_cycle(paced, prod_root, out, now, pc);
      OJ j = {{"file", r.file}, {"requests", r.requests}, {"universe", r.universe}, {"picks", r.picks}, {"rate_limited", paced.limited()}};
      if(!r.skipped.empty()) j["skipped"] = r.skipped;
      if(!r.error.empty()) j["error"] = r.error;
      if(!replay) save_status(prod_root, "hv-picks", now, j, r.error.empty());
      std::cout << py_dumps(j) << "\n";
      return r.error.empty() ? 0 : 1;
    }
    HourlyBarsConfig hc;
    hc.assets_file = opt.count("--assets") ? opt["--assets"] : out + "/var/osa_sip/cache/alpaca_assets.json";
    if(opt.count("--days")) hc.days = std::max(1, std::min(60, std::atoi(opt["--days"].c_str())));
    if(opt.count("--top")) hc.symbols = std::max(0, std::min(12000, std::atoi(opt["--top"].c_str())));
    std::string snaps = opt.count("--snapshots") ? opt["--snapshots"] : out + "/market/snapshots/sip";
    HourlyBarsReport r = hourly_bars_cycle(paced, snaps, hourly_bars_dir(prod_root), now, hc, deadline);
    OJ j = {{"filled", r.filled}, {"failed", r.failed}, {"requests", r.requests}, {"symbols", r.symbols}, {"rate_limited", paced.limited()}};
    if(!r.skipped.empty()) j["skipped"] = r.skipped;
    if(!r.error.empty()) j["error"] = r.error;
    if(!replay) save_status(prod_root, "hourly-bars", now, j, r.error.empty());
    std::cout << py_dumps(j) << "\n";
    return r.error.empty() ? 0 : 1;
  }
  if(cmd == "fundamentals") {
    Ts now = now_or(opt);
    std::vector<std::string> syms = split(opt["--symbols"]);
    if(!in.empty()) {   // the feed's symbols (SIP lists, extra_symbols, --symbols); no index fund
      FeedSymbols fsy = feed_symbols(in, syms, cfg.feed.index_symbols);
      syms.clear();
      for(auto &s : fsy.symbols)
        if(!fsy.index_only.count(s)) syms.push_back(s);
    }
    data::ProviderChain chain(chain_of("fundamentals", "fundamentals"), prod_root);
    FundamentalsReport r = fundamentals_cycle(chain, *f, FundamentalsConfig{}, out, prod_root, syms, now);
    OJ j = {{"chain", cycle_json(r.cycle)}, {"symbols", r.symbols}, {"answered", r.answered}, {"files", r.files}, {"log", r.log}};
    if(!replay) save_status(prod_root, "fundamentals", now, j, r.cycle.ok);
    std::cout << py_dumps(j) << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if(cmd == "fam-fundamentals") {
    // the FAM company fundamentals cache (fam_fund.h): the FAM pool (the old OSA's: the hold pool by market cap, FAM's
    // default pool settings) plus --symbols; every entry missing or older than --max-age-h is read again.
    // A216: plus every symbol the FAM plan run analyzes (the plan books, watch lists and hot up names of every core,
    // model_symbols: the set `market history --model fam` fetches bars for). The pool alone left the plan books' and
    // watch lists' companies to age past the model's 72 hours, and the run skipped them (no fundamentals, no price)
    Ts now = now_or(opt);
    std::vector<std::string> syms = split(opt["--symbols"]);
    std::string pool_from;
    OJ model_info;
    if(!opt.count("--no-pool")) {
      hdata::PoolSettings ps;
      ps.pool = 120;
      ps.rank_by = "market_cap";
      ps.min_price = 0;   // no price rule
      ps.min_market_cap = 10e9;
      ps.min_dollar_volume = 10e6;
      std::string tables = (in.empty() ? out : in) + "/var/stock_market_data";
      auto pool = hdata::stock_pool(tables, std::string(repo_dir) + "/osa_prod/cpp/src/data/hold/seed_pool.txt", ps, static_cast<double>(now),
                                    [](const std::string &, const std::string &) {});
      pool_from = pool.second;
      for(auto &row : pool.first) syms.push_back(row.ticker);
      // A218: the TAM cards' companies next (before the cap of 300 can cut them): every TAM card links its company report
      std::vector<std::string> cards = hdata::card_symbols(out, in, "tam");
      for(auto &t : cards)
        if(std::find(syms.begin(), syms.end(), t) == syms.end()) syms.push_back(t);
      model_info["tam_cards"] = cards.size();
      // A240: the first nightly FAM data job freezes the day's hot up names; the history job and the plan runs use them
      std::string fz = freeze_path(opt, prod_root, "fam", replay);
      if(!fz.empty()) model_info["hot_freeze"] = write_freeze("fam", prod_root, in, out, repo_dir, now, fz, "fam-fundamentals");
      ModelSymbols ms = model_symbols("fam", prod_root, in, out, repo_dir, now, opt.count("--now") > 0, fz);
      for(auto &t : ms.symbols)
        if(std::find(syms.begin(), syms.end(), t) == syms.end()) syms.push_back(t);
      OJ keep = model_info;
      model_info = ms.info;
      model_info["tam_cards"] = keep["tam_cards"];
      if(keep.contains("hot_freeze")) model_info["hot_freeze"] = keep["hot_freeze"];
    }
    famfund::FamFundConfig fc;
    if(opt.count("--max-age-h")) fc.max_age_h = std::atof(opt["--max-age-h"].c_str());
    if(!replay) fc.pause = [](double s) { std::this_thread::sleep_for(std::chrono::milliseconds(static_cast<long>(s * 1000))); };
    double epoch = opt.count("--epoch") ? std::atof(opt["--epoch"].c_str()) : static_cast<double>(now);
    data::ProviderChain chain(chain_of("fundamentals", "fundamentals_fam"), prod_root);
    famfund::FamFundReport r = famfund::fam_fundamentals_cycle(chain, *f, fc, out, prod_root, syms, now, epoch);
    OJ j = {{"chain", cycle_json(r.cycle)}, {"pool", pool_from}, {"symbols", r.symbols}, {"fresh", r.fresh}, {"written", r.written},
            {"failed", r.failed}, {"files", r.files}, {"log", r.log}};
    if(r.partial.is_object()) j["partial"] = r.partial;   // A241
    if(!model_info.empty()) j["model_symbols"] = model_info;
    if(!replay) save_status(prod_root, "fam-fundamentals", now, j, r.cycle.ok);
    std::cout << py_dumps(j) << "\n";
    return r.cycle.held ? 2 : r.cycle.ok ? 0 : 1;
  }
  if((cmd == "feed" || cmd == "quotes") && in.empty()) {
    std::cerr << "osa_services market " << cmd << ": the SIP lists are read from the old OSA's data root: set $OSA_DATA or --in\n";
    return 2;
  }

  if(cmd == "feed") {
    Feed feed(out, in, cfg.feed);
    data::ProviderChain qchain(chain_of("quotes", "quotes"), prod_root);
    feed.set_hold_symbols_file(prod_root + "/var/hold/hold_symbols.json");   // D45: the hold books' symbols (the hold step writes it)
    feed.set_day_symbols_file(prod_root + "/var/cores/day_symbols.json");    // A123: the day cores' held / working symbols
    feed.add_symbols_file(prod_root + "/var/hold/hold_symbols_ai.json");     // A210: the ai group manager's (osa manager --group ai)
    feed.add_symbols_file(prod_root + "/var/cores/day_symbols_ai.json");
    feed.add_symbols_file(prod_root + "/var/news/news_symbols.json");        // A479: the stocks with strong news now (news hot list)
    std::vector<std::string> extra = split(opt["--symbols"]);
    if(replay || opt.count("--once")) {
      Ts now = now_or(opt);
      feed.set_chain(bar_sources(qchain, now));
      FeedReport r = feed.poll(*f, now, extra);
      OJ cj = record(qchain, now, r.tally);
      if(!cj.is_null()) std::cerr << "quotes chain: " << py_dumps(cj) << "\n";
      if(!replay) save_status(prod_root, "feed", now, r.json(), r.failed == 0);
      std::cout << py_dumps(r.json()) << "\n";
      return 0;
    }
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);
    while(!g_stop) {
      Ts start = static_cast<Ts>(std::time(nullptr));
      gate.reset();
      feed.set_chain(bar_sources(qchain, start));
      FeedReport r = feed.poll(*f, start, extra);
      record(qchain, start, r.tally);
      bool ok = r.failed == 0;
      save_status(prod_root, "feed", start, r.json(), ok);
      J st;
      read_json(prod_root + "/market/status/feed.json", st);
      if(!ok && st.value("failures_in_row", 0) >= cfg.feed.alert_after_failed_polls)
        news::raise_alert(prod_root, start, "market_feed_failing", "error", "market feed: bars failed in " +
                          std::to_string(st.value("failures_in_row", 0)) + " polls in a row: " + r.error.substr(0, 200));
      std::cout << cal::et_iso(start) << " poll: " << py_dumps(r.json()) << "\n" << std::flush;
      while(!g_stop && static_cast<Ts>(std::time(nullptr)) - start < cfg.feed.every_sec) std::this_thread::sleep_for(std::chrono::milliseconds(250));
    }
    return 0;
  }

  if(cmd == "quotes") {
    Ts now = now_or(opt);
    long usec = opt.count("--usec") ? std::atol(opt["--usec"].c_str()) : 0;
    if(!replay && !opt.count("--now")) {
      struct timeval tv;
      gettimeofday(&tv, nullptr);
      now = tv.tv_sec;
      usec = tv.tv_usec;
    }
    std::function<void()> pause;
    if(!replay) pause = [] { std::this_thread::sleep_for(std::chrono::seconds(2)); };
    QuotesReport r = quotes_poll(*f, cfg.quotes, in, out, now, usec, pause);
    OJ j = {{"picks", r.picks}, {"wrote", r.wrote}, {"requests", r.requests}, {"note", r.note}};
    if(!r.missing.empty()) j["missing"] = r.missing;
    if(!replay) save_status(prod_root, "quotes", now, j, r.rc == 0);
    std::cout << py_dumps(j) << "\n";
    return r.rc;
  }

  if(cmd == "history") {
    std::string model = opt["--model"];
    if(model != "tam" && model != "fam") {
      std::cerr << "history needs --model tam|fam\n";
      return 64;
    }
    std::vector<std::string> syms = split(opt["--symbols"]);
    Ts hnow = now_or(opt);
    OJ j = OJ::object();
    if(opt.count("--symbols-file")) {
      std::string text;
      if(!read_text(opt["--symbols-file"], text)) {
        std::cerr << "cannot read " << opt["--symbols-file"] << "\n";
        return 2;
      }
      for(auto &w : list_words(text)) syms.push_back(w);
    } else if(syms.empty()) {
      // A101: the hold model's symbols (model_symbols above); A245: TAM's only nightly data job freezes the TAM hot up
      // names of its period first (FAM's is frozen by fam-fundamentals, before)
      std::string fz = freeze_path(opt, prod_root, model, replay);
      OJ hfz;
      if(model == "tam" && !fz.empty()) hfz = write_freeze("tam", prod_root, in, out, repo_dir, hnow, fz, "history");
      ModelSymbols ms = model_symbols(model, prod_root, in, out, repo_dir, hnow, opt.count("--now") > 0, fz);
      syms = ms.symbols;
      j["symbols"] = ms.info;
      if(!hfz.is_null()) j["symbols"]["hot_freeze"] = hfz;
      if(ms.none) {   // SPY alone: no pool, plan or watch list was found
        std::cerr << "history: no " << model << " symbols (no pool, plan or watch list under " << (in.empty() ? out : in) << ", no fresh "
                  << hdata::hold_symbols_file(prod_root, model) << ")\n";
        return 2;
      }
    }
    // a start is YYYY-MM-DD or N (calendar days back from now, as the hold run counts them)
    for(const char *k : {"--start-1d", "--start-60m"}) {
      if(!opt.count(k)) continue;
      std::string v = opt[k];
      if(!v.empty() && v.find('-') == std::string::npos && std::all_of(v.begin(), v.end(), ::isdigit))
        opt[k] = day_iso(et_day(hnow - std::atol(v.c_str()) * 86400L));
    }
    std::vector<std::string> dropped;
    syms = keep_valid(syms, dropped);
    if(syms.empty() || !opt.count("--start-1d")) return usage();
    std::string path = opt.count("--out-file") ? opt["--out-file"] : out + "/var/osa_hold/" + model + "/bars_latest.json";
    HoldHistory h;
    data::ProviderChain hchain(chain_of("quotes", "quotes_history_" + model), prod_root);
    std::vector<std::string> hsrc = bar_sources(hchain, hnow);
    SourceTally tally;
    size_t got_1d = 0;
    try {
      BarsResult d = fetch_history(*f, hsrc, "1d", opt["--start-1d"], syms, hnow);
      tally.add(d);
      h.add("1d", d.bars);
      got_1d = d.bars.size();
      j["1d"] = {{"symbols", d.bars.size()}, {"missing", d.missing.size()}, {"failed", d.failed}};
      if(opt.count("--start-60m")) {
        BarsResult m = fetch_history(*f, hsrc, "60m", opt["--start-60m"], syms, hnow);
        tally.add(m);
        h.add("60m", m.bars);
        j["60m"] = {{"symbols", m.bars.size()}, {"missing", m.missing.size()}, {"failed", m.failed}};
      }
    } catch(const std::exception &e) {
      std::cerr << "history: " << e.what() << "\n";
      return 64;
    }
    // A162: an outage, a 429 or every provider resting gives few or no bars: never replace a good bars file with
    // that (the hold plans and the hold cores read it). Under half the symbols answered (--min-coverage, 0..1): the
    // old file stays, the status is a failure and the exit 1.
    double min_cov = 0.5;
    if(opt.count("--min-coverage")) min_cov = std::atof(opt["--min-coverage"].c_str());
    if(!(min_cov >= 0 && min_cov <= 1)) min_cov = 0.5;
    if(got_1d == 0 || static_cast<double>(got_1d) < min_cov * static_cast<double>(syms.size())) {
      std::error_code xec;
      bool have_old = std::filesystem::exists(path, xec);
      std::string why = "only " + std::to_string(got_1d) + " of " + std::to_string(syms.size()) + " symbols have daily bars";
      j["refused"] = why + (have_old ? ": the previous file is kept" : ": nothing written");
      OJ cj = record(hchain, hnow, tally);
      if(!cj.is_null()) j["chain"] = cj;
      if(!replay) save_status(prod_root, "history", now_or(opt), j, false);
      std::cerr << "history: " << why << (have_old ? "; " + path + " kept" : "") << "\n";
      std::cout << py_dumps(j) << "\n";
      return 1;
    }
    if(!atomic_write(path, h.text())) {
      std::cerr << "cannot write " << path << "\n";
      return 3;
    }
    j["file"] = path;
    OJ cj = record(hchain, hnow, tally);
    if(!cj.is_null()) j["chain"] = cj;
    if(!replay) save_status(prod_root, "history", now_or(opt), j, true);
    std::cout << py_dumps(j) << "\n";
    return 0;
  }

  // info-table: the whole-market table, taken only when its first line is the header
  news::Response resp = f->get(sources::info_table_request());
  OJ j = OJ::object();
  bool ok = resp.status == 200 && sources::table_head_ok(resp.body);
  if(ok) {
    std::string path = out + "/var/osa_market_reader/finviz_info.csv";
    ok = atomic_write(path, resp.body);
    j["file"] = path;
    j["rows"] = static_cast<long long>(std::count(resp.body.begin(), resp.body.end(), '\n'));
  } else {
    j["error"] = resp.status == 200 ? "no table in the export (check the token or subscription)" : resp.error.empty() ? "HTTP " + std::to_string(resp.status) : resp.error;
  }
  if(!replay) save_status(prod_root, "info-table", now_or(opt), j, ok);
  std::cout << py_dumps(j) << "\n";
  return ok ? 0 : 1;
}

}  // namespace osa::market
