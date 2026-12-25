# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa_services news ...`: the news service's commands that the twin has. They read saved files, except `poll` (and
`calendar fetch --live`): the twin's own data feed, which asks the news sources live through python/osa/data/feeds only when
every gate there is open (feeds_owner.json says osa_public, --live, the developer's own keys, every write in
$OSA_PUBLIC_DATA); a closed gate refuses the poll naming it (exit 2). `check` and `status` read and write saved
files only (no source is asked). The engine's replay and view commands are not wired here yet: their parts are
functions of this package (service, view, store).

  check [--staging DIR] [--watch FILE] [--now EPOCH]        staleness per source and overall, the watch list, the
                                                            OOA / OTT export, the macro calendar's due events and the
                                                            90-day prune (the job news_check)
  status                                                    news/status.json, the chain rows, each source's status

  poll --source NAME --live [--watch FILE] [--now EPOCH] [--once | --for SEC]
                                                            one supplement (etc/providers.json services.news); one
                                                            under a minute (halts 20 s, sec / wires 30 s) polls again
                                                            when due within one run, for 40 s (A113)
  poll --chain --live [--watch FILE] [--now EPOCH]          the news provider chain
  watch                                                     build the watch list now (watch.py, A111)
  event --text T [--symbols A,B] [--kind K] [--rating R] [--no-pick] | event list [--day D]   a bus event (A475)
  sec-tickers --live [--max-age-hours H] [--force]          the SEC's CIK -> ticker table (sec_tickers.py, A112)
  stream --live                                             the live news stream (stream.py, A484): refused here
  hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]   the news hot list (hot_list.py, A155)
