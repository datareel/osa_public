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

// news_stream_selftest.cpp - the Alpaca stream's parity driver (python/osa_news/tests/test_manager_cpp_stream.py).
//
//   osa_news_stream_selftest replay FIXTURE.json   AlpacaStream's run() loop on a fake clock and fake connections
//   osa_news_stream_selftest parse                 stdin: one stream message (JSON) a line -> the items, one a line
//   osa_news_stream_selftest live URL [SECONDS]      the real stream thread on a local fake server (keys KEYID /
//                                                  SECRETX): logs, running, state, the items
//   osa_news_stream_selftest ws URL [--send TEXT]... [--recv N] [--timeout SEC]
//                                                  the libcurl WebSocket against a local test server: each recv as
//                                                  a JSON line {"text": ...} / {"timeout": true} / {"error": ...}
//
// The replay fixture: {"key", "secret", "start", "ping_sec", "backoff_sec", "backoff_max_sec", "stable_sec",
// "sessions": [[step, ...] | {"connect_error": text}, ...]}; a step is {"dt": seconds (optional), and one of
// "recv": text | "timeout": true | "drop": error text}. A connection with no steps left raises
// "closed by the server (1000)"; a connect with no sessions left stops the stream and raises "no more sessions".
// Output (JSON lines): {"connect": t}, {"sent": text}, {"ping": t}, {"close": t}, {"wait": sec}, {"log": [level,
// msg]}, then {"state": ...} and {"item": dumps_item text} for each drained item.
//
// NOTICE: Rules based automation from public market data. It is not financial advice.

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>

#include <unistd.h>

#include "news_stream.h"

using osan::ojson;

