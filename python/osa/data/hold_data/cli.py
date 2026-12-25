# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""python3 -m osa.data.hold_data.cli tam|fam run|follow|watchlists ...: one TAM swing / FAM long hold plan run of
one core, then exit (no loop).
  run          the full run: the stock pool scored, the top 10 plans, every watch list, the pages and files
  follow       the open plans moved on the hourly bars since their last check, every page written again
  watchlists   the watch lists' plans and pages only
  compare CORE           a test core beside the main one (read only; A428)
  promote CORE [--apply] [--force]   the test core's parameters made main's
Options: --core NAME (main), --now ISO (the run's clock, default now), --bars FILE, --hot FILE|none,
--hot-freeze FILE|none (A240 / A245: a full run on the default roots reads
$OSA_PUBLIC_DATA/market/hold_hot_<model>.json),
--params FILE, --osa-data DIR (the stock project's data root, read only; default $OSA_PUBLIC_OSA_DATA), --core-in DIR,
--out DIR, --user NAME, --no-watchlists, --log FILE, then extra tickers for the pool. A full or follow run on the
default roots writes the model's bars file symbols ($OSA_PUBLIC_DATA/market/hold_symbols_<model>.txt, A101).
Data: $OSA_PUBLIC_DATA (required); the output root: $OSA_PUBLIC_DATA/staging/osa_data (a dev core:
.../cores/hold/<model>/<core>), never inside the data root it reads."""
import os
import re
import sys
import time

from osa.core import json_io
from osa.data.hold_data import htime as ht
from osa.core.splits import splits_path
from osa.data.hold_data import run as hr
from osa.data.hold_data.run import RunConfig, run_hold
from osa.data.hold_data.tools import ToolConfig, compare, promote

SEED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seed_pool.txt")
_KNOWN = {"--core", "--now", "--bars", "--hot", "--hot-freeze", "--params", "--osa-data", "--core-in", "--out", "--user", "--log"}


def _usage(why=""):
    if why:
        sys.stderr.write("hold: " + why + "\n")
    sys.stderr.write("usage: python3 -m osa.data.hold_data.cli tam|fam run|follow|watchlists [--core NAME] [--now ISO]\n"
                     "       [--bars FILE] [--hot FILE|none] [--hot-freeze FILE|none] [--params FILE] [--osa-data DIR]\n"
                     "       [--core-in DIR] [--out DIR] [--user NAME] [--no-watchlists] [--log FILE] [TICKER ...]\n"
                     "       python3 -m osa.data.hold_data.cli tam|fam compare CORE\n"
                     "       python3 -m osa.data.hold_data.cli tam|fam promote CORE [--apply] [--force]\n")
    return 64


def _output_root(prod_root):
    return os.path.join(prod_root, "staging", "osa_data")


def _tools(argv):
    """compare | promote CORE (tools.py)"""
    c = ToolConfig(model=argv[0])
    cmd = argv[1]
    for a in argv[2:]:
        if cmd == "promote" and a == "--apply":
            c.apply = True
        elif cmd == "promote" and a == "--force":
            c.force = True
        elif not c.core and re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]*\Z", a, re.ASCII):
            c.core = a
        else:
            return _usage("unknown option " + a)
    if not c.core:
        return _usage(cmd + " needs a test core")
    c.prod_root = json_io.data_root()
    c.osa_root = os.environ.get("OSA_PUBLIC_OSA_DATA", "")
    if not c.prod_root or not c.osa_root:
        sys.stderr.write("hold: $OSA_PUBLIC_DATA and $OSA_PUBLIC_OSA_DATA must be set\n")
        return 2
    c.output_root = _output_root(c.prod_root)
    c.now = int(time.time())
    return compare(c, sys.stdout) if cmd == "compare" else promote(c, sys.stdout)


def main(argv):
    if len(argv) < 2:
        return _usage()
    cfg = RunConfig(model=argv[0])
    cmd = argv[1]
    if cfg.model not in ("tam", "fam"):
        return _usage("unknown model " + cfg.model)
    if cmd in ("compare", "promote"):
        return _tools(argv)
    modes = {"run": RunConfig.FULL, "follow": RunConfig.FOLLOW, "watchlists": RunConfig.WATCHLISTS}
    if cmd not in modes:
        return _usage("unknown command " + cmd)
    cfg.mode = modes[cmd]
    opt = {}
    i = 2
    while i < len(argv):
        a = argv[i]
        if a == "--no-watchlists":
            cfg.watchlists = False
        elif a.startswith("--"):
            if i + 1 >= len(argv):
                return _usage(a + " needs a value")
            i += 1
            opt[a] = argv[i]
        else:
            cfg.extra.append("".join(chr(ord(c) - 32) if "a" <= c <= "z" else c for c in a))
        i += 1
    for k in sorted(opt):
        if k not in _KNOWN:
            return _usage("unknown option " + k)
    prod_root = json_io.data_root()
    if not prod_root:
        sys.stderr.write("hold: $OSA_PUBLIC_DATA is not set (the twin never guesses its data root)\n")
        return 2
    cfg.core = opt.get("--core", "main")
    if not re.match(r"^[A-Za-z0-9_-]+\Z", cfg.core, re.ASCII):
        return _usage("bad core name " + cfg.core)
    main_core = cfg.core == "main"
    cfg.osa_root = opt.get("--osa-data", os.environ.get("OSA_PUBLIC_OSA_DATA", ""))
    if not cfg.osa_root:
        sys.stderr.write("hold: no stock data root to read (--osa-data or $OSA_PUBLIC_OSA_DATA)\n")
        return 2
    output_root = _output_root(prod_root)
    paths = hr.core_paths(prod_root, cfg.osa_root, output_root, cfg.model, cfg.core)
    cfg.core_in = opt.get("--core-in", paths.core_in)
    cfg.out_root = opt.get("--out", paths.out_root)
    if json_io.inside(cfg.out_root, cfg.osa_root) or json_io.inside(cfg.out_root, cfg.core_in) or \
            not json_io.write_allowed(cfg.out_root):
        sys.stderr.write("hold: the output root " + cfg.out_root +
                         " is inside the data root it reads, or outside $OSA_PUBLIC_DATA: refused\n")
        return 2
    if not main_core and not os.path.exists(cfg.core_in) and not os.path.exists(cfg.out_root):
        return _usage("no core " + cfg.core + " for " + cfg.model)
    cfg.bars_file = opt.get("--bars", os.path.join(cfg.osa_root, "var", "osa_hold", cfg.model, "bars_latest.json"))
    cfg.splits_file = "" if "--bars" in opt else splits_path(cfg.osa_root)   # A433; a run on given bars applies none
    if "--hot" in opt:
        cfg.hot_file = "" if opt["--hot"] == "none" else opt["--hot"]
    else:
        cfg.hot_file = os.path.join(cfg.osa_root, "news", "hot", "hot_list.json")
    # A240: a FAM full run on the default roots takes its hot candidates from the day's freeze (market
    # fam-fundamentals writes it before the nightly data jobs); A245: a TAM full run from its period's freeze (market
    # history --model tam writes it); --hot-freeze names another file, none = the live hot list
    if "--hot-freeze" in opt:
        cfg.hot_freeze_file = "" if opt["--hot-freeze"] == "none" else opt["--hot-freeze"]
    elif cfg.mode == RunConfig.FULL and not any(k in opt for k in ("--hot", "--out", "--core-in", "--bars")):
        cfg.hot_freeze_file = hr.hot_freeze_file(prod_root, cfg.model)
    cfg.params_file = opt.get("--params", paths.params_file)
    cfg.seed_file = SEED_FILE
    cfg.only_user = opt.get("--user", "")
    if "--now" in opt:
        t = ht.parse(opt["--now"])
        if t is None:
            return _usage("bad --now " + opt["--now"])
        cfg.now = t
    else:
        cfg.now = time.time_ns() // 1000
    cfg.log_file = opt.get("--log", os.path.join(prod_root, "logs", "hold_%s_%s_%s.log" %
                                                 (cfg.model, cfg.core, ht.strf(cfg.now, "%Y%m%d"))))
    # 12/24: the missing-data streak of a full run on the default roots (a test or replay with --out / --core-in
    # keeps none)
    if cfg.mode == RunConfig.FULL and "--out" not in opt and "--core-in" not in opt:
        cfg.miss_file = os.path.join(prod_root, "var", "hold", "missing_%s_%s.json" % (cfg.model, cfg.core))
    r = run_hold(cfg)
    if r.error:
        sys.stderr.write("hold: " + r.error + "\n")
    if r.miss_text:
        sys.stderr.write("hold: " + ("FAIL: " if r.rc == 2 else "WARN: ") + r.miss_text + "\n")
    print("%s %s %s: %d analyzed, %d failed%s, %d files, top%s" %
          (cfg.model, cfg.core, cmd, r.analyzed, r.failed,
           " (%d too-short history)" % r.short_history if r.short_history else "", len(r.written),
           "".join(" " + t for t in r.picks)))
    if r.late_hot and cfg.hot_freeze_file:
        print("%s %s %s: joined the hot list after the freeze, analyzed next night:%s" %
              (cfg.model, cfg.core, cmd, "".join(" " + t for t in r.late_hot)))
        ok, why = hr.add_late_hot(cfg.hot_freeze_file, hr.freeze_period(cfg.model, cfg.now), r.late_hot)
        if not ok and why:
            sys.stderr.write("hold: cannot write " + cfg.hot_freeze_file + ": " + why + "\n")
    # A101: the symbols the market history job fetches for this model (every core's pool, plans and watch lists),
    # written after a full or follow run that used the default roots (a test or replay with --out / --core-in leaves
    # it alone)
    if r.rc in (0, 2) and cfg.mode != RunConfig.WATCHLISTS and "--out" not in opt and "--core-in" not in opt:
        sc = hr.SymbolsConfig(model=cfg.model, prod_root=prod_root, osa_root=cfg.osa_root, output_root=output_root,
                              seed_file=cfg.seed_file, hot_file=cfg.hot_file, now=cfg.now)
        s = hr.hold_model_symbols(sc)
        path = hr.hold_symbols_file(prod_root, cfg.model)
        if len(s.symbols) <= 1:
            sys.stderr.write("hold: no symbols for " + path + ": left as it was\n")
        else:
            ok, why = json_io.atomic_write(path, hr.hold_symbols_text(s, cfg.model, cfg.now))
            if not ok:
                sys.stderr.write("hold: cannot write " + path + ": " + why + "\n")
    return r.rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
