# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The technical entry checks (osa.cores.tech_checks, the engine's test_tech_checks): the maths against
hand-computed values, the timeframes' bars, the seven readings and the up rule, the choices, the named checks, the
settings, the tech-bars file's path, and entry_price_mode. Synthetic bars only."""
import math
import unittest

from osa.calendar import market as cal
from osa.core.types import Bar, px
from osa.cores import tech_checks as T
from osa.cores.switches import apply_entry_price
from osa.settings.settings import TradeSettings, load_core_config
from osa.settings.tech_names import tech_bars_path, valid_check_name
from osa.trading.executor import EntryPlan

DAY = cal.Date(2026, 12, 11)    # a Friday; the day before: Thursday 12/10
PREV = cal.Date(2026, 12, 10)


def et(d, hh, mm):
    return cal.from_et(d, hh * 60 + mm)


def closes_series(c, t0, step, v=1000.0):
    return [T.TBar(t0 + i * step, x, x, x, x, v) for i, x in enumerate(c)]


def near(a, b, eps=1e-9):
    return abs(a - b) <= eps


def inputs(h, now, p=None, day=None, last=float("nan")):
    return T.Inputs(h, day if day is not None else [], now, last, p or T.Params())


class Maths(unittest.TestCase):
    def test_rolling_vwap_by_hand(self):
        s = [T.TBar(0, 9, 10, 8, 9, 100), T.TBar(60, 11, 12, 10, 11, 200), T.TBar(120, 12, 13, 11, 12, 100)]
        self.assertTrue(near(T.vwap_n(s, 3), 10.75))
        self.assertTrue(near(T.vwap_n(s, 2), 3400.0 / 300))
        self.assertTrue(near(T.vwap_n(s, 1), 12))
        self.assertTrue(math.isnan(T.vwap_n(s, 4)))
        self.assertTrue(math.isnan(T.vwap_n([T.TBar(0, 1, 1, 1, 1, 0)], 1)))

    def test_stoch_rsi_by_hand(self):
        p = T.Params(srsi_rsi=3, srsi_stoch=3, srsi_k=2, srsi_d=2)
        c = [10, 11, 10.5, 11.5, 12, 11, 11.5, 12.5, 13, 12.5, 12]
        k, d = T.stoch_rsi(closes_series(c, 0, 60), p)
        self.assertTrue(near(k, 0.0) and near(d, 25.0))
        k, d = T.stoch_rsi(closes_series(c[:9], 0, 60), p)
        self.assertTrue(near(k, 100.0) and near(d, 82.2984457545364))
        k, d = T.stoch_rsi(closes_series(c[:7], 0, 60), p)
        self.assertTrue(near(k, 14.596891509072805) and near(d, 32.2984457545364))
        k, d = T.stoch_rsi(closes_series(c[:6], 0, 60), p)
        self.assertTrue(near(k, 50.0))
        self.assertTrue(math.isnan(d))
        h = T.History(m5=closes_series(c, et(PREV, 10, 0), 300))
        self.assertEqual(T.check("stochrsi_k_over_d:5m", inputs(h, et(DAY, 9, 0), p))[0], T.NO)
        h.m5 = h.m5[:9]
        self.assertEqual(T.check("stochrsi_k_over_d:5m", inputs(h, et(DAY, 9, 0), p))[0], T.YES)

    def test_rsi_and_ema_match_the_hold_indicators(self):
        self.assertTrue(near(T.rsi(closes_series([10, 11, 10.5, 11.5], 0, 60), 3), 87.5))
        self.assertTrue(math.isnan(T.rsi(closes_series([10, 11, 10.5], 0, 60), 3)))
        self.assertTrue(near(T.rsi(closes_series([10, 11, 10.5, 11.5, 12], 0, 60), 3), 90.2439024390244))
        self.assertTrue(near(T.rsi(closes_series([10, 11, 12, 13], 0, 60), 3), 100))
        self.assertTrue(near(T.ema(closes_series([10, 11, 12], 0, 60), 3), 11.25))
        self.assertTrue(near(T.sma(closes_series([10, 11, 12], 0, 60), 2), 11.5))
        self.assertTrue(math.isnan(T.sma(closes_series([10], 0, 60), 2)))


