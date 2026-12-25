#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_upload.sh: the ONE upload of osa_prod's ocacore.com /stocks DATA files (A100; docs/osa_outputs.md "The upload").
# It replaces the old OSA's uploads of the same files (osa_upload.sh, called by its SIP, TAM, FAM, trader, validation
# and ocacore export scripts): the same server folder, the same relative paths, only the files osa_prod writes that the
# /stocks pages read. Page code (PHP, HTML pages, JS, CSS, .htaccess) never goes this way.
#
#   automate/osa_upload.sh [--dry-run]   list every file each set would send (size, path), the totals and the
#                                            rsync lines; connects to nothing and writes nothing but a temp folder
#                                            it removes (the default)
#   automate/osa_upload.sh --check-remote  rsync --dry-run against the host (connects, changes nothing there or
#                                            here): what would really change and what --delete would remove
#   automate/osa_upload.sh --local       only the local copy (below), no connection
#   automate/osa_upload.sh --run         the local copy, then the upload (the site_upload job)
#
# The sets (source -> the same relative folder under the host's OSA data folder; nothing else is ever sent):
#   cores         $OSA_PROD_DATA/website/staging/ocacore/osa_cores.json (osa export site)
#   sip_reports   <out>/screeners/sip/reports/*.inc.html, *.csv (top level; never archive/, never *_public*; A226: each
#                 file's derived-only copy <stem>_derived.{csv,inc.html} under its name, the overnight list as it is)
#   sip_charts    <out>/screeners/sip/reports/charts/*.png (not *_public.png)                 --delete-after
#   sip_validation <out>/screeners/sip/validation/*.inc.html, *.json, *.csv (top level; never *_trader.csv, A503)
#   sip_trader    <out>/screeners/sip/trader/sip_trader{.inc.html,_public.inc.html,.json,_trades.csv,_days.csv}
#   sip_watchlists <out>/screeners/sip/watchlists/*.txt
#   tam_reports, fam_reports  <out>/screeners/<m>/reports/*.inc.html, *.csv, *.json (top level; A224 fam_reports:
#                 fam_candidates_public.csv sent as fam_candidates.csv, fam_top10_derived.inc.html as fam_top10.inc.html)
#   fam           <out>/fam/summary_reports/fam_summary.{inc.html,csv}, fam/<T>/<T>.inc.html (A224: the public copies
#                 fam_summary_public.{csv,inc.html} and <T>_public.inc.html under those names)        --delete-after
#   fam_osa       <out>/fam/<T>/<T>.osa.inc.html: the company report with OSA's own ratios (A219; A224: the public copy
#                 <T>_osa_public.inc.html under that name)
#   profiles      <out>/profiles/**/*.inc.html, *.csv, *.json, *.txt (never archive/; A224: a FAM watch list page is
#                 its <stem>_derived.inc.html; the old OSA's TAM watch list tables <p>/reports/<list>.inc.html never)
#   tam_summary   <out>/all_stocks/summary_reports/all_stocks_summary.csv (A224: all_stocks_summary_public.csv under
#                 that name)
#   tam_tickers   <out>/all_stocks/<T>/<T>_public.inc.html, sent as <T>.inc.html, and the PNG charts it shows (only
#                 each ticker's newest report; A218, A221: the public copy, with the derived-only gamma chart
#                 <T>_gamma_public_<stamp>.png; the full <T>_gamma_<stamp>.png and the full <T>.inc.html, with the
#                 vendor's raw numbers, are never sent)                                       --delete-after (*.png)
#   stamps (last) <out>/all_stocks/osa_{sip,sip_validate,sip_session_scores,sip_night_list,fam,tam}_last_update.txt
# A224 (the owner's rule: derived stats and OSA's own calculations may be posted, never the vendor's values 1 for 1):
# the sets tam_summary, fam, fam_osa, fam_reports and profiles are sent from a tree in the run's temp folder that
# holds, under the host's names, the derived-only public copies the generators write (vendor columns, ratios, targets,
# short interest, float and open interest as received left out); the full files stay on this machine. A file whose
# public copy is not there yet (a run before A224) is not sent (in the fam set it is protected on the host from
# --delete-after until its copy comes); a tree file that still names a vendor column (a CSV header, a table's data-k)
# is left out with a WARNING. A226: the set sip_reports the same way (the SIP lists and pages: short interest, float,
# days to cover, market cap, P/E, beta, shares outstanding and ownership as received left out).
# <out> is the output root (etc/output_root.json "root", else $OSA_PROD_DATA/staging/osa_data). Dot files and temp
# files of an atomic write are never sent. --delete-after acts only inside its set's folder and only on that set's
# file types (rsync protects every excluded file), as the old OSA's chart, fam and all_stocks retention, so the host's
# quota does not grow: a chart pruned here (osa_services sip charts prune) or a ticker that left the FAM book goes there too.
# Refused (nothing is sent, exit 4): a listed file whose name is page code (.php .phtml .phar .js .mjs .css .cgi .pl
# .py .sh .svg, a page .html, a dot file), or any listed file that holds a review / replay marker ("review_only",
# class osa-review-preview, "origin": "replay"): replay and review data are never uploaded.
#
# The local copy: the /stocks pages on this machine read the output root itself (their OSA_DATA_DIR), so the files
# that are not written there (cores: website/staging/ocacore/osa_cores.json) are copied to OSA_LOCAL_DEST (default
# the output root), same relative path. A different OSA_LOCAL_DEST (a folder some other pages read) gets every
# set, with the same filters and --delete-after rules. Never a folder inside $OSA_PROD_DATA but the output root.
#
# Settings: KEY=VALUE lines of $OSA_UPLOAD_CONFIG (default $OSA_PROD_DATA/etc/upload.env; format
# automate/osa_upload.example.env; read as data, never sourced); the environment wins over the file:
#   OSA_UPLOAD_HOST, OSA_UPLOAD_PORT, OSA_UPLOAD_DEST   required (no default; CHANGE_ME = not set)
#   OSA_UPLOAD_KEY        the ssh private key (or its .pub with an agent); empty: ssh's own defaults
#   OSA_UPLOAD_DRSECRETS  optional: a drsecrets.sh whose "upload" group starts the key agent (as the old OSA's upload)
#   OSA_LOCAL_DEST        the local copy's folder (default: the output root)
#   OSA_UPLOAD_UPDATER    this repo's name in the site's updater flag (default osa_prod)
#   OSA_UPLOAD_RETRIES (2), OSA_UPLOAD_WAIT (20 s), OSA_UPLOAD_IO_TIMEOUT (300 s)
#   OSA_UPLOAD_HOLD       outputs held from the HOST until the owner approves them (A213; the local copy and the
#                            pages on this machine still get them): set names (e.g. sip_validation), and
#                            cores_hold_rows = osa_cores.json goes to the host without its tam_rules / fam_rules rows.
#                            Default "sip_validation cores_hold_rows tam_tickers fam_osa" (A208 / A209 / A218 /
#                            A219 wait for review); "none" holds nothing of these
#                            A223, HELD UNLESS RELEASED: the AI hold rows of osa_cores.json (keys tam_ai, fam_ai, the
#                            TAM / FAM AI Traders) never go to the host unless OSA_UPLOAD_HOLD names the word
#                            release_ai_rows. Not naming it holds them, whatever else the list says: an explicit
#                            list such as "sip_validation" or "sip_validation tam_tickers", the default, an unset
#                            value and "none" all hold them. To release them (after the owner's review):
#                            OSA_UPLOAD_HOLD="sip_validation tam_tickers release_ai_rows" (the live list plus
#                            the word). The local copy always has them. A change of the release sends the file again.
# The site's updater flag (the old OSA's rule): when <out>/website/public.updaters exists and does not name
# OSA_UPLOAD_UPDATER, the upload is skipped (exit 0, logged); the local copy still runs. Pause: while
# <out>/var/osa_upload.off exists nothing connects. After "Connection refused" no set retries and every upload holds
# 600 s (<out>/var/osa_upload.refused), the same files the old OSA's upload uses. One run at a time (flock). A set whose
# file list (names, sizes, times) is the one last sent is skipped without connecting; one shared ssh connection.
# Each --run set appends a line to <out>/website/updates.log (the old OSA's format).
# Exit: 0 done (or skipped), 1 an rsync failed, 2 bad option, 3 not configured, 4 refused (page code or review data),
# 5 another run is active.
set -uo pipefail
mode=dry
case "${1:-}" in
  "" | --dry-run) mode=dry ;;
  --run) mode=run ;;
  --local) mode=local ;;
  --check-remote) mode=check ;;
  *) echo "usage: $0 [--dry-run | --check-remote | --local | --run]" >&2; exit 2 ;;
