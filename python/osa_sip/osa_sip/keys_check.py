# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Do the API keys load from the encrypted secrets database (automate/osa_keys.sh)? For osa_ctl check and the SIP
process check: the loader is sourced in a clean shell (no inherited keys, cron's minimal environment), and only which
variables came back set is reported: names, never values. Standard library only.
"""

from __future__ import annotations

import os
import subprocess

# (group, the variables a job needs from it)
REQUIRED = (('finviz', ('FINVIZ_AUTH_TOKEN',)),
            ('news', ('APCA_API_KEY_ID', 'APCA_API_SECRET_KEY')),
            ('webull', ('WEBULL_PAPER_APP_KEY', 'WEBULL_PAPER_APP_SECRET', 'WEBULL_PAPER_ACCOUNT_ID')))


def check(repo: str | None = None, home: str | None = None, timeout: float = 60) -> list[tuple[bool, str, str]]:
    """[(ok, name, detail)], one per group: every required variable set by the loader."""
    repo = repo or os.environ.get('OSA_PUBLIC_REPO') or os.path.expanduser('~/git/osa_public')
    home = home or os.path.expanduser('~')
    names = [v for _, vs in REQUIRED for v in vs]
    script = ('. "$1/automate/osa_keys.sh" finviz news webull 2>/dev/null; shift; '
              'for v in "$@"; do if [ -n "${!v}" ]; then echo "$v set"; else echo "$v missing"; fi; done')
    env = {'HOME': home, 'PATH': '/usr/bin:/bin:' + os.path.join(home, 'bin'), 'OSA_PUBLIC_REPO': repo,
           'LANG': 'C', 'USER': os.environ.get('USER', ''), 'LOGNAME': os.environ.get('LOGNAME', '')}
    try:
        out = subprocess.run(['bash', '-c', script, 'keys_check', repo] + names, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError) as error:
        return [(False, 'API keys from the secrets database', f"loader did not run: {type(error).__name__}")]
    state = dict(line.split(' ', 1) for line in out.split('\n') if ' ' in line)
    rows = []
    for group, vs in REQUIRED:
        missing = [v for v in vs if state.get(v) != 'set']
        rows.append((not missing, f"API keys {group} load from the secrets database",
                     'missing: ' + ', '.join(missing) if missing else ', '.join(vs) + ' set'))
    return rows
