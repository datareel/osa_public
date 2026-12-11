# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Number of employees as evidence (design rule 2026-11-14: "A real company has 100s or 1000s of employees. The 3 people
working in a research lab is a clear sign the stock will just keep raising money and never bring a product to
market"; "this can apply to other sectors as well but you see mostly in bio tech and pharma"). EVIDENCE ONLY: no
list, gate, size or exit reads these fields; they are columns on the internal SIP rows, fields on the trader's
entry_levels ledger line and features / labels for similar setups (the learning database shows what they mean).

Where the counts come from (no network call in the SIP run or the trader cycle: files only):

    1. the nightly facts cache  $OSA_DATA/news/facts/facts.json (osa_news facts: its Yahoo profile read, which now
                                keeps fullTimeEmployees as 'employees'; FAM's Employees on the FAM path)
    2. the SIP run's Yahoo profile disk cache  $OSA_DATA/var/osa_sip/cache/info/<SYM>.pkl (proc/ before 11/02n):
                                info['fullTimeEmployees'] of the day it was fetched
    The newest of the two wins per symbol. Finviz Elite: the profile export's column list (client.COLUMN_CODES) has
    no Employees column, so it is not a source (yet: a 'finviz' source slots in here when it is added).

A count is a positive whole number; missing, 0, negative or unreadable = unknown (None), never 0.

The flags (one setting, tiny_staff_max_employees, default 50, used for both):
    tiny_staff  employees < tiny_staff_max_employees, any sector; None when the count is unknown
    tiny_lab    tiny_staff AND Sector Healthcare AND Industry Biotechnology / Drug Manufacturers* /
                Pharmaceutical*; None when the count is unknown, False for a known count otherwise

The run reads the table once (ensure_record: settings.employees_effective, recorded with the run's settings, so the
C++ run reads the same numbers from meta.json and a replay sees what the run saw). Columns on every SIP row when
the record has any symbol: Employees, Employees_Source, Employees_As_Of, Tiny_Staff, Tiny_Lab (internal: dropped from
the public files, storage.public_frame / sip_run_csv.h public_table).

    python3 -m osa_sip.employees show SYM [SYM ...]      what the run would record (files only)
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import pickle
import time
from pathlib import Path

log = logging.getLogger('osa_sip.employees')

DEFAULT_MAX = 50
COLUMNS = ('Employees', 'Employees_Source', 'Employees_As_Of', 'Tiny_Staff', 'Tiny_Lab')
INTERNAL_COLUMNS = frozenset(COLUMNS)          # never in a public file
LAB_SECTORS = ('healthcare',)
LAB_INDUSTRY_PREFIXES = ('biotechnology', 'drug manufacturers', 'pharmaceutical')
# employees bands (the similar-setups feature and the plain-words line); the upper bound is exclusive
BANDS = ((10, 'under 10'), (50, '10-49'), (100, '50-99'), (500, '100-499'), (1000, '500-999'))


# ------------------------------------------------------------------ the rules
def count(value) -> int | None:
    """A positive whole employee count, else None (missing, 0, negative, NaN, text)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(str(value).replace(',', '').strip())
    except ValueError:
        return None
    if not math.isfinite(f) or f <= 0:
        return None
    return int(round(f))


def max_of(settings=None) -> int:
    """tiny_staff_max_employees: a number (as the C++ run reads it), else DEFAULT_MAX."""
    v = settings.get('tiny_staff_max_employees') if isinstance(settings, dict) else \
        getattr(settings, 'tiny_staff_max_employees', None)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return DEFAULT_MAX
    return int(v)


def is_lab(sector, industry) -> bool:
    """Healthcare and Biotechnology / Drug Manufacturers* / Pharmaceutical* (Yahoo's and Finviz's names)."""
    s = str(sector or '').strip().lower()
    i = str(industry or '').strip().lower()
    return s in LAB_SECTORS and i.startswith(LAB_INDUSTRY_PREFIXES)


def tiny_staff(employees, max_employees: int = DEFAULT_MAX):
    n = count(employees)
    return None if n is None else n < int(max_employees)


def tiny_lab(sector, industry, employees, max_employees: int = DEFAULT_MAX):
    t = tiny_staff(employees, max_employees)
    return None if t is None else bool(t and is_lab(sector, industry))


def band(employees) -> str:
    n = count(employees)
    if n is None:
        return 'unknown'
    for upper, name in BANDS:
        if n < upper:
            return name
    return '1000+'


# ------------------------------------------------------------------ the files
def _ts_date(ts) -> str:
    try:
        return datetime.datetime.fromtimestamp(float(ts)).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ''


def facts_entries(data) -> dict:
    """{SYM: (employees, source, as_of, ts)} from the nightly facts cache."""
    out = {}
    try:
        with open(Path(data) / 'news' / 'facts' / 'facts.json', encoding='utf-8') as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return out
    symbols = (doc or {}).get('symbols') if isinstance(doc, dict) else None
    for sym, rec in (symbols.items() if isinstance(symbols, dict) else ()):
        try:                    # one bad row (a text _as_of, ...) is a miss, never the whole record
            if not isinstance(rec, dict):
                continue
            n = count(rec.get('employees'))
            if n is not None:   # the count's own date and source (facts.py), else the row's
                ts = float(rec.get('employees_as_of') or rec.get('_as_of') or 0)
                src = rec.get('employees_from') or rec.get('_from') or 'yahoo'
                out[str(sym).upper()] = (n, f"facts_{src}", _ts_date(ts), ts)
        except (TypeError, ValueError, OverflowError):
            continue
    return out


def info_cache_dirs(data) -> list:
    data = Path(data)
    return [d for d in (data / 'var' / 'osa_sip' / 'cache' / 'info', data / 'proc' / 'osa_sip' / 'cache' / 'info')
            if d.is_dir()]


def info_cache_entries(data) -> dict:
    """{SYM: (employees, 'yahoo_info_cache', as_of, ts)} from the SIP run's Yahoo profile disk cache (the newest
    file per symbol across var/ and the old proc/ tree)."""
    out = {}
    for d in info_cache_dirs(data):
        for p in d.glob('*.pkl'):
            try:
                with open(p, 'rb') as f:
                    doc = pickle.load(f)
                value = doc.get('value') or {}
                ts = float(doc.get('fetched') or 0)
            except Exception:       # noqa: BLE001 - a broken cache file is a miss
                continue
            n = count(value.get('fullTimeEmployees')) if isinstance(value, dict) else None
            sym = str(doc.get('symbol') or p.stem).upper()
            if n is not None and (sym not in out or ts > out[sym][3]):
                out[sym] = (n, 'yahoo_info_cache', _ts_date(ts), ts)
    return out


def load_table(data) -> dict:
    """{SYM: [employees, source, as_of]}: the newest known count per symbol from the files above."""
    best = {}
    for entries in (facts_entries(data), info_cache_entries(data)):
        for sym, e in entries.items():
            if sym not in best or e[3] > best[sym][3]:
                best[sym] = e
    return {s: [e[0], e[1], e[2]] for s, e in sorted(best.items())}


def read_record(data, now=None) -> dict:
    t0 = time.monotonic()
    symbols = load_table(data)
    return {'generated': (now or datetime.datetime.now()).isoformat(timespec='seconds'), 'symbols': symbols,
            'seconds': round(time.monotonic() - t0, 3)}


def restrict(settings, symbols) -> None:
    """pipeline.run, once the run's symbols are known: keep only their counts in settings.employees_effective (the
    record goes into every run's settings, snapshot and meta.json: the run's names, not the whole cache)."""
    rec = getattr(settings, 'employees_effective', None)
    if not isinstance(rec, dict) or not isinstance(rec.get('symbols'), dict):
        return
    want = {str(x).upper() for x in symbols or () if x}
    rec['symbols'] = {k: v for k, v in rec['symbols'].items() if k in want}
    rec['restricted'] = len(want)


def ensure_record(settings, data, now=None) -> None:
    """pipeline.run (a real run): settings.employees_effective, once. Never raises: no record = no columns."""
    if getattr(settings, 'employees_effective', None) is not None:
        return
    try:
        rec = read_record(data, now)
    except Exception as error:          # noqa: BLE001 - evidence only, never stops a run
        log.warning("employees: not read (%s)", error)
        return
    settings.employees_effective = rec if rec['symbols'] else None
    log.info("employees: %d symbols with a count (%.2f s, files only)", len(rec['symbols']), rec['seconds'])


# ------------------------------------------------------------------ the row fields
def _strict_count(v) -> int | None:
    """A record's count: a positive finite JSON number only (what the C++ run reads), else None."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return count(v)


