#!/bin/bash
#
# make_failover_crontab.sh - build the backup standby's /etc/cron.d file (DRCM resource osaoca) from the OSA and OCA
# crontab templates (osa_prod's bash port of open_stock's make_failover_crontab.py: same lines, same messages, same
# exit codes). Every job line (gated by drtrade_node_gate.sh) gets the user field 'datareel', commented job lines stay
# commented (the live trader lines stay OFF on backup unless the owner opts in), and the header points the jobs at the
# backup venv (the Python API bridges). Run it again whenever a template changes (osa_update.sh / oca_update.sh --crontab).
#
#   make_failover_crontab.sh OSA_TEMPLATE OCA_TEMPLATE OUTPUT [ALWAYS_ON_OUTPUT]
#   make_failover_crontab.sh OSA_TEMPLATE OCA_TEMPLATE --check CURRENT   (writes nothing: a summary + unified diff vs
#                                                                         CURRENT; exit 0 same, 1 differs)
#   --header-osa PATH / --header-oca PATH: the template paths named in the header (default: as given)
#
#   OSA_TEMPLATE: automate/osa_models_prod.crontab (this repo); OCA_TEMPLATE: oca_prod's automate/oca_prod.crontab
#
# Every cron job line of the templates is read (any command: automate/ scripts, cpp/bin programs, anything), active or
# commented out ('#' right before the schedule). Each one is: the regression managers -> ALWAYS_ON_OUTPUT; an
# allow-listed workstation-only line -> left out (named in the header); gated -> the failover file; anything else ->
# refused. Gated = the command starts with ${DRTRADE_GATE:-DEFAULT} (DEFAULT: true or the gate script's path; after an
# optional "osa_early_close.sh MODE || exit 0;").
#
# The templates' env lines (NAME=value, e.g. OSA_UPLOAD_KEY, OSA_BLOCK_SPLIT) are carried into the header; the header's
# own values (SHELL, HOME, CRON_TZ, DRTRADE_GATE, the backup venv) win over a template line of the same name.
#
# The regression managers (osa_sip_regression_manager.sh) run on both nodes all the time (their own placement setting
# decides where they fit). They go to ALWAYS_ON_OUTPUT only for reference: backup's user crontab already runs them, so
# NEVER install ALWAYS_ON_OUTPUT next to it (they would run twice).
#
# Ungated job lines are refused, except the allow-list WORKSTATION_ONLY below: they are left out of the failover file
# on purpose and said so in its header:
#   gxrepl.sh ensure          (retired 11/19) backup's own user crontab ran it; a copy here would run it twice
#   gxrepl_stall_check.py     (retired 11/19) watched the workstation's gxrepl CLIENT status file
#   osa_objrepl.sh watch      the replication watch (11/23, in the OSA block): it watches the workstation's hub
# Exit codes: 0 written / same, 1 --check differs, 2 an ungated job line (or usage). Nothing is installed.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

VENV=/home/user/venvs/drtrade/bin/python
NODE_HOME=/home/user
GATE_PATH=${NODE_HOME}/git/osa_prod/automate/drtrade_node_gate.sh
# needle|why (the needle is a fixed string in the command)
WORKSTATION_ONLY="automate/gxrepl.sh ensure|backup's own user crontab (gxrepl_aws.crontab) runs gxrepl.sh ensure (the server)
automate/gxrepl_stall_check.py|the stall check reads the workstation's gxrepl client status
automate/osa_objrepl.sh watch|the replication watch alerts on the workstation's hub (primary): on the standby there is none to watch"

usage() {
    echo "usage: make_failover_crontab.sh OSA_TEMPLATE OCA_TEMPLATE (OUTPUT [ALWAYS_ON_OUTPUT] | --check CURRENT)" \
         "[--header-osa PATH] [--header-oca PATH]" >&2
    [ -n "$1" ] && echo "make_failover_crontab.sh: error: $1" >&2
    exit 2
}

POS=(); CHECK=""; HOSA=""; HOCA=""
while [ $# -gt 0 ]; do
    case "$1" in
        --check) [ $# -ge 2 ] || usage "--check needs CURRENT"; CHECK=$2; shift 2 ;;
        --header-osa) [ $# -ge 2 ] || usage "--header-osa needs PATH"; HOSA=$2; shift 2 ;;
        --header-oca) [ $# -ge 2 ] || usage "--header-oca needs PATH"; HOCA=$2; shift 2 ;;
        -h|--help) sed -n '3,35p' "$0"; exit 0 ;;
        -*) usage "unrecognized argument: $1" ;;
        *) POS+=("$1"); shift ;;
    esac
