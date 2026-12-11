# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The owner's settings and records that left var/ (install 2026-11-02n; personal: "var, proc and logs are for the node
they are on only", so DRCM no longer mirrors var/):

    etc/osa_sip_manager/config.json             was var/osa_sip_manager/config.json (the SIP process manager)
    etc/osa_news_manager/config.json            was var/osa_news_manager/config.json (the news manager)
    etc/osa_regression/config.json              was var/osa_regression/config.json (regression placement)
    etc/osa_sip_trader_manager/<mode>/config.json   was var/osa_sip_trader_manager/<mode>/config.json
    db/settings/{changes.jsonl,backups/}        was var/osa_settings/ (the settings GUI's change history)
    db/regression/<model>/{human.json,frozen.json}  was var/osa_regression/<model>/ (the owner's overrides;
                                                corrections.json and history/ stay in var: each node's own fits)
    db/monitor/human_actions.jsonl              was var/osa_monitor/human_actions.jsonl (the monitors' overrides)

A dev core keeps the same layout under cores/<name>/ (its $OSAetc, $OSAvar).

Every reader and writer picks the file (or, for db/settings, the folder) with datapaths.pick(new, old): the new one
when it exists, else the old one when that exists, else the new one. So until the migration copies a file
(install_20261102n/migrate_paths.py) everything keeps using the old file, and afterwards the new one.
"""

from __future__ import annotations

import os
from pathlib import Path

from .datapaths import data_root, db_root, pick, var_root

CONFIG = 'config.json'


def etc_root(data=None) -> Path:
    """$OSAetc, else <data>/etc (an explicit data root wins)."""
    if data is None and os.environ.get('OSAetc'):
        return Path(os.environ['OSAetc']).expanduser()
    return data_root(data) / 'etc'


def etc_twin(state_dir) -> Path | None:
    """The etc/ folder of a manager's var/ state folder: <root>/var/osa_x[/sub] -> <root>/etc/osa_x[/sub]; None
    when the folder isn't var/osa_* (a test's own folder, a --dir somewhere else: its config stays beside it)."""
    parts = Path(state_dir).expanduser().parts
    for i in range(len(parts) - 2, -1, -1):
        if parts[i] == 'var' and parts[i + 1].startswith('osa_'):
            return Path(*parts[:i], 'etc', *parts[i + 1:])
    return None


def state_config(state_dir, env_var: str = '') -> Path:
    """The config.json of a manager whose state folder is state_dir: $<env_var> when set, else
    pick(etc twin, state_dir/config.json)."""
    if env_var and os.environ.get(env_var):
        return Path(os.environ[env_var]).expanduser()
    old = Path(state_dir).expanduser() / CONFIG
    twin = etc_twin(state_dir)
    return pick(twin / CONFIG, old) if twin is not None else old


def sip_manager_config(var=None) -> Path:
    """The SIP process manager's config.json ($OSA_SIP_MANAGER_CONFIG, else etc/, else the old var/ file)."""
    if os.environ.get('OSA_SIP_MANAGER_CONFIG'):
        return Path(os.environ['OSA_SIP_MANAGER_CONFIG']).expanduser()
    if var is None and os.environ.get('OSA_SIP_MANAGER_DIR'):
        return state_config(os.environ['OSA_SIP_MANAGER_DIR'])
    return state_config(Path(var or var_root()) / 'osa_sip_manager')


def news_manager_config(var=None) -> Path:
    if os.environ.get('OSA_NEWS_MANAGER_CONFIG'):
        return Path(os.environ['OSA_NEWS_MANAGER_CONFIG']).expanduser()
    if var is None and os.environ.get('OSA_NEWS_MANAGER_DIR'):
        return state_config(os.environ['OSA_NEWS_MANAGER_DIR'])
    return state_config(Path(var or var_root()) / 'osa_news_manager')


def regression_config(var=None) -> Path:
    if os.environ.get('OSA_REGRESSION_CONFIG'):
        return Path(os.environ['OSA_REGRESSION_CONFIG']).expanduser()
    return state_config(Path(var or var_root()) / 'osa_regression')


def _db_twin(var_path: Path, db_sub: str) -> Path:
    """The db/ path for a var/ path: <root>/var/... -> <root>/db/<db_sub>; $OSAdb when var is $OSAvar."""
    var_path = Path(var_path).expanduser()
    parts = var_path.parts
    if 'var' in parts:
        i = len(parts) - 1 - parts[::-1].index('var')
        root = Path(*parts[:i])
        env_var = os.environ.get('OSAvar')
        if os.environ.get('OSAdb') and env_var and Path(env_var).expanduser() == Path(*parts[:i + 1]):
            return Path(os.environ['OSAdb']).expanduser() / db_sub
        return root / 'db' / db_sub
    return db_root() / db_sub


def settings_history_dir(var=None) -> Path:
    """The settings GUI's change history folder (changes.jsonl, backups/): db/settings, else var/osa_settings."""
    old = Path(var or var_root()) / 'osa_settings'
    return pick(_db_twin(old, 'settings'), old)


def regression_override(model: str, name: str, var=None) -> Path:
    """The owner's override file of a regression model (human.json, frozen.json): db/regression/<model>/<name>,
    else var/osa_regression/<model>/<name>."""
    old = Path(var or var_root()) / 'osa_regression' / model / name
    return pick(_db_twin(old, os.path.join('regression', model, name)), old)


def regression_override_for(model_dir) -> tuple:
    """(human.json, frozen.json) for a model folder <root>/var/osa_regression/<model> (any folder: a test's own
    folder that isn't under var/ keeps both beside it)."""
    model_dir = Path(model_dir).expanduser()
    out = []
    for name in ('human.json', 'frozen.json'):
        old = model_dir / name
        if 'var' in model_dir.parts:
            out.append(pick(_db_twin(old, os.path.join('regression', model_dir.name, name)), old))
        else:
            out.append(old)
    return tuple(out)


def human_actions_file(var=None) -> Path:
    """The monitors' override record: db/monitor/human_actions.jsonl, else var/osa_monitor/human_actions.jsonl."""
    old = Path(var or var_root()) / 'osa_monitor' / 'human_actions.jsonl'
    return pick(_db_twin(old, os.path.join('monitor', 'human_actions.jsonl')), old)
