// SPDX-License-Identifier: GPL-3.0-or-later
// The daily feed probe (cpp/src/data/probe/feed_probe.h, CHANGELOG A91). Stub HTTP and a recorded mailbox only: no
// network, no key. Every chain feed gets exactly one probe; a paid primary that fails is a FAIL even when its backup
// answers; the Level 2 row is a SKIP while its switch is off; the e-mail probe only EXAMINEs and SEARCHes; a FAIL
// raises the one alert; the command is held (every row SKIP, exit 0) while the old OSA owns the feeds.
#include <sys/wait.h>

#include <cstdlib>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <map>
#include <set>

#include "calendar.h"
#include "feed_probe.h"
#include "feeds_registry.h"
#include "json_io.h"
#include "market_screener.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::probe;
namespace fs = std::filesystem;

namespace {

data::ProvidersConfig repo_providers() {
  data::ProvidersConfig cfg;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", cfg, errs));
  return cfg;
}

// Answers by a rule; Yahoo's session (cookie, crumb) always answers. Every asked request is kept.
struct StubFetch : news::Fetcher {
  std::function<news::Response(const news::Request &)> answer;
  std::vector<news::Request> asked;
  news::Response get(const news::Request &r) override {
    if(r.label == "yahoo_session") return r.url.find("getcrumb") != std::string::npos ? news::Response{200, "crumb1", ""} : news::Response{404, "", ""};
    asked.push_back(r);
    return answer ? answer(r) : news::Response{200, "x", ""};
  }
};

std::string param(const news::Request &r, const std::string &k) {
  for(auto &p : r.params)
    if(p.first == k) return p.second;
  return "";
}

const char *kBars = R"({"bars":{"SPY":[{"t":"2026-12-14T05:00:00Z","o":600,"h":601,"l":599,"c":600.5,"v":1000}]},"next_page_token":null})";

// A mailbox the test keeps after the probe closes it
struct KeptBox : news::MailBox {
  news::RecordedMailBox *b;
  explicit KeptBox(news::RecordedMailBox *x) : b(x) {}
  bool open(const std::string &box, bool change, std::string &err) override { return b->open(box, change, err); }
  bool search(const std::string &c, std::vector<unsigned> &n, std::string &err) override { return b->search(c, n, err); }
  std::map<unsigned, std::string> message_ids(const std::vector<unsigned> &n) override { return b->message_ids(n); }
  std::map<unsigned, std::string> fetch(const std::vector<unsigned> &n) override { return b->fetch(n); }
  bool message(unsigned n, std::string &raw, std::string &err) override { return b->message(n, raw, err); }
  bool internal_date(unsigned n, std::string &d) override { return b->internal_date(n, d); }
  bool mark_seen(const std::vector<unsigned> &n, std::string &err) override { return b->mark_seen(n, err); }
  bool ensure_mailbox(const std::string &name, std::string &err) override { return b->ensure_mailbox(name, err); }
  bool move(const std::vector<unsigned> &n, const std::string &to, std::string &err) override { return b->move(n, to, err); }
};

ProbeOptions opts(const std::string &prod_root, const std::string &ooa) {
  ProbeOptions o;
  o.prod_data = prod_root;
  o.ooa_data = ooa;
  o.now = static_cast<Ts>(std::time(nullptr));
  return o;
}

std::string ooa_dir(const std::string &name, Ts now) {  // the options file of now's day
  std::string d = osa_test::scratch(name);
  std::filesystem::create_directories(d + "/feed/options");
  atomic_write(d + "/feed/options/latest.json", J{{"day", cal::iso(cal::to_et(now).date)}}.dump());
  return d;
}

const J *row_of(const J &run, const std::string &feed) {
  for(const J &r : run["rows"])
    if(r.value("feed", "") == feed) return &r;
  return nullptr;
}

}  // namespace