class Series(unittest.TestCase):
    def test_series_cut_by_the_clock(self):
        h = T.History(m5=closes_series([1, 2], et(PREV, 19, 50), 300),
                      h1=[T.TBar(et(PREV, 8, 0), 1, 3, 1, 2, 10), T.TBar(et(PREV, 9, 0), 2, 5, 2, 4, 20),
                          T.TBar(et(PREV, 12, 0), 4, 4, 3, 3, 5)],
                      d1=[T.TBar(et(PREV, 9, 30), 1, 2, 1, 2, 100)])
        day = [Bar(cal.from_et(DAY, m), px(1), px(m - 550), px(0.5), px(m - 560), 100) for m in range(568, 577)]
        now = et(DAY, 9, 37)
        s5 = T.series(h, day, now, T.M5)
        self.assertEqual(len(s5), 5)
        self.assertEqual(s5[2].t, et(DAY, 9, 25))
        self.assertTrue(near(s5[2].c, 9))
        self.assertTrue(near(s5[3].v, 500))
        self.assertTrue(near(s5[4].c, 16))
        self.assertTrue(near(s5[4].h, 26))
        s4 = T.series(h, day, now, T.H4)
        self.assertEqual(len(s4), 3)
        self.assertTrue(near(s4[0].h, 5) and near(s4[0].c, 4) and near(s4[0].v, 30))
        self.assertTrue(near(s4[2].c, 16))
        sd = T.series(h, day, now, T.D1)
        self.assertEqual(len(sd), 2)
        self.assertTrue(near(sd[1].o, 1) and near(sd[1].v, 700))
        self.assertEqual(len(T.series(h, day, et(DAY, 9, 29), T.D1)), 1)
        self.assertEqual(len(T.series(h, day, et(DAY, 9, 30), T.M1)), 3)

    def test_readings_minimum_bars_and_the_up_rule(self):
        c = [10 + 0.1 * i for i in range(17)]
        r = T.readings(closes_series(c, 0, 60), float("nan"))
        self.assertEqual(r.r[T.EMA9], T.UNKNOWN)
        self.assertEqual(r.r[T.RSI50], T.YES)
        self.assertEqual(r.r[T.SAR_UP], T.YES)
        self.assertEqual(r.r[T.MACD_UP], T.UNKNOWN)
        self.assertEqual(r.known(), 2)
        self.assertFalse(r.tf_up())
        c.append(11.7)
        r = T.readings(closes_series(c, 0, 60), 11.8)
        self.assertEqual(r.r[T.EMA9], T.YES)
        self.assertEqual(r.known(), 3)
        c += [11.8 + 0.1 * i for i in range(40)]
        r = T.readings(closes_series(c, 0, 60), float("nan"))
        self.assertEqual((r.known(), r.up()), (6, 6))
        self.assertTrue(r.tf_up())
        x = T.Readings()
        x.r[T.SMA50] = x.r[T.EMA9] = T.YES
        x.r[T.EMA20] = x.r[T.RSI50] = T.NO
        self.assertFalse(x.tf_up())
        x.r[T.SAR_UP] = T.YES
        self.assertTrue(x.tf_up())


TURN = [20 - 0.1 * i for i in range(40)] + [16.2 + 0.4 * i for i in range(6)]


