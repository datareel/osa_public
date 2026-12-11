#!/bin/bash
#
# run_osa_macro_tests.sh - the macro events port (cpp/osa_macro, cpp/osa_trader/macro_gate.h, cpp/osa_hold/hold_macro.h,
# the SIP run's Macro_Event / Macro_Surprise columns) against osa_public's python/osa_macro and broker/macro_gate.py:
#
#   1. parity cases (macro/cases.json): cpp/bin/osa_macro_parity byte-equal to the recorded Python answers
#      (macro/expected/parity.jsonl): the scale, readings, windows, the SIP run's record, calendar checks, events.json,
#      the reaction, the trader gate's decisions, the trader's macro ledger / shadow lines on a stand-in trader, the
#      TAM / FAM hold advice
#   2. the command line (cpp/bin/osa_macro, automate/osa_macro.sh's program) on a scratch data root and a fixed clock:
#      stdout, exit codes, readings.json, events.json and the installed calendar against macro/expected/cli.txt
#   with OSA_PARITY_DEV=<osa_public checkout> (the development Python run now, not the recordings):
#   3. 1 and 2 again with the Python side live (macro/dev_macro.py, macro/dev_cli.py)
#   4. the SIP lists: osa_public's SessionGainerSpots fixture run through this repo's cpp/bin/osa_sip_run with a macro
#      record (macro/sip_lists.py: the C++ lists equal the Python run's, every field; tags, the pre-market factor)
#   5. the SIP driver's macro_record (cpp/bin/osa_sip_driver --print-settings) against osa_sip_analyzer.py --print-settings
#   6. cpp/osa_trader/settings_defaults.h is what gen_settings_defaults.py makes from the DEV broker/settings.py
#   7. cpp/bin/osa_trader check refuses bad macro settings with TradeSettings.load's text (and passes good ones)
#
#   automate/tests/run_osa_macro_tests.sh                      # offline (recorded answers)
#   OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_macro_tests.sh
#   OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_macro_tests.sh --record   # record expected/ again
#
# Writes only a mktemp folder (and expected/ with --record). Exit 0 all pass, 1 a failure.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
M=${HERE}/macro
BIN=${REPO}/cpp/bin
DEV=${OSA_PARITY_DEV:-}
RECORD=0
[ "${1:-}" = "--record" ] && RECORD=1
if [ ${RECORD} = 1 ] && [ -z "${DEV}" ]; then echo "--record needs OSA_PARITY_DEV"; exit 1; fi
export TZ=America/New_York
SCR=$(mktemp -d)
trap 'rm -rf "${SCR}"' EXIT
PASS=0; FAIL=0
ok() { PASS=$((PASS + 1)); echo "PASS $*"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL $*"; }
for p in osa_macro osa_macro_parity; do
    [ -x "${BIN}/${p}" ] || { echo "FAIL cpp/bin/${p} is not built (make -C cpp/build ${p})"; exit 1; }
done

# ---- 1 / 3: the parity cases
mkdir -p "${SCR}/c"
(cd "${SCR}" && "${BIN}/osa_macro_parity" "${M}/cases.json" "${SCR}/c" > "${SCR}/cpp.jsonl" 2> "${SCR}/cpp.err")
# the C++ side writes each case's files as dev_macro.py does (OSA_MACRO_CALENDAR / OSA_MACRO_READINGS per case)
if [ -n "${DEV}" ]; then
    mkdir -p "${SCR}/p"
    python3 "${M}/dev_macro.py" "${DEV}" "${M}/cases.json" "${SCR}/p" > "${SCR}/py.jsonl" 2> "${SCR}/py.err"
    if [ ${RECORD} = 1 ]; then mkdir -p "${M}/expected"; cp "${SCR}/py.jsonl" "${M}/expected/parity.jsonl"; fi
fi
compare_jsonl() {   # $1 want $2 got $3 label
    python3 - "$1" "$2" "$3" <<'PY'
import json, sys
want, got, label = open(sys.argv[1]).read().splitlines(), open(sys.argv[2]).read().splitlines(), sys.argv[3]
n = bad = 0
for i in range(max(len(want), len(got))):
    a = want[i] if i < len(want) else ''
    b = got[i] if i < len(got) else ''
    n += 1
    if a != b:
        bad += 1
        name = json.loads(a or b)['case'] if (a or b) else '?'
        k = next((j for j in range(min(len(a), len(b))) if a[j] != b[j]), min(len(a), len(b)))
        print(f"  DIFF {label} case {name!r} at char {k}:\n    want ...{a[max(0, k - 150):k + 150]}\n    got  ...{b[max(0, k - 150):k + 150]}")
print(f"  {label}: {n - bad} of {n} cases byte-equal")
sys.exit(1 if bad or not n else 0)
PY
}
if compare_jsonl "${M}/expected/parity.jsonl" "${SCR}/cpp.jsonl" "C++ vs recorded Python"; then ok "parity cases: osa_macro_parity = recorded Python"; else bad "parity cases (recorded)"; fi
if [ -n "${DEV}" ]; then
    if compare_jsonl "${SCR}/py.jsonl" "${SCR}/cpp.jsonl" "C++ vs live Python"; then ok "parity cases: osa_macro_parity = live Python"; else bad "parity cases (live)"; fi
fi

# ---- 2 / 3: the command line
STEPS=(
  "check --file CAL"
  "install"
  "install --yes"
  "install"
  "list --days 45"
  "list --from 2026-11-01 --days 60 --types all"
  "list --from 2026-12-09 --days 0 --types CPI,FOMC"
  "list --from 2030-01-01"
  "next"
  "next --from 2027-12-01"
  "set 2026-12-10 CPI --consensus core_mom=0.3 --prior core_mom=0.2 --actual core_mom=0.4 --source by_hand"
  "set 2026-12-09 FOMC hawkish"
  "set 2026-12-09 FOMC clear"
  "set 2026-12-09 FOMC --tone 1 --consensus expected_bp=-20 --actual change_bp=0"
  "set 2026-12-04 NFP -2"
  "set 2026-12-10 NOPE"
  "set 2026-12-10 CPI warm"
  "set 2026-12-10 cpi in_line --actual core_mom=0.3"
  "react 2026-12-10 CPI --dry-run"
  "react 2026-12-10 CPI"
  "react 2026-12-11 CPI"
  "show 2026-12"
  "show 2026-12-10 CPI"
  "list --from 2026-12-01 --days 20"
  "publish"
  "check --file BAD"
  "check --file MISSING"
  "install --yes"
  "install --force --yes"
)
python3 - "${SCR}/bars.json" <<'PY'
import json, sys
def rows(h, closes):
    return [{'t': f"2026-12-10T{h + (20 + i) // 60:02d}:{(20 + i) % 60:02d}:00Z", 'o': c, 'h': c + 0.05, 'l': c - 0.05, 'c': c, 'v': 9}
            for i, c in enumerate(closes)]
json.dump({'SPY': rows(13, [600 + 0.1 * i for i in range(10)] + [600.5 - 0.3 * i for i in range(20)]),
           'QQQ': rows(13, [500.0] * 10 + [499.0 - 0.2 * i for i in range(20)]),
           'TLT': rows(13, [90 - 0.01 * i for i in range(30)]), 'UUP': rows(13, [27 + 0.004 * i for i in range(30)])},
          open(sys.argv[1], 'w'))
PY
cli_side() {    # $1 side (cpp|py) $2 out dir
    local side=$1 out=$2 root=$2/data i=0
    mkdir -p "${root}" "${out}/steps"
    cp "${REPO}/data/macro/macro_calendar.json" "${out}/cal.json"
    printf '{"types": {"CPI": {"kind": "cpi"}}, "events": [{"date": "2026-12-12", "event": "CPI", "time": "8:30"}]}' > "${out}/bad.json"
    for s in "${STEPS[@]}"; do
        i=$((i + 1))
        s=${s//CAL/${out}/cal.json}; s=${s//BAD/${out}/bad.json}; s=${s//MISSING/${out}/missing.json}
        if [ "${s}" = "install --force --yes" ]; then echo ' ' >> "${root}/etc/macro_calendar.json"; fi
        # shellcheck disable=SC2086
        if [ "${side}" = cpp ]; then
            env -u OSA_MACRO_CALENDAR -u OSA_MACRO_READINGS OSA_DATA="${root}" OSAdata="${root}" OSA_MACRO_NOW=2026-12-10T09:00:00 \
                OSA_MACRO_BARS="${SCR}/bars.json" "${BIN}/osa_macro" ${s} > "${out}/steps/${i}.out" 2>&1
        else
            env -u OSA_MACRO_CALENDAR -u OSA_MACRO_READINGS OSA_DATA="${root}" OSAdata="${root}" OSA_MACRO_NOW=2026-12-10T09:00:00 \
                OSA_MACRO_BARS="${SCR}/bars.json" python3 "${M}/dev_cli.py" "${DEV}" ${s} > "${out}/steps/${i}.out" 2>&1
        fi
        echo "rc $?" >> "${out}/steps/${i}.out"
    done
    # one text: each step's output (the repo calendar's path and the scratch folder replaced: the only text that
    # differs by side), then the files the steps left
    {
        i=0
        for s in "${STEPS[@]}"; do i=$((i + 1)); echo "=== step ${i}: ${s}"; cat "${out}/steps/${i}.out"; done
        for f in db/macro/readings.json proc/macro/events.json; do echo "=== file ${f}"; cat "${root}/${f}" 2>/dev/null || echo missing; done
        echo "=== file etc/macro_calendar.json sha256 $(sha256sum < "${root}/etc/macro_calendar.json" | cut -c1-64)"
        echo "=== etc/"; ls "${root}/etc" | sed -E 's/\.json\.[0-9]{14}$/.json.<STAMP>/'
    } | sed -e "s#${REPO}/data/macro/macro_calendar.json#<TEMPLATE>#g" \
            -e "s#${DEV:-/nonexistent}/python/osa_macro/osa_macro/data/macro_calendar.json#<TEMPLATE>#g" -e "s#${out}#<SCRATCH>#g" > "${out}/cli.txt"
}
cli_side cpp "${SCR}/cli_cpp"
if [ -n "${DEV}" ]; then
    cmp -s "${REPO}/data/macro/macro_calendar.json" "${DEV}/python/osa_macro/osa_macro/data/macro_calendar.json" &&
        ok "data/macro/macro_calendar.json = DEV python/osa_macro/osa_macro/data/macro_calendar.json" || bad "the repo calendar differs from DEV's"
    cli_side py "${SCR}/cli_py"
    if [ ${RECORD} = 1 ]; then cp "${SCR}/cli_py/cli.txt" "${M}/expected/cli.txt"; fi
fi
cli_compare() {   # $1 want $2 got $3 label
    local n badn
    n=$(grep -c '^=== ' "$1")
    if cmp -s "$1" "$2"; then echo "  $3: ${n} of ${n} sections equal"; return 0; fi
    badn=$(python3 - "$1" "$2" <<'PY'
import re, sys
def parts(p):
    return re.split(r'(?m)^(?==== )', open(p).read())
a, b = parts(sys.argv[1]), parts(sys.argv[2])
bad = [x.splitlines()[0] if x else '?' for x, y in zip(a, b) if x != y] + (['(section count differs)'] if len(a) != len(b) else [])
for x in bad:
    print('  DIFF ' + x, file=sys.stderr)
print(len(bad))
PY
)
    diff "$1" "$2" | head -20 | sed 's/^/    /'
    echo "  $3: $((n - badn)) of ${n} sections equal"
    return 1
}
if cli_compare "${M}/expected/cli.txt" "${SCR}/cli_cpp/cli.txt" "C++ CLI vs recorded Python"; then ok "command line: osa_macro = recorded Python"; else bad "command line (recorded)"; fi
if [ -n "${DEV}" ]; then
    if cli_compare "${SCR}/cli_py/cli.txt" "${SCR}/cli_cpp/cli.txt" "C++ CLI vs live Python"; then ok "command line: osa_macro = live Python"; else bad "command line (live)"; fi
fi
# PROD only: the news calendar cross-check (no DEV twin): a calendar that agrees, one that does not
mkdir -p "${SCR}/news/2026-12-09" "${SCR}/news/2026-12-10" "${SCR}/news/2026-12-11"
printf '{"id": "a", "kind": "central_bank", "name": "FOMC meeting (decision)", "time_et": "14:00"}\n' > "${SCR}/news/2026-12-09/calendar.jsonl"
printf '{"id": "b", "kind": "macro_release", "name": "Consumer Price Index, November 2026", "time_et": "08:30"}\n' > "${SCR}/news/2026-12-10/calendar.jsonl"
NEWS=$(OSA_DATA="${SCR}/nodata" OSA_MACRO_NEWS_CALENDAR="${SCR}/news" "${BIN}/osa_macro" news --from 2026-12-09 --days 1); RC=$?
[ ${RC} = 0 ] && echo "${NEWS}" | grep -q "the two calendars agree" && ok "news cross-check: the calendars agree (12/09-12/10)" || bad "news cross-check agree: rc ${RC} ${NEWS}"
printf '{"id": "c", "kind": "macro_release", "name": "Consumer Price Index", "time_et": "08:30"}\n' > "${SCR}/news/2026-12-11/calendar.jsonl"
NEWS=$(OSA_DATA="${SCR}/nodata" OSA_MACRO_NEWS_CALENDAR="${SCR}/news" "${BIN}/osa_macro" news --from 2026-12-09 --days 2); RC=$?
[ ${RC} = 1 ] && echo "${NEWS}" | grep -q "2026-12-11 CPI   08:30 ET  news calendar only" && ok "news cross-check: a news-only CPI is flagged" || bad "news cross-check differ: rc ${RC} ${NEWS}"

if [ -n "${DEV}" ]; then
    # ---- 4: the SIP lists through this repo's osa_sip_run
    if [ -x "${BIN}/osa_sip_run" ]; then
        if (cd "${SCR}" && python3 "${M}/sip_lists.py" "${DEV}" "${BIN}/osa_sip_run" > "${SCR}/sip.log" 2>&1); then
            ok "SIP lists: $(grep -E '^Ran' "${SCR}/sip.log") (Macro_Event / Macro_Surprise / pre-market factor, C++ = Python)"
        else bad "SIP lists"; tail -30 "${SCR}/sip.log"; fi
    else bad "SIP lists: cpp/bin/osa_sip_run is not built"; fi
    # ---- 5: the driver's macro record
    if [ -x "${BIN}/osa_sip_driver" ]; then
        D=${SCR}/drv; mkdir -p "${D}/etc" "${D}/db/macro"
        cp "${REPO}/data/macro/macro_calendar.json" "${D}/etc/"
        printf '{"schema_version": 1, "readings": {"2026-12-10/CPI": {"consensus": {"core_mom": 0.3}, "actual": {"core_mom": 0.4}}}}' > "${D}/db/macro/readings.json"
        n=0; badn=0
        for t in 2026-12-10T08:00:00 2026-12-10T09:00:00 2026-12-09T14:10:00 2026-12-08T09:00:00; do
            n=$((n + 1))
            env OSA_DATA="${D}" OSAdata="${D}" "${BIN}/osa_sip_driver" --print-settings --now-for-tests "${t}" > "${D}/c.json" 2> "${D}/c.err"
            (cd "${DEV}/python/osa_sip" && env OSA_DATA="${D}" OSAdata="${D}" python3 osa_sip_analyzer.py --print-settings --now-for-tests "${t}" \
                --data-dir "${D}" > "${D}/p.json" 2> "${D}/p.err")
            if ! python3 - "${D}/c.json" "${D}/p.json" "${t}" <<'PY'
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
keys = ('macro_tag', 'macro_list_events', 'macro_pre_score_factor', 'macro_record')
da, db = ({k: d.get(k, '<missing>') for k in keys} for d in (a, b))
print(f"    {sys.argv[3]}: C++ {json.dumps(da['macro_record'])}")
if da != db:
    print(f"    DIFF Python {json.dumps(db)}")
sys.exit(0 if da == db else 1)
PY
            then badn=$((badn + 1)); tail -n 3 "${D}/c.err" "${D}/p.err"; fi
        done
        [ ${badn} = 0 ] && ok "SIP driver: macro_record = osa_sip_analyzer.py --print-settings (${n} times)" || bad "SIP driver macro_record (${badn} of ${n})"
    else bad "SIP driver: cpp/bin/osa_sip_driver is not built"; fi
    # ---- 7: the trader's settings load: the macro settings refused with the Python's text (osa_trader check)
    if [ -x "${BIN}/osa_trader" ]; then
        T=${SCR}/tr; mkdir -p "${T}"; n=0; badn=0
        for st in '{}' '{"macro_mode": "shadow"}' '{"macro_mode": "maybe"}' '{"macro_rate_sensitive": "yes"}' \
                  '{"macro_stop_mode": "trail"}' '{"macro_size_scope": "week"}' '{"macro_no_entry_after_min": 300}' \
                  '{"macro_size_factor": 1.5}' '{"macro_rate_sensitive_max_cap": -1}' '{"macro_step_size": "scorching:0.5"}' \
                  '{"macro_step_size": "hot:abc"}' '{"macro_step_lift": "warm"}' '{"macro_mode": "on", "macro_stop_mode": "tighten"}'; do
            # a root of its own per file: osa_trader check loads through the hot reload, which falls back to the last
            # good copy of a profile it loaded before (paper / dry run), while TradeSettings.load has no such copy
            n=$((n + 1)); R="${T}/${n}"; mkdir -p "${R}"; echo "${st}" > "${R}/ts.json"
            env -u OSA_CORE OSA_DATA="${R}" OSAdata="${R}" "${BIN}/osa_trader" check --mode dry_run --data-dir "${R}" \
                --settings-file "${R}/ts.json" > "${R}/c.out" 2>&1
            c=$(grep -m1 '^ERROR: ' "${R}/c.out" | sed "s|${R}/ts.json|ts.json|g")
            p=$(cd "${DEV}/python/osa_sip" && python3 -c "
import sys
from osa_sip.broker.settings import TradeSettings
try:
    TradeSettings.load(sys.argv[1])
except Exception as e:
    print('ERROR:', e)" "${R}/ts.json" | sed "s|${R}/ts.json|ts.json|g")
            [ "${c}" = "${p}" ] || { badn=$((badn + 1)); echo "  DIFF ${st}: C++ '${c}' Python '${p}'"; }
        done
        [ ${badn} = 0 ] && ok "trader settings: osa_trader check = TradeSettings.load on ${n} macro settings files" || bad "trader settings (${badn} of ${n})"
    else bad "trader settings: cpp/bin/osa_trader is not built"; fi
    # ---- 6: the generated trade settings defaults
    G=${SCR}/gen; mkdir -p "${G}"; cp "${REPO}/cpp/osa_trader/gen_settings_defaults.py" "${G}/"
    (cd "${G}" && OSA_PUBLIC_REPO="${DEV}" python3 gen_settings_defaults.py > /dev/null)
    cmp -s "${G}/settings_defaults.h" "${REPO}/cpp/osa_trader/settings_defaults.h" && ok "settings_defaults.h = gen_settings_defaults.py of DEV broker/settings.py" ||
        bad "settings_defaults.h is not current (OSA_PUBLIC_REPO=${DEV} python3 cpp/osa_trader/gen_settings_defaults.py)"
fi
echo "run_osa_macro_tests: ${PASS} passed, ${FAIL} failed"
[ ${FAIL} = 0 ]