esac
[ $# -le 1 ] || { echo "usage: $0 [--dry-run | --check-remote | --local | --run]" >&2; exit 2; }
command -v rsync > /dev/null 2>&1 || { echo "osa_upload.sh: rsync is not installed" >&2; exit 3; }
prod_data="${OSA_PROD_DATA:-$HOME/osa_prod_data}"
config="${OSA_UPLOAD_CONFIG:-$prod_data/etc/upload.env}"
# KEY=VALUE from the config file (data only: comments and blank lines skipped, nothing executed)
conf() {
  [ -f "$config" ] || return 0
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$config" | tail -n 1 | sed 's/[[:space:]]*$//; s/^"\(.*\)"$/\1/'
}
setting() {   # setting NAME [DEFAULT]: the environment, else the file, else DEFAULT; a leading ~/ or $HOME/ is the home
  local v="${!1:-}"
  [ -n "$v" ] || v="$(conf "$1")"
  [ -n "$v" ] || v="${2:-}"
  case "$v" in "~/"*) v="$HOME/${v#\~/}" ;; '$HOME/'*) v="$HOME/${v#\$HOME/}" ;; esac
  printf '%s' "$v"
}
host="$(setting OSA_UPLOAD_HOST)"
port="$(setting OSA_UPLOAD_PORT)"
dest="$(setting OSA_UPLOAD_DEST)"
key="$(setting OSA_UPLOAD_KEY)"
drs="$(setting OSA_UPLOAD_DRSECRETS)"
updater="$(setting OSA_UPLOAD_UPDATER osa_prod)"
retries="$(setting OSA_UPLOAD_RETRIES 2)"
wait_s="$(setting OSA_UPLOAD_WAIT 20)"
io_timeout="$(setting OSA_UPLOAD_IO_TIMEOUT 300)"
hold_list=" $(setting OSA_UPLOAD_HOLD "sip_validation cores_hold_rows tam_tickers fam_osa" | tr ',' ' ') "
held() { case "$hold_list" in *" none "*) return 1 ;; *" $1 "*) return 0 ;; esac; return 1; }
# A223: the AI hold rows go to the host only when the list names release_ai_rows ("none" does not release them)
ai_rows_released() { case "$hold_list" in *" release_ai_rows "*) return 0 ;; esac; return 1; }
# the osa_cores.json keys kept off the host now: cores_hold_rows' TAM / FAM rule rows, then the AI hold rows
cores_drop() {
  local k=""
  held cores_hold_rows && k="tam_rules fam_rules"
  ai_rows_released || k="${k:+$k }tam_ai fam_ai"
  echo "$k"
}
missing=""
for kv in "OSA_UPLOAD_HOST=$host" "OSA_UPLOAD_PORT=$port" "OSA_UPLOAD_DEST=$dest"; do
  v="${kv#*=}"
  case "$v" in "" | *CHANGE_ME*) missing="$missing ${kv%%=*}" ;; esac