class Checks(unittest.TestCase):
    def test_macd_breakout_within_the_last_bars(self):
        p = T.Params()
        full = closes_series(TURN, et(PREV, 10, 0), 300)
        line, sig = T.macd(full, p)
        cross = next(i for i in range(35, len(TURN)) if line[i] > sig[i] and not (line[i - 1] > sig[i - 1]))

        def run(n, name):
            return T.check(name, inputs(T.History(m5=full[:n]), et(DAY, 9, 0), p))
        self.assertEqual(run(cross, "macd_breakout:5m")[0], T.NO)
        self.assertEqual(run(cross + 1, "macd_breakout:5m"), (T.YES, "crossed 0 bars ago"))
        if cross + 3 <= len(TURN) and line[cross + 2] > sig[cross + 2]:
            self.assertEqual(run(cross + 3, "macd_breakout:5m")[0], T.YES)
        if cross + 4 <= len(TURN) and line[cross + 3] > sig[cross + 3]:
            self.assertEqual(run(cross + 4, "macd_breakout:5m")[0], T.NO)
        self.assertEqual(run(cross + 1, "macd_breakout_ema:5m")[0], T.NO)
        self.assertEqual(run(30, "macd_breakout:5m")[0], T.UNKNOWN)

    def test_chart_1m_setup_passes_and_fails(self):
        def hist(n):
            h = T.History()
            for i in range(n):
                c = 10 + 0.02 * i + 0.05 * math.sin(i * 0.7)
                h.m1.append(T.TBar(et(PREV, 15, 0) + 60 * i, c, c + 0.01, c - 0.01, c, 1000))
            return h
        now = et(DAY, 4, 0)
        h48 = hist(48)
        inp = inputs(h48, now)
        k, d = T.stoch_rsi(inp.at(T.M1), inp.p)
        self.assertTrue(near(k, 75.42, 0.01) and near(d, 55.27, 0.01))
        for name in ("macd:1m", "ma_cross:ema:1m:9:20", "sar:1m", "vwap_n_above:1m:14", "stochrsi_k_over_d:1m"):
            self.assertEqual(T.check(name, inp)[0], T.YES, name)
        self.assertEqual(T.check("chart_1m_setup", inp), (T.YES, "every part"))
        s = TradeSettings(tech_checks=["chart_1m_setup"])
        self.assertEqual(T.tech_entry_reason(s, "", h48, [], 0, now), "")
        h52 = hist(52)
        in52 = inputs(h52, now)
        k, d = T.stoch_rsi(in52.at(T.M1), in52.p)
        self.assertTrue(near(k, 23.31, 0.01) and near(d, 53.10, 0.01))
        self.assertEqual(T.check("stochrsi_k_over_d:1m", in52)[0], T.NO)
        t, why = T.check("chart_1m_setup", in52)
        self.assertEqual(t, T.NO)
        self.assertTrue(why.startswith("MACD over its signal: no"))
        self.assertTrue(T.tech_entry_reason(s, "", h52, [], 0, now).startswith("tech_checks chart_1m_setup: no"))
        self.assertEqual(T.check("vwap_n_above:1m:14", inputs(h48, now, last=10.5))[0], T.NO)
        self.assertEqual(T.check("stochrsi_k_over_d:1m", inputs(hist(30), now))[0], T.UNKNOWN)
        self.assertNotEqual(T.check("stochrsi_k_over_d:1m", inputs(hist(31), now))[0], T.UNKNOWN)

    def test_any_of_the_breakouts(self):
        p = T.Params(breakout_bars=5)
        any_ = "any:macd_breakout_ema:5m|macd_breakout_ema:15m"
        self.assertTrue(valid_check_name(any_))

        def run(n5, n15):
            h = T.History(m5=closes_series(TURN[:n5], et(PREV, 10, 0), 300),
                          m15=closes_series(TURN[:n15], et(PREV, 8, 0), 900))
            return T.check(any_, inputs(h, et(DAY, 3, 0), p))
        t, why = run(46, 41)
        self.assertEqual(t, T.YES)
        self.assertTrue(why.startswith("macd_breakout_ema:5m"))
        t, why = run(41, 46)
        self.assertEqual(t, T.YES)
        self.assertTrue(why.startswith("macd_breakout_ema:15m"))
        self.assertEqual(run(41, 41)[0], T.NO)
        self.assertEqual(run(41, 30)[0], T.UNKNOWN)
        s = TradeSettings(tech_checks=[any_], tech_breakout_bars=5)
        h1 = T.History(m5=closes_series(TURN, et(PREV, 10, 0), 300),
                       m15=closes_series(TURN[:41], et(PREV, 8, 0), 900))
        h2 = T.History(m5=h1.m15, m15=h1.m15)
        self.assertEqual(T.tech_entry_reason(s, "", h1, [], px(18.2), et(DAY, 3, 0)), "")
        self.assertTrue(T.tech_entry_reason(s, "", h2, [], px(16.2), et(DAY, 3, 0)).startswith("tech_checks any:"))

    def test_check_names(self):
        for n in ("chart_1m_setup", "sma50:1d", "sar:4h", "up:15m", "ma_above:ema:5m:9", "ma_cross:sma:1d:50:200",
                  "rsi_range:1m", "macd_breakout:5m", "macd_breakout_ema:15m", "stochrsi_k_over_d:1m",
                  "vwap_n_above:1m:14", "any:up:5m|up:15m|chart_1m_setup"):
            self.assertTrue(valid_check_name(n), n)
        for n in ("any:up:5m", "any:up:5m|bad:1m", "any:up:5m|any:up:1d|up:4h", "any:", "any:|up:5m", "",
                  "chart_5m_setup", "sma50:2m", "ma_above:wma:5m:9", "ma_above:ema:5m:0", "ma_above:ema:5m:301",
                  "vwap_n_above:1m", "macd_breakout", "up:1d:x", "ma_cross:sma:1d:50"):
            self.assertFalse(valid_check_name(n), n)
        self.assertEqual(T.check("nonsense:5m", T.Inputs())[0], T.UNKNOWN)


