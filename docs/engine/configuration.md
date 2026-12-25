# Configuration

Every configuration file of the engine: where it lives, what it holds and what happens when it is missing or bad.
Every file is typed and checked on load; an unknown key, a wrong kind, an out-of-range value or a key that looks
like a credential refuses the file, and the last good settings stay in use.

Python twin: [Core settings](../core_settings.md)

## Reviewed copies and running copies

The repository's `etc/` and `cores/` are the **reviewed copies**. The engine reads the **running copies** under
`$OSA_PROD_DATA` (`etc/` and `cores/`); for some files it falls back to the reviewed copy when there is no running
copy. Files the owner sets by hand (the feeds owner, live limits, the live switch) are never in the repository and
never written by code.

Most files are re-read every manager cycle by content hash, so a change applies on the next cycle without a
restart.

## Core files: `cores/<name>/core.json`

One file per core: its model, run mode, broker, declared regime, and a `settings` (day cores), `hold` (TAM / FAM
/ AI hold cores), `ai`, `memory`, `simple`, `live` and `ext_exit` block as its model needs. `cores/registry.json`
(`{"production": "<core>"}`) names the one production core. Every key with its kind, range and default is on the
Python twin's [Core settings](../core_settings.md) page; the files are the same. `osa check FILE` loads one file
through the engine's loader by hand. What changes on the next cycle, and what waits until the core is flat:
[Cores](cores.md).

A change of `virtual_cash` moves the account; record a deposit or withdrawal in `cores/<core>/etc/cash_flows.json`
as well, so the reports do not count it as profit:

    {"schema": "cash_flows/1", "starting_cash": 25000,
     "flows": [{"day": "2026-12-23", "amount": 57500, "note": "deposit"}]}

`starting_cash` is the account before the first flow; a flow counts from its day on (negative: a withdrawal). The
total to today should equal `virtual_cash`; the manager alerts once a day (`cash_flows:<core>:<day>`) when it does
not or the file is not valid. No file: the reports use `virtual_cash`.

### Core settings the engine added

Every key below is optional and off (or its old behaviour) by default; ranges and refusals are the loader's.

