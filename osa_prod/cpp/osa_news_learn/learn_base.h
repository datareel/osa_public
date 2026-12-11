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
// learn_base.h: the news learning job's calendar, bars and pure measurements in C++ (11/19/2026, the owner: "All prod is
// on CPP"; the port of osa_public python/osa_news/osa_news/learn/{calendar,bars,measure}.py, the reference).
//
//   calendar   trading days and sessions in US Eastern time (the process runs with TZ=America/New_York)
//   bars       Alpaca market data (feed sip, extended hours, raw prices), cached per timeframe and ET day under
//              <out>/cache/bars/<tf>/<day>.json.gz, the same files the Python job wrote ({"done": [...], "bars":
//              {sym: [[t, o, h, l, c, v, n, vw], ...]}}); keys from the environment only (automate/osa_keys.sh)
//   measure    session runners, the same-window volume baseline, the volume after a news item, building volume,
//              the price path after a time and the volume surges
// The numbers keep Python's types (an int stays an int in the records) and its arithmetic (sum() of floats is
// Python 3.12's compensated sum, round() rounds half to even). Header only.
// ----------------------------------------------------------- //
#ifndef OSA_NEWS_LEARN_BASE_H
#define OSA_NEWS_LEARN_BASE_H

#include <zlib.h>

#include <algorithm>
#include <cmath>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "nh_py.h"
#include "../osa_fetch/fetch_common.h"

