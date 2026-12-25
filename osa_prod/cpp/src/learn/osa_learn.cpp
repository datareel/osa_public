// SPDX-License-Identifier: GPL-3.0-or-later
// osa_learn: fills the learning database and writes its tables (learning_db.h, docs/learning_db.md).
//   osa_learn update [--day YYYY-MM-DD | --all] [--prod-data DIR]   today, one day, or every day the cores still hold
//   osa_learn tables [--prod-data DIR]                              writes the tables again
//   osa_learn import-old --from DIR [--prod-data DIR]                the old OSA's closed trades from its data folder (read only)
// With no clean start day (etc/learning.json) update stores nothing and says so. Exit 0: done, or nothing to do. 1: something could not be read or written (said on stderr). 2: usage.
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <set>
#include <string>

#include "learning_db.h"
#include "output_root.h"

using namespace osa;
namespace fs = std::filesystem;

static int usage() {
  std::fprintf(stderr, "usage: osa_learn update [--day YYYY-MM-DD | --all] [--prod-data DIR]\n       osa_learn tables [--prod-data DIR]\n"
                       "       osa_learn import-old --from DIR [--prod-data DIR]\n");
  return 2;
}

int main(int argc, char **argv) {
  if(argc < 2) return usage();
  const std::string what = argv[1];
  std::string root = data_root(), one, from;
  bool all = false;
  for(int i = 2; i < argc; i++) {
    const std::string a = argv[i];
    if(a == "--all") all = true;
    else if(a == "--day" && i + 1 < argc) one = argv[++i];
    else if(a == "--from" && i + 1 < argc) from = argv[++i];
    else if(a == "--prod-data" && i + 1 < argc) root = argv[++i];
    else return usage();
  }
  if((what != "update" && what != "tables" && what != "import-old") || (what == "import-old") != !from.empty()) return usage();
  if(root.empty()) {
    std::fprintf(stderr, "osa_learn: OSA_PROD_DATA is not set\n");
    return 1;
  }
  const Ts now = static_cast<Ts>(std::time(nullptr));
  std::string why;
  if(what == "import-old") {
    LearnCount n;
    if(!import_old_trades(root, from, n, &why)) {
      std::fprintf(stderr, "osa_learn: %s\n", why.c_str());
      return 1;
    }
    std::printf("added %d trades of old_osa\n", n.trades);
    for(const std::string &s : n.notes) std::fprintf(stderr, "osa_learn: %s\n", s.c_str());
  }
  if(what == "update") {
    cal::Date start;
    std::error_code ec;
    if(!learning_start(root, start, &why)) {
      if(fs::exists(fs::path(root) / "etc" / "learning.json", ec)) {
        std::fprintf(stderr, "osa_learn: %s\n", why.c_str());
        return 1;
      }
      std::printf("nothing stored: %s\n", why.c_str());
      return 0;
    }
    const LearnPaths paths{root, OSA_BUILD_REPO_DIR, read_output_root(root).root + "/var/osa_sip/cache/bars1m", read_output_root(root).root + "/news/bus/events.jsonl"};
    std::set<std::string> days;
    cal::Date d;
    if(all) {
      std::error_code ec;
      for(const auto &core : fs::directory_iterator(fs::path(root) / "cores", ec))
        if(core.is_directory(ec))
          for(const auto &e : fs::directory_iterator(core.path(), ec))
            if(cal::parse_date(e.path().filename().string(), d) && cal::iso(d) == e.path().filename().string() && cal::iso(d) >= cal::iso(start)) days.insert(cal::iso(d));
    } else if(one.empty()) days.insert(cal::iso(cal::to_et(now).date));
    else if(cal::parse_date(one, d)) days.insert(cal::iso(d));
    else return usage();
    for(const std::string &day : days) {
      LearnCount n;
      cal::parse_date(day, d);
      std::string note;
      if(before_clean_start(root, d, &note)) {   // not a failure: the day has nothing to learn (exit 0)
        std::printf("%s\n", note.c_str());
        continue;
      }
      if(!learn_day(paths, d, now, n, &why)) {
        std::fprintf(stderr, "osa_learn: %s: %s\n", day.c_str(), why.c_str());
        return 1;
      }
      std::printf("%s: added %d rules, %d picks, %d decisions, %d outcomes, %d refused, %d news, %d trades, %d suggestions%s%s\n", day.c_str(), n.rules, n.picks, n.decisions, n.outcomes, n.refused, n.news, n.trades, n.suggestions,
                  n.no_bars ? (", " + std::to_string(n.no_bars) + " stocks without bars").c_str() : "",
                  n.bad_lines ? (", " + std::to_string(n.bad_lines) + " lines could not be read").c_str() : "");
      for(const std::string &s : n.notes) std::fprintf(stderr, "osa_learn: %s\n", s.c_str());
    }
  }
  if(!write_learning_tables(root, now, &why)) {
    std::fprintf(stderr, "osa_learn: tables: %s\n", why.c_str());
    return 1;
  }
  std::printf("tables: %s\n", learning_dir(root).c_str());
  return 0;
}
