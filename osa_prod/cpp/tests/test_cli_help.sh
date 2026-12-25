#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa help` and `osa_services help` list every command their dispatchers run. The help text is printed from each
# program's command table (src/api/cli_table.h), and main() refuses a command not in the table; this test closes the
# other side: every word a dispatcher compares a command word against (cmd == "x", sub == "x", argv[N]) == "x",
# group == "x", the market service names, the hold models) must appear in the program's help. Unknown commands exit 64.
# And every job in etc/jobs.json runs a command that exists (no placeholder job).
repo="${1:?usage: test_cli_help.sh REPO OSA OSA_SERVICES}"
osa_bin="${2:?usage: test_cli_help.sh REPO OSA OSA_SERVICES}"
osa_services="${3:?usage: test_cli_help.sh REPO OSA OSA_SERVICES}"
src="$repo/osa_prod/cpp/src"
fail=0

h1=$("$osa_bin" help) || { echo "FAIL: osa help exit $?"; fail=1; }
h2=$("$osa_services" help) || { echo "FAIL: osa_services help exit $?"; fail=1; }
"$osa_bin" no-such-command >/dev/null 2>&1; rc=$?
[ $rc -eq 64 ] || { echo "FAIL: osa no-such-command exit $rc (want 64)"; fail=1; }
"$osa_services" no-such-command >/dev/null 2>&1; rc=$?
[ $rc -eq 64 ] || { echo "FAIL: osa_services no-such-command exit $rc (want 64)"; fail=1; }
"$osa_services" news no-such-sub >/dev/null 2>&1; rc=$?
[ $rc -eq 64 ] || { echo "FAIL: osa_services news no-such-sub exit $rc (want 64)"; fail=1; }

# the command words compared in a dispatcher's source (options "--x" and non-command comparisons are not matched)
words() {
  grep -ohE '\b(cmd|sub|group) [!=]= "[a-z][a-z0-9-]*"|argv\[[0-9]+\]\) [!=]= "[a-z][a-z0-9-]*"|cfg\.model [!=]= "[a-z]+"|\{"[a-z-]+", "(market_|sip_)[a-z_]*"\}' "$@" |
    grep -oE '"[a-z][a-z0-9-]*"' | tr -d '"' | grep -vE '^(market_|sip_)' | sort -u
}
check() {   # check NAME HELP WORDS...
  local name="$1" help="$2" n=0
  shift 2
  for w in "$@"; do
    n=$((n + 1))
    printf '%s\n' "$help" | grep -qw -- "$w" || { echo "FAIL: $name dispatches '$w' but its help does not list it"; fail=1; }
  done
  [ $n -ge 10 ] || { echo "FAIL: $name: only $n dispatched words found (the source scan broke?)"; fail=1; }
  echo "$name: $n dispatched words, all in help"
}

mapfile -t w1 < <(words "$src/api/osa_cli.cpp")
check osa "$h1" "${w1[@]}"
mapfile -t w2 < <(words "$src/api/osa_services.cpp" "$src/data/news/news_cli.cpp" "$src/data/market/market_cli.cpp" \
  "$src/data/sip/sip_cli.cpp" "$src/data/hold/hold_cli.cpp" "$src/data/lists/lists_cli.cpp" "$src/data/lists/picks_cli.cpp")
check osa_services "$h2" "${w2[@]}"

# each osa_services group in help is dispatched in main (not only listed)
for g in $(printf '%s\n' "$h2" | awk '$1 == "osa_services" {print $2}' | sort -u); do
  grep -q "group == \"$g\"" "$src/api/osa_services.cpp" || { echo "FAIL: osa_services help lists '$g' but main does not dispatch it"; fail=1; }
done

# each command is listed once (its leading lower-case words: "osa_services news event" twice was a copy left in the
# table), and the third-word commands a dispatcher has are listed (news hot list)
for pair in "osa:h1" "osa_services:h2"; do
  prog="${pair%%:*}"; var="${pair#*:}"
  dups=$(printf '%s\n' "${!var}" | awk -v p="$prog" '$1 == p {k = ""; for (i = 2; i <= NF && $i ~ /^[a-z][a-z0-9_|-]*$/; i++) k = k " " $i; print k}' | sort | uniq -d)
  [ -z "$dups" ] || { echo "FAIL: $prog help lists a command more than once:$dups"; fail=1; }
done
printf '%s\n' "$h2" | grep -qE '^ *osa_services news hot list ' || { echo "FAIL: osa_services help does not list 'news hot list'"; fail=1; }

# every job in etc/jobs.json runs a command that exists: an osa / osa_services command whose first two words are in
# that program's help (the same match main() makes), or an executable script in the repo
jobs_out=$(H1="$h1" H2="$h2" python3 - "$repo/etc/jobs.json" "$repo" <<'PY'
import json, os, sys
helps = {"osa": os.environ["H1"], "osa_services": os.environ["H2"]}
def entries(prog):
    out = []
    for line in helps[prog].splitlines():
        w = line.split()
        if len(w) >= 2 and w[0] == prog:
            out.append([x for x in w[1:3] if not x.startswith(("-", "[", "(")) and x != x.upper()])
    return out
bad = 0
jobs = json.load(open(sys.argv[1]))["jobs"]
for j in jobs:
    cmd = j["command"]
    prog = os.path.basename(cmd[0])
    if prog in helps:
        ok = False
        for e in entries(prog):
            n = min(len(e), 2)
            if n and len(cmd) > n and all(cmd[1 + i] in e[i].split("|") for i in range(n)):
                ok = True
                break
        if not ok:
            print("FAIL: job %s runs '%s', which %s does not have" % (j["name"], " ".join(cmd), prog)); bad = 1
    elif not j.get("not_in_build") and not os.access(os.path.join(sys.argv[2], cmd[0]), os.X_OK):
        print("FAIL: job %s runs %s, which is not an executable in the repo" % (j["name"], cmd[0])); bad = 1
print("jobs: %d, every command exists" % len(jobs) if not bad else "jobs: a command does not exist")
sys.exit(bad)
PY
) || fail=1
echo "$jobs_out"

# 12/24: osa_services's help said tam-report writes "no pages or charts"; it writes both (tam_render.h, tam_chart.h)
tam_help=$(printf '%s\n' "$h2" | grep -F 'market tam-report' -A1 | tr '\n' ' ')
if printf '%s' "$tam_help" | grep -q "no pages or charts"; then echo "FAIL: osa_services help: tam-report says it writes no pages or charts"; fail=1
elif ! printf '%s' "$tam_help" | grep -q "pages and charts"; then echo "FAIL: osa_services help: tam-report does not name its pages and charts"; fail=1
else echo "tam-report help: names its pages and charts"; fi

[ $fail -eq 0 ] && echo "cli_help: OK"
exit $fail
