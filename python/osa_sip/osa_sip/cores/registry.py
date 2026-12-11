# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The core registry: which SIP cores exist, which one is production, and where each one's data lives.

  $OSA_DEV_DATA/cores/registry.json      {"version": 1, "production": "public",
                                          "cores": {"public": {"owner": "", "node": "", "added": "..."}, ...}}
  $OSA_DEV_DATA/cores/<name>/core.json   the core's manifest (MANIFEST_DEFAULTS below)

DEV's cores (12/04/2026): osa_public is DEV (docs/DEVELOPMENT_MODEL.md), and production's cores folder
($OSA_DATA/cores, ~/osa_data/cores) is production's: osa_prod runs its cores there. So DEV's registry, manifests,
promotion requests and every dev core's root live under DEV's data root, $OSA_DEV_DATA (~/osa_public_data, cores_dir),
and nothing here writes under the main data root: every write is checked with python/osa_devdb.py check_dev_write
(DevWriteRefused). DEV keeps reading production's data as before: the main root ($OSA_CORE_MAIN_DATA once a dev core
is activated) for the bars, screeners, news and lists. automate/osa_dev_core_migrate.sh copies DEV cores made before
12/04 from the main root's cores/ (dry run by default; it never changes the source).

No registry file means today's setup: one core, 'public', role production, its data root the main $OSA_DATA.
Roles come from the registry's "production" key only, never from a manifest, so exactly one core is production.

Data roots:
  production core   the main root, today's paths (screeners/sip, trading/, var/...): the website, the C++
                    windows and the trader keep reading the same files whichever core is production
  dev core          $OSA_DEV_DATA/cores/<name>/: its own screeners/sip, trading/<api>/<mode>, var/ (manager, trader
                    manager and regression state), agent/ and logs/

