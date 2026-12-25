# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The core switches the kept rules cores can turn on, one rule each. Pure functions of the plan row, the day's 1
minute bars so far and the core's settings; SipRulesStrategy calls them before the executor. Each is off at its
default, and an input that is not there (no ATR, no previous close, no bars yet) never refuses an entry.

  stop_tiers      the stop to its tier by the ticker's ATR % (under 6: the first, under 15: the second, else the last)
  target_mode     "realistic" targets from the chart (resistance / session high, else half and a full daily ATR)
  confirm_entry   a row that ran confirm_min_run_pct over its buy is bought only on a confirmation break
  big_day_gain    no entry while the day's high is far over the previous close and the price is near that high
  entry filters   old_osa's trend, VWAP, toxicity and ETF rules, made simple (A489, entry_filter_reason)
  halts, outside regular hours, themes, weak market, short trap (A493): halt_reason, apply_extended_rules,
                  regime_positions, apply_short_trap; all off but halt_cancel
  entry price     entry_price_mode last: the buy at the last price plus a pad (apply_entry_price)
  sub1 volume     a row priced under $1 needs sub1_min_dollar_volume of dollar volume in the current session
  adv20           min_avg_dollar_volume_20d: no long entry in a stock whose 20-day mean dollar volume is under it
"""
import enum
import math
from dataclasses import dataclass

from osa.calendar import market as cal
from osa.core.types import Bar, Dir, _llround, dollars, px, tick_round


def finished_5m_regular(day_1m, now):
    """The day's regular-session 5 minute bars finished by now (US Eastern buckets 09:30 to the close)."""
    out = []
    if not day_1m:
        return out
    d = cal.to_et(now).date
    close = cal.close_minute(d)   # A276: 13:00 on a half day
    cur = -1
    for b in day_1m:
        et = cal.to_et(b.t)
        if et.date != d or et.minute < 570 or et.minute >= close:
            continue
        k = et.minute // 5
        if cal.from_et(d, k * 5 + 5) > now:
            break
        if k != cur:
            out.append(Bar(cal.from_et(d, k * 5), b.o, b.h, b.l, b.c, b.v))
            cur = k
        else:
            o = out[-1]
            o.h = max(o.h, b.h)
            o.l = min(o.l, b.l)
            o.c = b.c
            o.v += b.v
    return out


def apply_stop_tier(s, row, p):
    """The stop moved to its tier: why, or "" when the rule does not apply (p unchanged)."""
    if not s.stop_tiers or p.buy <= 0 or not math.isfinite(row.atr_pct):
        return ""
    tiers = sorted(s.stop_tiers)
    # A188: the SIP plan writes ATR_Pct as a fraction (0.1684 = 16.8 %); the tiers are in percent. A value at or
    # under 1 is a fraction (a daily ATR over 100 % of the price is not a real row)
    a = row.atr_pct
    if 0 < a <= 1:
        a *= 100
    k = 0 if a < 6 else (min(1, len(tiers) - 1) if a < 15 else len(tiers) - 1)
    tier = tiers[k]
    stop = tick_round(px(dollars(p.buy) * (1 - tier / 100.0)))
    if stop <= 0 or stop >= p.buy:
        return ""
    why = "stop_tiers: %g%% (ATR %.1f%%): stop %.4g -> %.4g" % (tier, a, dollars(p.stop), dollars(stop))
    p.stop = stop
    return why


def apply_realistic_target(s, row, p):
    """target_mode realistic: the targets from the chart; why, or "" when the rule does not apply."""
    if s.target_mode != "realistic" or p.buy <= 0:
        return ""
    b = dollars(p.buy)
    lv = sorted(x for x in (row.resistance, row.session_high) if math.isfinite(x) and x > b * 1.01)
    if lv:
        t1 = lv[0]
        t2 = lv[1] if len(lv) > 1 else t1 + (t1 - b)
        basis = "the nearest resistance / session high"
    elif math.isfinite(row.atr14) and row.atr14 > 0:
        t1, t2 = b + row.atr14 / 2, b + row.atr14
        basis = "half a daily ATR"
    else:
        return ""
    n1, n2 = tick_round(px(t1)), tick_round(px(t2))
    if n1 <= p.buy:
        return ""
    why = "target_mode realistic (%s): target 1 %.4g -> %.4g, target 2 %.4g -> %.4g" % (
        basis, dollars(p.t1), dollars(n1), dollars(p.t2), dollars(n2))
    p.t1 = n1
    p.t2 = max(n1, n2)
    return why