namespace osl {

using J = nh::J;
using Tus = nh::Tus;
using nh::get;
using nh::truthy;

// ---- numbers in Python's forms ----
inline double fv(const J &v) { return v.is_number() ? v.get<double>() : 0.0; }
inline bool is_int(const J &v) { return v.is_number_integer() || v.is_number_unsigned(); }
inline double rnd(double x, int nd) { return otr::py_round(x, nd); }
inline J rndj(double x) { return J((long long)std::nearbyint(x)); }          // round(x): an int, ties to even
inline bool pytrue(const J &v) { return nh::truthy(v); }

// sum() of a sequence of numbers: ints exactly, from the first float on Python 3.12's compensated float sum
struct PySum {
  bool flt = false;
  __int128 i = 0;
  double f = 0, c = 0;
  void add_int(long long x) { if(!flt) { i += x; return; } add_float((double)x); }
  void add_float(double x) {
    if(!flt) { flt = true; f = (double)i; c = 0; }
    double t = f + x;
    if(std::fabs(f) >= std::fabs(x)) c += (f - t) + x; else c += (x - t) + f;
    f = t;
  }
  void add(const J &v) { if(is_int(v)) add_int(v.get<long long>()); else add_float(fv(v)); }
  bool is_float() const { return flt; }
  double value() const { if(!flt) return (double)i; return (c != 0.0 && std::isfinite(c)) ? f + c : f; }
  J json() const { return flt ? J(value()) : J((long long)i); }
};

// a * b of two Python numbers (int * int stays an int)
inline J mul(const J &a, const J &b) {
  if(is_int(a) && is_int(b)) return J(a.get<long long>() * b.get<long long>());
  return J(fv(a) * fv(b));
}

// ---- calendar (learn/calendar.py) ----
const char *const PRE = "pre", *const REGULAR = "regular", *const POST = "post", *const CLOSED = "closed";
struct HM { int h, m; };
const HM T_PRE{4, 0}, T_OPEN{9, 30}, T_CLOSE{16, 0}, T_END{20, 0};

inline std::set<std::string> base_holidays() {
  return {"2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
          "2026-09-07", "2026-11-26", "2026-12-25"};
}

// config_paths.state_config: etc/<manager>/config.json, else the old var/ one
inline std::string state_config(const std::string &data, const std::string &manager) {
  return nh::pick(nh::join(nh::join(data, "etc"), manager + "/config.json"), nh::join(nh::join(data, "var"), manager + "/config.json"));
}

inline std::set<std::string> holidays(const std::string &data) {
  std::set<std::string> out = base_holidays();
  if(data.empty()) return out;
  for(auto &m : {"osa_sip_manager", "osa_news_manager"}) {
    J doc;
    if(!nh::try_load(state_config(data, m), doc) || !doc.is_object()) continue;
    const J &h = get(doc, "holidays");
    if(h.is_array()) for(auto &x : h) if(x.is_string()) out.insert(x.get<std::string>());
  }
  return out;
}

inline long long dnum(const std::string &day) { return nh::day_num(day); }
inline std::string dstr(long long n) { return nh::day_str(n); }

inline bool is_trading_day(const std::string &day, const std::set<std::string> &hol) {
  return nh::weekday_of_day(dnum(day)) < 5 && !hol.count(day);
}
inline std::vector<std::string> trading_days(const std::string &start, const std::string &end, const std::set<std::string> &hol) {
  std::vector<std::string> out;
  for(long long d = dnum(start), e = dnum(end); d <= e; d++) if(is_trading_day(dstr(d), hol)) out.push_back(dstr(d));
  return out;
}
inline std::vector<std::string> prev_trading_days(const std::string &day, int n, const std::set<std::string> &hol) {
  std::vector<std::string> out;
  long long d = dnum(day);
  while((int)out.size() < n) { d--; if(is_trading_day(dstr(d), hol)) out.push_back(dstr(d)); }
  std::reverse(out.begin(), out.end());
  return out;
}
inline std::string next_trading_day(const std::string &day, const std::set<std::string> &hol) {
  long long d = dnum(day);
  while(true) { d++; if(is_trading_day(dstr(d), hol)) return dstr(d); }
}
// an ET wall time of day as epoch seconds (cal.epoch)
inline long long epoch(const std::string &day, HM t) { return nh::et_to_utc(dnum(day), t.h, t.m, 0) / 1000000; }
inline Tus at_us(const std::string &day, HM t) { return nh::et_to_utc(dnum(day), t.h, t.m, 0); }

inline Tus us_of(long long sec) { return sec * 1000000LL; }
// (ET day, session) of a time (cal.session_of)
inline std::pair<std::string, std::string> session_of(Tus t, const std::set<std::string> &hol) {
  nh::Et e = nh::et(t);
  std::string day = nh::ymd(e.y, e.m, e.d);
  if(!is_trading_day(day, hol)) return {day, CLOSED};
  int m = e.H * 60 + e.M;
  if(m >= 240 && m < 570) return {day, PRE};
  if(m >= 570 && m < 960) return {day, REGULAR};
  if(m >= 960 && m < 1200) return {day, POST};
  return {day, CLOSED};
}

struct Bounds { long long pre, open, close, end; };
inline Bounds bounds(const std::string &day) {
  return {epoch(day, T_PRE), epoch(day, T_OPEN), epoch(day, T_CLOSE), epoch(day, T_END)};
}

inline J price_bucket(const J &price) {
  if(price.is_null()) return "unknown";
  double p = fv(price);
  if(p < 1) return "<1";
  if(p < 5) return "1-5";
  if(p < 20) return "5-20";
  return ">20";
}

// _t / _et_hm of job.py: an epoch (seconds) as ISO UTC / ET HH:MM, None when 0
inline J t_iso(long long ep) { return ep ? J(nh::iso(us_of(ep))) : J(); }
inline J et_hm(long long ep) { return ep ? J(nh::et_hm(us_of(ep))) : J(); }
inline J t_iso(const std::optional<long long> &ep) { return ep && *ep ? t_iso(*ep) : J(); }
inline J et_hm(const std::optional<long long> &ep) { return ep && *ep ? et_hm(*ep) : J(); }

// ---- bars (learn/bars.py) ----
// A bar: [t (epoch seconds, start), open, high, low, close, volume, trade count, vwap], each value as it came
struct Bar {
  long long t = 0;
  J o, h, l, c, v, n, vw;
  double fo = 0, fh = 0, fl = 0, fc = 0, fvv = 0, fvw = 0;
};
using Bars = std::vector<Bar>;

inline Bar bar_of(const J &row) {
  Bar b;
  if(!row.is_array() || row.size() < 8) return b;
  b.t = row[0].get<long long>();
  b.o = row[1]; b.h = row[2]; b.l = row[3]; b.c = row[4]; b.v = row[5]; b.n = row[6]; b.vw = row[7];
  b.fo = fv(b.o); b.fh = fv(b.h); b.fl = fv(b.l); b.fc = fv(b.c); b.fvv = fv(b.v); b.fvw = fv(b.vw);
  return b;
}
inline J row_of(const Bar &b) { return J::array({b.t, b.o, b.h, b.l, b.c, b.v, b.n, b.vw}); }

struct BarsError : std::runtime_error { using std::runtime_error::runtime_error; };

inline std::string gunzip_file(const std::string &path, bool &ok) {
  ok = false;
  gzFile g = gzopen(path.c_str(), "rb");
  if(!g) return "";
  std::string out;
  char buf[1 << 16];
  int n;
  while((n = gzread(g, buf, sizeof buf)) > 0) out.append(buf, (size_t)n);
  int err = 0;
  gzerror(g, &err);
  gzclose(g);
  ok = err == Z_OK || err == Z_STREAM_END;
  return out;
}
inline bool gzip_file(const std::string &path, const std::string &body) {
  gzFile g = gzopen(path.c_str(), "wb6");
  if(!g) return false;
  size_t at = 0;
  while(at < body.size()) {
    int n = gzwrite(g, body.data() + at, (unsigned)std::min<size_t>(body.size() - at, 1 << 20));
    if(n <= 0) { gzclose(g); return false; }
    at += (size_t)n;
  }
  return gzclose(g) == Z_OK;
}

// AlpacaFetch: fetch(symbols, tf, start_iso, end_iso) -> {symbol: [bar rows]}
class AlpacaFetch {
 public:
  explicit AlpacaFetch(std::string feed = "sip", double min_interval = 0.32, double timeout = 60)
      : feed_(std::move(feed)), min_interval_(min_interval), timeout_(timeout) {
    key_ = osafetch::secret("APCA_API_KEY_ID");
    sec_ = osafetch::secret("APCA_API_SECRET_KEY");
  }
  long requests = 0;
  bool has_keys() const { return !key_.empty() && !sec_.empty(); }