done
if [ -n "$missing" ] && [ "$mode" != local ]; then
  echo "osa_upload.sh: not configured:${missing} (set them in ${config}, format automate/osa_upload.example.env, or in the environment)" >&2
  exit 3
fi
bad_chars() { case "$1" in *[[:space:]\'\"\;\&\|\`\$\\]*) return 0 ;; esac; return 1; }
for kv in "OSA_UPLOAD_PORT=$port" "OSA_UPLOAD_RETRIES=$retries" "OSA_UPLOAD_WAIT=$wait_s" "OSA_UPLOAD_IO_TIMEOUT=$io_timeout"; do
  [ "$mode" = local ] && [ "${kv%%=*}" = OSA_UPLOAD_PORT ] && continue
  case "${kv#*=}" in "" | *[!0-9]*) echo "osa_upload.sh: ${kv%%=*} is not a number: ${kv#*=} (${config})" >&2; exit 3 ;; esac
done
if bad_chars "$host$dest$key$drs$updater"; then
  echo "osa_upload.sh: OSA_UPLOAD_HOST / _DEST / _KEY / _DRSECRETS / _UPDATER hold a space or shell character (${config})" >&2; exit 3
fi
case "$dest" in "" | /*) ;; *) [ "$mode" = local ] || { echo "osa_upload.sh: OSA_UPLOAD_DEST is not absolute: ${dest}" >&2; exit 3; } ;; esac
staging="${prod_data}/website/staging"
out_root="$(sed -n 's/.*"root"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "${prod_data}/etc/output_root.json" 2>/dev/null | head -n 1)"
[ -n "$out_root" ] || out_root="${prod_data}/staging/osa_data"
case "$out_root" in /*) ;; *) echo "osa_upload.sh: etc/output_root.json root is not absolute: ${out_root}" >&2; exit 3 ;; esac
if bad_chars "$out_root$prod_data"; then echo "osa_upload.sh: the output root or the data folder holds a space or shell character" >&2; exit 3; fi
local_dest="$(setting OSA_LOCAL_DEST "$out_root")"
case "$local_dest" in /*) ;; *) echo "osa_upload.sh: OSA_LOCAL_DEST is not absolute: ${local_dest}" >&2; exit 3 ;; esac
if bad_chars "$local_dest"; then echo "osa_upload.sh: OSA_LOCAL_DEST holds a space or shell character" >&2; exit 3; fi
real_prod_root="$(realpath -m "$prod_data")"
real_local="$(realpath -m "$local_dest")"
real_out="$(realpath -m "$out_root")"
if [ "$real_local" != "$real_out" ]; then case "$real_local/" in "$real_prod_root"/*)
  echo "osa_upload.sh: OSA_LOCAL_DEST ${local_dest} is inside the osa_prod data folder (not its output root): refused" >&2; exit 3 ;; esac; fi
site_dir="${OSA_UPLOAD_SITE_DIR:-$out_root/website}"
off_file="$out_root/var/osa_upload.off"
refused_file="$out_root/var/osa_upload.refused"
state="$prod_data/var/site_upload"

# ---- the sets: NAME|SOURCE DIR|DEST SUBDIR|DELETE(0/1); filters in set_filters ----
SETS=(
  "cores|$staging|.|0"
  "sip_reports|$out_root/screeners/sip/reports|screeners/sip/reports|0"
  "sip_charts|$out_root/screeners/sip/reports/charts|screeners/sip/reports/charts|1"
  "sip_validation|$out_root/screeners/sip/validation|screeners/sip/validation|0"
  "sip_trader|$out_root/screeners/sip/trader|screeners/sip/trader|0"
  "sip_watchlists|$out_root/screeners/sip/watchlists|screeners/sip/watchlists|0"
  "tam_reports|$out_root/screeners/tam/reports|screeners/tam/reports|0"
  "fam_reports|$out_root/screeners/fam/reports|screeners/fam/reports|0"
  "fam|$out_root/fam|fam|1"
  "fam_osa|$out_root/fam|fam|0"
  "profiles|$out_root/profiles|profiles|0"
  "tam_summary|$out_root/all_stocks|all_stocks|0"
  "tam_tickers|$out_root/all_stocks|all_stocks|1"
  "stamps|$out_root/all_stocks|all_stocks|0"
)
# the filters every set starts with: no dot file, no temp file of an atomic write, never archive/
COMMON=(--exclude='.*' --exclude='*.tmp' --exclude='*.tmp.*' --exclude='*~' --exclude='archive/')
set_filters() {   # set_filters NAME: the rsync include / exclude rules of that set into F (top-level rules are anchored)
  F=("${COMMON[@]}")
  # A224: the full files of the set whose public copy is not there yet: excluded, so protected on the host
  [ -s "${lists}/$1.protect" ] && F+=(--filter="merge ${lists}/$1.protect")
  case "$1" in
    cores)          F+=(--include='/ocacore/' --include='/ocacore/osa_cores.json') ;;
    sip_reports)    F+=(--exclude='*_public*' --include='/*.inc.html' --include='/*.csv') ;;
    sip_charts)     F+=(--exclude='*_public*' --include='/*.png') ;;
    # A503 (owner 12/24): the virtual trader's per-day trade files (sip_validation_<day>_trader.csv) never go up
    sip_validation) F+=(--exclude='/*_trader.csv' --include='/*.inc.html' --include='/*.json' --include='/*.csv') ;;
    sip_trader)     F+=(--include='/sip_trader.inc.html' --include='/sip_trader_public.inc.html' --include='/sip_trader.json'
                        --include='/sip_trader_trades.csv' --include='/sip_trader_days.csv') ;;
    sip_watchlists) F+=(--include='/*.txt') ;;
    tam_reports | fam_reports) F+=(--include='/*.inc.html' --include='/*.csv' --include='/*.json') ;;
    fam)            F+=(--include='/summary_reports/' --include='/summary_reports/fam_summary.inc.html'
                        --include='/summary_reports/fam_summary.csv' --exclude='/summary_reports/*'
                        --exclude='/*/*.osa.inc.html' --include='/*/' --include='/*/*.inc.html') ;;
    fam_osa)        F+=(--include='/*/' --include='/*/*.osa.inc.html') ;;   # A219, held by default
    profiles)       F+=(--include='*/' --include='*.inc.html' --include='*.csv' --include='*.json' --include='*.txt') ;;
    tam_summary)    F+=(--include='/summary_reports/' --include='/summary_reports/all_stocks_summary.csv') ;;
    # A218: each ticker's newest report only (the rules file: tam_ticker_rules); every other file there (the old OSA's
    # CSVs and pages, a ticker only the host has) stays protected by the final exclude
    tam_tickers)    tam_ticker_rules
                    F+=(--filter="merge ${lists}/tam_tickers.rules" --include='/*/') ;;
    stamps)         held sip_validation && F+=(--exclude='/osa_sip_validate_last_update.txt')   # A213: with its pages
                    F+=(--include='/osa_sip_last_update.txt' --include='/osa_sip_validate_last_update.txt'
                        --include='/osa_sip_session_scores_last_update.txt' --include='/osa_sip_night_list_last_update.txt'
                        --include='/osa_fam_last_update.txt' --include='/osa_tam_last_update.txt') ;;
  esac
  F+=(--exclude='*')
}
# tam_tickers' rules (once a run): per ticker folder of the output root's all_stocks/ that has a public report
# (A221: <T>_public.inc.html), a tree under the run's temp folder (the set's source) holds that copy as <T>.inc.html
# and the PNGs it shows (src='<T>_trend_<stamp>.png', '<T>_gamma_public_<stamp>.png'): the newest run's. A full gamma
# chart (<T>_gamma_<stamp>.png: the vendor's open interest and short interest) is never put in the tree, even if a
# page names it; a ticker with only the full <T>.inc.html (a run before A221) is not sent. That ticker's other PNGs are
# hidden here (-s) and not protected there (+r), so --delete-after removes an older chart (and a full gamma chart
# sent before A221) from the host's folder of a ticker sent this run (and only of such a ticker).
# Not sent: the page .html (page code), the ticker CSVs (no /stocks page reads them; OOA, OTT and the hold runs read
# them here), older runs (archive/ and the last 10 runs stay on this machine only)
tam_ticker_rules() {
  local f="${lists}/tam_tickers.rules" tree="${lists}/tam_tickers_tree" d t p
  [ -f "$f" ] && return 0
  : > "$f"
  mkdir -p "$tree" || return 1
  for d in "$out_root"/all_stocks/*/; do
    [ -d "$d" ] || continue
    t="$(basename "$d")"
    case "$t" in archive | summary_reports | css | *[!A-Za-z0-9._^=-]*) continue ;; esac
    [ -f "$d${t}_public.inc.html" ] || continue
    mkdir -p "$tree/$t" || continue
    cp -p "$d${t}_public.inc.html" "$tree/$t/$t.inc.html" || continue
    printf '+ /%s/%s.inc.html\n' "$t" "$t" >> "$f"
    for p in $(grep -o "src='[^'/]*\.png'" "$d${t}_public.inc.html" 2>/dev/null | sed "s/^src='//; s/'\$//" | sort -u); do
      case "$p" in *[!A-Za-z0-9._^=-]*) continue ;; "${t}_gamma_"[0-9]*) continue ;; esac   # A221: never the full gamma chart
      [ -f "$d$p" ] || continue
      { ln "$d$p" "$tree/$t/$p" 2> /dev/null || cp -p "$d$p" "$tree/$t/$p"; } || continue
      printf '+ /%s/%s\n' "$t" "$p" >> "$f"
    done
    printf -- '-s /%s/*.png\n+r /%s/*.png\n' "$t" "$t" >> "$f"
  done
}
# A224: public_of SET REL: the file (relative to the set's own folder) the host gets as REL: a derived-only public
# copy, REL itself (no vendor value in it), or nothing (REL is never sent; a public copy is never sent under its own
# name)
public_of() {
  local set="$1" rel="$2" d b
  d="$(dirname "$rel")" b="$(basename "$rel")"
  case "$set" in
    tam_summary) [ "$rel" = summary_reports/all_stocks_summary.csv ] && echo summary_reports/all_stocks_summary_public.csv ;;
    fam)
      case "$rel" in
        summary_reports/fam_summary.csv) echo summary_reports/fam_summary_public.csv ;;
        summary_reports/fam_summary.inc.html) echo summary_reports/fam_summary_public.inc.html ;;
        */*_public.inc.html) ;;
        */*.inc.html) [ "$b" = "${d##*/}.inc.html" ] && echo "$d/${d##*/}_public.inc.html" ;;   # <T>/<T>.inc.html only
      esac ;;
    fam_osa) [ "$b" = "${d##*/}.osa.inc.html" ] && echo "$d/${d##*/}_osa_public.inc.html" ;;
    sip_reports)   # A226: the derived-only copy the SIP run writes beside each file (cpp/src/data/sip/sip_derived.h)
      case "$b" in
        *_derived.csv | *_derived.inc.html) ;;
        sip_daytrade_top10_night.csv | sip_daytrade_night.inc.html) echo "$rel" ;;   # the overnight list: no vendor value
        *.csv) echo "${rel%.csv}_derived.csv" ;;
        *.inc.html) echo "${rel%.inc.html}_derived.inc.html" ;;
      esac ;;
    fam_reports)
      case "$b" in
        fam_candidates.csv) echo fam_candidates_public.csv ;;
        fam_top10.inc.html) echo fam_top10_derived.inc.html ;;
        *_public.csv | *_derived.inc.html) ;;
        *) echo "$rel" ;;
      esac ;;
    profiles)
      case "$rel" in
        */reports/fam/*_derived.inc.html) ;;
        */reports/fam/*.inc.html) echo "$d/${b%.inc.html}_derived.inc.html" ;;
        */reports/*/*) echo "$rel" ;;
        */reports/*.inc.html) ;;   # the old OSA's TAM watch list tables (short % of float as received): never sent
        *) echo "$rel" ;;
      esac ;;
  esac
}
# the vendor's columns as received (A224): never in a CSV header or a table column (data-k) of a public tree
VENDOR_COLUMNS="Shares_Short Shares_Short_Prior_Month Short_Percent_Of_Float Days_To_Cover Float_Shares Short_Interest_Date
Call_Open_Interest Put_Open_Interest Put_Call_OI_Ratio Market_Cap Forward_PE Trailing_EPS Forward_EPS Trailing_PE PEG Price_To_Book
Book_Value Price_To_Sales EV_To_EBITDA ROE ROA Profit_Margin Operating_Margin Gross_Margin Revenue_Growth Earnings_Growth Free_Cash_Flow
Operating_Cash_Flow Current_Ratio Quick_Ratio Total_Cash Total_Debt Total_Revenue EBITDA Enterprise_Value Dividend_Yield Payout_Ratio
Target_Mean Target_High Target_Low Target_Upside Recommendation_Mean Recommendation Analyst_Count Short_Ratio Insider_Own
Institution_Own Debt_To_Equity
Shares_Float PE EPS_TTM Float Outstanding Short_Float Inst_Own Beta"
VENDOR_RE="$(echo $VENDOR_COLUMNS | tr ' ' '|')"
vendor_column_in() {   # vendor_column_in FILE: prints the first vendor column FILE names (a CSV header, a data-k), else nothing
  case "$1" in
    *.csv) head -n 1 "$1" | tr -d '\r' | tr ',' '\n' | grep -x -E -m 1 "($VENDOR_RE)" ;;
    *.inc.html) grep -o -E -m 1 "data-k=\"($VENDOR_RE)\"" "$1" | head -n 1 | sed 's/^data-k="//; s/"$//' ;;
  esac
  return 0
}
# public_tree NAME SRC: the set's tree under the run's temp folder (its source from here on): each file the set's
# filters select, as public_of names it; a full file without its public copy yet goes to NAME.protect (fam: kept on
# the host). Fails only when the tree cannot be made.
public_tree() {
  local name="$1" src="$2" tree="${lists}/${1}_tree" rel pub bad
  [ -d "$src" ] || return 0   # no tree: the set is skipped as before (never an empty source with --delete-after)
  mkdir -p "$tree" || return 1
  set_filters "$name"
  : > "${lists}/${name}.protect.new"
  while IFS= read -r rel; do
    case "$rel" in "" | */ | ./) continue ;; esac
    pub="$(public_of "$name" "$rel")"
    [ -n "$pub" ] || continue
    if [ ! -f "$src/$pub" ]; then printf -- '- /%s\n' "$rel" >> "${lists}/${name}.protect.new"; continue; fi
    bad="$(vendor_column_in "$src/$pub")"
    if [ -n "$bad" ]; then
      echo "osa_upload.sh: WARNING set ${name}: ${src}/${pub} names the vendor column ${bad}: not sent (A224)" >&2
      printf -- '- /%s\n' "$rel" >> "${lists}/${name}.protect.new"; continue
    fi
    mkdir -p "$tree/$(dirname "$rel")" && cp -p "$src/$pub" "$tree/$rel" || return 1
  done < <(rsync -a -n -m --out-format='%n' "${F[@]}" "$src/" "$empty/" 2> /dev/null)
  mv "${lists}/${name}.protect.new" "${lists}/${name}.protect"
}
# page code and anything that is not a data file: refused even if a filter above ever let it through
forbidden_name() {
  case "$1" in
    .* | */.*) return 0 ;;
    *.inc.html) return 1 ;;
    *.php | *.php[0-9] | *.phtml | *.phar | *.js | *.mjs | *.css | *.cgi | *.pl | *.py | *.sh | *.svg | *.html | *.htm) return 0 ;;
    *.json | *.csv | *.txt | *.png) return 1 ;;
  esac
  return 0
}

