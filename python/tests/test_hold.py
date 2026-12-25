# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The TAM / FAM hold cores: hand-computed multi-day books on daily and 5-minute bars (entry, hold across days and a
weekend, target, break-even stop, stop, time stop, max hold, FAM's weekly close), the money gate, persistence across
days and restarts (book.json, the rebuild from steps.jsonl), the reload-each-cycle config rule, and the engine's plan
book / bar files read as the twin reads them. Every number is worked out by hand in the comments. Synthetic data only."""
import json
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import read_json, read_jsonl, read_text
from osa.core.types import Bar, px
from osa.cores.core_host import CoreHost
from osa.core.json_io import atomic_write
from osa.core.splits import Dividend, Split, load_splits, split_qty
from osa.cores.ai_trader import AiModel, ModelReply, StubModel
from osa.hold.book import HoldBook, HoldPosition, HoldState, hold_check
from osa.hold.manager import HoldManager, HoldManagerOptions, hold_symbols_path
from osa.hold.model import (DAILY_LOW, HoldAi, HoldRules, HoldStep, hold_ai_plans, hold_plan_error,
                            last_trading_day_of_week, make_hold_model, validate_hold_plan)
from osa.hold.plans import FeedBars
from osa.settings.settings import hold_capped
from osa.hold.plans import HoldSource, OsaHoldSource, daily_bar, hold_plan_json, parse_hold_plan
from osa.settings.settings import HoldSettings, is_hold_model, load_core_config, load_core_file

from .scen import REPO, scratch


def D(s):
    return cal.parse_date(s)


def AT(day, hh, mm):
    return cal.from_et(D(day), hh * 60 + mm)


def plan_json(pid, sym, issued, entry_high, stop, targets, entry_by, max_hold, time_stop="", adds=(), score=70):
    """A plan in the engine's plan book shape."""
    return {"id": pid, "model": "tam", "product": sym, "issued": issued, "score": score,
            "entry_low": entry_high * 0.98, "entry_high": entry_high, "entry_by": entry_by, "entry_weight": 0.5,
            "adds": [{"label": "Average down", "price": p, "weight": w, "filled": None} for p, w in adds],
            "stop": stop, "stop_rule": "low",
            "targets": [{"label": "Sell", "price": p, "part": w, "eta": None, "hit": None} for p, w in targets],
            "time_stop": time_stop or None, "max_hold": max_hold, "breakeven_after": 1, "status": "OPEN",
            "closed": None, "close_reason": ""}


class MemSource(HoldSource):
    def __init__(self):
        self.ok = True
        self.list = []
        self.bars = {}   # symbol -> day -> bar
        self.five = {}   # symbol -> day -> bar start -> bar
        self.split_list = []
        self.dividend_list = []

    def dividends(self):
        return list(self.dividend_list)

    def splits(self):
        return list(self.split_list), ""

    def add(self, j):
        p, why = parse_hold_plan(j)
        assert p is not None, why
        for i, y in enumerate(self.list):
            if y.id == p.id:
                self.list[i] = p
                return
        self.list.append(p)

    def bar(self, s, d, o=None, h=None, l=None, c=None):
        if o is None:   # the HoldSource call: (symbol, Date)
            return self.bars.get(s, {}).get(cal.iso(d))
        self.bars.setdefault(s, {})[d] = daily_bar(D(d), o, h, l, c, 100000)
        return None

    def plans(self):
        return (list(self.list), "") if self.ok else (None, "test: no plan book")

    def bar5(self, s, day, hh, mm, o, h, l, c):
        t = cal.from_et(D(day), hh * 60 + mm)
        self.five.setdefault(s, {}).setdefault(day, {})[t] = Bar(t, px(o), px(h), px(l), px(c), 1000)

    def flat5(self, s, day, p):
        """Every bar of the session at one price (then single bars are set over it)."""
        for m in range(570, cal.close_minute(D(day)), 5):
            self.bar5(s, day, m // 60, m % 60, p, p, p, p)

    def bars5(self, s, d, until):
        m = self.five.get(s, {}).get(cal.iso(d))
        if not m:
            return []
        return [m[t] for t in sorted(m) if t + 300 <= until]


def repo_core(name):
    with open(os.path.join(REPO, "cores", name, "core.json")) as f:
        return json.load(f)


def regular_day(j):
    """The days of these tests are laid out in the regular session."""
    j["hold"]["open_at"] = "09:40"   # the AI cores ship 09:30 (A487); the days of these tests are laid out from 09:40
    j["hold"].pop("extended_hours", None)   # ... and in the regular session (A488: the a488 tests turn it on)
    j["hold"]["close_delay_min"] = 40
    if "ai" in j:
        j["ai"].pop("hold_call_times", None)


class World:
    """A data root with one hold core (the repo's core.json, renamed "h"), its manager and a memory source."""

    def __init__(self, n, core_name, edit=None, prompt_dir="", osa="/nonexistent"):
        self.prod_root = scratch(n)
        self.osa = osa   # the engine's data root
        self.src = MemSource()
        self.prompt_dir = prompt_dir
        j = repo_core(core_name)
        j["name"] = "h"
        regular_day(j)
        if edit:
            edit(j)
        self.write(j)
        self.restart()

    def write(self, j):
        os.makedirs(self.prod_root + "/cores/h", exist_ok=True)
        with open(self.prod_root + "/cores/h/core.json", "w") as f:
            f.write(json.dumps(j, indent=2))
        # a new mtime for the host's change check even within one clock tick
        st = os.stat(self.prod_root + "/cores/h/core.json")
        os.utime(self.prod_root + "/cores/h/core.json", ns=(st.st_atime_ns, st.st_mtime_ns + 1000000))

    def config_json(self):
        with open(self.prod_root + "/cores/h/core.json") as f:
            return json.load(f)

    def restart(self):
        """A new manager process: the book is loaded from disk."""
        self.host = CoreHost(self.prod_root, False)
        self.mgr = HoldManager(self.host, HoldManagerOptions(self.prod_root, self.osa, self.prompt_dir))
        self.mgr.set_source("h", self.src)

    def day(self, d):
        """The morning and the evening cycle of a day."""
        self.mgr.cycle(AT(d, 9, 45))
        self.mgr.cycle(AT(d, 16, 45))

    def core(self):
        return self.mgr.cores()["h"]

    def book(self):
        return self.core().book()

    def st(self):
        return self.book().state()

    def equity(self):
        return self.book().equity()

    def journal_recs(self):
        return read_jsonl(self.prod_root + "/cores/h/hold/journal.jsonl")[0]

    def fills(self):
        return ["%s %s %d@%s %s" % (r["time"][:10], r["side"], r["qty"], json.dumps(float(r["price"])), r["leg"])
                for r in self.journal_recs() if r.get("type") == "fill"]

    def journal(self, type_):
        return [r.get("why", json.dumps(r)) for r in self.journal_recs() if r.get("type") == type_]


ISS = "2026-12-07T20:30:00-05:00"   # Monday evening's full run
FAR = "2027-06-01T16:00:00-04:00"


def aaa(src):
    """TAM: AAA, stop 45, targets 55 (1/3), 60 (1/2), 70 (the rest); bars 12/07-12/11."""
    src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(55.00, 1.0 / 3), (60.00, 0.5), (70.00, 1.0)],
                      "2026-12-11T16:00:00-05:00", FAR, "2026-12-31T16:00:00-05:00"))
    src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50)
    src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20)
    src.bar("AAA", "2026-12-09", 51.00, 53.00, 50.50, 52.00)
    src.bar("AAA", "2026-12-10", 53.00, 55.50, 52.80, 55.20)
    src.bar("AAA", "2026-12-11", 54.00, 54.50, 49.00, 49.50)


def plan_stop(j):
    j["hold"]["stop_rule"] = "plan"


