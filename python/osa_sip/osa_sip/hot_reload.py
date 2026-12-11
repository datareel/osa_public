# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA hot reload: parameters re-read while the processes run, the audit table of who reads what and when a change
takes effect, and the code-file table of a per-core hot update (design rule 11/03: "we need to be able to do a hot core
update without restarting everything", "the cores need to re-read params in real time").

One table, three users, so they cannot drift:
  - the long-running processes (the SIP, trader, regression and news managers) watch their files with Watcher (an
    mtime check each loop tick), validate a changed file with the same loader they start with, keep the last good
    configuration on an error, and log "settings reloaded ... key old -> new" (plus a record, below);
  - every trader run (cycle, fast pass, flatten, night, report) notes the trading profile it loaded
    (note_trade_settings): a changed file gets the same record and log line, a broken one falls back to the last
    good copy (paper / virtual / dry run only; live refuses as before);
  - osa_param_check.sh (python -m osa_sip.hot_reload check) reads SOURCES to say HOT or RESTART NEEDED for a change,
    and the records to confirm a running process picked it up; osa_update.sh core-update reads CODE_TABLE (classify)
    to decide whether a pull is core-only.

Records: <data root>/var/hot_reload/loads.jsonl (one JSON line per load: at start and on every change, with the
changed keys old -> new) and <data root>/var/hot_reload/state/<process>.json (what that process last loaded: the
file's sha and values). The data root is the core's: osa_data for the production core, osa_data/cores/<name> for a
dev core. var/ is temporary (not backed up): losing it only loses the history, never a setting.

Standard library only (the managers run on the system python3). Nothing here edits a settings file.
"""

import argparse
import copy
import datetime
import fnmatch
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import time

from . import trader_names     # the trader wrappers' names (old and new; PROD's own)

log = logging.getLogger('osa_sip.hot_reload')

HOT, CORE, FULL = 'hot', 'core restart', 'full restart'
ORDER = {HOT: 0, CORE: 1, FULL: 2}

# ------------------------------------------------------------------------------------------------------------------
# The audit table: every parameter source a running OSA process reads, who reads it, when a change takes effect,
# and what it was before the 11/03 hot reload work ("before"). restart: keys of the source that still need a restart
# ({key: (CORE or FULL, why)}); every other key is HOT within `within_sec` of the write.
# path: relative to the core's data root ({mode}: paper / virtual / ...; {api}: webull / ...; {core}: the core).
# ------------------------------------------------------------------------------------------------------------------
SOURCES = {
    'trade_settings': {
        'title': "trading profile (trade_settings_paper.json: every TradeSettings key - stops, sizing, toxicity "
                 "points, pre_buy_profiles / grid weights, personal_quota_*, china_timing_*, candle_*, *_kill flags)",
        'paths': ['trading/trade_settings_paper.json', 'trading/{api}/trade_settings_paper.json',
                  'trading/trade_settings.json'],
        'readers': "every trader run (cycle / flatten / night / report: a fresh process each run; a fast pass: a fresh "
                   "process or, paper, one pass in the persistent fast worker, which calls broker/cli.main again); the "
                   "trader manager (news_overnight for the night slot)",
        'within_sec': 300, 'when': 'the next trader run: the next 5 minute cycle (a fast pass within 30 s while '
                                   'something is held or working); the trader manager on its next 1 s tick',
        'before': "already per run (no restart); the trader manager cached news_overnight 60 s (TTL); a broken file "
                  "failed every cycle (rc 2: no exits managed) - now the last good copy is used and the error logged",
        'validate': 'trade', 'restart': {},
        'process': 'trader',
    },
    'api_settings': {
        'title': "a broker API's settings (trading/<api>/api_settings.json: rate share, enabled)",
        'paths': ['trading/{api}/api_settings.json'],
        'readers': 'every trader run and fast pass (make_broker reads it before the credentials)',
        'within_sec': 300, 'when': 'the next trader run / fast pass',
        'before': 'already per run', 'validate': 'json', 'restart': {}, 'process': 'trader',
    },
    'kill_flags': {
        'title': 'kill switches (trading/KILL, trading/KILL_<mode>)',
        'paths': ['trading/KILL', 'trading/KILL_{mode}'],
        'readers': 'every trader run and fast pass (the kill check comes first)',
        'within_sec': 300, 'when': 'the next trader run / fast pass', 'before': 'already per run',
        'validate': 'flag', 'restart': {}, 'process': 'trader',
    },
    'trader_manager_config': {
        'title': "trader manager config (etc/osa_sip_trader_manager/<mode>/config.json: cycle grid, fast_sec, "
                 "timeouts, fast_worker, night_cycles, gate)",
        'paths': ['etc/osa_sip_trader_manager/{mode}/config.json', 'var/osa_sip_trader_manager/{mode}/config.json'],
        'readers': 'the trader manager (long-running) and its supervisor (hang_sec)',
        'within_sec': 5, 'when': "the manager's next 1 s tick (mtime check)",
        'before': "START-ONLY: read when the manager started; only an explicit 'reload' command re-read it",
        'validate': 'trader_manager', 'restart': {}, 'process': 'trader_manager',
    },
    'sip_manager_config': {
        'title': "SIP manager config (etc/osa_sip_manager/config.json: profiles, anchors, windows, night_list_*)",
        'paths': ['etc/osa_sip_manager/config.json', 'var/osa_sip_manager/config.json'],
        'readers': 'the SIP manager (long-running) and its supervisor (hang_sec)',
        'within_sec': 10, 'when': "the manager's next tick (tick_sec, 2 s; mtime check)",
        'before': "START-ONLY: read at start; 'reload' / SIGHUP re-read it, and even then the night list kept its "
                  "start-time night_list_* values",
        'validate': 'sip_manager', 'restart': {}, 'process': 'sip_manager',
    },
    'regression_manager_config': {
        'title': 'regression manager config (etc/osa_regression/config.json, production only)',
        'paths': ['etc/osa_regression/config.json', 'var/osa_regression/config.json'],
        'readers': 'the two regression managers (sip, sip_trader)',
        'within_sec': 5, 'when': "the manager's next 1 s tick (mtime check)",
        'before': "START-ONLY: read at start; only a 'reload' command re-read it",
        'validate': 'json', 'restart': {}, 'process': 'regression_manager',
    },
    'news_manager_config': {
        'title': 'news manager config (etc/osa_news_manager/config.json, production only)',
        'paths': ['etc/osa_news_manager/config.json', 'var/osa_news_manager/config.json'],
        'readers': 'the news manager (long-running)',
        'within_sec': 5, 'when': "the manager's next 1 s tick (mtime check)",
        'before': "START-ONLY: read at start (keep_days / max_per_symbol even past a 'reload'); only a 'reload' "
                  "command re-read it",
        'validate': 'json', 'restart': {}, 'process': 'news_manager',
    },
    'news_hot_settings': {
        'title': 'news hot list settings (news/hot/settings.json)',
        'paths': ['news/hot/settings.json'],
        'readers': 'the news manager (the hot list detector)',
        'within_sec': 5, 'when': "the news manager's next tick (mtime check)",
        'before': "START-ONLY: read at start; only a 'reload' command re-read it",
        'validate': 'json', 'restart': {}, 'process': 'news_manager',
    },
    'news_overnight_poll': {
        'title': "news_overnight as the news manager reads it (production's trade_settings_paper.json)",
        'paths': [], 'readers': 'the news manager (night polling)', 'within_sec': 5,
        'when': "the news manager's next tick (mtime check)", 'before': 'cached 300 s (TTL)',
        'validate': 'none', 'restart': {}, 'process': 'news_manager',
    },
    'core_manifest': {
        'title': "a dev core's manifest (cores/<name>/core.json)",
        'paths': ['{main}/cores/{core}/core.json'],
        'readers': "the core's SIP manager (data_mode, agent) and trader manager (agent); production's managers "
                   "(DevCores: node, the AI key gate, every 60 s); every run (sip_settings, lists, broker_accounts "
                   "through osa_core_env.sh)",
        'within_sec': 60, 'when': "the core's managers' next tick; production's DevCores within 60 s",
        'before': "data_mode (shadow) and agent.enabled were START-ONLY in the core's managers",
        'validate': 'manifest',
        'restart': {'run_mode': (CORE, "the trader manager's --mode (virtual / paper) is chosen when it starts: "
                                       "osa_update.sh core-update --core {core} --mode <new mode>"),
                    'broker_accounts': (CORE, "the paper fast worker keeps the broker environment it started with"),
                    'name': (FULL, 'a core is never renamed in place')},
        'process': 'sip_manager',
    },
    'registry': {
        'title': 'the core registry (cores/registry.json)',
        'paths': ['{main}/cores/registry.json'],
        'readers': "production's managers (DevCores: the dev cores to keep running, every 60 s); every process at "
                   "start (which core it is)",
        'within_sec': 60, 'when': "production's DevCores within 60 s (a new or removed dev core)",
        'before': 'the production / dev role of a running manager was fixed at its start (it still is)',
        'validate': 'json',
        'restart': {'production': (FULL, 'a promotion moves the production role: osa_update.sh stop / start '
                                         '(osa_core.sh promote never runs in the no-switch windows)')},
        'process': 'sip_manager',
    },
    'managers_off': {
        'title': "a dev core's on / off flag (cores/<name>/var/managers.off)",
        'paths': ['{main}/cores/{core}/var/managers.off'],
        'readers': "production's managers (DevCores: never start an off core, every 60 s); the core's own managers",
        'within_sec': 60, 'when': "the core's own managers stop on their next tick after it appears; production's "
                                  "DevCores starts the core within 60 s after it is removed",
        'before': "a running core's managers ignored it (only 'osa_core.sh managers stop' stopped them)",
        'validate': 'flag', 'restart': {}, 'process': 'trader_manager',
    },
    'broker_env': {
        'title': 'broker credentials source: the secrets database ~/.drsecrets/drtrade_secrets.ehd (osa_keys.sh; only its mtime is looked at, never its contents: a key rotation rewrites it)',
        'paths': [], 'readers': 'every trader run (the wrapper loads it via osa_keys.sh webull); the paper fast worker at its start',
        'within_sec': 300, 'when': 'the next trader run; the fast worker is restarted at its next pass',
        'before': 'the fast worker kept the credentials it started with until a new day / code change',
        'validate': 'none', 'restart': {}, 'process': 'trader',
    },
    'finviz_auth': {
        'title': 'Finviz token (osa_keys.sh finviz)', 'paths': [],
        'readers': 'every SIP run (the SIP manager sources it in the child)', 'within_sec': 600,
        'when': 'the next SIP run', 'before': 'already per run', 'validate': 'none', 'restart': {}, 'process': 'sip',
    },
    # The core engine (automate/osa_core_engine.sh, docs/automation/osa_core_engine.md). {engine}: DEV's
    # $OSA_DEV_DATA/var/osa_core_engine (engine_root); {ecore}: the engine core of an OSA core ('main' for
    # production, else the core's name).
    'engine_params': {
        'title': "the core engine's rules for a core ({engine}/<core>/params.json: score steps, thresholds, "
                 "fresh_bars, min_bars, daytrade_lookback, stop_atr, ...; automate/osa_core_eval.sh --defaults lists them)",
        'paths': ['{engine}/{ecore}/params.json'],
        'readers': "the core's resident evaluator (python -m osa_sip.osa_core_eval --core <core> --follow); the SIP run bridge writes "
                   "the file once from its settings when there is none",
        'within_sec': 60, 'when': "the evaluator's next pass: it re-reads the file when it changes (and on SIGHUP: "
                                  "osa_core_engine.sh reload <core>), a pass at least every 60 s",
        'before': 'new code (11/03): hot from the start; a file that does not parse or has a bad value is refused '
                  'and the last good params stay (status.json params_error); unknown keys are kept and listed',
        'validate': 'engine', 'restart': {}, 'process': 'engine_eval',
    },
    'engine_bridge': {
        'title': "the SIP run bridge mode ({engine}/sip_engine_mode: off | shadow | use; OSA_SIP_ENGINE in a run's "
                 "environment wins)",
        'paths': ['{engine}/sip_engine_mode'],
        'readers': 'every SIP run (engine.mode() when the run starts)', 'within_sec': 600,
        'when': 'the next SIP run (osa_core_engine.sh bridge off|shadow|use)', 'before': 'new code (11/03): per run',
        'validate': 'engine_mode', 'restart': {}, 'process': 'sip',
    },
    'engine_cores': {
        'title': "the core engine's cores ({engine}/cores.txt, one per line; default main) and its off flags "
                 "(engine.off, <core>/eval.off)",
        'paths': ['{engine}/cores.txt'],
        'readers': "osa_core_engine.sh ensure (cron, every minute)", 'within_sec': 60,
        'when': "the next ensure (within a minute) starts a core added; a core taken out keeps running until "
                "'osa_core_engine.sh stop <core>'",
        'before': 'new code (11/03)', 'validate': 'none', 'restart': {}, 'process': 'engine',
    },
}

# ------------------------------------------------------------------------------------------------------------------
# What runs how (read from the code, 11/03): per-run processes pick new code and settings up at their next run;
# long-running ones hold the code they started with until restarted.
# ------------------------------------------------------------------------------------------------------------------
PROCESSES = {
    # kind: (long-running?, what it is, how new CODE reaches it)
    'trader_run': (False, 'osa_trader.sh cycle / fast / flatten / night / report (cron or a trader manager '
                          'child): a fresh python process each run', 'automatic at its next run'),
    'sip_run': (False, 'a SIP run (osa_sip_manager child, osa_sip.cli)', 'automatic at its next run'),
    'cron_job': (False, 'every other crontab script (TAM, FAM, screeners, archive, journal, session scores, ...)',
                 'automatic at its next run'),
    'fast_worker': (True, 'the paper persistent fast pass worker (osa_trader.sh fast-worker)',
                    "restarted by its trader manager at the next pass after the repository's HEAD changes"),
    'sip_manager': (True, 'osa_sip_manager.py (and its supervisor)', 'restart (core-update for a dev core)'),
    'trader_manager': (True, 'osa_sip_trader_manager.py (and its supervisor)', 'restart (core-update for a dev core)'),
    'regression_manager': (True, 'osa_sip_regression_manager.py (production)', 'full restart'),
    'news_manager': (True, 'osa_news_manager.py (production; its polls are threads inside it)', 'full restart'),
    'hold_manager': (True, 'the TAM / FAM process manager (osa_hold_manager.sh: python -m osa_hold.manager --model '
                           'tam|fam, or cpp/bin/osa_hold_manager)', 'restart (osa_hold_manager.sh --model M stop, '
                                                                    'then ensure)'),
    'osa_ingest': (True, 'cpp/bin/osa_ingest --follow (started by the news manager; reads no trading params)',
                   'full restart (news manager)'),
    'gui': (True, 'GUIs (settings / journal / picks / manual trade windows; the C++ windows are osa_prod\'s)',
            'close and open the window again'),
    # the core engine (osa_core_engine.sh; every one SAFE TO ABORT: osa_update.sh stop stops it, start / ensure
    # starts it again)
    'engine_feed': (True, 'the core engine feeder (python -m osa_sip.market_feed, osa_core_engine.sh feed)',
                    'osa_core_engine.sh restart feed (osa_update.sh stop / start does it)'),
    'engine_market': (True, 'the core engine bar store writer (cpp/bin/osa_market --follow; built on the node, '
                            'not in git)', 'rebuild, then osa_core_engine.sh restart market'),
    'engine_eval': (True, "a core's engine evaluator (python -m osa_sip.osa_core_eval --core X --follow, through "
                          "automate/osa_core_eval.sh)",
                    'osa_core_engine.sh swap X PROGRAM (one core) or restart X; core-update restarts it with its '
                    'core'),
}

ENGINE_KINDS = ('engine_feed', 'engine_market', 'engine_eval')


def engine_root(main=None):
    """DEV's core engine folder (12/04/2026, python/osa_devdb.py engine_dir): $OSA_DEV_DATA/var/osa_core_engine, where
    automate/osa_core_engine.sh keeps its state; never the main root's var (production's engine). `main` is kept for
    the callers' signature only."""
    from .cores import registry
    return str(registry._devdb().engine_dir())


def engine_core(core, production):
    """The engine core of an OSA core: production's is 'main' (engine.Bridge's default), a dev core's its name."""
    return 'main' if production else core


def engine_cores(main=None):
    try:
        with open(os.path.join(engine_root(main), 'cores.txt'), encoding='utf-8') as handle:
            names = [line.split()[0] for line in handle if line.strip() and not line.lstrip().startswith('#')]
    except OSError:
        names = ['main']
    return names or ['main']

# ------------------------------------------------------------------------------------------------------------------
# The code-file table of a per-core hot update (osa_update.sh core-update --pull): first match wins; anything not
# listed is SHARED (conservative). 'core-only' files run only on that core's path (its settings turn the code on),
# although trader.py imports them in every trader run - so core-update compile- and import-checks the new code, and
# loads every core's trading profile with it, before the fast-forward. 'inert' files are loaded by no running process.
# ------------------------------------------------------------------------------------------------------------------
INERT, CORE_ONLY, SHARED = 'inert', 'core-only', 'shared'
CODE_TABLE = [
    # (repo path pattern (fnmatch, '*' spans folders), class, core)
    ('docs/*', INERT, ''),
    ('*.md', INERT, ''),
    ('python/osa_sip/tests/*', INERT, ''),
    ('python/osa_news/tests/*', INERT, ''),
    ('automate/tests/*', INERT, ''),
    ('python/osa_sip/osa_sip/broker/china_timing.py', CORE_ONLY, 'china_timing'),
    ('python/osa_sip/osa_sip/broker/personal_quota.py', CORE_ONLY, 'personal'),
    ('python/osa_sip/osa_sip/broker/candles.py', CORE_ONLY, 'candles'),
    ('cores/{core}/*', CORE_ONLY, '{core}'),
    # The core engine is SHARED: one feeder and one bar store writer for every core, and the evaluator binary is
    # one build for all of them (a per-core evaluator update is 'osa_core_engine.sh swap CORE BINARY', no pull);
    # engine.py is imported by every SIP run (the bridge). Listed so the reason is said, not just 'unknown'.
    ('python/osa_sip/osa_sip/engine.py', SHARED, '', 'core engine: the SIP run bridge, imported by every SIP run'),
    ('python/osa_sip/osa_sip/market_feed.py', SHARED, '', 'core engine: the one feeder of every core'),
    ('automate/osa_core_engine.sh', SHARED, '', 'core engine: the cron ensure line of every core'),
    ('automate/osa_market_keys.sh', SHARED, '', 'core engine: the feeder\'s market data key'),
    ('cpp/osa_market/*', SHARED, '', 'core engine: the bar store writer (one per node; rebuild + restart market)'),
    ('python/osa_sip/osa_sip/osa_core_eval.py', SHARED, '', 'core engine: the evaluator of every core (restart, or swap per core)'),
    ('automate/osa_core_eval.sh', SHARED, '', 'core engine: the evaluator of every core (its launcher)'),
    ('cpp/bin/osa_market', SHARED, '', 'core engine: the bar store writer'),
]


def classify_file(path, core):
    """(class, why) of one changed repository file for a hot update of `core`."""
    path = path.lstrip('./')
    for entry in CODE_TABLE:
        pattern, cls, owner = entry[:3]
        pat = pattern.replace('{core}', core) if '{core}' in pattern else pattern
        if not fnmatch.fnmatch(path, pat):
            continue
        owner = owner.replace('{core}', core) if owner else ''
        if cls == CORE_ONLY and owner != core:
            return SHARED, "core-only for {} (another core: a hot update of {} does not cover it)".format(owner, owner)
        return cls, entry[3] if len(entry) > 3 else pattern
    return SHARED, 'not in the core-only table (unknown = shared)'


def classify(paths, core):
    """[(path, class, why)] and the worst class (inert < core-only < shared)."""
    rows = [(p,) + classify_file(p, core) for p in paths if p.strip()]
    rank = {INERT: 0, CORE_ONLY: 1, SHARED: 2}
    worst = max([rank[c] for _, c, _ in rows] or [0])
    return rows, [INERT, CORE_ONLY, SHARED][worst]


# ------------------------------------------------------------------------------------------------------------------
# Records
# ------------------------------------------------------------------------------------------------------------------
def records_dir(data_dir):
    return os.path.join(str(data_dir), 'var', 'hot_reload')


def file_sha(path):
    try:
        with open(str(path), 'rb') as handle:
            return hashlib.sha256(handle.read()).hexdigest()[:16]
    except OSError:
        return ''


def stat_sig(path):
    """What an mtime check compares: (mtime_ns, size, inode), None when the file is missing."""
    try:
        st = os.stat(str(path))
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def flat(cfg):
    """{key: value} of a settings dict, '_' comment keys left out."""
    return {k: v for k, v in (cfg or {}).items() if not str(k).startswith('_')} if isinstance(cfg, dict) else {}


def diff(old, new):
    """{key: [old, new]} of the keys whose values differ ('(default)' for a key one side lacks)."""
    out = {}
    old, new = flat(old), flat(new)
    for k in sorted(set(old) | set(new)):
        a, b = old.get(k, '(default)'), new.get(k, '(default)')
        if json.dumps(a, sort_keys=True, default=str) != json.dumps(b, sort_keys=True, default=str):
            out[k] = [a, b]
    return out


def short(value, width=60):
    text = json.dumps(value, sort_keys=True, default=str) if not isinstance(value, str) else value
    return text if len(text) <= width else text[:width - 3] + '...'


def describe_changes(changed, limit=12):
    parts = ['{} {} -> {}'.format(k, short(a), short(b)) for k, (a, b) in sorted(changed.items())]
    more = len(parts) - limit
    return '; '.join(parts[:limit]) + ('; (+{} more)'.format(more) if more > 0 else '')


def _slug(text):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', text).strip('_')[:120] or 'x'


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = '{}.{}.tmp'.format(path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(data, handle, sort_keys=True, default=str)
    os.replace(tmp, path)


def write_record(data_dir, record):
    """Append one load record (never raises: a full disk never stops trading)."""
    try:
        d = records_dir(data_dir)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, 'loads.jsonl'), 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(record, sort_keys=True, default=str) + '\n')
        _write_json(os.path.join(d, 'state', _slug('{}__{}'.format(record['process'], record['file'])) + '.json'),
                    dict(record, values=record.get('values', {})))
    except (OSError, TypeError, ValueError) as error:
        log.debug("hot reload record not written: %s", error)


