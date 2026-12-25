// SPDX-License-Identifier: GPL-3.0-or-later
// The provider chain (cpp/src/data/provider_chain.h, docs/data_providers.md): the paid primary first, free backups
// after; a fallback from a paid primary is logged, shown in services/<service>/status.json, counted (FAIL) and
// alerted; the primary is probed on a short backoff and the service returns to it as soon as it answers; a
// free-only chain on its backup is a WARN; every record carries its source; nothing fetches while the old OSA owns the
// feeds; etc/providers.json is checked on load. Fake providers only: nothing here touches the network.
#include <algorithm>
#include <filesystem>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "news_service.h"
#include "provider_chain.h"
#include "test_main.h"

using namespace osa;
using namespace osa::data;
namespace fs = std::filesystem;

static Ts fri(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 11}, hh * 60 + mm); }
static Ts mon(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 14}, hh * 60 + mm); }
static std::string repo_providers() { return std::string(OSA_BUILD_REPO) + "/etc/providers.json"; }

static void set_owner(const std::string &prod_root, const std::string &owner) {
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", owner}}.dump() + "\n");
}
static std::string make_root(const std::string &name, bool osa_owns = true) {
  std::string prod_root = osa_test::scratch("prov_" + name);
  if(osa_owns) set_owner(prod_root, "osa");
  return prod_root;
}
static ChainConfig chain_of(const std::string &service, std::vector<std::pair<std::string, bool>> provs, int probe = 60, int cap = 300) {
  ChainConfig c;
  c.service = service;
  for(auto &p : provs) c.chain.push_back(ProviderSpec{p.first, p.first, p.second, ""});
  c.probe_sec = probe;
  c.probe_cap_sec = cap;
  return c;
}
// A fake provider set: which providers answer, and who was asked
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
static J status_of(const std::string &prod_root, const std::string &svc) {
  J j;
  read_json(service_status_path(prod_root, svc), j);
  return j;
}
static std::vector<J> alerts(const std::string &prod_root) { return read_jsonl(prod_root + "/var/alerts.jsonl"); }

// ---- config ----

TEST(repo_providers_file_is_valid_and_paid_first) {
  ProvidersConfig pc;
  std::vector<std::string> errs;
  bool ok = load_providers_file(repo_providers(), pc, errs);
  for(auto &e : errs) std::cout << e << "\n";
  CHECK(ok);
  CHECK_EQ(pc.services.size(), service_names().size());
  for(const auto &name : service_names()) {
    const ChainConfig &c = pc.services[name];
    CHECK(!c.chain.empty());
    // every data type has a paid primary (owner rule), except the calendar: no paid calendar source exists (D57)
    if(name == "calendar") CHECK(!c.primary().paid);
    else CHECK(c.primary().paid);
    bool free_seen = false;
    for(const auto &p : c.chain) {
      CHECK(!(p.paid && free_seen));
      free_seen = free_seen || !p.paid;
    }
    // and a free backup; news (D46): the chain is the paid sources in the old OSA's order (finviz, benzinga, alpaca)
    // then nasdaq, the free backup (the owner 12/15); the other free company news sources are supplements
    CHECK(free_seen);
    if(name == "news") {
      std::vector<std::string> want = {"finviz", "benzinga", "alpaca", "nasdaq"}, got;
      for(const auto &p : c.chain) got.push_back(p.name);
      CHECK(got == want);
      CHECK(c.poll_all());   // the owner 12/15: every paid news source every cycle
      for(const char *s : {"finnhub", "google"})
        CHECK(std::find(c.supplements.begin(), c.supplements.end(), s) != c.supplements.end());
      CHECK(std::find(c.supplements.begin(), c.supplements.end(), "nasdaq") == c.supplements.end());
    }
  }
  CHECK_EQ(pc.services["news"].primary().name, std::string("finviz"));
  CHECK_EQ(pc.services["screener"].primary().name, std::string("finviz_elite"));
  CHECK_EQ(pc.services["quotes"].primary().name, std::string("alpaca_sip"));
}

static bool refused(const std::function<void(J &)> &edit, const std::string &want) {
  J j;
  read_json(repo_providers(), j);
  edit(j);
  ProvidersConfig pc;
  std::vector<std::string> errs;
  bool ok = load_providers(j, pc, errs);
  bool found = false;
  for(auto &e : errs) found = found || e.find(want) != std::string::npos;
  if(ok || !found) {
    std::cout << "expected a refusal with \"" << want << "\", got:";
    for(auto &e : errs) std::cout << " [" << e << "]";
    std::cout << "\n";
  }
  return !ok && found;
}

