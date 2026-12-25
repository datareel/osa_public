#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_replay_archive.sh: the replay archive. It reads the old OSA's data root ($OSA_DATA) and osa_prod's
# ($OSA_PROD_DATA) and writes only under $OSA_ARCHIVE/replay (default $HOME/osa_data_archive/replay). It never
# deletes, moves or changes a source file. Archived files are read-only and may be hard links: they are never
# changed in place (a changed source becomes a new dated copy; a thinned pack is a new file, then the old one goes).
# Only `trim`, `pack` and `cap` remove anything, and only inside replay/sip_run_inputs and replay/<Y>/<M>/<D>/
# sip_run_inputs; every removal is a line in replay/copy.log; --dry-run prints what would go and changes nothing.
#
#   runs  [--dry-run] [--min-age-min N]
#       every SIP run-input stamp of the old OSA's production root and of the old OSA cores a osa_prod core ports (the
#       osa_core of the repo's cores/*/core.json, plus retention.json extra_cores), and osa_prod's own (core "v2" /
#       "v2_<core>") -> replay/sip_run_inputs/<YYYYMMDD>/<core>/<stamp>/ + SHA256SUMS + .done (the interim copy
#       loop's layout: its folders count as archived), with expected/: the old OSA's own archived lists of that run
#       (screeners/sip/reports/archive/<name>_<stamp>.csv, the answer a replay must give). A stamp with a file changed
#       in the last N minutes (default 2)
#       waits. Identical files of a day are hard-linked. osa_prod's gather prunes only stamps marked .archived, and only `trim`
#       marks them (A465). Once osa_prod owns the feeds its gather writes into the old OSA's folder: there the stamps
#       from the takeover on (the time in etc/feeds_owner.json's note) are osa_prod's. They get the mark only with
#       "remove_copied_runs" on (run_cleanup.json, below); the old OSA's own older ones never (A417).
#       Each pass also copies the TAM / FAM inputs the old OSA overwrites (plan books, summaries, rows, bars_latest.json,
#       all_stocks_summary.csv, the news hot list, market/inputs/inputs.json (short interest), the FAM fundamentals
#       cache) when changed -> replay/<YYYY>/<MM>/<DD>/
#       hold/... .<stamp>.*.zst (the day = today, US Eastern)
#   trim  [--day YYYYMMDD] [--dry-run]
#       the retention rule (replay/retention.json, below) on the unpacked closed days; marks a trimmed day .trimmed.
#       Then each osa_prod run of that day whose copy was kept, with the same content in every file, gets .archived in its
#       source folder (A465). A run whose copy the rule removed never does: its folder is the only copy left
#   pack  [--day YYYYMMDD] [--dry-run]
#       each trimmed closed day -> replay/<YYYY>/<MM>/<DD>/sip_run_inputs/<core>.t1.tar.zst (zstd -19 --long=31)
#       after every stamp's SHA256SUMS checks and a read-back file count; then the unpacked day is removed. A pack an
#       interrupted run left: the day stays unpacked beside it, unless "remove_checked_days" is on (run_cleanup.json):
#       then it is used when it holds exactly the day's files, else kept aside (.old_<time>) and made again (A417)
#   cleanup-list
#       reads only: every run folder in the old OSA's driver folder and what the cleanup would do with it (remove, or keep
#       and why), then the unpacked days that have a pack; the same answer with the settings on or off
#   cap   [--dry-run]
#       the tiers by age (repack t1 -> t2, drop at tier 3) and the hard size cap: over cap_gb, the oldest packed days
#       move one tier down (never the last protect_trading_days); a hit writes replay/CAP_HIT + a copy.log line
#   news  [--from YYYY-MM-DD] [--to YYYY-MM-DD] [--dry-run]
#       per day -> replay/<YYYY>/<MM>/<DD>/: news/store.<stamp>.jsonl.zst (db/news/store/<day>/news.jsonl: every item
#       with api, time, fetched = first seen, rating), news/archive.news.jsonl.gz (db/news/archive), news/
#       {hot_events,bus_events,pm_triggers}.<stamp>.jsonl.zst (news/hot/events.jsonl, news/bus/events.jsonl,
#       news/hot/pm_triggers.jsonl split by the UTC day of each event: seen / checked / time / rated, else its first
#       ISO time), calendar/calendar[.<stamp>].jsonl (db/news/calendar/<day>, days up to today)
#   bars  [--day YYYY-MM-DD] [--dry-run]
#       closed days of var/osa_sip/cache/{bars1m,mtf,htf}/<day> (the old OSA keeps 30 days), market/feed/<day> and the
#       options project's feed/options/activity/<day> ($OSA_OOA_DATA, default $HOME/ooa_data, read only: the options
#       lean) -> replay/<YYYY>/<MM>/<DD>/bars/<name>.<stamp>.tar.zst
#   ledgers [--day YYYY-MM-DD] [--from D] [--to D] [--dry-run]
#       closed days of each ported core's trade ledgers (trading/<broker>/*/<day>*.jsonl: decisions, orders, fills)
#       and AI plan files (agent/<day>/) -> replay/<YYYY>/<MM>/<DD>/ledgers/<core>.<stamp>.tar.zst; osa_prod's own core
#       days ($OSA_PROD_DATA/cores/<core>/<day>/ and archive/cores/...: journal, decisions, inputs.jsonl) -> v2_days/
#       <core>.<stamp>.tar.zst; each osa_prod core's memory folder (AI notes / setups versions) -> today's v2_memory/
#   nightly [--dry-run]   news (last 10 days), bars, ledgers (last 10 days), trim, pack, cap
#
# One run at a time: replay/.lock. A run that finds it held waits up to --wait-lock SEC for it (A217; default 600 for
# nightly, which outlasts a `runs` pass's 280 s job timeout, 0 for the others: the every-5-minute `runs` pass and a
# hand run give up at once), then refuses (exit 2). The `runs` pass that finds the lock held with no wait is a quiet
# skip (one line, exit 0; 12/24 13:10 it was exit 2): the next pass 5 minutes on copies what it would have. A lock that
# stays held still surfaces: nightly waits its 600 s for it and then refuses (exit 2, a failed job).
#   status                days, stamps, bytes; paused / cap hit
#
# A day is closed when it is before today (US Eastern), or today after close_after (default 20:10).
# replay/retention.json (schema replay_retention/1; missing = the defaults; a bad file = refuse, exit 2):
#   {"schema": "replay_retention/1", "close_after": "20:10", "spacing_min": 30, "tier1_trading_days": 30,
#    "tier2_trading_days": 252, "cap_gb": 150, "protect_trading_days": 20, "extra_cores": [],
#    "decision_events": ["placed", ...]}
#   tier 1 (age 1..tier1, default 30): the sets a core traded from + one per spacing_min per core + the day's last set
#   tier 2 (..tier2):      the sets a core traded from + the day's last set
#   tier 3 (older):        no SIP run-input sets (news, calendar, bars and ledgers stay)
#   traded from: for each decision of the core's ledgers (trading/<broker>/*/<day>*.jsonl events in decision_events)
#   and each AI plan file (agent/<day>/trade_plan_<YYYYMMDD_HHMMSS>.json), the newest stamp at or before the
#   decision time and the one before it (a run may not have published when the decision was made).
#   Cores no osa_prod core ports: every archived set is removable. A core a disabled osa_prod core ports (enabled false) is a
#   ported core: kept by the same tiers. Ages count weekdays (holidays make tiers longer).
#
# $OSA_PROD_DATA/etc/run_cleanup.json (schema run_cleanup/1; missing = both off; a bad file = both off and exit 1):
#   {"schema": "run_cleanup/1", "remove_copied_runs": false, "remove_checked_days": false}
#
# Every written file gets a line in replay/<YYYY>/<MM>/<DD>/MANIFEST.tsv: sha256, bytes, archived path, sha256 of
# the source content (or files=N tier=T for a pack), source path, UTC stamp, osa_prod commit. Below
# OSA_ARCHIVE_MIN_FREE_GB (default 100) free nothing is written and replay/PAUSED_LOW_DISK is made.
# Tests: OSA_ARCHIVE_TODAY=YYYY-MM-DD, OSA_ARCHIVE_NOW=HH:MM. Exit: 0 done, 1 something failed, 2 refused.
set -uo pipefail
umask 022

