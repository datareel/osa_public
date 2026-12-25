# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""validation: the SIP day validation pages (the engine's sip_validation.h, docs/sip_confidence.md "The day
validation pages"). The day trade top 10 made before the open (the list the outcome store replays for the regular
session, outcomes.find_session_list) is checked to its plan on the regular session's bars with a fixed share count:
  screeners/sip/validation/sip_validation_<day>.csv                the plan check table (the public frame; the
                                                                   whole one in var/internal/...)
  screeners/sip/validation/sip_validation_latest.inc.html         the fragment, and sip_validation_<day>.inc.html
  screeners/sip/validation/sip_validation_latest_public.inc.html  the public fragment (no dollar or share columns,
                                                                   no net total), and sip_validation_<day>_public.inc.html
  screeners/sip/validation/sip_validation_latest.html             the stand-alone page
No trader replay section (replay data is never published) and no fill check (no broker ledger)."""
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.cnum import strtod_all
from osa.core.types import dollars
from osa.data.sip import html as H
from osa.data.sip import html_text as T
from osa.data.sip.base import columns_of, f, make_table, public_table, round4, to_csv, truthy
from osa.data.sip.outcomes import (WIN, SimBar, classify, find_session_list, levels_of, round_n, rstr,
                                   session_window, simulate)

NAN = float("nan")
VALIDATION_TITLE = "Day trade validation"
VALIDATION_DESCRIPTION = ("A fixed-share check of each day trade top 10 pick against the bars of the day: what the plan "
                          "levels would have returned")
BAR_TEXT = "1 minute"    # osa_prod replays on the 1 minute bar cache; the page says which

RESULT_TABLE = (
    ("DT_Rank", "#", "int"), ("Ticker", "Ticker", "text"), ("Day_Trade_Score", "Score", "int"),
    ("Collapse_Risk", "Risk", "badge"), ("Outcome", "Outcome", "badge"), ("Net_Pct", "Net %", "spct"),
    ("Net_Dollars", "Net $ (1000 sh)", "money"), ("Shares_Filled", "Shares", "int"),
    ("Average_Entry", "Avg entry", "money"), ("Targets_Hit", "Targets", "int"), ("Max_Up_Pct", "Max up", "spct"),
    ("Max_Down_Pct", "Max down", "spct"), ("Exit_Reason", "Exit", "text"))
PUBLIC_DROP = ("Net_Dollars", "Shares_Filled", "Average_Entry")
RESULT_COLUMNS = (
    "DT_Rank", "Session_Day", "Ticker", "Day_Trade_Score", "Collapse_Risk", "Outcome", "Net_Pct", "Net_Dollars",
    "Shares_Filled", "Average_Entry", "Exit_Reason", "Targets_Hit", "Max_Up_Pct", "Max_Down_Pct", "Reference_Price",
    "Buy_Start", "Add_Price", "Stop_Exit", "Sell_Target_1", "Sell_Target_4", "Session_Open", "Session_High",
    "Session_Low", "Session_Close", "Why", "Predicted_Peak_Pct", "Hit_Target_1", "Stopped", "Entered")


class ValidationDay:
    def __init__(self):
        self.day = ""            # YYYY-MM-DD
        self.shares = 1000
        self.have_list = False
        self.rows = []           # the validation rows
        self.missing = []        # picks with no regular-session bars


def cell_value(r, k):
    """the list's text as pandas reads it: a whole number int, else a float, an empty cell NaN; no column: None"""
    if k not in r:
        return None
    s = r[k]
    if s == "":
        return NAN
    d = strtod_all(s)
    if d is None:
        return s
    if not any(ch in s for ch in ".eEn"):
        try:
            return int(s.strip())
        except ValueError:
            return 0
    return d


def _jnum(v):
    x = f(v)
    return x if x is not None else None


def _jfin(v):
    return v if math.isfinite(v) else None


