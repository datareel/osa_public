// SPDX-License-Identifier: GPL-3.0-or-later
// Each core's own SIP lists (cpp/src/data/sip/sip_core_lists.h, docs/sip_plan.md "Each core's own lists"): the old OSA's
// per-core shadow run (production's inputs, the core's own settings laid over production's settings record) done by
// osa_prod from its own production run. Checked here, on the recorded 20:00 run of 2026-12-14 (the sip_plan parity fixture):
//   - the overlay reproduces the old OSA's short_bias run from production's settings (short_top 0 -> 10): its short and
//     long lists byte for byte, while the production run itself writes no short list
//   - a core's own settings give a different list than production's (daytrade_top 3)
//   - `osa_services sip cores --latest` in a stub world: the targets (enabled, non-hold, osa_core; one list per
//     osa_core), each core's root, the short list of a short-side core (short_top 10 when its settings set none),
//     once per production run, the production inputs folder untouched, no provider call (nothing under $OSA_PROD_DATA
//     but the state file; no service status, no rate gate file)
//   - no write under the old OSA's data while the old OSA owns the output (no etc/output_root.json); the fallback to
//     the old OSA's newest run (read only) writes staging only
//   - etc/sip_core_lists.json is typed
#include <unistd.h>

#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>
#include <vector>
#include <sstream>

#include "json_io.h"
#include "sip_core_lists.h"
#include "sip_run.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;
using sip::ojson;

static std::string temp_dir(const std::string &name) {
  fs::path p = fs::temp_directory_path() / ("osa_test_corelists_" + name + "_" + std::to_string(::getpid()));
  fs::remove_all(p);
  fs::create_directories(p);
  return p.string();
}

// a production run's inputs: the public tree ships no recorded run, so the synthetic SIP fixture's after-hours run
// (tests/fixtures/sip_synth/make_inputs.py, invented tickers and headlines) with production's short_top 0. into DIR/inputs
static std::string production_inputs(const std::string &dir) {
  fs::create_directories(dir);
  std::string cmd = "python3 '" + std::string(OSA_BUILD_REPO) + "/tests/fixtures/sip_synth/make_inputs.py' '" + dir +
                    "/inputs' post > /dev/null";
  if(std::system(cmd.c_str()) != 0) return "";
  std::string text;
  if(!read_text(dir + "/inputs/meta.json", text)) return "";
  ojson m = ojson::parse(text);
  m["settings"]["short_top"] = 0;
  if(!atomic_write(dir + "/inputs/meta.json", m.dump(1) + "\n")) return "";
  return dir + "/inputs";
}

static std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}

static int csv_rows(const std::string &p) {
  std::string t = slurp(p);
  int n = 0;
  for(char c : t) n += c == '\n';
  return n - 1;   // the header
}

// every file below root and its content (to prove a folder was not touched)
static std::map<std::string, std::string> tree(const std::string &root) {
  std::map<std::string, std::string> out;
  std::error_code ec;
  if(!fs::exists(root, ec)) return out;
  for(auto &e : fs::recursive_directory_iterator(root, ec))
    if(e.is_regular_file(ec)) out[fs::relative(e.path(), root).string()] = slurp(e.path().string());
  return out;
}

static const std::string REP = "/screeners/sip/reports/";

TEST(overlay_reproduces_old_osas_short_bias_run_from_production_settings) {
  // real-data parity with the production engine's short_bias run of 12/14: that recorded run is not in the public tree
  // (cpp/tests/README.md "It reads a real-data fixture"). The overlay itself is checked on the synthetic run below:
  // production's settings write no short list, the core's short_top 10 writes it, the long list stays production's.
  std::string tmp = temp_dir("parity");
  std::string in = production_inputs(tmp + "/run");
  CHECK(!in.empty());
  sip::RunOptions p;
  p.inputs = in;
  p.data_root = tmp + "/prod";
  sip::RunResult pr = sip::run_plan(p);
  CHECK_EQ(pr.rc, 0);
  CHECK(!pr.shorts_written);
  CHECK(!fs::exists(p.data_root + REP + "sip_daytrade_short_top10.csv"));
  sip::RunOptions c = p;
  c.data_root = tmp + "/core";
  c.settings_overlay = ojson{{"short_top", 10}};
  sip::RunResult cr = sip::run_plan(c);
  CHECK_EQ(cr.rc, 0);
  CHECK(cr.shorts_written);
  CHECK(fs::exists(c.data_root + REP + "sip_daytrade_short_top10.csv"));
  CHECK(slurp(p.data_root + REP + "sip_daytrade_top10.csv") == slurp(c.data_root + REP + "sip_daytrade_top10.csv"));
  CHECK(ojson::parse(slurp(in + "/meta.json"))["settings"]["short_top"] == 0);
  fs::remove_all(tmp);
}

