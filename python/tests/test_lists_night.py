# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The overnight list (docs/lists.md "Overnight list"). NightParity replays make_goldens.sh's night runs
(tests/fixtures/lists_synth: an invented hot list, the evening's after-hours lists and a recorded full CSV) through
lists_main and checks every file byte for byte against the reference engine's. The reference engine always draws a
night chart (PNG); the twin draws it as SVG only with --charts (python/tests/test_sip_charts_svg.py), so these runs (no
--charts) are compared without the chart's <figure>, and, with a chart file present, with the figure naming the .svg."""
import json
import os
import shutil
import unittest

from osa.calendar import market as cal
from osa.core import json_io
from osa.data.lists import night as N

from .test_lists import EXP, IN, Engine, slurp

RUN = 1797305403   # 2026-12-14 22:30:03 ET
EVENING_MTIME = 1797296512


def reports_copy(tmp):
    d = os.path.join(tmp, "reports")
    os.makedirs(d, exist_ok=True)
    for f in ("sip_daytrade_top10_post.csv", "sip_movers_post.csv"):
        shutil.copy(IN + "/osa/screeners/sip/reports/" + f, d + "/" + f)
        os.utime(d + "/" + f, (EVENING_MTIME, EVENING_MTIME))
    return d


def planner():
    p, why = N.recorded_planner(slurp(IN + "/night/recorded_full.csv"))
    assert p is not None, why
    return p


def hot():
    return json.loads(slurp(IN + "/osa/news/hot/hot_list.json"))


CHART_NOTE = "\n  night chart not drawn (--charts not given)"
ENGINE_FIGURE = N.CHART_FIGURE.replace(".svg", ".png")   # the reference engine's <figure> names its PNG


class NightParity(unittest.TestCase):
    maxDiff = 6000

    def setUp(self):
        self.e = Engine()
        self.reports = reports_copy(self.e.tmp)

    def tearDown(self):
        self.e.close()

    def night(self, name, now):
        e = self.e
        rc, log = e.run("night", "build", "--now", str(now), "--osa-data", IN + "/osa", "--reports", self.reports,
                        "--recorded", IN + "/night/recorded_full.csv")
        self.assertEqual(log.replace(CHART_NOTE, ""), slurp(os.path.join(EXP, name + ".log")), name)
        s = e.stg()
        files = {"sip_daytrade_top10_night.csv": s + "/screeners/sip/reports/sip_daytrade_top10_night.csv",
                 "internal_sip_daytrade_top10_night.csv":
                     s + "/var/internal/screeners/sip/reports/sip_daytrade_top10_night.csv",
                 "osa_sip_night_list_last_update.txt": s + "/all_stocks/osa_sip_night_list_last_update.txt",
                 "sip_daytrade_top10_night_full.csv": e.prod_root + "/lists/night/sip_daytrade_top10_night_full.csv",
                 "2026-12-14.jsonl": e.prod_root + "/lists/night/2026-12-14.jsonl"}
        for want, got in files.items():
            self.assertEqual(slurp(got), slurp(os.path.join(EXP, name, want)), name + "/" + want)
        st = e.text(e.prod_root + "/lists/status/night.json").replace(json.dumps(CHART_NOTE)[1:-1], "")
        self.assertEqual(st, slurp(os.path.join(EXP, name, "status_night.json")))
        html = slurp(os.path.join(EXP, name, "sip_daytrade_night.inc.html"))
        self.assertIn(ENGINE_FIGURE, html)   # the reference engine drew its chart
        self.assertEqual(slurp(N.html_path(s)), html.replace(ENGINE_FIGURE, ""))
        arch = sorted(os.listdir(N.archive_dir(s)))
        self.assertEqual(arch, sorted(os.listdir(os.path.join(EXP, name, "archive"))))
        for f in arch:
            self.assertEqual(slurp(N.archive_dir(s) + "/" + f), slurp(os.path.join(EXP, name, "archive", f)))
        return html

    def test_two_runs_of_one_night(self):
        self.e.fresh("night")
        self.night("night_1", RUN)
        html = self.night("night_2", RUN + 1800)   # reads the first run's quote line
        # with a chart there, the fragment shows it as the reference engine writes it, naming the .svg
        os.makedirs(os.path.dirname(N.chart_path(self.e.stg())), exist_ok=True)
        with open(N.chart_path(self.e.stg()), "wb") as f:
            f.write(b"<svg/>")
        self.e.run("night", "build", "--now", str(RUN + 1800), "--osa-data", IN + "/osa", "--reports", self.reports,
                   "--recorded", IN + "/night/recorded_full.csv")
        self.assertEqual(slurp(N.html_path(self.e.stg())), html.replace(ENGINE_FIGURE, N.CHART_FIGURE))

    def test_one_entry_per_position(self):
        e = self.e
        e.fresh("night_one_entry")
        with open(e.prod_root + "/etc/sip_plan.json", "w") as f:
            f.write('{"schema": "sip_plan/1", "legacy_columns": false}\n')
        self.night("night_one_entry", RUN)
        self.assertNotIn(",Add_Price,", slurp(N.public_csv_path(e.stg())))
        self.assertIn(",Add_Price,", slurp(N.night_dir(e.prod_root) + "/sip_daytrade_top10_night_full.csv"))
        with open(e.prod_root + "/etc/sip_plan.json", "w") as f:
            f.write('{"schema": "sip_plan/1", "legacy_columns": "off"}\n')
        o = N.NightOptions(prod_data=e.prod_root, osa_data=IN + "/osa", staging=e.stg(), reports=self.reports,
                           recorded=IN + "/night/recorded_full.csv", force=True, now=RUN)
        bad = N.run(o)
        self.assertEqual(bad.rc, 1)
        self.assertIn("sip_plan.json", bad.message)

    def test_cli_refusals_and_archive_keep(self):
        e = self.e
        e.fresh("night_cli")
        rc, log = e.run("night", "build", "--now", str(RUN), "--osa-data", IN + "/osa")
        self.assertEqual(rc, 2)
        self.assertIn("old_osa owns the feeds", log)
        arch = N.archive_dir(e.stg())
        os.makedirs(arch)
        for n in ("sip_daytrade_top10_night_20261104_220000.csv", "sip_daytrade_top10_night_20261120_220000.csv"):
            open(arch + "/" + n, "w").close()
        rc, _ = e.run("night", "build", "--now", "1797282000", "--recorded", IN + "/night/recorded_full.csv")
        self.assertEqual(rc, 0)   # 16:00: outside the night, nothing written
        self.assertFalse(os.path.exists(N.html_path(e.stg())))
        rc, _ = e.run("night", "build", "--now", str(RUN), "--osa-data", IN + "/osa", "--reports", self.reports,
                      "--recorded", IN + "/night/recorded_full.csv")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(arch + "/sip_daytrade_top10_night_20261104_220000.csv"))
        self.assertTrue(os.path.exists(arch + "/sip_daytrade_top10_night_20261120_220000.csv"))
        self.assertEqual(slurp(N.stamp_path(e.stg())), "%d\n" % RUN)
        rc, text = e.run("night", "show")
        self.assertEqual(rc, 0)
        self.assertTrue(text.split("\n", 1)[1].startswith("DT_Rank,Ticker,"))


