// SPDX-License-Identifier: GPL-3.0-or-later
// test_sip_validation.cpp: the SIP day validation pages (cpp/src/data/sip/sip_validation.h; docs/sip_confidence.md
// "The day validation pages") against the old OSA's own output.
//
// fixtures/sip_validation_2026-11-30: the old OSA's sip_validation_2026-11-30.csv and _public.inc.html as it wrote them
//   (a day with no trader replay), and its private fragment with the "Fill check" section cut out (the paper account's
//   fills are not copied into the repo; osa_prod has no fill check). The page rebuilt from the old OSA's rows is the old OSA's
//   page byte for byte, but for the site address (the old OSA's moved to ocacore.com after that day) and the bar length
//   in the closing note (osa_prod replays on 1 minute bars).
// fixtures/sip_validation_2026-12-18: the pre-open list the old OSA validated that day (archive/history), the regular
//   session of the old OSA's 1 minute bar cache for the picks it holds (bars/), and the old OSA's sip_validation CSV.
#include <filesystem>
#include <fstream>
#include <sstream>

#include "site_export.h"
#include "sip_validation.h"
#include "test_main.h"

using namespace osa;
using namespace osa::sipconf;
using osa::sip::json;
namespace fs = std::filesystem;

namespace {
const std::string FX = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/";

std::string slurp(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  std::stringstream ss;
  ss << f.rdbuf();
  return ss.str();
}
void replace_all(std::string &s, const std::string &a, const std::string &b) {
  for(size_t i = s.find(a); i != std::string::npos; i = s.find(a, i + b.size())) s.replace(i, a.size(), b);
}
// the old OSA's validation CSV as the typed rows it rendered (numbers, True / False, empty = NaN)
std::vector<json> rows_of_csv(const std::string &path) {
  std::vector<json> out;
  for(const CsvRow &r : read_csv_file(path)) {
    json j = json::object();
    for(auto &kv : r) {
      const std::string &s = kv.second;
      char *e = nullptr;
      double d = std::strtod(s.c_str(), &e);
      if(s.empty()) j[kv.first] = NAN;
      else if(s == "True" || s == "False") j[kv.first] = s == "True";
      else if(e && !*e) j[kv.first] = d;
      else j[kv.first] = s;
    }
    out.push_back(j);
  }
  return out;
}
std::vector<std::string> lines(const std::string &text) {
  std::vector<std::string> out;
  std::stringstream ss(text);
  for(std::string l; std::getline(ss, l);) out.push_back(l);
  return out;
}
std::vector<std::string> split(const std::string &l) {
  std::vector<std::string> out;
  std::stringstream ss(l);
  for(std::string c; std::getline(ss, c, ',');) out.push_back(c);
  return out;
}
std::string old_osa_page(const std::string &file) {
  std::string s = slurp(FX + "sip_validation_2026-11-30/" + file);
  replace_all(s, "https://datareel.com/openstock/", "https://ocacore.com/stocks/");   // public-endpoint: the project site
  replace_all(s, "estimate from past 5 minute bars", "estimate from past 1 minute bars");
  return s;
}
ValidationDay day_1130() {
  ValidationDay v;
  v.day = "2026-11-30";
  v.rows = rows_of_csv(FX + "sip_validation_2026-11-30/sip_validation_2026-11-30.csv");
  return v;
}
}  // namespace

// the old OSA's 2026-11-30 rows give the old OSA's 2026-11-30 pages
TEST(pages_match_old_osa_byte_for_byte) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The public copy: no dollar, share or entry-price column, no net total, no AI model name
TEST(public_copy_follows_the_site_rules) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The recorded day end to end: the old OSA's pre-open list and the bars of the cache give the old OSA's table for every
// pick the cache holds a full session of (the others: no bars, or bars that end early)
TEST(recorded_day_against_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
