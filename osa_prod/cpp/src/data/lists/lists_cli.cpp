// SPDX-License-Identifier: GPL-3.0-or-later
// osa_services lists: build one list file, show it, or show every list's status.
//
//   osa_services lists build LIST [--bars FILE] [--answers DIR] [--live] [--now EPOCH] [--staging DIR] [--osa-data DIR]
//   osa_services lists show LIST [--staging DIR]
//   osa_services lists status
//   osa_services lists picks add|remove|list|expire ...   (picks_cli.cpp)
//   osa_services lists night build [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force]
//                               [--staging DIR] [--osa-data DIR]
//   osa_services lists night show [--staging DIR]
//
// LIST: etf | premium | asset_names. --bars: recorded daily bars (the old OSA feed lines), no fetch. --answers: recorded
// provider answers (DIR/<label>.<n>.json). --live: the live fetch, only with the job lists_<LIST> enabled in
// etc/jobs.json and osa_prod owning the feeds (etc/feeds_owner.json); every job ships disabled and the old OSA owns the feeds.
// Exit 0 written, 1 failed (nothing written), 2 refused (no inputs, or a fetch in the regular session), 64 usage.
#include "output_root.h"
#include "lists_cli.h"

#include <cmath>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <iostream>
#include <map>
#include <memory>

#include "feeds_registry.h"
#include "lists_service.h"
#include "night_service.h"
#include "picks_cli.h"
#include "news_fetch_live.h"
#include "news_keys.h"
#include "sources/list_sources.h"
#include "rate_limit.h"

namespace osa::lists {

namespace {

std::string env_or(const char *k, const std::string &d) {
  const char *v = std::getenv(k);
  return v && *v ? v : d;
}

int usage() {
  std::cerr << "usage: osa_services lists build etf|premium|asset_names [--bars FILE] [--answers DIR] [--live] [--now EPOCH]\n"
               "                         [--staging DIR] [--osa-data DIR]\n"
               "       osa_services lists show LIST [--staging DIR] | status      (docs/lists.md)\n"
               "       osa_services lists picks add|remove|list|expire ...\n"
               "       osa_services lists night build [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force]\n"
               "                                   [--staging DIR] [--osa-data DIR] | night show [--staging DIR]\n";
  return 64;
}

bool job_enabled(const std::string &prod_root, const std::string &repo, const std::string &name, std::string &jobs_path) {
  jobs_path = prod_root + "/etc/jobs.json";
  J j;
  if(!read_json(jobs_path, j)) {
    jobs_path = repo + "/etc/jobs.json";
    if(!read_json(jobs_path, j)) return false;
  }
  if(!j.contains("jobs") || !j["jobs"].is_array()) return false;
  for(auto &x : j["jobs"])
    if(x.is_object() && x.value("name", "") == name) return x.value("enabled", false) == true;
  return false;
}

bool known(const std::string &list) {
  for(auto &n : list_names())
    if(n == list) return true;
  return false;
}

// osa_services lists night build|show
int night_main(int argc, char **argv) {
  if(argc < 1) return usage();
  std::string cmd = argv[0];
  std::map<std::string, std::string> opt;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--force") { opt[a] = "1"; continue; }
    if(a == "--recorded" || a == "--hot" || a == "--reports" || a == "--now" || a == "--staging" || a == "--osa-data") {
      if(i + 1 >= argc) return usage();
      opt[a] = argv[++i];
      continue;
    }
    std::cerr << "unknown argument " << a << "\n";
    return usage();
  }
  const std::string home = env_or("HOME", "");
  night::NightOptions o;
  o.prod_data = env_or("OSA_PROD_DATA", home + "/osa_prod_data");
  o.osa_data = opt.count("--osa-data") ? opt["--osa-data"] : env_or("OSA_DATA", home + "/osa_data");
  o.staging = opt.count("--staging") ? opt["--staging"] : read_output_root(o.prod_data).root;
  if(cmd == "show") {
    std::string text;
    if(!read_text(night::html_path(o.staging), text)) { std::cerr << "no overnight list: " << night::html_path(o.staging) << "\n"; return 1; }
    if(read_text(night::public_csv_path(o.staging), text)) std::cout << text;
    return 0;
  }
  if(cmd != "build") return usage();
  o.recorded = opt.count("--recorded") ? opt["--recorded"] : "";
  o.hot_list = opt.count("--hot") ? opt["--hot"] : "";
  o.reports = opt.count("--reports") ? opt["--reports"] : "";
  o.force = opt.count("--force") > 0;
  o.now = (Ts)std::floor(now_epoch());
  if(opt.count("--now")) {
    char *end = nullptr;
    double t = std::strtod(opt["--now"].c_str(), &end);
    if(!end || *end || !std::isfinite(t)) { std::cerr << "--now: seconds since the epoch\n"; return 64; }
    o.now = (Ts)std::floor(t);
  }
  night::NightResult r = night::run(o);
  (r.rc == 0 ? std::cout : std::cerr) << r.message << "\n";
  return r.rc;
}

}  // namespace