class Golden(unittest.TestCase):
    def test_tam_entry_target_breakeven_stop(self):
        """tam_public, $5,000 a plan, entry_weight 0.5. 12/08 morning: the last close (12/07) 50.50,
        the limit min(50.00, 50.50 + 1% = 51.01) = 50.00, 2,500 / 50.00 = 50 shares, a DAY sell stop at 45 (10 % under 50.00).
          12/08 low 49.80: BUY 50 @ 50.00. Cash 47,500.
          12/10 high 55.50: SELL 17 @ 55.00 (round(50 / 3)): +85. 33 left at 50.00: the stop to 50.025 -> 50.03.
          12/11 low 49.00: the stop sells 33 @ 50.03: +0.99. Realized 85.99; cash = equity 50,085.99."""
        w = World("hold_g1", "tam_public")
        aaa(w.src)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 17@55.0 t1",
                                     "2026-12-11 SELL 33@50.03 sl"])
        self.assertEqual(w.book().realized(), px(85.99))
        self.assertEqual(w.st().cash, px(50085.99))
        self.assertEqual(w.equity(), px(50085.99))
        self.assertEqual(len(w.st().positions), 0)
        self.assertEqual(w.st().closed[-1].reason, "stop 50.03 hit")
        self.assertEqual(len(w.journal("stop_level")), 1)

    def test_equity_moves_with_the_marks_every_day(self):
        """12/08: 47,500 + 50 x 50.20 = 50,010.00; 12/09: + 50 x 52.00 = 50,100.00; 12/10: 48,435 + 33 x 55.20 =
        50,256.60."""
        w = World("hold_eq", "tam_public")
        aaa(w.src)
        for d, e in (("2026-12-08", 50010.00), ("2026-12-09", 50100.00), ("2026-12-10", 50256.60)):
            w.day(d)
            self.assertEqual(w.equity(), px(e))
        self.assertEqual([r["equity"] for r in w.journal_recs() if r.get("type") == "equity"],
                         [50010.00, 50100.00, 50256.60])
        st, _ = read_json(w.prod_root + "/cores/h/hold/status.json")
        self.assertEqual((st["equity"], st["positions_open"]), (50256.60, 1))

    def test_positions_persist_across_days_and_restarts(self):
        w = World("hold_persist", "tam_public")
        aaa(w.src)
        w.day("2026-12-08")
        b, _ = read_json(w.prod_root + "/cores/h/hold/book.json")
        self.assertEqual(b["positions"]["tam-AAA"]["shares"], 50)
        self.assertEqual((b["summary"]["cash"], b["summary"]["positions_open"]), (47500.0, 1))
        for d in ("2026-12-09", "2026-12-10", "2026-12-11"):
            w.restart()
            w.day(d)
            if d == "2026-12-09":
                self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        self.assertEqual(w.book().realized(), px(85.99))
        self.assertEqual(w.equity(), px(50085.99))

    def test_tam_time_stop_and_max_hold(self):
        """BBB 20.00, time stop 12/10: sold at the 12/11 open 21.00, 125 x +1.00. CCC 10.00, max hold 12/09: sold at
        the 12/10 open 10.50, 250 x +0.50. Realized +250.00."""
        w = World("hold_g2", "tam_public")
        w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, [(25.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR,
                            "2026-12-10T16:00:00-05:00"))
        w.src.add(plan_json("tam-CCC", "CCC", ISS, 10.00, 8.00, [(15.00, 1.0)], "2026-12-11T16:00:00-05:00",
                            "2026-12-09T16:00:00-05:00"))
        for d, b in (("2026-12-07", (20.10, 20.20, 20.00, 20.10)), ("2026-12-08", (20.50, 20.60, 19.90, 20.10)),
                     ("2026-12-09", (20.20, 20.50, 20.10, 20.40)), ("2026-12-10", (20.50, 21.00, 20.40, 20.80)),
                     ("2026-12-11", (21.00, 21.20, 20.90, 21.10))):
            w.src.bar("BBB", d, *b)
        for d, b in (("2026-12-07", (10.10, 10.20, 10.00, 10.10)), ("2026-12-08", (10.20, 10.30, 9.90, 10.20)),
                     ("2026-12-09", (10.30, 10.70, 10.20, 10.60)), ("2026-12-10", (10.50, 10.60, 10.40, 10.50))):
            w.src.bar("CCC", d, *b)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 125@20.0 e", "2026-12-08 BUY 250@10.0 e",
                                     "2026-12-10 SELL 250@10.5 x", "2026-12-11 SELL 125@21.0 x"])
        self.assertEqual(w.book().realized(), px(250.00))
        self.assertEqual(w.st().cash, px(50250.00))
        ex = w.journal("exit")
        self.assertEqual(len(ex), 2)
        self.assertTrue(ex[0].startswith("max hold 2026-12-09"))
        self.assertTrue(ex[1].startswith("time stop 2026-12-10"))

    def test_tam_same_day_stop_and_gap(self):
        """An entry and a low under the stop the same day sell at the stop (-250.00); a gap under the stop the next day
        fills at the open (-400.00)."""
        w = World("hold_g3", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.add(plan_json("tam-DDD", "DDD", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 44.00, 46.00)
        w.src.bar("DDD", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("DDD", "2026-12-08", 50.50, 51.00, 49.00, 49.50)
        w.src.bar("DDD", "2026-12-09", 42.00, 43.00, 41.00, 42.50)
        w.day("2026-12-08")
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-08 SELL 50@45.0 sl",
                                     "2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@42.0 sl"])
        self.assertEqual(w.book().realized(), px(-650.00))
        self.assertEqual(w.equity(), px(50000 - 650.00))
        self.assertEqual(len(w.st().positions), 0)


def fff_plan():
    """FFF's FAM plan: 100.00, stop 90.00, one average-down level at 95.00 (0.25), Sell 1-3 at 150 / 200 / 250."""
    p = plan_json("fam-FFF", "FFF", "2026-12-07T21:30:00-05:00", 100.00, 90.00,
                  [(150.00, 0.25), (200.00, 1.0 / 3), (250.00, 0.5)], "2026-12-22T16:00:00-05:00",
                  "2031-12-01T16:00:00-05:00", "", [(95.00, 0.25)])
    p["model"] = "fam"
    p["stop_rule"] = "weekly_close"
    p["breakeven_after"] = None
    return p


def fff_bars(src):
    for d, b in (("2026-12-07", (101.00, 102.00, 100.50, 101.00)), ("2026-12-08", (100.50, 101.00, 99.50, 100.00)),
                 ("2026-12-09", (98.00, 98.50, 94.00, 95.50)), ("2026-12-10", (94.00, 95.00, 89.00, 92.00)),
                 ("2026-12-11", (92.00, 92.50, 90.50, 91.00)), ("2026-12-14", (90.50, 91.00, 89.00, 89.50)),
                 ("2026-12-15", (89.50, 90.00, 88.50, 89.00)), ("2026-12-16", (89.00, 89.50, 88.50, 89.00)),
                 ("2026-12-17", (89.00, 89.50, 88.50, 89.00)), ("2026-12-18", (89.00, 89.50, 87.50, 88.00)),
                 ("2026-12-21", (87.00, 88.00, 86.50, 87.50))):
        src.bar("FFF", d, *b)


class Fam(unittest.TestCase):
    def test_add_weekend_weekly_close_stop(self):
        """FAM on the weekly-close stop (stop_rule "plan"), averaging down: 50 @ 100.00, then 26 @ 95.00; a low under
        the stop sells nothing; Fri 12/11 close 91.00 kept (equity 99,446.00); Mon 12/14 99,332.00; Fri 12/18 close
        88.00 < 90: sold at Mon 12/21's open 87.00: -858.00, cash 99,142.00."""
        w = World("hold_g4", "fam_public", plan_stop)
        w.src.add(fff_plan())
        fff_bars(w.src)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual(w.equity(), px(99446.00))
        w.mgr.cycle(AT("2026-12-12", 16, 45))   # Saturday: no step
        self.assertEqual(w.st().steps, 12)   # start, open, close each day
        w.day("2026-12-14")
        self.assertEqual(w.equity(), px(99332.00))
        for d in ("2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"):
            w.day(d)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@100.0 e", "2026-12-09 BUY 26@95.0 a1",
                                     "2026-12-21 SELL 76@87.0 x"])
        self.assertEqual(w.book().realized(), px(-858.00))
        self.assertEqual(w.st().cash, px(99142.00))
        self.assertEqual(w.journal("exit"), ["weekly close 88.00 under the stop 90.00"])
        self.assertFalse(any(r.get("type") == "order" and r.get("leg") == "sl" for r in w.journal_recs()))

    def test_average_down_disaster_stop(self):
        """fam_public's default: a resting DAY stop 30 % under the last average-down level, 95.00 x 0.70 = 66.50. The
        weekly closes under 90 sell nothing; Tue 12/22 trades down to 65.00: 76 @ 66.50: -2,416.00."""
        w = World("hold_g4d", "fam_public")
        w.src.add(fff_plan())
        fff_bars(w.src)
        w.src.bar("FFF", "2026-12-22", 70.00, 71.00, 65.00, 66.00)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16",
                  "2026-12-17", "2026-12-18", "2026-12-21"):
            w.day(d)
        self.assertEqual((w.core().config().hold.stop_rule, w.core().config().hold.disaster_stop_pct), ("disaster", 30))
        self.assertEqual(w.journal("exit"), [])
        self.assertEqual(w.equity(), px(99180.00))
        self.assertEqual(w.st().positions["fam-FFF"].stop, px(66.50))
        w.day("2026-12-22")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@100.0 e", "2026-12-09 BUY 26@95.0 a1",
                                     "2026-12-22 SELL 76@66.5 sl"])
        self.assertEqual(w.book().realized(), px(-2416.00))
        self.assertEqual(w.st().cash, px(97584.00))
        self.assertEqual(w.st().closed[-1].reason, "stop 66.50 hit")
        self.assertEqual(w.journal("stop_level"), ["stop_rule disaster"])


def aaa_adds(src, bars):
    src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(55.00, 1.0 / 3), (60.00, 0.5), (70.00, 1.0)],
                      "2026-12-11T16:00:00-05:00", FAR, "", [(48.00, 0.25), (46.00, 0.25)]))
    for d, b in bars:
        src.bar("AAA", d, *b)


class AverageDown(unittest.TestCase):
    BARS = (("2026-12-07", (50.00, 50.80, 49.90, 50.50)), ("2026-12-08", (50.50, 51.00, 47.00, 47.10)),
            ("2026-12-09", (47.20, 48.50, 45.80, 46.50)), ("2026-12-10", (46.00, 46.20, 44.50, 44.80)))

    def test_leg_fills_no_chase(self):
        """12/08 BUY 50 @ 50.00, close 47.10. 12/09: add 1 at 48.00 is over 47.10 + 1 % (not chased); add 2: 27 @
        46.00; the stop covers 77. 12/10 the stop sells 77 @ 45.00: -277.00. Without averaging down: 100 @ 50.00, the
        stop sells 100 @ 45.00: -500.00."""
        w = World("hold_tam_avgdown", "tam_public", plan_stop)
        aaa_adds(w.src, self.BARS)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10"):
            w.day(d)
        self.assertTrue(w.core().config().hold.average_down)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 BUY 27@46.0 a2",
                                     "2026-12-10 SELL 77@45.0 sl"])
        self.assertEqual(w.book().realized(), px(-277.00))
        self.assertEqual(w.st().cash, px(49723.00))
        orders = [r for r in w.journal_recs() if r.get("type") == "order"]
        self.assertFalse(any(r["leg"] == "a1" for r in orders))
        self.assertEqual([r["qty"] for r in orders if r["leg"] == "sl" and r["time"][:10] == "2026-12-09"][-1], 77)

        def one_entry(j):
            j["hold"]["average_down"] = False
            plan_stop(j)
        one = World("hold_tam_one_entry", "tam_public", one_entry)
        aaa_adds(one.src, self.BARS)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10"):
            one.day(d)
        self.assertEqual(one.fills(), ["2026-12-08 BUY 100@50.0 e", "2026-12-10 SELL 100@45.0 sl"])
        self.assertEqual(one.book().realized(), px(-500.00))

    def test_sell_1_ends_averaging_down(self):
        w = World("hold_tam_s1", "tam_public")
        aaa_adds(w.src, (("2026-12-07", (50.00, 50.80, 49.90, 50.50)), ("2026-12-08", (50.80, 51.00, 49.80, 50.20)),
                         ("2026-12-09", (49.00, 55.50, 47.50, 54.00)), ("2026-12-10", (48.50, 49.00, 47.00, 48.00))))
        for d in ("2026-12-08", "2026-12-09"):
            w.day(d)
        want = ["2026-12-08 BUY 50@50.0 e", "2026-12-09 BUY 26@48.0 a1", "2026-12-09 SELL 17@55.0 t1"]
        self.assertEqual(w.fills(), want)
        self.assertEqual(w.st().positions["tam-AAA"].shares, 59)
        self.assertIn("Sell 1 filled: no more averaging down", w.journal("cancel"))
        w.day("2026-12-10")   # the break-even stop (49.32 x 1.0005 -> 49.35) sells the 59 at the open 48.50
        self.assertEqual(w.fills(), want + ["2026-12-10 SELL 59@48.5 sl"])
        self.assertTrue(all(r["side"] == "SELL" for r in w.journal_recs()
                            if r.get("type") == "order" and r["time"][:10] == "2026-12-10"))

    def test_stop_rule_setting_applies_at_the_next_step(self):
        """plan 45.00, then wider x2: 46.00 - 2 x 1.00 = 44.00 (the 44.50 low no longer sells), then disaster 10 %:
        46.00 x 0.90 = 41.40."""
        w = World("hold_stop_rule", "tam_public", plan_stop)
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR, "",
                            [(48.00, 0.25), (46.00, 0.25)]))
        for d, b in (("2026-12-07", (50.00, 50.80, 49.90, 50.50)), ("2026-12-08", (50.80, 51.00, 49.80, 50.20)),
                     ("2026-12-09", (49.00, 49.20, 44.50, 47.00)), ("2026-12-10", (47.00, 47.50, 46.50, 47.00))):
            w.src.bar("AAA", d, *b)
        w.day("2026-12-08")
        self.assertEqual(w.st().positions["tam-AAA"].stop, px(45.00))
        j = w.config_json()
        j["hold"]["stop_rule"] = "wider"
        j["hold"]["stop_wider_mult"] = 2.0
        w.write(j)
        w.day("2026-12-09")
        self.assertEqual(w.st().positions["tam-AAA"].stop, px(44.00))
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50 + 26 + 27)
        j["hold"]["stop_rule"] = "disaster"
        j["hold"]["disaster_stop_pct"] = 10
        w.write(j)
        w.mgr.cycle(AT("2026-12-10", 9, 45))
        self.assertEqual(w.st().positions["tam-AAA"].stop, px(41.40))
        self.assertEqual(w.journal("stop_level"), ["stop_rule wider", "stop_rule disaster"])

    def test_shipped_hold_cores_use_a_disaster_stop(self):
        for c in ("tam_public", "fam_public"):
            h = repo_core(c)["hold"]
            self.assertEqual((h["stop_rule"], h["disaster_stop_pct"]), ("disaster", 10 if c.startswith("tam_") else 30))
        w = World("hold_tam_shipped_stop", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR, "",
                            [(48.00, 0.25), (46.00, 0.25)]))
        w.src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50)
        w.src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20)
        w.day("2026-12-08")
        self.assertEqual(w.st().positions["tam-AAA"].stop, px(41.40))