TEST(config_validation_refuses_bad_files) {
  CHECK(refused([](J &j) { j["extra"] = 1; }, "providers.extra: unknown key"));
  CHECK(refused([](J &j) { j["schema"] = "providers/2"; }, "providers.schema"));
  CHECK(refused([](J &j) { j["services"]["news"]["polling"] = 5; }, "services.news.polling: unknown key"));
  CHECK(refused([](J &j) { j["services"]["news"]["poll"] = 5; }, "services.news.poll: \"first\" or \"all\""));
  CHECK(refused([](J &j) { j["services"]["news"]["chain"][0]["api_key"] = "x"; }, "credential keys are refused"));
  CHECK(refused([](J &j) { j["services"]["news"]["chain"][0]["token"] = "x"; }, "credential keys are refused"));
  CHECK(refused([](J &j) { j["services"]["quotes"]["chain"][0]["title"] = "see example.com"; }, "names a host"));
  CHECK(refused([](J &j) { j["services"]["quotes"]["chain"][0]["note"] = "https://x/y"; }, "names a host"));
  CHECK(refused([](J &j) { j["services"]["quotes"]["chain"][0]["name"] = "Alpaca.SIP"; }, ".name: required"));
  CHECK(refused([](J &j) { j["services"]["quotes"]["chain"][0].erase("paid"); }, ".paid: required"));
  CHECK(refused(
      [](J &j) {   // the old OSA's free mode: the free source first
        auto &c = j["services"]["quotes"]["chain"];
        std::swap(c[0], c[1]);
      },
      "after free provider yfinance"));
  CHECK(refused([](J &j) { j["services"]["news"]["chain"].push_back(j["services"]["news"]["chain"][0]); }, "listed twice"));
  CHECK(refused([](J &j) { j["services"]["news"]["supplements"].push_back("finviz"); }, "also in the chain"));
  CHECK(refused([](J &j) { j["services"]["news"]["poll"] = "some"; }, ".poll"));
  CHECK(refused([](J &j) { j["services"]["news"]["chain"] = J::array(); }, "a list of 1 to 12 providers"));
  CHECK(refused([](J &j) { j["services"].erase("options"); }, "services.options: missing"));
  CHECK(refused([](J &j) { j["services"]["crypto"] = j["services"]["news"]; }, "unknown data type"));
  CHECK(refused([](J &j) { j["services"]["news"]["probe_sec"] = 1; }, "out of range"));
  CHECK(refused([](J &j) { j["services"]["news"]["probe_cap_sec"] = 20; }, "must not be under probe_sec"));
  CHECK(refused([](J &j) { j["services"]["news"]["probe_sec"] = "60"; }, "whole number"));
}

TEST(feeds_owner_defaults_to_old_osa) {
  std::string prod_root = osa_test::scratch("prov_owner");
  CHECK_EQ(read_feeds_owner(prod_root).owner, std::string("old_osa"));   // missing file
  CHECK(!read_feeds_owner(prod_root).from_file);
  atomic_write(prod_root + "/etc/feeds_owner.json", "{not json");
  CHECK(!read_feeds_owner(prod_root).osa());
  CHECK(!read_feeds_owner(prod_root).error.empty());
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema":"feeds_owner/1","owner":"osa_prod"})");
  CHECK(!read_feeds_owner(prod_root).osa());
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema":"feeds_owner/1","owner":"osa","extra":1})");
  CHECK(!read_feeds_owner(prod_root).osa());
  set_owner(prod_root, "old_osa");
  CHECK(!read_feeds_owner(prod_root).osa() && read_feeds_owner(prod_root).from_file);
  set_owner(prod_root, "osa");
  CHECK(read_feeds_owner(prod_root).osa());
}

// ---- the chain ----

TEST(old_osa_owns_the_feeds_no_fetch_and_status_held) {
  for(bool with_file : {false, true}) {
    std::string prod_root = make_root(with_file ? "held_file" : "held_nofile", false);
    if(with_file) set_owner(prod_root, "old_osa");
    ProviderChain ch(chain_of("quotes", {{"alpaca_sip", true}, {"yfinance", false}}), prod_root);
    Fake f;
    f.up = {"alpaca_sip", "yfinance"};
    CycleReport r = ch.run(fri(10, 0), f.fn());
    CHECK(f.asked.empty());   // one poller per provider: nothing is asked
    CHECK(r.held && !r.ok);
    CHECK(r.level == Level::Held);
    J s = status_of(prod_root, "quotes");
    CHECK_EQ(s.value("last_error", ""), std::string(kFeedsHeld));
    CHECK_EQ(s.value("last_error", ""), std::string("old_osa owns the feeds (one poller per provider)"));
    CHECK(!s.value("ok", true) && !s.value("on_fallback", true) && !s.value("paid_fallback", true));
    CHECK(level_of(s) == Level::Held);
    CHECK(alerts(prod_root).empty());   // the expected state before the takeover: not an alert
    J c;
    CHECK(read_json(service_dir(prod_root, "quotes") + "/chain.json", c));
    CHECK_EQ(c.value("feeds_owner", ""), std::string("old_osa"));
  }
}

