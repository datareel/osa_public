# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
API keys for the news stack: the environment only. Keys never go on a command line, into a settings file, a log, a
plain file or the repository (12/10/2026: "Nothing can stay plain text for keys").

The keys live in the encrypted secrets database like the SIP trader's (automate/drsecrets.sh, group `news`);
automate/osa_news.sh and osa_news_manager.sh source them into the environment before Python starts. The old plain dev
file ($OSA_NEWS_ENV, default in ~/.config/osa) is never read: when it is there, or asked for (the old switch),
Secrets logs one ERROR naming the migration (automate/osa_key_files_migrate.sh, or `osa_news.sh keys --import`, which
copies it into the database). read_env_file stays for that import only.

  FINVIZ_AUTH_TOKEN                        Finviz Elite (the same token the SIP screens use)
  BENZINGA_API_KEY                         Benzinga news API
  APCA_API_KEY_ID, APCA_API_SECRET_KEY     Alpaca market data (its news API)
  POLYGON_API_KEY, FINNHUB_API_KEY, TIINGO_API_KEY, MARKETAUX_API_TOKEN, ALPHAVANTAGE_API_KEY   (frameworks)
  FRED_API_KEY                             FRED / ALFRED (the calendar's BLS release dates and actuals)
  OSA_SEC_USER_AGENT                       the SEC's required "Name contact@example.com" User-Agent
"""

from __future__ import annotations

import logging
import os
import stat

log = logging.getLogger('osa_news.secrets')


def env_file() -> str:
    return os.environ.get('OSA_NEWS_ENV') or os.path.expanduser('~/.config/osa/news_keys.env')    # plain-key-refusal


def read_env_file(path: str) -> dict:
    """KEY=value lines (an 'export ' prefix and quotes allowed). A file others can read is refused."""
    try:
        st = os.stat(path)
    except OSError:
        return {}
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        log.warning("%s is readable by others: not read (chmod 600 %s)", path, path)
        return {}
    out = {}
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                if line.startswith('export '):
                    line = line[7:].strip()
                key, value = line.split('=', 1)
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
                    value = value[1:-1]
                if key.strip() and value:
                    out[key.strip()] = value
    except OSError:
        return {}
    return out


REFUSED = ("plaintext key file refused (news keys): {path}; move the keys into the encrypted secrets store: "
           "automate/osa_key_files_migrate.sh --dry-run, then automate/osa_key_files_migrate.sh")


class Secrets:
    def __init__(self, env=None, path=None):
        self.env = os.environ if env is None else env
        self.path = path if path is not None else env_file()
        self._told = False

    def refusal(self) -> str:
        """The refusal of the plain dev file ('' when it is not there and not asked for); the file is never read."""
        if (self.path and os.path.lexists(self.path)) or self.env.get('OSA_NEWS_ENV_FILE') == '1':   # plain-key-refusal
            return REFUSED.format(path=self.path)
        return ''

    def get(self, name: str) -> str:
        """The key from the environment only (design rule 2026-11-03: "Nothing is in plain text"; 12/10/2026: a plain
        key file is refused, once per Secrets, with an ERROR naming the migration)."""
        if not self._told:
            self._told = True
            why = self.refusal()
            if why:
                log.error(why)
        return (self.env.get(name) or '').strip()

    def has(self, *names) -> bool:
        return all(self.get(n) for n in names)