// every provider and supplement of every chain in etc/providers.json is covered by exactly one probe row, every
// registered news source has its row, and each HTTP row makes exactly one call
TEST(every_chain_feed_gets_exactly_one_probe) {
  data::ProvidersConfig cfg = repo_providers();
  std::vector<ProbeRow> plan = plan_probes(cfg, news::source_names());
  std::map<std::string, int> covered;
  std::set<std::string> feeds;
  for(const ProbeRow &r : plan) {
    CHECK(feeds.insert(r.feed).second);   // a feed once
    for(const std::string &c : r.covers) covered[c]++;
    CHECK(r.kind != Kind::None);          // the repo's chains have a probe for every feed
  }
  for(const auto &kv : cfg.services) {
    for(const auto &p : kv.second.chain) CHECK_EQ(covered[kv.first + ":" + p.name], 1);
    for(const auto &s : kv.second.supplements) CHECK_EQ(covered[kv.first + ":" + s], 1);
  }
  for(const std::string &s : news::source_names()) CHECK(feeds.count(s));
  CHECK(feeds.count("email"));
  CHECK(feeds.count("level2_depth"));
  // a run: one live call per HTTP row (Yahoo's session calls are not the feed's)
  std::string prod_root = osa_test::scratch("probe_once");
  ProbeOptions o = opts(prod_root, ooa_dir("probe_once_ooa", static_cast<Ts>(std::time(nullptr))));
  StubFetch f;
  ProbeEnv env;
  env.fetch = &f;
  J run = run_probes(cfg, plan, o, env);
  size_t calls = 0;
  for(const J &r : run["rows"]) {
    std::string k = r.value("probe", "");
    int n = r.value("requests", 0);
    if(k == "shared_files" || k == "depth" || k == "imap") CHECK_EQ(n, 0);   // no mailbox set; files; no hook
    else if(r.value("status", "") == "SKIP") CHECK_EQ(n, 0);                 // the saved schedule file
    else CHECK_EQ(n, 1);
    calls += n;
  }
  CHECK_EQ(f.asked.size(), calls);
  // the 1-bar read and the small screener read
  for(const news::Request &q : f.asked) {
    if(q.url.find("/v2/stocks/bars") != std::string::npos) CHECK_EQ(param(q, "limit"), std::string("1"));
    if(q.source == "nasdaq_screener") CHECK_EQ(param(q, "limit"), std::string("1"));
  }
  // no key value anywhere: placeholders only
  for(const news::Request &q : f.asked) {
    for(auto &h : q.headers)
      if(h.second.find("{key:") == std::string::npos) CHECK(h.first.find("KEY") == std::string::npos && h.first.find("Token") == std::string::npos);
  }
}

// a paid primary that fails is a FAIL, also when its backup answers ("answered only through its backup"); a free
// backup that fails is a WARN; a chain's only provider failing is a FAIL
TEST(paid_first_fail_logic) {
  data::ProvidersConfig cfg = repo_providers();
  std::string prod_root = osa_test::scratch("probe_paid");
  ProbeOptions o = opts(prod_root, ooa_dir("probe_paid_ooa", static_cast<Ts>(std::time(nullptr))));
  StubFetch f;
  f.answer = [](const news::Request &q) -> news::Response {
    if(q.url.find("/v2/stocks/bars") != std::string::npos) {
      if(param(q, "feed") == "sip") return {500, "", ""};    // the paid SIP feed is down
      return {200, kBars, ""};                               // the free IEX feed answers
    }
    if(q.source == "calendar_finnhub") return {0, "", "timed out"};   // the calendar chain's only provider
    return {200, "not the answer", ""};
  };
  ProbeEnv env;
  env.fetch = &f;
  J run = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  const J *sip = row_of(run, "alpaca_sip");
  const J *iex = row_of(run, "alpaca_iex");
  const J *yf = row_of(run, "yfinance");
  CHECK(sip && iex && yf);
  CHECK_EQ(sip->value("status", ""), std::string("FAIL"));
  CHECK(sip->value("reason", "").find("paid feed failed: HTTP 500") != std::string::npos);
  CHECK_EQ(iex->value("status", ""), std::string("PASS"));
  CHECK_EQ(yf->value("status", ""), std::string("WARN"));   // a free backup: a WARN, not a FAIL
  const J q = run["services"]["quotes"];
  CHECK_EQ(q.value("level", ""), std::string("FAIL"));
  CHECK_EQ(q.value("answered_by", ""), std::string("alpaca_iex"));
  CHECK(q.value("reason", "").find("answered only through its backup alpaca_iex") != std::string::npos);
  CHECK_EQ(row_of(run, "calendar_finnhub")->value("status", ""), std::string("FAIL"));
  CHECK_EQ(run["services"]["calendar"].value("level", ""), std::string("FAIL"));
  CHECK_EQ(run.value("verdict", ""), std::string("FAIL"));
  CHECK(run["counts"].value("fail", 0) >= 2);
  // every paid feed answering: no FAIL from the quotes chain, the verdict is not FAIL for it
  StubFetch ok;
  ok.answer = [](const news::Request &q) -> news::Response {
    if(q.url.find("/v2/stocks/bars") != std::string::npos) return {200, kBars, ""};
    return {200, "not the answer", ""};
  };
  env.fetch = &ok;
  J run2 = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  CHECK_EQ(row_of(run2, "alpaca_sip")->value("status", ""), std::string("PASS"));
  CHECK_EQ(run2["services"]["quotes"].value("level", ""), std::string("PASS"));
  // a slow paid answer is a WARN, still an answer for its chain
  long t = 0;
  env.clock_ms = [&t]() { return t += 20000; };
  J run3 = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  CHECK_EQ(row_of(run3, "alpaca_sip")->value("status", ""), std::string("WARN"));
  CHECK(row_of(run3, "alpaca_sip")->value("reason", "").find("slow") != std::string::npos);
  CHECK_EQ(run3["services"]["quotes"].value("level", ""), std::string("PASS"));
}