TEST(status_file_has_exactly_the_service_status_shape) {
  std::string prod_root = make_root("shape");
  ProviderChain ch(chain_of("news", {{"finviz", true}, {"finnhub", false}}), prod_root);
  Fake f;
  f.up = {"finviz"};
  ch.run(fri(10, 0), f.fn());
  J s = status_of(prod_root, "news");
  std::vector<std::string> keys;
  for(auto it = s.begin(); it != s.end(); ++it) keys.push_back(it.key());
  std::set<std::string> want = {"schema", "service", "updated", "ok", "provider", "primary", "on_fallback", "paid_fallback", "last_ok", "last_error"};
  CHECK_EQ(keys.size(), want.size());
  for(auto &k : keys) CHECK(want.count(k) == 1);
  CHECK_EQ(s["schema"].get<std::string>(), std::string("service_status/1"));
  CHECK_EQ(s["service"].get<std::string>(), std::string("news"));
  CHECK_EQ(s["updated"].get<std::string>(), std::string("2026-12-11T10:00:00"));
  CHECK(s["ok"].get<bool>());
  CHECK_EQ(s["provider"].get<std::string>(), std::string("finviz"));
  CHECK_EQ(s["primary"].get<std::string>(), std::string("finviz"));
  CHECK(!s["on_fallback"].get<bool>() && !s["paid_fallback"].get<bool>());
  CHECK_EQ(s["last_ok"].get<std::string>(), std::string("2026-12-11T10:00:00"));
  CHECK_EQ(s["last_error"].get<std::string>(), std::string(""));
  CHECK(level_of(s) == Level::Pass);
  CHECK(alerts(prod_root).empty());
  CHECK(!fs::exists(service_dir(prod_root, "news") + "/events.jsonl"));   // nothing changed: no event
}

TEST(paid_primary_down_backup_used_logged_alerted_fail) {
  std::string prod_root = make_root("paid_down");
  ProviderChain ch(chain_of("quotes", {{"alpaca_sip", true}, {"yfinance", false}}), prod_root);
  Fake f;
  f.up = {"alpaca_sip", "yfinance"};
  ch.run(fri(10, 0), f.fn());
  f.up = {"yfinance"};
  f.asked.clear();
  CycleReport r = ch.run(fri(10, 1), f.fn());
  CHECK_EQ(f.asked.size(), static_cast<size_t>(2));   // the primary first, then the backup
  CHECK_EQ(f.asked[0], std::string("alpaca_sip"));
  CHECK(r.ok && r.provider == "yfinance");
  CHECK_EQ(r.event, std::string("fallback"));
  CHECK(r.level == Level::Fail);
  CHECK(r.alerted);
  J s = status_of(prod_root, "quotes");
  CHECK(s["ok"].get<bool>());
  CHECK_EQ(s["provider"].get<std::string>(), std::string("yfinance"));
  CHECK_EQ(s["primary"].get<std::string>(), std::string("alpaca_sip"));
  CHECK(s["on_fallback"].get<bool>() && s["paid_fallback"].get<bool>());
  CHECK_EQ(s["last_error"].get<std::string>(), std::string("alpaca_sip: HTTP 503 from alpaca_sip"));
  CHECK(level_of(s) == Level::Fail);
  // the one alert path
  auto al = alerts(prod_root);
  CHECK_EQ(al.size(), static_cast<size_t>(1));
  CHECK_EQ(al[0].value("key", ""), std::string("provider_fallback:quotes"));
  CHECK_EQ(al[0].value("level", ""), std::string("error"));
  CHECK(al[0].value("text", "").find("PAID primary alpaca_sip") != std::string::npos);
  // logged
  auto ev = read_jsonl(service_dir(prod_root, "quotes") + "/events.jsonl");
  CHECK_EQ(ev.size(), static_cast<size_t>(1));
  CHECK_EQ(ev[0].value("event", ""), std::string("fallback"));
  CHECK_EQ(ev[0].value("level", ""), std::string("FAIL"));
  // still on the backup the next cycles: the primary rests (60 s, then 120 s), no second alert today
  f.asked.clear();
  r = ch.run(fri(10, 1) + 30, f.fn());
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));   // alpaca_sip resting: not asked
  CHECK_EQ(f.asked[0], std::string("yfinance"));
  CHECK(r.event.empty() && !r.alerted && r.level == Level::Fail);
  CHECK_EQ(alerts(prod_root).size(), static_cast<size_t>(1));
  // the rows the readiness check and the cockpit read
  auto rows = read_service_rows(prod_root);
  int fails = 0;
  for(auto &row : rows) fails += row.level == Level::Fail;
  CHECK_EQ(fails, 1);
  for(auto &row : rows)
    if(row.service == "quotes") CHECK(row_text(row).find("on backup yfinance, paid primary alpaca_sip down") != std::string::npos);
}

