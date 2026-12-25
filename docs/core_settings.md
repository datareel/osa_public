# Core settings

A core's config is `cores/<name>/core.json`. A change is picked up on the next manager cycle, never by a restart.
This page covers how a change is applied and every key.

Production engine: [Configuration](engine/configuration.md)

## Where a core's config lives

`$OSA_PUBLIC_DATA/cores/<name>/core.json`. The repo's `cores/<name>/core.json` is the reviewed copy. The loader
(`python/osa/settings/settings.py`) checks every key and refuses, with the reason:

- an unknown key;
- a wrong kind or an out-of-range value;
- a broken cross-field rule (for example `min_price` not under `max_price`, or `entry_end` after `flatten_at`);
- a key that looks like a credential, anywhere in the file (credentials never go in core.json).

A refused file never half-applies. The error texts are the engine's, word for word, so the twin and the engine refuse
a file the same way. `osa check FILE` runs the same check by hand.

The twin accepts only `"run_mode": "virtual"` ([Live path](live_path.md)).

## What happens each cycle

At the start of every manager cycle the core host reads each `core.json` and compares its content hash with the last
one it saw:

| The file is ... | What happens |
|---|---|
| unchanged | nothing |
| changed and valid | the new config is used from this cycle; every changed key is logged with its old and new value |
| changed and invalid, or not JSON | the core keeps its last good config and goes on trading; the reason is logged and shown in `var/status.json` |
| the same bad file again | nothing new is logged |
| `enabled` false | no new entries; working entries are cancelled; shares held keep their stops and targets |
| `enabled` true again | the core trades again from the next cycle |
| a new core folder | loaded and started on the next cycle (a bad first file is refused and never started) |
| a removed core | stopped |

Inside a trading day each applied change is also written to the day's `journal.jsonl` as a `config` record, so the
journal shows when the settings changed:

```json
{"type":"config","time":"2026-12-11T09:50:00","enabled":true,"changes":[{"key":"settings.max_risk_per_trade","old":250,"new":100}]}
```

Some settings act a little differently, by design:

- `virtual_cash` moves the day's cash by the difference.
- `model` and `settings.plan_side` pick another strategy. The change applies on the first cycle the core is flat (no
  shares, no working order); until then it is journaled as pending.
- A restart never changes what a day traded on. The day's starting config and every change are kept in its
  `inputs.jsonl`, and the rebuild applies each change at the minute it first applied.

## News veto

| Setting | Kind | Default | Meaning |
|---|---|---|---|
| `news_veto` | bool | false | refuse a long entry on fresh dilution, offering, bankruptcy or delisting news |
| `news_veto_hours` | 1-168 | 24 | how far back the veto looks |
| `news_stale_policy` | `block` or `allow` | none | what to do when the news itself is stale; required when `news_veto` is true |

See [News service](news_service.md) for the veto rules.

## Pause on major events

| Setting | Kind | Default | Meaning |
|---|---|---|---|
| `pause_on_major_event` | bool | false | no new entry from `pause_window_min` minutes before a major macro event to the same number of minutes after; exits always run |
| `pause_window_min` | 1-120 | 15 | the window on each side of the event, in minutes |

The calendar is `etc/macro_calendar.json` (the data folder's copy when there is one, else the repo's), schema
`macro_calendar/1`:

```json
{"schema": "macro_calendar/1",
 "events": [{"date": "2026-12-16", "time": "14:00", "name": "FOMC decision", "major": true}]}
```

`date` is YYYY-MM-DD, `time` HH:MM US Eastern, `name` 1 to 80 characters, `major` true or false. The file is loaded
strictly: one bad field refuses the whole file. A refused or missing calendar pauses nothing; it never blocks
trading. Only the day cores read it; the hold cores do not.

## Options lean filter

| Setting | Kind | Default | Meaning |
|---|---|---|---|
| `options_lean_filter` | bool | false | no long entry when the ticker's options lean is bearish, no short entry when it is bullish |

The lean comes from the options project's shared files, read only ([Inputs](osa_inputs.md)). An absent lean never
refuses an entry. Day cores only.

## One entry per position

A rules core enters a position once: one buy, or one short sale, at the plan's price. There is no add and no
averaging down. An entry offered for a ticker the core already holds is refused with "one entry per position". The
old `add_enabled` key is refused. Exits may be partial. The hold cores average down per plan (below).

## The core switches

Rules a rules core can turn on, one at a time (`python/osa/cores/switches.py`). Each is off by default. A rule whose input
is missing (no ATR, no previous close, no bars yet) never refuses an entry. A rule that depends on the price or the
time makes the row wait; it is offered again each minute.

