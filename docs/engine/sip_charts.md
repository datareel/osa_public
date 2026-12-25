# SIP charts

With `--charts`, each SIP plan run draws every pick's charts from the run's own plan rows and 5-minute bars: no other
input, no network and no clock (the run's recorded time). The charts are PNG files drawn with cairo and pango, at
the paths the website's stocks-in-play page reads.

Python twin: [SIP charts](../sip_charts.md)

## Commands

    osa_services sip run (--inputs DIR | --latest) [--core NAME] ... --charts
    osa_services sip gather --live --run --charts
    osa_services sip charts prune [--core NAME] [--data DIR] [--days N] [--dry-run] [--now UTC_SECONDS]

The plan CSV files carry each pick's chart name in the `Chart` column (the card's image on the page).

## Files

Under `screeners/sip/reports/` of the output root:

| File | What | Size (PNG) |
|---|---|---|
| `charts/<T>_intraday.png` | the day list's card chart | 1232 x 968 |
| `charts/<T>_intraday_full.png` | its enlarged chart (the page's lightbox) | 3564 x 2024 |
| `charts/<T>_intraday_<pre\|post>.png`, `..._full.png` | the session list's charts | as above |
| `charts/<T>_plan_<pre\|regular\|post>_public.png` | the session plan in % from the start price (no price shown) | about 950 x 550 |
| `charts/<T>_plan_blended_public.png` | the day list's plan on the day session's axis | about 950 x 550 |
| `archive/charts/<T>_intraday_<YYYYMMDD>_<HHMMSS>.png` | a dated copy of each card chart, one per pick per run | 1232 x 968 |
| `charts/sip_daytrade_summary.png` | the day list's summary timeline, 4 a.m. to 8 p.m. | about 940 x 815 |
| `charts/sip_daytrade_summary_<pre\|regular\|post>.png` | each session list's timeline, on its own hours | about 960 x 800 |
| `charts/sip_daytrade_summary_night.png` | the overnight list: a price ladder per pick | about 1050 x 815 |
| `archive/charts/sip_daytrade_summary[_<phase>]_<stamp>.png` | dated copies of the timelines | as above |

Each timeline's click map (the pixel rows of each pick and level, for the windows) is written under
`var/internal/` and is never published. The chart folders are listed in `etc/output_paths.txt`, so the takeover
backs them up.

## What is drawn

* **The card chart** (5.4 x 4.2 in at 2 x the set dpi): the session's closed 5-minute candles, EMA 9 and EMA 20, the
  session VWAP, the plan levels as labelled lines (BUY, STOP dashed, T1, T4), the plan's buy, peak and bounce windows
  shaded with their times, the session high, the last price, the extended hours shaded and the ticker header. A level
  far outside the bars gets an edge tag with an arrow instead of stretching the axis.
* **The full chart** (16 x 9 in): the same price panel with T2 and T3, MA 50 and 200, VWAP 14, Parabolic SAR, volume
  and the session low, then MACD (12, 26, 9), StochRSI (3, 3, 14, 14) and ADX (14) panels. Every indicator is
  computed from the pick's own bars with the model's indicator code.
* **The plan chart** (9 x 5.2 in): the session hours across, % from the start price up and down; Start, Stop, Sell T1
  to T3 and Peak T4 as labelled lines, the windows shaded, the usual path and its range, and a "now" line when the
  run's time is inside the session.
* **The summary timelines:** one row per pick in the list's order, one bar per learned window, a buy label per pick,
  and the session's move at the right. The overnight chart has no learned windows: each pick is a price ladder (stop,
  buy, Target 1 and the night's last price).

No chart draws an add line: one entry per position.

The drawing code is a port of the older program's charts on the same figure geometry (DejaVu Sans), so the files
keep the older program's names, sizes and layout, and a level lands on the same pixel row.

## Settings: etc/charts.json

`$OSA_PROD_DATA/etc/charts.json` (the reviewed copy is the repo's `etc/charts.json`) is read at every run, so a change
applies at the next run with no restart. An unknown key, a wrong kind or a value out of range refuses the file: the
run stops before drawing and the prune removes nothing. A missing file means the defaults.

| Key | Default | Meaning |
|---|---|---|
| `retention_days` | 7 | 1 to 90: how long dated copies and charts that are no longer redrawn are kept |
| `archive_copies` | true | write the dated copy of each card chart (`--no-archive` turns it off too) |
| `plan_charts` | true | draw the `_plan_<list>_public.png` charts |
| `dpi` | 110 | 72 to 220; the card is drawn at 2 x this |
| `comment` | | text, ignored |

## Retention

`osa_services sip charts prune`, job `sip_chart_retention` (20:40 daily):

* `archive/charts/`: a file whose date in its name (US Eastern) is more than `retention_days` back is removed; the
  name counts, not the file time.
* `charts/`: a chart whose file time is more than `retention_days` x 24 hours old is removed (a ticker that left the
  lists; a pick's charts are redrawn every run).

Only regular files named like a chart, directly in those two folders, are removed. Links, sub-folders and any other
file stay. A chart folder that is a link, or that resolves outside the data root, refuses the prune. `--dry-run`
prints what would go.

## Upload

`automate/osa_upload.sh` (job `site_upload`, [File contracts](file_contracts.md) "The upload") sends the chart
folder as its own set: `charts/` onto the same folder on the host, `*.png` only (never the older program's `*_public`
twins), with `--delete-after`, so a chart the retention rule removed here is removed there too. The delete acts in that
folder and on `*.png` only; `archive/` is never uploaded. CTests `upload_dry_run` and `upload_run` check the set.

## Tests

CTest `sip_charts` replays a recorded run with `--charts` and checks the plan CSV files byte for byte, the files at
their paths, and one pick's card and plan charts against the older program's: the same size, the level lines on the
same pixel rows, and most pixels equal. A synthetic pick checks each level line's row against the figure geometry.
The `sip_pages` test checks each timeline's size, rows, bars and labels.