TEST(primary_probed_on_short_backoff_and_switched_back) {
  std::string prod_root = make_root("recover");
  ProviderChain ch(chain_of("screener", {{"finviz_elite", true}, {"nasdaq_screener", false}}, 60, 300), prod_root);
  Fake f;
  f.up = {"nasdaq_screener"};
  Ts t = fri(9, 0);
  // the rests: 60, 120, 240, 300 (cap), 300
  std::vector<Ts> probes;
  for(int s = 0; s < 1200; s += 30) {
    f.asked.clear();
    ch.run(t + s, f.fn());
    if(!f.asked.empty() && f.asked[0] == "finviz_elite") probes.push_back(s);
  }
  std::vector<Ts> want = {0, 60, 180, 420, 720, 1020};
  CHECK_EQ(probes.size(), want.size());
  for(size_t i = 0; i < std::min(probes.size(), want.size()); i++) CHECK_EQ(probes[i], want[i]);
  CHECK(level_of(status_of(prod_root, "screener")) == Level::Fail);
  // the primary answers again at its next probe: back on it at once
  f.up = {"finviz_elite", "nasdaq_screener"};
  f.asked.clear();
  CycleReport r = ch.run(t + 1320, f.fn());
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));
  CHECK_EQ(r.provider, std::string("finviz_elite"));
  CHECK_EQ(r.event, std::string("recovered"));
  J s = status_of(prod_root, "screener");
  CHECK_EQ(s["provider"].get<std::string>(), std::string("finviz_elite"));
  CHECK(!s["on_fallback"].get<bool>() && !s["paid_fallback"].get<bool>());
  CHECK_EQ(s["last_error"].get<std::string>(), std::string(""));
  CHECK(level_of(s) == Level::Pass);
  auto ev = read_jsonl(service_dir(prod_root, "screener") + "/events.jsonl");
  CHECK_EQ(ev.size(), static_cast<size_t>(2));
  CHECK_EQ(ev.back().value("event", ""), std::string("recovered"));
  // the chain state is kept across runs (each job run is a new process)
  ProviderChain again(chain_of("screener", {{"finviz_elite", true}, {"nasdaq_screener", false}}), prod_root);
  CHECK_EQ(again.state().mode, std::string("primary"));
  CHECK_EQ(again.state().providers.at("finviz_elite").failures_in_row, 0);
}

TEST(a_long_fallback_is_alerted_again_each_day) {
  std::string prod_root = make_root("daily");
  Fake f;
  f.up = {"yfinance"};
  {
    ProviderChain ch(chain_of("fundamentals", {{"finviz_elite", true}, {"yfinance", false}}), prod_root);
    ch.run(fri(10, 0), f.fn());
    ch.run(fri(15, 0), f.fn());
  }
  CHECK_EQ(alerts(prod_root).size(), static_cast<size_t>(1));
  ProviderChain next_day(chain_of("fundamentals", {{"finviz_elite", true}, {"yfinance", false}}), prod_root);
  CycleReport r = next_day.run(mon(9, 0), f.fn());
  CHECK(r.event.empty() && r.alerted);   // no change, but a new day: the reminder
  CHECK_EQ(alerts(prod_root).size(), static_cast<size_t>(2));
}

TEST(free_only_chain_fallback_is_warn_not_fail) {
  std::string prod_root = make_root("free_only");
  ProviderChain ch(chain_of("options", {{"free_a", false}, {"free_b", false}}), prod_root);
  Fake f;
  f.up = {"free_b"};
  CycleReport r = ch.run(fri(10, 0), f.fn());
  CHECK(r.ok && r.provider == "free_b");
  CHECK(r.level == Level::Warn);
  J s = status_of(prod_root, "options");
  CHECK(s["on_fallback"].get<bool>());
  CHECK(!s["paid_fallback"].get<bool>());
  CHECK(level_of(s) == Level::Warn);
  auto al = alerts(prod_root);
  CHECK_EQ(al.size(), static_cast<size_t>(1));
  CHECK_EQ(al[0].value("level", ""), std::string("warn"));
  CHECK(al[0].value("text", "").find("(WARN)") != std::string::npos);
}

TEST(second_paid_provider_is_still_a_paid_fallback) {
  std::string prod_root = make_root("paid2");
  ProviderChain ch(chain_of("news", {{"finviz", true}, {"alpaca", true}, {"finnhub", false}}), prod_root);
  Fake f;
  f.up = {"alpaca"};
  CycleReport r = ch.run(fri(10, 0), f.fn());
  CHECK(r.provider == "alpaca" && r.level == Level::Fail);
  CHECK(status_of(prod_root, "news")["paid_fallback"].get<bool>());
}

TEST(nothing_answers_is_a_fail_with_provider_empty) {
  std::string prod_root = make_root("all_down");
  ProviderChain ch(chain_of("quotes", {{"alpaca_sip", true}, {"yfinance", false}}), prod_root);
  Fake f;
  CycleReport r = ch.run(fri(10, 0), f.fn());
  CHECK(!r.ok && r.event == "down" && r.level == Level::Fail);
  J s = status_of(prod_root, "quotes");
  CHECK(!s["ok"].get<bool>());
  CHECK_EQ(s["provider"].get<std::string>(), std::string(""));
  CHECK_EQ(s["last_ok"].get<std::string>(), std::string(""));
  CHECK(!s["on_fallback"].get<bool>() && !s["paid_fallback"].get<bool>());
  auto al = alerts(prod_root);
  CHECK_EQ(al.size(), static_cast<size_t>(1));
  CHECK_EQ(al[0].value("key", ""), std::string("provider_down:quotes"));
}

