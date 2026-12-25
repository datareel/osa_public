// SPDX-License-Identifier: GPL-3.0-or-later
// The shared rate limiter of the rate-limited providers (data/rate_limit.h, docs/data_providers.md "Rate limits"):
// stub HTTP only, no network. Two forked processes share the spacing; a 429 in one process blocks every caller;
// Retry-After (seconds and HTTP date) and a body's "try again in N" are read; the SIP gather's Finviz exports wait
// out a block and are sent again (no failed export); a wait past a job's deadline answers "rate limited" at once;
// every live fetcher in cpp/src goes through the gate; every Finviz request goes to the Elite host.
#include <fcntl.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <map>
#include <regex>
#include <set>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "rate_limit.h"
#include "sip_gather.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::data;
namespace fs = std::filesystem;

namespace {
const std::string REPO = OSA_BUILD_REPO;

// a fake clock: sleep moves it; every sleep is kept
struct FakeTime {
  double t = 1796742601.0;   // 2026-12-08 10:10:01 ET
  std::vector<double> slept;
  HostLimiter::Clock clock() {
    return [this] { return t; };
  }
  HostLimiter::Sleep sleep() {
    return [this](double s) {
      slept.push_back(s);
      t += s;
    };
  }
  double total() const {
    double s = 0;
    for(double x : slept) s += x;
    return s;
  }
};

// stub HTTP: answers from a function; every request kept with the fake time it was sent at
struct Stub : news::Fetcher {
  std::function<news::Response(const news::Request &, int n)> answer;
  FakeTime *time = nullptr;
  std::vector<std::pair<std::string, double>> sent;
  news::Response get(const news::Request &r) override {
    sent.push_back({r.url, time ? time->t : 0});
    return answer(r, static_cast<int>(sent.size()));
  }
};

RateLimits limits(double interval, int base = 60, int cap = 900, int retries = 0, int max_wait = 900) {
  RateLimits l;
  HostLimit h;
  h.name = "finviz";
  h.min_interval_sec = interval;
  h.backoff_base_sec = base;
  h.backoff_cap_sec = cap;
  h.retries_after_block = retries;
  h.max_wait_sec = max_wait;
  l.hosts["finviz"] = h;
  return l;
}
news::Request req(const std::string &url = "https://elite.finviz.com/news_export.ashx") {   // public-endpoint: Finviz (test, never fetched)
  news::Request r;
  r.source = "finviz";
  r.label = "finviz_news";
  r.url = url;
  return r;
}
std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}
}  // namespace

TEST(repo_limits_load_and_bad_files_are_refused) {
  RateLimits l;
  std::vector<std::string> errs;
  CHECK(load_rate_limits_file(REPO + "/etc/rate_limits.json", l, errs));
  CHECK(errs.empty());
  const HostLimit *fv = l.find("finviz");
  CHECK(fv != nullptr);
  if(fv) {
    CHECK(std::fabs(fv->min_interval_sec - 2.0) < 1e-9);   // the old OSA: rate_per_min 30 / finviz_sleep 2 s
    CHECK_EQ(fv->backoff_base_sec, 60);
    CHECK_EQ(fv->retries_after_block, 3);
  }
  const HostLimit *fh = l.find(std::string("finn") + "hub");
  CHECK(fh != nullptr);
  if(fh) CHECK(std::fabs(fh->min_interval_sec - 1.2) < 1e-9);   // the old OSA: rate_per_min 50
  auto refused = [](const J &j) {
    RateLimits x;
    std::vector<std::string> e;
    return !parse_rate_limits(j, x, e) && !e.empty();
  };
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", {{"finviz", {{"min_interval_sec", 2}, {"rate_per_min", 30}}}}}}));
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", {{"finviz", {{"spacing", 2}}}}}}));
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", {{"elite.finviz.com", {{"rate_per_min", 30}}}}}}));   // a host
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", {{"finviz", {{"backoff_base_sec", 600}, {"backoff_cap_sec", 60}}}}}}));
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", {{"finviz", {{"retries_after_block", 99}}}}}}));
  CHECK(refused(J{{"schema", "rate_limits/2"}, {"providers", J::object()}}));
  CHECK(refused(J{{"schema", "rate_limits/1"}, {"providers", J::object()}, {"api_key", "x"}}));
}

