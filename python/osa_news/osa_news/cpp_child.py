#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Python child of the C++ news manager (cpp/osa_managers/news_apis.cpp): an API that needs a Python toolkit
(yahoo: yfinance) runs here, one poll per child process. JSON in on stdin, JSON out on stdout, nothing else:

  cpp_child.py fetch       {"api": NAME, "symbols": [...], "since_ts": unix | "since": ISO, "data": OSA_DATA}
                           -> {"items": [...], "errors": [[what, message]], "requests": n}
                              or {"error": "<Type>: <message>"} (exit 1)
  cpp_child.py available   {"api": NAME, "data": OSA_DATA} -> {"available": "" | why not}

The keys come from the inherited environment (the wrapper loads them from the encrypted secrets database); they are
never on the command line and never printed (errors are redacted by the API). Tests only (OSA_NEWS_CHILD_TEST=1): a
"_test" object {"routes": [[url substring, fixture path]], "settings": {...}, "now": unix} swaps the HTTP for canned
answers and fixes the clock.
"""

import os
import sys

# this file lives in the package folder: the package's parent goes first so its modules never shadow the standard
# library ones (secrets, calendar ...)
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or '.') != _HERE]
sys.path.insert(0, os.path.dirname(_HERE))

import datetime  # noqa: E402
import json  # noqa: E402


class _FakeHttp:
    def __init__(self, routes, secrets):
        from osa_news.httpget import HttpError, redact
        self.routes, self.secrets, self.HttpError, self.redact = routes, secrets, HttpError, redact

        class _Rate:
            def wait(self):
                pass
        self.rate = _Rate()

    def get(self, url, headers=None, timeout=20, params=None):
        import urllib.parse
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        for part, path in self.routes:
            if part in url:
                with open(path, 'rb') as handle:
                    return 200, handle.read(), {}
        raise self.HttpError(self.redact(f"HTTP 404 Not Found from {url}", self.secrets), 404)


def _build(req):
    from osa_news import apis
    test = req.get('_test') if os.environ.get('OSA_NEWS_CHILD_TEST') == '1' else None
    if not test:
        return apis.get(req['api'], data=req.get('data') or None)
    from osa_news import items
    now = datetime.datetime.fromtimestamp(float(test['now']), datetime.timezone.utc)
    items.utc_now = lambda: now
    from osa_news.apis.framework import BASE_DEFAULTS
    cls = apis.api_class(req['api'])
    settings = {**BASE_DEFAULTS, **cls.DEFAULTS, **(test.get('settings') or {})}
    api = cls(settings=settings, data=req.get('data') or None, clock=lambda: now)
    api._http = _FakeHttp(test.get('routes') or [], api.secret_values())
    return api


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ''
    api = None
    try:
        req = json.loads(sys.stdin.read() or '{}')
        api = _build(req)
        if mode == 'available':
            out = {'available': api.available()}
        elif mode == 'fetch':
            since = None
            if req.get('since_ts') is not None:
                since = datetime.datetime.fromtimestamp(float(req['since_ts']), datetime.timezone.utc)
            elif req.get('since'):
                from osa_news.items import parse_iso
                since = parse_iso(req['since'])
            res = api.fetch(req.get('symbols') or [], since)
            out = {'items': res.items, 'errors': [list(e) for e in res.errors], 'requests': res.requests}
        else:
            out = {'error': f"ValueError: unknown mode {mode!r} (fetch | available)"}
            print(json.dumps(out))
            return 64
    except Exception as error:          # noqa: BLE001 - reported to the C++ manager, redacted
        text = f"{type(error).__name__}: {error}"
        if api is not None:
            text = api.redact(text)
        print(json.dumps({'error': text}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main())
