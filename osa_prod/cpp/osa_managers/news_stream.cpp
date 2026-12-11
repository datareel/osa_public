/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// news_stream.cpp - see news_stream.h. A line for line port of python/osa_news/osa_news/stream.py (AlpacaStream,
// parse_alpaca) and the parts of wsclient.py the stream uses, on libcurl's WebSocket API.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include "news_stream.h"

#include <poll.h>
#include <sys/time.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <mutex>
#include <stdexcept>
#include <random>
#include <thread>

#include <curl/curl.h>

namespace osan {

namespace {

double wall_time() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return tv.tv_sec + tv.tv_usec / 1e6;
}

// Python str() of a JSON value (the few kinds the stream messages carry)
std::string py_str(const ojson &v) {
  if (v.is_string()) return v.get<std::string>();
  if (v.is_null()) return "None";
  if (v.is_boolean()) return v.get<bool>() ? "True" : "False";
  if (v.is_number_float()) {
    double d = v.get<double>();
    if (std::isfinite(d) && d == std::floor(d) && std::fabs(d) < 1e16) {
      char buf[64];
      std::snprintf(buf, sizeof buf, "%.1f", d);
      return buf;
    }
  }
  return v.dump();
}

// Python truthiness of a JSON value
bool truthy(const ojson &v) {
  if (v.is_null()) return false;
  if (v.is_boolean()) return v.get<bool>();
  if (v.is_number()) return v.get<double>() != 0;
  if (v.is_string()) return !v.get_ref<const std::string &>().empty();
  if (v.is_array() || v.is_object()) return !v.empty();
  return true;
}

// `n.get(k) or ''` handed to make_item's text arguments (str() of what is there)
std::string text_of(const ojson &n, const char *k) {
  if (!n.contains(k) || !truthy(n[k])) return "";
  return py_str(n[k]);
}

// The first `n` characters (code points) of a UTF-8 string: Python's s[:n]
std::string prefix_chars(const std::string &s, size_t n) {
  size_t i = 0, count = 0;
  while (i < s.size() && count < n) {
    unsigned char c = s[i];
    size_t len = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 1;
    i += len;
    ++count;
  }
  return s.substr(0, std::min(i, s.size()));
}

// bytes.decode('utf-8', 'replace'): every maximal invalid subpart becomes U+FFFD
std::string decode_utf8_replace(const std::string &in) {
  static const char REPL[] = "\xEF\xBF\xBD";
  std::string out;
  out.reserve(in.size());
  size_t i = 0, n = in.size();
  while (i < n) {
    unsigned char c = in[i];
    if (c < 0x80) {
      out += static_cast<char>(c);
      ++i;
      continue;
    }
    size_t need = 0;
    unsigned char lo = 0x80, hi = 0xBF;
    if (c >= 0xC2 && c <= 0xDF) need = 1;
    else if (c == 0xE0) { need = 2; lo = 0xA0; }
    else if (c >= 0xE1 && c <= 0xEC) need = 2;
    else if (c == 0xED) { need = 2; hi = 0x9F; }
    else if (c >= 0xEE && c <= 0xEF) need = 2;
    else if (c == 0xF0) { need = 3; lo = 0x90; }
    else if (c >= 0xF1 && c <= 0xF3) need = 3;
    else if (c == 0xF4) { need = 3; hi = 0x8F; }
    else {
      out += REPL;
      ++i;
      continue;
    }
    size_t j = i + 1;
    bool ok = true;
    for (size_t k = 0; k < need; ++k, ++j) {
      if (j >= n) { ok = false; break; }
      unsigned char b = in[j];
      unsigned char l = k == 0 ? lo : 0x80, h = k == 0 ? hi : 0xBF;
      if (b < l || b > h) { ok = false; break; }
    }
    if (ok) {
      out.append(in, i, need + 1);
      i += need + 1;
    } else {
      out += REPL;
      i = j > i + 1 ? j : i + 1;   // the valid prefix of the sequence is one replacement
    }
  }
  return out;
}

std::string replace_all(std::string text, const std::string &what, const std::string &with) {
  if (what.empty()) return text;
  size_t pos = 0;
  while ((pos = text.find(what, pos)) != std::string::npos) {
    text.replace(pos, what.size(), with);
    pos += with.size();
  }
  return text;
}

// json.dumps(obj) with the default separators (', ', ': ') and ensure_ascii, for the auth / subscribe messages
std::string py_dumps_default(const ojson &j) {
  if (j.is_object()) {
    std::string out = "{";
    bool first = true;
    for (auto it = j.begin(); it != j.end(); ++it) {
      if (!first) out += ", ";
      first = false;
      out += ojson(it.key()).dump(-1, ' ', true) + ": " + py_dumps_default(it.value());
    }
    return out + "}";
  }
  if (j.is_array()) {
    std::string out = "[";
    for (size_t i = 0; i < j.size(); ++i) out += (i ? ", " : "") + py_dumps_default(j[i]);
    return out + "]";
  }
  return j.dump(-1, ' ', true);
}

struct StreamError : std::runtime_error {
  using std::runtime_error::runtime_error;
};

}  // namespace

