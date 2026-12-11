# OSA hold plans (`osa_hold`)

The plan engine shared by **OSA TAM** (the top 10 swing trades: days, weeks, possibly months) and **OSA FAM** (the
top 10 long holds: months or years). It is a port of the OCA TAM / FAM plan engine (open_crypto
`python/oca_cip/oca_cip/hold`) to US stocks.

A model scores stocks and proposes levels:
- `python/osa_tam/osa_tam/swing.py` (TamModel): trend, momentum against SPY, setup and room to run.
- `python/osa_fam/osa_fam/longhold.py` (FamModel): company fundamentals, value and long-term health.

This package turns the levels into a dated plan, keeps every plan in a plan book, follows it hour by hour and writes
the pages.

> Not financial advice. Output is a rules based estimate from public market data.

## A plan

| Part | TAM swing trade | FAM long hold |
|---|---|---|
| Entry zone and buy-by | half the full size, by the 3rd (BUY) or 7th (PULLBACK) daily close | half the full size, by the 10th (BUY) or 40th (ACCUMULATE) daily close |
| Average down 1 and 2 | a quarter each, only before Sell 1 | a quarter each, only before Sell 1 |
| Sell 1, 2, 3 | each with an expected date (ETA) | each with an expected date from the long-term trend pace |
| Stop | any daily trade under it; moves to break-even after Sell 1 | a **weekly close** under it |
| Time limits | a time stop (sell if Sell 1 is not reached by then) and a max hold of 126 trading days | quarterly reviews and a max hold of 1260 trading days |
| Cooldown after a stop or SELL | 3 trading days | 14 trading days |

- A plan keeps its levels and dates until it closes.
- Warnings are WATCH, TRIM or SELL, each with the time it fired. Only closes after the entry count. A SELL closes a
  bought plan and cancels a waiting one.
- A plan still waiting for its entry is cancelled when its stock leaves the top 10. A bought plan stays ("still
  open") until it closes.
- Times are US Eastern. The daily close is 16:00 ET on an NYSE trading day (`market_days.py` knows the holidays and
  early closes), and the weekly close is the last trading day of the week.

## Runs

| Run | When (cron) | What it does |
|---|---|---|
| Full | after the close on weekdays | the pool, every stock scored on daily bars, the top 10, new plans, the warnings, the watch lists |
| Follow (`--follow`) | every hour of the session | re-reads only the stocks with an active plan; their hourly bars move the plans (fills, sell points, stops) and the pages are written again |

Watch lists: every `profiles/<user>/watchlists/*.txt` gets its own plan book (`profiles.py`, the default user is
`openstock`). A watch list stock gets a plan when the model rates it a buy, and its sell warnings either way. Watch
list tickers stay under their profile and are never part of the public top 10.

The models' `after_run(runner, tickers)` hook is called with the top 10, the active plans and the watch list tickers
before any page is written: TAM writes the detailed report of each, FAM the fundamentals report, so the cards can link
to them.

## Pool

`universe.py` builds the stock pool (`--pool-source`, default `auto`):
1. the screener tables OSA SIP already saved (`~/osa_data/proc/stock_market_data`, up to 96 hours old),
2. the screener subscription export, when its token is set,
3. the Nasdaq stock screener,
4. the seed list `seed_pool.txt`.

Then the gates: price, market cap and dollar volume, ranked by dollar volume (TAM) or market cap (FAM).

## Files

Under `~/osa_data/screeners/<key>` (`<key>` is `tam` or `fam`):

| File | Contents |
|---|---|
| `reports/<key>_top10.html` / `.inc.html` | the page: the top 10 cards, plans still open, closed plans, all stocks |
| `reports/<key>_top10.csv` | the top 10 with every level, date and warning |
| `reports/<key>_candidates.csv` | every analyzed pool stock, best first |
| `reports/<key>_plans.json` | the plan book |
| `reports/<key>_rows.json` | every analyzed stock of the last full run, for the follow runs |
| `reports/<key>_summary.json` | run time, counts and the top 10 tickers |
| `reports/archive/<key>_<kind>_<stamp>.*` | each run's page and CSV files (`--keep-runs`, default 60) |
| `css/osa_hold.css` | the stylesheet |

Under `~/osa_data/profiles/<user>/reports/<key>`: `<list>.html` / `.inc.html` / `.csv` / `_plans.json` per watch list,
and `watchlists.json` (each list's name, tickers and run time) for the website's Profiles page.

Daily and hourly bars are downloaded in batches for the whole pool once per run and kept in memory for that run.

## Modules

| Module | Purpose |
|---|---|
| `market_days.py` | trading days, NYSE holidays, the 16:00 ET daily close and the weekly close |
| `data.py` | daily, weekly and hourly bars, batch downloads of the whole pool |
| `universe.py` | the stock pool |
| `plans.py` | plan creation, tracking and the plan book |
| `profiles.py` | the profiles' watch lists |
| `report.py`, `htmlkit.py` | the HTML pages |
| `run.py` | one model run (full or follow) |
| `cli.py` | the shared command line of `osa_tam_swing_trades.py` and `osa_fam_long_holds.py` |
| `marketdata.py`, `storage.py`, `logsetup.py` | market data, atomic writes and locks, logging |

## Tests

```bash
cd python/osa_hold && python3 -m unittest discover -s tests     # offline
cd python/osa_tam  && python3 -m unittest discover -s tests     # includes the swing trade model
cd python/osa_fam  && python3 -m unittest discover -s tests     # includes the long hold model
```

The models' tests use the offline provider in `tests/hold_fakes.py`.
