# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The lists (docs/lists.md): the ETF list, the premium list, the asset name cache, their settings and inputs, and the
command line.

ListsParity: tests/fixtures/lists_synth (invented tickers, names and bars; make_inputs.py); expected/ is the reference
engine's output for the same runs (make_goldens.sh). Every run of the script is replayed through lists_main and each
file it kept must be byte-equal, the exit codes and messages too (the temporary folder written as @TMP@). The night
and picks runs of the same script are checked in test_lists_night.py and test_lists_picks.py."""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from osa.data.lists import cli, common, config, etf, premium, service, sources
from osa.data.lists.asset_names import names_file_text, names_from_assets, read_names_file
from osa.data.lists.common import DailyBar

from .scen import REPO

SYN = os.path.join(REPO, "tests", "fixtures", "lists_synth")
IN = os.path.join(SYN, "in")
EXP = os.path.join(SYN, "expected")


def slurp(p):
    with open(p, "rb") as f:
        return f.read().decode("utf-8", "surrogateescape")


class Engine:
    """lists_main runs laid out as make_goldens.sh lays them out: <tmp>/<name>/prod_root per data root."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="osa_lists_")
        self.prod_root = ""
        self.env = {}

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fresh(self, name):
        self.prod_root = os.path.join(self.tmp, name, "prod_root")
        os.makedirs(self.prod_root + "/etc")
        shutil.copy(IN + "/etc/lists.json", self.prod_root + "/etc/lists.json")
        return self.prod_root

    def stg(self):
        return self.prod_root + "/staging/osa_data"

    def run(self, *argv, env=None):
        """(rc, the log text as the script keeps it)."""
        out, err = io.StringIO(), io.StringIO()
        e = {"OSA_PUBLIC_DATA": self.prod_root}
        e.update(env or {})
        drop = [k for k in ("OSA_PUBLIC_OSA_DATA", "OSA_PICKS_USER", "OSA_PICKS_TEST_ID") if k not in e]
        with mock.patch.dict(os.environ, e):
            for k in drop:
                os.environ.pop(k, None)
            rc = cli.lists_main(list(argv), REPO, out, err)
        return rc, "rc %d\n" % rc + (out.getvalue() + err.getvalue()).replace(self.tmp, "@TMP@")

    def text(self, path):
        t = slurp(path)
        return t.replace(self.tmp, "@TMP@") if "/status" in path else t


class ListsParity(unittest.TestCase):
    maxDiff = 6000

    def setUp(self):
        self.e = Engine()

    def tearDown(self):
        self.e.close()

    def same(self, got, want):
        self.assertEqual(self.e.text(got), slurp(os.path.join(EXP, want)), want)

    def log(self, name, got):
        self.assertEqual(got[1], slurp(os.path.join(EXP, name + ".log")), name)

    def test_etf_from_bars(self):
        e = self.e
        e.fresh("etf_bars")
        self.log("etf_bars", e.run("build", "etf", "--bars", IN + "/bars/etf_bars.jsonl", "--now", "1797298502.25",
                                   "--osa-data", IN + "/osa"))
        self.same(e.stg() + "/var/osa_sip_run_cpp/etf_effective.json", "etf_bars/etf_effective.json")
        self.same(e.prod_root + "/lists/status/etf.json", "etf_bars/status_etf.json")
        doc = json.loads(slurp(e.stg() + "/var/osa_sip_run_cpp/etf_effective.json"))
        self.assertEqual(len(doc["selected"]), 3)
        self.assertIn("not a 3x fund by its name", doc["etfs"]["QZG1"]["why"])
        self.assertIn("sessions of bars (needs 10)", doc["etfs"]["QZF1"]["why"])

    def test_etf_from_saved_answers(self):
        e = self.e
        e.fresh("etf_answers")
        self.log("etf_answers", e.run("build", "etf", "--answers", IN + "/answers", "--now", "1797298502",
                                      "--osa-data", IN + "/osa"))
        self.same(e.stg() + "/var/osa_sip_run_cpp/etf_effective.json", "etf_answers/etf_effective.json")
        self.same(e.prod_root + "/lists/inputs/2026-12-14/etf_bars.jsonl", "etf_answers/etf_bars.jsonl")

    def test_premium(self):
        e = self.e
        e.fresh("premium")
        self.log("premium", e.run("build", "premium", "--bars", IN + "/bars/premium_bars.jsonl", "--now",
                                  "1797298502.5", "--osa-data", IN + "/osa"))
        self.same(e.stg() + "/var/osa_sip_run_cpp/premium_effective.json", "premium/premium_effective.json")
        self.same(e.prod_root + "/lists/status/premium.json", "premium/status_premium.json")

    def test_asset_names(self):
        e = self.e
        e.fresh("assets")
        self.log("assets", e.run("build", "asset_names", "--answers", IN + "/answers", "--now", "1797298502",
                                 "--osa-data", IN + "/osa"))
        self.same(e.stg() + "/var/osa_sip_run_cpp/asset_names.json", "assets/asset_names.json")
        e.fresh("assets_cache")
        os.makedirs(e.stg() + "/var/osa_sip_run_cpp")
        shutil.copy(IN + "/old_asset_names.json", e.stg() + "/var/osa_sip_run_cpp/asset_names.json")
        self.log("assets_cache", e.run("build", "asset_names", "--answers", IN + "/answers_short", "--now",
                                       "1797298502", "--osa-data", IN + "/osa"))
        self.same(e.stg() + "/var/osa_sip_run_cpp/asset_names.json", "assets_cache/asset_names.json")


