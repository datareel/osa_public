# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The SIP trader's broker API stack: one module per broker, picked by the `api` trade setting.

Webull (apis/webull.py), Alpaca PAPER (apis/alpaca.py, a dev core's own paper account; live refused), Schwab
(apis/schwab.py: live read-only, OAuth) and TradeStation (apis/tradestation.py: its simulator = paper, live
read-only, OAuth; both share apis/oauth_http.py and log in with automate/osa_broker_login.sh) are built;
Interactive Brokers (ibkr), Tradier, Public and E*TRADE are frameworks (apis/framework.py). Each broker runs on its own, in parallel with the others: its own
trading profiles (trade settings per mode), ledgers, kill switches and lock (TradePaths(data_dir, api)) and its
own trader manager per mode. A broker is a module here, in API_NAMES, with NAME, TITLE, IMPLEMENTED, and:

  NAME                      the setting value ('webull')
  make_broker(mode, paths, env=None, read_only=False)
                            a connected broker for paper or live (credentials from the environment only;
                            dry_run never reaches an API, it uses base.DryRunBroker)

and a broker object the trader drives through these methods (BrokerAPI below), every one returning plain
Python data or raising base.BrokerError with an error_class the kill switch understands:

  account_id()  settled_cash()  cash_balances()  positions()          the account
  preview(orders, combo_id)  place(orders, combo_id)                  orders (dicts as planner.py makes them)
  replace(client_order_id, quantity, limit_price, stop_price)  cancel(client_order_id)  order(client_order_id)
  account_type()                                                      'CASH' or 'MARGIN' (live trades CASH only)
  quotes(symbols) -> {symbol: price}                                  optional: the fast pass's fresh prices
  check_lines(mode) -> [str]                                          optional: `check`'s account details

Each API keeps its ledgers and tokens in $OSA_DATA/trading/<api>/<mode>.

Each API also has its own settings (the SIP trader's settings per API stack, design rule 2026-10-29): the module's
API_DEFAULTS (what it does with no file) and API_LIMITS {key: (kind, lowest, highest)}, overridden by
$OSA_DATA/trading/<api>/api_settings.json, which paper and live both read (settings_store.ApiTarget edits it
in the SIP Trader API Settings window). load_settings refuses a file the trader can't trust.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

# Every broker the SIP trader can trade through, in parallel, each with its own trading profiles (personal,
# 2026-10-30): webull, alpaca (paper), schwab and tradestation are built; the others are frameworks (framework.py)
# until their broker classes are. The same names and order as PROD's cpp/osa_trader/broker_apis.h (11/20), so a
# profile that names any of them is read by both; schwab / tradestation are ports of PROD's C++ brokers (11/21).
API_NAMES = ('webull', 'alpaca', 'ibkr', 'tradier', 'schwab', 'tradestation', 'public', 'etrade')


def title(name: str) -> str:
    return getattr(get(name), 'TITLE', name)


def implemented(name: str) -> bool:
    return bool(getattr(get(name), 'IMPLEMENTED', False))


def enabled(name: str, paths) -> bool:
    """The broker's on/off switch (its API settings 'enabled'); a framework API is never on."""
    return implemented(name) and bool(load_settings(name, paths).get('enabled', False))


class BrokerAPI:
    """The interface a broker API's broker object implements (documentation; brokers need not subclass it)."""

    def account_id(self) -> str: ...
    def settled_cash(self) -> float | None: ...
    def cash_balances(self) -> dict: ...
    def positions(self) -> dict: ...
    def preview(self, orders: list[dict], combo_id: str | None = None) -> dict: ...
    def place(self, orders: list[dict], combo_id: str | None = None) -> dict: ...
    def replace(self, client_order_id: str, quantity=None, limit_price=None, stop_price=None) -> dict: ...
    def cancel(self, client_order_id: str) -> dict: ...
    def order(self, client_order_id: str) -> dict: ...


API_SETTINGS_FILE = 'api_settings.json'
_SECRET = re.compile(r'key|secret|token|password|account', re.I)


def settings_file(name: str, paths) -> Path:
    """$OSA_DATA/trading/<api>/api_settings.json (paths: a TradePaths)."""
    return Path(paths.root) / name / API_SETTINGS_FILE


def check_settings(name: str, data, where: str = '') -> dict:
    """The API's settings with the file's values in: unknown, secret-like, mistyped or out-of-range values
    raise TradeConfigError (the same rule as the trade settings: credentials only come from the environment)."""
    from ..settings import TradeConfigError
    module = get(name)
    where = where or f"{name} API settings"
    if not isinstance(data, dict):
        raise TradeConfigError(f"{where} must hold a JSON object")
    data = {k: v for k, v in data.items() if not k.startswith('_')}       # "_" keys are comments
    secret = sorted(k for k in data if _SECRET.search(k))
    if secret:
        raise TradeConfigError(f"{where} must not hold credentials ({', '.join(secret)}); "
                               "use the environment variables instead")
    unknown = sorted(set(data) - set(module.API_DEFAULTS))
    if unknown:
        raise TradeConfigError(f"unknown settings in {where}: {', '.join(unknown)}")
    out = dict(module.API_DEFAULTS)
    for key, value in data.items():
        kind, low, high = module.API_LIMITS[key]
        if kind == 'bool':
            if not isinstance(value, bool):
                raise TradeConfigError(f"{where}: {key} must be true or false")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind == 'int' and value != int(value)):
                raise TradeConfigError(f"{where}: {key} must be a {'whole ' if kind == 'int' else ''}number")
            if (low is not None and value < low) or (high is not None and value > high):
                raise TradeConfigError(f"{where}: {key} {value} is outside {low} to {high}")
            value = int(value) if kind == 'int' else float(value)
        out[key] = value
    return out


def load_settings(name: str, paths) -> dict:
    """The API's settings: its defaults, overridden by trading/<api>/api_settings.json when it exists."""
    from ..settings import TradeConfigError
    path = settings_file(name, paths)
    if not path.exists():
        return dict(get(name).API_DEFAULTS)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise TradeConfigError(f"cannot read {path}: {error}") from error
    return check_settings(name, data, str(path))


def get(name: str):
    """The broker API module for a trade setting `api` value."""
    if name not in API_NAMES:
        from ..settings import TradeConfigError
        raise TradeConfigError(f"unknown broker API {name!r} (known: {', '.join(API_NAMES)})")
    return importlib.import_module(f"{__name__}.{name}")