class NightUnits(unittest.TestCase):
    def test_parity_build_in_memory(self):
        import tempfile
        tmp = tempfile.mkdtemp(prefix="osa_night_")
        try:
            rep = reports_copy(tmp)
            movers = N.mover_candidates(rep, N.evening_of(RUN))
            self.assertEqual(sorted(movers), ["QZM1", "QZM2", "QZM3", "QZN1"])
            self.assertEqual(movers["QZM1"], ["after-hours list", "after-hours gainer"])
            b = N.build(hot(), rep, [], N.Settings(top=4), planner(), RUN)
            self.assertEqual(N.public_csv(b.rows), slurp(EXP + "/night_1/sip_daytrade_top10_night.csv"))
            self.assertEqual(N.full_csv(b.rows), slurp(EXP + "/night_1/sip_daytrade_top10_night_full.csv"))
            self.assertEqual(N.html(b.rows, RUN, True),     # the engine's page, its figure naming the .svg
                             slurp(EXP + "/night_1/sip_daytrade_night.inc.html").replace(ENGINE_FIGURE,
                                                                                         N.CHART_FIGURE))
            self.assertEqual(N.archive_name(RUN), "sip_daytrade_top10_night_20261214_223003.csv")
            self.assertEqual(N.history_line(b.rows, RUN), slurp(EXP + "/night_1/2026-12-14.jsonl"))
            html, why = N.html_from_csv(N.public_csv(b.rows), RUN, True)
            self.assertEqual((html, why), (N.html(b.rows, RUN, True), ""))
            self.assertEqual(N.html_from_csv("a,b\n1,2\n", RUN, False)[1], "not the overnight list (no column DT_Rank)")
            os.utime(rep + "/sip_movers_post.csv", (RUN - 86400 * 2, RUN - 86400 * 2))   # another evening's file
            self.assertNotIn("QZM3", N.mover_candidates(rep, N.evening_of(RUN)))
        finally:
            shutil.rmtree(tmp)

    def test_window_and_session_day(self):
        def at(y, m, d, hh, mm):
            return cal.from_et(cal.Date(y, m, d), hh * 60 + mm)
        self.assertTrue(N.in_night(at(2026, 12, 14, 22, 30)))
        self.assertTrue(N.in_night(at(2026, 12, 15, 2, 0)))
        self.assertFalse(N.in_night(at(2026, 12, 15, 4, 0)))
        self.assertFalse(N.in_night(at(2026, 12, 14, 19, 59)))
        self.assertFalse(N.in_night(at(2026, 12, 18, 21, 0)))   # Friday: no session on Saturday
        self.assertTrue(N.in_night(at(2026, 12, 20, 21, 0)))    # Sunday night before Monday
        self.assertFalse(N.in_night(at(2026, 12, 24, 21, 0)))   # the evening before a holiday
        self.assertEqual(cal.iso(cal.civil_from_days(N.session_day(at(2026, 12, 15, 2, 0)))), "2026-12-15")
        self.assertEqual(N.generated_text(RUN), "Mon Dec 14, 2026 10:30 PM ET")

    def test_checks_and_verdict(self):
        s = N.Settings()
        row = {"Session_Move": 0.02, "ADR_Pct": 0.05, "RSI_14": 60.0, "Direction": "Bullish"}
        v = N.verdict(N.night_checks(row, s, [10.05, 10.10, 10.20, 10.30, 10.40, 10.35], 10.0), s)
        self.assertEqual(v["Tech_Checks"], "vwap=na;hold=pass;rvol=na;higher_lows=pass;extension=pass;rsi=pass;"
                                           "trend=pass")
        self.assertEqual(v["Tech_Passed"], "5/5")
        self.assertEqual(v["Tech_Reasons"], "Holding gains, higher lows, room to 5x ADR (0.7x now), RSI 60, daily "
                                            "trend up")
        self.assertTrue(v["Tech_Pass"])
        row = {"ADR_Pct": 0.001, "RSI_14": 90.0, "Direction": "Bearish"}
        v = N.verdict(N.night_checks(row, s, [10.0, 11.0, 10.1], 10.0), s)
        self.assertFalse(v["Tech_Pass"])
        self.assertEqual(v["Tech_Refusal"], "technical check failed: gave back the session's gains (holds 10%), "
                                            "extended 10.0x ADR > 5x, RSI 90 > 85, daily trend bearish")
        v = N.verdict(N.night_checks({}, s, [], None), s)
        self.assertEqual(v["Tech_Refusal"], "insufficient technical data (0 of 3 checks have data)")
        self.assertEqual(v["Tech_Reasons"], "No technical confirmation yet")
        for m, pts in ((0.25, 15.0), (0.03, 5.0), (0.001, 2.0), (-0.1, 0.0), (None, 0.0)):
            self.assertEqual(N.move_points(m), pts)

    def test_after_hours_read(self):
        B = N.IntradayBar
        bars = [B(100, 955, 0, 0, 0, 9.0, 1000), B(101, 955, 0, 0, 0, 10.0, 1000), B(101, 960, 0, 0, 0, 10.5, 300),
                B(101, 1195, 0, 0, 0, 11.0, 200), B(101, 1200, 0, 0, 0, 12.0, 50)]
        ah = N.after_hours_from_bars(bars)
        self.assertEqual(ah["AH_Last"], 11.0)
        self.assertEqual(ah["AH_Volume"], 500)
        self.assertEqual(ah["AH_Change"], 11.0 / 10.0 - 1)
        self.assertEqual(ah["AH_Day"], "1970-04-12")
        self.assertEqual(N.after_hours_from_bars([B(1, 600, 0, 0, 0, 1, 1)]), {})

    def test_hot_candidates_fresh_up_latest(self):
        doc = {"items": [
            {"symbol": "qza1", "rating_after": "up_lot", "published": "2026-12-14T20:00:00Z", "run_prob": 0.1},
            {"symbol": "QZA1", "rating_after": "up_little", "published": "2026-12-15T01:00:00Z", "run_prob": "0.2"},
            {"symbol": "QZO1", "rating": "explode", "published": "2026-12-12T20:00:00Z"},
            {"symbol": "QZL1", "rating": "explode", "published": "2026-12-12T20:00:00Z",
             "fresh_at": "2026-12-16T09:00:00Z"},
            {"symbol": "QZW1", "rating": "explode", "published": "2026-12-12T20:00:00Z",
             "fresh_at": "2026-12-14T09:00:00Z"},
            {"symbol": "QZD1", "rating_after": "down_lot", "published": "2026-12-15T01:00:00Z"},
            {"symbol": "A;B", "rating_after": "up_lot", "published": "2026-12-15T01:00:00Z"}]}
        c = N.hot_candidates(doc, RUN)
        self.assertEqual(sorted(c), ["QZA1", "QZW1"])
        self.assertEqual(c["QZA1"]["News_Hot_Rating"], "up_little")   # the latest published item
        self.assertEqual(c["QZA1"]["Run_Prob"], 0.2)

    def test_build_with_quotes_history_and_gate(self):
        items = [{"symbol": t, "rating_after": "up_lot", "published": "2026-12-15T01:00:00Z"}
                 for t in ("QZA1", "QZB1", "QZC1", "QZP1")]
        items[0]["run_prob"] = 0.5
        p = N.NightPlanner(
            view=lambda ts: N.View({"QZA1": True, "QZB1": True, "QZC1": False, "QZP1": True},
                                   {"QZA1": 10.6, "QZB1": 20.0, "QZP1": 0.5}),
            after_hours=lambda t: {"AH_Last": 0.5 if t == "QZP1" else 10.0, "AH_Change": 0.01, "AH_Volume": 1000,
                                   "AH_Day": "2026-12-14", "Bars_Source": "test"},
            levels=lambda r: {"Reference_Price": r["AH_Last"], "Buy_Start": 10.0, "Stop_Exit": 9.5,
                              "Sell_Target_1": 11.0},
            daily=lambda t: {"RSI_14": 95.0} if t == "QZB1" else {"RSI_14": 50.0, "ADR_Pct": 0.05,
                                                                  "Direction": "Sideways"})
        history = [{"time": "x", "quotes": {"QZA1": {"q": 10.2, "base": 10.0}}}]
        b = N.build({"items": items}, "/nonexistent", history, N.Settings(), p, RUN)
        self.assertEqual([r["Ticker"] for r in b.rows], ["QZA1", "QZP1"])   # a news pick's floor is $0.01
        self.assertEqual(b.rows[0]["Reference_Source"], "overnight quote")
        self.assertEqual(b.rows[0]["Night_Score"], 56.0)   # 60 x 0.5 + 18 + 8 (+6%)
        self.assertEqual(b.rows[0]["Tech_Checks"], "vwap=na;hold=pass;rvol=na;higher_lows=na;extension=pass;"
                                                   "rsi=pass;trend=pass")
        self.assertTrue(any("night QZB1 refused: technical check failed: RSI 95 > 85" in l for l in b.log))
        self.assertEqual(N.history_line(b.rows, RUN),
                         '{"time": "2026-12-14T22:30:03-05:00", "quotes": {"QZA1": {"q": 10.6, "base": 10.0}, '
                         '"QZP1": {"q": 0.5, "base": 0.5}}}\n')
        self.assertIn("No overnight setups yet tonight.", N.html([], RUN))
        self.assertNotIn("<img", N.html([], RUN, True))

    def test_news_points_int_zero(self):
        p = N.NightPlanner(view=lambda ts: N.View({"QZM1": True}, {}),
                           after_hours=lambda t: {"AH_Last": 10.0, "AH_Change": 0.03},
                           levels=lambda r: {"Reference_Price": 10.0}, daily=lambda t: {})
        rep = None
        import tempfile
        tmp = tempfile.mkdtemp(prefix="osa_night_")
        try:
            rep = reports_copy(tmp)
            b = N.build({}, rep, [], N.Settings(gate=False), p, RUN)
            row = [r for r in b.rows if r["Ticker"] == "QZM1"][0]
            self.assertEqual((row["Night_Score"], row["News_Points"], row["Tech_Points"]), (5.0, 0, 5.0))
            self.assertIsInstance(row["News_Points"], int)
            self.assertEqual(row["Reference_Source"], "after-hours close")
        finally:
            shutil.rmtree(tmp)

    def test_recorded_planner_refuses_other_files(self):
        p, why = N.recorded_planner("Ticker,Night_Last\nQZA1,1\n")
        self.assertIsNone(p)
        self.assertEqual(why, "not a night list full CSV (no column AH_Last)")
        p, why = N.provider_planner("/nonexistent")
        self.assertIsNone(p)
        self.assertIn("old_osa owns the feeds", why)



