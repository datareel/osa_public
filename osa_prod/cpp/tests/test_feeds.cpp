// SPDX-License-Identifier: GPL-3.0-or-later
// The feeds registry (cpp/src/data/feeds_registry.h, etc/feeds.json, docs/data_providers.md "The feeds registry"):
// one entry per provider of the market, news and broker stacks; the loader refuses unknown keys and providers; a
// change is picked up by mtime without a restart; a disabled provider is skipped by its chain (no fallback, no FAIL),
// gets no key, and the last paid provider of a chain disabled is a FAIL with an alert. Fake providers and a fake
// drsecrets script only: nothing here touches the network or a real key.
#include <sys/stat.h>

#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <sstream>
#include <set>
#include <thread>

#include "api_registry.h"
#include "calendar.h"
#include "feeds_registry.h"
#include "json_io.h"
#include "news_keys.h"
#include "news_service.h"
#include "news_source.h"
#include "provider_chain.h"
#include "test_main.h"

using namespace osa;
using namespace osa::data;
namespace fs = std::filesystem;

static Ts fri(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 11}, hh * 60 + mm); }
static Ts mon(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 14}, hh * 60 + mm); }

static std::string root(const std::string &name) {
  std::string prod_root = osa_test::scratch("feeds_" + name);
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "osa"}}.dump() + "\n");
  return prod_root;
}
static void disable(const std::string &prod_root, const std::string &name, const std::string &why = "not used") {
  FeedChange ch;
  std::string err;
  bool ok = set_feed(prod_root, OSA_BUILD_REPO, name, false, why, "2026-12-15", ch, err);
  if(!ok) std::cout << "set_feed " << name << ": " << err << "\n";
  CHECK(ok);
}
static ProvidersConfig repo_providers() {
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  return pc;
}
struct Fake {
  std::set<std::string> up;
  std::vector<std::string> asked;
  std::function<Attempt(const ProviderSpec &)> fn() {
    return [this](const ProviderSpec &p) {
      asked.push_back(p.name);
      Attempt a;
      a.ok = up.count(p.name) > 0;
      if(!a.ok) a.error = "HTTP 503 from " + p.name;
      return a;
    };
  }
};
static std::vector<J> alerts_with(const std::string &prod_root, const std::string &key) {
  std::vector<J> out;
  for(const J &a : read_jsonl(prod_root + "/var/alerts.jsonl"))
    if(a.dump().find(key) != std::string::npos) out.push_back(a);
  return out;
}
static J status_of(const std::string &prod_root, const std::string &svc) {
  J j;
  read_json(service_status_path(prod_root, svc), j);
  return j;
}

// ---- the catalog and the loader ----

TEST(repo_catalog_lists_every_provider_of_the_three_stacks_once) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", j));
  std::vector<FeedEntry> cat;
  std::vector<std::string> errs;
  CHECK(load_feeds(j, cat, errs));
  for(auto &e : errs) std::cout << "  " << e << "\n";
  std::set<std::string> have, want;
  for(const FeedEntry &e : cat) {
    have.insert(e.id());
    CHECK(e.enabled);   // the catalog ships everything in use
  }
  CHECK_EQ(have.size(), cat.size());
  ProvidersConfig pc = repo_providers();
  for(const auto &kv : pc.services) {
    for(const auto &p : kv.second.chain) want.insert(feed_stack_of(kv.first) + "/" + p.name);
    for(const auto &s : kv.second.supplements) want.insert(feed_stack_of(kv.first) + "/" + s);
  }
  for(const auto &n : news::source_names()) want.insert("news/" + n);
  want.insert("news/email");   // the mailbox source (its own job, not in a chain)
  want.insert("market/webull_l2");   // the Webull Level 2 shadow read (osa broker depth-shadow, A90; not a chain)
  for(const auto &a : brokerapi::apis()) want.insert("broker/" + a.name);
  for(const auto &w : want)
    if(!have.count(w)) std::cout << "  missing from etc/feeds.json: " << w << "\n";
  for(const auto &h : have)
    if(!want.count(h)) std::cout << "  not a provider of any stack: " << h << "\n";
  CHECK(have == want);
  // every key record of etc/key_map.json names its feeds, and each is in the catalog
  news::KeyMap km;
  errs.clear();
  CHECK(news::load_key_map_file("", OSA_BUILD_REPO, km, errs));
  for(const auto &r : km.records) {
    if(r.first.rfind("ai/", 0) == 0) continue;   // an AI backend's key (ai/alt): not a data feed; its core's gates
    if(r.second.feeds.empty()) std::cout << "  key record without feeds: " << r.first << "\n";
    CHECK(!r.second.feeds.empty());
    for(const auto &f : r.second.feeds) CHECK(have.count(f) == 1);
  }
  // every "feed" of etc/ready.json is in the catalog
  J rj;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", rj));
  for(const J &p : rj["providers"])
    if(p.contains("feed")) CHECK(have.count(p["feed"].get<std::string>()) == 1);
}