class Gate(unittest.TestCase):
    def test_hold_check_exposure_and_cash(self):
        s = HoldSettings()
        s.max_exposure = 10000.0
        st = HoldState(cash=px(4000))
        st.positions["x"] = HoldPosition(cost=px(6000))
        self.assertEqual(hold_check(s, st, px(1000), px(2500)), "")
        self.assertTrue(hold_check(s, st, px(1000), px(3500)).startswith("max_exposure"))
        st.cash = px(3000)
        self.assertTrue(hold_check(s, st, px(1000), px(2500)).startswith("cash"))

    def test_adoption_limits_and_start_day(self):
        def edit(j):
            j["hold"]["max_open_plans"] = 2
            j["hold"]["start_day"] = "2026-12-07"
        w = World("hold_adopt", "tam_public", edit)
        by = "2026-12-11T16:00:00-05:00"
        w.src.add(plan_json("tam-OLD", "OLD", "2026-12-04T20:30:00-05:00", 10.00, 9.00, [(12.00, 1.0)], by, FAR))
        w.src.add(plan_json("tam-A1", "AAA", "2026-12-07T03:00:00-05:00", 10.00, 9.00, [(12.00, 1.0)], by, FAR))
        w.src.add(plan_json("tam-A2", "AAA", ISS, 10.00, 9.00, [(12.00, 1.0)], by, FAR, "", (), 90))
        w.src.add(plan_json("tam-B", "BBB", ISS, 10.00, 9.00, [(12.00, 1.0)], by, FAR, "", (), 80))
        w.src.add(plan_json("tam-C", "CCC", ISS, 10.00, 9.00, [(12.00, 1.0)], by, FAR, "", (), 60))
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        st = w.st()
        self.assertEqual(sorted(st.positions), ["tam-A1", "tam-B"])
        self.assertEqual(st.skipped["tam-A2"], "the ticker is held by another plan")
        # A434: the next plan waits for a slot (not skipped)
        self.assertFalse(w.book().mine("tam-C"))
        self.assertNotIn("tam-C", st.skipped)
        self.assertEqual(len(w.journal("wait")), 1)
        self.assertNotIn("tam-OLD", st.skipped)
        self.assertEqual(w.book().open_orders(), [])   # no bar for 12/07: no last close, no entry order

    def test_config_change_used_by_the_next_step(self):
        """plan_dollars 5,000 -> 2,000 sizes 12/09's entry 1,000 / 20.00 = 50; virtual_cash 50,000 -> 60,000 moves the
        cash by +10,000. A refused file keeps the last good config."""
        w = World("hold_cfg", "tam_public")
        w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, [(25.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("BBB", "2026-12-07", 21.00, 21.20, 20.90, 21.00)
        w.src.bar("BBB", "2026-12-08", 21.00, 21.20, 20.90, 21.00)
        w.src.bar("BBB", "2026-12-09", 20.50, 20.60, 19.90, 20.10)
        w.day("2026-12-08")
        j = w.config_json()
        j["hold"]["plan_dollars"] = 2000
        j["hold"]["virtual_cash"] = 60000
        w.write(j)
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-09 BUY 50@20.0 e"])
        self.assertEqual(w.st().cash, px(60000 - 1000))
        self.assertEqual(len(w.journal("config")), 1)
        j["hold"]["plan_dolars"] = 1
        w.write(j)
        w.mgr.cycle(AT("2026-12-10", 9, 45))
        self.assertEqual(w.core().config().hold.plan_dollars, 2000.0)

    def test_disabled_core_keeps_its_exits(self):
        w = World("hold_off", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50)
        w.src.bar("AAA", "2026-12-09", 48.00, 48.50, 44.00, 44.50)
        w.day("2026-12-08")
        j = w.config_json()
        j["enabled"] = False
        w.write(j)
        w.src.add(plan_json("tam-EEE", "EEE", "2026-12-08T20:30:00-05:00", 10.00, 9.00, [(12.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("EEE", "2026-12-08", 10.00, 10.10, 9.90, 10.00)
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@45.0 sl"])
        self.assertEqual(w.book().realized(), px(-250.00))
        self.assertFalse(w.book().mine("tam-EEE"))
        steps = w.st().steps
        w.day("2026-12-10")   # nothing left to look after: no more steps
        self.assertEqual(w.st().steps, steps)

    def test_plan_book_unreadable_or_ended(self):
        w = World("hold_book", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        for d, b in (("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 49.00, 49.50)),
                     ("2026-12-09", (49.00, 49.50, 46.00, 47.50)), ("2026-12-10", (47.50, 48.00, 46.50, 47.20)),
                     ("2026-12-11", (47.00, 47.50, 46.80, 47.10))):
            w.src.bar("AAA", d, *b)
        w.day("2026-12-08")
        w.src.ok = False
        w.day("2026-12-09")
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        self.assertEqual(w.journal("exit"), [])
        w.src.ok = True
        p = plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR)
        # A434: the model ends the plan (SOLD at 12/09 11:30): sold the next morning (a day later before), 12/10 open
        # 47.50: 50 x -2.50 = -125.00
        p.update(status="SOLD", closed="2026-12-09T11:30:00-05:00", close_reason="Event risk: sell now")
        w.src.add(p)
        w.day("2026-12-10")
        w.day("2026-12-11")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@47.5 x"])
        self.assertEqual(w.book().realized(), px(-125.00))
        self.assertEqual(w.journal("exit"), ["the model ended the plan: Event risk: sell now"])


class Persistence(unittest.TestCase):
    def test_book_rebuilt_from_steps(self):
        w = World("hold_rebuild", "tam_public")
        aaa(w.src)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10"):
            w.day(d)
        live = w.book().to_json()
        journal_live = read_text(w.prod_root + "/cores/h/hold/journal.jsonl")
        bookp = w.prod_root + "/cores/h/hold/book.json"
        os.remove(bookp)   # missing
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)
        self.assertEqual(read_text(w.prod_root + "/cores/h/hold/journal.jsonl"), journal_live)
        with open(bookp, "w") as f:   # broken
            f.write("{not json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)
        old = dict(live, steps=5, cash=1)   # behind
        with open(bookp, "w") as f:
            f.write(json.dumps(old))
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.st().cash, px(48435.00))
        w.day("2026-12-11")
        self.assertEqual(w.equity(), px(50085.99))

    def test_evening_waits_for_the_bars(self):
        w = World("hold_wait", "tam_public")
        aaa(w.src)
        del w.src.bars["AAA"]["2026-12-08"]
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        w.mgr.cycle(AT("2026-12-08", 16, 45))
        self.assertFalse(w.core().close_done(D("2026-12-08")))
        w.mgr.cycle(AT("2026-12-08", 20, 1))
        self.assertTrue(w.core().close_done(D("2026-12-08")))
        self.assertEqual(w.fills(), [])
        self.assertEqual(w.equity(), px(50000))


class Files(unittest.TestCase):
    def test_engine_files_read_as_the_twin_reads_them(self):
        osa = scratch("hold_osa_files")
        rep = osa + "/cores/hold/tam/other/screeners/tam/reports"
        os.makedirs(rep)
        os.makedirs(osa + "/var/osa_hold/tam")
        os.makedirs(osa + "/all_stocks/LLY")
        book = {"active": {"tam-ADP-202610302030": {
            "id": "tam-ADP-202610302030", "model": "tam", "product": "ADP", "issued": "2026-10-30T20:30:02.491150-04:00",
            "score": 72.6, "entry_low": 281.4073683731959, "entry_high": 286.0799865722656,
            "entry_by": "2026-11-05T16:00:00-05:00", "entry_weight": 0.5,
            "adds": [{"price": 276.42906799316404, "weight": 0.25, "filled": None}], "stop": 258.7276553652905,
            "stop_rule": "low", "targets": [{"price": 299.7561521757532, "part": 0.3333333333333333},
                                            {"price": 333.9465661844721, "part": 1.0}],
            "time_stop": "2026-12-01T16:00:00-05:00", "max_hold": "2027-01-21T16:00:00-05:00", "breakeven_after": 1,
            "status": "OPEN"}}, "closed": [{"id": "bad", "product": "X"}]}
        with open(rep + "/tam_plans.json", "w") as f:
            json.dump(book, f)
        with open(osa + "/var/osa_hold/tam/bars_latest.json", "w") as f:
            json.dump({"1d": {"ADP": [["2026-12-11", 300.5, 302.0, 299.0, 301.25, 1000000.0]]}}, f)
        with open(osa + "/all_stocks/LLY/LLY_bars_20261211_030014.csv", "w") as f:
            f.write("Date,Time,Timezone,Open,High,Low,Close,Volume\n2026-12-10,00:00:00,,1,1,1,1,1\n")
        with open(osa + "/all_stocks/LLY/LLY_bars_20261214_030010.csv", "w") as f:
            f.write("Date,Time,Timezone,Open,High,Low,Close,Volume,SMA_50\n"
                    "2026-12-11,00:00:00,,900.5,910,890.25,905.75,123456,880\n")
        src = OsaHoldSource(osa, "tam", "other")
        plans, why = src.plans()
        self.assertEqual(len(plans), 1)   # the bad closed plan is skipped
        p = plans[0]
        self.assertEqual((p.symbol, p.entry_high, p.stop), ("ADP", px(286.08), px(258.7277)))
        self.assertEqual(cal.et_iso(p.issued), "2026-10-30T20:30:02")
        self.assertEqual(cal.et_iso(p.entry_by), "2026-11-05T16:00:00")
        self.assertEqual((len(p.targets), len(p.adds), p.breakeven_after, p.time_stop > 0), (2, 1, True, True))
        q, _ = parse_hold_plan(hold_plan_json(p))
        self.assertEqual(hold_plan_json(q), hold_plan_json(p))
        b = src.bar("ADP", D("2026-12-11"))
        self.assertEqual((b.c, b.t), (px(301.25), AT("2026-12-11", 9, 30)))
        self.assertIsNone(src.bar("ADP", D("2026-12-10")))
        self.assertEqual(src.bar("LLY", D("2026-12-11")).l, px(890.25))   # the newest CSV
        self.assertIsNone(src.bar("LLY", D("2026-12-10")))                 # only the newest file is read
        self.assertIsNone(OsaHoldSource(osa, "tam", "").plans()[0])        # the main root has no plan book here

    def test_last_trading_day_of_the_week(self):
        self.assertTrue(last_trading_day_of_week(D("2026-12-11")))
        self.assertFalse(last_trading_day_of_week(D("2026-12-10")))
        self.assertTrue(last_trading_day_of_week(D("2026-12-24")))   # Friday 12/25 is a holiday
        self.assertFalse(last_trading_day_of_week(D("2026-12-23")))

    def test_hold_settings_refusals(self):
        j = repo_core("tam_public")
        c, e = load_core_config(j)
        self.assertEqual((c.model, c.hold.plan_dollars), ("tam_rules", 5000.0))
        bads = [{"plan_dolars": 1}, {"max_open_plans": 0}, {"start_day": "12/10/2026"}, {"plan_dollars": 60000},
                {"average_down": "yes"}, {"stop_rule": "weekly"}, {"stop_wider_mult": 0.5}, {"stop_wider_mult": 6},
                {"disaster_stop_pct": 2}, {"disaster_stop_pct": 70}]
        for bad in bads:
            x = json.loads(json.dumps(j))
            x["hold"].update(bad)
            self.assertIsNone(load_core_config(x)[0], bad)
        x = json.loads(json.dumps(j))
        x["settings"] = {"virtual_cash": 1000}
        self.assertIsNone(load_core_config(x)[0])
        x = json.loads(json.dumps(j))
        del x["hold"]
        self.assertIsNone(load_core_config(x)[0])
        x = json.loads(json.dumps(j))
        x["hold"].update(stop_rule="", average_down=False)
        c, _ = load_core_config(x)
        self.assertEqual((c.hold.stop_rule, c.hold.average_down), ("", False))
        s = repo_core("public")
        s["hold"] = j["hold"]
        self.assertIsNone(load_core_config(s)[0])
        for n in ("tam_public", "fam_public", "tam_ai", "fam_ai", "tam_private", "fam_private"):
            c, e = load_core_file(os.path.join(REPO, "cores", n, "core.json"))
            self.assertIsNotNone(c, (n, e))
            self.assertTrue(is_hold_model(c.model))


# ---- manual orders ----

def hold_request(w, rid, created, extra):
    """A manual_order/1 request file for core "h", written at `created` (US Eastern, no zone)."""
    q = {"schema": "manual_order/1", "id": rid, "core": "h", "created": created}
    q.update(extra)
    atomic_write(w.prod_root + "/cores/h/manual/requests/" + rid + ".json", json.dumps(q))


def hold_answer(w, rid):
    a, _ = read_json(w.prod_root + "/cores/h/manual/done/" + rid + ".json")
    return a.get("result", {}) if isinstance(a, dict) else {}


def hold_records(w, type_, leg=""):
    return [r for r in w.journal_recs() if r.get("type") == type_ and (not leg or r.get("leg") == leg)]


def allow_manual(j):
    j["hold"]["manual_buys"] = True


def manual_id(book, sym):
    for k, p in book.state().positions.items():
        if p.plan.symbol == sym and p.plan.manual:
            return k
    return None


class Manual(unittest.TestCase):
    def test_sell_of_a_hold_position(self):
        """A part sale and a buy on a core without manual_buys are refused; a whole sale sells at the next open."""
        w = World("hold_manual", "tam_public")
        aaa(w.src)
        w.day("2026-12-08")
        for rid, extra in (("20261208T170000-0001", {"action": "sell", "shares": 10}),
                           ("20261208T170001-0002", {"action": "buy", "shares": 10, "stop": 40.0}),
                           ("20261208T170002-0003", {"action": "sell"})):
            extra["symbol"] = "AAA"
            hold_request(w, rid, "2026-12-08T17:00:00", extra)
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        self.assertEqual([hold_answer(w, r)["status"] for r in ("20261208T170000-0001", "20261208T170001-0002",
                                                                 "20261208T170002-0003")],
                         ["refused", "refused", "placed"])
        w.day("2026-12-09")
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"])
        self.assertEqual(len(w.st().positions), 0)
        self.assertEqual(w.book().realized(), px(50.0))
        self.assertEqual(w.book().open_orders(), [])
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_buy_ticket_adopted_next_morning_and_replaced_until_filled(self):
        """100 MMM at 19.00, stop 17.00, target 25.00, 3 days: adopted at the next morning step, a DAY limit each day;
        12/09 low 18.50: BUY 100 @ 19.00; cash 48,100."""
        w = World("hold_mbuy", "tam_public", allow_manual)
        for d, b in (("2026-12-07", (20.00, 20.20, 19.80, 20.00)), ("2026-12-08", (20.00, 20.50, 19.50, 19.80)),
                     ("2026-12-09", (19.60, 19.90, 18.50, 19.20)), ("2026-12-10", (19.30, 20.00, 19.00, 19.90))):
            w.src.bar("MMM", d, *b)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
                     {"action": "buy", "symbol": "MMM", "shares": 100, "limit": 19.0, "stop": 17.0, "target": 25.0,
                      "days": 3})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        a = hold_answer(w, "20261207T170000-0001")
        self.assertEqual(a["status"], "placed")
        self.assertIn("by 2026-12-10", a["reason"])
        self.assertEqual((len(w.st().tickets), len(w.st().positions)), (1, 0))
        t = next(iter(w.st().tickets.values()))
        self.assertTrue(t.manual and t.shares == 100 and t.entry_high == px(19.0) and t.stop == px(17.0))
        self.assertEqual((len(t.targets), t.entry_by), (1, cal.from_et(D("2026-12-10"), 960)))
        w.day("2026-12-08")
        self.assertEqual(w.st().tickets, {})
        mid = manual_id(w.book(), "MMM")
        self.assertIsNotNone(mid)
        self.assertFalse(w.st().positions[mid].open)
        w.day("2026-12-09")
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-09 BUY 100@19.0 e"])
        e = hold_records(w, "order", "e")
        self.assertEqual([(o["qty"], o["limit"]) for o in e], [(100, 19.0), (100, 19.0)])
        self.assertEqual(len(hold_records(w, "order", "sl")), 3)
        self.assertEqual(len(hold_records(w, "order", "t1")), 1)
        self.assertEqual(w.st().positions[mid].shares, 100)
        self.assertEqual(w.st().cash, px(48100.0))
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_buy_ticket_expires_after_its_days(self):
        w = World("hold_mexp", "tam_public", allow_manual)
        for d in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"):
            w.src.bar("MMM", d, 20.00, 20.50, 19.50, 20.00)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
                     {"action": "buy", "symbol": "MMM", "shares": 100, "limit": 19.0, "days": 2})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        for d in ("2026-12-08", "2026-12-09", "2026-12-10"):
            w.day(d)
        self.assertEqual(w.fills(), [])
        self.assertEqual(len(hold_records(w, "order", "e")), 2)
        self.assertEqual((w.st().positions, w.st().tickets), ({}, {}))
        self.assertEqual(w.st().closed[-1].reason, "buy-by passed")

        def off(j):
            allow_manual(j)
            j["enabled"] = False
        x = World("hold_mexp2", "tam_public", off)
        x.src.bar("MMM", "2026-12-07", 20.00, 20.50, 19.50, 20.00)
        x.mgr.cycle(AT("2026-12-07", 17, 0))
        hold_request(x, "20261207T170000-0001", "2026-12-07T17:00:00",
                     {"action": "buy", "symbol": "MMM", "shares": 10, "limit": 19.0, "days": 1})
        x.mgr.cycle(AT("2026-12-07", 17, 5))
        self.assertEqual(len(x.st().tickets), 1)
        j = x.config_json()
        j["enabled"] = True
        x.write(j)
        x.day("2026-12-09")
        self.assertEqual((x.st().tickets, x.st().positions), ({}, {}))
        self.assertEqual(len(hold_records(x, "ticket")), 1)

    def test_buy_and_hold_has_no_stop_or_target(self):
        w = World("hold_mhold", "fam_public", allow_manual)
        for d, b in (("2026-12-07", (20.00, 20.20, 19.80, 20.00)), ("2026-12-08", (19.50, 19.90, 18.80, 19.00)),
                     ("2026-12-09", (15.00, 15.50, 12.00, 12.50)), ("2026-12-10", (12.40, 12.80, 11.00, 11.50)),
                     ("2026-12-11", (11.00, 11.50, 10.00, 10.50)), ("2026-12-14", (10.20, 10.80, 10.00, 10.40))):
            w.src.bar("MMM", d, *b)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
                     {"action": "buy", "symbol": "MMM", "shares": 50, "limit": 19.5, "stop": None, "target": None})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        a = hold_answer(w, "20261207T170000-0001")
        self.assertEqual(a["status"], "placed")
        self.assertIn("buy and hold", a["reason"])
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@19.5 e"])
        p = w.st().positions[manual_id(w.book(), "MMM")]
        self.assertEqual((p.plan.stop, p.plan.targets, p.stop, p.shares, p.exiting), (0, [], 0, 50, ""))
        self.assertEqual(sum(1 for o in hold_records(w, "order") if o["side"] == "SELL"), 0)
        hold_request(w, "20261211T170000-0002", "2026-12-11T17:00:00", {"action": "sell", "symbol": "MMM", "shares": 20})
        hold_request(w, "20261211T170001-0003", "2026-12-11T17:00:01", {"action": "sell", "symbol": "MMM"})
        w.mgr.cycle(AT("2026-12-11", 17, 5))
        self.assertEqual(hold_answer(w, "20261211T170000-0002")["status"], "refused")
        self.assertEqual(hold_answer(w, "20261211T170001-0003")["status"], "placed")
        w.day("2026-12-14")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@19.5 e", "2026-12-14 SELL 50@10.2 x"])
        self.assertEqual(w.st().positions, {})

    def test_buy_account_checks(self):
        def edit(j):
            allow_manual(j)
            j["hold"]["max_exposure"] = 100000
        w = World("hold_mcash", "tam_public", edit)
        for d in ("2026-12-07", "2026-12-08"):
            w.src.bar("MMM", d, 20.00, 20.50, 19.50, 19.80)
            w.src.bar("NNN", d, 15.50, 15.80, 15.20, 15.50)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", {"action": "buy", "symbol": "MMM", "shares": 3000, "limit": 19.0})
        hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", {"action": "buy", "symbol": "MMM", "shares": 2000, "limit": 19.0})
        hold_request(w, "20261207T170002-0003", "2026-12-07T17:00:02", {"action": "buy", "symbol": "NNN", "shares": 1000, "limit": 15.0})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        a = hold_answer(w, "20261207T170000-0001")
        self.assertEqual(a["status"], "refused")
        self.assertTrue(a["reason"].startswith("cash"))
        self.assertEqual(hold_answer(w, "20261207T170001-0002")["status"], "placed")
        self.assertEqual(hold_answer(w, "20261207T170002-0003")["status"], "placed")
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        self.assertEqual([o["symbol"] for o in hold_records(w, "order", "e")], ["MMM"])
        r = hold_records(w, "refused")
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["symbol"], "NNN")
        self.assertTrue(r[0]["why"].startswith("cash"))

    def test_buy_second_ticket_refused(self):
        w = World("hold_mtwo", "tam_public", allow_manual)
        aaa(w.src)
        w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00)
        w.day("2026-12-07")
        w.day("2026-12-08")   # AAA bought by its plan
        for i, extra in enumerate(({"action": "buy", "symbol": "MMM", "shares": 10, "limit": 19.0},
                                   {"action": "buy", "symbol": "MMM", "shares": 20, "limit": 18.0},
                                   {"action": "buy", "symbol": "AAA", "shares": 10, "limit": 49.0},
                                   {"action": "cancel", "symbol": "MMM"},
                                   {"action": "buy", "symbol": "MMM", "shares": 20, "limit": 18.0})):
            hold_request(w, "20261208T17000%d-000%d" % (i, i + 1), "2026-12-08T17:00:0%d" % i, extra)
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        ans = [hold_answer(w, "20261208T17000%d-000%d" % (i, i + 1)) for i in range(5)]
        self.assertEqual([a["status"] for a in ans], ["placed", "refused", "refused", "done", "placed"])
        self.assertIn("one plan per ticker", ans[1]["reason"])
        self.assertIn("already held", ans[2]["reason"])
        self.assertEqual(len(w.st().tickets), 1)
        self.assertEqual(next(iter(w.st().tickets.values())).shares, 20)

    def test_buy_refused_without_manual_buys(self):
        w = World("hold_mnone", "tam_public")
        w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", {"action": "buy", "symbol": "MMM", "shares": 10, "limit": 19.0})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        a = hold_answer(w, "20261207T170000-0001")
        self.assertEqual(a["status"], "refused")
        self.assertIn("hold.manual_buys is false", a["reason"])
        self.assertEqual(w.st().tickets, {})
        w.day("2026-12-08")
        self.assertEqual(w.st().positions, {})
        for c in ("tam_public", "fam_public", "tam_ai", "fam_ai", "tam_private", "fam_private"):
            cfg, e = load_core_config(repo_core(c))
            self.assertFalse(cfg.hold.manual_buys, c)
        j = repo_core("tam_public")
        j["hold"]["manual_buys"] = "yes"
        self.assertIsNone(load_core_config(j)[0])

        def ai_on(x):
            allow_manual(x)
            x["enabled"] = True
            x["ai"]["backend"] = "stub"
        ai = World("hold_mai", "tam_ai", ai_on)
        hold_request(ai, "20261207T170000-0001", "2026-12-07T17:00:00", {"action": "buy", "symbol": "MMM", "shares": 10, "limit": 19.0})
        ai.mgr.cycle(AT("2026-12-07", 17, 5))
        b = hold_answer(ai, "20261207T170000-0001")
        self.assertEqual(b["status"], "refused")
        self.assertIn("tam_rules / fam_rules", b["reason"])

    def test_buy_cancel_unfilled(self):
        w = World("hold_mcancel", "tam_public", allow_manual)
        for d in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"):
            w.src.bar("MMM", d, 20.00, 20.50, 19.50, 20.00)
            w.src.bar("NNN", d, 15.50, 15.80, 15.20, 15.50)
        w.day("2026-12-07")
        hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", {"action": "buy", "symbol": "MMM", "shares": 10, "limit": 19.0})
        hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", {"action": "buy", "symbol": "NNN", "shares": 10, "limit": 15.0})
        hold_request(w, "20261207T170002-0003", "2026-12-07T17:00:02", {"action": "cancel", "symbol": "MMM"})
        w.mgr.cycle(AT("2026-12-07", 17, 5))
        self.assertEqual(hold_answer(w, "20261207T170002-0003")["status"], "done")
        self.assertEqual(len(w.st().tickets), 1)
        w.day("2026-12-08")
        self.assertIsNone(manual_id(w.book(), "MMM"))
        self.assertIsNotNone(manual_id(w.book(), "NNN"))
        hold_request(w, "20261208T170000-0004", "2026-12-08T17:00:00", {"action": "cancel", "symbol": "NNN"})
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        self.assertEqual(hold_answer(w, "20261208T170000-0004")["status"], "done")
        w.day("2026-12-09")
        self.assertEqual((w.st().positions, w.fills()), ({}, []))
        self.assertEqual([o["symbol"] for o in hold_records(w, "order", "e")], ["NNN"])
        self.assertEqual(w.st().closed[-1].reason, "manual cancel")


# ---- 5-minute bars: the stops and the entry price as the engine has them, the daily rule as the fallback ----

class FiveMinute(unittest.TestCase):
    def test_entry_priced_at_the_0940_cycle(self):
        """The last 5-minute close by 09:40:20 (09:35 bar 49.00): limit min(52.00, 49.49) = 49.49, 50 shares; the
        09:40 bar's low 49.10 does not fill it, the 09:45 bar fills 50 @ 49.49."""
        w = World("hold_0940", "tam_public")
        w.src.add(plan_json("tam-HHH", "HHH", ISS, 52.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("HHH", "2026-12-07", 50.00, 50.80, 49.90, 50.50)
        w.src.bar("HHH", "2026-12-08", 50.00, 50.50, 48.80, 49.80)
        w.src.flat5("HHH", "2026-12-08", 49.80)
        for hh, mm, b in ((9, 30, (50.00, 50.50, 49.50, 49.60)), (9, 35, (49.60, 49.70, 48.80, 49.00)),
                          (9, 40, (49.00, 49.60, 49.10, 49.50)), (9, 45, (49.60, 49.90, 49.30, 49.80))):
            w.src.bar5("HHH", "2026-12-08", hh, mm, *b)
        w.day("2026-12-08")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@49.49 e"])
        opens = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if r["type"] == "open"]
        self.assertEqual((opens[0]["marks"]["HHH"], opens[0]["marks_from"]["HHH"]), (px(49.00), "5m 09:35"))
        self.assertEqual(w.core().status(AT("2026-12-08", 17, 0))["daily_fallback_count"], 0)

    def test_tam_stop_5_minute_bars_vs_daily_fallback(self):
        """DDD (daily rule): the stop before the target, -250.00; AAA (5-minute bars): the target first, +250.00."""
        w = World("hold_5m_tam", "tam_public")
        for s in ("AAA", "DDD"):
            w.src.add(plan_json("tam-" + s, s, ISS, 50.00, 45.00, [(55.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
            w.src.bar(s, "2026-12-07", 50.40, 50.60, 50.10, 50.50)
            w.src.bar(s, "2026-12-08", 50.50, 50.60, 49.90, 50.10)
            w.src.bar(s, "2026-12-09", 50.50, 55.20, 44.00, 46.00)
        w.src.flat5("AAA", "2026-12-08", 50.10)
        for hh, mm, b in ((9, 30, (50.50, 50.60, 50.20, 50.40)), (9, 35, (50.40, 50.50, 50.10, 50.30)),
                          (9, 45, (50.20, 50.30, 49.90, 50.10))):
            w.src.bar5("AAA", "2026-12-08", hh, mm, *b)
        w.src.flat5("AAA", "2026-12-09", 46.00)
        for hh, mm, b in ((9, 30, (50.50, 50.80, 50.30, 50.60)), (9, 35, (50.60, 50.80, 50.50, 50.70)),
                          (9, 40, (50.70, 50.90, 50.60, 50.70)), (9, 45, (50.70, 55.20, 50.60, 55.00)),
                          (10, 0, (46.00, 46.00, 44.00, 44.50))):
            w.src.bar5("AAA", "2026-12-09", hh, mm, *b)
        w.day("2026-12-08")
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-08 BUY 50@50.0 e",
                                     "2026-12-09 SELL 50@55.0 t1", "2026-12-09 SELL 50@45.0 sl"])
        self.assertEqual(w.book().realized(), px(0.0))
        self.assertEqual(len(w.st().closed), 2)
        close = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if r["type"] == "close"][-1]
        self.assertEqual(close["daily_fallback"], ["DDD"])
        self.assertIn("AAA", close["bars5"])
        st, _ = read_json(w.prod_root + "/cores/h/hold/status.json")
        self.assertEqual((st["daily_fallback_count"], st["daily_fallback_day"]), (1, "2026-12-09"))
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-09", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_tam_breakeven_stop_on_5_minute_bars(self):
        """25 @ 52.00 (t1) at 09:45; the stop to 50.03 from the 09:50 bar; the 10:00 bar opens at 49.00: the other 25
        @ 49.00. Realized +25.00."""
        w = World("hold_5m_be", "tam_public")
        w.src.add(plan_json("tam-EEE", "EEE", ISS, 50.00, 45.00, [(52.00, 0.5), (60.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("EEE", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
        w.src.bar("EEE", "2026-12-08", 50.50, 50.60, 49.90, 50.10)
        w.src.bar("EEE", "2026-12-09", 50.50, 52.20, 44.00, 48.00)
        w.src.flat5("EEE", "2026-12-08", 50.10)
        w.src.bar5("EEE", "2026-12-08", 9, 45, 50.20, 50.30, 49.90, 50.10)
        w.src.flat5("EEE", "2026-12-09", 48.00)
        for hh, mm, b in ((9, 30, (50.50, 50.80, 50.30, 50.60)), (9, 35, (50.60, 50.80, 50.50, 50.70)),
                          (9, 40, (50.70, 50.90, 50.60, 50.70)), (9, 45, (50.70, 52.20, 50.60, 51.50)),
                          (9, 50, (51.50, 51.60, 50.40, 50.50)), (9, 55, (50.50, 50.60, 50.10, 50.20)),
                          (10, 0, (49.00, 49.20, 44.00, 48.00))):
            w.src.bar5("EEE", "2026-12-09", hh, mm, *b)
        w.day("2026-12-08")
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 25@52.0 t1",
                                     "2026-12-09 SELL 25@49.0 sl"])
        self.assertEqual(w.book().realized(), px(25.00))
        self.assertEqual(w.st().closed[-1].reason, "stop 50.03 hit")

    def _fam_plan(self, w, s, issued, by):
        p = plan_json("fam-" + s, s, issued, 100.00, 90.00, [(150.00, 1.0)], by, "2031-12-01T16:00:00-05:00")
        p.update(model="fam", stop_rule="weekly_close", breakeven_after=None)
        w.src.add(p)

    def test_fam_weekly_close_sells_friday_1550(self):
        w = World("hold_5m_fam", "fam_public", plan_stop)
        for s in ("FFF", "GGG"):
            self._fam_plan(w, s, "2026-12-07T21:30:00-05:00", "2026-12-22T16:00:00-05:00")
            for d, b in (("2026-12-07", (101.00, 102.00, 100.50, 101.00)), ("2026-12-08", (100.50, 101.00, 99.50, 100.00)),
                         ("2026-12-09", (98.00, 98.50, 94.00, 95.50)), ("2026-12-10", (94.00, 95.00, 89.00, 92.00)),
                         ("2026-12-11", (92.00, 92.50, 89.40, 90.50))):
                w.src.bar(s, d, *b)
        w.src.flat5("FFF", "2026-12-11", 91.00)
        w.src.bar5("FFF", "2026-12-11", 15, 45, 90.20, 90.30, 89.40, 89.50)
        w.src.bar5("FFF", "2026-12-11", 15, 50, 89.50, 89.80, 89.40, 89.60)
        w.src.bar5("FFF", "2026-12-11", 15, 55, 89.70, 90.60, 89.60, 90.50)
        for d in ("2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
            w.day(d)
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@100.0 e", "2026-12-08 BUY 50@100.0 e",
                                     "2026-12-11 SELL 50@89.7 x"])
        self.assertEqual(w.book().realized(), px(-515.00))
        self.assertEqual(sorted(w.st().positions), ["fam-GGG"])
        self.assertEqual(w.journal("exit"), ["weekly close 89.50 under the stop 90.00 (15:50, 5-minute bars)"])
        ex = [r for r in w.journal_recs() if r.get("type") == "exit"][-1]
        self.assertEqual((ex["time"], ex["at"]), ("2026-12-11T15:50:20", "now"))

    def test_fam_weekly_close_holiday_week_thursday_early_close(self):
        fam = make_hold_model("fam_rules", "fam")
        self.assertEqual(fam.weekly_check_at(D("2026-12-24")), cal.from_et(D("2026-12-24"), 12 * 60 + 50, 20))
        self.assertEqual(fam.weekly_check_at(D("2026-12-23")), 0)
        self.assertEqual(fam.weekly_check_at(D("2026-12-18")), cal.from_et(D("2026-12-18"), 15 * 60 + 50, 20))
        self.assertEqual(make_hold_model("tam_rules", "tam").weekly_check_at(D("2026-12-24")), 0)
        w = World("hold_5m_fam_xmas", "fam_public", plan_stop)
        self._fam_plan(w, "FFF", "2026-12-18T21:30:00-05:00", "2026-12-23T16:00:00-05:00")
        for d, b in (("2026-12-18", (101.00, 102.00, 100.50, 101.00)), ("2026-12-21", (100.50, 101.00, 99.50, 100.00)),
                     ("2026-12-22", (98.00, 98.50, 94.00, 95.50)), ("2026-12-23", (94.00, 95.00, 89.00, 89.80)),
                     ("2026-12-24", (90.00, 92.50, 89.40, 90.50))):
            w.src.bar("FFF", d, *b)
        w.src.flat5("FFF", "2026-12-23", 89.50)
        w.src.flat5("FFF", "2026-12-24", 91.00)
        w.src.bar5("FFF", "2026-12-24", 12, 45, 90.20, 90.30, 89.40, 89.50)
        w.src.bar5("FFF", "2026-12-24", 12, 50, 89.50, 89.80, 89.40, 89.60)
        w.src.bar5("FFF", "2026-12-24", 12, 55, 89.70, 90.60, 89.60, 90.50)

        def syms():
            j, _ = read_json(hold_symbols_path(w.prod_root))
            return (j["symbols"], j["cores"])
        w.mgr.cycle(AT("2026-12-21", 9, 45))
        self.assertEqual(syms(), (["FFF"], {"h": ["FFF"]}))
        w.mgr.cycle(AT("2026-12-21", 16, 45))
        for d in ("2026-12-22", "2026-12-23"):
            w.day(d)
        self.assertEqual(syms(), (["FFF"], {"h": ["FFF"]}))
        w.day("2026-12-24")
        self.assertEqual(syms(), ([], {"h": []}))
        self.assertEqual(w.fills(), ["2026-12-21 BUY 50@100.0 e", "2026-12-24 SELL 50@89.7 x"])
        self.assertEqual(w.book().realized(), px(-515.00))
        self.assertEqual(w.journal("exit"), ["weekly close 89.50 under the stop 90.00 (12:50, 5-minute bars)"])

    def test_feed_bars_read_as_the_twin_reads_them(self):
        osa = scratch("hold_feed")
        os.makedirs(osa + "/market/feed/2026-12-11")
        b930, b935, pre = AT("2026-12-11", 9, 30), AT("2026-12-11", 9, 35), AT("2026-12-11", 9, 25)

        def line(s, ts, c, f):
            return ('{"k": "m", "s": "%s", "ts": %d, "o": 10.0, "h": 11.0, "l": 9.5, "c": %s, "v": 100.0, "f": %d}\n'
                    % (s, ts, json.dumps(c), f))
        path = osa + "/market/feed/2026-12-11/bars.jsonl"
        with open(path, "w") as f:
            f.write('{"k": "d", "s": "META", "d": "2026-12-10", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1, "f": 1}\n')
            f.write(line("META", pre, 9.0, 1) + line("META", b930, 10.2, 0) + line("META", b930, 10.5, 1) +
                    line("META", b935, 10.7, 1))
            f.write(line("META", AT("2026-12-10", 10, 0), 8.0, 1) + '{"k": "m", "s": "MS')
        src = OsaHoldSource(osa, "fam", "")
        v = src.bars5("META", D("2026-12-11"), AT("2026-12-11", 9, 40))
        # the bar of 09:25 too (A488): a core of the regular session leaves it out itself
        self.assertEqual([b.c for b in v], [px(9.0), px(10.5), px(10.7)])
        self.assertEqual(len(src.bars5("META", D("2026-12-11"), AT("2026-12-11", 9, 37))), 2)   # 09:35 not closed
        self.assertEqual(src.bars5("MS", D("2026-12-11"), AT("2026-12-11", 16, 0)), [])
        with open(path, "a") as f:
            f.write('", "ts": %d, "o": 5, "h": 5, "l": 5, "c": 5, "v": 1, "f": 1}\n' % b930)
        self.assertEqual(len(src.bars5("MS", D("2026-12-11"), AT("2026-12-11", 16, 0))), 1)   # the torn line, whole

    def test_sell_on_drop_true_and_false(self):
        for sod in (True, False):
            w = World("hold_drop_t" if sod else "hold_drop_f", "tam_public",
                      lambda j, sod=sod: j["hold"].update(sell_on_drop=sod))
            w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(55.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
            for d, b in (("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 50.60, 49.90, 50.10)),
                         ("2026-12-09", (51.00, 52.00, 50.80, 52.00)), ("2026-12-10", (53.00, 55.50, 52.80, 55.20))):
                w.src.bar("AAA", d, *b)
            w.day("2026-12-08")
            w.src.list.clear()   # out of the top 10
            w.day("2026-12-09")
            w.day("2026-12-10")
            self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e",
                                         "2026-12-09 SELL 50@51.0 x" if sod else "2026-12-10 SELL 50@55.0 t1"])
            self.assertEqual(w.book().realized(), px(50.00 if sod else 250.00))
        w = World("hold_drop_live", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(55.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        for d, b in (("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 50.60, 49.90, 50.10)),
                     ("2026-12-09", (51.00, 52.00, 50.80, 52.00)), ("2026-12-10", (53.00, 54.00, 52.80, 53.20))):
            w.src.bar("AAA", d, *b)
        w.day("2026-12-08")
        w.src.list.clear()
        j = w.config_json()
        j["hold"]["sell_on_drop"] = False
        w.write(j)
        w.mgr.cycle(AT("2026-12-09", 9, 45))
        w.mgr.cycle(AT("2026-12-09", 16, 45))
        w.day("2026-12-10")
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        self.assertEqual(w.journal("exit"), [])
        j = repo_core("tam_public")
        self.assertTrue(load_core_config(j)[0].hold.sell_on_drop)
        j["hold"]["sell_on_drop"] = "yes"
        self.assertIsNone(load_core_config(j)[0])


# ---- hold_ai, the AI hold core (test models only: no AI is called) ----

class CostStub(AiModel):
    """A model with a cost per call."""

    def __init__(self, d, cost):
        super().__init__()
        self.d, self.cost = d, cost
        self.calls = self.reviews = 0
        self.last_context = None

    def decide(self, prompt, context, folder, now):
        self.calls += 1
        self.last_context = context
        return ModelReply(ok=True, fresh=True, decision=self.d, cost_usd=self.cost)

    def review(self, prompt, context, staging, now):
        self.reviews += 1
        return ModelReply(error="no review here")

    def can_review(self):
        return True


def ai_plan(t, buy, stop, targets, size):
    e = {"ticker": t, "buy": buy, "targets": [{"price": x, "part": 1.0} for x in targets], "setup": "test setup",
         "reason": "[test] a test plan"}
    if stop > 0:
        e["stop"] = stop
    e.update(size)
    return e


def ai_bars(src):
    for s, rows in (("AAA", ((50.40, 50.60, 50.10, 50.50), (50.50, 50.60, 49.80, 50.10), (51.00, 51.50, 50.80, 51.20))),
                    ("BBB", ((0.50, 0.52, 0.49, 0.50), (0.50, 0.51, 0.49, 0.50), (0.50, 0.51, 0.49, 0.50))),
                    ("CCC", ((20.00, 20.20, 19.90, 20.10), (20.10, 20.20, 19.90, 20.00), (20.00, 20.20, 19.90, 20.00))),
                    ("DDD", ((10.00, 10.10, 9.90, 10.00), (10.00, 10.10, 9.90, 10.00)))):
        for d, b in zip(("2026-12-07", "2026-12-08", "2026-12-09"), rows):
            src.bar(s, d, *b)


def prompts(name):
    """Test prompt files (the twin ships none): the decision and the review prompt."""
    d = scratch(name + "_prompts")
    for f in ("hold_plan.md", "daily_review.md"):
        with open(os.path.join(d, f), "w") as x:
            x.write("test prompt\n")
    return d


def ai_core(extra=None):
    def edit(j):
        j["enabled"] = True
        j["ai"]["backend"] = "stub"
        if extra:
            extra(j)
    return edit


def with_memory(extra=None):
    """A223: the repo's hold AI cores ship "memory": false (one call a day, no evening review); a test of the memory
    or the review turns it on in its own config"""
    def edit(j):
        j["ai"]["memory"] = True
        if extra:
            extra(j)
    return edit


def small_caps(j):
    j["hold"].update(max_exposure=6000, plan_dollars=5000, max_open_plans=1)


class HoldAiCore(unittest.TestCase):
    def test_virtual_has_no_caps(self):
        """In virtual: no max_exposure, max_open_plans or min_price, only the cash. AAA 200 @ 50.00, BBB 1,000 @ 0.50,
        CCC $3,000 @ 20.00 = 150; DDD 100,000 @ 10.00 refused (cash). Cash 36,500. 12/09 the AI exits AAA at the open
        51.00: +200.00, recorded in its own memory; the review saves a version, cost 0.25 as an ai_review step."""
        w = World("hold_ai_virtual", "tam_ai", ai_core(with_memory(small_caps)), prompts("hold_ai_virtual"))
        ai_bars(w.src)
        day1 = CostStub({"schema": "hold_plan/1", "plans": [
            ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 200}), ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000}),
            ai_plan("CCC", 20.00, 0, [25.00], {"dollars": 3000}), ai_plan("DDD", 10.00, 9.00, [], {"shares": 100000})]},
            0.0)
        w.mgr.set_ai_model("h", day1)
        w.day("2026-12-08")
        want = ["2026-12-08 BUY 200@50.0 e", "2026-12-08 BUY 1000@0.5 e", "2026-12-08 BUY 150@20.0 e"]
        self.assertEqual(w.fills(), want)
        self.assertEqual(w.st().cash, px(36500.00))
        refused = w.journal("refused")
        self.assertEqual(len(refused), 1)
        self.assertTrue(refused[0].startswith("cash"))
        self.assertEqual(w.st().skipped, {})
        self.assertEqual((day1.last_context["risk"]["mode"], day1.last_context["book"]), ("own", "tam"))
        day2 = StubModel({"schema": "hold_plan/1", "exit": ["AAA"]})
        day2.set_review("# notes\nexits on the AI's own call\n", "", 0.25)
        w.mgr.set_ai_model("h", day2)
        w.day("2026-12-09")
        self.assertEqual(w.fills(), want + ["2026-12-09 SELL 200@51.0 x"])
        self.assertEqual(w.book().realized(), px(200.00))
        mem = w.core().ai_memory()
        tr = mem.trades()
        self.assertEqual([(t.symbol, t.setup, t.pnl) for t in tr], [("AAA", "test setup", 200.0)])
        self.assertEqual(mem.current_version(), "2026-12-09_1")
        self.assertEqual(w.st().ai_cost, 0.25)
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-09", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_cost_cap_and_plan_check(self):
        w = World("hold_ai_cap", "tam_ai", ai_core(with_memory(lambda j: j["ai"].update(max_cost_usd_per_day=1.0))),
                  prompts("hold_ai_cap"))
        ai_bars(w.src)
        good = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("CCC", 20.00, 18.00, [25.00], {})]}, 1.0)
        w.mgr.set_ai_model("h", good)
        w.day("2026-12-08")
        self.assertEqual((good.calls, good.reviews), (1, 0))
        self.assertEqual(w.fills(), ["2026-12-08 BUY 250@20.0 e"])   # plan_dollars 5,000 / 20.00
        steps = read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0]
        rv = [r for r in steps if r["type"] == "ai_review"][-1]
        self.assertEqual((rv["result"], rv["why"]), ("skipped", "max_cost_usd_per_day reached"))
        bad = CostStub({"schema": "hold_plan/9", "plans": [{"ticker": "AAA", "buy": 50.0, "stop": 45.0}]}, 0.0)
        w.mgr.set_ai_model("h", bad)
        w.mgr.cycle(AT("2026-12-09", 9, 45))
        op = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0]
              if r["type"] == "open" and r["day"] == "2026-12-09"][0]
        self.assertEqual(op["ai"]["result"], "rejected")
        self.assertNotIn("ai-2026-12-09-AAA", w.st().positions)

    def test_production_is_capped_in_virtual(self):
        w = World("hold_ai_prod", "tam_ai", ai_core(small_caps), prompts("hold_ai_prod"))
        with open(w.prod_root + "/cores/registry.json", "w") as f:
            f.write('{"production": "h"}\n')
        ai_bars(w.src)
        day1 = CostStub({"schema": "hold_plan/1", "plans": [
            ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 200}), ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000}),
            ai_plan("CCC", 20.00, 0, [25.00], {"dollars": 3000})]}, 0.0)
        w.mgr.set_ai_model("h", day1)
        w.day("2026-12-08")
        self.assertEqual(w.fills(), [])
        self.assertNotEqual(w.st().skipped, {})   # max_open_plans 1
        self.assertNotEqual(day1.last_context["risk"]["mode"], "own")
        op = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0]
              if r["type"] == "open" and r["day"] == "2026-12-08"][0]
        self.assertTrue(op["capped"])
        with open(w.prod_root + "/cores/registry.json", "w") as f:
            f.write('{"production": ""}\n')
        day2 = CostStub({"schema": "hold_plan/1", "plans": [ai_plan("DDD", 10.00, 9.00, [], {"shares": 100})]}, 0.0)
        w.mgr.set_ai_model("h", day2)
        w.day("2026-12-09")
        self.assertEqual(day2.last_context["risk"]["mode"], "own")

    def test_caps_apply_when_capped(self):
        self.assertFalse(hold_capped("hold_ai", "virtual"))
        self.assertTrue(hold_capped("hold_ai", "paper"))
        self.assertTrue(hold_capped("hold_ai", "live"))
        self.assertTrue(hold_capped("tam_rules", "virtual"))
        self.assertTrue(hold_capped("hold_ai", "virtual", True))
        c, e = load_core_config(repo_core("tam_ai"))
        self.assertEqual((c.model, c.enabled, c.ai.prompt_file), ("hold_ai", False, "hold_plan.md"))
        x = repo_core("tam_ai")
        x["run_mode"] = "paper"
        self.assertIsNone(load_core_config(x)[0])   # a hold core runs virtual only
        s = HoldSettings()
        s.virtual_cash, s.max_exposure, s.plan_dollars, s.max_open_plans = 50000.0, 6000.0, 5000.0, 1
        s.min_price = 1.0   # the AI hold cores' own core.json value (the default 0 is no price rule)

        def run(plans_json, capped):
            book = HoldBook(s)
            st = HoldStep(day=D("2026-12-08"), now=AT("2026-12-08", 9, 40) + 20, capped=capped)
            d = {"schema": "hold_plan/1", "plans": plans_json}
            self.assertEqual(validate_hold_plan(d), "")
            plans = hold_ai_plans(d, st.day, st.now, "tam")
            for p in plans:
                book.mark(p.symbol, p.entry_high)
            HoldAi(DAILY_LOW).on_open(book, st, plans)
            return book
        a = run([ai_plan("AAA", 50.00, 45.00, [60.00], {"shares": 200}), ai_plan("CCC", 20.00, 0, [], {})], True)
        self.assertEqual(len(a.state().skipped), 1)   # max_open_plans 1
        self.assertEqual(a.open_orders(), [])         # 10,000 over max_exposure 6,000
        self.assertEqual(run([ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000})], True).open_orders(), [])   # min_price
        self.assertEqual(len(run([ai_plan("BBB", 0.50, 0.40, [], {"shares": 1000})], False).open_orders()), 2)
        s.max_open_plans = 5
        two = [ai_plan("CCC", 20.00, 0, [], {"shares": 10}), ai_plan("CCC", 19.00, 0, [], {"shares": 10})]
        t = run(two, True)
        self.assertEqual(list(t.state().skipped.values()), ["the ticker is held by another plan"])
        v = run(two, False)
        self.assertEqual((v.state().skipped, len(v.state().positions)), ({}, 2))

    def test_validate_hold_plan(self):
        ok = {"schema": "hold_plan/1", "plans": [ai_plan("AAA", 50.0, 45.0, [60.0], {})], "exit": ["BBB"]}
        self.assertEqual(validate_hold_plan(ok), "")
        for d, why in (([], "not a JSON object"), ({"schema": "hold_plan/2"}, "schema is not hold_plan/1"),
                       ({"schema": "hold_plan/1", "exit": "AAA"}, "exit is not a list"),
                       ({"schema": "hold_plan/1", "plans": "AAA"}, "plans is not a list")):
            self.assertEqual(validate_hold_plan(d), why)
        # A468: the frame only; each plan is checked alone (hold_plan_error) and a bad one costs only itself
        self.assertEqual(validate_hold_plan({"schema": "hold_plan/1", "cancel": ["aaa"]}), "")
        for e, why in (({"ticker": "AAA"}, "no buy price"), ({"ticker": "aaa", "buy": 5}, "no valid ticker"),
                       ({"ticker": "AAA", "buy": 5, "stop": 6}, "the stop is not under the buy: it would sell at once"),
                       ({"ticker": "AAA", "buy": 5, "target": 4}, ""),   # rules 4: the AI's own target, as given
                       ({"ticker": "AAA", "buy": 5, "max_hold_days": 0}, ""),
                       ({"ticker": "AAA", "buy": True}, "buy is not a number >= 0"),
                       ({"ticker": "AAA", "buy": 5, "setup": 1}, "setup is not text")):
            self.assertEqual(hold_plan_error(e, D("2026-12-08")), why)
        p = hold_ai_plans({"schema": "hold_plan/1", "plans": [ai_plan("AAA", 50.0, 0, [], {}),
                                                              ai_plan("AAA", 49.0, 0, [], {"max_hold_days": 5})]},
                          D("2026-12-08"), AT("2026-12-08", 9, 40), "fam")
        self.assertEqual([x.id for x in p], ["ai-2026-12-08-AAA", "ai-2026-12-08-AAA-2"])
        self.assertEqual(cal.et_iso(p[0].max_hold), "2099-12-31T16:00:00")   # none given: no last day (A468)
        self.assertEqual(cal.et_iso(p[1].max_hold), "2026-12-13T16:00:00")
        # the stop at every bar unless it asks for the week's end, on either book (A468)
        self.assertEqual((p[0].stop_rule, p[0].entry_by), ("low", AT("2026-12-08", 16, 0)))

    def test_model_switch_keeps_the_book(self):
        w = World("hold_switch", "tam_public", plan_stop, prompts("hold_switch"))
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        for d, b in (("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 50.60, 49.90, 50.10)),
                     ("2026-12-09", (48.00, 48.50, 44.00, 46.00)), ("2026-12-10", (46.00, 47.00, 45.50, 46.50))):
            w.src.bar("AAA", d, *b)
        w.src.bar("CCC", "2026-12-09", 20.00, 20.20, 19.90, 20.10)
        w.src.bar("CCC", "2026-12-10", 20.10, 20.20, 19.90, 20.00)
        j = w.config_json()
        w.day("2026-12-08")
        j["model"] = "fam_rules"
        w.write(j)
        w.day("2026-12-09")
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        j["model"] = "hold_ai"
        j["hold"]["plan_dollars"] = 2000
        w.write(j)
        ai = StubModel({"schema": "hold_plan/1", "plans": [ai_plan("CCC", 20.00, 18.00, [25.00], {})]})
        w.mgr.set_ai_model("h", ai)
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-10 BUY 100@20.0 e"])
        self.assertEqual(sorted(w.st().positions), ["ai-2026-12-10-CCC", "tam-AAA"])
        models = [r["model"] for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if r["type"] in ("open", "close")]
        self.assertEqual(models, ["tam_rules", "tam_rules", "fam_rules", "fam_rules", "hold_ai", "hold_ai"])
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.set_ai_model("h", ai)
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_a_live_backend_is_a_stub_here(self):
        """No AI is called: a hold_ai core on another backend gets the stub, which answers no plans."""
        w = World("hold_ai_live_backend", "tam_ai", lambda j: j.update(enabled=True), prompts("hold_ai_live_backend"))
        j = w.config_json()
        j["ai"]["backend"] = "live"
        w.write(j)
        ai_bars(w.src)
        w.day("2026-12-08")
        self.assertEqual(w.st().positions, {})
        op = [r for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if r["type"] == "open"][0]
        self.assertEqual((op["ai"]["result"], op["ai"]["why"]), ("ok", "0 plans"))


# ---- HALT holds the hold cores' entries and average-down buys ----

class Halt(unittest.TestCase):
    def test_halt_holds_hold_buys_and_keeps_the_exits(self):
        """HALT from 12/09 09:00: no average-down buy, no new plan; 12/10 the stop still sells 50 @ 45.00: -250.00. The
        rebuild (no HALT set any more) gives the same book: the step records carry it."""
        w = World("hold_halt", "tam_public", plan_stop)
        aaa_adds(w.src, AverageDown.BARS)
        w.day("2026-12-08")
        w.mgr.set_halt(AT("2026-12-09", 9, 0), "HALT is on (test)")
        w.src.add(plan_json("tam-EEE", "EEE", "2026-12-08T20:30:00-05:00", 10.00, 9.00, [(12.00, 1.0)],
                            "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("EEE", "2026-12-08", 10.00, 10.10, 9.90, 10.00)
        w.src.bar("EEE", "2026-12-09", 10.00, 10.10, 9.80, 10.00)
        w.day("2026-12-09")
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@45.0 sl"])
        self.assertEqual(w.book().realized(), px(-250.00))
        self.assertFalse(w.book().mine("tam-EEE"))
        self.assertNotEqual(w.journal("halt"), [])
        self.assertIn("halt", w.core().status(AT("2026-12-10", 17, 0)))
        self.assertEqual(sum(1 for r in read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0] if "halt" in r), 4)
        live = w.book().to_json()
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-10", 17, 0))
        self.assertEqual(w.book().to_json(), live)

    def test_halt_from_its_own_time_on_5_minute_bars(self):
        def setup(src):
            src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(55.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR,
                              "", [(48.00, 0.25)]))
            src.add(plan_json("tam-BBB", "BBB", ISS, 30.00, 27.00, [(33.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
            src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50)
            src.bar("AAA", "2026-12-08", 50.40, 50.50, 47.50, 48.00)
            src.flat5("AAA", "2026-12-08", 48.00)
            for hh, mm, b in ((9, 30, (50.40, 50.50, 50.30, 50.40)), (9, 35, (50.40, 50.50, 50.30, 50.40)),
                              (9, 40, (50.30, 50.30, 50.30, 50.30)), (9, 45, (50.20, 50.30, 49.90, 50.10)),
                              (9, 50, (50.30, 50.30, 50.30, 50.30)), (9, 55, (50.30, 50.30, 50.30, 50.30)),
                              (10, 0, (48.50, 48.60, 47.50, 48.00))):
                src.bar5("AAA", "2026-12-08", hh, mm, *b)
            src.bar("BBB", "2026-12-07", 30.20, 30.40, 30.10, 30.20)
            src.bar("BBB", "2026-12-08", 30.20, 30.40, 29.80, 30.10)
            src.flat5("BBB", "2026-12-08", 30.20)
            src.bar5("BBB", "2026-12-08", 10, 30, 30.10, 30.20, 29.80, 30.00)
        c = World("hold_halt5_ctl", "tam_public", plan_stop)
        setup(c.src)
        c.day("2026-12-08")
        f = " ".join(c.fills())
        for x in ("BUY 50@50.0 e", "@48.0 a1", "@30.0 e"):
            self.assertIn(x, f)
        w = World("hold_halt5", "tam_public", plan_stop)
        setup(w.src)
        w.mgr.set_halt(AT("2026-12-08", 10, 0), "HALT is on (test)")
        w.day("2026-12-08")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e"])
        self.assertIn("HALT: no entry or average-down buy", w.journal("cancel"))
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)


# ---- stock splits (A433). SSS: entry 100.00, stop 90.00, targets 110 (1/3), 120 (1/2), 130; bought 12/08, 2,500 /
# 100.00 = 25 shares, cost 2,500, cash 47,500; the last close of before the split 104.00 (12/09).
def sss(src):
    src.add(plan_json("tam-SSS", "SSS", ISS, 100.00, 90.00, [(110.00, 1.0 / 3), (120.00, 0.5), (130.00, 1.0)],
                      "2026-12-11T16:00:00-05:00", FAR))
    src.bar("SSS", "2026-12-07", 101.00, 101.50, 100.50, 101.00)
    src.bar("SSS", "2026-12-08", 101.00, 102.00, 99.00, 101.00)
    src.bar("SSS", "2026-12-09", 102.00, 105.00, 101.00, 104.00)


class Splits(unittest.TestCase):
    def test_a_forward_split_keeps_the_position(self):
        """4 for 1 on 12/10: 100 shares, cost 2,500 as before (25.00 a share), stop 22.50, targets 27.50 / 30.00 /
        32.50. The 12/09 bar is still at the old scale (104.00): the mark is 26.00. 12/10 trades 26.00 to 27.60: the old
        stop of 90.00 would have sold everything at 26.00; instead Sell 1 sells round(100 / 3) = 33 @ 27.50 = 907.50,
        the cost of 33 = 825: +82.50. Cash 48,407.50; 67 x 27.20 = 1,822.40: equity 50,229.90. The next days change
        nothing more (applied once), also after a restart and after a rebuild from steps.jsonl."""
        w = World("hold_split_fwd", "tam_public", plan_stop)
        sss(w.src)
        w.src.bar("SSS", "2026-12-10", 26.00, 27.60, 25.80, 27.20)
        w.src.bar("SSS", "2026-12-11", 27.20, 27.40, 26.80, 27.00)
        w.src.split_list = [Split("SSS", "2026-12-10", 4, 1), Split("ZZZ", "2026-12-10", 2, 1)]
        w.day("2026-12-08")
        w.day("2026-12-09")
        self.assertEqual(w.equity(), px(47500.00 + 25 * 104.00))
        self.assertEqual(w.st().positions["tam-SSS"].shares, 25)
        w.mgr.cycle(AT("2026-12-10", 9, 45))
        p = w.st().positions["tam-SSS"]
        self.assertEqual(p.shares, 100)
        self.assertEqual(p.bought, 100)
        self.assertEqual(p.cost, px(2500.00))
        self.assertEqual(p.stop, px(22.50))
        self.assertEqual(p.plan.targets[0].price, px(27.50))
        self.assertEqual(w.book().mark_of("SSS"), px(26.00))
        self.assertEqual(w.equity(), px(50100.00))   # the split itself makes and loses nothing
        w.mgr.cycle(AT("2026-12-10", 16, 45))
        self.assertEqual(w.fills(), ["2026-12-08 BUY 25@100.0 e", "2026-12-10 SELL 33@27.5 t1"])
        self.assertEqual(w.book().realized(), px(82.50))
        self.assertEqual(w.equity(), px(50229.90))
        w.restart()
        w.day("2026-12-11")
        self.assertEqual(w.st().positions["tam-SSS"].shares, 67)
        self.assertEqual(len(w.journal("split")), 1)
        before = json.dumps(w.book().to_json(), sort_keys=True)
        os.remove(w.prod_root + "/cores/h/hold/book.json")
        w.restart()
        w.mgr.cycle(AT("2026-12-11", 17, 0))
        self.assertEqual(json.dumps(w.book().to_json(), sort_keys=True), before)

    def test_a_reverse_split_pays_the_fraction_in_cash(self):
        """1 for 10 on 12/10: 25 shares are 2.5: 2 shares and half a share in cash at the new price, 0.5 x 1,040 =
        520, its cost 2,500 x 0.5 / 2.5 = 500: +20. Stop 900. The provider has already adjusted the 12/09 bar
        (1,040.00): taken as it is."""
        w = World("hold_split_rev", "tam_public", plan_stop)
        sss(w.src)
        w.src.split_list = [Split("SSS", "2026-12-10", 1, 10)]
        w.day("2026-12-08")
        w.day("2026-12-09")
        w.src.bar("SSS", "2026-12-09", 1020.00, 1050.00, 1010.00, 1040.00)
        w.src.bar("SSS", "2026-12-10", 1040.00, 1050.00, 1000.00, 1010.00)
        w.day("2026-12-10")
        p = w.st().positions["tam-SSS"]
        self.assertEqual(p.shares, 2)
        self.assertEqual(p.cost, px(2000.00))
        self.assertEqual(p.realized, px(20.00))
        self.assertEqual(p.stop, px(900.00))
        self.assertEqual(w.st().cash, px(48020.00))
        self.assertEqual(w.equity(), px(50040.00))   # 48,020 + 2 x 1,010

    def test_a_waiting_plan_takes_the_split_once(self):
        """A plan not bought yet: issued before the ex date (12/08, 4 for 1), it buys at the new scale, 2,500 / 25.00
        = 100 shares; the plan run's own copy, already at the new scale ("splits"), is not divided again."""
        for carried in (False, True):
            w = World("hold_split_wait" + ("1" if carried else "0"), "tam_public", plan_stop)
            k = 0.25 if carried else 1
            p = plan_json("tam-SSS", "SSS", ISS, 100.00 * k, 90.00 * k, [(110.00 * k, 1.0)],
                          "2026-12-11T16:00:00-05:00", FAR)
            if carried:
                p["splits"] = ["2026-12-08"]
            w.src.add(p)
            w.src.bar("SSS", "2026-12-07", 101.00, 101.50, 100.50, 101.00)
            if carried:
                w.src.bar("SSS", "2026-12-07", 25.25, 25.40, 25.10, 25.25)
            w.src.bar("SSS", "2026-12-08", 25.20, 25.50, 24.80, 25.30)
            w.src.split_list = [Split("SSS", "2026-12-08", 4, 1)]
            w.day("2026-12-08")
            self.assertEqual(w.fills(), ["2026-12-08 BUY 100@25.0 e"])
            self.assertEqual(w.st().positions["tam-SSS"].stop, px(22.50))

    def test_the_splits_file_refuses_bad_rows(self):
        d = scratch("splits_file")
        s, why = load_splits(d + "/none.json")
        self.assertIsNone(s)
        self.assertTrue(why)
        atomic_write(d + "/s.json", json.dumps({"schema": "splits/1", "splits": [
            {"symbol": "B", "ex_date": "2026-12-11", "new_rate": 1, "old_rate": 10},
            {"symbol": "A", "ex_date": "2026-12-10", "new_rate": 3, "old_rate": 2},
            {"symbol": "A", "ex_date": "2026-12-10", "new_rate": 3, "old_rate": 2},
            {"symbol": "C", "ex_date": "2026-12-10", "new_rate": 0, "old_rate": 2},
            {"symbol": "D", "ex_date": None, "new_rate": 2, "old_rate": 1},
            {"symbol": "E", "ex_date": "2026-12-10", "new_rate": 1, "old_rate": 1}]}))
        s, why = load_splits(d + "/s.json")
        self.assertEqual([x.symbol for x in s], ["A", "B"])
        whole, frac = split_qty(33, s[0])
        self.assertEqual(whole, 49)
        self.assertAlmostEqual(frac, 0.5)
        self.assertEqual(split_qty(30, s[0]), (45, 0.0))
        atomic_write(d + "/t.json", json.dumps({"splits": []}))
        s, why = load_splits(d + "/t.json")
        self.assertIsNone(s)


def bars_of(src, sym, rows):
    for d, b in rows:
        src.bar(sym, d, *b)


def rebuilt(w, at):
    """The book rebuilt from steps.jsonl (book.json removed) after one more cycle at `at`."""
    os.remove(w.prod_root + "/cores/h/hold/book.json")
    w.restart()
    w.mgr.cycle(at)
    return json.dumps(w.book().to_json(), sort_keys=True)


class ReviewFixes(unittest.TestCase):
    """A434-A439 (the 12/23 review batch): slots, model stops, limit sales, missed evenings, no bars, dividends and
    the step's own fill rules."""

    def test_a434_a_plan_stopped_on_its_own_stop_keeps_the_disaster_stop(self):
        """The model stops its plan on the plan's own stop 47.00, the core's rule is the 10% disaster stop under the
        last leg (46.00 x 0.9 = 41.40): the position is not sold, keeps 41.40, buys no average-down leg (46.00) any
        more, and still reaches its target. A step record without "rules" (made before A434) is rebuilt under the old
        rule: sold."""
        w = World("hold_h6", "tam_public")
        p = plan_json("tam-AAA", "AAA", ISS, 50.00, 47.00, [(55.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR, "",
                      [(46.00, 0.5)])
        w.src.add(p)
        bars_of(w.src, "AAA", [("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 49.00, 49.50)),
                               ("2026-12-09", (49.00, 49.50, 46.50, 47.50)),
                               ("2026-12-10", (47.50, 48.00, 45.50, 47.20)),   # through the leg's 46.00, over 41.40
                               ("2026-12-11", (48.00, 55.50, 47.80, 55.20))])
        w.day("2026-12-08")
        w.day("2026-12-09")
        p.update(status="STOPPED", closed="2026-12-09T15:30:00-05:00", close_reason="Stop hit at 47.00")
        w.src.add(p)
        w.day("2026-12-10")
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        self.assertEqual(w.st().positions["tam-AAA"].stop, px(41.40))
        w.day("2026-12-11")
        f = w.fills()
        self.assertEqual(len(f), 2)
        self.assertEqual(f[0], "2026-12-08 BUY 50@50.0 e")
        self.assertTrue(f[1].startswith("2026-12-11 SELL 50@55.0"))
        self.assertEqual(w.journal("exit"), [])
        # the same days as an older version recorded them: no "rules" in the step records
        recs = read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")[0]
        with open(w.prod_root + "/cores/h/hold/steps.jsonl", "w") as fh:
            for r in recs:
                r.pop("rules", None)
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        rebuilt(w, AT("2026-12-11", 17, 0))
        exits = w.journal("exit")
        self.assertTrue(exits and exits[0] == "the model ended the plan: Stop hit at 47.00")

    def test_a434_a_plan_waits_for_a_free_slot_until_its_buy_by(self):
        """With one slot, BBB waits while AAA holds it, is bought the morning after AAA sold, and CCC, whose buy-by
        passed meanwhile, is never bought."""
        w = World("hold_slot", "tam_public", lambda j: j["hold"].__setitem__("max_open_plans", 1))
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(52.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR,
                            "", (), 90))
        w.src.add(plan_json("tam-CCC", "CCC", ISS, 10.00, 9.00, [(12.00, 1.0)], "2026-12-08T16:00:00-05:00", FAR,
                            "", (), 85))
        w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, [(25.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR,
                            "", (), 80))
        for d in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"):
            w.src.bar("BBB", d, 20.00, 20.20, 19.90, 20.00)
            w.src.bar("CCC", d, 10.00, 10.10, 9.90, 10.00)
        bars_of(w.src, "AAA", [("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 49.00, 49.50)),
                               ("2026-12-09", (50.00, 52.50, 49.80, 52.20))])
        w.day("2026-12-08")
        self.assertEqual(len(w.journal("wait")), 2)
        self.assertEqual(w.st().skipped, {})
        w.day("2026-12-09")
        w.day("2026-12-10")
        self.assertIn("tam-BBB", w.st().positions)
        self.assertGreater(w.st().positions["tam-BBB"].shares, 0)
        self.assertFalse(w.book().mine("tam-CCC"))

    def test_a434_an_old_slot_skip_is_offered_again(self):
        """BBB was skipped for good by an older version: it is offered the slot again (not under rules 1)."""
        import copy
        w = World("hold_oldskip", "tam_public", lambda j: j["hold"].__setitem__("max_open_plans", 1))
        w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, [(25.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("BBB", "2026-12-07", 20.00, 20.20, 19.90, 20.00)
        w.src.bar("BBB", "2026-12-08", 20.00, 20.20, 19.90, 20.00)
        w.src.ok = False
        w.mgr.cycle(AT("2026-12-07", 9, 45))   # loads the core; the plan book is not read
        b = copy.deepcopy(w.book())
        b.state().skipped["tam-BBB"] = "10 plans open already"
        p = w.src.list[0]
        old = copy.deepcopy(b)
        s = HoldStep(now=AT("2026-12-08", 9, 45), day=D("2026-12-08"), enabled=True, plans_ok=True)
        rules = HoldRules("tam_rules", DAILY_LOW, True)
        rules.on_open(b, s, [p])
        self.assertIn("tam-BBB", b.state().positions)
        self.assertNotIn("tam-BBB", b.state().skipped)
        s.rules = 1
        rules.on_open(old, s, [p])
        self.assertNotIn("tam-BBB", old.state().positions)

    def test_a436_a_limit_sale_waits_for_its_limit(self):
        """The owner's sell limit is kept: offered at 52.00 each day (not sold at the 12/09 open 51.00), the stop works
        meanwhile, and the sale fills on 12/10. A rebuild gives the same book."""
        w = World("hold_limit_sale", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        bars_of(w.src, "AAA", [("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 49.00, 49.50)),
                               ("2026-12-09", (51.00, 51.50, 50.00, 51.20)), ("2026-12-10", (51.00, 52.40, 50.80, 52.10))])
        w.day("2026-12-08")
        hold_request(w, "20261208T170000-0001", "2026-12-08T17:00:00", {"symbol": "AAA", "action": "sell", "limit": 52.0})
        w.mgr.cycle(AT("2026-12-08", 17, 5))
        w.mgr.cycle(AT("2026-12-09", 9, 45))
        self.assertEqual(len(w.book().open_orders("AAA")), 2)   # the limit and the stop
        w.mgr.cycle(AT("2026-12-09", 16, 45))
        self.assertEqual(w.st().positions["tam-AAA"].shares, 50)
        w.day("2026-12-10")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@52.0 x"])
        live = json.dumps(w.book().to_json(), sort_keys=True)
        self.assertEqual(rebuilt(w, AT("2026-12-10", 17, 0)), live)

    def test_a436_a_missed_evening_step_runs_late(self):
        """The manager is down from 12/08 noon to 12/09 02:00: 12/08's orders are filled on 12/08's own bars, before
        12/09's morning step. Before, the day's fills and stops were lost."""
        w = World("hold_missed", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        bars_of(w.src, "AAA", [("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 49.00, 49.50))])
        w.mgr.cycle(AT("2026-12-08", 9, 45))
        w.restart()
        w.mgr.cycle(AT("2026-12-09", 2, 0))
        self.assertEqual(w.st().last_close, "2026-12-08")
        self.assertEqual(w.fills(), ["2026-12-08 BUY 50@50.0 e"])
        steps = w.st().steps
        w.mgr.cycle(AT("2026-12-09", 2, 1))
        self.assertEqual(w.st().steps, steps)

    def test_a436_no_price_bars_is_said(self):
        """A held stock with no price bar for the day is said (the manager raises one alert a day)."""
        w = World("hold_nobar", "tam_public")
        aaa(w.src)
        w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, [(25.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        w.src.bar("BBB", "2026-12-07", 20.00, 20.20, 19.90, 20.00)
        w.day("2026-12-08")
        w.mgr.cycle(AT("2026-12-08", 16, 46))
        self.assertIn("h", w.mgr.warnings())
        self.assertIn("for BBB:", w.mgr.warnings()["h"][1])
        w.src.bar("BBB", "2026-12-09", 20.00, 20.20, 19.90, 20.00)
        w.day("2026-12-09")
        w.mgr.cycle(AT("2026-12-09", 16, 46))
        self.assertNotIn("h", w.mgr.warnings())

    def test_a439_a_dividend_is_paid_once(self):
        """50 AAA bought 12/08; a dividend of 0.40 with ex date 12/09 pays 50 x 0.40 = 20.00 once, and counts in the
        result; the one of 12/08 (bought that day: too late) pays nothing. A rebuild gives the same book."""
        w = World("hold_dividend", "tam_public")
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        for d in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"):
            w.src.bar("AAA", d, 50.00, 50.50, 49.00, 50.00)
        w.src.dividend_list = [Dividend("AAA", "2026-12-08", 0.30), Dividend("AAA", "2026-12-09", 0.40),
                               Dividend("ZZZ", "2026-12-09", 1.0)]
        w.day("2026-12-08")
        cash = w.st().cash
        w.day("2026-12-09")
        w.day("2026-12-10")
        self.assertEqual(w.st().cash, cash + px(20.00))
        self.assertEqual(w.book().realized(), px(20.00))
        self.assertEqual(len(w.journal("dividend")), 1)
        live = json.dumps(w.book().to_json(), sort_keys=True)
        w.src.dividend_list = []
        self.assertEqual(rebuilt(w, AT("2026-12-10", 17, 0)), live)

    def test_a435_hold_fills_by_the_steps_own_rules(self):
        """The evening step takes the fill rules of etc/virtual_fills.json and keeps them in its record, so a rebuild
        gives the same fills after the file is gone. AAA's limit 50.00 is only touched on 12/08 and traded through on
        12/09."""
        w = World("hold_fills", "tam_public")
        os.makedirs(w.prod_root + "/etc", exist_ok=True)
        with open(w.prod_root + "/etc/virtual_fills.json", "w") as fh:
            fh.write('{"changes": [{"since": "2026-12-01 00:00", "mode": "realistic"}]}')
        w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, [(60.00, 1.0)], "2026-12-11T16:00:00-05:00", FAR))
        bars_of(w.src, "AAA", [("2026-12-07", (50.40, 50.60, 50.10, 50.50)), ("2026-12-08", (50.50, 51.00, 50.00, 50.40)),
                               ("2026-12-09", (50.50, 51.00, 49.00, 49.50))])
        w.day("2026-12-08")
        self.assertEqual(w.fills(), [])
        w.day("2026-12-09")
        self.assertEqual(w.fills(), ["2026-12-09 BUY 50@50.0 e"])
        live = json.dumps(w.book().to_json(), sort_keys=True)
        os.remove(w.prod_root + "/etc/virtual_fills.json")
        self.assertEqual(rebuilt(w, AT("2026-12-09", 17, 0)), live)



if __name__ == "__main__":
    unittest.main()
