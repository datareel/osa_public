# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""trade_memory: the store, lookups (no look-ahead, min_samples), shadow vs enforce on a hand-built day, records of
closed trades, the settings block, and the record store backend (the JSON Lines stand-in) giving the same answers."""
import json
import os
import shutil
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, dumps
from osa.cores.core_host import CoreHost
from osa.cores.runner import run_day
from osa.cores.short_rules import ShortRulesStrategy
from osa.cores.sip_rules import SipRulesStrategy
from osa.cores.trade_memory import (MemoryStats, TradeMemory, TradeRecord, entry_bucket, entry_features, export_memory,
                                     gap_bucket, load_memory_backend, memory_verdict, migrate_memory, news_flag,
                                     open_trade_memory, price_band, rvol_bucket)
from osa.settings.settings import MemorySettings, load_core_config
from osa.store.record_store import JsonlRecordStore, WriterClaim

from . import scen
from .scen import REPO, Source, core, decisions, fills, scratch

NAN = float("nan")


def D(s):
    return cal.parse_date(s)


def rec(day, sym, pnl, r, setup="unknown", bucket="open", band="10_20"):
    d = D(day)
    return TradeRecord(core="other", model="sip_rules", day=day, symbol=sym, setup=setup, entry_bucket=bucket,
                       price_band=band, gap_bucket="unknown", rvol_bucket="unknown", news="unknown",
                       entered=cal.from_et(d, 600), closed=cal.from_et(d, 660) + len(sym), pnl=pnl, r_mult=r)


def losers(m, n):
    """n losers on 12/10 that match the golden TEST row (setup unknown, open bucket, 10_20 band)."""
    for i in range(n):
        m.add(rec("2026-12-10", "L%d" % i, -50, -1.0))


def golden_day(src):
    """BUY 500@10.0, T1 250@11.0, stop 250@10.05 (open_momentum)."""
    src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00)
    src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20)
    src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00)
    src.bar("TEST", 9, 38, 10.20, 10.40, 10.20, 10.40)
    src.bar("TEST", 9, 39, 10.50, 10.70, 10.50, 10.70)
    src.bar("TEST", 9, 40, 10.80, 11.05, 10.80, 11.00)
    src.bar("TEST", 9, 41, 11.00, 11.00, 10.60, 10.70)
    src.bar("TEST", 9, 42, 10.50, 10.50, 10.00, 10.10)
    src.flat("TEST", 9 * 60 + 43, 15 * 60 + 59, 10.10)


def memory_decisions(folder):
    return decisions(folder, "memory")


def file_text(p):
    with open(p, "rb") as f:
        return f.read()


def spread():
    """A spread of records over days, setups, buckets and bands (deterministic)."""
    setups, buckets, bands = ("unknown", "Full size", "Scale in"), ("open", "am", "mid"), ("2_5", "5_10", "10_20")
    out = []
    for i in range(90):
        day = "2026-12-%02d" % (i % 10 + 1)
        t = rec(day, "S%d" % i, 40.0 + i if i % 4 == 0 else -(10.0 + i), 1.2 if i % 4 == 0 else -0.8,
                setups[i % 3], buckets[(i // 3) % 3], bands[(i // 9) % 3])
        t.core = "om" if i % 2 else "other"
        out.append(t)
    return out


class Buckets(unittest.TestCase):
    def test_buckets(self):
        d = scen.day()
        for m, want in ((9 * 60 + 29, "pre"), (9 * 60 + 30, "open"), (600, "am"), (690, "mid"), (840, "pm"),
                        (960, "post")):
            self.assertEqual(entry_bucket(cal.from_et(d, m)), want)
        self.assertEqual([price_band(x) for x in (1.99, 2.0, 55)], ["u2", "2_5", "50up"])
        self.assertEqual([gap_bucket(x) for x in (NAN, -0.1, 0.30, 2.17)], ["unknown", "down", "25_50", "100up"])
        self.assertEqual((rvol_bucket(4.1), news_flag(15), news_flag(0)), ("2_5", "yes", "no"))


class Store(unittest.TestCase):
    def test_idempotent_and_survives_a_reload(self):
        d = scratch("tm_store")
        m = TradeMemory(d + "/memory/trades.jsonl")
        a = rec("2026-12-10", "AAA", 10, 0.5)
        self.assertTrue(m.add(a)[0])
        self.assertTrue(m.add(a)[0])
        self.assertEqual(len(m.records()), 1)
        again = TradeMemory(d + "/memory/trades.jsonl")
        self.assertEqual([r.symbol for r in again.records()], ["AAA"])

    def test_no_look_ahead(self):
        d = scratch("tm_la")
        m = TradeMemory(d + "/t.jsonl")
        m.add(rec("2026-12-10", "A", 10, 1))
        m.add(rec("2026-12-11", "B", -10, -1))   # today: never seen
        m.add(rec("2026-12-14", "C", -10, -1))   # later: never seen
        m.add(rec("2026-10-01", "D", -10, -1))   # older than 60 days
        q = rec("2026-12-11", "Q", 0, 0)
        s = m.lookup(q, ["setup", "entry_bucket", "price_band"], scen.day(), 60)
        self.assertEqual((s.n, s.wins), (1, 1))
        self.assertAlmostEqual(s.avg_r, 1.0)
        self.assertEqual(m.lookup(rec("2026-12-11", "Q", 0, 0, "Scale in"), ["setup"], scen.day(), 60).n, 0)

    def test_min_samples_respected(self):
        ms = MemorySettings()
        s = MemoryStats(n=9, win_rate=0, avg_r=-1)
        self.assertEqual(memory_verdict(ms, s).verdict, "not_enough")
        s.n = 10
        v = memory_verdict(ms, s)
        self.assertEqual((v.verdict, v.action, v.applied), ("poor", "skip", False))
        ms.mode = "enforce"
        self.assertTrue(memory_verdict(ms, s).applied)
        s.win_rate, s.avg_r = 0.6, 0.4
        self.assertEqual(memory_verdict(ms, s).verdict, "ok")
        ms.enabled = False
        self.assertEqual(memory_verdict(ms, s).verdict, "off")

    def test_record_json_keeps_long_day_trade_lines_short(self):
        r = rec("2026-12-10", "A", 12.345, 0.12345)
        j = r.to_json()
        self.assertNotIn("side", j)
        self.assertNotIn("plan_id", j)
        self.assertEqual((j["pnl"], j["r_mult"], j["id"]), (12.35, 0.123, r.id()))
        r.side = "short"
        self.assertEqual(r.to_json()["side"], "short")
        back = TradeRecord.from_json(r.to_json())
        self.assertEqual((back.side, back.symbol, back.closed), ("short", "A", r.closed))
        self.assertIsNone(TradeRecord.from_json({"core": "x", "day": "bad", "symbol": "A", "closed": 1}))
        self.assertIsNone(TradeRecord.from_json({"core": 1, "day": "2026-12-10", "symbol": "A", "closed": 1}))


class OnADay(unittest.TestCase):
    def test_shadow_never_changes_orders(self):
        d = scratch("tm_shadow")
        m = TradeMemory(d + "/t.jsonl")
        losers(m, 12)
        a, b = Source(), Source()
        golden_day(a)
        golden_day(b)
        s0 = run_day(core("open_momentum"), a, scen.day(), d + "/plain", "", SipRulesStrategy())
        s1 = run_day(core("open_momentum"), b, scen.day(), d + "/mem", "", SipRulesStrategy(m))
        self.assertEqual(fills(d + "/plain"), fills(d + "/mem"))
        self.assertEqual(s0.realized, s1.realized)
        md = memory_decisions(d + "/mem")
        self.assertEqual(len(md), 1)
        self.assertEqual((md[0]["verdict"], md[0]["mode"], md[0]["applied"], md[0]["stats"]["matches"]),
                         ("poor", "shadow", False, 12))
        self.assertEqual(memory_decisions(d + "/plain"), [])

    def test_enforce_skip_refuses_the_entry(self):
        d = scratch("tm_skip")
        m = TradeMemory(d + "/t.jsonl")
        losers(m, 12)
        src = Source()
        golden_day(src)
        c = core("open_momentum")
        c.memory.mode = "enforce"
        s = run_day(c, src, scen.day(), d + "/d", "", SipRulesStrategy(m))
        self.assertEqual(fills(d + "/d"), [])
        self.assertEqual(s.realized, 0)
        self.assertTrue(any(r.get("result") == "refused" and r.get("why", "").startswith("trade_memory: poor")
                            for r in decisions(d + "/d")))

    def test_enforce_half_size_halves_the_entry(self):
        d = scratch("tm_half")
        m = TradeMemory(d + "/t.jsonl")
        losers(m, 12)
        src = Source()
        golden_day(src)
        c = core("open_momentum")
        c.memory.mode, c.memory.action = "enforce", "half_size"
        run_day(c, src, scen.day(), d + "/d", "", SipRulesStrategy(m))
        self.assertEqual(fills(d + "/d")[0], "BUY 250@10.0 b1")

    def test_enforce_with_too_few_samples_trades(self):
        d = scratch("tm_few")
        m = TradeMemory(d + "/t.jsonl")
        losers(m, 3)
        src = Source()
        golden_day(src)
        c = core("open_momentum")
        c.memory.mode = "enforce"
        run_day(c, src, scen.day(), d + "/d", "", SipRulesStrategy(m))
        self.assertEqual(fills(d + "/d")[0], "BUY 500@10.0 b1")

    def test_closed_trade_is_recorded(self):
        # P&L 262.50, risk 0.50 x 500 shares = 250 -> R 1.05; entry bucket open, band 10_20
        d = scratch("tm_rec")
        m = TradeMemory(d + "/t.jsonl")
        src = Source()
        golden_day(src)
        run_day(core("open_momentum"), src, scen.day(), d + "/d", "", SipRulesStrategy(m))
        self.assertEqual(len(m.records()), 1)
        r = m.records()[0]
        self.assertEqual((r.core, r.symbol, r.day), ("open_momentum", "TEST", "2026-12-11"))
        self.assertAlmostEqual(r.pnl, 262.50)
        self.assertAlmostEqual(r.r_mult, 1.05)
        self.assertEqual((r.entry_bucket, r.price_band, r.setup), ("open", "10_20", "unknown"))
        self.assertEqual(len(TradeMemory(d + "/t.jsonl").records()), 1)

    def test_short_side_shadow_never_changes_orders(self):
        d = scratch("tm_short_shadow")
        m = TradeMemory(d + "/t.jsonl")
        losers(m, 12)   # long day trades: not matched by a short query
        for i in range(11):
            t = rec("2026-12-10", "Q%d" % i, -40, -0.8, "short bearish")   # A471: a short row's setup
            t.side = "short"
            m.add(t)

        def day(src):
            src.flat("SHRT", 9 * 60 + 30, 9 * 60 + 35, 9.80)
            src.short_row(9, 36, 0, "SHRT", 10.00, 10.50, 9.00, 0, 60)
            src.bar("SHRT", 9, 36, 9.90, 10.05, 9.88, 10.00)
            src.bar("SHRT", 9, 37, 9.80, 9.85, 9.50, 9.60)
            src.bar("SHRT", 9, 38, 9.40, 9.40, 8.95, 9.00)
            src.flat("SHRT", 9 * 60 + 39, 15 * 60 + 59, 9.00)
        a, b = Source(), Source()
        day(a)
        day(b)
        cfg = core("short_bias")
        self.assertTrue(cfg.memory.enabled and cfg.memory.mode == "shadow")
        withmem = ShortRulesStrategy(m)
        s0 = run_day(cfg, a, scen.day(), d + "/plain", "", ShortRulesStrategy())
        s1 = run_day(cfg, b, scen.day(), d + "/mem", "", withmem)
        self.assertTrue(fills(d + "/plain"))
        self.assertEqual(fills(d + "/plain"), fills(d + "/mem"))
        self.assertEqual(s0.realized, s1.realized)
        md = memory_decisions(d + "/mem")
        self.assertEqual(len(md), 1)
        self.assertEqual((md[0]["verdict"], md[0]["applied"], md[0]["mode"], md[0]["side"],
                          md[0]["stats"]["matches"]), ("poor", False, "shadow", "short", 11))
        mine = [t for t in m.records() if t.symbol == "SHRT"]
        self.assertEqual(len(mine), 1)
        self.assertEqual((mine[0].side, mine[0].core), ("short", "short_bias"))
        self.assertAlmostEqual(mine[0].pnl, 500)
        self.assertAlmostEqual(mine[0].r_mult, 2.0)
        st = withmem.status()["memory"]
        self.assertEqual((st["lookups"], st["recorded"]), (1, 1))


class Settings(unittest.TestCase):
    def test_memory_settings_are_checked(self):
        with open(os.path.join(REPO, "cores", "open_momentum", "core.json")) as f:
            j = json.load(f)
        c, e = load_core_config(j)
        self.assertTrue(c.memory.enabled and c.memory.mode == "shadow")
        k = dict(j, memory={"mode": "enforce", "action": "half_size", "min_samples": 5, "keys": ["setup", "news"]})
        c, e = load_core_config(k)
        self.assertEqual((c.memory.mode, c.memory.action, c.memory.min_samples, c.memory.keys),
                         ("enforce", "half_size", 5, ["setup", "news"]))
        for bad in ({"mode": "on"}, {"keys": ["setup", "setup"]}, {"keys": ["weather"]}, {"min_win_rate": 2},
                    {"lookback_days": 0}, {"colour": "red"}):
            self.assertIsNone(load_core_config(dict(j, memory=bad))[0], bad)
        with open(os.path.join(REPO, "cores", "ai_trader", "core.json")) as f:
            ai = json.load(f)
        self.assertIsNone(load_core_config(dict(ai, memory={"mode": "shadow"}))[0])   # rules cores only

    def test_memory_mode_change_applies_next_cycle(self):
        d = scratch("tm_reload")
        with open(os.path.join(REPO, "cores", "open_momentum", "core.json")) as f:
            j = json.load(f)
        j["name"] = "om"
        atomic_write(d + "/cores/om/core.json", json.dumps(j, indent=1))
        host = CoreHost(d, False)
        host.begin_cycle(scen.at(9, 0), "test")
        self.assertEqual(host.core("om").cfg.memory.mode, "shadow")
        j["memory"] = {"mode": "enforce"}
        atomic_write(d + "/cores/om/core.json", json.dumps(j, indent=1))
        host.begin_cycle(scen.at(9, 1), "test")
        self.assertEqual(host.core("om").cfg.memory.mode, "enforce")


class RecordStoreBackend(unittest.TestCase):
    def test_export_round_trip_equals_the_jsonl_file(self):
        d = scratch("tm_oodb_rt")
        jl = TradeMemory(d + "/memory/trades.jsonl")
        db = TradeMemory(d + "/memory/trades.oodb", "oodb", True)
        self.assertEqual(db.error(), "")
        for t in spread():
            self.assertTrue(jl.add(t)[0])
            self.assertTrue(db.add(t)[0])
        ok, a, _ = export_memory(d + "/memory/trades.oodb", "oodb")
        self.assertTrue(ok)
        self.assertEqual(a.encode(), file_text(d + "/memory/trades.jsonl"))
        m = migrate_memory(d + "/memory/trades.jsonl", d + "/migrated.oodb")
        self.assertEqual((m.ok, m.added, m.already), (True, 90, 0))
        self.assertEqual(export_memory(d + "/migrated.oodb", "oodb")[1], a)
        again = migrate_memory(d + "/memory/trades.jsonl", d + "/migrated.oodb")
        self.assertEqual((again.ok, again.added, again.already), (True, 0, 90))
        self.assertEqual(export_memory(d + "/memory/trades.jsonl", "jsonl")[1], a)
        busy = migrate_memory(d + "/memory/trades.jsonl", d + "/memory/trades.oodb")   # db holds the writer lock
        self.assertFalse(busy.ok)
        self.assertIn("writer", busy.error)
        db.close()

    def test_lookups_identical_to_jsonl(self):
        d = scratch("tm_oodb_lk")
        jl = TradeMemory(d + "/t.jsonl")
        w = TradeMemory(d + "/t.oodb", "oodb", True)
        for t in spread():
            jl.add(t)
            w.add(t)
        w.close()
        db = TradeMemory(d + "/t.oodb", "oodb", False)   # a reader, from disk
        self.assertEqual(len(db.records()), len(jl.records()))
        n = 0
        for q in spread():
            for ks in (["setup"], ["setup", "entry_bucket", "price_band"], ["core", "price_band"], []):
                for lb in (3, 7, 60):
                    self.assertEqual(jl.lookup(q, ks, D("2026-12-11"), lb), db.lookup(q, ks, D("2026-12-11"), lb))
                    n += 1
        self.assertEqual(n, 90 * 4 * 3)

    def test_same_day_as_jsonl(self):
        for act in ("skip", "half_size"):
            d = scratch("tm_oodb_day_" + act)
            jl = TradeMemory(d + "/t.jsonl")
            db = TradeMemory(d + "/t.oodb", "oodb", True)
            losers(jl, 12)
            losers(db, 12)
            c = core("open_momentum")
            c.memory.mode, c.memory.action = "enforce", act
            a, b = Source(), Source()
            golden_day(a)
            golden_day(b)
            r1 = run_day(c, a, scen.day(), d + "/jl", "", SipRulesStrategy(jl))
            r2 = run_day(c, b, scen.day(), d + "/db", "", SipRulesStrategy(db))
            self.assertEqual(fills(d + "/jl"), fills(d + "/db"))
            self.assertEqual(r1.realized, r2.realized)
            self.assertEqual(file_text(d + "/jl/decisions.jsonl"), file_text(d + "/db/decisions.jsonl"))
            self.assertEqual(export_memory(d + "/t.jsonl", "jsonl")[1], export_memory(d + "/t.oodb", "oodb")[1])
            db.close()

    def test_one_writer_and_damage(self):
        d = scratch("tm_oodb_w")
        w = TradeMemory(d + "/t.oodb", "oodb", True)
        losers(w, 12)
        second = TradeMemory(d + "/t.oodb", "oodb", True)
        self.assertTrue(second.error().startswith("read-only"))
        self.assertEqual(len(second.records()), 12)
        ok, why = second.add(rec("2026-12-10", "NEW", 1, 1))
        self.assertFalse(ok)
        self.assertIn("read-only", why)
        # a cut copy: the reader stops, the store holds nothing, a lookup says not_enough (the entry goes ahead)
        os.makedirs(d + "/copy.oodb")
        shutil.copy(d + "/t.oodb/records.jsonl", d + "/copy.oodb/records.jsonl")
        size = os.path.getsize(d + "/copy.oodb/records.jsonl")
        os.truncate(d + "/copy.oodb/records.jsonl", size // 2)
        bad = TradeMemory(d + "/copy.oodb", "oodb", False)
        self.assertIn("damage", bad.error())
        self.assertEqual(bad.records(), [])
        ms = MemorySettings()
        self.assertEqual(memory_verdict(ms, bad.lookup(rec("2026-12-11", "Q", 0, 0), ms.keys, scen.day(), 60)).verdict,
                         "not_enough")
        w.close()

    def test_store_json_picks_the_backend(self):
        prod_root = scratch("tm_store_json")
        self.assertEqual(load_memory_backend(prod_root), ("jsonl", ""))
        notes = []
        self.assertEqual(open_trade_memory(prod_root, False, notes).backend(), "jsonl")
        self.assertEqual(notes, [])
        atomic_write(prod_root + "/memory/store.json", '{"backend": "oodb"}')
        self.assertEqual(load_memory_backend(prod_root), ("oodb", ""))
        m = open_trade_memory(prod_root, True, notes)
        self.assertEqual((m.backend(), m.path()), ("oodb", prod_root + "/memory/trades.oodb"))
        self.assertTrue(m.add(rec("2026-12-10", "A", 1, 1))[0])
        m.close()
        for bad in ('{"backend": "sqlite"}', '{"backend": "oodb", "extra": 1}', "not json", '{"backend": 1}'):
            atomic_write(prod_root + "/memory/store.json", bad)
            b, why = load_memory_backend(prod_root)
            self.assertEqual(b, "jsonl")
            self.assertTrue(why)

    def test_the_stand_in_reader_stops_at_damage(self):
        d = scratch("rs_damage")
        st = JsonlRecordStore(d)
        self.assertEqual(st.put("a", "1"), ("added", ""))
        self.assertEqual(st.put("a", "2"), ("exists", ""))
        self.assertEqual(st.put("b", "2")[0], "added")
        recs, why = st.read_all()
        self.assertEqual(([(r.seq, r.key, r.body) for r in recs], why), ([(1, "a", "1"), (2, "b", "2")], ""))
        with open(st.path, "ab") as f:
            f.write(dumps({"seq": 9, "key": "c", "body": "3"}).encode() + b"\n")
        recs, why = st.read_all()
        self.assertEqual(len(recs), 2)
        self.assertIn("seq 9 where 3 was due", why)
        self.assertEqual(st.put("c", "3")[0], "failed")   # nothing is written over damage

    def test_writer_claim_is_one_per_database(self):
        d = scratch("rs_claim")
        a, b = WriterClaim(), WriterClaim()
        self.assertEqual(a.claim(d), (True, ""))
        ok, why = b.claim(d)
        self.assertFalse(ok)
        self.assertIn("writer", why)
        a.release()
        self.assertTrue(b.claim(d)[0])
        b.release()



class RecordIds(unittest.TestCase):
    """12/23: one trade, one id (the entry time); A437 / A471 setups; A262 carried records; the replay hold."""

    def test_id_is_the_entry_time(self):
        r = rec("2026-12-10", "QZAA", 10, 1)
        self.assertEqual(r.id(), "other|2026-12-10|QZAA|e%d" % r.entered)
        self.assertEqual(r.legacy_id(), "other|2026-12-10|QZAA|%d" % r.closed)
        r.side = "short"
        self.assertTrue(r.id().endswith("|short"))
        r.entered = 0
        self.assertEqual(r.id(), r.legacy_id())

    def test_one_record_per_trade_a_second_close_is_ignored(self):
        d = scratch("tm_one_close")
        m = TradeMemory(os.path.join(d, "memory", "trades.jsonl"))
        a = rec("2026-12-23", "QZCL", 39, 0.5)
        b = TradeRecord(**vars(a))
        b.closed += 600
        b.pnl = -40
        self.assertEqual(a.id(), b.id())
        self.assertNotEqual(a.id(), a.legacy_id())
        self.assertTrue(m.add(a)[0])
        self.assertTrue(m.add(b)[0])
        self.assertEqual(len(m.records()), 1)
        self.assertEqual(m.records()[0].pnl, 39.0)
        self.assertEqual(m.duplicates(), 1)
        self.assertEqual(len(TradeMemory(os.path.join(d, "memory", "trades.jsonl")).records()), 1)
        s = TradeRecord(**vars(a))
        s.side = "short"
        self.assertNotEqual(s.id(), a.id())
        u, v = TradeRecord(**vars(a)), TradeRecord(**vars(a))
        u.entered = v.entered = 0
        v.closed += 60
        self.assertNotEqual(u.id(), v.id())
        self.assertEqual(u.id(), u.legacy_id())

    def test_a437_a471_setups(self):
        from osa.core.types import Dir, px
        from osa.store.market_source import PlanRow
        row = PlanRow(symbol="QZAA", buy=px(10))
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "unknown")
        row.entry_state = "Entry still ok"
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "entry still ok")
        row.entry_style = "Scale in"
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "Scale in")
        row = PlanRow(symbol="QZAA", side=Dir.Short, buy=px(10))
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "unknown")
        row.direction = "Bearish"
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "short bearish")
        row.side = Dir.Long
        self.assertEqual(entry_features("c", "m", row, 0, "calm").setup, "unknown")

    def test_a262_carried_record_with_no_day(self):
        from osa.cores.trade_memory import carried_record
        j = rec("2026-12-10", "QZAA", 10, 1).to_json()
        j["day"] = ""
        r, why = carried_record(j, "2026-12-10")
        self.assertTrue(r is not None and r.day == "2026-12-10", why)
        r, why = carried_record(None, "2026-12-10")
        self.assertIsNone(r)
        self.assertEqual(why, "the carried trade record is missing")
        r, why = carried_record({"day": ""}, "2026-12-10")
        self.assertIsNone(r)
        self.assertIn("cannot be read", why)

    def test_replay_records_are_held_then_committed_or_dropped(self):
        from osa.cores.trade_memory import commit_replay_records, drop_replay_records, hold_replay_records
        d = scratch("trade_tm_replay_hold")
        m = TradeMemory(d + "/t.jsonl")
        hold_replay_records("other")
        m.add(rec("2026-12-10", "QZAA", 10, 1))
        self.assertEqual((len(m.records()), m.held(), len(TradeMemory(d + "/t.jsonl").records())), (1, 1, 0))
        commit_replay_records("other")
        self.assertEqual((m.held(), len(TradeMemory(d + "/t.jsonl").records())), (0, 1))
        hold_replay_records("other")
        m.add(rec("2026-12-10", "QZAB", 10, 1))
        drop_replay_records("other")
        self.assertEqual((len(m.records()), len(TradeMemory(d + "/t.jsonl").records())), (1, 1))
        m.add(rec("2026-12-10", "QZAA", 10, 1))   # a second close: ignored
        self.assertEqual(m.duplicates(), 1)


if __name__ == "__main__":
    unittest.main()