Selecting a core: --core NAME on the scripts, or OSA_CORE=NAME in the environment. No core, or the production
core, changes nothing at all (no environment is set, every path is today's). A dev core is activated by pointing
the OSA environment (OSA_DATA, OSAdata, OSAvar, OSAlogs, ...) at its root, so every child process (a manager's
runs and trader commands) lands there too; OSA_CORE_MAIN_DATA remembers the main root, so resolving again in a
child gives the same root instead of nesting cores/<name>/cores/<name>.

Live gate (live_refusal): live trading is refused unless the selected core is the registry's production core
and its data root is the main root. A dev core trades virtual (later phase) or dry_run; it may use the broker's
paper account only when its manifest says run_mode paper (design rule 2026-10-30: the Webull paper account stays with
production).

Registry switch (set_production, `registry-switch`): only after 20:00 or before 04:00 US Eastern on a weekday, or on
a weekend, and only with no open positions or working orders in the production root's trader ledgers today; --force
overrides both. It switches the registry only: no data is moved.
Promotion (`promote NAME --when now|weekend|"YYYY-MM-DD HH:MM"`, cores/promote.py, as osa_prod's osa_core): the
candidate's managers stopped, its trade settings / params / core.json carried over (.bak kept), then the registry
switch; a later time is a request in cores/promotions.json that `promote-due` (cron) carries out.

Standard library only (Python 3.6+): the SIP, trader and regression managers import it on the system python3.
Run as a script for automate/osa_core.sh and the wrappers: registry.py list|show|env|promote|promotions|promote-cancel|
promote-due|registry-switch|paper-files|gate|managers (see main).
"""

import argparse
import copy
import datetime
import getpass
import json
import os
import re
import sys
import tempfile

PUBLIC = 'public'
REGISTRY_FILE = 'registry.json'
MANIFEST_FILE = 'core.json'
CORES_DIR = 'cores'
NAME_RE = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
RESERVED = ('cores', 'all', 'none', 'main')
ROLES = ('production', 'dev')
RUN_MODES = ('live', 'paper', 'virtual', 'replay')
DATA_MODES = ('shadow', 'independent')
# The stages of the SIP model and the SIP trader a core can keep, retune or replace (base.Core has one
# method per stage)
STAGES = ('screener', 'indicators', 'sip_score', 'daytrade', 'lists', 'intraday', 'regression', 'trading', 'risk')
# Broker trading profiles a core may name (broker.apis.API_NAMES, kept here so this stays standard library only;
# a test checks they match)
API_NAMES = ('webull', 'alpaca', 'ibkr', 'tradier', 'schwab', 'tradestation', 'public', 'etrade')
# Every manifest key, with the default a missing key gets. A dev core runs virtual on production's data
# (shadow) by default; production keeps today's paper account and its own screener.
MANIFEST_DEFAULTS = {
    'name': '',
    'owner': '',                  # the login user it belongs to (its pages show only on that user's login)
    'base': PUBLIC,               # the core it starts from; stages it does not change follow the base
    'version': 1,
    'role': 'dev',                # informational: the registry's "production" decides
    'run_mode': 'virtual',        # live | paper | virtual | replay
    'data_mode': 'shadow',        # shadow (production's inputs) | independent (its own screener)
    'node': '',                   # the machine it runs on: the production managers start a dev core only on its
                                  # node (short host name; init writes this one); '' = nowhere
    'broker_profiles': ['webull'],
    'sip_settings': [],           # analyzer options, e.g. ["--candidates", "30"], put before the run's own
    'lists': {},                  # list sizes: daytrade_top (the long lists, the analyzer's --daytrade-top) and
                                  # short_top (the short lists, used once the short lists are built)
    'weights': {},                # scoring weights (empty: the base core's; phase 5)
    'keys': [],                   # the key databases it reads, in order: [{"db": name or path, "dir": drsecrets dir,
                                  # "groups": [...]}]; first database with a key wins; [] = this host's one database
                                  # (osa_sip/keys_plan.py, automate/osa_keys.sh)
    'runner': '',                 # osa_prod's key (who publishes its SIP runs there); osa_public always publishes
                                  # in Python and ignores it (11/23/2026: osa_public is Python)
    'stages': {},                 # per stage options, {stage: {...}}
    'hotstart': {'enabled': True, 'direct': True},   # its own daily hot list; direct: entries go straight in
    # A dev core's OWN broker accounts, the only way it may reach a broker (run_mode paper): {api: {"account_id":
    # "...", "env": {"WEBULL_PAPER_APP_KEY": "MYCORE_WEBULL_PAPER_APP_KEY", ...}}}. account_id is required and must
    # not be production's; env maps the standard credential names to the core's own variables (none: the same
    # app keys as production, a different account). See broker_env.
    'broker_accounts': {},
    # The broker API a core trades through per mode (design rule 2026-11-04: a dev core trades its own Alpaca PAPER account;
    # production stays on Webull): '' = the trading profile's `api` setting (production: webull). live_api is for the
    # production core only (a dev core is never live).
    'paper_api': '',
    'live_api': '',
    # The website (design rule 2026-10-30): {"upload": true} uploads the core's SIP pages, lists, charts and virtual
    # trader page to the server's osa_data/cores/<name>/ (never production's paths), where the admin page can
    # choose to show them. Off by default (server space and bandwidth).
    'web': {},
    # The Claude_AI core: an AI agent makes the core's decisions (cores/agent.py). {"enabled": true,
    # "backend": "claude_code" | "api", "model": "<set here only>", "deadlines": {point: seconds},
    # "max_age_min": 30, "timeout_sec": 300, "max_turns": 8}. Off for every other core.
    'agent': {},
}
AGENT_BACKENDS = ('claude_code', 'api', 'command')
AGENT_KEYS = ('enabled', 'backend', 'model', 'deadlines', 'max_age_min', 'timeout_sec', 'max_turns', 'auth', 'windows',
              'own_trades', 'live_ok', 'command', 'reply', 'key_env', 'key_file', 'every_min',
              'max_cost_usd_per_day', 'kill_if_net_negative_days', 'price_usd_per_mtok')
AGENT_REPLIES = ('file', 'stdout')
AGENT_AUTHS = ('api_key', 'cli')
# Broker credentials in the environment: a dev core's processes never keep them (broker_env), so a dev core
# can't reach production's accounts even by mistake (design rule 2026-10-30)
BROKER_ENV_RE = re.compile(r'^(WEBULL|ALPACA|APCA|IBKR|SCHWAB|TRADIER|TRADESTATION|ETRADE)_|^OSA_WEBULL_LIVE$')
# Every core's Alpaca PAPER pair from the secrets database (osa_keys.sh group alpaca-paper, records alpaca/paper/<core>):
# scrubbed like the broker variables; a dev core gets only its own back, as ALPACA_PAPER_KEY_ID / _SECRET
CORE_PAPER_ENV_RE = re.compile(r'^OSA_CORE_[A-Z0-9_]+_ALPACA_PAPER_(KEY_ID|SECRET)$')
# ... except the Alpaca MARKET DATA keys (APCA_API_KEY_ID / APCA_API_SECRET_KEY, the secrets database's news/alpaca
# record: SIP bars, snapshots, news): a dev core reads bars like production (11/04: since keys-epdb took the plain
# plain dev key file fallback away, the scrub left the dev cores on Yahoo bars). OSA has no Alpaca broker; one would use
# its own ALPACA_PAPER_* / ALPACA_LIVE_* names, which stay scrubbed.
MARKET_DATA_ENV = ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY')
LIST_KEYS = ('daytrade_top', 'short_top')
PRODUCTION_DEFAULTS = {'role': 'production', 'run_mode': 'paper', 'data_mode': 'independent'}
# Variables a dev core points at its root (set_vars.sh and the wrappers derive the rest from these)
ROOT_VARS = {
    'OSA_DATA': '', 'OSAdata': '', 'OSAvar': 'var', 'OSAlogs': 'logs', 'OSAproc': 'proc', 'OSAetc': 'etc',
    'OSAdb': 'db',
    'OSAscreeners': 'screeners', 'OSAall_stocks': 'all_stocks', 'OSAprofiles': 'profiles',
}
# Manager state folders that would otherwise stay under the main root when set in the environment
MANAGER_DIR_VARS = ('OSA_SIP_MANAGER_DIR', 'OSA_TRADER_MANAGER_DIR')
PROMOTE_FROM = datetime.time(20, 0)    # promotion window on weekdays: 20:00 ...
PROMOTE_UNTIL = datetime.time(4, 0)    # ... to 04:00 (US Eastern), and all weekend


class CoreError(Exception):
    """An unknown core, a bad registry or manifest, or a refused promotion."""


def main_data_dir(env=None):
    """The main $OSA_DATA: OSA_CORE_MAIN_DATA once a dev core was activated, else OSA_DATA / OSAdata / ~/osa_data."""
    env = os.environ if env is None else env
    return os.path.abspath(os.path.expanduser(env.get('OSA_CORE_MAIN_DATA') or env.get('OSA_DATA')
                                              or env.get('OSAdata') or '~/osa_data'))


def dev_data_dir(env=None):
    """DEV's data root: $OSA_DEV_DATA (env first, then this process's environment), else ~/osa_public_data."""
    env = os.environ if env is None else env
    return os.path.abspath(os.path.expanduser(env.get('OSA_DEV_DATA') or os.environ.get('OSA_DEV_DATA')
                                              or '~/osa_public_data'))


def cores_dir(main=None, env=None):
    """DEV's cores folder, $OSA_DEV_DATA/cores, whatever the main root (12/04/2026: the main root's cores/ is
    production's). `main` is kept for the callers' signature only."""
    return os.path.join(dev_data_dir(env), CORES_DIR)


def registry_path(main, env=None):
    return os.path.join(cores_dir(main, env), REGISTRY_FILE)


def _devdb():
    """python/osa_devdb.py (standard library only): DEV's data root and its write check."""
    py = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    if py not in sys.path:
        sys.path.insert(0, py)
    import osa_devdb
    return osa_devdb


def check_dev_write(path, env=None):
    """The path, when it is under DEV's data root; else osa_devdb.DevWriteRefused (a PermissionError): a DEV core
    never writes under the main data root (production's cores, settings, ledgers)."""
    env = os.environ if env is None else env
    return str(_devdb().check_dev_write(path, {'OSA_DEV_DATA': dev_data_dir(env)}))


def check_name(name):
    if not isinstance(name, str) or not NAME_RE.match(name) or name in RESERVED:
        raise CoreError("bad core name {!r}: lower case letters, digits, - and _, starting with a letter, "
                        "at most 32 (not {})".format(name, ', '.join(RESERVED)))
    return name


def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except ValueError as error:
        raise CoreError("cannot read {}: {}".format(path, error))


def default_registry():
    return {'version': 1, 'production': PUBLIC, 'cores': {PUBLIC: {'owner': '', 'node': ''}}}


def load_registry(main, env=None):
    """The registry, or default_registry() when there is no file. A file that names an unknown or badly named
    production core is refused (the scripts stop rather than guess which core trades)."""
    path = registry_path(main, env)
    if not os.path.exists(path):
        return default_registry()
    data = _read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get('cores'), dict) or not data['cores']:
        raise CoreError("{}: needs a \"cores\" object with at least one core".format(path))
    for name, entry in data['cores'].items():
        check_name(name)
        if not isinstance(entry, dict):
            raise CoreError("{}: core {} must be an object".format(path, name))
    production = data.get('production')
    if production not in data['cores']:
        raise CoreError("{}: production core {!r} is not in its cores".format(path, production))
    return data


def save_registry(main, data, env=None):
    os.makedirs(check_dev_write(cores_dir(main, env), env), exist_ok=True)
    _atomic_write(registry_path(main, env), json.dumps(data, indent=2, sort_keys=True) + '\n', env)


