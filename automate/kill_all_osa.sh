#!/bin/bash
#
# kill_all_osa.sh - the master kill switch for OSA LIVE trading. Paper, virtual and dry_run keep trading.
#
#   kill_all_osa.sh [--reason TEXT] [--flatten]   trip it: no new live order from this moment
#   kill_all_osa.sh --status                       show it (exit 0 tripped, 1 clear)
#   kill_all_osa.sh --unkill                       clear the kill files (by hand only, never on its own); the live
#                                                  switches stay off: osa_trader.sh switch ... --on --confirm turns one on
#
# A trip first writes the live kill file of every broker, with no broker call, so it works with the network, the keys
# or the trader down: $OSA_DATA/trading/KILL_live (Webull) and $OSA_DATA/trading/<api>/KILL_live (alpaca, schwab,
# tradestation, ibkr, tradier, public, etrade). While that file exists the live trader places no new order (the
# KillSwitch in python/osa_sip/osa_sip/broker/risk.py, category manual: no auto reset). An existing trip is kept as it
# is. Then it asks the live trader to cancel its working entries
# (osa_trader.sh kill --mode live), and with --flatten to sell what it holds as well. That step is best effort: a
# failure is printed and never clears the trip. Only the production core trades live, so dev cores are not touched.
#
# Then (12/10/2026, docs/safeguards.md) the switch-level kill: every live switch off (python -m
# osa_sip.broker.live_switch halt --mode live, no confirm, logged in trading/live_switch_log.jsonl), so not even a read
# reaches a live host until a person turns one on again with its typed confirm. The trader step above runs at every
# switch level (review 12/10 PI2-1: a live order placed while a switch was on stays working after the switch is lowered
# or halted; the kill's cancels pass every level and it sends no new order; with nothing working in the live ledger it
# sends nothing at all). The kill trips KILL_live: resuming live takes `osa_trader.sh unkill --mode live` (or --unkill
# here) and then the switch's typed confirm.
#
# The twin of osa_prod's automate/kill_all_osa.sh (the same files and commands; osa_trader.sh runs the Python
# trader here). OSA_DATA (else OSAdata, default ~/osa_data) is the production root; OSA_KILL_ALL_NO_TRADER=1 skips the trader step
# (tests).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${OSA_DATA:-${OSAdata:-$HOME/osa_data}}"
TRADING="$DATA/trading"
APIS="alpaca schwab tradestation ibkr tradier public etrade"   # broker/apis API_NAMES, Webull is the top folder

kill_files() {
    echo "$TRADING/KILL_live"
    for a in $APIS; do echo "$TRADING/$a/KILL_live"; done
}

usage() { sed -n '3,7p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

action=kill reason="kill_all_osa (by hand)" flatten=0
while [ $# -gt 0 ]; do
    case "$1" in
        --reason) [ $# -ge 2 ] || usage; reason="$2"; shift 2 ;;
        --flatten) flatten=1; shift ;;
        --status) action=status; shift ;;
        --unkill) action=unkill; shift ;;
        -h|--help) usage ;;
        *) echo "kill_all_osa: unknown argument $1" >&2; usage ;;
    esac
done

if [ ! -d "$TRADING" ]; then
    echo "kill_all_osa: no trading folder at $TRADING (set OSA_DATA)" >&2
    exit 2
fi

case "$action" in
status)
    tripped=1
    for f in $(kill_files); do
        if [ -e "$f" ]; then
            echo "TRIPPED  $f: $(cat "$f" 2>/dev/null)"
            tripped=0
        fi
    done
    [ -e "$TRADING/KILL" ] && echo "also     $TRADING/KILL (every mode): $(cat "$TRADING/KILL" 2>/dev/null)" && tripped=0
    [ $tripped -eq 0 ] || echo "clear    OSA live kill switch is not tripped"
    exit $tripped
    ;;
unkill)
    n=0
    for f in $(kill_files); do
        if [ -e "$f" ]; then
            echo "cleared  $f (was: $(cat "$f" 2>/dev/null))"
            rm -f "$f" && n=$((n + 1))
        fi
    done
    [ $n -gt 0 ] || echo "OSA live kill switch was not tripped"
    [ -e "$TRADING/KILL" ] && echo "note: $TRADING/KILL (every mode) is still tripped; osa_trader.sh unkill clears it"
    exit 0
    ;;