def _jd(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def validation_row(pick, sim, day):
    """A list row and its replay as the validation row"""
    oc0, why = classify(sim)
    add = cell_value(pick, "Add_Price")
    if not truthy(add):
        add = cell_value(pick, "Buy_Average_Down")   # `plan.get(a) or plan.get(b)`
    return {
        "DT_Rank": cell_value(pick, "DT_Rank"), "Session_Day": day, "Ticker": rstr(pick, "Ticker"),
        "Day_Trade_Score": _jnum(cell_value(pick, "Day_Trade_Score")),
        "Collapse_Risk": cell_value(pick, "Collapse_Risk"), "Outcome": oc0, "Why": why,
        "Predicted_Peak_Pct": _jnum(cell_value(pick, "Gain_To_Peak_Pct")), "Hit_Target_1": sim.targets_hit >= 1,
        "Reference_Price": _jnum(cell_value(pick, "Reference_Price")),
        "Buy_Start": _jnum(cell_value(pick, "Buy_Start")), "Add_Price": _jnum(add),
        "Stop_Exit": _jnum(cell_value(pick, "Stop_Exit")), "Sell_Target_1": _jnum(cell_value(pick, "Sell_Target_1")),
        "Sell_Target_4": _jnum(cell_value(pick, "Sell_Target_4")), "Entered": sim.entered, "Stopped": sim.stopped,
        "Shares_Filled": sim.filled, "Average_Entry": _jfin(sim.avg_entry), "Net_Dollars": sim.net_dollars,
        "Net_Pct": _jfin(sim.net_pct), "Exit_Reason": sim.exit_reason, "Targets_Hit": sim.targets_hit,
        "Max_Up_Pct": _jfin(sim.max_up), "Max_Down_Pct": _jfin(sim.max_down),
        "Session_Open": _jfin(sim.session_open), "Session_High": _jfin(sim.session_high),
        "Session_Low": _jfin(sim.session_low), "Session_Close": _jfin(sim.session_close)}


def validation_day(root, src, day, shares=1000, one_entry=False):
    """The list's picks replayed on the regular session (09:30 to the close) of the source's bars"""
    v = ValidationDay()
    v.day = cal.iso(day)
    v.shares = shares
    lst = find_session_list(root, day, "regular")
    if not lst.have:
        return v
    v.have_list = True
    w = session_window(day, "regular")
    frm, to = cal.from_et(day, w[0]), cal.from_et(day, w[1])
    for pick in lst.rows:
        sym = rstr(pick, "Ticker")
        sb = [SimBar(b.t, dollars(b.o), dollars(b.h), dollars(b.l), dollars(b.c))
              for b in src.bars(sym, day) if frm <= b.t < to]
        if not sb:
            v.missing.append(sym)
            continue
        sb.sort(key=lambda b: b.t)
        levels = levels_of(pick)
        levels.one_entry = one_entry
        v.rows.append(validation_row(pick, simulate(levels, sb, shares), v.day))
    return v


def validation_total(rows, shares):
    """picks, taken, wins, win_rate, net_dollars, net_pct, shares"""
    taken = wins = 0
    net = cost = 0.0
    for r in rows:
        if r.get("Entered") is not True:
            continue
        taken += 1
        if _jd(r.get("Net_Pct")) > WIN:
            wins += 1
        net += _jd(r.get("Net_Dollars"))
        cost += _jd(r.get("Average_Entry")) * _jd(r.get("Shares_Filled"))
    return {"picks": len(rows), "taken": taken, "wins": wins,
            "win_rate": float(wins) / float(taken) if taken else None, "net_dollars": round_n(net, 2),
            "net_pct": round_n(net / cost, 4) if cost != 0 else None, "shares": shares}


def _badge(text, cls):
    if not text:
        return ""
    classes = "osa-badge" + (" " + cls if cls else "")
    return '<span class="' + classes + '">' + H.esc_s(text) + "</span>"


def _crumbs(title):
    return ('<nav class="osa-crumbs" aria-label="Breadcrumb"><a href="' + T.SITE_URL + '">' + T.SITE_NAME +
            '</a><span aria-hidden="true">/</span><a href="../reports/sip_report.inc.html">Day trade</a>'
            '<span aria-hidden="true">/</span><span>' + H.esc_s(title) + "</span></nav>")


def render_validation(v, generated, pub):
    """The fragment (pub: the public copy); generated: "YYYY-MM-DD HH:MM:SS" ET"""
    total = validation_total(v.rows, v.shares)
    wr = H.hpct(total["win_rate"], 0) if total["win_rate"] is not None else "&ndash;"
    nd = total["net_dollars"]
    cls = "osa-up" if nd > 0 else "osa-down" if nd < 0 else ""
    stat = (_badge("%d of %d traded" % (total["taken"], total["picks"]), "") +
            _badge("%d wins" % total["wins"], "osa-buy") + _badge("win rate " + wr, ""))
    cols = tuple(c for c in RESULT_TABLE if not (pub and c[0] in PUBLIC_DROP))
    miss = ""
    if v.missing:
        miss = '<p class="osa-note">No intraday data for: ' + H.esc_s(", ".join(v.missing)) + ".</p>"
    sh = H.commas(str(v.shares))
    body = (_crumbs(VALIDATION_TITLE) + "\n<h1>" + H.esc_s(VALIDATION_TITLE) + " &mdash; " + H.esc_s(v.day) +
            "</h1>\n" + "\n\n\n" +
            '<p class="osa-sub">What the day trade top 10 for ' + H.esc_s(v.day) +
            " (the list made before the open) would have returned,\ntrading a fixed " + sh +
            " shares per pick to the plan from the 9:30 bar: buy on the dips, sell a quarter at each target,\n"
            "break-even stop after Target 2, close the rest at the bell. A check of the plan levels, not of the "
            "trader: a fixed share\ncount weighs a high-priced stock far more than a cheap one. No fees or slippage. "
            "Updated " + H.esc_s(generated) + "</p>\n" +
            '<div class="osa-stats">' + stat + "\n" +
            ("" if pub else '<span class="osa-dt-total ' + cls + '">Net on ' + sh + " shares each: " +
             H.money(total["net_dollars"]) + "</span>") +
            "</div>\n" +
            H.sortable_table("osa-val", cols, v.rows, "DT_Rank", False, False, "No validated trades for this day.",
                             "Why", "Why") + "\n" +
            miss + "\n" +
            '<p class="osa-note">Net % is on the shares that actually filled; a pick only trades if the price dipped '
            "to the start\nposition. \"No entry\" means it never dipped. A bar that touches both the stop and a "
            "target counts as the stop\n(pessimistic). This is an estimate from past " + BAR_TEXT +
            " bars, not financial advice.</p>\n" + T.TABLE_SCRIPT)
    return H.public_text(H.fragment("validation", body))


def validation_csv(rows, pub=True):
    """The CSV (the result column order, 4 decimals); pub: the public frame"""
    present = columns_of(rows)
    cols = [c for c in RESULT_COLUMNS if c in present]
    cols += [c for c in present if c not in cols]
    t = make_table(rows, cols)
    round4(t)
    return to_csv(public_table(t) if pub else t)


def public_fragments_on():
    """$OSA_PUBLIC_FRAGMENTS (default on; off / 0 / no / false skip the public copies)"""
    s = os.environ.get("OSA_PUBLIC_FRAGMENTS")
    s = (s if s is not None else "on").strip(" \t\r\n").lower()
    return s not in ("off", "0", "no", "false")


def write_validation_files(root, v, generated, public_copies):
    """The files above under <root>/screeners/sip/validation (nothing when the day has no row and no missing
    pick); the paths written, relative to root"""
    out = []
    if not v.rows and not v.missing:
        return out
    rel = "screeners/sip/validation/"
    d = root + "/" + rel

    def put(name, text):
        if json_io.atomic_write(d + name, text)[0]:
            out.append(rel + name)
    internal = "var/internal/" + rel + "sip_validation_" + v.day + ".csv"
    if json_io.atomic_write(root + "/" + internal, validation_csv(v.rows, False))[0]:
        out.append(internal)
    put("sip_validation_" + v.day + ".csv", validation_csv(v.rows, True))
    frag = render_validation(v, generated, False)
    put("sip_validation_latest.inc.html", frag)
    put("sip_validation_" + v.day + ".inc.html", frag)
    if public_copies:
        pubf = render_validation(v, generated, True)
        put("sip_validation_latest_public.inc.html", pubf)
        put("sip_validation_" + v.day + "_public.inc.html", pubf)
    put("sip_validation_latest.html",
        H.public_text(H.standalone_page(VALIDATION_TITLE + " " + v.day, frag, "../css/" + T.CSS_FILE,
                                        VALIDATION_DESCRIPTION)))
    return out
