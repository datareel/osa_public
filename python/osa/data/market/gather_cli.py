# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_services sip gather: the SIP run inputs (gather.py) into the output root's driver folder; --run: the plan.

  osa_services sip gather --recorded DIR --now UTC_SECONDS [--run [--charts]] [--no-pool] [--core NAME] [--settings FILE]
                       [--out DIR]

The public twin has no live fetcher: the screens and the bars come from saved answers (--recorded DIR, a folder with
index.tsv) and --live is refused. Settings: --settings, else $OSA_PUBLIC_DATA/etc/sip_gather.json, else the
repository's etc/sip_gather.json. --charts (with --run): the run's charts as SVG (etc/charts.json). Reads: the output root, then $OSA_PUBLIC_OSA_DATA (read only); the news store
of $OSA_PUBLIC_DATA. Writes only below the output root (never into the input root)."""
import copy
import json
import os
import sys

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data import provider_chain as pc

from . import gather as G
from . import screens as scr
from . import sources
from .fetch import RecordedFetcher, SourceTally, YahooGate, fetch_bars, live_allowed
from .yahoo import parse_screen

USAGE = ("usage: osa_services sip gather --recorded DIR --now UTC_SECONDS [--run [--charts]] [--no-pool] [--core NAME]\n"
         "                            [--settings FILE] [--out DIR]   (no live fetcher in the public twin)\n")
AFTER_HOURS_COLUMNS = "1,2,3,4,5,6,61,63,64,65,66,67,71,72,141"


def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


def _main_core(c):
    return c in ("", "main", "public")


def _dump1(v):
    """the engine's dump(1) of an ordered record (keys in insertion order)"""
    return json.dumps(v, indent=1, ensure_ascii=False)


