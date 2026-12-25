# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""run: one SIP plan run from a run inputs folder to the CSV files under data_root (screeners/sip/reports/...,
var/internal/<same>, the archive copies, the gainers file and all_stocks/osa_sip_last_update.txt), then the site pages
and the watch list (pages.py). With RunOptions.charts (`osa_services sip run --charts`) the per-ticker charts and the
summary timelines are drawn first, as SVG (python/osa/charts), and the CSV files then carry each pick's Chart name."""
import copy
import json
import math
import os
import sys
import time

from osa.charts import sip_charts, sip_timelines
from osa.core.sip_plan_settings import load_sip_plan_settings
from osa.data.sip import daytrade as dtm
from osa.data.sip import pages, shorts
from osa.data.sip.analyze import ParamsError
from osa.data.sip.base import (RunInputs, csv_field, jbool, jstr, parse_csv, public_table, read_json, rstr,
                                session_phase, to_csv, write_file, ymd_iso)
from osa.data.sip.corrections import load_corrections
from osa.data.sip.derived import derived_name, derived_table
from osa.data.sip.gainers import write_gainers, write_losers
from osa.data.sip.hv_universe import apply_hv_universe
from osa.data.sip.lists import BarsReader, mark_news_hot, mark_pick, results_rows, strip_private
from osa.data.sip.outputs import (candidates_table, dt_frame, movers_table, prune_runs, round4, screen_table,
                                   single_entry, table_rows, write_public_csv)
from osa.data.sip.score import RunBars, params_from_settings, score_row
from osa.data.sip.select import run_picks, select, selection_json
from osa.data.sip.tech import TechSettings


class RunOptions:
    def __init__(self, inputs="", data_root="", work="", corrections="", archive=True, scan="", now_utc=0,
                 legacy_columns=True, pool_requests=None, pages=True, charts=False, chart_dpi=110.0,
                 chart_archive=True, plan_charts=True, gainers=True, settings_overlay=None):
        self.inputs = inputs            # the run inputs folder
        self.data_root = data_root      # where the files go
        self.work = work                # optional: the run's work files
        self.corrections = corrections  # replay only: a recorded run's corrections file ("" = none)
        self.archive = archive          # the archive copies (and their pruning to keep_runs)
        self.scan = scan                # optional: the recorded gainers scan
        self.now_utc = now_utc          # the write time (0 = the clock)
        self.legacy_columns = legacy_columns
        self.pool_requests = pool_requests   # a list: the pool stage (no file written; the symbols asked for)
        self.pages = pages              # the site pages and the watch list after the CSV files (off: CSV files only)
        self.charts = charts            # the SVG charts before the CSV files (off by default: the parity runs)
        self.chart_dpi = chart_dpi
        self.chart_archive = chart_archive   # the dated copy of each card chart and summary timeline
        self.plan_charts = plan_charts       # the <T>_plan_<list>_public.svg charts
        self.gainers = gainers               # False: no gainers file from the scan (a core's own lists: production's)
        # a core's own list settings laid over the run's settings record (meta.json "settings") after the inputs are
        # read (core_lists.py; the engine's sip_core_lists.h). Each key replaces the run's value; {} = as recorded
        self.settings_overlay = dict(settings_overlay or {})


class RunResult:
    def __init__(self):
        self.rc = 0                    # 0 ok, 1 failed, 4 no stock scored (nothing published)
        self.error = ""
        self.stamp = self.phase = self.session_day = ""
        self.scored = self.failed = self.day_picks = self.session_picks = self.short_picks = 0
        self.shorts_written = False
        self.corrections = ""
        self.files = []
        self.charts_intraday = self.charts_plan = self.charts_failed = self.charts_summary = 0