| Block | Keys | What |
|---|---|---|
| top level | `model` `edge_rules`, `edge` | the edge cores: `edge.setup` `index_trend` or `runner_short`, nothing else ([Edge cores](edge_cores.md)) |
| top level | `regime_filter`, `prod_regime_filter` | shadow (warn and trade, the default) or enforce, for a dev core and for the production core |
| `settings` | `quote_exits`, `quote_max_age_sec` | a held symbol with no 1-minute bar in a regular-session minute has its exit stop and limits checked against the feed's newest bid / ask (virtual fills at the quote; a PROD core only alerts `quote_exit:...`) |
| `settings` | `liquidity_floor`, `liquidity_floor_refuse`, `liquidity_window_min`, `liquidity_min_bars`, `liquidity_min_dollars` | the thin-stock floor of bars and dollar volume in a window; logged only unless `liquidity_floor_refuse` |
| `settings` | `level2_mode`, `level2_max_age_sec`, `level2_min_bid_ask_ratio` | the Level 2 book check ([Level 2](level2.md)) |
| `settings` | `stop_tiers`, `max_limit_drift_pct`, `max_level_distance_pct`, `short_limit_band_pct`, `reenter_after_unfilled`, `refuse_mixed_direction` | the stop by ATR tiers; a buy limit too far over the price waits; a stop or target too far from the entry is clamped (`levels_clamped`); the short limit band; re-entry after an unfilled entry; the Mixed direction rule |
| `settings` | `trend_bear_frames`, `vwap_max_over_pct`, `toxicity_limit`, `etf_deny`, `etf_allow` | entry filters: charts pointing down, too far over VWAP, the screener's toxicity, funds denied or the only funds allowed |
| `settings` | `min_avg_dollar_volume_20d`, `adv20_source` | long entries of the day rules cores: the 20-session mean dollar volume floor, from the feed's daily bars, else the hourly bar store (`feed_then_store`); the decision names the source (`adv20_src`) |
| `settings` | `halt_cancel`, `halt_wait_min` | an exchange halt cancels a working buy; no entry in the first minutes after trading begins again |
| `settings` | `tech_entry_choice`, `tech_entry_news`, `tech_entry_news_max_age_hours`, `tech_checks`, `tech_macd_*`, `tech_breakout_bars`, `tech_sar_*`, `tech_vwap_bars`, `tech_stochrsi_*`, `tech_rsi_min`, `tech_rsi_max`, `tech_vol_mult` | the technical entry checks ([Technical entry checks](tech_checks.md)); a bad check name is refused |
| `settings` | `entry_price_mode`, `entry_last_pad_pct` | a long entry's buy: the plan's dip price or the last price plus a pad |
| `settings` | `ext_min_stop_pct`, `ext_stop_atr_mult`, `ext_min_reward_risk`, `ext_gap_risk_pct` | outside 09:30-16:00: a wider least stop, a least reward/risk, gap risk added to the size |
| `settings` | `max_positions_per_theme`, `dynamic_positions`, `short_trap` | positions per theme (funds or a sector); fewer positions on a neutral or bearish day; a short on a failed break of the session high |
| `settings` | `pre_list_carry_until` | a pre-market list stock that is not on the regular list joins it when a minute closes over its high after 09:30, until this time (10:30 on `public`, `open_momentum` and the AI Trader day cores) |
| `settings` | `min_price`, `max_price` | 0 means no price rule |
| `settings` | `entry_end`, `flatten_at`, `post_entry_end`, `post_flatten_at` | on an early close day they keep their distance to that day's close |
| `settings` | `cancel_entries_at_cutoff_since`, `cancel_entries_at_cutoff_live` | from that US Eastern time ("2026-12-28 04:00" by default, "" never) a rules day core's working entries are cancelled at the day's last entry time (`entry_end` or the earlier flatten; `post_entry_end` for an extended-hours core), decision `entry_cutoff`; never AI cores or manual orders; a live core only with the `_live` switch |
| `settings` | `max_order_pct_adv` | the day rules cores: an entry over this % of the stock's average daily volume in shares is refused (`liquidity: ...`); 0 off. With `adv20_source` feed_then_store the hourly bar store's 20-day volume is read for it too (also when the volume floor is off) |
| `settings` | `shortable_check_since`, `allow_locate_shorts`, `borrow_list_warn_after` | the borrow check of a short sale: from that US Eastern time ("2026-12-25 04:00" by default, "" never) a rules core's short is refused "not shortable at the broker" when the day's asset list (the broker's shortable flag, kept in the day's `inputs.jsonl` as `borrow`) says it cannot be sold short. A list that is missing or was not refreshed that day is "unknown" and refuses nothing (a missing input never refuses an entry by itself); a list in which every stock is shortable is known ("shortable"). The manager reads the list again each cycle until that day's is there, each reading kept with the first order time it applies to, and warns once after `borrow_list_warn_after` ("04:30", alert `borrow_list:<day>`). `allow_locate_shorts` (false) lets a not-shortable stock through (a paid locate assumed). AI cores are never refused: their status is written in a `borrow` decision. Earlier days replay as they ran ([Brokers and the live path](brokers_live_path.md) "The borrow check") |
| `settings` | `entry_types_off`, `momentum_fade_block`, `momentum_fade_move_pct`, `momentum_fade_decline_bars`, `max_target_r`, `max_loss_r` | the manual switches: off by default, on only when set by hand in a core's settings; rules day cores only, never an AI core or a manual order ([Manual switches](manual_switches.md)) |
| `ai` | `own_short_levels`, `prompt_note` | an AI Trader short in virtual needs only its sale price (stop and target placed when given, no sale price band); one operators' note (at most 1000 characters) appended to the trade and review prompts. Both off / empty by default |
| `ai` | `wake_gap_min`, `timeout_cost_usd` | the news wake ([Cores](cores.md)); what a timed-out call counts toward the cap |
| `ai` | `hold_every_min`, `hold_call_times` | hold_ai: the calls of a day |
| `hold` | `open_at`, `close_delay_min`, `extended_hours`, `sell_on_drop`, `min_price`, `book` | the hold day's steps ([Cores](cores.md) "Hold cores"), the 04:00-20:00 day, selling a plan gone from the book, the price floor, hold_ai's idea book |
| `simple` | `min_price` | no entry under this price. A simple_rules core may not set `exit_trail` or `max_target_r` in `settings` either: its `simple` block owns them (`simple.max_target_r`) |

