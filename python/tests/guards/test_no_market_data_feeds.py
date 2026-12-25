# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""no_market_data_feeds: the Python twin makes no network call anywhere but its own data feed, python/osa/data/feeds/
(opt-in and gated: docs/own_data_feed.md), and no broker call at all.

The Python code base (python/osa/, the cores, any .py file):
  - no source file names a market-data API host or reads a market-data key (a line marked `no-feeds-ok` may name a
    broker account, never a data endpoint);
  - no source file imports a network module (socket, ssl, http.client, urllib.request, urllib3, requests, httpx,
    aiohttp, websocket(s), ftplib, smtplib) or runs curl / wget.
The one exception is python/osa/data/feeds/: it may import the standard library's network modules, and name a data host on
a line marked `public-endpoint: <vendor>` (its endpoint table); an unmarked host there is still caught, a broker's
trading host is never allowed there, and a key variable name is caught as anywhere else.

The C++ engine (osa_prod/cpp/) and its scripts (osa_prod/automate/) do call the vendors' public APIs (production, behind the feeds
owner and the broker network switch). There every http(s) URL must sit on a line marked with a trailing comment
`public-endpoint: <vendor>`, unless it is a reference link (the license, a standard, an XML namespace), a placeholder
(no dot in the host, <host>, *.invalid) or inside vendored third-party code. etc/ (one config for both code bases)
names key NAMES for the engine; a URL there is a placeholder (*.invalid) or the project's public site.