def check_manifest(m, production, where=''):
    """Raise CoreError on a manifest the scripts can't trust; return the list of warnings."""
    where = where or m.get('name', '?')
    unknown = sorted(set(m) - set(MANIFEST_DEFAULTS))
    if unknown:
        raise CoreError("{}: unknown manifest keys: {}".format(where, ', '.join(unknown)))
    if m['run_mode'] not in RUN_MODES:
        raise CoreError("{}: run_mode {!r} is not one of {}".format(where, m['run_mode'], ', '.join(RUN_MODES)))
    if m['run_mode'] == 'live' and not production:
        raise CoreError("{}: a dev core cannot ask for live (only the production core trades live)".format(where))
    if m['data_mode'] not in DATA_MODES:
        raise CoreError("{}: data_mode {!r} is not one of {}".format(where, m['data_mode'], ', '.join(DATA_MODES)))
    if m['role'] not in ROLES:
        raise CoreError("{}: role {!r} is not one of {}".format(where, m['role'], ', '.join(ROLES)))
    if not isinstance(m['sip_settings'], list) or not all(isinstance(a, str) for a in m['sip_settings']):
        raise CoreError("{}: sip_settings must be a list of analyzer options (strings)".format(where))
    if any(a == '--core' or a.startswith('--core=') or a == '--data-dir' or a.startswith('--data-dir=')
           for a in m['sip_settings']):
        raise CoreError("{}: sip_settings cannot set --core or --data-dir".format(where))
    bad = [b for b in m['broker_profiles'] if b not in API_NAMES] if isinstance(m['broker_profiles'], list) else [1]
    if bad:
        raise CoreError("{}: broker_profiles must be a list of {}".format(where, ', '.join(API_NAMES)))
    if not isinstance(m['lists'], dict) or set(m['lists']) - set(LIST_KEYS) or not all(
            isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 50 for v in m['lists'].values()):
        raise CoreError("{}: lists takes {} as whole numbers 1-50".format(where, ', '.join(LIST_KEYS)))
    if not isinstance(m['web'], dict) or set(m['web']) - {'upload'} or \
            not isinstance(m['web'].get('upload', False), bool):
        raise CoreError("{}: web takes {{\"upload\": true|false}}".format(where))
    for key in ('weights', 'stages', 'hotstart'):
        if not isinstance(m[key], dict):
            raise CoreError("{}: {} must be an object".format(where, key))
    accounts = m['broker_accounts']
    if not isinstance(accounts, dict) or set(accounts) - set(API_NAMES):
        raise CoreError("{}: broker_accounts takes {}".format(where, ', '.join(API_NAMES)))
    for api, acct in accounts.items():
        if not isinstance(acct, dict) or not str(acct.get('account_id') or '').strip() or \
                set(acct) - {'account_id', 'env'} or not isinstance(acct.get('env', {}), dict) or \
                not all(BROKER_ENV_RE.match(k) and isinstance(v, str) and re.match(r'^[A-Z][A-Z0-9_]*$', v)
                        for k, v in acct.get('env', {}).items()):
            raise CoreError("{}: broker_accounts.{} needs an account_id and optionally env {{STANDARD_NAME: "
                            "CORE_VARIABLE}}".format(where, api))
    agent = m['agent']
    if not isinstance(agent, dict) or set(agent) - set(AGENT_KEYS) or \
            agent.get('backend', 'claude_code') not in AGENT_BACKENDS or \
            not isinstance(agent.get('model', ''), str) or not isinstance(agent.get('deadlines', {}), dict) or \
            not isinstance(agent.get('enabled', False), bool) or agent.get('auth', 'api_key') not in AGENT_AUTHS or \
            not isinstance(agent.get('windows', []), list) or not isinstance(agent.get('own_trades', False), bool) or \
            not isinstance(agent.get('live_ok', False), bool) or agent.get('reply', 'file') not in AGENT_REPLIES or \
            not isinstance(agent.get('command', []), list) or \
            not all(isinstance(a, str) for a in agent.get('command', [])) or \
            not isinstance(agent.get('key_env', ''), str) or not isinstance(agent.get('key_file', ''), str) or \
            (agent.get('backend') == 'command' and not agent.get('command')) or \
            ('every_min' in agent and (isinstance(agent['every_min'], bool) or
                                       not isinstance(agent['every_min'], (int, float)) or agent['every_min'] < 1)):
        raise CoreError("{}: agent takes {} (backend {})".format(where, ', '.join(AGENT_KEYS), ' or '.join(AGENT_BACKENDS)))
    if agent.get('enabled') and production and m['run_mode'] == 'live' and not agent.get('live_ok'):
        raise CoreError("{}: an agent core does not trade live unless its agent.live_ok is true (promote it after its "
                        "virtual results)".format(where))
    for key in ('paper_api', 'live_api'):
        if m[key] and m[key] not in API_NAMES:
            raise CoreError("{}: {} must be one of {} (or empty: the trading profile's api)".format(
                where, key, ', '.join(API_NAMES)))
    if m['live_api'] and not production:
        raise CoreError("{}: live_api is the production core's only (a dev core is never live)".format(where))
    if m['paper_api'] and not production and m['run_mode'] == 'paper' and m['paper_api'] not in accounts:
        raise CoreError("{}: paper_api {} needs the core's own {} account in broker_accounts".format(
            where, m['paper_api'], m['paper_api']))
    if m['run_mode'] == 'paper' and not production and not accounts:
        raise CoreError("{}: run_mode paper needs the core's own broker_accounts (the paper account belongs to "
                        "the production core)".format(where))
    stray = sorted(set(m['stages']) - set(STAGES))
    if stray:
        raise CoreError("{}: unknown stages: {} (stages: {})".format(where, ', '.join(stray), ', '.join(STAGES)))
    warnings = []
    if m['role'] != ('production' if production else 'dev'):
        warnings.append("manifest role {} differs from the registry ({}): the registry decides"
                        .format(m['role'], 'production' if production else 'dev'))
    return warnings


class Core(object):
    """A resolved core: name, manifest, data root and role."""

    production_accounts = None      # {(API, MODE): production's configured account id}, set by broker_env

    def __init__(self, name, manifest, root, main, production, warnings=(), home=None):
        self.name = name
        self.manifest = manifest
        self.root = root
        self.main = main
        self.production = production
        self.warnings = list(warnings)
        self.home = home or dev_data_dir()      # DEV's data root: its cores/ and every DEV write

    @property
    def write_root(self):
        """Where this core's DEV files go (agent files, inputs): its root for a dev core (under $OSA_DEV_DATA), DEV's
        own main root ($OSA_DEV_DATA) for the production core, whose root is the main root (read only)."""
        return self.home if self.production else self.root

    @property
    def role(self):
        return 'production' if self.production else 'dev'

    @property
    def on_main_root(self):
        return os.path.realpath(self.root) == os.path.realpath(self.main)

    def record(self):
        return {'name': self.name, 'role': self.role, 'root': self.root, 'main': self.main,
                'manifest': self.manifest, 'warnings': self.warnings}

    def __repr__(self):
        return 'Core({!r}, {}, {})'.format(self.name, self.role, self.root)


def manifest_path(main, name, env=None):
    return os.path.join(cores_dir(main, env), name, MANIFEST_FILE)


