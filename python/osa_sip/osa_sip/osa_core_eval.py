# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_core_eval: the resident evaluator of one OSA SIP core, in Python (docs/automation/osa_core_engine.md).

osa_public is the Python development model (osa_prod docs/DEVELOPMENT_MODEL.md): this module is the development
version of osa_prod's C++ cpp/bin/osa_core_eval, with the same command line, files and rows, so the engine wrapper
(automate/osa_core_engine.sh), the SIP run bridge (engine.py), osa_ctl and the hot update read it unchanged.

One process per core. It reads daily bars from the market bar store through the store's own reader
(cpp/bin/osa_market --export: the bar store is a DataReel 7 database that only the C++ store programs read), the
per-ticker inputs the feeder writes ($OSA_DATA/market/inputs/inputs.json: profile + news counts) and the core's
params file, and writes the core's analysis rows - pipeline.analyze_ticker's model part (engine.python_row) -
every time a bar, an input or a param changes:

  <engine>/<core>/params.json   the core's rules, read again whenever the file changes
                                (a bad file is refused, the last good one stays)
  <engine>/<core>/rows.jsonl    one analysis row per ticker (written whole, then renamed)
  <engine>/<core>/status.json   the last pass: time, counts, params version, errors
  <engine>/<core>/heartbeat     "<epoch s> <pid>"
  <engine>/<core>/engine.lock   one evaluator per core (flock)