// the Level 2 depth read: SKIP with the reason while there is no hook or its switch is below view; one read at view
TEST(level2_skip_when_switch_off) {
  data::ProvidersConfig cfg;   // no chain: only the extra rows
  std::string prod_root = osa_test::scratch("probe_depth");
  ProbeOptions o = opts(prod_root, prod_root);
  StubFetch f;
  ProbeEnv env;
  env.fetch = &f;
  std::vector<ProbeRow> plan = plan_probes(cfg, {}, false, true);
  CHECK_EQ(plan.size(), static_cast<size_t>(1));
  J run = run_probes(cfg, plan, o, env);
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("SKIP"));
  CHECK(run["rows"][0].value("reason", "").find("switch off") != std::string::npos);
  int reads = 0;
  std::string level = "off";
  env.depth.switch_level = [&]() { return level; };
  env.depth.read = [&](const std::string &) {
    reads++;
    return data::Attempt{true, ""};
  };
  run = run_probes(cfg, plan, o, env);
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("SKIP"));
  CHECK(run["rows"][0].value("reason", "").find("switch is off") != std::string::npos);
  CHECK_EQ(reads, 0);
  CHECK(!depth_switch_on("off") && !depth_switch_on("") && depth_switch_on("view") && depth_switch_on("live"));
  level = "view";
  run = run_probes(cfg, plan, o, env);
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("PASS"));
  CHECK_EQ(reads, 1);
  env.depth.read = [&](const std::string &) { return data::Attempt{false, "UNAUTHORIZED"}; };
  run = run_probes(cfg, plan, o, env);
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("FAIL"));   // a paid read
  CHECK(f.asked.empty());
}

// the e-mail probe: the login, EXAMINE (never SELECT) and one SEARCH; nothing marked, moved or created
// a feed disabled in etc/feeds.json (feeds_registry.h probe_skip) is SKIP "disabled: <reason>" and never asked; a
// chain's service line starts at its first enabled provider: all disabled = DISABLED, every paid one disabled = FAIL
TEST(disabled_feeds_are_skipped_not_probed) {
  std::string prod_root = osa_test::scratch("probe_disabled");
  J reg;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", reg));
  std::set<std::string> off = {"market/finviz_elite", "market/alpaca_sip", "market/alpaca_contracts", "market/ooa_opra", "market/yfinance_options", "news/benzinga", "news/email",
                               "market/webull_l2"};
  for(J &e : reg["feeds"])
    if(off.count(e["stack"].get<std::string>() + "/" + e["name"].get<std::string>())) {
      e["enabled"] = false;
      e["reason"] = "plan cancelled";
    }
  std::filesystem::create_directories(prod_root + "/etc");
  atomic_write(prod_root + "/etc/feeds.json", reg.dump());
  data::ProvidersConfig cfg = repo_providers();
  ProbeOptions o = opts(prod_root, ooa_dir("probe_disabled_ooa", static_cast<Ts>(std::time(nullptr))));
  StubFetch f;
  ProbeEnv env;
  env.fetch = &f;
  int depth_asked = 0;
  env.depth.switch_level = [&] { depth_asked++; return std::string("view"); };
  env.depth.read = [&](const std::string &) { depth_asked++; return data::Attempt{true, ""}; };
  J run = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  for(const char *feed : {"finviz_elite", "alpaca_contracts", "ooa_opra", "yfinance_options", "benzinga", "email", "level2_depth"}) {
    const J *r = row_of(run, feed);
    CHECK(r != nullptr);
    if(!r) continue;
    CHECK_EQ(r->value("status", ""), std::string("SKIP"));
    CHECK(r->value("reason", "").rfind("disabled: ", 0) == 0);
    CHECK(r->value("reason", "").find("plan cancelled") != std::string::npos);
    CHECK_EQ(r->value("requests", -1), 0);
  }
  CHECK_EQ(depth_asked, 0);   // not even its switch asked
  for(const auto &q : f.asked) CHECK(q.label.find("benzinga") == std::string::npos && q.label.find("finviz_elite") == std::string::npos);
  // the services: options not used; screener and fundamentals lost every paid provider (the FAIL); news keeps
  // its other paid sources (finviz primary)
  CHECK_EQ(run["services"]["options"].value("level", ""), std::string("DISABLED"));
  CHECK_EQ(run["services"]["screener"].value("level", ""), std::string("FAIL"));
  CHECK(run["services"]["screener"].value("reason", "").find("every paid provider is disabled") != std::string::npos);
  CHECK_EQ(run["services"]["screener"].value("primary", ""), std::string("nasdaq_screener"));
  CHECK_EQ(run["services"]["fundamentals"].value("level", ""), std::string("FAIL"));
  CHECK_EQ(run["services"]["news"].value("level", ""), std::string("PASS"));
  CHECK_EQ(run["services"]["news"]["disabled"], J::array({"benzinga"}));
  // (the stub's "x" answers fail other rows; a disabled one is SKIP above, never a FAIL row)
}

