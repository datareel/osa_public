#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_maint.sh: the one housekeeping script of osa_prod (replaces the old OSA's osa_archive.sh, osa_log_rotate.sh and
# osa_data_archive.sh). It works ONLY inside $OSA_PROD_DATA and never deletes anything unless asked with --purge.
#
#   osa_maint.sh rotate  [--dry-run]              logs/**/*.log (not empty) -> logs/old/**/<name>.log.<today>.gz,
#                                                    then the log is emptied in place (writers keep their open file)
#   osa_maint.sh archive [--days N] [--dry-run]   moves into archive/ what is older than N days (default 30):
#                                                    cores/<core>/<YYYY-MM-DD>/ and logs/old/**/*.<YYYY-MM-DD>.gz
#   osa_maint.sh purge   [--days N] [--purge]     lists archive/ items older than N days (default 180); deletes
#                                                    them only with --purge
#   osa_maint.sh backup  [--days N] [--purge] [--dry-run]
#                                                    the memory stores -> backup/memory/<today>/: each OODB folder
#                                                    memory/*.oodb through `osa memory backup` (a consistent copy
#                                                    under the database's shared lock), memory/*.jsonl and
#                                                    store.json under a shared flock. One backup a day (a second run
#                                                    the same day keeps the first). Retention (A30), the rule of
#                                                    `osa memory backup --prune`: every dated folder at most N days
#                                                    old (default 30) stays, and the last backup of each calendar
#                                                    month (its month-end copy) stays for good; the others are
#                                                    listed, and deleted only with --purge. OSA_PROGRAM names the
#                                                    osa program (default: osa_prod/cpp/bin/osa).
#                                                    A426: and the settings -> backup/settings/<today>.tgz: etc/*.json,
#                                                    the core presets, the registry, every core.json. Small, so every
#                                                    day's copy stays; *.env files are never in it.
#
# Ages come from the date in the name (a day folder, a rotated log), never from file times, so a run is the same
# on every node. "today" is the US Eastern date (OSA_MAINT_TODAY=YYYY-MM-DD overrides it, for tests).
# Safety: $OSA_PROD_DATA must be set, absolute and an existing folder that is not /, $HOME, or an osa_data / ooa_data
# folder; symbolic links are never followed, moved or deleted; every path is checked to be inside the root.
# Exit status: 0 done, 1 something could not be done (reported), 2 refused to run.
set -uo pipefail

die() { echo "osa_maint: $*" >&2; exit 2; }

cmd="${1:-}"
[ -n "$cmd" ] && shift
days="" purge=0 dry=0
while [ $# -gt 0 ]; do
  case "$1" in
    --days) days="${2:-}"; shift 2 || die "--days needs a number" ;;
    --keep) die "--keep is gone: backup keeps N days (--days N, default 30) and every month-end copy (A30)" ;;
    --purge) purge=1; shift ;;
    --dry-run) dry=1; shift ;;
    *) die "unknown word: $1" ;;
  esac
done
case "$cmd" in
  rotate) ;;
  archive) days="${days:-30}" ;;
  purge) days="${days:-180}" ;;
  backup) days="${days:-30}"; [[ "$days" =~ ^[1-9][0-9]{0,3}$ ]] || die "backup --days must be a whole number from 1" ;;
  *) die "usage: osa_maint.sh rotate|archive|purge|backup [--days N] [--purge] [--dry-run]" ;;
esac
[ -z "$days" ] || [[ "$days" =~ ^[0-9]{1,5}$ ]] || die "--days must be a whole number"
[ "$cmd" != "purge" ] || [ $dry -eq 0 ] || die "purge lists unless --purge is given; --dry-run is not needed"