class SettingsAndChoices(unittest.TestCase):
    def test_settings_load_and_refuse(self):
        j = {"name": "t", "model": "sip_rules",
             "settings": {"tech_entry_choice": 3, "tech_entry_news": True,
                          "tech_checks": ["macd_breakout:5m", "chart_1m_setup"], "tech_vwap_bars": 20,
                          "entry_price_mode": "last", "entry_last_pad_pct": 0.2}}
        c, e = load_core_config(j)
        self.assertTrue(c is not None, e)
        t = c.trade
        self.assertEqual((t.tech_entry_choice, t.tech_entry_news, len(t.tech_checks), t.tech_vwap_bars),
                         (3, True, 2, 20))
        self.assertEqual(t.entry_price_mode, "last")
        self.assertEqual(t.tech_entry_news_max_age_hours, 4.0)
        self.assertTrue(T.tech_entry_on(t))
        off = TradeSettings()
        self.assertFalse(T.tech_entry_on(off))
        self.assertEqual(off.entry_price_mode, "plan")
        self.assertEqual(off.adv20_source, "feed_then_store")
        for bad in ({"tech_entry_choice": 6}, {"tech_checks": ["bad:5m"]}, {"tech_checks": "macd_breakout:5m"},
                    {"entry_price_mode": "market"}, {"tech_entry_news_max_age_hours": 100},
                    {"adv20_source": "store_only"}):
            c, e = load_core_config({"name": "t", "model": "sip_rules", "settings": bad})
            self.assertTrue(c is None, bad)

    def test_choices_and_news(self):
        up, down = T.History(), T.History()
        for i in range(80):
            d = cal.civil_from_days(cal.days_from_civil(PREV) - 80 + i)
            a, b = 10 + 0.1 * i, 20 - 0.1 * i
            up.d1.append(T.TBar(cal.from_et(d, 570), a, a, a, a, 1e6))
            down.d1.append(T.TBar(cal.from_et(d, 570), b, b, b, b, 1e6))
            for k in range(4):
                up.h1.append(T.TBar(cal.from_et(d, 480 + 60 * k), a, a, a, a, 1e5))
                down.h1.append(T.TBar(cal.from_et(d, 480 + 60 * k), b, b, b, b, 1e5))
        s = TradeSettings(tech_entry_choice=2)
        now = et(DAY, 9, 0)
        R = T.tech_entry_reason
        self.assertEqual(R(s, "", up, [], px(17.95), now), "")
        w = R(s, "", down, [], px(12.05), now)
        self.assertTrue(w.startswith("tech_entry_choice 2:"))
        self.assertIn("1d 0/", w)
        self.assertEqual(R(s, "", None, [], px(12.05), now), "")
        s.tech_entry_news = True
        self.assertTrue(R(s, "flat", up, [], px(17.95), now).startswith("tech_entry_news"))
        self.assertEqual(R(s, "explode", up, [], px(17.95), now), "")
        self.assertEqual(R(s, "up_lot", up, [], px(17.95), now), "")
        self.assertEqual(R(s, "explode", up, [], px(17.95), now, cal.et_iso(now - 3 * 3600)), "")
        self.assertIn("5 hours old", R(s, "explode", up, [], px(17.95), now, cal.et_iso(now - 5 * 3600)))
        self.assertEqual(R(s, "explode", up, [], px(17.95), now, ""), "")
        s.tech_entry_news_max_age_hours = 6
        self.assertEqual(R(s, "explode", up, [], px(17.95), now, cal.et_iso(now - 5 * 3600)), "")
        s.tech_entry_news_max_age_hours = 0
        self.assertEqual(R(s, "explode", up, [], px(17.95), now, cal.et_iso(now - 30 * 3600)), "")
        s.tech_entry_news_max_age_hours = 4
        s.tech_entry_choice = 0
        s.tech_entry_news = False
        self.assertEqual(R(s, "", down, [], px(1), now), "")
        s.tech_checks = ["up:1d"]
        self.assertTrue(R(s, "", down, [], px(12.05), now).startswith("tech_checks up:1d: no"))

    def test_choice_5_momentum(self):
        h = T.History(m5=closes_series([10.0] * 30, et(PREV, 17, 0), 300))
        day = [Bar(cal.from_et(DAY, m), px(10), px(10), px(10), px(10), 100) for m in range(240, 310)]
        for m in range(310, 315):
            v = px(10 + 0.08 * (m - 309))
            day.append(Bar(cal.from_et(DAY, m), v, v, px(10), v, 1000))
        s = TradeSettings(tech_entry_choice=5)
        now = et(DAY, 5, 15)
        self.assertEqual(T.tech_entry_reason(s, "", h, day, px(10.45), now), "")
        self.assertIn("VWAP", T.tech_entry_reason(s, "", h, day, px(10.0), now))
        s.tech_vol_mult = 20
        self.assertIn("volume", T.tech_entry_reason(s, "", h, day, px(10.45), now))

    def test_entry_price_mode(self):
        s = TradeSettings()
        p = EntryPlan(buy=px(5.00), stop=px(4.80))
        self.assertEqual(apply_entry_price(s, px(5.20), p), "")
        self.assertEqual(p.buy, px(5.00))
        s.entry_price_mode = "last"
        self.assertTrue(apply_entry_price(s, px(5.20), p))
        self.assertEqual(p.buy, px(5.2052))
        p.buy = px(5.00)
        self.assertEqual(apply_entry_price(s, px(4.70), p), "")
        self.assertEqual(p.buy, px(5.00))

    def test_tech_bars_round_trip_and_path(self):
        h = T.History(m1=closes_series([1 + i for i in range(5)], et(PREV, 10, 0), 60),
                      d1=[T.TBar(et(PREV, 9, 30), 7, 7, 7, 7, 10)])
        j = T.history_to_json(h)
        self.assertEqual(T.history_to_json(T.history_from_json(j)), j)
        self.assertEqual(len(T.history_from_json(j).m1), 5)
        self.assertEqual(tech_bars_path("/prod_root", "2026-12-11", "QZAA"), "/prod_root/market/tech_bars/2026-12-11/QZAA.json")