// ------------------------------------------------------------------------------------------------------------
// parse_alpaca
// ------------------------------------------------------------------------------------------------------------
std::vector<ojson> parse_alpaca_stream(const ojson &messages) {
  std::vector<ojson> out;
  std::vector<ojson> list;
  if (messages.is_array()) {
    for (auto &m : messages) list.push_back(m);
  } else {
    list.push_back(messages);
  }
  for (auto &n : list) {
    if (!n.is_object() || !n.contains("T") || n["T"] != ojson("n")) continue;
    std::string source = py_strip(n.contains("source") && truthy(n["source"]) ? py_str(n["source"]) : "alpaca");
    std::vector<std::string> symbols;
    if (n.contains("symbols") && truthy(n["symbols"])) {
      const ojson &s = n["symbols"];
      if (s.is_array()) {
        for (auto &x : s) symbols.push_back(truthy(x) ? py_str(x) : "");
      } else if (s.is_string()) {             // iterating a str gives its characters
        std::string t = s.get<std::string>();
        for (size_t i = 0; i < t.size();) {
          std::string ch = prefix_chars(t.substr(i), 1);
          symbols.push_back(ch);
          i += ch.size();
        }
      }
    }
    When when = n.contains("created_at") ? When::from_json(n["created_at"]) : When::none();
    auto item = make_item("alpaca_stream", text_of(n, "headline"), when, symbols, text_of(n, "url"),
                          text_of(n, "summary"), py_islower(source) ? py_title(source) : source);
    if (item) out.push_back(std::move(*item));
  }
  return out;
}