empty="$(mktemp -d)" || exit 1
lists="$(mktemp -d)" || { rmdir "$empty"; exit 1; }
cm_dir=""
cleanup() {
  rm -rf "$empty" "$lists"
  if [ -n "$cm_dir" ] && [ -S "$cm_dir/cm" ]; then ssh -o ControlPath="$cm_dir/cm" -O exit "$host" > /dev/null 2>&1; fi
  [ -n "$cm_dir" ] && rm -rf "$cm_dir"
}
trap cleanup EXIT
# A221: the set tam_tickers is sent from the tree tam_ticker_rules builds (the public copies only)
for i in "${!SETS[@]}"; do
  case "${SETS[$i]}" in "tam_tickers|"*) SETS[$i]="tam_tickers|${lists}/tam_tickers_tree|all_stocks|1" ;; esac
done
tam_ticker_rules || { echo "osa_upload.sh: cannot build the tam_tickers tree under ${lists}" >&2; exit 1; }
# A224, A226: these sets are sent from their public trees (the derived-only copies under the host's names); the
# review / replay check below reads both the tree and the full files (ORIG_SRC)
declare -A ORIG_SRC
for i in "${!SETS[@]}"; do
  IFS='|' read -r name src sub del <<< "${SETS[$i]}"
  case "$name" in
    tam_summary | fam | fam_osa | fam_reports | profiles | sip_reports)
      public_tree "$name" "$src" || { echo "osa_upload.sh: cannot build the ${name} tree under ${lists}" >&2; exit 1; }
      ORIG_SRC[$name]="$src"
      SETS[$i]="${name}|${lists}/${name}_tree|${sub}|${del}" ;;
  esac