// Every job that fetches (etc/ready.json fetcher_job_prefixes, the Level 2 shadow read, and every job of the takeover's
// feed test, ft_jobs in automate/osa_takeover.sh) maps to providers of the registry, so disabling a feed reaches
// each job that uses it. A new fetching job without a line here fails this test. "type:<data type>": the chain and
// supplements of etc/providers.json; "<stack>/<name>": one registry entry; "*": every feed (the probe); "-": reads
// only other jobs' files.
TEST(every_feed_job_maps_to_a_registry_provider) {
  const std::map<std::string, std::vector<std::string>> uses = {
      {"news_chain", {"type:news"}},
      {"news_source_", {"news/<suffix>"}},
      {"news_calendar", {"type:calendar"}},
      {"news_facts", {"market/finviz_elite"}},        // the market reader's paid quote table
      {"news_check", {"-"}},
      {"news_hot_", {"-"}},
      {"news_sec_tickers", {"news/sec"}},             // the SEC's CIK -> ticker table, for the sec and e-mail sources
      {"news_stream", {"news/alpaca"}},               // the live news stream (A484): one Alpaca connection
      {"lists_", {"market/alpaca_sip"}},              // the list builders (docs/lists.md)
      {"market_feed", {"type:quotes"}},
      {"market_hourly_bars", {"market/alpaca_sip"}},   // the half hour bar store (market_hourly.h): alpaca_sip only
      {"market_hv_picks", {"market/alpaca_sip"}},      // the hourly volume picks (market_hourly.h): alpaca_sip only
      {"market_tech_bars", {"market/alpaca_sip"}},     // the technical checks' bars before the day (market_tech.h)
      {"sip_quote_poller", {"type:quotes"}},
      {"market_history_", {"type:quotes"}},
      {"market_info_table", {"market/finviz_elite"}},
      {"market_screener", {"type:screener"}},
      {"market_fundamentals", {"type:fundamentals"}},
      {"market_fam_fundamentals", {"type:fundamentals"}},
      {"market_gainers", {"type:quotes"}},
      {"market_snapshots_", {"type:quotes"}},
      {"market_splits", {"type:quotes"}},
      {"market_runners", {"type:quotes"}},
      {"market_tam_report", {"type:quotes", "type:options", "type:fundamentals"}},
      {"sip_gather", {"type:screener", "type:quotes"}},
      {"sip_fast_gainers", {"-"}},
      {"feed_probe", {"*"}},
      {"webull_depth_shadow", {"market/webull_l2", "broker/webull"}},
      {"webull_watchlist", {"broker/webull"}},                // the watch list push (A211): a broker call, no market data
  };
  auto rule_of = [&](const std::string &job, std::string &suffix) -> const std::vector<std::string> * {
    auto it = uses.find(job);
    if(it != uses.end()) return &it->second;
    const std::vector<std::string> *best = nullptr;
    size_t len = 0;
    for(const auto &kv : uses)
      if(kv.first.back() == '_' && job.rfind(kv.first, 0) == 0 && kv.first.size() > len) {
        best = &kv.second;
        len = kv.first.size();
        suffix = job.substr(len);
      }
    return best;
  };
  J cat, jobs, ready;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", cat));
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", jobs));
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ready.json", ready));
  std::set<std::string> have;
  for(const J &e : cat["feeds"]) have.insert(e["stack"].get<std::string>() + "/" + e["name"].get<std::string>());
  ProvidersConfig pc = repo_providers();
  // the feed jobs: every job that asks a live feed (its command has --live; the engine's takeover script, which
  // lists the feed test's jobs, is not in this tree)
  std::set<std::string> ft;
  for(const J &j : jobs["jobs"])
    for(const J &w : j["command"])
      if(w == "--live") ft.insert(j["name"].get<std::string>());
  CHECK(ft.size() > 10);   // the list was found
  std::set<std::string> names;
  for(const J &j : jobs["jobs"]) names.insert(j["name"].get<std::string>());
  int checked = 0;
  for(const std::string &n : names) {
    bool fetcher = n == "webull_depth_shadow" || n == "webull_watchlist" || ft.count(n);
    for(const J &p : ready["fetcher_job_prefixes"]) fetcher = fetcher || n.rfind(p.get<std::string>(), 0) == 0;
    if(!fetcher) continue;
    std::string suffix;
    const std::vector<std::string> *r = rule_of(n, suffix);
    if(!r) std::cout << "  feed job with no registry mapping (add it to this test): " << n << "\n";
    CHECK(r != nullptr);
    if(!r) continue;
    checked++;
    for(std::string id : *r) {
      if(id == "-" || id == "*") continue;
      if(id.rfind("type:", 0) == 0) {
        std::string dt = id.substr(5);
        auto it = pc.services.find(dt);
        CHECK(it != pc.services.end());
        if(it == pc.services.end()) continue;
        for(const auto &p : it->second.chain) CHECK(have.count(feed_stack_of(dt) + "/" + p.name) == 1);
        for(const auto &sp : it->second.supplements) CHECK(have.count(feed_stack_of(dt) + "/" + sp) == 1);
        continue;
      }
      size_t k = id.find("<suffix>");
      if(k != std::string::npos) id = id.substr(0, k) + suffix;
      if(!have.count(id)) std::cout << "  job " << n << ": " << id << " is not in etc/feeds.json\n";
      CHECK(have.count(id) == 1);
    }
  }
  for(const std::string &n : ft) {   // every feed test job exists in jobs.json
    if(!names.count(n)) std::cout << "  feed test job not in etc/jobs.json: " << n << "\n";
    CHECK(names.count(n) == 1);
  }
  CHECK(checked > 20);
}