# ---------------- momentum_fade_block (a manual switch, docs/manual_switches.md) ----------------
# The fade day: 30 flat 5 minute bars at 10.00 the day before, then the day's 1 minute bars, one price a 5 minute
# bucket: 09:30-09:54 10.00, 09:55 10.50, 10:00 11.00, 10:05 11.50, 10:10 12.00, 10:15 12.50 (the top), 10:20 12.20,
# 10:25 11.90, 10:30 11.60, 10:35-10:59 11.30. The hour to 10:40 moved 25% (10.00 -> 12.50). The 5 minute MACD
# (12, 26, 9) histogram at the buckets 10:15 .. 10:35: 0.2017, 0.2601, 0.2622, 0.2285, 0.1735, 0.1076; 10:40 0.0573,
# 10:45 0.0192, 10:50 -0.0092. So from 10:40 (the 10:35 bar finished) it is down 3 bars in a row; at 10:38 only 2
FADE_MIN = (570, 595, 600, 605, 610, 615, 620, 625, 630, 635, 660)
FADE_PX = (10.00, 10.50, 11.00, 11.50, 12.00, 12.50, 12.20, 11.90, 11.60, 11.30)


def fade_history():
    return T.History(m5=closes_series([10.0] * 30, et(PREV, 17, 0), 300))


def fade_day():
    day = []
    for k in range(len(FADE_MIN) - 1):
        for m in range(FADE_MIN[k], FADE_MIN[k + 1]):
            day.append(Bar(cal.from_et(DAY, m), px(FADE_PX[k]), px(FADE_PX[k]), px(FADE_PX[k]), px(FADE_PX[k]), 1000))
    return day


