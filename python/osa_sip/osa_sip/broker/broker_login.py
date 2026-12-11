# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
osa_broker_login: the browser login of the OAuth brokers (Schwab, TradeStation) for the SIP trader, ported from
PROD's cpp/osa_trader/osa_broker_login.cpp with the same arguments, files and messages: prints the broker's sign-in
page, the account owner signs in and pastes back the address the browser landed on (or its code), the tokens go to
OSA's encrypted key store (record <api>/<mode>/oauth; the store's password from the secrets database,
osa_keys.sh osa-keys). Run by hand, by the account owner only.

  python3 -m osa_sip.broker.broker_login --api schwab|tradestation --mode paper|live [--data-dir DIR]
  python3 -m osa_sip.broker.broker_login --api ... --mode ... --status     token state (times only, never a token)

The client id / secret come from the environment (automate/osa_broker_login.sh loads them from the secrets
database). Never prints a token or the client secret; the pasted address is never echoed or logged.
Exit 0 ok, 1 failed, 64 usage.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from pathlib import Path

USAGE = "usage: osa_broker_login --api schwab|tradestation --mode paper|live [--data-dir DIR] [--status]\n"


def _status(title: str, mode: str, tf: Path, now: float, api: str = '', store=None) -> int:
    from .apis import oauth_http as http
    plain = http.plaintext_refusal(str(tf), title + ' OAuth token')
    if plain:
        sys.stderr.write(plain + '\n')
        return 1
    rec = f"{api}/{mode}/oauth"
    ok, text, why = (store if store is not None else http.EncryptedTokenStore()).get(rec)
    if not ok:
        sys.stderr.write(why + '\n')
        return 1
    if not text:
        print(f"{title} {mode}: no login yet ({rec})")
        return 1
    try:
        t = json.loads(text)
    except ValueError:
        t = {}
    if not isinstance(t, dict):
        t = {}

    def num(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool)

    def when(k):
        return f"{(t[k] - now) / 3600.0:.1f} h" if num(t.get(k)) else '-'

    refresh = when('refresh_expires_at') if 'refresh_expires_at' in t else \
        ('no expiry' if 'refresh_token' in t else 'none')
    if 'login_time' in t:
        if not num(t['login_time']):
            raise ValueError('login_time is not a number')
        login = f"{(now - t['login_time']) / 3600.0:.1f} h ago"
    else:
        login = '-'
    print(f"{title} {mode}: access token {when('expires_at')} left, refresh token {refresh} left, login {login}")
    return 0


def main(argv=None, env=None, stdin=None, transport=None, clock=time.time, store=None) -> int:
    from .apis import oauth_http as http, schwab, tradestation
    argv = sys.argv[1:] if argv is None else list(argv)
    env = os.environ if env is None else env
    stdin = sys.stdin if stdin is None else stdin
    api = mode = data = ''
    status = False
    i = 0
    while i < len(argv):
        a = argv[i]

        def val():
            nonlocal i
            if i + 1 < len(argv):
                i += 1
                return argv[i]
            return ''
        if a == '--api':
            api = val()
        elif a == '--mode':
            mode = val()
        elif a == '--data-dir':
            data = val()
        elif a == '--status':
            status = True
        else:
            sys.stderr.write(USAGE)
            return 64
        i += 1
    if api not in ('schwab', 'tradestation') or mode not in ('paper', 'live'):
        sys.stderr.write(USAGE)
        return 64
    if api == 'schwab' and mode != 'live':
        sys.stderr.write("Schwab has no paper account: --mode live\n")
        return 64
    if not data:
        data = http.env('OSA_DATA', env) or str(Path(env.get('HOME') or str(Path.home())) / 'osa_data')
    mode_dir = Path(data) / 'trading' / api / mode
    module = schwab if api == 'schwab' else tradestation
    c = module.oauth_config(env)
    tf = module.token_file(mode_dir)
    try:
        if status:
            return _status(c.title, mode, tf, float(clock()), api, store)
        if not c.client_id or not c.client_secret:
            sys.stderr.write(f"the {c.title} client id / secret are not in the environment (run "
                             "automate/osa_broker_login.sh)\n")
            return 1
        auth = http.OAuth(c, tf, transport or http.urllib_transport(20), clock, store)
        state = str(secrets.randbelow(2 ** 32)) + str(secrets.randbelow(2 ** 32))
        sys.stdout.write(f"1. Open this page in a browser and sign in to {c.title}:\n\n   {auth.login_url(state)}\n\n")
        sys.stdout.write(f"2. After the sign-in the browser goes to {c.redirect_uri}?code=... (the page itself may "
                         "not load).\n")
        sys.stdout.write("   Paste that whole address here and press Enter:\n> ")
        sys.stdout.flush()
        line = stdin.readline()
        line = line[:-1] if line.endswith('\n') else line
        if not line.strip():
            sys.stderr.write("nothing pasted\n")
            return 1
        if 'state=' in line and 'state=' + state not in line:
            sys.stderr.write("the address is from another login (state does not match): run the login again\n")
            return 1
        auth.login_with(line)
        sys.stdout.write(f"{c.title} {mode}: signed in; tokens saved in OSA's encrypted key store ({auth.record})\n")
        return 0
    except Exception as error:      # noqa: BLE001 - one line, exit 1 (PROD catches std::exception)
        sys.stderr.write(f"{c.title} login failed: {error}\n")
        return 1


if __name__ == '__main__':
    sys.exit(main())