The Python twin's [Core settings](../core_settings.md) page may not list every one of these yet; the engine's
loader is the reference.

## Files in `etc/`

| File | Running copy missing | Re-read |
|---|---|---|
| `jobs.json` | no jobs (the status shows `jobs_error`) | every cycle |
| `health.json` | built-in defaults | every cycle |
| `ticker_cap.json` | the reviewed copy, else defaults | every cycle |
| `providers.json` | the reviewed copy | at each job run |
| `market.json`, `sip_gather.json`, `sip_plan.json`, `charts.json` | the reviewed copy | at each run |
| `ready.json` | the reviewed copy | at each check |
| `macro_calendar.json` | the reviewed copy | at each core's day start |
| `ocacore_site.json` | the site export writes nothing | at each export |
| `key_map.json` | the reviewed copy | when keys are loaded |
| `lists/etf_leverage_overrides.json` | the reviewed copy | at each list build |
| `broker_network.json` | the reviewed copy (off) | before every broker call |
| `feeds_owner.json` | the older stock program owns the feeds (the safe default) | at each fetch |
| `feeds.json` | the reviewed copy (the catalog: every provider in use) | when the file changes (every reader, no restart) |
| `rate_limits.json` | the reviewed copy | at each request |
| `webull_depth.json` | the reviewed copy | at each Level 2 shadow run |
| `broker_switches.json` | every broker live switch off (no Level 2 read) | at each Level 2 shadow run; set by the owner only |
| `live_limits.json`, `live_switch.json` | no paper or live core can run | every cycle |
| `output_root.json` | the data services write to `$OSA_PROD_DATA/staging/osa_data` | at each run |
| `replication.json` | replication is off | at each send |
| `audit_anchor.json` | anchoring is off | at each anchor run |
| `notify.json` | nothing is delivered; the report says so; `alerts_push` off (phone alerts logged "would push") | at each send |
| `takeover_gates.json` | every owner gate counts as not set | at each takeover check |
| `trader_page.json` | the trader page's defaults | at each report |

### jobs.json