TEST(json_records_are_tagged_with_their_source) {
  std::vector<J> recs = {J{{"symbol", "ABCD"}, {"last", 1.5}}, J{{"symbol", "EFGH"}, {"source", "old"}}};
  tag_records(recs, "yfinance");
  for(auto &r : recs) CHECK_EQ(r.value("source", ""), std::string("yfinance"));
}

// ---- the news service on the chain ----

namespace {
// answers by source: a recorded body for some, an HTTP status for others; counts what was asked
struct BySource : news::Fetcher {
  std::map<std::string, news::Response> ans;
  std::vector<std::string> asked;
  news::Response get(const news::Request &r) override {
    asked.push_back(r.source);
    auto it = ans.find(r.source);
    return it == ans.end() ? news::Response{0, "", "no script"} : it->second;
  }
};
const news::Recorded *first_of(const std::vector<news::Recorded> &rec, const std::string &src) {
  for(const auto &r : rec)
    if(r.source == src && r.status == 200) return &r;
  return nullptr;
}
}  // namespace

static int alerts_with(const std::string &prod_root, const std::string &key) {
  int n = 0;
  for(const J &a : alerts(prod_root)) n += a.value("key", "") == key;
  return n;
}
static const char *FINVIZ_EMPTY = "Title,Source,Date,Url,Category,Ticker\n";
static std::string bz_body() {
  std::string t;
  read_text(std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/benzinga/news.json", t);
  return t;
}

TEST(news_chain_polls_all_three_paid_sources_every_cycle) {
  // the owner 12/15: "every cycle, like the old OSA": finviz, benzinga and alpaca are each asked every cycle
  std::vector<news::Recorded> rec;
  std::string why;
  CHECK(news::load_recorded(std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/replay_2026-12-11", rec, &why));
  const news::Recorded *fz = first_of(rec, "finviz");
  const news::Recorded *al = first_of(rec, "alpaca");
  CHECK(fz && al);
  if(!fz || !al) return;
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  CHECK(pc.services["news"].poll_all());
  std::string prod_root = make_root("news_all");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{200, fz->body, ""};
  f.ans["benzinga"] = news::Response{200, "[]", ""};
  f.ans["alpaca"] = news::Response{200, al->body, ""};
  std::vector<std::string> watch = al->symbols.empty() ? std::vector<std::string>{"NVDA"} : al->symbols;
  Ts now = al->t;
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, watch, now);
  CHECK(r.cycle.ok);
  CHECK(r.cycle.level == Level::Pass);
  CHECK_EQ(r.cycle.provider, std::string("finviz"));   // the first that answered
  CHECK((f.asked == std::vector<std::string>{"finviz", "benzinga", "alpaca"}));
  CHECK_EQ(r.polls.size(), static_cast<size_t>(3));
  J s = status_of(prod_root, "news");
  CHECK_EQ(s.value("poll", ""), std::string("all"));
  CHECK(s["failed"].empty() && s["paid_failed"].empty());
  CHECK(!s.value("on_fallback", true));
  // items of both answering sources are stored, each tagged with its source
  std::set<std::string> apis;
  for(const auto &e : fs::directory_iterator(prod_root + "/news/items"))
    if(e.path().extension() == ".jsonl")
      for(const J &line : read_jsonl(e.path().string())) apis.insert(line.value("api", ""));
  CHECK(apis.count("alpaca") == 1);
  // the staleness check watches every chain source
  std::string jobs = prod_root + "/jobs.json";
  atomic_write(jobs, R"({"jobs":[{"name":"news_chain","enabled":true},{"name":"news_source_sec","enabled":true}]})");
  auto w = news::watched_sources(jobs, pc.services["news"], prod_root);
  CHECK((w == std::vector<std::string>{"sec", "finviz", "benzinga", "alpaca"}));
  // the next cycle, a minute later: all three again
  f.asked.clear();
  news::poll_chain(ch, f, store, prod_root, watch, now + 60);
  CHECK((f.asked == std::vector<std::string>{"finviz", "benzinga", "alpaca"}));
}

TEST(news_chain_requests_per_cycle) {
  // 500 watched symbols at the defaults: finviz 400 symbols in batches of 10 (40), benzinga 500 in 50 (10),
  // alpaca 500 in 30 (17): 67 requests a cycle
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_reqs");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  f.ans["benzinga"] = news::Response{200, "[]", ""};
  f.ans["alpaca"] = news::Response{200, "{\"news\": []}", ""};
  std::vector<std::string> watch;
  for(int i = 0; i < 500; i++) watch.push_back("S" + std::to_string(1000 + i));
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, watch, fri(10, 0));
  CHECK(r.cycle.ok && r.cycle.level == Level::Pass);
  std::map<std::string, int> n;
  for(const auto &s : f.asked) n[s]++;
  CHECK_EQ(n["finviz"], 40);
  CHECK_EQ(n["benzinga"], 10);
  CHECK_EQ(n["alpaca"], 17);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(67));
}

