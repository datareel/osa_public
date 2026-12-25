# SIP pages

The SIP run writes the HTML fragments the website's stocks-in-play page includes: one tab per session list, the
blended report and the gainers tabs. The engine writes the same files, byte for byte, from the same lists.

Python twin: [SIP pages](../sip_pages.md)

## What the page reads

All under `screeners/sip/reports/` of the output root:

| Tab or part | File | Writer |
|---|---|---|
| Pre-market top 10 | `sip_daytrade_pre.inc.html` | `sip run`, `sip gather --run` (a pre-market run) |
| Day top 10 | `sip_daytrade_regular.inc.html` | the same (a regular session run) |
| After-hours top 10 | `sip_daytrade_post.inc.html` | the same (an after-hours run) |
| Overnight top 10 | `sip_daytrade_night.inc.html` | `osa_services lists night build` ([Lists](lists.md)) |
| Blended (the next session's list and every analyzed stock) | `sip_report.inc.html` | every run |
| Gainers per session | `sip_movers_<pre\|regular\|post>.inc.html` | each run, its own phase |
| The status line ("Active ... session, as of") | a `<!-- osa-sip-run phase=... epoch=... -->` line at the top of each fragment | the same |
| Card charts and summary timelines | `charts/*.png` | `sip run --charts` ([SIP charts](sip_charts.md)) |

A run also writes the stand-alone `sip_report.html`, its dated copy under `archive/`, `screeners/sip/css/osa_sip.css`
and the day list as a watch list (`screeners/sip/watchlists/sip_daytrade_top10.txt`; the old one moves to
`watchlists/archive/`). Each session's tab is overwritten only by a run of that session, so the morning's pre-market
list stays next to the live one.

## One renderer, two ways in

* **From the run's rows.** `sip run` and `sip gather --run` write the pages right after the plan CSV files, from the
  same rows. These pages are byte-equal to the older program's.
* **From lists already published.** `osa_services sip pages --from DIR --out DIR [--one-entry] [--regime FILE]` renders
  the pages of lists that a run published under DIR, for a website preview. Nothing is computed again. `--out` may
  not be under the older program's data or under `--from`. A list that is not published has no page.

Pages rendered from published lists can differ from the live page in one way only: the CSV files keep 4 decimals, so
a percent that sits on a rounding boundary can differ in its last shown digit. Every other byte is equal.

## One entry

With `legacy_columns` false in `etc/sip_plan.json` ([SIP plan](sip_plan.md)) the pages show one entry per position:

* no "Entry: Full size" or "Entry: Scale in" line on a card;
* no "Add (cost remediation)" price and no "Risk from blended cost";
* "Buy window" where "Add zone" was, and exit rules that name no add;
* a watch list without the add price.

The rank, the tickers, the levels, the targets, the windows and the charts stay the same.

## Derived-only copies

The run's pages and lists also write each file's derived-only copy beside it, `<stem>_derived.inc.html` /
`<stem>_derived.csv` (`sip_derived.h`: the vendor's columns as received left out, the texts that quote a vendor value
scrubbed). These are the files the upload sends to the web host ([File contracts](file_contracts.md) "The upload");
the full files are unchanged. `osa_services sip pages` (the preview) writes no copies.

## Session scores

How each session's top 10 did (overnight, pre-market, day, after hours and the combined day) is
`osa_services sip session_scores` ([SIP confidence](sip_confidence.md)); the website shows it on its confidence page.

## Tests

CTest `sip_pages` renders each session list from recorded published lists and compares it with the older program's
fragment of the same run; the one-entry form has its own checks.
