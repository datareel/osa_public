# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP day trade ETF rule (design rule 2026-11-04: "We only day trade triple leverage ETFs", "Need to focus on 3x ETF
that move rapidly", "The sectors will vary with the market"): no ETF on the day / pre-market / after-hours lists, the
gainers' held spots or the trader's picks except the fast 3x ETFs of the moment.

  pool        sip.etf_pool_3x: 3x bull / bear funds over the sectors that rotate (POOL_INFO: sector and pair)
  nightly     python -m osa_sip.etf_policy refresh: each pool ETF's last sip.etf_lookback sessions of daily bars
              (ATR %, intraday range %, average volume and dollar volume, the speed against its own
              sip.etf_norm_lookback session norm), the liquidity and speed floors, ranked by speed, up to sip.etf_max
              (a bull / bear pair that both pass stays together) ->
              $OSA_DATA/var/osa_sip_run_cpp/etf_effective.json (internal: every ETF's numbers and why it is in or out)
  the run     reads the file at its start (pipeline.run -> settings.etf_effective, kept in the run's settings record and
              its input snapshot so a replay and the C++ run use the same list); a file missing, unreadable or older than
              sip.etf_max_age_hours = only the allowlist. Allowed = (the file's list, when fresh) + sip.etf_allowlist -
              sip.etf_denylist (the denylist wins). The allowed ETFs are analyzed every run (sip.etf_add_to_run: the
              universe screen drops ETFs), every other ETF is dropped from the day trade pool (daytrade.build), and
              the trader refuses one (broker/planner.eligible, the second guard).
  ETF test    etf_class.classify (Finviz Industry "Exchange Traded Fund", an ETF / ETN name word, the override file)
              or a ticker of the pool / allowlist / denylist.
The C++ twin of the run part is cpp/osa_sip_run/sip_run_etf.h.
"""

from __future__ import annotations

import datetime
import json
import logging
import math
import os
import sys
from pathlib import Path

from . import etf_class

log = logging.getLogger('osa_sip.etf_policy')

# ticker: (sector, the other side of its pair or '')
POOL_INFO = {
    'SOXL': ('Semiconductors', 'SOXS'), 'SOXS': ('Semiconductors', 'SOXL'),
    'TECL': ('Technology', 'TECS'), 'TECS': ('Technology', 'TECL'),
    'TQQQ': ('Nasdaq 100', 'SQQQ'), 'SQQQ': ('Nasdaq 100', 'TQQQ'),
    'SPXL': ('S&P 500', 'SPXS'), 'SPXS': ('S&P 500', 'SPXL'),
    'UPRO': ('S&P 500', 'SPXU'), 'SPXU': ('S&P 500', 'UPRO'),
    'UDOW': ('Dow 30', 'SDOW'), 'SDOW': ('Dow 30', 'UDOW'),
    'TNA': ('Small caps', 'TZA'), 'TZA': ('Small caps', 'TNA'),
    'URTY': ('Small caps', 'SRTY'), 'SRTY': ('Small caps', 'URTY'),
    'LABU': ('Biotech', 'LABD'), 'LABD': ('Biotech', 'LABU'),
    'FNGU': ('FANG+', 'FNGD'), 'FNGD': ('FANG+', 'FNGU'),
    'BULZ': ('FANG & Innovation', 'BERZ'), 'BERZ': ('FANG & Innovation', 'BULZ'),
    'GDXU': ('Gold miners', 'GDXD'), 'GDXD': ('Gold miners', 'GDXU'),
    'YINN': ('China', 'YANG'), 'YANG': ('China', 'YINN'),
    'OILU': ('Oil & gas E&P', 'OILD'), 'OILD': ('Oil & gas E&P', 'OILU'),
    'NRGU': ('Big oil', ''), 'WTID': ('Energy', ''),
    'FAS': ('Financials', 'FAZ'), 'FAZ': ('Financials', 'FAS'),
    'DPST': ('Regional banks', ''),
    'EDC': ('Emerging markets', 'EDZ'), 'EDZ': ('Emerging markets', 'EDC'),
    'TMF': ('20+ year Treasuries', 'TMV'), 'TMV': ('20+ year Treasuries', 'TMF'),
    'DRN': ('Real estate', 'DRV'), 'DRV': ('Real estate', 'DRN'),
    'CURE': ('Healthcare', ''), 'PILL': ('Pharma', ''), 'NAIL': ('Homebuilders', ''), 'RETL': ('Retail', ''),
    'KORU': ('South Korea', ''), 'WEBL': ('Internet', ''), 'DFEN': ('Aerospace & defense', ''),
    'SHNY': ('Gold', ''), 'HIBS': ('S&P 500 high beta', ''), 'UTSL': ('Utilities', ''), 'JETD': ('Airlines', ''),
}
DEFAULT_POOL = list(POOL_INFO)
VAR_DIR = 'var/osa_sip_run_cpp'
FILE_NAME = 'etf_effective.json'


def effective_path(data_root) -> Path:
    return Path(data_root) / VAR_DIR / FILE_NAME


def _f(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else x


# ------------------------------------------------------------------ the nightly numbers
def metrics(bars: list[dict], lookback: int, norm_lookback: int) -> dict:
    """One ETF's numbers from its daily bars (oldest first, {o h l c v}): the last `lookback` sessions' average true
    range and intraday range (high - low) / open in %, average volume and dollar volume (close x volume), and the speed:
    the ATR % against its own `norm_lookback` session ATR %."""
    bars = [b for b in bars if all(_f(b.get(k)) is not None for k in ('o', 'h', 'l', 'c', 'v'))]
    out = {'sessions': 0, 'atr_pct': None, 'range_pct': None, 'avg_volume': None, 'dollar_volume': None,
           'norm_atr_pct': None, 'speed_ratio': None, 'speed_score': None, 'last_close': None, 'last_day': ''}
    if len(bars) < 2:
        return out
    tr = []
    for prev, b in zip(bars, bars[1:]):
        pc = float(prev['c'])
        tr.append((max(float(b['h']), pc) - min(float(b['l']), pc)) / pc * 100 if pc > 0 else None)
    recent, rtr = bars[-lookback:], [x for x in tr[-lookback:] if x is not None]
    ntr = [x for x in tr[-norm_lookback:] if x is not None]
    rng = [(float(b['h']) - float(b['l'])) / float(b['o']) * 100 for b in recent if float(b['o']) > 0]
    out['sessions'] = min(len(recent), len(rtr))
    out['last_close'], out['last_day'] = float(bars[-1]['c']), str(bars[-1].get('d', ''))
    if rtr:
        out['atr_pct'] = sum(rtr) / len(rtr)
    if ntr:
        out['norm_atr_pct'] = sum(ntr) / len(ntr)
    if rng:
        out['range_pct'] = sum(rng) / len(rng)
    out['avg_volume'] = sum(float(b['v']) for b in recent) / len(recent)
    out['dollar_volume'] = sum(float(b['c']) * float(b['v']) for b in recent) / len(recent)
    if out['atr_pct'] is not None and out['norm_atr_pct']:
        out['speed_ratio'] = out['atr_pct'] / out['norm_atr_pct']
    if out['atr_pct'] is not None and out['range_pct'] is not None and out['speed_ratio'] is not None:
        out['speed_score'] = (out['atr_pct'] + out['range_pct']) / 2 * out['speed_ratio']
    return out


def rank(numbers: dict, p: dict, names: dict | None = None, overrides: dict | None = None) -> dict:
    """The effective list from each pool ETF's metrics(): {'selected': [...], 'etfs': {T: {...numbers, 'in', 'why',
    'sector', 'pair', 'rank'}}}. p = the sip params block."""
    names = names or {}
    pool = [t for t in p['etf_pool_3x']]
    rows, passing = {}, []
    for t in pool:
        m = dict(numbers.get(t) or metrics([], p['etf_lookback'], p['etf_norm_lookback']))
        sector, pair = POOL_INFO.get(t, ('Other', ''))
        m.update({'sector': sector, 'pair': pair if pair in pool else '', 'in': False, 'rank': None})
        why = []
        if t in names:
            c = etf_class.classify(t, names[t], etf_class.ETF_INDUSTRY, overrides)
            m['company'] = names[t]
            if c['leverage'] != 3.0:
                why.append(f"not a 3x fund by its name ({c['note']})")
        if m['sessions'] < p['etf_lookback']:
            why.append(f"{m['sessions']} sessions of bars (needs {p['etf_lookback']})")
        else:
            for key, floor, label in (('avg_volume', p['etf_min_avg_volume'], 'average volume'),
                                      ('dollar_volume', p['etf_min_dollar_volume'], 'dollar volume'),
                                      ('atr_pct', p['etf_min_atr_pct'], 'ATR %'),
                                      ('range_pct', p['etf_min_intraday_range_pct'], 'intraday range %')):
                if m[key] is None or m[key] < floor:
                    why.append(f"{label} {m[key] if m[key] is None else round(m[key], 2)} under {floor:g}")
        m['why'] = '; '.join(why)
        rows[t] = m
        if not why and m['speed_score'] is not None:
            passing.append(t)
    passing.sort(key=lambda t: (-rows[t]['speed_score'], t))
    for i, t in enumerate(passing, 1):
        rows[t]['rank'] = i
    selected, cap = [], int(p['etf_max'])
    for t in passing:
        if t in selected:
            continue
        pair = rows[t]['pair']
        unit = [t, pair] if pair and pair in passing and pair not in selected else [t]
        if len(selected) + len(unit) > cap:
            rows[t]['why'] = f"speed rank {rows[t]['rank']}: no room under etf_max {cap}" + (
                f" for the {t}/{pair} pair" if len(unit) == 2 else '')
            continue
        for u in unit:
            selected.append(u)
            rows[u]['in'] = True
            rows[u]['why'] = (f"speed rank {rows[u]['rank']} ({rows[u]['speed_score']:.2f}): ATR {rows[u]['atr_pct']:.1f}%, "
                              f"range {rows[u]['range_pct']:.1f}%, x{rows[u]['speed_ratio']:.2f} its "
                              f"{p['etf_norm_lookback']} session norm, ${rows[u]['dollar_volume'] / 1e6:,.0f}M a day"
                              + (f"; kept with its pair {t}" if u != t else ''))
    return {'selected': selected, 'etfs': rows}


def bars_from_lines(lines) -> dict:
    """{SYMBOL: [daily bars oldest first]} from feed lines (osa_fetch bars / run_inputs.bar_lines)."""
    out = {}
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get('k') == 'd' and j.get('s'):
            out.setdefault(j['s'], []).append(j)
    for v in out.values():
        v.sort(key=lambda b: b.get('d', ''))
    return out


def profile_table(data_root) -> Path | None:
    folder = Path(data_root) / 'var' / 'stock_market_data'
    files = sorted(folder.glob('finvizelite_profile_stock_table_*.csv')) if folder.is_dir() else []
    return files[-1] if files else None


def profile_info(data_root) -> dict:
    """{TICKER: (Company, Industry)} from the newest saved Finviz profile table (no download)."""
    import csv
    path = profile_table(data_root)
    if path is None:
        return {}
    with path.open(newline='', encoding='utf-8') as fh:
        return {r['Ticker'].strip().upper(): (r.get('Company') or '', r.get('Industry') or '')
                for r in csv.DictReader(fh) if r.get('Ticker')}


def profile_names(data_root) -> dict:
    """{TICKER: Company} from the newest saved Finviz profile table."""
    return {t: v[0] for t, v in profile_info(data_root).items()}


def build_file(bars: dict, p: dict, now: datetime.datetime, names: dict | None = None, source: str = '') -> dict:
    lb, nlb = int(p['etf_lookback']), int(p['etf_norm_lookback'])
    numbers = {t: metrics(bars.get(t) or [], lb, nlb) for t in p['etf_pool_3x']}
    ranked = rank(numbers, p, names, etf_class.load_overrides())
    epoch = now.timestamp()
    return {'version': 1, 'generated': now.isoformat(timespec='seconds'), 'generated_epoch': epoch, 'source': source,
            'params': {k: p[k] for k in SIP_ETF_KEYS if k in p}, 'selected': ranked['selected'], 'etfs': ranked['etfs']}


def write_file(doc: dict, data_root) -> Path:
    path = effective_path(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(tmp, path)
    return path


SIP_ETF_KEYS = ('etf_pool_3x', 'etf_allowlist', 'etf_denylist', 'etf_lookback', 'etf_norm_lookback', 'etf_max',
                'etf_min_atr_pct', 'etf_min_intraday_range_pct', 'etf_min_avg_volume', 'etf_min_dollar_volume',
                'etf_max_age_hours', 'etf_add_to_run')


# ------------------------------------------------------------------ the run
def read_record(data_root, now: datetime.datetime) -> dict:
    """What a run keeps of the file (settings.etf_effective): {'file', 'generated', 'age_hours', 'selected', 'error'}."""
    path = effective_path(data_root)
    rec = {'file': str(path), 'generated': '', 'age_hours': None, 'selected': [], 'error': ''}
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        rec['error'] = 'missing'
        return rec
    except (OSError, ValueError) as error:
        rec['error'] = f'unreadable: {error}'
        return rec
    sel = doc.get('selected') if isinstance(doc, dict) else None
    ep = _f(doc.get('generated_epoch')) if isinstance(doc, dict) else None
    if not isinstance(sel, list) or ep is None:
        rec['error'] = 'bad file'
        return rec
    rec['selected'] = [str(t).strip().upper() for t in sel if isinstance(t, str) and t.strip()]
    rec['generated'] = str(doc.get('generated', ''))
    now_epoch = now.timestamp() if now.tzinfo else _local_epoch(now)
    rec['age_hours'] = round((now_epoch - ep) / 3600.0, 3)
    return rec


def _local_epoch(now: datetime.datetime) -> float:
    """A naive run time is US Eastern (the run's clock)."""
    try:
        from zoneinfo import ZoneInfo
        return now.replace(tzinfo=ZoneInfo('America/New_York')).timestamp()
    except Exception:                                   # noqa: BLE001
        return now.timestamp()


def allowed(p: dict, rec: dict | None) -> list[str]:
    """The ETFs a run may list: the file's list while fresh, plus the allowlist, minus the denylist (in that order,
    without repeats)."""
    out = []
    fresh = bool(rec) and not rec.get('error') and rec.get('age_hours') is not None \
        and float(rec['age_hours']) <= float(p['etf_max_age_hours'])
    for t in (list(rec.get('selected') or []) if fresh else []) + list(p['etf_allowlist']):
        if t not in out and t not in p['etf_denylist']:
            out.append(t)
    return out


def exclusion(row: dict, p: dict, allow: list[str], overrides: dict | None) -> str:
    """'' when the row may be on a day trade list, else why not (an ETF that is not one of the allowed fast 3x ETFs)."""
    t = str(row.get('Ticker') or '').strip().upper()
    known = t in p['etf_pool_3x'] or t in p['etf_allowlist'] or t in p['etf_denylist']
    c = etf_class.classify(t, str(row.get('Company') or ''), str(row.get('Industry') or ''), overrides)
    if not c['etf'] and not known:
        return ''
    if t in p['etf_denylist']:
        return 'ETF on the denylist'
    if t in allow:
        return ''
    if c['etf'] and c['leverage'] != 3.0:
        return f"ETF ({c['leverage']:g}x): only fast 3x ETFs are day traded"
    return 'ETF not on the fast 3x list'


def list_exclusion(row: dict, p: dict, allow: list[str], overrides: dict | None) -> str:
    """The list side of the ETF rule (daytrade.build): exclusion with sip.etf_list_rule, else only the denylist (the
    trader's own rule, trader_exclusion, decides the other ETFs)."""
    if p.get('etf_list_rule', False):
        return exclusion(row, p, allow, overrides)
    t = str(row.get('Ticker') or '').strip().upper()
    return 'ETF on the denylist' if t in p['etf_denylist'] else ''


def ensure_record(settings, paths_root, now) -> None:
    """pipeline.run: settings.etf_effective (once per real run) and settings.etf_overrides."""
    if getattr(settings, 'etf_effective', None) is None:
        settings.etf_effective = read_record(paths_root, now)
    if getattr(settings, 'etf_overrides', None) is None:
        settings.etf_overrides = etf_class.load_overrides()


def run_allowed(settings) -> list[str]:
    from . import model_params
    return allowed(model_params.sip_of(settings), getattr(settings, 'etf_effective', None))


# ------------------------------------------------------------------ the nightly job
def refresh(data_root, now: datetime.datetime | None = None, bars_file: Path | None = None, fetch: bool = True,
            params: dict | None = None, out_root=None) -> dict:
    from . import model_params
    now = now or datetime.datetime.now().astimezone()
    p = params or model_params.read()['params']['sip']
    syms = list(p['etf_pool_3x'])
    if bars_file:
        bars = bars_from_lines(Path(bars_file).read_text(encoding='utf-8').splitlines())
        source = f'file {Path(bars_file).name}'
    elif fetch:
        bars, source = _fetch(syms, int(p['etf_norm_lookback']) + 10), 'alpaca bars'
    else:
        raise RuntimeError('no bars: give --bars FILE or allow the fetch')
    names = profile_names(data_root)
    doc = build_file(bars, p, now, names, source)
    doc = cpp_gate(doc, bars, p, names, data_root)
    path = write_file(doc, out_root or data_root)
    log.info("ETF effective list: %s -> %s", ', '.join(doc['selected']) or 'none', path)
    return doc


# ------------------------------------------------------------------ C++ in production (osa_sip_run --etf-list)
# The switch (read at each refresh): OSA_SIP_ETF_LIST=python|cpp, else <data>/var/osa_sip_run_cpp/etf_list.<core>,
# else python. With cpp the C++ document (cpp/osa_sip_run/sip_run_etf_list.h) is built from the same bars, params,
# names and overrides and written when it equals this module's field by field; any error or difference = this
# module's document (the fallback). One line per refresh in <data>/var/osa_sip_run_cpp/etf_list_parity.jsonl.
# Rollback: echo python > $OSAvar/osa_sip_run_cpp/etf_list.public.
def engine(data_root, env=None) -> tuple[str, str]:
    env = os.environ if env is None else env
    v = env.get('OSA_SIP_ETF_LIST', '').strip().lower()
    if v in ('python', 'cpp'):
        return v, 'OSA_SIP_ETF_LIST'
    f = Path(data_root) / VAR_DIR / f"etf_list.{env.get('OSA_CORE') or 'public'}"
    try:
        v = f.read_text().strip().lower()
        if v in ('python', 'cpp'):
            return v, str(f)
    except OSError:
        pass
    return 'python', 'default'


def cpp_doc(bars: dict, p: dict, names: dict, generated: str, epoch: float, source: str, binary=None) -> dict:
    """The C++ twin's document for the same inputs (raises on any failure)."""
    import subprocess
    import tempfile
    from .run_parity import BINARY
    binary = binary or BINARY
    with tempfile.TemporaryDirectory(prefix='etf_list_') as tmp:
        bf, rf = Path(tmp) / 'bars.jsonl', Path(tmp) / 'request.json'
        bf.write_text(''.join(json.dumps(b) + '\n' for t in bars for b in bars[t]), encoding='utf-8')
        rf.write_text(json.dumps({'bars_file': str(bf), 'params': p, 'names': names,
                                  'overrides': etf_class.load_overrides(), 'generated': generated,
                                  'generated_epoch': epoch, 'source': source}), encoding='utf-8')
        r = subprocess.run([str(binary), '--etf-list', str(rf)], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError(f"osa_sip_run --etf-list exit {r.returncode}: {(r.stderr or '').strip()[:300]}")
        return json.loads(r.stdout)


def doc_diff(a, b, path='') -> list:
    """Paths where two documents differ (exact)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += doc_diff(a.get(k, KeyError), b.get(k, KeyError), f"{path}.{k}" if path else str(k))
        return out
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return [path]
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out += doc_diff(x, y, f"{path}[{i}]")
        return out
    if isinstance(a, bool) or isinstance(b, bool):
        return [] if a is b else [path]
    return [] if a == b else [path]


def cpp_gate(doc: dict, bars: dict, p: dict, names: dict, data_root, binary=None) -> dict:
    name, why = engine(data_root)
    if name != 'cpp':
        return doc
    line = {'time': datetime.datetime.now().isoformat(timespec='seconds')}
    try:
        other = cpp_doc(bars, p, names, doc['generated'], doc['generated_epoch'], doc['source'], binary)
        d = doc_diff(json.loads(json.dumps(doc)), other)
        line.update(match=not d, differ=d[:20], published='cpp' if not d else 'python')
        if not d:
            doc = other
        else:
            log.warning("ETF list: the C++ list differs from Python's (%s): the Python list (fallback)", d[:5])
    except Exception as error:      # noqa: BLE001 - the Python list then
        line.update(match=False, error=f"{type(error).__name__}: {error}", published='python')
        log.warning("ETF list: C++ failed (%s): the Python list (fallback)", error)
    try:
        f = Path(data_root) / VAR_DIR / 'etf_list_parity.jsonl'
        f.parent.mkdir(parents=True, exist_ok=True)
        with open(f, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(line) + '\n')
    except OSError:
        pass
    return doc


def _fetch(symbols: list[str], sessions: int) -> dict:
    """One Alpaca daily bars request (alpaca_bars.py, Python; keys from the environment only, osa_keys.sh)."""
    from . import alpaca_bars
    period = f"{max(1, (sessions * 7) // 5 // 30 + 1)}mo"
    return bars_from_lines(alpaca_bars.daily_lines(symbols, period))


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog='python -m osa_sip.etf_policy',
                                 description='The SIP day trade ETF list: refresh (nightly) or show')
    ap.add_argument('command', choices=['refresh', 'show'])
    ap.add_argument('--data', type=Path, default=Path(os.environ.get('OSA_DATA') or '~/osa_data').expanduser(),
                    help='the OSA data folder (the profile table is read there)')
    ap.add_argument('--out', type=Path, help='write the file under this root instead of --data')
    ap.add_argument('--bars', type=Path, help='daily bars as feed lines instead of a fetch')
    ap.add_argument('--no-fetch', action='store_true')
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.command == 'show':
        try:
            print(effective_path(a.out or a.data).read_text())
        except OSError as error:
            print(f'no ETF list: {error}', file=sys.stderr)
            return 1
        return 0
    if a.bars is None and not a.no_fetch:
        h = datetime.datetime.now().astimezone()
        try:
            from zoneinfo import ZoneInfo
            h = datetime.datetime.now(ZoneInfo('America/New_York'))
        except Exception:                               # noqa: BLE001
            pass
        if h.weekday() < 5 and datetime.time(9, 30) <= h.time() < datetime.time(16, 0):
            print('refusing a fetch in market hours (09:30-16:00 ET)', file=sys.stderr)
            return 2
    doc = refresh(a.data, bars_file=a.bars, fetch=not a.no_fetch, out_root=a.out)
    print(' '.join(doc['selected']) or '(none)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())


# ------------------------------------------------------------------ the trader's second guard
_TRADER_CACHE: dict = {}


def trader_exclusion(row: dict, now: datetime.datetime | None = None, data_root=None, ttl: float = 60.0,
                     refuse_unnamed: bool = True) -> str:
    """broker/planner.eligible: '' or why the trader must not trade this pick (the same rule as the lists, on the
    live params and the nightly file, re-read at most every `ttl` seconds). Never raises: a problem reading the rule
    falls back to the defaults (only the allowlist, no file).

    The name the classifier reads: the row's Company, else the saved Finviz profile table, else the nightly name cache
    (asset_names.py, Alpaca's assets: BEZ "Tradr 2X Short BE Daily ETF" is in no profile table). A row with no name
    from any source (the hot list's news / surge slot, news play, candle and pick rows carry no Company; a list row
    always does) is refused with UNNAMED when refuse_unnamed (trade setting etf_unnamed_refuse): fail closed, an
    unknown ticker may be a leveraged fund. The pool / allow / deny tickers are known and keep the list rule."""
    import time as _time
    from . import model_params
    root = Path(data_root or os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA')
                or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    key, t = str(root), _time.time()
    hit = _TRADER_CACHE.get(key)
    if hit is None or t - hit[0] > ttl:
        try:
            p = model_params.read()['params']['sip']
        except Exception:                               # noqa: BLE001
            p = model_params.SIP_DEFAULTS
        try:
            rec = read_record(root, now or datetime.datetime.now().astimezone())
        except Exception:                               # noqa: BLE001
            rec = None
        try:
            info = profile_info(root)      # a list row has no Industry: the saved profile table names the funds
        except Exception:                               # noqa: BLE001
            info = {}
        hit = (t, p, allowed(p, rec), etf_class.load_overrides(), info)
        _TRADER_CACHE[key] = hit
    _, p, allow, ov, info = hit
    tk = str(row.get('Ticker') or '').strip().upper()
    if tk in info and not row.get('Industry'):
        row = dict(row, Company=row.get('Company') or info[tk][0], Industry=info[tk][1])
    if not str(row.get('Company') or '').strip() or str(row.get('Company')).strip().lower() == 'nan':
        try:
            from . import asset_names
            name = asset_names.load(root).get(tk, '')    # re-read when the nightly file changes
        except Exception:                               # noqa: BLE001
            name = ''
        if name:
            row = dict(row, Company=name)
        elif refuse_unnamed and tk and tk not in ov and tk not in p['etf_pool_3x'] \
                and tk not in p['etf_allowlist'] and tk not in p['etf_denylist']:
            return UNNAMED
    return exclusion(row, p, allow, ov)


UNNAMED = 'unclassified: no name for the ETF check'