TEST(loader_refuses_unknown_keys_providers_and_bad_entries) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", j));
  std::vector<FeedEntry> cat, out;
  std::vector<std::string> errs;
  CHECK(load_feeds(j, cat, errs));
  auto refused = [&](const J &f, const std::string &want) {
    std::vector<std::string> e;
    bool ok = load_feeds(f, out, e, &cat);
    bool named = false;
    for(auto &x : e) named = named || x.find(want) != std::string::npos;
    if(ok || !named) {
      std::cout << "  expected a refusal naming '" << want << "':";
      for(auto &x : e) std::cout << " [" << x << "]";
      std::cout << "\n";
    }
    CHECK(!ok && named);
  };
  auto entry = [](const std::string &stack, const std::string &name) {
    return J{{"stack", stack}, {"name", name}, {"enabled", true}, {"reason", ""}, {"changed", "2026-12-15"}};
  };
  auto file = [](const J &feeds) { return J{{"schema", "feeds/1"}, {"feeds", feeds}}; };
  // good: a sparse data root copy
  J ok = file(J::array({entry("news", "wires")}));
  ok["feeds"][0]["enabled"] = false;
  ok["feeds"][0]["reason"] = "the wire pages moved";
  errs.clear();
  CHECK(load_feeds(ok, out, errs, &cat));
  CHECK_EQ(out.size(), size_t(1));
  CHECK(!out[0].enabled);
  // refusals
  J f = ok;
  f["extra"] = 1;
  refused(f, "feeds.extra: unknown key");
  f = ok;
  f["feeds"][0]["paid"] = true;   // not a field of the registry (the chains say what is paid)
  refused(f, "paid: unknown key");
  f = ok;
  f["feeds"][0]["api_key"] = "x";
  refused(f, "credential keys are refused");
  refused(file(J::array({entry("crypto", "wires")})), "stack: required, market, news or broker");
  refused(file(J::array({entry("news", "no_such_feed")})), "unknown provider");
  refused(file(J::array({entry("market", "wires")})), "unknown provider");   // a news source is not a market provider
  f = ok;
  f["feeds"][0]["reason"] = "";
  refused(f, "required when disabled");
  f = ok;
  f["feeds"][0]["changed"] = "12/15/2026";
  refused(f, "changed: required, a date");
  f = ok;
  f["feeds"][0]["reason"] = "moved to news.example.com";
  refused(f, "names a host");
  refused(file(J::array({entry("news", "sec"), entry("news", "sec")})), "listed twice");
  refused(J{{"schema", "feeds/2"}, {"feeds", J::array()}}, "schema");
  f = ok;
  f["feeds"][0]["enabled"] = "no";
  refused(f, "enabled: required");
}