def load_manifest(main, name, production, env=None):
    """The core's manifest, MANIFEST_DEFAULTS (plus PRODUCTION_DEFAULTS for production) filled in."""
    m = copy.deepcopy(MANIFEST_DEFAULTS)
    if production:
        m.update(copy.deepcopy(PRODUCTION_DEFAULTS))
    m['name'] = name
    path = manifest_path(main, name, env)
    if os.path.exists(path):
        data = _read_json(path)
        if not isinstance(data, dict):
            raise CoreError("{} must hold a JSON object".format(path))
        if data.get('name', name) != name:
            raise CoreError("{}: name {!r} is not the folder's {!r}".format(path, data.get('name'), name))
        m.update(data)
    warnings = check_manifest(m, production, path)
    return m, warnings


def analyzer_options(manifest):
    """The analyzer options a core's manifest adds before a run's own: its sip_settings, then its list sizes."""
    out = list(manifest.get('sip_settings') or [])
    if manifest.get('lists', {}).get('daytrade_top'):
        out += ['--daytrade-top', str(manifest['lists']['daytrade_top'])]
    if manifest.get('lists', {}).get('short_top'):
        out += ['--short-top', str(manifest['lists']['short_top'])]
    return out


def requested_name(name=None, env=None):
    """--core NAME, else OSA_CORE, else None (the production core)."""
    env = os.environ if env is None else env
    return (name or env.get('OSA_CORE') or '').strip() or None


def resolve(name=None, env=None):
    """The Core that --core NAME / OSA_CORE names (none: the production core). Raises CoreError for an
    unknown core."""
    env = os.environ if env is None else env
    main = main_data_dir(env)
    reg = load_registry(main, env)
    name = requested_name(name, env) or reg['production']
    check_name(name)
    if name not in reg['cores']:
        raise CoreError("unknown core {!r} (cores: {})".format(name, ', '.join(sorted(reg['cores']))))
    production = name == reg['production']
    # a dev core's root is DEV's ($OSA_DEV_DATA/cores/<name>); the production core keeps the main root (what it reads:
    # the SIP and trader managers of the production core write there only with the data flags, osa_data_flags.sh)
    root = main if production else os.path.join(cores_dir(main, env), name)
    manifest, warnings = load_manifest(main, name, production, env)
    return Core(name, manifest, root, main, production, warnings, dev_data_dir(env))


def broker_access(core):
    """'production' (today's environment), 'own' (a dev core with run_mode paper and its own broker accounts) or
    'none' (every other dev core: no broker credentials at all)."""
    if core.production:
        return 'production'
    if core.manifest['run_mode'] == 'paper' and core.manifest['broker_accounts']:
        return 'own'
    return 'none'


def broker_env(core, env):
    """Scrub the broker credentials out of a dev core's environment (in place): every WEBULL_* / ALPACA_* /
    IBKR_* / SCHWAB_* / TRADIER_* / TRADESTATION_* / ETRADE_* / OSA_WEBULL_LIVE variable goes. A core with its own accounts ('own') then gets
    them back from its own variables (manifest broker_accounts env) or, without a mapping, production's app keys,
    with <API>_PAPER_ACCOUNT_ID set to its own account. Records production's configured account ids on the
    core first (core.production_accounts), for the account check at trader start. Production: untouched."""
    if core.production:
        return
    seen = {}
    for api in API_NAMES:
        for mode in ('PAPER', 'LIVE'):
            value = env.get('{}_{}_ACCOUNT_ID'.format(api.upper(), mode), '').strip()
            if value:
                seen[(api, mode.lower())] = value
    if core.production_accounts is None:
        core.production_accounts = seen
    keep = {}
    if broker_access(core) == 'own':
        for api, acct in core.manifest['broker_accounts'].items():
            prefix = api.upper() + '_PAPER_'
            mapping = account_env(core, api, acct)
            if mapping:
                keep.update({std: env.get(var, '') for std, var in mapping.items()})
            else:
                keep.update({k: v for k, v in env.items() if k.startswith(prefix)})
            keep[prefix + 'ACCOUNT_ID'] = str(acct['account_id']).strip()
            keep.pop(api.upper() + '_LIVE_APP_KEY', None)
    for key in [k for k in env if (BROKER_ENV_RE.match(k) and k not in MARKET_DATA_ENV) or CORE_PAPER_ENV_RE.match(k)]:
        del env[key]
    env.update({k: v for k, v in keep.items() if v})


def core_env_name(name):
    """A core name as it appears in variable names: capitals, every other character '_' (news-trader -> NEWS_TRADER)."""
    return re.sub(r'[^A-Za-z0-9]', '_', str(name)).upper()


def account_env(core, api, acct):
    """The standard credential names -> the core's own variables for one of its broker_accounts: the manifest's env
    mapping, else for Alpaca the core's own EPDB pair (OSA_CORE_<NAME>_ALPACA_PAPER_KEY_ID / _SECRET), else {} (the
    same app keys as production)."""
    mapping = dict((acct or {}).get('env') or {})
    if not mapping and api == 'alpaca':
        n = core_env_name(core.name)
        mapping = {'ALPACA_PAPER_KEY_ID': 'OSA_CORE_{}_ALPACA_PAPER_KEY_ID'.format(n),
                   'ALPACA_PAPER_SECRET': 'OSA_CORE_{}_ALPACA_PAPER_SECRET'.format(n)}
    return mapping


def trade_api(core, mode):
    """The broker API the core trades in this mode ('' = the trading profile's `api`)."""
    if mode == 'live' and not core.production:
        return ''
    return str(core.manifest.get('{}_api'.format(mode)) or '') if mode in ('paper', 'live') else ''


def own_account_refusal(core, api, mode, account_ids):
    """'' when a dev core may trade `api` in `mode` on these accounts (account_ids: the accounts its credentials
    list, first = the default, as the trader picks), else why not: it needs its own declared account, that account
    must be one the credentials reach, and it must not be production's."""
    if core.production:
        return ''
    if mode != 'paper':
        return "core {} is a dev core: no {} trading".format(core.name, mode)
    acct = core.manifest['broker_accounts'].get(api)
    if not acct:
        return "core {} has no own {} account (broker_accounts in its core.json)".format(core.name, api)
    declared = str(acct['account_id']).strip()
    ids = [str(a) for a in account_ids]
    if declared not in ids:
        return "core {}: account {} is not an account of its {} credentials".format(core.name, declared, api)
    production = set()
    if (core.production_accounts or {}).get((api, mode)):
        production.add(core.production_accounts[(api, mode)])
    if not account_env(core, api, acct) and ids:
        production.add(ids[0])          # the same app keys: production trades their first (or configured) account
    if declared in production:
        return ("core {}: account {} is the production core's {} {} account; a dev core needs an account of its "
                "own".format(core.name, declared, api, mode))
    return ''