TEST(host_names_map_to_one_provider) {
  CHECK_EQ(url_host("https://elite.finviz.com/export?v=111"), std::string("elite.finviz.com"));   // public-endpoint: Finviz (test, never fetched)
  CHECK_EQ(url_host("https://Elite.Finviz.com:443/x"), std::string("elite.finviz.com"));   // public-endpoint: Finviz (test, never fetched)
  CHECK_EQ(domain_label("elite.finviz.com"), std::string("finviz"));
  CHECK_EQ(domain_label("finviz.com"), std::string("finviz"));
  CHECK_EQ(domain_label(std::string("finn") + "hub.io"), std::string("finn") + "hub");
  CHECK_EQ(domain_label("localhost"), std::string(""));
}

TEST(retry_after_and_body_blocks_are_parsed) {
  double now = 1796742601.0;
  CHECK_EQ(parse_retry_after("30", now), 30);
  CHECK_EQ(parse_retry_after(" 120 \r", now), 120);
  CHECK_EQ(parse_retry_after("", now), -1);
  CHECK_EQ(parse_retry_after("soon", now), -1);
  // an HTTP date 90 s after now
  time_t t = static_cast<time_t>(now) + 90;
  char b[64];
  struct tm g;
  gmtime_r(&t, &g);
  strftime(b, sizeof b, "%a, %d %b %Y %H:%M:%S GMT", &g);
  CHECK_EQ(parse_retry_after(b, now), 90);
  t = static_cast<time_t>(now) - 90;   // already past: no wait
  gmtime_r(&t, &g);
  strftime(b, sizeof b, "%a, %d %b %Y %H:%M:%S GMT", &g);
  CHECK_EQ(parse_retry_after(b, now), 0);
  CHECK_EQ(parse_body_block("Too many requests: blocked 60 s"), 60);
  CHECK_EQ(parse_body_block("<html>Rate limit exceeded. Please try again in 2 minutes.</html>"), 120);
  CHECK_EQ(parse_body_block("Retry after 45 seconds"), 45);
  CHECK_EQ(parse_body_block("<html>Too Many Requests</html>"), -1);
}

// Two processes on the real clock and sleep. The intervals are measured on the grant times the limiter itself
// decided (the clock it read under the shared lock when it gave the slot: the last clock reading before acquire
// returns), not on a clock read after acquire returned: under load (~16) a process can be descheduled between the
// grant and its own clock read, which shrank the wall-clock gap to a few ms and failed the takeover's ctest.
// What it proves is unchanged: across both processes, every slot is at least one spacing after the one before.
TEST(two_processes_share_the_spacing) {
  std::string dir = osa_test::scratch("rate_spacing");
  std::string log = dir + "/times.txt";
  const double gap = 0.3;
  const int per_child = 3;
  std::vector<pid_t> kids;
  for(int k = 0; k < 2; k++) {
    pid_t pid = ::fork();
    if(pid == 0) {
      double last = 0;   // the clock's last reading: after a granted acquire, the grant time
      auto clock = [&last]() {
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        return last = ts.tv_sec + ts.tv_nsec / 1e9;
      };
      HostLimiter L(dir, limits(gap).hosts["finviz"], clock);   // the real clock (read through the probe) and sleep
      int fd = ::open(log.c_str(), O_CREAT | O_APPEND | O_WRONLY, 0644);
      for(int i = 0; i < per_child; i++) {
        std::string why;
        if(!L.acquire(0, why)) ::_exit(3);
        double granted = last;
        struct timespec ts;
        clock_gettime(CLOCK_REALTIME, &ts);
        double after = ts.tv_sec + ts.tv_nsec / 1e9;
        char b[96];
        int n = std::snprintf(b, sizeof b, "%d %.6f %.6f\n", k, granted, after);
        if(::write(fd, b, static_cast<size_t>(n)) != n) ::_exit(4);
      }
      ::close(fd);
      ::_exit(0);
    }
    kids.push_back(pid);
  }
  for(pid_t p : kids) {
    int st = 0;
    ::waitpid(p, &st, 0);
    CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0);
  }
  std::vector<double> times;
  std::set<int> who;
  std::istringstream in(slurp(log));
  int k;
  double t, after;
  while(in >> k >> t >> after) {
    times.push_back(t);
    who.insert(k);
    CHECK(after >= t);   // the grant is a real clock reading, taken before acquire returned
  }
  CHECK_EQ(times.size(), static_cast<size_t>(2 * per_child));
  CHECK_EQ(who.size(), static_cast<size_t>(2));
  std::sort(times.begin(), times.end());
  // the state file keeps next_at as a JSON double: the 1 ms slack is for its round trip only, not for timing
  for(size_t i = 1; i < times.size(); i++) {
    if(times[i] - times[i - 1] < gap - 0.001) std::cout << "  slot " << i << " only " << times[i] - times[i - 1] << " s after the one before\n";
    CHECK(times[i] - times[i - 1] >= gap - 0.001);   // over both processes
  }
  CHECK(times.back() - times.front() >= gap * (times.size() - 1) - 0.005);
  fs::remove_all(dir);
}