done
[ ${#POS[@]} -ge 2 ] || usage "the following arguments are required: osa, oca"
[ ${#POS[@]} -le 4 ] || usage "unrecognized arguments: ${POS[*]:4}"
OSA=${POS[0]}; OCA=${POS[1]}; OUTPUT=${POS[2]}; ALWAYS=${POS[3]}
[ -n "${CHECK}" ] || [ -n "${OUTPUT}" ] || usage "OUTPUT or --check CURRENT"
for t in "${OSA}" "${OCA}"; do [ -r "${t}" ] || { echo "ERROR: cannot read ${t}" >&2; exit 2; }; done

# The cron job line, as awk EREs: the schedule (5 fields or an @word) right after an optional '#'
JOB_HEAD='^#?(@(reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)[[:space:]]+|[0-9*][0-9*/,-]*[[:space:]]+[0-9*][0-9*/,-]*[[:space:]]+[0-9*][0-9*/,-]*[[:space:]]+[0-9*a-zA-Z][0-9*/,a-zA-Z-]*[[:space:]]+[0-9*a-zA-Z][0-9*/,a-zA-Z-]*[[:space:]]+)[^[:space:]]'
AWK_LIB='
function jobsplit(line,   p) {          # sets HASH, WHEN (as written, trailing blanks kept), CMD; 1 when a job line
    if (!match(line, JOB_HEAD)) return 0
    p = RLENGTH - 1
    HASH = (substr(line, 1, 1) == "#") ? "#" : ""
    WHEN = substr(line, length(HASH) + 1, p - length(HASH)); CMD = substr(line, p + 1)
    return 1
}
function squeeze(s) { gsub(/[[:space:]]+/, " ", s); sub(/^ /, "", s); sub(/ $/, "", s); return s }
# a job line identity: its schedule + the job script and its arguments (not the key loader, the early-close test,
# the gate, the log or whether it is commented out)
function jobkey(line,   rest, hit, name, args, n, i, parts) {
    jobsplit(line)
    rest = CMD
    while (match(rest, /(automate|cpp\/bin)\/[A-Za-z0-9_.]+([[:space:]]+[^[:space:]&>;|]+)*/)) {
        hit = substr(rest, RSTART, RLENGTH); rest = substr(rest, RSTART + RLENGTH)
        n = split(hit, parts, /[[:space:]]+/)
        name = parts[1]; sub(/^(automate|cpp\/bin)\//, "", name)
        if (name == "osa_keys.sh" || name == "osa_early_close.sh" || name == "drtrade_node_gate.sh") continue
        args = ""; for (i = 2; i <= n; i++) args = args " " parts[i]
        return squeeze(WHEN) " " name args
    }
    return squeeze(WHEN) " " CMD
}
'

W=$(mktemp -d "${TMPDIR:-/tmp}/mkfailcron.XXXXXX") || exit 2
trap 'rm -rf "${W}"' EXIT

# build: ${W}/text (the failover file), ${W}/always (the always-on lines), ${W}/stats "jobs live skipped"
awk -v JOB_HEAD="${JOB_HEAD}" -v osa="${OSA}" -v oca="${OCA}" -v hosa="${HOSA:-${OSA}}" -v hoca="${HOCA:-${OCA}}" \
    -v allow="${WORKSTATION_ONLY}" -v venv="${VENV}" -v home="${NODE_HOME}" -v gate="${GATE_PATH}" \
    -v textf="${W}/text" -v alwaysf="${W}/always" -v statsf="${W}/stats" "${AWK_LIB}"'
function base(p) { sub(/.*\//, "", p); return p }
BEGIN {
    na = split(allow, al, "\n")
    for (i = 1; i <= na; i++) { k = index(al[i], "|"); needle[i] = substr(al[i], 1, k - 1); why[i] = substr(al[i], k + 1) }
    files[1] = osa; files[2] = oca
    nb = 0; nalw = 0; jobs = 0; nskip = 0; nwhy = 0; nenv = 0
    for (f = 1; f <= 2; f++) {
        body[++nb] = "# ---- from " base(files[f]) " ----"
        while ((getline line < files[f]) > 0) {
            if (match(line, /^[A-Za-z_][A-Za-z_0-9]*=/)) {
                name = substr(line, 1, RLENGTH - 1)
                if (!(name in envv)) { envv[name] = substr(line, RLENGTH + 1); envo[++nenv] = name }
                continue
            }
            if (!jobsplit(line)) continue
            if (index(CMD, "osa_sip_regression_manager")) { alw[++nalw] = HASH WHEN "datareel  " CMD; continue }
            w = ""
            for (i = 1; i <= na; i++) if (index(CMD, needle[i])) { w = why[i]; break }
            if (w != "") {
                nskip++
                if (!(w in wcount)) { worder[++nwhy] = w; wcount[w] = 0 }
                wcount[w]++
                continue
            }
            if (CMD !~ /^([^[:space:]]+\/automate\/osa_early_close\.sh [A-Za-z0-9_]+ \|\| exit 0;[[:space:]]*)?\$\{DRTRADE_GATE(:-[^}]*)?\}[[:space:]]/) {
                print "ERROR: not gated: " line > "/dev/stderr"; exit 2
            }
            body[++nb] = HASH WHEN "datareel  " CMD
            if (HASH == "") jobs++
        }
        close(files[f])
    }
    n = 0
    out[++n] = "# DRCM resource osaoca: the OSA + OCA jobs on the backup standby, installed by a takeover and"
    out[++n] = "# removed by the failback (osa_oca_crontab.sh). Generated by make_failover_crontab.sh from"
    out[++n] = "#   " hosa; out[++n] = "#   " hoca; out[++n] = "# Do not edit: regenerate."
    if (nskip) {
        out[++n] = "# Left out on purpose (workstation only, make_failover_crontab.sh WORKSTATION_ONLY):"
        for (i = 1; i <= nwhy; i++) out[++n] = "#   " wcount[worder[i]] " line(s): " worder[i]
    }
    nh = split("SHELL HOME CRON_TZ DRTRADE_GATE OSA_PYTHON OSA_MANAGER_PYTHON OSA_TRADER_PYTHON OSA_SETTINGS_PYTHON OCA_PYTHON", hn, " ")
    hv["SHELL"] = "/bin/bash"; hv["HOME"] = home; hv["CRON_TZ"] = "America/New_York"; hv["DRTRADE_GATE"] = gate
    for (i = 5; i <= nh; i++) hv[hn[i]] = venv
    for (i = 1; i <= nh; i++) { out[++n] = hn[i] "=" hv[hn[i]]; own[hn[i]] = 1 }
    first = 1
    for (i = 1; i <= nenv; i++) if (!(envo[i] in own)) {
        if (first) { out[++n] = "# env lines carried from the templates:"; first = 0 }
        out[++n] = envo[i] "=" envv[envo[i]]
    }
    out[++n] = ""
    for (i = 1; i <= nb; i++) out[++n] = body[i]
    live = 0
    for (i = 1; i <= n; i++) { print out[i] > textf; if (index(out[i], "--mode live") && substr(out[i], 1, 1) != "#") live++ }
    print "# The OSA regression managers on the backup node, always on (their placement setting decides" > alwaysf
    print "# whether this node fits). Generated by make_failover_crontab.sh. Do not edit: regenerate." > alwaysf
    print "SHELL=/bin/bash" > alwaysf; print "HOME=" home > alwaysf; print "CRON_TZ=America/New_York" > alwaysf
    print "OSA_PYTHON=" venv > alwaysf; print "OSA_MANAGER_PYTHON=" venv > alwaysf; print "" > alwaysf
    for (i = 1; i <= nalw; i++) print alw[i] > alwaysf
    print jobs, live, nskip, nalw > statsf
}' || exit 2
read -r JOBS LIVE SKIPPED NALWAYS < "${W}/stats"

if [ -n "${CHECK}" ]; then
    [ -r "${CHECK}" ] || { echo "ERROR: cannot read ${CHECK}" >&2; exit 2; }
    if cmp -s "${CHECK}" "${W}/text"; then echo "same as ${CHECK}"; exit 0; fi
    awk -v JOB_HEAD="${JOB_HEAD}" -v cur="${CHECK}" "${AWK_LIB}"'
    FNR == 1 { f++ }
    {
        if (!jobsplit($0)) next
        k = jobkey($0)
        if (f == 1) { na++; if (substr($0, 1, 1) != "#") aa++; if (!(k in ka)) oa[++nka] = k; ka[k] = $0 }
        else        { nb++; if (substr($0, 1, 1) != "#") ab++; if (!(k in kb)) ob[++nkb] = k; kb[k] = $0 }
    }
    END {
        for (i = 1; i <= nkb; i++) if (!(ob[i] in ka)) add[++nadd] = kb[ob[i]]
        for (i = 1; i <= nka; i++) {
            k = oa[i]
            if (!(k in kb)) rem[++nrem] = ka[k]
            else if (ka[k] != kb[k]) { cho[++nch] = ka[k]; chn[nch] = kb[k] }
        }
        printf "differs from %s: job lines %d -> %d (active %d -> %d); %d added, %d removed, %d changed (same job, other command text / enabled state)\n", \
            cur, na, nb, aa, ab, nadd, nrem, nch
        for (i = 1; i <= nadd; i++) print "  + " substr(add[i], 1, 160)
        for (i = 1; i <= nrem; i++) print "  - " substr(rem[i], 1, 160)
        for (i = 1; i <= nch; i++) {
            o = (substr(cho[i], 1, 1) == "#"); nw = (substr(chn[i], 1, 1) == "#")
            state = (o == nw) ? "" : (o ? " [now ON]" : " [now OFF]")
            print "  ~ " substr(jobkey(chn[i]), 1, 120) state
        }
        print "--- unified diff ---"
    }' "${CHECK}" "${W}/text"
    diff -u --label "${CHECK}" --label generated "${CHECK}" "${W}/text"
    exit 1
fi

# tmp + rename in the same folder: a reader never sees half a file
write() { local tmp="$1.tmp.$$"; cp "$2" "${tmp}" && mv -f "${tmp}" "$1"; }
write "${OUTPUT}" "${W}/text" || exit 2
echo "${OUTPUT}: ${JOBS} active job lines, live lines: ${LIVE} active; ${SKIPPED} workstation-only line(s) left out"
if [ -n "${ALWAYS}" ]; then
    write "${ALWAYS}" "${W}/always" || exit 2
    echo "${ALWAYS}: ${NALWAYS} always-on lines"
fi
exit 0