class ListsCli(unittest.TestCase):
    """test_lists_cli.sh's list part: no fetch without inputs, --live refused, show and status."""

    def setUp(self):
        self.e = Engine()
        self.e.fresh("cli")

    def tearDown(self):
        self.e.close()

    def test_refusals_show_status(self):
        e = self.e
        rc, text = e.run("build", "etf", "--osa-data", IN + "/osa")
        self.assertEqual(rc, 2)
        self.assertIn("no bars: give --bars FILE or --answers DIR", text)
        self.assertIn("old_osa owns the feeds", text)
        rc, text = e.run("build", "etf", "--live")
        self.assertEqual(rc, 2)
        self.assertIn("gate 1 (feeds owner)", text)   # the twin's own feed is off until feeds_owner says osa_public
        self.assertFalse(os.path.exists(e.stg() + "/var/osa_sip_run_cpp/etf_effective.json"))
        self.assertEqual(e.run("build", "nope")[0], 64)
        self.assertEqual(e.run("show", "premium")[0], 1)
        rc, text = e.run("status")
        self.assertEqual(rc, 0)
        self.assertIn("etf: last try 2026-", text)   # the refused build above
        self.assertIn("failures in a row 1", text)   # --live is refused before a build
        self.assertIn("premium: never built", text)
        rc, _ = e.run("build", "premium", "--bars", IN + "/bars/premium_bars.jsonl", "--now", "1797298502",
                      "--osa-data", IN + "/osa")
        self.assertEqual(rc, 0)
        rc, text = e.run("show", "premium")
        self.assertIn('"generated": "2026-12-14T20:35:02-05:00"', text)
        rc, text = e.run("status")
        self.assertIn("premium: last try 2026-12-14T20:35:02 rc 0, last success 2026-12-14T20:35:02, failures in a "
                      "row 0", text)
        self.assertEqual(e.run("build", "etf", "--now", "soon")[0], 64)
        self.assertEqual(e.run("frob")[0], 64)

    def test_fetch_refused_in_the_regular_session(self):
        rc, text = self.e.run("build", "etf", "--answers", IN + "/answers", "--now", "1797273000")   # 12/14 13:30
        self.assertEqual(rc, 2)
        self.assertIn("refusing a fetch in the regular session", text)

    def test_bad_settings(self):
        e = self.e
        with open(e.prod_root + "/etc/lists.json", "w") as f:
            f.write('{"etf_max": 3, "api_token": "x"}')
        rc, text = e.run("build", "etf", "--bars", IN + "/bars/etf_bars.jsonl", "--now", "1797298502")
        self.assertEqual(rc, 1)
        self.assertIn("api_token: credentials never go in lists.json", text)

    def test_no_data_root(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"OSA_PUBLIC_DATA": ""}):
            self.assertEqual(cli.lists_main(["status"], REPO, out, err), 64)
        self.assertIn("OSA_PUBLIC_DATA is not set", err.getvalue())