def core_env(core):
    """The environment variables a core runs with: {} for the production core (today's environment, untouched),
    the dev core's root for every OSA root variable otherwise. OSA_UPLOAD=0: a dev core never uploads to the
    public website."""
    if core.production:
        return {}
    web = bool((core.manifest.get('web') or {}).get('upload'))
    out = {'OSA_CORE': core.name, 'OSA_CORE_MAIN_DATA': core.main, 'OSA_DEV_DATA': core.home,
           # a dev core uploads only with web.upload, and only under the server's cores/<name>/ (osa_upload.sh)
           'OSA_UPLOAD': '1' if web else '0', 'OSA_UPLOAD_PREFIX': '{}/{}'.format(CORES_DIR, core.name) if web else '',
           # the wrappers load no broker credentials for a core without its own accounts (broker_env scrubs the rest)
           'OSA_CORE_NO_BROKER': '1' if broker_access(core) == 'none' else '0'}
    for var, sub in ROOT_VARS.items():
        out[var] = os.path.join(core.root, sub) if sub else core.root
    out['OSA_SIP_MANAGER_DIR'] = os.path.join(core.root, 'var', 'osa_sip_manager')
    out['OSA_TRADER_MANAGER_DIR'] = os.path.join(core.root, 'var', 'osa_sip_trader_manager')
    return out


def activate(name=None, env=None):
    """Resolve the core and, for a dev core, point this process's OSA environment (and so every child's) at its
    root, creating it. Returns the Core. The production core leaves the environment exactly as it is."""
    env = os.environ if env is None else env
    core = resolve(name, env)
    for key, value in core_env(core).items():
        env[key] = value
    broker_env(core, env)
    if not core.production:
        for sub in ('', 'var', 'logs'):
            os.makedirs(check_dev_write(os.path.join(core.root, sub), env), exist_ok=True)
    return core


def data_root(name=None, default=None, env=None):
    """The data root for --core NAME after activate(): `default` (the caller's own default, today's) for the
    production core, the core's root for a dev core."""
    core = activate(name, env)
    return core, (default if core.production else core.root)


def live_refusal(env=None, data_dir=None):
    """'' when the selected core may trade live, else why not: only the registry's production core, on the main
    data root. data_dir: the root the trader actually uses (None: not checked beyond the core's own)."""
    env = os.environ if env is None else env
    try:
        core = resolve(None, env)
    except CoreError as error:
        return "core registry: {}".format(error)
    if not core.production:
        return "core {} is a dev core: only the production core trades live".format(core.name)
    if not core.on_main_root:
        return "core {} is not on the main data root".format(core.name)
    # open question 8.1 (12/10/2026): Option B (AI_CORES_MAY_TRADE_LIVE True) lets an AI core (manifest agent.enabled)
    # go live behind the live switch; Option A is that one line in broker/live_switch.py set False
    from ..broker import live_switch
    agent = (core.manifest or {}).get('agent') if isinstance(core.manifest, dict) else None
    if not live_switch.AI_CORES_MAY_TRADE_LIVE and isinstance(agent, dict) and agent.get('enabled'):
        return "core {} is an AI core: AI cores trade virtual / paper only (live_switch.AI_CORES_MAY_TRADE_LIVE)".format(core.name)
    if data_dir is not None:
        real = os.path.realpath(os.path.expanduser(str(data_dir)))
        if real != os.path.realpath(core.main):
            return "data directory {} is not the main data root {}".format(data_dir, core.main)
        parent = os.path.dirname(real)
        if os.path.basename(parent) == CORES_DIR and os.path.exists(os.path.join(parent, REGISTRY_FILE)):
            return "data directory {} is a dev core's root".format(data_dir)
    return ''


def paper_refusal(env=None):
    """'' when the selected core may use a broker's paper account: the production core, or a dev core with run_mode
    paper and its own broker_accounts (checked against the account the broker reports at trader start:
    own_account_refusal)."""
    env = os.environ if env is None else env
    try:
        core = resolve(None, env)
    except CoreError as error:
        return "core registry: {}".format(error)
    if core.production or broker_access(core) == 'own':
        return ''
    return ("core {} runs {}: the broker's paper account belongs to the production core (a dev core trades paper "
            "only with run_mode paper and its own account in broker_accounts)".format(core.name, core.manifest['run_mode']))


# ------------------------------------------------------------------------------------------------
# Promotion
# ------------------------------------------------------------------------------------------------

def eastern_now():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo('America/New_York'))
    except ImportError:         # Python 3.6-3.8: the wrappers export TZ=America/New_York
        return datetime.datetime.now()


def promote_window_refusal(now):
    """'' inside the promotion window (weekday 20:00-04:00 US Eastern, or a weekend), else why not."""
    if now.weekday() >= 5:
        return ''
    t = now.time()
    if t >= PROMOTE_FROM or t < PROMOTE_UNTIL:
        return ''
    return ("{:%a %H:%M} is inside the trading day: promote after 20:00 or on the weekend (--force switches now)"
            .format(now))


def open_trading(root, day):
    """[(api, mode, what)] for every trader ledger of `day` under root/trading that still holds shares or has
    working orders (the same rule as the trader manager's fast passes: placed / filled lines not yet closed)."""
    found = []
    trading = os.path.join(root, 'trading')
    if not os.path.isdir(trading):
        return found
    for api in sorted(os.listdir(trading)):
        for mode in ('dry_run', 'virtual', 'paper', 'live'):
            path = os.path.join(trading, api, mode, '{:%Y-%m-%d}.jsonl'.format(day))
            if os.path.exists(path):
                what = _ledger_open(path)
                if what:
                    found.append((api, mode, what))
    return found


def _ledger_open(path):
    """'' when the ledger closed everything, else a short description (shares held, working orders). The trader's
    own Ledger decides (as the trader manager's fast passes do); a ledger it can't read counts as open."""
    try:
        from pathlib import Path
        from ..broker.ledger import Ledger
        state = Ledger(Path(path)).state()
        held = {t: h.shares for t, h in state.held().items()}
        working = state.open_orders()
    except Exception as error:          # noqa: BLE001 - unreadable: never promote over a ledger we can't read
        return 'ledger unreadable ({})'.format(error)
    parts = []
    if held:
        parts.append('holds ' + ', '.join('{} {}'.format(t, n) for t, n in sorted(held.items())))
    if working:
        parts.append('{} working order(s)'.format(len(working)))
    return '; '.join(parts)


def set_production(main, name, now=None, force=False, open_check=None, note=''):
    """Make `name` the production core (registry switch only in phase 1). Refuses outside the promotion window
    and while the production root has open positions or working orders today, unless force. Returns
    (old_production, messages)."""
    check_name(name)
    reg = load_registry(main)
    if name not in reg['cores']:
        raise CoreError("unknown core {!r} (cores: {})".format(name, ', '.join(sorted(reg['cores']))))
    old = reg['production']
    if name == old:
        return old, ["{} is already the production core".format(name)]
    now = now or eastern_now()
    messages = []
    why = promote_window_refusal(now)
    if why:
        if not force:
            raise CoreError(why)
        messages.append("forced: " + why)
    open_now = (open_check or open_trading)(main, now.date())
    if open_now:
        why = "the production root still trades today: " + '; '.join('{}/{} {}'.format(*o) for o in open_now)
        if not force:
            raise CoreError(why + " (--force switches anyway)")
        messages.append("forced: " + why)
    load_manifest(main, name, True)      # the new production core's manifest must be valid as production
    reg = copy.deepcopy(reg)
    reg['production'] = name
    history = reg.setdefault('history', [])
    history.append({'time': now.isoformat(), 'from': old, 'to': name, 'forced': bool(messages), 'user': _user(),
                    'note': note})
    del history[:-50]
    save_registry(main, reg)
    messages.append("production core: {} -> {} (data stays where it is; phase 1 moves no files)".format(old, name))
    return old, messages


