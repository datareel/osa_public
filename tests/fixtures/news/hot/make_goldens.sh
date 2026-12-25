#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Writes expected/ and recorded/gap_plan_2026-12-14.json for python/tests/test_news_hot.py: the reference engine's
# `news hot minute|boats|runners --recorded DIR --at EPOCH --out ROOT` run on this folder (bars/, snapshots/,
# assets.json, items/, facts.json), one run per entry of passes.json in order, and `news hot list --items DIR --facts
# FILE --at EPOCH --out FILE` at three times (expected/hot_list_<at>.json, hot_list.txt).
#   NEWS_ENGINE=/path/to/osa_services sh make_goldens.sh
# NEWS_ENGINE is the reference engine's already-built data program, run read-only (never built here). Every folder it
# sees is a fresh temporary folder. expected/passes.txt keeps each run's exit code (the engine's own) and its output
# line; a runners pass's runners.json is kept under the name passes.json gives it. The output folder is written as
# /data/osa_data in the gap plan's two file fields.
set -u
: "${NEWS_ENGINE:?set NEWS_ENGINE to the reference engine data program}"
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/news_hot_goldens.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
export OSA_PROD_DATA="$tmp/prod_root" HOME="$tmp/home"
unset OSA_DATA OSA_OOA_DATA
mkdir -p "$OSA_PROD_DATA" "$HOME"
python3 - "$here" "$tmp" "$NEWS_ENGINE" <<'PY' || exit 1
import json, os, shutil, subprocess, sys
here, tmp, engine = sys.argv[1:]

def run(root, kind, at):
    p = subprocess.run([engine, "news", "hot", kind, "--recorded", here, "--at", at, "--out", root],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return p.returncode, p.stdout.decode()

def fix_paths(path, root):
    with open(path) as fh:
        text = fh.read()
    with open(path, "w") as fh:
        fh.write(text.replace(root, "/data/osa_data"))

# the recorded day: every pass on one output folder
root = tmp + "/day"
exp = tmp + "/expected"
os.makedirs(exp)
lines = []
for p in json.load(open(here + "/passes.json")):
    at = repr(p["at"]) if isinstance(p["at"], float) else str(p["at"])
    rc, out = run(root, p["kind"], at)
    lines.append("%s %s rc=%d %s" % (p["kind"], at, rc, out))
    if p["kind"] == "runners":
        shutil.copyfile(root + "/news/hot/runners.json", exp + "/" + p["name"])
open(exp + "/passes.txt", "w").write("".join(lines))
hot = root + "/news/hot"
shutil.copyfile(hot + "/pm_triggers.jsonl", exp + "/pm_triggers.jsonl")
for sub in ("ah_watch", "gap_plan"):
    shutil.copytree(hot + "/" + sub, exp + "/" + sub)
for n in os.listdir(exp + "/gap_plan"):
    fix_paths(exp + "/gap_plan/" + n, root)
# the news hot list (A155, A474) of the store at three times, each on a fresh output folder: hot_list_<at>.json and
# the output line in hot_list.txt
hl = []
for at in ("1797238871", "1797268000", "1797296368"):
    r3 = tmp + "/hl_" + at
    os.makedirs(r3)
    p = subprocess.run([engine, "news", "hot", "list", "--items", here + "/items", "--facts", here + "/facts.json",
                        "--at", at, "--out", r3 + "/hot_list.json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    hl.append("%s rc=%d %s" % (at, p.returncode, p.stdout.decode().replace(r3, "/data/osa_data")))
    shutil.copyfile(r3 + "/hot_list.json", exp + "/hot_list_" + at + ".json")
open(exp + "/hot_list.txt", "w").write("".join(hl))
# the gap plan from the recorded watch files alone: one minute pass at 2026-12-14 04:01:11 ET
root2 = tmp + "/rec"
os.makedirs(root2 + "/news/hot/ah_watch")
for n in ("2026-12-11.json", "overnight_2026-12-13.json"):
    shutil.copyfile(here + "/recorded/" + n, root2 + "/news/hot/ah_watch/" + n)
rc, out = run(root2, "minute", "1797238871")
if rc != 0:
    sys.exit("the recorded gap plan pass exited %d: %s" % (rc, out))
g = tmp + "/gap_plan_2026-12-14.json"
shutil.copyfile(root2 + "/news/hot/gap_plan/2026-12-14.json", g)
fix_paths(g, root2)
shutil.rmtree(here + "/expected")
shutil.copytree(exp, here + "/expected")
shutil.copyfile(g, here + "/recorded/gap_plan_2026-12-14.json")
print("expected/: %d files" % sum(len(f) for _, _, f in os.walk(here + "/expected")))
PY
