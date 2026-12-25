# Outputs

Other programs read the stock engine's files: the options project, the trading tools and the website. This page is
that contract: for each file, which twin program writes it and who reads it. What the twin reads is on
[Inputs](osa_inputs.md).

Production engine: [Site export](engine/site_export.md)

**Rule: these files do not change.** The paths, names and bytes are the engine's. A port keeps them byte-equal (the
parity tests), or the reader moves with it in a reviewed change.

## Where the twin writes them

The data services write the same files, with the same paths relative to the data root, into the **output root**:

- the folder named in `$OSA_PUBLIC_DATA/etc/output_root.json` (`{"schema": "output_root/1", "root": "/abs/path"}`),
  which in the twin must be inside the twin's own data folder;
- else the staging root, `$OSA_PUBLIC_DATA/staging/osa_data`.

`--out DIR` on a command overrides both. A data service refuses to write inside the stock project's folder it reads.
Paths below are relative to the output root.

## Market data

| File | Writer |
|---|---|
| `market/feed/<day>/bars.jsonl`, `market/feed/writer.json`, `market/feed/state.json` | `market replay feed` |
| `var/osa_sip/cache/bars1m/<day>/<SYM>.json`, `mtf/`, `htf/` | `market replay feed` |
| `var/osa_hold/<m>/bars_latest.json` | `market replay history` |
| `screeners/sip/quotes/<day>.csv` | `market replay quotes` |
| `market/snapshots/<feed>/<epoch>.json`, `market/snapshots/assets.json` | `market replay snapshots` |
| `var/osa_sip/scan/alpaca_scan.json` | `market replay gainers` |
| `var/stock_market_data/*_stock_table_*.csv`, `var/osa_screener/universe.*` | `market replay screener` |
| `market/inputs/inputs.json` | `market replay fundamentals` |
| `var/osa_fam/fundamentals/<T>.json` | `market replay fam-fundamentals` |
| `all_stocks/<SYM>/*.csv`, `all_stocks/summary_reports/all_stocks_summary.csv` | `market replay tam-report` |

Details: [Market data](market_data.md).

## SIP plan

| File | Writer |
|---|---|
| `screeners/sip/reports/sip_daytrade_top10*.csv`, `sip_daytrade_short_top10*.csv`, `sip_movers_<phase>.csv`, `sip_candidates.csv` | `sip run` |
| `var/internal/screeners/sip/reports/...` | `sip run` (the internal twins) |
| `screeners/sip/reports/archive/<name>_<stamp>.csv` | `sip run` |
| `screeners/sip/gainers/alpaca_gainers.json` and its history copy | `sip run` |
| `all_stocks/osa_sip_last_update.txt` | `sip run` |
| `screeners/sip/validation/sip_confidence.*`, `sip_session_scores.*` | `sip validate`, `sip confidence`, `sip session_scores` |
| the site fragments (`*.inc.html`) | `osa_services sip run`, `osa_services sip pages` ([SIP pages](sip_pages.md)) |

Details: [SIP plan](sip_plan.md), [SIP confidence](sip_confidence.md).

## TAM / FAM plans

| File | Writer |
|---|---|
| `screeners/<m>/reports/<m>_plans.json`, `<m>_top10.csv`, the pages | `hold tam\|fam run\|follow` |
| `profiles/<user>/reports/<m>/...` | the same (the watch lists) |
| `fam/...` | `hold fam run` (the company reports) |

Details: [Hold plans](hold_plans.md).

## Lists

| File | Writer |
|---|---|
| `var/osa_sip_run_cpp/etf_effective.json`, `premium_effective.json`, `asset_names.json` | `lists build` |
| `screeners/sip/reports/sip_daytrade_top10_night.csv`, `sip_daytrade_night.inc.html` | `lists night build` |
| `picks/requests.jsonl`, `picks/active.json` | `lists picks` |

Details: [Lists](lists.md).

## News

| File | Writer |
|---|---|
| `db/news/store/<day>/news.jsonl`, `news/watch.json`, `news/bus/*` | the news contract writer |
| `news/hot/*` | `news hot` |
| `db/news/calendar/<day>/calendar.jsonl` | `news calendar` |
| `news/facts/facts.json` | `news facts` |

Details: [News service](news_service.md).

## The website

`osa export site` writes the trader cores' results for the website's stocks page: one file,
`$OSA_PUBLIC_DATA/website/staging/ocacore/osa_cores.json` (schema `ocacore-site/1`). It reads only the twin's own
files and writes only that file; the upload is not part of the twin.

- **Code names only.** The site config, `$OSA_PUBLIC_DATA/etc/ocacore_site.json`, names which cores are
  published and under which code name: `{"show_ai": true, "ai_core": "ai_trader", "code_names": {"public": "phobos",
  "ai_trader": "deimos"}}`. A core with no code name is left out, never shown under its own name. No site config, or a
  bad one, writes nothing.
- **Rule based vs AI.** The registry's production core is published as the rule based trader; the AI core only when
  `show_ai` is true. An AI core is never published as the rule based trader, and a rules core never as the AI trader.
- **No names.** No AI model or vendor name and no person's or core's name reaches the file. Trade reasons that name
  one are replaced, and a last check over every string of the finished file refuses to write it if any is left.
- **Never a replay.** Only real recorded days are published. A day folder whose journal or decisions hold a record
  with an `origin` (a replay) is never read, and the export notes it.

## Trade ledgers

`python/osa/manager/ledger_export.py` writes the stock project's trade ledger format from the twin's journals, so the
trading tools' compare reads both the same way: the production core's ledger and one per other SIP or AI core, in the
stock project's key order and text.
