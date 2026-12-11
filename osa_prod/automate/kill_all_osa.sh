#!/bin/bash
#
# kill_all_osa.sh - the master kill switch for OSA LIVE trading. Paper, virtual and dry_run keep trading.
#
#   kill_all_osa.sh [--reason TEXT] [--flatten]   trip it: no new live order from this moment
#   kill_all_osa.sh --status                       show it (exit 0 tripped, 1 clear)
#   kill_all_osa.sh --unkill                       clear the kill files (by hand only, never on its own); the live
#                                                  switches stay off: osa_trader.sh switch ... --on --confirm turns one on
#   trip exit codes: 0 tripped on the active node, 1 a kill file not written, 2 usage / no trading folder,
#   3 --flatten asked and the trader step failed, 4 this node is NOT the active node (node gate)
#
# A trip first writes the live kill file of every broker, with no broker call, so it works with the network, the keys
# or the trader down: $OSA_DATA/trading/KILL_live (Webull) and $OSA_DATA/trading/<api>/KILL_live (alpaca, schwab,
# tradestation, and the framework slots ibkr, tradier, public, etrade). While that file exists the live trader places no new order (cpp/osa_trader/kill.h, category manual:
# no auto reset). An existing manual trip is kept as it is; one with an auto_reset_at is rewritten as manual. Then it asks the live trader to cancel its working entries
# (osa_trader.sh kill --mode live), and with --flatten to sell what it holds as well. That step is best effort: a
# failure is printed and never clears the trip (with --flatten it makes the exit code 3). Only the production core trades live, so dev cores are not touched.
#
# Then (12/10/2026, docs/safeguards.md) the switch-level kill: every live switch off (cpp/bin/osa_trader halt --mode
# live, no confirm, logged in trading/live_switch_log.jsonl), so not even a read reaches a live host until a person
# turns one on again with its typed confirm. The trader step above runs at every switch level (review 12/10 PI2-1: a
# live order placed while a switch was on stays working after the switch is lowered or halted; the kill's cancels
# pass every level and it sends no new order; with nothing working in the live ledger it sends nothing at all).
#
# Node gate (personal 12/10, release gate decision 4): after the kill files are written it asks the DRCM node gate
# (${DRTRADE_GATE:-automate/drtrade_node_gate.sh}, as the osa_steps and the managers do) whether this node is the
# active one. On a node it refuses (the standby, or a primary that handed over), the local kill files and the local
# trader step still run (always safe), but the script never says "killed": it reports that this node is not active,
# that the active node may still be trading live and must be killed there, and exits 4 (1 still wins: a kill file not
# written). A DRCM node (${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh} exists) without an
# executable gate fails closed (exit 4); a node without DRCM is always active.
#
# OSA_DATA (else OSAdata, default ~/osa_data) is the production root; OSA_KILL_ALL_NO_TRADER=1 skips the trader step (tests).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA="${OSA_DATA:-${OSAdata:-$HOME/osa_data}}"
TRADING="$DATA/trading"
APIS="alpaca schwab tradestation ibkr tradier public etrade"   # broker_apis.h, Webull is the top folder

kill_files() {
    echo "$TRADING/KILL_live"
    for a in $APIS; do echo "$TRADING/$a/KILL_live"; done
}

