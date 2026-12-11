# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
ETF and leverage classifier, one for every model (design rule 2026-11-04: SIP day trades only fast 3x ETFs, TAM ETFs up to
2x, FAM unleveraged ETFs only). The C++ twin is cpp/osa_sip_run/sip_run_etf.h (etf_classify): the same steps, the
same answers; tests/test_etf_class.py runs both on tests/data/etf_class_cases.json.

classify(ticker, company, industry, overrides) -> {
    'etf':        True for a fund: Finviz Industry "Exchange Traded Fund", a ticker in the overrides file, or a
                  name with an ETF / ETN word
    'leverage':   the absolute factor (1.0 unleveraged, 2.0, 3.0, 1.5, ...), 0.0 = unknown (it looks leveraged but
                  no factor could be read: callers treat unknown as excluded)
    'inverse':    True for a bear / short / inverse fund
    'factor':     leverage with the sign (-3.0 for a 3x bear fund); 0.0 unknown
    'leveraged':  True when the fund looks leveraged or inverse (any factor other than +1, or unknown)
    'source':     'override' | 'name' | 'none' (no fund)
    'note':       what decided it
}

Where the factor comes from (the saved Finviz tables carry no ETF leverage field: the overview, ownership,
performance, technical and profile views only give Sector "Financial" / Industry "Exchange Traded Fund"):
  1. the reviewed override file data/etf_leverage_overrides.json (ticker -> {"leverage": n, "inverse": bool,
     "note": ...}) wins over everything
  2. an explicit factor in the name: "3X", "-3x", "2x", "1.5X", "1.23x", "300%", "3 Leveraged"; a "-" right before
     the factor (at a word start) means inverse ("-3X ETN"); "Dow 30-2X" is a 2x (the "-" follows a digit)
  3. ProShares words when no factor: "UltraPro" / "Ultra Pro" = 3x, "UltraShort" = 2x inverse, "Ultra" = 2x,
     "Short" = 1x inverse ("Ultra" alone means 2x only for ProShares: "PIMCO Ultra Short", "YieldMax Ultra Option
     Income" are unleveraged bond / income funds)
  4. inverse words: "Bear", "Bearish", "Inverse", the "-" sign, ProShares "Short"/"UltraShort", or "Short" next to a
     factor ("2x Short TSLA"). "Short" alone is not inverse: "Short-Term", "Short Duration", "Ultra Short Income",
     "Long/Short" are unleveraged funds.
  5. no factor but leveraged words ("Leveraged", "Daily Target", "Daily ... Bull/Bear", a leveraged-only issuer:
     Direxion, GraniteShares, Leverage Shares, Defiance Daily, Tradr, T-REX, MicroSectors, MAX with Daily / Long /
     Short in the name):
     leverage 0 (unknown), unless an inverse word with no leverage word ("AdvisorShares Active Bear") = 1x inverse.
Stdlib only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ETF_INDUSTRY = 'exchange traded fund'
OVERRIDES_FILE = Path(__file__).resolve().parent / 'data' / 'etf_leverage_overrides.json'

_WS = re.compile(r'[ \t\n\v\f\r]+')
_FACTOR = re.compile(r'(\d+(?:\.\d+)?)\s*x\b', re.A)
_PERCENT = re.compile(r'\b(\d{3})%', re.A)
_LEVERAGED_N = re.compile(r'\b(\d+(?:\.\d+)?)\s+leveraged\b', re.A)
_FUND_WORD = re.compile(r'\bet[fn]s?\b', re.A)
_ULTRAPRO = re.compile(r'\bultra\s?pro\b', re.A)
_ULTRASHORT = re.compile(r'\bultrashort\b', re.A)
_ULTRA = re.compile(r'\bultra\b', re.A)
_SHORT = re.compile(r'\bshort\b', re.A)
_SHORT_NOT_INVERSE = re.compile(r'\bshort[\s-]*(term|duration|maturity|income|dated|government|bond|treasury|'
                                r'municipal|fixed)\b|long\s*/\s*short|\bshort\s+option\b', re.A)
_FACTOR_SHORT = re.compile(r'\d(?:\.\d+)?\s*x\s+(daily\s+)?short\b|\bshort\b[^,;]*?\b\d(?:\.\d+)?\s*x\b', re.A)
_INVERSE_WORD = re.compile(r'\b(bear|bearish|inverse)\b', re.A)
_LEVERAGE_WORD = re.compile(r'\b(leveraged|daily\s+target|bull|bear)\b', re.A)
_ISSUER_LEVER = re.compile(r'\b(daily|long|short)\b', re.A)   # an issuer's leveraged lines: GraniteShares Gold Trust is not one
_LEVERED = re.compile(r'\b(leveraged|daily)\b', re.A)
_LEVERAGED_ISSUER = re.compile(r'^(direxion|graniteshares|leverage\s+shares|defiance\s+daily|tradr|t-rex|microsectors|'
                               r'max\b)', re.A)


def _num(text: str) -> float:
    return float(text)


def load_overrides(path: Path | str | None = None) -> dict:
    """{TICKER: {'leverage': float, 'inverse': bool, 'note': str}}; {} when the file is missing or bad (logged by the
    caller). Keys starting with '_' are comments."""
    path = Path(path) if path else OVERRIDES_FILE
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return normalize_overrides(doc)


def normalize_overrides(doc) -> dict:
    out = {}
    if not isinstance(doc, dict):
        return out
    for k, v in doc.items():
        if str(k).startswith('_') or not isinstance(v, dict):
            continue
        lev = v.get('leverage')
        if not isinstance(lev, (int, float)) or isinstance(lev, bool) or lev < 0:
            continue
        out[str(k).strip().upper()] = {'leverage': float(abs(lev)), 'inverse': bool(v.get('inverse', False)),
                                       'note': str(v.get('note', ''))}
    return out


def _norm(text) -> str:
    """ASCII lower case, runs of ASCII white space as one space, trimmed (the C++ twin does exactly this)."""
    low = ''.join(chr(ord(c) + 32) if 'A' <= c <= 'Z' else c for c in str(text or ''))
    return ' '.join(w for w in _WS.split(low) if w)


def _digit(c: str) -> bool:
    return '0' <= c <= '9'


def _alnum(c: str) -> bool:
    return _digit(c) or 'a' <= c <= 'z' or 'A' <= c <= 'Z'


def leverage_from_name(company: str) -> dict:
    """{'leverage', 'inverse', 'looks', 'note'} from a fund's name (steps 2-5 of the module notes)."""
    n = _norm(company)
    lev, sign_minus, note = None, False, ''
    for m in _FACTOR.finditer(n):
        s = m.start()
        if s > 0 and (_digit(n[s - 1]) or n[s - 1] == '.'):
            continue                                    # "7handl" etc.: not a factor start
        lev = _num(m.group(1))
        sign_minus = s > 0 and n[s - 1] == '-' and (s == 1 or not _alnum(n[s - 2]))
        note = f'name factor {m.group(0)}'
        break
    if lev is None:
        m = _PERCENT.search(n)
        if m:
            lev, note = _num(m.group(1)) / 100.0, f'name {m.group(0)}'
    if lev is None:
        m = _LEVERAGED_N.search(n)
        if m:
            lev, note = _num(m.group(1)), f'name {m.group(0)}'
    proshares = n.startswith('proshares')
    durational = bool(_SHORT_NOT_INVERSE.search(n))
    inverse = sign_minus or bool(_INVERSE_WORD.search(n))
    if proshares:
        if _ULTRAPRO.search(n):
            if lev is None:
                lev, note = 3.0, 'ProShares UltraPro'
            if _SHORT.search(n):
                inverse = True
        elif _ULTRASHORT.search(n):
            if lev is None:
                lev, note = 2.0, 'ProShares UltraShort'
            inverse = True
        elif _ULTRA.search(n):
            if lev is None:
                lev, note = 2.0, 'ProShares Ultra'
        elif _SHORT.search(n):
            if lev is None:
                lev, note = 1.0, 'ProShares Short'
            inverse = True
    if not inverse and lev is not None and not durational and _FACTOR_SHORT.search(n):
        inverse = True
    issuer = bool(_LEVERAGED_ISSUER.search(n) and _ISSUER_LEVER.search(n))
    looks = bool(_LEVERAGE_WORD.search(n) or issuer or inverse)
    if lev is None:
        if inverse and not _LEVERED.search(n) and not issuer:
            lev, note = 1.0, 'inverse word, no factor: 1x'
        elif looks:
            lev, note = 0.0, 'looks leveraged, no factor'
        else:
            lev, note = 1.0, 'no leverage words'
    return {'leverage': float(lev), 'inverse': bool(inverse), 'looks': looks or lev != 1.0, 'note': note}


def is_fund(industry: str, company: str = '') -> bool:
    if _norm(industry) == ETF_INDUSTRY:
        return True
    return bool(_FUND_WORD.search(_norm(company)))


def classify(ticker: str, company: str = '', industry: str = '', overrides: dict | None = None) -> dict:
    t = str(ticker or '').strip().upper()
    ov = (overrides or {}).get(t)
    if ov:
        lev, inv = float(ov['leverage']), bool(ov['inverse'])
        return {'ticker': t, 'etf': True, 'leverage': lev, 'inverse': inv, 'factor': -lev if inv else lev,
                'leveraged': lev != 1.0 or inv, 'source': 'override', 'note': ov.get('note', '') or 'override'}
    if not is_fund(industry, company):
        return {'ticker': t, 'etf': False, 'leverage': 1.0, 'inverse': False, 'factor': 1.0, 'leveraged': False,
                'source': 'none', 'note': 'not a fund'}
    r = leverage_from_name(company)
    lev, inv = r['leverage'], r['inverse']
    return {'ticker': t, 'etf': True, 'leverage': lev, 'inverse': inv, 'factor': -lev if inv else lev,
            'leveraged': lev != 1.0 or inv, 'source': 'name', 'note': r['note']}


def model_allows(c: dict, max_leverage: float, inverse_ok: bool) -> tuple[bool, str]:
    """TAM / FAM: (allowed, reason) for a classify() answer. Not a fund: allowed. Unknown leverage: excluded."""
    if not c.get('etf'):
        return True, ''
    lev = float(c.get('leverage') or 0.0)
    if lev <= 0:
        return False, 'ETF of unknown leverage (looks leveraged)'
    if lev > max_leverage + 1e-9:
        return False, f"{lev:g}x leveraged ETF (cap {max_leverage:g}x)"
    if c.get('inverse') and not inverse_ok:
        return False, 'inverse ETF (not allowed by this model)'
    return True, ''