# ---- A154: the live planner from osa_prod's own files (boats snapshots, the bar caches, the news store, the movers) ----
class LiveRoot:
    def __init__(self, name):
        import math
        import tempfile
        from osa.data.news.item import iso_utc
        base = tempfile.mkdtemp(prefix=name + "_")
        self.base = base
        self.prod_root, self.out = base + "/prod_root", base + "/out"
        self.now = cal.from_et(cal.parse_date("2026-12-20"), 22 * 60)   # Sunday 22:00 ET: the night before Monday
        now = self.now
        w = json_io.atomic_write
        w(self.prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}')

        def item(id_, syms, t, rating):
            return json.dumps({"id": id_, "symbols": syms, "time": iso_utc(t), "fetched": iso_utc(t + 60),
                               "title": "item " + id_, "rating": rating,
                               "rating_rule": "good words" if rating == "up_little" else "rule_" + id_,
                               "rating_conf": 0.6}) + "\n"
        w(self.prod_root + "/news/items/2026-12-20.jsonl",
          item("i1", ["QZGD"], now - 7200, "up_lot") +
          item("i2", ["QZRA", "QZRB", "QZRC", "QZRD"], now - 7200, "up_lot") +   # a round-up
          item("i3", ["QZOL"], now - 30 * 3600, "explode") +                     # older than 24 hours
          item("i4", ["QZDN"], now - 3600, "down_lot") +                         # not rated up
          item("i5", ["QZNO"], now - 3600, "up_little") +                        # no overnight session
          item("i6", ["QZLT"], now + 600, "up_lot"))                             # after the run
        snap = {"QZGD": {"latestTrade": {"p": 10.5, "t": iso_utc(now - 300)}, "dailyBar": {"c": 10.5, "t": iso_utc(now - 3600)}},
                "QZMV": {"latestTrade": {"p": 2.4, "t": iso_utc(now - 400)}, "dailyBar": {"c": 2.4, "t": iso_utc(now - 3600)}},
                "QZQT": {"latestTrade": {"p": 5.0, "t": iso_utc(now - 3 * 86400)}}}
        w(self.out + "/market/snapshots/boats/%d.json" % (now - 120), json.dumps(snap))
        w(self.out + "/news/hot/ah_watch/overnight_2026-12-20.json",
          json.dumps({"evening": "2026-12-20", "symbols": {"QZMV": {"close": 2.0, "last": 2.4}}}))
        fri = cal.parse_date("2026-12-18")
        m1 = [{"t": iso_utc(cal.from_et(fri, mi)), "o": c, "h": c, "l": c, "c": c, "v": v, "n": 1, "vw": c}
              for mi, c, v in ((959, 9.8, 1000), (960, 10.0, 500), (1100, 10.1, 700), (1199, 10.2, 300))]
        w(self.out + "/var/osa_sip/cache/mtf/2026-12-20/QZGD.json", json.dumps(m1))
        days = []
        d = cal.days_from_civil(fri)
        n = 0
        while len(days) < 120:
            dt = cal.civil_from_days(d)
            d -= 1
            if cal.weekday(dt) in (0, 6):
                continue
            c = 10.0 - 0.012 * n + 0.25 * math.sin(n * 0.7)
            days.insert(0, {"t": cal.iso(dt) + "T05:00:00Z", "o": c * 0.99, "h": c * 1.03, "l": c * 0.97, "c": c, "v": 1e6})
            n += 1
        w(self.out + "/var/osa_sip/cache/htf/2026-12-20/QZGD.json", json.dumps({"daily": days, "m60": []}))


