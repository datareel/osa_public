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
// sip_run_tech.h: the technical confirmation gate (techcheck.py):
// vwap, hold, rvol, higher_lows, extension, rsi and trend checks on a
// pick's session bars; Tech_* columns; gate().
// ----------------------------------------------------------- //
#ifndef OSA_SIP_TECH_H
#define OSA_SIP_TECH_H

#include <set>

#include "sip_bars.h"

namespace osa::sip {

// numpy's float64 add.reduce (pairwise_sum_DOUBLE, numpy 1.26): under 8 values in order, up to 128 with 8
// interleaved partial sums, above that split in two halves (the first a multiple of 8)
inline double np_pairwise_sum(const double *a, size_t n) {
  if(n < 8) { double r = 0.0; for(size_t i = 0; i < n; i++) r += a[i]; return r; }
  if(n <= 128) {
    double r[8];
    for(int j = 0; j < 8; j++) r[j] = a[j];
    size_t i = 8;
    for(; i < n - (n % 8); i += 8) for(int j = 0; j < 8; j++) r[j] += a[i + j];
    double res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for(; i < n; i++) res += a[i];
    return res;
  }
  size_t n2 = n / 2;
  n2 -= n2 % 8;
  return np_pairwise_sum(a, n2) + np_pairwise_sum(a + n2, n - n2);
}
inline double np_pairwise_sum(const std::vector<double> &v) { return np_pairwise_sum(v.data(), v.size()); }


static const char *TECH_CHECKS[] = {"vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend"};
static const double HOLD_NOISE = 0.005;

struct TechSettings {
  bool gate = true;
  double min_rvol = 1.5, min_hold = 0.5, max_adr = 5.0, max_rsi = 85.0, low_slack = 0.002, min_coverage = 0.5;
  int min_bars = 6, min_data = 3;
  std::set<std::string> required{"vwap", "hold", "rvol", "higher_lows", "extension", "rsi", "trend"};

