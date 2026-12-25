#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_alert_push.sh: one Pushover notification to the owner's phone, for `osa alerts push` (job alert_push;
# docs/health.md "Phone alerts", CHANGELOG A93). A port of the old OSA's automate/osa_alert_push.sh: the same key record,
# title, priority, text cut and exit codes.
#   echo text | osa_alert_push.sh          the text (plain ASCII, first 250 characters), title "OSA", priority
#                                             $OSA_ALERT_PUSH_PRIORITY (default 1: an alarm, past quiet hours)
#   osa_alert_push.sh --validate           no notification: Pushover's users/validate checks the two keys
# Keys: the encrypted key store's record alerts/pushover (Username = user key, Password = app token), read at send
# time through drsecrets.sh ($OSA_DRSECRETS; unset = not configured) with a
# private variable map in $OSA_PROD_DATA/var/alert_push/drsecrets (mode 700; names only, no key). Any OSA_PUSHOVER_*
# variable inherited from the caller is dropped first: the key store is the only source. The keys go only into 0600
# files in a private temporary folder and from there into the HTTPS POST body (curl --data-urlencode NAME@FILE): never
# into argv, a URL, the environment of curl, a log or this script's output.
# Off by default: `osa alerts push` runs this only while $OSA_PROD_DATA/etc/notify.json says "alerts_push": true.
# Log: $OSA_PROD_DATA/logs/alert_push.log (time, HTTP status, Pushover status; nothing else).
# The only file of osa_prod that names the Pushover host (CTest no_market_data_feeds checks it).
# Exit codes (the old OSA's): 0 sent / valid, 1 not sent (the store locked, curl or Pushover failed), 2 not configured
# (no key record alerts/pushover, no drsecrets.sh, no data root).
set -u
unset OSA_PUSHOVER_USER OSA_PUSHOVER_TOKEN
prod_data="${OSA_PROD_DATA:-${HOME}/osa_prod_data}"
case "$prod_data" in /*) ;; *) echo "osa_alert_push: OSA_PROD_DATA must be an absolute data root" >&2; exit 2 ;; esac
log="$prod_data/logs/alert_push.log"
validate=0
[ "${1:-}" = "--validate" ] && validate=1
if [ $validate -eq 1 ]; then text=""; else
  text="$(tr -cd '\11\12\15\40-\176' | tr '\n\t' '  ' | tr -s ' ' | cut -c1-250)"
fi
drs="${OSA_DRSECRETS:-}"
real="${DRSECRETS_DIR:-${HOME}/.drsecrets}"
note() { mkdir -p "$(dirname "$log")" 2>/dev/null; printf '%s osa_alert_push: %s\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$1" >> "$log" 2>/dev/null; }
{ [ -n "$drs" ] && [ -r "$drs" ]; } || { note "ERROR not configured: no drsecrets.sh"; echo "osa_alert_push: no drsecrets.sh (not configured)" >&2; exit 2; }
[ -f "$real/locked" ] && { note "ERROR the secrets store is locked"; echo "osa_alert_push: the secrets store is locked" >&2; exit 1; }
priv="$prod_data/var/alert_push/drsecrets"
(umask 077; mkdir -p "$priv" && chmod 700 "$priv") || exit 1
(umask 077
 printf '%s\n' 'alerts OSA_PUSHOVER_USER 2 alerts/pushover' 'alerts OSA_PUSHOVER_TOKEN 3 alerts/pushover' > "$priv/drsecrets.map"
 printf '%s\n' "[ -f $real/drsecrets.conf ] && source $real/drsecrets.conf" "DRSECRETS_DB=$real/drtrade_secrets.ehd" > "$priv/drsecrets.conf") || exit 1
# shellcheck disable=SC1090
DRSECRETS_DIR="$priv" source "$drs" alerts > /dev/null 2>&1
if [ -z "${OSA_PUSHOVER_USER:-}" ] || [ -z "${OSA_PUSHOVER_TOKEN:-}" ]; then
  unset OSA_PUSHOVER_USER OSA_PUSHOVER_TOKEN
  note "ERROR not configured: no key record alerts/pushover in the key store"
  echo "osa_alert_push: no key record alerts/pushover (push alerts not configured)" >&2
  exit 2
fi
tmpd="$(umask 077; mktemp -d)" || exit 1
trap 'rm -rf "$tmpd"' EXIT
(umask 077; printf '%s' "$OSA_PUSHOVER_TOKEN" > "$tmpd/t"; printf '%s' "$OSA_PUSHOVER_USER" > "$tmpd/u"
 printf '%s' "${text:-OSA alert}" > "$tmpd/m")
unset OSA_PUSHOVER_TOKEN OSA_PUSHOVER_USER
if [ $validate -eq 1 ]; then
  code="$(curl -sS --max-time 30 -o "$tmpd/r" -w '%{http_code}' -X POST --data-urlencode "token@$tmpd/t" \
          --data-urlencode "user@$tmpd/u" "https://api.pushover.net/1/users/validate.json" 2>/dev/null)"   # public-endpoint: Pushover
  status="$(grep -o '"status" *: *[0-9]*' "$tmpd/r" 2>/dev/null | grep -o '[0-9]*$')"
  [ "$code" = 200 ] && [ "$status" = 1 ] && exit 0
  echo "osa_alert_push: validate http ${code:-none} status ${status:--}" >&2
  exit 1
fi
prio="${OSA_ALERT_PUSH_PRIORITY:-1}"
case "$prio" in -2|-1|0|1) ;; *) prio=1 ;; esac
code="$(curl -sS --max-time 30 -o "$tmpd/r" -w '%{http_code}' -X POST \
        --data-urlencode "token@$tmpd/t" --data-urlencode "user@$tmpd/u" --data-urlencode "title=OSA" \
        --data-urlencode "message@$tmpd/m" --data-urlencode "priority=$prio" "https://api.pushover.net/1/messages.json" 2>/dev/null)"   # public-endpoint: Pushover
{ [ -z "$code" ] || [ "$code" = 000 ]; } && code="error curl"
status="$(grep -o '"status" *: *[0-9]*' "$tmpd/r" 2>/dev/null | grep -o '[0-9]*$')"
note "http $code status ${status:--}"
[ "$code" = 200 ] && [ "$status" = 1 ] && exit 0
echo "osa_alert_push: Pushover http $code status ${status:--}" >&2
exit 1