def read_records(data_dir, limit=5000):
    path = os.path.join(records_dir(data_dir), 'loads.jsonl')
    try:
        with open(path, encoding='utf-8') as handle:
            lines = handle.readlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def read_states(data_dir):
    d = os.path.join(records_dir(data_dir), 'state')
    out = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        if n.endswith('.json'):
            try:
                with open(os.path.join(d, n), encoding='utf-8') as handle:
                    out.append(json.load(handle))
            except (OSError, ValueError):
                pass
    return out


def make_record(source, path, process, ok, values=None, changed=None, error='', start=False, sha=None):
    now = time.time()
    return {'ts': round(now, 3), 'at': datetime.datetime.fromtimestamp(now).strftime('%Y-%m-%d %H:%M:%S'),
            'pid': os.getpid(), 'process': process, 'source': source, 'file': os.path.abspath(str(path)),
            'sha': file_sha(path) if sha is None else sha, 'ok': bool(ok), 'start': bool(start),
            'changed': changed or {}, 'error': error, 'values': values or {}}


# ------------------------------------------------------------------------------------------------------------------
# Watcher: the long-running processes
# ------------------------------------------------------------------------------------------------------------------
class Watcher(object):
    """An mtime check of one settings file, each loop tick. On a change: load(path) (the process's own validating
    loader: it raises on a bad file), apply(new) when it loads, a log line and a record with old -> new; on an
    error the last good configuration stays and the error is logged (once per version of the file).
    path: a path, or a callable giving it (a manager's config path resolves etc/ vs var/ each time)."""

    def __init__(self, source, path, load, apply, process, data_dir, current=None, values=None, logger=None):
        self.source, self._path, self.load, self.apply = source, path, load, apply
        self.process, self.data_dir = process, data_dir
        self.log = logger or log
        self.path = self._resolve()
        self.sig = stat_sig(self.path)
        self.values = flat(values if values is not None else current)
        self.restart = SOURCES.get(source, {}).get('restart', {})
        self.bad_sig = None
        write_record(self.data_dir, make_record(source, self.path, process, True, self.values, start=True))

    def _resolve(self):
        return str(self._path() if callable(self._path) else self._path)

    def poll(self):
        """True when a changed file was loaded and applied."""
        path = self._resolve()
        sig = stat_sig(path)
        if path == self.path and sig == self.sig:
            return False
        if sig is not None and sig == self.bad_sig:
            return False
        try:
            new = self.load(path)
        except Exception as error:      # noqa: BLE001 - any bad file keeps the last good configuration
            self.bad_sig = sig
            self.log.error("settings NOT reloaded (%s, %s): %s - the last good configuration stays", self.source,
                           path, error)
            write_record(self.data_dir, make_record(self.source, path, self.process, False, self.values,
                                                    error=str(error)[:500]))
            return False
        values = flat(new) if isinstance(new, dict) else flat(getattr(new, '__dict__', {}))
        changed = diff(self.values, values)
        self.apply(new)
        self.path, self.sig, self.bad_sig, self.values = path, sig, None, values
        later = sorted(k for k in changed if k in self.restart)
        self.log.warning("settings reloaded (%s, %s) by %s pid %d: %s%s", self.source, path, self.process,
                         os.getpid(), describe_changes(changed) or 'no value changed',
                         ' - still needs a restart: ' + ', '.join(later) if later else '')
        write_record(self.data_dir, make_record(self.source, path, self.process, True, values, changed))
        return True