// ------------------------------------------------------------------------------------------------------------
// The libcurl WebSocket connection
// ------------------------------------------------------------------------------------------------------------
namespace {

struct CurlGlobal {
  CurlGlobal() { curl_global_init(CURL_GLOBAL_DEFAULT); }
};

// libcurl does the connection and TLS (CURLOPT_CONNECT_ONLY 1: the socket only); the HTTP upgrade and the frames
// are written and read here, exactly as wsclient.py does them (libcurl 8.12's own WebSocket frames do not tell the
// last fragment of a fragmented message from the others, and wsclient.py's recv semantics need the FIN bit).
class CurlWs : public WsConn {
 public:
  CurlWs(const std::string &url, double timeout) {
    static CurlGlobal global;
    bool tls = url.rfind("wss://", 0) == 0;
    if (url.rfind("ws://", 0) != 0 && !tls) {
      std::string scheme = url.substr(0, url.find(':'));
      throw StreamError("not a websocket url: " + scheme);
    }
    std::string rest = url.substr(tls ? 6 : 5);
    size_t slash = rest.find_first_of("/?");
    std::string netloc = slash == std::string::npos ? rest : rest.substr(0, slash);
    std::string path = slash == std::string::npos ? "/" : rest.substr(slash);
    if (!path.empty() && path[0] == '?') path = "/" + path;
    size_t hash = path.find('#');
    if (hash != std::string::npos) path = path.substr(0, hash);
    std::string hostname = netloc;
    if (!hostname.empty() && hostname[0] == '[') hostname = hostname.substr(1, hostname.find(']') - 1);
    else if (hostname.find(':') != std::string::npos) hostname = hostname.substr(0, hostname.find(':'));
    hostname = py_lower(hostname);
    curl_ = curl_easy_init();
    if (!curl_) throw StreamError("no answer from " + netloc + ": curl_easy_init failed");
    std::string target = std::string(tls ? "https://" : "http://") + netloc + "/";
    curl_easy_setopt(curl_, CURLOPT_URL, target.c_str());
    curl_easy_setopt(curl_, CURLOPT_CONNECT_ONLY, 1L);
    // HTTP/1.1 and no ALPN, like wsclient.py's plain ssl socket: a WebSocket upgrade is HTTP/1.1. With ALPN on,
    // libcurl offers h2 for an https:// CONNECT_ONLY socket, the server (stream.data.alpaca.markets) picks it, and
    // curl_easy_recv then runs the bytes through libcurl's HTTP/2 filter: the 11/08 23:02 SIGSEGV in on_frame_recv
    curl_easy_setopt(curl_, CURLOPT_HTTP_VERSION, static_cast<long>(CURL_HTTP_VERSION_1_1));
    curl_easy_setopt(curl_, CURLOPT_SSL_ENABLE_ALPN, 0L);
    curl_easy_setopt(curl_, CURLOPT_CONNECTTIMEOUT_MS, static_cast<long>(timeout * 1000));
    curl_easy_setopt(curl_, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl_, CURLOPT_ERRORBUFFER, errbuf_);
    // tests only: a local wss:// server's self-signed certificate (python/osa_news/tests/test_manager_cpp_stream.py)
    if (const char *ca = std::getenv("OSA_NEWS_WS_CAINFO")) curl_easy_setopt(curl_, CURLOPT_CAINFO, ca);
    errbuf_[0] = 0;
    CURLcode rc = curl_easy_perform(curl_);
    if (rc != CURLE_OK) {
      std::string why = errbuf_[0] ? errbuf_ : curl_easy_strerror(rc);
      curl_easy_cleanup(curl_);
      curl_ = nullptr;
      throw StreamError("no answer from " + netloc + ": " + why);
    }
    curl_socket_t s = CURL_SOCKET_BAD;
    curl_easy_getinfo(curl_, CURLINFO_ACTIVESOCKET, &s);
    sock_ = s;
    // the upgrade, the same lines wsclient.py sends
    unsigned char raw[16];
    for (auto &c : raw) c = static_cast<unsigned char>(rng_());
    static const char *B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string key;
    for (int i = 0; i < 16; i += 3) {
      unsigned v = raw[i] << 16 | (i + 1 < 16 ? raw[i + 1] << 8 : 0) | (i + 2 < 16 ? raw[i + 2] : 0);
      key += B64[(v >> 18) & 63];
      key += B64[(v >> 12) & 63];
      key += i + 1 < 16 ? B64[(v >> 6) & 63] : '=';
      key += i + 2 < 16 ? B64[v & 63] : '=';
    }
    std::string req = "GET " + path + " HTTP/1.1\r\nHost: " + hostname + "\r\nUpgrade: websocket\r\n"
                      "Connection: Upgrade\r\nSec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\n\r\n";
    try {
      write_all(req, timeout);
      size_t end;
      double deadline = wall_time() + timeout;
      while ((end = buf_.find("\r\n\r\n")) == std::string::npos) {
        if (!fill(deadline)) throw StreamError("timed out");
      }
      std::string status = buf_.substr(0, buf_.find("\r\n"));
      buf_.erase(0, end + 4);
      if ((status + " ").find(" 101 ") == std::string::npos) throw StreamError("upgrade refused: " + status);
    } catch (const StreamError &e) {
      std::string m = e.what();
      curl_easy_cleanup(curl_);
      curl_ = nullptr;
      if (m == "connection closed") throw StreamError("connection closed during the handshake");
      throw;
    }
  }

