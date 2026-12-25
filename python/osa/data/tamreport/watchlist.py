# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The technical report's watch list pages (CHANGELOG A431), the twin of the engine's
osa_prod/cpp/src/data/tamreport/tam_watchlist.cpp / tam_watchlist.h (old_osa's osa_tam_watchlists.sh step 3 and
tam_watchlist.h): for each watch list profiles/<user>/watchlists/**/*.txt of the output root a page of its tickers,
profiles/<user>/reports/<list>.{html,inc.html}, and one index.{html,inc.html} a user with every list's targets.
Local pages: automate/osa_upload.sh never sends them (they show the vendor's short % of float).

read_watchlists is declared in tam_watchlist.h and its body is in tam_inputs.cpp; here it is with the pages, on
inputs.py's line rules (line_words, ticker_ok)."""
import os
import re

from .frame import read_csv
from .inputs import _PROC_NO, _lines, _read, _upper, line_words, ticker_ok
from .render import ListPage, css_file_name, relative_to, render_index, render_watchlist, standalone_page, write_page

_NAME_LINE = re.compile(r"^[ \t]*#[ \t]*NAME:[ \t]*([^\n\r]*)$")


def _trim(s):
    return s.strip(" \t\r\n\f\v")


class WatchListFile:
    """a watch list: its user (profile), its name ("# NAME:" line, else the file name), its page's name (the path
    under watchlists/, "/" as "_") and its tickers (file order, each once)"""

    def __init__(self, user="", name="", stem="", tickers=None):
        self.user, self.name, self.stem, self.tickers = user, name, stem, list(tickers or [])


def _key(p):
    return p.encode("utf-8", "surrogateescape")


def read_watchlists(profiles_dir, log=None):
    """every watch list under <profiles>/*/watchlists by old_osa's rules (tam_inputs.h watchlist_tickers): a
    "# PROC:NO" line skips a list, archive folders are skipped, a list with no ticker left out"""
    out = []
    if not profiles_dir or not os.path.isdir(profiles_dir):
        if log is not None:
            log.append("no profiles folder " + profiles_dir)
        return out
    profiles = sorted((os.path.join(profiles_dir, e, "watchlists") for e in os.listdir(profiles_dir)
                       if os.path.isdir(os.path.join(profiles_dir, e, "watchlists"))), key=_key)   # the shell glob's order
    for wl in profiles:
        files = []   # find ... -name archive -prune -o -name '*.txt' | sort -z
        for dp, dns, fns in os.walk(wl):
            dns[:] = [d for d in dns if d != "archive"]
            files += [os.path.join(dp, f) for f in fns if f.endswith(".txt") and len(f) > 4 and os.path.isfile(os.path.join(dp, f))]
        for f in sorted(files, key=_key):
            txt = _read(f)
            if txt is None:
                continue
            lines = [l[:-1] if l.endswith("\r") else l for l in _lines(txt)]
            if any(_PROC_NO.search(l) for l in lines):
                if log is not None:
                    log.append("skipping " + f + " (# PROC:NO)")
                continue
            w = WatchListFile(user=os.path.basename(os.path.dirname(wl)))
            w.stem = os.path.splitext(os.path.relpath(f, wl))[0].replace(os.sep, "/").replace("/", "_")
            for l in lines:
                t = _trim(l)
                if not w.name:
                    m = _NAME_LINE.match(l)
                    if m:
                        w.name = _trim(m.group(1))
                if not t or t[0] == "#":
                    continue
                for word in line_words(l):
                    u = _upper(word)
                    if not ticker_ok(u):
                        if log is not None:
                            log.append(f + ": skipping invalid ticker '" + word + "'")
                        continue
                    if u not in w.tickers:
                        w.tickers.append(u)
            if not w.name:
                w.name = os.path.splitext(os.path.basename(f))[0]
            if w.tickers:
                out.append(w)
            elif log is not None:
                log.append(f + ": no tickers")
    return out


def write_watchlist_pages(out_root, lists, generated, run_info, log=None):
    """writes the pages of every list from all_stocks_summary.csv under out_root. The files written; a failure is
    logged and the others go on"""
    files = []
    al = os.path.join(out_root, "all_stocks")
    csv = _read(os.path.join(al, "summary_reports", "all_stocks_summary.csv"))
    if csv is None:
        if log:
            log("WARNING", "watch list pages: no all_stocks_summary.csv")
        return files
    summary = read_csv(csv, ("Ticker",))

    def write(d, stem, title, about, frag):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
        css = relative_to(os.path.join(al, "css", css_file_name()), d)
        for path, t in ((os.path.join(d, stem + ".inc.html"), frag), (os.path.join(d, stem + ".html"), standalone_page(title, frag, css, about))):
            if write_page(path, t, log):
                files.append(path)
            elif log:
                log("ERROR", "cannot write " + path)

    users = {}
    for l in lists:
        d = os.path.join(out_root, "profiles", l.user, "reports")
        page = ListPage(l.name, l.tickers, os.path.join(d, l.stem + ".html"))
        write(d, l.stem, l.name, "OSA TAM trend summary of the " + l.name + " watch list (" + str(len(l.tickers)) + " tickers)",
              render_watchlist(summary, page, al, l.user, generated))
        users.setdefault(l.user, []).append(page)
    for user in sorted(users, key=_key):
        d = os.path.join(out_root, "profiles", user, "reports")
        write(d, "index", user + " watch lists", "OSA TAM watch lists of the " + user + " profile",
              render_index(summary, user, users[user], al, d, generated, run_info))
    return files