// ---- hot reload ----

TEST(a_change_is_picked_up_by_mtime_without_a_restart_and_a_bad_file_keeps_the_last_good) {
  std::string prod_root = root("reload");
  FeedsRegistry reg(prod_root, OSA_BUILD_REPO);
  CHECK(reg.refresh());
  CHECK(!reg.refresh());   // nothing changed: not read again
  int loads = reg.loads();
  CHECK(reg.enabled("news", "wires"));
  CHECK(reg.error().empty());
  disable(prod_root, "news/wires", "the wire pages moved");
  CHECK(reg.refresh());
  CHECK_EQ(reg.loads(), loads + 1);
  std::string why;
  CHECK(!reg.enabled("news", "wires", &why));
  CHECK(why.find("the wire pages moved") != std::string::npos && why.find("since 2026-12-15") != std::string::npos);
  CHECK(reg.enabled("news", "sec"));
  // a bad hand edit: refused, the last good registry kept, the reason reported
  atomic_write(prod_root + "/etc/feeds.json", "{\"schema\": \"feeds/1\", \"feeds\": [{\"stack\": \"news\", \"name\": \"nope\"}]}\n");
  CHECK(reg.refresh());
  CHECK(!reg.enabled("news", "wires"));
  CHECK(reg.error().find("refused") != std::string::npos);
  CHECK(reg.error().find("last good") != std::string::npos);
  // fixed: read again; the process-wide registry (every stack's) follows the file too
  FeedChange ch;
  std::string err;
  atomic_write(prod_root + "/etc/feeds.json", "{\"schema\": \"feeds/1\", \"feeds\": []}\n");
  CHECK(reg.refresh());
  CHECK(reg.enabled("news", "wires") && reg.error().empty());
  CHECK(feed_enabled(prod_root, "news", "wires", nullptr, OSA_BUILD_REPO));
  disable(prod_root, "news/wires");
  CHECK(!feed_enabled(prod_root, "news", "wires", nullptr, OSA_BUILD_REPO));
  CHECK(set_feed(prod_root, OSA_BUILD_REPO, "wires", true, "", "2026-12-15", ch, err));
  CHECK(ch.changed && ch.after.enabled && ch.after.reason.empty());
  CHECK(feed_enabled(prod_root, "news", "wires", nullptr, OSA_BUILD_REPO));
  // the same edit again: nothing written
  CHECK(set_feed(prod_root, OSA_BUILD_REPO, "wires", true, "", "2026-12-15", ch, err));
  CHECK(!ch.changed);
}

TEST(set_feed_refuses_unknown_ambiguous_and_no_reason) {
  std::string prod_root = root("edit");
  FeedChange ch;
  std::string why;
  CHECK(!set_feed(prod_root, OSA_BUILD_REPO, "no_such_feed", false, "x", "2026-12-15", ch, why));
  CHECK(why.find("unknown provider") != std::string::npos);
  CHECK(!set_feed(prod_root, OSA_BUILD_REPO, "alpaca", false, "x", "2026-12-15", ch, why));   // news/alpaca and broker/alpaca
  CHECK(why.find("more than one stack") != std::string::npos && why.find("broker/alpaca") != std::string::npos);
  CHECK(!set_feed(prod_root, OSA_BUILD_REPO, "news/wires", false, "  ", "2026-12-15", ch, why));
  CHECK(why.find("--reason") != std::string::npos);
  CHECK(!fs::exists(prod_root + "/etc/feeds.json"));   // nothing written by a refusal
  CHECK(set_feed(prod_root, OSA_BUILD_REPO, "news/alpaca", false, "plan cancelled", "2026-12-15", ch, why));
  CHECK(ch.changed && ch.after.stack == "news" && !ch.after.enabled);
  // the whole list is written (every catalog entry), and it loads
  J j;
  CHECK(read_json(prod_root + "/etc/feeds.json", j));
  J cat;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", cat);
  CHECK_EQ(j["feeds"].size(), cat["feeds"].size());
  CHECK(feed_enabled(prod_root, "broker", "alpaca", nullptr, OSA_BUILD_REPO));   // the other stack's alpaca is untouched
  for(const auto &e : fs::directory_iterator(prod_root + "/etc"))   // atomic: no temporary file left
    CHECK(e.path().filename().string().find(".tmp") == std::string::npos);
}