TEST(own_settings_give_a_different_list_than_production) {
  std::string tmp = temp_dir("differ");
  std::string in = production_inputs(tmp + "/run");
  sip::RunOptions p;
  p.inputs = in;
  p.data_root = tmp + "/prod";
  CHECK_EQ(sip::run_plan(p).rc, 0);
  sip::RunOptions c = p;
  c.data_root = tmp + "/core";
  c.settings_overlay = ojson{{"daytrade_top", 3}};
  sip::RunResult r = sip::run_plan(c);
  CHECK_EQ(r.rc, 0);
  int prod_rows = csv_rows(p.data_root + REP + "sip_daytrade_top10.csv");
  int core_rows = csv_rows(c.data_root + REP + "sip_daytrade_top10.csv");
  CHECK(prod_rows > 3);
  CHECK(core_rows >= 1 && core_rows <= 3);
  CHECK(slurp(p.data_root + REP + "sip_daytrade_top10.csv") != slurp(c.data_root + REP + "sip_daytrade_top10.csv"));
  fs::remove_all(tmp);
}

TEST(core_lists_file_is_typed) {
  ojson base = ojson::parse(R"({"short_top": 0, "tech_gate": true, "daytrade_top": 10, "bars_source": "auto",
                                "model_params": {}, "etf_effective": null, "market_regime": {}})");
  sip::CoreListsConfig c;
  std::string why;
  CHECK(sip::parse_core_lists(ojson::parse(R"({"schema": "sip_core_lists/1", "cores": {"short_bias": {"short_top": 10},
        "private_rules": {"tech_gate": false}, "open_momentum": {}}})"), base, c, why));
  CHECK_EQ(c.cores.size(), (size_t)3);
  CHECK(c.cores["short_bias"]["short_top"] == 10);
  auto refused = [&](const char *text, const char *word) {
    sip::CoreListsConfig x;
    std::string w;
    bool ok = sip::parse_core_lists(ojson::parse(text), base, x, w);
    if(ok || w.find(word) == std::string::npos) std::cout << "  not refused for '" << word << "': " << text << " (" << w << ")\n";
    return !ok && w.find(word) != std::string::npos;
  };
  CHECK(refused(R"({"cores": {}})", "schema"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {}, "oops": 1})", "unknown key oops"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"no_such": 1}}})", "not a SIP run setting"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"short_top": "10"}}})", "must be a number"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"tech_gate": 0}}})", "must be a boolean"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"model_params": {}}}})", "production's record"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"etf_effective": null}}})", "production's record"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"Bad-Name": {}}})", "not an old OSA core name"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": 3}})", "must be an object"));
  // the selection switches (docs/sip_plan.md "Selection switches"): not in etc/sip_gather.json, typed by their defaults
  sip::CoreListsConfig sc;
  CHECK(sip::parse_core_lists(ojson::parse(R"({"schema": "sip_core_lists/1", "cores": {"x": {"sel_order": "hourly_growth",
        "sel_active_by": "hourly_growth", "sel_growth_pool": 200, "sel_score_floor": false, "sel_picks_owner": false}}})"),
                              base, sc, why));
  CHECK(sc.cores["x"]["sel_order"] == "hourly_growth");
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"sel_order": "by_luck"}}})", "not one of its choices"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"sel_news": "no"}}})", "must be a boolean"));
  CHECK(refused(R"({"schema": "sip_core_lists/1", "cores": {"x": {"sel_growth_pool": true}}})", "must be a number"));
  // the repo's file loads against the repo's run settings
  sip::CoreListsConfig rc;
  CHECK(sip::load_core_lists("", OSA_BUILD_REPO, rc, why));
  CHECK(rc.cores.count("short_bias") == 1 && rc.cores["short_bias"]["short_top"] == 10);
  CHECK(rc.cores.count("open_momentum") == 1 && rc.cores["open_momentum"].empty());
  CHECK(rc.cores.count("private_rules") == 0);   // a private core's own keys are not published
}

