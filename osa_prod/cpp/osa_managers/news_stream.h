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

// news_stream.h - the Alpaca real-time news WebSocket in C++ (port of python/osa_news/osa_news/stream.py and
// wsclient.py): one thread keeps the connection (auth, subscribe "*", a ping every ping_sec, a reconnect after
// backoff_sec doubling to backoff_max_sec), its items go onto a queue the manager drains every tick.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#pragma once

#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "news_items.h"

namespace osan {

std::vector<ojson> parse_alpaca_stream(const ojson &messages);   // stream.parse_alpaca

// A WebSocket connection (the real one is libcurl's; tests replay recorded frames)
struct WsConn {
  virtual ~WsConn() = default;
  virtual void send_text(const std::string &text) = 0;
  // the next text message, "" with *timed_out set on a timeout; throws std::runtime_error when the connection drops
  virtual std::string recv(double timeout, bool *timed_out) = 0;
  virtual void ping() = 0;
  virtual void close() = 0;
};
using WsConnect = std::function<std::unique_ptr<WsConn>(const std::string &url)>;

// The real connection (wsclient.WebSocket): libcurl's WebSocket API, ws:// or wss://, timeout = the connect and
// handshake time limit. Throws std::runtime_error ("upgrade refused: ...", "no answer from ...").
std::unique_ptr<WsConn> curl_ws_connect(const std::string &url, double timeout = 15.0);

class AlpacaStream {
 public:
  AlpacaStream(const std::string &key, const std::string &secret, WsConnect connect = nullptr,
               const std::string &url = "wss://stream.data.alpaca.markets/v1beta1/news");
  ~AlpacaStream();
  void start();
  void stop();
  bool running() const;
  std::vector<ojson> drain();
  ojson state() const;          // connected, since, last_message, messages, items, connects, last_error, last_error_time
  double ping_sec = 30, backoff_sec = 5, backoff_max_sec = 120, stable_sec = 60;
  std::function<double()> clock;                                  // empty = the wall clock (time.time)
  std::function<void(const std::string &level, const std::string &msg)> on_log;   // 'info' / 'warning'
  // The tests: the stream thread's run() loop in this thread; wait(sec) stands for stop_event.wait(sec) and
  // returns true when the stream was stopped
  void run_sync(const std::function<bool(double)> &wait);
  void request_stop();                                            // stop_event.set() without closing anything
 private:
  struct Impl;
  std::shared_ptr<Impl> impl_;     // shared with the stream thread, which may outlive this object
};

}  // namespace osan