class Common(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(common.py_fsum([0.1] * 10), 1.0)
        self.assertEqual(common.py_fsum([1e100, 1.0, -1e100]), 1.0)
        self.assertEqual(common.py_fsum([]), 0.0)
        self.assertEqual(common.py_round2(2.675), 2.67)
        self.assertEqual(common.py_round(0.125, 2), 0.12)
        self.assertEqual(common.commas0(1234567.5), "1,234,568")
        self.assertEqual(common.commas0(-999.4), "-999")
        self.assertEqual(common.commas0(float("inf")), "inf")
        self.assertEqual(common.py_dumps({"b": 1.0, "a": [1, "é"]}, -1), '{"a": [1, "\\u00e9"], "b": 1.0}')
        self.assertEqual(common.py_dumps({"b": {}, "a": []}, 1), '{\n "a": [],\n "b": {}\n}')
        self.assertEqual(common.parse_float_text(" 1e3 "), 1000.0)
        self.assertIsNone(common.parse_float_text("nan"))
        self.assertIsNone(common.parse_float_text("1,000"))

    def test_csv(self):
        t = common.parse_csv('a,b\r\n"x, ""y""",2\n\n3\n"multi\nline",4')
        self.assertEqual(t.header, ["a", "b"])
        self.assertEqual(t.rows, [['x, "y"', "2"], ["3"], ["multi\nline", "4"]])
        self.assertEqual(t.cell(1, 1), "")
        self.assertEqual(t.col("c"), -1)

    def test_bars_lines(self):
        text = ('{"k": "d", "s": "QZA1", "d": "2026-12-14", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100}\n'
                '{"k": "d", "s": "QZA1", "d": "2026-12-11", "o": 1, "h": 2, "l": 0.5, "c": 1.25, "v": 10}\n'
                '{"k": "d", "s": "QZA1", "d": "2026-12-12", "o": 1, "h": 2, "l": 0.5, "c": "x", "v": 10}\n'
                '{"k": "q", "s": "QZB1"}\nnot json\n')
        b = common.bars_from_lines(text)
        self.assertEqual([x.day for x in b["QZA1"]], ["2026-12-11", "2026-12-14"])
        self.assertEqual(common.bars_to_lines(b).splitlines()[0],
                         '{"k": "d", "s": "QZA1", "d": "2026-12-11", "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.25, '
                         '"v": 10.0}')

    def test_iso_times(self):
        t = common.parse_iso_time("2026-12-14T20:00:00-05:00")
        self.assertTrue(t.aware)
        self.assertEqual(t.offset, -18000)
        self.assertEqual(common.parse_iso_time("2026-12-14").wall % 86400, 0)
        self.assertIsNone(common.parse_iso_time("2026-12-14X10"))
        self.assertIsNone(common.parse_iso_time("2026-12-14T25:00"))
        self.assertEqual(common.generated_iso(1797305403), "2026-12-14T22:30:03-05:00")
        self.assertEqual(common.generated_iso(1786000000)[-6:], "-04:00")


class Config(unittest.TestCase):
    def test_defaults_and_kinds(self):
        c = config.ListsConfig()
        p = c.etf_params()
        self.assertEqual(list(p), sorted(p))
        self.assertIsInstance(p["etf_lookback"], int)
        self.assertIsInstance(p["etf_min_atr_pct"], float)
        self.assertEqual(c.premium_seed, [])   # the public copy ships no seed
        c, why = config.parse_lists_config({"etf_min_atr_pct": 5, "_note": "x", "premium_seed": ["QZS1"]})
        self.assertEqual(why, "")
        self.assertEqual(c.etf_min_atr_pct, 5.0)
        self.assertIsInstance(c.etf_min_atr_pct, float)

    def test_refusals(self):
        for obj, want in (({"etf_max": 2.0}, "etf_max: must be a whole number"),
                          ({"etf_max": 51}, "etf_max: must be between 0 and 50"),
                          ({"etf_min_atr_pct": 101}, "etf_min_atr_pct: must be between 0.0 and 100.0"),
                          ({"etf_add_to_run": 1}, "etf_add_to_run: must be true or false"),
                          ({"premium_seed": ["qzs1"]}, "premium_seed: must be a list of upper-case tickers"),
                          ({"alpaca_key_record": "Lists"}, "must be a key store record name"),
                          ({"secret": "x"}, "secret: credentials never go in lists.json"),
                          ({"frob": 1}, "frob: unknown key"), ([], "lists.json is not a JSON object")):
            c, why = config.parse_lists_config(obj)
            self.assertIsNone(c)
            self.assertIn(want, why)

    def test_load(self):
        d = tempfile.mkdtemp(prefix="osa_lists_cfg_")
        try:
            c, why = config.load_lists_config(d)
            self.assertEqual((c.etf_max, why), (6, ""))
            os.makedirs(d + "/etc")
            with open(d + "/etc/lists.json", "w") as f:
                f.write("{")
            c, why = config.load_lists_config(d)
            self.assertIsNone(c)
            self.assertTrue(why.endswith("lists.json: not JSON"))
        finally:
            shutil.rmtree(d)


def bars(closes, high_pct=0.02, vol=1e6, first=1):
    out = []
    for i, c in enumerate(closes):
        out.append(DailyBar("2026-11-%02d" % (first + i), c, c * (1 + high_pct), c * (1 - high_pct), c, vol))
    return out


class Etf(unittest.TestCase):
    def test_leverage_from_name(self):
        for name, want in (("Direxion Daily Semiconductor Bull 3X Shares", (3.0, False)),
                           ("Direxion Daily Semiconductor Bear 3X Shares", (3.0, True)),
                           ("ProShares UltraPro Short QQQ", (3.0, True)),
                           ("ProShares UltraShort S&P500", (2.0, True)),
                           ("ProShares Ultra QQQ", (2.0, False)),
                           ("ProShares Short S&P500", (1.0, True)),
                           ("Some -2x Fund", (2.0, True)),
                           ("A 150% Fund", (1.5, False)),
                           ("Short Term Treasury Fund 3x", (3.0, False)),
                           ("Inverse Gold Fund", (1.0, True)),
                           ("Leveraged Gold Fund", (0.0, False)),
                           ("Plain Index Fund", (1.0, False))):
            lev, inv, _note = etf.leverage_from_name(name)
            self.assertEqual((lev, inv), want, name)
        ov = {"QZA1": etf.Override(3.0, True, "")}
        c = etf.classify_fund(" qza1 ", "Plain Fund", ov)
        self.assertEqual((c.leverage, c.inverse, c.source, c.note), (3.0, True, "override", "override"))
        o = etf.load_overrides(os.path.join(REPO, "etc", "lists", "etf_leverage_overrides.json"))
        self.assertNotIn("_comment", o)
        self.assertTrue(all(v.leverage >= 0 for v in o.values()))

    def test_metrics(self):
        m = etf.etf_metrics(bars([10.0] * 3), 10, 20)
        self.assertEqual(m.sessions, 2)
        self.assertAlmostEqual(m.atr_pct, 4.0)
        self.assertEqual(m.speed_ratio, 1.0)
        self.assertEqual(etf.etf_metrics(bars([10.0]), 10, 20).sessions, 0)
        b = bars([10.0, 0.0, 10.0, 10.0])   # a close of 0 keeps its place, no value
        m = etf.etf_metrics(b, 10, 20)
        self.assertEqual(m.sessions, 2)
        j = etf.etf_metrics_json(m)
        self.assertEqual(etf.etf_metrics_from_json(j), m)

    def test_pairs_and_room(self):
        cfg = config.ListsConfig()
        cfg.etf_pool_3x = ["QZP1", "QZP2", "QZP3", "QZP4"]
        cfg.etf_max = 3
        cfg.etf_min_avg_volume = 0
        cfg.etf_min_dollar_volume = 0
        cfg.etf_min_atr_pct = 0.0
        cfg.etf_min_intraday_range_pct = 0.0
        pool = {"QZP1": ("Synthetic", "QZP2"), "QZP2": ("Synthetic", "QZP1"), "QZP3": ("Other side", "QZP4"),
                "QZP4": ("Other side", "QZP3")}
        inp = etf.EtfInputs(generated="g", source="s", generated_epoch=1.5)
        for i, t in enumerate(cfg.etf_pool_3x):
            inp.metrics[t] = etf.etf_metrics(bars([10.0] * 25, high_pct=0.01 * (4 - i)), 10, 20)
        with mock.patch.dict(etf.POOL_INFO, pool, clear=True):
            doc = etf.build_etf_doc(cfg, inp)
        self.assertEqual(doc["selected"], ["QZP1", "QZP2"])
        self.assertEqual(doc["etfs"]["QZP2"]["why"][-25:], "; kept with its pair QZP1")
        self.assertEqual(doc["etfs"]["QZP3"]["why"], "speed rank 3: no room under etf_max 3 for the QZP3/QZP4 pair")
        self.assertEqual(doc["etfs"]["QZP3"]["sector"], "Other side")
        self.assertTrue(etf.etf_file_text(doc).endswith("}\n"))


class Premium(unittest.TestCase):
    def test_candidates(self):
        cfg = config.ListsConfig()
        cfg.premium_seed = ["QZS1", "QZS9"]
        cfg.premium_allowlist = ["QZS2"]
        cfg.premium_denylist = ["QZS9"]
        cfg.etf_pool_3x = ["QZA1"]
        u = premium.universe_from_csv("snap", "Ticker,Price,ATR,Avg_Volume,Market_Cap\nQZS3,50,5,2e7,\n"
                                              "QZA1,50,5,2e7,\nQZS4,10,5,2e7,\nQZS2,50,5,2e7,3e9\n")
        prof = {"QZS1": common.ProfileRow("x", 5e9)}
        got = [(c.ticker, c.market_cap) for c in premium.premium_candidates(cfg, u, prof)]
        self.assertEqual(got, [("QZS1", 5e9), ("QZS2", 3e9), ("QZS3", None)])
        self.assertEqual(premium.read_universe(IN + "/osa").snapshot, "20261214_160501")
        self.assertEqual(premium.read_universe("/nonexistent").snapshot, "")

    def test_a237_key_placeholders_name_fields_of_the_key_map(self):
        # the request asked for "secret", the record has "secret_key": every live fetch would fail
        with open(os.path.join(REPO, "etc", "key_map.json")) as f:
            fields = json.load(f)["records"]["lists/alpaca"]["fields"]
        for _h, v in sources.KEY_HEADERS:
            if v.startswith("{key:"):
                self.assertIn(v[5:-1], fields)

    def test_a438_the_universe_is_the_newest_finished_run(self):
        # A438 (H12): a run folder with gather.json (no out/lists.json) is the newest universe; a run still being
        # gathered or one that failed is not
        root = tempfile.mkdtemp(prefix="osa_lists_osa_run_")
        self.addCleanup(shutil.rmtree, root, True)
        d = root + "/var/osa_sip_run_cpp/driver/"
        csv = ("Ticker,Price,ATR,Avg_Volume,Market_Cap\nQZU1,25.5,1.2,3500000,4e9\nQZU2,8.25,0.6,900000,\n"
               "QZU3,140,6.5,12000000,2.1e10\n")

        def run(stamp, gather, lists):
            os.makedirs(d + stamp + "/inputs")
            with open(d + stamp + "/inputs/universe.csv", "w") as f:
                f.write(csv)
            if gather:
                with open(d + stamp + "/gather.json", "w") as f:
                    f.write(gather)
            if lists:
                os.makedirs(d + stamp + "/out")
                with open(d + stamp + "/out/lists.json", "w") as f:
                    f.write("{}")

        run("20261218_200002", "", True)
        run("20261223_090003", '{"hot": 3, "symbols": 3, "entries": 3}', False)
        run("20261223_090502", "", False)
        run("20261223_091003", '{"error": "no screens"}', False)
        u = premium.read_universe(root)
        self.assertEqual(u.snapshot, "20261223_090003")
        self.assertTrue(u.have and len(u.rows) == 3)
        self.assertTrue(u.rows[0].price and u.rows[0].atr and u.rows[0].avg_volume)
        self.assertEqual(premium.universe_age_days(u, "2026-12-23"), 0)
        self.assertEqual(premium.universe_age_days(u, "2026-12-30"), 7)
        self.assertEqual(premium.universe_age_days(premium.Universe(), "2026-12-30"), -1)

    def test_misses_and_period(self):
        cfg = config.ListsConfig()
        m = premium.premium_metrics([DailyBar("d", 10, 11, 9, 10, 100)] * 5, 14, 20)
        self.assertEqual(premium.misses(cfg, m, None), ["4 sessions of bars (needs 14)"])
        m = premium.premium_metrics([DailyBar("d", 10, 11, 9, 10, 100)] * 20, 14, 20)
        self.assertEqual(premium.misses(cfg, m, 1.5e9), ["price 10.0 under 20", "ATR $ 2.0 under 4",
                                                         "dollar volume 1000.0 under 5e+08",
                                                         "market cap 1.5B under 2B"])
        self.assertEqual(premium.period_first_day("2026-03-31", 24), "2026-01-30")
        self.assertEqual(premium.period_first_day("2024-03-30", 30), "2024-01-29")
        self.assertEqual(premium.period_first_day("2026-12-14", 30), "2026-10-13")
        self.assertEqual(premium.period_first_day("x", 30), "")


class Night(unittest.TestCase):
    def test_a276_after_hours_from_bars_on_the_half_day(self):
        from osa.calendar import market as cal
        from osa.data.lists import night as N
        eve = cal.days_from_civil(cal.parse_date("2026-12-24"))
        bars = [N.IntradayBar(eve, 700, 0, 0, 0, 9.0, 1000), N.IntradayBar(eve, 779, 0, 0, 0, 10.0, 1000),
                N.IntradayBar(eve, 780, 0, 0, 0, 10.5, 300), N.IntradayBar(eve, 900, 0, 0, 0, 11.0, 200)]
        ah = N.after_hours_from_bars(bars)
        self.assertEqual(ah["AH_Last"], 11.0)
        self.assertEqual(ah["AH_Volume"], 500)
        self.assertEqual(ah["AH_Change"], 11.0 / 10.0 - 1)   # against the 12:59 bar, the half day's regular close
        self.assertEqual(ah["AH_Day"], "2026-12-24")

    def test_a273_closed_market_news_waits_for_its_fresh_at(self):
        # a hot list item stamped with the next session's 04:00 is judged by its publication before then
        from osa.calendar import market as cal
        from osa.data.lists import night as N
        pub = cal.from_et(cal.parse_date("2026-12-25"), 10 * 60)
        fresh = cal.from_et(cal.parse_date("2026-12-28"), 4 * 60)

        def z(t):
            import time
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))

        doc = {"items": [{"symbol": "QZNA", "rating": "up_lot", "published": z(pub), "fresh_at": z(fresh)}]}
        self.assertIn("QZNA", N.hot_candidates(doc, pub + 3600))         # the same evening: by its publication
        self.assertNotIn("QZNA", N.hot_candidates(doc, pub + 30 * 3600))  # a day later, before fresh_at: too old
        self.assertIn("QZNA", N.hot_candidates(doc, fresh + 60))         # fresh_at passed: kept


