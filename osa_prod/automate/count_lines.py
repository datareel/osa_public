#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""count_lines.py: count the lines of code in the repository, by language.

    python3 automate/count_lines.py [--all] [--json] [--by-dir] [REPO]

Counts the files git tracks (git ls-files; every file under REPO when it is not a git checkout). For each language:
files, total lines, blank lines, comment lines and code lines (total - blank - comment). Comments are whole-line
comments (// and /* */ in C and C++, # in Python, shell and CMake, rem / :: in batch, <!-- --> in HTML); a line with
code and a trailing comment counts as code.

By default it leaves out third-party and generated code: cpp/3plibs/ (the vendored DataReel and other libraries),
build folders and binary files (in osa_public also the osa_prod/ copy's own cpp/3plibs/). --all counts them too. --by-dir adds a
table by top-level folder. --json prints the numbers as JSON. Uses only the Python standard library."""
import json
import os
import subprocess
import sys

LANGS = {
    ".cpp": "C++", ".cc": "C++", ".cxx": "C++", ".hpp": "C++ header", ".h": "C/C++ header", ".c": "C",
    ".py": "Python", ".sh": "Shell", ".bash": "Shell", ".ps1": "PowerShell", ".psm1": "PowerShell",
    ".bat": "Batch", ".cmd": "Batch", ".cmake": "CMake", ".rc": "Resource script",
    ".md": "Markdown", ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".js": "JavaScript", ".php": "PHP",
    ".json": "JSON", ".txt": "Text", ".cfg": "Config", ".ini": "Config", ".desktop": "Desktop entry",
    ".spec": "RPM spec", ".iss": "Inno Setup", ".nsi": "NSIS", ".xml": "XML", ".yml": "YAML", ".yaml": "YAML",
}
NAMES = {"CMakeLists.txt": "CMake", "Makefile": "Make"}
# Languages that count as code in the "code" total (the rest are docs and data)
CODE = {"C++", "C++ header", "C/C++ header", "C", "Python", "Shell", "PowerShell", "Batch", "CMake", "Make",
        "Resource script", "CSS", "JavaScript", "PHP", "RPM spec", "Inno Setup", "NSIS"}
SKIP_PREFIXES = ("cpp/3plibs/", "osa_prod/cpp/3plibs/", "dist/", "build/", "cpp/build/")
SKIP_FILES = set()
SKIP_PARTS = {"build", "__pycache__", ".git"}

HASH = {"Python", "Shell", "CMake", "Make", "PowerShell", "YAML", "Config", "Desktop entry", "RPM spec"}
SLASH = {"C++", "C++ header", "C/C++ header", "C", "CSS", "JavaScript", "PHP", "Resource script"}


def language(path):
    base = os.path.basename(path)
    if base in NAMES:
        return NAMES[base]
    ext = os.path.splitext(base)[1].lower()
    if ext in LANGS:
        return LANGS[ext]
    try:
        with open(path, "rb") as f:
            first = f.readline(200)
        if first.startswith(b"#!") and (b"sh" in first or b"bash" in first):
            return "Shell"
        if first.startswith(b"#!") and b"python" in first:
            return "Python"
    except OSError:
        pass
    return None


def count(path, lang):
    """(total, blank, comment) for one file; None when it is binary or unreadable."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    text = data.decode("utf-8", errors="replace")
    total = blank = comment = 0
    in_block = False
    block_end = "*/" if lang in SLASH else "-->"
    for line in text.splitlines():
        total += 1
        s = line.strip()
        if in_block:
            comment += 1
            if block_end in s:
                in_block = False
            continue
        if not s:
            blank += 1
        elif lang in SLASH and s.startswith("//"):
            comment += 1
        elif lang in SLASH and s.startswith("/*"):
            comment += 1
            in_block = "*/" not in s[2:]
        elif lang in HASH and s.startswith("#") and not s.startswith("#!"):
            comment += 1
        elif lang == "PowerShell" and s.startswith("<#"):
            comment += 1
            in_block = "#>" not in s[2:]
            block_end = "#>"
        elif lang == "Batch" and (s.lower().startswith("rem ") or s.lower() == "rem" or s.startswith("::")):
            comment += 1
        elif lang in ("HTML", "XML", "Markdown") and s.startswith("<!--"):
            comment += 1
            in_block = "-->" not in s[4:]
            block_end = "-->"
    return total, blank, comment


def files(repo, everything):
    try:
        out = subprocess.run(["git", "-C", repo, "ls-files", "-z"], capture_output=True, check=True).stdout
        paths = [p.decode("utf-8", errors="replace") for p in out.split(b"\0") if p]
    except (OSError, subprocess.CalledProcessError):
        paths = []
        for d, dirs, names in os.walk(repo):
            dirs[:] = [x for x in dirs if x not in SKIP_PARTS]
            for n in names:
                paths.append(os.path.relpath(os.path.join(d, n), repo).replace(os.sep, "/"))
    for p in sorted(paths):
        if not everything:
            if p.startswith(SKIP_PREFIXES) or p in SKIP_FILES or SKIP_PARTS & set(p.split("/")[:-1]):
                continue
        yield p


def main(argv):
    everything = "--all" in argv
    as_json = "--json" in argv
    by_dir = "--by-dir" in argv
    rest = [a for a in argv if not a.startswith("--")]
    if any(a.startswith("--") and a not in ("--all", "--json", "--by-dir") for a in argv) or len(rest) > 1:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    repo = os.path.abspath(rest[0] if rest else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    name = os.path.basename(repo)
    try:   # the repository's own name (a worktree's folder may be named otherwise)
        url = subprocess.run(["git", "-C", repo, "config", "--get", "remote.origin.url"], capture_output=True,
                             text=True).stdout.strip()
        if url:
            name = url.rstrip("/").split("/")[-1].split(":")[-1]
            name = name[:-4] if name.endswith(".git") else name
    except OSError:
        pass
    langs, dirs = {}, {}
    for rel in files(repo, everything):
        path = os.path.join(repo, rel)
        if not os.path.isfile(path):
            continue
        lang = language(path)
        if lang is None:
            continue
        c = count(path, lang)
        if c is None:
            continue
        total, blank, comment = c
        for table, key in ((langs, lang), (dirs, rel.split("/")[0] if "/" in rel else ".")):
            row = table.setdefault(key, [0, 0, 0, 0])
            row[0] += 1
            row[1] += total
            row[2] += blank
            row[3] += comment

    def summary(rows):
        out = {}
        for k, (n, total, blank, comment) in rows.items():
            out[k] = {"files": n, "lines": total, "blank": blank, "comment": comment, "code": total - blank - comment}
        return out

    L, D = summary(langs), summary(dirs)
    code = {k: v for k, v in L.items() if k in CODE}
    totals = {
        "files": sum(v["files"] for v in L.values()),
        "lines": sum(v["lines"] for v in L.values()),
        "code_files": sum(v["files"] for v in code.values()),
        "code_lines": sum(v["code"] for v in code.values()),
        "code_comment_lines": sum(v["comment"] for v in code.values()),
    }
    if as_json:
        print(json.dumps({"repo": name, "all": everything, "languages": L,
                          **({"folders": D} if by_dir else {}), "totals": totals}, indent=2))
        return 0
    print("%s: lines of code%s" % (name, " (everything, --all)" if everything else
                                     " (no third-party or generated files; --all counts them)"))
    head = "%-18s %7s %10s %9s %9s %10s" % ("language", "files", "lines", "blank", "comment", "code")
    print(head)
    print("-" * len(head))
    for k, v in sorted(L.items(), key=lambda kv: -kv[1]["code"]):
        print("%-18s %7d %10d %9d %9d %10d%s" % (k, v["files"], v["lines"], v["blank"], v["comment"], v["code"],
                                                "" if k in CODE else "   (docs / data)"))
    print("-" * len(head))
    print("%-18s %7d %10d" % ("all files", totals["files"], totals["lines"]))
    print("%-18s %7d %10s %9s %9d %10d" % ("source code", totals["code_files"], "", "", totals["code_comment_lines"],
                                           totals["code_lines"]))
    if by_dir:
        print()
        print("%-18s %7s %10s %10s" % ("folder", "files", "lines", "code"))
        for k, v in sorted(D.items(), key=lambda kv: -kv[1]["lines"]):
            print("%-18s %7d %10d %10d" % (k, v["files"], v["lines"], v["code"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