class MomentumFade(unittest.TestCase):
    def test_momentum_fade_block_off_and_on(self):
        # the old OSA plan_rules.h momentum_fade: off: never; on: after a 15% move in the hour, the histogram down 3
        # finished bars in a row (or the MACD under its signal after being over it in the hour) holds the entry
        h, day = fade_history(), fade_day()
        s = TradeSettings()
        self.assertFalse(s.momentum_fade_block)   # off by default
        self.assertFalse(T.tech_bars_wanted(s))
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 41)), "")   # off: no check
        s.momentum_fade_block = True
        self.assertTrue(T.tech_bars_wanted(s))   # its history is read like the technical checks'
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 41)),
                         "momentum_fade_block: up 25% in the hour, the 5m MACD histogram down 3 bars")
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 38)), "")   # 2 bars down, MACD over signal
        s.momentum_fade_move_pct = 30   # a 25% move is not enough
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 41)), "")
        s.momentum_fade_move_pct = 15
        s.momentum_fade_decline_bars = 4   # 4 in a row: not at 10:41 (10:20 was over 10:15), yes at 10:45
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 41)), "")
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 10, 45)),
                         "momentum_fade_block: up 25% in the hour, the 5m MACD histogram down 4 bars")
        # 11:00: the hour (10:00-10:55) moved 13.6% and the MACD is under its signal after being over it
        s.momentum_fade_decline_bars = 11
        s.momentum_fade_move_pct = 10
        self.assertEqual(T.momentum_fade_reason(s, h, day, et(DAY, 11, 0)),
                         "momentum_fade_block: up 14% in the hour, the 5m MACD crossed under its signal")
        # fewer than 30 finished 5 minute bars (no history: the day's 14): no check
        s.momentum_fade_decline_bars = 3
        s.momentum_fade_move_pct = 15
        self.assertEqual(T.momentum_fade_reason(s, None, day, et(DAY, 10, 41)), "")

    def test_momentum_fade_block_settings(self):
        c, e = load_core_config({"name": "t", "model": "sip_rules", "settings": {}})
        self.assertEqual(e, [])
        self.assertEqual((c.trade.momentum_fade_block, c.trade.momentum_fade_move_pct,
                          c.trade.momentum_fade_decline_bars), (False, 15.0, 3))
        c, e = load_core_config({"name": "t", "model": "sip_rules",
                                 "settings": {"momentum_fade_block": True, "momentum_fade_move_pct": 20,
                                              "momentum_fade_decline_bars": 4}})
        self.assertEqual(e, [])
        self.assertEqual((c.trade.momentum_fade_block, c.trade.momentum_fade_move_pct,
                          c.trade.momentum_fade_decline_bars), (True, 20.0, 4))
        for bad in ({"momentum_fade_block": "on"}, {"momentum_fade_move_pct": 0}, {"momentum_fade_decline_bars": 12},
                    {"momentum_fade_decline_bars": 0}):
            x, ee = load_core_config({"name": "t", "model": "sip_rules", "settings": bad})
            self.assertIsNone(x, bad)

    def test_momentum_fade_block_holds_the_buy(self):
        # QZFA's row at 10:41, buy 11.30 stop 10.85. Off: bought at once (the 10:42 bar trades at 11.30). On: the row
        # waits on the fade (a momentum_fade_block decision) every minute to 10:59, where the bars end: nothing bought
        from osa.core.json_io import read_jsonl
        from osa.cores.regime import daily_stats_from_json
        from osa.cores.runner import run_day
        from osa.cores.sip_rules import SipRulesStrategy
        from osa.settings.settings import CoreConfig
        from . import scen

        def run(on, name):
            src = scen.Source()
            src.row(10, 41, 0, "QZFA", 11.30, 10.85, 12.40, 12.80)
            for k in range(len(FADE_MIN) - 1):
                src.flat("QZFA", FADE_MIN[k], FADE_MIN[k + 1] - 1, FADE_PX[k])
            c = CoreConfig(name="fade")
            c.trade.momentum_fade_block = on
            st = SipRulesStrategy(None, daily_stats_from_json(src.daily_info(scen.day())))
            st.add_tech("QZFA", T.history_to_json(fade_history()))
            out = scen.scratch(name)
            run_day(c, src, scen.day(), out, "", st)
            buys = [f for f in scen.fills(out) if f.startswith("BUY")]
            waits = sum(1 for x in read_jsonl(out + "/decisions.jsonl")[0]
                        if isinstance(x, dict) and x.get("result") == "waiting"
                        and str(x.get("why", "")).startswith("momentum_fade_block: up 25%"))
            return len(buys), waits
        off, on = run(False, "fade_day_off"), run(True, "fade_day_on")
        self.assertEqual(off, (1, 0))
        self.assertEqual(on[0], 0)
        self.assertGreaterEqual(on[1], 1)


if __name__ == "__main__":
    unittest.main()