class NightLive(unittest.TestCase):
    def setUp(self):
        self.r = LiveRoot("night_live")
        self.addCleanup(shutil.rmtree, self.r.base, True)

    def test_store_candidates(self):
        r = self.r
        doc = N.store_hot_doc(r.prod_root + "/news/items", "", r.now)
        # the hot list keeps down ratings too; A273: QZOL (the weekend) is kept until a day after Monday's 04:00, but
        # the night list still judges it by its publication (30 hours: not a candidate)
        self.assertEqual({e["symbol"] for e in doc["items"]}, {"QZGD", "QZNO", "QZDN", "QZOL"})
        c = N.hot_candidates(doc, r.now)
        self.assertIn("QZGD", c)
        self.assertNotIn("QZOL", c)
        self.assertEqual((c["QZGD"]["News_Hot_Rating"], c["QZGD"]["News_Hot_Rule"]), ("up_lot", "rule_i1"))
        self.assertEqual(N.overnight_movers(r.out, cal.days_from_civil(cal.parse_date("2026-12-20"))),
                         {"QZMV": ["overnight mover"]})
        self.assertEqual(N.overnight_movers(r.out, cal.days_from_civil(cal.parse_date("2026-12-19"))), {})

    def test_planner_reads(self):
        r = self.r
        p, why = N.provider_planner(r.prod_root, r.out, r.now)
        self.assertIsNotNone(p, why)
        v = p.view(["QZGD", "QZMV", "QZQT", "QZNO"])
        self.assertTrue(v.supported["QZGD"] and v.supported["QZMV"] and v.supported["QZQT"])
        self.assertFalse(v.supported["QZNO"])
        self.assertEqual(v.quotes["QZGD"], 10.5)
        self.assertNotIn("QZQT", v.quotes)   # its last trade is not tonight's
        ah = p.after_hours("QZGD")
        self.assertEqual((ah["AH_Last"], ah["AH_Day"], ah["Bars_Source"]), (10.2, "2026-12-18", "1 minute cache"))
        self.assertEqual(p.after_hours("QZMV"), {})
        dr = p.daily("QZGD")
        self.assertTrue(isinstance(dr["RSI_14"], float) and isinstance(dr["ADR_Pct"], float)
                        and isinstance(dr["Direction"], str))
        self.assertEqual(p.daily("QZMV"), {})
        lv = p.levels({"Ticker": "QZGD", "AH_Last": 10.5})
        self.assertNotIn("Plan_Problem", lv)
        self.assertEqual(lv["Reference_Price"], 10.5)
        self.assertTrue(lv["Buy_Start"] < 10.5 and lv["Stop_Exit"] < lv["Buy_Start"])
        self.assertGreater(lv["Sell_Target_2"], lv["Buy_Start"])
        s = N.Settings()
        s.gate = False
        b = N.build(N.store_hot_doc(r.prod_root + "/news/items", "", r.now), r.out + "/none", [], s, p, r.now,
                    N.overnight_movers(r.out, cal.days_from_civil(cal.parse_date("2026-12-20"))))
        self.assertEqual([x["Ticker"] for x in b.rows], ["QZGD", "QZMV"])
        self.assertEqual((b.rows[0]["Sources"], b.rows[0]["Night_Last"], b.rows[0]["Reference_Source"]),
                         ("news", 10.5, "overnight quote"))
        self.assertEqual(b.rows[1]["Sources"], "overnight mover")
        self.assertTrue(any("not traded overnight: QZNO" in x for x in b.log))
        p, why = N.provider_planner(r.prod_root, r.out, r.now + 3600)   # stale snapshots
        self.assertIsNone(p)
        self.assertIn("older than", why)
        os.remove(r.prod_root + "/etc/feeds_owner.json")
        self.assertIsNone(N.provider_planner(r.prod_root, r.out, r.now)[0])

    def test_service_run(self):
        r = self.r
        o = N.NightOptions(prod_data=r.prod_root, osa_data=r.out, staging=r.out, now=r.now)
        res = N.run(o)
        self.assertEqual(res.rc, 0, res.message)
        self.assertIn("picks written", res.message)
        for path in (N.public_csv_path(r.out), N.html_path(r.out), N.stamp_path(r.out)):
            self.assertTrue(os.path.isfile(path), path)
        st = json.loads(slurp(r.prod_root + "/lists/status/night.json"))
        self.assertEqual((st["last_source"], st["last_rc"]), ("live", 0))
        os.remove(r.prod_root + "/etc/feeds_owner.json")   # the engine owns the feeds: refused, nothing fetched
        self.assertEqual(N.run(o).rc, 2)


if __name__ == "__main__":
    unittest.main()