class Confirm(enum.Enum):
    NotApplicable = "not_applicable"
    Wait = "wait"
    Enter = "enter"


def confirm_entry(s, day_1m, now, p):
    """(Confirm, why). Enter: p has the confirmation levels; Wait: why says what is missing."""
    if not s.confirm_entry or p.buy <= 0:
        return Confirm.NotApplicable, ""
    if cal.session_at(now) != cal.Session.Regular:
        return Confirm.NotApplicable, ""
    t = cal.to_et(now).minute
    if not (s.regular_entry_not_before <= t < s.confirm_until):
        return Confirm.NotApplicable, ""
    sess = finished_5m_regular(day_1m, now)
    if not sess:
        return Confirm.NotApplicable, ""
    if dollars(sess[-1].c) < dollars(p.buy) * (1 + s.confirm_min_run_pct / 100.0):
        return Confirm.NotApplicable, ""
    n = len(sess)
    if n < 4:
        return Confirm.Wait, "confirm: not enough bars this session"
    k, q = n - 1, n - 2
    if not (sess[q].c < sess[q].o):
        return Confirm.Wait, "confirm: no pullback bar before the last one"
    level = sess[q].h
    if not (sess[k].h > level and sess[k].c > level):
        return Confirm.Wait, "confirm: no close over the pullback high %.4g" % dollars(level)
    vsum = tpv = 0.0
    for b in sess:
        vsum += float(b.v)
        tpv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * float(b.v)
    have_vwap = vsum > 0
    vwap = tpv / vsum if have_vwap else 0
    if s.confirm_vwap and (not have_vwap or not (dollars(sess[k].c) > vwap)):
        return Confirm.Wait, "confirm: the break is not over the VWAP"
    prior = 0.0
    for i in range(k):
        prior += float(sess[i].v)
    if not have_vwap or float(sess[k].v) < prior / float(k):
        return Confirm.Wait, "confirm: the break bar has under the average volume"
    c = dollars(sess[k].c)
    buy = tick_round(px(c * (1 + s.confirm_buy_pad_pct / 100.0)))
    stop = tick_round(px(dollars(min(sess[q].l, sess[k].l)) * (1 - s.confirm_stop_buffer_pct / 100.0)))
    risk = buy - stop
    t1 = t2 = buy
    if risk > 0:
        need = tick_round(buy + _llround(s.confirm_target_r * float(risk)))
        t1 = p.t1 if p.t1 >= need else need
        t2 = t1 + risk
    why = "confirmation break over %.4g: buy %.4g, stop %.4g, target 1 %.4g" % (
        dollars(level), dollars(buy), dollars(stop), dollars(t1))
    p.buy, p.add, p.stop, p.t1, p.t2, p.source = buy, buy, stop, t1, t2, "confirm_break"
    return Confirm.Enter, why


def big_day_gain_reason(s, day_1m, last, prior_close):
    """"" or why the entry waits (prior_close <= 0: not known, no check)."""
    if s.big_day_gain_pct <= 0 or not (prior_close > 0):
        return ""
    high = close = 0
    for b in day_1m:
        if cal.to_et(b.t).minute < 240:
            continue
        high = max(high, b.h)
        close = b.c
    if high <= 0:
        return ""
    price = dollars(last if last > 0 else close)
    hi = max(dollars(high), price)
    gain = (hi / prior_close - 1) * 100
    if gain <= s.big_day_gain_pct:
        return ""
    off = (1 - price / hi) * 100
    if off >= s.big_day_gain_pullback_pct:
        return ""
    return ("big day gain: high %.4g is +%.0f%% over the previous close %.4g, the price %.4g only %.1f%% under it "
            "(big_day_gain_pullback_pct %g)" % (hi, gain, prior_close, price, off, s.big_day_gain_pullback_pct))