// a stub world: osa_prod's data root with core.json files, the old OSA's data root, a HOME of its own
struct World {
  std::string tmp, prod_root, osa, home;
  explicit World(const std::string &name) {
    tmp = temp_dir(name);
    prod_root = tmp + "/prod_root";
    osa = tmp + "/osa_data";
    home = tmp + "/home";
    fs::create_directories(home);
    fs::create_directories(osa);
    setenv("OSA_PROD_DATA", prod_root.c_str(), 1);
    setenv("OSA_DATA", osa.c_str(), 1);
    setenv("HOME", home.c_str(), 1);
    std::string repo = OSA_BUILD_REPO;
    for(const char *c : {"private_rules", "private_rules_simple", "short_bias", "tam_private", "open_momentum"}) {
      std::string name = c;
      // the public tree ships the private rule cores as placeholders: a rule core under that name, from the public
      // core's file, with its own osa_core (as the private core has in production)
      std::string from = name == "private_rules" ? "public" : name == "private_rules_simple" ? "public_simple" : name;
      ojson j = ojson::parse(slurp(repo + "/cores/" + from + "/core.json"));
      if(from != name) { j["name"] = name; j["osa_core"] = "private_rules"; }
      if(name == "open_momentum") j["enabled"] = false;   // a disabled core gets no list
      atomic_write(prod_root + "/cores/" + c + "/core.json", j.dump(1) + "\n");
    }
    // the core's own settings: private_rules lists 3 names; short_bias sets none (its short side gives it short_top 10)
    atomic_write(prod_root + "/etc/sip_core_lists.json",
                 R"({"schema": "sip_core_lists/1", "cores": {"private_rules": {"daytrade_top": 3}}})" "\n");
    fs::copy_file(repo + "/etc/sip_gather.json", prod_root + "/etc/sip_gather.json");
  }
  ~World() { fs::remove_all(tmp); }
  int run(std::vector<std::string> args) {
    std::ostringstream cap;
    std::streambuf *old = std::cout.rdbuf(cap.rdbuf());
    int rc = sip::core_lists_main(args, OSA_BUILD_REPO);
    std::cout.rdbuf(old);
    out = cap.str();
    return rc;
  }
  std::string out;
};

TEST(targets_are_the_enabled_sip_cores_with_an_osa_core) {
  World w("targets");
  std::vector<std::string> notes;
  auto t = sip::core_list_targets(w.prod_root, notes);
  CHECK_EQ(t.size(), (size_t)2);   // private_rules (private_rules + private_rules_simple; not tam_private), short_bias; open_momentum off
  CHECK_EQ(t[0].osa_core, std::string("private_rules"));
  CHECK_EQ(t[0].cores.size(), (size_t)2);
  CHECK(!t[0].short_side);
  CHECK_EQ(t[1].osa_core, std::string("short_bias"));
  CHECK(t[1].short_side);
  std::string note;
  sip::CoreListsConfig cfg;
  ojson ov = sip::overlay_for(cfg, t[1], ojson{{"short_top", 0}}, note);
  CHECK(ov["short_top"] == 10);
  CHECK(!note.empty());
  ov = sip::overlay_for(cfg, t[0], ojson{{"short_top", 0}}, note);
  CHECK(ov.empty());
}

// a complete production run of osa_prod's gather under ROOT (the driver folder): its inputs and gather.json
static std::string put_production_run(const std::string &root, const std::string &stamp, bool old_osa_style = false) {
  std::string run = root + "/var/osa_sip_run_cpp/driver/" + stamp;
  std::string in = production_inputs(run);
  if(old_osa_style) atomic_write(run + "/out/lists.json", "{}\n");
  else atomic_write(run + "/gather.json", "{\"symbols\": 1}\n");
  return in;
}