TEST(news_chain_dedupes_the_same_story_across_sources) {
  // benzinga and alpaca carry the same story (same headline and day, different ids and URLs): one stored item with
  // both apis and the symbols of both; a different story with the same URL stays its own item (no URL dedupe)
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_dedupe");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  f.ans["benzinga"] = news::Response{200, bz_body(), ""};
  // alpaca: the benzinga ABCD story again (its own id, its own URL, an extra symbol) and one new story that shares
  // the benzinga EFGH story's URL
  f.ans["alpaca"] = news::Response{200, R"({"news": [
    {"id": 77, "headline": "ABCD Quarterly Sales Top Forecasts As Orders Climb", "created_at": "2026-12-11T14:36:00Z",
     "symbols": ["ABCD", "IJKL"], "url": "https://other.example.invalid/abcd", "summary": "", "source": "benzinga"},
    {"id": 78, "headline": "IJKL Board Names New Chief Financial Officer", "created_at": "2026-12-11T14:40:00Z",
     "symbols": ["IJKL"], "url": "https://www.example.com/news/efgh-target", "summary": "", "source": "benzinga"}]})", ""};   // public-endpoint: none (an example.com test URL, never fetched)
  Ts now = fri(10, 30);
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, {"ABCD", "EFGH", "IJKL"}, now);
  CHECK(r.cycle.ok);
  std::vector<news::Item> items = store.day_items("2026-12-11");
  CHECK_EQ(items.size(), static_cast<size_t>(4));   // benzinga's 3 + alpaca's new story
  int abcd = 0;
  for(const auto &i : items)
    if(i.title.rfind("ABCD Quarterly Sales", 0) == 0) {
      abcd++;
      CHECK((i.apis == std::vector<std::string>{"benzinga", "alpaca"}));
      CHECK(std::find(i.symbols.begin(), i.symbols.end(), "IJKL") != i.symbols.end());
    }
  CHECK_EQ(abcd, 1);
  // the same answers again: nothing new (each source's own ids)
  f.asked.clear();
  news::poll_chain(ch, f, store, prod_root, {"ABCD", "EFGH", "IJKL"}, now + 60);
  CHECK_EQ(store.day_items("2026-12-11").size(), static_cast<size_t>(4));
}

TEST(news_chain_paid_source_failure_is_a_fail_naming_it) {
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_one_fail");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  f.ans["benzinga"] = news::Response{500, "", ""};
  f.ans["alpaca"] = news::Response{200, "{\"news\": []}", ""};
  Ts now = fri(10, 0);
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now);
  CHECK(r.cycle.ok);                       // news still flows from finviz and alpaca
  CHECK(r.cycle.level == Level::Warn);     // A284: a paid source is down, the others answer: WARN
  CHECK_EQ(r.cycle.event, std::string("failed"));
  J s = status_of(prod_root, "news");
  CHECK((s["paid_failed"] == J::array({"benzinga"})));
  CHECK(s.value("last_error", "").find("benzinga: HTTP 500") == 0);
  CHECK(level_of(s) == Level::Warn);
  CHECK_EQ(alerts_with(prod_root, "provider_failed:news:benzinga"), 1);
  CHECK_EQ(alerts_with(prod_root, "provider_down:news"), 0);
  auto al = alerts(prod_root);
  CHECK(!al.empty() && al.back().value("level", "") == "error" && al.back().value("text", "").find("PAID provider benzinga failed") != std::string::npos);
  // the counter: the readiness rows count news as FAIL, naming benzinga
  bool found = false;
  for(const auto &row : read_service_rows(prod_root))
    if(row.service == "news") {
      found = true;
      CHECK(row.level == Level::Warn);
      CHECK(row_text(row).find("benzinga failing") != std::string::npos);
    }
  CHECK(found);
  // the next cycles: benzinga rests (probe backoff, at most probe_cap_sec), no second alert the same day
  f.asked.clear();
  news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 30);
  CHECK(std::find(f.asked.begin(), f.asked.end(), "benzinga") == f.asked.end());
  CHECK(level_of(status_of(prod_root, "news")) == Level::Warn);
  news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 120);   // asked again, fails again
  CHECK_EQ(alerts_with(prod_root, "provider_failed:news:benzinga"), 1);
  // finviz failing is the same kind of FAIL: no fallback any more
  f.ans["finviz"] = news::Response{403, "", ""};
  f.ans["benzinga"] = news::Response{200, "[]", ""};
  news::ChainPoll r3 = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 600);
  J s3 = status_of(prod_root, "news");
  CHECK(r3.cycle.ok && !s3.value("on_fallback", true) && !s3.value("paid_fallback", true));
  CHECK((s3["paid_failed"] == J::array({"finviz"})));
  CHECK_EQ(alerts_with(prod_root, "provider_failed:news:finviz"), 1);
  CHECK_EQ(alerts_with(prod_root, "provider_fallback:news"), 0);
  // all answering again: PASS (after finviz's 403 rest, 1800 s from now + 600: a refused key rests 30 minutes, A247)
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 600 + 1800);
  CHECK(level_of(status_of(prod_root, "news")) == Level::Pass);
}