| Setting | Meaning |
|---|---|
| `price_qty_tiers` | `"PRICE:QTY,..."`: the most shares for a buy at or over PRICE |
| `stop_tiers` | `"3,7,10"`: the stop at the first, second or last % by the row's ATR % (under 6, under 15, else) |
| `target_mode` | `realistic`: targets from the row's resistance or session high, else half and one daily ATR |
| `confirm_entry` | a row that already ran `confirm_min_run_pct` over its buy is bought only on a confirmation break (`confirm_until`, `confirm_vwap`, `confirm_buy_pad_pct`, `confirm_stop_buffer_pct`, `confirm_target_r`) |
| `big_day_gain_pct` | wait while the day's high is this % over the previous close and the price is near that high (`big_day_gain_pullback_pct`) |
| `sub1_min_dollar_volume` | a row priced under one dollar waits for this much dollar volume in the session |
| `max_limit_drift_pct` | a buy limit more than this % over the last price waits |
| `max_order_pct_adv` | number 0-100, 0 (off): the older program's order size limit (`virtual_max_order_pct_adv`): an entry of more shares than this % of the stock's average daily volume is refused, as the older program did (not cut): "liquidity: N shares over X% of the average daily volume M shares (adv20_src feed\|store)". The volume in shares is the 20-day mean of volume x close (from `adv20_source`) over the entry's buy price (with `adv20_source` feed_then_store the hourly bar store's is read for it, also when the volume floor is off); a stock with no 20-day volume is not limited. The day rules cores only (sip_rules and its simple twins); the AI cores never have it |
| `cancel_entries_at_cutoff_since` | "YYYY-MM-DD HH:MM" (US Eastern) or "" (never); default "2026-12-28 04:00": from that time a rules day core's working entry (and the rest of a part fill) is cancelled at the day's last entry time: `entry_end` (or the earlier flatten) in the regular session, `post_entry_end` in the post-market for an extended-hours core (decision `entry_cutoff`); a fill made before it keeps its stop and target. Dated so earlier days replay as they ran. Never the AI cores, never manual orders; virtual and paper cores only, unless `cancel_entries_at_cutoff_live` |
| `cancel_entries_at_cutoff_live` | false: the cutoff above on a live (PROD) core too; it cancels orders at the real broker, so it is the owner's call |

`max_order_pct_adv`, `cancel_entries_at_cutoff_live` and `ai.own_short_levels` are manual switches: off by default
and on only when set by hand ([Manual switches](manual_switches.md)).

### More manual switches

These four are in the engine and in the twin (`python/osa/settings/settings.py`, `python/osa/trading/executor.py`, `python/osa/cores/tech_checks.py`). Each is off
by default; what each does and its test are on [Manual switches](manual_switches.md).

| Setting | Meaning |
|---|---|
| `entry_types_off` | a list of entry rules (`sip_plan`, `confirm_break`, `sip_short_plan`, `short_trap`, `simple_rules`), default `[]`: a new entry from one of them is refused ("entry type NAME off (entry_types_off)"); any other name is refused on load |
| `momentum_fade_block` | false: a long row waits while the last hour of 5 minute bars moved `momentum_fade_move_pct` % (1-1000, default 15) or more and the 5 minute MACD fades (its histogram down `momentum_fade_decline_bars` bars in a row, 1-11, default 3, or a cross under its signal) |
| `max_target_r` | number 0-100, 0 (off), else at least 0.5 and not under `min_entry_reward_risk`: a target farther than this many R from the entry is pulled in to it. A simple_rules core sets it in its `simple` block |
| `max_loss_r` | number 0-20, 0 (off), else at least 0.5: a held position whose open loss at a 1 minute bar's close is this many R or more is closed at the market |

## Short selling

With `settings.plan_side` set to `short`, a `sip_rules` core trades the SIP short list: a short sale limit at
`Short_Entry`, a cover stop at `Stop_Cover`, cover targets at `Cover_Target_1` and `_2`. The long settings apply
mirrored. More keys: `allow_short`, `short_max_positions`, `short_min_score`, `short_size_factor`,
`short_margin_pct`, `short_min_stop_pct`, `short_levels`, `short_low_price`, `short_low_price_size`,
`hard_to_borrow`.

A short sale is checked against the `hard_to_borrow` list, and, as in the engine, against the
broker's asset list of the day (`python/osa/trading/borrow.py`):

| Setting | Meaning |
|---|---|
| `shortable_check_since` | "YYYY-MM-DD HH:MM" (US Eastern) or "" (never); default "2026-12-25 04:00": from that time a rules core's short sale is refused "not shortable at the broker" when the day's asset list marks the stock not shortable. No list from that day read yet: "unknown", and the short is not refused for it. Dated so earlier days replay as they ran |
| `allow_locate_shorts` | false: true lets a stock the list marks not shortable be sold short anyway (a paid locate assumed) |
| `borrow_list_warn_after` | "HH:MM", default 04:30: a day still without its asset list after this time raises one warning, `borrow_list:<day>` |

An AI core's short is never refused: its borrow status is written. Every short entry's status is written once a
symbol and status a day, as a `borrow` decision. The twin makes no broker call: the manager reads the stock
project's copy of the list, `var/osa_sip/cache/alpaca_assets.json` in the stock project's data folder
(`OSA_PUBLIC_OSA_DATA`), read only, again each cycle until that day's list is there. Each reading is kept in the
core's day `inputs.jsonl` as a `borrow` record with the first minute it applies to, so a restart or a replay applies
it to the same minutes. Only a core that may sell short (`allow_short`) is checked. A list file that is not from
the day, or that is empty or unreadable, counts as missing ("unknown": the short is not refused for it, one warning a
day); a list of the day in which every stock is shortable is known. With no stock project folder every status is
"unknown", so no short is refused for borrow; a recorded replay whose inputs have no `borrow`
record makes no check, as the days before the check ran. Tests: `python/tests/test_trading.py` (`Borrow`),
`python/tests/test_manager.py` (`Borrow`), `python/tests/test_settings.py` (`test_borrow_check_settings`).