class AssetNames(unittest.TestCase):
    def test_names(self):
        doc = json.loads(slurp(IN + "/answers/alpaca_assets.1.json"))
        n = names_from_assets(doc, False)
        self.assertEqual(n, {"QZA1": "Qz Synthetic Daily Alpha Bull 3X Shares", "QZN1": "Qz Café Holdings",
                             "QZS1": "Qz Seed One Inc", "QZS2": "Qz Seed Two Corp", "QZ/W1": "Qz Warrant"})
        self.assertIn("QZX1", names_from_assets(doc, True))
        self.assertEqual(names_from_assets({"a": 1}, False), {})
        self.assertEqual(read_names_file(IN + "/old_asset_names.json"), {"QZOLD1": "Qz Old Name",
                                                                         "QZS1": "Qz Seed One Old"})
        self.assertEqual(names_file_text({"B": "x", "A": "é"}), '{\n"A": "\\u00e9",\n"B": "x"\n}\n')


class Sources(unittest.TestCase):
    def test_symbols_and_pages(self):
        self.assertEqual(sources.alpaca_symbol("brk-b"), "BRK.B")
        for bad in ("^VIX", "QZA1.TO", "A=B", "", "QZAAAAAAAAA1"):
            self.assertEqual(sources.alpaca_symbol(bad), "")
        out = {}
        ok, tok, why = sources.parse_daily_page(
            '{"bars": {"QZA1": [{"t": "2026-12-14T05:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10.9},'
            '{"t": "bad"}]}, "next_page_token": "n"}', out)
        self.assertEqual((ok, tok), (True, "n"))
        self.assertEqual((out["QZA1"][0].day, out["QZA1"][0].v), ("2026-12-14", 10.0))
        self.assertEqual(sources.parse_daily_page('{"message": "forbidden"}', {}), (False, "", "forbidden"))
        self.assertEqual(sources.parse_daily_page("[]", {})[2], "the bars answer is not a JSON object")

    def test_fetch_from_saved_answers(self):
        f = sources.DirFetcher(IN + "/answers")
        got = sources.fetch_daily_bars(f, ["QZA1", "QZB1", "QZC1", "QZD1", "QZE1", "QZF1", "QZG1", "QZH1", "^QZ"],
                                       "2026-10-13", "lists/alpaca")
        self.assertEqual(got.invalid, ["QZH1"])
        self.assertEqual(sorted(got.missing), ["QZH1", "^QZ"])
        self.assertEqual((got.requests, got.failed, got.error), (3, 0, ""))
        self.assertEqual(len(f.asked[0].symbols), 8)
        self.assertEqual(len(f.asked[1].symbols), 7)
        self.assertIn(("start", "2026-10-13T04:00:00Z"), f.asked[0].params)
        self.assertIn(("page_token", "p2"), f.asked[2].params)
        for r in f.asked:   # a label and a path, never a host; placeholders, never key values
            self.assertNotIn("://", r.path)
            self.assertTrue(all(v.startswith("{key:") or v == "application/json" for _k, v in r.headers))
        none = sources.fetch_daily_bars(sources.DirFetcher(IN + "/nothing"), ["QZA1"], "2026-10-13", "lists/alpaca")
        self.assertEqual((none.error, none.failed, none.missing), ("no recorded answer alpaca_daily.1", 1, ["QZA1"]))
        a = sources.fetch_asset_names(sources.DirFetcher(IN + "/answers_short"), "lists/alpaca", 3)
        self.assertEqual((a.ok, a.source), (False, "Alpaca trading API: only 2 names"))

    def test_no_network_modules(self):
        import osa.data.lists as pkg
        d = os.path.dirname(pkg.__file__)
        for fn in sorted(os.listdir(d)):
            if fn.endswith(".py"):
                text = slurp(os.path.join(d, fn))
                for word in ("urllib", "http.client", "socket", "requests", "ssl"):
                    self.assertNotRegex(text, r"^\s*(import|from)\s+%s\b" % word.replace(".", r"\."), fn)


class Service(unittest.TestCase):
    def test_names_and_paths(self):
        self.assertEqual(service.list_names(), ["etf", "premium", "asset_names"])
        self.assertEqual(service.job_name("etf"), "lists_etf")
        self.assertEqual(service.staging_file("/s", "premium"), "/s/var/osa_sip_run_cpp/premium_effective.json")
        self.assertEqual(service.status_path("/d", "etf"), "/d/lists/status/etf.json")
        owns, why = service.osa_owns_feeds("/nonexistent")
        self.assertFalse(owns)
        self.assertIn("missing: the default", why)

    def test_asset_names_without_anything_leaves_the_file(self):
        d = tempfile.mkdtemp(prefix="osa_lists_svc_")
        try:
            o = service.RunOptions(prod_data=d, osa_data=d + "/none", staging=d + "/stg", no_fetch_why="none here",
                                   now=1797298502)
            r = service.build_list("asset_names", o)
            self.assertEqual(r.rc, 2)
            self.assertIn("no source answered (none here) and no asset day cache", r.message)
            self.assertFalse(os.path.exists(service.staging_file(d + "/stg", "asset_names")))
            self.assertEqual(json.loads(slurp(service.status_path(d, "asset_names")))["failures_in_row"], 1)
        finally:
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