// ---- the chain ----

TEST(a_disabled_provider_is_skipped_and_is_not_a_fallback_or_a_fail) {
  std::string prod_root = root("skip");
  ProvidersConfig pc = repo_providers();
  // the news chain (poll "all", A89): finviz (paid primary) disabled, benzinga and alpaca (paid) answer. Not a
  // fallback and not a per-source FAIL: benzinga is the primary now and both remaining paid sources are polled.
  disable(prod_root, "news/finviz", "plan cancelled");
  ProviderChain chain(pc.services["news"], prod_root);
  Fake f;
  f.up = {"finviz", "benzinga", "alpaca"};
  CycleReport r = chain.run(fri(10, 0), f.fn());
  CHECK(r.ok);
  CHECK_EQ(r.provider, std::string("benzinga"));
  CHECK(std::find(f.asked.begin(), f.asked.end(), "finviz") == f.asked.end());   // never asked
  CHECK(std::find(f.asked.begin(), f.asked.end(), "alpaca") != f.asked.end());   // every enabled paid source polled
  CHECK(std::find(f.asked.begin(), f.asked.end(), "nasdaq") == f.asked.end());   // the free backup not needed
  CHECK(r.level == Level::Pass);
  CHECK(!r.paid_disabled);
  CHECK(r.event.empty());
  CHECK_EQ(r.disabled.size(), size_t(1));
  J st = status_of(prod_root, "news");
  CHECK_EQ(st["primary"].get<std::string>(), std::string("benzinga"));
  CHECK(st["failed"].empty());   // poll "all": the disabled source is not named failing
  CHECK(!st["on_fallback"].get<bool>() && !st["paid_fallback"].get<bool>());
  CHECK_EQ(st["disabled"], J::array({"finviz"}));
  CHECK(level_of(st) == Level::Pass);
  CHECK(alerts_with(prod_root, "provider_").empty() && alerts_with(prod_root, "feeds_paid").empty());
  // usable() leaves it out too (the services that fetch in parts)
  for(const auto &p : chain.usable(fri(10, 1))) CHECK(p.name != "finviz");
  // a free backup disabled while the paid primary is down: the next free one is the fallback (a FAIL as before:
  // a disabled provider never hides a paid primary that is down)
  disable(prod_root, "market/nasdaq_screener");
  ProviderChain sc(pc.services["screener"], prod_root);
  Fake g;
  g.up = {"nasdaq_screener", "yfinance_screens"};
  r = sc.run(fri(10, 0), g.fn());
  CHECK_EQ(r.provider, std::string("yfinance_screens"));
  CHECK(std::find(g.asked.begin(), g.asked.end(), "nasdaq_screener") == g.asked.end());
  CHECK(r.level == Level::Fail);   // the paid primary is down: that is the FAIL, not the disabled backup
  CHECK(alerts_with(prod_root, "provider_fallback:screener").size() == 1);
  // the service status counts: a DISABLED level only when every provider of a chain is disabled
  ServiceRow row;
  for(const auto &x : read_service_rows(prod_root))
    if(x.service == "news") row = x;
  CHECK(row.level == Level::Pass);
  CHECK(row_text(row).find("disabled: finviz") != std::string::npos);
}