done

# ---- 1. the file lists (rsync's own selection, against an empty folder: exactly what a first upload sends) ----
total_n=0 total_b=0 refused=0
declare -A SET_N SET_B
for s in "${SETS[@]}"; do
  IFS='|' read -r name src sub del <<< "$s"
  : > "$lists/$name"
  SET_N[$name]=0 SET_B[$name]=0
  [ -d "$src" ] || continue
  set_filters "$name"
  [ "$del" = 1 ] && prune=(-m) || prune=()
  rsync -a -n "${prune[@]}" --out-format='%l|%M|%n' "${F[@]}" "$src/" "$empty/" 2>/dev/null | grep -v '/$' > "$lists/$name.raw"
  while IFS='|' read -r size mtime rel; do
    [ -n "$rel" ] || continue
    [ "$rel" = "./" ] && continue
    if forbidden_name "$rel"; then echo "osa_upload.sh: REFUSED page code / not a data file: $src/$rel" >&2; refused=1; continue; fi
    printf '%s|%s|%s\n' "$size" "$mtime" "$rel" >> "$lists/$name"
    SET_N[$name]=$(( ${SET_N[$name]} + 1 )); SET_B[$name]=$(( ${SET_B[$name]} + size ))
  done < "$lists/$name.raw"
  total_n=$(( total_n + ${SET_N[$name]} )); total_b=$(( total_b + ${SET_B[$name]} ))