TEST(email_probe_is_read_only) {
  data::ProvidersConfig cfg;
  std::string prod_root = osa_test::scratch("probe_mail");
  std::string dir = osa_test::scratch("probe_mail_box");
  std::filesystem::create_directories(dir + "/INBOX");
  std::ofstream(dir + "/INBOX/1.eml") << "From: a@example.com\r\nSubject: AAPL news\r\nMessage-ID: <1@x>\r\nDate: "
                                         "Mon, 14 Dec 2026 10:00:00 +0000\r\n\r\nbody\r\n";
  news::RecordedMailBox rec(dir);
  ProbeOptions o = opts(prod_root, prod_root);
  ProbeEnv env;
  int logins = 0;
  env.open_mail = [&](std::string &) -> std::unique_ptr<news::MailBox> {
    logins++;
    return std::make_unique<KeptBox>(&rec);
  };
  env.email_settings = news::email_settings(OJ::object());
  J run = run_probes(cfg, plan_probes(cfg, {}, true, false), o, env);
  CHECK_EQ(run["rows"][0].value("feed", ""), std::string("email"));
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("PASS"));
  CHECK(run["rows"][0].value("reason", "").find("nothing marked or moved") != std::string::npos);
  CHECK_EQ(logins, 1);
  CHECK_EQ(rec.ops().size(), static_cast<size_t>(2));
  CHECK_EQ(rec.ops()[0], std::string("EXAMINE INBOX"));
  CHECK(rec.ops()[1].rfind("SEARCH SINCE ", 0) == 0);
  for(const std::string &op : rec.ops())
    for(const char *bad : {"SELECT", "STORE", "MOVE", "CREATE", "FETCH"}) CHECK(op.find(bad) == std::string::npos);
  CHECK(rec.seen_flags("INBOX").empty());
  CHECK(std::filesystem::exists(dir + "/INBOX/1.eml"));
  // a refused login: the free source is a WARN with the reason (names only)
  env.open_mail = [](std::string &why) -> std::unique_ptr<news::MailBox> {
    why = "login refused for key record alerts/gmail";
    return nullptr;
  };
  run = run_probes(cfg, plan_probes(cfg, {}, true, false), o, env);
  CHECK_EQ(run["rows"][0].value("status", ""), std::string("WARN"));
  CHECK(run["rows"][0].value("reason", "").find("IMAP login") != std::string::npos);
}