class FlagWatcher(object):
    """A flag file (managers.off): poll() is 'appeared', 'gone' or '' (no change)."""

    def __init__(self, path):
        self.path = str(path)
        self.there = os.path.exists(self.path)

    def poll(self):
        now = os.path.exists(self.path)
        if now == self.there:
            return ''
        self.there = now
        return 'appeared' if now else 'gone'


class MtimeCache(object):
    """A value computed from a file, recomputed when the file's mtime changes (instead of on a timer)."""

    def __init__(self, path, compute):
        self.path, self.compute = path, compute
        self.sig, self.value, self.has = None, None, False

    def get(self):
        path = str(self.path() if callable(self.path) else self.path)
        sig = (path, stat_sig(path))
        if not self.has or sig != self.sig:
            self.value, self.sig, self.has = self.compute(path), sig, True
        return self.value


# ------------------------------------------------------------------------------------------------------------------
# The trader runs: note the trading profile each run loads; the last good copy on a broken file
# ------------------------------------------------------------------------------------------------------------------
def _read_values(path):
    try:
        with open(str(path), encoding='utf-8') as handle:
            data = json.load(handle)
        return flat(data) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def last_good_path(data_dir, path):
    return os.path.join(records_dir(data_dir), 'last_good', _slug(os.path.abspath(str(path))) + '.json')


