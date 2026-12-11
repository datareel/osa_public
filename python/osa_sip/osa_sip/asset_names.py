# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The nightly name cache for the trader's ETF guard (11/05: a dev core's candle path bought BEZ, "Tradr 2X Short BE
Daily ETF": the row had no Company and BEZ is not in the Finviz profile table, so etf_class.classify saw no fund).

  nightly   python -m osa_sip.asset_names refresh --data $OSA_DATA (automate/osa_sip_asset_names.sh, 20:40 Mon-Fri):
            every active US equity / ETF of Alpaca's assets endpoint (GET /v2/assets?status=active&asset_class=
            us_equity on the trading API, APCA_API_KEY_ID / APCA_API_SECRET_KEY from the EPDB via osa_keys.sh, as
            headers only) -> $OSA_DATA/var/osa_sip_run_cpp/asset_names.json, {TICKER: name}
  fallback  Alpaca not reachable (no keys, an HTTP error): the paper trading API with a core's own
            OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET pair, then the SIP gainers scan's day cache
            (var/osa_sip/cache/alpaca_assets.json, the tradable listed stocks only), merged over the old file. A
            fetch with fewer than MIN_NAMES names never replaces the file.
  the guard etf_policy.trader_exclusion: a ticker the profile table lacks and whose row has no Company takes its name
            from here (load(), re-read when the file changes), so classify() sees "... 2X Short ... Daily ETF".
Stdlib only (keys as request headers, never in a URL, an argv or a log; redacted from every error).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import urllib.request
from pathlib import Path

log = logging.getLogger('osa_sip.asset_names')

VAR_DIR = 'var/osa_sip_run_cpp'
FILE_NAME = 'asset_names.json'
TRADING_URL = 'https://api.alpaca.markets/v2/assets'
PAPER_URL = 'https://paper-api.alpaca.markets/v2/assets'
QUERY = {'status': 'active', 'asset_class': 'us_equity'}
MIN_NAMES = 5000            # a full answer has ~14,000; fewer means a bad answer, the old file stays
_SYMBOL = re.compile(r'[A-Z][A-Z0-9.\-/]{0,9}')


def names_path(data_root) -> Path:
    return Path(data_root) / VAR_DIR / FILE_NAME


def from_assets(doc) -> dict:
    """{TICKER: name} of an /v2/assets answer (active, with a name)."""
    out = {}
    for a in doc if isinstance(doc, list) else []:
        if not isinstance(a, dict):
            continue
        sym, name = str(a.get('symbol') or '').strip().upper(), str(a.get('name') or '').strip()
        if name and _SYMBOL.fullmatch(sym) and a.get('status', 'active') == 'active':
            out[sym] = name
    return out


def _redact(text: str, keys) -> str:
    for v in keys:
        if v:
            text = text.replace(v, '<redacted>')
    return text


def _get(url: str, keys: tuple, timeout: float, opener):
    """One GET of the assets endpoint, the keys as headers."""
    import urllib.error
    import urllib.parse
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(QUERY)}",
                                 headers={'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1],
                                          'Accept': 'application/json'})
    try:
        with opener(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as error:
        body = error.read()[:200].decode('utf-8', 'replace') if hasattr(error, 'read') else ''
        raise RuntimeError(_redact(f'HTTP {error.code}: {body}', keys)) from None


def _paper_keys(env) -> list[tuple]:
    out = []
    for k in sorted(env):
        if k.startswith('OSA_CORE_') and k.endswith('_ALPACA_PAPER_KEY_ID'):
            sec = env.get(k[:-len('KEY_ID')] + 'SECRET')
            if env.get(k) and sec:
                out.append((env[k], sec))
    return out


def fetch(env=None, opener=urllib.request.urlopen, timeout: float = 60) -> tuple[dict, str]:
    """({TICKER: name}, source) from Alpaca: the trading API with the APCA pair, else the paper API with a core's
    paper pair. ({}, why) when none answers."""
    env = os.environ if env is None else env
    tries = []
    if env.get('APCA_API_KEY_ID') and env.get('APCA_API_SECRET_KEY'):
        tries.append((TRADING_URL, (env['APCA_API_KEY_ID'], env['APCA_API_SECRET_KEY']), 'Alpaca trading API'))
    for keys in _paper_keys(env):
        tries.append((PAPER_URL, keys, 'Alpaca paper trading API'))
    errors = []
    for url, keys, label in tries:
        try:
            names = from_assets(_get(url, keys, timeout, opener))
        except Exception as error:                      # noqa: BLE001
            errors.append(_redact(f'{label}: {type(error).__name__}: {error}', keys))
            continue
        if len(names) >= MIN_NAMES:
            return names, f'{label} /v2/assets ({len(names)} names)'
        errors.append(f'{label}: only {len(names)} names')
    return {}, '; '.join(errors) or 'no Alpaca keys in the environment'


def gainers_cache(data_root) -> dict:
    """{TICKER: name} of the SIP gainers scan's asset day cache (var/osa_sip/cache/alpaca_assets.json)."""
    path = Path(data_root) / 'var' / 'osa_sip' / 'cache' / 'alpaca_assets.json'
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return from_assets([dict(a, status='active') for a in doc if isinstance(a, dict)])


def read_file(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    return {str(k).strip().upper(): str(v) for k, v in doc.items()
            if not str(k).startswith('_') and isinstance(v, str) and v.strip()}


def write_file(names: dict, data_root) -> Path:
    path = names_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(dict(sorted(names.items())), indent=0, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return path


def refresh(data_root, out_root=None, env=None, opener=urllib.request.urlopen) -> tuple[dict, str, Path | None]:
    """The nightly job: (names, source, written path or None)."""
    names, source = fetch(env, opener)
    out = Path(out_root or data_root)
    if not names:
        log.warning("asset names: Alpaca not reachable (%s); falling back to the gainers asset cache", source)
        cached = gainers_cache(data_root)
        if not cached:
            log.error("asset names: no source answered; %s left as it is", names_path(out))
            return {}, source, None
        names = {**read_file(names_path(out)), **cached}
        source = f'fallback: var/osa_sip/cache/alpaca_assets.json ({len(cached)}) over the old file'
    path = write_file(names, out)
    log.info("asset names: %d names from %s -> %s", len(names), source, path)
    return names, source, path


_LOADED: dict = {}


def load(data_root) -> dict:
    """{TICKER: name} of the cache file ({} when missing), re-read when its mtime changes."""
    path = names_path(data_root)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _LOADED.get(str(path))
    if hit is None or hit[0] != mtime:
        hit = (mtime, read_file(path))
        _LOADED[str(path)] = hit
    return hit[1]


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m osa_sip.asset_names',
                                 description="The trader's ETF guard name cache: refresh (nightly) or show TICKER")
    ap.add_argument('command', choices=['refresh', 'show'])
    ap.add_argument('tickers', nargs='*')
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser())
    ap.add_argument('--out', type=Path, help='write the file under this root instead of --data')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'show':
        names = read_file(names_path(a.out or a.data))
        if not names:
            print(f'no names in {names_path(a.out or a.data)}', file=sys.stderr)
            return 1
        for t in a.tickers or []:
            print(f"{t.upper()}\t{names.get(t.upper(), '(none)')}")
        if not a.tickers:
            print(f'{len(names)} names')
        return 0
    names, source, path = refresh(a.data, a.out)
    if path is None:
        return 1
    print(f'{len(names)} names ({source}) -> {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