# Trade setting presets for init --preset (laid over the copy of production's paper settings), read from a JSON file
# ({"presets": {name: {setting: value}}, "off_by_default": [names]}; the format of osa_prod's cpp/osa_cores/core_presets.json).
# cores/core_presets.json here is a generic example: the same preset names and settings with neutral values. OSA's own
# presets are private (personal 12/09): OSA_CORE_PRESETS names their file. A preset in off_by_default starts turned off
# (cores/<name>/var/managers.off written before the core is registered, so the production managers never start it): the
# owner turns it on (osa_core.sh managers ensure NAME).
PRESETS_EXAMPLE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'core_presets.json')


def _load_presets():
    path = os.environ.get('OSA_CORE_PRESETS') or PRESETS_EXAMPLE
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise CoreError("{}: cannot read the presets ({})".format(path, e))
    if not isinstance(data, dict) or not isinstance(data.get('presets'), dict):
        raise CoreError(path + ": no presets")
    return data['presets'], tuple(data.get('off_by_default') or ())


PRESETS, OFF_BY_DEFAULT = _load_presets()


def apply_preset(main, name, preset, apply=False, now=None):
    """Lay PRESETS[preset] over an existing dev core's trading profile (trade_settings_paper.json): the
    changes as [(key, old, new)]; written only with apply (the old file kept as .bak_<stamp>). A virtual or
    replay core only (never production, never one trading a broker account)."""
    if preset not in PRESETS:
        raise CoreError("unknown preset {} (known: {})".format(preset, ', '.join(sorted(PRESETS))))
    reg = load_registry(main)
    manifest, _ = load_manifest(main, name, name == reg.get('production'))
    if name == reg.get('production') or manifest.get('run_mode') not in ('virtual', 'replay'):
        raise CoreError("core {} is production or not virtual / replay: presets only go on dev cores".format(name))
    path = check_dev_write(os.path.join(cores_dir(main), name, 'trading', 'trade_settings_paper.json'))
    try:
        with open(path) as f:
            settings = json.load(f)
    except (OSError, ValueError):
        settings = {}
    changes = [(k, settings.get(k), v) for k, v in sorted(PRESETS[preset].items()) if settings.get(k) != v]
    if apply and changes:
        if os.path.exists(path):
            stamp = (now or eastern_now()).strftime('%Y%m%d_%H%M%S')
            with open(path) as f:
                _atomic_write(path + '.bak_' + stamp, f.read())
        settings.update(PRESETS[preset])
        _atomic_write(path, json.dumps(settings, indent=2, sort_keys=True) + '\n')
    return path, changes


SIP_START_CAPITAL = 25000.0      # 11/30/2026: a new SIP core's virtual account (TAM 50K, FAM 100K: osa_hold_core.sh)


def init_core(main, name, owner='', run_mode='virtual', data_mode='shadow', base=PUBLIC, now=None, preset=''):
    """Add a dev core to DEV's registry (made from default_registry() when there is none) and lay out its root under
    $OSA_DEV_DATA/cores/<name>: core.json (Public's defaults with name and owner), screeners/sip, trading/<api>/virtual
    for each broker profile, var/, logs/ and hotstart/. Its trading profile starts as a copy of DEV's main
    trade_settings_paper.json ($OSA_DEV_DATA/trading), else production's (main, read only), with the PRESETS[preset]
    settings laid over it, and starts with SIP_START_CAPITAL (virtual_cash, goal_base_capital, max_total_exposure at
    least). Refuses a core that exists (the full wizard is a later phase). Nothing is written under the main root."""
    if preset and preset not in PRESETS:
        raise CoreError("unknown preset {} (known: {})".format(preset, ', '.join(sorted(PRESETS))))
    check_name(name)
    reg = load_registry(main)
    root = check_dev_write(os.path.join(cores_dir(main), name))
    if name in reg['cores'] or os.path.exists(os.path.join(root, MANIFEST_FILE)):
        raise CoreError("core {} exists already".format(name))
    manifest = copy.deepcopy(MANIFEST_DEFAULTS)
    import socket
    node = (os.environ.get('DRTRADE_GATE_HOST') or socket.gethostname()).split('.')[0]
    manifest.update(name=name, owner=owner, base=base, run_mode=run_mode, data_mode=data_mode, node=node)
    check_manifest(manifest, False, name)
    for sub in ('screeners/sip/reports', 'screeners/sip/watchlists', 'screeners/sip/validation', 'var', 'logs',
                'hotstart'):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    for api in manifest['broker_profiles']:
        os.makedirs(os.path.join(root, 'trading', api, 'virtual'), exist_ok=True)
    made = []
    if preset in OFF_BY_DEFAULT:        # off before it is registered: the managers' ensure never sees it on
        off = os.path.join(root, 'var', 'managers.off')
        _atomic_write(off, "off by default (preset {}): osa_core.sh managers ensure {} turns it on\n".format(
            preset, name))
        made.append(off)
    src = os.path.join(dev_data_dir(), 'trading', 'trade_settings_paper.json')
    if not os.path.exists(src):
        src = os.path.join(main, 'trading', 'trade_settings_paper.json')      # production's, read only
    dst = os.path.join(root, 'trading', 'trade_settings_paper.json')
    if os.path.exists(src) and not os.path.exists(dst):
        with open(src) as f:
            _atomic_write(dst, f.read())
        made.append(dst)
    if preset:
        try:
            with open(dst) as f:
                settings = json.load(f)
        except (OSError, ValueError):
            settings = {}
        settings.update(PRESETS[preset])
        _atomic_write(dst, json.dumps(settings, indent=2, sort_keys=True) + '\n')
        if dst not in made:
            made.append(dst)
    # 11/30/2026 (osa_prod d5b1e4a): "SIP = 25K, TAM = 50K and FAM = 100K ... on all cores when they start": every new
    # SIP core's virtual account starts with $25K (any preset), its goal base capital the same and its exposure at least
    try:
        with open(dst) as f:
            settings = json.load(f)
    except (OSError, ValueError):
        settings = {}
    settings['virtual_cash'] = SIP_START_CAPITAL
    settings['goal_base_capital'] = SIP_START_CAPITAL
    exp = settings.get('max_total_exposure')
    if not isinstance(exp, (int, float)) or isinstance(exp, bool) or exp < SIP_START_CAPITAL:
        settings['max_total_exposure'] = SIP_START_CAPITAL
    _atomic_write(dst, json.dumps(settings, indent=2, sort_keys=True) + '\n')
    if dst not in made:
        made.append(dst)
    _atomic_write(os.path.join(root, MANIFEST_FILE), json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    reg = copy.deepcopy(reg)
    reg['cores'][name] = {'owner': owner, 'node': '', 'added': (now or eastern_now()).isoformat(timespec='seconds')}
    save_registry(main, reg)
    return root, made


def _user():
    try:
        return getpass.getuser()
    except Exception:
        return ''


def _atomic_write(path, text, env=None):
    """Every file the registry and promotions write: under DEV's data root only (check_dev_write)."""
    check_dev_write(path, env)
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=d)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# ------------------------------------------------------------------------------------------------
# Command line (automate/osa_core.sh and the wrappers' osa_core_env.sh)
# ------------------------------------------------------------------------------------------------