def _dump(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def main(argv, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    opt = {}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--live", "--run", "--charts", "--no-pool"):
            opt[a] = "1"
        elif a.startswith("--") and i + 1 < len(argv):
            opt[a] = argv[i + 1]
            i += 1
        else:
            err.write(USAGE)
            return 64
        i += 1
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("osa_services sip gather: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    repo = _repo()
    jobs = os.path.join(prod_root, "etc/jobs.json")
    if not os.path.exists(jobs):
        jobs = os.path.join(repo, "etc/jobs.json")
    core = opt.get("--core", "")
    out_root = opt.get("--out") or read_output_root(prod_root).root
    osa = os.environ.get("OSA_PUBLIC_OSA_DATA", "")
    if osa and not output_allowed(prod_root, out_root, osa):
        err.write("osa_services sip gather: refused: " + out_root + " is the input root (the twin writes only its own root)\n")
        return 2
    data = out_root + ("" if _main_core(core) else "/cores/" + core)
    if "--recorded" not in opt:
        ok, why = live_allowed(prod_root, jobs, "sip_gather", "--live" in opt)
        err.write("sip gather is disabled: " + (why if not ok else "the public twin has no live fetcher") + "\n")
        return 2
    if "--charts" in opt and "--run" not in opt:
        err.write("osa_services sip gather: --charts needs --run (the charts are the run's)\n")
        return 64
    if "--now" not in opt:
        err.write("osa_services sip gather: a replay needs --now UTC_SECONDS (the twin reads no clock for a replay)\n")
        return 64
    now = int(opt["--now"])

    sfile = opt.get("--settings") or os.path.join(prod_root, "etc/sip_gather.json")
    if "--settings" not in opt and not os.path.exists(sfile):
        sfile = os.path.join(repo, "etc/sip_gather.json")
    st = G._read_json(sfile)
    if not isinstance(st, dict):
        err.write("osa_services sip gather: cannot read the settings " + sfile + "\n")
        return 2
    st.pop("_comment", None)
    roots = G.Roots(out_root, osa, prod_root)
    for n in ("etf_effective", "premium_effective"):
        st[n] = G.effective_record(roots.first("var/osa_sip_run_cpp/" + n + ".json"), now)

    recorded = RecordedFetcher()
    ok, why = recorded.load(opt["--recorded"])
    if not ok:
        err.write("--recorded needs a DIR with index.tsv: " + why + "\n")
        return 64
    f = YahooGate(recorded)
    pcfg, perrs = pc.load_providers_file(pc.providers_path(prod_root, repo))
    if pcfg is None:
        err.write("etc/providers.json refused\n")
        return 2

    def chain_of(kind, service):
        c = copy.copy(pcfg.services[kind])
        c.service = service
        return c
    clock = G.run_clock(now)
    d = data + "/var/osa_sip_run_cpp/driver/" + clock.stamp
    S = scr.Settings(st)

    # 1. the screens: the screener chain (the paid table export first, the free day_gainers screen the backup)
    scan = None
    p = out_root + "/var/osa_sip/scan/alpaca_scan.json"
    if os.path.exists(p):
        text = json_io.read_text(p)
        if text is not None:
            try:
                scan = json.loads(text)
            except ValueError:
                scan = None
    table_dir = roots.first("var/stock_market_data")
    etally = G.ExportTally()

    def ex(table, _exchange, filters, sort):
        # (the engine's live exporter also retries a non-429 failure, finviz_retries / finviz_retry_wait; a replay,
        # as here, never retries)
        r = sources.export_request(sources.view_code(table), filters,
                                   AFTER_HOURS_COLUMNS if table == "afterhours" else "", sort)
        resp = f.get(r)
        if getattr(resp, "rate_limited", False):   # the rate limiter held it back or gave up after its own retries
            etally.rate_limited += 1
            etally.last_limited = resp.error
            return None, resp.error
        if resp.status == 429:
            return None, "HTTP 429"
        if resp.status != 200:
            return None, ("HTTP %d" % resp.status) if resp.status else (resp.error or "no answer")
        return scr.raw_from_text(resp.body)
    got = {"sc": None, "partial": ""}

    def attempt(prov):
        if prov.name == "finviz_elite":
            s = G.compose_screens(S, clock.phase, ex, None, table_dir, out_root, now, scan)
            usable = G.screens_usable(s)
            if got["sc"] is None or usable:
                got["sc"] = s
            # the reference rule: a failed table is logged and the run goes on; a partial answer is the answer (not
            # a fallback, no chain rest). Every asked export failing, or an empty universe, is the failure.
            if usable and s.failed > 0:
                got["partial"] = G.exports_error(s, etally)
            return pc.Attempt(True, "") if usable else pc.Attempt(
                False, G.exports_error(s, etally) + ("; an empty universe" if not s.universe.rows else ""))
        if prov.name == "yfinance_screens":
            resp = f.get(sources.yahoo_screen_request("day_gainers", int(S.num("yahoo_count", 100))))
            if resp.status != 200:   # the real error (the Yahoo gate's no crumb / request cap), not "HTTP 0"
                e = ("HTTP %d" % resp.status) if resp.status else (resp.error or "no answer")
                if resp.status and resp.error:
                    e += " (" + resp.error[:160] + ")"
                return pc.Attempt(False, e)
            good, quotes, why = parse_screen(resp.body)
            if not good:
                return pc.Attempt(False, why)
            got["sc"] = G.compose_screens(S, clock.phase, None, quotes, table_dir, out_root, now, scan)
            return pc.Attempt(True, "")
        # A440 (H13): the paid screens do not answer: the gainers of the Alpaca scan (its own job, at most 10 minutes
        # old) and the universe of the saved tables or of the screener chain's file
        if prov.name in ("alpaca_sip", "alpaca_iex") and isinstance(scan, dict) and scan.get("source") == prov.name:
            s = G.compose_screens(S, clock.phase, None, None, table_dir, out_root, now, scan)
            if not s.universe.rows:
                return pc.Attempt(False, "an empty universe")
            got["sc"] = s
            return pc.Attempt(True, "")
        return pc.Attempt(False, "no gainers screen")
    scyc = pc.ProviderChain(chain_of("screener", "sip_screens"), prod_root).run(now, attempt)
    if scyc.held:
        err.write("sip gather: held (osa_prod does not own the feeds)\n")
        return 2
    sc = got["sc"] or G.compose_screens(S, clock.phase, None, None, table_dir, out_root, now, scan)
    ucsv, udt = scr.frame_csv(sc.universe)
    gcsv, gdt = scr.frame_csv(sc.gainers)
    sdir = d + "/screens/out"
    slog = {"universe": len(sc.universe.rows), "gainers": len(sc.gainers.rows), "source": S.text("source", "auto"),
            "log": sc.log}
    files = [("universe.csv", ucsv), ("universe_dtypes.json", udt), ("gainers.csv", gcsv),
             ("gainers_dtypes.json", gdt), ("screens.json", _dump1(slog) + "\n")]
    if isinstance(scan, dict):
        files.append(("alpaca_scan.json", _dump(scan) + "\n"))
    for name, text in files:
        if not json_io.atomic_write(sdir + "/" + name, text)[0]:
            err.write("sip gather: cannot write the screens to " + sdir + "\n")
            return 1

    # 2. the inputs: the daily bars and the intraday pool through the quotes chain (paid bars, the free backup)
    qchain = pc.ProviderChain(chain_of("quotes", "quotes_sip_gather"), prod_root)
    tally = SourceTally()

    def bars(q):
        names = [p.name for p in qchain.usable(now) if p.name in sources.bar_source_names()]
        r = fetch_bars(f, names, q)
        tally.add(r)
        return r
    o = G.Options()
    o.roots, o.clock, o.settings = roots, clock, st
    o.tickers = G.run_tickers(st)
    o.dir = d
    o.universe_csv, o.universe_dtypes, o.gainers_csv, o.gainers_dtypes = ucsv, udt, gcsv, gdt
    o.table_dir = table_dir
    o.regime_file = prod_root + "/regime/" + cal.iso(cal.to_et(now).date) + ".json"   # A445
    # the hourly volume picks (job market_hv_picks) are read only by a live run: a replay uses none
    g = G.gather(o, bars)
    if g.ok and "--no-pool" not in opt:
        G.pool(o, bars, g)
    qcyc = qchain.record(now, tally.attempts()) if tally.any() else pc.CycleReport()
    g.summary["screens"] = {"level": pc.level_name(scyc.level), "provider": scyc.provider, "event": scyc.event,
                            "log": sc.log}
    if got["partial"] and scyc.provider == "finviz_elite":
        g.summary["screens"]["partial"] = got["partial"]   # WARN: the run goes on with the exports that answered
        err.write("sip gather: WARN screens partial: " + got["partial"] + " (the run goes on; old_osa's rule)\n")
    g.summary["bars_chain"] = {"level": pc.level_name(qcyc.level), "provider": qcyc.provider, "event": qcyc.event}
    if g.error:
        g.summary["error"] = g.error
    json_io.atomic_write(d + "/gather.json", _dump1(g.summary) + "\n")
    ps = g.summary.get("profile_status", "ok")
    if ps != "ok":   # A259 (H9): a stale or missing profile table is said, not silent
        text = "sip gather: WARN the Finviz profile table is " + ps
        if "profile_age_min" in g.summary:
            text += " (%d minutes old)" % g.summary["profile_age_min"]
        if "profile_why" in g.summary:
            text += ": " + g.summary["profile_why"]
        text += "; check the market_fundamentals job"
        err.write(text + "\n")
        from osa.manager.alerts import AlertLog
        alog = AlertLog(out_root + "/var/alerts.jsonl")
        alog.set_source("osa_data_sip_gather")
        alog.raise_("sip_gather_profile_" + ps, "error" if ps == "missing" else "warn", text, now)
    rep = {"inputs": g.inputs, "ok": g.ok, "symbols": g.summary.get("symbols", 0),
           "entries": g.summary.get("entries", 0), "pool": len(g.pool), "screens": pc.level_name(scyc.level),
           "bars": pc.level_name(qcyc.level)}
    if "partial" in g.summary["screens"]:
        rep["screens_partial"] = g.summary["screens"]["partial"]
    if not g.ok:
        err.write("sip gather: " + g.error + "\n")
        out.write(_dump1(rep) + "\n")
        return 1
    rc = 0 if scyc.ok and (qcyc.ok or not tally.any()) else 1
    # the driver folder keeps the newest 20 runs
    G.prune_driver_runs(data + "/var/osa_sip_run_cpp/driver", 20, G.replay_archive_root())
    if "--run" in opt:
        from osa.data.sip.run import RunOptions, apply_plan_settings, run_plan
        ro = RunOptions(inputs=g.inputs, data_root=data, now_utc=now)
        why = apply_plan_settings(ro, prod_root, repo)
        if why:
            err.write("osa_services sip gather: " + why + "\n")
            return 1
        if "--charts" in opt:                   # etc/charts.json: dpi, the dated copies, the plan charts
            from osa.charts import retention
            cfg, cwhy = retention.load_charts_config(prod_root)
            if cfg is None:
                err.write("osa_services sip gather: " + cwhy + "\n")
                return 2
            ro.charts, ro.chart_dpi, ro.plan_charts = True, cfg.dpi, cfg.plan_charts
            ro.chart_archive = cfg.archive_copies and ro.archive
        pr = run_plan(ro)
        rep["run"] = {"rc": pr.rc, "stamp": pr.stamp, "scored": pr.scored, "legacy_columns": ro.legacy_columns,
                      "files": pr.files}
        if "--charts" in opt:
            rep["run"]["charts"] = {"intraday": pr.charts_intraday, "plan": pr.charts_plan,
                                    "summary": pr.charts_summary, "failed": pr.charts_failed}
        if pr.rc != 0:
            rep["run"]["error"] = pr.error
            rc = pr.rc
    out.write(_dump1(rep) + "\n")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