  J get_page(const std::vector<std::pair<std::string, std::string>> &params) {
    std::string url = "https://data.alpaca.markets/v2/stocks/bars?" + osafetch::query(params);
    std::string err;
    for(int attempt = 0; attempt < 6; attempt++) {
      double wait = min_interval_ - (nh::mono() - last_);
      if(wait > 0) std::this_thread::sleep_for(std::chrono::milliseconds((long)(wait * 1000)));
      last_ = nh::mono();
      requests++;
      long status = 0;
      try {
        std::string body = osafetch::http_get(url, {"APCA-API-KEY-ID: " + key_, "APCA-API-SECRET-KEY: " + sec_, "Accept: application/json"},
                                              timeout_, {key_, sec_}, &status);
        return nh::loads(body);
      } catch(const std::exception &e) {
        err = osafetch::redact(e.what(), {key_, sec_});
        if(status >= 400 && status < 500 && status != 429) throw BarsError(err);
        std::this_thread::sleep_for(std::chrono::seconds(status == 429 || status >= 500 ? 3 * (attempt + 1) : 2 * (attempt + 1)));
      }
    }
    throw BarsError(err.empty() ? "failed" : err);
  }

  std::map<std::string, std::vector<J>> operator()(const std::vector<std::string> &symbols, const std::string &tf,
                                                   const std::string &start, const std::string &end) {
    if(!has_keys()) throw BarsError("no Alpaca keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY: automate/osa_keys.sh)");
    std::map<std::string, std::vector<J>> out;
    std::string token;
    bool adj = tf.size() > 3 && tf.compare(tf.size() - 3, 3, "Adj") == 0;
    while(true) {
      std::string syms;
      for(auto &s : symbols) syms += (syms.empty() ? "" : ",") + s;
      std::vector<std::pair<std::string, std::string>> p = {
          {"symbols", syms}, {"timeframe", adj ? tf.substr(0, tf.size() - 3) : tf}, {"start", start}, {"end", end},
          {"limit", "10000"}, {"feed", feed_}, {"adjustment", adj ? "split" : "raw"}, {"sort", "asc"}};
      if(!token.empty()) p.push_back({"page_token", token});
      J doc;
      try {
        doc = get_page(p);
      } catch(const BarsError &e) {
        std::string m = e.what();
        if(m.find("invalid symbol") != std::string::npos && symbols.size() > 1) {
          size_t half = symbols.size() / 2;
          auto a = (*this)(std::vector<std::string>(symbols.begin(), symbols.begin() + (long)half), tf, start, end);
          auto b = (*this)(std::vector<std::string>(symbols.begin() + (long)half, symbols.end()), tf, start, end);
          for(auto &kv : a) out[kv.first] = kv.second;
          for(auto &kv : b) out[kv.first] = kv.second;
          return out;
        }
        if(m.find("invalid symbol") != std::string::npos) return out;
        throw;
      }
      const J &bars = get(doc, "bars");
      if(bars.is_object())
        for(auto it = bars.begin(); it != bars.end(); ++it) {
          auto &rows = out[it.key()];
          if(!it.value().is_array()) continue;
          for(auto &b : it.value()) {
            nh::OptT t = nh::parse_iso(get(b, "t"));
            if(!t) continue;
            J n = b.contains("n") ? b["n"] : J(0);
            J vw = b.contains("vw") ? b["vw"] : b["c"];
            rows.push_back(J::array({(long long)(*t / 1000000), b["o"], b["h"], b["l"], b["c"], b["v"], n, vw}));
          }
        }
      const J &nt = get(doc, "next_page_token");
      if(!nt.is_string() || nt.get<std::string>().empty()) return out;
      token = nt.get<std::string>();
    }
  }

