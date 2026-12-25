// SPDX-License-Identifier: GPL-3.0-or-later
#include "output_root.h"
#include "hold_cli.h"

#include <ctime>
#include <filesystem>
#include <iostream>
#include <map>
#include <regex>
#include <set>

#include "hold_run.h"
#include "hold_tools.h"
#include "json_io.h"

namespace osa::hdata {

namespace fs = std::filesystem;

namespace {
int usage(const std::string &why = "") {
  if(!why.empty()) std::cerr << "osa_services hold: " << why << "\n";
  std::cerr << "usage: osa_services hold tam|fam run|follow|watchlists [--core NAME] [--now ISO] [--bars FILE] [--hot FILE|none]\n"
               "       [--hot-freeze FILE|none] [--params FILE] [--osa-data DIR] [--core-in DIR] [--out DIR] [--user NAME] [--no-watchlists] [--log FILE] [TICKER ...]\n"
               "       osa_services hold tam|fam compare CORE\n"
               "       osa_services hold tam|fam promote CORE [--apply] [--force]\n";
  return 64;
}
std::string env(const char *k) {
  const char *v = std::getenv(k);
  return v ? v : "";
}
bool path_exists(const fs::path &p) {
  std::error_code ec;
  return fs::exists(p, ec);
}
// the output root must not be (or be under) the old OSA's data root
bool inside(const fs::path &a, const fs::path &b) {
  std::error_code ec;
  fs::path x = fs::weakly_canonical(a, ec), y = fs::weakly_canonical(b, ec);
  auto r = x.lexically_relative(y);
  return !r.empty() && *r.begin() != "..";
}
int tools(int argc, char **argv) {   // compare | promote CORE (hold_tools.h)
  ToolConfig c;
  c.model = argv[0];
  const std::string cmd = argv[1];
  for(int i = 2; i < argc; i++) {
    const std::string a = argv[i];
    if(cmd == "promote" && a == "--apply") c.apply = true;
    else if(cmd == "promote" && a == "--force") c.force = true;
    else if(c.core.empty() && std::regex_match(a, std::regex("^[A-Za-z0-9_][A-Za-z0-9_-]*$"))) c.core = a;
    else return usage("unknown option " + a);
  }
  if(c.core.empty()) return usage(cmd + " needs a test core");
  c.prod_root = data_root();
  c.osa_root = env("OSA_DATA");
  if(c.prod_root.empty() || c.osa_root.empty()) {
    std::cerr << "osa_services hold: $OSA_PROD_DATA and $OSA_DATA must be set\n";
    return 2;
  }
  c.output_root = read_output_root(c.prod_root).root;
  c.now = static_cast<Ts>(std::time(nullptr));
  return cmd == "compare" ? compare(c, std::cout) : promote(c, std::cout);
}
}  // namespace

int hold_main(int argc, char **argv, const char *repo_dir) {
  if(argc < 2) return usage();
  RunConfig cfg;
  cfg.model = argv[0];
  std::string cmd = argv[1];
  if(cfg.model != "tam" && cfg.model != "fam") return usage("unknown model " + cfg.model);
  if(cmd == "compare" || cmd == "promote") return tools(argc, argv);
  if(cmd == "run") cfg.mode = RunConfig::Full;
  else if(cmd == "follow") cfg.mode = RunConfig::Follow;
  else if(cmd == "watchlists") cfg.mode = RunConfig::WatchlistsOnly;
  else return usage("unknown command " + cmd);
  std::map<std::string, std::string> opt;
  for(int i = 2; i < argc; i++) {
    std::string a = argv[i];
    if(a == "--no-watchlists") cfg.watchlists = false;
    else if(a.rfind("--", 0) == 0) {
      if(i + 1 >= argc) return usage(a + " needs a value");
      opt[a] = argv[++i];
    } else {
      for(auto &c : a) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
      cfg.extra.push_back(a);
    }
  }
  static const std::set<std::string> known = {"--core", "--now", "--bars", "--hot", "--hot-freeze", "--params", "--osa-data", "--core-in", "--out", "--user", "--log"};
  for(const auto &kv : opt)
    if(!known.count(kv.first)) return usage("unknown option " + kv.first);
  std::string prod_root = data_root();
  if(prod_root.empty()) {
    std::cerr << "osa_services hold: $OSA_PROD_DATA is not set (osa_prod never guesses its data root)\n";
    return 2;
  }
  if(opt.count("--core")) cfg.core = opt["--core"];
  if(!std::regex_match(cfg.core, std::regex("^[A-Za-z0-9_-]+$"))) return usage("bad core name " + cfg.core);
  bool main_core = cfg.core == "main";
  cfg.osa_root = opt.count("--osa-data") ? opt["--osa-data"] : env("OSA_DATA");
  if(cfg.osa_root.empty()) {
    std::cerr << "osa_services hold: no the old OSA data root to read (--osa-data or $OSA_DATA)\n";
    return 2;
  }
  fs::path osa = cfg.osa_root;
  std::string output_root = read_output_root(prod_root).root;
  CorePaths paths = core_paths(prod_root, cfg.osa_root, output_root, cfg.model, cfg.core);
  cfg.core_in = opt.count("--core-in") ? opt["--core-in"] : paths.core_in;
  cfg.out_root = opt.count("--out") ? opt["--out"] : paths.out_root;
  if(!output_allowed(prod_root, cfg.out_root, cfg.osa_root) || !output_allowed(prod_root, cfg.out_root, cfg.core_in)) {
    std::cerr << "osa_services hold: the output root " << cfg.out_root << " is inside the old OSA's data root: refused\n";
    return 2;
  }
  if(!main_core && !path_exists(cfg.core_in) && !path_exists(cfg.out_root)) return usage("no core " + cfg.core + " for " + cfg.model);
  cfg.bars_file = opt.count("--bars") ? opt["--bars"] : (osa / "var" / "osa_hold" / cfg.model / "bars_latest.json").string();
  cfg.splits_file = opt.count("--bars") ? "" : osa::splits_path(cfg.osa_root);   // A433; a run on given bars applies none
  if(opt.count("--hot")) cfg.hot_file = opt["--hot"] == "none" ? "" : opt["--hot"];
  else cfg.hot_file = (osa / "news" / "hot" / "hot_list.json").string();
  // A240: a FAM full run on the default roots takes its hot candidates from the day's freeze (market fam-fundamentals
  // writes it before the nightly data jobs); A245: a TAM full run from its period's freeze (market history --model tam
  // writes it); --hot-freeze names another file, none = the live hot list
  if(opt.count("--hot-freeze")) cfg.hot_freeze_file = opt["--hot-freeze"] == "none" ? "" : opt["--hot-freeze"];
  else if((cfg.model == "fam" || cfg.model == "tam") && cfg.mode == RunConfig::Full && !opt.count("--hot") && !opt.count("--out") && !opt.count("--core-in") &&
          !opt.count("--bars"))
    cfg.hot_freeze_file = hot_freeze_file(prod_root, cfg.model);
  cfg.params_file = opt.count("--params") ? opt["--params"] : paths.params_file;
  cfg.seed_file = (fs::path(repo_dir) / "osa_prod" / "cpp" / "src" / "data" / "hold" / "seed_pool.txt").string();
  if(opt.count("--user")) cfg.only_user = opt["--user"];
  if(opt.count("--now")) {
    auto t = parse(opt["--now"]);
    if(!t) return usage("bad --now " + opt["--now"]);
    cfg.now = *t;
  } else {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    cfg.now = static_cast<Us>(ts.tv_sec) * US + ts.tv_nsec / 1000;
  }
  cfg.log_file = opt.count("--log") ? opt["--log"]
                                    : (fs::path(prod_root) / "logs" / ("hold_" + cfg.model + "_" + cfg.core + "_" + strf(cfg.now, "%Y%m%d") + ".log")).string();
  // 12/24: the missing-data streak of a full run on the default roots (a test or replay with --out / --core-in keeps none)
  if(cfg.mode == RunConfig::Full && !opt.count("--out") && !opt.count("--core-in"))
    cfg.miss_file = (fs::path(prod_root) / "var" / "hold" / ("missing_" + cfg.model + "_" + cfg.core + ".json")).string();
  RunResult r = run_hold(cfg);
  if(!r.error.empty()) std::cerr << "osa_services hold: " << r.error << "\n";
  if(!r.miss_text.empty()) std::cerr << "osa_services hold: " << (r.rc == 2 ? "FAIL: " : "WARN: ") << r.miss_text << "\n";
  std::cout << cfg.model << " " << cfg.core << " " << cmd << ": " << r.analyzed << " analyzed, " << r.failed << " failed" << (r.short_history ? " (" + std::to_string(r.short_history) + " too-short history)" : std::string()) << ", " << r.written.size()
            << " files, top";
  for(const auto &t : r.picks) std::cout << " " << t;
  std::cout << "\n";
  if(!r.late_hot.empty() && !cfg.hot_freeze_file.empty()) {
    std::string why;
    std::cout << cfg.model << " " << cfg.core << " " << cmd << ": joined the hot list after the freeze, analyzed next night:";
    for(const auto &t : r.late_hot) std::cout << " " << t;
    std::cout << "\n";
    if(!add_late_hot(cfg.hot_freeze_file, freeze_period(cfg.model, cfg.now), r.late_hot, why) && !why.empty())
      std::cerr << "osa_services hold: cannot write " << cfg.hot_freeze_file << ": " << why << "\n";
  }
  // A101: the symbols `market history` fetches for this model (every core's pool, plans and watch lists), written
  // after a full or follow run that used the default roots (a test or replay with --out / --core-in leaves it alone)
  if((r.rc == 0 || r.rc == 2) && cfg.mode != RunConfig::WatchlistsOnly && !opt.count("--out") && !opt.count("--core-in")) {
    SymbolsConfig sc;
    sc.model = cfg.model;
    sc.prod_root = prod_root;
    sc.osa_root = cfg.osa_root;
    sc.output_root = output_root;
    sc.seed_file = cfg.seed_file;
    sc.hot_file = cfg.hot_file;
    sc.now = cfg.now;
    SymbolsResult s = hold_model_symbols(sc);
    std::string path = hold_symbols_file(prod_root, cfg.model), why;
    if(s.symbols.size() <= 1) std::cerr << "osa_services hold: no symbols for " << path << ": left as it was\n";
    else if(!osa::atomic_write(path, hold_symbols_text(s, cfg.model, cfg.now), &why))
      std::cerr << "osa_services hold: cannot write " << path << ": " << why << "\n";
  }
  return r.rc;
}

}  // namespace osa::hdata
