// SPDX-License-Identifier: GPL-3.0-or-later
// The FAIL alerts to the phone (cpp/src/manager/alert_push.h, CHANGELOG A93): the severity filter (every FAIL kind,
// the scorecard's red alerts, the warnings that a part of OSA stopped working (A412), no other WARN), each alert pushed once from the saved read position, the 30-minute quiet
// key, the 10-an-hour throttle and its held-back note, the switch (etc/notify.json alerts_push, off by default: "would
// push" only), a failed send tried again then given up, a missing key logged (no retry, no crash), old alerts, a
// replaced file, the lock, the message format. FakeAlertSender only: nothing here sends a push (the sender script and
// its stub curl are CTest alert_push_cli).
#include <sys/file.h>
#include <fcntl.h>
#include <unistd.h>

#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "alert_push.h"
#include "alerts.h"
#include "calendar.h"
#include "json_io.h"
#include "notify.h"
#include "provider_chain.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static Ts tue(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 15}, hh * 60 + mm); }

static void raise(const std::string &prod_root, const std::string &key, const std::string &level, const std::string &text, Ts t) {
  append_jsonl(prod_root + "/var/alerts.jsonl", J{{"time", cal::et_iso(t)}, {"day", "2026-12-15"}, {"key", key}, {"level", level},
                                           {"text", text}, {"source", "osa_manager"}});
}
static NotifyConfig on() {
  NotifyConfig n;
  n.configured = true;
  n.alerts_push = true;
  return n;
}
static int run(const std::string &prod_root, Ts now, AlertSender &s, const NotifyConfig &nc, std::string *out = nullptr, bool print = false) {
  AlertPushOptions o;
  o.prod_data = prod_root;
  o.now = now;
  o.host = "nodeA";
  o.print_only = print;
  std::ostringstream os;
  int rc = run_alert_push(o, nc, s, os);
  if(out) *out = os.str();
  return rc;
}
static std::string logtext(const std::string &prod_root) {
  std::string t;
  read_text(prod_root + "/logs/alert_push.log", t);
  return t;
}
static bool has(const std::string &hay, const std::string &needle) { return hay.find(needle) != std::string::npos; }
// a first run with an empty file: the read position starts at the file's start
static void prime(const std::string &prod_root, AlertSender &s, const NotifyConfig &nc, Ts t) {
  fs::create_directories(prod_root + "/var");
  std::ofstream(prod_root + "/var/alerts.jsonl", std::ios::app).flush();
  run(prod_root, t, s, nc);
}

TEST(severity_filter_fails_red_scorecards_and_stopped_parts) {
  CHECK(alert_pushable(J{{"key", "provider_fallback:market"}, {"level", "error"}}));
  CHECK(alert_pushable(J{{"key", "provider_down:news"}, {"level", "error"}}));
  CHECK(alert_pushable(J{{"key", "feed_probe:2026-12-15"}, {"level", "error"}}));       // the daily feed check
  CHECK(alert_pushable(J{{"key", "ready_fail:2026-12-15"}, {"level", "error"}}));
  CHECK(alert_pushable(J{{"key", "some_new_fail_kind:x"}, {"level", "error"}}));       // generic: the level decides
  for(const char *k : {"red_day:core1:2026-12-15", "red_days_3:core1:2026-12-15", "red_week:core1:2026-W51", "review_core:core1:2026-W51"})
    CHECK(alert_pushable(J{{"key", k}, {"level", "info"}}));
  CHECK(!alert_pushable(J{{"key", "provider_fallback:lists"}, {"level", "warn"}}));     // a free primary: WARN
  CHECK(!alert_pushable(J{{"key", "job_fail_streak:alert_push"}, {"level", "warn"}}));
  // A412: a part of OSA has stopped working: a WARN in the file, pushed at normal priority (it was never pushed before)
  for(const char *k : {"job_fail_streak:replay_archive_nightly", "service_stale:news", "core_all_refused:core1", "jobs_missed:2026-12-15",
                       "live:core1:refused", "trade_report:not_sent"}) {
    CHECK(alert_pushable(J{{"key", k}, {"level", "warn"}}));
    CHECK_EQ(alert_push_priority(J{{"key", k}, {"level", "warn"}}), 0);
    CHECK(!alert_pushable(J{{"key", k}, {"level", "info"}}));
  }
  CHECK(!alert_pushable(J{{"key", "news_calendar_source:x"}, {"level", "warn"}}));
  CHECK_EQ(alert_push_priority(J{{"key", "red_day:c:d"}}), 0);
  CHECK_EQ(alert_push_priority(J{{"key", "ready_fail:d"}}), 1);
}