"""
import os
import re
import unittest

from tests.guards import scan

HOSTS = re.compile(r"alpaca\.markets|data\.alpaca|finviz\.com|webull|polygon\.io|benzinga|finance\.yahoo|query[12]\.finance|"
                   r"iexcloud|tiingo|alphavantage|twelvedata|marketdata\.app|tradier|schwabapi|api\.nasdaq|opra\.(com|org)|databento|"
                   r"intrinio|eodhistoricaldata|finnhub\.io|stocktwits", re.I)
KEYS = re.compile(r"APCA_|ALPACA_|FINVIZ_|WEBULL_|POLYGON_|BENZINGA_|TIINGO_|FINNHUB_|ALPHAVANTAGE_|TRADIER_|IEX_")
NET = re.compile(r"^\s*(import|from)\s+(socket|ssl|requests|httpx|aiohttp|urllib3|websockets?|ftplib|smtplib|http\.client|"
                 r"urllib\.request)\b|\burllib\.request\b|\bhttp\.client\b|[\"'](curl|wget)[\"']|\b(curl|wget)\s+-", re.M)
DIRS = (os.path.join("python", "osa"), "cores")   # the Python code base and the cores it loads
PY_DIRS = (os.path.join("osa_prod", "automate"), "tools")       # elsewhere only the Python files count as the Python code base
ENGINE_DIRS = (os.path.join("osa_prod", "cpp"), os.path.join("osa_prod", "automate"))
URL = re.compile(r"https?://([^/\s\"'`)>]*)", re.I)
MARK = "public-endpoint:"
# reference links, never fetched: the license texts, standards bodies, XML namespaces, library home pages
REFERENCE_HOSTS = {"www.gnu.org", "gnu.org", "fsf.org", "www.w3.org", "www.openssl.org", "www.iana.org"}
# vendored third-party code: its own comments and docs links stay as the authors wrote them
_3P = os.path.join("osa_prod", "cpp", "3plibs")
VENDORED = (os.path.join(_3P, "third_party") + os.sep, os.path.join(_3P, "datareel", "include") + os.sep,
            os.path.join(_3P, "datareel", "src") + os.sep, os.path.join(_3P, "datareel", "LICENSE"))
PROJECT_SITE = {"ocacore.com"}
# the twin's own data feed: the one Python package allowed a network module and (on marked lines) a data host
FEEDS_DIR = os.path.join("python", "osa", "data", "feeds") + os.sep
# broker (trading) hosts: never in the feeds package, marked or not
BROKER_HOSTS = re.compile(r"(?<![.\w-])(api|paper-api)\.alpaca\.markets|schwabapi|tradestation|webull", re.I)


def _walk(repo, d, pick=lambda n: not n.endswith(".pyc")):
    out = []
    for base, dirs, names in os.walk(os.path.join(repo, d)):
        dirs[:] = sorted(x for x in dirs if x not in ("__pycache__", "build", "bin"))
        out += [os.path.join(base, n) for n in sorted(names) if pick(n)]
    return out


def source_files(repo):
    out = []
    for d in DIRS:
        out += _walk(repo, d)
    for d in PY_DIRS:
        out += _walk(repo, d, lambda n: n.endswith(".py"))
    return out


def placeholder(host):
    h = host.lower()
    return "." not in h or "<" in h or "{" in h or h.endswith(".invalid") or h.endswith(".example")


def unmarked_urls(repo):
    """Every http(s) URL of osa_prod/cpp/ and osa_prod/automate/ that is not on a public-endpoint: line (and is no reference link,
    placeholder or vendored text); every URL of etc/ that is neither a placeholder nor the project site."""
    bad = []
    for d in ENGINE_DIRS:
        for f in _walk(repo, d, lambda n: not n.endswith((".pyc", ".png", ".ico", ".gz", ".xz"))):
            rel = os.path.relpath(f, repo)
            if rel.startswith(VENDORED):
                continue
            for no, line in enumerate(scan.read(f).splitlines(), 1):
                if MARK in line:
                    continue
                for m in URL.finditer(line):
                    host = m.group(1).split(":")[0]
                    if host and not placeholder(host) and host.lower() not in REFERENCE_HOSTS:
                        bad.append("%s:%d URL without public-endpoint: (%s)" % (rel, no, host))
    for f in _walk(repo, "etc"):
        rel = os.path.relpath(f, repo)
        for no, line in enumerate(scan.read(f).splitlines(), 1):
            for m in URL.finditer(line):
                host = m.group(1).split(":")[0].lower()
                if not (placeholder(host) or host in PROJECT_SITE):
                    bad.append("%s:%d URL in a config (%s): use a *.invalid placeholder" % (rel, no, host))
    return bad


def feed_problems(repo):
    bad = []
    for f in source_files(repo):
        rel = os.path.relpath(f, repo)
        feeds = rel.startswith(FEEDS_DIR)
        text = scan.read(f)
        for no, line in enumerate(text.splitlines(), 1):
            if feeds and BROKER_HOSTS.search(line):
                bad.append("%s:%d broker host in the feeds package" % (rel, no))
                continue
            if "no-feeds-ok" in line and not feeds:
                continue
            if HOSTS.search(line) and not (feeds and MARK in line):
                bad.append("%s:%d market-data host" % (rel, no))
            if KEYS.search(line):
                bad.append("%s:%d market-data key" % (rel, no))
        if feeds:
            continue
        for m in NET.finditer(text):
            bad.append("%s:%d network call (%s)" % (rel, text.count("\n", 0, m.start()) + 1, m.group(0).strip()))
    return bad


class NoMarketDataFeeds(unittest.TestCase):
    def test_no_feeds_and_no_network_in_source(self):
        bad = feed_problems(scan.REPO)
        self.assertEqual(bad, [], "\n".join(bad))

    def test_every_engine_url_is_a_marked_public_endpoint(self):
        bad = unmarked_urls(scan.REPO)
        self.assertEqual(bad, [], "\n".join(bad))

    def test_url_check_catches_planted_lines(self):
        import shutil
        import tempfile
        t = tempfile.mkdtemp(prefix="osa_urls_")
        try:
            os.makedirs(os.path.join(t, "osa_prod", "cpp", "src"))
            os.makedirs(os.path.join(t, "etc"))
            p = os.path.join(t, "osa_prod", "cpp", "src", "x.cpp")
            for line in ['const char *u = "https://api.vendor.example.com/v1";',
                         'const char *u = "https://feed.vendor.com/x";   // a vendor feed']:
                with open(p, "w") as fh:
                    fh.write(line + "\n")
                self.assertNotEqual(unmarked_urls(t), [], "not caught: " + line)
            with open(p, "w") as fh:
                fh.write('const char *u = "https://feed.vendor.com/x";   // public-endpoint: Vendor\n'
                         '// see <https://www.gnu.org/licenses/>\nconst char *p = "https://<host>/path";\n')
            self.assertEqual(unmarked_urls(t), [])
            with open(os.path.join(t, "etc", "x.json"), "w") as fh:
                fh.write('{"base_url": "https://upload.vendor.com"}\n')
            self.assertNotEqual(unmarked_urls(t), [])
        finally:
            shutil.rmtree(t, ignore_errors=True)

    def test_scan_catches_planted_lines(self):
        import shutil
        import tempfile
        t = tempfile.mkdtemp(prefix="osa_nofeeds_")
        try:
            os.makedirs(os.path.join(t, "python", "osa"))
            p = os.path.join(t, "python", "osa", "x.py")
            for line in ['URL = "https://data.alpaca.markets/v2/stocks/bars"', 'k = os.environ["POLYGON_KEY"]',
                         "import socket", "from urllib.request import urlopen", "import requests",
                         'subprocess.run(["curl", url])']:
                with open(p, "w") as fh:
                    fh.write(line + "\n")
                self.assertNotEqual(feed_problems(t), [], "not caught: " + line)
            with open(p, "w") as fh:
                fh.write('BROKERS = ["virtual", "webull"]   # no-feeds-ok: broker account names\nimport json\n')
            self.assertEqual(feed_problems(t), [])
        finally:
            shutil.rmtree(t, ignore_errors=True)

    def test_network_only_inside_the_feeds_package(self):
        """a network import outside python/osa/data/feeds/ is caught; the same import inside it is allowed. Inside it an
        unmarked data host, a broker host (marked or not) and a key variable are still caught."""
        import shutil
        import tempfile
        t = tempfile.mkdtemp(prefix="osa_feedsdir_")
        try:
            for d in (("python", "osa", "data", "market"), ("python", "osa", "data", "feeds"), ("python", "osa", "data", "feedsx")):
                os.makedirs(os.path.join(t, *d))
            outside = os.path.join(t, "python", "osa", "data", "market", "x.py")
            near = os.path.join(t, "python", "osa", "data", "feedsx", "x.py")   # a look-alike folder is not the package
            inside = os.path.join(t, "python", "osa", "data", "feeds", "x.py")
            for line in ("import urllib.request", "import http.client", "import ssl", "import socket",
                         "from urllib.request import urlopen"):
                for p in (outside, near):
                    with open(p, "w") as fh:
                        fh.write(line + "\n")
                    self.assertNotEqual(feed_problems(t), [], "not caught outside the feeds package: " + line)
                    os.remove(p)
                with open(inside, "w") as fh:
                    fh.write(line + "\n")
                self.assertEqual(feed_problems(t), [], "refused inside the feeds package: " + line)
            with open(inside, "w") as fh:
                fh.write('BASE = "https://data.alpaca.markets"   # public-endpoint: Alpaca\n')
            self.assertEqual(feed_problems(t), [])
            for line in ['BASE = "https://data.alpaca.markets"',
                         'BASE = "https://api.alpaca.markets"   # public-endpoint: Alpaca',
                         'BASE = "https://paper-api.alpaca.markets"   # public-endpoint: Alpaca',
                         'BASE = "https://api.schwabapi.com"   # public-endpoint: Schwab',
                         'BASE = "https://x"   # no-feeds-ok: webull', 'k = os.environ["FINNHUB_TOKEN"]']:
                with open(inside, "w") as fh:
                    fh.write(line + "\n")
                self.assertNotEqual(feed_problems(t), [], "not caught inside the feeds package: " + line)
        finally:
            shutil.rmtree(t, ignore_errors=True)

    def test_feeds_table_has_no_broker_host_and_only_https(self):
        from osa.data.feeds import endpoints as ep
        for e in ep.TABLE.values():
            self.assertTrue(e.base.startswith("https://"), e.name)
            self.assertIsNone(BROKER_HOSTS.search(e.base), e.name)
            self.assertNotIn("/", e.base[len("https://"):], e.name)
            for p in e.paths:
                self.assertNotIn("order", p.lower(), e.name)
                self.assertNotIn("position", p.lower(), e.name)
                self.assertNotIn("account", p.lower(), e.name)


if __name__ == "__main__":
    unittest.main()