def note_trade_settings(data_dir, path, process, logger=None):
    """A trader run loaded `path` fine: keep it as the last good copy, and when it differs from the last run's,
    log and record the changed keys old -> new ('settings reloaded'). Never raises."""
    logger = logger or log
    try:
        path = os.path.abspath(str(path))
        if not os.path.exists(path):
            return
        sha = file_sha(path)
        state_file = os.path.join(records_dir(data_dir), 'state', _slug('trader__' + path) + '.json')
        try:
            with open(state_file, encoding='utf-8') as handle:
                last = json.load(handle)
        except (OSError, ValueError):
            last = None
        if last and last.get('sha') == sha:
            return
        values = _read_values(path)
        changed = diff(last.get('values', {}), values) if last else {}
        if last:
            logger.warning("settings reloaded (trade_settings, %s) by %s pid %d: %s", path, process, os.getpid(),
                           describe_changes(changed) or 'no value changed')
        rec = make_record('trade_settings', path, process, True, values, changed, start=not last, sha=sha)
        write_record(data_dir, rec)
        _write_json(state_file, rec)
        good = last_good_path(data_dir, path)
        os.makedirs(os.path.dirname(good), exist_ok=True)
        with open(path, 'rb') as src, open(good + '.tmp', 'wb') as dst:
            dst.write(src.read())
        os.replace(good + '.tmp', good)
    except Exception as error:      # noqa: BLE001 - bookkeeping never stops a trader run
        logger.debug("trade settings note failed: %s", error)


