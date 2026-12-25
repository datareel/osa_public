# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""service: build one list file (docs/lists.md). Reads the shared data read-only, writes only under the twin's data
folder: the list file into the staging root (<data>/staging/osa_data/var/osa_sip_run_cpp/<file>, the same path
relative to the data root as the engine), the inputs a fetcher answered into <data>/lists/inputs/<day>/ and a status
file per list into <data>/lists/status/<list>.json.

The twin makes no network call: the bars come from a saved file (--bars) or a folder of saved answers (--answers).
"""
import json
import os
from dataclasses import dataclass, field

from osa.calendar import market as cal
from osa.core import json_io
from osa.data import provider_chain
from osa.data.lists.asset_names import names_file_text, names_from_assets, read_names_file
from osa.data.lists.common import bars_from_lines, bars_to_lines, generated_iso, newest_profile_table, \
    read_profile_table
from osa.data.lists.config import load_lists_config
from osa.data.lists.etf import EtfInputs, build_etf_doc, etf_file_text, etf_metrics, load_overrides
from osa.data.lists.premium import PremiumInputs, build_premium_doc, period_first_day, premium_candidates, \
    premium_file_text, premium_metrics, read_universe, universe_age_days
from osa.data.lists.sources import fetch_asset_names, fetch_daily_bars

LIST_NAMES = ("etf", "premium", "asset_names")
_FILES = {"etf": "etf_effective.json", "premium": "premium_effective.json", "asset_names": "asset_names.json"}


def osa_owns_feeds(prod_data):
    """The feeds-owner guard (one poller per provider). (owns, why)."""
    o = provider_chain.read_feeds_owner(prod_data)
    path = prod_data + "/etc/feeds_owner.json"
    if not o.osa():
        return False, "%s (%s%s%s)" % (provider_chain.FEEDS_HELD, path, "" if o.from_file else " missing: the default",
                                       "; " + o.error if o.error else "")
    return True, "osa_prod owns the feeds (" + path + ")"


def list_names():
    return list(LIST_NAMES)


def list_file(name):
    return _FILES.get(name, "")


def job_name(name):
    return "lists_" + name


def staging_file(staging, name):
    return staging + "/var/osa_sip_run_cpp/" + list_file(name)


def status_path(prod_data, name):
    return prod_data + "/lists/status/" + name + ".json"


@dataclass
class RunOptions:
    prod_data: str = ""
    osa_data: str = ""
    staging: str = ""
    repo: str = ""
    bars_file: str = ""      # saved daily bars (feed lines)
    fetcher: object = None   # saved answers (DirFetcher); None: no fetch
    no_fetch_why: str = ""   # why there is no fetcher (shown when one is needed)
    now: int = 0
    now_epoch: float = 0.0


@dataclass
class RunResult:
    rc: int = 0              # 0 written, 1 failed (nothing written), 2 refused (no inputs / market hours), 64 unknown
    message: str = ""
    path: str = ""
    selected: list = field(default_factory=list)


def _save_status(o, name, r, source):
    p = status_path(o.prod_data, name)
    st, _ = json_io.read_json(p)
    if not isinstance(st, dict):
        st = {}
    st["list"] = name
    st["file"] = staging_file(o.staging, name)
    st["last_try"] = cal.et_iso(o.now)
    st["last_rc"] = r.rc
    st["last_message"] = r.message
    if r.rc == 0:
        st["last_success"] = cal.et_iso(o.now)
        st["failures_in_row"] = 0
        st.pop("last_error", None)   # A242: a success shows no stale error (last_message is this run's)
        st["last_source"] = source
        st["selected"] = list(r.selected)
    else:
        f = st.get("failures_in_row", 0)
        st["failures_in_row"] = (f if isinstance(f, int) and not isinstance(f, bool) else 0) + 1
        st["last_error"] = r.message
    json_io.atomic_write(p, json_io.dump1(st) + "\n")


def _daily_bars(o, cfg, name, symbols, sessions):
    """The daily bars: a saved file, or one round of saved answers (kept under lists/inputs/<day>/ so the day can be
    replayed). (bars, source, None) or (None, "", RunResult)."""
    if o.bars_file:
        text = json_io.read_text(o.bars_file)
        if text is None:
            return None, "", RunResult(1, "cannot read " + o.bars_file)
        return bars_from_lines(text), "file " + os.path.basename(o.bars_file), None
    if o.fetcher is None:
        return None, "", RunResult(2, "no bars: give --bars FILE or --answers DIR; " + o.no_fetch_why)
    if cal.session_at(o.now) == cal.Session.Regular:
        return None, "", RunResult(2, "refusing a fetch in the regular session")
    today = cal.iso(cal.to_et(o.now).date)
    f = fetch_daily_bars(o.fetcher, symbols, period_first_day(today, sessions), cfg.alpaca_key_record)
    if not f.bars:   # nothing answered: nothing is written
        return None, "", RunResult(1, "daily bars: " + (f.error or "no answer"))
    source = "alpaca daily bars" + (" (%d without bars)" % len(f.missing) if f.missing else "")
    json_io.atomic_write(o.prod_data + "/lists/inputs/" + today + "/" + name + "_bars.jsonl", bars_to_lines(f.bars))
    return f.bars, source, None


def _write_file(o, name, text, r):
    path = staging_file(o.staging, name)
    ok, why = json_io.atomic_write(path, text)
    if not ok:
        r.rc, r.message = 1, "cannot write " + path + ": " + why
        return False
    r.path = path
    return True


def _build_etf(o, cfg):
    bars, source, bad = _daily_bars(o, cfg, "etf", cfg.etf_pool_3x, cfg.etf_norm_lookback + 10)
    if bad:
        return bad, source
    r = RunResult()
    inp = EtfInputs()
    for t in cfg.etf_pool_3x:
        if t in bars:
            inp.metrics[t] = etf_metrics(bars[t], cfg.etf_lookback, cfg.etf_norm_lookback)
    for k, v in read_profile_table(newest_profile_table(o.osa_data)).items():
        inp.names[k] = v.company
    inp.overrides = load_overrides(o.repo + "/etc/lists/etf_leverage_overrides.json")
    inp.generated = generated_iso(o.now)
    inp.generated_epoch = o.now_epoch
    inp.source = source
    doc = build_etf_doc(cfg, inp)
    if not _write_file(o, "etf", etf_file_text(doc), r):
        return r, source
    r.selected = list(doc["selected"])
    r.message = "ETF list: %d selected -> %s" % (len(r.selected), r.path)
    return r, source


def _build_premium(o, cfg):
    u = read_universe(o.osa_data)
    inp = PremiumInputs()
    inp.candidates = premium_candidates(cfg, u, read_profile_table(newest_profile_table(o.osa_data)))
    syms = [c.ticker for c in inp.candidates]
    bars, source, bad = _daily_bars(o, cfg, "premium", syms, max(cfg.premium_atr_days, cfg.premium_volume_days) + 10)
    if bad:
        return bad, source
    r = RunResult()
    for t in syms:
        if t in bars:
            inp.metrics[t] = premium_metrics(bars[t], cfg.premium_atr_days, cfg.premium_volume_days)
    inp.generated = generated_iso(o.now)
    inp.generated_epoch = o.now_epoch
    inp.source = source
    inp.snapshot = u.snapshot
    doc = build_premium_doc(cfg, inp)
    if not _write_file(o, "premium", premium_file_text(doc), r):
        return r, source
    r.selected = list(doc["selected"])
    r.message = "premium list: %d selected -> %s" % (len(r.selected), r.path)
    # A438: a long weekend is 4 days; an older run (or none) means the SIP runs are not found: written, but a failure
    age = universe_age_days(u, inp.generated[:10])
    if age < 0 or age > 5:
        r.rc = 1
        r.message += ("; no finished SIP run was found, only the seeds were read" if age < 0 else
                      "; the newest finished SIP run is %d days old (%s)" % (age, u.snapshot))
    return r, source


def _build_asset_names(o, cfg):
    names = {}
    if o.fetcher is not None:
        f = fetch_asset_names(o.fetcher, cfg.alpaca_key_record, cfg.asset_names_min)
        source = f.source
        if f.ok:
            names = f.names
    else:
        source = o.no_fetch_why
    if not names:   # the gainers scan's asset day cache over the last file
        cached = {}
        text = json_io.read_text(o.osa_data + "/var/osa_sip/cache/alpaca_assets.json")
        if text is not None:
            try:
                cached = names_from_assets(json.loads(text), True)
            except ValueError:
                cached = {}
        if not cached:
            return RunResult(2, "asset names: no source answered (" + source +
                             ") and no asset day cache; the file is left as it is"), source
        names = read_names_file(staging_file(o.staging, "asset_names"))
        names.update(cached)
        names = dict(sorted(names.items()))
        source = "fallback: var/osa_sip/cache/alpaca_assets.json (%d) over the old file" % len(cached)
    r = RunResult()
    if not _write_file(o, "asset_names", names_file_text(names), r):
        return r, source
    r.message = "asset names: %d names from %s -> %s" % (len(names), source, r.path)
    return r, source


def build_list(name, o):
    cfg, why = load_lists_config(o.prod_data)
    source = ""
    if cfg is None:
        r = RunResult(1, why)
    elif name == "etf":
        r, source = _build_etf(o, cfg)
    elif name == "premium":
        r, source = _build_premium(o, cfg)
    elif name == "asset_names":
        r, source = _build_asset_names(o, cfg)
    else:
        return RunResult(64, "unknown list " + name)
    _save_status(o, name, r, source)
    return r
