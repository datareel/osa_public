# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A288 cash deposit (or withdrawal) record per core: $OSA_PUBLIC_DATA/cores/<core>/etc/cash_flows.json
  {"schema": "cash_flows/1", "starting_cash": 25000, "flows": [{"day": "2026-12-23", "amount": 57500, "note": "deposit"}]}
starting_cash is the account before the first flow; each flow counts from its day on (negative: a withdrawal). The
reports use it to tell money put in from money made: a day's P/L leaves out that day's flows, and the account's start
on a day is starting_cash plus the flows up to and with it. A missing file: no flows, every reader keeps its old
start (core.json's virtual_cash). The twin of cpp/src/settings/cash_flows.*."""
import json
import math
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core.json_io import read_text


@dataclass
class CashFlow:
    day: str = ""
    amount: float = 0.0
    note: str = ""


@dataclass
class CashFlows:
    present: bool = False
    starting_cash: float = 0.0
    flows: list = field(default_factory=list)   # CashFlow, sorted by day


def cash_flows_path(prod_data, core):
    return os.path.join(prod_data, "cores", core, "etc", "cash_flows.json")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def read_cash_flows(prod_data, core):
    """(CashFlows, why): why "" with present False = missing; why set = not valid (then not present)."""
    path = cash_flows_path(prod_data, core)
    text = read_text(path)
    if text is None:
        return CashFlows(), ""

    def fail(s):
        return CashFlows(), path + ": " + s
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    if not isinstance(j, dict) or j.get("schema") != "cash_flows/1":
        return fail("not a cash_flows/1 record")
    sc = j.get("starting_cash")
    if not _num(sc) or not (sc >= 0):
        return fail("starting_cash must be a number, 0 or more")
    out = CashFlows(starting_cash=float(sc))
    if "flows" in j:
        if not isinstance(j["flows"], list):
            return fail("flows must be a list")
        for f in j["flows"]:
            d = cal.parse_date(f["day"]) if isinstance(f, dict) and isinstance(f.get("day"), str) else None
            if d is None:
                return fail("each flow needs a day YYYY-MM-DD")
            a = f.get("amount")
            if not _num(a) or not math.isfinite(float(a)):
                return fail("each flow needs an amount (a number; negative: a withdrawal)")
            note = f.get("note")
            out.flows.append(CashFlow(cal.iso(d), float(a), note if isinstance(note, str) else ""))
    out.flows.sort(key=lambda x: x.day)
    out.present = True
    return out, ""


def starting_cash_on(cf, day, fallback):
    """The account's start on day: starting_cash + every flow on or before day. Without a record: fallback."""
    if not cf.present:
        return fallback
    return cf.starting_cash + sum(f.amount for f in cf.flows if f.day <= day)


def cash_flows_on(cf, day):
    """The flows on exactly day (what that day's P/L leaves out); 0 without a record."""
    return sum(f.amount for f in cf.flows if f.day == day) if cf.present else 0.0


def starting_cash_on_core(prod_data, core, day, fallback):
    cf, _ = read_cash_flows(prod_data, core)
    return starting_cash_on(cf, day, fallback)