def _trader_state(data_dir, path):
    state_file = os.path.join(records_dir(data_dir), 'state', _slug('trader__' + os.path.abspath(str(path))) + '.json')
    try:
        with open(state_file, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def catalog_errors(path, values, mode='paper', api='webull'):
    """The settings catalog's errors for a trading profile's values (ranges, kinds, choices), unknown keys left out
    (the trader warns about those and ignores them)."""
    from . import settings_store as store
    path = str(path)
    if os.path.basename(path).startswith('trade_settings_'):
        target = store.AccountTarget(path, 'live' if mode == 'live' else 'paper', api,
                                     virtual=mode in ('virtual', 'replay'))
    else:
        target = store.TraderTarget(path)
    return [e for e in target.check(values).errors if not e.startswith('unknown settings')]


def changed_key_errors(data_dir, path, mode='paper', api='webull'):
    """Catalog errors of the keys that changed since the last good load (a key that was already out of range keeps
    working as before: only a new edit is held back). [] when there is no last load to compare with."""
    try:
        last = _trader_state(data_dir, path)
        if not last:
            return []
        values = _read_values(path)
        changed = set(diff(last.get('values', {}), values))
        if not changed:
            return []
        errors = catalog_errors(path, values, mode, api)
        return [e for e in errors if e.split(' ', 1)[0].rstrip(':') in changed]
    except Exception as error:      # noqa: BLE001 - the check never stops a run
        log.debug("catalog check failed: %s", error)
        return []


def trade_settings_fallback(data_dir, path, error, process, logger=None):
    """The last good copy of `path` (a path) after the file failed to load, or None (no copy: the error stands).
    Logs the error and records it."""
    logger = logger or log
    good = last_good_path(data_dir, path)
    if not os.path.exists(good):
        return None
    logger.error("settings NOT reloaded (trade_settings, %s): %s - this run uses the last good copy (%s)", path,
                 error, good)
    write_record(data_dir, make_record('trade_settings', path, process, False, _read_values(good),
                                       error=str(error)[:500]))
    return good


# ------------------------------------------------------------------------------------------------------------------
# Running processes (Linux /proc): kind, core, start time
# ------------------------------------------------------------------------------------------------------------------
def _boot_time():
    try:
        with open('/proc/stat') as handle:
            for line in handle:
                if line.startswith('btime'):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


CPP_MANAGERS = {'osa_sip_manager': 'sip_manager', 'osa_sip_trader_manager': 'trader_manager',
                'osa_sip_regression_manager': 'regression_manager', 'osa_news_manager': 'news_manager',
                'osa_hold_manager': 'hold_manager'}


def proc_kind(argv):
    """The PROCESSES kind of an OSA process from its argv, else None."""
    joined = ' '.join(argv)
    names = [os.path.basename(a) for a in argv[:3]]
    # the trader wrappers have PROD's names since 11/21 (the old names are shims): an osa_prod checkout's is PROD's
    dev_trader = not trader_names.prod_line(' '.join(argv[:3]))
    if dev_trader and {'osa_sip_trader_manager.py', 'osa_trader_manager.sh', 'osa_sip_trader_manager.sh'} & set(names):
        return 'trader_manager'
    if 'osa_sip_manager.py' in names or 'osa_sip_manager.sh' in names:
        return 'sip_manager'
    if 'osa_sip_regression_manager.py' in names or 'osa_sip_regression_manager.sh' in names:
        return 'regression_manager'
    if 'osa_news_manager.py' in names or 'osa_news_manager.sh' in names:
        return 'news_manager'
    if 'osa_hold_manager.sh' in names or 'osa_hold.manager' in argv[:4]:
        return 'hold_manager'              # the TAM / FAM manager (PROD osa_ctl's LONG set has osa_hold_manager)
    if dev_trader and {'osa_sip_trader.py', 'osa_trader.sh', 'osa_sip_trader.sh'} & set(names):
        return 'fast_worker' if 'fast-worker' in argv else 'trader_run'
    if names and names[0] in CPP_MANAGERS and not ({'plan-only', 'replay', 'news-grid'} & set(argv[:6])):
        return CPP_MANAGERS[names[0]]          # the C++ build of a manager (cpp/osa_managers; not its plan-only follower)
    if names and names[0] == 'osa_ingest' and '--follow' in argv:
        return 'osa_ingest'
    if names and names[0] == 'osa_market' and '--follow' in argv:
        return 'engine_market'
    if names and names[0] in ('osa_core_eval', 'osa_core_eval.sh') and '--follow' in argv:
        return 'engine_eval'
    if 'osa_sip.osa_core_eval' in argv[:4] and '--follow' in argv:
        return 'engine_eval'               # the Python evaluator (automate/osa_core_eval.sh execs it)
    if 'osa_sip.market_feed' in argv[:4]:
        return 'engine_feed'
    if names and names[0] in ('osa_cockpit', 'osa_trader_flow', 'osa_trades', 'osa_manual_trade', 'osa_news',
                              'osa_regression', 'osa_sip', 'osa_validation', 'osa_confidence', 'osa_learn'):
        return 'gui'
    if any(n.endswith('_gui.sh') or n in ('osa_journal_app.py', 'osa_sip_settings.py', 'osa_sip_picks.py',
                                          'osa_sip_manual_trade.py', 'osa_launcher.py') for n in names):
        return 'gui'
    if 'osa_public/automate/' in joined or 'osa_sip.cli' in joined:
        return 'cron_job'
    return None


def processes(repo=None, proc='/proc'):
    """[{pid, kind, core ('' = production), start (epoch), argv}] of this user's OSA processes."""
    out = []
    boot = _boot_time()
    tick = os.sysconf('SC_CLK_TCK') if hasattr(os, 'sysconf') else 100
    me = os.getpid()
    uid = os.getuid()
    try:
        pids = [int(p) for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        if pid == me:
            continue
        base = os.path.join(proc, str(pid))
        try:
            if os.stat(base).st_uid != uid:
                continue
            with open(os.path.join(base, 'cmdline'), 'rb') as handle:
                argv = [a.decode('utf-8', 'replace') for a in handle.read().split(b'\0') if a]
        except OSError:
            continue
        if not argv:
            continue
        kind = proc_kind(argv)
        if kind is None:
            continue
        core = ''
        for i, a in enumerate(argv):
            if a == '--core' and i + 1 < len(argv):
                core = argv[i + 1]
            elif a.startswith('--core='):
                core = a.split('=', 1)[1]
        if not core:
            try:
                with open(os.path.join(base, 'environ'), 'rb') as handle:
                    for item in handle.read().split(b'\0'):
                        if item.startswith(b'OSA_CORE='):
                            core = item[9:].decode('utf-8', 'replace')
            except OSError:
                pass
        try:
            with open(os.path.join(base, 'stat')) as handle:
                fields = handle.read().rsplit(')', 1)[1].split()
            start = boot + int(fields[19]) / float(tick)
        except (OSError, IndexError, ValueError):
            start = 0.0
        try:
            exe = os.readlink(os.path.join(base, 'exe'))
        except OSError:
            exe = ''
        out.append({'pid': pid, 'kind': kind, 'core': core, 'start': start, 'argv': argv, 'exe': exe})
    return out


# ------------------------------------------------------------------------------------------------------------------
# Code changes since a process started (the HEAD reflog)
# ------------------------------------------------------------------------------------------------------------------
def head_history(repo):
    """[(epoch, commit)] of the checkout's HEAD moves, oldest first (git reflog)."""
    try:
        out = subprocess.run(['git', '-C', repo, 'log', '-g', '--format=%gd %H', '--date=unix', 'HEAD'],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                             timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        m = re.match(r'HEAD@\{(\d+)\}\s+([0-9a-f]+)', line.strip())
        if m:
            rows.append((int(m.group(1)), m.group(2)))
    return sorted(rows)


def commit_at(history, ts):
    """The commit HEAD pointed at, at time ts (None: before the reflog)."""
    at = None
    for when, commit in history:
        if when <= ts:
            at = commit
    return at


def changed_files(repo, old, new):
    try:
        out = subprocess.run(['git', '-C', repo, 'diff', '--name-only', old, new], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return [line for line in out.splitlines() if line.strip()]


INTERPRETERS = ('python', 'bash', 'sh', 'dash', 'zsh', 'perl', 'env')
BINARY_SLACK_SEC = 2.0          # process start (clock ticks) vs file mtime


def native_exe(p):
    """The binary path of a native (C++) process, else '': its /proc exe is the program named by argv[0] (not an
    interpreter running a script). A rebuilt binary keeps the ' (deleted)' suffix the kernel adds."""
    exe = str(p.get('exe') or '')
    argv = p.get('argv') or []
    if not exe or not argv:
        return ''
    base = os.path.basename(exe[:-len(' (deleted)')] if exe.endswith(' (deleted)') else exe)
    if base.startswith(INTERPRETERS) or base != os.path.basename(argv[0]):
        return ''
    return exe


def binary_replaced(p, getmtime=os.path.getmtime):
    """(True, why) when a native process's binary changed after it started: replaced (' (deleted)') or rewritten
    in place (mtime after the process start). The true signal for a C++ process: a commit to its sources does not
    change what runs until the binary is rebuilt, and a rebuild of another binary never matters to it."""
    exe = native_exe(p)
    if not exe:
        return False, ''
    if exe.endswith(' (deleted)'):
        return True, 'binary replaced after start'
    try:
        mtime = getmtime(exe)
    except OSError:
        return False, ''
    if p.get('start') and mtime > p['start'] + BINARY_SLACK_SEC:
        return True, 'binary rebuilt {} after start {}'.format(
            datetime.datetime.fromtimestamp(mtime).strftime('%m/%d %H:%M'),
            datetime.datetime.fromtimestamp(p['start']).strftime('%m/%d %H:%M'))
    return False, ''


def python_relevant(path, closure=None):
    """False for a repository file a Python process does not load in-process: C++ sources and binaries (cpp/),
    which Python processes only spawn as per-run children, and (with its import closure, repo-relative .py paths)
    a Python module the process can never import. Any other file stays relevant (conservative)."""
    path = path.lstrip('./')
    if path.startswith('cpp/'):
        return False
    if closure is not None and path.endswith('.py') and path.startswith('python/'):
        return path in closure
    return True


PY_ROOTS = ('python/osa_sip', 'python/osa_news', 'python/osa_hold', 'python')


def python_entry(repo, p):
    """Repo-relative path of a Python process's entry file (the script in argv, or `-m pkg.mod` resolved against
    the PY_ROOTS), else None."""
    argv = p.get('argv') or []
    real = os.path.realpath(repo)
    for i, a in enumerate(argv[:4]):
        if a == '-m' and i + 1 < len(argv):
            mod = argv[i + 1].replace('.', '/')
            for root in PY_ROOTS:
                for cand in (mod + '.py', mod + '/__main__.py'):
                    if os.path.isfile(os.path.join(real, root, cand)):
                        return os.path.join(root, cand)
            return None
        if a.endswith('.py'):
            full = os.path.realpath(a)
            if full.startswith(real + os.sep) and os.path.isfile(full):
                return os.path.relpath(full, real)
            return None
    return None


def import_closure(repo, entry):
    """Repo-relative .py files reachable from entry by its import statements (every one, function-level and
    try/except ones included: a superset of what the process can load), resolved against the entry's folder and
    PY_ROOTS. None when a reachable module imports by computed name (importlib / __import__ of a variable): the
    caller then treats every Python file as relevant."""
    import ast
    real = os.path.realpath(repo)
    roots = [os.path.dirname(entry)] + [r for r in PY_ROOTS if r != os.path.dirname(entry)]

    def find(dotted, base_dir=None):
        parts = dotted.split('.') if dotted else []
        found = []
        for root in ([base_dir] if base_dir is not None else roots):
            path = os.path.join(root, *parts) if parts else root
            for cand in (path + '.py', os.path.join(path, '__init__.py')):
                if parts and os.path.isfile(os.path.join(real, cand)):
                    found.append(os.path.normpath(cand))
                    break
            else:
                if not parts and os.path.isfile(os.path.join(real, path, '__init__.py')):
                    found.append(os.path.normpath(os.path.join(path, '__init__.py')))
            if found:
                break
        return found

    def packages_of(rel):
        """the __init__.py files of the packages a module lives in (importing a.b.c runs a/__init__ and b's)."""
        out, d = [], os.path.dirname(rel)
        while d and os.path.isfile(os.path.join(real, d, '__init__.py')):
            out.append(os.path.join(d, '__init__.py'))
            d = os.path.dirname(d)
        return out

    seen, todo = set(), [os.path.normpath(entry)]
    while todo:
        rel = todo.pop()
        if rel in seen:
            continue
        seen.add(rel)
        todo.extend(packages_of(rel))
        try:
            with open(os.path.join(real, rel), encoding='utf-8') as handle:
                tree = ast.parse(handle.read(), rel)
        except (OSError, SyntaxError, ValueError):
            return None
        pkg_dir = os.path.dirname(rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split('.')
                    for n in range(1, len(parts) + 1):
                        todo.extend(find('.'.join(parts[:n])))
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = pkg_dir
                    for _ in range(node.level - 1):
                        base = os.path.dirname(base)
                    mods = find(node.module, base) if node.module else []
                    todo.extend(mods)
                    sub = os.path.join(base, *(node.module.split('.') if node.module else []))
                    for alias in node.names:
                        todo.extend(find(alias.name, sub))
                else:
                    parts = (node.module or '').split('.')
                    for n in range(1, len(parts) + 1):
                        todo.extend(find('.'.join(parts[:n])))
                    for alias in node.names:
                        todo.extend(find((node.module or '') + '.' + alias.name))
            elif isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ''
                if name in ('import_module', '__import__'):
                    arg = node.args[0] if node.args else None
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        todo.extend(find(arg.value))
                    elif arg is not None and ('__name__' in ast.unparse(arg) or '__package__' in ast.unparse(arg)):
                        # a package loading its own submodules by name (broker/apis, osa_news/apis): all of them
                        for dirpath, _, names in os.walk(os.path.join(real, pkg_dir)):
                            todo.extend(os.path.relpath(os.path.join(dirpath, n), real)
                                        for n in names if n.endswith('.py'))
                    else:
                        return None
    return seen


def _restart_fix(p):
    kind, argv = p['kind'], p.get('argv') or []
    if kind in CPP_MANAGERS.values():
        name = os.path.basename(argv[0]) if argv else kind
        return 'restart {} (osa_update.sh stop / start)'.format(name)
    if kind == 'osa_ingest':
        return 'restart the news manager (it starts osa_ingest)'
    if kind == 'gui':
        return 'close and open the window again'
    return ''


def stale(repo, procs=None, history=None, getmtime=os.path.getmtime):
    """Long-running processes holding old code that matters to them: [{pid, kind, core, start, since, files,
    effect}] (effect: CORE for a dev core's managers / worker when only that core's files changed, else FULL).

    Native (C++) processes are stale only when their own binary changed after they started (binary_replaced): a
    commit that touched cpp/osa_managers/news_*.cpp says nothing about the SIP manager's binary (11/09 03:23: 21
    false "holds old code"). Python processes ignore cpp/ changes (they load no C++ in-process)."""
    history = head_history(repo) if history is None else history
    procs = processes(repo) if procs is None else procs
    out = []
    native = set()
    closures = {}
    for p in procs:
        if p['kind'] in ('engine_market', 'engine_eval') or not PROCESSES.get(p['kind'], (False,))[0] \
                or not native_exe(p):
            continue
        native.add(p['pid'])
        hit, why = binary_replaced(p, getmtime)
        if hit:
            exe = native_exe(p)
            out.append(dict(p, since='binary', head='rebuilt', files=[exe], effect=FULL,
                            fix='{} ({})'.format(_restart_fix(p) or 'restart it', why)))
    for p in procs:
        # the engine's C++ processes run a binary built on the node, not the checkout: stale when the binary was
        # replaced under them (a rebuild: /proc/<pid>/exe ends in ' (deleted)'), never because of a pull
        if p['kind'] in ('engine_market', 'engine_eval'):
            if str(p.get('exe', '')).endswith(' (deleted)'):
                name = p['core'] if p['kind'] == 'engine_eval' else 'market'
                out.append(dict(p, since='binary', head='rebuilt', files=[p['exe']],
                                effect=CORE if p['kind'] == 'engine_eval' and p['core'] not in ('', 'main') else FULL,
                                fix='osa_core_engine.sh restart {} (or swap {} BINARY)'.format(name, name)))
    if not history:
        return out
    head = history[-1][1]
    for p in procs:
        if not PROCESSES.get(p['kind'], (False,))[0] or p['kind'] in ('fast_worker', 'engine_market', 'engine_eval') \
                or p['pid'] in native:
            continue                        # per-run, restarted by its manager on a HEAD change, or C++ (above)
        old = commit_at(history, p['start'])
        if old is None or old == head:
            continue
        files = changed_files(repo, old, head)
        if files is None:
            files = ['(git diff failed)']
        entry = python_entry(repo, p)
        if entry not in closures:
            closures[entry] = import_closure(repo, entry) if entry else None
        files = [f for f in files if python_relevant(f, closures[entry])]
        rows, worst = classify(files, p['core'] or '-')
        # another core's own module (china_timing.py for the personal core) runs only on that core's path: not stale
        hits = [r for r in rows if r[1] != INERT and not r[2].startswith('core-only for')]
        if not hits:
            continue                        # only docs / tests / other cores' own modules changed
        effect = CORE if (p['core'] and all(r[1] == CORE_ONLY for r in hits)) else FULL
        extra = {'fix': 'osa_core_engine.sh restart feed (or osa_update.sh stop / start)'} \
            if p['kind'] == 'engine_feed' else {}
        out.append(dict(p, since=old[:8], head=head[:8], files=[r[0] for r in hits], effect=effect, **extra))
    return out


# ------------------------------------------------------------------------------------------------------------------
# osa_param_check: validation and HOT / RESTART per changed key
# ------------------------------------------------------------------------------------------------------------------
def main_data_dir():
    return os.environ.get('OSA_CORE_MAIN_DATA') or os.environ.get('OSA_DATA') or os.path.expanduser('~/osa_data')


def core_roots(main, which):
    """[(core name, data root, production?)] for --core NAME / --all (no registry: production 'public' only)."""
    from .cores import registry
    try:
        reg = registry.load_registry(main)
    except registry.CoreError as error:
        raise SystemExit('ERROR - core registry: {}'.format(error))
    names = sorted(reg['cores']) if which == '--all' else [which]
    out = []
    for n in names:
        if n not in reg['cores']:
            raise SystemExit("ERROR - unknown core {!r} (cores: {})".format(n, ', '.join(sorted(reg['cores']))))
        prod = n == reg['production']
        out.append((n, main if prod else os.path.join(registry.cores_dir(main), n), prod))
    return out


def _expand(pat, root, main, core):
    """A SOURCES path pattern of a core as an absolute path ({mode} / {api} left in)."""
    production = os.path.realpath(root) == os.path.realpath(main)
    if pat.startswith('{engine}'):
        return os.path.join(engine_root(main), pat[len('{engine}/'):].replace('{ecore}', engine_core(core, production)))
    if pat.startswith('{main}/cores/'):         # DEV's cores folder, $OSA_DEV_DATA/cores (cores/registry.py, 12/04/2026)
        from .cores import registry
        return os.path.join(os.path.dirname(registry.cores_dir(main)), pat[len('{main}/'):].replace('{core}', core))
    base = main if pat.startswith('{main}') else root
    return os.path.join(base, pat.replace('{main}/', '').replace('{core}', core))


def source_of(path, root, main, core):
    """The SOURCES name of a settings file of a core, else None."""
    for name, s in SOURCES.items():
        for pat in s['paths']:
            full = _expand(pat, root, main, core)
            glob = re.escape(full).replace(r'\{mode\}', '[^/]+').replace(r'\{api\}', '[^/]+')
            if re.fullmatch(glob, os.path.abspath(path)):
                return name
    return None


def watched_files(root, main, core, production):
    """[(source, path)] of the settings files of a core that exist."""
    out = []
    for name in ('trade_settings', 'trader_manager_config', 'sip_manager_config', 'core_manifest', 'registry',
                 'regression_manager_config', 'news_manager_config', 'news_hot_settings', 'api_settings',
                 'engine_params'):
        for pat in SOURCES[name]['paths']:
            if production and pat.startswith('{main}/cores/{core}'):
                continue
            if not production and name in ('regression_manager_config', 'news_manager_config', 'news_hot_settings',
                                           'registry'):
                continue
            p = _expand(pat, root, main, core)
            if '{mode}' in p or '{api}' in p:
                import glob as _glob
                cands = _glob.glob(p.replace('{mode}', '*').replace('{api}', '*'))
            else:
                cands = [p]
            for c in cands:
                if os.path.isfile(c) and (name, c) not in out:
                    out.append((name, c))
            if cands and any(os.path.isfile(c) for c in cands) and name not in ('trader_manager_config', 'api_settings'):
                break                       # the first existing path is the one read (etc/ before var/)
    return out


def _core_run_mode(main, core):
    """'virtual' / 'replay' for a dev core whose manifest says so, else 'paper' (production, unknown)."""
    if not main or not core:
        return 'paper'
    try:
        from .cores import registry
        with open(registry.manifest_path(main, core), encoding='utf-8') as handle:
            mode = json.load(handle).get('run_mode')
    except (OSError, ValueError, AttributeError):
        return 'paper'
    return mode if mode in ('virtual', 'replay') else 'paper'


def validate(source, path, values, main=None, core=''):
    """[errors] of a settings file's values (the same checks the readers make)."""
    import tempfile
    kind = SOURCES.get(source, {}).get('validate', 'json')
    errors = []
    with tempfile.TemporaryDirectory() as tmp:
        f = os.path.join(tmp, os.path.basename(path))
        with open(f, 'w', encoding='utf-8') as handle:
            json.dump(values, handle)
        try:
            if kind == 'trade':
                from .broker.settings import TradeConfigError, TradeSettings
                own = os.path.basename(path).startswith('trade_settings_') and path.endswith('.json')
                live = path.endswith('_live.json')
                try:
                    TradeSettings.load(__import__('pathlib').Path(f), own_file=own, strict=live)
                except (TradeConfigError, TypeError) as error:
                    errors.append(str(error).replace(f, path))
                if not errors:
                    errors += catalog_errors(path, values, 'live' if live else _core_run_mode(main, core))
            elif kind == 'trader_manager':
                from . import trader_manager as tm
                tm.load_config(f)
            elif kind == 'sip_manager':
                from . import manager as sipm
                sipm.load_config(f)
                from . import settings_store as store
                errors += store.ManagerTarget(path).check(values).errors
            elif kind == 'engine':
                errors += engine_params_errors(f, values)
            elif kind == 'engine_mode':
                text = values if isinstance(values, str) else ''
                if not text:
                    try:
                        with open(path, encoding='utf-8') as handle:
                            text = handle.read(64)
                    except OSError:
                        pass
                if (text.split() or [''])[0].strip().lower() not in ('off', 'shadow', 'use'):
                    errors.append('{}: the bridge mode is off, shadow or use'.format(path))
            elif kind == 'manifest':
                from .cores import registry
                merged = copy.deepcopy(registry.MANIFEST_DEFAULTS)
                merged.update(values)
                merged['name'] = core
                registry.check_manifest(merged, False, path)
        except Exception as error:      # noqa: BLE001 - every loader's refusal is an invalid value
            errors.append(str(error).replace(f, path))
    return errors


def engine_params_errors(path, values):
    """[errors] of a core engine params file: the evaluator's own check (python -m osa_sip.osa_core_eval --batch
    /dev/null --params FILE, what osa_core_engine.sh params --check runs)."""
    if not isinstance(values, dict):
        return ['{}: the params file is not a JSON object'.format(path)]
    repo = os.environ.get('OSA_PUBLIC_REPO') or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__)))))
    package = os.path.join(repo, 'python', 'osa_sip')
    if not os.path.isfile(os.path.join(package, 'osa_sip', 'osa_core_eval.py')):
        return []
    try:
        done = subprocess.run([sys.executable, '-m', 'osa_sip.osa_core_eval', '--batch', '/dev/null', '--params', path],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60,
                              cwd=package)
    except (OSError, subprocess.SubprocessError) as error:
        return ['osa_core_eval: {}'.format(error)]
    if done.returncode != 0:
        lines = [x for x in done.stderr.strip().splitlines() if x.strip()]
        last = lines[-1] if lines else 'refused (exit {})'.format(done.returncode)
        return [last]
    return []


