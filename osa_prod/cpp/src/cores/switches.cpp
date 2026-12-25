// SPDX-License-Identifier: GPL-3.0-or-later
// switches.cpp: the ported the old OSA core switches (see switches.h for each rule's the old OSA source)
#include "switches.h"

#include <algorithm>
#include <cmath>
#include <cstdio>

#include "calendar.h"

namespace osa {

static std::string f2(double v, const char *fmt = "%.2f") {
  char b[64];
  std::snprintf(b, sizeof b, fmt, v);
  return b;
}

std::vector<Bar> finished_5m_regular(const std::vector<Bar> &day_1m, Ts now) {
  std::vector<Bar> out;
  if(day_1m.empty()) return out;
  cal::Date d = cal::to_et(now).date;
  int cur = -1;
  for(const Bar &b : day_1m) {
    cal::EtTime et = cal::to_et(b.t);
    if(et.date != d || et.minute < 570 || et.minute >= cal::close_minute(d)) continue;   // 09:30 to the close (A276: 13:00 on a half day)
    int k = et.minute / 5;
    if(cal::from_et(d, k * 5 + 5) > now) break;                         // the old OSA reads finished 5 minute bars only
    if(k != cur) {
      out.push_back(Bar{cal::from_et(d, k * 5), b.o, b.h, b.l, b.c, b.v});
      cur = k;
    } else {
      Bar &o = out.back();
      o.h = std::max(o.h, b.h);
      o.l = std::min(o.l, b.l);
      o.c = b.c;
      o.v += b.v;
    }
  }
  return out;
}

bool apply_stop_tier(const TradeSettings &s, const PlanRow &row, EntryPlan &p, std::string &why) {
  if(s.stop_tiers.empty() || p.buy <= 0) return false;
  // the old OSA reads a missing ATR_Pct as 10 (the middle tier); osa_prod keeps the plan's stop (fail-safe, AGENTS.md rule 11)
  if(!std::isfinite(row.atr_pct)) return false;
  std::vector<double> tiers = s.stop_tiers;
  std::sort(tiers.begin(), tiers.end());
  // A188: the SIP plan writes ATR_Pct as a fraction (atr / close: 0.1684 = 16.8 %); the tiers are in percent. A
  // value at or under 1 is a fraction (a daily ATR over 100 % of the price is not a real row)
  double a = row.atr_pct;
  if(a > 0 && a <= 1) a *= 100;
  size_t k = a < 6 ? 0 : a < 15 ? std::min<size_t>(1, tiers.size() - 1) : tiers.size() - 1;
  double tier = tiers[k];
  Px stop = tick_round(px(dollars(p.buy) * (1 - tier / 100.0)));
  if(stop <= 0 || stop >= p.buy) return false;
  why = "stop_tiers: " + f2(tier, "%g") + "% (ATR " + f2(a, "%.1f") + "%): stop " + f2(dollars(p.stop), "%.4g") + " -> " +
        f2(dollars(stop), "%.4g");
  p.stop = stop;
  return true;
}

bool apply_realistic_target(const TradeSettings &s, const PlanRow &row, EntryPlan &p, std::string &why) {
  if(s.target_mode != "realistic" || p.buy <= 0) return false;
  double b = dollars(p.buy), t1 = 0, t2 = 0;
  std::vector<double> lv;
  for(double x : {row.resistance, row.session_high})
    if(std::isfinite(x) && x > b * 1.01) lv.push_back(x);
  std::sort(lv.begin(), lv.end());
  std::string basis;
  if(!lv.empty()) {
    t1 = lv[0];
    t2 = lv.size() > 1 ? lv[1] : t1 + (t1 - b);
    basis = "the nearest resistance / session high";
  } else if(std::isfinite(row.atr14) && row.atr14 > 0) {
    t1 = b + row.atr14 / 2;
    t2 = b + row.atr14;
    basis = "half a daily ATR";
  } else {
    // the old OSA falls back to 5% over the buy; osa_prod keeps the plan's targets when the row has no chart level at all
    return false;
  }
  Px n1 = tick_round(px(t1)), n2 = tick_round(px(t2));
  if(n1 <= p.buy) return false;
  why = "target_mode realistic (" + basis + "): target 1 " + f2(dollars(p.t1), "%.4g") + " -> " + f2(dollars(n1), "%.4g") +
        ", target 2 " + f2(dollars(p.t2), "%.4g") + " -> " + f2(dollars(n2), "%.4g");
  p.t1 = n1;
  p.t2 = std::max(n1, n2);
  return true;
}

Confirm confirm_entry(const TradeSettings &s, const std::vector<Bar> &day_1m, Ts now, EntryPlan &p, std::string &why) {
  if(!s.confirm_entry || p.buy <= 0) return Confirm::NotApplicable;
  if(cal::session_at(now) != cal::Session::Regular) return Confirm::NotApplicable;
  int t = cal::to_et(now).minute;
  if(!(s.regular_entry_not_before <= t && t < s.confirm_until)) return Confirm::NotApplicable;
  std::vector<Bar> sess = finished_5m_regular(day_1m, now);
  if(sess.empty()) return Confirm::NotApplicable;
  double last = dollars(sess.back().c);
  if(last < dollars(p.buy) * (1 + s.confirm_min_run_pct / 100.0)) return Confirm::NotApplicable;
  // runner.h pullback_break
  size_t n = sess.size();
  if(n < 4) {
    why = "confirm: not enough bars this session";
    return Confirm::Wait;
  }
  size_t k = n - 1, q = n - 2;
  if(!(sess[q].c < sess[q].o)) {
    why = "confirm: no pullback bar before the last one";
    return Confirm::Wait;
  }
  Px level = sess[q].h;
  if(!(sess[k].h > level && sess[k].c > level)) {
    why = "confirm: no close over the pullback high " + f2(dollars(level), "%.4g");
    return Confirm::Wait;
  }
  double vsum = 0, tpv = 0;
  for(const Bar &b : sess) {
    vsum += static_cast<double>(b.v);
    tpv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * static_cast<double>(b.v);
  }
  bool have_vwap = vsum > 0;
  double vwap = have_vwap ? tpv / vsum : 0;
  if(s.confirm_vwap && (!have_vwap || !(dollars(sess[k].c) > vwap))) {
    why = "confirm: the break is not over the VWAP";
    return Confirm::Wait;
  }
  double prior = 0;
  for(size_t i = 0; i < k; i++) prior += static_cast<double>(sess[i].v);
  if(!have_vwap || static_cast<double>(sess[k].v) < prior / static_cast<double>(k)) {
    why = "confirm: the break bar has under the average volume";
    return Confirm::Wait;
  }
  // runner.h confirm_levels
  double c = dollars(sess[k].c);
  Px buy = tick_round(px(c * (1 + s.confirm_buy_pad_pct / 100.0)));
  Px stop = tick_round(px(dollars(std::min(sess[q].l, sess[k].l)) * (1 - s.confirm_stop_buffer_pct / 100.0)));
  Px risk = buy - stop, t1 = buy, t2 = buy;
  if(risk > 0) {
    Px need = tick_round(buy + static_cast<Px>(std::llround(s.confirm_target_r * static_cast<double>(risk))));
    t1 = p.t1 >= need ? p.t1 : need;
    t2 = t1 + risk;
  }
  why = "confirmation break over " + f2(dollars(level), "%.4g") + ": buy " + f2(dollars(buy), "%.4g") + ", stop " +
        f2(dollars(stop), "%.4g") + ", target 1 " + f2(dollars(t1), "%.4g");
  p.buy = buy;
  p.add = buy;
  p.stop = stop;
  p.t1 = t1;
  p.t2 = t2;
  p.source = "confirm_break";
  return Confirm::Enter;
}

std::string big_day_gain_reason(const TradeSettings &s, const std::vector<Bar> &day_1m, Px last, double prior_close) {
  if(s.big_day_gain_pct <= 0 || !(prior_close > 0)) return "";
  Px high = 0, close = 0;
  for(const Bar &b : day_1m) {
    if(cal::to_et(b.t).minute < 240) continue;   // the day from 04:00 (explosive.h today)
    high = std::max(high, b.h);
    close = b.c;
  }
  if(high <= 0) return "";
  double price = dollars(last > 0 ? last : close);
  double hi = std::max(dollars(high), price);
  double gain = (hi / prior_close - 1) * 100;
  if(gain <= s.big_day_gain_pct) return "";
  double off = (1 - price / hi) * 100;
  if(off >= s.big_day_gain_pullback_pct) return "";
  return "big day gain: high " + f2(hi, "%.4g") + " is +" + f2(gain, "%.0f") + "% over the previous close " +
         f2(prior_close, "%.4g") + ", the price " + f2(price, "%.4g") + " only " + f2(off, "%.1f") +
         "% under it (big_day_gain_pullback_pct " + f2(s.big_day_gain_pullback_pct, "%g") + ")";
}

std::string min_adv20_reason(const TradeSettings &s, const PlanRow &row, double adv20) {
  if(!(s.min_avg_dollar_volume_20d > 0) || row.side != Dir::Long || !(adv20 > 0)) return "";
  if(adv20 >= s.min_avg_dollar_volume_20d) return "";
  char b[160];
  std::snprintf(b, sizeof b, "20-day average $ volume %.0f under min_avg_dollar_volume_20d %.0f", adv20, s.min_avg_dollar_volume_20d);
  return b;
}

std::string sub1_volume_reason(const TradeSettings &s, const PlanRow &row, const std::vector<Bar> &day_1m, Ts now) {
  if(s.sub1_min_dollar_volume <= 0) return "";
  double price = row.reference_price;
  if(!std::isfinite(price) || price <= 0 || price >= 1) return "";
  cal::Session ses = cal::session_at(now);
  if(ses == cal::Session::Closed) return "";
  cal::Date d = cal::to_et(now).date;
  double vol = 0;
  for(const Bar &b : day_1m) {
    cal::EtTime et = cal::to_et(b.t);
    if(et.date != d || cal::from_et(d, et.minute / 5 * 5 + 5) > now) continue;   // finished 5 minute bars only
    int close = cal::close_minute(d);   // A276: the day's close (13:00 on a half day)
    bool in = ses == cal::Session::Pre ? et.minute < 570 : ses == cal::Session::Post ? et.minute >= close
                                                                                    : (et.minute >= 570 && et.minute < close);
    if(in) vol += static_cast<double>(b.v);
  }
  if(vol <= 0) return "";   // no session volume yet: the old OSA does not check (fail-safe)
  if(vol * price >= s.sub1_min_dollar_volume) return "";
  char b[160];
  std::snprintf(b, sizeof b, "under $1: session $ volume %.0f under %.0f", vol * price, s.sub1_min_dollar_volume);
  return b;
}

// the closes of the day's finished bars of `minutes`, from 04:00
static std::vector<double> frame_closes(const std::vector<Bar> &day_1m, int minutes, Ts now) {
  std::vector<double> out;
  const cal::Date d = cal::to_et(now).date;
  int cur = -1;
  for(const Bar &b : day_1m) {
    const cal::EtTime et = cal::to_et(b.t);
    if(et.date != d || et.minute < 240) continue;
    const int k = et.minute / minutes;
    if(cal::from_et(d, (k + 1) * minutes) > now) break;
    if(k != cur) out.push_back(0);
    cur = k;
    out.back() = dollars(b.c);
  }
  return out;
}

std::string entry_filter_reason(const TradeSettings &s, const PlanRow &row, const std::vector<Bar> &day_1m, Px last, Ts now) {
  auto listed = [&](const std::vector<std::string> &l) { return std::find(l.begin(), l.end(), row.symbol) != l.end(); };
  if(listed(s.etf_deny)) return "etf_deny: " + row.symbol + " is on the list";
  if(row.fund && !s.etf_allow.empty() && !listed(s.etf_allow)) return "etf_allow: the fund " + row.symbol + " is not on the list";
  if(s.toxicity_limit > 0 && std::isfinite(row.toxicity) && row.toxicity >= s.toxicity_limit)
    return "toxicity_limit: " + f2(row.toxicity, "%g") + " of " + f2(s.toxicity_limit, "%g") + (row.toxicity_why.empty() ? "" : " (" + row.toxicity_why + ")");
  if(s.trend_bear_frames > 0) {
    std::string down;
    int n = 0;
    for(int m : {5, 15, 30, 60}) {
      const std::vector<double> c = frame_closes(day_1m, m, now);
      if(c.size() < 3) continue;
      const size_t k = std::min<size_t>(9, c.size());
      double sum = 0;
      for(size_t i = c.size() - k; i < c.size(); i++) sum += c[i];
      if(c.back() >= sum / static_cast<double>(k) - 1e-9) continue;
      n++;
      down += (down.empty() ? "" : ", ") + std::to_string(m);
    }
    if(n >= s.trend_bear_frames) return "trend_bear_frames: the " + down + " minute charts point down";
  }
  if(s.vwap_max_over_pct > 0) {
    const cal::Session ses = cal::session_at(now - 60);
    const cal::Date d = cal::to_et(now).date;
    double v = 0, pv = 0, price = last > 0 ? dollars(last) : 0;
    for(const Bar &b : day_1m) {
      if(!(cal::to_et(b.t).date == d) || cal::session_at(b.t) != ses || b.t + 60 > now) continue;
      v += static_cast<double>(b.v);
      pv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * static_cast<double>(b.v);
      if(last <= 0) price = dollars(b.c);
    }
    if(v > 0 && price > 0) {
      const double over = (price / (pv / v) - 1) * 100;
      if(over > s.vwap_max_over_pct)
        return "vwap_max_over_pct: " + f2(price, "%.4g") + " is " + f2(over, "%.1f") + "% over the VWAP " + f2(pv / v, "%.4g") + " (at most " +
               f2(s.vwap_max_over_pct, "%g") + "%)";
    }
  }
  return "";
}

std::string halt_reason(const TradeSettings &s, const Halt &h, const std::vector<Bar> &day_1m, Ts now) {
  if(h.halted <= 0 || h.halted > now || (!s.halt_cancel && s.halt_wait_min <= 0)) return "";
  Ts again = h.resumed > 0 && h.resumed <= now ? h.resumed : 0;
  if(!again)   // no resume time, or a later one: a bar that began after the minute of the halt shows it trades
    for(const Bar &b : day_1m)
      if(b.t >= h.halted + 60) {
        again = b.t;
        break;
      }
  if(!again) return "halted since " + cal::et_iso(h.halted).substr(11, 8);
  if(s.halt_wait_min > 0 && now - again < static_cast<Ts>(s.halt_wait_min) * 60)
    return "halt_wait_min: trading again since " + cal::et_iso(again).substr(11, 8);
  return "";
}

std::string apply_extended_rules(const TradeSettings &s, const PlanRow &row, Ts now, EntryPlan &p, std::string &applied) {
  if(cal::session_at(now) == cal::Session::Regular || p.buy <= 0 || p.stop <= 0 || p.stop >= p.buy) return "";
  const double buy = dollars(p.buy);
  const double price = std::isfinite(row.reference_price) && row.reference_price > 0 ? row.reference_price : buy;
  double need = s.ext_min_stop_pct;
  if(s.ext_stop_atr_mult > 0 && std::isfinite(row.atr14) && row.atr14 > 0) need = std::max(need, s.ext_stop_atr_mult * 100 * row.atr14 / price);
  if(need > 0 && need < 100 && (buy - dollars(p.stop)) / buy * 100 < need - 1e-9) {
    const Px wide = tick_round(px(buy * (1 - need / 100)));
    if(wide > 0) {
      applied = "outside regular hours: stop " + f2(dollars(p.stop), "%.4g") + " -> " + f2(dollars(wide), "%.4g");
      p.stop = wide;
    }
  }
  const double rr = static_cast<double>(p.t1 - p.buy) / static_cast<double>(p.buy - p.stop);
  if(s.ext_min_reward_risk > 0 && p.t1 > 0 && rr + 1e-9 < s.ext_min_reward_risk)
    return "ext_min_reward_risk: " + f2(rr, "%.2f") + " under " + f2(s.ext_min_reward_risk, "%g") + " outside regular hours";
  if(s.ext_gap_risk_pct > 0) p.gap_risk = px(buy * s.ext_gap_risk_pct / 100);
  return "";
}

int regime_positions(const TradeSettings &s, const std::string &regime) {
  const double f = !s.dynamic_positions ? 1.0 : regime == "bear" ? s.market_factor_bearish : regime == "neutral" ? s.market_factor_neutral : 1.0;
  return static_cast<int>(std::floor(s.max_open_positions * f + 0.5));
}

bool apply_short_trap(const TradeSettings &s, const std::vector<Bar> &day_1m, Ts now, EntryPlan &p, std::string &why) {
  if(!s.short_trap || cal::session_at(now) != cal::Session::Regular) return false;
  const std::vector<Bar> b = finished_5m_regular(day_1m, now);
  if(b.size() < 4) return false;
  const Bar &up = b[b.size() - 2], &back = b.back();
  Px level = 0;
  for(size_t i = 0; i + 2 < b.size(); i++) level = std::max(level, b[i].h);
  if(!(up.h > level && back.c < level && back.c < up.c)) return false;
  const Px sale = tick_round(px(dollars(back.c) * (1 - s.confirm_buy_pad_pct / 100)));
  const Px stop = tick_round(px(dollars(std::max(up.h, back.h)) * (1 + s.confirm_stop_buffer_pct / 100)));
  if(sale <= 0 || stop <= sale) return false;
  const Px target = std::max(tick_round(sale - static_cast<Px>(std::llround(s.short_trap_target_r * static_cast<double>(stop - sale)))), px(0.01));
  if(target >= sale) return false;
  why = "short_trap: the break of " + f2(dollars(level), "%.4g") + " failed";
  p.buy = p.add = sale;
  p.stop = stop;
  p.t1 = p.t2 = target;
  p.source = "short_trap";
  return true;
}

bool apply_entry_price(const TradeSettings &s, Px last, EntryPlan &p, std::string &why) {
  if(s.entry_price_mode != "last" || last <= 0) return false;
  const Px b = px(dollars(last) * (1 + s.entry_last_pad_pct / 100));
  if(b <= p.stop || b == p.buy) return false;
  why = "entry_price_mode last: buy " + f2(dollars(b), "%.4f") + " (plan " + f2(dollars(p.buy), "%.4f") + ")";
  p.buy = b;
  return true;
}

}  // namespace osa
