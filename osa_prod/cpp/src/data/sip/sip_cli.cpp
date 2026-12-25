// SPDX-License-Identifier: GPL-3.0-or-later
#include "output_root.h"
#include "sip_cli.h"

#include <sys/stat.h>

#include <cstdlib>
#include <ctime>
#include <memory>
#include <filesystem>
#include <iostream>
#include <chrono>
#include <map>
#include <set>

#include "calendar.h"
#include "chart_retention.h"
#include "json_io.h"
#include "sip_conf_cli.h"
#include "sip_core_lists.h"
#include "sip_fast_gainers.h"
#include "sip_outputs.h"
#include "sip_pages.h"
#include "sip_plan_settings.h"
#include "sip_run.h"

namespace fs = std::filesystem;

namespace osa::sip {

namespace {
int usage() {
  std::cerr << "usage: osa_services sip run (--inputs DIR | --latest) [--core NAME] [--data DIR] [--work DIR]\n"
               "                          [--corrections FILE (replay of a recorded the old OSA run only)] [--no-archive]\n"
               "                          [--charts]\n"
               "       osa_services sip charts prune [--core NAME] [--data DIR] [--days N] [--dry-run] [--now UTC_SECONDS]\n"
               "                                  (docs/sip_charts.md)\n"
               "       osa_services sip cores (--inputs DIR | --latest) [--data DIR] [--force] [--dry-run] [--now UTC_SECONDS]\n"
               "                                  each core's own lists from one production run (docs/sip_plan.md)\n"
               "       osa_services sip compare --expected FILE --got FILE      (docs/sip_plan.md)\n"
               "       osa_services sip one-entry --in FILE --out FILE          a published list in the one-entry form\n"
               "                                  (docs/sip_plan.md \"One entry\"; never under the old OSA's data)\n"
               "       osa_services sip pages --from DIR --out DIR [--one-entry] [--regime FILE] [--no-charts]\n"
               "                                  the site pages and their summary timelines from lists already\n"
               "                                  published under DIR (the website preview; docs/sip_pages.md; never\n"
               "                                  under the old OSA's data)\n"
               "       osa_services sip fast-gainers [--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F]\n"
               "                                  [--now UTC_SECONDS]\n"
               "       osa_services sip outcomes | seed-outcomes | confidence | validate | session_scores   (docs/sip_confidence.md)\n";
  return 64;
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
bool is_main_core(const std::string &c) { return c.empty() || c == "main" || c == "public"; }

// a is b or below b (both made absolute and normal)
bool under(const std::string &a, const std::string &b) {
  if(a.empty() || b.empty()) return false;
  std::error_code ec;
  fs::path pa = fs::weakly_canonical(fs::absolute(a), ec), pb = fs::weakly_canonical(fs::absolute(b), ec);
  auto ia = pa.begin(), ib = pb.begin();
  for(; ib != pb.end(); ++ia, ++ib) {
    if(ib->empty()) continue;
    if(ia == pa.end() || *ia != *ib) return false;
  }
  return true;
}
}  // namespace

// The newest recorded run inputs folder of a core (the old OSA's driver work folders, read only); "" when none
std::string latest_inputs(const std::string &osa_data, const std::string &core) {
  fs::path dir = fs::path(osa_data);
  if(!is_main_core(core)) dir /= fs::path("cores") / core;
  dir /= "var/osa_sip_run_cpp/driver";
  std::error_code ec;
  std::set<std::string> stamps;
  for(auto &e : fs::directory_iterator(dir, ec))
    if(e.is_directory(ec) && fs::exists(e.path() / "inputs/meta.json", ec)) stamps.insert(e.path().filename().string());
  return stamps.empty() ? "" : (dir / *stamps.rbegin() / "inputs").string();
}

int sip_main(int argc, char **argv, const char *repo_dir) {
  if(argc < 1) return usage();
  std::string cmd = argv[0];
  if(cmd == "cores") return core_lists_main(std::vector<std::string>(argv + 1, argv + argc), repo_dir);   // sip_core_lists.h
  std::map<std::string, std::string> opt;
  int first = 1;
  if(cmd == "charts") {
    if(argc < 2 || std::string(argv[1]) != "prune") return usage();
    first = 2;
  }
  for(int i = first; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--latest" || a == "--no-archive" || a == "--close" || a == "--charts" || a == "--dry-run" || a == "--one-entry" ||
       a == "--no-charts") opt[a] = "1";
    else if(a.rfind("--", 0) == 0 && i + 1 < argc) opt[a] = argv[++i];
    else return usage();
  }
  if(osa::sipconf::is_conf_command(cmd)) return osa::sipconf::conf_main(cmd, opt);
  if(cmd == "compare") {
    if(!opt.count("--expected") || !opt.count("--got")) return usage();
    std::string a, b;
    if(!read_text(opt["--expected"], a) || !read_text(opt["--got"], b)) { std::cerr << "osa_services sip: cannot read a file\n"; return 1; }
    std::string d = compare_plan_csv(a, b);
    std::cout << (d.empty() ? "same" : "differ: " + d) << "\n";
    return d.empty() ? 0 : 1;
  }
  if(cmd == "one-entry") {                    // a list the old OSA published, in the one-entry form (D20): the preview
    if(!opt.count("--in") || !opt.count("--out")) return usage();
    std::string osa = env("OSA_DATA");
    if(under(opt["--out"], env("HOME") + "/osa_data") || (!osa.empty() && under(opt["--out"], osa))) {
      std::cerr << "osa_services sip: refused: " << opt["--out"] << " is under the old OSA's data (read only)\n";
      return 2;
    }
    std::string text, out, why;
    if(!read_text(opt["--in"], text)) { std::cerr << "osa_services sip: cannot read " << opt["--in"] << "\n"; return 1; }
    if(!one_entry_list_csv(text, out, why)) { std::cerr << "osa_services sip: " << opt["--in"] << ": " << why << "\n"; return 1; }
    if(!atomic_write(opt["--out"], out, &why)) { std::cerr << "osa_services sip: " << why << "\n"; return 1; }
    return 0;
  }
  if(cmd == "pages") {                        // the site pages from lists already published (D60: never a replay)
    if(!opt.count("--from") || !opt.count("--out")) return usage();
    std::string osa = env("OSA_DATA");
    if(under(opt["--out"], env("HOME") + "/osa_data") || (!osa.empty() && under(opt["--out"], osa)) || under(opt["--out"], opt["--from"])) {
      std::cerr << "osa_services sip: refused: " << opt["--out"] << " is under the old OSA's data or under --from (read only)\n";
      return 2;
    }
    pages::PublishedOptions po;
    po.from = opt["--from"];
    po.out = opt["--out"];
    po.legacy = !opt.count("--one-entry");
    if(opt.count("--regime")) po.regime = opt["--regime"];
    po.charts = !opt.count("--no-charts");
    pages::PublishedResult pr = pages::render_published(po);
    J out = {{"from", po.from}, {"out", po.out}, {"legacy_columns", po.legacy}, {"files", pr.files}, {"missing", pr.missing},
             {"charts", pr.charts}, {"errors", pr.errors}};
    std::cout << out.dump(1) << "\n";
    return pr.errors.empty() ? 0 : 1;
  }
  if(cmd == "fast-gainers") {
    std::string prod_root = data_root(), osa = env("OSA_DATA");
    FastGainersPass p;
    p.driver_dir = opt.count("--driver") ? opt["--driver"] : (osa.empty() ? "" : osa + "/var/osa_sip_run_cpp/driver");
    if(opt.count("--out")) p.out = opt["--out"];
    else if(!prod_root.empty()) p.out = prod_root + "/var/sip/fast_gainers";
    else { std::cerr << "osa_services sip: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n"; return 2; }
    if(under(p.out, osa) || under(p.out, env("HOME") + "/osa_data")) { std::cerr << "osa_services sip: refused: --out is the old OSA's data\n"; return 2; }
    if(opt.count("--top")) p.top = std::atoi(opt["--top"].c_str());
    if(opt.count("--min-move")) p.min_move = std::atof(opt["--min-move"].c_str());
    p.now_utc = opt.count("--now") ? std::atoll(opt["--now"].c_str()) : (int64_t)std::time(nullptr);
    p.log = [](const std::string &lv, const std::string &line) { std::cout << lv << " " << line << "\n"; };
    std::unique_ptr<GainersScan> scan;
    if(opt.count("--recorded")) scan.reset(new RecordedScan(opt["--recorded"]));
    else {
      // the market data service's scan (`osa_services market gainers`, through the quotes chain), when osa_prod owns the
      // feeds and the scan is at most 10 minutes old; else no scan
      std::string why, path = read_output_root(prod_root).root + "/var/osa_sip/scan/alpaca_scan.json";
      std::error_code ec;
      auto mt = fs::last_write_time(path, ec);
      bool fresh = !ec && std::chrono::duration_cast<std::chrono::seconds>(fs::file_time_type::clock::now() - mt).count() <= 600;
      if(osa_owns_feeds(prod_root, why) && fresh) scan.reset(new RecordedScan(path));
      else scan.reset(new DisabledScan(fresh ? why : why + "; no scan file under 10 minutes old at " + path));
    }
    bool ok = false;
    fast_gainers_pass(p, *scan, ok);
    // 12/24 04:00:15: the pass ran beside the day's first gainers scan (market_gainers, same minute), on the
    // evening's file: in the first 10 minutes of the pre-market that is a wait (the next pass at 04:05 has it), not a
    // failure; a stale scan after them fails as before
    if(!ok && !opt.count("--recorded")) {
      std::string path = read_output_root(prod_root).root + "/var/osa_sip/scan/alpaca_scan.json";
      struct stat st {};
      Ts scan_t = ::stat(path.c_str(), &st) == 0 ? static_cast<Ts>(st.st_mtime) : 0;
      if(cal::before_first_input(static_cast<Ts>(p.now_utc), scan_t, kFirstScanGraceMin)) {
        std::cout << "INFO fast gainers: waiting for the day's first gainers scan (not a failure before " << cal::hhmm(240 + kFirstScanGraceMin) << ")\n";
        return 0;
      }
    }
    return ok ? 0 : 1;
  }
  if(cmd == "charts") {                       // the chart retention rule (chart_retention.h)
    std::string core = opt.count("--core") ? opt["--core"] : "", prod_root = data_root(), root;
    if(opt.count("--data")) root = opt["--data"];
    else if(prod_root.empty()) { std::cerr << "osa_services sip: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n"; return 2; }
    else root = read_output_root(prod_root).root + (is_main_core(core) ? std::string() : "/cores/" + core);   // where the run draws
    std::string osa = env("OSA_DATA");
    if(!output_allowed(prod_root, root, osa) || !output_allowed(prod_root, root, env("HOME") + "/osa_data")) {
      std::cerr << "osa_services sip: refused: " << root << " is the old OSA's data root (osa_prod prunes its own charts only, until the "
                   "takeover hands the root over)\n";
      return 2;
    }
    charts::ChartsConfig cfg;
    std::string why;
    if(!charts::load_charts_config(prod_root, cfg, why)) { std::cerr << "osa_services sip: " << why << " (nothing removed)\n"; return 2; }
    long days = cfg.retention_days;
    if(opt.count("--days")) {
      char *end = nullptr;
      days = std::strtol(opt["--days"].c_str(), &end, 10);
      if(!end || *end || days < 1 || days > 90) { std::cerr << "osa_services sip: --days must be 1..90\n"; return 64; }
    }
    Ts now = opt.count("--now") ? (Ts)std::atoll(opt["--now"].c_str()) : (Ts)std::time(nullptr);
    charts::PruneResult r = charts::prune_charts(root, days, now, opt.count("--dry-run") > 0);
    if(!r.ok) { std::cerr << "osa_services sip: charts prune: " << r.error << "\n"; return 1; }
    J out = {{"data", root}, {"days", days}, {"dry_run", opt.count("--dry-run") > 0}, {"removed", r.removed.size()},
             {"bytes", r.bytes}, {"kept", r.kept}};
    if(opt.count("--dry-run")) out["would_remove"] = r.removed;
    std::cout << out.dump(1) << "\n";
    return 0;
  }
  if(cmd != "run") return usage();
  std::string core = opt.count("--core") ? opt["--core"] : "";
  RunOptions o;
  if(opt.count("--inputs")) o.inputs = opt["--inputs"];
  else if(opt.count("--latest")) {
    std::string osa = env("OSA_DATA");
    if(osa.empty()) { std::cerr << "osa_services sip: --latest needs $OSA_DATA (the old OSA's data, read only)\n"; return 2; }
    o.inputs = latest_inputs(osa, core);
    if(o.inputs.empty()) { std::cerr << "osa_services sip: no recorded run inputs for core '" << core << "'\n"; return 1; }
  } else return usage();
  if(opt.count("--data")) o.data_root = opt["--data"];
  else {
    std::string prod_root = data_root();
    if(prod_root.empty()) { std::cerr << "osa_services sip: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n"; return 2; }
    o.data_root = read_output_root(prod_root).root + (is_main_core(core) ? std::string() : "/cores/" + core);
  }
  std::string osa = env("OSA_DATA");
  if(!output_allowed(data_root(), o.data_root, osa) || !output_allowed(data_root(), o.data_root, env("HOME") + "/osa_data")) {
    std::cerr << "osa_services sip: refused: " << o.data_root << " is the old OSA's data root (osa_prod writes staging until the takeover hands the root over)\n";
    return 2;
  }
  if(opt.count("--work")) o.work = opt["--work"];
  if(opt.count("--corrections")) o.corrections = opt["--corrections"];
  o.archive = !opt.count("--no-archive");
  std::string pwhy;
  if(!apply_plan_settings(o, data_root(), repo_dir ? repo_dir : "", pwhy)) {   // etc/sip_plan.json (one entry, D20)
    std::cerr << "osa_services sip: " << pwhy << "\n";
    return 1;
  }
  if(opt.count("--charts")) {                 // etc/charts.json: dpi, the dated copies, the plan charts
    charts::ChartsConfig cfg;
    std::string why;
    if(!charts::load_charts_config(data_root(), cfg, why)) { std::cerr << "osa_services sip: " << why << "\n"; return 2; }
    o.charts = true;
    o.chart_dpi = cfg.dpi;
    o.chart_archive = cfg.archive_copies && o.archive;
    o.plan_charts = cfg.plan_charts;
  }
  RunResult r = run_plan(o);
  if(r.rc != 0 && r.rc != 4) { std::cerr << "osa_services sip: " << r.error << "\n"; return r.rc; }
  J out = {{"rc", r.rc}, {"stamp", r.stamp}, {"phase", r.phase}, {"session_day", r.session_day}, {"scored", r.scored},
           {"failed", r.failed}, {"day_picks", r.day_picks}, {"session_picks", r.session_picks},
           {"short_picks", r.short_picks}, {"charts", {{"intraday", r.charts_intraday}, {"plan", r.charts_plan}, {"summary", r.charts_summary},
           {"failed", r.charts_failed}}}, {"data", o.data_root}, {"inputs", o.inputs},
           {"corrections", r.corrections.empty() ? J("none") : J(r.corrections)},
           {"legacy_columns", o.legacy_columns}, {"files", r.files}};
  if(r.rc == 4) out["error"] = r.error;
  std::cout << out.dump(1) << "\n";
  return r.rc;
}

}  // namespace osa::sip