def _shell_quote(value):
    return "'" + str(value).replace("'", "'\\''") + "'"


def build_parser():
    p = argparse.ArgumentParser(prog='osa_core', description='OSA SIP cores: list, show, env, promote')
    sub = p.add_subparsers(dest='command')
    sub.add_parser('list', help='every core, its role and data root')
    sub.add_parser('devcores', help='the names of the dev cores, one a line (for the cron ensure line)')
    s = sub.add_parser('keygate', help="may this core's managers run (an AI core needs an API key)? exit 0 / 1")
    s.add_argument('core')
    s = sub.add_parser('webinfo', help="a dev core's web_core.json for the website (name, owner, modes; no secrets)")
    s.add_argument('--core', default=None)
    s = sub.add_parser('show', help="one core's manifest and paths")
    s.add_argument('name', nargs='?', default=None, help='core (default: --core / OSA_CORE, else production)')
    s.add_argument('--json', action='store_true')
    s = sub.add_parser('env', help='shell exports that select a core (nothing for the production core)')
    s.add_argument('--core', default=None)
    s = sub.add_parser('init', help='add a dev core and lay out its root (the full wizard comes later)')
    s.add_argument('name')
    s.add_argument('--owner', default='', help='the login user it belongs to')
    s.add_argument('--run-mode', default='virtual', choices=[m for m in RUN_MODES if m != 'live'])
    s.add_argument('--data-mode', default='shadow', choices=DATA_MODES)
    s.add_argument('--preset', default='', choices=[''] + sorted(PRESETS),
                   help='trade settings laid over the copy of production\'s paper settings (news_trader, candles, '
                        'china_timing: starts off, managers.off)')
    s = sub.add_parser('preset', help="lay a preset's trade settings over an existing dev core (dry run)")
    s.add_argument('name')
    s.add_argument('--preset', required=True, choices=sorted(PRESETS))
    s.add_argument('--apply', action='store_true', help='write them (the old file kept as .bak_<stamp>)')
    s = sub.add_parser('replay', help='replay a dev core against the production core, day by day')
    s.add_argument('--core', required=True)
    s.add_argument('--from', dest='first', required=True, help='YYYY-MM-DD')
    s.add_argument('--to', dest='last', default=None, help='YYYY-MM-DD (default: --from)')
    s.add_argument('--jobs', type=int, default=None,
                   help='days replayed in parallel worker processes (default: min(4, cpus - 1); 1 = one at a time)')
    s = sub.add_parser('promote', help='make a core the production core with its settings, now, at the weekend or at a '
                                       'set time (cores/promote.py; a later time is a request promote-due carries out)')
    s.add_argument('name')
    s.add_argument('--when', default=None, help='now | weekend | "YYYY-MM-DD HH:MM" (US Eastern); required')
    s.add_argument('--force', action='store_true', help='promote with open positions or working orders in production')
    s.add_argument('--note', default='')
    s.add_argument('--dry-run', action='store_true', help='check only, change nothing')
    s.add_argument('--skip-cpp-check', action='store_true',
                   help="promote without checking that the C++ run (osa_sip_run) writes what the core's Python run wrote")
    sub.add_parser('promotions', help='the promotion requests (cores/promotions.json)')
    s = sub.add_parser('promote-cancel', help='drop the pending promotion request (of NAME)')
    s.add_argument('name', nargs='?', default=None)
    sub.add_parser('promote-due', help='cron every minute: carry out a pending request whose time came')
    s = sub.add_parser('registry-switch', help="the registry alone (the old promote: after 20:00 or on the weekend, "
                                               "production flat; --force overrides both)")
    s.add_argument('name')
    s.add_argument('--force', action='store_true')
    s.add_argument('--note', default='')
    s = sub.add_parser('paper-files', help='the paper settings files the paper settings scripts may change')
    s.add_argument('--include-off', action='store_true')
    s = sub.add_parser('gate', help="'' (exit 0) or why the selected core may not trade that mode (exit 1)")
    s.add_argument('mode', choices=('live', 'paper'))
    s = sub.add_parser('managers', help="a dev core's managers: stop (managers.off + stop them), start (remove "
                                        "managers.off), status")
    s.add_argument('action', choices=('stop', 'start', 'status'))
    s.add_argument('name')
    return p


def paper_settings_files(main, include_off=False):
    """The paper trade settings files the paper settings scripts may change: production's
    trading/trade_settings_paper.json and each dev core's cores/<name>/trading/trade_settings_paper.json, leaving out a
    core turned off (cores/<name>/var/managers.off) unless include_off, so a disabled core stays as it was."""
    out = [os.path.join(main, 'trading', 'trade_settings_paper.json')]
    base = cores_dir(main)
    for name in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        path = os.path.join(base, name, 'trading', 'trade_settings_paper.json')
        if not os.path.exists(path):
            continue
        if not include_off and os.path.exists(os.path.join(base, name, 'var', 'managers.off')):
            continue
        out.append(path)
    return out


def key_gate(manifest, env=None, key_file=None) -> str:
    """'' when a core may run its managers, else why not: an AI core (its manifest's agent enabled, e.g. claude_ai)
    runs only with its API key in the environment (unless its agent.auth is 'cli': the claude_code backend on the
    logged-in Claude Code CLI, 11/24) - ANTHROPIC_API_KEY (agent.key_env), which automate/drsecrets.sh fills from the
    encrypted secrets store (cores/agent_runner.api_key). 12/10/2026, no plaintext keys: a configured agent.key_file or
    the old default key file (key_file) is refused with the migration command (plain_keys.py). design rule 11/02:
    "default it to using an API key so it will not run by default unless you have an API key". Never logs the key."""
    agent = (manifest or {}).get('agent') or {}
    if not agent.get('enabled'):
        return ''
    from . import agent_runner, plain_keys
    if isinstance(agent.get('key_file'), str) and agent.get('key_file'):
        return plain_keys.refusal('', agent['key_file'])
    if agent.get('auth') == 'cli' and agent.get('backend', 'claude_code') != 'api':   # claude_code or command
        return ''       # 11/24: the logged-in Claude Code CLI (as a Remote Control session) instead of a key
    kw = agent_runner.key_args(agent)
    if key_file:
        kw['key_file'] = key_file
    try:
        agent_runner.api_key(env, **kw)
    except agent_runner.AgentRunError as error:
        return str(error) if str(error).startswith('plaintext key file refused') else 'no API key'
    return ''