def sub1_volume_reason(s, row, day_1m, now):
    """"" or why the entry waits (row price = Reference_Price, else Close)."""
    if s.sub1_min_dollar_volume <= 0:
        return ""
    price = row.reference_price
    if not math.isfinite(price) or price <= 0 or price >= 1:
        return ""
    ses = cal.session_at(now)
    if ses == cal.Session.Closed:
        return ""
    d = cal.to_et(now).date
    close = cal.close_minute(d)   # A276: the day's close (13:00 on a half day)
    vol = 0.0
    for b in day_1m:
        et = cal.to_et(b.t)
        if et.date != d or cal.from_et(d, et.minute // 5 * 5 + 5) > now:
            continue
        if ses == cal.Session.Pre:
            inside = et.minute < 570
        elif ses == cal.Session.Post:
            inside = et.minute >= close
        else:
            inside = 570 <= et.minute < close
        if inside:
            vol += float(b.v)
    if vol <= 0:
        return ""
    if vol * price >= s.sub1_min_dollar_volume:
        return ""
    return "under $1: session $ volume %.0f under %.0f" % (vol * price, s.sub1_min_dollar_volume)


def min_adv20_reason(s, row, adv20):
    """min_avg_dollar_volume_20d: "" or why a long entry is not taken (adv20 0: not known, allowed); a short row is
    never checked."""
    if not (s.min_avg_dollar_volume_20d > 0) or row.side != Dir.Long or not (adv20 > 0):
        return ""
    if adv20 >= s.min_avg_dollar_volume_20d:
        return ""
    return "20-day average $ volume %.0f under min_avg_dollar_volume_20d %.0f" % (adv20, s.min_avg_dollar_volume_20d)


def _frame_closes(day_1m, minutes, now):
    """The closes of the day's finished bars of `minutes`, from 04:00."""
    out = []
    d = cal.to_et(now).date
    cur = -1
    for b in day_1m:
        et = cal.to_et(b.t)
        if et.date != d or et.minute < 240:
            continue
        k = et.minute // minutes
        if cal.from_et(d, (k + 1) * minutes) > now:
            break
        if k != cur:
            out.append(0.0)
        cur = k
        out[-1] = dollars(b.c)
    return out


def _row(row, k, default):
    return getattr(row, k, default)


def entry_filter_reason(s, row, day_1m, last, now):
    """A489: old_osa's entry filters of a long row, all off by default: "" or why the entry waits."""
    sym = row.symbol
    if sym in s.etf_deny:
        return "etf_deny: " + sym + " is on the list"
    if _row(row, "fund", False) and s.etf_allow and sym not in s.etf_allow:
        return "etf_allow: the fund " + sym + " is not on the list"
    tox = _row(row, "toxicity", float("nan"))
    if s.toxicity_limit > 0 and math.isfinite(tox) and tox >= s.toxicity_limit:
        tw = _row(row, "toxicity_why", "")
        return "toxicity_limit: %g of %g" % (tox, s.toxicity_limit) + (" (" + tw + ")" if tw else "")
    if s.trend_bear_frames > 0:
        down = []
        for m in (5, 15, 30, 60):
            c = _frame_closes(day_1m, m, now)
            if len(c) < 3:
                continue
            k = min(9, len(c))
            acc = 0.0
            for x in c[len(c) - k:]:
                acc += x
            if c[-1] >= acc / k - 1e-9:
                continue
            down.append(str(m))
        if len(down) >= s.trend_bear_frames:
            return "trend_bear_frames: the " + ", ".join(down) + " minute charts point down"
    if s.vwap_max_over_pct > 0:
        ses = cal.session_at(now - 60)
        d = cal.to_et(now).date
        v = pv = 0.0
        price = dollars(last) if last > 0 else 0.0
        for b in day_1m:
            if cal.to_et(b.t).date != d or cal.session_at(b.t) != ses or b.t + 60 > now:
                continue
            v += float(b.v)
            pv += (dollars(b.h) + dollars(b.l) + dollars(b.c)) / 3.0 * float(b.v)
            if last <= 0:
                price = dollars(b.c)
        if v > 0 and price > 0:
            over = (price / (pv / v) - 1) * 100
            if over > s.vwap_max_over_pct:
                return "vwap_max_over_pct: %.4g is %.1f%% over the VWAP %.4g (at most %g%%)" % (
                    price, over, pv / v, s.vwap_max_over_pct)
    return ""


from osa.store.halts import Halt  # noqa: E402,F401  (A493: the store's halt, read by halt_reason)


def halt_reason(s, h, day_1m, now):
    """A493 halt_cancel, halt_wait_min: "" or why the entry waits. h None or halted 0: no check."""
    if h is None:
        return ""
    halted, resumed = getattr(h, "halted", 0), getattr(h, "resumed", 0)
    if halted <= 0 or halted > now or (not s.halt_cancel and s.halt_wait_min <= 0):
        return ""
    again = resumed if 0 < resumed <= now else 0
    if not again:   # no resume time, or a later one: a bar that began after the minute of the halt shows it trades
        for b in day_1m:
            if b.t >= halted + 60:
                again = b.t
                break
    if not again:
        return "halted since " + cal.et_iso(halted)[11:19]
    if s.halt_wait_min > 0 and now - again < s.halt_wait_min * 60:
        return "halt_wait_min: trading again since " + cal.et_iso(again)[11:19]
    return ""


def apply_extended_rules(s, row, now, p):
    """A493, outside the regular session only: the stop widened to ext_min_stop_pct / ext_stop_atr_mult (p.stop
    changed), then p.gap_risk from ext_gap_risk_pct. (wait_why, applied): wait_why "" or why the entry waits
    (ext_min_reward_risk); applied says what changed."""
    applied = ""
    if cal.session_at(now) == cal.Session.Regular or p.buy <= 0 or p.stop <= 0 or p.stop >= p.buy:
        return "", applied
    buy = dollars(p.buy)
    ref = row.reference_price
    price = ref if math.isfinite(ref) and ref > 0 else buy
    need = s.ext_min_stop_pct
    if s.ext_stop_atr_mult > 0 and math.isfinite(row.atr14) and row.atr14 > 0:
        need = max(need, s.ext_stop_atr_mult * 100 * row.atr14 / price)
    if 0 < need < 100 and (buy - dollars(p.stop)) / buy * 100 < need - 1e-9:
        wide = tick_round(px(buy * (1 - need / 100)))
        if wide > 0:
            applied = "outside regular hours: stop %.4g -> %.4g" % (dollars(p.stop), dollars(wide))
            p.stop = wide
    rr = float(p.t1 - p.buy) / float(p.buy - p.stop)
    if s.ext_min_reward_risk > 0 and p.t1 > 0 and rr + 1e-9 < s.ext_min_reward_risk:
        return "ext_min_reward_risk: %.2f under %g outside regular hours" % (rr, s.ext_min_reward_risk), applied
    if s.ext_gap_risk_pct > 0:
        p.gap_risk = px(buy * s.ext_gap_risk_pct / 100)
    return "", applied


def regime_positions(s, regime):
    """A493 dynamic_positions: how many positions the day's regime ("bull", "neutral", "bear", else not known)
    allows."""
    if not s.dynamic_positions:
        f = 1.0
    elif regime == "bear":
        f = s.market_factor_bearish
    elif regime == "neutral":
        f = s.market_factor_neutral
    else:
        f = 1.0
    return int(math.floor(s.max_open_positions * f + 0.5))


def apply_short_trap(s, day_1m, now, p):
    """A493 short_trap: the last finished 5 minute bar closed back under the session high the bar before it had
    broken: p gets the levels of a short on that failure. why, or "" (nothing changed)."""
    if not s.short_trap or cal.session_at(now) != cal.Session.Regular:
        return ""
    b = finished_5m_regular(day_1m, now)
    if len(b) < 4:
        return ""
    up, back = b[-2], b[-1]
    level = 0
    for i in range(len(b) - 2):
        level = max(level, b[i].h)
    if not (up.h > level and back.c < level and back.c < up.c):
        return ""
    sale = tick_round(px(dollars(back.c) * (1 - s.confirm_buy_pad_pct / 100)))
    stop = tick_round(px(dollars(max(up.h, back.h)) * (1 + s.confirm_stop_buffer_pct / 100)))
    if sale <= 0 or stop <= sale:
        return ""
    target = max(tick_round(sale - _llround(s.short_trap_target_r * float(stop - sale))), px(0.01))
    if target >= sale:
        return ""
    p.buy = p.add = sale
    p.stop = stop
    p.t1 = p.t2 = target
    p.source = "short_trap"
    return "short_trap: the break of %.4g failed" % dollars(level)


def apply_entry_price(s, last, p):
    """entry_price_mode last: a long entry's buy at the last price plus entry_last_pad_pct % in place of the plan's
    dip price (kept when it would not be over the stop). why, or "" when the buy did not move."""
    if s.entry_price_mode != "last" or last <= 0:
        return ""
    b = px(dollars(last) * (1 + s.entry_last_pad_pct / 100))
    if b <= p.stop or b == p.buy:
        return ""
    why = "entry_price_mode last: buy %.4f (plan %.4f)" % (dollars(b), dollars(p.buy))
    p.buy = b
    return why