done
# review / replay data: never uploaded (the review preview, A99, and replay days stay local)
for s in "${SETS[@]}"; do
  IFS='|' read -r name src sub del <<< "$s"
  [ -s "$lists/$name" ] || continue
  orig="${ORIG_SRC[$name]:-}"   # A226: a public tree's full files too (a marker there refuses the run as before)
  hits="$(cut -d'|' -f3- "$lists/$name" | grep -E '\.(json|inc\.html|csv|txt)$' |
    while IFS= read -r rel; do echo "$src/$rel"; [ -n "$orig" ] && [ -f "$orig/$rel" ] && echo "$orig/$rel"; done | tr '\n' '\0' |
    xargs -0 -r grep -l -E -e '"review_only"' -e 'osa-review-preview' -e '"origin"[[:space:]]*:[[:space:]]*"replay"' 2>/dev/null)"
  if [ -n "$hits" ]; then
    echo "$hits" | sed 's/^/osa_upload.sh: REFUSED review \/ replay data: /' >&2
    refused=1
  fi
done
human() { awk -v b="$1" 'BEGIN { if (b >= 1048576) printf "%.1f MB", b / 1048576; else if (b >= 1024) printf "%.1f KB", b / 1024; else printf "%d B", b }'; }

# ---- 2. the dry run: print and stop ----
if [ "$mode" = dry ]; then
  echo "# DRY RUN: nothing is sent and nothing is written (osa_upload.sh --run uploads; --check-remote asks the host)"
  echo "# output root ${out_root}; staging ${staging}; host folder ${host}:${dest} (port ${port}); local copy ${local_dest}"
  if [ -f "$site_dir/public.updaters" ]; then
    allowed="$(grep -v '^#' "$site_dir/public.updaters" | tr ',\t' '  ' | tr -s ' \n' ' ')"
    case " $allowed " in *" $updater "*) echo "# updater flag ${site_dir}/public.updaters names ${updater}: the upload may run" ;;
      *) echo "# updater flag ${site_dir}/public.updaters (${allowed:-none}) does not name ${updater}: --run would SKIP the upload (the local copy still runs)" ;; esac
  else
    echo "# no updater flag (${site_dir}/public.updaters): the upload may run"
  fi
  [ -e "$off_file" ] && echo "# PAUSED: ${off_file} exists: --run would not connect"
  for s in "${SETS[@]}"; do
    IFS='|' read -r name src sub del <<< "$s"
    echo "# set ${name}: ${SET_N[$name]} files, $(human ${SET_B[$name]}) from ${src}/ to ${dest}/${sub}/$( [ "$del" = 1 ] && echo " (--delete-after: the host's files of these types missing here are removed)")"
    while IFS='|' read -r size mtime rel; do printf '#   %10s  %s/%s\n' "$size" "$sub" "$rel" | sed 's|  \./|  |'; done < "$lists/$name"
  done
  echo "# TOTAL ${total_n} files, $(human $total_b) (${total_b} bytes); rsync sends only the files that changed"
  [ "$hold_list" != "  " ] && ! held none && echo "# held from the host (OSA_UPLOAD_HOLD, A213):${hold_list% } (in the local copy only)"
  if ai_rows_released; then echo "# the AI hold rows (tam_ai, fam_ai) of osa_cores.json go to the host (OSA_UPLOAD_HOLD names release_ai_rows, A223)"
  else echo "# held from the host until released (A223): the AI hold rows (tam_ai, fam_ai) of osa_cores.json; OSA_UPLOAD_HOLD must name release_ai_rows"; fi
  for s in "${SETS[@]}"; do
    IFS='|' read -r name src sub del <<< "$s"
    set_filters "$name"
    extra=""; [ "$del" = 1 ] && extra="-m --delete-after "
    printf 'rsync -a --timeout=%s %s' "$io_timeout" "$extra"
    for a in "${F[@]}"; do printf "%s='%s' " "${a%%=*}" "${a#*=}"; done
    printf -- "-e 'ssh -p %s -o BatchMode=yes' %s/ %s:%s/%s/\n" "$port" "$src" "$host" "$dest" "$sub" | sed 's|/\./|/|'
  done
  if [ "$real_local" = "$real_out" ]; then
    echo "# local copy: the set cores to ${local_dest}/ (the other sets are already there: the output root)"
  else
    echo "# local copy: every set to ${local_dest}/ (same filters and --delete-after rules)"
  fi
  [ $refused -eq 0 ] || { echo "# REFUSED: see the messages above: --run would send nothing (exit 4)"; exit 4; }
  exit 0
fi
[ $refused -eq 0 ] || { echo "osa_upload.sh: refused (page code or review / replay data listed above): nothing sent" >&2; exit 4; }

# ---- 3. --local / --run / --check-remote ----
if { [ "$mode" = run ] || [ "$mode" = check ]; } && [ -n "$drs" ] && [ -f "${DRSECRETS_DIR:-$HOME/.drsecrets}/upload_key.enc" ]; then
  # before the run lock: the agent the loader may start must not inherit the lock's descriptor
  # shellcheck disable=SC1090
  source "$drs" upload > /dev/null 2>&1 && key="${OSA_UPLOAD_KEY:-$key}" || echo "osa_upload.sh: WARNING the drsecrets upload key is not loaded (${drs})" >&2
fi
if [ "$mode" != check ]; then
  mkdir -p "$state" || exit 1
  exec 9> "$state/run.lock"
  flock -n 9 || { echo "osa_upload.sh: another run is active"; exit 5; }
fi
log() { echo "$(date '+%F %T') $*"; }

# the local copy (the pages on this machine read the output root; only what is not written there is copied)
if [ "$mode" = local ] || [ "$mode" = run ]; then
  for s in "${SETS[@]}"; do
    IFS='|' read -r name src sub del <<< "$s"
    [ "$real_local" = "$real_out" ] && [ "$name" != cores ] && continue
    [ -d "$src" ] || continue
    set_filters "$name"
    opt=(); [ "$del" = 1 ] && opt=(-m --delete-after)
    mkdir -p "$local_dest/$sub" || { log "ERROR local copy: cannot make $local_dest/$sub"; exit 1; }
    rsync -a "${opt[@]}" "${F[@]}" "$src/" "$local_dest/$sub/" || { log "ERROR local copy of set $name failed"; exit 1; }
  done
  log "local copy to ${local_dest} done"
  [ "$mode" = local ] && exit 0
fi

# the updater flag, the pause, the refusal hold
skip() {
  log "upload skipped: $*"
  if [ "$mode" = run ]; then
    mkdir -p "$site_dir" 2> /dev/null && printf '%s %s public %s . skipped\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$updater" "$out_root" >> "$site_dir/updates.log"
  fi
  exit 0
}
flag="no flag"
if [ -f "$site_dir/public.updaters" ]; then
  allowed="$(grep -v '^#' "$site_dir/public.updaters" | tr ',\t' '  ' | tr -s ' \n' ' ')"
  case " $allowed " in *" $updater "*) flag="flag" ;; *) skip "${updater} is not a public site updater (${site_dir}/public.updaters: ${allowed:-none})" ;; esac
