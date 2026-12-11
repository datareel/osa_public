#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_hold_manual.py - the TAM / FAM manual trader: the owner's own buys and sells in a dev hold core's virtual account
(11/30/2026: "We need the manual traders for TAM and FAM"; the DEV twin of osa_prod's
automate/osa_hold_manual.py, the same commands and files).

    osa_hold_manual.py buy MODEL CORE TICKER SHARES LIMIT [--stop PRICE] [--target PRICE ...] [--days N]
    osa_hold_manual.py sell MODEL CORE TICKER          sell every share the ticket holds (market, next trader pass)
    osa_hold_manual.py cancel MODEL CORE TICKER        an unfilled buy ticket is cancelled
    osa_hold_manual.py list MODEL CORE [--json]
    osa_hold_manual.py status MODEL CORE                the window's view (JSON): cash, positions, tickets
    osa_hold_manual.py quote TICKER                     the last price (JSON; Yahoo, none when it can't be read)

MODEL: tam | fam. CORE: a dev hold core (never main). A buy is a ticket in the model book's plan shape with
"manual": true and its own share count, written to <core root>/trading/hold_manual_<model>.json; the hold trader
(python/osa_sip/osa_sip/broker/hold.py, HoldPaths.manual) adopts it at its next pass and buys SHARES at LIMIT (a DAY
limit order each day until it fills or --days pass, default 5). No --stop and no --target = buy and hold: it sells only on a manual sell. The trader's
account checks (settled cash, max exposure) still apply. Virtual only: holds are never paper or live.

NOTICE: Rules based automation from public market data. It is not financial advice.
"""
import argparse
import datetime as dt
import fcntl
import json
import os
import sys
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")


def data_root():
    """DEV's data root, where the dev hold cores are (12/04/2026, as hold.resolve_core: $OSA_DEV_DATA/cores/hold/...;
    production's cores/hold/ is never written)."""
    return os.path.expanduser(os.environ.get("OSA_DEV_DATA") or "~/osa_public_data")


def path_of(model, core):
    if core == "main":
        sys.exit("ERROR: manual tickets are for a dev hold core, not main")
    root = os.path.join(data_root(), "cores", "hold", model, core)
    if not os.path.isdir(root):
        sys.exit(f"ERROR: no {model} core {core} ({root}): osa_hold_core.sh init {model} {core}")
    return os.path.join(root, "trading", f"hold_manual_{model}.json")


def now_iso():
    return dt.datetime.now(ET).replace(microsecond=0).isoformat()


def add_days(n):
    d = dt.datetime.now(ET).date()
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return dt.datetime(d.year, d.month, d.day, 16, 0, tzinfo=ET).isoformat()


class Book:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.lock = open(path + ".lock", "w")
        fcntl.flock(self.lock, fcntl.LOCK_EX)
        try:
            with open(path) as f:
                self.doc = json.load(f)
        except FileNotFoundError:
            self.doc = {"tickets": []}

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.doc, f, indent=2)
            f.write("\n")
        os.replace(tmp, self.path)

    def open_tickets(self, ticker):
        return [t for t in self.doc["tickets"] if t["product"] == ticker and not t.get("closed")]


def held_shares(model, core, ticker):
    """the shares the core's virtual hold book holds for the ticker's manual tickets (None: no book yet)"""
    book = os.path.join(data_root(), "cores", "hold", model, core, "trading", "webull", "virtual", f"hold_{model}", "book.json")
    try:
        with open(book) as f:
            b = json.load(f)
    except (FileNotFoundError, ValueError):
        return None
    return sum(int(p.get("shares", 0)) for p in b.get("positions", {}).values() if p.get("ticker") == ticker and p.get("manual"))


def core_root(model, core):
    return os.path.join(data_root(), "cores", "hold", model, core)


def status(model, core):
    """the window's view: the virtual account's cash, the hold book's positions, the manual tickets"""
    root = core_root(model, core)
    out = {"model": model, "core": core, "time": now_iso(), "cash": None, "start_cash": None, "positions": [], "tickets": []}
    try:
        with open(os.path.join(root, "trading", "webull", "virtual", "account.json")) as f:
            acct = json.load(f)
        out["cash"], out["start_cash"] = acct.get("cash"), acct.get("start_cash")
    except (FileNotFoundError, ValueError):
        pass
    try:
        with open(os.path.join(root, "trading", "webull", "virtual", f"hold_{model}", "book.json")) as f:
            book = json.load(f)
        for p in book.get("positions", {}).values():
            out["positions"].append({"ticker": p.get("ticker"), "shares": int(p.get("shares", 0)), "cost": p.get("cost", 0.0),
                                     "status": p.get("status"), "stop": p.get("stop"), "manual": bool(p.get("manual")),
                                     "plan_id": p.get("plan_id")})
    except (FileNotFoundError, ValueError):
        pass
    try:
        with open(os.path.join(root, "trading", f"hold_manual_{model}.json")) as f:
            out["tickets"] = json.load(f).get("tickets", [])
    except (FileNotFoundError, ValueError):
        pass
    return out