## Hold cores

A `tam_rules`, `fam_rules` or `hold_ai` core has a `hold` block instead of `settings`: `virtual_cash`,
`plan_dollars`, `max_open_plans`, `max_exposure`, `min_price`, `buy_pad_pct`, `sell_pad_pct`, `start_day`, `open_at`,
`close_delay_min`, `sell_on_drop`, `manual_buys`, `average_down`, `stop_rule` (`plan` or `disaster`),
`stop_wider_mult`, `disaster_stop_pct` and, for `hold_ai`, `book` (`tam` or `fam`). See [Hold plans](hold_plans.md).

## simple_rules cores

A `simple_rules` core has a `simple` block: `min_reward_risk`, `max_target_r`, `partial_r`, `min_price`,
`last_long_entry`, `max_losses_per_day`, `breakeven_r`, `flatten_at`, `long_regimes`, `short_regimes`,
`regime_mode`, `enforce`, `shadow`. The rules are in `python/osa/cores/simple_rules.py`: reward to risk on target 1, the
stop placed and the size from it, the stop to the cost at `breakeven_r`, half sold at `partial_r`, the rest at the
plan's last target capped at `max_target_r`, flat at `flatten_at`.

## Trade memory

The `memory` block turns on trade memory for a core ([Memory](memory.md)): `enabled`, `mode` (`shadow` or
`enforce`), `keys` (which record fields must match), `lookback_days`, `min_samples`, `min_win_rate`, `min_avg_r`
and `action` (`skip` or `half_size`, what enforce does with a poor verdict).

## Regime and review keys

| Key | Meaning |
|---|---|
| `regime` | `bull`, `bear`, `neutral` or `any`: the market the core is built for |
| `regime_filter` | `enforce` holds a dev core to its regime too |
| `prod_regime_filter` | the production core's guard: `shadow` (the default) warns and trades; `enforce` holds its new entries on a day whose regime differs |
| `auto_pause_after_red_weeks` | complete red weeks in a row after which the production core is paused ([Reports](reports.md)) |

## Every key

Top level: `name`, `enabled`, `description`, `run_mode`, `model`, `settings`, `ai`, `osa_core`, `hold`, `memory`,
`simple`, `broker`, `live`, `ext_exit`, `regime`, `regime_filter`, `prod_regime_filter`, `auto_pause_after_red_weeks`.

`settings` (day cores): `virtual_cash`, `max_position_dollars`, `max_risk_per_trade`, `max_daily_loss`,
`max_total_exposure`, `max_open_positions`, `max_trades_per_day`, `max_losses_per_day`, `max_shares`, `min_price`,
`max_price`, `min_day_trade_score`, `min_entry_reward_risk`, `min_stop_pct`, `max_stop_pct`,
`regular_entry_not_before`, `entry_end`, `flatten_at`, `extended_hours`, `pre_entry_not_before`, `pre_entry_end`,
`post_entry_end`, `post_flatten_at`, `entry_ttl_min`, `entry_ttl_away_pct`, `entry_ttl_hard_min`, `missed_entry`,
`no_reentry_after_stop`, `split_min_reward_risk`, `exit_trail`, `trail_activate_r`, `trail_stop_r`,
`trail_closes`, `breakeven_at_r`, the short keys and the borrow keys, the news keys, the switches and the manual
switches, `pause_on_major_event`,
`pause_window_min` and `options_lean_filter`.

`ai` ([AI cores](ai_cores.md)): `backend` (`live`, `api`, `recorded`, `stub`), `model`, `timeout_sec`, `every_min`,
`every_min_ext`, `max_cost_usd_per_day`, `price_in_usd_per_mtok` and `price_out_usd_per_mtok` (the `api` backend's
token prices, both required over 0 with it), `entry_ttl_min`, `marketable_pct`, `window_start`, `window_end`, `prompt_file`, `prompt_note` (one note from the operators added to the end of
the trade and review prompts, at most 1000 characters, empty by default), `own_short_levels` (virtual only: an AI
short needs only its sale price and the short sale price band does not apply to it; off by default), `memory`,
`review_at`, `review_prompt_file`, `max_notes_kb`, `max_setups_kb`, `memory_trades_in_context`,
`memory_share_from`.

`ext_exit` (the exit price outside the regular session): `reprice`, `slippage_pct`, `band_pct`, `ladder_sec`,
`ladder_pct`, `final_pct`, `final_cents`, `final_lead_sec`.

`live` (the engine's live ceilings; the twin never uses them): `max_drawdown_from_peak`, `max_orders_per_minute`,
`max_orders_per_day`.

Each key's kind, range and default are in `python/osa/settings/settings.py`, next to its name.
