# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_services market: the market data readers. Every command answers from saved answers (replay ... --recorded DIR, a
folder with index.tsv), or, as the twin's own data feed, live (the same command without "replay", with --live): the
same requests through python/osa/data/feeds, only when every gate there is open (feeds_owner.json says osa_public, --live,
the developer's own keys, every write in $OSA_PUBLIC_DATA). Off by default: a live run with a gate closed is
refused naming the gate (exit 2). docs/own_data_feed.md.
  osa_services market replay feed|history|info-table|quotes|snapshots|gainers|screener|fundamentals|fam-fundamentals|tam-report|
      splits|hourly-bars|hv-picks|tech-bars --recorded DIR --now EPOCH [--out DIR] [--in DIR] [...]
  osa_services market feed|history|...|tam-report --live [--now EPOCH] [--out DIR] [--in DIR] [...]
  osa_services market hour-marks [--snapshots DIR] [--now EPOCH] | hv-picks-check --day DAY --at HHMM[,HHMM]
      --prior-close FILE [--assets FILE]   (no request: hourly.py)
  osa_services market status | keys
The osa_market read modes (--export, --dump) are python/osa/data/market/store.py.
Environment: $OSA_PUBLIC_DATA (the twin's data root), $OSA_PUBLIC_OSA_DATA (the input root, read only),
$OSA_PUBLIC_OOA_DATA (OOA's data root, read only: tam-report's OOA options provider)."""
import copy
import json
import os
import sys
import time

from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data import provider_chain as pc

from . import sources
from .bars import day_iso, et_day, keep_valid, list_words
from .config import load_config
from .feed import Feed, feed_symbols
from .gainers import GainersConfig, gainers_cycle, scan_phase
from .quotes import quotes_poll
from .splits import held_symbols, splits_cycle
from .screener import FundamentalsConfig, ScreenerConfig, fundamentals_cycle, screener_cycle
from .snapshots import SnapshotsConfig, snapshots_cycle, snapshots_service, snapshots_skip
from .fetch import RecordedFetcher, SourceTally, YahooGate, job_enabled, osa_owns_feeds
from .history import HoldHistory, fetch_history
from .hourly import (HourlyBarsConfig, HvPicksConfig, PacedFetcher, hour_marks_cycle, hourly_bars_cycle, hourly_bars_dir,
                     hv_picks_cycle, hv_picks_from_store, jdump, stock_kinds)
from .pyjson import py_dumps

USAGE = ("usage: osa_services market replay feed|history|info-table|quotes|snapshots|gainers|screener|fundamentals|\n"
         "         fam-fundamentals|tam-report --recorded DIR --now EPOCH [--out DIR] [--in DIR]\n"
         "         quotes: [--usec N]   snapshots: --feed sip|boats [--symbols A,B]   fundamentals: [--symbols A,B]\n"
         "         feed: [--symbols A,B]   history: --model tam|fam --start-1d DAY [--start-60m DAY] [--symbols A,B | --symbols-file F]\n"
         "           [--out-file FILE] [--hot-freeze FILE|none] [--min-coverage X]\n"
         "         fam-fundamentals: [--symbols A,B] [--no-pool] [--max-age-h H] [--epoch EPOCH] [--hot-freeze FILE|none]\n"
         "         splits: [--symbols A,B]\n"
         "         tam-report: [--symbols A,B] [--profiles DIR] [--extra FILE,FILE] [--ooa-data DIR]\n"
         "         hourly-bars: [--days N] [--top N] [--snapshots DIR] [--assets FILE]   hv-picks\n"
         "         tech-bars: [--symbols A,B] [--lists-root DIR] [--max N]\n"
         "       osa_services market hour-marks [--snapshots DIR] [--now EPOCH] |\n"
         "         hv-picks-check --day DAY --at HHMM[,HHMM] --prior-close FILE [--assets FILE]\n"
         "       osa_services market status | keys\n"
         "       osa_services market feed|history|...|tam-report --live [--now EPOCH] [...]   (the twin's own feed:\n"
         "         refused unless every gate is open, docs/own_data_feed.md)\n")
REPLAY_CMDS = ("feed", "history", "info-table", "quotes", "snapshots", "gainers", "screener", "fundamentals",
               "fam-fundamentals", "tam-report", "splits", "hourly-bars", "hv-picks",
               "tech-bars")
JOBS = ("market_feed", "sip_quote_poller", "market_info_table", "market_history_tam", "market_history_fam", "market_screener",
        "market_fundamentals", "market_fam_fundamentals", "market_gainers", "market_snapshots_sip", "market_snapshots_boats",
        "market_tam_report", "market_splits", "market_runners", "market_hour_marks", "market_hourly_bars", "market_hv_picks",
        "market_tech_bars")


def _repo():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


def _atof(t):
    """C atof: the longest number at the start, 0.0 when none"""
    import re
    m = re.match(r"[ \t\n\v\f\r]*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", t)
    return float(m.group(1)) if m else 0.0


def _split(s):
    return [w for w in (s or "").split(",") if w]


def _atoi(t):
    """C atoi"""
    import re
    m = re.match(r"[ \t\n\v\f\r]*([+-]?\d+)", t)
    return int(m.group(1)) if m else 0


def _save_status(prod_root, cmd, now, report, ok):
    """$OSA_PUBLIC_DATA/market/status/<cmd>.json, as the engine's save_status"""
    path = os.path.join(prod_root, "market/status", cmd + ".json")
    prev, _ = json_io.read_json(path)
    prev = prev if isinstance(prev, dict) else {}
    fails = 0 if ok else (prev.get("failures_in_row", 0) if isinstance(prev.get("failures_in_row"), int) else 0) + 1
    s = {"command": cmd, "last_run": int(now)}
    if ok:
        s["last_success"] = int(now)
    elif "last_success" in prev:
        s["last_success"] = prev["last_success"]
    s["failures_in_row"] = fails
    s["report"] = report
    json_io.atomic_write(path, json.dumps(s, indent=1, ensure_ascii=False) + "\n")


def _seed_file():
    from osa.data.hold_data.cli import SEED_FILE
    return SEED_FILE


def _model_symbols(model, prod_root, in_root, out_root, now, replay, hot_freeze=""):
    """A101: a hold model's symbols, worked out at the run from the files the plan runs read (every core's pool, plan
    books and watch lists, SPY, the news hot up names: hold_model_symbols), joined by the list the last plan run wrote
    ($OSA_PUBLIC_DATA/market/hold_symbols_<model>.txt) when it is under 4 days old (a replay, --now: the file as it
    is). {"symbols", "info", "none"}: none = SPY alone and nothing from the file"""
    import time
    from osa.data.hold_data import run as hr
    osa = in_root or out_root
    sc = hr.SymbolsConfig(model=model, prod_root=prod_root, osa_root=osa, output_root=out_root, seed_file=_seed_file(),
                          hot_file=osa + "/news/hot/hot_list.json", now=int(now) * 1000000, hot_freeze_file=hot_freeze)
    sr = hr.hold_model_symbols(sc)
    syms = list(sr.symbols)
    info = {"computed": len(sr.symbols), "pool": sr.pool, "pool_source": sr.pool_source, "plans": sr.plans,
            "watch": sr.watch, "hot": sr.hot, "cores": list(sr.cores)}
    if hot_freeze:
        info["hot_frozen"] = sr.hot_frozen   # A240: the hot names came from the day's freeze
    if sr.notes:
        info["notes"] = list(sr.notes)
    sf = hr.hold_symbols_file(prod_root, model)
    try:
        mt = os.path.getmtime(sf)
        fresh = True if replay else time.time() - mt < 96 * 3600
    except OSError:
        fresh = False
    before = len(syms)
    text = json_io.read_text(sf) if fresh else None
    if text is not None:
        for w in list_words(text):
            if w not in syms:
                syms.append(w)
    info["file"] = sf if fresh else ""
    info["from_file"] = len(syms) - before
    return {"symbols": syms, "info": info, "none": len(sr.symbols) <= 1 and len(syms) == before}


def _freeze_path(opt, prod_root, model, replay):
    """A240: the hold hot list freeze file of a command: --hot-freeze FILE (none: no freeze), else the data root's for
    a live FAM (A245: or TAM) run, none for a replay"""
    from osa.data.hold_data.run import hot_freeze_file
    if "--hot-freeze" in opt:
        return "" if opt["--hot-freeze"] == "none" else opt["--hot-freeze"]
    return hot_freeze_file(prod_root, model) if model in ("fam", "tam") and not replay else ""


def _write_freeze(model, prod_root, in_root, out_root, now, fz, err, cmd):
    """A240 / A245: the model's first nightly data job freezes the hot up names of its freeze period (FAM: market
    fam-fundamentals; TAM: market history --model tam); the result's "hot_freeze" block"""
    from osa.data.hold_data import run as hr
    osa = in_root or out_root
    sc = hr.SymbolsConfig(model=model, prod_root=prod_root, osa_root=osa, output_root=out_root, seed_file=_seed_file(),
                          hot_file=osa + "/news/hot/hot_list.json", now=int(now) * 1000000)
    hf, wrote, why = hr.freeze_hot(sc, fz)
    if why:
        err.write(cmd + ": cannot write the hot list freeze " + fz + ": " + why + "\n")
    info = {"file": fz, "day": hf.day, "frozen_at": hf.frozen_at, "written": wrote, "symbols": len(hf.symbols),
            "carried": list(hf.carried)}
    if model == "tam":
        info["period"] = hr.freeze_period(model, sc.now)   # A245: "" = no freeze at this hour
    return info


def main(argv, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    if not argv:
        err.write(USAGE)
        return 64
    cmd, opt, pos = argv[0], {}, []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("--live", "--once", "--no-pool"):
            opt[a] = "1"
        elif a.startswith("--") and i + 1 < len(argv):
            opt[a] = argv[i + 1]
            i += 1
        else:
            pos.append(a)
        i += 1
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("osa_services market: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    repo = _repo()
    jobs = os.path.join(prod_root, "etc/jobs.json")
    if json_io.read_json(jobs)[0] is None:
        jobs = os.path.join(repo, "etc/jobs.json")
    cfg, why = load_config(prod_root, repo)
    if why:
        err.write("market config: " + why + "\n")
    out_root = opt.get("--out") or read_output_root(prod_root).root
    in_root = opt.get("--in") or os.environ.get("OSA_PUBLIC_OSA_DATA", "")
    if in_root and not output_allowed(prod_root, out_root, in_root):
        err.write("osa_services market: refusing to write into the input root (" + out_root + ")\n")
        return 2

    if cmd == "keys":
        out.write(sources.BARS_KEY_RECORD + ": key_id, secret_key (bars: alpaca_sip, alpaca_iex)\n" +
                  sources.TABLES_KEY_RECORD + ": auth_token (quotes, info-table, fundamentals, fam-fundamentals)\n" +
                  sources.SEC_KEY_RECORD + ": user_agent (fam-fundamentals: the SEC contact header)\n" +
                  sources.BARS_KEY_RECORD + ": key_id, secret_key (tam-report: the option contracts and snapshots, "
                  "alpaca_contracts)\n")
        return 0
    if cmd == "status":
        owns, why = osa_owns_feeds(prod_root)
        s = {"feeds_owner": pc.read_feeds_owner(prod_root).owner if owns else why, "jobs_enabled": {n: job_enabled(jobs, n) for n in JOBS}}
        last = {}
        for c in ("feed", "quotes", "history", "info-table", "screener", "fundamentals", "gainers", "snapshots_sip",
                  "snapshots_boats", "tam-report", "splits", "runners", "hour-marks", "hourly-bars", "hv-picks", "tech-bars"):
            j, _ = json_io.read_json(os.path.join(prod_root, "market/status", c + ".json"))
            if j is not None:
                last[c] = j
        s["last"] = last
        out.write(py_dumps(s, 1) + "\n")
        return 0
    if cmd == "hour-marks":   # no request: the snapshots market_snapshots_sip wrote (hourly.py)
        import time
        now = int(_atof(opt["--now"])) if "--now" in opt else int(time.time())
        snaps = opt.get("--snapshots") or out_root + "/market/snapshots/sip"
        r = hour_marks_cycle(snaps, prod_root + "/market/hourly/marks", now)
        j = {"day": r.day, "marked": r.marked, "missed": r.missed, "file": r.file}
        if r.skipped:
            j["skipped"] = r.skipped
        if r.error:
            j["error"] = r.error
        _save_status(prod_root, "hour-marks", now, j, not r.error)
        out.write(py_dumps(j) + "\n")
        return 0 if not r.error else 1
    if cmd == "hv-picks-check":   # no request: the picks of a stored day from the store alone (hourly.py)
        day = opt.get("--day", "")
        kinds, kwhy = stock_kinds(opt.get("--assets") or out_root + "/var/osa_sip/cache/alpaca_assets.json")
        prior = {}
        pj = json_io.read_json(opt["--prior-close"])[0] if "--prior-close" in opt else None
        if isinstance(pj, dict):
            for k, v in pj.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    prior[k] = float(v)
        if not day or not kinds or not prior:
            err.write("hv-picks-check --day YYYY-MM-DD --at HHMM[,HHMM...] --prior-close FILE [--assets FILE]: " + kwhy
                      + "\n")
            return 64
        res = []
        for at in _split(opt.get("--at", "")):
            if len(at) != 4:
                continue
            res.append(hv_picks_from_store(prod_root, day, _atoi(at[:2]) * 60 + _atoi(at[2:]), prior, kinds))
        out.write(jdump(res) + "\n")
        return 0
    replay = cmd == "replay"
    if cmd != "replay":   # the twin's own feed: the same commands, live, behind every gate of python/osa/data/feeds
        if cmd not in REPLAY_CMDS:
            err.write("osa_services market " + cmd + ": not in this build of the twin\n" + USAGE)
            return 64
        if "--recorded" in opt:
            err.write("osa_services market " + cmd + ": --recorded is for replay; a live run takes --live\n")
            return 64
        from osa.data.feeds import gates, transport
        lv, why = gates.open_live(prod_root, "--live" in opt, [out_root, opt.get("--out-file", "")],
                                  log=lambda m: err.write(m + "\n"))
        if lv is None:
            err.write("market fetch refused: " + why + "\n")
            return 2
        f = YahooGate(transport.LiveFetcher(lv), sleep=lv.sleep)
        now = int(opt["--now"]) if "--now" in opt else int(lv.clock())
    else:
        if not pos:
            err.write(USAGE)
            return 64
        cmd = pos[0]
        if cmd not in REPLAY_CMDS:
            err.write("osa_services market replay " + cmd + ": not in this build of the twin\n" + USAGE)
            return 64
        recorded = RecordedFetcher()
        if "--recorded" not in opt:
            err.write("replay needs --recorded DIR with index.tsv: \n")
            return 64
        ok, why = recorded.load(opt["--recorded"])
        if not ok:
            err.write("replay needs --recorded DIR with index.tsv: " + why + "\n")
            return 64
        f = YahooGate(recorded)
        if "--now" not in opt:
            err.write("replay needs --now EPOCH (the twin reads no clock for a replay)\n")
            return 64
        now = int(opt["--now"])
    chain_mode = pc.read_feeds_owner(prod_root).osa()
    pcfg, perrs = pc.load_providers_file(pc.providers_path(prod_root, repo))
    if pcfg is None:
        err.write("etc/providers.json refused:\n" + "".join("  %s\n" % e for e in perrs))
        return 2

    def chain_of(service, kind="quotes"):
        c = copy.copy(pcfg.services[kind])
        c.service = service
        return c

    def cycle_json(c):
        return {"level": pc.level_name(c.level), "provider": c.provider, "event": c.event, "tried": list(c.tried)}

    def chain_rc(c):
        return 2 if c.held else 0 if c.ok else 1

    def bar_sources(ch):
        if not chain_mode:
            return list(cfg.feed.bars_chain)
        return [p.name for p in ch.usable(now) if p.name in sources.bar_source_names()]

    def record(ch, tally):
        if not chain_mode or not tally.any():
            return None
        c = ch.record(now, tally.attempts())
        return {"level": pc.level_name(c.level), "provider": c.provider, "event": c.event}

    if cmd == "screener":
        r = screener_cycle(pc.ProviderChain(chain_of("screener", "screener"), prod_root), f, ScreenerConfig(), out_root, now)
        out.write(py_dumps({"chain": cycle_json(r.cycle), "rows": r.rows, "files": r.files, "log": r.log}) + "\n")
        return chain_rc(r.cycle)
    if cmd == "gainers":
        gc = GainersConfig()   # A278: the pool (off by default)
        gc.pool, gc.pool_min_price = cfg.gainers.pool, cfg.gainers.pool_min_price
        gc.pool_min_dollar_volume = cfg.gainers.pool_min_dollar_volume
        r = gainers_cycle(pc.ProviderChain(chain_of("quotes_gainers"), prod_root), f, gc, out_root, now)
        j = {"chain": cycle_json(r.cycle), "file": r.file}
        if isinstance(r.scan, dict):
            from osa.data.sip.base import et_local
            from osa.data.sip.gainers import write_gainers
            j["scanned"] = r.scan.get("scanned")
            j["seen"] = len(r.scan.get("seen") or [])
            j["losers"] = len(r.scan.get("losers") or [])
            local = et_local(now)
            from osa.data.sip.gainers import write_losers
            j["written"] = write_gainers(out_root, json.loads(json.dumps(r.scan)), scan_phase(now),
                                         local[:10] + "T" + local[11:], GainersConfig().min_dollar_volume, now)
            j["written_losers"] = write_losers(out_root, json.loads(json.dumps(r.scan)), scan_phase(now),   # A445
                                               local[:10] + "T" + local[11:], GainersConfig().min_dollar_volume, now)
        out.write(py_dumps(j) + "\n")
        return chain_rc(r.cycle)
    if cmd == "snapshots":
        feed = opt.get("--feed", "")
        if feed not in ("sip", "boats"):
            err.write("snapshots: --feed sip|boats\n")
            return 64
        # the session of each feed: sip 04:00-20:00 ET, boats (the overnight venue) 20:00-04:00 ET before a trading day
        # (calendar overnight_open); outside it no request
        skip = snapshots_skip(feed, now)
        if skip:
            out.write(py_dumps({"feed": feed, "skipped": skip}) + "\n")
            return 0
        watch = _split(opt.get("--symbols"))
        if in_root:
            watch = feed_symbols(in_root, watch, cfg.feed.index_symbols).symbols
        r = snapshots_cycle(pc.ProviderChain(chain_of(snapshots_service(feed)), prod_root), f, SnapshotsConfig(), out_root,
                            feed, watch, now)
        out.write(py_dumps({"chain": cycle_json(r.cycle), "feed": feed, "symbols": r.symbols, "file": r.file}) + "\n")
        return chain_rc(r.cycle)
    if cmd == "fundamentals":
        syms = _split(opt.get("--symbols"))
        if in_root:
            fsy = feed_symbols(in_root, syms, cfg.feed.index_symbols)
            syms = [s for s in fsy.symbols if s not in fsy.index_only]
        r = fundamentals_cycle(pc.ProviderChain(chain_of("fundamentals", "fundamentals"), prod_root), f, FundamentalsConfig(),
                               out_root, prod_root, syms, now)
        out.write(py_dumps({"chain": cycle_json(r.cycle), "symbols": r.symbols, "answered": r.answered,
                            "files": r.files, "log": r.log}) + "\n")
        return chain_rc(r.cycle)
    if cmd == "fam-fundamentals":
        # the FAM company fundamentals cache (fam_fund.py): the FAM pool (the hold pool by market cap, FAM's default pool
        # settings) plus --symbols; every entry missing or older than --max-age-h is read again
        from osa.data.hold_data.cli import SEED_FILE
        from osa.data.hold_data.pool import PoolSettings, stock_pool
        from .fam_fund import FamFundConfig, fam_fundamentals_cycle
        # A216: plus every symbol the FAM plan run analyzes (the plan books, watch lists and hot up names of every
        # core: _model_symbols, the set `market history --model fam` fetches bars for)
        from osa.data.hold_data.run import card_symbols
        syms = _split(opt.get("--symbols"))
        pool_from = ""
        model_info = {}
        if "--no-pool" not in opt:
            ps = PoolSettings(pool=120, rank_by="market_cap", min_price=0.0, min_market_cap=10e9,   # no price rule
                              min_dollar_volume=10e6)
            rows, pool_from = stock_pool(os.path.join(in_root or out_root, "var/stock_market_data"), SEED_FILE, ps,
                                         float(now))
            syms += [r.ticker for r in rows]
            # A218: the TAM cards' companies next (before the cap of 300 can cut them)
            cards = card_symbols(out_root, in_root, "tam")
            syms += [t for t in cards if t not in syms]
            # A240: the first nightly FAM data job freezes the day's hot up names; the history job and the plan runs
            # use them
            fz = _freeze_path(opt, prod_root, "fam", replay)
            hfz = _write_freeze("fam", prod_root, in_root, out_root, now, fz, err, "fam-fundamentals") if fz else None
            ms = _model_symbols("fam", prod_root, in_root, out_root, now, "--now" in opt, fz)
            syms += [t for t in ms["symbols"] if t not in syms]
            model_info = ms["info"]
            model_info["tam_cards"] = len(cards)
            if hfz is not None:
                model_info["hot_freeze"] = hfz
        fc = FamFundConfig()
        if "--max-age-h" in opt:
            fc.max_age_h = _atof(opt["--max-age-h"])
        epoch = _atof(opt["--epoch"]) if "--epoch" in opt else float(now)
        r = fam_fundamentals_cycle(pc.ProviderChain(chain_of("fundamentals_fam", "fundamentals"), prod_root), f, fc, out_root,
                                   prod_root, syms, now, epoch)
        j = {"chain": cycle_json(r.cycle), "pool": pool_from, "symbols": r.symbols, "fresh": r.fresh,
             "written": r.written, "failed": r.failed, "files": r.files, "log": r.log}
        if isinstance(r.partial, dict):
            j["partial"] = r.partial   # A241
        if model_info:
            j["model_symbols"] = model_info
        out.write(py_dumps(j) + "\n")
        return chain_rc(r.cycle)
    if cmd == "splits":   # A433: the splits around now of the TAM / FAM models' stocks and the held ones
        syms = _split(opt.get("--symbols"))
        if not syms:
            syms = held_symbols(prod_root)
            for m in ("tam", "fam"):
                syms += _model_symbols(m, prod_root, in_root, out_root, now, replay)["symbols"]
        r = splits_cycle(f, out_root, keep_valid(syms, []), now)
        j = {"symbols": r.symbols, "requests": r.requests, "splits": r.splits, "dividends": r.dividends, "kept": r.kept,
             "file": r.file}
        if not r.ok:
            j["error"] = r.error + ": the previous file is kept"
        out.write(py_dumps(j) + "\n")
        return 0 if r.ok else 1
    if cmd in ("hourly-bars", "hv-picks", "tech-bars"):   # hourly.py / tech.py, paced by the limiter "alpaca-data"
        from osa.data import rate_limit as rl
        hl = rl.HostLimit("alpaca-data", 60.0 / 150)
        lims, _ = rl.load_rate_limits_file(rl.rate_limits_path(prod_root, repo))
        if lims.find("alpaca-data"):
            hl = lims.find("alpaca-data")
        if replay:   # a replay never waits and reads no clock: the limiter's clock is the replay's, moved by its waits
            clk = {"t": float(now)}
            lim = rl.HostLimiter(rl.rate_state_dir(prod_root), hl, clock=lambda: clk["t"],
                                 sleep=lambda x: clk.__setitem__("t", clk["t"] + max(x, 0)))
            deadline = 0.0
        else:
            lim = rl.HostLimiter(rl.rate_state_dir(prod_root), hl)
            deadline = rl.job_deadline()
        paced = PacedFetcher(f, lim, deadline)
        if cmd == "tech-bars":   # the technical checks' bars before the day of each new stock of the day's lists
            from .tech import TechBarsConfig, tech_bars_cycle
            tc = TechBarsConfig()
            lists = opt.get("--lists-root") or out_root

            def add_lists(reports):
                try:
                    names = os.listdir(reports)
                except OSError:
                    return
                for n in names:
                    if n.startswith("sip_daytrade_top10") and len(n) > 4 and n.endswith(".csv"):
                        tc.list_files.append(os.path.join(reports, n))
            add_lists(os.path.join(lists, "screeners/sip/reports"))
            try:
                cores = os.listdir(os.path.join(lists, "cores"))
            except OSError:
                cores = []
            for c in cores:
                add_lists(os.path.join(lists, "cores", c, "screeners/sip/reports"))
            tc.list_files.sort()
            tc.symbols = _split(opt.get("--symbols"))
            if "--max" in opt:
                tc.max_new = max(1, min(2000, _atoi(opt["--max"])))
            r = tech_bars_cycle(paced, prod_root, now, tc, deadline)
            j = {"day": r.day, "wanted": r.wanted, "written": len(r.written), "failed": r.failed, "requests": r.requests,
                 "lists": len(tc.list_files), "rate_limited": paced.limited}
        elif cmd == "hv-picks":   # the hourly volume picks of the newest half hour (once each)
            r = hv_picks_cycle(paced, prod_root, out_root, now, HvPicksConfig())
            j = {"file": r.file, "requests": r.requests, "universe": r.universe, "picks": r.picks,
                 "rate_limited": paced.limited}
        else:
            hc = HourlyBarsConfig()
            hc.assets_file = opt.get("--assets") or out_root + "/var/osa_sip/cache/alpaca_assets.json"
            if "--days" in opt:
                hc.days = max(1, min(60, _atoi(opt["--days"])))
            if "--top" in opt:
                hc.symbols = max(0, min(12000, _atoi(opt["--top"])))
            snaps = opt.get("--snapshots") or out_root + "/market/snapshots/sip"
            r = hourly_bars_cycle(paced, snaps, hourly_bars_dir(prod_root), now, hc, deadline)
            j = {"filled": r.filled, "failed": r.failed, "requests": r.requests, "symbols": r.symbols,
                 "rate_limited": paced.limited}
        if r.skipped:
            j["skipped"] = r.skipped
        if r.error:
            j["error"] = r.error
        if not replay:
            _save_status(prod_root, cmd, now, j, not r.error)
        out.write(py_dumps(j) + "\n")
        return 0 if not r.error else 1
    if cmd == "tam-report":
        # the TAM technical report data outputs (all_stocks/...): the bars, options and fundamentals chains
        from osa.data import rate_limit as rl
        from osa.data.tamreport import inputs as tamr
        whole = "--symbols" not in opt
        tlog, tickers = [], _split(opt.get("--symbols"))
        if not tickers:
            # the watch lists (the output root's profiles, else the input root's, read only), the extra tickers (every
            # TAM / FAM top 10 ticker) and every TAM / FAM card's symbol (A218)
            tickers = tamr.report_tickers(out_root, in_root, opt.get("--profiles", ""), _split(opt.get("--extra")), tlog)
        dropped = []
        tickers = keep_valid(tickers, dropped)
        tc = tamr.TamRunConfig()
        # OOA's data root (read only): --ooa-data, $OSA_PUBLIC_OOA_DATA, else $HOME/ooa_data (A215)
        tc.ooa_data = tamr.ooa_data_root(opt.get("--ooa-data", ""), os.environ.get("OSA_PUBLIC_OOA_DATA", ""),
                                         os.environ.get("HOME", ""))
        # A231: the Alpaca option contracts (provider alpaca_contracts): etc/market.json "tam_options", the job's
        # deadline; a replay never waits
        tc.alpaca = cfg.tam_options
        tc.deadline = 0.0 if replay else rl.job_deadline()
        if replay:
            tc.sleep = lambda _s: None
        r = tamr.tam_report_run(pc.ProviderChain(chain_of("quotes_tam_report", "quotes"), prod_root),
                                pc.ProviderChain(chain_of("options_tam_report", "options"), prod_root),
                                pc.ProviderChain(chain_of("fundamentals_tam_report", "fundamentals"), prod_root),
                                f, tc, out_root, prod_root, tickers, now, f.reset)
        # A431: the watch list pages and each user's index, from the summary this run just wrote (not for --symbols)
        if r.written > 0 and whole:
            from osa.data.sip.base import et_local
            from osa.data.tamreport import watchlist as twl
            profiles = opt.get("--profiles") or out_root + "/profiles"
            if not os.path.isdir(profiles) and in_root:
                profiles = in_root + "/profiles"
            at = et_local(now)
            r.files += twl.write_watchlist_pages(out_root, twl.read_watchlists(profiles), at,
                                                 "Last run %s: %d of %d tickers analyzed." % (at, r.written, r.tickers),
                                                 lambda l, m: r.log.append(l + " " + m))
        tamr.stamp_tam_update(out_root, r, whole, now if replay else int(time.time()))   # A437: the website's TAM date
        cj = {k: cycle_json(r.chains[k]) for k in sorted(r.chains)}
        for line in tlog:
            r.log.insert(0, line)
        j = {"chains": cj, "tickers": r.tickers, "written": r.written, "failed": r.failed, "files": len(r.files),
             "log": r.log}
        if dropped:
            j["dropped"] = dropped
        out.write(py_dumps(j) + "\n")
        return 2 if r.held else 0 if r.ok() else 1
    if cmd in ("feed", "quotes") and not in_root:
        err.write("osa_services market feed: the SIP lists are read from the input root: set $OSA_PUBLIC_OSA_DATA or --in\n")
        return 2
    if cmd == "feed":
        feed = Feed(out_root, in_root, cfg.feed)
        qchain = pc.ProviderChain(chain_of("quotes"), prod_root)
        feed.set_hold_symbols_file(os.path.join(prod_root, "var/hold/hold_symbols.json"))
        feed.set_day_symbols_file(os.path.join(prod_root, "var/cores/day_symbols.json"))   # A123: the day cores' symbols
        feed.add_symbols_file(os.path.join(prod_root, "var/hold/hold_symbols_ai.json"))     # A210: the ai group manager's
        feed.add_symbols_file(os.path.join(prod_root, "var/cores/day_symbols_ai.json"))
        feed.add_symbols_file(os.path.join(prod_root, "var/news/news_symbols.json"))        # A479: strong news now
        feed.set_chain(bar_sources(qchain))
        r = feed.poll(f, now, _split(opt.get("--symbols")))
        cj = record(qchain, r.tally)
        if cj is not None:
            err.write("quotes chain: " + py_dumps(cj) + "\n")
        out.write(py_dumps(r.json()) + "\n")
        return 0
    if cmd == "quotes":
        r = quotes_poll(f, cfg.quotes, in_root, out_root, now, int(opt.get("--usec", "0")))
        j = {"picks": r.picks, "wrote": r.wrote, "requests": r.requests, "note": r.note}
        if r.missing:
            j["missing"] = r.missing
        out.write(py_dumps(j) + "\n")
        return r.rc
    if cmd == "history":
        model = opt.get("--model", "")
        if model not in ("tam", "fam"):
            err.write("history needs --model tam|fam\n")
            return 64
        syms = _split(opt.get("--symbols"))
        j = {}
        if "--symbols-file" in opt:
            text = json_io.read_text(opt["--symbols-file"])
            if text is None:
                err.write("cannot read " + opt["--symbols-file"] + "\n")
                return 2
            syms += list_words(text)
        elif not syms:
            # A101: the hold model's symbols (_model_symbols); A245: TAM's only nightly data job freezes the TAM hot
            # up names of its period first (FAM's is frozen by fam-fundamentals, before)
            fz = _freeze_path(opt, prod_root, model, replay)
            hfz = _write_freeze("tam", prod_root, in_root, out_root, now, fz, err, "history") if model == "tam" and fz else None
            ms = _model_symbols(model, prod_root, in_root, out_root, now, "--now" in opt, fz)
            syms = ms["symbols"]
            j["symbols"] = ms["info"]
            if hfz is not None:
                j["symbols"]["hot_freeze"] = hfz
            if ms["none"]:   # SPY alone: no pool, plan or watch list was found
                from osa.data.hold_data.run import hold_symbols_file
                err.write("history: no %s symbols (no pool, plan or watch list under %s, no fresh %s)\n" %
                          (model, in_root or out_root, hold_symbols_file(prod_root, model)))
                return 2
        for k in ("--start-1d", "--start-60m"):
            v = opt.get(k)
            if v and "-" not in v and v.isdigit():
                opt[k] = day_iso(et_day(now - int(v) * 86400))
        syms = keep_valid(syms, [])
        if not syms or "--start-1d" not in opt:
            err.write(USAGE)
            return 64
        path = opt.get("--out-file") or os.path.join(out_root, "var/osa_hold", model, "bars_latest.json")
        h = HoldHistory()
        got_1d = 0
        hchain = pc.ProviderChain(chain_of("quotes_history_" + model), prod_root)
        hsrc = bar_sources(hchain)
        tally = SourceTally()
        try:
            d = fetch_history(f, hsrc, "1d", opt["--start-1d"], syms, now)
            tally.add(d)
            h.add("1d", d.bars)
            got_1d = len(d.bars)
            j["1d"] = {"symbols": len(d.bars), "missing": len(d.missing), "failed": d.failed}
            if "--start-60m" in opt:
                m = fetch_history(f, hsrc, "60m", opt["--start-60m"], syms, now)
                tally.add(m)
                h.add("60m", m.bars)
                j["60m"] = {"symbols": len(m.bars), "missing": len(m.missing), "failed": m.failed}
        except ValueError as e:
            err.write("history: %s\n" % e)
            return 64
        # A162: an outage, a 429 or every provider resting gives few or no bars: never replace a good bars file with
        # that. Under half the symbols answered (--min-coverage, 0..1): the old file stays and the exit is 1
        min_cov = _atof(opt["--min-coverage"]) if "--min-coverage" in opt else 0.5
        if not (0 <= min_cov <= 1):
            min_cov = 0.5
        if got_1d == 0 or got_1d < min_cov * len(syms):
            have_old = os.path.exists(path)
            why = "only %d of %d symbols have daily bars" % (got_1d, len(syms))
            j["refused"] = why + (": the previous file is kept" if have_old else ": nothing written")
            cj = record(hchain, tally)
            if cj is not None:
                j["chain"] = cj
            err.write("history: " + why + ("; " + path + " kept" if have_old else "") + "\n")
            out.write(py_dumps(j) + "\n")
            return 1
        if not json_io.atomic_write(path, h.text())[0]:
            err.write("cannot write " + path + "\n")
            return 3
        j["file"] = path
        cj = record(hchain, tally)
        if cj is not None:
            j["chain"] = cj
        out.write(py_dumps(j) + "\n")
        return 0
    # info-table: the whole-market table, taken only when its first line is the header
    resp = f.get(sources.info_table_request())
    j = {}
    ok = resp.status == 200 and sources.table_head_ok(resp.body)
    if ok:
        path = os.path.join(out_root, "var/osa_market_reader/finviz_info.csv")
        ok = json_io.atomic_write(path, resp.body)[0]
        j["file"] = path
        j["rows"] = resp.body.count("\n")
    else:
        j["error"] = ("no table in the export (check the token or subscription)" if resp.status == 200 else
                      resp.error or "HTTP %d" % resp.status)
    out.write(py_dumps(j) + "\n")
    return 0 if ok else 1