 private:
  std::string feed_, key_, sec_;
  double min_interval_, timeout_, last_ = -1e18;
};

inline std::string day_of(long long t) { return nh::et_day(us_of(t)); }

inline int chunk_of(const std::string &tf) {
  if(tf == "1Day" || tf == "1DayAdj") return 400;
  if(tf == "30Min") return 150;
  if(tf == "1Min") return 40;
  return 50;
}

// BarCache: bars by (timeframe, ET day) with the disk cache; fetch null = offline (only the cache)
class BarCache {
 public:
  BarCache(std::string root, AlpacaFetch *fetch, size_t keep_days = 30) : root_(std::move(root)), fetch_(fetch), keep_(keep_days) {}
  AlpacaFetch *fetch() { return fetch_; }

  const Bars &get(const std::string &tf, const std::string &sym, const std::string &day) {
    Doc &d = load(tf, day);
    auto it = d.parsed.find(sym);
    if(it != d.parsed.end()) return it->second;
    Bars &out = d.parsed[sym];
    auto r = d.bars.find(sym);
    if(r != d.bars.end()) for(auto &row : r->second) out.push_back(bar_of(row));
    return out;
  }
  bool has(const std::string &tf, const std::string &sym, const std::string &day) { return load(tf, day).done.count(sym) > 0; }

  void flush() { for(auto &k : order_) save(k.first, k.second); }

  // what the cache does not have: symbols grouped by their first..last missing day
  void ensure(const std::string &tf, const std::vector<std::string> &symbols, std::vector<std::string> days) {
    std::sort(days.begin(), days.end());
    days.erase(std::unique(days.begin(), days.end()), days.end());
    std::set<std::string> syms(symbols.begin(), symbols.end());
    std::map<std::pair<std::string, std::string>, std::vector<std::string>> groups;
    for(auto &s : syms) {
      std::vector<std::string> miss;
      for(auto &d : days) if(!load(tf, d).done.count(s)) miss.push_back(d);
      if(!miss.empty()) groups[{miss.front(), miss.back()}].push_back(s);
    }
    if(!groups.empty() && !fetch_) {
      auto &g = *groups.begin();
      throw BarsError("no bar source (offline) and the cache misses bars (" + tf + " " + g.first.first + ".." + g.first.second +
                      ": " + std::to_string(g.second.size()) + " symbols, e.g. " + g.second.front() + ")");
    }
    for(auto &g : groups) {
      const std::string &first = g.first.first, &last = g.first.second;
      std::string start = nh::iso(at_us(first, {0, 0})), end = nh::iso(at_us(last, {23, 59}));
      std::vector<std::string> want;
      for(auto &d : days) if(first <= d && d <= last) want.push_back(d);
      size_t n = (size_t)chunk_of(tf);
      for(size_t i = 0; i < g.second.size(); i += n) {
        std::vector<std::string> part(g.second.begin() + (long)i, g.second.begin() + (long)std::min(g.second.size(), i + n));
        std::map<std::string, std::set<std::string>> pre;
        for(auto &d : want) pre[d] = load(tf, d).done;
        auto got = (*fetch_)(part, tf, start, end);
        for(auto &d : want) { Doc &doc = load(tf, d); for(auto &s : part) doc.done.insert(s); doc.dirty = true; }
        for(auto &kv : got)
          for(auto &row : kv.second) {
            std::string d = day_of(row[0].get<long long>());
            auto p = pre.find(d);
            if(p != pre.end() && !p->second.count(kv.first)) {
              Doc &doc = load(tf, d);
              doc.bars_append(kv.first, row);
            }
          }
        for(auto &d : want)
          for(auto &s : part) {
            Doc &doc = load(tf, d);
            auto it = doc.bars.find(s);
            if(it != doc.bars.end())
              std::stable_sort(it->second.begin(), it->second.end(), [](const J &a, const J &b) { return a[0].get<long long>() < b[0].get<long long>(); });
            doc.parsed.erase(s);
          }
      }
      for(auto &d : want) save(tf, d);
      nh::log_info("bars " + tf + " " + first + ".." + last + ": " + std::to_string(g.second.size()) + " symbols");
    }
  }