def entry_of(record, symbol):
    """(employees, source, as_of) or (None, '', ''). A malformed entry (not a list, a text count, ...) is unknown,
    the same as the C++ run reads it (sip_run_score.h employee_columns)."""
    syms = record.get('symbols') if isinstance(record, dict) else None
    e = syms.get(str(symbol or '').upper()) if isinstance(syms, dict) else None
    if not isinstance(e, (list, tuple)) or not e:
        return None, '', ''
    src = e[1] if len(e) > 1 and isinstance(e[1], str) else ''
    as_of = e[2] if len(e) > 2 and isinstance(e[2], str) else ''
    return _strict_count(e[0]), src, as_of


def row_columns(symbol, sector, industry, record, max_employees: int = DEFAULT_MAX) -> dict:
    """The five columns of one SIP row (column order = COLUMNS)."""
    n, src, as_of = entry_of(record, symbol)
    return {'Employees': n, 'Employees_Source': src, 'Employees_As_Of': as_of,
            'Tiny_Staff': tiny_staff(n, max_employees), 'Tiny_Lab': tiny_lab(sector, industry, n, max_employees)}


def add_columns(row: dict, settings) -> dict:
    """pipeline._finish_row: the columns when the run has a record (else the row is unchanged)."""
    rec = getattr(settings, 'employees_effective', None)
    if isinstance(rec, dict) and rec:          # as the C++ run: a non-empty object, else no columns
        try:
            cols = row_columns(row.get('Ticker'), row.get('Sector'), row.get('Industry'), rec, max_of(settings))
        except Exception as error:      # noqa: BLE001 - evidence only: this symbol unknown, the row is kept
            log.warning("employees: %s unknown (%s)", row.get('Ticker'), error)
            cols = {'Employees': None, 'Employees_Source': '', 'Employees_As_Of': '', 'Tiny_Staff': None,
                    'Tiny_Lab': None}
        row.update(cols)
    return row