// A95: a status left by a feed test (written while osa_prod owned the feeds) is HELD with a note while osa_prod does not own them
// (osa_services providers check counts it HELD, never FAIL); once osa_prod owns the feeds again it FAILs as normal
TEST(a_feed_test_status_is_held_while_osa_does_not_own_the_feeds) {
  std::string prod_root = root("leftover");   // osa_prod owns the feeds: the feed test
  ProvidersConfig pc = repo_providers();
  ProviderChain sc(pc.services["screener"], prod_root);
  Fake f;   // every provider down
  CycleReport r = sc.run(fri(16, 5), f.fn());
  CHECK(r.level == Level::Fail);
  auto row_of = [&prod_root]() {
    ServiceRow row;
    for(const auto &x : read_service_rows(prod_root))
      if(x.service == "screener") row = x;
    return row;
  };
  CHECK(row_of().level == Level::Fail);   // osa_prod owns the feeds: a FAIL
  CHECK(row_of().leftover.empty());
  J st = status_of(prod_root, "screener");
  CHECK(feed_test_leftover(prod_root, "screener", st, true).empty());
  // the feed test's undo: the old OSA owns the feeds (the file says so, or there is none)
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "old_osa"}}.dump() + "\n");
  ServiceRow row = row_of();
  CHECK(row.level == Level::Held);
  CHECK_EQ(row.leftover, "from the feed test at " + st.value("updated", "") + ", not current");
  CHECK(row_text(row).find("from the feed test at") != std::string::npos);
  CHECK(row_text(row).find("HTTP 503") != std::string::npos);
  fs::remove(prod_root + "/etc/feeds_owner.json");
  CHECK(row_of().level == Level::Held);
  int n[6] = {0, 0, 0, 0, 0, 0};
  for(const auto &x : read_service_rows(prod_root)) n[static_cast<int>(x.level)]++;
  CHECK_EQ(n[static_cast<int>(Level::Fail)], 0);
  // a status the chain wrote while held (the old OSA owns the feeds) is no leftover: HELD as it always was
  ProviderChain held(pc.services["screener"], prod_root);
  held.run(fri(16, 10), f.fn());
  CHECK(feed_test_leftover(prod_root, "screener", status_of(prod_root, "screener"), false).empty());
  // osa_prod owns the feeds again: a fresh failing status FAILs as normal
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "osa"}}.dump() + "\n");
  ProviderChain again(pc.services["screener"], prod_root);
  again.run(fri(16, 30), f.fn());
  CHECK(row_of().level == Level::Fail);
  CHECK(row_of().leftover.empty());
}

TEST(every_provider_disabled_is_disabled_not_failed_and_nothing_is_fetched) {
  std::string prod_root = root("all_off");
  ProvidersConfig pc = repo_providers();
  disable(prod_root, "market/alpaca_contracts", "no options data used");   // A231: the options chain's paid primary
  disable(prod_root, "market/ooa_opra", "no options data used");
  disable(prod_root, "market/yfinance_options", "no options data used");
  ProviderChain chain(pc.services["options"], prod_root);
  Fake f;
  f.up = {"ooa_opra"};
  CycleReport r = chain.run(fri(10, 0), f.fn());
  CHECK(f.asked.empty());
  CHECK(!r.ok);
  CHECK(r.level == Level::Disabled);
  CHECK_EQ(r.event, std::string("disabled"));
  J st = status_of(prod_root, "options");
  CHECK(st["all_disabled"].get<bool>());
  CHECK(level_of(st) == Level::Disabled);
  CHECK(alerts_with(prod_root, "provider_").empty() && alerts_with(prod_root, "feeds_paid").empty());
  // a news supplement (a chain of one) disabled: DISABLED, its source not polled
  disable(prod_root, "news/wires");
  std::unique_ptr<news::NewsSource> src = news::make_source("wires");
  CHECK(src != nullptr);
  news::Store store(prod_root);
  news::DisabledFetcher fetch;
  news::ChainPoll cp = news::poll_supplement(*src, fetch, store, prod_root, {}, fri(10, 0));
  CHECK(cp.polls.empty());   // not even asked
  CHECK(cp.cycle.level == Level::Disabled);
  CHECK(level_of(status_of(prod_root, "news_wires")) == Level::Disabled);
  int n[6] = {0, 0, 0, 0, 0, 0};
  for(const auto &x : read_service_rows(prod_root)) n[static_cast<int>(x.level)]++;
  CHECK_EQ(n[static_cast<int>(Level::Disabled)], 2);
  CHECK_EQ(n[static_cast<int>(Level::Fail)], 0);
  // the news staleness check does not watch a disabled supplement
  std::string jobs = prod_root + "/etc/jobs.json";
  J jj;
  read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", jj);
  for(J &x : jj["jobs"])
    if(x.value("name", "") == "news_source_wires" || x.value("name", "") == "news_source_sec") x["enabled"] = true;
  atomic_write(jobs, jj.dump());
  std::vector<std::string> w = news::watched_sources(jobs, pc.services["news"], prod_root);
  CHECK(std::find(w.begin(), w.end(), "sec") != w.end());
  CHECK(std::find(w.begin(), w.end(), "wires") == w.end());
}