TEST(message_format_is_old_osas_style) {
  J r{{"time", "2026-12-15T09:00:12"}, {"key", "ready_fail:2026-12-15"}, {"level", "error"}, {"text", "readiness 09:00 FAIL: feeds\n\tand\x01 more"}};
  CHECK_EQ(alert_push_text(r, "nodeA"), std::string("OSA nodeA: READINESS FAIL 09:00: readiness 09:00 FAIL: feeds and more"));
  r["key"] = "provider_fallback:market";
  CHECK(has(alert_push_text(r, "nodeA"), "OSA nodeA: FEED FALLBACK FAIL 09:00: "));
  r["key"] = "feed_probe:2026-12-15";
  CHECK(has(alert_push_text(r, "nodeA"), "FEED CHECK FAIL"));
  r["key"] = "review_core:c1:2026-W51";
  CHECK(has(alert_push_text(r, "nodeA"), "SCORECARD RED"));
  r["key"] = "stop_failed:c1:ABC";
  CHECK(has(alert_push_text(r, "nodeA"), "FAIL stop_failed 09:00"));
  r["text"] = std::string(400, 'x');
  CHECK_EQ(alert_push_text(r, "nodeA").size(), static_cast<size_t>(kAlertPushMaxChars));
}

TEST(each_alert_kind_pushes_once) {
  std::string prod_root = osa_test::scratch("ap_kinds");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(8, 59));
  Ts t = tue(9, 0);
  raise(prod_root, "provider_fallback:market", "error", "market: PAID primary alpaca is down (401), data from backup yahoo (FAIL)", t);
  raise(prod_root, "feed_probe:2026-12-15", "error", "feed probe: 1 FAIL", t);
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness 09:00 FAIL: feeds", t);
  raise(prod_root, "red_day:core1:2026-12-15", "info", "PROD core core1: red day", t);
  raise(prod_root, "review_core:core1:2026-W51", "error", "PROD core core1: review this core", t);
  raise(prod_root, "job_fail_streak:x", "warn", "x failed 3 times", t);              // a WARN that something stopped: pushed (A412)
  raise(prod_root, "provider_fallback:lists", "warn", "lists: primary down (WARN)", t);
  std::string out;
  CHECK_EQ(run(prod_root, t + 30, s, on(), &out), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(6));
  CHECK(has(out, "7 new, 6 pushed"));
  CHECK(has(out, "1 not for the phone"));
  bool fb = false, probe = false, ready = false, red = false;
  for(auto &m : s.sent) {
    fb |= has(m.text, "OSA nodeA: FEED FALLBACK FAIL 09:00: market: PAID primary");
    probe |= has(m.text, "FEED CHECK FAIL");
    ready |= has(m.text, "READINESS FAIL 09:00: readiness 09:00 FAIL");
    if(has(m.text, "red day")) {
      red = true;
      CHECK_EQ(m.priority, 0);
    } else if(has(m.text, "JOB FAILING")) {
      CHECK_EQ(m.priority, 0);
    } else CHECK_EQ(m.priority, 1);
  }
  CHECK(fb && probe && ready && red);
  // the next run reads from the saved position: nothing again
  CHECK_EQ(run(prod_root, t + 90, s, on(), &out), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(6));
  CHECK(has(out, "0 new"));
  CHECK(has(logtext(prod_root), "sent ready_fail:2026-12-15"));
}

TEST(alerts_from_the_real_writers_are_pushed) {
  // the AlertLog the manager, the provider chain and the readiness check write through
  std::string prod_root = osa_test::scratch("ap_writer");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(3, 29));
  AlertLog log(prod_root + "/var/alerts.jsonl");
  CHECK(log.raise("ready_fail:2026-12-15", "error", "readiness 03:30 FAIL: keys", tue(3, 30)));
  CHECK_EQ(run(prod_root, tue(3, 31), s, on()), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
  CHECK(has(s.sent[0].text, "READINESS FAIL 03:30"));
}