TEST(a_429_in_one_process_blocks_every_caller) {
  std::string dir = osa_test::scratch("rate_block");
  FakeTime T;
  double t0 = T.t;
  pid_t pid = ::fork();
  if(pid == 0) {   // the other job: its request answers 429 with Retry-After 45 s; no retry
    FakeTime C;
    C.t = t0;
    Stub s;
    s.time = &C;
    s.answer = [](const news::Request &, int) {
      news::Response r{429, "Too Many Requests", ""};
      r.retry_after = "45";
      return r;
    };
    RateGate g(s, limits(2.0, 60, 900, 0), dir, 0, C.clock(), C.sleep());
    news::Response r = g.get(req());
    ::_exit(r.status == 429 && r.rate_limited && g.blocks() == 1 && s.sent.size() == 1 ? 0 : 5);
  }
  int st = 0;
  ::waitpid(pid, &st, 0);
  CHECK(WIFEXITED(st) && WEXITSTATUS(st) == 0);
  HostLimiter probe(dir, limits(2.0).hosts["finviz"], T.clock(), T.sleep());
  LimiterState s = probe.state();
  CHECK(std::fabs(s.blocked_until - (t0 + 45)) < 1e-6);
  CHECK_EQ(s.strikes, 1);
  CHECK_EQ(s.last_http, 429);
  // this process: a different endpoint of the same provider waits out the block, nothing is sent during it
  Stub mine;
  mine.time = &T;
  mine.answer = [](const news::Request &, int) { return news::Response{200, "Ticker,Price\n", ""}; };
  RateGate g(mine, limits(2.0), dir, 0, T.clock(), T.sleep());
  news::Response r = g.get(req("https://elite.finviz.com/export"));   // public-endpoint: Finviz (test, never fetched)
  CHECK_EQ(r.status, 200);
  CHECK_EQ(mine.sent.size(), static_cast<size_t>(1));
  CHECK(mine.sent[0].second >= t0 + 45 - 1e-6);
  CHECK(std::fabs(T.total() - 45) < 1e-6);
  CHECK_EQ(probe.state().strikes, 0);   // an answer clears the 429 count
  // a host with no entry passes untouched (no wait, no state file)
  Stub other;
  other.answer = [](const news::Request &, int) { return news::Response{200, "{}", ""}; };
  RateGate g2(other, limits(2.0), dir, 0, T.clock(), T.sleep());
  size_t before = T.slept.size();
  CHECK_EQ(g2.get(req("https://example.org/x")).status, 200);   // public-endpoint: none (an example.org test URL, never fetched)
  CHECK_EQ(T.slept.size(), before);
  CHECK(!fs::exists(dir + "/example.json"));
  fs::remove_all(dir);
}

TEST(no_retry_after_means_exponential_backoff) {
  std::string dir = osa_test::scratch("rate_backoff");
  FakeTime T;
  HostLimiter L(dir, limits(2.0, 60, 150).hosts["finviz"], T.clock(), T.sleep());
  double t0 = T.t;
  CHECK(std::fabs(L.record(429) - (t0 + 60)) < 1e-6);
  CHECK(std::fabs(L.record(429) - (t0 + 120)) < 1e-6);
  CHECK(std::fabs(L.record(429) - (t0 + 150)) < 1e-6);   // capped
  CHECK_EQ(L.state().strikes, 3);
  // the body's own block length is used when there is no Retry-After
  std::string dir2 = osa_test::scratch("rate_backoff_body");
  FakeTime U;
  Stub s;
  s.time = &U;
  s.answer = [](const news::Request &, int n) {
    return n == 1 ? news::Response{429, "Too many requests, try again in 30 seconds", ""} : news::Response{200, "ok", ""};
  };
  RateGate g(s, limits(2.0, 60, 900, 1), dir2, 0, U.clock(), U.sleep());
  double u0 = U.t;
  news::Response r = g.get(req());
  CHECK_EQ(r.status, 200);
  CHECK_EQ(s.sent.size(), static_cast<size_t>(2));
  CHECK(std::fabs(s.sent[1].second - (u0 + 30)) < 1e-6);   // sent again right at the block's end, not before
  fs::remove_all(dir);
  fs::remove_all(dir2);
}