TEST(the_last_paid_provider_disabled_is_a_fail_alerted_once_a_day) {
  std::string prod_root = root("last_paid");
  ProvidersConfig pc = repo_providers();
  ProviderChain chain(pc.services["quotes"], prod_root);
  Fake f;
  f.up = {"alpaca_sip", "yfinance"};
  CHECK(chain.run(fri(10, 0), f.fn()).level == Level::Pass);
  // hot: the same chain object (a running service) sees the change on its next cycle
  disable(prod_root, "market/alpaca_sip", "plan cancelled");
  CycleReport r = chain.run(fri(10, 1), f.fn());
  CHECK(r.ok);
  CHECK_EQ(r.provider, std::string("yfinance"));
  CHECK(r.paid_disabled);
  CHECK(r.level == Level::Fail);
  CHECK_EQ(r.event, std::string("paid_disabled"));
  J st = status_of(prod_root, "quotes");
  CHECK(st["paid_disabled"].get<bool>());
  CHECK(level_of(st) == Level::Fail);
  std::vector<J> a = alerts_with(prod_root, "feeds_paid_disabled:quotes");
  CHECK_EQ(a.size(), size_t(1));
  CHECK(!a.empty() && a[0].value("level", "") == "error");
  // the same day: no second alert; the next trading day: once more
  chain.run(fri(10, 2), f.fn());
  chain.run(fri(15, 0), f.fn());
  CHECK_EQ(alerts_with(prod_root, "feeds_paid_disabled:quotes").size(), size_t(1));
  chain.run(mon(9, 0), f.fn());
  CHECK_EQ(alerts_with(prod_root, "feeds_paid_disabled:quotes").size(), size_t(2));
  // paid_gaps says the same (the CLI and the readiness check use it)
  FeedsRegistry reg = feeds_now(prod_root, OSA_BUILD_REPO);
  std::vector<PaidGap> g = paid_gaps(pc, reg);
  CHECK_EQ(g.size(), size_t(1));
  CHECK(!g.empty() && g[0].chain == "quotes" && g[0].free_left);
  // the news chain: some of its three paid providers disabled is no gap; all three are
  disable(prod_root, "news/finviz");
  disable(prod_root, "news/benzinga");
  CHECK_EQ(paid_gaps(pc, feeds_now(prod_root, OSA_BUILD_REPO)).size(), size_t(1));
  disable(prod_root, "news/alpaca");
  CHECK_EQ(paid_gaps(pc, feeds_now(prod_root, OSA_BUILD_REPO)).size(), size_t(2));
  // the brokers: the last account disabled
  for(const auto &b : brokerapi::apis()) disable(prod_root, "broker/" + b.name, "no broker yet");
  bool broker_gap = false;
  for(const auto &x : paid_gaps(pc, feeds_now(prod_root, OSA_BUILD_REPO))) broker_gap = broker_gap || x.stack == "broker";
  CHECK(broker_gap);
  // enabled again: the chain is back on its paid primary, no FAIL
  FeedChange ch;
  std::string why;
  CHECK(set_feed(prod_root, OSA_BUILD_REPO, "market/alpaca_sip", true, "", "2026-12-15", ch, why));
  r = chain.run(mon(9, 1), f.fn());
  CHECK_EQ(r.provider, std::string("alpaca_sip"));
  CHECK(r.level == Level::Pass);
  CHECK(!status_of(prod_root, "quotes").contains("paid_disabled"));
}