def flag(value):
    """A Tiny_Staff / Tiny_Lab cell as read back from a list CSV: True / False, else None (blank, NaN, text)."""
    if isinstance(value, bool):
        return value
    try:
        import numpy as np
        if isinstance(value, np.bool_):
            return bool(value)
    except ImportError:         # pragma: no cover
        pass
    s = str(value).strip().lower() if value is not None else ''
    return True if s == 'true' else False if s == 'false' else None


def ledger_fields(row: dict, ticker: str = '', record=None, max_employees: int = DEFAULT_MAX) -> dict:
    """The trader's entry_levels fields: employees, employees_source, tiny_staff, tiny_lab. A row with the Employees
    columns (the SIP run's list) is taken as written (the run's threshold); else the record (files only) with
    max_employees. Unknown: employees None, the flags None."""
    row = row or {}
    if 'Employees' in row or 'Tiny_Staff' in row:
        n = count(row.get('Employees'))
        return {'employees': n, 'employees_source': str(row.get('Employees_Source') or '') if n is not None else '',
                'tiny_staff': flag(row.get('Tiny_Staff')) if n is not None else None,
                'tiny_lab': flag(row.get('Tiny_Lab')) if n is not None else None}
    n, src, _ = entry_of(record, ticker or row.get('Ticker'))
    return {'employees': n, 'employees_source': src if n is not None else '',
            'tiny_staff': tiny_staff(n, max_employees),
            'tiny_lab': tiny_lab(row.get('Sector'), row.get('Industry'), n, max_employees)}