  ~CurlWs() override {
    if (curl_) {
      if (!closed_) {
        try {
          send_frame(0x8, std::string("\x03\xE8", 2));            // 1000, as wsclient.close() sends
        } catch (const std::exception &) {
        }
      }
      curl_easy_cleanup(curl_);
    }
  }

  void send_text(const std::string &text) override { check_open(); send_frame(0x1, text); }

  void ping() override { check_open(); send_frame(0x9, "osa"); }

  // close() may come from another thread (AlpacaStream::stop): it only marks the connection, the reader sees it
  // within a poll slice and the owner's destructor does the closing handshake
  void close() override { aborted_ = true; }

  // wsclient.WebSocket.recv: the next text message, a timeout ("" + timed_out) only when nothing of a frame had
  // come; pings answered here; a close raises
  std::string recv(double timeout, bool *timed_out) override {
    if (timed_out) *timed_out = false;
    std::vector<std::string> parts;
    int opcode0 = -1;
    while (true) {
      if (!need(2, timeout)) {
        if (!parts.empty()) throw StreamError("timed out inside a message");
        if (timed_out) *timed_out = true;
        return "";
      }
      const double rest = 30;                                     // the rest of a started frame comes at once
      unsigned char b1 = buf_[0], b2 = buf_[1];
      size_t head = 2;
      bool fin = b1 & 0x80;
      int opcode = b1 & 0x0F;
      unsigned long long n = b2 & 0x7F;
      if (n == 126) {
        if (!need(head + 2, rest)) throw StreamError("timed out");
        n = (static_cast<unsigned char>(buf_[2]) << 8) | static_cast<unsigned char>(buf_[3]);
        head += 2;
      } else if (n == 127) {
        if (!need(head + 8, rest)) throw StreamError("timed out");
        n = 0;
        for (int i = 0; i < 8; ++i) n = (n << 8) | static_cast<unsigned char>(buf_[2 + i]);
        head += 8;
      }
      bool masked = b2 & 0x80;
      size_t total = head + (masked ? 4 : 0) + static_cast<size_t>(n);
      if (!need(total, rest)) throw StreamError("timed out");
      std::string payload = buf_.substr(head + (masked ? 4 : 0), static_cast<size_t>(n));
      if (masked)
        for (size_t i = 0; i < payload.size(); ++i) payload[i] ^= buf_[head + (i % 4)];
      buf_.erase(0, total);
      if (opcode == 0x9) {                                        // ping
        send_frame(0xA, payload);
        continue;
      }
      if (opcode == 0xA) continue;                                // pong
      if (opcode == 0x8) {
        closed_ = true;
        int code = payload.size() >= 2 ? (static_cast<unsigned char>(payload[0]) << 8) |
                                             static_cast<unsigned char>(payload[1]) : 1005;
        throw StreamError("closed by the server (" + std::to_string(code) + ") " +
                          decode_utf8_replace(payload.size() > 2 ? payload.substr(2) : ""));
      }
      if (opcode == 0x1 || opcode == 0x2) {
        opcode0 = opcode;
        parts.assign(1, payload);
      } else if (opcode == 0x0) {
        parts.push_back(payload);
      }
      if (fin && opcode0 != -1) {
        std::string data;
        for (auto &p : parts) data += p;
        if (opcode0 == 0x1) return decode_utf8_replace(data);
        std::string out;                                          // latin-1: each byte a character
        for (unsigned char c : data) {
          if (c < 0x80) out += static_cast<char>(c);
          else { out += static_cast<char>(0xC0 | (c >> 6)); out += static_cast<char>(0x80 | (c & 0x3F)); }
        }
        return out;
      }
    }
  }

 private:
  void check_open() {
    if (aborted_ || closed_) throw StreamError("connection closed");
  }

