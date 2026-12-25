# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A428: a TAM / FAM test core beside the main one (compare), and its parameters made main's (promote).

compare(c, out) is read only: 0, or 1 (no such core, main named, a bad parameter file). promote(c, out) shows main's
parameters that change and writes them with c.apply (never between 04:00 and 20:00 of a trading day without
c.force); the file main ran on is kept beside it as params.json.prev_<stamp>."""
import json
import math
import os

from osa.calendar import market as cal
from osa.core import json_io
from osa.core.types import PX_SCALE

from .models import FAM_PARAMS, TAM_PARAMS, HoldParams
from .pyfmt import py_repr
from .run import core_paths


class ToolConfig:
    def __init__(self, **kw):
        self.prod_root = self.osa_root = self.output_root = ""
        self.model = self.core = ""   # tam | fam; the test core (never main)
        self.now = 0                  # UTC seconds
        self.apply = False            # promote: write it (False: what would change)
        self.force = False            # promote: also between 04:00 and 20:00 of a trading day
        for k, v in kw.items():
            if not hasattr(self, k):
                raise TypeError("ToolConfig: no field " + k)
            setattr(self, k, v)


def _fields(model):
    return TAM_PARAMS if model == "tam" else FAM_PARAMS


def _text(j, k):
    v = j.get(k) if isinstance(j, dict) else None
    return v if isinstance(v, str) else ""


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _value_text(f, v):
    return "%.0f" % v if f[4] else py_repr(float(v))


def _read_report(p, model, name):
    """the newer place first: what osa_prod wrote, else the book it started from"""
    rel = os.path.join("screeners", model, "reports", model + name)
    for base in (p.out_root, p.core_in):
        j, _ = json_io.read_json(os.path.join(base, rel))
        if j is not None:
            return j
    return None


def _show_plans(p, c, label, out):
    out.write(label + "\n")
    s = _read_report(p, c.model, "_summary.json")
    if s is not None:
        g = _text(s, "generated")
        out.write("  last run " + (g if g else "-") + ", top:")
        if isinstance(s, dict) and isinstance(s.get("top10"), list):
            for t in s["top10"]:
                if isinstance(t, str):
                    out.write(" " + t)
        out.write("\n")
    else:
        out.write("  no run yet\n")
    b = _read_report(p, c.model, "_plans.json")
    if not isinstance(b, dict):
        return
    active = b["active"] if isinstance(b.get("active"), list) else []
    closed = b["closed"] if isinstance(b.get("closed"), list) else []
    opened = sum(1 for x in active if _text(x, "status") == "OPEN")
    n = wins = 0
    total = 0.0
    for x in closed:
        if not isinstance(x, dict) or not _num(x.get("result_pct")):
            continue
        r = float(x["result_pct"])
        n += 1
        wins += r > 0
        total += r
    out.write("  plans: %d active (%d open), %d closed; results of the closed: " % (len(active), opened, len(closed)))
    if n:
        out.write("%d trades, %d wins (%.0f%%), average %.1f%%\n" % (n, wins, 100.0 * wins / n, 100 * total / n))
    else:
        out.write("none\n")


def _show_trading(c, model_core, out):
    """what the trading cores that follow this plan book made of it"""
    root = os.path.join(c.prod_root, "cores")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return
    for name in names:
        d = os.path.join(root, name)
        j, _ = json_io.read_json(os.path.join(d, "core.json"))
        if _text(j, "model") != c.model + "_rules":
            continue
        if (_text(j, "osa_core") or "main") != model_core:
            continue
        b, _ = json_io.read_json(os.path.join(d, "hold", "book.json"))
        if not isinstance(b, dict) or not isinstance(b.get("closed"), list):
            continue
        n = wins = 0
        net = 0.0

        def units(x, k):
            return float(x[k]) / PX_SCALE if isinstance(x, dict) and _num(x.get(k)) else 0.0
        for x in b["closed"]:
            if units(x, "invested") <= 0:   # never bought
                continue
            n += 1
            wins += units(x, "realized") > 0
            net += units(x, "realized")
        out.write("  traded by %s: %d closed, %d wins, %s%.2f\n" % (name, n, wins, "-$" if net < 0 else "$", math.fabs(net)))


class _Pair:
    main = test = a = b = None


def _load_pair(c, out):
    why = ""
    if c.core == "main":
        why = "a test core, not main"
    p = _Pair()
    p.main = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, "main")
    p.test = core_paths(c.prod_root, c.osa_root, c.output_root, c.model, c.core)
    if not why and not os.path.exists(p.test.core_in) and not os.path.exists(p.test.out_root):
        why = "no " + c.model + " core " + c.core
    if not why:
        p.a, why = HoldParams.load(_fields(c.model), p.main.params_file)
        if p.a is not None:
            p.b, why = HoldParams.load(_fields(c.model), p.test.params_file)
            if p.b is not None:
                return p
    out.write("refused: " + why + "\n")
    return None


def _show_diff(c, p, out):
    n = 0
    for f in _fields(c.model):
        if p.a.get(f[0]) != p.b.get(f[0]):
            out.write("  %s: %s -> %s\n" % (f[0], _value_text(f, p.a.get(f[0])), _value_text(f, p.b.get(f[0]))))
            n += 1
    if not n:
        out.write("  none\n")
    return n


def compare(c, out):
    p = _load_pair(c, out)
    if p is None:
        return 1
    _show_plans(p.main, c, c.model + " main", out)
    _show_trading(c, "main", out)
    _show_plans(p.test, c, c.model + " " + c.core, out)
    _show_trading(c, c.core, out)
    out.write("parameters that differ (main -> " + c.core + "):\n")
    _show_diff(c, p, out)
    return 0


def promote(c, out):
    p = _load_pair(c, out)
    if p is None:
        return 1
    # no file at all: the run would use the built-in values, which is not a set someone chose to promote
    if not os.path.exists(p.test.params_file):
        out.write("refused: " + c.core + " has no parameter file (" + p.test.params_file + ")\n")
        return 1
    out.write("main's parameters that change:\n")
    if not _show_diff(c, p, out):
        out.write("nothing to do\n")
        return 0
    if not c.apply:
        out.write("nothing written: add --apply\n")
        return 0
    t = cal.to_et(c.now)
    if not c.force and cal.is_trading_day(t.date) and 4 * 60 <= t.minute < 20 * 60:
        out.write("refused: a trading day between 04:00 and 20:00 (the main core's plans are followed now); after 20:00, "
                  "or --force\n")
        return 1
    d = os.path.join(c.prod_root, "etc", "hold", c.model, "main")
    path = os.path.join(d, "params.json")
    stamp = "".join(ch for ch in cal.et_iso(c.now) if ch.isdigit())
    # the file main runs on now, also when that is still the stock project's
    old = json_io.read_text(p.main.params_file) or ""
    if old:
        ok, why = json_io.atomic_write(path + ".prev_" + stamp, old)
        if not ok:
            out.write("refused: cannot keep the old file: " + why + "\n")
            return 1
    params = {}
    for f in _fields(c.model):
        params[f[0]] = p.b.geti(f[0]) if f[4] else p.b.get(f[0])
    doc = {"_comment": "from " + c.model + " core " + c.core + ", " + cal.et_iso(c.now), "params": params}
    ok, why = json_io.atomic_write(path, json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    if not ok:
        out.write("refused: " + why + "\n")
        return 1
    out.write("written: " + path + "\n" +
              ("undo: remove it (main ran on the built-in values)\n" if not old else
               "undo: copy " + path + ".prev_" + stamp + " back over it\n") +
              "main uses it from its next run\n")
    return 0
