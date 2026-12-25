// SPDX-License-Identifier: GPL-3.0-or-later
// news_stream.h: the live news stream (A484; the old OSA news_stream.cpp): one WebSocket that sends every story seconds
// after it is published, instead of a request a minute for the watched symbols only. The job news_stream keeps it
// running (`osa_services news stream --live`); it ships disabled.
//
// The items go into the same store as the polls', under the same source name and article ids, so a story that
// comes both ways is one item. While the stream covers everything (stream_covers) the news chain does not ask that
// source; the moment it does not, the chain asks again as before: the polls are the fallback, and they read the
// stories of the gap. $OSA_PROD_DATA/news/stream/status.json tells which (written every 15 s; the job's heartbeat).
//
// One thread, no locks: run_stream connects, logs in, subscribes to every story, reads, pings, and connects again
// after a drop with a doubling wait. The connection, the clock and the wait are parameters (tests replay frames).
#ifndef OSA_NEWS_STREAM_H
#define OSA_NEWS_STREAM_H

#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "news_source.h"
#include "news_store.h"

namespace osa::news {

// the bytes of a WebSocket (RFC 6455): frames in and out, over any byte stream
class WsFrames {
public:
  enum class Kind { More, Text, Ping, Pong, Close };   // More: no whole message in the buffer yet
  void feed(const char *p, size_t n) { buf_.append(p, n); }
  // the next message; text: its payload (a close: "code reason"). Throws std::runtime_error on a broken frame
  Kind next(std::string &text);
  static std::string frame(int opcode, const std::string &payload, const unsigned char mask[4]);
  static constexpr size_t kMaxMessage = 16u << 20;

private:
  std::string buf_, message_;
  bool in_message_ = false;
};

class WsConn {
public:
  enum class Got { Text, Quiet, Alive };   // Quiet: nothing in the time given; Alive: a ping or a pong
  virtual ~WsConn() = default;
  virtual void send_text(const std::string &text) = 0;
  virtual void ping() = 0;
  virtual Got recv(double timeout_sec, std::string &text) = 0;   // throws std::runtime_error when the connection ends
};
using WsConnect = std::function<std::unique_ptr<WsConn>(const std::string &url)>;   // throws when it cannot
// the real one: TLS by libcurl with the certificate checked, wss only, no proxy. ca_file: the authority to trust instead of the system's
// (the test's own local server; the program never sets it)
std::unique_ptr<WsConn> curl_ws_connect(const std::string &url, double timeout_sec = 15, const std::string &ca_file = "");

// sources/alpaca_stream.cpp
const char *alpaca_stream_url();
std::vector<Item> parse_alpaca_stream(const OJ &messages, Ts now);

struct StreamSettings {
  double recv_sec = 5;
  int ping_sec = 30;
  int silent_sec = 95;          // nothing at all, not even a pong: the connection is dead
  int login_sec = 15;
  int backoff_sec = 5, backoff_max_sec = 120;
  int stable_sec = 60;          // up this long: the next drop starts the wait over
  int auth_rest_sec = 1800;     // the key refused: one try each half hour
  int status_sec = 15;
  size_t max_pending = 5000;    // stories kept while the store cannot be written
};

struct StreamLogin {
  std::string id, secret, error;   // error: why there is no key (names only)
};

struct StreamHooks {
  WsConnect connect;
  std::function<StreamLogin()> login;             // read at the start and again after a refusal
  std::function<Ts()> clock;
  std::function<void(int)> wait;                  // a wait of n seconds (the live one ends early on a stop)
  std::function<bool()> stop;
  std::function<void(const std::vector<Item> &)> stored;   // the new and merged items, after the store has them
  std::function<void(const std::string &)> log;
};
// Runs until stop()
void run_stream(const std::string &prod_data, Store &store, const StreamHooks &h, const StreamSettings &s = StreamSettings());

std::string stream_status_path(const std::string &prod_data);
// Does the stream carry every story now? Connected and nothing missed for settle_sec (the polls read the gap in that
// time), its status fresh, and on a trading day 04:00-20:00 a message in the last quiet_sec. last_item: the time of
// its last story
constexpr int kStreamSettleSec = 300, kStreamStatusMaxAge = 60, kStreamQuietSec = 1800;
bool stream_covers(const std::string &prod_data, Ts now, Ts *last_item = nullptr);

}  // namespace osa::news

#endif
