# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The re-check of the hot list's reaction watches (osa.data.news.hot_list recheck_watches, the engine's
news_hot_list.h, off as shipped). Monday 2026-12-21 (EST, UTC-5): the items are published 10:00 ET and seen 10:01 ET
(t0); the window ends 10:00 + react_window_min 60 = 11:00. The bars are the market feed's bars1m files, read by
FileMarket. Invented tickers: QZUP answers the news, QZFL stays flat, QZNB has no bars.

QZUP: 09:30-10:00 (31 bars) at 10.00 on 1000 shares (vwap 10); 10:01 at 10.10 on 3000 (vwap 10.10); 10:02 at 10.35
on 6000 (vwap 10.30); 10:03-11:29 back at 9.90 on 1000. QZFL: 09:30-11:29 at 10.00 on 1000 (vwap 10).
For QZUP, t0 10:01: base = the 10:00 close 10.00; the 30 minutes before t0 hold 30000 shares: 1000 a minute.
  10:01 bar: move 1.0% (< 3%); volume 3000 / max(1000 x 1, 2000) = 1.5x; dollars 30300
  10:02 bar: move 3.5%; volume 9000 / max(1000 x 2, 2000) = 4.5x; dollars 92100: promoted at the bar's end, 10:03
QZFL, the window's 59 bars 10:01-10:59: move 0, volume 1.0x, dollars 590000."""
import copy
import json
import os
import shutil
import tempfile
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.news import hot_list as HL
from osa.data.news.hot import FileMarket
from tests.scen import REPO

DAY = cal.parse_date("2026-12-21")


def et_at(minute, sec=0):
    return cal.from_et(DAY, minute, sec)


def flat(s0, frm, to, c, v, vw):
    return [(s0 + i * 60, c, c, c, c, v, vw) for i in range(frm, to)]


def write_bars(d, sym, bars):
    a = [{"t": HL._utc_iso(t), "o": o, "h": h, "l": l, "c": c, "v": v, "vw": vw} for t, o, h, l, c, v, vw in bars]
    ok, why = json_io.atomic_write(d + "/2026-12-21/" + sym + ".json", json.dumps(a))
    assert ok, why


def watch_item(i, sym):
    return json.dumps({"id": i, "symbols": [sym], "time": HL._utc_iso(et_at(600)), "fetched": HL._utc_iso(et_at(601)),
                       "title": sym + " beats estimates " + i, "rating": "up_little", "rating_rule": "beat",
                       "rating_conf": 0.2, "apis": ["finviz"], "tags": []}) + "\n"


def recheck_on(**kw):
    s = HL.HotListSettings()
    s.recheck = True
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def entry_of(doc, key):
    return next((e for e in doc["items"] if e.get("key") == key), None)