die() { echo "osa_replay_archive: $*" >&2; exit 2; }
cmd="${1:-}"
[ -n "$cmd" ] && shift
dry=0 min_age=2 day_arg="" from="" to="" wait_lock=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) dry=1; shift ;;
    --min-age-min) min_age="${2:-}"; shift 2 || die "--min-age-min needs a number" ;;
    --day) day_arg="${2:-}"; shift 2 || die "--day needs a day" ;;
    --from) from="${2:-}"; shift 2 || die "--from needs a day" ;;
    --to) to="${2:-}"; shift 2 || die "--to needs a day" ;;
    --wait-lock) wait_lock="${2:-}"; shift 2 || die "--wait-lock needs seconds" ;;
    *) die "unknown word: $1" ;;
  esac
done
case "$cmd" in runs|trim|pack|cap|news|bars|ledgers|nightly|status|cleanup-list) ;; *) die "usage: osa_replay_archive.sh runs|trim|pack|cap|news|bars|ledgers|nightly|status|cleanup-list [--dry-run] [--day D] [--from D] [--to D] [--min-age-min N] [--wait-lock SEC]" ;; esac
[[ "$min_age" =~ ^[0-9]{1,4}$ ]] || die "--min-age-min must be a whole number"
if [ -z "$wait_lock" ]; then [ "$cmd" = nightly ] && wait_lock=600 || wait_lock=0; fi
[[ "$wait_lock" =~ ^[0-9]{1,5}$ ]] || die "--wait-lock must be a whole number of seconds"

# ---- the roots ----
osa="${OSA_DATA:-}"
[ -n "$osa" ] || die "OSA_DATA is not set (old_osa's data root, read only)"
[[ "$osa" = /* ]] || die "OSA_DATA must be an absolute path"
[ -d "$osa" ] || die "OSA_DATA is not a folder: $osa"
osa="$(realpath -e -- "$osa")"
prod_root=""
if [ -n "${OSA_PROD_DATA:-}" ] && [ -d "$OSA_PROD_DATA" ]; then prod_root="$(realpath -e -- "$OSA_PROD_DATA")"; fi
base="${OSA_ARCHIVE:-${HOME:?}/osa_data_archive}"
[[ "$base" = /* ]] || die "OSA_ARCHIVE must be an absolute path"
arc="$(realpath -m -- "$base")/replay"
for r in "$osa" ${prod_root:+"$prod_root"}; do
  case "$arc/" in "$r"/*) die "the archive ($arc) is inside a data root ($r)" ;; esac
done
case "$arc" in /|"$(realpath -m -- "${HOME:-/nonexistent}")") die "bad archive folder: $arc" ;; esac
[ "$cmd" = cleanup-list ] && dry=1
[ $dry -eq 1 ] || [ "$cmd" = status ] || mkdir -p "$arc" || die "cannot create $arc"

today="${OSA_ARCHIVE_TODAY:-$(TZ=America/New_York date +%F)}"
[[ "$today" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "bad OSA_ARCHIVE_TODAY: $today"
stamp_now="$(date -u +%Y%m%dT%H%M%SZ)"
here="$(cd "$(dirname "$0")/.." && pwd)"
commit="$(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)"
min_free="${OSA_ARCHIVE_MIN_FREE_GB:-100}"
[[ "$min_free" =~ ^[0-9]{1,5}$ ]] || die "bad OSA_ARCHIVE_MIN_FREE_GB: $min_free"
now_hm="${OSA_ARCHIVE_NOW:-$(TZ=America/New_York date +%H:%M)}"
[[ "$now_hm" =~ ^[0-2][0-9]:[0-5][0-9]$ ]] || die "bad OSA_ARCHIVE_NOW: $now_hm"

# ---- retention.json (replay_retention/1) ----
ret="$arc/retention.json"
R_CLOSE=20:10 R_SPACING=30 R_T1=30 R_T2=252 R_CAP=150 R_PROTECT=20 R_EXTRA="" 
R_EVENTS="placed replaced cancel_requested stop_level exit_mode exit_trail plan_exit flattened ext_stop entry_expired entry_broken virtual_edge_fill session_end_fill overnight_carry macro_cancel low_bounce"
if [ -f "$ret" ]; then
  jq -e 'type == "object" and .schema == "replay_retention/1"
    and ((keys - ["schema","close_after","spacing_min","tier1_trading_days","tier2_trading_days","cap_gb","protect_trading_days","extra_cores","decision_events","note"]) | length == 0)
    and ((.close_after // "20:10") | type == "string" and test("^[0-2][0-9]:[0-5][0-9]$"))
    and ((.spacing_min // 30) | type == "number" and . >= 1 and . <= 390 and . == floor)
    and ((.tier1_trading_days // 30) | type == "number" and . >= 1 and . <= 5000 and . == floor)
    and ((.tier2_trading_days // 252) | type == "number" and . >= 1 and . <= 5000 and . == floor)
    and ((.cap_gb // 150) | type == "number" and . >= 1 and . <= 100000 and . == floor)
    and ((.protect_trading_days // 20) | type == "number" and . >= 0 and . <= 5000 and . == floor)
    and ((.extra_cores // []) | type == "array" and all(type == "string" and test("^[A-Za-z0-9_]+$")))
    and ((.decision_events // []) | type == "array" and all(type == "string" and test("^[a-z0-9_]+$")))' "$ret" >/dev/null 2>&1 ||
    die "refused: $ret is not a valid replay_retention/1 file (keys, kinds, ranges)"
  R_CLOSE="$(jq -r '.close_after // "20:10"' "$ret")"; R_SPACING="$(jq -r '.spacing_min // 30' "$ret")"
  R_T1="$(jq -r '.tier1_trading_days // 30' "$ret")"; R_T2="$(jq -r '.tier2_trading_days // 252' "$ret")"
  R_CAP="$(jq -r '.cap_gb // 150' "$ret")"; R_PROTECT="$(jq -r '.protect_trading_days // 20' "$ret")"
  R_EXTRA="$(jq -r '(.extra_cores // []) | join(" ")' "$ret")"
  if [ "$(jq '(.decision_events // []) | length' "$ret")" -gt 0 ]; then R_EVENTS="$(jq -r '.decision_events | join(" ")' "$ret")"; fi
  [ "$R_T2" -ge "$R_T1" ] || die "refused: tier2_trading_days < tier1_trading_days in $ret"
fi
# the old OSA cores a osa_prod core ports (osa_core of the repo's core files), plus production and extra_cores. A core
# kept disabled (enabled false, e.g. ai_alt until the owner turns it on) ports its osa_core all the same: its
# sets are kept like any ported core's (OFF_PORTS names them so trim says why)
MAPPED=" production $R_EXTRA "; ON_PORTS=" "; OFF_PORTS=" "
for f in "$(cd "$(dirname "$0")/../.." && pwd)"/cores/*/core.json; do   # the shared cores/ at the repository root
  c="$(jq -r '.osa_core // empty' "$f" 2>/dev/null)"; [ -n "$c" ] || continue
  MAPPED="$MAPPED$c "
  if [ "$(jq -r 'if .enabled == false then "off" else "on" end' "$f" 2>/dev/null)" = off ]; then
    OFF_PORTS="$OFF_PORTS$c=$(basename "$(dirname "$f")") "
  else ON_PORTS="$ON_PORTS$c "; fi
done
mapped() { case "$MAPPED" in *" $1 "*) return 0 ;; esac; case "$1" in v2|v2_*) return 0 ;; esac; return 1; }
# off_port OSA_CORE: the disabled osa_prod core that ports it, when no enabled one does ("" otherwise)
off_port() {
  case "$ON_PORTS$R_EXTRA " in *" $1 "*) return ;; esac
  local w; for w in $OFF_PORTS; do [ "${w%%=*}" = "$1" ] && { echo "${w#*=}"; return; }; done
}