TEST(probe_skip_hook_names_the_disabled_feed) {
  std::string prod_root = root("probe");
  std::string why;
  CHECK(!probe_skip(prod_root, "news", "sec", why));
  disable(prod_root, "news/sec", "the SEC feed moved");
  CHECK(probe_skip(prod_root, "news", "sec", why));
  CHECK(why.find("disabled: the SEC feed moved") == 0);
  CHECK(!probe_skip(prod_root, "calendar", "fred", why));
  disable(prod_root, "market/fred");
  CHECK(probe_skip(prod_root, "calendar", "fred", why));   // the calendar is in the market stack
}

// ---- keys ----

namespace {
std::string fake_drsecrets(const std::string &dir) {
  std::string p = dir + "/drsecrets.sh";
  atomic_write(p, "# fake drsecrets: sourced with a group\n"
                  "echo \"$1\" >> \"$(dirname \"${BASH_SOURCE[0]}\")/calls\"\n"
                  "case \"$1\" in\n"
                  "  news) export FAKE_SEC_UA=fake-ua FAKE_FINNHUB=fake-token ;;\n"
                  "  other) export FAKE_OTHER=fake-other ;;\n"
                  "esac\n");
  return p;
}
J key_map(const std::string &script) {
  return J{{"schema", "key_map/1"},
           {"drsecrets", script},
           {"records",
            {{"news/sec", {{"group", "news"}, {"feeds", {"news/sec"}}, {"fields", {{"user_agent", "FAKE_SEC_UA"}}}}},
             {"news/finnhub", {{"group", "news"}, {"feeds", {"news/finnhub", "market/finnhub"}}, {"fields", {{"token", "FAKE_FINNHUB"}}}}},
             {"other/x", {{"group", "other"}, {"feeds", {"news/wires"}}, {"fields", {{"v", "FAKE_OTHER"}}}}}}}};
}
}  // namespace

TEST(a_disabled_feeds_key_record_is_not_loaded) {
  std::string prod_root = root("keys");
  std::string script = fake_drsecrets(prod_root);
  for(const char *v : {"FAKE_SEC_UA", "FAKE_FINNHUB", "FAKE_OTHER"}) unsetenv(v);
  atomic_write(prod_root + "/etc/key_map.json", key_map(script).dump());
  // the map's feeds are checked: a bad one is refused
  news::KeyMap m;
  std::vector<std::string> errs;
  J bad = key_map(script);
  bad["records"]["news/sec"]["feeds"] = J::array({"news"});
  CHECK(!news::load_key_map(bad, m, errs));
  disable(prod_root, "news/sec", "not used");
  disable(prod_root, "news/wires", "not used");
  disable(prod_root, "news/finnhub", "news not used; the calendar still reads it");
  news::LiveKeys keys(prod_root, OSA_BUILD_REPO);
  CHECK(keys.ready());
  std::string v;
  CHECK(!keys.field("news/sec", "user_agent", v));
  CHECK(v.empty());
  CHECK(keys.why().find("not loaded") != std::string::npos && keys.why().find("etc/feeds.json") != std::string::npos);
  CHECK(keys.why().find("fake") == std::string::npos);   // names only
  // a record serving two feeds loads while one of them is in use (market/finnhub, the calendar)
  CHECK(keys.field("news/finnhub", "token", v));
  CHECK_EQ(v, std::string("fake-token"));
  // a group whose only record is disabled is never read
  CHECK(!keys.field("other/x", "v", v));
  std::string calls;
  read_text(prod_root + "/calls", calls);
  CHECK_EQ(calls, std::string("news\n"));
  // the environment is not a way around it: a job started with the variable set still gets no key
  setenv("FAKE_SEC_UA", "fake-env-ua", 1);
  CHECK(!keys.field("news/sec", "user_agent", v));
  unsetenv("FAKE_SEC_UA");
  // enabled again: the same reader (the same process) loads it
  FeedChange ch;
  std::string why;
  CHECK(set_feed(prod_root, OSA_BUILD_REPO, "news/wires", true, "", "2026-12-15", ch, why));
  news::LiveKeys k2(prod_root, OSA_BUILD_REPO);
  CHECK(k2.field("other/x", "v", v));
  CHECK_EQ(v, std::string("fake-other"));
}

TEST_MAIN()
