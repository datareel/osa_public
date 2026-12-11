# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
HTTP GET for the news APIs: standard library only, a time limit on every request, gzip, a per-API rate
limit, and every secret (an API key in a URL or a header) replaced by <redacted> in errors and logs.
"""

from __future__ import annotations

import gzip
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

BROWSER_UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/130.0 Safari/537.36')
MAX_BYTES = 20 * 1024 * 1024


class HttpError(Exception):
    """A request that failed: status (0 = no answer) and a message with every secret redacted."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def redact(text, secrets=()) -> str:
    text = str(text)
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, '<redacted>').replace(urllib.parse.quote(s, safe=''), '<redacted>')
    return text


class RateLimit:
    """At most rate_per_min requests a minute, spaced evenly (thread safe; 0 = no limit)."""

    def __init__(self, rate_per_min: float = 0, clock=time.monotonic, sleep=time.sleep):
        self.gap = 60.0 / rate_per_min if rate_per_min and rate_per_min > 0 else 0.0
        self.clock, self.sleep = clock, sleep
        self.next_at = 0.0
        self.lock = threading.Lock()
        self.requests = 0

    def wait(self) -> None:
        with self.lock:
            now = self.clock()
            at = max(now, self.next_at)
            self.next_at = at + self.gap
            self.requests += 1
        if at > now:
            self.sleep(at - now)


class Http:
    """get(url, headers, timeout) -> (status, body bytes, headers). Raises HttpError for a non-2xx answer or
    no answer. `secrets` are redacted from every error message."""

    def __init__(self, secrets=(), user_agent: str = BROWSER_UA, rate: RateLimit | None = None):
        self.secrets = [s for s in secrets if s]
        self.user_agent = user_agent
        self.rate = rate or RateLimit(0)

    def get(self, url: str, headers: dict | None = None, timeout: float = 20, params: dict | None = None):
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        hdrs = {'User-Agent': self.user_agent, 'Accept-Encoding': 'gzip, deflate'}
        hdrs.update(headers or {})
        self.rate.wait()
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(MAX_BYTES + 1)
                status, info = resp.status, dict(resp.headers)
        except urllib.error.HTTPError as error:
            raise HttpError(redact(f"HTTP {error.code} {error.reason} from {_host(url)}", self.secrets),
                            error.code) from None
        except (urllib.error.URLError, OSError, ValueError) as error:
            reason = getattr(error, 'reason', error)
            raise HttpError(redact(f"no answer from {_host(url)}: {reason}", self.secrets)) from None
        if len(body) > MAX_BYTES:
            raise HttpError(f"answer from {_host(url)} larger than {MAX_BYTES} bytes")
        enc = (info.get('Content-Encoding') or info.get('content-encoding') or '').lower()
        try:
            if enc == 'gzip' or body[:2] == b'\x1f\x8b':
                body = gzip.decompress(body)
            elif enc == 'deflate':
                body = zlib.decompress(body)
        except (OSError, zlib.error) as error:
            raise HttpError(f"bad compressed answer from {_host(url)}: {error}") from None
        return status, body, info


def _host(url: str) -> str:
    """The host and path of a URL, never its query (where keys go)."""
    p = urllib.parse.urlsplit(url)
    return f"{p.netloc}{p.path}"
