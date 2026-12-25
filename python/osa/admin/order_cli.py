# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa order (A443), the twin of the engine's admin/order_cli: the owner's manual orders from a command line. It
writes the same request files as the manual trade window through the same functions (osa.gui.model
build_manual_request / write_manual_request), so the manager runs them through the core's own risk gate and nothing
here reaches a broker. It takes every action of the engine's: buy, short, sell, cancel, flatten, flatten-all, list,
levels (a held position's new stop or target) and the owner's controls (pause, resume, block, unblock, size; A485). A
buy or short with no limit is checked against the live price from the saved files (osa.gui.manual_check.live_price:
the price feed's bars, the quotes, the core's last bar). The engine's notes on a ticket (A464) are not printed."""
import dataclasses
import math
import random
import time

from osa.gui.manual_check import live_price
from osa.gui.model import (ManualOrder, build_manual_request, list_cores, parse_prices, read_controls, read_manual,
                           write_manual_request)

USAGE = ("usage: osa order buy|short CORE SYMBOL (--shares N | --dollars N) --stop P [--limit P] [--target P] "
         "[--note TEXT] [--wait SEC]\n"
         "       osa order sell CORE SYMBOL [--shares N] [--limit P] [--note TEXT] [--wait SEC]\n"
         "       osa order cancel CORE SYMBOL | flatten CORE [SYMBOL] | list [CORE]\n"
         "       osa order levels CORE SYMBOL [--stop P] [--target P]             a held position's new stop or target\n"
         "       osa order pause|resume CORE [all|pre|regular|post]               no new entries (a TAM / FAM core: all)\n"
         "       osa order block|unblock CORE SYMBOL | size CORE [SYMBOL] --percent N\n"
         "       osa order flatten-all --confirm SELL [--halt] [--wait SEC]      every position of every core\n")
KNOWN = ("--shares", "--dollars", "--stop", "--limit", "--target", "--percent", "--note", "--wait", "--confirm")


class OrderOptions:
    def __init__(self, data="", action="", ticket=None, halt=False, wait_sec=0, now=0, osa_data=""):
        self.data, self.action = data, action
        self.osa_data = osa_data  # the engine's files the live price is read from ("" = the core's own bars only)
        self.ticket = ticket or ManualOrder()
        self.halt = halt          # flatten-all: the kill switch on first
        self.wait_sec = wait_sec  # wait this long for the manager's answers
        self.now = now


def _send(o, t, out, sent):
    live = live_price(o.data, o.osa_data, t.core, t.symbol, o.now)
    if t.last <= 0:
        t = dataclasses.replace(t, last=live.price)   # a buy with no limit is checked against it
    req, errors = build_manual_request(o.data, t, o.now, random.getrandbits(16))
    if req is None:
        for e in errors:
            out.write("%s: refused: %s\n" % (t.core, e))
        return False
    ok, _path, why = write_manual_request(o.data, req)
    if not ok:
        out.write("%s: not written: %s\n" % (t.core, why))
        return False
    out.write("%s: %s%s asked for (%s)\n" % (t.core, t.action, " " + t.symbol if t.symbol else "", req["id"]))
    sent.append((t.core, req["id"]))
    return True


def _answers(o, sent, out, clock=time.monotonic, sleep=time.sleep):
    """Waits for the manager's answers; False when one was refused, failed or did not come."""
    end = clock() + o.wait_sec
    ok = True
    sent = list(sent)
    while sent:
        for i in range(len(sent) - 1, -1, -1):
            core, rid = sent[i]
            for r in read_manual(o.data, core):
                if r.done and r.id == rid:
                    out.write("%s: %s: %s\n" % (core, r.status, r.reason))
                    # a flat core refuses a flatten with "nothing held or working": for flatten-all that core is done
                    flat = o.action == "flatten-all" and "nothing held" in r.reason
                    if r.status not in ("placed", "done") and not flat:
                        ok = False
                    del sent[i]
                    break
        if not sent or clock() >= end:
            break
        sleep(1)
    for core, rid in sent:
        out.write("%s: no answer yet to %s (osa order list %s)\n" % (core, rid, core))
    return ok and not sent


def order(o, out):
    """0 written (with wait_sec: and every one placed), 1 refused, not written or not answered."""
    sent = []
    ok = True
    if o.action == "list":
        for core in list_cores(o.data):
            if o.ticket.core and core != o.ticket.core:
                continue
            for n, r in enumerate(read_manual(o.data, core)[:20]):
                if n == 0:
                    for c in read_controls(o.data, core, o.now):
                        out.write("%s  in force: %s\n" % (core, c))
                out.write("%s  %s  %s %s%s%s  %s%s\n" % (core, r.created, r.action, r.symbol,
                                                         " " + r.size if r.size else "",
                                                         " @ " + r.limit if r.limit else "", r.status,
                                                         ": " + r.reason if r.reason else ""))
        return 0
    if o.action == "flatten-all":
        # HALT first, so nothing is bought while the sales go out; it stops entries only (docs/live_path.md)
        if o.halt:
            from osa.audit import events as audit
            from osa.live.switches import set_halt
            audit.install_default(o.data)   # a halt is an audit event, as from `osa broker halt`
            hok, err = set_halt(o.data, "osa order flatten-all --halt", o.now)
            audit.install(None)
            if not hok:
                out.write("HALT not set: %s\n" % err)
                ok = False   # the sales still go: they are what was asked for
            else:
                out.write("HALT is on: no core opens a new entry until osa broker resume --confirm RESUME\n")
        cores = list_cores(o.data)
        for core in cores:
            t = dataclasses.replace(o.ticket, core=core, action="flatten", symbol="")
            ok = _send(o, t, out, sent) and ok   # one refused core never stops the others
        if not cores:
            out.write("no cores under %s\n" % o.data)
            return 1
    else:
        ok = _send(o, o.ticket, out, sent)
    if o.wait_sec > 0 and sent:
        ok = _answers(o, sent, out) and ok
    elif sent:
        out.write("a day core acts on it at its next minute of 04:00-20:00 ET, a hold core sells at the next open\n")
    return 0 if ok else 1


def main_order(args, data, now, out, err, osa_data=""):
    """argv after `osa order`; osa_data: the engine's files for the live price ("" = none)."""
    if not args:
        err.write(USAGE)
        return 64
    o = OrderOptions(data=data, action=args[0], now=now, osa_data=osa_data)
    words, opt = [], {}
    i = 1
    while i < len(args):
        a = args[i]
        if a == "--halt":
            o.halt = True
        elif a.startswith("--"):
            if a not in KNOWN or i + 1 >= len(args):
                err.write(USAGE)
                return 64
            opt[a[2:]] = args[i + 1]
            i += 1
        else:
            words.append(a)
        i += 1
    bad = []

    def number(k):
        if k not in opt:
            return 0.0
        v = parse_prices(opt[k])
        if v is None or len(v) != 1 or not v[0] > 0:
            err.write("osa order: --%s needs a number over 0\n" % k)
            bad.append(k)
            return 0.0
        return v[0]
    t = o.ticket
    shares, wait = number("shares"), number("wait")
    t.dollars, t.limit, t.stop, t.target = number("dollars"), number("limit"), number("stop"), number("target")
    t.percent = number("percent")
    t.note = opt.get("note", "osa order")
    t.action = o.action
    if not bad and shares != math.floor(shares):
        err.write("osa order: --shares needs a whole number\n")
        bad.append("shares")
    if bad:
        return 64
    t.shares = int(min(shares, 1e9))
    o.wait_sec = int(min(wait, 3600.0))
    if words:
        t.core = words[0]
    pause = o.action in ("pause", "resume")
    if pause and len(words) > 1:
        t.session = words[1]
    if not pause and len(words) > 1:
        t.symbol = words[1].upper()
    lo = hi = 2
    if o.action in ("flatten", "size") or pause:
        lo = 1
    elif o.action == "list":
        lo, hi = 0, 1
    elif o.action == "flatten-all":
        lo = hi = 0
    elif o.action not in ("buy", "short", "sell", "cancel", "levels", "block", "unblock"):
        err.write(USAGE)
        return 64
    if not lo <= len(words) <= hi or (o.halt and o.action != "flatten-all"):
        err.write(USAGE)
        return 64
    if o.action == "flatten-all" and opt.get("confirm") != "SELL":
        err.write("osa order flatten-all sells every position of every core: add --confirm SELL\n")
        return 64
    return order(o, out)