// a FAIL raises feed_probe:<day> (error) on the one alert path; a clean run raises nothing; the file is written
TEST(probe_alerts) {
  data::ProvidersConfig cfg = repo_providers();
  std::string prod_root = osa_test::scratch("probe_alert");
  ProbeOptions o = opts(prod_root, ooa_dir("probe_alert_ooa", static_cast<Ts>(std::time(nullptr))));
  ProbeEnv env;
  // depth only, passing: no alert
  int reads = 0;
  env.depth.switch_level = []() { return std::string("view"); };
  env.depth.read = [&](const std::string &) {
    reads++;
    return data::Attempt{true, ""};
  };
  data::ProvidersConfig none;
  J ok = run_probes(none, plan_probes(none, {}, false, true), o, env);
  CHECK_EQ(ok.value("verdict", ""), std::string("PASS"));
  CHECK(write_probe(prod_root, ok));
  CHECK(std::filesystem::exists(probe_path(prod_root, ok.value("day", ""))));
  CHECK(!std::filesystem::exists(prod_root + "/var/alerts.jsonl"));
  // the paid SIP feed down
  StubFetch f;
  f.answer = [](const news::Request &q) -> news::Response {
    if(q.url.find("/v2/stocks/bars") != std::string::npos && param(q, "feed") == "sip") return {403, "", ""};
    if(q.url.find("/v2/stocks/bars") != std::string::npos) return {200, kBars, ""};
    return {200, "not the answer", ""};
  };
  env.fetch = &f;
  J bad = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  CHECK_EQ(bad.value("verdict", ""), std::string("FAIL"));
  CHECK(write_probe(prod_root, bad));
  std::vector<J> al = read_jsonl(prod_root + "/var/alerts.jsonl");
  CHECK_EQ(al.size(), static_cast<size_t>(1));
  if(!al.empty()) {
    CHECK_EQ(al[0].value("key", ""), "feed_probe:" + bad.value("day", ""));
    CHECK_EQ(al[0].value("level", ""), std::string("error"));
    CHECK(al[0].value("text", "").find("alpaca_sip (paid feed failed: HTTP 403") != std::string::npos);
  }
  J back;
  CHECK(read_json(probe_path(prod_root, bad.value("day", "")), back));
  CHECK_EQ(back.value("schema", ""), std::string("feed_probe/1"));
  CHECK_EQ(back["counts"].value("fail", 0), bad["counts"].value("fail", 0));
}

// held: every row SKIP with the reason, no call, no alert
TEST(held_runs_nothing) {
  data::ProvidersConfig cfg = repo_providers();
  std::string prod_root = osa_test::scratch("probe_held");
  ProbeOptions o = opts(prod_root, prod_root);
  o.held = "old_osa owns the feeds";
  StubFetch f;
  ProbeEnv env;
  env.fetch = &f;
  J run = run_probes(cfg, plan_probes(cfg, news::source_names()), o, env);
  CHECK(f.asked.empty());
  CHECK_EQ(run.value("verdict", ""), std::string("HELD"));
  for(const J &r : run["rows"]) CHECK_EQ(r.value("status", ""), std::string("SKIP"));
  CHECK(write_probe(prod_root, run));
  CHECK(!std::filesystem::exists(prod_root + "/var/alerts.jsonl"));
}

// the command: held while the old OSA owns the feeds (no feeds_owner.json, the job off): exit 0, the file says held
TEST(cli_held_without_takeover) {
  std::string prod_root = osa_test::scratch("probe_cli");
  std::string cmd = "OSA_PROD_DATA=" + prod_root + " OSA_OOA_DATA=" + prod_root + " " + OSA_SERVICES_BIN + " providers check --probe > " + prod_root + "/out.txt 2>&1";
  int rc = std::system(cmd.c_str());
  CHECK(WIFEXITED(rc) && WEXITSTATUS(rc) == 0);
  std::string day = cal::iso(cal::to_et(static_cast<Ts>(std::time(nullptr))).date);
  J j;
  CHECK(read_json(probe_path(prod_root, day), j));
  CHECK_EQ(j.value("held", false), true);
  CHECK_EQ(j.value("verdict", ""), std::string("HELD"));
  CHECK(j["counts"].value("skip", 0) > 20);
}

