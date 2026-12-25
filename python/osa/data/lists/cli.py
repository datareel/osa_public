# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""lists: build one list file, show it, or show every list's status (the logic of `osa_services lists`; the command
wiring calls lists_main(argv, repo_dir)).

  lists build LIST [--bars FILE] [--answers DIR] [--live] [--now EPOCH] [--staging DIR] [--osa-data DIR]
  lists show LIST [--staging DIR]
  lists status
  lists picks add|remove|list|expire ...   (picks.py)
  lists night build [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force]
                    [--staging DIR] [--osa-data DIR] [--charts]   (--charts: the night chart, as SVG)
  lists night show [--staging DIR]

LIST: etf | premium | asset_names. --bars: saved daily bars (feed lines). --answers: saved provider answers
(DIR/<label>.<n>.json). --live: the twin's own data feed (python/osa/data/feeds), refused naming the gate unless every gate
there is open (feeds_owner.json says osa_public, --live, the developer's own keys, every write in $OSA_PUBLIC_DATA);
the asset list is never fetched live (its host is the vendor's trading host). The twin's data folder is
$OSA_PUBLIC_DATA (required); the shared data it reads is --osa-data or $OSA_PUBLIC_OSA_DATA (read only, no default).
Exit 0 written, 1 failed (nothing written), 2 refused (no inputs, or a fetch in the regular session), 64 usage.
"""
import math
import os
import sys


from osa.core import json_io
from osa.core.output_root import read_output_root
from osa.data.lists import night as N
from osa.data.lists.common import now_epoch, parse_float_text
from osa.data.lists.picks import picks_main
from osa.data.lists.service import RunOptions, build_list, list_names, staging_file, status_path, osa_owns_feeds
from osa.data.lists.sources import DirFetcher

USAGE = ("usage: lists build etf|premium|asset_names [--bars FILE] [--answers DIR | --live] [--now EPOCH]\n"
         "                   [--staging DIR] [--osa-data DIR]\n"
         "       lists show LIST [--staging DIR] | status      (docs/lists.md)\n"
         "       lists picks add|remove|list|expire ...\n"
         "       lists night build [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force]\n"
         "                         [--staging DIR] [--osa-data DIR] [--charts] | night show [--staging DIR]\n")
NO_LIVE = "give --bars FILE or --answers DIR, or --live for the twin's own feed (docs/own_data_feed.md)"


def _usage(err):
    err.write(USAGE)
    return 64


def _parse_now(text):
    t = parse_float_text(text) if text.strip() == text else None
    if t is None or not math.isfinite(t):
        return None
    return t


def _prod_data(err):
    prod_root = json_io.data_root()
    if not prod_root:
        err.write("lists: $OSA_PUBLIC_DATA is not set\n")
    return prod_root


def _parse(argv, flags, valued, err):
    """(opt, positionals) or (None, rc)."""
    opt, pos = {}, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in flags:
            opt[a] = "1"
        elif a in valued:
            if i + 1 >= len(argv):
                return None, _usage(err)
            i += 1
            opt[a] = argv[i]
        elif a.startswith("-"):
            err.write("unknown option %s\n" % a)
            return None, _usage(err)
        else:
            pos.append(a)
        i += 1
    return opt, pos


def night_main(argv, out=None, err=None):
    """lists night build|show."""
    out, err = out or sys.stdout, err or sys.stderr
    if not argv:
        return _usage(err)
    cmd = argv[0]
    opt, pos = _parse(argv[1:], {"--force", "--charts"},
                      {"--recorded", "--hot", "--reports", "--now", "--staging", "--osa-data"},
                      err)
    if opt is None:
        return pos
    if pos:
        err.write("unknown argument %s\n" % pos[0])
        return _usage(err)
    prod_root = _prod_data(err)
    if not prod_root:
        return 64
    o = N.NightOptions(prod_data=prod_root, osa_data=opt.get("--osa-data", os.environ.get("OSA_PUBLIC_OSA_DATA", "")))
    o.staging = opt.get("--staging", read_output_root(prod_root).root)
    if cmd == "show":
        if json_io.read_text(N.html_path(o.staging)) is None:
            err.write("no overnight list: %s\n" % N.html_path(o.staging))
            return 1
        text = json_io.read_text(N.public_csv_path(o.staging))
        if text is not None:
            out.write(text)
        return 0
    if cmd != "build":
        return _usage(err)
    o.recorded = opt.get("--recorded", "")
    o.hot_list = opt.get("--hot", "")
    o.reports = opt.get("--reports", "")
    o.force = "--force" in opt
    o.charts = "--charts" in opt
    o.now = int(math.floor(now_epoch()))
    if "--now" in opt:
        t = _parse_now(opt["--now"])
        if t is None:
            err.write("--now: seconds since the epoch\n")
            return 64
        o.now = int(math.floor(t))
    r = N.run(o)
    (out if r.rc == 0 else err).write(r.message + "\n")
    return r.rc


def lists_main(argv, repo_dir="", out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    if not argv:
        return _usage(err)
    if argv[0] == "picks":
        prod_root = _prod_data(err)
        if not prod_root:
            return 64
        return picks_main(argv[1:], read_output_root(prod_root).root, out, err)
    if argv[0] == "night":
        return night_main(argv[1:], out, err)
    cmd = argv[0]
    opt, pos = _parse(argv[1:], {"--live"}, {"--bars", "--answers", "--now", "--staging", "--osa-data"}, err)
    if opt is None:
        return pos
    if len(pos) > 1:
        return _usage(err)
    name = pos[0] if pos else ""
    prod_root = _prod_data(err)
    if not prod_root:
        return 64
    o = RunOptions(repo=repo_dir, prod_data=prod_root, osa_data=opt.get("--osa-data", os.environ.get("OSA_PUBLIC_OSA_DATA", "")))
    o.staging = opt.get("--staging", read_output_root(prod_root).root)
    o.bars_file = opt.get("--bars", "")
    if cmd == "status":
        for n in list_names():
            st, _ = json_io.read_json(status_path(prod_root, n))
            if not isinstance(st, dict):
                out.write(n + ": never built\n")
                continue
            out.write("%s: last try %s rc %s, last success %s, failures in a row %s\n  %s\n" % (
                n, st.get("last_try", ""), st.get("last_rc", -1), st.get("last_success", "never"),
                st.get("failures_in_row", 0), st.get("last_message", "")))
        return 0
    if name not in list_names():
        return _usage(err)
    if cmd == "show":
        text = json_io.read_text(staging_file(o.staging, name))
        if text is None:
            err.write("no %s list: %s\n" % (name, staging_file(o.staging, name)))
            return 1
        out.write(text)
        return 0
    if cmd != "build":
        return _usage(err)
    if "--now" in opt:
        t = _parse_now(opt["--now"])
        if t is None:
            err.write("--now: seconds since the epoch\n")
            return 64
        o.now_epoch = t
        o.now = int(math.floor(t))
    else:
        o.now_epoch = now_epoch()
        o.now = int(math.floor(o.now_epoch))
    if "--answers" in opt:
        o.fetcher = DirFetcher(opt["--answers"])
    elif "--live" in opt:   # the twin's own feed: every gate of python/osa/data/feeds
        from osa.data.feeds import gates, transport
        lv, why = gates.open_live(prod_root, True, [o.staging, os.path.join(prod_root, "lists")], log=lambda m: err.write(m + "\n"))
        if lv is None:
            err.write("the fetch is refused: %s\n" % why)
            return 2
        o.fetcher = transport.LiveListsFetcher(lv)
    else:
        _owns, why = osa_owns_feeds(prod_root)
        o.no_fetch_why = "no live fetch in the twin (" + why + ")"
    r = build_list(name, o)
    (out if r.rc == 0 else err).write(r.message + "\n")
    return r.rc


def main(argv=None):
    return lists_main(sys.argv[1:] if argv is None else argv,
                      os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))))


