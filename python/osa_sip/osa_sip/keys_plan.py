#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Which key databases a SIP core reads, in order (automate/osa_keys.sh; design rule 2026-11-03: "The EPDB should be able to
read from multiple databases per core if needed"). Standard library only (the system python3, as the registry).

A core's manifest (cores/<name>/core.json) may list them:
    "keys": [{"db": "personal_keys", "groups": ["webull"]},            # a name: <dir>/<name>.ehd
             {"db": "/path/to/shared.ehd", "dir": "/path/to/drsecrets_dir", "groups": ["finviz", "news", "webull"]}]
A variable is taken from the first database in the list that has it, so a dev core can use its own account keys for
one source and the shared database for the rest. No list (production's default) = the one database of
DRSECRETS_DIR (drsecrets.conf / drtrade_secrets.ehd) for every group. Names and paths only: never a value.

Broker keys follow the registry's rules: a core without broker accounts of its own (OSA_CORE_NO_BROKER=1, set by
osa_core_env.sh) gets no webull keys; only the production core may ever hold the live keys (WEBULL_LIVE_*).

    keys_plan.py [--core NAME] GROUP ...     one line per database: <dir>|<db>|<group group ...>, then
                                             'live <yes|no>' and 'broker <yes|no>'
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def plan(core_name, groups, env=None):
    env = os.environ if env is None else env
    sys.path.insert(0, os.path.dirname(HERE))
    from osa_sip.cores import registry
    base_dir = env.get('DRSECRETS_DIR') or os.path.expanduser('~/.drsecrets')
    production, manifest = True, {}
    try:
        core = registry.resolve(core_name or None, env)
        production, manifest = bool(core.production), core.manifest or {}
    except Exception:                       # noqa: BLE001 - no registry / unknown core: the production default
        pass
    broker = env.get('OSA_CORE_NO_BROKER', '0') != '1'
    want = [g for g in groups if g != 'webull' or broker]
    entries = []
    for e in manifest.get('keys') or []:
        if not isinstance(e, dict) or not e.get('db'):
            continue
        d = os.path.expanduser(str(e.get('dir') or base_dir))
        db = str(e['db'])
        db = os.path.expanduser(db) if ('/' in db or db.endswith('.ehd')) else os.path.join(d, db + '.ehd')
        gs = [g for g in (e.get('groups') or want) if g in want]
        if gs:
            entries.append((d, db, gs))
    if not entries:
        entries = [(base_dir, '', want)]     # '' = the dir's own database (drsecrets.conf / drtrade_secrets.ehd)
    return entries, production, broker


def core_of(core_name, env=None) -> str:
    """The resolved core's name ('' when there is no registry or the core is unknown: the production default)."""
    env = os.environ if env is None else env
    sys.path.insert(0, os.path.dirname(HERE))
    from osa_sip.cores import registry
    try:
        return str(registry.resolve(core_name or None, env).name or '')
    except Exception:                       # noqa: BLE001
        return ''


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    core = os.environ.get('OSA_CORE', '')
    if argv[:1] == ['--core']:
        core, argv = argv[1], argv[2:]
    entries, production, broker = plan(core, argv)
    for d, db, gs in entries:
        print(f"{d}|{db}|{' '.join(gs)}")
    print(f"live {'yes' if production else 'no'}")
    print(f"broker {'yes' if broker else 'no'}")
    name = core_of(core)
    if name:
        print(f"core {name}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