def main(argv=None, env=None, out=None):
    env = os.environ if env is None else env
    out = out or sys.stdout
    args = build_parser().parse_args(argv)
    try:
        if args.command == 'env':
            core = resolve(args.core, env)
            for key, value in sorted(core_env(core).items()):
                out.write("export {}={}\n".format(key, _shell_quote(value)))
            if not core.production:         # the shell drops the broker credentials too (broker_env)
                for key in sorted(k for k in env if BROKER_ENV_RE.match(k)):
                    out.write("unset {}\n".format(key))
            return 0
        main_root = main_data_dir(env)
        if args.command == 'webinfo':
            core = resolve(args.core, env)
            m = core.manifest
            out.write(json.dumps({'name': core.name, 'role': core.role, 'owner': m['owner'], 'run_mode': m['run_mode'],
                                  'data_mode': m['data_mode'], 'side': 'long'}, sort_keys=True) + '\n')
            return 0
        if args.command == 'keygate':      # exit 0: may run; 1: not (the reason on stdout, never the key)
            core = resolve(args.core, env)
            why = key_gate(core.manifest, env)
            out.write((why or 'ok') + '\n')
            return 1 if why else 0
        if args.command == 'devcores':
            reg = load_registry(main_root)
            for name in sorted(n for n in reg['cores'] if n != reg['production']):
                out.write(name + '\n')
            return 0
        if args.command == 'list':
            reg = load_registry(main_root)
            out.write("{:<16} {:<10} {:<8} {:<12} {}\n".format('core', 'role', 'run', 'data', 'root'))
            for name in sorted(reg['cores']):
                core = resolve(name, env)
                out.write("{:<16} {:<10} {:<8} {:<12} {}\n".format(
                    name, core.role, core.manifest['run_mode'], core.manifest['data_mode'], core.root))
            if not os.path.exists(registry_path(main_root)):
                out.write("(no {}: the default, one production core 'public' on today's paths)\n"
                          .format(registry_path(main_root)))
            return 0
        if args.command == 'show':
            core = resolve(args.name, env)
            if args.json:
                out.write(json.dumps(core.record(), indent=2, sort_keys=True) + '\n')
                return 0
            out.write("core {} ({}), root {}\n".format(core.name, core.role, core.root))
            for key in sorted(core.manifest):
                out.write("  {:<16} {}\n".format(key, json.dumps(core.manifest[key])))
            for w in core.warnings:
                out.write("WARNING: {}\n".format(w))
            return 0
        if args.command == 'init':
            root, made = init_core(main_root, args.name, args.owner, args.run_mode, args.data_mode,
                                   preset=args.preset)
            out.write("core {} added: {} (run_mode {}, data_mode {})\n".format(args.name, root, args.run_mode,
                                                                            args.data_mode))
            for path in made:
                out.write("  trading profile from production: {}\n".format(path))
            return 0
        if args.command == 'preset':
            path, changes = apply_preset(main_root, args.name, args.preset, args.apply)
            verb = 'set' if args.apply else 'would set'
            for key, old, new in changes:
                out.write("  {} {}: {} -> {}\n".format(verb, key, json.dumps(old), json.dumps(new)))
            out.write("{}: {} change(s) {}{}\n".format(path, len(changes), 'written' if args.apply else 'found',
                                                       '' if args.apply or not changes else ' (dry run: --apply)'))
            return 0
        if args.command == 'replay':
            from . import compare           # pandas: only here, so the managers never load it
            first = datetime.date.fromisoformat(args.first)
            last = datetime.date.fromisoformat(args.last) if args.last else first
            core = activate(args.core, env)
            frame, csv_path, html_path = compare.run(core, first, last, jobs=args.jobs)
            out.write(frame.round(2).to_string(index=False) + '\n')
            out.write("written: {}\n         {}\n".format(csv_path, html_path))
            return 0
        if args.command == 'paper-files':
            for path in paper_settings_files(main_root, args.include_off):
                out.write(path + '\n')
            return 0
        if args.command == 'gate':
            why = live_refusal(env) if args.mode == 'live' else paper_refusal(env)
            if why:
                out.write(why + '\n')
            return 1 if why else 0
        if args.command == 'managers':
            from . import promote as promo
            return promo.managers(main_root, args.action, args.name, out, env)
        if args.command in ('promote', 'promote-due', 'promote-cancel', 'registry-switch', 'promotions'):
            return _promotion_command(args, main_root, env, out)
        build_parser().print_usage(sys.stderr)
        return 64
    except CoreError as error:
        sys.stderr.write("ERROR: {}\n".format(error))
        return 2


PROMOTE_USAGE = ('usage: osa_core promote NAME --when now|weekend|"YYYY-MM-DD HH:MM" [--force] [--note TEXT] '
                 '[--dry-run]\n')


def _promotion_command(args, main_root, env, out):
    """promote / promotions / promote-cancel / promote-due / registry-switch (cores/promote.py; PROD osa_core). The
    ones that change something hold cores/promotions.lock for their whole run."""
    from . import promote as promo
    if args.command == 'promote' and not args.when:
        sys.stderr.write(PROMOTE_USAGE)
        return 64
    now = promo.eastern_now(env)
    if args.command == 'promotions':
        return promo.list_requests(main_root, out)
    lock = promo.PromotionLock(main_root, tries=1 if args.command == 'promote-due' else 600)
    if not lock.acquire():
        lock.release()
        if args.command == 'promote-due':
            return 0                    # the next minute's run tries again
        raise CoreError("another promotion holds {}".format(os.path.join(cores_dir(main_root), promo.LOCK_FILE)))
    try:
        if args.command == 'registry-switch':
            _old, messages = set_production(main_root, args.name, now=now, force=args.force, note=args.note)
            for m in messages:
                out.write(m + '\n')
            return 0
        if args.command == 'promote-cancel':
            return promo.cancel(main_root, args.name, now, out)
        if args.command == 'promote-due':
            return promo.due(main_root, now, out, env)
        core = resolve(args.name, env)
        if core.production:
            raise CoreError("{} is already the production core".format(args.name))
        manifest, _warnings = load_manifest(main_root, args.name, True)      # valid as production
        promo.when_at(args.when, now)                                          # a bad / past --when: refused first
        # dev and testing in Python, production in C++ (design rule 2026-11-03): a core whose runs C++ will publish
        # must be matched by osa_sip_run first (osa_sip/runner.py promote_check); DEV only, at request time
        if not args.dry_run and str(manifest.get('runner') or 'cpp').lower() == 'cpp' and not args.skip_cpp_check:
            from ..runner import promote_check
            ok, report = promote_check(main_root, args.name, env=env)
            for line in report:
                out.write('C++ check: ' + line + '\n')
            if not ok:
                raise CoreError("the C++ SIP run does not match {}'s Python runs: port the change to osa_prod's "
                                "cpp/osa_sip_run first (--skip-cpp-check promotes anyway; its runs would then publish C++ output "
                                "without the change)".format(args.name))
        return promo.request(main_root, args.name, args.when, args.force, args.note, now, args.dry_run, env, out)
    finally:
        lock.release()


if __name__ == '__main__':
    # run as `-m osa_sip.cores.registry`: through the package's module, so cores/promote.py (which imports it)
    # raises the same CoreError class this main catches
    from osa_sip.cores import registry as _registry
    sys.exit(_registry.main())