// A227: the finviz_elite probe is the screener job's own export (URL, parameters, headers, key record) and its own
// parser: the overview export starts with "No.", which the old header check (Ticker first) called "no table header"
// while the job, reading the same answer, worked
TEST(finviz_probe_is_the_screener_jobs_request_and_parser) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A500: the probe's depth read loads the Webull key the way the webull_depth_shadow job does (osa_keys.sh webull),
// only in the osa child; with the key already in the environment, or no key script, osa is run directly
TEST(depth_read_loads_the_webull_group_in_the_child) {
  std::vector<std::string> a = depth_read_argv("/r/cpp/bin/osa", "SPY", "/k/osa_keys.sh", false);
  CHECK_EQ(a.size(), static_cast<size_t>(7));
  if(a.size() == 7) {
    CHECK_EQ(a[0], std::string("/bin/bash"));
    CHECK_EQ(a[1], std::string("-c"));
    CHECK(a[2].find("source \"$1\" webull >/dev/null") != std::string::npos);
    CHECK(a[2].find("exec \"$2\" broker depth-shadow --symbols \"$3\"") != std::string::npos);
    CHECK_EQ(a[4], std::string("/k/osa_keys.sh"));
    CHECK_EQ(a[5], std::string("/r/cpp/bin/osa"));
    CHECK_EQ(a[6], std::string("SPY"));
  }
  std::vector<std::string> direct = {"/r/cpp/bin/osa", "broker", "depth-shadow", "--symbols", "SPY"};
  CHECK(depth_read_argv("/r/cpp/bin/osa", "SPY", "/k/osa_keys.sh", true) == direct);
  CHECK(depth_read_argv("/r/cpp/bin/osa", "SPY", "", false) == direct);
  // the script: $OSA_KEYS_SCRIPT when it is a file, nothing when it is not
  std::string f = osa_test::scratch("probe_keys_script") + "/osa_keys.sh";
  { std::ofstream(f) << "# test\n"; }
  ::setenv("OSA_KEYS_SCRIPT", f.c_str(), 1);
  CHECK_EQ(depth_keys_script(), f);
  ::setenv("OSA_KEYS_SCRIPT", (f + ".missing").c_str(), 1);
  CHECK_EQ(depth_keys_script(), std::string());
  ::unsetenv("OSA_KEYS_SCRIPT");
  std::remove(f.c_str());
}

// The key script is rename-safe: with no $OSA_KEYS_SCRIPT it is the file the depth shadow job sources in the
// jobs files ($HOME expanded), the data root's first; no repo path is built in, so a renamed the old OSA repo is followed by
// editing the job, and a jobs file that names none gives "" (the read runs osa directly and fails visibly)
TEST(depth_keys_script_comes_from_the_job_not_a_built_in_path) {
  std::string dir = osa_test::scratch("probe_keys_from_job");
  std::string home = dir + "/home";
  fs::create_directories(home + "/renamed_old_osa/automate");
  std::string script = home + "/renamed_old_osa/automate/keys.sh";
  { std::ofstream(script) << "# test\n"; }
  auto jobs_file = [&](const std::string &name, const std::string &cmd) {
    std::string p = dir + "/" + name;
    J doc = {{"jobs", J::array({J{{"name", "other"}, {"command", J::array({"bash", "-c", "source /x/other.sh a && exec y"})}},
                                J{{"name", "depth"}, {"command", J::array({"bash", "-c", cmd})}}})}};
    std::ofstream(p) << doc.dump();
    return p;
  };
  std::string data_jobs = jobs_file("data_jobs.json", "source \"$HOME/renamed_old_osa/automate/keys.sh\" grp >/dev/null && exec cpp/bin/osa broker depth-shadow");
  std::string repo_jobs = dir + "/repo_jobs.json";
  { std::ofstream(repo_jobs) << J{{"jobs", J::array({J{{"name", "depth"}, {"command", J::array({"cpp/bin/osa", "broker", "depth-shadow"})}}})}}.dump(); }
  const char *old_home = std::getenv("HOME");
  std::string saved = old_home ? old_home : "";
  ::unsetenv("OSA_KEYS_SCRIPT");
  ::setenv("HOME", home.c_str(), 1);
  CHECK_EQ(depth_job_keys_script(data_jobs), script);
  CHECK_EQ(depth_keys_script({data_jobs, repo_jobs}), script);
  CHECK_EQ(depth_job_keys_script(repo_jobs), std::string());   // the shipped job runs osa directly
  CHECK_EQ(depth_keys_script({repo_jobs}), std::string());
  CHECK_EQ(depth_keys_script({dir + "/missing.json", data_jobs}), script);
  CHECK_EQ(depth_keys_script(), std::string());                   // no jobs file, no env: no built-in the old OSA path
  // the env wins over the job
  std::string other = dir + "/env_keys.sh";
  { std::ofstream(other) << "# test\n"; }
  ::setenv("OSA_KEYS_SCRIPT", other.c_str(), 1);
  CHECK_EQ(depth_keys_script({data_jobs}), other);
  ::unsetenv("OSA_KEYS_SCRIPT");
  // the job names a file that is gone (the old OSA repo renamed): "", never a guess
  std::string gone = jobs_file("gone_jobs.json", "source \"$HOME/old_name/automate/keys.sh\" grp && exec cpp/bin/osa broker depth-shadow");
  CHECK_EQ(depth_keys_script({gone, repo_jobs}), std::string());
  if(old_home) ::setenv("HOME", saved.c_str(), 1);
  else ::unsetenv("HOME");
}

TEST_MAIN()
