// SPDX-License-Identifier: GPL-3.0-or-later
// The live news stream (A484, news_stream.h): the WebSocket frames, the login, the stories in the store, the reconnect
// and its waits, and when the news chain rests on the stream. Nothing connects: the connections are scripted.
#include <chrono>
#include <cstdlib>
#include <deque>
#include <filesystem>
#include <stdexcept>
#include <thread>

#include "calendar.h"
#include "json_io.h"
#include "news_contract.h"
#include "news_service.h"
#include "news_stream.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static Ts fri(int hh, int mm) { return cal::from_et(cal::Date{2026, 12, 11}, hh * 60 + mm); }
static std::string root(const std::string &name) {
  std::string prod_root = osa_test::scratch("stream_" + name);
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "osa"}}.dump() + "\n");
  return prod_root;
}
static std::string story(int id, const std::string &title, const std::string &sym = "ABCD") {
  return "[{\"T\":\"n\",\"id\":" + std::to_string(id) + ",\"headline\":\"" + title + "\",\"created_at\":\"2026-12-11T15:00:00Z\",\"symbols\":[\"" + sym +
         "\"],\"url\":\"https://news.example.invalid/" + std::to_string(id) + "\",\"summary\":\"\",\"source\":\"benzinga\"}]";
}

// one scripted world: each connection plays its steps; the clock moves with every read and wait
struct World {
  using Step = std::string;   // a message; "quiet", "pong"; "drop:<why>"
  Ts now = fri(10, 0);
  std::deque<std::vector<Step>> sessions;
  std::vector<std::string> sent;
  std::vector<int> waits;
  std::vector<std::string> logs;
  int logins = 0, pings = 0, stored = 0;
  bool done = false;

  struct Conn : WsConn {
    World &w;
    std::vector<Step> steps;
    size_t i = 0;
    Conn(World &world, std::vector<Step> s) : w(world), steps(std::move(s)) {}
    void send_text(const std::string &t) override { w.sent.push_back(t); }
    void ping() override { w.pings++; }
    Got recv(double sec, std::string &text) override {
      text.clear();
      if(i >= steps.size()) {
        w.done = true;
        return Got::Quiet;
      }
      Step s = steps[i++];
      if(s == "quiet" || s == "pong") {
        w.now += static_cast<Ts>(sec);
        return s == "pong" ? Got::Alive : Got::Quiet;
      }
      if(s.rfind("drop:", 0) == 0) throw std::runtime_error(s.substr(5));
      w.now += 1;
      text = s;
      return Got::Text;
    }
  };
  StreamHooks hooks() {
    StreamHooks h;
    h.connect = [this](const std::string &) -> std::unique_ptr<WsConn> {
      if(sessions.empty()) {
        done = true;
        throw std::runtime_error("no more sessions");
      }
      auto s = sessions.front();
      sessions.pop_front();
      if(!s.empty() && s[0] == "refuse") throw std::runtime_error("no connection: SECRETVALUE");
      return std::make_unique<Conn>(*this, s);
    };
    h.login = [this] {
      logins++;
      return StreamLogin{"KEYID", "SECRETVALUE", ""};
    };
    h.clock = [this] { return now; };
    h.wait = [this](int n) {
      now += n;
      waits.push_back(n);
    };
    h.stop = [this] { return done; };
    h.stored = [this](const std::vector<Item> &items) { stored += static_cast<int>(items.size()); };
    h.log = [this](const std::string &t) { logs.push_back(t); };
    return h;
  }
  int waited() const {
    int t = 0;
    for(int n : waits) t += n;
    return t;
  }
};
static const std::vector<std::string> kLogin = {"[{\"T\":\"success\",\"msg\":\"connected\"}]", "[{\"T\":\"success\",\"msg\":\"authenticated\"}]",
                                                "[{\"T\":\"subscription\",\"news\":[\"*\"]}]"};
