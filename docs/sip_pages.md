# SIP pages

The website's stocks in play page shows include fragments that the SIP run writes under the output root. The twin
writes them from the same rows as the plan CSV files, byte for byte as the engine does
(`python/osa/data/sip/pages.py`, `html.py`, `html_text.py`).

Production engine: [SIP pages](engine/sip_pages.md)

## What the page reads

All under `screeners/sip/reports/`:

| Part of the page | File | Writer |
|---|---|---|
| Pre-market top 10 | `sip_daytrade_pre.inc.html` | a pre-market plan run |
| Day top 10 | `sip_daytrade_regular.inc.html` | a regular session run |
| After-hours top 10 | `sip_daytrade_post.inc.html` | an after-hours run |
| Overnight top 10 | `sip_daytrade_night.inc.html` | `osa_services lists night build` ([Lists](lists.md)) |
| Blended: the next session's list and every analyzed stock | `sip_report.inc.html` | every run |
| Pre-market, intraday and after-hours gainers | `sip_movers_<phase>.inc.html` | each run, its own phase |
| The session status line | the `<!-- osa-sip-run phase=... epoch=... -->` line at the top of each session and gainers fragment | the same |
| The cards' charts and the summary timelines | `charts/<T>_intraday[_<phase>].svg`, `charts/sip_daytrade_summary[_<phase>].svg` (the engine's are `.png`) | a run with `--charts`; `sip pages` draws the timelines ([SIP charts](sip_charts.md)) |

A run also writes the stand-alone report (`sip_report.html` and its dated archive copy), the stylesheet
(`screeners/sip/css/osa_sip.css`) and the day list as a watch list (`screeners/sip/watchlists/sip_daytrade_top10.txt`).
Each session's fragment is overwritten only by a run of that session, so the morning's pre-market list stays next to
the live one.

## One renderer, two ways in

- **From the run's rows**: `osa_services sip run` writes the pages right after the plan CSV files, from the same rows.
  The run's time is the page's time.
- **From lists already published**: `osa_services sip pages --from DIR --out DIR [--one-entry] [--regime FILE] [--no-charts]` renders the pages of the
  lists a run published, for a preview. Nothing is computed again. `--out` may not be under the stock project's data or
  under `--from`. This way also writes the overnight fragment from the published night list, and draws each list's
  summary timeline (SVG) at its run's time; `--no-charts` draws none.

From the published lists the pages equal the run's own pages except where the published CSV's rounding shows (the
CSV files carry 4 decimals): a hidden sort key, and rarely the last digit of a shown percent.

## One entry

`legacy_columns` true in `etc/sip_plan.json` writes the engine's pages byte for byte. False writes the one-entry form:
no entry style line, no add price and no blended cost on a card, "Buy window" where "Add zone" was, and exit rules
that name no add. See [SIP plan](sip_plan.md).

## The site export and replay days

The page writers do not change the site export's rule: `osa export site` never publishes a replayed day
([Outputs](osa_outputs.md)).

## Not in the twin

- The charts as PNG: the twin draws SVG files with the same layout ([SIP charts](sip_charts.md)), and the pages link
  the `.svg` names. A page names a chart only when its rows carry one (the `Chart` column), so no page links to a
  missing image; the overnight page links its chart only when the image exists.
- The "public" twins of the fragments, which the site does not read.
