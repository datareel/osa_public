# Manual switches

A manual switch is a rule that is off by default and is only on when someone turns it on by hand in a core's
`core.json`. Nothing turns one on by itself: no default, no script, no other setting. This page lists each switch,
its off value, how to turn it on, the twin's test of it, and the dated items that are not switches.

Production engine: [Manual switches](engine/manual_switches.md)

* **Rules cores only.** A switch acts on the rules day cores (sip_rules and its short side, simple_rules). An AI core
  (ai_trader, hold_ai) never has one, even when its core.json sets it: AI cores make their own rules. Manual orders
  are never touched by them either. The hold cores (tam_rules, fam_rules) and the edge cores do not read them.
* **No rule on the stock price.** None of these switches looks at what a stock costs.
* **How to turn one on.** Edit the core's `$OSA_PUBLIC_DATA/cores/<core>/core.json` and set the key in its
  `"settings"` object; the core picks it up on its next cycle, without a restart ([Core settings](core_settings.md)).
  A bad value is refused and the core keeps its last good config. To turn it off again, remove the key or set the
  off value.
* **Checked.** The engine's CTest `manual_switches` (`osa_prod/cpp/tests/test_manual_switches.cpp`) checks that every
  switch is off in the build's defaults: the trade settings, the AI settings and the repo's `etc/news_hot.json`. A new
  manual switch is added to that test and to this page. The twin's `python/tests/test_manual_switches.py` checks the
  same for the twin: every switch is off in `TradeSettings`, in `AiSettings`, through the loader for a core file that
  names none, and in the repo's `etc/news_hot.json`; each switch's own test is in the table below.

## The switches

| Switch | What it does | Off (default) | Turn it on | In the twin | Test |
|---|---|---|---|---|---|
| `max_order_pct_adv` | An entry of more shares than N % of the stock's 20-day average daily volume is refused. | `0` | `"max_order_pct_adv": 1` in `"settings"` | yes | `python/tests/test_switches_b.py` (`test_max_order_pct_adv_refuses_an_order_over_the_volume`) |
| `cancel_entries_at_cutoff_live` | The entry cutoff below also cancels a live core's working entries at its last entry time. | `false` | `"cancel_entries_at_cutoff_live": true` in `"settings"` | yes (the twin has no live core, so it never acts) | `python/tests/test_trading.py` (`test_entry_cutoff_leaves_a_live_core_by_default`) |
| `ai.own_short_levels` | An AI short in virtual needs only its sale price (an AI setting, in the `"ai"` block, not `"settings"`). | `false` | `"ai": {"own_short_levels": true}` | yes | `python/tests/test_ai.py` (`test_ai_short_levels_ship_off`) |
| `recheck` (etc/news_hot.json) | The news hot list checks a reaction watch again on the 1 minute bars. A data folder setting, not a core one. | `false` | `"recheck": true` in `$OSA_PUBLIC_DATA/etc/news_hot.json` (else the repo's copy is read) | yes | `python/tests/test_news_hot_recheck.py` (`test_off_leaves_the_hot_list_as_before`) |
| `entry_types_off` | A new entry from a named entry rule is refused; a working entry is kept. | `[]` | `"entry_types_off": ["confirm_break"]` in `"settings"` | yes | `python/tests/test_trading.py` (`ManualSwitchesExecutor.test_entry_types_off_refuses_the_named_entry_rule`) |
| `momentum_fade_block` | A long entry waits while the last hour moved 15% or more and the 5 minute MACD is fading. | `false` | `"momentum_fade_block": true` (with `"momentum_fade_move_pct"`, default 15, and `"momentum_fade_decline_bars"`, default 3) | yes | `python/tests/test_tech_checks.py` (`test_momentum_fade_block_off_and_on`, `test_momentum_fade_block_settings`, `test_momentum_fade_block_holds_the_buy`) |
| `max_target_r` | A target farther than N R from the entry is pulled in to N R. | `0` | `"max_target_r": 3` in `"settings"` | yes | `python/tests/test_trading.py` (`ManualSwitchesExecutor.test_max_target_r_pulls_the_targets_in`) |
| `max_loss_r` | A held position whose open loss reaches N times its planned risk is closed at the market. | `0` | `"max_loss_r": 1` in `"settings"` | yes | `python/tests/test_trading.py` (`ManualSwitchesExecutor.test_max_loss_r_closes_the_position_at_n_r`) |

The last four are in the twin's Python the same way (`python/osa/settings/settings.py` loads and checks them, `python/osa/trading/executor.py` applies `entry_types_off`,
`max_target_r` and `max_loss_r`, `python/osa/cores/tech_checks.py` and `sip_rules.py` the momentum fade). The engine's
tests of the same rules are in `osa_prod/cpp/tests/` (test_executor, test_tech_checks). The rules below are the same
in the twin and the engine.