  static TechSettings from(const json &st) {
    TechSettings t;
    t.gate = jbool(st, "tech_gate", true);
    t.min_rvol = jnum(st, "tech_min_rvol", 1.5); t.min_hold = jnum(st, "tech_min_hold", 0.5);
    t.max_adr = jnum(st, "tech_max_adr", 5.0); t.max_rsi = jnum(st, "tech_max_rsi", 85.0);
    t.low_slack = jnum(st, "tech_low_slack", 0.002); t.min_coverage = jnum(st, "tech_min_coverage", 0.5);
    t.min_bars = (int)jnum(st, "tech_min_bars", 6); t.min_data = (int)jnum(st, "tech_min_data", 3);
    if(st.contains("tech_required") && st["tech_required"].is_array()) {
      t.required.clear();
      for(auto &x : st["tech_required"]) if(x.is_string()) t.required.insert(x.get<std::string>());
    }
    return t;
  }
};

struct Check { std::string state = "na"; json value; };     // value: a number, a text (trend) or null
using Detail = std::map<std::string, Check>;

static const std::map<std::string, std::pair<int, int>> SPANS = {
  {"pre", {4 * 60, 9 * 60 + 30}}, {"regular", {9 * 60 + 30, 16 * 60}}, {"post", {16 * 60, 20 * 60}}};

// techcheck.session_bars: (this phase's session bars up to now, all closed bars, the last regular close before it)
struct SessionBars { Frame session, all; opt prev_close; bool has_session = false, has_all = false; };

inline SessionBars session_bars(const Frame &bars, const std::string &phase, int64_t now_s, int now_day) {
  SessionBars out;
  if(bars.empty() || !SPANS.count(phase)) return out;
  double step = 300;
  if(bars.size() > 2) {
    std::vector<double> d;
    for(size_t i = 1; i < bars.size(); i++) d.push_back((double)(bars[i].ts - bars[i - 1].ts));
    if(!d.empty()) step = std::min(np_median(d), 3600.0);   // Series.median of the diffs
  }
  Frame b = where(bars, [&](const IBar &x) { return (double)x.ts + step <= (double)now_s; });
  out.all = b; out.has_all = true;
  // A276: the regular session ends (and the post session starts) at the day's close: 13:00 on an early close day
  auto span_of = [&](const std::string &ph, int day) {
    std::pair<int, int> sp = SPANS.at(ph);
    int close = close_min(day);
    if(ph == "regular") sp.second = close;
    if(ph == "post") sp.first = close;
    return sp;
  };
  auto sp = span_of(phase, now_day);
  Frame span = where(b, [&](const IBar &x) { return x.minute >= sp.first && x.minute < sp.second; });
  if(span.empty()) return out;
  Frame session = where(span, [&](const IBar &x) { return x.day == now_day; });
  if(session.empty()) return out;
  Frame before = where(b, [&](const IBar &x) {
    auto rg = span_of("regular", x.day);
    return x.minute >= rg.first && x.minute < rg.second && x.ts < session[0].ts;
  });
  if(!before.empty()) out.prev_close = before.back().c;
  out.session = session; out.has_session = true;
  return out;
}

inline opt tech_rvol(const Frame &session, const Frame &bars, const std::string &phase) {
  double vol = vol_sum(session);
  if(!(vol > 0)) return std::nullopt;
  // A492: the after-hours session is compared from each day's own close on, over the same minutes since it (13:00 on an
  // early close day), so an early close is never compared with the regular session of a full day
  int now_lo = phase == "post" ? close_min(session[0].day) : SPANS.at(phase).first, len = session.back().minute - now_lo;
  auto in = [&](const IBar &b) {
    int lo = phase == "post" ? close_min(b.day) : now_lo;
    return b.minute >= lo && b.minute <= lo + len && b.day < session[0].day;
  };
  std::map<int, double> daily;
  for(auto &b : bars)
    if(in(b)) daily[b.day] += (b.v == b.v ? b.v : 0.0);
  std::vector<double> d;
  for(auto &kv : daily) if(kv.second > 0) d.push_back(kv.second);
  bool any = false;
  for(auto &b : bars) if(in(b)) { any = true; break; }
  if(!any || d.empty()) return std::nullopt;
  return vol / np_median(d);
}

// techcheck._higher_lows: np.array_split(lows, 3); the last part's low >= the first part's x (1 - slack)
inline int higher_lows(const std::vector<double> &lows, double slack, int min_bars) {
  if((int)lows.size() < std::max(min_bars, 3)) return -1;
  size_t n = lows.size(), base = n / 3, extra = n % 3;
  size_t n0 = base + (extra > 0 ? 1 : 0), n2 = base;
  size_t start2 = n - n2;
  double first = NaN, last = NaN;
  for(size_t i = 0; i < n0; i++) if(!(lows[i] >= first)) first = lows[i];      // min (NaN propagates as numpy)
  for(size_t i = start2; i < n; i++) if(!(lows[i] >= last)) last = lows[i];
  auto npmin = [&](size_t a, size_t b) {
    double m = lows[a];
    for(size_t i = a; i < b; i++) { if(lows[i] != lows[i]) return NaN; m = std::min(m, lows[i]); }
    return m;
  };
  first = npmin(0, n0); last = npmin(start2, n);
  return last >= first * (1 - slack) ? 1 : 0;
}

inline Check hold_check(double ref, double high, double last, const TechSettings &ts) {
  Check c;
  if(!ref) return c;
  if((high - ref) / ref < HOLD_NOISE) {
    if(last / ref - 1 < -HOLD_NOISE) { c.state = "fail"; c.value = -1.0; }
    return c;
  }
  double held = (last - ref) / (high - ref);
  c.state = held >= ts.min_hold ? "pass" : "fail"; c.value = held;
  return c;
}

inline std::string tech_fail_text(const std::string &c, const json &value, const TechSettings &ts) {
  double v = value.is_number() ? value.get<double>() : NaN;
  if(c == "vwap") return truthy(value) ? "under VWAP " + fmtf(v, 2) : "under VWAP";
  if(c == "hold") return !value.is_null() ? "gave back the session's gains (holds " + pct(std::max(v, -1.0), 0, false) + ")"
                                          : "gains not held";
  if(c == "rvol") return "RVOL " + fmtf(v, 1) + "x < " + fmtg(ts.min_rvol) + "x";
  if(c == "higher_lows") return "lower lows";
  if(c == "extension") return "extended " + fmtf(v, 1) + "x ADR > " + fmtg(ts.max_adr) + "x";
  if(c == "rsi") return "RSI " + fmtf(v, 0) + " > " + fmtg(ts.max_rsi);
  if(c == "trend") return "daily trend bearish";
  return c;
}

inline std::string tech_reasons(const Detail &d, const TechSettings &ts) {
  std::vector<std::string> out;
  for(const char *c : TECH_CHECKS) {
    const Check &k = d.at(c);
    if(k.state != "pass") continue;
    std::string n = c;
    double v = k.value.is_number() ? k.value.get<double>() : NaN;
    if(n == "vwap") out.push_back("Above VWAP");
    else if(n == "hold") out.push_back("holding gains");
    else if(n == "rvol") out.push_back(!k.value.is_null() ? "RVOL " + fmtf(v, 1) + "x" : "RVOL up");
    else if(n == "higher_lows") out.push_back("higher lows");
    else if(n == "extension") out.push_back("room to " + fmtg(ts.max_adr) + "x ADR (" + fmtf(v, 1) + "x now)");
    else if(n == "rsi") out.push_back("RSI " + fmtf(v, 0));
    else if(n == "trend") out.push_back(k.value == json("Bullish") ? "daily trend up" : "daily trend not bearish");
  }
  std::string text;
  for(size_t i = 0; i < out.size(); i++) text += (i ? ", " : "") + out[i];
  if(text.empty()) return "No technical confirmation yet";
  text[0] = (char)std::toupper((unsigned char)text[0]);
  return text;
}

inline json tech_verdict(const Detail &d, const TechSettings &ts) {
  std::vector<std::string> failed, passed, known;
  for(const char *c : TECH_CHECKS) {
    const Check &k = d.at(c);
    if(k.state == "fail" && ts.required.count(c)) failed.push_back(c);
    if(k.state == "pass") passed.push_back(c);
    if(k.state != "na") known.push_back(c);
  }
  bool okv = failed.empty() && (int)known.size() >= ts.min_data;
  std::string refusal;
  if(!failed.empty()) {
    refusal = "technical check failed: ";
    for(size_t i = 0; i < failed.size(); i++) refusal += (i ? ", " : "") + tech_fail_text(failed[i], d.at(failed[i]).value, ts);
  } else if(!okv) {
    refusal = "insufficient technical data (" + std::to_string(known.size()) + " of " + std::to_string(ts.min_data) +
              " checks have data)";
  }
  std::string checks;
  for(size_t i = 0; i < 7; i++) checks += std::string(i ? ";" : "") + TECH_CHECKS[i] + "=" + d.at(TECH_CHECKS[i]).state;
  json detail = json::object();
  for(const char *c : TECH_CHECKS) detail[c] = json::array({d.at(c).state, d.at(c).value});
  return json{{"Tech_Pass", okv}, {"Tech_Passed", std::to_string(passed.size()) + "/" + std::to_string(known.size())},
              {"Tech_Checks", checks}, {"Tech_Reasons", tech_reasons(d, ts)}, {"Tech_Refusal", refusal},
              {"Tech_Detail", detail}};
}

// techcheck.evaluate for 'pre' / 'regular' / 'post' (bars: the row's 5 minute bars, possibly none)
inline json tech_evaluate(const Row &row, const std::string &phase, const TechSettings &ts, int64_t now_s, int now_day,
                          const Frame *bars) {
  Detail d;
  for(const char *c : TECH_CHECKS) d[c] = Check();
  opt move;
  SessionBars sb = session_bars(bars ? *bars : Frame(), phase, now_s, now_day);
  size_t n = sb.has_session ? sb.session.size() : 0;
  auto sp = SPANS.at(phase);
  if(phase == "regular") sp.second = close_min(now_day);   // A492: 13:00 on an early close day
  if(phase == "post") sp.first = close_min(now_day);
  double coverage = 0;
  if(n) {
    int end = sb.session.back().minute + 5;
    double slots = std::max(1.0, (double)(std::min(end, sp.second) - sp.first) / 5);
    coverage = (double)n / slots;
  }
  bool enough = (int)n >= ts.min_bars;
  bool dense = enough && coverage >= ts.min_coverage;
  if(n) {
    const Frame &s = sb.session;
    double last = s.back().c;
    // pandas sum / mean = numpy's pairwise summation (np_pairwise_sum), a NaN volume counted as 0 (nansum)
    std::vector<double> vols, prods, typs;
    for(auto &b : s) {
      double v = b.v == b.v ? b.v : 0.0;                 // 'Volume' NaN: astype(float) keeps NaN; sums skip it
      double typ = (b.h + b.l + b.c) / 3;
      vols.push_back(v);
      prods.push_back(b.v == b.v ? typ * v : 0.0);
      typs.push_back(typ);
    }
    double vs = np_pairwise_sum(vols), tv = np_pairwise_sum(prods), tsum = np_pairwise_sum(typs);
    double vwap = vs > 0 ? tv / vs : tsum / (double)s.size();
    if(dense) { d["vwap"].state = last >= vwap ? "pass" : "fail"; d["vwap"].value = vwap; }
    double start = s.front().o, high = max_high(s);
    double ref = (sb.prev_close && *sb.prev_close && phase != "regular") ? *sb.prev_close : start;
    if(enough || phase != "regular") d["hold"] = hold_check(ref, high, last, ts);
    opt rv = tech_rvol(s, sb.all, phase);
    if(rv) { d["rvol"].state = *rv >= ts.min_rvol ? "pass" : "fail"; d["rvol"].value = *rv; }
    if(dense) {
      std::vector<double> lows;
      for(auto &b : s) lows.push_back(b.l);
      int hl = higher_lows(lows, ts.low_slack, ts.min_bars);
      if(hl >= 0) d["higher_lows"].state = hl ? "pass" : "fail";
    }
    if(sb.prev_close && *sb.prev_close) move = last / *sb.prev_close - 1;
  }
  if(d["rvol"].state == "na" && phase == "regular" && enough && f(row, "RVOL")) {
    double rv = *f(row, "RVOL");
    d["rvol"].state = rv >= ts.min_rvol ? "pass" : "fail"; d["rvol"].value = rv;
  }
  if(!move) move = phase != "regular" ? f(row, "Session_Move") : f(row, "Change");
  double adr = for_(row, "ADR_Pct", NaN);
  if(adr != adr) adr = for_(row, "ATR_Pct", NaN);
  if(adr == adr && adr > 0 && move) {
    double mult = std::max(*move, 0.0) / adr;
    d["extension"].state = mult <= ts.max_adr ? "pass" : "fail"; d["extension"].value = mult;
  }
  if(auto rsi = f(row, "RSI_14")) { d["rsi"].state = *rsi <= ts.max_rsi ? "pass" : "fail"; d["rsi"].value = *rsi; }
  const json &dir = get(row, "Direction");
  if(dir.is_string() && !dir.get<std::string>().empty() && dir.get<std::string>() != "Warmup") {
    d["trend"].state = dir.get<std::string>() == "Bearish" ? "fail" : "pass"; d["trend"].value = dir;
  }
  return tech_verdict(d, ts);
}

}  // namespace osa::sip

#endif
