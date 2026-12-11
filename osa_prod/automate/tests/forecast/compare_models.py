# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""compare_models.py A.json B.json TOL [--ignore KEY ...]: the same structure, ints and strings equal, every float within a
relative TOL (the C++ fit against the numpy fit). Exit 1 on a difference."""
import json, sys, math
a = json.load(open(sys.argv[1])); b = json.load(open(sys.argv[2]))
IGNORE = set(sys.argv[sys.argv.index('--ignore') + 1:]) if '--ignore' in sys.argv else set()
worst = [0.0, '']; diffs = []
def walk(x, y, path):
    if isinstance(x, dict):
        if not isinstance(y, dict) or set(x) != set(y):
            diffs.append(f"{path}: keys {sorted(set(x) ^ set(y if isinstance(y, dict) else {}))}"); return
        for k in x:
            if k not in IGNORE: walk(x[k], y[k], f"{path}/{k}")
    elif isinstance(x, list):
        if not isinstance(y, list) or len(x) != len(y): diffs.append(f"{path}: length"); return
        for i, (p, q) in enumerate(zip(x, y)): walk(p, q, f"{path}[{i}]")
    elif isinstance(x, bool) or isinstance(x, str) or x is None:
        if x != y: diffs.append(f"{path}: {x!r} != {y!r}")
    else:
        if type(x) != type(y) and not (isinstance(x, (int, float)) and isinstance(y, (int, float))): diffs.append(f"{path}: type"); return
        if isinstance(x, int) and isinstance(y, int):
            if x != y: diffs.append(f"{path}: {x} != {y}")
            return
        d = abs(x - y) / max(1.0, abs(x), abs(y))
        if d > worst[0]: worst[0], worst[1] = d, path
        if d > float(sys.argv[3]): diffs.append(f"{path}: {x!r} vs {y!r} (rel {d:.2e})")
walk(a, b, '')
print(f"worst relative difference {worst[0]:.3e} at {worst[1]}; {len(diffs)} over tolerance")
for d in diffs[:15]: print("  ", d)
sys.exit(1 if diffs else 0)
