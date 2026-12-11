#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa_screener: the SIP screeners, one of them the primary (personal 12/02/2026).

personal 12/02/2026: "use different screeners with only 1 as the primary so we don't over tax the data feeds. And allow
the AI traders to run the primary screener on its own creating a new screener that can be used a primary. Also when
a non-AI primary is running allow the AI cores to suggest change with the option to change automatically." Then:
"only one AI can be the primary, we can start with claude AI" and "split the AI usage so ... the AI screen usage is
separate from the SIP/TAM/FAM trader usage allowing the screener to run on its own AI time frames".

A screener is a text file, <data>/etc/osa_screeners/<name>.json, holding the osa_sip_driver options ("args") of the
screens. <data>/etc/osa_screeners/primary.json names the primary: the production SIP manager runs the SIP screens with
the primary's args in place of its config extra_args (cpp/osa_managers/sip_manager.cpp), and only that run pulls from
the data feeds. The other screeners are idle; `preview NAME` applies one to the newest primary run's downloaded data
(no feed call).

primary.json:
  primary      the screener the SIP runs use
  mode         fixed (a person picks the primary) | ai (ai_core writes a new screener at its own times and it becomes
               the primary)
  ai_core      the one AI core that owns the AI screener (ai_core_a to start)
  suggestions  off | approve | auto: while mode is fixed, the AI turns the AI cores' screener suggestions
               (var/osa_agent_learning/screener_suggestions.jsonl) into setting changes; approve queues them
               (pending / approve / reject), auto applies them as a new screener that becomes the primary
  ai           the screener AI's own schedule and cost, apart from the trading agents' (its runs and costs.jsonl are
               in var/osa_screeners/ai/<day>/, never in a core's agent/ folder): backend (claude_code), model, days
               (all | weekdays), times ["HH:MM", ...] (each once a day, within the hour), windows
               [["HH:MM", "HH:MM", every_min], ...], hold [["HH:MM", "HH:MM"], ...] (no AI run, no change, on
               weekdays: the market session by default), max_cost_usd_per_day, timeout_sec, enabled

The SIP manager runs `osa_screener.sh ai-tick` every 5 minutes, every day (a daily_jobs entry with every_min); the
tick does nothing unless the screener AI is due. The AI only sets the screen filters in AI_FIELDS within their
limits: the counts that set the feed load and the run time (candidates, daytrade gainers, ...) stay the SIP
manager's. NOTICE: rules-based research, not financial advice.

DEV twin (osa_public, of osa_prod python/osa_screener/osa_screener.py): the same commands and files, with two roots.
  --data   the screener root this tool writes (etc/osa_screeners, var/osa_screeners). Default: osa_public's own root,
           $OSA_DEV_DATA (~/osa_public_data), so a DEV screener never changes the screens of production's runs; the
           main root ($OSA_CORE_MAIN_DATA / $OSAdata, ~/osa_data) only when flags/writers/osa_screeners names
           osa_public (the owner's choice, as when osa_public is made the primary download).
  --main   production's data, read only: the newest SIP run's downloaded rows (preview), the AI cores' screener
           suggestions and lessons, the AI core's playbook and KILL switch, and, for init, the SIP manager config and
           production's own screeners (copied into --data). Default: the main root; --data alone sets both.
A write into the main root's osa_screeners folders from osa_public without the writers flag is refused (SystemExit).
The osa_sip_driver option table comes from osa_sip.driver_settings (the Python source of prod's generated
sip_settings_defaults.h).
"""
import argparse
import csv
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

_PYTHON = Path(__file__).resolve().parents[1]          # the repo's python/ (osa_devdb) and python/osa_sip (osa_sip)
for _d in (_PYTHON, _PYTHON / 'osa_sip'):
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))
import osa_devdb  # noqa: E402

WRITE_FLAG = 'osa_screeners'     # flags/writers/osa_screeners: the repos that may write the main root's screeners

NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$')
STAMP_RE = re.compile(r'_\d{8}_\d{4}$')

# the Finviz average volume choices (the screens' "Over ..." filters)
FINVIZ_VOLUMES = ['Over 50K', 'Over 100K', 'Over 200K', 'Over 300K', 'Over 400K', 'Over 500K', 'Over 750K',
                  'Over 1M', 'Over 2M']

# the screen filters the AI may set: field -> (kind, low, high) for numbers, ('bool',), ('choice', [..])
AI_FIELDS = {
    'min_price': ('float', 0.01, 10000.0),
    'max_price': ('float', 0.0, 100000.0),              # 0 = no top
    'min_avg_volume': ('float', 0.0, 1e9),
    'include_etfs': ('bool',),
    'movers_screen': ('bool',),
    'movers_avg_volume': ('choice', FINVIZ_VOLUMES),
    'movers_min_rel_volume': ('float', 0.0, 100.0),
    'movers_min_price': ('float', 0.01, 10000.0),
    'movers_min_change': ('float', 0.0, 5.0),
    'gainers_screen': ('bool',),
    'gainers_avg_volume': ('choice', FINVIZ_VOLUMES),
    'gainers_min_price': ('float', 0.01, 10000.0),
    'alpaca_gainers': ('bool',),
    'alpaca_gainers_min_price': ('float', 0.01, 10000.0),
    'alpaca_gainers_min_dollar_volume': ('float', 0.0, 1e11),
    'alpaca_gainers_max_spread_pct': ('float', 0.1, 50.0),
    'session_gainer_min_move': ('float', 0.0, 10.0),
    'tech_gate': ('bool',),
}
# the counts the SIP manager's profiles and time estimates own (feed load, run time): never in an AI screener
MANAGER_FIELDS = {'candidates', 'daytrade_candidates', 'daytrade_mover_bars', 'daytrade_gainers', 'top',
                  'daytrade_top', 'source', 'bars_source', 'profile_source', 'finviz_tables'}

DEFAULT_PRIMARY = {
    '_about': 'The SIP screeners (python/osa_screener/osa_screener.py, docs/automation/osa_screener.md). primary: the '
              'screener the SIP runs use (the only one that pulls from the data feeds). mode fixed | ai. ai_core: the '
              'one AI core that owns the AI screener. suggestions off | approve | auto. ai: the screener AI\'s own '
              'schedule and cost cap, apart from the trading agents.',
    'primary': 'standard',
    'mode': 'fixed',
    'ai_core': 'ai_core_a',
    'suggestions': 'approve',
    'ai': {
        'enabled': True,
        'backend': 'claude_code',
        'model': 'claude-sonnet-5-5',
        'days': 'all',
        'times': ['08:00', '20:00'],
        'windows': [],
        'hold': [['09:30', '16:00']],
        'max_cost_usd_per_day': 2.0,
        'timeout_sec': 600,
    },
}


# ---------------------------------------------------------------------------------------------------------------
# paths and files
# ---------------------------------------------------------------------------------------------------------------
class Paths:
    """data: the screener root this tool writes; main: production's data, read only (DEV twin: two roots)."""

    def __init__(self, data: Path, repo: Path, main: Path = None):
        main = data if main is None else main
        self.data, self.repo, self.main = data, repo, main
        self.etc = data / 'etc' / 'osa_screeners'
        self.var = data / 'var' / 'osa_screeners'
        self.primary = self.etc / 'primary.json'
        self.pending = self.var / 'pending'
        self.history = self.var / 'history.jsonl'
        self.state = self.var / 'state.json'
        self.driver = main / 'var' / 'osa_sip_run_cpp' / 'driver'
        self.suggestions = main / 'var' / 'osa_agent_learning' / 'screener_suggestions.jsonl'
        self.lessons = main / 'var' / 'osa_agent_learning' / 'lessons.jsonl'

    def check_write(self) -> None:
        """osa_public writes the main root's screeners only when flags/writers/osa_screeners names it."""
        why = write_refusal(self.data)
        if why:
            raise SystemExit(f'ERROR - {why}')

    def screener(self, name: str) -> Path:
        if not NAME_RE.match(name or '') or name == 'primary':
            raise SystemExit(f'ERROR - bad screener name {name!r} (letters, digits, _ . -; not "primary")')
        return self.etc / f'{name}.json'


def _flag_names(path: Path) -> list:
    try:
        text = path.read_text(encoding='utf-8')
    except OSError:
        return []
    return [w for line in text.splitlines() if not line.lstrip().startswith('#')
            for w in line.replace(',', ' ').split()]


def dev_may_write_main() -> bool:
    return osa_devdb.repo_name() in _flag_names(osa_devdb.flags_dir() / 'writers' / WRITE_FLAG)


def write_refusal(data: Path) -> str:
    """'' when this repo may write the screener root `data`, else why not (DEV on the main root, no writers flag;
    unlike the other writers flags a missing file means no: primary.json sets the screens of production's runs)."""
    if not osa_devdb.is_dev():
        return ''
    main = osa_devdb.main_root()
    for sub in ('etc', 'var'):
        if osa_devdb._inside(data / sub / 'osa_screeners', main / sub):
            if dev_may_write_main():
                return ''
            return (f"{data}: osa_public does not write production's screeners "
                    f"({osa_devdb.flags_dir() / 'writers' / WRITE_FLAG} does not name it); "
                    f"its own root is {osa_devdb.dev_root()}")
    return ''


def default_roots(data_arg, main_arg) -> tuple:
    """(data, main): --data alone sets both (one root, as in PROD); DEV defaults to its own root for writes."""
    main = Path(main_arg).expanduser() if main_arg else None
    if data_arg:
        data = Path(data_arg).expanduser()
        return data, main or data
    main = main or osa_devdb.main_root()
    if osa_devdb.is_dev() and not dev_may_write_main():
        return osa_devdb.dev_root(), main
    return main, main


def now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()


def read_json(path: Path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    with open(tmp, 'w') as f:
        json.dump(obj, f, indent=1)
        f.write('\n')
    os.replace(tmp, path)


def append_jsonl(path: Path, rec) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'a') as f:
        f.write(json.dumps(rec, separators=(', ', ': ')) + '\n')


def read_jsonl(path: Path) -> list:
    out = []
    try:
        with open(path) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def load_primary(p: Paths) -> dict:
    cfg = read_json(p.primary)
    if not isinstance(cfg, dict):
        raise SystemExit(f'ERROR - {p.primary} is missing or not a JSON object (osa_screener.sh init makes it)')
    ai = dict(DEFAULT_PRIMARY['ai'])
    ai.update(cfg.get('ai') or {})
    cfg['ai'] = ai
    return cfg


# ---------------------------------------------------------------------------------------------------------------
# the driver's option table (DEV: osa_sip.driver_settings, the source of PROD's generated sip_settings_defaults.h)
# ---------------------------------------------------------------------------------------------------------------
_TABLES = None


def _tables() -> tuple:
    global _TABLES
    if _TABLES is None:
        try:
            from osa_sip import driver_settings
        except ImportError as e:
            raise SystemExit(f'ERROR - cannot load the osa_sip_driver option table (osa_sip.driver_settings): {e}')
        _TABLES = (driver_settings.settings_defaults(), driver_settings.settings_flags())
    return _TABLES


class Options:
    def __init__(self, repo: Path = None):
        defaults, flags = _tables()
        self.defaults = dict(defaults)
        self.flags = list(flags)
        self.by_opt = {f['opt']: f for f in self.flags}

    def parse(self, args: list) -> dict:
        """args -> {field: value} (the last one wins, as in the driver); SystemExit on an unknown or bad option."""
        out, i = {}, 0
        while i < len(args):
            a = args[i]
            f = self.by_opt.get(a)
            if f is None:
                raise ValueError(f'unknown osa_sip_driver option {a!r}')
            if f.get('takes'):
                if i + 1 >= len(args):
                    raise ValueError(f'{a} needs a value')
                v = args[i + 1]
                t = f.get('type')
                try:
                    v = float(v) if t == 'float' else int(v) if t == 'int' else v
                except ValueError:
                    raise ValueError(f'{a}: {args[i + 1]!r} is not a {t}')
                if f.get('choices') and v not in f['choices']:
                    raise ValueError(f'{a}: {v!r} is not one of {f["choices"]}')
                if f.get('split') and isinstance(v, str):
                    v = [x for x in v.split(',') if x]
                out[f['field']] = v
                i += 2
            else:
                out[f['field']] = f.get('value')
                i += 1
        return out

    def settings(self, args: list) -> dict:
        s = dict(self.defaults)
        s.update(self.parse(args))
        return s

    def build(self, fields: dict) -> list:
        """{field: value} -> args (booleans by their flag; a default bool needs no flag)."""
        out = []
        for field, v in fields.items():
            flags = [f for f in self.flags if f['field'] == field]
            if not flags:
                raise ValueError(f'no osa_sip_driver option sets {field!r}')
            if any(f.get('takes') for f in flags):
                f = next(f for f in flags if f.get('takes'))
                if isinstance(v, bool):
                    raise ValueError(f'{field} takes a value, not true/false')
                if isinstance(v, list):
                    v = ','.join(str(x) for x in v)
                if isinstance(v, float) and v.is_integer() and f.get('type') == 'int':
                    v = int(v)
                out += [f['opt'], _num_text(v)]
            else:
                if not isinstance(v, bool):
                    raise ValueError(f'{field} is true or false')
                match = [f for f in flags if f.get('value') == v]
                if match:
                    out.append(match[0]['opt'])
                elif self.defaults.get(field) != v:
                    raise ValueError(f'no osa_sip_driver option sets {field} to {v}')
        return out


def _num_text(v) -> str:
    if isinstance(v, float):
        return repr(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)
    return str(v)


def merge_args(opts: Options, base: list, changes: dict) -> list:
    """The base args with the changed fields' options dropped and the changes' options appended."""
    changed = set(changes)
    out, i = [], 0
    while i < len(base):
        f = opts.by_opt.get(base[i])
        n = 2 if f and f.get('takes') else 1
        if not (f and f['field'] in changed):
            out += base[i:i + n]
        i += n
    return out + opts.build(changes)


def check_ai_changes(opts: Options, changes) -> tuple:
    """(clean changes, problems): only AI_FIELDS within their limits."""
    clean, bad = {}, []
    if not isinstance(changes, dict):
        return {}, ['the changes are not a JSON object']
    for k, v in changes.items():
        spec = AI_FIELDS.get(k)
        if spec is None:
            bad.append(f'{k}: not a screen filter the AI may set' + (' (the SIP manager owns it)' if k in MANAGER_FIELDS else ''))
            continue
        if spec[0] == 'bool':
            if not isinstance(v, bool):
                bad.append(f'{k}: true or false')
                continue
        elif spec[0] == 'choice':
            if v not in spec[1]:
                bad.append(f'{k}: one of {spec[1]}')
                continue
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                bad.append(f'{k}: a number')
                continue
            v = float(v)
            if not (spec[1] <= v <= spec[2]):
                bad.append(f'{k}: {v} is outside {spec[1]}..{spec[2]}')
                continue
        clean[k] = v
    return clean, bad


def load_screener(p: Paths, opts: Options, name: str) -> dict:
    s = read_json(p.screener(name))
    if not isinstance(s, dict):
        raise SystemExit(f'ERROR - no screener {name} ({p.screener(name)})')
    args = s.get('args')
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise SystemExit(f'ERROR - {p.screener(name)}: "args" must be a list of strings')
    try:
        opts.parse(args)
    except ValueError as e:
        raise SystemExit(f'ERROR - {p.screener(name)}: {e}')
    return s


def save_screener(p: Paths, opts: Options, name: str, args: list, owner: str, parent, description: str,
                  reason: str = '') -> dict:
    opts.parse(args)
    path = p.screener(name)
    if path.exists():
        raise SystemExit(f'ERROR - screener {name} exists already')
    s = {'name': name, 'description': description, 'owner': owner, 'created': now_local().isoformat(timespec='seconds'),
         'parent': parent, 'args': args}
    if reason:
        s['reason'] = reason
    write_json(path, s)
    return s


def new_name(p: Paths, root: str) -> str:
    root = STAMP_RE.sub('', root)[:60]
    stamp = now_local().strftime('%Y%m%d_%H%M')
    name = f'{root}_{stamp}'
    k = 2
    while p.screener(name).exists():
        name = f'{root}_{stamp}_{k}'
        k += 1
    return name


def set_primary(p: Paths, opts: Options, name: str, by: str, reason: str = '') -> None:
    load_screener(p, opts, name)
    cfg = read_json(p.primary)
    if not isinstance(cfg, dict):
        raise SystemExit(f'ERROR - {p.primary} is missing (osa_screener.sh init)')
    old = cfg.get('primary')
    if old == name:
        print(f'{name} is the primary already')
        return
    cfg['primary'] = name
    write_json(p.primary, cfg)
    append_jsonl(p.history, {'time': now_local().isoformat(timespec='seconds'), 'action': 'set_primary', 'from': old,
                             'to': name, 'by': by, 'reason': reason})
    print(f'primary: {old} -> {name} (the next SIP run uses it)')


# ---------------------------------------------------------------------------------------------------------------
# preview: a screener on the newest run's downloaded rows (no feed call; the screens' filters, approximately)
# ---------------------------------------------------------------------------------------------------------------
def newest_run(p: Paths):
    runs = sorted(d for d in p.driver.glob('*') if (d / 'inputs' / 'gainers.csv').exists()) if p.driver.is_dir() else []
    return runs[-1] if runs else None


def _f(r, k):
    try:
        return float(r.get(k) or '')
    except ValueError:
        return None


VOL = {v: float(v.split()[1].replace('K', 'e3').replace('M', 'e6')) for v in FINVIZ_VOLUMES}


def preview(p: Paths, opts: Options, args: list, top: int = 15) -> dict:
    run = newest_run(p)
    if run is None:
        return {'error': 'no SIP run with downloaded screens yet'}
    s = opts.settings(args)
    rows = []
    for name in ('gainers.csv', 'universe.csv'):
        try:
            with open(run / 'inputs' / name, newline='') as f:
                rows += [dict(r, _file=name) for r in csv.DictReader(f)]
        except OSError:
            pass
    seen, keep = set(), []
    for r in rows:
        t = (r.get('Ticker') or '').strip().upper()
        price, avgv, chg = _f(r, 'Price'), _f(r, 'Avg_Volume'), _f(r, 'Change')
        src = r.get('Source') or ''
        if not t or t in seen or price is None:
            continue
        if 'Alpaca' in src:
            if not s.get('alpaca_gainers'):
                continue
            dv = _f(r, 'Dollar_Volume')
            sp = _f(r, 'Spread_Pct')
            ok = price >= s['alpaca_gainers_min_price'] and (dv is None or dv >= s['alpaca_gainers_min_dollar_volume']) \
                and (sp is None or sp <= s['alpaca_gainers_max_spread_pct'])
        elif 'gainers' in src:
            ok = s.get('gainers_screen', True) and price >= s['gainers_min_price'] and \
                (avgv is None or avgv >= VOL.get(s['gainers_avg_volume'], 0))
        elif 'movers' in src:
            rv = _f(r, 'Rel_Volume')
            ok = s.get('movers_screen', True) and price >= s['movers_min_price'] and \
                (avgv is None or avgv >= VOL.get(s['movers_avg_volume'], 0)) and \
                (rv is None or rv >= s['movers_min_rel_volume']) and (chg is None or abs(chg) >= s['movers_min_change'])
        else:
            ok = price >= s['min_price'] and (avgv is None or avgv >= s['min_avg_volume'])
        if ok and s['max_price'] and price > s['max_price']:
            ok = False
        if ok:
            seen.add(t)
            keep.append((t, price, chg, _f(r, 'Market_Cap'), avgv, src))
    buckets = {'under_1': 0, '1_to_3': 0, '3_to_10': 0, '10_to_50': 0, 'over_50': 0}
    for _, price, *_ in keep:
        b = 'under_1' if price < 1 else '1_to_3' if price < 3 else '3_to_10' if price < 10 else '10_to_50' if price < 50 else 'over_50'
        buckets[b] += 1
    caps = {'under_50M': 0, '50M_to_300M': 0, '300M_to_2B': 0, 'over_2B': 0, 'unknown': 0}
    for k in keep:
        mc = k[3]
        c ='unknown' if mc is None else 'under_50M' if mc < 5e7 else '50M_to_300M' if mc < 3e8 else '300M_to_2B' if mc < 2e9 else 'over_2B'
        caps[c] += 1
    gainers = sorted((k for k in keep if k[2] is not None), key=lambda k: -k[2])[:top]
    return {'run': run.name, 'stocks': len(keep), 'by_price': buckets, 'by_market_cap': caps,
            'top_gainers': [{'ticker': t, 'price': pr, 'change': round(c, 4), 'market_cap': mc, 'avg_volume': av}
                            for t, pr, c, mc, av, _ in gainers]}


# ---------------------------------------------------------------------------------------------------------------
# the screener AI: its own schedule, folder and cost (never a trading agent's)
# ---------------------------------------------------------------------------------------------------------------
def _hhmm(s: str) -> int:
    h, m = s.split(':')
    return int(h) * 60 + int(m)


def in_hold(ai: dict, t: dt.datetime) -> bool:
    if t.weekday() >= 5:
        return False
    m = t.hour * 60 + t.minute
    return any(_hhmm(a) <= m < _hhmm(b) for a, b in (ai.get('hold') or []))


def due_slot(ai: dict, state: dict, t: dt.datetime):
    """The schedule slot due now ('' = none): a "times" entry once a day within its hour, or a window's every_min."""
    if ai.get('days', 'all') == 'weekdays' and t.weekday() >= 5:
        return ''
    if in_hold(ai, t):
        return ''
    day, m = t.date().isoformat(), t.hour * 60 + t.minute
    done = state.get('slots', {})
    for at in ai.get('times') or []:
        if _hhmm(at) <= m < _hhmm(at) + 60 and done.get(f'time {at}') != day:
            return f'time {at}'
    last = state.get('last_run', 0)
    for w in ai.get('windows') or []:
        a, b, every = w[0], w[1], (w[2] if len(w) > 2 else 60)
        if _hhmm(a) <= m < _hhmm(b) and time.time() - last >= 60 * float(every):
            return f'window {a}-{b}'
    return ''


def ai_folder(p: Paths, t: dt.datetime) -> Path:
    return p.var / 'ai' / t.date().isoformat()


def cost_today(folder: Path) -> float:
    return sum(r.get('cost_usd', 0) for r in read_jsonl(folder / 'costs.jsonl') if isinstance(r.get('cost_usd'), (int, float)))


def claude_bin() -> str:
    found = shutil.which('claude')
    if found:
        return found
    local = Path.home() / '.local' / 'bin' / 'claude'
    return str(local) if local.exists() else 'claude'


def run_ai(p: Paths, ai: dict, point: str, prompt: str, context: dict, folder: Path) -> tuple:
    """(decision or None, why). The claude_code backend: headless `claude -p`, read the folder, write one file."""
    if ai.get('backend', 'claude_code') != 'claude_code':
        return None, f'backend {ai.get("backend")!r} is not supported for the screener AI (claude_code)'
    folder.mkdir(parents=True, exist_ok=True)
    stamp = now_local().strftime('%Y%m%d_%H%M%S')
    ctx = folder / f'context_{point}_{stamp}.json'
    dec = folder / f'decision_{point}_{stamp}.json'
    write_json(ctx, context)
    fa = str(folder.resolve())
    argv = [claude_bin(), '-p',
            prompt + f'\n\nThe context file is {fa}/{ctx.name}. Write your decision as JSON to {fa}/{dec.name} and nothing else.',
            '--output-format', 'json', '--strict-mcp-config',
            '--allowedTools', f'Read(/{fa}/**)', f'Edit(/{fa}/{dec.name})', f'Write(/{fa}/{dec.name})',
            '--disallowedTools', 'Bash', 'WebFetch', 'WebSearch', 'NotebookEdit']
    if ai.get('model'):
        argv += ['--model', str(ai['model'])]
    t0 = time.time()
    try:
        r = subprocess.run(argv, cwd=fa, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                           timeout=float(ai.get('timeout_sec') or 600), start_new_session=True)
        rc, out, err = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        rc, out, err = -9, '', 'timed out'
    except FileNotFoundError as e:
        return None, f'cannot start claude: {e}'
    append_jsonl(folder / 'runs.log', {'time': now_local().isoformat(timespec='seconds'), 'point': point, 'rc': rc,
                                       'sec': round(time.time() - t0, 1), 'context': ctx.name,
                                       'stdout': out[-4000:], 'stderr': err[-2000:]})
    try:
        cost = json.loads(out).get('total_cost_usd')
        if isinstance(cost, (int, float)):
            append_jsonl(folder / 'costs.jsonl', {'time': now_local().isoformat(timespec='seconds'), 'point': point,
                                                  'backend': 'claude_code', 'cost_usd': cost})
    except (ValueError, AttributeError):
        pass
    if rc != 0:
        return None, f'claude exit {rc}: {err[-300:]}'
    try:
        text = dec.read_text().strip()
    except OSError:
        return None, 'no decision file written'
    if text.startswith('```'):
        text = text.strip('`').split('\n', 1)[-1].rsplit('```', 1)[0]
    try:
        d = json.loads(text)
    except ValueError as e:
        return None, f'the decision is not JSON: {e}'
    return (d, '') if isinstance(d, dict) else (None, 'the decision is not a JSON object')


def prompt_text(p: Paths, name: str) -> str:
    return (p.repo / 'python' / 'osa_screener' / 'prompts' / f'{name}.md').read_text()


def ai_fields_doc(opts: Options, current: dict) -> dict:
    out = {}
    for k, spec in AI_FIELDS.items():
        d = {'now': current.get(k), 'default': opts.defaults.get(k)}
        if spec[0] == 'bool':
            d['type'] = 'true/false'
        elif spec[0] == 'choice':
            d['choices'] = spec[1]
        else:
            d['range'] = [spec[1], spec[2]]
        out[k] = d
    return out


def core_record(p: Paths, core: str) -> dict:
    """The owning AI core's own learning: its playbook and its newest lessons (the AI's own results)."""
    root = p.main / 'cores' / core
    out = {'core': core}
    try:
        out['playbook'] = (root / 'agent' / 'playbook.md').read_text()[-6000:]
    except OSError:
        out['playbook'] = ''
    out['lessons'] = [{'time': r.get('time'), 'ticker': r.get('ticker'), 'text': (r.get('text') or '')[:400]}
                      for r in read_jsonl(p.lessons) if r.get('core') == core][-40:]
    return out


def base_context(p: Paths, opts: Options, cfg: dict) -> dict:
    prim = load_screener(p, opts, cfg['primary'])
    settings = opts.settings(prim['args'])
    return {
        'now': now_local().isoformat(timespec='seconds'),
        'primary': {'name': prim['name'], 'description': prim.get('description', ''), 'args': prim['args'],
                    'owner': prim.get('owner')},
        'filters_you_may_set': ai_fields_doc(opts, settings),
        'manager_owned_counts': {k: settings.get(k) for k in sorted(MANAGER_FIELDS) if k in settings},
        'primary_preview_newest_run': preview(p, opts, prim['args']),
        'history': read_jsonl(p.history)[-15:],
    }


def ai_tick(p: Paths, opts: Options, force: str = '') -> int:
    if not p.primary.exists():          # no screeners set up here (osa_screener.sh init): nothing to do
        return 0
    cfg = load_primary(p)
    ai = cfg['ai']
    t = now_local()
    state = read_json(p.state, {}) or {}
    if not ai.get('enabled', True) and not force:
        return 0
    slot = force or due_slot(ai, state, t)
    if not slot:
        return 0
    mode = cfg.get('mode', 'fixed')
    sugg = cfg.get('suggestions', 'approve')
    folder = ai_folder(p, t)
    # the slot is marked first: one try per slot, even when the run fails
    state.setdefault('slots', {})[slot] = t.date().isoformat()
    state['last_run'] = time.time()
    cap = float(ai.get('max_cost_usd_per_day') or 0)
    if cap > 0 and cost_today(folder) >= cap:
        print(f'{slot}: the screener AI\'s daily cost cap ${cap:g} is reached; no run')
        write_json(p.state, state)
        return 0
    core = cfg.get('ai_core') or 'ai_core_a'
    if (p.main / 'cores' / core / 'agent' / 'KILL').exists():
        print(f'{slot}: {core} has its agent KILL switch set; no screener AI run')
        write_json(p.state, state)
        return 0
    ctx = base_context(p, opts, cfg)
    ctx['your_core'] = core_record(p, core)
    if mode == 'ai':
        if in_hold(ai, t):
            print(f'{slot}: in the hold window (the market session): no AI screener run')
            write_json(p.state, state)
            return 0
        ctx['suggestions_from_ai_cores'] = read_jsonl(p.suggestions)[-40:]
        write_json(p.state, state)
        d, why = run_ai(p, ai, 'screener', prompt_text(p, 'screener_ai'), ctx, folder)
        if d is None:
            print(f'{slot}: screener AI run failed: {why}')
            return 1
        return apply_ai_decision(p, opts, cfg, core, d)
    if sugg == 'off':
        write_json(p.state, state)
        return 0
    since = state.get('suggestions_seen', '')
    new = [r for r in read_jsonl(p.suggestions) if (r.get('time') or '') > since]
    if not new:
        print(f'{slot}: no new screener suggestions from the AI cores')
        write_json(p.state, state)
        return 0
    state['suggestions_seen'] = max(r.get('time') or '' for r in new)
    write_json(p.state, state)
    ctx['new_suggestions_from_ai_cores'] = new[-60:]
    ctx['suggestions_mode'] = sugg
    d, why = run_ai(p, ai, 'suggest', prompt_text(p, 'screener_suggest'), ctx, folder)
    if d is None:
        print(f'{slot}: screener suggestion run failed: {why}')
        return 1
    return apply_suggestion(p, opts, cfg, core, d, sugg)


def apply_ai_decision(p: Paths, opts: Options, cfg: dict, core: str, d: dict) -> int:
    changes, bad = check_ai_changes(opts, d.get('settings') or {})
    if bad:
        print('the AI\'s settings that were refused: ' + '; '.join(bad))
    if not changes:
        print('the screener AI kept the primary as it is: ' + str(d.get('reason', ''))[:300])
        return 0
    if in_hold(cfg['ai'], now_local()):
        print('in the hold window (the market session): the AI screener is not changed now')
        return 0
    base = load_screener(p, opts, cfg['primary'])
    args = merge_args(opts, base['args'], changes)
    if opts.parse(args) == opts.parse(base['args']):
        print('the AI\'s settings are the primary\'s already')
        return 0
    short = 'claude' if core.startswith('claude') else core.replace('_ai_trader', '')
    name = new_name(p, f'ai_{short}')
    save_screener(p, opts, name, args, core, base['name'], str(d.get('description') or 'AI screener')[:300],
                  str(d.get('reason') or '')[:1000])
    set_primary(p, opts, name, core, str(d.get('reason') or '')[:300])
    return 0


def apply_suggestion(p: Paths, opts: Options, cfg: dict, core: str, d: dict, sugg: str) -> int:
    changes, bad = check_ai_changes(opts, d.get('changes') or {})
    if bad:
        print('suggested changes that were refused: ' + '; '.join(bad))
    if not changes:
        print('no setting change suggested: ' + str(d.get('reason', ''))[:300])
        return 0
    base = load_screener(p, opts, cfg['primary'])
    rec = {'id': now_local().strftime('%Y%m%d_%H%M%S'), 'time': now_local().isoformat(timespec='seconds'), 'by': core,
           'screener': base['name'], 'changes': changes, 'reason': str(d.get('reason') or '')[:1000],
           'from_suggestions': d.get('from_suggestions'), 'status': 'pending'}
    if sugg == 'auto' and not in_hold(cfg['ai'], now_local()):
        rec['status'] = 'applied'
        rec['new_screener'] = do_apply(p, opts, base, changes, core, rec['reason'])
    write_json(p.pending / f'{rec["id"]}.json', rec)
    print(f'suggestion {rec["id"]} {rec["status"]}: {json.dumps(changes)}')
    return 0


def do_apply(p: Paths, opts: Options, base: dict, changes: dict, by: str, reason: str) -> str:
    args = merge_args(opts, base['args'], changes)
    name = new_name(p, base['name'])
    save_screener(p, opts, name, args, base.get('owner') or 'personal', base['name'],
                  base.get('description', ''), f'{by}: {reason}'[:1000])
    set_primary(p, opts, name, by, reason[:300])
    return name


# ---------------------------------------------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------------------------------------------
def cmd_init(p: Paths, opts: Options, a) -> int:
    p.etc.mkdir(parents=True, exist_ok=True)
    made = []
    main_etc = p.main / 'etc' / 'osa_screeners'
    if os.path.realpath(main_etc) != os.path.realpath(p.etc) and main_etc.is_dir():
        # DEV: start as a twin of production's screeners (production's files are only read)
        for f in sorted(main_etc.glob('*.json')):
            dest = p.etc / f.name
            s = read_json(f)
            if not dest.exists() and isinstance(s, dict) and (f.name == 'primary.json' or NAME_RE.match(f.stem)):
                write_json(dest, s)
                made.append(f'{f.stem} (from production)')
    cfg = read_json(p.main / 'etc' / 'osa_sip_manager' / 'config.json', {}) or {}
    std = p.screener('standard')
    if not std.exists():
        save_screener(p, opts, 'standard', [str(x) for x in cfg.get('extra_args') or []], 'personal', None,
                      'The production SIP screens as they were on 12/02/2026 (the SIP manager config extra_args)')
        made.append('standard')
    core = read_json(p.main / 'cores' / 'personal' / 'core.json', {}) or {}
    if not p.screener('personal').exists() and core:
        save_screener(p, opts, 'personal', [str(x) for x in core.get('sip_settings') or []], 'personal', None,
                      'The personal core\'s screens (its core.json sip_settings, 12/02/2026)')
        made.append('personal')
    if not p.primary.exists():
        write_json(p.primary, DEFAULT_PRIMARY)
        append_jsonl(p.history, {'time': now_local().isoformat(timespec='seconds'), 'action': 'init', 'from': None,
                                 'to': 'standard', 'by': os.environ.get('USER', '?'), 'reason': 'osa_screener init'})
        made.append('primary.json')
    print('made: ' + (', '.join(made) if made else 'nothing (all there already)'))
    return 0


def cmd_list(p: Paths, opts: Options, a) -> int:
    cfg = load_primary(p)
    print(f'primary {cfg["primary"]}  mode {cfg.get("mode")}  ai_core {cfg.get("ai_core")}  suggestions {cfg.get("suggestions")}')
    for f in sorted(p.etc.glob('*.json')):
        if f.name == 'primary.json':
            continue
        s = read_json(f, {}) or {}
        mark = '*' if f.stem == cfg['primary'] else ' '
        print(f'{mark} {f.stem:36} {str(s.get("owner", "")):24} {s.get("created", "")[:16]}  {" ".join(s.get("args") or [])}')
    return 0


def cmd_show(p: Paths, opts: Options, a) -> int:
    name = a.name or load_primary(p)['primary']
    s = load_screener(p, opts, name)
    print(json.dumps(s, indent=1))
    changed = opts.parse(s['args'])
    print('settings it changes from the driver defaults: ' + json.dumps(changed))
    return 0


def cmd_preview(p: Paths, opts: Options, a) -> int:
    name = a.name or load_primary(p)['primary']
    print(json.dumps(preview(p, opts, load_screener(p, opts, name)['args'], a.top), indent=1))
    return 0


def cmd_validate(p: Paths, opts: Options, a) -> int:
    cfg = load_primary(p)
    names = [a.name] if a.name else [f.stem for f in sorted(p.etc.glob('*.json')) if f.name != 'primary.json']
    for n in names:
        load_screener(p, opts, n)
        print(f'{n}: ok')
    load_screener(p, opts, cfg['primary'])
    if cfg.get('mode') not in ('fixed', 'ai') or cfg.get('suggestions') not in ('off', 'approve', 'auto'):
        raise SystemExit('ERROR - primary.json: mode is fixed | ai, suggestions off | approve | auto')
    print(f'primary {cfg["primary"]}: ok')
    return 0


def cmd_set_primary(p: Paths, opts: Options, a) -> int:
    set_primary(p, opts, a.name, os.environ.get('USER', 'personal'), a.reason or '')
    return 0


def cmd_setting(p: Paths, opts: Options, a) -> int:
    cfg = read_json(p.primary)
    if not isinstance(cfg, dict):
        raise SystemExit('ERROR - no primary.json (osa_screener.sh init)')
    old = cfg.get(a.key)
    cfg[a.key] = a.value
    write_json(p.primary, cfg)
    append_jsonl(p.history, {'time': now_local().isoformat(timespec='seconds'), 'action': a.key, 'from': old,
                             'to': a.value, 'by': os.environ.get('USER', 'personal'), 'reason': ''})
    print(f'{a.key}: {old} -> {a.value}')
    return 0


def cmd_new(p: Paths, opts: Options, a) -> int:
    base = load_screener(p, opts, a.base or load_primary(p)['primary'])
    try:
        args = merge_args(opts, base['args'], opts.parse(a.args or []))
        save_screener(p, opts, a.name, args, os.environ.get('USER', 'personal'), base['name'], a.description or '')
    except ValueError as e:
        raise SystemExit(f'ERROR - {e}')
    print(f'made {a.name}: {" ".join(args)}')
    return 0


def cmd_pending(p: Paths, opts: Options, a) -> int:
    for f in sorted(p.pending.glob('*.json')):
        r = read_json(f, {}) or {}
        if a.all or r.get('status') == 'pending':
            print(f'{r.get("id")}  {r.get("status"):9} {r.get("by")}  on {r.get("screener")}: {json.dumps(r.get("changes"))}\n'
                  f'    {r.get("reason", "")[:300]}')
    return 0


def _pending(p: Paths, pid: str) -> tuple:
    f = p.pending / f'{pid}.json'
    r = read_json(f)
    if not isinstance(r, dict):
        raise SystemExit(f'ERROR - no suggestion {pid}')
    if r.get('status') != 'pending':
        raise SystemExit(f'ERROR - suggestion {pid} is {r.get("status")} already')
    return f, r


def cmd_approve(p: Paths, opts: Options, a) -> int:
    f, r = _pending(p, a.id)
    cfg = load_primary(p)
    base = load_screener(p, opts, cfg['primary'])
    if base['name'] != r['screener']:
        print(f'note: the suggestion was made on {r["screener"]}; it is applied to the primary now, {base["name"]}')
    r['new_screener'] = do_apply(p, opts, base, r['changes'], f'{os.environ.get("USER", "personal")} approved {r["by"]}',
                                 r.get('reason', ''))
    r['status'], r['decided'] = 'approved', now_local().isoformat(timespec='seconds')
    write_json(f, r)
    return 0


def cmd_reject(p: Paths, opts: Options, a) -> int:
    f, r = _pending(p, a.id)
    r['status'], r['decided'] = 'rejected', now_local().isoformat(timespec='seconds')
    write_json(f, r)
    print(f'suggestion {a.id} rejected')
    return 0


def cmd_revert(p: Paths, opts: Options, a) -> int:
    cur = load_primary(p)['primary']
    for h in reversed(read_jsonl(p.history)):
        if h.get('action') == 'set_primary' and h.get('to') == cur and h.get('from'):
            set_primary(p, opts, h['from'], os.environ.get('USER', 'personal'), f'revert from {cur}')
            return 0
    raise SystemExit(f'ERROR - no earlier primary recorded before {cur}')


def cmd_ai_tick(p: Paths, opts: Options, a) -> int:
    if not p.primary.exists():          # no screeners set up in this root: nothing to do, nothing written
        return 0
    # one tick at a time (a slow AI run outlasts the 5 minute tick); the lock is in this tool's own root
    p.var.mkdir(parents=True, exist_ok=True)
    with open(p.var / 'ai_tick.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        return ai_tick(p, opts, 'by hand' if a.now else '')


def cmd_args(p: Paths, opts: Options, a) -> int:
    """The primary's args, one per line (what the SIP manager reads)."""
    for x in load_screener(p, opts, load_primary(p)['primary'])['args']:
        print(x)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='osa_screener', description=__doc__.split('\n')[0])
    ap.add_argument('--data', help='the screener root this tool writes (default: osa_public\'s own root, $OSA_DEV_DATA; '
                                   'the main root only with flags/writers/osa_screeners naming osa_public)')
    ap.add_argument('--main', help='production\'s data, read only (default: the main root; --data alone sets both)')
    ap.add_argument('--repo', default=os.environ.get('OSA_PUBLIC_REPO') or str(Path(__file__).resolve().parents[2]))
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('init', help='make standard, personal and primary.json (never overwrites)').set_defaults(fn=cmd_init)
    sub.add_parser('list', help='the screeners, * = the primary').set_defaults(fn=cmd_list)
    for n, fn, h in (('show', cmd_show, 'one screener (default the primary)'),
                     ('validate', cmd_validate, 'check the files (all, or NAME)')):
        s = sub.add_parser(n, help=h)
        s.add_argument('name', nargs='?')
        s.set_defaults(fn=fn)
    s = sub.add_parser('preview', help='a screener on the newest run\'s downloaded rows (no feed call)')
    s.add_argument('name', nargs='?')
    s.add_argument('--top', type=int, default=15)
    s.set_defaults(fn=cmd_preview)
    s = sub.add_parser('set-primary', help='make NAME the primary (the next SIP run uses it)')
    s.add_argument('name')
    s.add_argument('--reason')
    s.set_defaults(fn=cmd_set_primary)
    s = sub.add_parser('mode', help='fixed | ai')
    s.add_argument('value', choices=['fixed', 'ai'])
    s.set_defaults(fn=cmd_setting, key='mode')
    s = sub.add_parser('suggestions', help='off | approve | auto')
    s.add_argument('value', choices=['off', 'approve', 'auto'])
    s.set_defaults(fn=cmd_setting, key='suggestions')
    s = sub.add_parser('new', help='a new screener from BASE (default the primary) plus driver options')
    s.add_argument('name')
    s.add_argument('--base')
    s.add_argument('--description')
    s.add_argument('args', nargs=argparse.REMAINDER)
    s.set_defaults(fn=cmd_new)
    s = sub.add_parser('pending', help='the AI\'s suggested changes waiting for approval')
    s.add_argument('--all', action='store_true')
    s.set_defaults(fn=cmd_pending)
    for n, fn in (('approve', cmd_approve), ('reject', cmd_reject)):
        s = sub.add_parser(n)
        s.add_argument('id')
        s.set_defaults(fn=fn)
    sub.add_parser('revert', help='back to the primary before the current one').set_defaults(fn=cmd_revert)
    s = sub.add_parser('ai-tick', help='the screener AI when it is due (the SIP manager runs this every 5 min)')
    s.add_argument('--now', action='store_true', help='run the AI now (ignores the schedule, not the cost cap)')
    s.set_defaults(fn=cmd_ai_tick)
    sub.add_parser('args', help='the primary\'s driver options, one per line').set_defaults(fn=cmd_args)
    a = ap.parse_args(argv)
    if a.cmd == 'new' and a.args and a.args[0] == '--':
        a.args = a.args[1:]
    data, main = default_roots(a.data, a.main)
    p = Paths(data, Path(a.repo), main)
    if a.cmd in WRITES:
        p.check_write()
    opts = Options(p.repo)
    return a.fn(p, opts, a)


# the commands that write the screener root (list, show, preview, validate, pending and args only read)
WRITES = {'init', 'set-primary', 'mode', 'suggestions', 'new', 'approve', 'reject', 'revert', 'ai-tick'}


if __name__ == '__main__':
    sys.exit(main())