The watch list: --watch, else $OSA_PUBLIC_DATA/news/watch_input.json, built from the output root's lists, ledgers
and feeds when it is missing or older than 10 minutes (watch.py). The printed report and exit codes are the engine's
(0 done, 1 nothing answered, 2 refused, 64 usage)."""
import json
import os
import sys

from osa.core.json_io import data_root

USAGE = ("usage: osa_services news feed [options] | hot minute|boats|runners --recorded DIR [--at EPOCH] [--out DIR]\n"
         "       | hot list --live | --items DIR [--facts FILE] [--bars DIR] [--at EPOCH] [--out FILE]\n"
         "       | backcheck --from T --to T --recorded DIR [--sources a,b] [--volume-vs DAY] [--json]\n"
         "                   [--request-timeout S] [--source-timeout S] [--deadline S]\n"
         "       | calendar [show|set|fetch --replay DIR|--live] ... | facts [--out DIR] ...\n"
         "       | poll --source NAME --live [--watch FILE] [--now EPOCH] [--once | --for SEC]\n"
         "       | poll --chain --live [--watch FILE] [--now EPOCH] | watch | stream --live\n"
         "       | sec-tickers --live [--max-age-hours H] [--force]\n"
         "       | event --text T [--symbols A,B] [--kind K] [--rating R] [--no-pick] | event list [--day D]\n"
         "       | check [--staging DIR] [--watch FILE] [--now EPOCH] | status\n")

_FLAGS = {"--live", "--json", "--chain", "--once", "--force"}


def _opts(argv):
    """(opt {--flag: value or ""}, positional words)."""
    opt, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            if a in _FLAGS or i + 1 >= len(argv):
                opt[a] = ""
            else:
                opt[a] = argv[i + 1]
                i += 1
        else:
            pos.append(a)
        i += 1
    return opt, pos


def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


def _dump(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def poll_main(argv, repo, out=None, err=None):
    """`news poll`: the engine's poll command, its fetch the twin's own feed (python/osa/data/feeds)"""
    from osa.core import json_io
    from osa.data import provider_chain as pc
    from osa.data.news import service as S
    from osa.data.news.sources import make_source
    from osa.data.news.store import Store
    out, err = out or sys.stdout, err or sys.stderr
    opt, pos = _opts(argv)
    chain = "--chain" in opt
    name = opt.get("--source", "")
    if pos or chain == bool(name) or any(k not in ("--live", "--chain", "--source", "--watch", "--now", "--once", "--for")
                                         for k in opt):
        err.write(USAGE)
        return 64
    if name and (name == "email" or make_source(name) is None):
        err.write("unknown source %s (the polled sources: %s)\n" % (name, ", ".join(_poll_sources())))
        return 64
    prod_root = data_root()
    if not prod_root:
        err.write("osa_services news poll: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    now = None
    if "--now" in opt:
        try:
            now = int(opt["--now"])
        except ValueError:
            err.write("--now: seconds since the epoch\n")
            return 64
    cfg, perrs = pc.load_providers_file(pc.providers_path(prod_root, repo))
    if cfg is None:
        err.write("etc/providers.json refused:\n" + "".join("  " + e + "\n" for e in perrs))
        return 2
    news = cfg.services["news"]
    if name and news.find(name):
        err.write(name + " is in the news provider chain (etc/providers.json): it is polled by `news poll --chain` only\n")
        return 2
    from osa.data.feeds import gates, transport
    lv, why = gates.open_live(prod_root, "--live" in opt, [os.path.join(prod_root, "news"), os.path.join(prod_root, "services"),
                                                    os.path.join(prod_root, "var")], log=lambda m: err.write(m + "\n"))
    if lv is None:
        err.write("news poll refused: " + why + "\n")
        return 2
    if now is None:
        now = int(lv.clock())
    # the watch list (watch.py, A111): osa_prod's own, built from the output root's lists, ledgers and feeds
    if opt.get("--watch"):
        watch_file = opt["--watch"]
    else:
        from osa.data.news.contract import staging_root
        from osa.data.news.watch import ensure_watch_input
        watch_file = ensure_watch_input(staging_root(prod_root), prod_root, now)
    f = transport.LiveFetcher(lv)
    store = Store(prod_root)
    watch = S.load_watch(watch_file)
    if chain:
        r = S.poll_chain(pc.ProviderChain(news, prod_root), f, store, prod_root, watch, now)
        polls = [{"source": p.source, "ran": p.ran, "skipped": p.skipped, "ok": p.ok, "failed": p.failed,
                  "items": p.items, "new": p.added.new_items, "error": p.error, "secs": round(p.secs * 10) / 10,
                  "cut": p.cut} for p in r.polls]
        out.write(_dump({"chain": "news", "level": pc.level_name(r.cycle.level), "provider": r.cycle.provider,
                         "event": r.cycle.event, "tried": r.cycle.tried, "polls": polls}) + "\n")
        if r.cycle.held:
            err.write(pc.FEEDS_HELD + "\n")
        return 2 if r.cycle.held else 0 if r.cycle.ok else 1
    src = make_source(name)
    src.set_data_root(prod_root)
    # a source polled more often than once a minute (halts 20 s, sec / wires 30 s) polls again within this run
    if "--once" in opt:
        budget = 0
    elif "--for" in opt:
        try:
            budget = max(0, int(opt["--for"]))
        except ValueError:
            budget = 0
    else:
        budget = S.repeat_budget_sec(src)
    if "--now" in opt:
        budget = 0   # a given clock: one poll (the repeat sleeps on the wall clock)
    def tick():
        return now if "--now" in opt else int(lv.clock())

    cp = S.poll_supplement_repeat(src, f, store, prod_root, watch, budget, tick, lambda sec: lv.sleep(sec))
    ran = [p for p in cp.polls if p.ran]
    r = ran[-1] if ran else cp.polls[-1] if cp.polls else S.PollReport()
    r.source = name
    if not cp.polls:
        r.skipped = cp.cycle.tried[0] if cp.cycle.tried else ""
    out.write(_dump({"source": r.source, "ran": r.ran, "skipped": r.skipped, "requests": r.requests, "ok": r.ok,
                     "failed": r.failed, "blocked": r.blocked, "items": r.items, "new": r.added.new_items,
                     "merged": r.added.merged, "error": r.error, "polls": len(ran)}) + "\n")
    # the plan's quota used up: a WARN (news_quota_<source>), exit 0
    return 1 if r.ran and r.ok == 0 and not getattr(r, "quota", False) else 0


def watch_main(out=None, err=None, now=None):
    """`news watch`: build watch_input.json now and print its counts"""
    import time as _t
    from osa.core import json_io
    from osa.data.news.contract import staging_root
    from osa.data.news.watch import watch_input_path, write_watch_input
    out, err = out or sys.stdout, err or sys.stderr
    prod_root = data_root()
    if not prod_root:
        err.write("osa_services news watch: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    now = int(_t.time()) if now is None else int(now)
    ok, why, n = write_watch_input(staging_root(prod_root), prod_root, now)
    doc, _ = json_io.read_json(watch_input_path(prod_root))
    doc = doc if isinstance(doc, dict) else {}
    out.write(_dump({"ok": ok, "error": why or "", "path": watch_input_path(prod_root), "symbols": n,
                     "counts": doc.get("counts", {}), "skipped": doc.get("skipped", [])}) + "\n")
    return 0 if ok else 1


def sec_tickers_main(argv, repo, out=None, err=None):
    """`news sec-tickers --live [--max-age-hours H] [--force]`: the twin's own feed (gated) refreshes
    news/sec/company_tickers.json; refused unless --live, the job news_sec_tickers is enabled and every gate is open"""
    from osa.data.news import service as S
    from osa.data.news.sec_tickers import refresh_sec_tickers, sec_tickers_path
    out, err = out or sys.stdout, err or sys.stderr
    opt, pos = _opts(argv)
    if pos or any(k not in ("--live", "--max-age-hours", "--force") for k in opt):
        err.write(USAGE)
        return 64
    prod_root = data_root()
    if not prod_root:
        err.write("osa_services news sec-tickers: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    jobs = os.path.join(prod_root, "etc", "jobs.json")
    if not os.path.exists(jobs):
        jobs = os.path.join(repo, "etc", "jobs.json")
    if "--live" not in opt or not S.job_enabled(jobs, "news_sec_tickers"):
        err.write("news fetch is disabled: sec-tickers needs --live and the job news_sec_tickers enabled in " + jobs + "\n")
        return 2
    from osa.data import feeds_registry
    if not feeds_registry.feeds_now(prod_root).is_on("news", "sec"):
        out.write(_dump({"source": "sec", "ok": False, "disabled": True, "error": "disabled in etc/feeds.json"}) + "\n")
        return 0
    from osa.data.feeds import gates, transport
    lv, why = gates.open_live(prod_root, True, [os.path.join(prod_root, "news")], log=lambda m: err.write(m + "\n"))
    if lv is None:
        err.write("news fetch refused: " + why + "\n")
        return 2
    try:
        hours = max(1, int(opt.get("--max-age-hours") or 20))
    except ValueError:
        hours = 20
    r = refresh_sec_tickers(transport.LiveFetcher(lv), prod_root, int(lv.clock()), hours * 3600, 5000, "--force" in opt)
    out.write(_dump({"source": "sec", "fresh": r.fresh, "fetched": r.fetched, "written": r.written, "status": r.status,
                     "rows": r.rows, "error": r.error, "path": sec_tickers_path(prod_root)}) + "\n")
    return 0 if r.fresh or r.written else 1


def _jobs_path(prod_root):
    jobs = os.path.join(prod_root, "etc", "jobs.json")
    return jobs if os.path.exists(jobs) else os.path.join(_repo(), "etc", "jobs.json")


def check_main(argv, repo, out=None, err=None, now=None):
    """`news check` (news_cli.cpp check): staleness (alerts, news/status.json for the news veto), the watch list built
    again unless --watch names one, the OOA / OTT files into the staging root, the macro calendar's due releases as bus
    events (A475; a bad calendar sends nothing) and news/items day files past 90 days removed (A115). Always 0."""
    import time as _t
    from osa.calendar.macro import load_macro_calendar_file, macro_calendar_path
    from osa.data import provider_chain as pc
    from osa.data.news.contract import export_contract, staging_root
    from osa.data.news.events import macro_due
    from osa.data.news.service import check_staleness, enabled_sources, watched_sources
    from osa.data.news.store import Store
    from osa.data.news.watch import watch_input_path, write_watch_input
    out, err = out or sys.stdout, err or sys.stderr
    opt, pos = _opts(argv)
    if pos or any(k not in ("--staging", "--watch", "--now") for k in opt):
        err.write(USAGE)
        return 64
    prod_root = data_root()
    if not prod_root:
        err.write("osa_services news check: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    if "--now" in opt:
        try:
            now = int(opt["--now"])
        except ValueError:
            err.write("--now: seconds since the epoch\n")
            return 64
    now = int(_t.time()) if now is None else int(now)
    jobs = _jobs_path(prod_root)
    cfg, perrs = pc.load_providers_file(pc.providers_path(prod_root, repo))
    chain_cfg = cfg.services.get("news") if cfg is not None else None
    staging = opt.get("--staging") or staging_root(prod_root)
    watched = watched_sources(jobs, chain_cfg, prod_root) if chain_cfg is not None else enabled_sources(jobs)
    s = check_staleness(prod_root, watched, now)
    wfile, werr, wsyms = opt.get("--watch", ""), "", 0
    if not wfile:   # each check (every minute) builds the watch list again
        wfile = watch_input_path(prod_root)
        ok, why, wsyms = write_watch_input(staging_root(prod_root), prod_root, now)
        if not ok:
            werr = "watch_input.json not written: " + (why or "")
    e = export_contract(prod_root, staging, wfile, now)
    macro_sent = []
    events, merrs = load_macro_calendar_file(macro_calendar_path(prod_root, repo))
    if events is not None and not merrs:
        macro_sent = macro_due(staging, events, now)
    pruned = Store.prune(prod_root, now)
    providers_error = "" if chain_cfg is not None else (perrs[0] if perrs else "?")
    out.write(_dump({"stale": s.stale, "reason": s.reason, "market_hours": s.market_hours, "alerts": s.alerts_written,
                     "problems": dict(s.problems), "exported_lines": e.lines, "bus_events": e.bus_events,
                     "macro_events": list(macro_sent), "watch": e.watch, "halts_alert": e.halts_alert, "error": e.error,
                     "watch_symbols": wsyms, "watch_error": werr, "pruned_days": pruned,
                     "providers_error": providers_error}) + "\n")
    return 0


def status_main(argv, out=None, err=None):
    """`news status` (news_cli.cpp status): news/status.json, the news chain's rows, then each source and the e-mail
    reader (A248): last success, failures in a row, new today, the last error"""
    from osa.calendar.market import et_iso
    from osa.data import provider_chain as pc
    from osa.data.news.source import load_status
    from osa.data.news.sources import source_names
    out, err = out or sys.stdout, err or sys.stderr
    if argv:
        err.write(USAGE)
        return 64
    prod_root = data_root()
    if not prod_root:
        err.write("osa_services news status: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    try:
        with open(os.path.join(prod_root, "news", "status.json")) as f:
            out.write(f.read())
    except OSError:
        out.write("no news/status.json yet\n")
    for row in pc.read_service_rows(prod_root):
        if row.service == "news":
            out.write("chain: " + pc.row_text(row) + "\n")
    names = list(source_names())
    if "email" not in names:
        names.append("email")
    for n in names:
        st = load_status(prod_root, n)
        out.write("%s: last success %s, failures in a row %d, new today %d%s\n" % (
            n, et_iso(st.last_success) if st.last_success else "never", st.failures_in_row, st.new_today,
            ", last error: " + st.last_error if st.last_error else ""))
    return 0


def _poll_sources():
    from osa.data.news.sources import source_names
    return [n for n in source_names() if n != "email"]


def main(argv, out=None):
    if not argv:
        sys.stderr.write(USAGE)
        return 64
    cmd, rest = argv[0], argv[1:]
    if cmd == "poll":
        return poll_main(rest, _repo(), out)
    if cmd == "feed":
        from osa.data.news.feed import feed_main
        return feed_main(rest)
    if cmd == "event":   # A475
        from osa.data.news.events import event_main
        return event_main(rest)
    if cmd == "watch":
        return watch_main(out)
    if cmd == "check":
        return check_main(rest, _repo(), out)
    if cmd == "status":
        return status_main(rest, out)
    if cmd == "sec-tickers":
        return sec_tickers_main(rest, _repo(), out)
    if cmd == "stream":   # A484: the twin has no socket (no network module outside python/osa/data/feeds/)
        sys.stderr.write("the news stream is disabled: the twin has no live connection for it (stream.py replays frames "
                         "in tests only)\n")
        return 2
    if cmd == "calendar":
        from osa.data.newscal.cli import calendar_main
        return calendar_main(rest)
    if cmd == "facts":
        from osa.data.news.facts import facts_main
        return facts_main(rest, _repo())
    if cmd in ("hot", "backcheck"):
        prod_root = data_root()
        if not prod_root:
            sys.stderr.write("osa_services news %s: set OSA_PUBLIC_DATA (the data folder)\n" % cmd)
            return 64
        opt, pos = _opts(rest)
        if cmd == "hot":
            from osa.data.news.hot import hot_main
            jobs = os.path.join(prod_root, "etc", "jobs.json")
            if not os.path.exists(jobs):
                jobs = os.path.join(_repo(), "etc", "jobs.json")
            return hot_main(prod_root, opt, pos, jobs=jobs, repo_dir=_repo())
        from osa.data.news.backcheck import backcheck_main
        from osa.data import provider_chain as pc
        backup_only = []   # the chain's free backups: asked only if the chain landed on them
        cfg, _ = pc.load_providers_file(pc.providers_path(prod_root, _repo()))
        news = cfg.services.get("news") if cfg is not None else None
        if news is not None and news.poll_all():
            backup_only = [p.name for p in news.chain if not p.paid]
        return backcheck_main(prod_root, [], os.path.join(prod_root, "none.json"), opt, backup_only=backup_only)
    sys.stderr.write(USAGE)
    return 64