def _nan_null(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {k: _nan_null(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_nan_null(x) for x in v]
    return v


def _work_dump(v, indent=None):
    """a work file's JSON (NaN as null, as the engine writes it)"""
    if indent is None:
        return json.dumps(_nan_null(v), separators=(",", ":"), ensure_ascii=False)
    return json.dumps(_nan_null(v), indent=indent, ensure_ascii=False)


def _put(res, root, rel, body):
    if not write_file(root + "/" + rel, body):
        return False
    res.files.append(rel)
    return True


def _put_public(res, root, rel, t):
    if not write_public_csv(root, rel, t):
        return False
    res.files.append(rel)
    res.files.append("var/internal/" + rel)
    # A226: the derived-only copy beside it (derived.py), what the upload sends to the web host
    d = derived_name(rel)
    if not write_file(root + "/" + d, to_csv(derived_table(public_table(t)))):
        return False
    res.files.append(d)
    return True


DROPPED_COLUMNS = {"Employees", "Employees_Source", "Employees_As_Of", "Tiny_Staff", "Tiny_Lab", "Crowdfunded_Origin",
                   "Crowdfunding_Forms", "Crowdfunding_First", "Crowdfunding_Last", "Crowdfunding_As_Of"}


def as_osa_makes_it(text):
    """the producer's CSV as osa_prod makes it: the dropped columns taken out and every Chart field empty"""
    t = parse_csv(text)
    cols = [i for i, c in enumerate(t.columns) if c not in DROPPED_COLUMNS]
    out = [",".join(csv_field(t.columns[i]) for i in cols) + "\n"]
    for row in t.rows:
        out.append(",".join(csv_field(row[i] if (i < len(row) and t.columns[i] != "Chart") else "") for i in cols) + "\n")
    return "".join(out)


def compare_plan_csv(expected_text, got_text):
    """"" when equal (byte for byte, or after as_osa_makes_it), else the first difference"""
    if expected_text == got_text:
        return ""
    want = as_osa_makes_it(expected_text)
    if want == got_text:
        return ""
    a, b = parse_csv(want), parse_csv(got_text)
    if a.columns != b.columns:
        return "the header differs"
    if len(a.rows) != len(b.rows):
        return "rows: expected %d, got %d" % (len(a.rows), len(b.rows))
    for r in range(len(a.rows)):
        for k in range(len(a.columns)):
            x = a.rows[r][k] if k < len(a.rows[r]) else ""
            y = b.rows[r][k] if k < len(b.rows[r]) else ""
            if x != y:
                return "row %d %s: expected '%s', got '%s'" % (r + 1, a.columns[k], x, y)
    return "the bytes differ outside the fields (quoting or line ends)"


def apply_plan_settings(o, prod_data, repo):
    """etc/sip_plan.json into o.legacy_columns: "" or why (the caller stops: no files written)"""
    s, why = load_sip_plan_settings(prod_data, repo)
    if s is None:
        return why
    o.legacy_columns = s.legacy_columns
    return ""


class _Asked:
    """the pool stage: which intraday bars the lists ask for"""

    def __init__(self, out):
        self.out = out

    def __call__(self, sym):
        if sym not in self.out:
            self.out.append(sym)
        return False, [], "", False

    def reanalyze(self, sym, pb):
        return None


def _int_ns(v):
    return int(v) if (isinstance(v, (int, float)) and not isinstance(v, bool)) else None


def _draw_charts(o, L, c, stamp, res):
    """the per-ticker charts, drawn before the files, which then carry each pick's Chart name; then the summary
    timelines (the day list across 4a-8p and the session list on its own hours)"""
    dopt = sip_charts.DrawOptions(o.chart_dpi, o.chart_archive, o.plan_charts)
    dr = sip_charts.DrawResult()
    kp = [L.day.rows[i] for i in L.keep]
    sip_charts.write_intraday_charts(o.data_root, kp, L.day, c, stamp, "", dopt, dr)
    if L.has_session:
        sp = [L.session.rows[i] for i in L.session_order]
        if L.phase == "regular":                 # the day list itself: its charts are drawn above
            for r in sp:
                for k in kp:
                    if rstr(k, "Ticker") == rstr(r, "Ticker") and "Chart" in k:
                        r["Chart"] = k["Chart"]
        else:
            sip_charts.write_intraday_charts(o.data_root, sp, L.session, c, stamp, L.phase, dopt, dr)
    dl = [L.day.rows[i] for i in L.keep]
    sl = [L.session.rows[i] for i in L.session_order]
    sip_charts.write_plan_charts(o.data_root, dl, "blended", c, dopt, dr)
    if L.has_session:
        sip_charts.write_plan_charts(o.data_root, sl, L.phase, c, dopt, dr)
    if sip_timelines.write_summary_chart(o.data_root, dl, L.day, c, stamp, "", dopt, dr):
        res.charts_summary += 1
    if L.has_session and sip_timelines.write_summary_chart(o.data_root, sl, L.session, c, stamp, L.phase, dopt, dr):
        res.charts_summary += 1
    res.charts_intraday, res.charts_plan, res.charts_failed = dr.intraday, dr.plan, dr.failed
    res.files += dr.files


def run_plan(o):
    res = RunResult()
    inp = RunInputs()
    err = inp.load(o.inputs)
    if err:
        res.rc, res.error = 1, err
        return res
    if isinstance(o.settings_overlay, dict) and o.settings_overlay:   # a core's own list settings (core_lists.py)
        inp.settings = dict(inp.settings)
        for k, v in o.settings_overlay.items():
            inp.settings[k] = copy.deepcopy(v)
    res.stamp = inp.stamp
    apply_hv_universe(inp)      # sel_universe hourly_volume: the hourly volume picks (hv_universe.py)
    sel = select(inp)
    wall = int(o.now_utc) if o.now_utc > 0 else int(time.time())
    phase0 = inp.phase or session_phase(inp.now)
    if o.pool_requests is None and o.gainers:
        sp = o.scan
        if not sp:
            for rel in ("/../screens_gainers/out/alpaca_scan.json", "/../screens/out/alpaca_scan.json"):
                if os.path.exists(o.inputs + rel):
                    sp = o.inputs + rel
                    break
        if sp:
            scan, _ = read_json(sp)
            if scan is not None:
                mdv = inp.settings.get("alpaca_gainers_min_dollar_volume")
                res.files += write_gainers(o.data_root, scan, phase0, inp.now, mdv, wall)
                res.files += write_losers(o.data_root, scan, phase0, inp.now, mdv, wall)
    if o.work and not write_file(o.work + "/selection.json", _work_dump(selection_json(inp, sel), 1) + "\n"):
        res.rc, res.error = 1, "cannot write " + o.work
        return res
    bars = RunBars()
    err = bars.load(o.inputs)
    if err:
        res.rc, res.error = 1, err
        return res
    tin, _ = read_json(o.inputs + "/inputs.json")
    if not isinstance(tin, dict):
        tin = {}
    try:
        p = params_from_settings(inp.settings)
    except ParamsError as e:
        res.rc, res.error = 1, "settings: " + str(e)
        return res
    mp = inp.settings.get("model_params")
    dtm.reset_dt(mp["sip"] if (isinstance(mp, dict) and "sip" in mp) else None)
    now_ns = _int_ns(inp.meta.get("now_ns")) or 0
    nw = _int_ns(inp.meta.get("now_wall_ns"))
    now_wall_ns = nw if nw is not None else now_ns
    rows_text = []
    scored = []
    failed = {}
    for sym in sel.symbols:
        row, why = score_row(sym, inp, bars, tin, sel, p, now_ns, now_wall_ns)
        if row is None:
            failed[sym] = why
            continue
        rows_text.append(_work_dump(row) + "\n")
        scored.append(row)
    res.scored, res.failed = len(scored), len(failed)
    if o.work and (not write_file(o.work + "/rows.jsonl", "".join(rows_text)) or
                   not write_file(o.work + "/failed.json", _work_dump(failed, 1) + "\n")):
        res.rc, res.error = 1, "cannot write " + o.work
        return res
    if not scored:
        res.rc = 4
        res.error = "no stock was scored (%d failed): nothing published" % len(failed)
        return res
    hot = inp.news_hot if jbool(inp.settings, "news_hot", True) else []
    picks = run_picks(inp.picks, phase0, inp.settings)
    screen_rank = {}    # the active AI screener's order (1 = its best), when it wrote one
    if isinstance(inp.screen, dict) and isinstance(inp.screen.get("picks"), list):
        for sp_ in inp.screen["picks"]:
            t = sp_ if isinstance(sp_, str) else jstr(sp_, "symbol")
            if t and t not in screen_rank:
                screen_rank[t] = len(screen_rank) + 1
    for r in scored:
        mark_news_hot(r, hot)
        mark_pick(r, picks)
        t = r.get("Ticker")
        if isinstance(t, str) and t in screen_rank:
            r["Screen_Rank"] = screen_rank[t]
    results = results_rows(scored)
    corr = {}
    if o.corrections:
        corr, cwhy = load_corrections(o.corrections)
        if cwhy:
            sys.stderr.write("osa_services sip: corrections not used: " + cwhy + "\n")
        else:
            res.corrections = o.corrections
    srcs, _ = read_json(o.inputs + "/bar_sources.json")
    if not isinstance(srcs, dict):
        srcs = {}
    S = dtm.DTSettings(inp.settings)
    ts = TechSettings.from_json(inp.settings)
    c = dtm.Clock.from_ns(now_ns)
    br = BarsReader(bars, srcs, S.text("bars_source", "auto"), S.text("intraday_period", "5d"),
                    S.text("intraday_interval", "5m"), tin, p, jstr(inp.settings, "history", "1y"))
    if o.pool_requests is not None:
        del o.pool_requests[:]
        dtm.build(results, S, ts, c, corr, _Asked(o.pool_requests))
        res.phase = dtm.session_phase_of(c)
        return res
    L = dtm.build(results, S, ts, c, corr, br)
    res.phase = L.phase
    res.session_day = ymd_iso(L.session_day)
    res.day_picks = len(L.keep)
    res.session_picks = len(L.session_order)
    if o.work:
        dl, sl = [], []
        for i in L.keep:
            r = dict(L.day.rows[i])
            strip_private(r)
            dl.append(_work_dump(r) + "\n")
        for i in L.session_order:
            r = dict(L.session.rows[i])
            strip_private(r)
            sl.append(_work_dump(r) + "\n")
        meta = {"session_day": ymd_iso(L.session_day), "label": L.label, "phase": L.phase,
                "has_session": L.has_session, "day_picks": len(L.keep), "session_picks": len(L.session_order),
                "pool": len(L.day.rows), "premium_regime": L.premium_regime}
        if (not write_file(o.work + "/daytrade.jsonl", "".join(dl)) or
                not write_file(o.work + "/session.jsonl", "".join(sl)) or
                not write_file(o.work + "/lists.json", _work_dump(meta, 1) + "\n")):
            res.rc, res.error = 1, "cannot write " + o.work
            return res
    if o.charts:
        _draw_charts(o, L, c, inp.stamp, res)
    data, rep = o.data_root, "screeners/sip/reports/"
    keep = [dict(L.day.rows[i]) for i in L.keep]
    sess = [dict(L.session.rows[i]) for i in L.session_order]
    adt = ast = None
    if o.archive and not o.legacy_columns:
        adt = dt_frame(keep, True)
        round4(adt)
        if L.has_session:
            ast = dt_frame(sess, True)
            round4(ast)
    if not o.legacy_columns:
        for r in keep + sess:
            if isinstance(r.get("Exit_Rules"), list):
                r["Exit_Rules"] = list(r["Exit_Rules"])
            single_entry(r)
    ok = True
    dt = dt_frame(keep, o.legacy_columns)
    round4(dt)
    st = None
    if L.has_session:
        st = dt_frame(sess, o.legacy_columns)
        round4(st)
    if o.legacy_columns:
        adt, ast = dt, st
    ok = _put_public(res, data, rep + "sip_daytrade_top10.csv", dt) and ok
    if L.has_session:
        ok = _put_public(res, data, rep + "sip_daytrade_top10_" + L.phase + ".csv", st) and ok
    udt, _ = read_json(o.inputs + "/universe_dtypes.json")
    gdt, _ = read_json(o.inputs + "/gainers_dtypes.json")
    udt = udt if udt is not None else {}
    gdt = gdt if gdt is not None else {}
    use_gainers = not inp.gainers.empty() or L.phase == "post"
    mv = movers_table(inp.gainers if use_gainers else inp.universe, gdt if use_gainers else udt,
                      int(S.num("movers_top", 25)), S.num("movers_min_change", 0.02))
    if mv.rows:
        ok = _put_public(res, data, rep + "sip_movers_" + L.phase + ".csv", mv) and ok
    cand = candidates_table(scored, results)
    ok = _put_public(res, data, rep + "sip_candidates.csv", cand) and ok
    if o.archive:
        arc = rep + "archive/"
        ok = _put(res, data, arc + "sip_daytrade_top10_" + inp.stamp + ".csv", to_csv(adt)) and ok
        if L.has_session:
            ok = _put(res, data, arc + "sip_daytrade_top10_" + L.phase + "_" + inp.stamp + ".csv", to_csv(ast)) and ok
        ok = _put(res, data, arc + "sip_candidates_" + inp.stamp + ".csv", to_csv(cand)) and ok
        if not inp.universe.empty():
            ok = _put(res, data, arc + "sip_universe_" + inp.stamp + ".csv", to_csv(screen_table(inp.universe, udt))) and ok
    if S.num("short_top", 0) > 0:
        try:
            sr = shorts.build(results, S, c, L.phase)
            res.short_picks = len(sr)
            if not shorts.write(data, sr, L.phase, inp.stamp, o.archive):
                sys.stderr.write("osa_services sip: short list: a write failed\n")
            else:
                res.shorts_written = True
                res.files.append(rep + "sip_daytrade_short_top10.csv")
                res.files.append(rep + "sip_daytrade_short_top10_" + L.phase + ".csv")
        except (ValueError, TypeError, KeyError, OSError) as e:
            sys.stderr.write("osa_services sip: short list failed: %s\n" % e)
    if not ok:
        res.rc, res.error = 1, "cannot write " + data
        return res
    # the site pages and the watch list (pages.py): after the CSV files, from the same rows
    if o.pages:
        pg = pages.RunPages()
        pg.stamp = inp.stamp
        gen = inp.now[:19]
        pg.generated = gen[:10] + " " + gen[11:] if len(gen) > 10 else gen
        pg.epoch = int(math.floor(now_ns / 1e9))
        pg.phase = L.phase
        pg.has_session = L.has_session
        pg.keep = keep
        pg.sess = sess
        pg.results = results
        mvh = movers_table(inp.gainers if use_gainers else inp.universe, gdt if use_gainers else udt,
                           int(S.num("movers_top", 25)), S.num("movers_min_change", 0.02), False)
        pg.movers = table_rows(mvh)
        pg.movers_ah_volume = any(col.name == "AH_Volume" for col in mvh.cols)
        pg.session_day = L.session_day
        pg.label = L.label
        pg.note = pages.report_note(inp.universe.size(), inp.universe.cell(0, "Source") if not inp.universe.empty()
                                    else "", len(results))
        pg.regime = (inp.meta["market_regime"] if "market_regime" in inp.meta else
                     inp.settings["market_regime"] if "market_regime" in inp.settings else None)
        pg.legacy = o.legacy_columns
        pg.archive = o.archive
        pg.keep_runs = int(S.num("keep_runs", 10))
        if not pages.write_run_pages(data, pg, res.files):
            res.rc, res.error = 1, "cannot write the site pages under " + data
            return res
    if o.archive:
        prune_runs(data + "/" + rep + "archive", int(S.num("keep_runs", 10)))
    if not _put(res, data, "all_stocks/osa_sip_last_update.txt", "%d\n" % wall):
        res.rc, res.error = 1, "cannot write the update stamp"
    return res