namespace {

double fake_t = 0;
bool fake_stopped = false;

void emit(const ojson &j) { std::cout << j.dump(-1, ' ', false, ojson::error_handler_t::replace) << "\n"; }

struct FakeConn : osan::WsConn {
  std::vector<ojson> steps;
  size_t pos = 0;
  void send_text(const std::string &text) override { emit({{"sent", text}}); }
  std::string recv(double, bool *timed_out) override {
    *timed_out = false;
    if (pos >= steps.size()) throw std::runtime_error("closed by the server (1000)");
    const ojson &s = steps[pos++];
    if (s.contains("dt")) fake_t += s["dt"].get<double>();
    if (s.contains("recv")) return s["recv"].get<std::string>();
    if (s.contains("timeout")) {
      *timed_out = true;
      return "";
    }
    throw std::runtime_error(s.value("drop", std::string("dropped")));
  }
  void ping() override { emit({{"ping", fake_t}}); }
  void close() override { emit({{"close", fake_t}}); }
};

int replay(const std::string &path) {
  std::ifstream in(path);
  if (!in) {
    std::fprintf(stderr, "cannot read %s\n", path.c_str());
    return 2;
  }
  ojson fx = ojson::parse(in);
  fake_t = fx.value("start", 1800000000.0);
  std::vector<ojson> sessions;
  for (auto &s : fx["sessions"]) sessions.push_back(s);
  size_t next = 0;
  osan::AlpacaStream *self = nullptr;
  osan::AlpacaStream stream(fx.value("key", std::string("K")), fx.value("secret", std::string("S")),
                            [&](const std::string &) -> std::unique_ptr<osan::WsConn> {
                              emit({{"connect", fake_t}});
                              if (next >= sessions.size()) {
                                fake_stopped = true;
                                self->request_stop();
                                throw std::runtime_error("no more sessions");
                              }
                              const ojson &s = sessions[next++];
                              if (s.is_object() && s.contains("connect_error"))
                                throw std::runtime_error(s["connect_error"].get<std::string>());
                              auto c = std::unique_ptr<FakeConn>(new FakeConn);
                              for (auto &st : s) c->steps.push_back(st);
                              return c;
                            });
  self = &stream;
  stream.ping_sec = fx.value("ping_sec", 30.0);
  stream.backoff_sec = fx.value("backoff_sec", 5.0);
  stream.backoff_max_sec = fx.value("backoff_max_sec", 120.0);
  stream.stable_sec = fx.value("stable_sec", 60.0);
  stream.clock = [] { return fake_t; };
  stream.on_log = [](const std::string &level, const std::string &msg) { emit({{"log", {level, msg}}}); };
  stream.run_sync([](double sec) {
    emit({{"wait", sec}});
    fake_t += sec;
    return fake_stopped;
  });
  emit({{"state", stream.state()}});
  for (auto &item : stream.drain()) emit({{"item", osan::dumps_item(item)}});
  return 0;
}

int parse() {
  std::string line;
  while (std::getline(std::cin, line)) {
    if (line.empty()) continue;
    ojson msg = ojson::parse(line);
    for (auto &item : osan::parse_alpaca_stream(msg)) std::cout << osan::dumps_item(item) << "\n";
    std::cout << "--\n";
  }
  return 0;
}

int ws(int argc, char **argv) {
  std::string url = argv[2];
  std::vector<std::string> sends;
  int recvs = 1;
  double timeout = 2;
  for (int i = 3; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--send" && i + 1 < argc) sends.push_back(argv[++i]);
    else if (a == "--recv" && i + 1 < argc) recvs = std::atoi(argv[++i]);
    else if (a == "--timeout" && i + 1 < argc) timeout = std::atof(argv[++i]);
  }
  std::unique_ptr<osan::WsConn> c;
  try {
    c = osan::curl_ws_connect(url, 5);
  } catch (const std::exception &e) {
    emit({{"error", e.what()}});
    return 0;
  }
  // receive first, then send, then the rest: the test server sends its frames at once and reads ours after
  size_t sent = 0;
  for (int i = 0; i < recvs; ++i) {
    if (i == recvs - 1)
      for (; sent < sends.size(); ++sent) c->send_text(sends[sent]);
    try {
      bool to = false;
      std::string text = c->recv(timeout, &to);
      if (to) emit({{"timeout", true}});
      else emit({{"text", text}});
    } catch (const std::exception &e) {
      emit({{"error", e.what()}});
      break;
    }
  }
  for (; sent < sends.size(); ++sent) {
    try {
      c->send_text(sends[sent]);
    } catch (const std::exception &e) {
      emit({{"error", e.what()}});
    }
  }
  c.reset();
  return 0;
}

// the real thread and the libcurl connection against a local fake server: start, wait, drain, stop
int live(int argc, char **argv) {
  std::string url = argv[2];
  double seconds = argc > 3 ? std::atof(argv[3]) : 2;
  osan::AlpacaStream stream("KEYID", "SECRETX", nullptr, url);
  stream.on_log = [](const std::string &level, const std::string &msg) { emit({{"log", {level, msg}}}); };
  stream.start();
  std::vector<ojson> items;
  for (int i = 0; i < static_cast<int>(seconds * 10); ++i) {
    usleep(100000);
    for (auto &it : stream.drain()) items.push_back(it);
  }
  emit({{"running", stream.running()}});
  stream.stop();
  for (int i = 0; i < 50 && stream.running(); ++i) usleep(100000);
  emit({{"running_after_stop", stream.running()}});
  ojson st = stream.state();
  emit({{"state", st}});
  for (auto &it : items) emit({{"item", osan::dumps_item(it)}});
  return 0;
}

}  // namespace

int main(int argc, char **argv) {
  if (argc < 2) {
    std::fprintf(stderr, "usage: osa_news_stream_selftest replay FIXTURE | parse | ws URL [...]\n");
    return 64;
  }
  std::string cmd = argv[1];
  try {
    if (cmd == "replay" && argc >= 3) return replay(argv[2]);
    if (cmd == "parse") return parse();
    if (cmd == "ws" && argc >= 3) return ws(argc, argv);
    if (cmd == "live" && argc >= 3) return live(argc, argv);
  } catch (const std::exception &e) {
    std::fprintf(stderr, "ERROR - %s\n", e.what());
    return 1;
  }
  return 64;
}