// the feed FAILs as the provider chain writes them (integration of A89 / A91 / A92 with A93): the news chain's
// per-source FAIL, its fallback to the free backup, a chain left without a paid provider, and the daily feed check
TEST(feed_fails_from_the_chain_and_the_probe_are_pushed) {
  std::string prod_root = osa_test::scratch("ap_feeds");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(9, 59));
  fs::create_directories(prod_root + "/etc");
  atomic_write(prod_root + "/etc/feeds_owner.json", R"({"schema": "feeds_owner/1", "owner": "osa"})");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  auto answer = [](std::set<std::string> up) {
    return [up](const data::ProviderSpec &p) { return up.count(p.name) ? data::Attempt{true, ""} : data::Attempt{false, "HTTP 503 from " + p.name}; };
  };
  {
    data::ProviderChain news(pc.services["news"], prod_root);
    news.run(tue(10, 0), answer({"finviz", "alpaca"}));    // benzinga fails, the others answer: provider_failed
  }
  {
    data::ProviderChain news(pc.services["news"], prod_root);
    news.run(tue(10, 20), answer({"nasdaq"}));              // every paid source down, the free backup: provider_fallback
  }
  J reg;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/feeds.json", reg));
  for(J &e : reg["feeds"])
    if(e["stack"] == "market" && (e["name"] == "finviz_elite" || e["name"] == "alpaca_sip")) {
      e["enabled"] = false;
      e["reason"] = "plan cancelled";
    }
  atomic_write(prod_root + "/etc/feeds.json", reg.dump());
  {
    data::ProviderChain scr(pc.services["screener"], prod_root);
    scr.run(tue(10, 21), answer({"nasdaq_screener"}));      // no paid provider left: feeds_paid_disabled
  }
  AlertLog(prod_root + "/var/alerts.jsonl").raise("feed_probe:2026-12-15", "error", "feed probe 08:55 FAIL: benzinga (paid feed failed)", tue(10, 21));
  std::string all;
  read_text(prod_root + "/var/alerts.jsonl", all);
  for(const char *k : {"provider_failed:news:benzinga", "provider_fallback:news", "feeds_paid_disabled:screener", "feed_probe:2026-12-15"})
    CHECK(has(all, std::string("\"key\":\"") + k));
  CHECK_EQ(run(prod_root, tue(10, 22), s, on()), 0);
  bool failed = false, fallback = false, paid_off = false, probe = false;
  for(auto &m : s.sent) {
    failed |= has(m.text, "FEED SOURCE FAIL") && has(m.text, "benzinga");
    fallback |= has(m.text, "FEED FALLBACK FAIL") && has(m.text, "news");
    paid_off |= has(m.text, "PAID FEEDS DISABLED FAIL") && has(m.text, "screener");
    probe |= has(m.text, "FEED CHECK FAIL 10:21");
    CHECK_EQ(m.priority, 1);
  }
  if(!(failed && fallback && paid_off && probe))
    for(auto &m : s.sent) std::cout << "  sent: " << m.text << "\n";
  CHECK(failed && fallback && paid_off && probe);
}

TEST(a_key_is_quiet_for_30_minutes) {
  std::string prod_root = osa_test::scratch("ap_quiet");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(9, 0));
  raise(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 1));
  run(prod_root, tue(9, 1), s, on());
  raise(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 20));
  run(prod_root, tue(9, 20), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
  CHECK(has(logtext(prod_root), "quiet (pushed in the last 30 min) provider_down:news"));
  raise(prod_root, "provider_down:news", "error", "news: no provider answered", tue(9, 32));
  run(prod_root, tue(9, 32), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(2));
  // another key is not held by it
  raise(prod_root, "provider_down:market", "error", "market: no provider answered", tue(9, 33));
  run(prod_root, tue(9, 33), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(3));
}

TEST(at_most_10_an_hour_and_the_next_push_says_how_many_were_held) {
  std::string prod_root = osa_test::scratch("ap_throttle");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(10, 0));
  for(int i = 0; i < 12; i++) raise(prod_root, "stop_failed:c1:S" + std::to_string(i), "error", "stop not placed", tue(10, 1));
  std::string out;
  CHECK_EQ(run(prod_root, tue(10, 1), s, on(), &out), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushMaxPerHour));
  CHECK(has(out, "2 held back"));
  CHECK(has(logtext(prod_root), "held back (10 pushes in the last hour) stop_failed:c1:S11"));
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(10, 30));
  run(prod_root, tue(10, 30), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushMaxPerHour));   // still 10 in the last hour
  raise(prod_root, "provider_down:news", "error", "news down", tue(11, 2));
  run(prod_root, tue(11, 2), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushMaxPerHour + 1));
  CHECK(has(s.sent.back().text, "(+3 held back: var/alerts.jsonl)"));
  CHECK(s.sent.back().text.size() <= static_cast<size_t>(kAlertPushMaxChars));
}