  // more bytes into buf_ before deadline: false on a timeout; throws when the connection ends
  bool fill(double deadline) {
    char chunk[65536];
    while (true) {
      if (aborted_) throw StreamError("connection closed");
      size_t got = 0;
      CURLcode rc = curl_easy_recv(curl_, chunk, sizeof chunk, &got);
      if (rc == CURLE_OK && got > 0) {
        buf_.append(chunk, got);
        return true;
      }
      if (rc == CURLE_OK) {                                       // the peer closed the connection
        closed_ = true;
        throw StreamError("connection closed");
      }
      if (rc != CURLE_AGAIN) {
        closed_ = true;
        throw StreamError(std::string("connection closed: ") + curl_easy_strerror(rc));
      }
      double now = wall_time();
      if (now >= deadline) return false;
      double slice = std::min(0.2, deadline - now);
      struct pollfd pfd = {static_cast<int>(sock_), POLLIN, 0};
      ::poll(&pfd, 1, static_cast<int>(std::ceil(slice * 1000)));
    }
  }

  // at least n bytes in buf_ within timeout seconds: false on a timeout
  bool need(size_t n, double timeout) {
    double deadline = wall_time() + (timeout > 0 ? timeout : 0);
    while (buf_.size() < n)
      if (!fill(deadline)) return false;
    return true;
  }

  void write_all(const std::string &f, double limit) {
    size_t off = 0;
    double deadline = wall_time() + limit;
    while (off < f.size()) {
      size_t sent = 0;
      CURLcode rc = curl_easy_send(curl_, f.data() + off, f.size() - off, &sent);
      off += sent;
      if (rc == CURLE_OK) continue;
      if (rc != CURLE_AGAIN) {
        closed_ = true;
        throw StreamError(std::string("send failed: ") + curl_easy_strerror(rc));
      }
      if (wall_time() > deadline) throw StreamError("send timed out");
      struct pollfd pfd = {static_cast<int>(sock_), POLLOUT, 0};
      ::poll(&pfd, 1, 100);
    }
  }

  void send_frame(int opcode, const std::string &payload) {
    std::string f;
    f += static_cast<char>(0x80 | opcode);
    size_t n = payload.size();
    if (n < 126) {
      f += static_cast<char>(0x80 | n);
    } else if (n < 65536) {
      f += static_cast<char>(0x80 | 126);
      f += static_cast<char>((n >> 8) & 0xFF);
      f += static_cast<char>(n & 0xFF);
    } else {
      f += static_cast<char>(0x80 | 127);
      for (int i = 7; i >= 0; --i) f += static_cast<char>((static_cast<unsigned long long>(n) >> (8 * i)) & 0xFF);
    }
    unsigned char mask[4];
    for (auto &m : mask) m = static_cast<unsigned char>(rng_());
    f.append(reinterpret_cast<char *>(mask), 4);
    for (size_t i = 0; i < n; ++i) f += static_cast<char>(payload[i] ^ mask[i % 4]);
    write_all(f, 30);
  }

  CURL *curl_ = nullptr;
  curl_socket_t sock_ = CURL_SOCKET_BAD;
  char errbuf_[CURL_ERROR_SIZE];
  std::atomic<bool> aborted_{false};
  bool closed_ = false;
  std::string buf_;
  std::random_device rng_;
};

}  // namespace

std::unique_ptr<WsConn> curl_ws_connect(const std::string &url, double timeout) {
  return std::unique_ptr<WsConn>(new CurlWs(url, timeout));
}

// ------------------------------------------------------------------------------------------------------------
// AlpacaStream
// ------------------------------------------------------------------------------------------------------------
struct AlpacaStream::Impl {
  // the settings, copied from the AlpacaStream at start() / run_sync() (the thread may outlive it)
  double ping_sec = 30, backoff_sec = 5, backoff_max_sec = 120, stable_sec = 60;
  std::function<double()> clock;
  std::function<void(const std::string &, const std::string &)> on_log;
  void take(const AlpacaStream &o) {
    ping_sec = o.ping_sec;
    backoff_sec = o.backoff_sec;
    backoff_max_sec = o.backoff_max_sec;
    stable_sec = o.stable_sec;
    clock = o.clock;
    on_log = o.on_log;
  }
  std::string key, secret, url;
  WsConnect connect;
  mutable std::mutex mu;
  std::condition_variable cv;
  bool stop_set = false;
  std::thread thread;
  std::atomic<bool> alive{false};
  std::deque<ojson> items;
  ojson st;
  WsConn *ws = nullptr;                      // the live connection (owned by the stream thread)
  std::unique_ptr<WsConn> holder;            // ... which owns it here