class Recheck(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        s0 = et_at(9 * 60 + 30)
        up = flat(s0, 0, 31, 10.00, 1000, 10.00)
        up.append((et_at(601), 10.10, 10.10, 10.10, 10.10, 3000, 10.10))
        up.append((et_at(602), 10.35, 10.35, 10.35, 10.35, 6000, 10.30))
        up += flat(s0, 33, 120, 9.90, 1000, 9.90)
        write_bars(self.root + "/bars1m", "QZUP", up)
        write_bars(self.root + "/bars1m", "QZFL", flat(s0, 0, 120, 10.00, 1000, 10.00))
        ok, why = json_io.atomic_write(self.root + "/items/2026-12-21.jsonl",
                                       watch_item("a", "QZUP") + watch_item("b", "QZFL") + watch_item("c", "QZNB"))
        assert ok, why

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_pass(self, now, s):
        doc = HL.build_hot_list(self.root + "/items", {}, now, s)
        syms, frm = HL.recheck_symbols(doc, now, s)
        m = FileMarket(self.root + "/bars1m", "", "")
        HL.recheck_watches(doc, m.bars(syms, frm, now) if syms else {}, now, s)
        return doc

    def near(self, v, x):
        self.assertTrue(isinstance(v, (int, float)) and abs(v - x) < 1e-9, "%r vs %r" % (v, x))

    def test_off_leaves_the_hot_list_as_before(self):
        now = et_at(630)
        off = HL.HotListSettings()
        self.assertFalse(off.recheck)
        before = HL.build_hot_list(self.root + "/items", {}, now)
        doc = copy.deepcopy(before)
        self.assertEqual(HL.recheck_symbols(doc, now, off), ([], 0))
        m = FileMarket(self.root + "/bars1m", "", "")
        self.assertIsNone(HL.recheck_watches(doc, m.bars(["QZUP", "QZFL", "QZNB"], et_at(540), now), now, off))
        self.assertEqual(HL._odump1(doc), HL._odump1(before))
        self.assertEqual(HL._odump1(self.run_pass(now, off)), HL._odump1(before))
        self.assertEqual(len(before["items"]), 3)
        for e in before["items"]:
            self.assertNotIn("rating_after", e)
            self.assertNotIn("recheck", e)
        # the repo's etc/news_hot.json leaves it off; a bad kind is refused, with or without a list
        hs = HL.HotListSettings()
        w, why = HL.load_wake_settings(self.root + "/no_osa_etc", REPO, hs)
        self.assertIsNotNone(w, why)
        self.assertFalse(hs.recheck)
        self.assertEqual(hs.recheck_max, 20)
        prod_root = self.root + "/prod_root"
        json_io.atomic_write(prod_root + "/etc/news_hot.json", '{"recheck": true, "recheck_max": 5, "recheck_min_move": 0.05}')
        w, why = HL.load_wake_settings(prod_root, REPO, hs)
        self.assertIsNotNone(w, why)
        self.assertTrue(hs.recheck)
        self.assertEqual(hs.recheck_max, 5)
        self.assertAlmostEqual(hs.recheck_min_move, 0.05, places=12)
        json_io.atomic_write(prod_root + "/etc/news_hot.json", '{"recheck": "yes"}')
        self.assertIsNone(HL.load_wake_settings(prod_root, REPO, hs)[0])
        self.assertIsNone(HL.load_wake_settings(prod_root, REPO)[0])

    def test_promotes_a_watch_the_stock_answered(self):
        early = self.run_pass(et_at(602, 30), recheck_on())   # the 10:02 bar is not closed yet: waiting
        self.assertNotIn("rating_after", entry_of(early, "a:QZUP"))
        self.assertEqual(early["recheck"]["waiting"], ["a:QZUP", "b:QZFL", "c:QZNB"])
        doc = self.run_pass(et_at(630), recheck_on())
        e = entry_of(doc, "a:QZUP")
        self.assertEqual((e["rating"], e["rating_after"], e["check"]["verdict"]), ("up_little", "up_lot", "upgrade"))
        self.assertEqual(e["check"]["reasons"], ["reaction: up 3.5% on 4.5x volume in the 2 min after the news"])
        r = e["recheck"]
        self.assertEqual(r["at"], HL._utc_iso(et_at(603)))
        for k, x in (("move", 0.035), ("dollars", 92100), ("volume_ratio", 4.5), ("minutes", 2), ("base", 10.0),
                     ("price", 10.35)):
            self.near(r[k], x)
        self.assertEqual(doc["recheck"]["promoted"], ["a:QZUP"])
        self.assertEqual(doc["recheck"]["checked"], 3)
        self.assertEqual(HL.news_feed_symbols(doc, et_at(630)), ["QZUP"])
        self.assertEqual(HL._odump1(self.run_pass(et_at(630), recheck_on())), HL._odump1(doc))
        self.assertNotIn("rating_after", entry_of(self.run_pass(et_at(630), recheck_on(recheck_min_move=0.04)), "a:QZUP"))

    def test_confirms_a_watch_the_window_passed_without_a_reaction(self):
        inw = self.run_pass(et_at(659, 59), recheck_on())
        self.assertNotIn("rating_after", entry_of(inw, "b:QZFL"))
        self.assertNotIn("recheck", entry_of(inw, "b:QZFL"))
        self.assertEqual(inw["recheck"]["waiting"], ["b:QZFL", "c:QZNB"])
        after = self.run_pass(et_at(660), recheck_on())
        f = entry_of(after, "b:QZFL")
        self.assertEqual(f["rating"], "up_little")
        self.assertNotIn("rating_after", f)
        self.assertIsNone(f.get("check"))
        r = f["recheck"]
        self.assertEqual((r["verdict"], r["at"]), ("confirmed", HL._utc_iso(et_at(660))))
        for k, x in (("move", 0), ("dollars", 590000), ("volume_ratio", 1.0), ("minutes", 59), ("base", 10.0),
                     ("price", 10.0)):
            self.near(r[k], x)
        self.assertIsNotNone(entry_of(after, "a:QZUP"))
        self.assertNotIn("recheck", entry_of(after, "c:QZNB"))
        self.assertEqual(after["recheck"]["no_bars"], ["c:QZNB"])
        self.assertEqual(len(after["recheck"]["confirmed"]), 1)
        d = after["recheck"]["confirmed"][0]
        self.assertEqual(d["key"], "b:QZFL")
        for k, x in (("move", 0), ("dollars", 590000), ("volume_ratio", 1.0), ("minutes", 59)):
            self.near(d[k], x)
        self.assertEqual(len(after["items"]), 3)
        self.assertEqual(HL._odump1(self.run_pass(et_at(665), recheck_on())["items"]), HL._odump1(after["items"]))

    def test_respects_the_cap(self):
        one = recheck_on(recheck_max=1)
        now = et_at(670)
        plain = HL.build_hot_list(self.root + "/items", {}, now, one)
        self.assertEqual([e["key"] for e in plain["items"]], ["a:QZUP", "b:QZFL", "c:QZNB"])
        syms, frm = HL.recheck_symbols(plain, now, one)
        self.assertEqual(len(syms), 1)
        self.assertEqual(frm, et_at(601) - 1800)
        doc = self.run_pass(now, one)
        self.assertEqual(doc["recheck"]["checked"], 1)
        self.assertEqual(doc["recheck"]["promoted"], ["a:QZUP"])
        self.assertEqual(doc["recheck"]["over_cap"], ["b:QZFL", "c:QZNB"])
        self.assertEqual((doc["recheck"]["confirmed"], doc["recheck"]["no_bars"]), ([], []))
        self.assertEqual(entry_of(doc, "b:QZFL"), plain["items"][1])
        self.assertEqual(entry_of(doc, "c:QZNB"), plain["items"][2])
        none = self.run_pass(now, recheck_on(recheck_max=0))
        self.assertEqual(none["recheck"]["checked"], 0)
        self.assertEqual(len(none["recheck"]["over_cap"]), 3)
        self.assertEqual(none["items"], HL.build_hot_list(self.root + "/items", {}, now)["items"])

    def test_the_cli_answer_counts_the_decisions(self):
        import io
        out, err = io.StringIO(), io.StringIO()
        prod_root = self.root + "/prod_root"
        os.makedirs(prod_root, exist_ok=True)
        rc = HL.hot_list_main(prod_root, "", False, self.root + "/items", "", self.root + "/hot_list.json", et_at(660),
                              HL.WakePickSettings(), out, err, recheck_on(), self.root + "/bars1m")
        self.assertEqual(rc, 0, err.getvalue())
        ans = json.loads(out.getvalue())
        self.assertEqual(ans["recheck"], {"checked": 3, "promoted": 1, "waiting": 0, "confirmed": 1, "no_bars": 1,
                                          "over_cap": 0})
        self.assertEqual(list(ans)[:6], ["kind", "file", "entries", "up", "down", "recheck"])


if __name__ == "__main__":
    unittest.main()