 private:
  struct Doc {
    std::set<std::string> done;
    std::map<std::string, std::vector<J>> bars;
    std::vector<std::string> bar_order;            // the symbols in the file's order (kept when written again)
    std::map<std::string, Bars> parsed;
    bool dirty = false;
    void bars_append(const std::string &s, const J &row) {
      auto it = bars.find(s);
      if(it == bars.end()) { bar_order.push_back(s); bars[s].push_back(row); }
      else it->second.push_back(row);
    }
  };
  std::string path(const std::string &tf, const std::string &day) const { return root_ + "/" + tf + "/" + day + ".json.gz"; }
  Doc &load(const std::string &tf, const std::string &day) {
    auto key = std::make_pair(tf, day);
    auto it = mem_.find(key);
    if(it != mem_.end()) return it->second;
    Doc &d = mem_[key];
    order_.push_back(key);
    bool ok;
    std::string text = gunzip_file(path(tf, day), ok);
    if(ok && !text.empty()) {
      try {
        J raw = nh::loads(text);
        const J &done = nh::get(raw, "done");
        if(done.is_array()) for(auto &x : done) if(x.is_string()) d.done.insert(x.get<std::string>());
        const J &bars = nh::get(raw, "bars");
        if(bars.is_object())
          for(auto b = bars.begin(); b != bars.end(); ++b) {
            d.bar_order.push_back(b.key());
            auto &rows = d.bars[b.key()];
            if(b.value().is_array()) for(auto &r : b.value()) rows.push_back(r);
          }
      } catch(const std::exception &) {
        d = Doc();
      }
    }
    trim();
    return mem_[key];
  }
  void trim() {
    while(order_.size() > keep_ * 3) {
      auto key = order_.front();
      save(key.first, key.second);
      order_.erase(order_.begin());
      mem_.erase(key);
    }
  }
  void save(const std::string &tf, const std::string &day) {
    auto it = mem_.find({tf, day});
    if(it == mem_.end() || !it->second.dirty) return;
    Doc &d = it->second;
    // json.dump({'done': sorted(done), 'bars': bars}, separators=(',', ':'))
    J doc = J::object();
    J done = J::array();
    for(auto &s : d.done) done.push_back(s);
    doc["done"] = done;
    J bars = J::object();
    for(auto &s : d.bar_order) bars[s] = J(d.bars[s]);
    doc["bars"] = bars;
    std::string p = path(tf, day);
    nh::makedirs(p.substr(0, p.rfind('/')));
    std::string tmp = p + "." + std::to_string(getpid()) + ".tmp";
    if(gzip_file(tmp, nh::dumps_tight(doc))) std::rename(tmp.c_str(), p.c_str());
    d.dirty = false;
  }
  std::string root_;
  AlpacaFetch *fetch_;
  size_t keep_;
  std::map<std::pair<std::string, std::string>, Doc> mem_;
  std::vector<std::pair<std::string, std::string>> order_;
};

// ---- measure (learn/measure.py) ----
// the bars starting in [t0, t1)
inline std::pair<size_t, size_t> window_ix(const Bars &bars, long long t0, long long t1) {
  auto lo = std::lower_bound(bars.begin(), bars.end(), t0, [](const Bar &b, long long t) { return b.t < t; });
  auto hi = std::lower_bound(bars.begin(), bars.end(), t1, [](const Bar &b, long long t) { return b.t < t; });
  if(hi < lo) hi = lo;
  return {(size_t)(lo - bars.begin()), (size_t)(hi - bars.begin())};
}
inline Bars window(const Bars &bars, long long t0, long long t1) {
  auto w = window_ix(bars, t0, t1);
  return Bars(bars.begin() + (long)w.first, bars.begin() + (long)w.second);
}
// the close of the last bar that ended by t (a bar starting before t - 59 s); null when none
inline J last_close(const Bars &bars, long long t) {
  auto it = std::lower_bound(bars.begin(), bars.end(), t - 59, [](const Bar &b, long long x) { return b.t < x; });
  size_t i = (size_t)(it - bars.begin());
  return i > 0 ? bars[i - 1].c : J();
}
// float(sum(b[5] * (b[7] or b[4])))
inline double dollars(const Bars &bars) {
  PySum s;
  for(auto &b : bars) s.add(mul(b.v, pytrue(b.vw) ? b.vw : b.c));
  return s.value();
}
inline J vol_sum(const Bars &bars) { PySum s; for(auto &b : bars) s.add(b.v); return s.json(); }
inline long long to_int(const J &v) { return is_int(v) ? v.get<long long>() : (long long)fv(v); }   // int(x)
// max(b[2]) / min(b[3]) as the value itself (Python keeps the first of equal values)
inline J max_high(const Bars &w) { const Bar *m = &w[0]; for(auto &b : w) if(b.fh > m->fh) m = &b; return m->h; }
inline J min_low(const Bars &w) { const Bar *m = &w[0]; for(auto &b : w) if(b.fl < m->fl) m = &b; return m->l; }

struct Move {
  J ref;
  std::optional<long long> first5, first10;
  long long peak_t = 0;
  double peak_pct = 0, extreme_pct = 0;
  long long dollars = 0;
  long long volume = 0;
  bool is_run = false;
  std::string session, dir;
  std::string symbol;
};

inline std::optional<Move> session_move(const Bars &bars, const J &ref, long long t0, long long t1, double pct, bool up) {
  Bars w = window(bars, t0, t1);
  if(w.empty() || !pytrue(ref) || fv(ref) <= 0) return std::nullopt;
  double r = fv(ref);
  int sign = up ? 1 : -1;
  Move m;
  m.ref = ref;
  std::optional<double> best;
  for(auto &b : w) {
    double x = sign * (b.fc / r - 1) * 100;
    if(!m.first5 && x >= 5) m.first5 = b.t;
    if(!m.first10 && x >= 10) m.first10 = b.t;
    if(!best || x > *best) { best = x; m.peak_t = b.t; }
  }
  double hi = up ? fv(max_high(w)) : fv(min_low(w));
  m.peak_pct = rnd(sign * *best, 2);
  m.extreme_pct = rnd((hi / r - 1) * 100, 2);
  m.dollars = (long long)std::nearbyint(dollars(w));
  m.volume = to_int(vol_sum(w));
  m.is_run = *best >= pct;
  return m;
}

struct Settings {
  double pre_run_pct = 20.0, pre_min_dollars = 1e6, regular_run_pct = 20.0, post_run_pct = 15.0;
  double regular_min_dollars = 1e5, post_min_dollars = 1e5;
  long long label_window_min = 120;
  int baseline_days = 20;
  double baseline_floor_usd_min = 2000.0;
  long long sim_lag_sec = 60;
  std::vector<int> horizons = {1, 5, 15, 30};
};

// the day's runners and dumps
inline std::vector<Move> sessions(const std::string &day, const Bars &bars, const J &prev_close, const J &day_close, const Settings &st) {
  Bounds b = bounds(day);
  std::vector<Move> out;
  Bars reg = window(bars, b.open, b.close);
  J open_ref = reg.empty() ? J() : reg[0].o;
  J close_ref = pytrue(day_close) ? day_close : (reg.empty() ? J() : reg.back().c);
  struct Spec { const char *name; J ref; long long t0, t1; double pct, min_usd; };
  Spec spec[3] = {{PRE, prev_close, b.pre, b.open, st.pre_run_pct, st.pre_min_dollars},
                  {REGULAR, open_ref, b.open, b.close, st.regular_run_pct, st.regular_min_dollars},
                  {POST, close_ref, b.close, b.end, st.post_run_pct, st.post_min_dollars}};
  for(auto &s : spec)
    for(bool up : {true, false}) {
      auto m = session_move(bars, s.ref, s.t0, s.t1, s.pct, up);
      if(m && m->is_run && (double)m->dollars >= s.min_usd) {
        m->session = s.name;
        m->dir = up ? "up" : "down";
        out.push_back(*m);
      }
    }
  return out;
}

// the same-window baseline: {30 min bucket from 4:00 ET: average shares a minute}, days = the days the symbol traded
struct Profile {
  std::map<long long, double> rate;
  long long days = 0;
  double at(long long k) const { auto it = rate.find(k); return it == rate.end() ? 0.0 : it->second; }
};
inline Profile profile(const std::vector<std::pair<std::string, const Bars *>> &by_day) {
  std::map<long long, PySum> sums;
  std::vector<long long> order;
  long long n = 0;
  for(auto &d : by_day) {
    if(d.second->empty()) continue;
    n++;
    long long pre = bounds(d.first).pre;
    for(auto &bar : *d.second) {
      long long k = (bar.t - pre) >= 0 ? (bar.t - pre) / 1800 : -((pre - bar.t + 1799) / 1800);
      if(0 <= k && k < 32) sums[k].add(bar.v);
    }
  }
  Profile p;
  if(n) for(auto &kv : sums) p.rate[kv.first] = kv.second.value() / (double)n / 30.0;
  p.days = n;
  return p;
}
inline long long floordiv(long long a, long long b) { long long q = a / b; if((a % b != 0) && ((a < 0) != (b < 0))) q--; return q; }
inline double baseline(const Profile &prof, const std::string &day, long long t0, long long t1) {
  long long pre = bounds(day).pre;
  double total = 0.0;
  for(long long t = t0 - (t0 % 60 + 60) % 60; t < t1; t += 60) total += prof.at(floordiv(t - pre, 1800));
  return total;
}

inline double pymax3(double a, double b, double c) { double m = a; if(b > m) m = b; if(c > m) m = c; return m; }

// the volume and price after a news item at epoch t
inline J news_volume(const Bars &bars, const Profile &prof, const std::string &day, long long t, J price, const Settings &st) {
  long long t0 = t - t % 60;
  if(!pytrue(price)) { price = last_close(bars, t0); if(!pytrue(price)) price = 0; }
  double p = fv(price);
  double floor_min = p > 0 ? st.baseline_floor_usd_min / p : 0.0;
  Bars pre30 = window(bars, t0 - 1800, t0);
  PySum ps; for(auto &b : pre30) ps.add(b.v);
  double pre_rate = ps.value() / 30.0;
  J out = J::object();
  out["price"] = price;
  out["pre30_volume"] = to_int(ps.json());
  out["pre30_dollars"] = rndj(dollars(pre30));
  out["baseline_days"] = prof.days;
  for(int h : st.horizons) {
    Bars w = window(bars, t0, t0 + h * 60);
    PySum vs; for(auto &b : w) vs.add(b.v);
    double vol = vs.value();
    double base = baseline(prof, day, t0, t0 + h * 60);
    std::string H = std::to_string(h);
    out["vol_" + H] = to_int(vs.json());
    out["base_" + H] = rnd(base, 1);
    out["rvol_" + H] = p > 0 ? J(rnd(vol / pymax3(base, floor_min * h, 1e-9), 3)) : J();
    out["rpre_" + H] = p > 0 ? J(rnd((vol / h) / pymax3(pre_rate, floor_min, 1e-9), 3)) : J();
    out["usd_" + H] = rndj(dollars(w));
    PySum ts; for(auto &b : w) ts.add(b.n);
    out["trades_" + H] = to_int(ts.json());
    out["ret_" + H] = !w.empty() && p != 0 ? J(rnd((w.back().fc / p - 1) * 100, 2)) : J();
    out["maxup_" + H] = !w.empty() && p != 0 ? J(rnd((fv(max_high(w)) / p - 1) * 100, 2)) : J();
  }
  return out;
}

// the price path after t
inline J path_after(const Bars &bars, long long t, J price, long long t_end) {
  long long t0 = t - t % 60;
  if(!pytrue(price)) price = last_close(bars, t0);
  J out = J::object();
  if(!pytrue(price)) return out;
  double p = fv(price);
  for(int m : {5, 15, 30, 60}) {
    J c = last_close(bars, t0 + m * 60 + 59);
    out["r" + std::to_string(m)] = pytrue(c) ? J(rnd((fv(c) / p - 1) * 100, 2)) : J();
  }
  for(auto &nt : std::vector<std::pair<std::string, long long>>{{"60", t0 + 3600}, {"close", t_end}}) {
    Bars w = window(bars, t0, nt.second);
    out["up_" + nt.first] = !w.empty() ? J(rnd((fv(max_high(w)) / p - 1) * 100, 2)) : J();
    out["dn_" + nt.first] = !w.empty() ? J(rnd((fv(min_low(w)) / p - 1) * 100, 2)) : J();
  }
  J lead;
  for(auto &b : window(bars, t0, t_end))
    if(b.fc >= p * 1.05) { lead = rnd((double)(b.t - t) / 60.0, 1); break; }
  out["lead5_min"] = lead;
  return out;
}

// building volume at t: the session so far vs the baseline, the last 15 minutes vs the 15 before
struct Building { J cum_ratio, accel_15; long long vol_15 = 0; };
inline Building building(const Bars &bars, const Profile &prof, const std::string &day, long long t, long long start) {
  PySum so, la, be;
  for(auto &b : window(bars, start, t)) so.add(b.v);
  double base = baseline(prof, day, start, t);
  for(auto &b : window(bars, t - 900, t)) la.add(b.v);
  for(auto &b : window(bars, t - 1800, t - 900)) be.add(b.v);
  Building r;
  r.cum_ratio = base > 0 ? J(rnd(so.value() / base, 2)) : J();
  double last = la.value(), before = be.value();
  r.accel_15 = before > 0 ? J(rnd(last / before, 2)) : (last == 0 ? J() : J(99.0));
  r.vol_15 = to_int(la.json());
  return r;
}

// the first minute where the last 5 minutes' volume reached k times its baseline, price above ref:
// {k: (epoch of the bar's end, % over ref)} in the order found
inline std::vector<std::pair<int, std::pair<long long, double>>> surges(const Bars &bars, const Profile &prof, const std::string &day,
                                                                       long long t0, long long t1, const J &ref,
                                                                       double floor_usd_min = 2000.0, double min_up_pct = 0.0) {
  static const int KS[4] = {3, 5, 10, 20};
  std::vector<std::pair<int, std::pair<long long, double>>> out;
  Bars w = window(bars, t0, t1);
  if(w.empty() || !pytrue(ref) || fv(ref) <= 0) return out;
  double r = fv(ref);
  double floor = floor_usd_min / r;
  auto has = [&](int k) { for(auto &x : out) if(x.first == k) return true; return false; };
  for(size_t i = 0; i < w.size(); i++) {
    const Bar &b = w[i];
    long long lo = b.t - 240;
    PySum vs;
    for(size_t j = i >= 4 ? i - 4 : 0; j <= i; j++) if(w[j].t >= lo) vs.add(w[j].v);
    double vol = vs.value();
    double base = std::max(baseline(prof, day, b.t - 240, b.t + 60), floor * 5);
    double up = (b.fc / r - 1) * 100;
    for(int k : KS)
      if(!has(k) && vol >= k * base && up > min_up_pct) out.push_back({k, {b.t + 60, rnd(up, 2)}});
    if(out.size() == 4) break;
  }
  return out;
}

}  // namespace osl

#endif
