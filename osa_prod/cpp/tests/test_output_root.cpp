// SPDX-License-Identifier: GPL-3.0-or-later
// output_root: staging until the takeover hands a root over; the old OSA's data refused until then (docs/operations.md)
#include <filesystem>
#include <fstream>
#include <unistd.h>

#include "output_root.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static void put(const std::string &p, const std::string &s) {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p) << s;
}

TEST(staging_until_handed_over) {
  std::string base = fs::temp_directory_path().string() + "/osa_outroot_" + std::to_string(::getpid());
  fs::remove_all(base);
  std::string prod_root = base + "/prod_root", osa = base + "/osa_data";
  fs::create_directories(prod_root + "/etc");
  fs::create_directories(osa + "/screeners");
  OutputRoot o = read_output_root(prod_root);
  CHECK(!o.handed_over);
  CHECK_EQ(o.root, prod_root + "/staging/osa_data");
  CHECK(output_allowed(prod_root, o.root, osa));                       // staging: fine
  CHECK(!output_allowed(prod_root, osa + "/screeners", osa));          // the old OSA's data: refused
  put(prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"relative\"}");
  o = read_output_root(prod_root);
  CHECK(!o.handed_over);
  CHECK(!o.error.empty());
  put(prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"" + osa + "\", \"extra\": 1}");
  CHECK(!read_output_root(prod_root).handed_over);                     // unknown key: refused, staging
  put(prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"" + osa + "/missing\"}");
  CHECK(!read_output_root(prod_root).handed_over);                     // not a folder
  put(prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"" + osa + "\", \"since\": \"2026-12-16\"}");
  o = read_output_root(prod_root);
  CHECK(o.handed_over);
  CHECK_EQ(o.root, osa);
  CHECK(output_allowed(prod_root, osa + "/screeners", osa));           // handed over: allowed inside the root
  CHECK(!output_allowed(prod_root, base + "/elsewhere", base));        // still refused outside it
  fs::remove(prod_root + "/etc/output_root.json");                     // --undo
  CHECK(!output_allowed(prod_root, osa + "/screeners", osa));
  fs::remove_all(base);
}

TEST_MAIN()