fi
[ -e "$off_file" ] && skip "paused (${off_file} exists)"
if [ -f "$refused_file" ]; then
  at="$(head -c 20 "$refused_file" 2> /dev/null | tr -cd '0-9')"
  if [ -n "$at" ] && [ $(( $(date +%s) - at )) -lt 600 ]; then
    log "upload held: ${host} refused ssh $(( $(date +%s) - at ))s ago (${refused_file})"; exit 1
  fi
fi

ssh_cmd="ssh -p ${port} -o BatchMode=yes -o ConnectTimeout=30 -o ServerAliveInterval=15 -o ServerAliveCountMax=4"
[ -n "$key" ] && ssh_cmd="$ssh_cmd -i $key -o IdentitiesOnly=yes"
# one shared ssh connection for every set of this run (a short private folder: a Unix socket name is short)
if cm_dir="$(mktemp -d "/tmp/osacm.XXXXXX")"; then
  chmod 700 "$cm_dir" && ssh_cmd="$ssh_cmd -o ControlMaster=auto -o ControlPath=$cm_dir/cm -o ControlPersist=120"
fi
rc_all=0 failed=""
# the host's folders, made once (a later run finds them; the old OSA's ocacore export did the same): one ssh command
if [ "$mode" = run ] && [ ! -f "$state/remote_dirs_ok" ]; then
  dirs=""
  for s in "${SETS[@]}"; do IFS='|' read -r name src sub del <<< "$s"; [ "$sub" = . ] || dirs="$dirs '${dest}/${sub}'"; done
  if $ssh_cmd "$host" "mkdir -p '${dest}/ocacore'${dirs}" < /dev/null; then
    touch "$state/remote_dirs_ok"
  else
    log "WARNING could not make the host's folders (the rsyncs below may fail)"
  fi
