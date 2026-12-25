# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa status (A420), the twin of the engine's admin/core_status: every core on one page (manager, HALT, readiness,
positions, P&L). The numbers are the windows' own (osa.gui.model), so the command and the cockpit can't disagree.
Read only."""
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.gui.model import (data_service_flags, join, list_cores, money, num, production_core, read_core_card,
                           read_manager, read_ready)
from osa.live.switches import halt_on

MANAGER_STALE_SEC = 300   # running, but no status this long: hung, or in one very long cycle


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def read_manager_split(data, now):
    """The windows' manager view and A210's ai group manager (manager_ai.pid / manager_ai_status.json: its cores and
    flags shown with the rest), and whether each one that lives stopped writing its status."""
    m = read_manager(data, now)
    m.ai_split = m.ai_running = False
    m.ai_time, m.ai_age_sec = "", -1
    pid = json_io.read_text(os.path.join(data, "var", "manager_ai.pid"))
    if pid is not None:
        m.ai_split = True
        try:
            p = int(pid.strip().split()[0]) if pid.strip() else 0
        except ValueError:
            p = 0
        m.ai_running = p > 1 and _pid_alive(p)
        a, _ = json_io.read_json(os.path.join(data, "var", "manager_ai_status.json"))
        if isinstance(a, dict):
            m.ai_time = a.get("time", "") if isinstance(a.get("time"), str) else ""
            t = cal.parse_time(m.ai_time) if m.ai_time else None
            if t is not None:
                m.ai_age_sec = now - t
            if isinstance(a.get("cores"), dict):
                if not isinstance(m.status.get("cores"), dict):
                    m.status["cores"] = {}
                m.status["cores"].update(a["cores"])
            h = a.get("health")
            if isinstance(h, dict) and isinstance(h.get("flags"), list):
                m.flags += [f for f in h["flags"] if isinstance(f, str)]
    m.stale = m.running and (m.age_sec < 0 or m.age_sec > MANAGER_STALE_SEC)
    m.ai_stale = m.ai_split and m.ai_running and (m.ai_age_sec < 0 or m.ai_age_sec > MANAGER_STALE_SEC)
    return m


def manager_line(m):
    """(line, warn)"""
    warn = not m.have or not m.running or m.stale or (m.ai_split and (not m.ai_running or m.ai_stale))
    if not m.have:
        return m.note, warn

    def state(running, stale):
        return "NOT running" if not running else "running but NOT ANSWERING (old status)" if stale else "running"

    def age(sec):
        return " (%d s ago)" % sec if sec >= 0 else ""
    s = ("manager " + state(m.running, m.stale) + ", status " + m.time + age(m.age_sec) +
         (", jobs: " + m.jobs_error if m.jobs_error else ""))
    if m.ai_split:   # A210: the ai group's manager, the second line of the two
        s += ("   |   AI manager " + state(m.ai_running, m.ai_stale) + (", status " + m.ai_time if m.ai_time else "") +
              age(m.ai_age_sec))
    return s, warn


def halt_line(data):
    on, why = halt_on(data)
    return on, ("HALT IS ON: no core opens a new entry (exits still go). " + why if on else "HALT is off")


def _pad(s, w):
    return s if len(s) >= w else s + " " * (w - len(s))


def _left(s, w):
    return s if len(s) >= w else " " * (w - len(s)) + s


class StatusOptions:
    def __init__(self, data="", core="", now=0, brief=False):
        self.data, self.core, self.now, self.brief = data, core, now, brief


def status(o, out):
    """0 healthy, 1 a problem is listed, 2 no such core."""
    m = read_manager_split(o.data, o.now)
    problems = []
    line, warn = manager_line(m)
    if warn:
        problems.append(line)
    hon, hline = halt_line(o.data)
    if hon:
        problems.append(hline)
    r = read_ready(o.data, o.now)
    if r.blocks_prod or r.verdict == "FAIL":
        problems.append(r.line)
    problems += list(m.flags)
    problems += list(data_service_flags(o.data))
    if m.jobs_error:
        problems.append("jobs.json: " + m.jobs_error)
    names = list_cores(o.data)
    if o.core:
        if o.core not in names:
            out.write("no core %s (cores: %s)\n" % (o.core, join(names, ", ")))
            return 2
        names = [o.core]
    prod = production_core(o.data)
    cards = []
    for n in names:
        c = read_core_card(o.data, n, "", m)
        cards.append(c)
        if c.config_bad:
            problems.append("core " + n + ": " + c.config_status)

    out.write("OSA status " + cal.et_iso(o.now) + " ET\n" + line + "\n")
    if r.line:
        out.write(r.line + "\n")
    if not problems:
        out.write("PASS: no problem found\n")
    for p in problems:
        out.write("PROBLEM: " + p + "\n")
    out.write("\n" + _pad("core", 16) + _pad("state", 10) + _pad("day", 12) + _left("equity", 13) +
              _left("realized", 12) + _left("open P&L", 12) + _left("pos", 5) + _left("wait", 6) + _left("trips", 7) +
              _left("W/L", 8) + "\n")
    equity = realized = opn = 0.0
    for c in cards:
        waiting = sum(1 for p in c.positions if p.state == "waiting")
        held = len(c.positions) - waiting
        state = "REFUSED" if c.config_bad else "off" if not c.enabled else "done" if c.finished else "on"
        out.write(_pad(c.name + (" *" if c.name == prod else ""), 16) + _pad(state, 10) +
                  _pad("hold" if c.hold else c.day or "-", 12) + _left(money(c.equity), 13) +
                  _left(money(c.realized), 12) + _left(money(c.unrealized), 12) + _left(str(held), 5) +
                  _left(str(waiting + len(c.working)), 6) + _left(str(c.round_trips), 7) +
                  _left("%d/%d" % (c.wins, c.losses), 8) + "\n")
        if not c.has_day:
            continue
        equity += c.equity
        realized += c.realized
        opn += c.unrealized
    if len(cards) > 1:
        out.write(_pad("all", 38) + _left(money(equity), 13) + _left(money(realized), 12) + _left(money(opn), 12) + "\n")
    if prod and not o.core:
        out.write("* the production core. Realized: the day shown (hold cores: since the start).\n")
    if not o.brief:
        for c in cards:
            if not c.positions and not c.working and not c.note and not c.flags and not o.core:
                continue
            out.write("\n%s (%s, %s)%s\n" % (c.name, c.model, c.run_mode, ": " + c.note if c.note else ""))
            for f in c.flags:
                out.write("  ! " + f + "\n")
            for p in c.positions:
                is_short = getattr(p, "is_short", False)
                s = "  " + _pad(p.symbol, 7) + _pad("short" if is_short else p.state, 8) + _left(str(p.shares), 8)
                if p.shares:
                    s += " at " + num(p.avg, 2)
                last = getattr(p, "last", 0.0)
                if last > 0:
                    at = getattr(p, "last_at", "")
                    s += ", last " + num(last, 2) + (" (" + at + ")" if at else "")
                op = getattr(p, "open_pnl", math.nan)
                if not math.isnan(op):
                    s += ", open " + money(op)
                if p.stop > 0:
                    s += ", stop " + num(p.stop, 2)
                out.write(s + "\n")
            for w in c.working:
                out.write("  " + _pad(w.symbol, 7) + _pad("order", 8) + _left(str(w.qty), 8) + " " + w.side + " " +
                          w.type + (" " + num(w.stop, 2) if w.stop > 0 else "") +
                          (" limit" if w.stop > 0 and w.limit > 0 else "") + (" " + num(w.limit, 2) if w.limit > 0 else "") +
                          " (" + w.purpose + ")\n")
            if not c.hold and c.score.have:
                for ln in c.score.lines():
                    out.write("  " + ln + "\n")
    return 1 if problems else 0


def main_status(args, data, now, out, err):
    """argv after `osa status`: [--core NAME] [--brief]"""
    o = StatusOptions(data=data, now=now)
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--brief":
            o.brief = True
            i += 1
        elif a == "--core" and i + 1 < len(args):
            o.core = args[i + 1]
            i += 2
        else:
            err.write("usage: osa status [--core NAME] [--brief]\n")
            return 64
    return status(o, out)