TEST(sip_gather_exports_wait_out_a_block_and_succeed) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(a_wait_past_the_deadline_answers_rate_limited) {
  std::string dir = osa_test::scratch("rate_deadline");
  FakeTime T;
  HostLimiter L(dir, limits(2.0).hosts["finviz"], T.clock(), T.sleep());
  L.record(429, 300);   // another job's 429: blocked 5 minutes
  Stub s;
  s.time = &T;
  s.answer = [](const news::Request &, int) { return news::Response{200, "Ticker,Price\nAAA,1\n", ""}; };
  std::vector<std::string> notes;
  RateGate g(s, limits(2.0), dir, T.t + 120, T.clock(), T.sleep(), [&](const std::string &m) { notes.push_back(m); });
  news::Response r = g.get(req("https://elite.finviz.com/export"));   // public-endpoint: Finviz (test, never fetched)
  CHECK(r.rate_limited);
  CHECK_EQ(r.status, 0);
  CHECK(r.error.rfind("rate limited: finviz blocked until ", 0) == 0);
  CHECK(r.error.find("deadline") != std::string::npos);
  CHECK(s.sent.empty());     // nothing sent
  CHECK(T.slept.empty());    // and no wait started
  CHECK_EQ(g.limited(), 1);
  CHECK_EQ(notes.size(), static_cast<size_t>(1));
  // the SIP gather says so: the screens chain's error names the rate limit, not a bare failure
  market::gather::ExportTally tally;
  market::screens::Exporter ex = market::gather::finviz_exporter(g, tally);
  market::screens::RawTable t;
  std::string why;
  CHECK(!ex("overview", "NASDAQ", "exch_nasd", "", t, why));
  CHECK(why.rfind("rate limited: ", 0) == 0);
  market::gather::Screens sc;
  sc.failed = 4;
  sc.asked = 10;
  std::string e = market::gather::exports_error(sc, tally);
  CHECK(e.rfind("4 of 10 exports failed (1 rate limited: rate limited: finviz blocked until ", 0) == 0);
  // max_wait_sec bounds a wait when there is no deadline
  RateGate g2(s, limits(2.0, 60, 900, 0, 60), dir, 0, T.clock(), T.sleep());
  news::Response r2 = g2.get(req());
  CHECK(r2.rate_limited);
  CHECK(r2.error.find("max_wait_sec") != std::string::npos);
  CHECK(s.sent.empty());
  // a 429 whose block ends past the deadline: the 429 is returned at once, marked rate limited, no retry
  std::string dir2 = osa_test::scratch("rate_deadline2");
  FakeTime U;
  Stub s2;
  s2.time = &U;
  s2.answer = [](const news::Request &, int) {
    news::Response x{429, "", ""};
    x.retry_after = "600";
    return x;
  };
  RateGate g3(s2, limits(2.0, 60, 900, 3), dir2, U.t + 120, U.clock(), U.sleep());
  news::Response r3 = g3.get(req());
  CHECK_EQ(r3.status, 429);
  CHECK(r3.rate_limited);
  CHECK_EQ(s2.sent.size(), static_cast<size_t>(1));
  CHECK(U.slept.empty());
  fs::remove_all(dir);
  fs::remove_all(dir2);
}

TEST(the_job_deadline_comes_from_the_scheduler) {
  ::setenv("OSA_JOB_DEADLINE", "1796743201", 1);
  CHECK(std::fabs(job_deadline(15) - 1796743186.0) < 1e-6);
  ::setenv("OSA_JOB_DEADLINE", "junk", 1);
  CHECK_EQ(job_deadline(15), 0.0);
  ::unsetenv("OSA_JOB_DEADLINE");
  CHECK_EQ(job_deadline(15), 0.0);
}

// Owner rule: Finviz Elite. Every Finviz request osa_prod builds goes to the Elite host with the Elite token (no free
// finviz.com path, so there is no fallback to count).
TEST(every_finviz_request_is_elite) {
  namespace src = market::sources;
  std::vector<news::Request> rs = {src::export_request(111, "exch_nasd", "", ""), src::table_request(111, "", "", ""), src::info_table_request(),
                                   src::profile_request(), src::ticker_export_request("AAPL")};
  auto news_src = news::make_source("finviz");
  CHECK(news_src != nullptr);
  if(news_src)
    for(auto &r : news_src->requests({"AAPL", "MSFT"}, 1796742601 - 3600, 1796742601)) rs.push_back(r);
  CHECK(rs.size() >= 6);
  for(auto &r : rs) {
    CHECK_EQ(url_host(r.url), std::string("elite.finviz.com"));
    bool token = false;
    for(auto &p : r.params)
      if(p.first == "auth" && p.second.rfind("{key:", 0) == 0) token = true;   // the Elite token from the key store
    CHECK(token);
  }
  // and no file under cpp/src names a Finviz host that is not Elite
  std::regex free_host(R"((^|[^a-z.])(www\.)?finviz\.com)");
  for(auto &e : fs::recursive_directory_iterator(REPO + "/osa_prod/cpp/src")) {
    if(!e.is_regular_file()) continue;
    std::string t = slurp(e.path().string());
    if(std::regex_search(t, free_host)) {
      std::cout << "non-Elite Finviz host in " << e.path() << "\n";
      CHECK(false);
    }
  }
}