static std::vector<std::string> session(std::vector<std::string> more) {
  std::vector<std::string> s = kLogin;
  s.insert(s.end(), more.begin(), more.end());
  return s;
}
static J status(const std::string &prod_root) {
  J j;
  read_json(stream_status_path(prod_root), j);
  return j;
}

TEST(a484_frames_are_read_whole_split_and_in_parts) {
  const unsigned char mask[4] = {1, 2, 3, 4};
  std::string text;
  for(size_t n : {size_t(5), size_t(300), size_t(70000)}) {   // the three length forms
    std::string payload(n, 'x'), f = WsFrames::frame(0x1, payload, mask);
    WsFrames w;
    w.feed(f.data(), f.size() - 1);
    CHECK(w.next(text) == WsFrames::Kind::More);
    w.feed(f.data() + f.size() - 1, 1);
    CHECK(w.next(text) == WsFrames::Kind::Text);
    CHECK(text == payload);
  }
  // a message in two parts with a ping between them, unmasked as a server sends
  WsFrames w;
  std::string b = std::string("\x01\x03" "abc", 5) + std::string("\x89\x01p", 3) + std::string("\x80\x02" "de", 4) + std::string("\x88\x05\x03\xE8" "bye", 7);
  w.feed(b.data(), b.size());
  CHECK(w.next(text) == WsFrames::Kind::Ping);
  CHECK_EQ(text, std::string("p"));
  CHECK(w.next(text) == WsFrames::Kind::Text);
  CHECK_EQ(text, std::string("abcde"));
  CHECK(w.next(text) == WsFrames::Kind::Close);
  CHECK_EQ(text, std::string("1000 bye"));
  // a length over the limit is refused, not waited for
  WsFrames big;
  std::string h("\x81\x7F\x7F\xFF\xFF\xFF\xFF\xFF\xFF\xFF", 10);
  big.feed(h.data(), h.size());
  bool threw = false;
  try {
    big.next(text);
  } catch(const std::runtime_error &) {
    threw = true;
  }
  CHECK(threw);
}

TEST(a484_a_story_is_stored_at_once_and_a_polled_copy_is_the_same_item) {
  std::string prod_root = root("store");
  Store store(prod_root, 3650);
  World w;
  w.sessions = {session({story(1, "ABCD wins a large order"), "not json", story(1, "ABCD wins a large order"), "quiet"})};
  run_stream(prod_root, store, w.hooks());
  CHECK_EQ(store.day_items("2026-12-11").size(), size_t(1));
  CHECK_EQ(w.stored, 1);
  CHECK_EQ(w.sent.size(), size_t(2));
  CHECK(w.sent[0].find("\"auth\"") != std::string::npos);
  CHECK(w.sent[1].find("\"*\"") != std::string::npos);
  // the poll's copy of the story: the same article id, a corrected headline
  auto src = make_source("alpaca");
  Request req;
  req.symbols = {"ABCD"};
  std::string s = story(1, "ABCD wins a very large order");
  ParseResult p = src->parse(req, "{\"news\":" + s + "}", w.now);
  CHECK_EQ(p.items.size(), size_t(1));
  AddStats a = store.add(p.items, w.now);
  CHECK_EQ(a.new_items, 0);
  CHECK(status(prod_root)["connected"] == false);   // a clean end says so at once
  CHECK_EQ(status(prod_root)["new_today"].get<int>(), 1);
}

TEST(a484_a_drop_waits_longer_each_time_and_a_good_run_starts_over) {
  std::string prod_root = root("drop");
  Store store(prod_root, 3650);
  World w;
  std::vector<std::string> up = kLogin;
  for(int i = 0; i < 20; i++) up.push_back("pong");   // 100 s up
  up.push_back("drop:connection closed");
  w.sessions = {{"refuse"}, {"refuse"}, {"refuse"}, up, {"refuse"}};
  run_stream(prod_root, store, w.hooks());
  // 5 + 10 + 20, then up 100 s, so 5 again, then 10 before the script ends
  CHECK_EQ(w.waited(), 5 + 10 + 20 + 5 + 10);
  CHECK_EQ(w.logins, 1);
  CHECK(w.pings >= 3);
  for(const auto &l : w.logs) CHECK(l.find("SECRETVALUE") == std::string::npos);
  CHECK(status(prod_root).dump().find("SECRETVALUE") == std::string::npos);
}