def engine_status(main, ecore):
    """The evaluator's status.json of an engine core ({} when none)."""
    try:
        with open(os.path.join(engine_root(main), ecore, 'status.json'), encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _iso_ts(text):
    try:
        return datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def _parse_value(text):
    try:
        return json.loads(text)
    except ValueError:
        return text


ENGINE_KEYS = {'version', 'fresh_bars', 'min_score', 'min_bars', 'daytrade_lookback', 'volume_steps', 'move_steps',
               'range_steps', 'short_steps', 'catalyst_tagged', 'catalyst_news', 'sar_fresh', 'sar_aligned',
               'macd_fresh', 'macd_rising', 'macd_aligned', 'trend_strong_adx', 'trend_adx', 'trend_strong',
               'trend_aligned', 'trend_weak', 'breakout_full', 'breakout_near', 'breakout_near_long',
               'breakout_near_short', 'squeeze_max', 'small_float', 'small_float_points', 'stop_atr',
               'direction_votes', 'comment', 'comments', 'core', 'updated', 'updated_by'}   # osa_core_lib.h Params


def unknown_keys(source, values):
    """Keys of a trading profile the trader does not know (it warns and ignores them); of an engine params file,
    the keys the evaluator keeps but does not use."""
    if SOURCES.get(source, {}).get('validate') == 'engine':
        return set(values or {}) - ENGINE_KEYS if isinstance(values, dict) else set()
    if SOURCES.get(source, {}).get('validate') != 'trade':
        return set()
    import dataclasses
    from .broker.settings import TradeSettings
    return set(values) - {f.name for f in dataclasses.fields(TradeSettings)}


def effect_of(source, key, core):
    s = SOURCES[source]
    if key in s['restart']:
        eff, why = s['restart'][key]
        return eff, why.replace('{core}', core)
    return HOT, s['when']


def _readers(source, procs, core):
    want = {'trader': ('trader_manager', 'fast_worker'), 'trader_manager': ('trader_manager',),
            'sip_manager': ('sip_manager',), 'regression_manager': ('regression_manager',),
            'news_manager': ('news_manager',), 'sip': ('sip_manager',),
            'engine_eval': ('engine_eval',)}.get(SOURCES[source]['process'], ())
    if want == ('engine_eval',):
        return [p for p in procs if p['kind'] == 'engine_eval' and p['core'] == engine_core(core, not core)]
    return [p for p in procs if p['kind'] in want and (p['core'] or '') == core]


def _last_loaded(data_dir, path):
    """The newest ok state record of `path` from any process (its values: what the running code last applied)."""
    best = None
    for st in read_states(data_dir):
        if os.path.abspath(st.get('file', '')) == os.path.abspath(path) and st.get('ok', True):
            if best is None or st.get('ts', 0) > best.get('ts', 0):
                best = st
    return best


def _engine_pending(main, name, production, path):
    """osa_param_check rows of a core's engine params file: refused by the evaluator (status.json params_error),
    unknown keys, or edited after its last pass started (picked up at the next pass). ([rows], invalid?)"""
    ecore = engine_core(name, production)
    st = engine_status(main, ecore)
    rows = []
    if not st:
        return rows, False
    if st.get('params_error'):
        rows.append((name, 'engine_params', '(file)', 'refused by the evaluator', 'INVALID: ' + str(st['params_error']),
                     HOT, 'engine core {}: the last good params (version {}) stay in use until the file is fixed'
                     .format(ecore, st.get('params_version'))))
        return rows, True
    started = _iso_ts(st.get('started'))
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return rows, False
    if started is not None and mtime > started:
        rows.append((name, 'engine_params', '(file)', 'version {} -> {}'.format(
            st.get('params_version'), short((_read_values(path) or {}).get('version'), 12)), 'valid', HOT,
            'pending since {}: {}'.format(datetime.datetime.fromtimestamp(mtime).strftime('%H:%M:%S'),
                                          SOURCES['engine_params']['when'])))
    for k in sorted(st.get('params_unknown_keys') or []):
        rows.append((name, 'engine_params', k, '(kept, not used)', 'WARN: unknown key, the evaluator ignores it',
                     HOT, 'engine core {}'.format(ecore)))
    return rows, False


def check(args, out=sys.stdout):
    """osa_param_check: the table and the final RESTART NEEDED line. Exit 0 none, 1 an invalid value, 2 a core
    restart, 3 a full restart."""
    main = args.data or main_data_dir()
    repo = args.repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
    from .cores import registry
    try:
        prod_name = registry.load_registry(main)['production']
    except registry.CoreError:
        prod_name = 'public'
    cores = core_roots(main, '--all' if args.all else args.core)
    procs = processes(repo) if args.procs is None else args.procs
    rows = []                       # (core, what, key, change, valid, effect, who)
    invalid = False
    restart = {}                    # core -> effect
    pending = []                    # (data root, path, sha) for --confirm
    for name, root, production in cores:
        core_key = '' if production else name
        cprocs = [p for p in procs if (p['core'] or '') == core_key or (production and p['core'] == prod_name)
                  or (production and p['kind'] in ENGINE_KINDS and p['core'] in ('', 'main'))]
        files = watched_files(root, main, name, production)
        if args.file or args.key:
            path = os.path.abspath(args.file) if args.file else (
                [p for s, p in files if s == 'trade_settings'] or [os.path.join(root, 'trading',
                                                                                'trade_settings_paper.json')])[0]
            src = source_of(path, root, main, name)
            if src is None:
                rows.append((name, 'file', os.path.basename(path), '(not a settings file this tool knows)', '-',
                             FULL, 'unknown file: treated as a full restart'))
                restart[name] = FULL
                continue
            values = _read_values(path)
            if args.key:
                new = dict(values)
                new[args.key] = _parse_value(args.value)
                changes = diff(values, new)
                if not changes:
                    changes = {args.key: [values.get(args.key, '(default)'), new[args.key]]}
            else:
                last = _last_loaded(root, path)
                new = values
                changes = diff(last.get('values', {}) if last else {}, values) if last else {}
            errors = validate(src, path, new, main, name) if SOURCES[src]['validate'] not in ('flag', 'none') else []
            unknown = unknown_keys(src, new)
            for k, (a, b) in sorted(changes.items()):
                mine = [e for e in errors if k in e] or errors
                eff, why = effect_of(src, k, name)
                who = _readers(src, cprocs, core_key)
                state = 'INVALID: ' + '; '.join(mine) if errors else (
                    'WARN: unknown key, the trader ignores it' if k in unknown else 'valid')
                rows.append((name, src, k, '{} -> {}'.format(short(a, 30), short(b, 30)), state, eff,
                             why + (' ({})'.format(', '.join('{} {}'.format(p['kind'], p['pid']) for p in who))
                                    if who and eff == HOT else '')))
                if errors:
                    invalid = True
                elif eff != HOT:
                    restart[name] = max(restart.get(name, HOT), eff, key=ORDER.get)
            continue
        # pending edits: each file vs what the running processes last loaded
        for src, path in files:
            if src == 'engine_params':
                rows_, bad = _engine_pending(main, name, production, path)
                rows.extend(rows_)
                invalid = invalid or bad
                continue
            last = _last_loaded(root, path)
            sha = file_sha(path)
            if last is None or last.get('sha') == sha:
                continue
            values = _read_values(path)
            changes = diff(last.get('values', {}), values)
            errors = validate(src, path, values, main, name)
            if not changes:
                changes = {'(file)': ['sha ' + str(last.get('sha')), 'sha ' + sha]}
            for k, (a, b) in sorted(changes.items()):
                eff, why = effect_of(src, k, name) if k != '(file)' else (HOT, SOURCES[src]['when'])
                rows.append((name, src, k, '{} -> {}'.format(short(a, 30), short(b, 30)),
                             'INVALID: ' + '; '.join(errors) if errors else 'valid', eff,
                             'pending since {}: {}'.format(datetime.datetime.fromtimestamp(
                                 os.path.getmtime(path)).strftime('%H:%M:%S'), why)))
                if errors:
                    invalid = True
                elif eff != HOT:
                    restart[name] = max(restart.get(name, HOT), eff, key=ORDER.get)
            if not errors:
                pending.append((root, path, sha, src))
        # code: long-running processes of this core started before the last HEAD change that matters to them
        for p in stale(repo, cprocs) if not args.no_code else []:
            eff = p['effect']
            rows.append((name, 'code', p['kind'], '{} -> {}'.format(p['since'], p['head']), '-', eff,
                         'pid {} started {} holds old code: {}{}'.format(
                             p['pid'], datetime.datetime.fromtimestamp(p['start']).strftime('%m/%d %H:%M'),
                             ', '.join(p['files'][:6]) + (' ...' if len(p['files']) > 6 else ''),
                             ' (fix: {})'.format(p['fix']) if p.get('fix') else '')))
            restart[name] = max(restart.get(name, HOT), eff, key=ORDER.get)
    widths = (14, 22, 28, 34, 10, 12)
    head = ('core', 'source', 'key', 'change', 'valid', 'effect')
    out.write('  '.join(h.ljust(w) for h, w in zip(head, widths)) + '  who / when\n')
    for r in rows:
        out.write('  '.join(str(c)[:w].ljust(w) if i != 4 else str(c).split(':')[0].ljust(w)
                            for i, (c, w) in enumerate(zip(r[:6], widths))) + '  ' + str(r[6]) + '\n')
        if str(r[4]).startswith(('INVALID', 'WARN')):
            out.write('    ' + str(r[4]) + '\n')
    if not rows:
        out.write('(no pending settings change and no process holding old code)\n')
    if invalid:
        out.write('INVALID value(s): the running processes keep the last good configuration until the file is fixed\n')
    unconfirmed = 0
    if args.confirm and not invalid:
        if not pending:
            out.write('--confirm: no pending edit to confirm (every file is what the processes last loaded)\n')
        for root, path, sha, src in pending:
            if not confirm(root, path, sha, args.timeout, out):
                unconfirmed += 1
    worst = max(restart.values(), key=ORDER.get) if restart else HOT
    full = worst == FULL
    if full:
        out.write('RESTART NEEDED: full\n')
        return 1 if invalid else 3
    names = sorted(n for n, e in restart.items() if e == CORE)
    if names:
        cmds = ['osa_update.sh core-update --core {}'.format(n) for n in names]
        out.write('  run: ' + ' ; '.join(cmds) + '\n')
        out.write('RESTART NEEDED: core {}\n'.format(','.join(names)))
        return 1 if invalid else 2
    out.write('RESTART NEEDED: none\n')
    return 1 if invalid else (4 if unconfirmed else 0)


def confirm(root, path, sha, timeout, out=sys.stdout, sleep=time.sleep, clock=time.time):
    """Wait for a running process to record loading this version of the file; True when it did."""
    deadline = clock() + timeout
    out.write('waiting up to {}s for the next cycle to load {} ...\n'.format(int(timeout), path))
    while True:
        for r in reversed(read_records(root)):
            if os.path.abspath(r.get('file', '')) == os.path.abspath(path) and r.get('sha') == sha:
                if r.get('ok'):
                    out.write('applied at {} by {} pid {}: {}\n'.format(r['at'][11:], r['process'], r['pid'],
                                                                        describe_changes(r.get('changed') or {})
                                                                        or 'loaded'))
                    return True
                out.write('REFUSED at {} by {} pid {}: {}\n'.format(r['at'][11:], r['process'], r['pid'],
                                                                     r.get('error')))
                return False
        if clock() >= deadline:
            out.write('NOT confirmed: no process loaded it within {}s (outside the trading hours no cycle runs)\n'
                      .format(int(timeout)))
            return False
        sleep(2)


def print_table(out=sys.stdout):
    out.write('Parameter sources (hot = picked up without a restart):\n')
    for name, s in SOURCES.items():
        out.write('  {:<26} {}\n      read by: {}\n      takes effect: {}\n      before 11/03: {}\n'.format(
            name, s['title'], s['readers'], s['when'], s['before']))
        for k, (eff, why) in s['restart'].items():
            out.write('      {} -> {}: {}\n'.format(k, eff.upper(), why))
    out.write('\nProcesses:\n')
    for kind, (long_running, what, how) in PROCESSES.items():
        out.write('  {:<19} {:<13} {} - new code: {}\n'.format(kind, 'long-running' if long_running else 'per run',
                                                              what, how))
    out.write('\nCode files of a per-core hot update (first match; anything else is shared):\n')
    for entry in CODE_TABLE:
        out.write('  {:<50} {:<10} {}\n'.format(entry[0], entry[1], entry[3] if len(entry) > 3 else entry[2]))


# ------------------------------------------------------------------------------------------------------------------
# osa_update.sh core-update helpers: is the core's cycle in flight, and the first run after a restart
# ------------------------------------------------------------------------------------------------------------------
def busy(root, mode):
    """[what is in flight] for a core's data root: its trader lock held, its trader manager's child, its SIP run."""
    out = []
    try:
        import fcntl
    except ImportError:
        fcntl = None
    lock = os.path.join(root, 'trading', 'trader_{}.lock'.format(mode))
    if fcntl is not None and os.path.exists(lock):
        with open(lock, 'a') as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                out.append('trader run holds {}'.format(lock))
    try:
        with open(os.path.join(root, 'var', 'osa_sip_trader_manager', mode, 'state.json'), encoding='utf-8') as h:
            st = json.load(h)
        child = st.get('child') if not st.get('stopped') else None
        if child and time.time() - float(st.get('now') or 0) < 120:
            out.append('trader manager child: {} pid {}'.format(child.get('kind'), child.get('pid')))
    except (OSError, ValueError, TypeError):
        pass
    try:
        from . import manager as sipm
        pid = sipm.sip_lock_holder(root)
        if pid:
            out.append('SIP run pid {}'.format(pid))
    except Exception:       # noqa: BLE001
        pass
    return out


def first_run(root, mode, since, timeout, sleep=time.sleep, clock=time.time):
    """The first trader manager history record that started at or after `since` (waits up to timeout), or None."""
    path = os.path.join(root, 'var', 'osa_sip_trader_manager', mode, 'history.jsonl')
    deadline = clock() + timeout
    while True:
        try:
            with open(path, encoding='utf-8') as handle:
                for line in handle:
                    try:
                        h = json.loads(line)
                    except ValueError:
                        continue
                    if float(h.get('start') or 0) >= since:
                        return h
        except OSError:
            pass
        if clock() >= deadline:
            return None
        sleep(5)


def build_parser():
    p = argparse.ArgumentParser(prog='osa_param_check.sh', description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='cmd')
    c = sub.add_parser('check', help='validate settings changes and say HOT or RESTART NEEDED')
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument('--core')
    g.add_argument('--all', action='store_true')
    c.add_argument('--file', help='a settings file (default: the core trading profile)')
    c.add_argument('--key')
    c.add_argument('--value')
    c.add_argument('--confirm', action='store_true', help='wait for the running process to load a pending edit')
    c.add_argument('--timeout', type=float, default=360.0)
    c.add_argument('--no-code', action='store_true', help='settings only (skip the code staleness check)')
    c.add_argument('--data', help='the main data root (default $OSA_DATA)')
    c.add_argument('--repo', help='the checkout (default $OSA_PUBLIC_REPO)')
    k = sub.add_parser('classify', help='classify changed repository files for a hot update of a core')
    k.add_argument('--core', required=True)
    k.add_argument('files', nargs='*')
    s = sub.add_parser('stale', help='long-running processes holding old code, by core')
    s.add_argument('--repo')
    s.add_argument('--format', choices=('text', 'hc'), default='text')
    sub.add_parser('table', help='the audit table')
    b = sub.add_parser('busy', help="what of a core is in flight (exit 1 when something is)")
    b.add_argument('--root', required=True)
    b.add_argument('--mode', default='virtual')
    f = sub.add_parser('first-run', help="the first trader run after a time: exit 0 rc 0, 1 failed, 2 none yet")
    f.add_argument('--root', required=True)
    f.add_argument('--mode', default='virtual')
    f.add_argument('--since', type=float, required=True)
    f.add_argument('--timeout', type=float, default=420.0)
    return p


def main(argv=None, out=sys.stdout):
    args = build_parser().parse_args(argv)
    if args.cmd == 'check':
        if args.key and args.value is None:
            out.write('ERROR - --key needs --value\n')
            return 64
        args.procs = None
        return check(args, out)
    if args.cmd == 'classify':
        files = args.files or [line.strip() for line in sys.stdin if line.strip()]
        rows, worst = classify(files, args.core)
        for path, cls, why in rows:
            out.write('{:<10} {}  ({})\n'.format(cls, path, why))
        out.write('RESULT {}\n'.format(worst))
        return 3 if worst == SHARED else 0
    if args.cmd == 'stale':
        repo = args.repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
        rows = stale(repo)
        by_core = {}
        for r in rows:
            by_core.setdefault(r['core'] or 'public', []).append(r)
        for core in sorted(by_core):
            items = by_core[core]
            fix = ('osa_update.sh core-update --core {}'.format(core)
                   if all(r['effect'] == CORE for r in items) else 'osa_update.sh stop / start (full)')
            what = ', '.join('{} {}'.format(r['kind'], r['pid']) for r in items)
            if args.format == 'hc':
                out.write('{}\t{}\t{}\t{}\n'.format(core, len(items), what, fix))
            else:
                out.write('core {}: {} process(es) hold old code ({}): {}\n'.format(core, len(items), what, fix))
        return 1 if rows else 0
    if args.cmd == 'table':
        print_table(out)
        return 0
    if args.cmd == 'busy':
        items = busy(args.root, args.mode)
        for i in items:
            out.write(i + '\n')
        return 1 if items else 0
    if args.cmd == 'first-run':
        h = first_run(args.root, args.mode, args.since, args.timeout)
        if h is None:
            out.write('none within {:.0f}s\n'.format(args.timeout))
            return 2
        out.write('{} {} at {} rc {} ({}): {}\n'.format(
            h.get('kind'), h.get('result'), datetime.datetime.fromtimestamp(h['start']).strftime('%H:%M:%S'),
            h.get('rc'), h.get('reason', ''), h.get('summary', '')))
        return 0 if h.get('rc') == 0 else 1
    build_parser().print_help(out)
    return 64


if __name__ == '__main__':
    sys.exit(main())