bad=0
say() { echo "$cmd: $*"; }
fail() { echo "$cmd: $*" >&2; bad=1; }

if [ $dry -eq 0 ] && [ "$cmd" != status ]; then
  exec 9>"$arc/.lock"
  if ! flock -n 9; then
    if [ "$wait_lock" -eq 0 ] && [ "$cmd" = runs ]; then
      echo "osa_replay_archive: runs: skipped, another archive run holds $arc/.lock (the next pass copies the rest)"
      exit 0
    fi
    [ "$wait_lock" -gt 0 ] || die "another archive run holds $arc/.lock"
    echo "osa_replay_archive: another archive run holds $arc/.lock: waiting up to ${wait_lock} s"
    flock -w "$wait_lock" 9 || die "another archive run still holds $arc/.lock after ${wait_lock} s"
  fi
  free_gb=$(( $(df -Pk -- "$arc" | awk 'NR==2 {print $4}') / 1048576 ))
  if [ "$free_gb" -lt "$min_free" ]; then
    touch "$arc/PAUSED_LOW_DISK"
    echo "osa_replay_archive: PAUSED: ${free_gb}G free < ${min_free}G (nothing written)" >&2
    exit 1
  fi
  rm -f -- "$arc/PAUSED_LOW_DISK"
fi