int lists_main(int argc, char **argv, const char *repo_dir) {
  if(argc < 1) return usage();
  if(std::string(argv[0]) == "picks") {
    const std::string home = env_or("HOME", "");
    return picks_main(argc - 1, argv + 1, read_output_root(env_or("OSA_PROD_DATA", home + "/osa_prod_data")).root);
  }
  if(std::string(argv[0]) == "night") return night_main(argc - 1, argv + 1);
  std::string cmd = argv[0], list;
  std::map<std::string, std::string> opt;
  for(int i = 1; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--live") { opt[a] = "1"; continue; }
    if(a == "--bars" || a == "--answers" || a == "--now" || a == "--staging" || a == "--osa-data") {
      if(i + 1 >= argc) return usage();
      opt[a] = argv[++i];
      continue;
    }
    if(!a.empty() && a[0] == '-') { std::cerr << "unknown option " << a << "\n"; return usage(); }
    if(!list.empty()) return usage();
    list = a;
  }
  const std::string home = env_or("HOME", "");
  RunOptions o;
  o.repo = repo_dir;
  o.prod_data = env_or("OSA_PROD_DATA", home + "/osa_prod_data");
  o.osa_data = opt.count("--osa-data") ? opt["--osa-data"] : env_or("OSA_DATA", home + "/osa_data");
  o.staging = opt.count("--staging") ? opt["--staging"] : read_output_root(o.prod_data).root;
  if(opt.count("--bars")) o.bars_file = opt["--bars"];

  if(cmd == "status") {
    for(auto &n : list_names()) {
      J st;
      if(!read_json(status_path(o.prod_data, n), st)) { std::cout << n << ": never built\n"; continue; }
      std::cout << n << ": last try " << st.value("last_try", "") << " rc " << st.value("last_rc", -1) << ", last success "
                << st.value("last_success", "never") << ", failures in a row " << st.value("failures_in_row", 0) << "\n  "
                << st.value("last_message", "") << "\n";
    }
    return 0;
  }
  if(!known(list)) return usage();
  if(cmd == "show") {
    std::string text;
    if(!read_text(staging_file(o.staging, list), text)) { std::cerr << "no " << list << " list: " << staging_file(o.staging, list) << "\n"; return 1; }
    std::cout << text;
    return 0;
  }
  if(cmd != "build") return usage();

  if(opt.count("--now")) {
    char *end = nullptr;
    double t = std::strtod(opt["--now"].c_str(), &end);
    if(!end || *end || !std::isfinite(t)) { std::cerr << "--now: seconds since the epoch\n"; return 64; }
    o.now_epoch = t;
    o.now = (Ts)std::floor(t);
  } else {
    o.now_epoch = now_epoch();
    o.now = (Ts)std::floor(o.now_epoch);
  }
  std::unique_ptr<DirFetcher> recorded;
  osa::news::LiveKeys keys(o.prod_data, o.repo);   // drsecrets / EPDB through etc/key_map.json (news_keys.h)
  std::unique_ptr<osa::news::CurlFetcher> live;
  std::unique_ptr<osa::data::RateGate> rate;
  if(opt.count("--answers")) {
    recorded = std::make_unique<DirFetcher>(opt["--answers"]);
    o.fetcher = recorded.get();
  } else if(opt.count("--live")) {
    std::string jobs, why;
    if(!job_enabled(o.prod_data, o.repo, job_name(list), jobs)) {
      std::cerr << "the fetch is disabled: the job " << job_name(list) << " is not enabled in " << jobs
                << " (every lists job stays disabled until the owner's takeover)\n";
      return 2;
    }
    if(!osa_owns_feeds(o.prod_data, why)) {
      std::cerr << "the fetch is disabled: " << why << "\n";
      return 2;
    }
    std::string off;   // the list builders read the paid market data feed (key record lists/alpaca)
    if(!osa::data::feed_enabled(o.prod_data, "market", "alpaca_sip", &off, o.repo)) {
      std::cerr << "the fetch is disabled: market/alpaca_sip is disabled in etc/feeds.json (" << off << ")\n";
      return 2;
    }
    live = std::make_unique<osa::news::CurlFetcher>(keys, 60, "osa_lists/1.0");
    rate = osa::data::live_rate_gate(*live, o.prod_data, o.repo);   // the shared provider rate limits (data/rate_limit.h)
    o.fetcher = rate.get();
  } else {
    std::string why;
    osa_owns_feeds(o.prod_data, why);
    o.no_fetch_why = "no live fetch without --live (" + why + ")";
  }
  RunResult r = build_list(list, o);
  (r.rc == 0 ? std::cout : std::cerr) << r.message << "\n";
  return r.rc;
}

}  // namespace osa::lists