fi
for s in "${SETS[@]}"; do
  IFS='|' read -r name src sub del <<< "$s"
  [ -d "$src" ] || continue
  set_filters "$name"
  opt=(); [ "$del" = 1 ] && opt=(-m --delete-after)
  target="${host}:${dest}/${sub}/"
  [ "$sub" = . ] && target="${host}:${dest}/"
  # A213: an output the owner has not approved yet stays off the host (it is in the local copy above)
  if held "$name"; then
    log "set ${name}: held from the host (OSA_UPLOAD_HOLD); written locally only until approved"
    continue
  fi
  drop=""; [ "$name" = cores ] && drop="$(cores_drop)"
  if [ -n "$drop" ]; then
    # the host's copy without the held rows (A213 cores_hold_rows; A223 the AI hold rows unless released). With no
    # such row in the file the copy is the same bytes. Fails closed: no copy, nothing of the set is sent
    hsrc="$lists/cores_held"
    mkdir -p "$hsrc/ocacore" || { log "ERROR set cores: no folder for the held copy"; rc_all=1; failed="$failed cores"; continue; }
    if ! python3 - "$src/ocacore/osa_cores.json" "$hsrc/ocacore/osa_cores.json" $drop <<'PY'
import json, shutil, sys
src, dst, drop = sys.argv[1], sys.argv[2], set(sys.argv[3:])
d = json.load(open(src))
cores = d.get("cores", [])
kept = [c for c in cores if not (isinstance(c, dict) and c.get("key") in drop)]
if len(kept) == len(cores):
    shutil.copyfile(src, dst)
else:
    d["cores"] = kept
    with open(dst, "w") as f:
        json.dump(d, f, indent=1, sort_keys=True)
        f.write("\n")
PY
    then log "ERROR set cores: the copy without the held rows (${drop}) failed: nothing sent"; rc_all=1; failed="$failed cores"; continue; fi
    touch -r "$src/ocacore/osa_cores.json" "$hsrc/ocacore/osa_cores.json"
    src="$hsrc"
    held cores_hold_rows && log "set cores: the TAM / FAM rows are held from the host (OSA_UPLOAD_HOLD cores_hold_rows)"
    ai_rows_released || log "set cores: the AI hold rows (tam_ai, fam_ai) are held from the host until OSA_UPLOAD_HOLD names release_ai_rows (A223)"
  fi
  if [ "$mode" = check ]; then
    echo "# set ${name}: what would change on the host (rsync --dry-run, nothing changed)"
    rsync -a -n -i --timeout="$io_timeout" "${opt[@]}" "${F[@]}" -e "$ssh_cmd" "$src/" "$target" || rc_all=1
    continue
  fi
  # unchanged since the last good upload of this set (names, sizes, times; a removal changes the list too): skip
  # the stamps say the data is new: never sent after a failed set
  if [ "$name" = stamps ] && [ -n "$failed" ]; then log "ERROR the stamps are not sent: set(s)${failed} failed"; break; fi
  sig="$(md5sum < "$lists/$name" | cut -d' ' -f1)"
  # A213 / A223: the cores set's held copy differs from the full one: a change of the hold or of the AI rows'
  # release sends it again (cores_hold_rows alone keeps its sig of before)
  if [ -n "$drop" ]; then
    case "$drop" in "tam_rules fam_rules") sig="${sig}_held" ;; "tam_rules fam_rules tam_ai fam_ai") sig="${sig}_held_ai" ;; *) sig="${sig}_ai" ;; esac
  fi
  [ -f "$state/$name.sig" ] && [ "$(cat "$state/$name.sig")" = "$sig" ] && continue
  attempt=1 wait_now=$wait_s refused=0
  while true; do
    out="$(rsync -a --timeout="$io_timeout" "${opt[@]}" "${F[@]}" -e "$ssh_cmd" "$src/" "$target" 2>&1)"; rc=$?
    [ $rc -eq 24 ] && rc=0      # a file replaced while it was copied: the next run sends the new one
    [ $rc -eq 0 ] && break
    [ -n "$out" ] && echo "$out" | tail -5
    # rsync exits 255 or 12 on a refused ssh, depending on which side sees the closed pipe first: go by the message
    if echo "$out" | grep -q "Connection refused"; then
      refused=1
      mkdir -p "$(dirname "$refused_file")" 2> /dev/null; date +%s > "$refused_file" 2> /dev/null
      log "ERROR ${host} refused the ssh connection: no retry; uploads hold 600 s (${refused_file})"
      break
    fi
    case $rc in 1 | 2 | 4) break ;; esac
    [ $attempt -gt "$retries" ] && break
    log "set ${name}: rsync exit ${rc}, retry in ${wait_now}s"
    sleep "$wait_now"; wait_now=$(( wait_now * 2 )); attempt=$(( attempt + 1 ))
  done
  mkdir -p "$site_dir" 2> /dev/null && printf '%s %s public %s %s rc=%s (%s)\n' "$(date '+%Y-%m-%dT%H:%M:%S')" "$updater" "$src" "$sub" "$rc" "$flag" >> "$site_dir/updates.log"
  if [ $rc -eq 0 ]; then
    echo "$sig" > "$state/$name.sig"
    log "set ${name}: ${SET_N[$name]} files ($(human ${SET_B[$name]})) up to date on the host"
  else
    log "ERROR set ${name}: rsync exit ${rc}"
    rc_all=1 failed="$failed $name"
    [ $refused -eq 1 ] && break   # the host refused: the other sets would be refused too
  fi
done
exit $rc_all
