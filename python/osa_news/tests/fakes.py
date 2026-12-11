# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Offline fakes for the news stack tests: canned answers by URL, a fixed clock, temp OSA data folders."""

from __future__ import annotations

import datetime
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))

from osa_news.httpget import HttpError, redact  # noqa: E402
from osa_news.secrets import Secrets  # noqa: E402

FIXTURES = os.path.join(HERE, 'fixtures')
NOW = datetime.datetime(2026, 10, 30, 20, 0, tzinfo=datetime.timezone.utc)      # Fri 16:00 ET


def fixture(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), 'rb') as handle:
        return handle.read()


class FakeRate:
    def wait(self):
        pass


class FakeHttp:
    """routes: [(url substring, bytes | Exception | callable(url) -> bytes)]; every URL asked is kept."""

    def __init__(self, routes, secrets=()):
        self.routes = routes
        self.urls = []
        self.headers = []
        self.rate = FakeRate()
        self.secrets = list(secrets)

    def get(self, url, headers=None, timeout=20, params=None):
        import urllib.parse
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        self.urls.append(url)
        self.headers.append(headers or {})
        for part, answer in self.routes:
            if part in url:
                if isinstance(answer, Exception):
                    raise HttpError(redact(f"{answer} from {url}", self.secrets), getattr(answer, 'status', 0))
                body = answer(url) if callable(answer) else answer
                return 200, body, {}
        raise HttpError(redact(f"HTTP 404 Not Found from {url}", self.secrets), 404)


def secrets(**keys) -> Secrets:
    return Secrets(env=keys, path='')


def clock():
    return NOW


def temp_data():
    d = tempfile.mkdtemp(prefix='osa_news_test_')
    os.makedirs(os.path.join(d, 'news'), exist_ok=True)
    return d


def api(name, routes=(), keys=None, settings=None, data=None):
    data = data or temp_data()           # a budget or cache file never lands in the real OSA data
    from osa_news import apis
    cls = apis.api_class(name)
    from osa_news.apis.framework import BASE_DEFAULTS
    s = {**BASE_DEFAULTS, **cls.DEFAULTS, **(settings or {})}
    sec = secrets(**(keys or {}))
    http = FakeHttp(list(routes), [v for v in (keys or {}).values()])
    return cls(settings=s, secrets=sec, http=http, data=data, clock=clock)