def quote(ticker):
    try:
        import yfinance
        h = yfinance.Ticker(ticker).history(period="1d", interval="1m")
        if len(h):
            return {"ticker": ticker, "last": round(float(h["Close"].iloc[-1]), 4), "time": str(h.index[-1])[:16]}
    except Exception as e:      # no network / no package: the window says so
        return {"ticker": ticker, "last": None, "error": str(e)[:200]}
    return {"ticker": ticker, "last": None, "error": "no bars"}


def main():
    ap = argparse.ArgumentParser(description="TAM / FAM manual trader (virtual)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("buy")
    for a in ("model", "core", "ticker"):
        b.add_argument(a)
    b.add_argument("shares", type=int)
    b.add_argument("limit", type=float)
    b.add_argument("--stop", type=float, default=0.0)
    b.add_argument("--target", type=float, action="append", default=[])
    b.add_argument("--days", type=int, default=5)
    for c in ("sell", "cancel"):
        s = sub.add_parser(c)
        for a in ("model", "core", "ticker"):
            s.add_argument(a)
    st = sub.add_parser("status")
    st.add_argument("model")
    st.add_argument("core")
    q = sub.add_parser("quote")
    q.add_argument("ticker")
    ls = sub.add_parser("list")
    ls.add_argument("model")
    ls.add_argument("core")
    ls.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "quote":
        print(json.dumps(quote(a.ticker.upper())))
        return 0
    if a.model not in ("tam", "fam"):
        sys.exit("ERROR: MODEL is tam or fam")
    if a.cmd == "status":
        path_of(a.model, a.core)
        print(json.dumps(status(a.model, a.core)))
        return 0
    book = Book(path_of(a.model, a.core))
    if a.cmd == "list":
        if a.json:
            print(json.dumps(book.doc, indent=2))
        for t in book.doc["tickets"]:
            print(f"{t['id']}: {t['product']} {t['shares']} @ {t['entry_high']} stop {t['stop'] or 'none'} "
                  f"targets {[x['price'] for x in t['targets']] or 'none'} buy by {t['entry_by'][:10]} "
                  f"{t.get('status')}{' closed ' + t['closed'] + ' (' + t.get('close_reason', '') + ')' if t.get('closed') else ''}")
        return 0
    ticker = a.ticker.upper()
    if a.cmd == "buy":
        if a.shares < 1 or a.limit <= 0:
            sys.exit("ERROR: SHARES >= 1 and LIMIT > 0")
        if a.stop and a.stop >= a.limit:
            sys.exit("ERROR: the stop must be under the limit")
        tg = sorted(a.target)
        if tg and tg[0] <= a.limit:
            sys.exit("ERROR: targets must be over the limit")
        if book.open_tickets(ticker):
            sys.exit(f"ERROR: {ticker} already has an open manual ticket (sell or cancel it first)")
        stamp = dt.datetime.now(ET).strftime("%Y%m%d%H%M%S")
        targets = [{"label": f"Sell {i + 1}", "price": p, "part": (1.0 if i == len(tg) - 1 else 1.0 / (len(tg) - i))}
                   for i, p in enumerate(tg)]
        t = {"id": f"manual-{a.model}-{ticker}-{stamp}", "product": ticker, "issued": now_iso(), "manual": True,
             "shares": a.shares, "entry_low": a.limit, "entry_high": a.limit, "entry_weight": 1.0,
             "entry_by": add_days(a.days), "stop": a.stop, "targets": targets,
             "max_hold": "2099-12-31T16:00:00-05:00", "status": "WAITING", "reasons": ["owner: manual buy"]}
        book.doc["tickets"].append(t)
        book.save()
        print(f"{t['id']}: buy {a.shares} {ticker} at {a.limit} (buy by {t['entry_by'][:10]}), stop {a.stop or 'none'}, "
              f"targets {tg or 'none'}{' (buy and hold)' if not a.stop and not tg else ''}")
        return 0
    open_t = book.open_tickets(ticker)
    if not open_t:
        sys.exit(f"ERROR: no open manual ticket for {ticker}")
    held = held_shares(a.model, a.core, ticker)
    for t in open_t:
        t["closed"] = now_iso()
        if a.cmd == "sell":
            t["status"], t["close_reason"] = "SOLD", "owner: manual sell"
        else:
            if held:
                sys.exit(f"ERROR: {ticker} holds {held} shares: sell it instead")
            t["status"], t["close_reason"] = "CANCELLED", "owner: manual cancel"
        print(f"{t['id']}: {t['status']} ({'market sell at the next trader pass' if a.cmd == 'sell' else 'buy cancelled'})")
    book.save()
    return 0


if __name__ == "__main__":
    sys.exit(main())
