# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Level 2 for trading (docs/level2.md): the check of each level2_mode, the session's decisions and refusals, the
reader of the depth job's file (newest at or before, stale, never the future), the recorded source a restart answers
from, the AI context section, and the settings. Synthetic books of invented tickers."""
import json
import os
import unittest

from osa.broker import OrderIntent, OrderType, Purpose
from osa.calendar import market as cal
from osa.core.json_io import read_jsonl
from osa.core.types import Side, px
from osa.cores import level2_context
from osa.settings.settings import CoreConfig, TradeSettings, load_core_config
from osa.trading.level2_book import (BookRead, FileLevel2Source, FixedLevel2Source, Level2File, book_read_from_json,
                                     book_read_json, level2_day_path, level2_wanted, level2_wanted_flag_path,
                                     level2_wanted_path)
from osa.trading.session import Session, level2_check

from . import scen
from .scen import scratch


def entry(s, side, price, q, stop):
    return OrderIntent(symbol=s, side=side, type=OrderType.Limit, limit=px(price), qty=q, purpose=Purpose.Entry,
                       risk_stop=px(stop))


def book(ratio, full):
    return BookRead(known=True, t=scen.at(10, 0), ratio=ratio, full_book=full, imbalance="balanced", spread="normal",
                    spread_pct=0.3)


def none(why="no book read"):
    return BookRead(why=why)


def cfg(mode):
    c = CoreConfig(name="t")
    t = c.trade
    t.max_position_dollars, t.max_risk_per_trade, t.max_daily_loss = 5000, 100, 300
    t.max_total_exposure, t.max_open_positions, t.max_trades_per_day = 100000, 20, 0
    t.level2_mode = mode
    return c


def decisions(out, kind):
    return [d for d in read_jsonl(os.path.join(out, "decisions.jsonl"))[0] if d.get("type") == kind]


def line(p, t, sym, ratio, full, bk="level2"):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps({"t": t, "time": cal.et_iso(t)[:19], "symbol": sym, "book": bk, "ratio": ratio,
                            "near_ratio": 1.2, "spread_pct": 0.25, "full_book": full, "imbalance": "balanced",
                            "spread": "normal", "wall_above": False, "wall_below": True}) + "\n")


class Level2(unittest.TestCase):
    def test_check_modes(self):
        t = TradeSettings()
        self.assertEqual((t.level2_mode, t.level2_max_age_sec, t.level2_min_bid_ask_ratio), ("shadow", 120, 2.0))
        for m in ("shadow", "enforce"):
            t.level2_mode = m
            self.assertTrue(level2_check(t, Side.Buy, book(0.7, "sellers_lead")))
            self.assertTrue(level2_check(t, Side.Buy, book(0.4, "sellers_strong")))
            self.assertEqual(level2_check(t, Side.Buy, book(1.0, "balanced")), "")
            self.assertEqual(level2_check(t, Side.Buy, book(2.5, "buyers_strong")), "")
            self.assertTrue(level2_check(t, Side.Short, book(1.4, "buyers_lead")))
            self.assertEqual(level2_check(t, Side.Short, book(0.4, "sellers_strong")), "")
            self.assertEqual(level2_check(t, Side.Buy, none()), "")
        self.assertEqual(level2_check(t, Side.Buy, book(0.7, "sellers_lead")),
                         "sellers lead the book (sellers_lead, bid / ask ratio 0.70)")
        t.level2_mode = "require_buyers_strong"
        self.assertEqual(level2_check(t, Side.Buy, book(2.0, "buyers_strong")), "")
        self.assertEqual(level2_check(t, Side.Buy, book(3.1, "buyers_strong")), "")
        self.assertEqual(level2_check(t, Side.Buy, book(1.9, "buyers_lead")), "bid / ask ratio 1.90 under 2.00")
        self.assertEqual(level2_check(t, Side.Buy, none("stale: 300 s old")), "no fresh book (stale: 300 s old)")
        self.assertTrue(level2_check(t, Side.Buy, book(0, "unknown")))
        self.assertEqual(level2_check(t, Side.Short, book(0.5, "sellers_strong")), "")
        self.assertTrue(level2_check(t, Side.Short, book(0.6, "sellers_lead")))
        t.level2_min_bid_ask_ratio = 1.5
        self.assertEqual(level2_check(t, Side.Buy, book(1.6, "buyers_lead")), "")
        t.level2_mode = "off"
        self.assertEqual(level2_check(t, Side.Buy, book(0.1, "sellers_strong")), "")

    def test_session_shadow_enforce_require(self):
        src = FixedLevel2Source({"QZSL": book(0.6, "sellers_lead"), "QZBY": book(2.4, "buyers_strong"),
                                 "QZEV": book(1.1, "balanced")})
        now = scen.at(10, 1)
        out = scratch("l2_shadow")
        s = Session(cfg("shadow"), out, scen.day())
        s.set_level2(src)
        for sym in ("QZSL", "QZNO", "QZBY"):
            self.assertTrue(s.submit(entry(sym, Side.Buy, 10, 10, 9.5), now).ok)
        d = decisions(out, "level2")
        self.assertEqual([x["filter"] for x in d], ["shadow_would_refuse", "no_level2", "pass"])
        self.assertEqual(d[0]["book"]["full_book"], "sellers_lead")
        self.assertEqual(len(decisions(out, "level2_at_entry")), 3)
        self.assertFalse(s.submit(entry("QZSL", Side.Buy, 10, 10, 9.5), now + 60).ok)
        self.assertEqual(len(decisions(out, "level2")), 3)   # once a symbol and verdict
        out = scratch("l2_enforce")
        s = Session(cfg("enforce"), out, scen.day())
        s.set_level2(src)
        r = s.submit(entry("QZSL", Side.Buy, 10, 10, 9.5), now)
        self.assertFalse(r.ok)
        self.assertTrue(r.reason.startswith("level2: sellers lead the book"))
        self.assertTrue(s.submit(entry("QZNO", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertTrue(s.submit(entry("QZEV", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertEqual(len(decisions(out, "level2_at_entry")), 2)
        out = scratch("l2_require")
        s = Session(cfg("require_buyers_strong"), out, scen.day())
        s.set_level2(src)
        self.assertTrue(s.submit(entry("QZBY", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertFalse(s.submit(entry("QZEV", Side.Buy, 10, 10, 9.5), now).ok)
        r = s.submit(entry("QZNO", Side.Buy, 10, 10, 9.5), now)
        self.assertEqual(r.reason, "level2: no fresh book (no book read)")

        class Wants(FixedLevel2Source):
            def __init__(self, m):
                super().__init__(m)
                self.asked = []

            def want(self, symbol, now):
                self.asked.append(symbol)
        # 12/24: the refusal for no fresh book asks for the book (the wanted list); a refusal on a book that was read
        # (QZEV) and a shadow core's missing book do not
        w = Wants(src.m)
        s = Session(cfg("require_buyers_strong"), scratch("l2_wanted"), scen.day())
        s.set_level2(w)
        self.assertFalse(s.submit(entry("QZEV", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertFalse(s.submit(entry("QZXR", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertEqual(w.asked, ["QZXR"])
        sh = Session(cfg("shadow"), scratch("l2_wanted_shadow"), scen.day())
        sh.set_level2(w)
        self.assertTrue(sh.submit(entry("QZRG", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertEqual(len(w.asked), 1)
        out = scratch("l2_off")
        s = Session(cfg("off"), out, scen.day())
        s.set_level2(src)
        self.assertTrue(s.submit(entry("QZSL", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertEqual((decisions(out, "level2"), decisions(out, "level2_at_entry")), ([], []))
        out = scratch("l2_ai")
        c = cfg("require_buyers_strong")
        c.model = "ai_trader"
        s = Session(c, out, scen.day())
        s.set_level2(src)
        self.assertTrue(s.submit(entry("QZNO", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertTrue(s.submit(entry("QZSL", Side.Buy, 10, 10, 9.5), now).ok)
        self.assertEqual(decisions(out, "level2"), [])
        self.assertEqual(len(decisions(out, "level2_at_entry")), 2)
        s = Session(cfg("require_buyers_strong"), scratch("l2_nosrc"), scen.day())
        self.assertTrue(s.submit(entry("QZNO", Side.Buy, 10, 10, 9.5), now).ok)

    def test_file_newest_stale_never_future(self):
        root = scratch("l2_file")
        p = level2_day_path(root, scen.day())
        self.assertIn("/var/level2/", p)
        line(p, scen.at(10, 0), "QZAB", 0.6, "sellers_lead")
        line(p, scen.at(10, 1), "QZAB", 2.2, "buyers_strong")
        line(p, scen.at(10, 3), "QZAB", 0.4, "sellers_strong")
        line(p, scen.at(10, 1), "QZON", 3.0, "buyers_strong", "level1")
        f = Level2File(p)
        b = f.latest("QZAB", scen.at(10, 2), 120)
        self.assertTrue(b.known)
        self.assertEqual((b.ratio, b.age_sec, b.wall_below), (2.2, 60, True))
        self.assertFalse(f.latest("QZAB", scen.at(9, 59), 120).known)
        old = f.latest("QZAB", scen.at(10, 10), 120)
        self.assertEqual((old.known, old.why), (False, "stale: 420 s old"))
        self.assertFalse(f.latest("QZON", scen.at(10, 2), 120).known)
        self.assertFalse(f.latest("QZZZ", scen.at(10, 2), 120).known)
        line(p, scen.at(10, 9), "QZAB", 1.0, "balanced")
        self.assertTrue(f.latest("QZAB", scen.at(10, 10), 120).known)

    def test_wanted_list_only_while_the_flag_is_there(self):
        root = scratch("l2_wanted_file")
        day = scen.day()
        src = FileLevel2Source(root, day)
        src.want("QZAA", scen.at(10, 0))   # no flag: nothing written
        self.assertFalse(os.path.exists(level2_wanted_path(root, day)))
        os.makedirs(os.path.dirname(level2_wanted_flag_path(root)), exist_ok=True)
        open(level2_wanted_flag_path(root), "w").close()
        src.want("QZAA", scen.at(10, 0) + 10)   # the same minute: once a minute at most
        self.assertFalse(os.path.exists(level2_wanted_path(root, day)))
        src.want("QZAA", scen.at(10, 1))
        src.want("QZBB", scen.at(10, 2))
        with open(level2_wanted_path(root, day)) as f:
            j = json.load(f)
        self.assertEqual(j["schema"], "level2_wanted/1")
        self.assertEqual(level2_wanted(root, day, scen.at(10, 3)), ["QZBB", "QZAA"])   # newest first
        self.assertEqual(level2_wanted(root, day, scen.at(10, 1) + 901), ["QZBB"])     # the old ones drop off
        src.want("QZCC", scen.at(10, 17))   # QZAA 16 min old drops off; QZBB 15 min stays
        with open(level2_wanted_path(root, day)) as f:
            self.assertEqual(sorted(json.load(f)["symbols"]), ["QZBB", "QZCC"])

    def test_recorded_source_answers_a_restart_the_same(self):
        root = scratch("l2_rec")
        p, inputs = level2_day_path(root, scen.day()), os.path.join(root, "inputs.jsonl")
        line(p, scen.at(10, 0), "QZAB", 0.6, "sellers_lead")
        s = FileLevel2Source(root, scen.day(), inputs)
        self.assertTrue(s.get("QZAB", scen.at(10, 1), 120).known)
        self.assertFalse(s.get("QZXY", scen.at(10, 1), 120).known)
        self.assertEqual(sum(1 for r in read_jsonl(inputs)[0] if r.get("type") == "level2"), 2)
        os.remove(p)
        line(p, scen.at(10, 0), "QZAB", 3.0, "buyers_strong")
        again = FileLevel2Source(root, scen.day(), inputs)
        b = again.get("QZAB", scen.at(10, 1), 120)
        self.assertEqual((b.known, b.ratio, b.full_book), (True, 0.6, "sellers_lead"))
        self.assertFalse(again.get("QZXY", scen.at(10, 1), 120).known)
        j = book_read_from_json(book_read_json(b))
        self.assertEqual((j.known, j.ratio, j.full_book, j.age_sec), (True, b.ratio, b.full_book, b.age_sec))
        n = book_read_from_json(book_read_json(none("stale: 9 s old")))
        self.assertEqual((n.known, n.why), (False, "stale: 9 s old"))

    def test_ai_context_section(self):
        level2_context.publish("", 0)
        self.assertIn("missing", level2_context.context_for(["QZAB"]))
        root = scratch("l2_ctx")
        line(level2_day_path(root, cal.to_et(scen.at(10, 0)).date), scen.at(10, 0), "QZAB", 2.5, "buyers_strong")
        try:
            level2_context.publish(root, scen.at(10, 1))
            c = level2_context.context_for(["QZAB", "QZXY"])
            self.assertNotIn("missing", c)
            self.assertEqual(c["symbols"]["QZAB"]["full_book"], "buyers_strong")
            self.assertEqual(c["symbols"]["QZAB"]["ratio"], 2.5)
            self.assertIn("missing", c["symbols"]["QZXY"])
            self.assertEqual(c["max_age_sec"], 120)
            self.assertIn("missing", level2_context.context_for([]))
        finally:
            level2_context.publish("", 0)

    def test_settings_parse_and_refuse(self):
        def base():
            return {"name": "t1", "run_mode": "virtual", "model": "sip_rules", "settings": {}}
        j = base()
        j["settings"].update(level2_mode="require_buyers_strong", level2_max_age_sec=90, level2_min_bid_ask_ratio=2.5)
        c, errs = load_core_config(j)
        self.assertIsNotNone(c, errs)
        self.assertEqual((c.trade.level2_mode, c.trade.level2_max_age_sec, c.trade.level2_min_bid_ask_ratio),
                         ("require_buyers_strong", 90, 2.5))
        self.assertEqual(load_core_config(base())[0].trade.level2_mode, "shadow")
        for k, v in (("level2_mode", "on"), ("level2_max_age_sec", 5), ("level2_min_bid_ask_ratio", 0.5)):
            x = base()
            x["settings"][k] = v
            self.assertIsNone(load_core_config(x)[0])


if __name__ == "__main__":
    unittest.main()