TEST(a484_a_silent_connection_is_dropped) {
  std::string prod_root = root("silent");
  Store store(prod_root, 3650);
  World w;
  w.sessions = {session(std::vector<std::string>(40, "quiet"))};
  run_stream(prod_root, store, w.hooks());
  bool said = false;
  for(const auto &l : w.logs) said = said || l.find("no sign of life") != std::string::npos;
  CHECK(said);
}

TEST(a484_a_refused_key_rests_half_an_hour_and_is_read_again) {
  std::string prod_root = root("auth");
  Store store(prod_root, 3650);
  World w;
  w.sessions = {{kLogin[0], "[{\"T\":\"error\",\"code\":402,\"msg\":\"auth failed\"}]"}, session({"quiet"})};
  run_stream(prod_root, store, w.hooks());
  CHECK_EQ(w.waited(), 1800);
  CHECK_EQ(w.logins, 2);
  std::string alerts;
  CHECK(read_text(prod_root + "/var/alerts.jsonl", alerts));
  CHECK(alerts.find("news_stream_down") != std::string::npos);
}

TEST(a484_stories_wait_while_the_store_cannot_be_written) {
  std::string prod_root = root("full");
  atomic_write(prod_root + "/news/items", "a file where the folder should be\n");
  Store store(prod_root, 3650);
  World w;
  auto h = w.hooks();
  int reads = 0;
  bool covered_while_broken = false;
  h.clock = [&] {
    if(++reads == 40) {   // later the disk is well again
      covered_while_broken = status(prod_root).value("good_since", Ts(0)) != 0 && status(prod_root).value("waiting", 0) > 0;
      fs::remove(prod_root + "/news/items");
    }
    return w.now;
  };
  std::vector<std::string> steps = {story(1, "ABCD wins a large order")};
  for(int i = 0; i < 40; i++) steps.push_back("pong");
  w.sessions = {session(steps)};
  run_stream(prod_root, store, h);
  CHECK(!covered_while_broken);
  CHECK_EQ(store.day_items("2026-12-11").size(), size_t(1));
  CHECK_EQ(status(prod_root)["waiting"].get<int>(), 0);
}

