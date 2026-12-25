# SIP charts

Each SIP plan run can draw every pick's charts, plus a summary timeline per list. The engine draws them as PNG files.
The twin draws the same charts as SVG files, with the same layout, using only the Python standard library. It also
keeps the chart settings and the retention rule that keeps the chart folders small.

Production engine: [SIP charts](engine/sip_charts.md)

Code: `python/osa/charts/` (`plot.py` the figure, `sip_charts.py` the per-ticker charts, `sip_timelines.py` the summary
timelines, `retention.py` the settings and retention, `font_metrics.py` the text widths). Tests:
`python/tests/test_charts_plot.py`, `python/tests/test_sip_charts_svg.py`, `python/tests/test_sip_charts.py`.

## What is drawn

Under `screeners/sip/reports/` of the output root (the twin's names; the engine's end in `.png`):

| File | What |
|---|---|
| `charts/<T>_intraday.svg`, `<T>_intraday_full.svg` | the day list's card chart and its enlarged version |
| `charts/<T>_intraday_<pre\|post>.svg` (and `_full`) | the session lists' charts |
| `charts/<T>_plan_<list>_public.svg` | the plan in percent from the start price (no price); list = pre, regular, post or blended |
| `charts/sip_daytrade_summary[_<phase>].svg` | each list's summary timeline |
| `charts/sip_daytrade_summary_night.svg` | the overnight list's price ladders |
| `archive/charts/<name>_<YYYYMMDD>_<HHMMSS>.svg` | the dated copy of each card chart and timeline |
| `var/internal/screeners/sip/reports/charts/sip_daytrade_summary_<phase>.json` | a session or overnight timeline's click map |

- **The card** (5.4 x 4.2 inches): the session's 5-minute candles, EMA 9 and 20 and the day's VWAP, the plan levels
  as labelled lines (T4, T1, BUY, STOP), the plan's windows shaded with their times, BUY / SELL markers in the
  windows, the session high, the last price, and a tag per level on the right axis.
- **The full chart** (16 x 9 inches): the same with T2 and T3, MA 50 and 200, the 14-bar VWAP, Parabolic SAR dots,
  volume, the session low, and the MACD, StochRSI and ADX panels.
- **The plan chart** (9 x 5.2 inches): the levels in percent from the start price, the learned windows shaded and
  the typical path with its usual range.
- **The summary timelines** (9.6 inches wide, taller with more rows): one row per pick with its windows, the buy and
  sell labels, the pre-market and after-hours bars on the day list and the price now.
- **The overnight ladder**: per pick, the stop, the buy, Target 1 and the price now on one price line.

Every list has one entry per plan, so no chart draws an add level.

## When the charts are drawn

| Command | Charts |
|---|---|
| `osa_services sip run ... --charts` | every chart above, drawn before the plan CSV files; each pick's `Chart` column then names its card (`<T>_intraday[_<phase>].svg`) and the pages link it |
| `osa_services sip gather ... --run --charts` | the same, for the plan run the gather starts (`--charts` without `--run` is refused) |
| `osa_services sip pages --from DIR --out DIR` | the summary timelines of the published lists, at each list's run time; `--no-charts` draws none. No dated copy, no click map |
| `osa_services lists night build ... --charts` | the overnight chart, its dated copy and its click map ([Lists](lists.md)) |

Without `--charts` a run draws nothing and writes exactly the files it wrote before charts were ported; the `Chart`
column stays empty and no page names a chart. The engine always draws the overnight chart; in the twin it is opt-in,
so a night build without `--charts` still equals the engine's files without the chart.

## The geometry

`plot.py` keeps the engine's figure model: a figure in inches times a dpi (the per-ticker charts at twice the setting,
the plan and timelines at the setting), axes placed by figure fractions, linear data scales, line widths and font
sizes in points (1/72 inch), the engine's dash patterns, tick steps and tick labels, and a tight crop of everything
drawn plus 0.1 inch. The SVG's width and height are that crop in pixels, so a card at 110 dpi is 1232 x 968, as the
engine's PNG. Every coordinate is written with two decimals, so the same inputs give the same bytes.

Each element the tests read carries a class and data attributes: `frame` (`data-panel`), `level` (`data-name`),
`candle` (`data-minute`), `volume`, `window`, `tag`, `title`, `xtick`, `ytick`, `row`, `ticker`, `span`, `ladder`
and `now`. The `<svg>` element carries the crop (`data-crop-x0`, `data-crop-y1`) that maps the figure's pixels to the
SVG's.

## How the SVG differs from the engine's PNG

- **Text**: the engine lays text out with a text layout library and measures each string from the font it renders.
  The twin measures with a table of DejaVu Sans advance widths (`font_metrics.py`, made by
  `tools/charts/make_font_metrics.py`) with no kerning and no hinting, and names the font in the SVG
  (`font-family="DejaVu Sans, sans-serif"`) without embedding it. Text boxes can differ by a pixel or so, and so can
  everything placed from a text's width: the header's second and third items, the legend columns, and the crop (and
  with it the width and height) of a plan chart or a timeline. A viewer without DejaVu Sans shows another font.
- **Pixels**: the SVG is drawn by the viewer, so antialiasing, line ends at the pixel grid and rounded corners are the
  viewer's. There is no pixel-for-pixel comparison with the engine; the tests check the geometry instead.
- **Names**: `.svg` where the engine writes `.png`, in the files, the `Chart` column, the pages and the dated copies.
  The click map keeps the engine's key `"png"` (so one reader reads both); its value is the SVG's name.
- **The overnight chart** is drawn only with `--charts`.

## Settings: etc/charts.json

Read at every run; a change applies at the next run.

| Key | Default | Meaning |
|---|---|---|
| `retention_days` | 7 | dated copies and charts not redrawn for this many days are removed (1 to 90) |
| `archive_copies` | true | keep a dated copy of each card chart |
| `plan_charts` | true | draw the plan charts |
| `dpi` | 110 | the drawing resolution (72 to 220) |

## Retention

```sh
osa_services sip charts prune [--core NAME] [--data DIR] [--days N] [--dry-run] [--now UTC_SECONDS]
```

Two folders under the output root, nothing else:

| Folder | Removed |
|---|---|
| `screeners/sip/reports/archive/charts` | a dated copy whose date in the name is more than `retention_days` days before today |
| `screeners/sip/reports/charts` | a chart not redrawn for `retention_days` days (by file time): a ticker that left the lists |

Only regular `*.svg` and `*.png` files with chart names are touched. Links, folders and any other file are left alone.
A chart folder that is a link, or that resolves outside the data folder, refuses the run. `--dry-run` lists what would
go. The job `sip_chart_retention` runs it at 20:40 (off as shipped).

## Tests

`python/tests/test_sip_charts_svg.py` parses each SVG with `xml.etree` and checks it against values computed in the test
from the same inputs with the engine's layout constants: the size, the plot frames, each level line's row and colour,
each candle's x and top, the tick labels, the timeline rows and windows, the click map, and the pages linking the
`.svg` files. The inputs are the synthetic fixtures (`sip_synth`, `sip_pages_synth`, `lists_synth`) and the engine's
own chart test pick. `python/tests/test_charts_plot.py` checks the figure model: ticks, labels, dashes, the crop, text
anchors and baselines, and the same figure giving the same bytes.