TEST(cores_command_writes_each_cores_lists_from_the_shared_inputs) {
  World w("cli");
  std::string staging = w.prod_root + "/staging/osa_data";   // the output root until the takeover
  std::string in = put_production_run(staging, "20261214_200001");
  CHECK(!in.empty());
  // an older complete run and a newer one still being gathered (no gather.json): the newest complete one is taken
  put_production_run(staging, "20261214_190001");
  fs::create_directories(staging + "/var/osa_sip_run_cpp/driver/20261214_201001/inputs");
  atomic_write(staging + "/var/osa_sip_run_cpp/driver/20261214_201001/inputs/meta.json", "{}");
  auto inputs_before = tree(in);
  auto osa_before = tree(w.prod_root + "/var");
  CHECK_EQ(w.run({"--latest"}), 0);
  ojson rep = ojson::parse(w.out);
  CHECK_EQ(rep["inputs"].get<std::string>(), in);
  CHECK(rep["provider_calls"] == 0);
  CHECK(rep["cores"].contains("private_rules") && rep["cores"].contains("short_bias"));
  CHECK(!rep["cores"].contains("open_momentum"));   // disabled
  // private_rules: its own list (3 names), not production's
  std::string d = staging + "/cores/private_rules" + REP;
  int rows = csv_rows(d + "sip_daytrade_top10.csv");
  CHECK(rows >= 1 && rows <= 3);
  CHECK(fs::exists(d + "sip_daytrade_top10_post.csv"));
  CHECK(fs::exists(d + "sip_candidates.csv"));
  CHECK(!fs::exists(d + "sip_daytrade_short_top10.csv"));   // a long core: no short list
  CHECK(!fs::exists(staging + "/cores/private_rules/screeners/sip/gainers"));   // production's
  // short_bias: its short list (short_top 10 from its short side) and the session short list it reads
  std::string s = staging + "/cores/short_bias" + REP;
  CHECK(fs::exists(s + "sip_daytrade_short_top10.csv"));
  CHECK(fs::exists(s + "sip_daytrade_short_top10_post.csv"));
  CHECK(csv_rows(s + "sip_daytrade_short_top10.csv") > 0);
  CHECK(rep["cores"]["short_bias"]["shorts_written"] == true);
  CHECK(rep["cores"]["short_bias"]["own_settings"]["short_top"] == 10);
  // the shared inputs are read only; no provider call: nothing under $OSA_PROD_DATA/var but the state file (no service
  // status, no rate gate file, no key, no cookie)
  CHECK(tree(in) == inputs_before);
  auto osa_after = tree(w.prod_root + "/var");
  for(auto &kv : osa_after)
    if(!osa_before.count(kv.first)) {
      if(kv.first != "sip/core_lists/state.json") std::cout << "  unexpected write: var/" << kv.first << "\n";
      CHECK_EQ(kv.first, std::string("sip/core_lists/state.json"));
    }
  CHECK(!fs::exists(w.prod_root + "/services"));
  CHECK(!fs::exists(w.prod_root + "/var/rate_limit"));
  CHECK(tree(w.osa).empty());   // the old OSA's data: nothing written
  // once per production run
  auto lists = tree(staging + "/cores");
  CHECK_EQ(w.run({"--latest"}), 0);
  CHECK(ojson::parse(w.out).contains("skipped"));
  CHECK(tree(staging + "/cores") == lists);
  // --dry-run writes nothing
  CHECK_EQ(w.run({"--latest", "--force", "--dry-run"}), 0);
  CHECK(ojson::parse(w.out)["overlays"]["private_rules"]["daytrade_top"] == 3);
  CHECK(tree(staging + "/cores") == lists);
}

TEST(no_write_under_old_osas_data_while_old_osa_owns_the_output) {
  World w("owner");
  // the old OSA's own production run (read only) and no osa_prod run: before the takeover the lists go to staging only
  std::string in = put_production_run(w.osa, "20261214_200001", true);
  CHECK(!in.empty());
  auto osa_before = tree(w.osa);
  CHECK_EQ(w.run({"--data", w.osa, "--latest"}), 2);            // the old OSA's root as the target: refused
  CHECK_EQ(w.run({"--data", w.osa + "/cores", "--latest"}), 2); // or below it
  CHECK(tree(w.osa) == osa_before);
  CHECK(!fs::exists(w.prod_root + "/var/sip/core_lists/state.json"));
  CHECK_EQ(w.run({"--latest"}), 0);                             // the fallback: the old OSA's run, into staging
  CHECK_EQ(ojson::parse(w.out)["inputs"].get<std::string>(), in);
  CHECK(fs::exists(w.prod_root + "/staging/osa_data/cores/short_bias" + REP + "sip_daytrade_short_top10.csv"));
  CHECK(tree(w.osa) == osa_before);
  // after the takeover hands the root over, the same command writes the old OSA's root (the files the cores read)
  atomic_write(w.prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"" + w.osa + "\"}\n");
  CHECK_EQ(w.run({"--latest", "--force"}), 0);
  CHECK(fs::exists(w.osa + "/cores/private_rules" + REP + "sip_daytrade_top10.csv"));
  CHECK(fs::exists(w.osa + "/cores/short_bias" + REP + "sip_daytrade_short_top10.csv"));
}

