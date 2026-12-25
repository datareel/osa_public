# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Each core's own SIP lists (python/osa/data/sip/core_lists.py, `osa_services sip cores`): the cases of the engine's
osa_prod/cpp/tests/test_sip_core_lists.cpp on the synthetic SIP run (tests/fixtures/sip_synth), and the parity with
the reference engine in the world of tests/fixtures/sip_core_lists_synth: the command's report and every list file it
writes byte-equal to expected/.

  - the settings overlay: production's settings write no short list, short_top 10 writes it, the long list stays
    production's; daytrade_top 3 gives a shorter list; the inputs folder is never written;
  - etc/sip_core_lists.json is typed (schema, unknown keys, keys outside the SIP run settings, kinds, production's
    records and model params, core names), and the repo's file loads;
  - the targets: enabled SIP cores with an osa_core, grouped by osa_core, short side marked; a hold or disabled core
    gets none;
  - the command: the newest complete production run, once per run, --dry-run, no write under the stock project's data
    until a root is handed over, no production run is not a failure."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import unittest

from osa.core import json_io
from osa.data.sip import core_lists as cl
from osa.data.sip.run import RunOptions, run_plan
from tests import scen

FIX = os.path.join(scen.REPO, "tests", "fixtures", "sip_core_lists_synth")
SYN = os.path.join(scen.REPO, "tests", "fixtures", "sip_synth")
REP = "/screeners/sip/reports/"
NOW = "1797296400"
sys.path.insert(0, FIX)
import make_world  # noqa: E402  (the fixture's world builder, shared with make_goldens.sh)

sys.path.pop(0)


def production_inputs(d):
    """the synthetic after-hours run with production's short_top 0, into d/inputs"""
    subprocess.run([sys.executable, os.path.join(SYN, "make_inputs.py"), d + "/inputs", "post"], check=True,
                   stdout=subprocess.DEVNULL)
    m, _ = json_io.read_json(d + "/inputs/meta.json")
    m["settings"]["short_top"] = 0
    json_io.atomic_write(d + "/inputs/meta.json", json.dumps(m, indent=1) + "\n")
    return d + "/inputs"


def put_production_run(root, stamp, old_osa_style=False):
    run = root + "/var/osa_sip_run_cpp/driver/" + stamp
    inp = production_inputs(run)
    if old_osa_style:
        json_io.atomic_write(run + "/out/lists.json", "{}\n")
    else:
        json_io.atomic_write(run + "/gather.json", '{"symbols": 1}\n')
    return inp


def tree(root):
    out = {}
    for dp, _d, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            if fn.endswith(".lock"):
                continue
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = f.read()
    return out


def csv_rows(p):
    with open(p, encoding="utf-8") as f:
        return f.read().count("\n") - 1


class World:
    """the world of make_world.py, in a scratch folder of its own; production_run False: no production run"""

    def __init__(self, name, production_run=True):
        self.tmp = scen.scratch("sip_core_lists_" + name)
        self.prod_root = make_world.build(self.tmp)
        self.osa, self.home = self.tmp + "/osa_data", self.tmp + "/home"
        self.staging = self.prod_root + "/staging/osa_data"
        if not production_run:
            shutil.rmtree(self.staging + "/var/osa_sip_run_cpp")
        self.out = ""

    def run(self, args):
        env = {k: os.environ.get(k) for k in ("OSA_PUBLIC_DATA", "OSA_PUBLIC_OSA_DATA", "HOME")}
        os.environ.update(OSA_PUBLIC_DATA=self.prod_root, OSA_PUBLIC_OSA_DATA=self.osa, HOME=self.home)
        o, e = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stderr(e):
                rc = cl.main(args, scen.REPO, o)
        finally:
            for k, v in env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.out, self.err = o.getvalue(), e.getvalue()
        return rc

    def report(self):
        return json.loads(self.out)