# ---- the root ----
[ -n "${OSA_PROD_DATA:-}" ] || die "OSA_PROD_DATA is not set (the script never guesses a folder)"
[[ "$OSA_PROD_DATA" = /* ]] || die "OSA_PROD_DATA must be an absolute path"
[ -d "$OSA_PROD_DATA" ] && [ ! -L "$OSA_PROD_DATA" ] || die "OSA_PROD_DATA is not a folder: $OSA_PROD_DATA"
root="$(realpath -e -- "$OSA_PROD_DATA")" || die "cannot resolve $OSA_PROD_DATA"
[ "$root" != "/" ] || die "OSA_PROD_DATA is /"
[ -z "${HOME:-}" ] || [ "$root" != "$(realpath -m -- "$HOME")" ] || die "OSA_PROD_DATA is the home folder"
case "/$(basename "$root")/" in /osa_data/|/ooa_data/) die "OSA_PROD_DATA is an osa_data / ooa_data folder: $root" ;; esac
if [ -n "${OSA_DATA:-}" ] && [ -e "$OSA_DATA" ]; then
  osa="$(realpath -e -- "$OSA_DATA")"
  case "$root/" in "$osa"/*) die "OSA_PROD_DATA is inside OSA_DATA (read-only)" ;; esac
  case "$osa/" in "$root"/*) die "OSA_DATA is inside OSA_PROD_DATA" ;; esac
fi

today="${OSA_MAINT_TODAY:-$(TZ=America/New_York date +%F)}"
[[ "$today" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || die "bad OSA_MAINT_TODAY: $today"
cutoff=""
[ -z "$days" ] || cutoff="$(date -d "$today - $days days" +%F)" || die "cannot work out the cutoff date"

mkdir -p "$root/var" || die "cannot create $root/var"
exec 9>"$root/var/maint.lock"
flock -n 9 || die "another maintenance run holds $root/var/maint.lock"

bad=0
say() { echo "$cmd: $*"; }
fail() { echo "$cmd: $*" >&2; bad=1; }
# true when the path (which must not be a link) is inside the root
inside() {
  local p="$1" r
  [ -L "$p" ] && return 1
  r="$(realpath -m -- "$p")" || return 1
  case "$r" in "$root"/*) return 0 ;; esac
  return 1
}
# move src to dst (both inside the root; dst must not exist)
move() {
  local src="$1" dst="$2"
  if ! inside "$src" || ! inside "$dst"; then fail "skipped (a link, or outside $root): $src"; return; fi
  if [ -e "$dst" ]; then fail "$dst already exists: $src left in place"; return; fi
  if [ $dry -eq 1 ]; then say "would move ${src#$root/} -> ${dst#$root/}"; return; fi
  mkdir -p "$(dirname "$dst")" && mv -- "$src" "$dst" && say "moved ${src#$root/} -> ${dst#$root/}" || fail "cannot move $src"
}
# the YYYY-MM-DD in a rotated log's name (name.log.YYYY-MM-DD.gz), or ""
log_date() { [[ "$1" =~ \.([0-9]{4}-[0-9]{2}-[0-9]{2})(\.[0-9]+)?\.gz$ ]] && echo "${BASH_REMATCH[1]}"; }
older() { [ -n "$1" ] && [[ "$1" < "$cutoff" ]]; }

# rotate_cut FILE SIZE GZ: the first SIZE bytes of FILE are in GZ: take them out, keeping what was appended since. A
# gzip file may hold several parts, so the lines that came in are added to GZ and the file is emptied at once: between
# the size read and the cut there is no program start, only the shell's own truncate (a writer appends, O_APPEND)
rotate_cut() {
  local f="$1" done_="$2" gz="$3" now i
  for i in 1 2 3 4 5; do
    now="$(stat -c %s -- "$f")" || return 1
    if [ "$now" -le "$done_" ]; then : >"$f"; return 0; fi
    tail -c "+$((done_ + 1))" -- "$f" | head -c "$((now - done_))" | gzip -c >>"$gz" || return 1
    done_="$now"
  done
  return 1   # a log written this fast is left as it is: the next run takes it
}

case "$cmd" in
rotate)
  [ -d "$root/logs" ] || { say "no logs folder"; exit 0; }
  while IFS= read -r -d '' f; do
    rel="${f#$root/logs/}"
    [ -s "$f" ] || continue
    inside "$f" || { fail "skipped (a link): $f"; continue; }
    dst="$root/logs/old/$rel.$today.gz"
    n=1
    while [ -e "$dst" ]; do n=$((n + 1)); dst="$root/logs/old/$rel.$today.$n.gz"; done
    if [ $dry -eq 1 ]; then say "would rotate logs/$rel -> ${dst#$root/}"; continue; fi
    # A447: exactly the first $size bytes are packed, then what came in since (rotate_cut), so a line written
    # while gzip runs is packed too (the file was emptied after gzip, and what came in between was lost)
    size="$(stat -c %s -- "$f")"
    mkdir -p "$(dirname "$dst")" && head -c "$size" -- "$f" | gzip -c >"$dst.tmp" && gzip -t -- "$dst.tmp" 2>/dev/null &&
      rotate_cut "$f" "$size" "$dst.tmp" && mv -- "$dst.tmp" "$dst" &&
      say "rotated logs/$rel -> ${dst#$root/}" || { rm -f -- "$dst.tmp"; fail "cannot rotate $f"; }
  done < <(find "$root/logs" -path "$root/logs/old" -prune -o -type f -name '*.log' -print0 | sort -z)
  ;;
archive)
  if [ -d "$root/cores" ]; then
    while IFS= read -r -d '' d; do
      day="$(basename "$d")"
      older "$day" || continue
      core="$(basename "$(dirname "$d")")"
      move "$d" "$root/archive/cores/$core/$day"
    done < <(find "$root/cores" -mindepth 2 -maxdepth 2 -type d -regextype posix-extended \
               -regex '.*/[0-9]{4}-[0-9]{2}-[0-9]{2}' -print0 | sort -z)
  fi
  if [ -d "$root/logs/old" ]; then
    while IFS= read -r -d '' f; do
      older "$(log_date "$f")" || continue
      move "$f" "$root/archive/logs/${f#$root/logs/old/}"
    done < <(find "$root/logs/old" -type f -name '*.gz' -print0 | sort -z)
  fi
  ;;
purge)
  [ -d "$root/archive" ] || { say "nothing archived"; exit 0; }
  victims=()
  if [ -d "$root/archive/cores" ]; then
    while IFS= read -r -d '' d; do
      older "$(basename "$d")" && victims+=("$d")
    done < <(find "$root/archive/cores" -mindepth 2 -maxdepth 2 -type d -regextype posix-extended \
               -regex '.*/[0-9]{4}-[0-9]{2}-[0-9]{2}' -print0 | sort -z)
  fi
  if [ -d "$root/archive/logs" ]; then
    while IFS= read -r -d '' f; do
      older "$(log_date "$f")" && victims+=("$f")
    done < <(find "$root/archive/logs" -type f -name '*.gz' -print0 | sort -z)
  fi
  for v in "${victims[@]}"; do
    r="$(realpath -m -- "$v")"
    case "$r" in "$root"/archive/*) ;; *) fail "skipped (outside $root/archive): $v"; continue ;; esac
    if [ -L "$v" ]; then fail "skipped (a link): $v"; continue; fi
    if [ $purge -eq 0 ]; then say "would delete ${v#$root/} (older than $days days; run with --purge to delete)"; continue; fi
    rm -rf --one-file-system -- "$v" && say "deleted ${v#$root/}" || fail "cannot delete $v"
  done
  [ ${#victims[@]} -gt 0 ] || say "nothing older than $days days"
  ;;
backup)
  sdir="$root/backup/settings"
  mapfile -t -d '' files < <(cd "$root" && find etc etc/core_presets cores -maxdepth 2 -type f \
    \( -path 'etc/*.json' -o -path 'cores/registry.json' -o -path 'cores/*/core.json' \) -print0 2>/dev/null | sort -zu)
  if [ ${#files[@]} -eq 0 ]; then say "no settings: nothing to back up"
  elif [ -e "$sdir/$today.tgz" ]; then say "backup/settings/$today.tgz already made: kept as it is"
  elif [ $dry -eq 1 ]; then say "would copy ${#files[@]} settings files -> backup/settings/$today.tgz"
  elif inside "$sdir/$today.tgz" && mkdir -p "$sdir" && tar -C "$root" -czf "$sdir/.$today.tmp" -- "${files[@]}" &&
       mv -- "$sdir/.$today.tmp" "$sdir/$today.tgz"; then say "backup/settings/$today.tgz made (${#files[@]} files)"
  else rm -f -- "$sdir/.$today.tmp"; fail "cannot make backup/settings/$today.tgz"; fi
  bk="$root/backup/memory"
  dest="$bk/$today"
  osa_bin="${OSA_PROGRAM:-$(cd "$(dirname "$0")/.." && pwd)/cpp/bin/osa}"
  if [ -e "$dest" ]; then
    say "backup/memory/$today already made: kept as it is"
  elif [ ! -d "$root/memory" ]; then
    say "no memory folder: nothing to back up"
  elif [ $dry -eq 1 ]; then
    for d in "$root"/memory/*.oodb "$root"/memory/*.jsonl "$root"/memory/store.json; do
      [ -e "$d" ] && say "would copy ${d#$root/} -> backup/memory/$today/$(basename "$d")"
    done
  else
    part="$bk/.$today.partial"
    [ ! -e "$part" ] || die "a partial backup was left by a run that stopped: $part (look at it, then move it away)"
    inside "$part" || die "the backup folder is not inside $root"
    mkdir -p "$part" || die "cannot create $part"
    for d in "$root"/memory/*.oodb; do
      [ -d "$d" ] || continue
      if [ -L "$d" ] || ! inside "$d"; then fail "skipped (a link, or outside $root): $d"; continue; fi
      [ -x "$osa_bin" ] || { fail "no osa program at $osa_bin: ${d#$root/} not backed up"; continue; }
      "$osa_bin" memory backup --db "$d" --out "$part/$(basename "$d")" >/dev/null && say "copied ${d#$root/}" ||
        fail "cannot back up $d"
    done
    for f in "$root"/memory/*.jsonl "$root"/memory/store.json; do
      [ -f "$f" ] || continue
      if [ -L "$f" ] || ! inside "$f"; then fail "skipped (a link, or outside $root): $f"; continue; fi
      flock -s "$f" cp -p -- "$f" "$part/$(basename "$f")" && say "copied ${f#$root/}" || fail "cannot copy $f"
    done
    if [ $bad -eq 0 ]; then
      mv -- "$part" "$dest" && say "backup/memory/$today made" || fail "cannot move $part to $dest"
    else
      fail "backup/memory/$today not made: the partial copy is left in $part"
    fi
  fi
  # retention (A30): N days of backups plus every month-end copy; the rule and the deletes are osa's (osa memory
  # backup --prune: dated folders directly inside backup/memory only, never a link)
  if [ -d "$bk" ]; then
    if [ ! -x "$osa_bin" ]; then
      fail "no osa program at $osa_bin: retention not applied"
    else
      args=(memory backup --prune --dir "$bk" --days "$days" --today "$today")
      [ $purge -eq 1 ] && [ $dry -eq 0 ] && args+=(--purge)
      out="$("$osa_bin" "${args[@]}")"; rc=$?
      [ -z "$out" ] || printf '%s\n' "$out" | sed "s|^|$cmd: |"
      [ $rc -eq 0 ] || fail "retention: something could not be deleted"
    fi
  fi
  ;;
esac
exit $bad
