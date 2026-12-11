# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The news API keys and where they come from, the same way as the SIP trader's keys:

  production  the encrypted secrets database (automate/drsecrets.sh, group `news`: an EPDB record per service,
              opened with the host's key): the wrappers run `source drsecrets.sh news` before Python starts
  old file    the plain dev key file ($OSA_NEWS_ENV, KEY=value): never read for a key (12/10/2026: no plaintext keys; the jobs
              refuse it); only import_keys() reads it once, to copy it into the database

RECORDS maps each record of the database to its variables and fields (2 username, 3 password; the drsecrets.sh
map has the same lines). status() tells, per variable, whether the store, the dev file and the environment have
it, never its value. import_keys() copies the dev file's values into the database with epdb_auth_tool
(--update-record, or --add-record for a new record), the values only on its stdin, a dry run unless apply.
set_key() does the same for one variable typed at a hidden prompt (no file, argv, echo or shell history).
"""

from __future__ import annotations

import os
import subprocess

from .secrets import env_file, read_env_file

# record -> [(variable, field name, field number)]
RECORDS = {
    'news/sec': [('OSA_SEC_USER_AGENT', 'password', 3)],
    'news/alpaca': [('APCA_API_KEY_ID', 'username', 2), ('APCA_API_SECRET_KEY', 'password', 3)],
    'news/massive': [('MASSIVE_API_KEY', 'password', 3)],
    'news/finnhub': [('FINNHUB_API_KEY', 'password', 3)],
    'news/alphavantage': [('ALPHAVANTAGE_API_KEY', 'password', 3)],
    'news/marketaux': [('MARKETAUX_API_TOKEN', 'password', 3)],
    'news/benzinga': [('BENZINGA_API_KEY', 'password', 3)],
    'news/polygon': [('POLYGON_API_KEY', 'password', 3)],
    'news/tiingo': [('TIINGO_API_KEY', 'password', 3)],
    'news/fred': [('FRED_API_KEY', 'password', 3)],              # the calendar's release dates and actuals
}
VARIABLES = [v for fields in RECORDS.values() for v, _, _ in fields]


def drsecrets(repo=None) -> str:
    repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
    return os.path.join(repo, 'automate', 'drsecrets.sh')


def store_state(repo=None, runner=None) -> dict:
    """{variable: 'set' | 'missing'} from `drsecrets.sh check news` (names only), or {} with the reason in
    '_error' when the store cannot be read here."""
    script = drsecrets(repo)
    run = runner or (lambda argv: subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                 stderr=subprocess.PIPE, universal_newlines=True, timeout=60))
    if not os.path.exists(script):
        return {'_error': f"no {script}"}
    try:
        res = run([script, 'check', 'news'])
    except (OSError, subprocess.SubprocessError) as error:
        return {'_error': str(error)}
    out = {}
    for line in (res.stdout or '').splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == 'news':
            out[parts[1]] = parts[-1]
    if not out:
        out['_error'] = (res.stderr or res.stdout or f"exit {res.returncode}").strip().splitlines()[-1:] or ['no answer']
        out['_error'] = out['_error'][0]
    return out


def status(env=None, repo=None, runner=None, path=None) -> list:
    """([(variable, record, in the store, in the dev file, in the environment)], why the store is unreadable or '')
    with yes / no (? when the store cannot be read)."""
    env = os.environ if env is None else env
    store = store_state(repo, runner)
    dev = {}            # 12/10/2026: the plain dev file is never read for a key (the "dev file" column stays "no")
    out = []
    for record, fields in RECORDS.items():
        for var, _, _ in fields:
            s = '?' if '_error' in store else ('yes' if store.get(var) == 'set' else 'no')
            out.append((var, record, s, 'yes' if dev.get(var) else 'no', 'yes' if env.get(var) else 'no'))
    return out, store.get('_error', '')


def _escape(value: str) -> str:
    return value.replace('\\', '\\\\').replace('\n', '\\n').replace('\t', '\\t')


def conf(path=None) -> dict:
    """drsecrets.conf (KEY=value, no secrets): the tool, the database and the master key file."""
    d = os.environ.get('DRSECRETS_DIR') or os.path.expanduser('~/.drsecrets')
    out = {'DRSECRETS_DIR': d}
    try:
        with open(path or os.path.join(d, 'drsecrets.conf'), encoding='utf-8') as handle:
            for line in handle:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    out[k.strip()] = os.path.expandvars(os.path.expanduser(v.strip().strip('"\'')))
    except OSError:
        pass
    out.setdefault('DRSECRETS_DB', os.path.join(d, 'drtrade_secrets.ehd'))
    out.setdefault('EPDB_AUTH_TOOL', 'epdb_auth_tool')
    return out


def _write_record(record: str, have: list, apply: bool, c: dict, run, log) -> bool:
    """have = [(field name, value)]: --update-record, else --add-record; the values on stdin only."""
    base = [c['EPDB_AUTH_TOOL'], f"--key={c['DRSECRETS_MASTER_KEY']}", '--non-interactive']
    data = ''.join(f"{name}={_escape(value)}\n" for name, value in have)
    dry = [] if apply else ['--dry-run']
    res = run(base + dry + [f'--update-record={record}', '--record-fd=0', c['DRSECRETS_DB']], data)
    how = 'updated'
    if res.returncode != 0:              # a new record: add it (with its title)
        res = run(base + dry + [f'--add-record={record}', '--record-fd=0', c['DRSECRETS_DB']], f"title={record}\n" + data)
        how = 'added'
    if res.returncode != 0:
        text = (res.stdout or '').strip().splitlines()
        log(f"ERROR - {record}: epdb_auth_tool exit {res.returncode}: {text[-1] if text else ''}")
        return False
    log(f"{'' if apply else 'DRY RUN - would be '}{how}: {record}")
    return True


def _runner(runner):
    return runner or (lambda argv, data: subprocess.run(argv, input=data, stdout=subprocess.PIPE,
                                                        stderr=subprocess.STDOUT, universal_newlines=True, timeout=120))


def set_key(var: str, apply: bool = False, prompt=None, runner=None, conf_path=None, log=print) -> int:
    """One variable of RECORDS into the database, typed at a hidden prompt (getpass): never a file, an argv, an
    echo or the shell history. Dry run unless apply. Returns 0 / 1."""
    found = [(record, name) for record, fields in RECORDS.items() for v, name, _ in fields if v == var]
    if not found:
        log(f"ERROR - {var} is not a news key (keys.RECORDS)")
        return 1
    if len(RECORDS[found[0][0]]) > 1:
        log(f"ERROR - {found[0][0]} holds more than one variable: use --import")
        return 1
    c = conf(conf_path)
    if c.get('DRSECRETS_KEY_SOURCE', 'master') != 'master' or not c.get('DRSECRETS_MASTER_KEY'):
        log("ERROR - writing needs the database's master key (DRSECRETS_KEY_SOURCE=master in drsecrets.conf): "
            "run it on the workstation")
        return 1
    import getpass
    value = (prompt or getpass.getpass)(f"{var} (not shown): ").strip()
    if not value:
        log("ERROR - nothing typed: nothing changed")
        return 1
    ok = _write_record(found[0][0], [(found[0][1], value)], apply, c, _runner(runner), log)
    value = None
    if ok and not apply:
        log(f"Dry run: nothing changed. Run again with --apply, then `drsecrets.sh check news`.")
    return 0 if ok else 1


def import_keys(apply: bool = False, path=None, runner=None, conf_path=None, log=print) -> int:
    """Copies the dev file's news keys into the encrypted database (one record per service). Dry run unless apply
    (epdb_auth_tool --dry-run). Needs the workstation's master key (DRSECRETS_KEY_SOURCE master). Returns 0 / 1."""
    c = conf(conf_path)
    if c.get('DRSECRETS_KEY_SOURCE', 'master') != 'master' or not c.get('DRSECRETS_MASTER_KEY'):
        log("ERROR - importing needs the database's master key (DRSECRETS_KEY_SOURCE=master in drsecrets.conf): "
            "run it on the workstation")
        return 1
    dev = read_env_file(path or env_file())
    if not dev:
        log(f"ERROR - no keys in {path or env_file()} (missing, empty, or readable by others: chmod 600)")
        return 1
    run = runner or (lambda argv, data: subprocess.run(argv, input=data, stdout=subprocess.PIPE,
                                                       stderr=subprocess.STDOUT, universal_newlines=True, timeout=120))
    base = [c['EPDB_AUTH_TOOL'], f"--key={c['DRSECRETS_MASTER_KEY']}", '--non-interactive']
    bad = 0
    for record, fields in RECORDS.items():
        have = [(name, dev[var]) for var, name, _ in fields if dev.get(var)]
        if not have:
            continue
        data = ''.join(f"{name}={_escape(value)}\n" for name, value in have)
        names = ', '.join(var for var, _, _ in fields if dev.get(var))
        dry = [] if apply else ['--dry-run']
        res = run(base + dry + [f'--update-record={record}', '--record-fd=0', c['DRSECRETS_DB']], data)
        how = 'updated'
        if res.returncode != 0:          # a new record: add it (with its title)
            res = run(base + dry + [f'--add-record={record}', '--record-fd=0', c['DRSECRETS_DB']],
                      f"title={record}\n" + data)
            how = 'added'
        if res.returncode != 0:
            bad += 1
            text = (res.stdout or '').strip().splitlines()
            log(f"ERROR - {record} ({names}): epdb_auth_tool exit {res.returncode}: {text[-1] if text else ''}")
        else:
            log(f"{'' if apply else 'DRY RUN - would be '}{how}: {record} ({names})")
    if not apply:
        log("Dry run: nothing changed. Add --apply to write the records, then `drsecrets.sh check news`.")
    return 1 if bad else 0
