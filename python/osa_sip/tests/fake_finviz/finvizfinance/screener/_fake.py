# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Fake finvizfinance screener views. The table rows come from $FAKE_FINVIZ_DIR/<table>.csv, which has an
Exchange column; screener_view() returns the rows of the exchange given to set_filter().

$FAKE_FINVIZ_FAIL blocks requests: "technical:NYSE:2" fails the first 2 requests of the technical
table for NYSE, "ownership:*:99" every ownership request. Every request is logged to
$FAKE_FINVIZ_DIR/requests.log as "<table> <exchange> <filters>".
"""

import json
import os

import pandas as pd


class FinvizBlockedError(Exception):
    pass


def _count(key):
    path = os.path.join(os.environ['FAKE_FINVIZ_DIR'], f'.calls_{key}')
    n = int(open(path).read()) + 1 if os.path.exists(path) else 1
    with open(path, 'w') as handle:
        handle.write(str(n))
    return n


class View:
    table = ''

    def __init__(self):
        self.filters = {}

    def set_filter(self, signal='', filters_dict=None, ticker=''):
        self.filters = dict(filters_dict or {})

    def screener_view(self, order='Ticker', limit=100000, select_page=None, verbose=1, ascend=True,
                      columns=None, sleep_sec=1):
        folder = os.environ['FAKE_FINVIZ_DIR']
        exchange = self.filters.get('Exchange', '')
        with open(os.path.join(folder, 'requests.log'), 'a') as log:
            log.write(f"{self.table} {exchange} {json.dumps(self.filters, sort_keys=True)}\n")
        n = _count(f'{self.table}_{exchange}')
        for rule in filter(None, os.environ.get('FAKE_FINVIZ_FAIL', '').split(',')):
            table, ex, times = rule.split(':')
            if table == self.table and ex in ('*', exchange) and n <= int(times):
                raise FinvizBlockedError(f'Blocked by the fake finviz ({self.table} {exchange} request {n})')
        if 'Exchange' not in self.filters:
            raise FinvizBlockedError('Blocked: a request for every exchange at once')
        df = pd.read_csv(os.path.join(folder, f'{self.table}.csv'))
        df = df[df['Exchange'] == exchange].drop(columns='Exchange').reset_index(drop=True)
        return df