TEST(news_chain_all_paid_sources_down_is_a_hard_fail) {
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_all_down");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{403, "", ""};
  f.ans["benzinga"] = news::Response{500, "", ""};
  f.ans["alpaca"] = news::Response{0, "", "no answer from alpaca_news: timeout"};
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, fri(10, 0));
  CHECK(!r.cycle.ok);
  CHECK_EQ(r.cycle.event, std::string("down"));
  CHECK(r.cycle.level == Level::Fail);
  J s = status_of(prod_root, "news");
  CHECK(!s.value("ok", true));
  CHECK_EQ(s["paid_failed"].size(), static_cast<size_t>(3));
  CHECK_EQ(alerts_with(prod_root, "provider_down:news"), 1);
  for(const char *n : {"finviz", "benzinga", "alpaca"}) CHECK_EQ(alerts_with(prod_root, std::string("provider_failed:news:") + n), 1);
  // the free backup was asked too (it did not answer either): no alert of its own, it is in the down alert
  CHECK(std::find(f.asked.begin(), f.asked.end(), "nasdaq") != f.asked.end());
  CHECK_EQ(alerts_with(prod_root, "provider_failed:news:nasdaq"), 0);
  CHECK_EQ(alerts_with(prod_root, "provider_fallback:news"), 0);
}

static const char *NASDAQ_EMPTY = "{\"data\": {\"rows\": []}, \"status\": {\"rCode\": 200}}";

TEST(news_chain_nasdaq_is_the_backup_only_when_every_paid_source_is_down) {
  // the owner 12/15: "keep it as free backup if the pay sources are off or not working"
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_backup");
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  f.ans["benzinga"] = news::Response{500, "", ""};
  f.ans["alpaca"] = news::Response{200, "{\"news\": []}", ""};
  f.ans["nasdaq"] = news::Response{200, NASDAQ_EMPTY, ""};
  Ts now = fri(10, 0);
  // one paid source down, two answering: the backup is not asked, and it is not "failing"
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now);
  CHECK(std::find(f.asked.begin(), f.asked.end(), "nasdaq") == f.asked.end());
  CHECK((status_of(prod_root, "news")["failed"] == J::array({"benzinga"})));
  CHECK_EQ(alerts_with(prod_root, "provider_fallback:news"), 0);
  // all three paid sources down: the backup answers, a FAIL
  f.ans["finviz"] = news::Response{403, "", ""};
  f.ans["alpaca"] = news::Response{0, "", "no answer from alpaca_news: timeout"};
  f.asked.clear();
  r = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 120);
  CHECK(std::find(f.asked.begin(), f.asked.end(), "nasdaq") != f.asked.end());
  CHECK(r.cycle.ok);
  CHECK_EQ(r.cycle.event, std::string("fallback"));
  CHECK(r.cycle.level == Level::Fail);
  CHECK_EQ(r.cycle.provider, std::string("nasdaq"));
  J s = status_of(prod_root, "news");
  CHECK(s.value("on_fallback", false) && s.value("paid_fallback", false));
  CHECK_EQ(s.value("provider", ""), std::string("nasdaq"));
  CHECK_EQ(s["paid_failed"].size(), static_cast<size_t>(3));
  CHECK(level_of(s) == Level::Fail);
  CHECK_EQ(alerts_with(prod_root, "provider_fallback:news"), 1);   // the fallback FAIL ...
  for(const char *n : {"finviz", "benzinga", "alpaca"})     // ... on top of one FAIL per paid source
    CHECK_EQ(alerts_with(prod_root, std::string("provider_failed:news:") + n), 1);
  CHECK_EQ(alerts_with(prod_root, "provider_down:news"), 0);
  bool named = false;
  for(const J &a : alerts(prod_root))
    if(a.value("key", "") == "provider_fallback:news")
      named = a.value("level", "") == "error" && a.value("text", "").find("free backup nasdaq") != std::string::npos;
  CHECK(named);
  // the staleness check watches the backup only while the chain is on it
  std::string jobs = prod_root + "/jobs.json";
  atomic_write(jobs, R"({"jobs":[{"name":"news_chain","enabled":true}]})");
  CHECK((news::watched_sources(jobs, pc.services["news"], prod_root) == std::vector<std::string>{"finviz", "benzinga", "alpaca", "nasdaq"}));
  // still down a cycle later (the paid sources rest): the backup again (not due yet = its last good poll), no second
  // fallback alert
  news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 150);
  CHECK_EQ(alerts_with(prod_root, "provider_fallback:news"), 1);
  CHECK_EQ(status_of(prod_root, "news").value("provider", ""), std::string("nasdaq"));
  // the paid sources answer again: recovered, the backup is left alone and not watched (after finviz's 403 rest,
  // 1800 s from its refusal at now + 120: a refused key rests 30 minutes, A247)
  f.ans["finviz"] = news::Response{200, FINVIZ_EMPTY, ""};
  f.ans["benzinga"] = news::Response{200, "[]", ""};
  f.ans["alpaca"] = news::Response{200, "{\"news\": []}", ""};
  f.asked.clear();
  r = news::poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 120 + 1800);
  CHECK(std::find(f.asked.begin(), f.asked.end(), "nasdaq") == f.asked.end());
  CHECK_EQ(r.cycle.event, std::string("recovered"));
  CHECK(level_of(status_of(prod_root, "news")) == Level::Pass);
  CHECK((news::watched_sources(jobs, pc.services["news"], prod_root) == std::vector<std::string>{"finviz", "benzinga", "alpaca"}));
}

