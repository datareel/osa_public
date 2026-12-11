# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The refusal of plaintext key files ("Nothing can stay plain text for keys", 12/10/2026); osa_prod's twin is
cpp/osa_cores/plain_keys.h (the same messages).

Every key comes from the environment that automate/drsecrets.sh fills from the encrypted secrets store (an AI core's
agent key: group anthropic -> ANTHROPIC_API_KEY, gemini -> GEMINI_API_KEY). A plaintext key file is never read: a
configured agent.key_file, or the old default file ~/.config/osa/<key_env in lower case> (anthropic_api_key,
gemini_api_key, ...), is refused with the migration command, even when the environment has the key (no silent
fallback). The one-time move is automate/osa_key_files_migrate.sh. Only whether a file is there is looked at.
"""

from __future__ import annotations

import os
from pathlib import Path

MIGRATE = 'automate/osa_key_files_migrate.sh'


def expand(path: str) -> str:
    """~ and ~/... to $HOME (as plain_keys.h expand)."""
    if path == '~' or path.startswith('~/'):
        return os.environ.get('HOME', '') + path[1:]
    return path


def group_of(key_env: str) -> str:
    """The drsecrets group of an agent key variable: ANTHROPIC_API_KEY -> anthropic, GEMINI_API_KEY -> gemini."""
    g = key_env.lower()
    return g[:-len('_api_key')] if g.endswith('_api_key') and len(g) > len('_api_key') else g


def old_default_file(key_env: str) -> Path:
    """The old default plain file of a key variable: ~/.config/osa/anthropic_api_key for ANTHROPIC_API_KEY."""
    return Path(expand('~/.config/osa/' + key_env.lower()))


def refused(what: str, path) -> str:
    return (f"plaintext key file refused ({what}): {path}; move the key into the encrypted secrets store: "
            f"{MIGRATE} --dry-run, then {MIGRATE}")


def refusal(key_env: str, configured_key_file: str = '', default_file=None) -> str:
    """'' when no plaintext key file is configured or present for this key, else the refusal (names the migration)."""
    if configured_key_file:
        return refused('agent.key_file', expand(configured_key_file))
    f = Path(default_file) if default_file is not None else old_default_file(key_env or 'ANTHROPIC_API_KEY')
    if os.path.lexists(f):
        return refused('old key file', f)
    return ''


def no_key(key_env: str) -> str:
    """The error when the environment has no key."""
    return (f"no API key: {key_env} is not set (it comes from the encrypted secrets store: automate/drsecrets.sh check "
            f"{group_of(key_env)})")