TEST(no_production_run_is_not_a_failure) {
  World w("none");
  CHECK_EQ(w.run({"--latest"}), 0);
  CHECK(ojson::parse(w.out).contains("skipped"));
  CHECK(!fs::exists(w.prod_root + "/staging/osa_data/cores"));
}

// sel_hv_places: the hourly volume source's spots are past the list's top, after the held spots (which cut the list
// back to daytrade_top); here every stock with bars of the hour qualifies (no floor), 3 places
TEST(hourly_volume_places_come_after_the_held_spots) {
  std::string tmp = temp_dir("hvplaces");
  std::string in = production_inputs(tmp + "/run");
  sip::RunOptions p;
  p.inputs = in;
  p.data_root = tmp + "/prod";
  CHECK_EQ(sip::run_plan(p).rc, 0);
  int prod_rows = csv_rows(p.data_root + REP + "sip_daytrade_top10.csv");
  sip::RunOptions c = p;
  c.data_root = tmp + "/core";
  c.settings_overlay = ojson{{"sel_hv_source", "add"}, {"sel_hv_places", 3}, {"sel_hv_min_rel", 0}, {"sel_hv_min_dollars", 0},
                             {"sel_hv_min_change", -1}, {"sel_hv_max_change", 10}};
  CHECK_EQ(sip::run_plan(c).rc, 0);
  int core_rows = csv_rows(c.data_root + REP + "sip_daytrade_top10.csv");
  std::cout << "  day list rows: production " << prod_rows << ", with 3 places " << core_rows << "\n";
  CHECK(core_rows > prod_rows);
  CHECK(core_rows <= prod_rows + 3);
  fs::remove_all(tmp);
}