// Feed test 12/15: the news chain's Finviz poll sent its 40 requests (400 symbols, batches of 10) back to back each
// minute and got a 429 on 83 of 85 polls; the old OSA paces the same poll over 80 s with no error. Through the repo's
// limits (etc/rate_limits.json finviz: 30 a minute) the burst is spaced 2 s, the first request at once.
TEST(a_burst_of_40_finviz_news_requests_is_spaced) {
  RateLimits l;
  std::vector<std::string> errs;
  CHECK(load_rate_limits_file(REPO + "/etc/rate_limits.json", l, errs));
  std::string dir = osa_test::scratch("rate_burst");
  FakeTime T;
  Stub s;
  s.time = &T;
  s.answer = [](const news::Request &, int) { return news::Response{200, "Title,Source,Date,Url,Category,Ticker\n", ""}; };
  RateGate g(s, l, dir, 0, T.clock(), T.sleep());
  auto src = news::make_source("finviz");
  CHECK(src != nullptr);
  if(!src) return;
  std::vector<std::string> syms;
  for(int i = 0; i < 400; i++) syms.push_back("S" + std::to_string(1000 + i));
  std::vector<news::Request> rs = src->requests(syms, T.t - 3600, T.t);
  CHECK_EQ(rs.size(), static_cast<size_t>(40));
  double t0 = T.t;
  for(auto &r : rs) g.get(r);   // one poll: every request asked at once, as the news chain does
  CHECK_EQ(s.sent.size(), rs.size());
  CHECK(s.sent.front().second == t0);   // the first at once
  for(size_t i = 1; i < s.sent.size(); i++) CHECK(s.sent[i].second - s.sent[i - 1].second >= 2.0 - 1e-6);
  CHECK(s.sent.back().second - s.sent.front().second >= 78.0 - 1e-6);   // 39 gaps of 2 s, as the old OSA's 80 s poll
  fs::remove_all(dir);
}

// etc/sip_gather.json keeps the old OSA's finviz_sleep / finviz_retries / finviz_retry_wait (the run's settings record,
// meta.json "settings"); the 2 s spacing and the 429 retries are the rate gate's (etc/rate_limits.json finviz), and
// the export retries of a non-429 failure read finviz_retries / finviz_retry_wait (sip_gather.h ExportRetry). The
// two files must say the same.
TEST(sip_gather_finviz_keys_match_the_gate) {
  RateLimits l;
  std::vector<std::string> errs;
  CHECK(load_rate_limits_file(REPO + "/etc/rate_limits.json", l, errs));
  const HostLimit *fv = l.find("finviz");
  J sg;
  CHECK(read_json(REPO + "/etc/sip_gather.json", sg));
  CHECK(fv != nullptr);
  if(!fv) return;
  CHECK(std::fabs(sg.value("finviz_sleep", -1.0) - fv->min_interval_sec) < 1e-9);
  CHECK_EQ(sg.value("finviz_retries", -1), fv->retries_after_block);
  CHECK(std::fabs(sg.value("finviz_retry_wait", -1.0) - fv->backoff_base_sec) < 1e-9);
}

// Every live fetcher (CurlFetcher) in cpp/src is wrapped in the rate gate: a new caller cannot skip it
TEST(every_live_fetcher_goes_through_the_gate) {
  std::regex made(R"(CurlFetcher\s*(curl|f|>)|make_unique<[a-z0-9:]*CurlFetcher>)");
  int files = 0;
  for(auto &e : fs::recursive_directory_iterator(REPO + "/osa_prod/cpp/src")) {
    if(!e.is_regular_file()) continue;
    std::string name = e.path().filename().string();
    if(name.rfind("news_fetch_live", 0) == 0 || name.rfind("rate_limit", 0) == 0) continue;
    std::string t = slurp(e.path().string());
    if(!std::regex_search(t, made)) continue;
    files++;
    if(t.find("live_rate_gate(") == std::string::npos) {
      std::cout << "a CurlFetcher with no rate gate in " << e.path() << "\n";
      CHECK(false);
    }
  }
  CHECK(files >= 6);   // market, sip gather, news poll, backcheck, calendar, lists
}

TEST_MAIN()
