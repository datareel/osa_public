# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""cli: python3 -m osa.data.sip.cli COMMAND [options]

  run (--inputs DIR | --latest) [--core NAME] [--data DIR] [--work DIR] [--corrections FILE] [--no-archive]
      [--charts]
      one SIP plan run from a recorded run inputs folder (read only) to the list CSVs under the output root;
      --charts: the per-ticker charts and the summary timelines as SVG (etc/charts.json)
  charts prune [--core NAME] [--data DIR] [--days N] [--dry-run] [--now UTC_SECONDS]
      the chart retention rule (python/osa/charts/retention.py)
  cores (--inputs DIR | --latest) [--data DIR] [--force] [--dry-run] [--now UTC_SECONDS]
      each core's own SIP lists (cores/<osa_core>/screeners/sip/reports) from one production run, no fetch
      (osa/data/sip/core_lists.py)
  compare --expected FILE --got FILE      two plan CSVs: "same" or the first difference
  one-entry --in FILE --out FILE          a published list in the one-entry form
  pages --from DIR --out DIR [--one-entry] [--regime FILE] [--no-charts]
      the site pages from lists already published under DIR (a preview; never under the stock project's data), with
      the summary timelines as SVG unless --no-charts
  fast-gainers [--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F] [--now UTC_SECONDS]
  outcomes [--day D] [--now UTC] [--data DIR] [--bars DIR] [--outcomes DIR]
  seed-outcomes [--osa-data DIR] [--out DIR]
  confidence [--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now UTC]
  validate [--close] [--day D] [...]       the day's outcomes, then the confidence files
  session_scores [--day D] [...]           the outcomes of today (and the 3 trading days before), then the scores

Data: $OSA_PUBLIC_DATA (required where a command writes under it); the output root is
$OSA_PUBLIC_DATA/staging/osa_data unless etc/output_root.json hands one over. The stock project's data
($OSA_PUBLIC_OSA_DATA, or osa_data in the home folder) is read only: refused as a target. Files only: no command
fetches market data (the bars come from --bars or the stock project's bar cache)."""
import os
import sys
import time

from osa.calendar import market as cal
from osa.charts import retention
from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data.sip import confidence as conf
from osa.data.sip import outcomes as oc
from osa.data.sip import pages
from osa.data.sip import validation as val
from osa.core.sip_plan_settings import load_sip_plan_settings
from osa.data.sip.gainers import DisabledScan, FastGainersPass, RecordedScan, fast_gainers_pass, osa_owns_feeds
from osa.data.sip.outputs import one_entry_list_csv
from osa.data.sip.run import RunOptions, apply_plan_settings, compare_plan_csv, run_plan
from osa.store.market_source import FixtureSource, OsaFileSource

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
FLAGS = ("--latest", "--no-archive", "--close", "--charts", "--dry-run", "--one-entry", "--no-charts")
CONF_COMMANDS = ("outcomes", "seed-outcomes", "confidence", "validate", "session_scores")


def _env(k):
    return os.environ.get(k, "")


def _err(text):
    sys.stderr.write("osa.data.sip: " + text + "\n")


def _usage():
    head = __doc__.split("\n\n")
    sys.stderr.write("usage: " + head[0][len("cli: "):] + "\n" + head[1] + "\n")
    return 64


def _under(a, b):
    return bool(a) and bool(b) and json_io.inside(a, b)


def _is_old_osa(p):
    return _under(p, _env("OSA_PUBLIC_OSA_DATA")) or _under(p, _env("HOME") + "/osa_data")


def _is_main_core(c):
    return c in ("", "main", "public")


def _atoi(s):
    """C atoi: the leading digits (0 when none)"""
    s = s.strip()
    i = 1 if s[:1] in "+-" else 0
    while i < len(s) and s[i].isdigit():
        i += 1
    try:
        return int(s[:i])
    except ValueError:
        return 0


def _atof(s):
    try:
        return float(s)
    except ValueError:
        return 0.0


def _print(obj):
    sys.stdout.write(json_io.dump1(obj) + "\n")


def latest_inputs(osa_data, core):
    """the newest recorded run inputs folder of a core (read only); "" when none"""
    d = osa_data
    if not _is_main_core(core):
        d += "/cores/" + core
    d += "/var/osa_sip_run_cpp/driver"
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    stamps = sorted(n for n in names if os.path.isdir(d + "/" + n) and os.path.exists(d + "/" + n + "/inputs/meta.json"))
    return d + "/" + stamps[-1] + "/inputs" if stamps else ""


# ---------------- the confidence commands ----------------

def _stamp_text(now):
    e = cal.to_et(now)
    return "%s %02d:%02d:%02d" % (cal.iso(e.date), e.minute // 60, e.minute % 60, e.second)


def _prev_trading_day(d):
    z = cal.days_from_civil(d) - 1
    while not cal.is_trading_day(cal.civil_from_days(z)):
        z -= 1
    return cal.civil_from_days(z)


class _Ctx:
    def __init__(self):
        self.prod_root = self.data = self.outcomes = self.bars_dir = self.osa = ""
        self.now = 0
        self.lookback, self.min_samples, self.own_min = 0, conf.MIN_SAMPLE, conf.OWN_MIN


def _one_entry_plans(c):
    """A437: with the one-entry plans (etc/sip_plan.json legacy_columns false) a pick is scored as the cores trade it"""
    s, why = load_sip_plan_settings(c.prod_root, REPO)
    if s is not None:
        return not s.legacy_columns
    _err(why + ": scored with old_osa's two entries")
    return False


def _bar_source(c):
    if c.bars_dir:
        return FixtureSource(c.bars_dir)
    if c.osa:
        return OsaFileSource(c.osa, "")
    _err("no bars: set $OSA_PUBLIC_OSA_DATA (the stock project's bar cache, read only) or --bars DIR")
    return None


def _validation_pages(c, day, report):
    """the day validation pages (validation.py), once the day's regular session is final"""
    if oc.session_state(day, "regular", c.now) != "ended":
        report["validation"] = {"day": cal.iso(day), "status": "the regular session is not over", "files": []}
        return 0
    src = _bar_source(c)
    if src is None:
        return 2
    v = val.validation_day(c.data, src, day, 1000, _one_entry_plans(c))
    pub = val.public_fragments_on()
    files = val.write_validation_files(c.data, v, _stamp_text(c.now), pub)
    report["validation"] = {"day": v.day, "list": v.have_list, "rows": len(v.rows), "missing": v.missing,
                            "files": files}
    none = not v.rows and not v.missing   # no list or no picks: nothing to write
    return 0 if none or len(files) == (7 if pub else 5) else 1


def _replay(c, day, report):
    src = _bar_source(c)
    if src is None:
        return 2
    dirname = c.outcomes + "/days"
    have = oc.read_day(dirname, cal.iso(day))
    d = oc.replay_day(c.data, src, day, c.now, have, 1000, 60, _one_entry_plans(c))
    ok, why = oc.write_day(dirname, d)
    if not ok:
        _err(why)
        return 1
    report[d.day] = {k: {"status": s.status, "picks": s.picks, "records": len(s.records)}
                     for k, s in sorted(d.sessions.items())}
    return 0


def _confidence(c, report):
    own, seed = oc.read_days(c.outcomes + "/days"), oc.read_days(c.outcomes + "/seed")
    pool = conf.build_pool(own, seed, c.own_min)
    picks = conf.picks_from_csv(oc.read_csv_file(c.data + "/screeners/sip/reports/sip_daytrade_top10.csv"))
    trader = []
    if c.prod_root:
        from osa.cores.trade_memory import open_trade_memory
        mem = open_trade_memory(c.prod_root, False, [])
        for t in mem.records():
            if t.model == "sip_rules":
                trader.append(conf.TraderTrade(t.setup, t.r_mult, t.pnl))
    o = conf.ConfOptions(c.lookback, c.min_samples, _stamp_text(c.now))
    model = conf.build_confidence(pool, picks, trader, o)
    files = conf.write_confidence_files(c.data, model, o.generated)
    if len(files) == 3 and json_io.atomic_write(c.data + "/all_stocks/osa_sip_validate_last_update.txt",
                                                "%d\n" % c.now)[0]:
        files.append("all_stocks/osa_sip_validate_last_update.txt")
    report["confidence"] = model["confidence"]
    report["source"] = model["source"]
    report["own_taken"] = model["own_taken"]
    report["picks"] = len(model["picks"])
    report["files"] = files
    return 0 if len(files) == 4 else 1


def _session_scores(c, report):
    own, seed = oc.read_days(c.outcomes + "/days"), oc.read_days(c.outcomes + "/seed")
    gen = _stamp_text(c.now)
    store = conf.build_session_scores(own, seed, gen[:16])
    files = conf.write_session_score_files(c.data, store, gen)
    if len(files) == 4 and json_io.atomic_write(c.data + "/all_stocks/osa_sip_session_scores_last_update.txt",
                                                "%d\n" % c.now)[0]:
        files.append("all_stocks/osa_sip_session_scores_last_update.txt")
    report["days"] = len(store["days"])
    report["files"] = files
    return 0 if len(files) == 5 else 1


def conf_main(cmd, opt):
    c = _Ctx()
    c.prod_root = json_io.data_root()
    c.osa = opt["--osa-data"] if "--osa-data" in opt else _env("OSA_PUBLIC_OSA_DATA")
    c.now = _atoi(opt["--now"]) if "--now" in opt else int(time.time())
    if "--lookback" in opt:
        c.lookback = _atoi(opt["--lookback"])
    if "--min-samples" in opt:
        c.min_samples = max(1, _atoi(opt["--min-samples"]))
    if "--own-min" in opt:
        c.own_min = max(0, _atoi(opt["--own-min"]))
    c.bars_dir = opt.get("--bars", "")
    if "--outcomes" in opt:
        c.outcomes = opt["--outcomes"]
    elif c.prod_root:
        c.outcomes = oc.outcomes_root(c.prod_root)
    if "--data" in opt:
        c.data = opt["--data"]
    elif c.prod_root:
        c.data = read_output_root(c.prod_root).root
    if not c.outcomes or (not c.data and cmd != "seed-outcomes"):
        _err("$OSA_PUBLIC_DATA is not set (the twin never guesses its data root)")
        return 2
    data_ok = (output_allowed(c.prod_root, c.data, _env("OSA_PUBLIC_OSA_DATA")) and
               output_allowed(c.prod_root, c.data, _env("HOME") + "/osa_data"))
    if _is_old_osa(c.outcomes) or (cmd not in ("seed-outcomes", "outcomes") and not data_ok):
        _err("refused: a target is the stock project's data (the twin writes its own root only)")
        return 2
    report = {}
    rc = 0
    today = cal.to_et(c.now).date
    day = today
    if "--day" in opt:
        day = cal.parse_date(opt["--day"])
        if day is None:
            return _usage()
    if cmd == "seed-outcomes":
        if not c.osa:
            _err("seed-outcomes needs $OSA_PUBLIC_OSA_DATA or --osa-data (the stock project's data, read only)")
            return 2
        out = opt.get("--out", c.outcomes + "/seed")
        if _is_old_osa(out):
            return 2
        report = oc.seed_from_old_osa(c.osa, out).to_json()
    elif cmd == "outcomes":
        days = {}
        rc = _replay(c, day, days)
        report["days"] = days
    elif cmd == "confidence":
        rc = _confidence(c, report)
    elif cmd == "validate":
        if "--day" not in opt:
            day = today if "--close" in opt else _prev_trading_day(today)
        days = {}
        rc = _replay(c, day, days)
        report["days"] = days
        if rc == 0:
            rc = _validation_pages(c, day, report)
        if rc == 0:
            rc = _confidence(c, report)
    elif cmd == "session_scores":
        days = {}
        if "--day" in opt:
            lst = [day]
        else:
            lst = []
            z = cal.days_from_civil(today)
            while len(lst) < 4:
                d = cal.civil_from_days(z)
                if cal.is_trading_day(d):
                    lst.insert(0, d)
                z -= 1
        for d in lst:
            rc = _replay(c, d, days)
            if rc != 0:
                break
        report["days"] = days
        if rc == 0:
            rc = _session_scores(c, report)
    else:
        return _usage()
    _print(report)
    return rc


# ---------------- the plan commands ----------------

def _run(opt):
    core = opt.get("--core", "")
    o = RunOptions()
    prod_root = json_io.data_root()
    if "--inputs" in opt:
        o.inputs = opt["--inputs"]
    elif "--latest" in opt:
        osa = _env("OSA_PUBLIC_OSA_DATA")
        if not osa:
            _err("--latest needs $OSA_PUBLIC_OSA_DATA (the stock project's data, read only)")
            return 2
        o.inputs = latest_inputs(osa, core)
        if not o.inputs:
            _err("no recorded run inputs for core '" + core + "'")
            return 1
    else:
        return _usage()
    if "--data" in opt:
        o.data_root = opt["--data"]
    else:
        if not prod_root:
            _err("$OSA_PUBLIC_DATA is not set (the twin never guesses its data root)")
            return 2
        o.data_root = read_output_root(prod_root).root + ("" if _is_main_core(core) else "/cores/" + core)
    if (not output_allowed(prod_root, o.data_root, _env("OSA_PUBLIC_OSA_DATA")) or
            not output_allowed(prod_root, o.data_root, _env("HOME") + "/osa_data")):
        _err("refused: " + o.data_root + " is the stock project's data root (the twin writes staging until a root "
             "is handed over)")
        return 2
    o.work = opt.get("--work", "")
    o.corrections = opt.get("--corrections", "")
    o.archive = "--no-archive" not in opt
    why = apply_plan_settings(o, prod_root, REPO)
    if why:
        _err(why)
        return 1
    if "--charts" in opt:                       # etc/charts.json: dpi, the dated copies, the plan charts
        cfg, cwhy = retention.load_charts_config(prod_root)
        if cfg is None:
            _err(cwhy)
            return 2
        o.charts, o.chart_dpi, o.plan_charts = True, cfg.dpi, cfg.plan_charts
        o.chart_archive = cfg.archive_copies and o.archive
    r = run_plan(o)
    if r.rc not in (0, 4):
        _err(r.error)
        return r.rc
    out = {"rc": r.rc, "stamp": r.stamp, "phase": r.phase, "session_day": r.session_day, "scored": r.scored,
           "failed": r.failed, "day_picks": r.day_picks, "session_picks": r.session_picks,
           "short_picks": r.short_picks, "charts": {"intraday": r.charts_intraday, "plan": r.charts_plan,
                                                   "summary": r.charts_summary, "failed": r.charts_failed},
           "data": o.data_root, "inputs": o.inputs, "corrections": r.corrections or "none",
           "legacy_columns": o.legacy_columns, "files": r.files}
    if r.rc == 4:
        out["error"] = r.error
    _print(out)
    return r.rc


def _charts_prune(opt):
    core = opt.get("--core", "")
    prod_root = json_io.data_root()
    if "--data" in opt:
        root = opt["--data"]
    elif not prod_root:
        _err("$OSA_PUBLIC_DATA is not set (the twin never guesses its data root)")
        return 2
    else:
        root = read_output_root(prod_root).root + ("" if _is_main_core(core) else "/cores/" + core)
    if not output_allowed(prod_root, root, _env("OSA_PUBLIC_OSA_DATA")) or not output_allowed(prod_root, root, _env("HOME") + "/osa_data"):
        _err("refused: " + root + " is the stock project's data root (the twin prunes its own charts only)")
        return 2
    cfg, why = retention.load_charts_config(prod_root)
    if cfg is None:
        _err(why + " (nothing removed)")
        return 2
    days = cfg.retention_days
    if "--days" in opt:
        s = opt["--days"]
        if not s or not (s.isdigit() or (s[0] in "+-" and s[1:].isdigit())):
            _err("--days must be 1..90")
            return 64
        days = int(s)
        if days < 1 or days > 90:
            _err("--days must be 1..90")
            return 64
    now = _atoi(opt["--now"]) if "--now" in opt else int(time.time())
    dry = "--dry-run" in opt
    r = retention.prune_charts(root, days, now, dry)
    if not r.ok:
        _err("charts prune: " + r.error)
        return 1
    out = {"data": root, "days": days, "dry_run": dry, "removed": len(r.removed), "bytes": r.bytes, "kept": r.kept}
    if dry:
        out["would_remove"] = r.removed
    _print(out)
    return 0


def _fast_gainers(opt):
    prod_root, osa = json_io.data_root(), _env("OSA_PUBLIC_OSA_DATA")
    p = FastGainersPass()
    p.driver_dir = opt["--driver"] if "--driver" in opt else ("" if not osa else osa + "/var/osa_sip_run_cpp/driver")
    if "--out" in opt:
        p.out = opt["--out"]
    elif prod_root:
        p.out = prod_root + "/var/sip/fast_gainers"
    else:
        _err("$OSA_PUBLIC_DATA is not set (the twin never guesses its data root)")
        return 2
    if _under(p.out, osa) or _under(p.out, _env("HOME") + "/osa_data"):
        _err("refused: --out is the stock project's data")
        return 2
    if "--top" in opt:
        p.top = _atoi(opt["--top"])
    if "--min-move" in opt:
        p.min_move = _atof(opt["--min-move"])
    p.now_utc = _atoi(opt["--now"]) if "--now" in opt else int(time.time())
    p.log = lambda lv, line: sys.stdout.write(lv + " " + line + "\n")
    if "--recorded" in opt:
        scan = RecordedScan(opt["--recorded"])
    else:
        # the market data service's recorded scan, when the twin owns the feeds and the file is at most 10 minutes old
        path = read_output_root(prod_root).root + "/var/osa_sip/scan/alpaca_scan.json"
        try:
            fresh = time.time() - os.path.getmtime(path) <= 600
        except OSError:
            fresh = False
        owns, why = osa_owns_feeds(prod_root)
        if owns and fresh:
            scan = RecordedScan(path)
        else:
            scan = DisabledScan(why if fresh else why + "; no scan file under 10 minutes old at " + path)
    _, ok = fast_gainers_pass(p, scan)
    # 12/24 04:00:15: the pass ran beside the day's first gainers scan (market_gainers, same minute), on the evening's
    # file: in the first FIRST_SCAN_GRACE_MIN minutes of the pre-market that is a wait (the next pass at 04:05 has it),
    # not a failure; a stale scan after them fails as before
    if not ok and "--recorded" not in opt:
        from osa.calendar.market import before_first_input
        from osa.data.sip.gainers import FIRST_SCAN_GRACE_MIN
        try:
            scan_t = int(os.path.getmtime(read_output_root(prod_root).root + "/var/osa_sip/scan/alpaca_scan.json"))
        except OSError:
            scan_t = 0
        if before_first_input(p.now_utc, scan_t, FIRST_SCAN_GRACE_MIN):
            sys.stdout.write("INFO fast gainers: waiting for the day's first gainers scan (not a failure before %02d:%02d)\n"
                             % divmod(240 + FIRST_SCAN_GRACE_MIN, 60))
            return 0
    return 0 if ok else 1


def _pages(opt):
    """the site pages from lists already published (never a replay)"""
    if "--from" not in opt or "--out" not in opt:
        return _usage()
    out = opt["--out"]
    if _is_old_osa(out) or _under(out, opt["--from"]):
        _err("refused: " + out + " is under the stock project's data or under --from (read only)")
        return 2
    po = pages.PublishedOptions()
    po.frm = opt["--from"]
    po.out = out
    po.legacy = "--one-entry" not in opt
    po.regime = opt.get("--regime", "")
    po.charts = "--no-charts" not in opt
    if po.charts:
        cfg, cwhy = retention.load_charts_config(json_io.data_root())
        if cfg is None:
            _err(cwhy)
            return 2
        po.dpi = cfg.dpi
    pr = pages.render_published(po)
    _print({"from": po.frm, "out": po.out, "legacy_columns": po.legacy, "files": pr.files, "missing": pr.missing,
            "charts": pr.charts, "errors": pr.errors})
    return 0 if not pr.errors else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv:
        return _usage()
    cmd = argv[0]
    if cmd == "cores":   # each core's own lists (core_lists.py)
        from osa.data.sip import core_lists
        return core_lists.main(argv[1:], REPO)
    first = 1
    if cmd == "charts":
        if len(argv) < 2 or argv[1] != "prune":
            return _usage()
        first = 2
    opt = {}
    i = first
    while i < len(argv):
        a = argv[i]
        if a in FLAGS:
            opt[a] = "1"
        elif a.startswith("--") and i + 1 < len(argv):
            i += 1
            opt[a] = argv[i]
        else:
            return _usage()
        i += 1
    if cmd in CONF_COMMANDS:
        return conf_main(cmd, opt)
    if cmd == "compare":
        if "--expected" not in opt or "--got" not in opt:
            return _usage()
        try:
            with open(opt["--expected"], encoding="utf-8") as f:
                a = f.read()
            with open(opt["--got"], encoding="utf-8") as f:
                b = f.read()
        except OSError:
            _err("cannot read a file")
            return 1
        d = compare_plan_csv(a, b)
        sys.stdout.write(("same" if not d else "differ: " + d) + "\n")
        return 0 if not d else 1
    if cmd == "one-entry":
        if "--in" not in opt or "--out" not in opt:
            return _usage()
        if _under(opt["--out"], _env("HOME") + "/osa_data") or _under(opt["--out"], _env("OSA_PUBLIC_OSA_DATA")):
            _err("refused: " + opt["--out"] + " is under the stock project's data (read only)")
            return 2
        try:
            with open(opt["--in"], encoding="utf-8") as f:
                text = f.read()
        except OSError:
            _err("cannot read " + opt["--in"])
            return 1
        out, why = one_entry_list_csv(text)
        if out is None:
            _err(opt["--in"] + ": " + why)
            return 1
        ok, why = json_io.atomic_write(opt["--out"], out)
        if not ok:
            _err(why)
            return 1
        return 0
    if cmd == "pages":
        return _pages(opt)
    if cmd == "fast-gainers":
        return _fast_gainers(opt)
    if cmd == "charts":
        return _charts_prune(opt)
    if cmd == "run":
        return _run(opt)
    return _usage()


if __name__ == "__main__":
    sys.exit(main())
