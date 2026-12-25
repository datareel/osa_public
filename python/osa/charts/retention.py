# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""retention: the SIP chart settings ($OSA_PUBLIC_DATA/etc/charts.json) and the retention rule that keeps the
website's chart folders small. Two folders under a data root, nothing else:

  screeners/sip/reports/archive/charts   the dated copies <name>_<YYYYMMDD>_<HHMMSS>.svg: removed when the date in
                                         the name is more than retention_days days before today (US Eastern)
  screeners/sip/reports/charts           the per-ticker charts (redrawn each run, one set a ticker): removed when not
                                         redrawn for retention_days days (file time), i.e. a ticker that left the lists

Only regular *.svg files (the twin's charts) and *.png files (the engine's) whose names are chart names
([A-Za-z0-9_.-]) are touched; links, folders and any other file
are left alone. A chart folder that is a link, or that resolves outside the data root, refuses the run."""
import os
import re
import stat

from osa.calendar import market as cal
from osa.core import json_io


class ChartsConfig:
    def __init__(self):
        self.retention_days = 7      # 1..90
        self.archive_copies = True
        self.plan_charts = True
        self.dpi = 110.0             # 72..220


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


KNOWN = ("retention_days", "archive_copies", "plan_charts", "dpi", "comment")


def parse_charts_config(obj):
    """(ChartsConfig, "") or (None, why): unknown keys, wrong kinds and out-of-range values are refused"""
    if not isinstance(obj, dict):
        return None, "charts config: not a JSON object"
    c = ChartsConfig()
    for k in sorted(obj):
        if k not in KNOWN:
            return None, "charts config: unknown key '" + k + "'"
    if "retention_days" in obj:
        v = obj["retention_days"]
        if not _is_int(v):
            return None, "charts config: retention_days must be a whole number"
        c.retention_days = v
        if v < 1 or v > 90:
            return None, "charts config: retention_days must be 1..90"
    for k in ("archive_copies", "plan_charts"):
        if k in obj:
            if not isinstance(obj[k], bool):
                return None, "charts config: " + k + " must be true or false"
            setattr(c, k, obj[k])
    if "dpi" in obj:
        if not _is_num(obj["dpi"]):
            return None, "charts config: dpi must be a number"
        c.dpi = float(obj["dpi"])
        if not (72 <= c.dpi <= 220):
            return None, "charts config: dpi must be 72..220"
    if "comment" in obj and not isinstance(obj["comment"], str):
        return None, "charts config: comment must be text"
    return c, ""


def load_charts_config(prod_data):
    """$prod_data/etc/charts.json, read at every run; a missing file = the defaults. (ChartsConfig, "") or (None, why)"""
    p = (prod_data or "") + "/etc/charts.json"
    if not prod_data or not os.path.exists(p):
        return ChartsConfig(), ""
    j, e = json_io.read_json(p)
    if j is None:
        return None, "charts config: " + p + ": " + (e or "not JSON")
    return parse_charts_config(j)


class PruneResult:
    def __init__(self):
        self.ok = False
        self.error = ""        # why nothing was removed (ok False)
        self.removed = []      # relative to the data root (or the ones a dry run would remove)
        self.bytes = 0
        self.kept = 0


def _folder_check(root, d):
    """a real folder (not a link) at or below root: "" = fine, else why not"""
    if not os.path.lexists(d):
        return ""
    if os.path.islink(d):
        return d + " is a link"
    if not os.path.isdir(d):
        return d + " is not a folder"
    r, dd = os.path.realpath(root), os.path.realpath(d)
    if os.path.commonpath([r, dd]) != r:
        return d + " resolves outside the data root"
    walk = root
    for part in os.path.relpath(d, root).split(os.sep):
        walk = os.path.join(walk, part)
        if os.path.islink(walk):
            return walk + " is a link"
    return ""


CHART_NAME = re.compile(r"[A-Za-z0-9_.\-]+\.(?:png|svg)", re.A)
DATED = re.compile(r".*_(\d{4})(\d{2})(\d{2})_\d{6}\.(?:png|svg)", re.A)


def prune_charts(data_root, days, now, dry_run):
    """remove the chart files older than `days` under data_root's two chart folders; now = epoch seconds"""
    r = PruneResult()
    if not data_root or data_root == "/":
        r.error = "no data root"
        return r
    if days < 1:
        r.error = "days must be 1 or more"
        return r
    root = os.path.normpath(os.path.abspath(data_root))
    if not os.path.isdir(root):
        r.error = data_root + " is not a folder"
        return r
    live = os.path.join(root, "screeners/sip/reports/charts")
    arc = os.path.join(root, "screeners/sip/reports/archive/charts")
    for d in (live, arc):
        why = _folder_check(root, d)
        if why:
            r.error = "refused: " + why
            return r
    today = cal.days_from_civil(cal.to_et(now).date)
    cutoff_day = today - days
    cutoff_time = now - days * 86400
    victims = []
    for d in (live, arc):
        if not os.path.exists(d):
            continue
        for name in os.listdir(d):
            p = os.path.join(d, name)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode) or not CHART_NAME.fullmatch(name):
                continue
            m = DATED.fullmatch(name) if d == arc else None
            if m:
                old = cal.days_from_civil(cal.Date(int(m.group(1)), int(m.group(2)), int(m.group(3)))) < cutoff_day
            else:
                old = int(st.st_mtime) < cutoff_time
            if old:
                victims.append((os.path.relpath(p, root), p, st.st_size))
            else:
                r.kept += 1
    victims.sort()
    for rel, p, size in victims:
        if not dry_run:
            try:
                os.remove(p)
            except OSError:
                r.kept += 1
                continue
        r.removed.append(rel)
        r.bytes += size
    r.ok = True
    return r