TEST(a484_the_real_connection_against_a_local_server) {
  std::string prod_root = root("tls"), cert = prod_root + "/c.pem", key = prod_root + "/k.pem", port_file = prod_root + "/port", port;
  std::string quiet = " >/dev/null 2>&1";
  CHECK_EQ(std::system(("openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2 -subj /CN=localhost "
                        "-addext subjectAltName=DNS:localhost -keyout " + key + " -out " + cert + quiet).c_str()), 0);
  auto serve = [&] {
    fs::remove(port_file);
    port.clear();
    CHECK_EQ(std::system(("python3 " + std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/ws_test_server.py " + cert + " " + key + " " + port_file + quiet + " &").c_str()), 0);
    for(int i = 0; i < 300 && !read_text(port_file, port); i++) std::this_thread::sleep_for(std::chrono::milliseconds(100));
    CHECK(!port.empty());
  };
  Store store(prod_root, 3650);
  World w;
  auto h = w.hooks();
  bool trust = false;
  h.connect = [&](const std::string &) { return curl_ws_connect("wss://localhost:" + port + "/v1/news", 15, trust ? cert : ""); };
  h.wait = [&](int) { w.done = true; };
  h.log = [&](const std::string &t) { w.logs.push_back(t); };
  serve();
  run_stream(prod_root, store, h);   // a certificate the system does not trust: no login is sent
  CHECK(!w.logs.empty() && w.logs[0].rfind("not connected: no connection", 0) == 0);
  w.done = false;
  w.logs.clear();
  trust = true;
  serve();
  run_stream(prod_root, store, h);
  CHECK_EQ(w.logs.size(), size_t(2));
  CHECK(w.logs.size() == 2 && w.logs[1].find("closed by the server (1001 going away)") != std::string::npos);
  CHECK_EQ(store.day_items("2026-12-11").size(), size_t(1));
}

static void write_stream(const std::string &prod_root, bool connected, Ts updated, Ts good, Ts last) {
  atomic_write(stream_status_path(prod_root), J{{"connected", connected}, {"updated", updated}, {"good_since", good}, {"last_message", last},
                                         {"last_item_at", last}}.dump() + "\n");
}

TEST(a484_the_stream_covers_the_news_only_when_it_is_whole) {
  std::string prod_root = root("covers");
  Ts now = fri(10, 0);
  CHECK(!stream_covers(prod_root, now));
  write_stream(prod_root, true, now, now - 600, now - 60);
  CHECK(stream_covers(prod_root, now));
  write_stream(prod_root, false, now, now - 600, now - 60);
  CHECK(!stream_covers(prod_root, now));
  write_stream(prod_root, true, now - 90, now - 600, now - 60);   // the process hangs
  CHECK(!stream_covers(prod_root, now));
  write_stream(prod_root, true, now, now - 100, now - 60);        // just connected: the polls read the gap
  CHECK(!stream_covers(prod_root, now));
  write_stream(prod_root, true, now, now - 7200, now - 3000);     // no message for 50 minutes in the session
  CHECK(!stream_covers(prod_root, now));
  Ts night = fri(22, 0);
  write_stream(prod_root, true, night, night - 7200, night - 3000);   // quiet at night is normal
  CHECK(stream_covers(prod_root, night));
}

struct Counting : Fetcher {
  std::map<std::string, int> asked;
  Response get(const Request &r) override {
    asked[r.source]++;
    if(r.source == "alpaca") return Response{200, "{\"news\": []}", ""};
    return Response{0, "", "not in this test"};
  }
};

TEST(a484_the_chain_rests_on_the_stream_and_asks_again_when_it_is_down) {
  std::string prod_root = root("chain");
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  Store store(prod_root, 3650);
  data::ProviderChain ch(pc.services["news"], prod_root);
  Counting f;
  Ts now = fri(10, 0);
  write_stream(prod_root, true, now, now - 600, now - 60);
  ChainPoll r = poll_chain(ch, f, store, prod_root, {"ABCD"}, now);
  CHECK_EQ(f.asked["alpaca"], 0);
  CHECK(f.asked["benzinga"] > 0);
  CHECK(r.cycle.ok);
  SourceStatus st = load_status(prod_root, "alpaca");
  CHECK_EQ(st.last_success, now);
  CHECK_EQ(st.last_new_at, now - 60);
  write_stream(prod_root, false, now + 60, 0, now);
  poll_chain(ch, f, store, prod_root, {"ABCD"}, now + 60);
  CHECK_EQ(f.asked["alpaca"], 1);
}

TEST(a484_the_stream_ships_disabled) {
  std::string jobs = std::string(OSA_BUILD_REPO) + "/etc/jobs.json";
  CHECK(!job_enabled(jobs, "news_stream"));
  J j;
  CHECK(read_json(jobs, j));
  bool there = false;
  for(const auto &job : j["jobs"])
    if(job.value("name", "") == "news_stream") there = job.value("kind", "") == "service" && job.value("heartbeat_file", "") == "news/stream/status.json";
  CHECK(there);
  CHECK(std::string(alpaca_stream_url()).rfind("wss://", 0) == 0);
}

TEST_MAIN()
