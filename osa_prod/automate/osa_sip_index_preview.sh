#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# osa_sip_index_preview.sh OUT_ROOT [--legacy]: the data of the website's /stocks/sip/index_osa_preview.php (a
# preview, never a job): osa_prod's SIP site pages (docs/sip_pages.md) rendered from the old OSA's PUBLISHED lists of today, in
# the one-entry form (docs/sip_plan.md "One entry", CHANGELOG D20; --legacy: the old OSA's form, for the byte check).
# The preview page is the live index.php unchanged, reading its fragments from OUT_ROOT instead of the data folder.
#
#   OUT_ROOT/screeners/sip/reports/sip_report.inc.html, sip_daytrade_<pre|regular|post|night>.inc.html,
#   sip_movers_<pre|regular|post>.inc.html     `osa_services sip pages --from <the old OSA data> --out OUT_ROOT`
#   OUT_ROOT/screeners/sip/reports/charts/sip_daytrade_summary[_<phase>].png   the summary timelines, drawn by osa_prod
#                                              (the same `sip pages`, from the published lists)
#   OUT_ROOT/screeners/sip/reports/charts/<T>_intraday*.png   copies of the old OSA's card charts and their full charts
#                                              (a published list carries no bars to draw them from)
#   OUT_ROOT/preview.json                      the source of each page and when it was made
#
# Nothing is re-run: no plan run, no replay (D60). the old OSA's data ($OSA_DATA, else the osa_data folder in the
# home folder) is only read; OUT_ROOT may not be under it.
set -euo pipefail
out=${1:?usage: osa_sip_index_preview.sh OUT_ROOT [--legacy]}
form=--one-entry
[ "${2:-}" = "--legacy" ] && form=
here=$(cd "$(dirname "$0")/.." && pwd)
bin=${OSA_SERVICES_BIN:-$here/cpp/bin/osa_services}
osa=${OSA_DATA:-$HOME/osa_data}
rep=$osa/screeners/sip/reports
case "$(realpath -m "$out")/" in "$(realpath -m "$osa")"/*) echo "refused: $out is under old_osa's data" >&2; exit 2 ;; esac
charts=$out/screeners/sip/reports/charts
mkdir -p "$charts"
unset OSA_PROD_DATA   # no osa_prod root: nothing written to staging

# a fresh set of pages and timelines: the old ones go (a list the old OSA no longer publishes has no page)
rm -f "$out"/screeners/sip/reports/*.inc.html "$charts"/sip_daytrade_summary*.png
"$bin" sip pages --from "$osa" --out "$out" $form > "$out/preview.json"
# each card's chart and its full chart (the lightbox), as the pages name them (not the timelines: osa_prod's, above)
{ grep -oh 'src="charts/[A-Za-z0-9_.-]*\.png"' "$out"/screeners/sip/reports/*.inc.html || true; } | sed 's/^src="charts\///; s/"$//' |
  { grep -v '^sip_daytrade_summary' || true; } | sort -u |
  while read -r c; do
    if [ -f "$rep/charts/$c" ]; then cp -p "$rep/charts/$c" "$charts/$c"; fi
    full=${c%.png}_full.png
    if [ -f "$rep/charts/$full" ]; then cp -p "$rep/charts/$full" "$charts/$full"; fi
  done
echo "$out"
