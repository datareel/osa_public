// SPDX-License-Identifier: GPL-3.0-or-later
// tech_checks.cpp: see tech_checks.h
#include "tech_checks.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <sstream>

#include "calendar.h"
#include "hold_ind.h"
#include "settings.h"

namespace osa::tech {

namespace {

constexpr int kOpen = 570;   // 09:30 ET

std::vector<std::string> split(const std::string &s, char sep) {
  std::vector<std::string> out;
  std::string cur;
  for(char c : s) {
    if(c == sep) { out.push_back(cur); cur.clear(); }
    else cur += c;
  }
  out.push_back(cur);
  return out;
}
bool to_int(const std::string &s, int &v) {
  if(s.empty() || s.size() > 4 || s.find_first_not_of("0123456789") != std::string::npos) return false;
  v = std::atoi(s.c_str());
  return v > 0;
}
std::vector<double> closes(const Series &s) {
  std::vector<double> c;
  c.reserve(s.size());
  for(const TBar &b : s) c.push_back(b.c);
  return c;
}
std::string fmt(double x) {
  char b[32];
  std::snprintf(b, sizeof b, "%.4g", x);
  return b;
}
size_t cap_of(TF tf) { return tf == M1 ? 260 : 300; }
void cap(Series &s, size_t n) {
  if(s.size() > n) s.erase(s.begin(), s.begin() + static_cast<long>(s.size() - n));
}
// adds a 1 minute bar to the bucket series (a bucket starting at `start`)
void add_to(Series &out, Ts start, const Bar &b) {
  const double o = dollars(b.o), h = dollars(b.h), l = dollars(b.l), c = dollars(b.c), v = static_cast<double>(b.v);
  if(out.empty() || out.back().t != start) {
    out.push_back(TBar{start, o, h, l, c, v});
    return;
  }
  TBar &x = out.back();
  x.h = std::max(x.h, h);
  x.l = std::min(x.l, l);
  x.c = c;
  x.v += v;
}
Series parse_series(const J &a) {
  Series s;
  if(!a.is_array()) return s;
  for(const J &x : a) {
    if(!x.is_array() || x.size() < 6) continue;
    bool ok = true;
    for(size_t i = 0; i < 6; i++) ok = ok && x[i].is_number();
    if(!ok) continue;
    s.push_back(TBar{x[0].get<Ts>(), x[1].get<double>(), x[2].get<double>(), x[3].get<double>(), x[4].get<double>(), x[5].get<double>()});
  }
  std::stable_sort(s.begin(), s.end(), [](const TBar &a, const TBar &b) { return a.t < b.t; });
  return s;
}
J series_json(const Series &s) {
  J a = J::array();
  for(const TBar &b : s) a.push_back(J::array({b.t, b.o, b.h, b.l, b.c, b.v}));
  return a;
}
// the 4 hour bucket of an ET minute (04-08, 08-12, 12-16, 16-20), -1 outside 04:00-20:00
int h4_of(int minute) { return minute < 240 || minute >= 1200 ? -1 : (minute - 240) / 240; }

}  // namespace

const char *tf_name(TF tf) { return tf >= 0 && tf < kTFs ? kTfNames[tf] : "?"; }
bool tf_parse(const std::string &s, TF &tf) {
  for(int i = 0; i < kTFs; i++)
    if(s == tf_name(static_cast<TF>(i))) { tf = static_cast<TF>(i); return true; }
  return false;
}

History history_from_json(const J &j) {
  History h;
  if(!j.is_object()) return h;
  auto get = [&](const char *k) { return j.contains(k) ? parse_series(j[k]) : Series(); };
  h.m1 = get("1m");
  h.m5 = get("5m");
  h.m15 = get("15m");
  h.h1 = get("1h");
  h.d1 = get("1d");
  return h;
}
J history_to_json(const History &h) {
  return J{{"1m", series_json(h.m1)}, {"5m", series_json(h.m5)}, {"15m", series_json(h.m15)}, {"1h", series_json(h.h1)},
           {"1d", series_json(h.d1)}};
}

Series series(const History &h, const std::vector<Bar> &day_1m, Ts now, TF tf) {
  const cal::Date d = cal::to_et(now).date;
  const Ts day0 = cal::from_et(d, 0);
  Series out;
  // the history: bars before the day only
  auto before = [&](const Series &s) {
    for(const TBar &b : s)
      if(b.t < day0) out.push_back(b);
  };
  switch(tf) {
    case M1: before(h.m1); break;
    case M5: before(h.m5); break;
    case M15: before(h.m15); break;
    case D1: before(h.d1); break;
    case H4:
      for(const TBar &b : h.h1) {   // the hourly bars to 4 hour buckets of their own day
        if(b.t >= day0) continue;
        const cal::EtTime et = cal::to_et(b.t);
        const int k = h4_of(et.minute);
        if(k < 0) continue;
        const Ts start = cal::from_et(et.date, 240 + 240 * k);
        if(out.empty() || out.back().t != start) out.push_back(TBar{start, b.o, b.h, b.l, b.c, b.v});
        else {
          TBar &x = out.back();
          x.h = std::max(x.h, b.h);
          x.l = std::min(x.l, b.l);
          x.c = b.c;
          x.v += b.v;
        }
      }
      break;
    default: break;
  }
  // the day's 1 minute bars so far
  for(const Bar &b : day_1m) {
    if(b.t < day0 || b.t >= now + 60) continue;
    const cal::EtTime et = cal::to_et(b.t);
    if(!(et.date == d)) continue;
    switch(tf) {
      case M1: add_to(out, b.t, b); break;
      case M5:
        if(et.minute >= 240) add_to(out, cal::from_et(d, et.minute / 5 * 5), b);
        break;
      case M15:
        if(et.minute >= 240) add_to(out, cal::from_et(d, et.minute / 15 * 15), b);
        break;
      case H4: {
        const int k = h4_of(et.minute);
        if(k >= 0) add_to(out, cal::from_et(d, 240 + 240 * k), b);
        break;
      }
      case D1:   // the regular session's forming daily bar
        if(et.minute >= kOpen && et.minute < cal::close_minute(d)) add_to(out, cal::from_et(d, kOpen), b);
        break;
      default: break;
    }
  }
  cap(out, cap_of(tf));
  return out;
}

Params params_of(const TradeSettings &s) {
  Params p;
  p.macd_fast = s.tech_macd_fast;
  p.macd_slow = s.tech_macd_slow;
  p.macd_signal = s.tech_macd_signal;
  p.sar_step = s.tech_sar_step;
  p.sar_max = s.tech_sar_max;
  p.vwap_bars = s.tech_vwap_bars;
  p.srsi_rsi = s.tech_stochrsi_rsi;
  p.srsi_stoch = s.tech_stochrsi_stoch;
  p.srsi_k = s.tech_stochrsi_k;
  p.srsi_d = s.tech_stochrsi_d;
  p.breakout_bars = s.tech_breakout_bars;
  p.rsi_min = s.tech_rsi_min;
  p.rsi_max = s.tech_rsi_max;
  p.vol_mult = s.tech_vol_mult;
  return p;
}

// ---------------------------------------------------------------- the maths

double sma(const Series &s, int n) {
  if(n <= 0 || static_cast<int>(s.size()) < n) return NAN;
  double sum = 0;
  for(size_t i = s.size() - static_cast<size_t>(n); i < s.size(); i++) sum += s[i].c;
  return sum / n;
}

double ema(const Series &s, int span) {
  if(s.empty()) return NAN;
  return hdata::ewm_span(closes(s), span).back();
}

Macd macd(const Series &s, const Params &p) {
  Macd m;
  std::vector<double> c = closes(s);
  std::vector<double> f = hdata::ewm_span(c, p.macd_fast), sl = hdata::ewm_span(c, p.macd_slow);
  m.line.resize(c.size());
  for(size_t i = 0; i < c.size(); i++) m.line[i] = f[i] - sl[i];
  m.signal = hdata::ewm_span(m.line, p.macd_signal);
  return m;
}

namespace {
std::vector<double> rsi_series(const std::vector<double> &c, int len) {
  size_t n = c.size();
  std::vector<double> gain(n, NAN), loss(n, NAN), out(n, NAN);
  for(size_t i = 1; i < n; i++) {
    double d = c[i] - c[i - 1];
    gain[i] = d > 0 ? d : 0.0;
    loss[i] = d < 0 ? -d : 0.0;
  }
  std::vector<double> ag = hdata::ewm(gain, 1.0 / len), al = hdata::ewm(loss, 1.0 / len);
  for(size_t i = 0; i < n; i++) out[i] = al[i] == 0 ? 100.0 : 100 - 100 / (1 + ag[i] / al[i]);
  for(size_t i = 0; i < std::min(n, static_cast<size_t>(len - 1)); i++) out[i] = NAN;   // hold_ind.cpp blanks the first 13
  return out;
}
}  // namespace

double rsi(const Series &s, int len) {
  if(static_cast<int>(s.size()) < len + 1) return NAN;
  return rsi_series(closes(s), len).back();
}

std::vector<int> sar_trend(const Series &s, double step, double max_af) {
  // hold_ind.cpp psar_trend with the step and cap as parameters (0.02 / 0.2: the same)
  size_t n = s.size();
  std::vector<int> tr(n, 0);
  if(!n) return tr;
  int trend = (n > 1 && s[1].c >= s[0].c) ? 1 : -1;
  double sar = trend == 1 ? s[0].l : s[0].h;
  double ep = trend == 1 ? s[0].h : s[0].l;
  double af = step;
  tr[0] = trend;
  for(size_t i = 1; i < n; i++) {
    sar = sar + af * (ep - sar);
    if(trend == 1) {
      sar = std::min({sar, s[i - 1].l, i >= 2 ? s[i - 2].l : s[i - 1].l});
      if(s[i].l < sar) {
        trend = -1;
        sar = ep;
        ep = s[i].l;
        af = step;
      } else if(s[i].h > ep) {
        ep = s[i].h;
        af = std::min(af + step, max_af);
      }
    } else {
      sar = std::max({sar, s[i - 1].h, i >= 2 ? s[i - 2].h : s[i - 1].h});
      if(s[i].h > sar) {
        trend = 1;
        sar = ep;
        ep = s[i].h;
        af = step;
      } else if(s[i].l < ep) {
        ep = s[i].l;
        af = std::min(af + step, max_af);
      }
    }
    tr[i] = trend;
  }
  return tr;
}

StochRsi stoch_rsi(const Series &s, const Params &p) {
  StochRsi out;
  std::vector<double> r = rsi_series(closes(s), p.srsi_rsi);
  const size_t n = r.size();
  std::vector<double> st(n, NAN), k(n, NAN), d(n, NAN);
  const size_t w = static_cast<size_t>(p.srsi_stoch);
  for(size_t i = w - 1; i < n; i++) {   // (w >= 2: the settings' range)
    double lo = INFINITY, hi = -INFINITY;
    bool ok = true;
    for(size_t j = i + 1 - w; j <= i; j++) {
      if(!std::isfinite(r[j])) { ok = false; break; }
      lo = std::min(lo, r[j]);
      hi = std::max(hi, r[j]);
    }
    if(ok) st[i] = hi > lo ? (r[i] - lo) / (hi - lo) * 100 : 0.0;   // a flat RSI: 0 (as TradingView's na guard gives no cross)
  }
  auto mean_of = [&](const std::vector<double> &x, std::vector<double> &y, int len) {
    const size_t L = static_cast<size_t>(len);
    for(size_t i = L - 1; i < n; i++) {   // (L >= 1)
      double sum = 0;
      bool ok = true;
      for(size_t j = i + 1 - L; j <= i; j++) {
        if(!std::isfinite(x[j])) { ok = false; break; }
        sum += x[j];
      }
      if(ok) y[i] = sum / len;
    }
  };
  mean_of(st, k, p.srsi_k);
  mean_of(k, d, p.srsi_d);
  if(n) {
    out.k = k.back();
    out.d = d.back();
  }
  return out;
}

double vwap_n(const Series &s, int n) {
  if(n <= 0 || static_cast<int>(s.size()) < n) return NAN;
  double pv = 0, v = 0;
  for(size_t i = s.size() - static_cast<size_t>(n); i < s.size(); i++) {
    pv += (s[i].h + s[i].l + s[i].c) / 3.0 * s[i].v;
    v += s[i].v;
  }
  return v > 0 ? pv / v : NAN;
}

const char *reading_name(Reading r) { return r >= 0 && r < kReadings ? kReadingNames[r] : "?"; }
int Readings::known() const {
  int k = 0;
  for(Tri x : r) k += x != Tri::Unknown;
  return k;
}
int Readings::up() const {
  int k = 0;
  for(Tri x : r) k += x == Tri::Yes;
  return k;
}

Readings readings(const Series &s, double last, const Params &p) {
  Readings out;
  const int n = static_cast<int>(s.size());
  if(!n) return out;
  if(!std::isfinite(last)) last = s.back().c;
  auto yes = [](bool b) { return b ? Tri::Yes : Tri::No; };
  if(n >= 50) out.r[Sma50] = yes(last > sma(s, 50));
  if(n >= 200) out.r[Sma200] = yes(last > sma(s, 200));
  if(n >= 18) out.r[Ema9] = yes(last > ema(s, 9));
  if(n >= 40) out.r[Ema20] = yes(last > ema(s, 20));
  if(n >= 34) {
    Macd m = macd(s, p);
    out.r[MacdUp] = yes(m.line.back() > m.signal.back());
  }
  if(n >= 15) out.r[Rsi50] = yes(rsi(s, 14) > 50);
  if(n >= 10) out.r[SarUp] = yes(sar_trend(s, p.sar_step, p.sar_max).back() == 1);
  return out;
}

const Series &Inputs::at(TF tf) const {
  auto it = cache.find(tf);
  if(it != cache.end()) return it->second;
  static const History none;
  static const std::vector<Bar> no_bars;
  return cache[tf] = series(history ? *history : none, day_1m ? *day_1m : no_bars, now, tf);
}
double Inputs::price(TF tf) const {
  if(std::isfinite(last) && last > 0) return last;
  const Series &s = at(tf);
  return s.empty() ? NAN : s.back().c;
}

// ---------------------------------------------------------------- the named checks

namespace {

Tri yes(bool b) { return b ? Tri::Yes : Tri::No; }

double ma(const Series &s, const std::string &kind, int len, bool &known) {
  const int need = kind == "ema" ? 2 * len : len;
  known = static_cast<int>(s.size()) >= need;
  if(!known) return NAN;
  return kind == "ema" ? ema(s, len) : sma(s, len);
}

// the MACD line crossed over its signal within the last `bars` bars and is still over it
Tri breakout(const Series &s, const Params &p, std::string &why) {
  const int n = static_cast<int>(s.size());
  if(n < 35) { why = "too few bars for the MACD"; return Tri::Unknown; }
  Macd m = macd(s, p);
  const size_t e = s.size() - 1;
  if(!(m.line[e] > m.signal[e])) { why = "the MACD line is under its signal"; return Tri::No; }
  for(int k = 0; k < p.breakout_bars && static_cast<int>(e) - k >= 34; k++) {
    const size_t i = e - static_cast<size_t>(k);
    if(m.line[i] > m.signal[i] && !(m.line[i - 1] > m.signal[i - 1])) {
      why = "crossed " + std::to_string(k) + " bars ago";
      return Tri::Yes;
    }
  }
  why = "no cross in the last " + std::to_string(p.breakout_bars) + " bars";
  return Tri::No;
}

Tri ema_9_over_20(const Series &s, std::string &why) {
  if(s.size() < 40) { why = "too few bars for EMA 20"; return Tri::Unknown; }
  const double a = ema(s, 9), b = ema(s, 20);
  why = "EMA 9 " + fmt(a) + ", EMA 20 " + fmt(b);
  return yes(a > b);
}

Tri k_over_d(const Series &s, const Params &p, std::string &why) {
  StochRsi r = stoch_rsi(s, p);
  if(!std::isfinite(r.k) || !std::isfinite(r.d)) { why = "too few bars for the Stochastic RSI"; return Tri::Unknown; }
  why = "%K " + fmt(r.k) + ", %D " + fmt(r.d);
  return yes(r.k >= r.d);
}

Tri vwap_above(const Series &s, double price, int n, std::string &why) {
  const double v = vwap_n(s, n);
  if(!std::isfinite(v) || !std::isfinite(price)) { why = "too few bars for the " + std::to_string(n) + " bar VWAP"; return Tri::Unknown; }
  why = fmt(price) + " vs the " + std::to_string(n) + " bar VWAP " + fmt(v);
  return yes(price >= v);
}

Tri one_reading(const Series &s, double price, Reading r, const Params &p, std::string &why) {
  Readings x = readings(s, price, p);
  if(x.r[r] == Tri::Unknown) why = "too few bars (" + std::to_string(s.size()) + ")";
  return x.r[r];
}

Tri chart_1m_setup(const Inputs &in, std::string &why) {
  const Series &s = in.at(M1);
  std::string w;
  const double price = in.price(M1);
  struct Part { const char *name; Tri t; std::string why; };
  std::vector<Part> parts;
  Tri m = one_reading(s, price, MacdUp, in.p, w);
  parts.push_back({"MACD over its signal", m, w});
  w.clear();
  parts.push_back({"EMA 9 over EMA 20", ema_9_over_20(s, w), w});
  w.clear();
  parts.push_back({"the SAR under the price", one_reading(s, price, SarUp, in.p, w), w});
  w.clear();
  parts.push_back({"over the VWAP", vwap_above(s, price, in.p.vwap_bars, w), w});
  w.clear();
  parts.push_back({"%K over %D", k_over_d(s, in.p, w), w});
  for(const Part &x : parts)
    if(x.t != Tri::Yes) {
      why = std::string(x.name) + (x.t == Tri::Unknown ? ": not known" : ": no") + (x.why.empty() ? "" : " (" + x.why + ")");
      return x.t;
    }
  why = "every part";
  return Tri::Yes;
}

}  // namespace

Tri check(const std::string &name, const Inputs &in, std::string &why) {
  if(name.rfind("any:", 0) == 0) {   // any of the parts: Yes when one is, No when all are, else not known
    std::vector<std::string> parts = split(name.substr(4), '|');
    bool unknown = false;
    std::string all;
    for(const std::string &p : parts) {
      std::string w;
      Tri t = p.rfind("any:", 0) == 0 ? Tri::Unknown : check(p, in, w);
      if(t == Tri::Yes) {
        why = p + ": " + w;
        return Tri::Yes;
      }
      unknown = unknown || t == Tri::Unknown;
      all += (all.empty() ? "" : "; ") + p + (t == Tri::Unknown ? " not known" : " no") + (w.empty() ? "" : " (" + w + ")");
    }
    why = all;
    return unknown ? Tri::Unknown : Tri::No;
  }
  if(name == "chart_1m_setup") return chart_1m_setup(in, why);
  std::vector<std::string> a = split(name, ':');
  TF tf;
  auto tf_at = [&](size_t i) { return i < a.size() && tf_parse(a[i], tf); };
  for(int r = 0; r < kReadings; r++)
    if(a.size() == 2 && a[0] == reading_name(static_cast<Reading>(r)) && tf_at(1))
      return one_reading(in.at(tf), in.price(tf), static_cast<Reading>(r), in.p, why);
  if(a.size() == 2 && a[0] == "up" && tf_at(1)) {
    Readings x = readings(in.at(tf), in.price(tf), in.p);
    why = std::to_string(x.up()) + " of " + std::to_string(x.known()) + " readings up";
    if(x.known() < 4) return Tri::Unknown;
    return yes(x.tf_up());
  }
  int n1 = 0, n2 = 0;
  if(a.size() == 4 && a[0] == "ma_above" && (a[1] == "sma" || a[1] == "ema") && tf_at(2) && to_int(a[3], n1)) {
    bool known = false;
    const double v = ma(in.at(tf), a[1], n1, known);
    if(!known) { why = "too few bars"; return Tri::Unknown; }
    why = fmt(in.price(tf)) + " vs " + fmt(v);
    return yes(in.price(tf) > v);
  }
  if(a.size() == 5 && a[0] == "ma_cross" && (a[1] == "sma" || a[1] == "ema") && tf_at(2) && to_int(a[3], n1) && to_int(a[4], n2)) {
    bool k1 = false, k2 = false;
    const double x = ma(in.at(tf), a[1], n1, k1), y = ma(in.at(tf), a[1], n2, k2);
    if(!k1 || !k2) { why = "too few bars"; return Tri::Unknown; }
    why = fmt(x) + " vs " + fmt(y);
    return yes(x > y);
  }
  if(a.size() == 2 && a[0] == "rsi_range" && tf_at(1)) {
    const Series &s = in.at(tf);
    if(s.size() < 15) { why = "too few bars"; return Tri::Unknown; }
    const double r = rsi(s, 14);
    why = "RSI " + fmt(r);
    return yes(r >= in.p.rsi_min && r <= in.p.rsi_max);
  }
  if(a.size() == 2 && a[0] == "macd_breakout" && tf_at(1)) return breakout(in.at(tf), in.p, why);
  if(a.size() == 2 && a[0] == "macd_breakout_ema" && tf_at(1)) {
    Tri b = breakout(in.at(tf), in.p, why);
    if(b != Tri::Yes) return b;
    std::string w;
    Tri e = ema_9_over_20(in.at(tf), w);
    why += "; " + w;
    return e;
  }
  if(a.size() == 2 && a[0] == "stochrsi_k_over_d" && tf_at(1)) return k_over_d(in.at(tf), in.p, why);
  if(a.size() == 3 && a[0] == "vwap_n_above" && tf_at(1) && to_int(a[2], n1)) return vwap_above(in.at(tf), in.price(tf), n1, why);
  why = "not a check";
  return Tri::Unknown;
}

bool tech_entry_on(const TradeSettings &s) { return s.tech_entry_choice >= 2 || s.tech_entry_news || !s.tech_checks.empty(); }

namespace {
// choice 5: over the session VWAP, over the EMA 9 of the finished 5 minute bars, over the day's earlier high, the last
// finished 5 minute bar's volume at least vol_mult times the mean of the 12 before it
Tri momentum(const Inputs &in, std::string &why) {
  const std::vector<Bar> &day = *in.day_1m;
  const Ts now = in.now;
  const cal::Date d = cal::to_et(now).date;
  const cal::Session ses = cal::session_at(now - 60);
  double v = 0, pv = 0, last_c = NAN;
  for(const Bar &b : day) {
    if(!(cal::to_et(b.t).date == d) || b.t + 60 > now) continue;
    last_c = dollars(b.c);
    if(cal::session_at(b.t) != ses) continue;
    v += static_cast<double>(b.v);
    pv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * static_cast<double>(b.v);
  }
  const double price = std::isfinite(in.last) && in.last > 0 ? in.last : last_c;
  if(!(v > 0) || !std::isfinite(price)) { why = "no session VWAP yet"; return Tri::Unknown; }
  if(!(price > pv / v)) { why = fmt(price) + " is not over the session VWAP " + fmt(pv / v); return Tri::No; }
  // the finished 5 minute bars (the forming one left out)
  Series s5 = in.at(M5);
  if(!s5.empty() && s5.back().t + 300 > now) s5.pop_back();
  if(s5.size() < 18) { why = "too few finished 5 minute bars for EMA 9"; return Tri::Unknown; }
  const double e9 = ema(s5, 9);
  if(!(price > e9)) { why = fmt(price) + " is not over the 5 minute EMA 9 " + fmt(e9); return Tri::No; }
  // the day's earlier high: the highest high of the day's bars before the current 5 minute bucket
  const Ts bucket = cal::from_et(d, cal::to_et(now - 60).minute / 5 * 5);
  double hi = -INFINITY;
  for(const Bar &b : day)
    if(cal::to_et(b.t).date == d && b.t < bucket) hi = std::max(hi, dollars(b.h));
  if(!std::isfinite(hi)) { why = "no earlier high yet"; return Tri::Unknown; }
  if(!(price > hi)) { why = fmt(price) + " is not over the day's earlier high " + fmt(hi); return Tri::No; }
  // the volume: the last finished 5 minute bar against the 12 before it (of the day)
  std::vector<double> vols;
  const Ts day0 = cal::from_et(d, 0);
  for(const TBar &b : s5) if(b.t >= day0) vols.push_back(b.v);
  if(vols.size() < 13) { why = "fewer than 13 finished 5 minute bars today"; return Tri::Unknown; }
  double sum = 0;
  for(size_t i = vols.size() - 13; i + 1 < vols.size(); i++) sum += vols[i];
  const double avg = sum / 12, lastv = vols.back();
  if(!(lastv >= in.p.vol_mult * avg)) { why = "the 5 minute volume " + fmt(lastv) + " is under " + fmt(in.p.vol_mult) + " times " + fmt(avg); return Tri::No; }
  why = "momentum";
  return Tri::Yes;
}
}  // namespace

std::string tech_entry_reason(const TradeSettings &s, const std::string &news_rating, const History *history,
                              const std::vector<Bar> &day_1m, Px last, Ts now, const std::string &news_time) {
  if(!tech_entry_on(s)) return "";
  Inputs in;
  in.history = history;
  in.day_1m = &day_1m;
  in.now = now;
  in.last = last > 0 ? dollars(last) : NAN;
  in.p = params_of(s);
  if(s.tech_entry_news && news_rating != "explode" && news_rating != "up_lot")
    return "tech_entry_news: no strong good news" + (news_rating.empty() ? std::string() : " (" + news_rating + ")");
  if(s.tech_entry_news && s.tech_entry_news_max_age_hours > 0 && !news_time.empty()) {
    // the story's age (a rating with no time: the SIP run saw it fresh, it passes; AGENTS.md rule 11)
    Ts pub = 0;
    if(cal::parse_time(news_time, pub) && static_cast<double>(now - pub) > s.tech_entry_news_max_age_hours * 3600)
      return "tech_entry_news: the " + news_rating + " news is " + fmt(static_cast<double>(now - pub) / 3600) + " hours old (over " +
             fmt(s.tech_entry_news_max_age_hours) + ")";
  }
  // AGENTS.md rule 11: a stock with no history file (the tech-bars job did not have it) is not refused for that: what
  // is not known for want of it passes; with the history, not known (too few bars yet) waits
  const bool no_history = !history || history->empty();
  auto up = [&](TF tf, std::string &w) {
    Readings x = readings(in.at(tf), in.price(tf), in.p);
    w += std::string(w.empty() ? "" : ", ") + tf_name(tf) + " " + std::to_string(x.up()) + "/" + std::to_string(x.known());
    if(no_history && x.known() < 4) return true;
    return x.tf_up();
  };
  std::string w;
  switch(s.tech_entry_choice) {
    case 2: {
      const bool a = up(D1, w), b = up(H4, w);   // both read, so both show in the reason
      if(!(a && b)) return "tech_entry_choice 2: the daily and 4 hour charts are not both up (" + w + ")";
      break;
    }
    case 3: {
      const bool a = up(M5, w), b = up(M15, w);
      if(!(a && b)) return "tech_entry_choice 3: the 5 and 15 minute charts are not both up (" + w + ")";
      break;
    }
    case 4: {
      bool all = true;
      for(int t = 0; t < kTFs; t++) all = up(static_cast<TF>(t), w) && all;
      if(!all) return "tech_entry_choice 4: not every chart is up (" + w + ")";
      break;
    }
    case 5: {
      Tri m = momentum(in, w);
      if(m == Tri::No || (m == Tri::Unknown && !no_history)) return "tech_entry_choice 5: " + w;
      break;
    }
    default: break;
  }
  for(const std::string &c : s.tech_checks) {
    std::string why;
    Tri t = check(c, in, why);
    if(t == Tri::Unknown && no_history && why != "not a check") continue;
    if(t != Tri::Yes) return "tech_checks " + c + (t == Tri::Unknown ? ": not known" : ": no") + (why.empty() ? "" : " (" + why + ")");
  }
  return "";
}

bool tech_bars_wanted(const TradeSettings &s) { return tech_entry_on(s) || s.momentum_fade_block; }

// momentum_fade_block (a manual switch; the old OSA plan_rules.h momentum_fade, called by trader_enter.inc chase_reason on
// the finished 5 minute bars): over the last 12 finished 5 minute bars (the hour), the move from the lowest low up to
// the highest high is momentum_fade_move_pct or more, and the 5 minute MACD (12, 26, 9, as the old OSA) fades: its
// histogram fell momentum_fade_decline_bars bars in a row, or the MACD is under its signal now after being over it
// within the hour. Fewer than 30 finished bars: no check (AGENTS.md rule 11)
std::string momentum_fade_reason(const TradeSettings &s, const History *history, const std::vector<Bar> &day_1m, Ts now) {
  if(!s.momentum_fade_block) return "";
  static const History none;
  Series b5 = series(history ? *history : none, day_1m, now, M5);
  if(!b5.empty() && b5.back().t + 300 > now) b5.pop_back();   // the forming bucket left out
  const size_t n = b5.size();
  if(n < 30) return "";
  const size_t st = n - 12;
  size_t hi_at = st;
  bool any = false;
  for(size_t i = st; i < n; i++)   // the first highest high of the hour
    if(std::isfinite(b5[i].h) && (!any || b5[i].h > b5[hi_at].h)) {
      hi_at = i;
      any = true;
    }
  if(!any) return "";
  double lo = INFINITY;
  for(size_t i = st; i <= hi_at; i++)   // the lowest low up to that high
    if(std::isfinite(b5[i].l)) lo = std::min(lo, b5[i].l);
  const double move = std::isfinite(lo) && lo > 0 ? (b5[hi_at].h / lo - 1) * 100 : 0.0;
  if(move < s.momentum_fade_move_pct) return "";
  const Macd m = macd(b5, Params{});
  std::vector<double> hist(n);
  for(size_t i = 0; i < n; i++) hist[i] = m.line[i] - m.signal[i];
  char up[32];
  std::snprintf(up, sizeof up, "%.0f", move);
  const size_t k = static_cast<size_t>(s.momentum_fade_decline_bars);
  if(n > k) {
    bool all_down = true;
    for(size_t i = 1; i <= k; i++)
      if(!(hist[n - i] < hist[n - i - 1])) {
        all_down = false;
        break;
      }
    if(all_down)
      return "momentum_fade_block: up " + std::string(up) + "% in the hour, the 5m MACD histogram down " + std::to_string(k) + " bars";
  }
  bool all_below = true;
  for(size_t i = st; i < n; i++)
    if(!(m.line[i] < m.signal[i])) all_below = false;
  if(m.line[n - 1] < m.signal[n - 1] && !all_below)
    return "momentum_fade_block: up " + std::string(up) + "% in the hour, the 5m MACD crossed under its signal";
  return "";
}

}  // namespace osa::tech