<engine> is DEV's engine folder (12/04/2026, python/osa_devdb.py engine_dir): $OSA_CORE_ENGINE_DIR (the engine
script exports $OSA_DEV_DATA/var/osa_core_engine), else --var when it is under $OSA_DEV_DATA, else
$OSA_DEV_DATA/var/osa_core_engine. The main root (--data, --var: production's market inputs and bar store) is only
read; every write is checked (osa_devdb.check_dev_write) unless --output names a folder (the swap trial's).

A pass checks the stop flag before every ticker, so SIGTERM ends it in well under a second; SIGHUP re-reads the
params at once. New bars are seen from the store's commit block ($OSAvar/osa_market/daily/commit.bin: a plain
struct, osa_bar_store.h MarketCommit, read as osa_ctl does), whose generation is even when the store is consistent.

  python3 -m osa_sip.osa_core_eval --core NAME --follow | --once [--output DIR] [--params FILE] [--max-wait SEC]
  python3 -m osa_sip.osa_core_eval --batch FILE|- [--params FILE]   JSON lines {"t","bars":[[date,o,h,l,c,v],..],"inputs":{}}
  python3 -m osa_sip.osa_core_eval --defaults                        the built-in params as JSON
                                   [--data DIR] [--var DIR] [--market BIN]
Exit codes as the C++ one: 64 usage, 2 params refused (--batch), 3 the core already has an evaluator, 1 a --once
pass stopped part way.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import daytrade, model_params
from .config import Settings
from .indicators import calculate_indicators
from .signals import measure, plan, reasons, score

REPO = Path(__file__).resolve().parents[3]
EMPTY_NEWS = pd.DataFrame(columns=['Tags', 'Detail'])

# The SIP settings the params file may set (osacore::Params: whole numbers except min_score) and their ranges
SETTINGS_RANGES = {'version': (0, 1 << 30), 'fresh_bars': (1, 100), 'min_score': (0, 100), 'min_bars': (30, 1000),
                   'daytrade_lookback': (10, 1000)}
SETTINGS_DEFAULTS = {'version': 0, 'fresh_bars': 5, 'min_score': 50.0, 'min_bars': 60, 'daytrade_lookback': 60}
KNOWN = set(SETTINGS_RANGES) | set(model_params.DEFAULTS) - {'sip'} | {'comment', 'comments', 'core', 'updated',
                                                                         'updated_by'}
# the C++ key order of --defaults (osacore::Params::to_json)
DEFAULTS_ORDER = ['version', 'fresh_bars', 'min_score', 'min_bars', 'daytrade_lookback', 'volume_steps',
                  'move_steps', 'range_steps', 'short_steps', 'catalyst_tagged', 'catalyst_news', 'sar_fresh',
                  'sar_aligned', 'macd_fresh', 'macd_rising', 'macd_aligned', 'trend_strong_adx', 'trend_adx',
                  'trend_strong', 'trend_aligned', 'trend_weak', 'breakout_full', 'breakout_near',
                  'breakout_near_long', 'breakout_near_short', 'squeeze_max', 'small_float', 'small_float_points',
                  'stop_atr', 'direction_votes']
# osa_bar_store.h MarketCommit (packed): magic, version, generation, records, upserts, heartbeat_us, last_bar_us, pid
COMMIT = struct.Struct('<IIQQQqqi')
MCOMMIT_MAGIC = 0x4B4D534F

_stop = False
_reload = False


def _on_term(*_):
    global _stop
    _stop = True


def _on_hup(*_):
    global _reload
    _reload = True


def log(msg: str) -> None:
    print(f'osa_core_eval: {msg}', file=sys.stderr, flush=True)


def now_us() -> int:
    return int(time.time() * 1_000_000)


def iso_now() -> str:
    return time.strftime('%Y-%m-%dT%H:%M:%S')


# ---------------------------------------------------------------------------------------------------------------
# params: the core's rules (osacore::Params.load: the same keys, ranges and refusals)
# ---------------------------------------------------------------------------------------------------------------
class Params:
    def __init__(self, doc: dict | None = None):
        self.doc = {}               # the model rules as model_params.load reads them (settings.model_params)
        self.settings = dict(SETTINGS_DEFAULTS)
        if doc is not None:
            self._load(doc)

    def _load(self, doc) -> None:
        if not isinstance(doc, dict):
            raise ValueError('the params file is not a JSON object')
        for k, (lo, hi) in SETTINGS_RANGES.items():
            if k not in doc:
                continue
            v = doc[k]
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise ValueError(f'{k} must be a number')
            if not lo <= v <= hi:
                raise ValueError(f'{k} out of range')
            if k != 'min_score':
                if v != math.floor(v):
                    raise ValueError(f'{k} must be a whole number')
                v = int(v)
            else:
                v = float(v)
            self.settings[k] = v
        model = {k: v for k, v in doc.items() if k in model_params.DEFAULTS and k != 'sip'}
        model_params.load(model)    # raises ValueError on a bad value (the same checks as the C++ load)
        self.doc = model

    @property
    def version(self) -> int:
        return self.settings['version']

    def unknown(self, doc) -> list:
        return [k for k in (doc or {}) if k not in KNOWN]

    def settings_obj(self) -> Settings:
        s = Settings()
        s.fresh_bars = self.settings['fresh_bars']
        s.min_score = self.settings['min_score']
        s.min_bars = self.settings['min_bars']
        s.daytrade_lookback = self.settings['daytrade_lookback']
        s.model_params = self.doc or None
        return s


def defaults() -> dict:
    p = model_params.load({})
    out = dict(SETTINGS_DEFAULTS)
    out.update({k: p[k] for k in model_params.DEFAULTS if k != 'sip'})
    ints = ('version', 'fresh_bars', 'min_bars', 'daytrade_lookback', 'direction_votes')

    def num(k, v):                  # the C++ writes every other value as a double
        if k in ints:
            return int(v)
        if isinstance(v, list):
            return [[float(a), float(b)] for a, b in v]
        return float(v)
    return {k: num(k, out[k]) for k in DEFAULTS_ORDER}


def _stamp(path) -> tuple:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, -1)


