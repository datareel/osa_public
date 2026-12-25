# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The scanners behind the public guard tests (public_docs, public_docs_scan_self, fixtures_private,
no_market_data_feeds).

Every published file must be publishable as it is. The generic kinds of private detail (home paths, IP addresses,
e-mail addresses, key values, crontab line numbers, dollar results, AI model names) are plain patterns here. Host,
node, personal and private core names are private themselves, so this tree never holds them in any form: a maintainer
keeps them in a local file that is never committed, private_terms.local beside this file (listed in .gitignore), or
the file named by OSA_PRIVATE_TERMS_FILE. One term per line, then optionally "word" or "sub" (the default); lines
starting with # are notes. Where no such file is present (a fresh clone), only the private-names check is skipped,
and the guard tests say so; every other check runs.
"""
import hashlib
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
LOCAL_TERMS_FILE = os.path.join(HERE, "private_terms.local")
LOCAL_TERMS_ENV = "OSA_PRIVATE_TERMS_FILE"

# --- the generic patterns (case-insensitive) -------------------------------------------------------------------------
DOC_PATTERNS = [
    ("home path", r"(/home[0-9]*/|~/|\$HOME)"),
    ("IP address", r"\b[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\b"),
    ("email address", r"[a-z0-9._-]+@[a-z0-9-]+\.[a-z]{2,}"),
    ("key value", r"(sk-ant-|AKIA[0-9A-Z]{8}|APCA-API|api[_-]?key\s*[:=]\s*[\"'][^\"']{8,}|-----BEGIN|\b[A-Za-z0-9]{32,}\b)"),
    ("crontab line number", r"(crontab|cron) lines? [0-9]+|lines? [0-9]+(-[0-9]+)? (of|in) the crontab"),
    ("dollar result", r"([+-]\$?[0-9][0-9,]*\.[0-9]{2}\b|\$[0-9][0-9,]*(\.[0-9]+)?)"),
    ("AI model name", r"\b(claude-(sonnet|opus|haiku|fable|instant|[0-9])[a-z0-9.-]*|claude[_ -]?code|sonnet|opus|haiku|gemini|gpt-?[0-9o])\b"),
]
# Scripts and source: shell and Python syntax ($HOME, "~" expanded at run time, prices in f-strings) are allowed;
# a literal home path, an address, a key or a model name is not.
CODE_PATTERNS = [
    ("home path", r"/home[0-9]*/"),
    ("IP address", r"\b[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\b"),
    ("email address", r"[a-z0-9._-]+@[a-z0-9-]+\.[a-z]{2,}"),
    ("key value", r"(sk-ant-|AKIA[0-9A-Z]{8}|APCA-API|api[_-]?key\s*[:=]\s*[\"'][^\"']{8,}|-----BEGIN [A-Z])"),
    ("AI model name", r"\b(claude-(sonnet|opus|haiku|fable|instant|[0-9])[a-z0-9.-]*|claude[_ -]?code|sonnet|opus|haiku|gemini|gpt-?[0-9o])\b"),
]
# Addresses that name no host: any, loopback and the documentation ranges (RFC 5737, RFC 3849)
SAFE_IP = re.compile(r"^(0\.0\.0\.0|127\.0\.0\.1|192\.0\.2\.[0-9]{1,3}|198\.51\.100\.[0-9]{1,3}|203\.0\.113\.[0-9]{1,3})$")
# a section number of a standard ("RFC 1123 4.1.2.6") is not an address
RFC_SECTION = re.compile(r"\bRFC ?[0-9]+,? (section )?$", re.I)
# The C++ engine (osa_prod/cpp/) and its scripts (osa_prod/automate/): a line that calls a vendor's public API carries a trailing
# comment "public-endpoint: <vendor>" (test_no_market_data_feeds checks every URL there is marked); a line that names a
# broker's public header or a query parameter, never a value, carries "guard-ok: <why>". On such a line only the home
# path (a URL path such as /rss/home/) and key value (a header NAME) patterns are waived; every other check runs.
ENGINE_DIRS = (os.path.join("osa_prod", "cpp"), os.path.join("osa_prod", "automate"))
# the twin's own data feed (its one table of public endpoints): the same marked lines are allowed there, nowhere else
# in the Python code base
FEEDS_DIR = os.path.join("python", "osa", "data", "feeds") + os.sep
MARKED_LINE = re.compile(r"(public-endpoint|guard-ok):")
MARK_WAIVES = ("home path", "key value")
# Vendored third-party code keeps its authors' notices (their e-mail addresses are part of the license text)
VENDORED_DIR = os.path.join("osa_prod", "cpp", "3plibs")
# the engine's built programs (git-ignored): binaries, never scanned
BIN_DIR = os.path.join("osa_prod", "cpp", "bin")
# Addresses that name no person: reserved example domains, and the copyright holder's published project address
SAFE_EMAIL = re.compile(r"@(example\.(com|org|net)|[a-z0-9-]+\.example|[a-z0-9.-]+\.invalid|localhost)\b|^datareel@datareel\.com$", re.I)


def _sha(s):
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()


class PrivateTerms:
    """The private terms (held as hashes in memory). `word` terms match a whole word (words split on anything but a-z 0-9 and _);
    `sub` terms match anywhere inside a run of [a-z0-9._-]."""

    def __init__(self, entries=None):
        self.word = {}   # length -> set of hashes (the terms are hashed in memory only)
        self.sub = {}
        if entries is None:
            entries = load_terms()
        self.present = entries is not None   # False: no local terms file, the names check is skipped
        for h, n, mode in (entries or []):
            (self.word if mode == "word" else self.sub).setdefault(n, set()).add(h)

    def __len__(self):
        return sum(len(v) for v in self.word.values()) + sum(len(v) for v in self.sub.values())

    def add(self, term, mode="sub"):
        t = term.lower()
        (self.word if mode == "word" else self.sub).setdefault(len(t), set()).add(_sha(t))

    def find(self, text):
        """True when text holds a private term (the term itself is never returned)."""
        low = text.lower()
        for tok in re.findall(r"[a-z0-9._-]+", low):
            for n, hashes in self.sub.items():
                for i in range(0, len(tok) - n + 1):
                    if _sha(tok[i:i + n]) in hashes:
                        return True
            if self.word:
                for part in re.split(r"[.-]", tok):
                    if part and _sha(part) in self.word.get(len(part), ()):
                        return True
        return False


def local_terms_path():
    """The local plain-terms file in use, or None: OSA_PRIVATE_TERMS_FILE when set, else private_terms.local."""
    env = os.environ.get(LOCAL_TERMS_ENV, "")
    if env:
        return env
    return LOCAL_TERMS_FILE if os.path.isfile(LOCAL_TERMS_FILE) else None


def load_local_terms(path):
    """[(sha256, length, mode)] from a plain-terms file. A named file that is missing is an error (a typo in the
    variable must not quietly turn the check off)."""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            term, mode = parts[0].lower(), (parts[1] if len(parts) > 1 else "sub")
            if mode not in ("word", "sub") or len(parts) > 2:
                raise ValueError("bad line in the local terms file %s" % path)
            out.append((_sha(term), len(term), mode))
    return out


def load_terms():
    """[(sha256, length, mode)] from the local terms file, or None when there is none (the names check is skipped).
    A file named by OSA_PRIVATE_TERMS_FILE that is missing is an error, never a quiet skip."""
    lp = local_terms_path()
    return load_local_terms(lp) if lp else None


SKIP_NAMES = ("no private names list here (python/tests/guards/private_terms.local or OSA_PRIVATE_TERMS_FILE): the private "
              "host, node, person and private core names check is skipped; every other check ran")


def scan_text(text, patterns, terms, marked_ok=False, vendored=False):
    """[(line number, label)] for every private detail in text. marked_ok: an engine file (osa_prod/cpp/, osa_prod/automate/), where a
    public-endpoint: / guard-ok: line waives MARK_WAIVES. vendored: third-party code (its authors' addresses stay)."""
    hits = []
    compiled = [(label, re.compile(p, re.I)) for label, p in patterns]
    for no, line in enumerate(text.splitlines(), 1):
        marked = marked_ok and MARKED_LINE.search(line) is not None
        for label, rx in compiled:
            if marked and label in MARK_WAIVES:
                continue
            for m in rx.finditer(line):
                if label == "email address" and (vendored or SAFE_EMAIL.search(m.group(0))):
                    continue
                if label == "IP address" and (SAFE_IP.match(m.group(0)) or RFC_SECTION.search(line[:m.start()])):
                    continue
                hits.append((no, label))
                break
        if terms is not None and terms.find(line):
            hits.append((no, "private name (host, node, person or private core)"))
    return hits


def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace")


def public_doc_files(repo):
    """CHANGELOG, README, AGENTS, ARCHITECTURE and every docs/ page."""
    files = [os.path.join(repo, n) for n in ("CHANGELOG.md", "README.md", "AGENTS.md", "ARCHITECTURE.md", "NOTICE")]
    files = [f for f in files if os.path.isfile(f)]
    d = os.path.join(repo, "docs")
    for base, dirs, names in os.walk(d):
        dirs.sort()
        for n in sorted(names):
            if n.endswith((".md", ".html", ".txt")):
                files.append(os.path.join(base, n))
    return files


SKIP_DIRS = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", "build", "dist", ".venv", "venv"}


def code_files(repo):
    """Every other text file of the tree: source, scripts, configs, tests. Not the guards themselves (they hold the
    patterns), not the fixtures (fixtures_private scans those), not the license texts."""
    out = []
    docs = set(public_doc_files(repo))
    for base, dirs, names in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        rel = os.path.relpath(base, repo)
        if rel.startswith(os.path.join("python", "tests", "guards")) or rel.startswith(os.path.join("tests", "fixtures")) \
                or rel == BIN_DIR or rel.startswith(BIN_DIR + os.sep):
            continue
        for n in sorted(names):
            p = os.path.join(base, n)
            if p in docs or n in ("LICENSE", "COPYING.LESSER") or n.endswith((".pyc", ".png", ".ico", ".gz", ".xz")):
                continue
            out.append(p)
    return out


def scan_public(repo, terms=None):
    """{relative path: [(line, label)]} for the docs and the code of a tree."""
    terms = terms if terms is not None else PrivateTerms()
    bad = {}
    for f in public_doc_files(repo):
        hits = scan_text(read(f), DOC_PATTERNS, terms)
        if hits:
            bad[os.path.relpath(f, repo)] = hits
    for f in code_files(repo):
        rel = os.path.relpath(f, repo)
        hits = scan_text(read(f), CODE_PATTERNS, terms,
                         marked_ok=rel.startswith(tuple(d + os.sep for d in ENGINE_DIRS)) or rel.startswith(FEEDS_DIR),
                         vendored=rel.startswith(VENDORED_DIR + os.sep))
        if hits:
            bad[os.path.relpath(f, repo)] = hits
    return bad


def report(bad):
    lines = []
    for f in sorted(bad):
        for no, label in bad[f][:20]:
            lines.append("    %s:%d %s" % (f, no, label))
    return "\n".join(lines)
