# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""prod_diff: what changed in the production engine's repository since the last sync, sorted by what a sync has to
do with it, and which changed files need scrubbing before any of their content comes over.

    python3 tools/sync/prod_diff.py PROD_REPO [--since COMMIT] [--to REF] [--mark]

PROD_REPO is a checkout of the private production repository. It is only read: the helper runs `git log`,
`git diff --name-status`, `git show` and `git rev-parse` there (with GIT_OPTIONAL_LOCKS=0, so not even the index is
refreshed) and never writes to it. The last synced commit is kept in tools/sync/last_synced.local (git-ignored);
--since overrides it, and the first run needs --since. --to is the end of the range (default main). --mark records
the end commit as synced, after the port is committed.

The report lists every new commit, then every touched file in one or more groups:
  cpp            copy into osa_prod/cpp/ (read, scrub, then copy the content)
  automate       copy into osa_prod/automate/ the same way
  fixture        a test fixture: replace with a synthetic one, never copy
  python twin    an engine source change the Python code base mirrors: port it into python/osa/, with its tests in
                 python/tests/
  config         etc/ or cores/: one shared copy; private cores and prompts stay stubs
  docs           a page or note whose behaviour change the manual must follow
  takeover       the takeover and its tests: documentation only
  left out       parts that never come over (the private broker bridge, the repository's own hooks)
  stub on sync   a private core's code (STUB_ON_SYNC): never copied; this tree keeps its stub, and a change to the
                 production file only means checking that the stub still matches the interface
  never copy     private data (NEVER_COPY, e.g. the live cores' settings snapshot): never comes over in any form, and
                 a production test that reads it is left out or cut to its public part
A cpp or automate line shows where the file goes in this tree ("M cpp/src/x.cpp -> osa_prod/cpp/src/x.cpp"): the
production tree's cpp/ and automate/ live under osa_prod/ here. And, for every changed file that still exists at the end commit, the private-detail scan of python/tests/guards/scan.py
(the patterns, plus the local private names list when there is one), so the scrub work is visible first.
Standard library only."""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
STATE = os.path.join(HERE, "last_synced.local")
sys.path.insert(0, os.path.join(REPO, "python"))
from tests.guards import scan  # noqa: E402

GROUP_ORDER = ("cpp", "automate", "fixture", "python twin", "config", "docs", "takeover", "left out", "stub on sync",
               "never copy", "other")
# the private cores' files (owner decision 12/24, the edge cores): this tree ships stubs of them, never their content;
# python/tests/guards/test_private_stubs.py checks the stubs, by these production paths and their places here
STUB_ON_SYNC = {
    "cpp/src/cores/edge_rules.h": ("osa_prod/cpp/src/cores/edge_rules.h", "python/osa/cores/edge_rules.py"),
    "cpp/src/cores/edge_rules.cpp": ("osa_prod/cpp/src/cores/edge_rules.cpp", "python/osa/cores/edge_rules.py"),
    "cpp/src/data/market/market_runners.cpp": ("osa_prod/cpp/src/data/market/market_runners.cpp",),
    "cpp/tests/test_edge_rules.cpp": ("osa_prod/cpp/tests/test_edge_rules.cpp", "python/tests/test_edge_rules.py"),
    "cores/tqqq_trend/core.json": ("cores/tqqq_trend/core.json",),
    "cores/runner_shorts/core.json": ("cores/runner_shorts/core.json",),
}
# private data of the production tree (the coordinator's rule of 12/24): never copied, not even scrubbed or as a
# synthetic copy of its values; python/tests/guards/test_private_stubs.py fails if one (or its schema) shows up here
NEVER_COPY = (
    "cpp/tests/fixtures/live_core_settings_20261224.json",   # the live cores' settings, the owner's private cores among them
)
NEVER_COPY_PREFIXES = ("cpp/tests/fixtures/live_core_settings_",)
DOC_FILES = ("CHANGELOG.md", "README.md", "ARCHITECTURE.md", "AGENTS.md")


def git(prod, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", "-C", prod] + list(args), capture_output=True, env=env)
    if r.returncode != 0:
        raise SystemExit("prod_diff: git %s: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace").strip()))
    return r.stdout.decode("utf-8", "replace")


def groups_of(path):
    """The sync groups of one changed path of the production repository."""
    g = []
    if path in STUB_ON_SYNC:
        return ["stub on sync"]
    if path in NEVER_COPY or path.startswith(NEVER_COPY_PREFIXES):
        return ["never copy"]
    if "takeover" in path:
        return ["takeover"]
    if path.startswith("python/") or path.startswith("automate/hooks/") or path == "automate/install_hooks.sh":
        return ["left out"]
    if path.startswith("cpp/tests/fixtures/"):
        return ["fixture"]
    if path.startswith("cpp/"):
        g.append("cpp")
        if path.startswith("cpp/src/") and "/gui/" not in path and not path.startswith("cpp/src/brokerapi/"):
            g.append("python twin")
    elif path.startswith("automate/"):
        g.append("automate")
    elif path.startswith("etc/") or path.startswith("cores/"):
        g.append("config")
    elif path.startswith("docs/") or path in DOC_FILES:
        g.append("docs")
    else:
        g.append("other")
    return g


def target_of(path):
    """Where a production path's content goes in this tree: cpp/ and automate/ live under osa_prod/; "" for the
    groups that are not copied by path."""
    if path.startswith(("cpp/", "automate/")) and not {"left out", "fixture", "never copy"} & set(groups_of(path)):
        return "osa_prod/" + path
    return ""


def read_state():
    try:
        with open(STATE) as f:
            return f.read().strip()
    except OSError:
        return ""


def scan_file(prod, commit, path, terms):
    try:
        text = git(prod, "show", "%s:%s" % (commit, path))
    except SystemExit:
        return []
    marked = path.startswith(("cpp/", "automate/"))
    vendored = path.startswith("cpp/3plibs/")
    return scan.scan_text(text, scan.DOC_PATTERNS if path.endswith(".md") else scan.CODE_PATTERNS, terms,
                          marked_ok=marked, vendored=vendored)


def main(argv=None, out=sys.stdout):
    ap = argparse.ArgumentParser(prog="prod_diff", description=__doc__.split("\n")[0])
    ap.add_argument("prod")
    ap.add_argument("--since", default="")
    ap.add_argument("--to", default="main")
    ap.add_argument("--mark", action="store_true", help="record the end commit as synced (after the port is committed)")
    a = ap.parse_args(argv)
    if not os.path.isdir(os.path.join(a.prod, ".git")) and not os.path.isfile(os.path.join(a.prod, ".git")):
        raise SystemExit("prod_diff: %s is not a git checkout" % a.prod)
    since = a.since or read_state()
    if not since:
        raise SystemExit("prod_diff: no last synced commit yet: give --since COMMIT the first time")
    since = git(a.prod, "rev-parse", "--verify", since + "^{commit}").strip()
    to = git(a.prod, "rev-parse", "--verify", a.to + "^{commit}").strip()
    if a.mark:
        with open(STATE, "w") as f:
            f.write(to + "\n")
        out.write("prod_diff: marked %s as synced\n" % to[:12])
        return 0
    commits = git(a.prod, "log", "--reverse", "--format=%h %cs %s", since + ".." + to).splitlines()
    out.write("production repository: %s..%s, %d new commit(s)\n" % (since[:12], to[:12], len(commits)))
    for c in commits:
        out.write("  " + c + "\n")
    changes = []
    for line in git(a.prod, "diff", "--name-status", "--no-renames", since, to).splitlines():
        status, path = line.split("\t", 1)
        changes.append((status, path))
    by = {g: [] for g in GROUP_ORDER}
    for status, path in changes:
        for g in groups_of(path):
            by[g].append((status, path))
    for g in GROUP_ORDER:
        if by[g]:
            out.write("\n%s (%d)\n" % (g, len(by[g])))
            for status, path in by[g]:
                t = target_of(path) if g in ("cpp", "automate") else ""
                out.write("  %s %s%s\n" % (status, path, " -> " + t if t else ""))
    entries = scan.load_terms()
    terms = scan.PrivateTerms(entries) if entries is not None else None
    out.write("\nscrub scan%s\n" % ("" if terms is not None else " (no private names list here: names not checked)"))
    flagged = 0
    for status, path in changes:
        if status == "D" or {"left out", "stub on sync", "never copy"} & set(groups_of(path)):
            continue
        hits = scan_file(a.prod, to, path, terms)
        if hits:
            flagged += 1
            labels = sorted({label for _, label in hits})
            out.write("  %s: %d line(s): %s\n" % (path, len(hits), ", ".join(labels)))
    if not flagged:
        out.write("  nothing flagged\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