### `entry_types_off`

The names are the entry rules an entry comes from (the executor's entry source), the same names the decisions use:

| Name | Entries from |
|---|---|
| `sip_plan` | a SIP list row bought at its plan levels (the usual long entry of a sip_rules core) |
| `confirm_break` | a row bought on a confirmation break (`confirm_entry` on) |
| `sip_short_plan` | a short list row sold short at its levels (a sip_rules core with `plan_side` short) |
| `short_trap` | a short sold on a failed break of the session high (`short_trap` on) |
| `simple_rules` | a simple_rules core's entries |

Any other name is refused when the file is loaded. A refused entry's decision says
"entry type NAME off (entry_types_off)".

### `momentum_fade_block`

On, a long row waits (it is offered again each minute, as the technical entry checks do) while both hold, on the
finished 5 minute bars (the stock's history before the day, when the tech-bars file has it, then the day's own bars):

* over the last 12 bars (the hour), the high is `momentum_fade_move_pct` % (15) or more over the lowest low before it;
* the 5 minute MACD (12, 26, 9) fades: its histogram fell `momentum_fade_decline_bars` (3) bars in a row, or the MACD
  is under its signal now after being over it within the hour.

Fewer than 30 finished 5 minute bars: no check (a missing input never refuses an entry). The decision says
"momentum_fade_block: up N% in the hour, ...". There is no `hod_break_volume` switch: the engine has no
high-of-day-break entry for it to filter.

### `max_target_r`

R is the stop distance as placed (after `min_stop_pct`). The targets are pulled in before reward / risk is checked,
so `max_target_r` may not be under `min_entry_reward_risk` (refused on load). Shorts are mirrored. A simple_rules
core sets its own cap in its `simple` block (`simple.max_target_r`), not here.

### `max_loss_r`

Checked at each finished 1 minute bar of a held position: when the bar closes N R or more against the average cost
(a stop gapped through, or one that does not work outside the regular session), the position's stop and targets are
cancelled and it is closed at the market on the executor's usual exit path (decision `exit`, "max_loss_r: ..."). The
order goes in after that bar, so it fills on the next one. Shorts are mirrored. Every run mode alike, only when set.

## Dated items already in

These are not switches: each takes effect from its date, so the days before it replay as they ran.

| Item | From | Where | What | In the twin |
|---|---|---|---|---|
| Virtual fill delay | 2026-12-25 04:00 | etc/virtual_fills.json `"order_delay_sec": 75` | a virtual order is filled only by a bar that starts 75 seconds or more after the order was dated (no fill on a price from before the order was written); [Brokers](brokers.md) | yes |
| Entry cutoff | 2026-12-28 04:00 | `settings` `"cancel_entries_at_cutoff_since"` | a rules day core's working entries are cancelled at its last entry time; virtual and paper cores only | yes |
| Entry cutoff on live cores | off | `settings` `"cancel_entries_at_cutoff_live"` | the cutoff on a live core too (the table above) | yes |
| Borrow check of a short sale | 2026-12-25 04:00 | `settings` `"shortable_check_since"` | a rules core's short is refused when the broker's asset list of the day says the stock cannot be sold short | yes: the twin reads the stock project's copy of the list and makes no broker call ([Core settings](core_settings.md) "Short selling") |

## Not a switch: kept on

A core's own standing floor, such as a 20-day dollar-volume floor (`min_avg_dollar_volume_20d`) set in its
core.json, is that core's rule, not a manual switch, and stays on. It is not a rule on the stock price.

> **Note:** This is not financial advice. The twin is software for data analysis and education.