class Overlay(unittest.TestCase):
    def test_overlay_writes_the_short_list_and_keeps_productions_long_list(self):
        tmp = scen.scratch("sip_core_lists_overlay")
        inp = production_inputs(tmp + "/run")
        before = tree(inp)
        p = RunOptions(inputs=inp, data_root=tmp + "/prod")
        pr = run_plan(p)
        self.assertEqual(pr.rc, 0, pr.error)
        self.assertFalse(pr.shorts_written)
        self.assertFalse(os.path.exists(p.data_root + REP + "sip_daytrade_short_top10.csv"))
        c = RunOptions(inputs=inp, data_root=tmp + "/core", settings_overlay={"short_top": 10})
        cr = run_plan(c)
        self.assertEqual(cr.rc, 0, cr.error)
        self.assertTrue(cr.shorts_written)
        self.assertTrue(os.path.exists(c.data_root + REP + "sip_daytrade_short_top10.csv"))
        with open(p.data_root + REP + "sip_daytrade_top10.csv", "rb") as a, \
                open(c.data_root + REP + "sip_daytrade_top10.csv", "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual(json_io.read_json(inp + "/meta.json")[0]["settings"]["short_top"], 0)
        self.assertEqual(tree(inp), before)

    def test_own_settings_give_a_different_list_than_production(self):
        tmp = scen.scratch("sip_core_lists_differ")
        inp = production_inputs(tmp + "/run")
        p = RunOptions(inputs=inp, data_root=tmp + "/prod")
        self.assertEqual(run_plan(p).rc, 0)
        c = RunOptions(inputs=inp, data_root=tmp + "/core", settings_overlay={"daytrade_top": 3})
        self.assertEqual(run_plan(c).rc, 0)
        pn, cn = csv_rows(p.data_root + REP + "sip_daytrade_top10.csv"), csv_rows(c.data_root + REP + "sip_daytrade_top10.csv")
        self.assertGreater(pn, 3)
        self.assertTrue(1 <= cn <= 3)

    def test_no_gainers_file_for_a_cores_lists(self):
        tmp = scen.scratch("sip_core_lists_gainers")
        inp = production_inputs(tmp + "/run/x")
        os.makedirs(tmp + "/run/screens_gainers/out")
        sys.path.insert(0, SYN)
        try:
            import make_inputs
            make_inputs.make_scan(tmp + "/run/screens_gainers/out/alpaca_scan.json")
        finally:
            sys.path.pop(0)
        shutil.move(inp, tmp + "/run/inputs")
        inp = tmp + "/run/inputs"
        self.assertEqual(run_plan(RunOptions(inputs=inp, data_root=tmp + "/prod")).rc, 0)
        self.assertTrue(os.path.isdir(tmp + "/prod/screeners/sip/gainers"))
        self.assertEqual(run_plan(RunOptions(inputs=inp, data_root=tmp + "/core", gainers=False)).rc, 0)
        self.assertFalse(os.path.exists(tmp + "/core/screeners/sip/gainers"))


def _tickers(p):
    with open(p, encoding="utf-8") as f:
        lines = f.read().splitlines()
    col = lines[0].split(",").index("Ticker")
    return [ln.split(",")[col] for ln in lines[1:] if ln]


class HourlyVolume(unittest.TestCase):
    def test_hourly_volume_places_come_after_the_held_spots(self):
        tmp = scen.scratch("sip_hvplaces")
        inp = production_inputs(tmp + "/run")
        p = RunOptions(inputs=inp, data_root=tmp + "/prod")
        self.assertEqual(run_plan(p).rc, 0)
        prod_rows = csv_rows(p.data_root + REP + "sip_daytrade_top10.csv")
        c = RunOptions(inputs=inp, data_root=tmp + "/core", settings_overlay={
            "sel_hv_source": "add", "sel_hv_places": 3, "sel_hv_min_rel": 0, "sel_hv_min_dollars": 0,
            "sel_hv_min_change": -1, "sel_hv_max_change": 10})
        self.assertEqual(run_plan(c).rc, 0)
        core_rows = csv_rows(c.data_root + REP + "sip_daytrade_top10.csv")
        self.assertGreater(core_rows, prod_rows)
        self.assertLessEqual(core_rows, prod_rows + 3)

    def test_hourly_volume_universe_lists_from_the_picks_alone(self):
        tmp = scen.scratch("sip_hvuniverse")
        inp = production_inputs(tmp + "/run")
        p = RunOptions(inputs=inp, data_root=tmp + "/prod")
        self.assertEqual(run_plan(p).rc, 0)
        with open(p.data_root + REP + "sip_daytrade_top10.csv", "rb") as fh:
            prod = fh.read()
        intraday = set()
        with open(inp + "/bars.jsonl", encoding="utf-8") as fh:
            for line in fh:
                if '"k": "m"' in line:
                    b = json.loads(line)
                    intraday.add(b.get("s", ""))
        with open(inp + "/universe.csv", encoding="utf-8") as fh:
            uni = [ln.split(",")[0] for ln in fh.read().splitlines()[1:]]
        picks = [t for t in reversed(uni) if t and t in intraday][:8]
        self.assertGreaterEqual(len(picks), 4)
        pj, xs, g = [], {}, 90.0
        for t in picks:
            pj.append({"symbol": t, "growth": g, "rel": 5, "price": 10, "change": 0.02, "day_volume": 500000,
                       "avg_volume": 1000000})
            xs[t] = 100 * g / (g + 1)
            g -= 10
        json_io.atomic_write(inp + "/hv_picks.json", json.dumps({"schema": "hv_picks/1", "at": "10:00", "picks": pj,
                                                                 "x_score": xs}) + "\n")
        off = RunOptions(inputs=inp, data_root=tmp + "/off")
        self.assertEqual(run_plan(off).rc, 0)
        with open(off.data_root + REP + "sip_daytrade_top10.csv", "rb") as fh:
            self.assertEqual(fh.read(), prod)
        overlay = {"sel_universe": "hourly_volume", "sel_tickers": False, "sel_gainers": False, "sel_news": False,
                   "sel_picks_owner": False, "sel_picks_news": False, "sel_picks_premarket": False,
                   "sel_picks_gap": False, "sel_picks_finviz": False, "news_hot_all": False, "daytrade_top": 50,
                   "daytrade_min_score": 0, "session_min_score": 0, "news_hot_min_score": 0,
                   "news_hot_block_down": False}
        on = RunOptions(inputs=inp, data_root=tmp + "/on", settings_overlay=overlay)
        r = run_plan(on)
        self.assertEqual(r.rc, 0, r.error)
        listed = _tickers(on.data_root + REP + "sip_daytrade_top10.csv")
        self.assertTrue(listed)
        for t in listed:
            self.assertIn(t, picks)
        self.assertEqual([t for t in picks if t in listed], listed)   # the picks' order (x_score)
        os.remove(inp + "/hv_picks.json")
        none = RunOptions(inputs=inp, data_root=tmp + "/none", settings_overlay=overlay)
        nr = run_plan(none)
        f = none.data_root + REP + "sip_daytrade_top10.csv"
        self.assertTrue(nr.rc != 0 or not os.path.exists(f) or csv_rows(f) <= 0)


class ConfigFile(unittest.TestCase):
    BASE = {"short_top": 0, "tech_gate": True, "daytrade_top": 10, "bars_source": "auto", "model_params": {},
            "etf_effective": None, "market_regime": {}}

    def refused(self, obj, word):
        c, why = cl.parse_core_lists(obj, self.BASE)
        self.assertIsNone(c, obj)
        self.assertIn(word, why)

    def test_core_lists_file_is_typed(self):
        c, why = cl.parse_core_lists({"schema": "sip_core_lists/1", "cores": {
            "short_bias": {"short_top": 10}, "private_rules": {"tech_gate": False}, "open_momentum": {}}}, self.BASE)
        self.assertEqual(why, "")
        self.assertEqual(len(c.cores), 3)
        self.assertEqual(c.cores["short_bias"]["short_top"], 10)
        S = "sip_core_lists/1"
        self.refused({"cores": {}}, "schema")
        self.refused({"schema": S, "cores": {}, "oops": 1}, "unknown key oops")
        self.refused({"schema": S, "cores": {"x": {"no_such": 1}}}, "not a SIP run setting")
        self.refused({"schema": S, "cores": {"x": {"short_top": "10"}}}, "must be a number")
        self.refused({"schema": S, "cores": {"x": {"tech_gate": 0}}}, "must be a boolean")
        self.refused({"schema": S, "cores": {"x": {"model_params": {}}}}, "production's record")
        self.refused({"schema": S, "cores": {"x": {"etf_effective": None}}}, "production's record")
        self.refused({"schema": S, "cores": {"Bad-Name": {}}}, "not an old_osa core name")
        self.refused({"schema": S, "cores": {"x": 3}}, "must be an object")
        # the selection switches (docs/sip_plan.md "Selection switches"): typed by their defaults
        c, why = cl.parse_core_lists({"schema": S, "cores": {"x": {
            "sel_order": "hourly_growth", "sel_active_by": "hourly_growth", "sel_growth_pool": 200,
            "sel_score_floor": False, "sel_picks_owner": False}}}, self.BASE)
        self.assertEqual(why, "")
        self.assertEqual(c.cores["x"]["sel_order"], "hourly_growth")
        self.refused({"schema": S, "cores": {"x": {"sel_order": "by_luck"}}}, "not one of its choices")
        self.refused({"schema": S, "cores": {"x": {"sel_news": "no"}}}, "must be a boolean")
        self.refused({"schema": S, "cores": {"x": {"sel_growth_pool": True}}}, "must be a number")
        c, why = cl.parse_core_lists({"schema": S, "cores": {"a": {"sel_universe": "hourly_volume"}}}, self.BASE)
        self.assertEqual(why, "")
        self.refused({"schema": S, "cores": {"a": {"sel_universe": "hourly"}}}, "not one of its choices")

    def test_the_repos_file_loads(self):
        c, why = cl.load_core_lists("", scen.REPO)
        self.assertEqual(why, "")
        self.assertEqual(c.cores["short_bias"]["short_top"], 10)
        self.assertEqual(c.cores["open_momentum"], {})
        self.assertNotIn("private_rules", c.cores)   # a private core's own keys are not published


class Targets(unittest.TestCase):
    def test_targets_are_the_enabled_sip_cores_with_an_osa_core(self):
        w = World("targets")
        t, notes = cl.core_list_targets(w.prod_root)
        self.assertEqual([x.osa_core for x in t], ["private_rules", "short_bias"])   # tam_private: hold; open_momentum: off
        self.assertEqual(t[0].cores, ["private_rules", "private_rules_simple"])
        self.assertFalse(t[0].short_side)
        self.assertTrue(t[1].short_side)
        cfg = cl.CoreListsConfig()
        ov, note = cl.overlay_for(cfg, t[1], {"short_top": 0})
        self.assertEqual(ov, {"short_top": 10})
        self.assertTrue(note)
        ov, note = cl.overlay_for(cfg, t[0], {"short_top": 0})
        self.assertEqual((ov, note), ({}, ""))


class Command(unittest.TestCase):
    def test_cores_command_writes_each_cores_lists_from_the_shared_inputs(self):
        w = World("cli")
        inp = w.staging + "/var/osa_sip_run_cpp/driver/" + make_world.STAMP + "/inputs"
        # an older complete run and a newer one still being gathered (no gather.json): the newest complete one
        put_production_run(w.staging, "20261214_190001")
        json_io.atomic_write(w.staging + "/var/osa_sip_run_cpp/driver/20261214_201001/inputs/meta.json", "{}")
        inputs_before, var_before = tree(inp), tree(w.prod_root + "/var")
        self.assertEqual(w.run(["--latest"]), 0, w.err)
        rep = w.report()
        self.assertEqual(rep["inputs"], inp)
        self.assertEqual(rep["provider_calls"], 0)
        self.assertEqual(sorted(rep["cores"]), ["private_rules", "short_bias"])
        d = w.staging + "/cores/private_rules" + REP
        self.assertTrue(1 <= csv_rows(d + "sip_daytrade_top10.csv") <= 3)
        for f in ("sip_daytrade_top10_post.csv", "sip_candidates.csv"):
            self.assertTrue(os.path.exists(d + f), f)
        self.assertFalse(os.path.exists(d + "sip_daytrade_short_top10.csv"))
        self.assertFalse(os.path.exists(w.staging + "/cores/private_rules/screeners/sip/gainers"))
        s = w.staging + "/cores/short_bias" + REP
        self.assertTrue(os.path.exists(s + "sip_daytrade_short_top10_post.csv"))
        self.assertGreater(csv_rows(s + "sip_daytrade_short_top10.csv"), 0)
        self.assertTrue(rep["cores"]["short_bias"]["shorts_written"])
        self.assertEqual(rep["cores"]["short_bias"]["own_settings"]["short_top"], 10)
        self.assertEqual(tree(inp), inputs_before)
        new = set(tree(w.prod_root + "/var")) - set(var_before)
        self.assertEqual(new, {"sip/core_lists/state.json"})   # no service status, rate gate file, key or cookie
        self.assertFalse(os.path.exists(w.prod_root + "/services"))
        self.assertEqual(tree(w.osa), {})
        lists = tree(w.staging + "/cores")
        self.assertEqual(w.run(["--latest"]), 0)                 # once per production run
        self.assertIn("skipped", w.report())
        self.assertEqual(tree(w.staging + "/cores"), lists)
        self.assertEqual(w.run(["--latest", "--force", "--dry-run"]), 0)
        self.assertEqual(w.report()["overlays"]["private_rules"]["daytrade_top"], 3)
        self.assertEqual(tree(w.staging + "/cores"), lists)

    def test_no_write_under_the_stock_projects_data_until_a_root_is_handed_over(self):
        w = World("owner", production_run=False)
        inp = put_production_run(w.osa, "20261214_200001", old_osa_style=True)
        osa_before = tree(w.osa)
        self.assertEqual(w.run(["--data", w.osa, "--latest"]), 2)
        self.assertEqual(w.run(["--data", w.osa + "/cores", "--latest"]), 2)
        self.assertEqual(tree(w.osa), osa_before)
        self.assertFalse(os.path.exists(w.prod_root + "/var/sip/core_lists/state.json"))
        self.assertEqual(w.run(["--latest"]), 0, w.err)           # the stock project's run, into staging
        self.assertEqual(w.report()["inputs"], inp)
        self.assertTrue(os.path.exists(w.staging + "/cores/short_bias" + REP + "sip_daytrade_short_top10.csv"))
        self.assertEqual(tree(w.osa), osa_before)
        # the engine writes the stock project's root once the takeover hands it over; the twin takes a handed-over
        # root only inside its own data folder (python/osa/core/output_root.py), so it keeps writing staging
        json_io.atomic_write(w.prod_root + "/etc/output_root.json",
                             json.dumps({"schema": "output_root/1", "root": w.osa}) + "\n")
        self.assertEqual(w.run(["--latest", "--force"]), 0, w.err)
        self.assertEqual(w.report()["out_root"], w.staging)
        self.assertEqual(tree(w.osa), osa_before)
        # a root handed over inside the twin's data folder is used
        hand = w.prod_root + "/handed/osa_data"
        os.makedirs(hand)
        json_io.atomic_write(w.prod_root + "/etc/output_root.json",
                             json.dumps({"schema": "output_root/1", "root": hand}) + "\n")
        self.assertEqual(w.run(["--latest", "--force"]), 0, w.err)
        self.assertTrue(os.path.exists(hand + "/cores/private_rules" + REP + "sip_daytrade_top10.csv"))
        self.assertTrue(os.path.exists(hand + "/cores/short_bias" + REP + "sip_daytrade_short_top10.csv"))

    def test_no_production_run_is_not_a_failure(self):
        w = World("none", production_run=False)
        self.assertEqual(w.run(["--latest"]), 0)
        self.assertIn("skipped", w.report())
        self.assertFalse(os.path.exists(w.staging + "/cores"))

    def test_usage(self):
        w = World("usage", production_run=False)
        self.assertEqual(w.run([]), 64)
        self.assertEqual(w.run(["--bogus"]), 64)


class EngineParity(unittest.TestCase):
    def test_report_and_every_list_file_byte_equal_to_the_engine(self):
        w = World("parity")
        self.assertEqual(w.run(["--latest", "--now", NOW]), 0, w.err)
        with open(FIX + "/expected/report.json", encoding="utf-8") as f:
            self.assertEqual(w.out.replace(w.tmp, "@ROOT@"), f.read())
        exp = FIX + "/expected"
        n = 0
        for dp, _d, fns in os.walk(exp + "/cores"):
            for fn in fns:
                rel = os.path.relpath(os.path.join(dp, fn), exp)
                with open(os.path.join(exp, rel), "rb") as a, open(os.path.join(w.staging, rel), "rb") as b:
                    self.assertEqual(a.read(), b.read(), rel)
                n += 1
        got = sum(1 for dp, _d, fns in os.walk(w.staging + "/cores") for fn in fns if fn.endswith((".csv", ".txt")))
        self.assertEqual(got, n)   # no list file missing or extra
        self.assertGreater(n, 20)



class NoScore(unittest.TestCase):
    def test_no_score_waits_for_the_first_picks_then_fails(self):
        # 12/24: the hourly volume core scored nothing 04:00-04:30 (rc 4) before its first hour of volume: waiting, not
        # a failure; the same for 12 production runs in a row (an hour) is an outage, a FAIL. A run that scores clears it
        s = cl.no_score_step(0, 7)
        self.assertTrue(s.runs == 0 and not s.fail and not s.text)
        s = cl.no_score_step(4, 0)
        self.assertTrue(s.runs == 1 and not s.fail)
        self.assertTrue(s.text.startswith("waiting for the first picks"))
        runs = 0
        for _ in range(8):   # 04:00 .. 04:30
            runs = cl.no_score_step(4, runs).runs
        self.assertEqual(runs, 8)
        self.assertFalse(cl.no_score_step(4, 10).fail)
        s = cl.no_score_step(4, 11)
        self.assertTrue(s.fail and s.runs == cl.NO_SCORE_FAIL_RUNS)
        self.assertIn("an outage", s.text)
        self.assertEqual(cl.no_score_step(1, 11).runs, 0)   # another failure is its own (rc 1 as before)


if __name__ == "__main__":
    unittest.main()
