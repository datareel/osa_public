# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The market source (the engine's test_market_source; the recorded-day fixture is replaced by a made-up day), the
short list reader (test_shorts) and the options lean reader (test_options_lean, its made-up fixture files)."""
import math
import os
import unittest

from osa.calendar import market as cal
from osa.core.json_io import atomic_write, dumps, read_jsonl
from osa.core.types import Dir, px
from osa.store import (FileOptionsLeanSource, FixedOptionsLeanSource, FixtureSource, OptionsLean, OsaFileSource,
                        lean_label, parse_bars, parse_plan_csv, plan_csv_path, plan_row_from_json, read_options_lean,
                        short_interest_of)
from tests import scen

FX = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tests", "fixtures", "options_lean")
FEED = os.path.join(FX, "ooa_data", "feed", "options")
INPUTS = os.path.join(FX, "osa_data", "market", "inputs", "inputs.json")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class MarketSource(unittest.TestCase):
    def test_parse_bars_in_time_order(self):
        import json
        j = json.loads('[{"t":"2026-12-11T14:31:00Z","o":2,"h":2.5,"l":1.9,"c":2.4,"v":10},'
                       '{"t":"2026-12-11T14:30:00Z","o":1,"h":1.5,"l":0.9,"c":1.4,"v":5}]')
        b = parse_bars(j)
        self.assertEqual(len(b), 2)
        self.assertLess(b[0].t, b[1].t)
        self.assertEqual(b[0].t, scen.at(9, 30))
        self.assertEqual(b[1].h, px(2.5))

    def test_parse_bars_drops_bad_and_repeated_bars(self):
        j = [{"t": "2026-12-11T14:30:00Z", "o": 1, "h": 1.5, "l": 0.9, "c": 1.4},
             {"t": "2026-12-11T14:30:00Z", "o": 3, "h": 3, "l": 3, "c": 3},     # the same minute: the first kept
             {"t": "2026-12-11T14:31:00Z", "o": 1, "h": 0.9, "l": 1.0, "c": 1},  # low over high
             {"t": "2026-12-11T14:32:00Z", "o": 0, "h": 1, "l": 1, "c": 1},      # no open
             {"t": "bad", "o": 1, "h": 1, "l": 1, "c": 1}, {"o": 1}, "x",
             {"t": "2026-12-11T14:33:00Z", "o": True, "h": 1, "l": 1, "c": 1}]   # a bool is not a number
        b = parse_bars(j)
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0].o, px(1))
        self.assertEqual(b[0].v, 0)
        self.assertEqual(parse_bars({"t": 1}), [])

    def test_plan_csv_quoted_fields(self):
        csv = ("Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,"
               "Entry_Style\n"
               "AAA,10.00,9.80,9.50,11.00,12.00,2.0,55,Bullish,\"Scale in, then add\"\n"
               "BBB,,,,,,,,Bullish,x\n"
               "\"CC\"\"C\",5,,4.5,6,7,2,,Bearish,\r\n")
        rows = parse_plan_csv(csv, scen.at(9, 31))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].symbol, "AAA")
        self.assertEqual(rows[0].entry_style, "Scale in, then add")
        self.assertEqual(rows[0].score, 55.0)
        self.assertEqual(rows[0].time, scen.at(9, 31))
        self.assertEqual(rows[1].symbol, 'CC"C')
        self.assertTrue(math.isnan(rows[1].score))
        self.assertEqual(rows[1].stop, px(4.5))

    def test_fixture_source_reads_a_made_up_day(self):
        d = scen.scratch("ms_fixture")
        bars = [{"t": "2026-12-11T14:3%d:00Z" % i, "o": 10, "h": 10.2, "l": 9.9, "c": 10.1, "v": 100} for i in (2, 1, 0)]
        bars.append({"t": "2026-12-10T14:30:00Z", "o": 10, "h": 10, "l": 10, "c": 10, "v": 1})   # another day
        write(os.path.join(d, "bars", "AAA.json"), dumps(bars))
        write(os.path.join(d, "bars", "BBB.json"), dumps(bars[:1]))
        plan = [{"time": "2026-12-11T14:40:00Z", "ticker": "BBB", "buy": 5, "stop": 4.5},
                {"time": "2026-12-11T14:35:00Z", "ticker": "AAA", "buy": 10, "stop": 9.5, "rr": 2, "side": "short"},
                {"time": "2026-12-10T14:35:00Z", "ticker": "OLD", "buy": 1, "stop": 0.9},
                {"ticker": "NOTIME", "buy": 1, "stop": 0.9}]
        write(os.path.join(d, "plan.jsonl"), "".join(dumps(p) + "\n" for p in plan))
        write(os.path.join(d, "decisions.jsonl"),
              dumps({"time": "2026-12-11T15:00:00Z", "decision": {"a": 1}}) + "\n" +
              dumps({"time": "2026-12-11T14:50:00Z"}) + "\n" + dumps({"time": 5}) + "\n")
        write(os.path.join(d, "regime.json"), '{"schema": "regime/1"}')
        src = FixtureSource(d)
        day = scen.day()
        self.assertEqual(src.symbols(day), ["AAA", "BBB"])
        b = src.bars("AAA", day)
        self.assertEqual(len(b), 3)
        self.assertTrue(all(cal.to_et(x.t).date == day for x in b))
        p = src.plan(day)
        self.assertEqual([r.symbol for r in p], ["AAA", "BBB"])
        self.assertEqual(p[0].side, Dir.Short)
        self.assertEqual(p[0].reward_risk, 2.0)
        self.assertEqual(src.plan(cal.parse_date("2026-12-12")), [])
        dec = src.decisions(day)
        self.assertEqual([x.decision for x in dec], [{}, {"a": 1}])
        self.assertEqual(src.regime_info(day), {"schema": "regime/1"})
        self.assertIsNone(src.daily_info(day))

    def test_osa_file_source_layout(self):
        root = scen.scratch("ms_osa")
        write(os.path.join(root, "var/osa_sip/cache/bars1m/2026-12-11/ZZZ.json"),
              '[{"t":"2026-12-11T14:30:00Z","o":1,"h":1,"l":1,"c":1,"v":1}]')
        csv = os.path.join(root, "plan.csv")
        write(csv, "Ticker,Buy_Start,Stop_Exit\nZZZ,1.0,0.9\n")
        src = OsaFileSource(root, csv)
        self.assertEqual(src.symbols(scen.day()), ["ZZZ"])
        self.assertEqual(len(src.bars("ZZZ", scen.day())), 1)
        self.assertEqual(src.plan(scen.day()), [])   # stamped with the file's time (today), not 12/11
        os.utime(csv, (scen.at(9, 31), scen.at(9, 31)))
        self.assertEqual([r.symbol for r in src.plan(scen.day())], ["ZZZ"])

    def test_missing_inputs_give_nothing_and_no_fallback(self):
        root = scen.scratch("ms_missing")
        src = OsaFileSource(root, os.path.join(root, "no_such_plan.csv"))
        self.assertEqual(src.symbols(scen.day()), [])
        self.assertEqual(src.bars("AAA", scen.day()), [])
        self.assertEqual(src.plan(scen.day()), [])


class ShortList(unittest.TestCase):
    def test_parse_short_list_csv(self):
        csv = ("ST_Rank,Side,Session_Day,Session_Phase,Ticker,Company,Short_Score,Squeeze_Risk,Short_Entry,Short_Add,"
               "Stop_Cover,Average_Short,Cover_Target_1,Cover_Target_2,Cover_Target_3,Cover_Target_4,Reward_Risk,"
               "Risk_From_Average_Pct,Reference_Price,Close,Change,RVOL,ATR_Pct,ATR_14,RSI_14,Direction,Short_Warnings,"
               "Reasons\n"
               "1,short,2026-12-15,post,ZZSH,Made Up Co,62.0,Low,10.13,10.21,10.4,10.17,9.76,9.61,9.41,9.23,2.47,0.0223,"
               "9.92,9.92,-0.1221,3.7439,0.0746,0.74,23.3629,Bearish,,\"volume 3.7x average; moved -12.2%\"\n"
               "2,long,2026-12-15,post,SKIP,Other,62.0,Low,10.13,10.21,10.4,10.17,9.76,9.61,9.41,9.23,2.47,0.0223,"
               "9.92,9.92,-0.1221,3.7439,0.0746,0.74,23.3629,Bearish,,\n")
        rows = parse_plan_csv(csv, 1000)
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual(r.side, Dir.Short)
        self.assertEqual(r.symbol, "ZZSH")
        self.assertEqual((r.buy, r.add, r.stop, r.t1, r.t2), (px(10.13), px(10.21), px(10.40), px(9.76), px(9.61)))
        self.assertEqual(r.score, 62.0)
        self.assertEqual(r.session_day, "2026-12-15")
        self.assertEqual(r.direction, "Bearish")
        self.assertEqual(r.time, 1000)
        l = parse_plan_csv("Ticker,Buy_Start,Stop_Exit,Sell_Target_1\nAAA,10,9.5,11\n", 5)
        self.assertEqual(len(l), 1)
        self.assertEqual(l[0].side, Dir.Long)
        self.assertEqual(plan_row_from_json({"ticker": "A", "side": "short", "buy": 10.0}).side, Dir.Short)
        self.assertEqual(plan_row_from_json({"ticker": "A", "buy": 10.0}).side, Dir.Long)

    def test_short_plan_csv_path(self):
        root = scen.scratch("sb_paths")
        rep = os.path.join(root, "screeners/sip/reports")
        os.makedirs(rep)
        self.assertEqual(plan_csv_path(root, False), rep + "/sip_daytrade_top10.csv")
        self.assertEqual(plan_csv_path(root, True, "regular"), rep + "/sip_daytrade_short_top10.csv")
        atomic_write(rep + "/sip_daytrade_short_top10_regular.csv", "x\n")
        self.assertEqual(plan_csv_path(root, True, "regular"), rep + "/sip_daytrade_short_top10_regular.csv")
        self.assertEqual(plan_csv_path(root, True, "pre"), rep + "/sip_daytrade_short_top10.csv")


def osa_inputs():
    import json
    with open(INPUTS) as f:
        return json.load(f)


NOW = scen.at(10, 0)   # the fixtures were written at 09:59 ET (epoch 60 s before)


class OptionsLeanReader(unittest.TestCase):
    def test_lean_label_rule(self):
        self.assertEqual(lean_label(["heavy_call_volume", "near_expiry_calls"]), "bullish")
        self.assertEqual(lean_label(["heavy_call_volume"]), "neutral")
        self.assertEqual(lean_label(["heavy_put_volume", "put_buying_at_ask"]), "bearish")
        self.assertEqual(lean_label(["heavy_call_volume", "call_buying_at_ask", "heavy_put_volume"]), "neutral")
        self.assertEqual(lean_label(["volume_over_open_interest", "volume_over_open_interest"]), "neutral")
        self.assertEqual(lean_label([]), "neutral")
        self.assertEqual(lean_label(["otm_call_buying", "call_buying_at_ask", "near_expiry_puts"], True)[1],
                         "2 bullish, 1 bearish flags (net 1)")

    def test_reader_gives_ratio_flags_short_interest_and_lean(self):
        inp = osa_inputs()
        a = read_options_lean(FEED, inp, "AAA", NOW)
        self.assertEqual(a.lean, "bullish")
        self.assertEqual((a.near_call_volume, a.near_put_volume), (3000, 500))
        self.assertEqual(a.near_call_put_ratio, 6.0)
        self.assertEqual(len(a.flags), 4)
        self.assertEqual(a.age_sec, 60)
        self.assertEqual(a.short_interest, {"short_pct_of_float": 23.45, "days_to_cover": 3.46,
                                            "as_of": "2026-12-10T23:17:32"})
        self.assertEqual(read_options_lean(FEED, inp, "BBB", NOW).lean, "bearish")
        self.assertIsNone(read_options_lean(FEED, inp, "BBB", NOW).short_interest)
        self.assertEqual(read_options_lean(FEED, inp, "CCC", NOW).lean, "neutral")
        g = read_options_lean(FEED, inp, "GGG", NOW)
        self.assertEqual(g.lean, "bullish")
        self.assertEqual(g.near_call_put_ratio, 99.0)
        j = a.to_json()
        self.assertTrue(j["lean"] == "bullish" and j["near_call_put_ratio"] == 6.0 and len(j["flags"]) == 4)
        self.assertEqual(OptionsLean.from_json(j).to_json(), j)
        self.assertIsNone(short_interest_of(None, "AAA"))

    def test_missing_stale_torn_or_other_files_give_an_absent_lean(self):
        inp = osa_inputs()
        for sym, why in (("DDD", "stale: 3600 s old"), ("EEE", "another schema"), ("HHH", "unreadable"),
                         ("FFF", "no activity file")):
            l = read_options_lean(FEED, inp, sym, NOW)
            self.assertEqual(l.lean, "absent")
            self.assertIn(why, l.why)
            self.assertEqual(l.to_json(), {"lean": "absent", "why": l.why})
        self.assertEqual(read_options_lean("", inp, "AAA", NOW).lean, "absent")
        self.assertEqual(read_options_lean(FEED, inp, "AAA", scen.at(11, 0)).lean, "absent")
        self.assertEqual(read_options_lean(FEED, inp, "../AAA", NOW).lean, "absent")
        self.assertEqual(read_options_lean(FEED, inp, "AAA", NOW + 86400).lean, "absent")

    def test_reads_are_kept_and_a_restart_answers_the_same(self):
        rec = os.path.join(scen.scratch("lean_rec"), "inputs.jsonl")
        src = FileOptionsLeanSource(FEED, INPUTS, rec)
        self.assertEqual(src.get("AAA", NOW).lean, "bullish")
        self.assertEqual(src.get("AAA", NOW).lean, "bullish")
        self.assertEqual(src.get("FFF", NOW).lean, "absent")
        lines = read_jsonl(rec)[0]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0]["type"] == "options_lean" and lines[0]["symbol"] == "AAA"
                        and lines[0]["lean"]["lean"] == "bullish")
        again = FileOptionsLeanSource("/nonexistent/feed/options", "", rec)
        a = again.get("AAA", NOW)
        self.assertEqual(a.lean, "bullish")
        self.assertEqual(a.near_call_volume, 3000)
        self.assertEqual(again.get("AAA", NOW + 60).lean, "absent")

    def test_fixed_source(self):
        s = FixedOptionsLeanSource({"A": OptionsLean(lean="bearish")})
        self.assertEqual(s.get("A", 0).lean, "bearish")
        self.assertEqual(s.get("B", 0).why, "no lean for B")


class OptionsLeanPoll(unittest.TestCase):
    """A200: a poll keeps each reading with its epoch; a minute is answered from the newest reading at or before its
    end, never one written after it, and the file read when the minute is traded is no longer "from the future"."""
    bump = 1000000000

    def activity(self, feed_dir, sym, epoch, bull):
        d = os.path.join(feed_dir, "activity", "2026-12-11")
        j = {"schema": "ooa_options_activity/1", "ticker": sym, "epoch": epoch,
             "near_call_volume": 3000 if bull else 100, "near_put_volume": 500 if bull else 3000,
             "call_volume": 4000, "put_volume": 800,
             "flags": ["heavy_call_volume", "call_buying_at_ask"] if bull else ["heavy_put_volume", "put_buying_at_ask"]}
        f = os.path.join(d, sym + ".json")
        write(f, dumps(j))
        os.utime(f, (OptionsLeanPoll.bump, OptionsLeanPoll.bump))   # a new mtime for each write
        OptionsLeanPoll.bump += 10

    def test_polled_readings_answer_a_minute_from_its_past_only(self):
        feed_dir = scen.scratch("lean_poll") + "/feed/options"
        t0 = scen.at(10, 0)
        src = FileOptionsLeanSource(feed_dir, "")
        self.activity(feed_dir, "QZAA", t0 - 20, True)
        src.poll({"QZAA"}, t0 - 15)
        self.activity(feed_dir, "QZAA", t0 + 50, False)   # written after the 09:59 minute ended
        src.poll({"QZAA"}, t0 + 55)
        src.poll({"QZAA"}, t0 + 60)                       # unchanged: no second reading
        a = src.get("QZAA", t0)
        self.assertEqual(a.lean, "bullish")
        self.assertEqual(a.age_sec, 20)
        self.assertEqual(src.get("QZAA", t0 + 60).lean, "bearish")
        self.assertEqual(src.get("QZAA", t0 - 60).lean, "absent")
        self.assertEqual(src.get("QZBB", t0).lean, "absent")
        self.assertEqual(src.get("QZAA", t0 + 2000).lean, "absent")   # stale (over 15 minutes)
        self.assertEqual(read_options_lean(feed_dir, None, "QZAA", t0 - 30).lean, "absent")


if __name__ == "__main__":
    unittest.main()
