// SPDX-License-Identifier: GPL-3.0-or-later
#include "news_stream.h"

#include <curl/curl.h>
#include <poll.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <random>
#include <stdexcept>

#include "calendar.h"
#include "news_alert.h"
#include "news_fetch_live.h"

namespace osa::news {

// ---- frames ----

WsFrames::Kind WsFrames::next(std::string &text) {
  text.clear();
  while(true) {
    if(buf_.size() < 2) return Kind::More;
    auto at = [&](size_t i) { return static_cast<unsigned char>(buf_[i]); };
    const bool fin = at(0) & 0x80, masked = at(1) & 0x80;
    const int op = at(0) & 0x0F;
    if(at(0) & 0x70) throw std::runtime_error("a frame with an unknown extension");
    unsigned long long n = at(1) & 0x7F;
    size_t head = 2;
    if(n == 126 || n == 127) {
      size_t bytes = n == 126 ? 2 : 8;
      if(buf_.size() < head + bytes) return Kind::More;
      n = 0;
      for(size_t i = 0; i < bytes; i++) n = (n << 8) | at(2 + i);
      head += bytes;
    }
    if(n > kMaxMessage || message_.size() + n > kMaxMessage) throw std::runtime_error("a message over 16 MB");
    const size_t len = static_cast<size_t>(n), start = head + (masked ? 4 : 0);
    if(buf_.size() < start + len) return Kind::More;
    std::string payload = buf_.substr(start, len);
    if(masked)
      for(size_t i = 0; i < len; i++) payload[i] = static_cast<char>(payload[i] ^ buf_[head + i % 4]);
    buf_.erase(0, start + len);
    if(op == 0x9 || op == 0xA) {
      text = payload;
      return op == 0x9 ? Kind::Ping : Kind::Pong;
    }
    if(op == 0x8) {
      int code = len >= 2 ? (static_cast<unsigned char>(payload[0]) << 8) | static_cast<unsigned char>(payload[1]) : 1005;
      text = std::to_string(code) + (len > 2 ? " " + payload.substr(2) : "");
      return Kind::Close;
    }
    if(op == 0x1 || op == 0x2) {
      message_ = payload;
      in_message_ = true;
    } else if(op == 0x0 && in_message_) {
      message_ += payload;
    } else {
      throw std::runtime_error("an unexpected frame");
    }
    if(!fin) continue;
    in_message_ = false;
    text.swap(message_);
    message_.clear();
    return Kind::Text;
  }
}

std::string WsFrames::frame(int opcode, const std::string &payload, const unsigned char mask[4]) {
  std::string f;
  const unsigned long long n = payload.size();
  f += static_cast<char>(0x80 | opcode);
  int bytes = n < 126 ? 0 : n < 65536 ? 2 : 8;
  f += static_cast<char>(0x80 | (bytes == 0 ? static_cast<int>(n) : bytes == 2 ? 126 : 127));
  for(int i = bytes - 1; i >= 0; i--) f += static_cast<char>((n >> (8 * i)) & 0xFF);
  for(int i = 0; i < 4; i++) f += static_cast<char>(mask[i]);
  for(size_t i = 0; i < payload.size(); i++) f += static_cast<char>(static_cast<unsigned char>(payload[i]) ^ mask[i % 4]);
  return f;
}

// ---- the connection ----

namespace {
double mono() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }

// libcurl connects and does TLS (CURLOPT_CONNECT_ONLY); the upgrade and the frames are written here, as the old OSA does
class CurlWs : public WsConn {
public:
  CurlWs(const std::string &url, double timeout, const std::string &ca_file) {
    if(url.rfind("wss://", 0) != 0) throw std::runtime_error("the news stream needs a wss address");
    std::string rest = url.substr(6);
    size_t slash = rest.find('/');
    const std::string host = rest.substr(0, slash), path = slash == std::string::npos ? "/" : rest.substr(slash);
    c_.reset(curl_easy_init());
    if(!c_) throw std::runtime_error("curl init failed");
    CURL *c = c_.get();
    curl_easy_setopt(c, CURLOPT_URL, ("https://" + host + "/").c_str());
    curl_easy_setopt(c, CURLOPT_CONNECT_ONLY, 1L);
    // HTTP/1.1 and no ALPN: with ALPN the server picks HTTP/2 and curl_easy_recv runs these bytes through libcurl's
    // HTTP/2 filter (the old OSA crashed there on 11/08)
    curl_easy_setopt(c, CURLOPT_HTTP_VERSION, static_cast<long>(CURL_HTTP_VERSION_1_1));
    curl_easy_setopt(c, CURLOPT_SSL_ENABLE_ALPN, 0L);
    curl_easy_setopt(c, CURLOPT_PROXY, "");
    curl_easy_setopt(c, CURLOPT_NOPROXY, "*");
    curl_easy_setopt(c, CURLOPT_NETRC, static_cast<long>(CURL_NETRC_IGNORED));
    curl_easy_setopt(c, CURLOPT_CONNECTTIMEOUT_MS, static_cast<long>(timeout * 1000));
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    if(!ca_file.empty()) curl_easy_setopt(c, CURLOPT_CAINFO, ca_file.c_str());
    CURLcode rc = curl_easy_perform(c);
    if(rc != CURLE_OK) throw std::runtime_error(std::string("no connection: ") + curl_easy_strerror(rc));
    curl_easy_getinfo(c, CURLINFO_ACTIVESOCKET, &sock_);
    static const char *b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string key;   // 16 random bytes in base64: 21 free characters, one of the last 2 bits, "=="
    for(int i = 0; i < 21; i++) key += b64[rng_() & 63];
    key += b64[(rng_() & 3) << 4];
    key += "==";
    write_all("GET " + path + " HTTP/1.1\r\nHost: " + host + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: " + key +
              "\r\nSec-WebSocket-Version: 13\r\n\r\n");
    const double end = mono() + timeout;
    std::string answer;
    size_t eoh;
    while((eoh = answer.find("\r\n\r\n")) == std::string::npos) {
      if(answer.size() > 65536 || !read_some(answer, end)) throw std::runtime_error("no answer to the upgrade");
    }
    std::string status = answer.substr(0, answer.find("\r\n"));
    if((status + " ").find(" 101 ") == std::string::npos) throw std::runtime_error("upgrade refused: " + status.substr(0, 100));
    frames_.feed(answer.data() + eoh + 4, answer.size() - eoh - 4);
  }
  ~CurlWs() override {
    try {
      if(!ended_) send(0x8, std::string("\x03\xE8", 2));
    } catch(const std::exception &) {
    }
  }
  void send_text(const std::string &t) override { send(0x1, t); }
  void ping() override { send(0x9, "osa"); }
  Got recv(double timeout, std::string &text) override {
    const double end = mono() + timeout;
    while(true) {
      switch(frames_.next(text)) {
        case WsFrames::Kind::Text: return Got::Text;
        case WsFrames::Kind::Pong: return Got::Alive;
        case WsFrames::Kind::Ping:
          send(0xA, text);
          return Got::Alive;
        case WsFrames::Kind::Close:
          ended_ = true;
          throw std::runtime_error("closed by the server (" + text.substr(0, 200) + ")");
        case WsFrames::Kind::More: break;
      }
      std::string got;
      if(!read_some(got, end)) return Got::Quiet;
      frames_.feed(got.data(), got.size());
    }
  }

private:
  struct Free {
    void operator()(CURL *c) const { curl_easy_cleanup(c); }
  };
  [[noreturn]] void ended(const std::string &why) {
    ended_ = true;
    throw std::runtime_error(why);
  }
  void wait_for(short what, double sec) {
    struct pollfd p = {static_cast<int>(sock_), what, 0};
    ::poll(&p, 1, std::max(1, static_cast<int>(std::ceil(std::min(sec, 0.5) * 1000))));
  }
  bool read_some(std::string &out, double end) {   // false: nothing before end
    char chunk[65536];
    while(true) {
      size_t n = 0;
      CURLcode rc = curl_easy_recv(c_.get(), chunk, sizeof chunk, &n);
      if(rc == CURLE_OK && n > 0) {
        out.append(chunk, n);
        return true;
      }
      if(rc == CURLE_OK) ended("connection closed");
      if(rc != CURLE_AGAIN) ended(std::string("connection lost: ") + curl_easy_strerror(rc));
      double left = end - mono();
      if(left <= 0) return false;
      wait_for(POLLIN, left);
    }
  }
  void write_all(const std::string &b) {
    const double end = mono() + 15;
    for(size_t off = 0; off < b.size();) {
      size_t n = 0;
      CURLcode rc = curl_easy_send(c_.get(), b.data() + off, b.size() - off, &n);
      off += n;
      if(rc == CURLE_OK) continue;
      if(rc != CURLE_AGAIN) ended(std::string("send failed: ") + curl_easy_strerror(rc));
      if(mono() > end) ended("send timed out");
      wait_for(POLLOUT, 0.1);
    }
  }
  void send(int op, const std::string &payload) {
    if(ended_) throw std::runtime_error("connection closed");
    unsigned char mask[4];
    for(auto &m : mask) m = static_cast<unsigned char>(rng_());
    write_all(WsFrames::frame(op, payload, mask));
  }
  std::unique_ptr<CURL, Free> c_;
  curl_socket_t sock_ = CURL_SOCKET_BAD;
  bool ended_ = false;
  WsFrames frames_;
  std::random_device rng_;
};

struct AuthRefused : std::runtime_error {
  using std::runtime_error::runtime_error;
};

OJ parse_messages(const std::string &text) {
  OJ j = OJ::parse(text, nullptr, false);
  if(j.is_object()) return OJ::array({j});
  return j.is_array() ? j : OJ::array();
}
// an error message of the stream ends the session; 401, 402, 403, 404 and 409: the key, its login or its plan refused
void check_error(const OJ &list) {
  for(const auto &m : list) {
    if(!m.is_object() || !m.contains("T") || m["T"] != "error") continue;
    int code = m.contains("code") && m["code"].is_number_integer() ? m["code"].get<int>() : 0;
    std::string msg = "stream error " + std::to_string(code) + ": " + (m.contains("msg") && m["msg"].is_string() ? m["msg"].get<std::string>() : "?");
    if((code >= 401 && code <= 404) || code == 409) throw AuthRefused(msg);
    throw std::runtime_error(msg);
  }
}
bool has_message(const OJ &list, const char *type, const char *msg) {
  for(const auto &m : list)
    if(m.is_object() && m.contains("T") && m["T"] == type && (!msg || (m.contains("msg") && m["msg"] == msg))) return true;
  return false;
}

struct Runner {
  Runner(const std::string &root, Store &st, const StreamHooks &hooks, const StreamSettings &set) : prod_root(root), store(st), h(hooks), s(set) {}
  const std::string &prod_root;
  Store &store;
  const StreamHooks &h;
  const StreamSettings &s;
  StreamLogin login;
  bool have_login = false;
  bool connected = false;
  Ts connected_at = 0, good_since = 0, last_message = 0, last_item_at = 0, last_error_at = 0, written_at = 0;
  long connects = 0, items = 0, fresh = 0, dropped = 0;
  int failures = 0;
  std::string last_error, day;
  std::vector<Item> pending;