  void release() {                           // the finally of run(): close the connection and drop it
    {
      std::lock_guard<std::mutex> g(mu);
      ws = nullptr;
    }
    if (holder) {
      holder->close();
      holder.reset();
    }
  }

  double now() const { return clock ? clock() : wall_time(); }
  void log(const char *level, const std::string &msg) const {
    if (on_log) on_log(level, msg);
  }
  bool stopped() {
    std::lock_guard<std::mutex> g(mu);
    return stop_set;
  }
  void set(const char *k, const ojson &v) {
    std::lock_guard<std::mutex> g(mu);
    st[k] = v;
  }
  ojson get(const char *k) {
    std::lock_guard<std::mutex> g(mu);
    return st[k];
  }
  void incr(const char *k) {
    std::lock_guard<std::mutex> g(mu);
    st[k] = st[k].get<long long>() + 1;
  }

  std::string redact(std::string text) const {
    if (!key.empty()) text = replace_all(text, key, "***");
    if (!secret.empty()) text = replace_all(text, secret, "***");
    return text;
  }

  static void expect(const std::string &text, bool none, const std::string &word) {
    if (none || text.empty() || text.find(word) == std::string::npos)
      throw StreamError("expected '" + word + "', got " + prefix_chars(none ? "None" : text, 200));
  }

  void session() {
    holder = connect(url);
    WsConn *conn = holder.get();
    {
      std::lock_guard<std::mutex> g(mu);
      ws = conn;
    }
    incr("connects");
    if (stopped()) throw StreamError("stopped");      // stop() came during the connect: no auth on it
    bool to = false;
    std::string text = conn->recv(15, &to);
    expect(text, to, "connected");
    ojson auth = ojson::object();
    auth["action"] = "auth";
    auth["key"] = key;
    auth["secret"] = secret;
    conn->send_text(py_dumps_default(auth));
    text = conn->recv(15, &to);
    expect(text, to, "authenticated");
    ojson sub_msg = ojson::object();
    sub_msg["action"] = "subscribe";
    sub_msg["news"] = ojson::array({"*"});
    conn->send_text(py_dumps_default(sub_msg));
    std::string sub = conn->recv(15, &to);
    if (to || sub.empty() || sub.find("subscription") == std::string::npos)
      throw StreamError("subscribe not confirmed: " + prefix_chars(to ? "None" : sub, 200));
    {
      std::lock_guard<std::mutex> g(mu);
      st["connected"] = true;
      st["since"] = now();
      st["last_error"] = nullptr;
    }
    log("info", "alpaca news stream connected (subscribed to all news)");
    double last_ping = now();
    while (!stopped()) {
      std::string msg = conn->recv(5, &to);
      double t = now();
      if (to) {
        if (t - last_ping >= ping_sec) {
          conn->ping();
          last_ping = t;
        }
        continue;
      }
      ojson data;
      try {
        data = ojson::parse(msg);
      } catch (const std::exception &) {
        continue;
      }
      {
        std::lock_guard<std::mutex> g(mu);
        st["messages"] = st["messages"].get<long long>() + 1;
        st["last_message"] = t;
      }
      std::vector<ojson> list;
      if (data.is_array()) for (auto &m : data) list.push_back(m);
      else list.push_back(data);
      for (auto &m : list) {
        if (m.is_object() && m.contains("T") && m["T"] == ojson("error")) {
          throw StreamError("stream error: " + py_str(m.contains("code") ? m["code"] : ojson()) + " " +
                            py_str(m.contains("msg") ? m["msg"] : ojson()));
        }
      }
      for (auto &item : parse_alpaca_stream(data)) {
        std::lock_guard<std::mutex> g(mu);
        items.push_back(std::move(item));
        st["items"] = st["items"].get<long long>() + 1;
      }
    }
  }