// A413: with no later push the held back alerts were never told
TEST(held_back_alerts_get_one_summary_when_there_is_room) {
  std::string prod_root = osa_test::scratch("ap_held");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(10, 0));
  for(int i = 0; i < 12; i++) raise(prod_root, "stop_failed:c1:S" + std::to_string(i), "error", "stop not placed", tue(10, 1));
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(10, 1));
  run(prod_root, tue(10, 1), s, on());
  const size_t cap = static_cast<size_t>(kAlertPushMaxPerHour);
  CHECK_EQ(s.sent.size(), cap);
  run(prod_root, tue(10, 59), s, on());
  CHECK_EQ(s.sent.size(), cap);   // no room yet
  s.rc = 1;
  CHECK_EQ(run(prod_root, tue(11, 2), s, on()), 1);   // not sent: it stays for the next run
  s.rc = 0;
  CHECK_EQ(run(prod_root, tue(11, 3), s, on()), 0);
  CHECK_EQ(s.sent.size(), cap + 2);
  CHECK(has(s.sent.back().text, "OSA nodeA: 3 alerts held back"));
  CHECK(has(s.sent.back().text, "FAIL stop_failed, READINESS FAIL"));
  CHECK_EQ(s.sent.back().priority, 1);
  run(prod_root, tue(11, 4), s, on());
  CHECK_EQ(s.sent.size(), cap + 2);   // once
}

TEST(switch_off_logs_would_push_and_moves_on) {
  std::string prod_root = osa_test::scratch("ap_off");
  FakeAlertSender s;
  NotifyConfig none;   // no etc/notify.json
  prime(prod_root, s, none, tue(9, 0));
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness 09:00 FAIL: feeds", tue(9, 0));
  std::string out;
  CHECK_EQ(run(prod_root, tue(9, 1), s, none, &out), 0);
  CHECK(s.sent.empty());
  CHECK(has(out, "off: no etc/notify.json"));
  CHECK(has(logtext(prod_root), "would push (no etc/notify.json) ready_fail:2026-12-15: OSA nodeA: READINESS FAIL 09:00"));
  NotifyConfig off = on();
  off.alerts_push = false;   // the file is there, the switch is off
  raise(prod_root, "feed_probe:2026-12-15", "error", "feed probe FAIL", tue(9, 2));
  CHECK_EQ(run(prod_root, tue(9, 3), s, off), 0);
  CHECK(s.sent.empty());
  CHECK(has(logtext(prod_root), "would push (etc/notify.json alerts_push false) feed_probe:2026-12-15"));
  // turned on: what was logged while off is not sent afterwards (the position moved on); new alerts are
  CHECK_EQ(run(prod_root, tue(9, 4), s, on()), 0);
  CHECK(s.sent.empty());
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL again", tue(9, 5));
  run(prod_root, tue(9, 5), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));   // the would-push of 09:01 does not make it quiet
  // a refused notify.json: nothing sent, the reason logged, exit 1
  NotifyConfig bad;
  bad.error = "etc/notify.json: alerts_push must be true or false";
  raise(prod_root, "provider_down:x", "error", "x down", tue(9, 6));
  CHECK_EQ(run(prod_root, tue(9, 6), s, bad), 1);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
  CHECK(has(logtext(prod_root), "would push (etc/notify.json refused) provider_down:x"));
}

TEST(print_sends_and_records_nothing) {
  std::string prod_root = osa_test::scratch("ap_print");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(9, 0));
  std::string before;
  read_text(prod_root + "/var/alert_push/state.json", before);
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1));
  std::string out;
  CHECK_EQ(run(prod_root, tue(9, 1), s, on(), &out, true), 0);
  CHECK(s.sent.empty());
  CHECK(has(out, "would push ready_fail:2026-12-15"));
  std::string after;
  read_text(prod_root + "/var/alert_push/state.json", after);
  CHECK_EQ(after, before);
  run(prod_root, tue(9, 2), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
}

// A413: 3 tries in 3 minutes lost the alert in any short network outage; now 7 tries over about an hour
TEST(a_failed_send_is_tried_for_an_hour_then_given_up) {
  std::string prod_root = osa_test::scratch("ap_retry");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(9, 0));
  s.rc = 1;
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1));
  CHECK_EQ(run(prod_root, tue(9, 1), s, on()), 1);
  std::vector<int> tries;   // the minutes after 09:01 with a try
  for(int m = 1; m <= 90; m++) {
    size_t before = s.sent.size();
    run(prod_root, tue(9, 1) + m * 60, s, on());
    if(s.sent.size() > before) tries.push_back(m);
  }
  CHECK(tries == (std::vector<int>{1, 3, 7, 15, 31, 63}));
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushTries));
  CHECK(has(logtext(prod_root), "gave up ready_fail:2026-12-15 after 7 tries"));
  // a send that works on the second try
  raise(prod_root, "provider_down:news", "error", "news down", tue(10, 40));
  CHECK_EQ(run(prod_root, tue(10, 40), s, on()), 1);
  s.rc = 0;
  CHECK_EQ(run(prod_root, tue(10, 41), s, on()), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushTries + 2));
  CHECK_EQ(run(prod_root, tue(10, 42), s, on()), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(kAlertPushTries + 2));
}