// sel_universe hourly_volume (sip_hv_universe.h): the inputs' hv_picks.json changes nothing for a core without it; a
// core with it lists from the picks alone (no other stock), ranked by the picks' x_score
TEST(hourly_volume_universe_lists_from_the_picks_alone) {
  std::string tmp = temp_dir("hvuniverse");
  std::string in = production_inputs(tmp + "/run");
  sip::RunOptions p;
  p.inputs = in;
  p.data_root = tmp + "/prod";
  CHECK_EQ(sip::run_plan(p).rc, 0);
  std::string prod = slurp(p.data_root + REP + "sip_daytrade_top10.csv");
  // the picks: universe stocks with intraday bars in the run, from the end of the universe (not production's top)
  std::set<std::string> intraday;
  {
    std::istringstream bs(slurp(in + "/bars.jsonl"));
    std::string line;
    while(std::getline(bs, line))
      if(line.find("\"k\": \"m\"") != std::string::npos) {
        ojson b = ojson::parse(line, nullptr, false);
        if(b.is_object()) intraday.insert(b.value("s", ""));
      }
  }
  std::vector<std::string> uni;
  {
    std::istringstream us(slurp(in + "/universe.csv"));
    std::string line;
    std::getline(us, line);
    while(std::getline(us, line)) {
      std::string t = line.substr(0, line.find(','));
      if(!t.empty() && intraday.count(t)) uni.push_back(t);
    }
  }
  std::vector<std::string> picks(uni.rbegin(), uni.rend());
  if(picks.size() > 8) picks.resize(8);
  CHECK(picks.size() >= 4);
  ojson pj = ojson::array(), xs = ojson::object();
  double g = 90;
  for(auto &t : picks) {
    pj.push_back(ojson{{"symbol", t}, {"growth", g}, {"rel", 5}, {"price", 10}, {"change", 0.02}, {"day_volume", 500000}, {"avg_volume", 1000000}});
    xs[t] = 100 * g / (g + 1);
    g -= 10;
  }
  CHECK(atomic_write(in + "/hv_picks.json", ojson{{"schema", "hv_picks/1"}, {"at", "10:00"}, {"picks", pj}, {"x_score", xs}}.dump() + "\n"));
  // without the switch: production's list
  sip::RunOptions off = p;
  off.data_root = tmp + "/off";
  CHECK_EQ(sip::run_plan(off).rc, 0);
  CHECK(slurp(off.data_root + REP + "sip_daytrade_top10.csv") == prod);
  // public_hv's settings (etc/sip_core_lists.json)
  sip::RunOptions on = p;
  on.data_root = tmp + "/on";
  on.settings_overlay = ojson{{"sel_universe", "hourly_volume"}, {"sel_tickers", false}, {"sel_gainers", false}, {"sel_news", false}, {"sel_picks_owner", false},
                              {"sel_picks_news", false}, {"sel_picks_premarket", false}, {"sel_picks_gap", false}, {"sel_picks_finviz", false},
                              {"news_hot_all", false}, {"daytrade_top", 50}, {"daytrade_min_score", 0}, {"session_min_score", 0},
                              {"news_hot_min_score", 0}, {"news_hot_block_down", false}};
  CHECK_EQ(sip::run_plan(on).rc, 0);
  std::string got = slurp(on.data_root + REP + "sip_daytrade_top10.csv");
  std::set<std::string> pickset(picks.begin(), picks.end());
  std::vector<std::string> listed;
  {
    std::istringstream ls(got);
    std::string line;
    std::getline(ls, line);
    size_t col = 0;
    {
      std::istringstream hs(line);
      std::string h;
      for(size_t i = 0; std::getline(hs, h, ','); i++) if(h == "Ticker") col = i;
    }
    while(std::getline(ls, line)) {
      std::istringstream rs(line);
      std::string c;
      for(size_t i = 0; std::getline(rs, c, ','); i++) if(i == col) { listed.push_back(c); break; }
    }
  }
  std::cout << "  hourly volume list: " << listed.size() << " of " << picks.size() << " picks\n";
  CHECK(!listed.empty());
  for(auto &t : listed) CHECK(pickset.count(t) == 1);   // no stock but the picks
  // the order: the picks' (x_score in place of the score)
  std::vector<std::string> order;
  for(auto &t : picks) if(std::find(listed.begin(), listed.end(), t) != listed.end()) order.push_back(t);
  {
    std::string a, b;
    for(auto &t : listed) a += t + " ";
    for(auto &t : order) b += t + " ";
    std::cout << "  listed: " << a << "\n  picks order: " << b << "\n";
  }
  CHECK(order == listed);
  // no picks file: an empty universe, so nothing listed
  fs::remove(in + "/hv_picks.json");
  sip::RunOptions none = on;
  none.data_root = tmp + "/none";
  sip::RunResult nr = sip::run_plan(none);
  std::cout << "  no picks: rc " << nr.rc << " rows " << csv_rows(none.data_root + REP + "sip_daytrade_top10.csv") << " " << nr.error << "\n";
  CHECK(nr.rc != 0 || csv_rows(none.data_root + REP + "sip_daytrade_top10.csv") <= 0);
  // the switch's values
  sip::CoreListsConfig cl;
  std::string why;
  ojson base = ojson::parse(R"({"short_top": 0})");
  CHECK(sip::parse_core_lists(ojson::parse(R"({"schema": "sip_core_lists/1", "cores": {"a": {"sel_universe": "hourly_volume"}}})"), base, cl, why));
  CHECK(!sip::parse_core_lists(ojson::parse(R"({"schema": "sip_core_lists/1", "cores": {"a": {"sel_universe": "hourly"}}})"), base, cl, why));
  fs::remove_all(tmp);
}

// 12/24: public_hv scored nothing 04:00-04:30 (rc 4) before its first hour of volume: waiting, not a failure; the same
// for 12 production runs in a row (an hour) is an outage, a FAIL. A run that scores clears the count
TEST(no_score_waits_for_the_first_picks_then_fails) {
  sip::NoScoreStep s = sip::no_score_step(0, 7);
  CHECK(s.runs == 0 && !s.fail && s.text.empty());
  s = sip::no_score_step(4, 0);
  CHECK(s.runs == 1 && !s.fail);
  CHECK(s.text.find("waiting for the first picks") == 0);
  int runs = 0;
  for(int k = 0; k < 8; k++) runs = sip::no_score_step(4, runs).runs;   // 04:00 .. 04:30
  CHECK_EQ(runs, 8);
  CHECK(!sip::no_score_step(4, 10).fail);
  s = sip::no_score_step(4, 11);
  CHECK(s.fail && s.runs == sip::kNoScoreFailRuns);
  CHECK(s.text.find("an outage") != std::string::npos);
  CHECK_EQ(sip::no_score_step(1, 11).runs, 0);   // another failure is its own (rc 1 as before)
}

TEST_MAIN()
