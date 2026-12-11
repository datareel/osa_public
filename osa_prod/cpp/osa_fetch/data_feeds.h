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

// ----------------------------------------------------------- //
// data_feeds.h: the one switch between the paid market data feeds and
// the free ones (the owner 2026-11-20: "we need the option to switch
// between paid data feed and free ones"), shared by every reader:
//
//   paid  Alpaca SIP bars + Finviz Elite first, yfinance as the backup
//   free  yfinance first, Alpaca's free IEX feed as the backup (no
//         Finviz Elite, no OPRA)
//
// The mode is the first word of $OSA_DATA/flags/data_feeds that is not a
// comment ('#' to the end of a line): "paid" or "free". A missing file,
// an empty one or any other word means paid. OSA_DATA_FEEDS=paid|free in
// the environment overrides the file (tests). Read again when the file changes.
// ----------------------------------------------------------- //
#ifndef OSA_FETCH_DATA_FEEDS_H
#define OSA_FETCH_DATA_FEEDS_H

#include <sys/stat.h>

#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>

namespace osafeeds {

// the data folder: $OSA_CORE_MAIN_DATA, $OSA_DATA, $OSAdata, else ~/osa_data
inline std::string data_dir() {
  for(const char *n : {"OSA_CORE_MAIN_DATA", "OSA_DATA", "OSAdata"}) {
    const char *v = std::getenv(n);
    if(v && *v) return v;
  }
  const char *h = std::getenv("HOME");
  return std::string(h ? h : ".") + "/osa_data";
}

// "paid" or "free" from a word; anything else is "" (not a mode)
inline std::string word_mode(std::string w) {
  for(auto &c : w) c = (char)std::tolower((unsigned char)c);
  return w == "paid" || w == "free" ? w : "";
}

// the mode for this data folder, read fresh: {mode, where it came from, an unrecognised word or ""}
struct Read { std::string mode, from, bad; };
inline Read read_mode_full(const std::string &data) {
  if(const char *e = std::getenv("OSA_DATA_FEEDS")) {
    std::string m = word_mode(e);
    if(!m.empty()) return {m, "OSA_DATA_FEEDS", ""};
    if(*e) return {"paid", "OSA_DATA_FEEDS", e};
  }
  std::string path = data + "/flags/data_feeds";
  std::ifstream f(path);
  if(!f) return {"paid", "no " + path, ""};
  std::string line;
  while(std::getline(f, line)) {
    size_t hash = line.find('#');
    if(hash != std::string::npos) line.erase(hash);
    std::istringstream ws(line);
    std::string w;
    if(ws >> w) { std::string m = word_mode(w); return {m.empty() ? "paid" : m, path, m.empty() ? w : ""}; }
  }
  return {"paid", path + " (empty)", ""};
}
inline std::string read_mode(const std::string &data) { return read_mode_full(data).mode; }

// the mode of this process: read at the first call and again whenever the flag file's modification time changes (a
// long-running process follows an edit); a line on stderr the first time and at every change, and a WARNING for a word
// that is not a mode (OSA_DATA_FEEDS_LOG=0: no lines)
inline std::string mode(const std::string &data) {
  static std::mutex mu;
  static std::string got, file;
  static long long mtime = -2;
  std::lock_guard<std::mutex> lk(mu);
  std::string path = data + "/flags/data_feeds";
  struct stat st;
  long long mt = ::stat(path.c_str(), &st) == 0 ? (long long)st.st_mtime : -1;
  if(got.empty() || mt != mtime || path != file) {
    Read r = read_mode_full(data);
    const char *q = std::getenv("OSA_DATA_FEEDS_LOG");
    bool quiet = q && std::string(q) == "0";
    if(!quiet && !r.bad.empty()) std::fprintf(stderr, "WARNING data_feeds: '%s' in %s is not paid or free: paid\n", r.bad.c_str(), r.from.c_str());
    if(!quiet && r.mode != got) std::fprintf(stderr, "INFO data_feeds: %s (%s)\n", r.mode.c_str(), r.from.c_str());
    got = r.mode; file = path; mtime = mt;
  }
  return got;
}
inline std::string mode() { return mode(data_dir()); }
inline bool free_mode() { return mode() == "free"; }

// the Alpaca stock bars feed of the mode: the caller's feed in paid mode (byte-identical requests), iex in free mode
inline std::string stock_feed(const std::string &paid_feed = "sip") { return free_mode() ? "iex" : paid_feed; }

}  // namespace osafeeds

#endif