class LiveParams:
    def __init__(self, path: str):
        self.path = path
        self.p = Params()
        self.stamp = None
        self.error = ''
        self.unknown: list = []
        self.from_file = False
        self._settings = self.p.settings_obj()

    @property
    def settings(self) -> Settings:
        return self._settings

    def refresh(self, force: bool) -> bool:
        """True when the params in use changed."""
        s = _stamp(self.path)
        if not force and s == self.stamp:
            return False
        self.stamp = s
        if s[1] < 0:                            # no file: the built-in rules
            changed = self.from_file or bool(self.error)
            if changed:
                self.p, self.from_file, self.unknown = Params(), False, []
                self._settings = self.p.settings_obj()
            self.error = ''
            return changed
        try:
            with open(self.path) as handle:
                doc = json.load(handle)
            q = Params(doc)
        except (OSError, ValueError) as error:
            self.error = str(error)
            log(f'params refused, the last good ones stay: {self.error}')
            return False
        self.p, self.unknown, self.error, self.from_file = q, q.unknown(doc), '', True
        self._settings = q.settings_obj()
        for k in self.unknown:
            log(f"params: unknown key '{k}' kept, not used")
        log(f'params version {q.version} in use ({self.path})')
        return True


# ---------------------------------------------------------------------------------------------------------------
# the row (osacore::analyze = engine.python_row with the feeder's news counts in place of the news frame)
# ---------------------------------------------------------------------------------------------------------------
def frame(bars: list) -> pd.DataFrame:
    """[[date, o, h, l, c, v, (final)], ...] -> the daily frame the model reads."""
    idx = pd.DatetimeIndex([b[0] for b in bars])
    a = np.array([[float(x) for x in b[1:6]] for b in bars], dtype=float).reshape(-1, 5)
    return pd.DataFrame(a, index=idx, columns=['Open', 'High', 'Low', 'Close', 'Volume'])


def info_of(inputs: dict) -> dict:
    """The profile fields (yfinance names) as osacore::Inputs reads them: finite numbers and strings only."""
    out = {}
    for k in ('floatShares', 'sharesShort', 'shortPercentOfFloat', 'shortRatio', 'marketCap'):
        v = (inputs or {}).get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            out[k] = float(v)
    for k in ('longName', 'shortName', 'sector', 'industry'):
        v = (inputs or {}).get(k)
        if isinstance(v, str):
            out[k] = v
    return out


def _int_of(inputs: dict, k: str) -> int:
    v = (inputs or {}).get(k)
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _str_of(inputs: dict, k: str) -> str:
    v = (inputs or {}).get(k)
    return v if isinstance(v, str) else ''


def analyze(ticker: str, bars: list, inputs: dict, settings: Settings) -> tuple[dict | None, str]:
    """(row, '') or (None, why)."""
    if len(bars) < settings.min_bars or len(bars) < 2:
        return None, f'only {len(bars)} bars, need at least {settings.min_bars}'
    df = calculate_indicators(frame(bars))
    m = measure(df, info_of(inputs), EMPTY_NEWS, settings)
    m.update({'News_Count': _int_of(inputs, 'news_count'), 'Tagged_News_Count': _int_of(inputs, 'tagged_news_count'),
              'Latest_News': _str_of(inputs, 'latest_news'), 'News_Tags': _str_of(inputs, 'news_tags')})
    s = score(m, settings)
    row = {'Ticker': ticker, **m, **s, **plan(m, s, settings), 'Reasons': reasons(m, s, settings),
           **daytrade.daily_profile(df, settings.daytrade_lookback)}
    return row, ''


def plain(v):
    """A JSON value as the C++ writes it: NaN / inf -> null, numpy scalars -> Python."""
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        v = float(v)
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    return v