  void run(const std::function<bool(double)> &wait) {
    double backoff = backoff_sec;
    while (!stopped()) {
      double started = now();
      try {
        session();
      } catch (const std::exception &error) {
        std::string msg = redact(error.what());
        {
          std::lock_guard<std::mutex> g(mu);
          st["connected"] = false;
          st["last_error"] = prefix_chars(msg, 300);
          st["last_error_time"] = now();
        }
        if (!stopped()) {
          char buf[64];
          std::snprintf(buf, sizeof buf, "%.0f", backoff);
          log("warning", "alpaca news stream: " + msg + " (reconnect in " + buf + "s)");
        }
      }
      release();
      set("connected", false);
      ojson since = get("since");
      if (truthy(since) && since.get<double>() >= started && now() - since.get<double>() >= stable_sec)
        backoff = backoff_sec;            // it was up long enough: a fresh drop starts the backoff over
      if (wait(backoff)) break;
      backoff = std::min(backoff * 2, backoff_max_sec);
    }
  }
};

AlpacaStream::AlpacaStream(const std::string &key, const std::string &secret, WsConnect connect,
                           const std::string &url)
    : impl_(std::make_shared<Impl>()) {
  impl_->key = key;
  impl_->secret = secret;
  impl_->url = url;
  impl_->connect = connect ? connect : WsConnect([](const std::string &u) { return curl_ws_connect(u, 15.0); });
  impl_->st = ojson::object();
  impl_->st["connected"] = false;
  impl_->st["since"] = nullptr;
  impl_->st["last_message"] = nullptr;
  impl_->st["messages"] = 0;
  impl_->st["items"] = 0;
  impl_->st["connects"] = 0;
  impl_->st["last_error"] = nullptr;
  impl_->st["last_error_time"] = nullptr;
}

AlpacaStream::~AlpacaStream() {
  stop();                                       // like Python's daemon thread: it ends on its own (a connect in
  if (impl_->thread.joinable()) impl_->thread.detach();   // progress can take its 15 s), never blocking the caller
}

void AlpacaStream::start() {
  if (impl_->alive) return;
  if (impl_->thread.joinable()) impl_->thread.join();       // the last thread ended
  {
    std::lock_guard<std::mutex> g(impl_->mu);
    impl_->stop_set = false;
  }
  impl_->take(*this);
  impl_->alive = true;
  std::shared_ptr<Impl> im = impl_;
  impl_->thread = std::thread([im]() {
    im->run([&im](double sec) {
      std::unique_lock<std::mutex> lk(im->mu);
      im->cv.wait_for(lk, std::chrono::duration<double>(sec), [&im] { return im->stop_set; });
      return im->stop_set;
    });
    im->alive = false;
  });
}

void AlpacaStream::request_stop() {
  {
    std::lock_guard<std::mutex> g(impl_->mu);
    impl_->stop_set = true;
  }
  impl_->cv.notify_all();
}

void AlpacaStream::stop() {
  WsConn *ws = nullptr;
  {
    std::lock_guard<std::mutex> g(impl_->mu);
    impl_->stop_set = true;
    ws = impl_->ws;
    if (ws) ws->close();                         // wakes the reader (it only marks the connection)
    impl_->st["connected"] = false;
  }
  impl_->cv.notify_all();
}

bool AlpacaStream::running() const { return impl_->alive; }

std::vector<ojson> AlpacaStream::drain() {
  std::vector<ojson> out;
  std::lock_guard<std::mutex> g(impl_->mu);
  while (!impl_->items.empty() && out.size() < 1000) {
    out.push_back(std::move(impl_->items.front()));
    impl_->items.pop_front();
  }
  return out;
}

ojson AlpacaStream::state() const {
  std::lock_guard<std::mutex> g(impl_->mu);
  return impl_->st;
}

void AlpacaStream::run_sync(const std::function<bool(double)> &wait) {
  {
    std::lock_guard<std::mutex> g(impl_->mu);
    impl_->stop_set = false;
  }
  impl_->take(*this);
  impl_->run(wait);
}

}  // namespace osan
