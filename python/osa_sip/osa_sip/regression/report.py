# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The "what we need to do better" report of each regression model: the findings (worst first) and the
corrections in effect, as JSON and an HTML page in $OSA_DATA/proc/admin/osa_regression/ (uploaded with
the admin pages by osa_admin_upload.sh, never public).
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path

SEVERITY = {'high': 0, 'medium': 1, 'low': 2, 'info': 3}
TITLES = {'sip': 'SIP regression', 'sip_trader': 'SIP trader regression'}


def report_dir(data_dir) -> Path:
    return Path(data_dir) / 'proc' / 'admin' / 'osa_regression'


def _fmt(v) -> str:
    if v is None:
        return '-'
    if isinstance(v, float):
        return f"{v:.3f}".rstrip('0').rstrip('.') if abs(v) < 100 else f"{v:.0f}"
    return str(v)


def _table(rows: list[dict], cols: list[str]) -> str:
    head = ''.join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = ''.join('<tr>' + ''.join(f"<td>{html.escape(_fmt(r.get(c)))}</td>" for c in cols) + '</tr>' for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def render(model: str, doc: dict, applied: str) -> str:
    finds = sorted(doc.get('findings') or [], key=lambda f: SEVERITY.get(f.get('severity'), 9))
    items = ''.join(f"<li class='{html.escape(f['severity'])}'><b>{html.escape(f['severity'])}</b> "
                    f"{html.escape(f['area'])}: {html.escape(f['text'])}</li>" for f in finds) or '<li>Nothing yet.</li>'
    parts = [f"<h1>{TITLES.get(model, model)}</h1>",
             f"<p>Fit {html.escape(str(doc.get('generated')))} on {html.escape(str(doc.get('host', '')))}. "
             f"{html.escape(applied)}</p>", "<h2>What we need to do better</h2>", f"<ul>{items}</ul>",
             "<h2>Corrections in effect</h2>"]
    if model == 'sip':
        rows = [{'session': p, **{k: v for k, v in f.items() if not isinstance(v, dict)}}
                for p, f in (doc.get('phases') or {}).items()]
        parts.append(_table(rows, ['session', 'n_picks', 'n_entered', 'win_rate', 'promised_win_rate', 'avg_net_pct',
                                   'score_offset', 'no_entry_rate', 'dip_factor', 't1_rate', 'target_factor',
                                   'stop_rate', 'stop_factor']))
        feats = [{'feature': n, **f} for n, f in ((doc.get('phases') or {}).get('regular', {}).get('features') or {}).items()]
        if feats:
            parts += ["<h3>Day list feature corrections</h3>", _table(feats, ['feature', 'mean', 'sd', 'coef', 'points_per_sd'])]
    else:
        rows = []
        for api, modes in (doc.get('apis') or {}).items():
            for mode, m in modes.items():
                for phase, p in (m.get('phases') or {}).items():
                    rows.append({'api': api, 'mode': mode, 'active': m.get('active'), 'session': phase, **p})
        parts.append(_table(rows, ['api', 'mode', 'active', 'session', 'attempts', 'fill_rate', 'missed_winner_rate',
                                   'trades', 'win_rate', 'avg_net_pct', 'entry_offset_pct', 'size_factor', 'floor_raise']))
    style = ("body{font-family:sans-serif;margin:16px;max-width:1100px}table{border-collapse:collapse;font-size:13px}"
             "td,th{border:1px solid #ccc;padding:3px 6px;text-align:right}th{background:#eee}"
             "li.high b{color:#b00}li.medium b{color:#a60}li.low b{color:#070}li.info b{color:#555}")
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{TITLES.get(model, model)}</title>"
            f"<style>{style}</style></head><body>{''.join(parts)}</body></html>\n")


def write(data_dir, model: str, doc: dict, applied: str) -> Path:
    out = report_dir(data_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in ((f"{model}_regression.json", json.dumps(doc, indent=1, sort_keys=True, default=str)),
                       (f"{model}_regression.html", render(model, doc, applied))):
        tmp = out / f".{name}.{os.getpid()}.tmp"
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, out / name)
    return out / f"{model}_regression.html"
