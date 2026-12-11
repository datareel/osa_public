# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The AI agents' API keys inside a manager (12/11/2026 decision D3, review 12/10 PI2-3): the Python twin of osa_prod's
cpp/osa_managers/ai_keys.h.

automate/osa_ai_keys.sh keeps ANTHROPIC_API_KEY / GEMINI_API_KEY in NON-exported shell variables and hands them to the
manager program over a private pipe (osa_ai_keys_exec: the fd number in OSA_AI_KEYS_FD, "NAME=value" lines). take(),
first thing in the manager's main(), reads that pipe, closes it, and also takes the same names out of this process's
environment (a key exported by hand or by an older wrapper), so no child the manager starts inherits a key: the SIP
runs, the trader, the uploads, the class cone. inject() / child_env() then hand the one key an agent job needs to that
job only: an AI core's agent run (osa_core_agent.sh), the hold cores' agent points (osa_hold_trader.sh agent), an AI
dev core's own manager (it holds the key the same way). The key gates ask present() / view(). Nothing here prints or
logs a value.
"""

from __future__ import annotations

import os

DEFAULT_NAMES = ('ANTHROPIC_API_KEY', 'GEMINI_API_KEY')     # automate/drsecrets.sh groups anthropic, gemini
FD_VAR = 'OSA_AI_KEYS_FD'
DEFAULT_AGENT_KEY = 'ANTHROPIC_API_KEY'

_held: dict = {}


def key_name(name) -> bool:
    """An AI key variable name: upper case letters, digits and _ ending in _API_KEY."""
    return (isinstance(name, str) and len(name) > len('_API_KEY') and name.endswith('_API_KEY')
            and all(c.isascii() and (c.isupper() or c.isdigit() or c == '_') for c in name))


def _blank(v) -> bool:
    return not isinstance(v, str) or not v.strip()


def take(environ=None) -> None:
    """Read the private pipe (OSA_AI_KEYS_FD) and take the AI key names out of the environment; once, before any
    child starts. A test may pass its own environ mapping."""
    environ = os.environ if environ is None else environ
    f = environ.pop(FD_VAR, None)
    if f is not None and f.isdigit() and 2 < int(f) < 1024:
        fd = int(f)
        chunks = []
        try:
            while True:
                b = os.read(fd, 4096)
                if not b:
                    break
                chunks.append(b)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
        for line in b''.join(chunks).decode('utf-8', 'replace').splitlines():
            name, eq, value = line.partition('=')
            if eq and key_name(name) and not _blank(value):
                _held[name] = value
    for name in DEFAULT_NAMES:
        v = environ.pop(name, None)
        if name not in _held and not _blank(v):
            _held[name] = v
    for name in list(_held):
        environ.pop(name, None)


def held_names() -> list:
    return sorted(_held)


def get(name: str) -> str:
    """The key, from what take() holds (else this process's environment: a test or a hand run without the wrapper)."""
    return _held.get(name) or os.environ.get(name) or ''


def present(name: str) -> bool:
    return not _blank(get(name))


def view(env=None) -> dict:
    """A copy of env (default os.environ) with the held keys added: for a key gate's check only, never a child's env."""
    out = dict(os.environ if env is None else env)
    out.update(_held)
    return out


def agent_key_name(agent) -> str:
    """The key an agent config needs ('' = none: the agent off, or the logged-in CLI); the same rule as the key gates
    (cores/registry.py key_gate) and the runner (cores/agent_runner.py run_command / the api backend)."""
    if not isinstance(agent, dict) or not agent.get('enabled'):
        return ''
    if agent.get('auth', 'api_key') == 'cli' and agent.get('backend', 'claude_code') != 'api':
        return ''
    ke = agent.get('key_env')
    return ke if isinstance(ke, str) and ke else DEFAULT_AGENT_KEY


def child_env(base=None, name: str = '') -> dict:
    """A child's environment: base (default os.environ) without any AI key, plus the one key `name` when it is held
    ('' = none)."""
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in DEFAULT_NAMES and k not in _held and k != FD_VAR}
    inject(env, name)
    return env


def inject(env: dict, name: str) -> bool:
    """Hand that one key to that one child's env (nothing when it needs none or none is held)."""
    if not name or not key_name(name):
        return False
    v = get(name)
    if _blank(v):
        return False
    env[name] = v
    return True
