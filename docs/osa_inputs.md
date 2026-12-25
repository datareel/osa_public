# Inputs

The twin's cores make no market-data call. They read the files the stock project and the options project already
write, read only, from `OSA_PUBLIC_OSA_DATA` and `OSA_PUBLIC_OOA_DATA`. This is the contract: if one of these
files changes, the twin's reader and its tests change with it.

Production engine: [Configuration](engine/configuration.md)

Code: `python/osa/store/market_source.py`, `python/osa/store/options_lean.py`, `python/osa/hold/plans.py`. Tests:
`python/tests/test_store.py`, `python/tests/test_hold.py`.

## What the cores read

| Input | Path under the stock project's data | Format |
|---|---|---|
| 1-minute bars, per day per symbol | `var/osa_sip/cache/bars1m/<YYYY-MM-DD>/<SYM>.json` | a JSON array of `{"t", "o", "h", "l", "c", "v"}`, UTC times |
| SIP plan rows, per core | `screeners/sip/reports/sip_daytrade_top10.csv` (a core's own folder for another core) | the plan CSV; the cores use `Ticker`, `Buy_Start`, `Stop_Exit`, the targets, the score and a few more |
| the short plan rows | `screeners/sip/reports/sip_daytrade_short_top10[_<phase>].csv` | the short list CSV |
| the TAM / FAM plan book | `screeners/<tam\|fam>/reports/<m>_plans.json` | `{"active": {...}, "closed": [...], "cooldown": {...}}` |
| TAM / FAM daily bars | `var/osa_hold/<m>/bars_latest.json` (`"1d"`), else the newest `all_stocks/<SYM>/<SYM>_bars_<stamp>.csv` | daily bars |
| TAM / FAM 5-minute bars | `market/feed/<day>/bars.jsonl` (`"k": "m"` lines) | JSON lines; a later line of the same bar replaces an earlier one |
| SPY daily closes (the regime) | `market/feed/<day>/bars.jsonl` (`"k": "d"` lines) | JSON lines |
| short interest | `market/inputs/inputs.json` | `{"updated", "symbols": {SYM: {"shortPercentOfFloat", "shortRatio", ...}}}` |

A replay reads a fixture folder instead (`FixtureSource`): `plan.jsonl`, `bars/<SYMBOL>.json`, `decisions.jsonl`,
`regime.json`, `daily.json`.

Known limits:

- The plan CSV is overwritten in place by each run. The manager reads it each cycle and keeps every row it saw with
  the time it first saw it, in the day's `inputs.jsonl`.
- The 1-minute cache keeps only a few days, so a replay fixture must be cut while its day is still there.

## Options lean

The options project writes, for each ticker it polls, `<OOA data>/feed/options/activity/<day>/<SYM>.json` (schema
`ooa_options_activity/1`). The twin reads it, never writes it, and sends no request.

| Field | Meaning |
|---|---|
| `epoch` | the write time; a file older than 15 minutes is stale |
| `near_call_volume`, `near_put_volume` | contracts traded today expiring within 7 days |
| `call_volume`, `put_volume` | all expiries the poll covers |
| `flags` | the unusual activity flags |

The lean: the bullish flags are `heavy_call_volume`, `call_buying_at_ask`, `otm_call_buying` and
`near_expiry_calls`; the bearish ones `heavy_put_volume`, `put_buying_at_ask` and `near_expiry_puts`. Net = bullish -
bearish: bullish at 2 or more, bearish at -2 or less, else neutral. The lean is `absent` (with why) when the folder is
not set, or the file is missing, unreadable, of another schema or stale. Absent never blocks a trade.

The manager keeps the lean it read in the day's inputs, so a restart answers the same. See [Core settings](core_settings.md)
for the filter and [AI cores](ai_cores.md) for the lean in the AI context.

## The data services' inputs

The data services read saved answers, not these files: see [Market data](market_data.md), [News service](news_service.md),
[SIP plan](sip_plan.md), [Hold plans](hold_plans.md) and [Lists](lists.md).