usage() { sed -n '3,9p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }

# The node gate's answer: 0 = this node is the active one, 1 = it is not (the reason in $gate_why)
gate_why=""
node_active() {
    local gate=${DRTRADE_GATE:-$REPO/automate/drtrade_node_gate.sh}
    if [ ! -x "$gate" ]; then
        [ -e "${OSA_DRCM_CLUSTER_INFO:-/etc/drcm/my_cluster_conf/my_cluster_info.sh}" ] || return 0
        gate_why="this is a DRCM node and the node gate $gate is missing (fails closed)"
        return 1
    fi
    if ! timeout 30 "$gate" osa_kill_all_osa.sh < /dev/null > /dev/null 2>&1; then
        gate_why="the DRCM node gate ($gate) refuses this node"
        return 1
    fi
    return 0
}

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
    fbody="$body"
    if [ -e "$f" ]; then
        # an existing trip is kept, unless the trader would clear it on its own (an auto_reset_at, e.g. an infra or
        # reject storm trip): this switch promises "by hand only", so that file becomes a manual one (the old kept in "was")
        if jq -e '(.auto_reset_at // null) == null' "$f" > /dev/null 2>&1; then
            echo "kept     $f (already tripped: $(cat "$f" 2>/dev/null))"
            continue
        fi
        fbody="$(jq -c --argjson b "$body" '. as $old | $b + {was: $old}' "$f" 2>/dev/null)" || fbody="$body"
        [ -n "$fbody" ] || fbody="$body"
        echo "manual   $f (was an auto reset trip: $(cat "$f" 2>/dev/null))"
    fi
    mkdir -p "$(dirname "$f")" && printf '%s\n' "$fbody" > "$f.tmp.$$" && mv -f "$f.tmp.$$" "$f"
    if [ -e "$f" ]; then echo "TRIPPED  $f"; else echo "FAILED   $f" >&2; rc=1; fi
done
active=1
node_active || active=0
if [ $active -eq 0 ]; then
    echo "NOT ACTIVE: $gate_why: this node is not the active node."
    echo "  The kill files above stop live orders on THIS node only. The active node may still be trading live:"
    echo "  run kill_all_osa.sh on the active node too."
elif [ $rc -eq 0 ]; then
    echo "OSA live trading is killed: no new live order will be placed."
fi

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
    # --flatten asked for the positions to be sold: a failed trader step is not a success (exit 3; the trip stands)
    [ $flatten -eq 1 ] && [ $trc -ne 0 ] && [ $rc -eq 0 ] && rc=3
fi
# the switch-level kill: every live switch off (after the trader step, so its cancels could still be sent)
SW_BIN=${OSA_TRADER_BIN:-$REPO/cpp/bin/osa_trader}
if [ -x "$SW_BIN" ]; then
    swout="$("$SW_BIN" halt all --mode live --by kill_all_osa --reason "$reason" --data-dir "$DATA" 2>&1)"
    swrc=$?
    printf '%s\n' "$swout" | head -8 | sed 's/^/  switch: /'
    if [ $swrc -ne 0 ]; then echo "FAILED   the live switches were not turned off ($SW_BIN halt, code $swrc)" >&2; [ $rc -eq 0 ] && rc=1; fi
else
    # no program (not built): the switch file itself, every live switch off (jq), so a later start sends nothing live
    swf="$TRADING/live_switches.json"
    new="$(jq -c --arg t "$now" --arg r "$reason" '(.switches //= {}) | .switches |= with_entries(.value.live = "off")
           | reduce ("webull","alpaca","schwab","tradestation") as $b (.; .switches[$b].live = "off")
           | .updated = $t | .halted = {time: $t, by: "kill_all_osa", reason: $r}' "$swf" 2>/dev/null ||
           jq -cn --arg t "$now" --arg r "$reason" '{switches: {webull: {live: "off"}, alpaca: {live: "off"}, schwab: {live: "off"},
           tradestation: {live: "off"}}, updated: $t, halted: {time: $t, by: "kill_all_osa", reason: $r}}')"
    if [ -n "$new" ] && printf '%s\n' "$new" > "$swf.tmp.$$" && mv -f "$swf.tmp.$$" "$swf"; then
        echo "  switch: every live switch is off ($swf)"
        printf '%s\n' "$(jq -cn --arg t "$now" --arg r "$reason" '{time: $t, action: "halt", api: "all", mode: "live", by: "kill_all_osa", reason: $r}')" >> "$TRADING/live_switch_log.jsonl"
    else
        echo "FAILED   the live switches were not turned off ($swf)" >&2; [ $rc -eq 0 ] && rc=1
    fi
fi
# not the active node: never a success, whatever the local steps did (a kill file not written stays 1)
[ $active -eq 0 ] && [ $rc -ne 1 ] && rc=4
exit $rc