`{"jobs": [...]}`, one entry per scheduled job: `name`, `command` (the program and its words, run without a shell),
`kind` (`scheduled` or `service`), `days` (`trading`, `weekdays`, `daily` or a list of day names), `at` (times, or
`open±N`, `close±N`, `post_end±N`), `every_min` with `from` / `to`, `timeout_sec`, `catchup_min`, `restart`
(services), `enabled`, `fail_alert_after`, `heartbeat_file` with `stale_sec` (services), and the documentation keys
`description` and `old_cron` (the older program's crontab line it replaces). Every job and its times:
[Manager and jobs](manager_jobs.md).

### health.json

| Key | Default | Meaning |
|---|---|---|
| `refusal_check_at` | 11:00 | from this time a core with every entry refused is flagged |
| `refusal_min` | 20 | refusals needed, with no entry placed |
| `alert_daily_cap` | 3 | alert lines per key per day |

### ticker_cap.json

| Key | Default | Meaning |
|---|---|---|
| `mode` | shadow | `off`, `shadow` (log and count only) or `enforce` (refuse the entry) |
| `max_dollars_per_ticker` | 16500 | the dollars all cores together may have in one ticker (0: no cap) |
| `max_cores_per_ticker` | 2 | how many cores may be in one ticker at once (0: no cap) |

### providers.json

Schema `providers/1`. One block per data type under `services` (`quotes`, `screener`, `fundamentals`, `news`,
`options`, `calendar`): its `chain` (an ordered list of providers, each with `name`, `title` and `paid`), its
`supplements` (sources polled beside the chain), and `probe_sec` / `probe_cap_sec` (how often a resting provider
is tried again). See [Data providers](data_providers.md).

### market.json

`feed`: `every_sec`, `recent_days`, `history_period`, `prior_period`, `index_symbols`, `bars_chain`,
`bars1m_keep_days`, `sip_cache`, `sip_cache_symbols`, `htf_refresh_sec`, `alert_after_failed_polls`.
`quotes`: `band_pad`, `keep_days`, `avg_volume_filter`, `retries`. See [Market data](market_data.md).

### sip_gather.json

The SIP run's inputs and the plan's model settings: the screens (the table exports, the free screens, the movers
and gainers screens with their volume, price and change floors), the candidate counts, the price band, the bar
history and intraday interval, the news hot list, the day trade, session and short list sizes and minimum scores,
the technical gate, the ETF / premium / employees / crowdfunding lists in effect, the macro tag, the chart switch
and resolution, retries and download pacing, and `keep_runs` (how many run folders the driver folder keeps). See
[SIP plan](sip_plan.md).

### sip_plan.json

Schema `sip_plan/1`, one key: `legacy_columns`. True keeps the older program's add-price and entry-style columns
in the plan files; false writes them in the one-entry form the engine trades.

### charts.json

| Key | Default | Meaning |
|---|---|---|
| `retention_days` | 7 | how long dated chart copies are kept |
| `archive_copies` | true | write a dated copy of each card and timeline |
| `plan_charts` | true | draw the session plan charts |
| `dpi` | 110 | the chart resolution |

### ready.json

Schema `ready_config/1`: whether the readiness check may probe providers and brokers (`live_probes`,
`broker_probes`), the first broker whose key names it checks, the disk floors (`disk_warn_gb`, `disk_fail_gb`), the
freshness limits of the bars, news, options feed and site files with their hours, the AI command's time limit, the
job name prefixes that count as fetchers, the services and providers to check, the key files to look for, and the
site pages to read (a base address, a time limit and the pages with their freshness limits). See
[Readiness](readiness.md).

### macro_calendar.json

Schema `macro_calendar/1`: `events`, each `{"date", "time", "name", "major"}` (US Eastern). Only `major` events
pause the cores that have `pause_on_major_event` on. Loaded strictly: one bad event refuses the file.

### ocacore_site.json

What the site export may show: whether the AI Trader row is shown, which core is the AI row, each core's public
code name, and the words that must never appear in an exported file. The code names are the only core names the
site shows. See [Site export](site_export.md).

### key_map.json

Schema `key_map/1`: for each data source, the key store record that holds its key. Names only, never a value.

### broker_network.json

Schema `broker_network/1`, `enabled` (false as shipped). While it is off, no broker call leaves the process. The
running copy, when present, counts first.

### replication.example.json

The shape of `etc/replication.json`: `enabled`, `databases`, the `backup` block (`command`, the command that reaches
the backup node, and `timeout_sec`), `batch` and `max_lag`. Copy it to the data root and turn it on only when a
standby exists ([Memory and replication](memory_replication.md)).

### audit_anchor.example.json

The shape of `etc/audit_anchor.json`: `enabled` and the anchoring `methods` (a timestamp proof, the site's seal
file, a git repository of your own). See [Audit](audit.md).

### lists/etf_leverage_overrides.json

Per ticker, `leverage` and `inverse`: corrections to the ETF list where the source data is wrong.

### output_paths.txt

The older program's output paths the engine writes after the hand-over, one per line, relative to the output root.
The takeover backs each one up before the engine writes there.

### Files the owner sets by hand

| File | Shape |
|---|---|
| `feeds_owner.json` | `{"schema": "feeds_owner/1", "owner": "old_osa" \| "osa"}`; missing or bad means the older program owns the feeds |
| `live_limits.json` | the hard ceilings of every paper / live core ([Brokers and the live path](brokers_live_path.md)) |
| `live_switch.json` | `{"<core>": "live" \| "paper" \| "off"}` |
| `output_root.json` | the folder the data services write to after the hand-over |
| `notify.json` | schema `notify/1`: the absolute paths of the push and mail programs reports are handed to |
| `takeover_gates.json` | schema `takeover_gates/1`: the owner's go for each takeover gate |

## Environment

| Variable | Default | What |
|---|---|---|
| `OSA_PROD_DATA` | `osa_prod_data` in the home folder | the data root |
| `OSA_DATA` | `osa_data` in the home folder | the shared stock data root; the data services write inside it only once `etc/output_root.json` names it (after the hand-over), else read only |
| `OSA_OOA_DATA` | | the options project's shared files, read only |
| `OSA_REPO` | the checkout it was built from | where the manager finds `osa_prod/cpp/bin`, `cores/`, `etc/`, the prompts (`osa_prod/cpp/prompts`) |
| `OSA_LAG_SEC` | 75 | seconds after a minute ends before the manager trades it (A180) |
| `OSA_ARCHIVE` | `osa_data_archive` in the home folder | the replay archive |