# ------------------------------------------------------------------ similar setups (python/osa_sip/osa_sip/similar.py)
def similar_features(employees, sector='', industry='', max_employees: int = DEFAULT_MAX) -> dict:
    """The similar-setups features ('cat' features: equal or not): employees_band (band()), tiny_staff, tiny_lab.
    An unknown count leaves all three out (never a match on 'unknown')."""
    n = count(employees)
    if n is None:
        return {}
    return {'employees_band': band(n), 'tiny_staff': tiny_staff(n, max_employees),
            'tiny_lab': tiny_lab(sector, industry, n, max_employees)}


def similar_labels(features: dict) -> list:
    """The labels a setup carries (shown in the line's top labels): tiny_staff and tiny_lab when True."""
    return [k for k in ('tiny_staff', 'tiny_lab') if features.get(k) is True]


# ------------------------------------------------------------------ backfill (SEC XBRL company facts)
def xbrl_employees(companyfacts: dict, on_or_before: str) -> dict | None:
    """dei:EntityNumberOfEmployees from an SEC company facts document: the last value filed on or before the date
    (YYYY-MM-DD), {'employees', 'end', 'filed', 'form', 'accn'}; None when the tag is absent or nothing was filed by
    then."""
    try:
        units = companyfacts['facts']['dei']['EntityNumberOfEmployees']['units']
    except (KeyError, TypeError):
        return None
    best = None
    for vals in units.values():
        for v in vals or []:
            n = count(v.get('val'))
            filed = str(v.get('filed') or '')
            if n is None or not filed or filed > on_or_before:
                continue
            key = (filed, str(v.get('end') or ''))
            if best is None or key > best[0]:
                best = (key, {'employees': n, 'end': v.get('end'), 'filed': filed, 'form': v.get('form'),
                              'accn': v.get('accn')})
    return best[1] if best else None


# ------------------------------------------------------------------ replay split
def split(trips: list, max_employees: int = DEFAULT_MAX) -> dict:
    """trips: [{'pnl', 'employees', 'sector', 'industry'}] -> {'tiny_staff': {True|False|None: {'win', 'loss',
    'flat', 'pnl'}}, 'tiny_lab': {...}}; None = unknown count, counted apart."""
    out = {'tiny_staff': {}, 'tiny_lab': {}}
    for t in trips:
        pnl = float(t.get('pnl') or 0)
        keys = {'tiny_staff': tiny_staff(t.get('employees'), max_employees),
                'tiny_lab': tiny_lab(t.get('sector'), t.get('industry'), t.get('employees'), max_employees)}
        for flag, k in keys.items():
            b = out[flag].setdefault(k, {'win': 0, 'loss': 0, 'flat': 0, 'pnl': 0.0})
            b['win' if pnl > 0 else 'loss' if pnl < 0 else 'flat'] += 1
            b['pnl'] = round(b['pnl'] + pnl, 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_sip.employees', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sh = sub.add_parser('show', help='what the run would record for these symbols (files only)')
    sh.add_argument('symbols', nargs='+')
    sh.add_argument('--data', default=os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data'))
    sh.add_argument('--max', type=int, default=DEFAULT_MAX)
    a = ap.parse_args(argv)
    rec = read_record(a.data)
    for s in a.symbols:
        n, src, as_of = entry_of(rec, s)
        print(f"{s.upper()}: employees {n if n is not None else 'unknown'} ({src or '-'} {as_of or ''}); "
              f"tiny_staff {tiny_staff(n, a.max)} (under {a.max})")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
