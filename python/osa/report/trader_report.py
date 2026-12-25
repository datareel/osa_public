# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""`osa report trader` (A71), the twin of the engine's report/trader_report: every file of the SIP trader page beside
the page itself (docs/reports.md "The trader page files"):

  <name>.inc.html          the page (the same text `osa export site` writes: build_trader_page)
  <name>_public.inc.html   the open website's copy: no held positions or open orders, the trades without shares,
                           costs, prices, entry and exits (OSA_PUBLIC_FRAGMENTS=off leaves it out)
  <name>.html              the standalone page around the fragment
  <name>_trades.csv        one row per round trip, pandas CSV
  <name>_days.csv          one row per trading day
  <name>.json              the headline numbers (json.dumps(head, indent=1)): the site's data status page

<name> is sip_trader for mode paper and sip_trader_<mode> otherwise (dry_run). The CSV files are written as twins: the
whole table to var/internal/screeners/sip/trader/, the public scrub of it to screeners/sip/trader/. Everything goes
under the output root (or the given root); a file whose text has not changed is not rewritten."""
import json
import os

from osa.core import json_io
from osa.core import pandas_csv as pandas
from osa.core.output_root import read_output_root
from osa.data.hold_data.html import standalone_page
from osa.export.site_export import TraderPageOptions, build_trader_page

TITLE = "SIP trader"
DESCRIPTION = "The OSA SIP trader: paper trading results of the SIP day trade top 10"
PRODUCT = "OSA SIP"
CSS = "../css/osa_sip.css"   # the legacy layout: screeners/sip/trader/ (one folder up)

TRADE_COLUMNS = ["Day", "Ticker", "Session", "Entry", "Exit_Mode", "Result", "Net", "Net_Pct", "Shares", "Cost",
                 "Avg_Buy", "Avg_Sell", "Exits"]
DAY_COLUMNS = ["Day", "Trades", "Wins", "Win_Rate", "Net", "Goal", "Goal_Pct", "Cumulative", "Orders", "Note"]


class TraderReportOptions:
    def __init__(self, prod_data="", mode="paper", core="", root="", now=0, public_copy=True, kill=""):
        self.prod_data = prod_data
        self.mode = mode                # paper | dry_run (the name of the files)
        self.core = core                # "": the registry's production core
        self.root = root                # "": the output root (read_output_root)
        self.now = now
        self.public_copy = public_copy  # OSA_PUBLIC_FRAGMENTS
        self.kill = kill                # the headline's "kill": "" = "clear", else why trading is stopped


class TraderReportResult:
    def __init__(self):
        self.ok = False
        self.core = self.dir = self.error = ""
        self.written = []   # the files whose text changed
        self.days = self.trades = 0
        self.net = 0.0


def trader_report_name(mode):
    return "sip_trader" if mode == "paper" else "sip_trader_" + mode


def _py_value(v):
    """a JSON value as Python's json.dumps writes it (floats as repr)"""
    if isinstance(v, float):
        return pandas.py_repr(v)
    return json.dumps(v)


def head_json(head):
    """json.dumps(head, indent=1) + "\\n", keys in the given order"""
    s = "{\n"
    for i, (k, v) in enumerate(head):
        s += " " + json.dumps(k) + ": " + _py_value(v) + (",\n" if i + 1 < len(head) else "\n")
    return s + "}\n"


def write_trader_report(o):
    r = TraderReportResult()
    if o.mode not in ("paper", "dry_run"):
        r.error = "mode " + o.mode + ": paper or dry_run"
        return r
    root = o.root or read_output_root(o.prod_data).root
    r.dir = root + "/screeners/sip/trader"
    po = TraderPageOptions(core=o.core, kill=o.kill)   # A134: the page's badge shows the same state as the .json
    page = build_trader_page(o.prod_data, o.now, po)
    r.core = page.core
    if not page.ok or not page.html:   # never an empty page: the old files stay
        r.error = page.error or "empty trader page"
        return r
    r.days, r.trades, r.net = page.days, page.trades, page.net
    name = trader_report_name(o.mode)
    files = [(r.dir + "/" + name + ".inc.html", page.html)]
    if o.public_copy:
        pub = build_trader_page(o.prod_data, o.now, TraderPageOptions(core=o.core, kill=o.kill, public_copy=True))
        if not pub.ok:
            r.error = pub.error
            return r
        files.append((r.dir + "/" + name + "_public.inc.html", pub.html))
    files.append((r.dir + "/" + name + ".html", standalone_page(TITLE, page.html, CSS, DESCRIPTION, PRODUCT)))

    def twin(suffix, rows, cols):   # the whole table internal, the public scrub beside the page
        t = pandas.make_table(rows, cols)
        files.append((root + "/var/internal/screeners/sip/trader/" + name + suffix, pandas.to_csv(t)))
        files.append((r.dir + "/" + name + suffix, pandas.to_csv(pandas.public_table(t))))
    twin("_trades.csv", page.trade_rows, TRADE_COLUMNS)
    twin("_days.csv", page.day_rows, DAY_COLUMNS)
    files.append((r.dir + "/" + name + ".json", head_json([
        ("mode", page.run_mode if o.mode == "paper" else o.mode),   # A449: a virtual core is not "paper"
        ("generated", page.generated), ("days", page.days), ("trades", page.trades), ("wins", page.wins),
        ("closed", page.closed), ("net", float(page.net)), ("daily_goal", None), ("weekly_goal", None),
        ("kill", o.kill or "clear")])))
    for path, text in files:
        if json_io.read_text(path) == text:
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ok, why = json_io.atomic_write(path, text)
        if not ok:
            r.error = path + ": " + why
            return r
        r.written.append(path)
    r.ok = True
    return r