esac

# ---- trip
now="$(TZ=America/New_York date +%FT%T)"
body="$(jq -cn --arg r "$reason" --arg t "$now" '{reason: $r, category: "manual", time: $t, auto_reset_at: null}')" || {
    body="{\"reason\": \"kill_all_osa\", \"category\": \"manual\", \"time\": \"$now\", \"auto_reset_at\": null}"
}
rc=0
for f in $(kill_files); do
    if [ -e "$f" ]; then
        echo "kept     $f (already tripped: $(cat "$f" 2>/dev/null))"
        continue
    fi
    mkdir -p "$(dirname "$f")" && printf '%s\n' "$body" > "$f.tmp.$$" && mv -f "$f.tmp.$$" "$f"
    if [ -e "$f" ]; then echo "TRIPPED  $f"; else echo "FAILED   $f" >&2; rc=1; fi
done
[ $rc -eq 0 ] && echo "OSA live trading is killed: no new live order will be placed."

# the trader step at every switch level: a live order placed while a switch was on stays working after the switch
# went to view or off (a halt), and the kill's cancels pass every level (PI2-1); it never sends a new order
if [ "${OSA_KILL_ALL_NO_TRADER:-0}" != 1 ]; then
    args=(kill --mode live --reason "$reason")
    [ $flatten -eq 1 ] && args+=(--flatten)
    what="cancel its working entries"
    [ $flatten -eq 1 ] && what="cancel its working entries and sell what it holds"
    echo "asking the live trader to $what ..."
    out="$(OSA_DATA="$DATA" OSAdata="$DATA" OSA_UPLOAD=0 timeout 300 "$REPO/automate/osa_trader.sh" "${args[@]}" 2>&1)"
    trc=$?
    printf '%s\n' "$out" | tail -5 | sed 's/^/  trader: /'
    [ $trc -eq 0 ] || echo "  the trader step ended with code $trc; the kill files above still stop every new live order"
fi
# the switch-level kill: every live switch off (after the trader step; its cancels pass at every level anyway)
swout="$(PYTHONPATH="$REPO/python/osa_sip${PYTHONPATH:+:$PYTHONPATH}" ${OSA_TRADER_PYTHON:-python3} -m osa_sip.broker.live_switch \
         halt all --mode live --by kill_all_osa --reason "$reason" --data "$DATA" 2>&1)"
swrc=$?
if [ $swrc -eq 0 ]; then
    printf '%s\n' "$swout" | head -8 | sed 's/^/  switch: /'
else
    # no Python (or a broken one): the switch file itself, every live switch off (jq), so a later start sends nothing live
    swf="$TRADING/live_switches.json"
    new="$(jq -c --arg t "$now" --arg r "$reason" '(.switches //= {}) | .switches |= with_entries(.value.live = "off")
           | reduce ("webull","alpaca","schwab","tradestation") as $b (.; .switches[$b].live = "off")
           | .updated = $t | .halted = {time: $t, by: "kill_all_osa", reason: $r}' "$swf" 2>/dev/null ||
           jq -cn --arg t "$now" --arg r "$reason" '{switches: {webull: {live: "off"}, alpaca: {live: "off"}, schwab: {live: "off"},
           tradestation: {live: "off"}}, updated: $t, halted: {time: $t, by: "kill_all_osa", reason: $r}}')"
    if [ -n "$new" ] && printf '%s\n' "$new" > "$swf.tmp.$$" && mv -f "$swf.tmp.$$" "$swf"; then
        echo "  switch: every live switch is off ($swf; the live_switch module ended with code $swrc)"
        printf '%s\n' "$(jq -cn --arg t "$now" --arg r "$reason" '{time: $t, action: "halt", api: "all", mode: "live", by: "kill_all_osa", reason: $r}')" >> "$TRADING/live_switch_log.jsonl"
    else
        echo "FAILED   the live switches were not turned off ($swf)" >&2; [ $rc -eq 0 ] && rc=1
    fi
fi
exit $rc