def dumps(row: dict) -> str:
    return json.dumps(plain(row), ensure_ascii=False, allow_nan=False)


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f'{path.name}.tmp{os.getpid()}')
    with open(tmp, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------------------------------------------
# --batch
# ---------------------------------------------------------------------------------------------------------------
def batch(source: str, settings: Settings, out=None) -> int:
    out = out or sys.stdout
    handle = sys.stdin if source == '-' else None
    if handle is None:
        try:
            handle = open(source)
        except OSError:
            log(f'cannot read {source}')
            return 1
    with handle:
        for line in handle:
            if not line.strip():
                continue
            j = json.loads(line)
            t = j.get('t', '')
            row, why = analyze(t, j.get('bars') or [], j.get('inputs') or {}, settings)
            out.write(dumps(row if row is not None else {'Ticker': t, 'error': why}) + '\n')
    out.flush()
    return 0


def rows_for(items: list[dict], params_file=None) -> list[dict]:
    """engine.run_batch in process: rows for {'t', 'bars', 'inputs'} items (ValueError: the params refused)."""
    p = Params()
    if params_file:
        with open(params_file) as handle:
            p = Params(json.load(handle))
    settings = p.settings_obj()
    out = []
    for j in items:
        row, why = analyze(j.get('t', ''), j.get('bars') or [], j.get('inputs') or {}, settings)
        out.append(json.loads(dumps(row if row is not None else {'Ticker': j.get('t', ''), 'error': why})))
    return out


# ---------------------------------------------------------------------------------------------------------------
# the resident evaluator
# ---------------------------------------------------------------------------------------------------------------
def _devdb():
    from .cores import registry
    return registry._devdb()


def engine_home(var) -> Path:
    """DEV's engine folder (osa_devdb.engine_dir): $OSA_CORE_ENGINE_DIR, var/osa_core_engine when var is under
    $OSA_DEV_DATA, else $OSA_DEV_DATA/var/osa_core_engine."""
    return _devdb().engine_dir(var)


def market_binary() -> Path:
    cpp = os.environ.get('OSA_CPP_HOME') or str(REPO / 'cpp')
    return Path(cpp) / 'bin' / 'osa_market'


class Engine:
    def __init__(self, core: str, data: str, var: str, out_dir: str = '', params_file: str = '', max_wait: int = 60,
                 market: str | None = None):
        self.core, self.data, self.var = core, data, var
        self.state = engine_home(var) / core            # DEV's (never the main root's var: only its store is read)
        self.out_dir = Path(out_dir) if out_dir else self.state
        if not out_dir:
            _devdb().check_dev_write(self.state)
        self.state.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.max_wait = max_wait
        self.market = str(market or market_binary())
        self.store_dir = Path(var) / 'osa_market' / 'daily'
        self.params = LiveParams(params_file or str(self.state / 'params.json'))
        self.inputs_path = Path(data) / 'market' / 'inputs' / 'inputs.json'
        self.inputs_stamp = None
        self.inputs: dict = {}
        self.symbols: list = []
        self.inputs_updated = ''
        self.inputs_error = ''
        self.passes = 0
        self.last_gen = 0
        self.last_beat = 0
        self.last_status: dict = {}
        self._lock = None
        self.params.refresh(True)
        self.refresh_inputs()

    def lock(self) -> bool:
        self._lock = open(self.state / 'engine.lock', 'a')
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            log(f'core {self.core} already has an evaluator ({self.state}/engine.lock)')
            return False

    def refresh_inputs(self) -> bool:
        s = _stamp(self.inputs_path)
        if s == self.inputs_stamp:
            return False
        self.inputs_stamp = s
        if s[1] < 0:
            self.inputs_error = f'no inputs file {self.inputs_path}'
            return False
        try:
            with open(self.inputs_path) as handle:
                j = json.load(handle)
            syms = j.get('symbols') if isinstance(j, dict) else None
            if not isinstance(syms, dict):
                raise ValueError("no 'symbols' object")
            self.inputs = {k: (v if isinstance(v, dict) else {}) for k, v in syms.items()}
            self.symbols = list(syms)
            self.inputs_updated = j.get('updated', '') if isinstance(j.get('updated', ''), str) else ''
            self.inputs_error = ''
            return True
        except (OSError, ValueError) as error:
            self.inputs_error = f'inputs refused, the last good ones stay: {error}'
            log(self.inputs_error)
            return False

    def commit(self):
        """(generation, last_bar_us) from the store's commit block, else (0, 0)."""
        try:
            with open(self.store_dir / 'commit.bin', 'rb') as handle:
                raw = handle.read(COMMIT.size)
            c = COMMIT.unpack(raw)
        except (OSError, struct.error):
            return 0, 0
        return (c[2], c[6]) if c[0] == MCOMMIT_MAGIC else (0, 0)

    def export(self) -> tuple[dict | None, dict, str]:
        """(head, {ticker: bars}, error) from osa_market --export of the inputs' symbols."""
        if not os.access(self.market, os.X_OK):
            return None, {}, f'{self.market} not built (cmake --build cpp/build --target osa_market)'
        with tempfile.NamedTemporaryFile('w', prefix='.export_', dir=self.out_dir, delete=False) as handle:
            handle.write(''.join(t + '\n' for t in self.symbols))
            tickers = handle.name
        try:
            env = dict(os.environ, OSA_DATA=self.data, OSAvar=self.var)
            for attempt in range(3):
                done = subprocess.run([self.market, '--export', '--tickers-file', tickers, '--data', self.data,
                                       '--var', self.var], capture_output=True, text=True, env=env, timeout=120)
                if done.returncode != 2:     # 2: the store was busy (retried)
                    break
                time.sleep(0.05)
        except (OSError, subprocess.SubprocessError) as error:
            return None, {}, f'osa_market --export: {error}'
        finally:
            try:
                os.unlink(tickers)
            except OSError:
                pass
        if done.returncode == 2:
            return {}, None, 'store busy'
        if done.returncode != 0:
            return None, {}, (done.stderr.strip().splitlines() or [f'osa_market --export exited {done.returncode}'])[-1]
        lines = [json.loads(x) for x in done.stdout.splitlines() if x.strip()]
        head = lines[0] if lines else {}
        return head, {x['t']: x['bars'] for x in lines[1:]}, ''

    def base_status(self) -> dict:
        return {'core': self.core, 'pid': os.getpid(), 'started': iso_now(), 'pass': self.passes + 1,
                'params_version': self.params.p.version, 'params_file': self.params.path,
                'params_from_file': self.params.from_file, 'params_error': self.params.error,
                'params_unknown_keys': self.params.unknown, 'inputs_updated': self.inputs_updated,
                'inputs_error': self.inputs_error, 'symbols': len(self.symbols), 'heartbeat_us': now_us()}

    def write_status(self, s: dict) -> None:
        self.last_status = s
        write_atomic(self.out_dir / 'status.json', json.dumps(plain(s), indent=1) + '\n')
        self.beat()

    def beat(self) -> None:
        self.last_beat = now_us()
        write_atomic(self.out_dir / 'heartbeat', f'{self.last_beat // 1_000_000} {os.getpid()}\n')

    def pass_(self, why: str) -> bool:
        """One pass over every ticker: False when stopped part way."""
        t0 = now_us()
        status = self.base_status()
        status['reason'] = why
        gen, _ = self.commit()
        for _ in range(40):                     # odd: the writer is mid-commit (the C++ open waits too)
            if not gen & 1:
                break
            time.sleep(0.05)
            gen, _ = self.commit()
        head, bars_of, err = self.export()
        if head is None:
            status['error'] = err
            self.write_status(status)
            return True
        settings = self.params.settings
        rows, n, failed, missing, fails = [], 0, 0, 0, {}
        for t in self.symbols:
            if _stop:
                status['stopped'] = True
                break
            if bars_of is None:
                failed += 1
                fails[t] = 'store busy'
                continue
            bars = bars_of.get(t) or []
            if not bars:
                missing += 1
                continue
            try:
                row, reason = analyze(t, bars, self.inputs.get(t) or {}, settings)
            except Exception as error:      # noqa: BLE001 - one bad ticker never stops the pass
                row, reason = None, f'{type(error).__name__}: {error}'
            if row is None:
                failed += 1
                fails[t] = reason
                continue
            row['Engine_Core'] = self.core
            row['Engine_Params_Version'] = self.params.p.version
            row['Engine_Bar_Final'] = bool(bars[-1][6]) if len(bars[-1]) > 6 else True
            rows.append(dumps(row) + '\n')
            n += 1
        complete = not _stop
        t1 = now_us()
        if complete:
            write_atomic(self.out_dir / 'rows.jsonl', ''.join(rows))
        self.passes += 1
        status.update({'complete': complete, 'rows': n, 'failed': failed, 'no_bars': missing, 'failures': fails,
                       'pass_ms': (t1 - t0) / 1000.0, 'store_generation': gen,
                       'store_last_bar_us': (head or {}).get('last_bar_us', 0), 'finished': iso_now()})
        self.write_status(status)
        self.last_gen = gen
        return complete

    def wait(self) -> str:
        """Waits for a reason to run again: a store commit, new inputs, new params, a reload signal, or max_wait."""
        global _reload
        start = now_us()
        while not _stop:
            if _reload:
                _reload = False
                self.params.refresh(True)
                return 'reload signal'
            before = self.params.error
            if self.params.refresh(False):
                return 'params changed'
            if self.params.error != before:     # a refused file: say so at once (the last good params stay)
                s = dict(self.last_status)
                s['params_error'] = self.params.error
                s['params_unknown_keys'] = self.params.unknown
                self.write_status(s)
            if self.refresh_inputs():
                return 'inputs changed'
            gen, _ = self.commit()
            if gen and gen != self.last_gen and not gen & 1:
                return 'new bars'
            if now_us() - start >= self.max_wait * 1_000_000:
                return 'timer'
            if now_us() - self.last_beat > 5_000_000:
                self.beat()
            time.sleep(0.25)
        return ''


USAGE = ('osa_core_eval --core NAME --follow | --once [--output DIR] [--params FILE] [--max-wait SEC]\n'
         'osa_core_eval --batch FILE|- [--params FILE]\n'
         'osa_core_eval --defaults\n'
         '              [--data DIR] [--var DIR] [--market BIN]\n')


def main(argv=None) -> int:
    os.environ.setdefault('TZ', 'America/New_York')
    time.tzset()
    argv = list(sys.argv[1:] if argv is None else argv)
    mode = core = data = var = params_file = batch_file = out_dir = market = ''
    max_wait = 60
    i = 0
    while i < len(argv):
        a = argv[i]
        name = a.split('=', 1)[0]

        def val():
            nonlocal i
            if '=' in a:
                return a.split('=', 1)[1]
            i += 1
            return argv[i] if i < len(argv) else ''
        if name in ('--follow', '--once', '--defaults'):
            mode = name[2:]
        elif name == '--batch':
            mode, batch_file = 'batch', val()
        elif name == '--core':
            core = val()
        elif name == '--params':
            params_file = val()
        elif name == '--output':
            out_dir = val()
        elif name == '--data':
            data = val()
        elif name == '--var':
            var = val()
        elif name == '--market':
            market = val()
        elif name == '--max-wait':
            try:
                max_wait = int(val())
            except ValueError:
                max_wait = 0
        elif name in ('-h', '--help'):
            mode = 'help'
        else:
            log(f'unknown argument {a}')
            return 64
        i += 1
    if not mode or mode == 'help':
        sys.stdout.write(USAGE)
        return 64 if not mode else 0
    if mode == 'defaults':
        print(json.dumps(defaults(), indent=2))
        return 0
    if mode == 'batch':
        lp = LiveParams(params_file)
        if params_file:
            lp.refresh(True)
            if lp.error:
                return 2
        return batch(batch_file, lp.settings)
    if not core:
        log('--core NAME')
        return 64
    if not all(c.isalnum() or c in '_-' for c in core) or not core.isascii():
        log('bad core name')
        return 64
    data = data or os.environ.get('OSA_DATA') or str(Path.home() / 'osa_data')
    var = var or os.environ.get('OSAvar') or str(Path(data) / 'var')
    signal.signal(signal.SIGTERM, _on_term)
    signal.signal(signal.SIGINT, _on_term)
    signal.signal(signal.SIGHUP, _on_hup)
    try:
        e = Engine(core, data, var, out_dir, params_file, max_wait, market or None)
    except PermissionError as error:        # osa_devdb.DevWriteRefused: a state folder outside $OSA_DEV_DATA
        log(f'refused: {error}')
        return 1
    if not out_dir and not e.lock():
        return 3
    if mode == 'once':
        return 0 if e.pass_('once') else 1
    log(f'core {core} evaluating, pid {os.getpid()}')
    why = 'start'
    while not _stop:
        e.pass_(why)
        why = e.wait()
    log(f'core {core} stopped')
    return 0


if __name__ == '__main__':
    sys.exit(main())