TEST(news_chain_held_while_old_osa_owns_the_feeds_even_with_the_job_enabled) {
  ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(load_providers_file(repo_providers(), pc, errs));
  std::string prod_root = make_root("news_held", false);
  atomic_write(prod_root + "/etc/jobs.json", R"({"jobs":[{"name":"news_chain","enabled":true}]})");
  CHECK(news::job_enabled(prod_root + "/etc/jobs.json", "news_chain"));
  news::Store store(prod_root, 3650);
  ProviderChain ch(pc.services["news"], prod_root);
  BySource f;
  news::ChainPoll r = news::poll_chain(ch, f, store, prod_root, {"NVDA"}, fri(10, 0));
  CHECK(r.cycle.held);
  CHECK(f.asked.empty());
  CHECK(r.polls.empty());
  CHECK(level_of(status_of(prod_root, "news")) == Level::Held);
  CHECK_EQ(status_of(prod_root, "news").value("last_error", ""), std::string(kFeedsHeld));
}

// OTT lesson 2: a free source with no paid backup (the halts feed) answering 403 must not fail quietly
TEST(halts_403_is_shown_backed_off_and_alerted_once) {
  std::string prod_root = make_root("halts403");
  news::Store store(prod_root, 3650);
  auto src = news::make_source("nasdaq_halts");   // backoff base 60 s, cap 900 s
  BySource f;
  f.ans["nasdaq_halts"] = news::Response{403, "Forbidden", ""};
  Ts t = fri(10, 0);
  news::ChainPoll r = news::poll_supplement(*src, f, store, prod_root, {}, t);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));
  // the source's status file: the 403 and its backoff, after one cycle
  news::SourceStatus st = news::load_status(prod_root, "nasdaq_halts");
  CHECK_EQ(st.last_http, 403);
  CHECK_EQ(st.failures_in_row, 1);
  CHECK(!st.blocked.empty());
  for(auto &kv : st.blocked) {
    CHECK_EQ(kv.second.http, 403);
    CHECK_EQ(kv.second.until, t + 60);
  }
  CHECK(st.last_error.find("HTTP 403") != std::string::npos);
  // the service status: not ok, with the reason
  J s = status_of(prod_root, "news_nasdaq_halts");
  CHECK_EQ(s.value("schema", ""), std::string("service_status/1"));
  CHECK_EQ(s.value("service", ""), std::string("news_nasdaq_halts"));
  CHECK(!s.value("ok", true) || s.value("on_fallback", false));
  CHECK(s.value("last_error", "").find("HTTP 403") != std::string::npos);
  CHECK(level_of(s) == Level::Fail);
  CHECK(r.cycle.event == "down" && r.cycle.alerted);
  // more polls through the day: still failing, backed off, and still one alert
  for(int k = 1; k <= 40; k++) news::poll_supplement(*src, f, store, prod_root, {}, t + 30 * k);
  CHECK(f.asked.size() < 10);   // backed off: no request while blocked
  st = news::load_status(prod_root, "nasdaq_halts");
  CHECK(st.failures_in_row >= 2);
  for(auto &kv : st.blocked) CHECK(kv.second.until > t + 60);
  int n = 0;
  for(const J &a : alerts(prod_root)) n += a.value("key", "") == "provider_down:news_nasdaq_halts";
  CHECK_EQ(n, 1);
  CHECK_EQ(alerts(prod_root).size(), static_cast<size_t>(1));
  // counted by the readiness rows
  bool seen = false;
  for(auto &row : read_service_rows(prod_root))
    if(row.service == "news_nasdaq_halts") seen = row.level == Level::Fail;
  CHECK(seen);
}

TEST_MAIN()