TEST(a_missing_key_is_a_logged_error_not_a_crash) {
  std::string prod_root = osa_test::scratch("ap_nokey");
  FakeAlertSender s;
  prime(prod_root, s, on(), tue(9, 0));
  s.rc = 2;   // the sender: no key record alerts/pushover
  raise(prod_root, "ready_fail:2026-12-15", "error", "readiness FAIL", tue(9, 1));
  std::string out;
  CHECK_EQ(run(prod_root, tue(9, 1), s, on(), &out), 1);
  CHECK(has(out, "1 not sent"));
  CHECK(has(logtext(prod_root), "ERROR not sent ready_fail:2026-12-15: the push is not configured (no key record alerts/pushover"));
  CHECK_EQ(run(prod_root, tue(9, 2), s, on()), 0);   // not retried: a missing key does not fix itself
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
  // the real sender with no program: not configured, no crash
  ScriptAlertSender none("/nonexistent/osa_alert_push.sh", prod_root);
  CHECK_EQ(none.push("x", 1), 2);
}

TEST(old_alerts_and_a_replaced_file) {
  std::string prod_root = osa_test::scratch("ap_old");
  FakeAlertSender s;
  // first run on a file with history: only the last 120 minutes are pushed
  fs::create_directories(prod_root + "/var");
  raise(prod_root, "ready_fail:2026-12-14", "error", "yesterday", tue(9, 0) - 86400);
  raise(prod_root, "ready_fail:2026-12-15", "error", "today", tue(8, 30));
  CHECK_EQ(run(prod_root, tue(9, 0), s, on()), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(1));
  CHECK(has(s.sent[0].text, "today"));
  CHECK(has(logtext(prod_root), "first run: 1 alerts older than 120 min not pushed"));
  // the file replaced by a shorter one: read from its start
  fs::remove(prod_root + "/var/alerts.jsonl");
  raise(prod_root, "provider_down:news", "error", "news down", tue(9, 10));
  CHECK_EQ(run(prod_root, tue(9, 10), s, on()), 0);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(2));
  // a torn last line waits for its newline
  {
    std::ofstream f(prod_root + "/var/alerts.jsonl", std::ios::app);
    f << "{\"time\": \"2026-12-15T09:20:00\", \"key\": \"provider_down:market\", \"level\": \"error\", \"te";
  }
  run(prod_root, tue(9, 20), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(2));
  {
    std::ofstream f(prod_root + "/var/alerts.jsonl", std::ios::app);
    f << "xt\": \"market down\"}\n";
  }
  run(prod_root, tue(9, 21), s, on());
  CHECK_EQ(s.sent.size(), static_cast<size_t>(3));
  CHECK(has(s.sent.back().text, "market down"));
}

TEST(one_run_at_a_time) {
  std::string prod_root = osa_test::scratch("ap_lock");
  FakeAlertSender s;
  fs::create_directories(prod_root + "/var/alert_push");
  int fd = ::open((prod_root + "/var/alert_push/state.json.lock").c_str(), O_CREAT | O_RDWR, 0644);
  CHECK(fd >= 0 && ::flock(fd, LOCK_EX) == 0);
  std::string out;
  CHECK_EQ(run(prod_root, tue(9, 0), s, on(), &out), 3);
  ::close(fd);
  CHECK_EQ(run(prod_root, tue(9, 0), s, on(), &out), 0);
}

TEST(notify_json_alerts_push_switch) {
  std::string prod_root = osa_test::scratch("ap_notify");
  CHECK(!load_notify(prod_root).alerts_push);   // no file: off
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"push\": [\"/bin/true\"], \"trade_report\": true}\n");
  NotifyConfig n = load_notify(prod_root);
  CHECK(n.configured);
  CHECK(!n.alerts_push);                 // missing key: off
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"alerts_push\": true}\n");
  CHECK(load_notify(prod_root).alerts_push);
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"alerts_push\": \"yes\"}\n");
  n = load_notify(prod_root);
  CHECK(!n.configured);
  CHECK(has(n.error, "alerts_push must be true or false"));
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"alerts_push\": true, \"pushover_token\": \"x\"}\n");
  CHECK(has(load_notify(prod_root).error, "keys never go in a file"));
}

TEST_MAIN()
