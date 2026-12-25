# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""core_lists: each core's own SIP lists (docs/sip_plan.md "Each core's own lists"); the twin of the engine's
osa_prod/cpp/src/data/sip/sip_core_lists.cpp, `osa_services sip cores`.

A SIP core with a non-empty osa_core trades <root>/cores/<osa_core>/screeners/sip/reports/sip_daytrade_top10.csv (and,
plan_side short, the short lists). Those are written with one plan run per osa_core on the newest complete production
run's inputs folder (read only: no provider call, the screens, bars, profiles and news are production's), with that
core's own settings laid over production's settings record:

  etc/sip_core_lists.json ($OSA_PUBLIC_DATA's, else the repo's)
    {"schema": "sip_core_lists/1", "cores": {"<osa_core>": {"<settings key>": value, ...}, ...}}

Each key must be a key of the SIP run settings (etc/sip_gather.json) with a value of the same kind; the run's records
(etf_effective, premium_effective, employees_effective, crowdfunding_effective, macro_record, market_regime),
model_params and extra are refused. A core not named gets production's settings. A short-side core whose settings leave
short_top at 0 gets short_top 10, so its short list is written.

The production run: the newest complete run folder under <output root>/var/osa_sip_run_cpp/driver (gather.json without
an error, or the older program's out/lists.json, and inputs/meta.json), else the stock project's (read only). Once per
production run (state $OSA_PUBLIC_DATA/var/sip/core_lists/state.json), unless --force or --inputs."""
import json
import os
import sys
import time

from osa.core import json_io
from osa.core.output_root import output_allowed, read_output_root
from osa.data.sip.run import RunOptions, apply_plan_settings, run_plan
from osa.settings.settings import is_hold_model, load_core_config

SCHEMA = "sip_core_lists/1"
REFUSED_KEYS = ("etf_effective", "premium_effective", "employees_effective", "crowdfunding_effective", "macro_record",
                "market_regime", "model_params", "extra")


def _kind(v):
    """the JSON type name (nlohmann's type_name)"""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


# ---- Selection switches (docs/sip_plan.md "Selection switches") ----
# The per-core list settings that are not in etc/sip_gather.json: each default is today's list.
SELECTION_DEFAULTS = {
    "sel_active_stocks": True, "sel_active_by": "avg_volume", "sel_growth_pool": 150,
    "sel_movers": True, "sel_gainers": True, "sel_news": True,
    "sel_picks_owner": True, "sel_picks_news": True, "sel_picks_premarket": True,
    "sel_picks_gap": True, "sel_picks_finviz": True,
    "sel_order": "day_trade_score", "sel_score_floor": True, "sel_points_off": True,
    "sel_price_tier": True, "sel_held_places": True,
    "sel_hv_source": "off", "sel_hv_min_rel": 3, "sel_hv_lookback_days": 20,
    "sel_hv_min_change": 0.0, "sel_hv_max_change": 0.10, "sel_hv_min_price": 0,
    "sel_hv_max_price": 0, "sel_hv_min_dollars": 50000, "sel_hv_max": 10,
    "sel_hv_min_growth": 0, "sel_hv_places": 0,
    "sel_universe": "screener", "sel_hv_x_score": True, "sel_tickers": True}
SELECTION_CHOICES = {
    "sel_active_by": ("avg_volume", "hourly_growth"),
    "sel_order": ("day_trade_score", "hourly_growth", "screen_rank"),
    "sel_hv_source": ("off", "add", "replace"),
    "sel_universe": ("screener", "hourly_volume")}


def _same_kind(a, b):
    """the same JSON kind (an integer and a float are both numbers; a null default takes any value)"""
    return a is None or _kind(a) == _kind(b)


def _name_ok(n):
    return 0 < len(n) <= 64 and all(("a" <= c <= "z") or ("0" <= c <= "9") or c == "_" for c in n)


def _dump(obj):
    """the engine's ordered dump(1): insertion order, one space of indent"""
    return json.dumps(obj, indent=1, ensure_ascii=False)


class CoreListsConfig:
    def __init__(self):
        self.cores = {}   # osa_core -> the keys laid over production's settings record
        self.path = ""    # the file read ("" = none: every core gets production's settings)


class CoreListTarget:
    def __init__(self, osa_core=""):
        self.osa_core = osa_core
        self.cores = []          # the core names (cores/<name>/core.json)
        self.short_side = False  # one of them trades the short list (plan_side short)


def parse_core_lists(obj, base):
    """(CoreListsConfig, "") or (None, why). base: the SIP run settings the keys are checked against."""
    if not isinstance(obj, dict):
        return None, "not a JSON object"
    if obj.get("schema") != SCHEMA:
        return None, 'schema must be "sip_core_lists/1"'
    c = CoreListsConfig()
    for k, v in obj.items():
        if k == "schema":
            continue
        if k in ("_comment", "comment", "note"):
            if not isinstance(v, str):
                return None, k + " must be text"
            continue
        if k != "cores":
            return None, "unknown key " + k
        if not isinstance(v, dict):
            return None, "cores must be an object {osa_core: {settings key: value}}"
        for name, ov in v.items():
            if not _name_ok(name):
                return None, "cores: " + name + " is not an old_osa core name (a-z, 0-9, _)"
            if not isinstance(ov, dict):
                return None, "cores." + name + " must be an object"
            for sk, sv in ov.items():
                w = "cores." + name + "." + sk
                if sk in REFUSED_KEYS:
                    return None, w + ": production's record or model params, not a core's own"
                if sk in SELECTION_DEFAULTS:   # a selection switch (not in etc/sip_gather.json)
                    d = SELECTION_DEFAULTS[sk]
                    if not _same_kind(d, sv):
                        return None, w + ": must be a " + _kind(d)
                    ch = SELECTION_CHOICES.get(sk)
                    if ch and sv not in ch:
                        return None, w + ": not one of its choices"
                    continue
                if not isinstance(base, dict) or sk not in base:
                    return None, w + ": not a SIP run setting (etc/sip_gather.json)"
                if not _same_kind(base[sk], sv):
                    return None, w + ": must be a " + _kind(base[sk]) + " like etc/sip_gather.json's"
            c.cores[name] = ov
    return c, ""


def load_core_lists(prod_data, repo):
    """(CoreListsConfig, "") or (None, why): $OSA_PUBLIC_DATA/etc/sip_core_lists.json, else the repo's, checked
    against etc/sip_gather.json (the data root's, else the repo's). No file: every core gets production's settings."""
    def first(name):
        for root in (prod_data, repo):
            if root and os.path.exists(root + "/etc/" + name):
                return root + "/etc/" + name
        return ""
    p = first("sip_core_lists.json")
    if not p:
        return CoreListsConfig(), ""
    bp = first("sip_gather.json")
    base, why = json_io.read_json(bp) if bp else (None, "none")
    if base is None:
        return None, "the SIP run settings (etc/sip_gather.json): " + why
    if isinstance(base, dict):
        base.pop("_comment", None)
    j, why = json_io.read_json(p)
    if j is None:
        return None, why
    c, why = parse_core_lists(j, base)
    if c is None:
        return None, p + ": " + why
    c.path = p
    return c, ""


def core_list_targets(prod_data):
    """([CoreListTarget], notes) from $OSA_PUBLIC_DATA/cores/*/core.json: enabled, not a hold core, osa_core not
    empty; a refused core.json is skipped with a note. Sorted by osa_core."""
    notes, by = [], {}
    d = os.path.join(prod_data, "cores")
    names = sorted(n for n in (os.listdir(d) if os.path.isdir(d) else [])
                   if os.path.isdir(os.path.join(d, n)) and os.path.exists(os.path.join(d, n, "core.json")))
    for n in names:
        j, e = json_io.read_json(os.path.join(d, n, "core.json"))
        if j is None:
            notes.append(n + ": core.json not read (" + e + "): skipped")
            continue
        cfg, errs = load_core_config(j)
        if cfg is None or errs:
            notes.append(n + ": core.json refused (" + (errs[0] if errs else "?") + "): skipped")
            continue
        if not cfg.enabled or is_hold_model(cfg.model) or not cfg.osa_core:
            continue
        t = by.setdefault(cfg.osa_core, CoreListTarget(cfg.osa_core))
        t.cores.append(n)
        if cfg.trade.plan_side == "short":
            t.short_side = True
    return [by[k] for k in sorted(by)], notes


def overlay_for(cfg, t, run_settings):
    """(the keys laid over production's settings for one target, note)"""
    ov = dict(cfg.cores.get(t.osa_core, {}))
    note = ""
    if t.short_side:
        st = ov["short_top"] if "short_top" in ov else (
            run_settings["short_top"] if isinstance(run_settings, dict) and "short_top" in run_settings else 0)
        if isinstance(st, bool) or not isinstance(st, (int, float)) or st <= 0:
            ov["short_top"] = 10
            note = "short_top 10: a core trades the short list and its settings set none"
    return ov, note


def production_run_complete(run_dir):
    if not os.path.exists(os.path.join(run_dir, "inputs/meta.json")):
        return False
    if os.path.exists(os.path.join(run_dir, "out/lists.json")):   # the older program's driver
        return True
    g, _ = json_io.read_json(os.path.join(run_dir, "gather.json"))
    return isinstance(g, dict) and "error" not in g


def newest_production_inputs(out_root, osa_data):
    """the newest complete production run's inputs folder: the output root's driver folder first, then the stock
    project's (read only); "" when none"""
    for root in (out_root, osa_data):
        if not root:
            continue
        d = os.path.join(root, "var/osa_sip_run_cpp/driver")
        stamps = sorted((s for s in (os.listdir(d) if os.path.isdir(d) else []) if os.path.isdir(os.path.join(d, s))),
                        reverse=True)
        for s in stamps:
            if production_run_complete(os.path.join(d, s)):
                return os.path.join(d, s, "inputs")
    return ""


class CoreListResult:
    def __init__(self):
        self.osa_core = self.data_root = self.note = ""
        self.overlay = {}
        self.run = None


def _run_settings(inputs):
    meta, _ = json_io.read_json(inputs + "/meta.json")
    st = meta.get("settings") if isinstance(meta, dict) else None
    return st if isinstance(st, dict) else {}


def run_core_lists(inputs, out_root, targets, config, legacy_columns=True, now_utc=0):
    """one plan run per target on the shared inputs (no fetch), each into its own root: the CSV files and the site
    pages; no charts, no gainers file (production's)"""
    out = []
    rs = _run_settings(inputs)
    for t in targets:
        r = CoreListResult()
        r.osa_core = t.osa_core
        r.data_root = out_root + "/cores/" + t.osa_core
        r.overlay, r.note = overlay_for(config, t, rs)
        ro = RunOptions(inputs=inputs, data_root=r.data_root, legacy_columns=legacy_columns, now_utc=now_utc,
                        charts=False, gainers=False, settings_overlay=r.overlay)
        r.run = run_plan(ro)
        out.append(r)
    return out


# 12/24: the hourly volume core scored nothing in its runs of 04:00-04:30 (rc 4, "no stock was scored"): its first hour
# of volume is not in yet. A core's rc 4 is "waiting for the first picks" (its old lists stay, the job does not fail)
# until it lasts NO_SCORE_FAIL_RUNS production runs in a row (an hour at one run each 5 minutes): then it is an outage,
# the core's row says FAIL and the job exits 1
NO_SCORE_FAIL_RUNS = 12


class NoScoreStep:
    def __init__(self):
        self.runs = 0       # the no-score runs in a row, this one included (0: it scored)
        self.fail = False
        self.text = ""      # "" when it scored


def no_score_step(rc, runs_before):
    s = NoScoreStep()
    if rc != 4:
        return s
    s.runs = max(0, runs_before) + 1
    s.fail = s.runs >= NO_SCORE_FAIL_RUNS
    if s.fail:
        s.text = "no stock scored %d production runs in a row (an outage): FAIL" % s.runs
    else:
        s.text = ("waiting for the first picks: no stock scored yet (%d run%s in a row, a FAIL at %d; the old lists "
                  "stay)" % (s.runs, "s" if s.runs > 1 else "", NO_SCORE_FAIL_RUNS))
    return s


def _usage():
    sys.stderr.write("usage: osa_services sip cores [--inputs DIR | --latest] [--data DIR] [--force] [--dry-run] "
                     "[--now UTC_SECONDS]\n"
                     "       each core's own SIP lists from one production run (docs/sip_plan.md \"Each core's own "
                     "lists\")\n")
    return 64


def _err(text):
    sys.stderr.write("osa_services sip cores: " + text + "\n")


def main(args, repo, out=None):
    """`osa_services sip cores`: 0 done or nothing to do, 1 a core's run failed, 2 refused, 64 usage"""
    out = out or sys.stdout
    opt = {}
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--latest", "--force", "--dry-run"):
            opt[a] = "1"
        elif a in ("--inputs", "--data", "--now") and i + 1 < len(args):
            i += 1
            opt[a] = args[i]
        else:
            return _usage()
        i += 1
    prod_root = json_io.data_root()
    osa, home = os.environ.get("OSA_PUBLIC_OSA_DATA", ""), os.environ.get("HOME", "")
    if not prod_root:
        _err("$OSA_PUBLIC_DATA is not set (the twin never guesses its data root)")
        return 2
    out_root = opt["--data"] if "--data" in opt else read_output_root(prod_root).root
    if not output_allowed(prod_root, out_root, osa) or (home and not output_allowed(prod_root, out_root, home + "/osa_data")):
        _err("refused: " + out_root + " is the stock project's data root (the twin writes staging until a root is "
             "handed over)")
        return 2
    if "--inputs" in opt:
        inputs = opt["--inputs"]
    elif "--latest" in opt:
        inputs = newest_production_inputs(out_root, osa)
    else:
        return _usage()
    targets, notes = core_list_targets(prod_root)
    config, why = load_core_lists(prod_root, repo)
    if config is None:
        _err(why + " (nothing written)")
        return 2
    po = RunOptions()   # etc/sip_plan.json, as the production run
    why = apply_plan_settings(po, prod_root, repo)
    if why:
        _err(why + " (nothing written)")
        return 2
    now_utc = 0
    if "--now" in opt:
        try:
            now_utc = int(opt["--now"])
        except ValueError:
            now_utc = 0
    rep = {"inputs": inputs, "out_root": out_root, "config": config.path or "none", "provider_calls": 0,
           "notes": notes, "targets": [{"osa_core": t.osa_core, "cores": t.cores, "short_side": t.short_side}
                                       for t in targets]}
    if not inputs:   # no production run yet: nothing to do (not a failure)
        rep["skipped"] = ("no complete production run under " + out_root + "/var/osa_sip_run_cpp/driver" +
                          (" or the stock project's" if osa else ""))
        out.write(_dump(rep) + "\n")
        return 0
    state_path = prod_root + "/var/sip/core_lists/state.json"
    state, _ = json_io.read_json(state_path)
    if not isinstance(state, dict):
        state = {}
    if "--latest" in opt and "--force" not in opt and state.get("inputs", "") == inputs:
        rep["skipped"] = "this production run's lists are done (" + str(state.get("at", "?")) + ")"
        out.write(_dump(rep) + "\n")
        return 0
    if "--dry-run" in opt:
        rs = _run_settings(inputs)
        rep["dry_run"] = True
        rep["overlays"] = {t.osa_core: overlay_for(config, t, rs)[0] for t in targets}
        out.write(_dump(rep) + "\n")
        return 0
    rc, cores = 0, {}
    before = state.get("cores") if isinstance(state.get("cores"), dict) else {}
    for r in run_core_lists(inputs, out_root, targets, config, po.legacy_columns, now_utc):
        c = {"rc": r.run.rc, "data": r.data_root, "own_settings": r.overlay, "day_picks": r.run.day_picks,
             "session_picks": r.run.session_picks, "short_picks": r.run.short_picks,
             "shorts_written": r.run.shorts_written, "phase": r.run.phase}
        if r.note:
            c["note"] = r.note
        if r.run.error:
            c["error"] = r.run.error
        if r.run.rc not in (0, 4):   # 4: nothing scored (the old lists stay), as production's run
            rc = 1
        # 12/24: a run that scored nothing waits for the first picks; the same for NO_SCORE_FAIL_RUNS runs is a FAIL
        b = before.get(r.osa_core)
        prev = b.get("no_score_runs") if isinstance(b, dict) else 0
        prev = prev if isinstance(prev, int) and not isinstance(prev, bool) else 0
        ns = no_score_step(r.run.rc, prev)
        if ns.runs > 0:
            c["no_score_runs"] = ns.runs
            if ns.fail:
                c["error"] = r.run.error + "; " + ns.text
                rc = 1
            else:
                c.pop("error", None)
                c["waiting"] = ns.text
        cores[r.osa_core] = c
    rep["cores"] = cores
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    st = {"schema": "sip_core_lists_state/1", "inputs": inputs, "at": at, "rc": rc, "cores": cores}
    ok, why = json_io.atomic_write(state_path, _dump(st) + "\n")
    if not ok:
        _err("cannot write " + state_path)
    out.write(_dump(rep) + "\n")
    return rc