  void log(const std::string &t) const {
    if(h.log) h.log(t);
  }
  void write_status(bool force) {
    Ts now = h.clock();
    if(!force && now >= written_at && now - written_at < s.status_sec) return;
    written_at = now;
    std::string d = et_day(now);
    if(d != day) day = d, items = fresh = dropped = 0;
    J j = {{"schema", "news_stream/1"}, {"updated", now},           {"updated_et", cal::et_iso(now)}, {"connected", connected},
           {"connected_at", connected_at}, {"good_since", good_since}, {"last_message", last_message}, {"last_item_at", last_item_at},
           {"day", day},                {"items_today", items},     {"new_today", fresh},             {"dropped_today", dropped},
           {"waiting", pending.size()}, {"connects", connects},     {"failures_in_row", failures},    {"last_error", last_error},
           {"last_error_at", last_error_at}};
    std::string why;
    if(!atomic_write(stream_status_path(prod_root), j.dump(1) + "\n", &why)) log("status not written: " + why);
  }
  void flush() {
    if(pending.empty()) return;
    Ts now = h.clock();
    AddStats a = store.add(pending, now);
    if(!a.ok) {   // kept and tried again; until then the stream does not cover the news, so the polls go on
      if(good_since) log("items not stored: " + a.error);
      good_since = 0;
      last_error = "store: " + a.error;
      last_error_at = now;
      if(pending.size() > s.max_pending) {
        dropped += static_cast<long>(pending.size() - s.max_pending);
        pending.erase(pending.begin(), pending.end() - static_cast<long>(s.max_pending));
      }
      return;
    }
    pending.clear();
    if(!good_since && connected) good_since = now;
    fresh += a.new_items;
    if(!a.written.empty() && h.stored) h.stored(a.written);
  }
  // the login's next answer (an empty array on none)
  OJ answer(WsConn &c) {
    Ts end = h.clock() + s.login_sec;
    std::string text;
    while(!h.stop() && h.clock() < end)
      if(c.recv(1, text) == WsConn::Got::Text) {
        OJ list = parse_messages(text);
        check_error(list);
        return list;
      }
    return OJ::array();
  }
  void session() {
    auto conn = h.connect(alpaca_stream_url());
    connects++;
    if(!has_message(answer(*conn), "success", "connected")) throw std::runtime_error("no greeting from the stream");
    conn->send_text(OJ{{"action", "auth"}, {"key", login.id}, {"secret", login.secret}}.dump());
    if(!has_message(answer(*conn), "success", "authenticated")) throw std::runtime_error("the login was not confirmed");
    conn->send_text(OJ{{"action", "subscribe"}, {"news", OJ::array({"*"})}}.dump());
    if(!has_message(answer(*conn), "subscription", nullptr)) throw std::runtime_error("the subscription was not confirmed");
    Ts heard = h.clock(), pinged = heard;
    connected = true;
    connected_at = good_since = last_message = heard;
    log("connected: every story");
    write_status(true);
    std::string text;
    while(!h.stop()) {
      WsConn::Got g = conn->recv(s.recv_sec, text);
      Ts now = h.clock();
      if(g != WsConn::Got::Quiet) heard = now;
      if(now - heard >= s.silent_sec) throw std::runtime_error("no sign of life for " + std::to_string(now - heard) + " s");
      if(now - pinged >= s.ping_sec) {
        conn->ping();
        pinged = now;
      }
      if(g == WsConn::Got::Text) {
        OJ list = parse_messages(text);
        check_error(list);
        last_message = now;
        std::vector<Item> got = parse_alpaca_stream(list, now);
        if(!got.empty()) last_item_at = now;
        items += static_cast<long>(got.size());
        pending.insert(pending.end(), got.begin(), got.end());
      }
      if(connected_at && now - connected_at >= s.stable_sec) failures = 0;
      flush();
      write_status(false);
    }
  }
  void rest(int sec) {
    for(int done = 0; done < sec && !h.stop();) {
      int n = std::min(sec - done, 5);
      h.wait(n);
      done += n;
      flush();
      write_status(false);
    }
  }
  void run() {
    while(!h.stop()) {
      int wait = 0;
      std::string why;
      try {
        if(!have_login) {
          login = h.login();
          if(login.id.empty() || login.secret.empty()) throw AuthRefused(login.error.empty() ? "no key for the news stream" : login.error);
          have_login = true;
        }
        session();
      } catch(const AuthRefused &e) {
        why = e.what();
        have_login = false;   // read again: the key may have been changed
        wait = s.auth_rest_sec;
      } catch(const std::exception &e) {
        why = e.what();
      }
      const bool was_up = connected;
      connected = false;
      good_since = connected_at = 0;
      if(h.stop()) break;
      failures++;
      if(!wait) wait = backoff_sec(failures, s.backoff_sec, s.backoff_max_sec);
      redact_values(why, {login.id, login.secret});
      last_error = why.substr(0, 300);
      last_error_at = h.clock();
      log(std::string(was_up ? "dropped: " : "not connected: ") + last_error + "; again in " + std::to_string(wait) + " s, the polls go on");
      if(failures == 5 || (wait == s.auth_rest_sec && failures == 1))
        raise_alert(prod_root, last_error_at, "news_stream_down", "warning", "the live news stream is down, news is asked each minute instead: " + last_error);
      write_status(true);
      rest(wait);
    }
    flush();
    write_status(true);   // a clean end: the polls take over at once
  }
};
}  // namespace

std::unique_ptr<WsConn> curl_ws_connect(const std::string &url, double timeout_sec, const std::string &ca_file) {
  return std::make_unique<CurlWs>(url, timeout_sec, ca_file);
}

void run_stream(const std::string &prod_data, Store &store, const StreamHooks &h, const StreamSettings &s) {
  Runner(prod_data, store, h, s).run();
}

std::string stream_status_path(const std::string &prod_data) { return prod_data + "/news/stream/status.json"; }

bool stream_covers(const std::string &prod_data, Ts now, Ts *last_item) {
  J j;
  if(!read_json(stream_status_path(prod_data), j) || !j.is_object()) return false;
  auto num = [&](const char *k) { return j.contains(k) && j[k].is_number() ? j[k].get<Ts>() : Ts(0); };
  if(last_item) *last_item = num("last_item_at");
  if(!j.contains("connected") || j["connected"] != true) return false;
  const Ts updated = num("updated"), good = num("good_since");
  if(updated > now + 5 || now - updated > kStreamStatusMaxAge) return false;
  if(good <= 0 || now - good < kStreamSettleSec) return false;
  return cal::session_at(now) == cal::Session::Closed || now - num("last_message") <= kStreamQuietSec;
}

}  // namespace osa::news
