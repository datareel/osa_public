#!/bin/bash
# The C++ trader (cpp/bin/osa_trader replay) against osa_public's Python trader (python -m osa_sip.validate_cpp replay)
# for one candidate core and day, in dry_run with the core's own settings and OSA_CORE set: the replay summaries
# (trades, totals, refusals, unfilled, missing, cycles) must be equal. The parity gate for moving a core's trader
# to C++ (cores/<name>/var/managers.cpp "trader").
#   OSA_CORE_PY_DIR=~/git/osa_public/python/osa_sip automate/tests/run_osa_trader_core_replay.sh CORE DAY [WORK]
# Both sides read a frozen main root (WORK/main), made once per WORK: copies (reflinks on XFS: no extra space until the
# live file changes) of what the replays read that moves during a trading day - news/, the core's root,
# var/osa_sip/cache, var/stock_market_data (the newest Finviz tables), db/news/tox_flags and db/news/by_symbol, the
# gainers scan and the registry - and symlinks to the rest of var/ and db/ (read only). A second run on the same WORK
# reads the same inputs: the toxicity cache is put back to its frozen copy before every run (the replays fetch SEC
# filings into it), and the C++ side's Yahoo child runs from this repo (OSA_REPO) like the Python's news-slot fetch. Compare Python and C++ from the SAME run: 11/19 news_trader 11/18 two runs gave net
# +36.19 and +111.06 (ATER's toxic exit appeared in the second), and in each run Python and C++ had the same trades
# and totals; only the news-slot fetch error text differed. Bars: the Python side records
# them, the C++ side adds any it asks for that Python did not, then both replay from that recording.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
CORE=$1; DAY=$2
[ -n "${CORE}" ] && [ -n "${DAY}" ] || { echo "usage: $0 CORE YYYY-MM-DD [WORK]"; exit 64; }
PYDIR=${OSA_CORE_PY_DIR:-${HOME}/git/osa_public/python/osa_sip}     # the Python reference: osa_public
[ -n "${PYDIR}" ] && [ -d "${PYDIR}/osa_sip" ] || { echo "FAIL set OSA_CORE_PY_DIR to osa_public's python/osa_sip"; exit 1; }
SRC=${OSA_REPLAY_DATA:-${HOME}/osa_data}
W=${3:-$(mktemp -d)}
M=${W}/main
mkdir -p "${M}/screeners/sip/gainers" "${M}/cores" "${W}/rec"
cp "${REPO}/cpp/bin/osa_trader" "${W}/osa_trader"          # a copy: a rebuild during the run never swaps it
if [ ! -e "${M}/.frozen" ]; then
  frz() { mkdir -p "$(dirname "${M}/$1")"; cp -a --reflink=auto "${SRC}/$1" "${M}/$1"; }   # a copy of one live folder
  lnk_rest() {                                                                            # symlinks to the rest of $1
    mkdir -p "${M}/$1"
    for e in "${SRC}/$1"/*; do [ -e "${M}/$1/$(basename "$e")" ] || ln -sfn "$e" "${M}/$1/$(basename "$e")"; done
  }
  frz news
  frz var/osa_sip/cache; frz var/stock_market_data
  lnk_rest var/osa_sip; lnk_rest var
  frz db/news/tox_flags; frz db/news/by_symbol
  lnk_rest db/news; lnk_rest db
  cp "${SRC}/screeners/sip/gainers/alpaca_gainers.json" "${M}/screeners/sip/gainers/" 2>/dev/null
  cp "${SRC}/cores/registry.json" "${M}/cores/"
  frz "cores/${CORE}"
  cp -a --reflink=auto "${M}/db/news/tox_flags" "${W}/tox_flags.orig"     # each run starts from the same toxicity cache
  date '+%F %T' > "${M}/.frozen"
fi
rm -rf "${M}/db/news/tox_flags" && cp -a --reflink=auto "${W}/tox_flags.orig" "${M}/db/news/tox_flags"
PYENV=(env OSA_DATA="${M}/cores/${CORE}" OSAdata="${M}/cores/${CORE}" OSA_CORE="${CORE}" OSA_CORE_MAIN_DATA="${M}" TZ=America/New_York
       PYTHONPATH="${PYDIR}:${PYDIR}/..")
CENV=(env -u OSA_CORE_MAIN_DATA OSA_DATA="${M}" OSAdata="${M}" OSA_CORE="${CORE}" OSA_REPO="${REPO}" TZ=America/New_York)   # OSA_REPO: the Yahoo child
py() { "${PYENV[@]}" python3 -m osa_sip.validate_cpp replay --data "${M}/cores/${CORE}" --day "${DAY}" --mode dry_run "$@"; }
cc() { "${CENV[@]}" "${W}/osa_trader" replay --mode dry_run --day "${DAY}" "$@"; }
if [ ! -s "${W}/rec/bars_replay.jsonl" ]; then
  py --record "${W}/rec" --out "${W}/py_record.json" > "${W}/py_record.log" 2>&1
  cc --record "${W}/rec" --out "${W}/c_record.json" > "${W}/c_record.log" 2>&1
fi
py --inputs "${W}/rec" --out "${W}/py.json" > "${W}/py.log" 2>&1
cc --inputs "${W}/rec" --out "${W}/c.json" > "${W}/c.log" 2>&1
python3 - "${W}/py.json" "${W}/c.json" "${CORE}" "${DAY}" <<'PY'
import json, sys
a, b = (json.load(open(p)) for p in sys.argv[1:3])
core, day = sys.argv[3:5]
if a == b:
    t = a.get('total') or {}
    print(f"ok   {core} {day}: equal ({a.get('ok') and 'ok' or a.get('error')}; {t.get('Trades')} trades, net {t.get('Net')}, {a.get('cycles')} cycles)")
    sys.exit(0)
print(f"FAIL {core} {day}: differ")
for k in sorted(set(a) | set(b)):
    if a.get(k) != b.get(k):
        print(f"  {k}: python {json.dumps(a.get(k))[:400]}")
        print(f"  {' ' * len(k)}  c++    {json.dumps(b.get(k))[:400]}")
sys.exit(1)
PY