# ---- run_cleanup.json (run_cleanup/1): nothing of osa_prod's run folders is given up unless it says so ----
C_RUNS=false C_DAYS=false
clean="${prod_root:+$prod_root/etc/run_cleanup.json}"
if [ -n "$clean" ] && [ -e "$clean" ]; then
  if jq -e 'type == "object" and .schema == "run_cleanup/1"
      and ((keys - ["schema","remove_copied_runs","remove_checked_days","note"]) | length == 0)
      and ((.remove_copied_runs // false) | type == "boolean") and ((.remove_checked_days // false) | type == "boolean")' "$clean" >/dev/null 2>&1; then
    C_RUNS="$(jq -r '.remove_copied_runs // false' "$clean")"; C_DAYS="$(jq -r '.remove_checked_days // false' "$clean")"
  else fail "$clean is not a valid run_cleanup/1 file: nothing is cleaned up"; fi
fi

LEDGERS="trading/webull"   # no-feeds-ok: the old OSA's ledger folder (a file read, not an API)
daydir() { local d="${1//-/}"; echo "$arc/${d:0:4}/${d:4:2}/${d:6:2}"; }   # YYYYMMDD or YYYY-MM-DD
sha_of() { sha256sum -- "$1" | cut -d' ' -f1; }
# manifest DAYDIR FILE SRC_SHA SRC_REL
manifest() {
  local dd="$1" f="$2"
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(sha_of "$f")" "$(stat -c %s -- "$f")" "${f#$arc/}" "$3" "$4" "$stamp_now" "$commit" >>"$dd/MANIFEST.tsv"
}
# true when the day's manifest already records this source content for this source path
known() { [ -f "$1/MANIFEST.tsv" ] && awk -F'\t' -v s="$2" -v p="$3" '$4 == s && $5 == p {f = 1} END {exit !f}' "$1/MANIFEST.tsv"; }
# true when the day's manifest has a line for this archived file
known_pack() { [ -f "$1/MANIFEST.tsv" ] && awk -F'\t' -v p="${2#$arc/}" '$3 == p {f = 1} END {exit !f}' "$1/MANIFEST.tsv"; }
# put_file DAY SRC_FILE SRC_REL DEST_NOEXT EXT MODE(zst|copy): a new dated copy when the content is new
put_file() {
  local day="$1" src="$2" rel="$3" dest="$4" ext="$5" mode="$6" dd s out
  dd="$(daydir "$day")"
  s="$(sha_of "$src")" || { fail "cannot read $src"; return; }
  known "$dd" "$s" "$rel" && return
  if [ "$mode" = copy ] && [ ! -e "$dd/$dest.$ext" ]; then out="$dd/$dest.$ext"; else out="$dd/$dest.$stamp_now.$ext"; fi
  if [ $dry -eq 1 ]; then say "would archive $rel -> ${out#$arc/}"; return; fi
  mkdir -p "$(dirname "$out")" || { fail "cannot create $(dirname "$out")"; return; }
  [ ! -e "$out" ] || { fail "$out exists: not overwritten"; return; }
  if [ "$mode" = zst ]; then nice -n 10 zstd -q -10 -T2 -o "$out.partial" -- "$src"
  else cp -- "$src" "$out.partial"; fi || { rm -f -- "$out.partial"; fail "cannot write $out"; return; }
  if [ "$mode" = zst ] && [ "$(zstd -dc -- "$out.partial" | sha256sum | cut -d' ' -f1)" != "$s" ]; then
    rm -f -- "$out.partial"; fail "read-back differs: $rel"; return
  fi
  mv -- "$out.partial" "$out" && chmod a-w -- "$out" && manifest "$dd" "$out" "$s" "$rel" && say "archived $rel -> ${out#$arc/}"
}
is_day() { [[ "$1" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; }
in_range() { { [ -z "$from" ] || [[ ! "$1" < "$from" ]]; } && { [ -z "$to" ] || [[ ! "$1" > "$to" ]]; }; }

# ---- runs ----
copy_expected() {   # ARCHIVE_DIR STAMP DEST: the old OSA's archived lists of the run (none yet: nothing copied)
  local x
  for x in "$1"/*_"$2".csv; do
    [ -f "$x" ] || continue
    mkdir -p "$3" && cp -- "$x" "$3/" || return 1
  done
  return 0
}
# the first stamp that is osa_prod's in the old OSA's driver folder: the takeover's time, while osa_prod owns the feeds; else empty
osa_from() {
  [ -n "$prod_root" ] && [ -f "$prod_root/etc/feeds_owner.json" ] || return 0
  python3 - "$prod_root/etc/feeds_owner.json" <<'PY' 2>/dev/null
import json, re, sys
o = json.load(open(sys.argv[1]))
m = re.search(r"takeover (\d{8}_\d{6})", str(o.get("note", "")))
if o.get("owner") == "osa" and m: print(m.group(1))
PY
}
# true when every file of a run folder is in its archive copy with the same content (no file, or a link: false)
same_copy() {   # RUN_FOLDER ARCHIVE_COPY
  [ -f "$2/.done" ] && [ -z "$(find "$1" -type l -print -quit)" ] || return 1
  (cd "$1" && find . -type f ! -path ./.archived -print0 | xargs -0 -r nice -n 10 sha256sum) 2>/dev/null |
    (cd "$2" && nice -n 10 sha256sum --status --strict -c -) 2>/dev/null
}
# the driver folders to archive, one "OWNER|CORE|FOLDER" line each (OWNER osa or osa_prod, CORE the archive's name)
run_sources() {
  local srcs=() d e who dir root rel core
  for d in "$osa"/var/osa_sip_run_cpp/driver "$osa"/cores/*/var/osa_sip_run_cpp/driver; do [ -d "$d" ] && srcs+=("osa|$d"); done
  if [ -n "$prod_root" ]; then
    for d in "$prod_root"/var/osa_sip_run_cpp/driver "$prod_root"/cores/*/var/osa_sip_run_cpp/driver; do [ -d "$d" ] && srcs+=("v2|$d"); done
  fi
  for e in "${srcs[@]}"; do
    who="${e%%|*}"; dir="${e#*|}"
    [ "$who" = osa ] && root="$osa" || root="$prod_root"
    rel="${dir#$root/}"
    case "$rel" in cores/*) core="${rel#cores/}"; core="${core%%/*}" ;; *) core=production ;; esac
    [ "$who" = v2 ] && { [ "$core" = production ] && core=v2 || core="v2_$core"; }
    mapped "$core" && echo "$who|$core|$dir"
  done
}
# may the gather remove this run once its copy is safe: osa_prod's own folder always, osa_prod's runs in the old OSA's folder only with
# "remove_copied_runs" on, the old OSA's own runs never
may_mark() {   # OWNER FOLDER STAMP FIRST_V2_STAMP
  [ "$1" = v2 ] && return 0
  [ "$C_RUNS" = true ] && [ "$2" = "$osa/var/osa_sip_run_cpp/driver" ] && [ -n "$4" ] && [[ ! "$3" < "$4" ]]
}
# A465: after the trim (and before the pack): .archived for each run of DAY whose copy the trim kept and that still has
# the same content; a run without one loses a mark it may have, so the gather keeps it
mark_kept() {   # YYYYMMDD
  local who core dir s st from_osa
  from_osa="$(osa_from)"
  while IFS='|' read -r who core dir; do
    for s in "$dir/$1"_*; do
      [ -d "$s" ] && [ ! -L "$s" ] || continue
      st="$(basename "$s")"
      [[ "$st" =~ ^[0-9]{8}_[0-9]{6}$ ]] && may_mark "$who" "$dir" "$st" "$from_osa" || continue
      if same_copy "$s" "$arc/sip_run_inputs/$1/$core/$st"; then : >"$s/.archived"; else rm -f -- "$s/.archived"; fi
    done
  done < <(run_sources)
}
do_runs() {
  local who core dir s st day out days_touched=()
  while IFS='|' read -r who core dir; do
    for s in "$dir"/2*; do
      [ -d "$s" ] && [ ! -L "$s" ] || continue
      st="$(basename "$s")"
      [[ "$st" =~ ^[0-9]{8}_[0-9]{6}$ ]] || continue
      day="${st:0:8}"; out="$arc/sip_run_inputs/$day/$core/$st"
      # a trimmed or packed day takes no more sets (a trimmed set must not come back from a source that still has it)
      if [ -f "$out/.done" ] || [ -e "$arc/sip_run_inputs/$day/.trimmed" ] || [ -d "$(daydir "$day")/sip_run_inputs" ]; then
        continue
      fi
      [ -z "$(find "$s" -type f -newermt "-$min_age minutes" -print -quit 2>/dev/null)" ] || continue
      if [ $dry -eq 1 ]; then say "would copy $core $st"; continue; fi
      mkdir -p "$out" &&
        nice -n 10 rsync -a --no-links --exclude=.archived -- "$s/" "$out/" &&
        copy_expected "${dir%/var/osa_sip_run_cpp/driver}/screeners/sip/reports/archive" "$st" "$out/expected" &&
        (cd "$out" && find . -type f ! -name .done ! -name SHA256SUMS -print0 | sort -z | xargs -0 -r sha256sum >SHA256SUMS) &&
        date -Is >"$out/.done" || { fail "cannot copy $s"; continue; }
      say "copied $core $st"
      days_touched+=("$day")
    done
  done < <(run_sources)
  if [ $dry -eq 0 ]; then
    for day in $(printf '%s\n' "${days_touched[@]}" | sort -u); do
      nice -n 10 hardlink -c -q "$arc/sip_run_inputs/$day" >/dev/null 2>&1 || true
      find "$arc/sip_run_inputs/$day" -type f -perm /222 -exec chmod a-w {} + 2>/dev/null
    done
  fi
}

# ---- trim / pack / cap ----
log() { echo "$(date -Is) $*" >>"$arc/copy.log"; }
closed() { local t8="${today//-/}"; [[ "$1" < "$t8" ]] || { [ "$1" = "$t8" ] && [[ ! "$now_hm" < "$R_CLOSE" ]]; }; }
# remove an archive path (only under $arc/sip_run_inputs, $arc/<YYYY>/ or $arc/.work)
arm() {
  local p="${1:?}" r
  r="$(realpath -m -- "$p")"
  case "$r" in "$arc"/sip_run_inputs/?*|"$arc"/2[0-9][0-9][0-9]/?*|"$arc"/.work/?*) ;; *) echo "refused removal outside the archive: $p" >&2; return 1 ;; esac
  chmod -R u+w -- "$r" 2>/dev/null
  rm -rf --one-file-system -- "${r:?}"
}
# weekdays after day $1 (YYYYMMDD) up to and including $2 (YYYY-MM-DD)
bdays() {
  local a b n w r i dow d
  a=$(( $(date -ud "${1:0:4}-${1:4:2}-${1:6:2}" +%s) / 86400 )); b=$(( $(date -ud "$2" +%s) / 86400 ))
  n=$((b - a)); [ $n -gt 0 ] || { echo 0; return; }
  dow=$(date -ud "${1:0:4}-${1:4:2}-${1:6:2}" +%u)
  w=$(( n / 7 * 5 )); r=$(( n % 7 ))
  for ((i = 1; i <= r; i++)); do d=$(( (dow - 1 + i) % 7 + 1 )); [ $d -le 5 ] && w=$((w + 1)); done
  echo $w
}
tier_of() { local a; a=$(bdays "$1" "$today"); if [ "$a" -le "$R_T1" ]; then echo 1; elif [ "$a" -le "$R_T2" ]; then echo 2; else echo 3; fi; }
day_of_dir() { echo "${1%/sip_run_inputs}" | sed -E 's|.*/([0-9]{4})/([0-9]{2})/([0-9]{2})$|\1\2\3|'; }
# the core's decision times of a day (HHMMSS, one a line): ledger events in decision_events and AI plan files
decisions() {
  local day="$1" core="$2" dd="${1:0:4}-${1:4:2}-${1:6:2}" root f
  case "$core" in v2|v2_*) return ;; production) root="$osa" ;; *) root="$osa/cores/$core" ;; esac
  for f in "$root"/$LEDGERS/*/"$dd"*.jsonl; do
    [ -f "$f" ] || continue
    jq -r --arg evs "$R_EVENTS" --arg d "$dd" 'select(type == "object" and (.event | type) == "string")
      | select(.event as $e | ($evs | split(" ")) | index($e)) | (.time // "") | select(startswith($d))
      | .[11:19] | gsub(":"; "")' "$f" 2>/dev/null
  done
  for f in "$root"/agent/"$dd"/trade_plan_"$day"_*.json; do [ -f "$f" ] && basename "$f" .json | sed 's/.*_//'; done
}
# keepset TIER STAMPS_FILE DECISIONS_FILE: the stamps to keep (sorted names in, names out)
keepset() {
  awk -v tier="$1" -v sp="$R_SPACING" -v tf="$3" '
    BEGIN { while ((getline l < tf) > 0) if (l ~ /^[0-9][0-9][0-9][0-9][0-9][0-9]$/) t[++m] = l }
    { st[++n] = $0; h[n] = substr($0, 10, 6) }
    END {
      if (n == 0 || tier >= 3) exit
      k[n] = 1
      for (j = 1; j <= m; j++) { i = 0; for (x = 1; x <= n; x++) if (h[x] <= t[j]) i = x; if (i) { k[i] = 1; if (i > 1) k[i - 1] = 1 } }
      if (tier == 1) { last = -1; for (x = 1; x <= n; x++) { b = int((substr(h[x], 1, 2) * 60 + substr(h[x], 3, 2)) / sp); if (b != last) { k[x] = 1; last = b } } }
      for (x = 1; x <= n; x++) if (k[x]) print st[x]
    }' "$2"
}
do_trim() {
  local days=() d day core tier n kept removed before after work why s off
  [ -d "$arc/sip_run_inputs" ] || { say "no sip_run_inputs"; return; }
  if [ -n "$day_arg" ]; then days=("${day_arg//-/}"); else for d in "$arc"/sip_run_inputs/2*; do [ -d "$d" ] && days+=("$(basename "$d")"); done; fi
  work="$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_trim_XXXXXX")" || { fail "no scratch folder"; return; }
  for day in "${days[@]}"; do
    [[ "$day" =~ ^[0-9]{8}$ ]] && [ -d "$arc/sip_run_inputs/$day" ] || { fail "no sip_run_inputs/$day"; continue; }
    closed "$day" || { say "$day is not closed (today $today, now $now_hm, close_after $R_CLOSE): kept whole"; continue; }
    if [ -e "$arc/sip_run_inputs/$day/.trimmed" ]; then [ $dry -eq 1 ] || mark_kept "$day"; continue; fi
    tier=$(tier_of "$day")
    before=$(du -s --block-size=1M -- "$arc/sip_run_inputs/$day" | cut -f1)
    local keepdirs=() tot=0 rem=0
    for d in "$arc/sip_run_inputs/$day"/*/; do
      core="$(basename "$d")"
      ls -1 "$d" | grep -E '^[0-9]{8}_[0-9]{6}$' | sort >"$work/stamps"
      n=$(wc -l <"$work/stamps"); tot=$((tot + n))
      : >"$work/dec"
      if ! mapped "$core"; then : >"$work/keep"; why="no osa_prod core ports $core"
      else
        decisions "$day" "$core" | sort -u >"$work/dec"
        keepset "$tier" "$work/stamps" "$work/dec" >"$work/keep"; why="tier $tier"
        off="$(off_port "$core")"; [ -n "$off" ] && why="$why, ported by the disabled core $off"
        if [ $dry -eq 0 ] && [ -s "$work/dec" ] && [ "$tier" -lt 3 ]; then
          mkdir -p "$(daydir "$day")/sip_run_inputs" &&
            { [ -e "$(daydir "$day")/sip_run_inputs/$core.decisions.txt" ] || cp -- "$work/dec" "$(daydir "$day")/sip_run_inputs/$core.decisions.txt"; } &&
            chmod a-w -- "$(daydir "$day")/sip_run_inputs/$core.decisions.txt"
        fi
      fi
      kept=$(wc -l <"$work/keep"); removed=$((n - kept)); rem=$((rem + removed))
      while IFS= read -r s; do keepdirs+=("$d$s"); done <"$work/keep"
      say "$day $core: $n sets, keep $kept, remove $removed ($why; $(wc -l <"$work/dec") decision times)"
      while IFS= read -r s; do
        if [ $dry -eq 1 ]; then echo "  would remove $day/$core/$s"; continue; fi
        arm "$d$s" && log "trim removed sip_run_inputs/$day/$core/$s ($why)" || fail "cannot remove $d$s"
      done < <(comm -23 "$work/stamps" "$work/keep")
    done
    if [ ${#keepdirs[@]} -gt 0 ]; then after=$(du -sc --block-size=1M -- "${keepdirs[@]}" | tail -1 | cut -f1); else after=0; fi
    say "$day: $tot sets -> $((tot - rem)); ${before} MB -> ${after} MB unpacked"
    if [ $dry -eq 0 ]; then
      echo "tier=$tier $(date -Is)" >"$arc/sip_run_inputs/$day/.trimmed" && mark_kept "$day" || fail "cannot close the trim of $day"
    fi
  done
  rm -rf -- "${work:?}"
}
# packone SRC_PARENT CORE TARGET: tar.zst of SRC_PARENT/CORE, read back; echoes the file count
packone() {
  local n m
  n=$(find "$1/$2" -type f | wc -l)
  nice -n 10 tar -C "$1" --sort=name -cf - "$2" | nice -n 10 zstd -q -19 --long=27 -T2 -o "$3.partial" || { rm -f -- "$3.partial"; return 1; }
  m=$(zstd -dc --long=27 -- "$3.partial" | tar -tf - | grep -vc '/$')
  [ "$n" = "$m" ] || { rm -f -- "$3.partial"; echo "pack of $2 holds $m files, the source $n" >&2; return 1; }
  mv -- "$3.partial" "$3" && chmod a-w -- "$3" && echo "$n"
}
do_pack() {
  local days=() d day dd core tier tgt n ok sums hold
  [ -d "$arc/sip_run_inputs" ] || { say "no sip_run_inputs"; return; }
  if [ -n "$day_arg" ]; then days=("${day_arg//-/}"); else for d in "$arc"/sip_run_inputs/2*; do [ -d "$d" ] && days+=("$(basename "$d")"); done; fi
  for day in "${days[@]}"; do
    [ -d "$arc/sip_run_inputs/$day" ] || { fail "no sip_run_inputs/$day"; continue; }
    closed "$day" || { say "$day is not closed: not packed"; continue; }
    [ -f "$arc/sip_run_inputs/$day/.trimmed" ] || { say "$day is not trimmed yet: not packed"; continue; }
    tier="$(sed -n 's/^tier=\([0-9]\).*/\1/p' "$arc/sip_run_inputs/$day/.trimmed")"; tier="${tier:-1}"
    dd="$(daydir "$day")/sip_run_inputs"; ok=1; hold=0
    while IFS= read -r -d '' sums; do
      (cd "$(dirname "$sums")" && sha256sum --quiet -c SHA256SUMS) || { fail "checksum failed: ${sums#$arc/}"; ok=0; }
    done < <(find "$arc/sip_run_inputs/$day" -name SHA256SUMS -print0)
    [ $ok -eq 1 ] || continue
    for d in "$arc/sip_run_inputs/$day"/*/; do
      core="$(basename "$d")"
      [ -n "$(ls -A "$d")" ] || continue
      tgt="$dd/$core.t$tier.tar.zst"
      if [ -e "$tgt" ]; then   # a run stopped between this pack and the day's removal
        n=$(find "$arc/sip_run_inputs/$day/$core" -type f | wc -l)
        if [ "$n" = "$(zstd -dc --long=27 -- "$tgt" 2>/dev/null | tar -tf - 2>/dev/null | grep -vc '/$')" ] &&
          zstd -dc --long=27 -- "$tgt" 2>/dev/null | tar -C "$arc/sip_run_inputs/$day" --compare -f - >/dev/null 2>&1; then
          say "$day/$core is packed already: $n files, all as in the day"
          [ "$C_DAYS" = true ] || { say "$day stays unpacked beside its pack (remove_checked_days is off)"; hold=1; continue; }
          known_pack "$(daydir "$day")" "$tgt" || { [ $dry -eq 1 ] || manifest "$(daydir "$day")" "$tgt" "files=$n tier=$tier" "sip_run_inputs/$day/$core"; }
          continue
        fi
        if [ $dry -eq 1 ]; then say "would pack $day/$core again (${tgt#$arc/} does not hold the day's files)"; continue; fi
        [ "$C_DAYS" = true ] || { fail "$tgt exists and does not hold the day's files: $day/$core not packed"; ok=0; continue; }
        mv -- "$tgt" "$tgt.old_$stamp_now" && log "pack kept ${tgt#$arc/} aside as .old_$stamp_now (not the day's files)" ||
          { fail "cannot move $tgt aside"; ok=0; continue; }
      fi
      if [ $dry -eq 1 ]; then say "would pack $day/$core -> ${tgt#$arc/}"; continue; fi
      mkdir -p "$dd" || { fail "cannot create $dd"; ok=0; continue; }
      n=$(packone "$arc/sip_run_inputs/$day" "$core" "$tgt") || { fail "cannot pack $day/$core"; ok=0; continue; }
      manifest "$(daydir "$day")" "$tgt" "files=$n tier=$tier" "sip_run_inputs/$day/$core"
      say "packed $day/$core: $n files, $(stat -c %s -- "$tgt") bytes"
    done
    if [ $dry -eq 0 ] && [ $ok -eq 1 ] && [ $hold -eq 0 ]; then
      arm "$arc/sip_run_inputs/$day" && log "pack removed unpacked sip_run_inputs/$day (packed and read back)" ||
        fail "cannot remove sip_run_inputs/$day"
    fi
  done
}
# what the cleanup would do, folder by folder; writes nothing
do_cleanup_list() {
  local dir="$osa/var/osa_sip_run_cpp/driver" from_osa s st day out why all=() i n b nr=0 br=0 nk=0 tgt
  from_osa="$(osa_from)"
  echo "settings: ${clean:-none} remove_copied_runs=$C_RUNS remove_checked_days=$C_DAYS"
  echo "run folders: $dir (osa_prod's from ${from_osa:-none: osa_prod does not own the feeds})"
  for s in "$dir"/2*; do [ -d "$s" ] && [[ "$(basename "$s")" =~ ^[0-9]{8}_[0-9]{6}$ ]] && all+=("$s"); done
  n=${#all[@]}
  for ((i = 0; i < n; i++)); do
    s="${all[$i]}"; st="$(basename "$s")"; day="${st:0:8}"; out="$arc/sip_run_inputs/$day/production/$st"
    if [ -z "$from_osa" ] || [[ "$st" < "$from_osa" ]]; then why="old_osa's own"
    elif [ $((i + 20)) -ge $n ]; then why="one of the newest 20"
    elif [ -f "$s/.archived" ]; then why=""; out="kept by the trim"
    elif [ ! -f "$out/.done" ]; then
      if [ -e "$arc/sip_run_inputs/$day/.trimmed" ] || [ -d "$(daydir "$day")/sip_run_inputs" ]; then why="no unpacked copy in the archive (thinned out or packed)"
      else why="not copied yet"; fi
    elif ! same_copy "$s" "$out"; then why="the copy differs"
    elif [ ! -e "$arc/sip_run_inputs/$day/.trimmed" ]; then why="its day is not trimmed yet"
    else why=""; fi
    if [ -n "$why" ]; then echo "keep   $s  ($why)"; nk=$((nk + 1)); continue; fi
    b="$(du -s --block-size=1 -- "$s" | cut -f1)"; nr=$((nr + 1)); br=$((br + b))
    echo "remove $s  $b bytes, copy $out"
  done
  echo "run folders: $nr to remove ($((br / 1048576)) MB), $nk to keep"
  for s in "$arc"/sip_run_inputs/2*; do
    day="$(basename "$s")"
    for tgt in "$(daydir "$day")"/sip_run_inputs/*.t[12].tar.zst; do
      [ -e "$tgt" ] && echo "unpacked day with a pack: $s  (pack $tgt)"
    done
  done
}
# demote DAYDIR/sip_run_inputs/CORE.tN.tar.zst one tier: t1 -> t2 (repack), t2 -> gone
demote() {
  local f="$1" why="$2" day core t w dd n s
  core="$(basename "$f")"; t="${core%.tar.zst}"; t="${t##*.t}"; core="${core%%.t[0-9].tar.zst}"
  dd="$(dirname "$f")"; day="$(day_of_dir "$dd")"
  if [ "$t" -ge 2 ]; then
    if [ $dry -eq 1 ]; then say "would remove ${f#$arc/} ($why: no run-input sets)"; return; fi
    arm "$f" && log "cap removed ${f#$arc/} ($why)" && say "removed ${f#$arc/}"
    return
  fi
  if [ $dry -eq 1 ]; then say "would repack ${f#$arc/} -> $core.t2.tar.zst ($why)"; return; fi
  w="$arc/.work/$day.$core"; [ ! -e "$w" ] || arm "$w"; mkdir -p "$w" || { fail "cannot create $w"; return; }
  zstd -dc --long=27 -- "$f" | tar -C "$w" -xf - || { fail "cannot unpack $f"; arm "$w"; return; }
  ls -1 "$w/$core" | grep -E '^[0-9]{8}_[0-9]{6}$' | sort >"$w/stamps"
  keepset 2 "$w/stamps" "$dd/$core.decisions.txt" >"$w/keep"
  while IFS= read -r s; do arm "$w/$core/$s" && log "cap removed $day/$core/$s ($why: tier 2)"; done < <(comm -23 "$w/stamps" "$w/keep")
  if n=$(packone "$w" "$core" "$dd/$core.t2.tar.zst"); then
    manifest "${dd%/sip_run_inputs}" "$dd/$core.t2.tar.zst" "files=$n tier=2" "${f#$arc/}"
    arm "$f" && log "cap removed ${f#$arc/} (repacked as $core.t2.tar.zst)"
    say "repacked ${f#$arc/} -> $core.t2.tar.zst ($n files)"
  else fail "cannot repack $f"; fi
  arm "$w"
}
packed_days() { find "$arc" -mindepth 4 -maxdepth 4 -type d -name sip_run_inputs -path "$arc/2*" | sort; }
do_cap() {
  local dd day t f size cap_b msg
  while IFS= read -r dd; do          # the tiers by age
    day="$(day_of_dir "$dd")"; t=$(tier_of "$day")
    for f in "$dd"/*.t1.tar.zst; do [ -f "$f" ] && [ "$t" -ge 2 ] && demote "$f" "age tier $t"; done
    for f in "$dd"/*.t2.tar.zst; do [ -f "$f" ] && [ "$t" -ge 3 ] && demote "$f" "age tier 3"; done
  done < <(packed_days)
  cap_b=$((R_CAP * 1073741824))     # the hard cap
  size=$(du -sb -- "$(dirname "$arc")" 2>/dev/null | cut -f1); size="${size:-0}"
  if [ "$size" -le "$cap_b" ]; then [ $dry -eq 1 ] || rm -f -- "$arc/CAP_HIT"; say "size $((size / 1048576)) MB within the cap (${R_CAP} GB)"; return; fi
  msg="archive $((size / 1048576)) MB over the cap (${R_CAP} GB): thinning the oldest days (never the last $R_PROTECT trading days)"
  say "$msg"
  [ $dry -eq 1 ] || { echo "$(date -Is) $msg" >>"$arc/CAP_HIT"; log "CAP_HIT $msg"; }
  while IFS= read -r dd; do
    day="$(day_of_dir "$dd")"
    [ "$(bdays "$day" "$today")" -gt "$R_PROTECT" ] || break
    for f in "$dd"/*.t1.tar.zst "$dd"/*.t2.tar.zst; do [ -f "$f" ] && demote "$f" "cap"; done
    [ $dry -eq 1 ] && continue
    size=$(du -sb -- "$(dirname "$arc")" | cut -f1)
    [ "$size" -gt "$cap_b" ] || { say "under the cap: $((size / 1048576)) MB"; return; }
  done < <(packed_days)
  [ $dry -eq 1 ] || { log "CAP_HIT still over the cap after one pass: $((size / 1048576)) MB"; echo "$(date -Is) still over" >>"$arc/CAP_HIT"; }
}

# ---- news ----
split_log() {   # FILE TMPDIR: one file per UTC day of the line's event time
  # the event's own time: seen / checked / time / rated first, else the first ISO time in the line
  gawk -v out="$2" '{
    d = "undated"
    if (match($0, /"(seen|checked|time|rated)": ?"([0-9]{4}-[0-9]{2}-[0-9]{2})T/, m)) d = m[2]
    else if (match($0, /": ?"([0-9]{4}-[0-9]{2}-[0-9]{2})T[0-9]/, m)) d = m[1]
    print > (out "/" d); }' "$1"
}
do_news() {
  local d day tmp
  if [ -d "$osa/db/news/store" ]; then
    for d in "$osa"/db/news/store/*/; do
      day="$(basename "$d")"; is_day "$day" && in_range "$day" || continue
      [ -f "$d/news.jsonl" ] && put_file "$day" "$d/news.jsonl" "db/news/store/$day/news.jsonl" news/store jsonl.zst zst
    done
  fi
  if [ -d "$osa/db/news/archive" ]; then
    for d in "$osa"/db/news/archive/*.news.jsonl.gz; do
      [ -f "$d" ] || continue
      day="$(basename "$d" .news.jsonl.gz)"; is_day "$day" && in_range "$day" || continue
      put_file "$day" "$d" "db/news/archive/$day.news.jsonl.gz" news/archive news.jsonl.gz copy
    done
  fi
  if [ -d "$osa/db/news/calendar" ]; then
    for d in "$osa"/db/news/calendar/*/; do
      day="$(basename "$d")"; is_day "$day" && in_range "$day" && [[ ! "$day" > "$today" ]] || continue
      [ -f "$d/calendar.jsonl" ] && put_file "$day" "$d/calendar.jsonl" "db/news/calendar/$day/calendar.jsonl" calendar/calendar jsonl copy
    done
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_news_XXXXXX")" || { fail "no scratch folder"; return; }
  local lf name
  for lf in news/hot/events.jsonl:hot_events news/bus/events.jsonl:bus_events news/hot/pm_triggers.jsonl:pm_triggers; do
    name="${lf#*:}"; lf="${lf%%:*}"
    [ -f "$osa/$lf" ] || continue
    mkdir -p "$tmp/$name" && split_log "$osa/$lf" "$tmp/$name" || { fail "cannot split $lf"; continue; }
    for d in "$tmp/$name"/*; do
      day="$(basename "$d")"
      if [ "$day" = undated ]; then say "$lf: $(wc -l <"$d") lines with no time field (not archived)"; continue; fi
      in_range "$day" || continue
      put_file "$day" "$d" "$lf@$day" "news/$name" jsonl.zst zst
    done
  done
  rm -rf -- "$tmp"
}

# ---- bars ----
do_bars() {
  local name dir d day tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_bars_XXXXXX")" || { fail "no scratch folder"; return; }
  local ooa="${OSA_OOA_DATA:-${HOME:-/nonexistent}/ooa_data}"
  for name in var/osa_sip/cache/bars1m var/osa_sip/cache/mtf var/osa_sip/cache/htf market/feed ooa:feed/options/activity; do
    dir="$osa/$name"
    case "$name" in ooa:*) name="${name#ooa:}"; dir="$ooa/$name" ;; esac
    [ -d "$dir" ] || continue
    for d in "$dir"/*/; do
      day="$(basename "$d")"; is_day "$day" || continue
      [ -n "$day_arg" ] && [ "$day" != "$day_arg" ] && continue
      [[ "$day" < "$today" ]] || continue
      nice -n 10 tar -C "$dir" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$tmp/x.tar" "$day" ||
        { fail "cannot read $name/$day"; continue; }
      put_file "$day" "$tmp/x.tar" "$name/$day" "bars/$(basename "$name")" tar.zst zst
      rm -f -- "$tmp/x.tar"
    done
  done
  rm -rf -- "$tmp"
}

# ---- hold: the TAM / FAM inputs the old OSA overwrites at every run (taken at each `runs` pass, a copy when changed) ----
do_hold() {
  local m f rel tmp
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_hold_XXXXXX")" || { fail "no scratch folder"; return; }
  for m in tam fam; do
    for rel in "screeners/$m/reports/${m}_plans.json" "screeners/$m/reports/${m}_summary.json" \
               "var/internal/screeners/$m/reports/${m}_rows.json" "var/osa_hold/$m/bars_latest.json"; do
      f="$osa/$rel"; [ -f "$f" ] || continue
      cp -- "$f" "$tmp/x" 2>/dev/null || { fail "cannot read $rel"; continue; }   # a stable copy (the writer may replace it)
      put_file "$today" "$tmp/x" "$rel" "hold/$m/$(basename "$rel" .json)" json.zst zst
    done
  done
  for rel in all_stocks/summary_reports/all_stocks_summary.csv news/hot/hot_list.json market/inputs/inputs.json; do
    f="$osa/$rel"; [ -f "$f" ] || continue
    cp -- "$f" "$tmp/x" 2>/dev/null && put_file "$today" "$tmp/x" "$rel" "hold/$(basename "$rel" | sed 's/\.[a-z]*$//')" "${rel##*.}.zst" zst
  done
  if [ -d "$osa/var/osa_fam/fundamentals" ]; then
    nice -n 10 tar -C "$osa/var/osa_fam" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$tmp/x.tar" fundamentals 2>/dev/null &&
      put_file "$today" "$tmp/x.tar" "var/osa_fam/fundamentals" hold/fam/fundamentals tar.zst zst
  fi
  rm -rf -- "${tmp:?}"
}

# ---- ledgers: each ported core's trade ledgers and AI plan files of a closed day ----
do_ledgers() {
  local day core root tmp rel files
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/osa_replay_led_XXXXXX")" || { fail "no scratch folder"; return; }
  for core in $MAPPED; do
    [ "$core" = production ] && root="$osa" || root="$osa/cores/$core"
    [ -d "$root/$LEDGERS" ] || continue
    for day in $(ls -1 "$root"/$LEDGERS/*/ 2>/dev/null | sed -nE 's/^([0-9]{4}-[0-9]{2}-[0-9]{2}).*\.jsonl$/\1/p' | sort -u); do
      [ -n "$day_arg" ] && [ "$day" != "$day_arg" ] && continue
      in_range "$day" && [[ "$day" < "$today" ]] || continue
      files=()
      for rel in "$root"/$LEDGERS/*/"$day"*.jsonl; do [ -f "$rel" ] && files+=("${rel#$root/}"); done
      [ -d "$root/agent/$day" ] && files+=("agent/$day")
      [ ${#files[@]} -gt 0 ] || continue
      nice -n 10 tar -C "$root" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$tmp/x.tar" "${files[@]}" ||
        { fail "cannot read the ledgers of $core $day"; continue; }
      put_file "$day" "$tmp/x.tar" "ledgers:$core/$day" "ledgers/$core" tar.zst zst
      rm -f -- "$tmp/x.tar"
    done
  done
  # osa_prod's own core days (journal, decisions, inputs.jsonl: every minute's bars, plan rows, AI replies, config changes)
  # and each AI core's memory folder (its notes / setups versions) as it stood that night
  if [ -n "$prod_root" ]; then
    local cdir
    for cdir in "$prod_root"/cores/*/ "$prod_root"/archive/cores/*/; do
      [ -d "$cdir" ] || continue
      core="$(basename "$cdir")"
      for d in "$cdir"20*/; do
        day="$(basename "$d")"; is_day "$day" || continue
        [ -n "$day_arg" ] && [ "$day" != "$day_arg" ] && continue
        in_range "$day" && [[ "$day" < "$today" ]] || continue
        nice -n 10 tar -C "$cdir" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$tmp/x.tar" "$day" ||
          { fail "cannot read osa_prod core $core $day"; continue; }
        put_file "$day" "$tmp/x.tar" "v2:cores/$core/$day" "v2_days/$core" tar.zst zst
        rm -f -- "$tmp/x.tar"
      done
      if [ -d "$cdir/memory" ] && [ -z "$day_arg" ]; then
        nice -n 10 tar -C "$cdir" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -cf "$tmp/x.tar" memory &&
          put_file "$today" "$tmp/x.tar" "v2:cores/$core/memory" "v2_memory/$core" tar.zst zst
        rm -f -- "$tmp/x.tar"
      fi
    done
  fi
  rm -rf -- "${tmp:?}"
}

case "$cmd" in
  runs) do_runs; do_hold ;;
  ledgers) do_ledgers ;;
  trim) do_trim ;;
  pack) do_pack ;;
  cap) do_cap ;;
  news) do_news ;;
  bars) do_bars ;;
  nightly)
    [ -n "$from" ] || from="$(date -d "$today - 10 days" +%F)"
    do_news; do_bars; do_ledgers; do_trim; do_pack; do_cap ;;
  cleanup-list) do_cleanup_list ;;
  status)
    echo "archive: $arc"
    [ -e "$arc/PAUSED_LOW_DISK" ] && echo "PAUSED_LOW_DISK"
    [ -e "$arc/CAP_HIT" ] && echo "CAP_HIT: $(tail -1 "$arc/CAP_HIT")"
    echo "ported cores:$MAPPED"
    if [ -d "$arc/sip_run_inputs" ]; then
      for d in "$arc"/sip_run_inputs/2*; do
        [ -d "$d" ] && echo "unpacked $(basename "$d"): $(find "$d" -name .done | wc -l) stamps, $(du -s --block-size=1M -- "$d" | cut -f1) MB"
      done
    fi
    echo "packed core-days: $(find "$arc" -path "$arc/2*" -name '*.t[12].tar.zst' | wc -l); manifests: $(find "$arc" -name MANIFEST.tsv | wc -l)"
    du -sh -- "$arc" 2>/dev/null ;;
esac
exit $bad
