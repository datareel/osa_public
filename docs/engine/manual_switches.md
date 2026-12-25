# Manual switches

A manual switch is a rule that is off by default and is only on when someone turns it on by hand in a core's
`core.json`. Nothing turns one on by itself: no default, no script, no other setting. This page lists each switch,
its off value, how to turn it on, and the dated items that are not switches.

Python twin: [Manual switches](../manual_switches.md)

* **Rules cores only.** A switch acts on the rules day cores (sip_rules and its short side, simple_rules). An AI core
  (ai_trader, hold_ai) never has one, even when its core.json sets it: AI cores make their own rules. Manual orders
  are never touched by them either. The hold cores (tam_rules, fam_rules) and the edge cores (edge_rules, their own
  orders) do not read them.
* **No rule on the stock price.** None of these switches looks at what a stock costs.
* **How to turn one on.** Edit the core's `$OSA_PROD_DATA/cores/<core>/core.json` and set the key in its `"settings"`
  object; the core picks it up on its next cycle, without a restart ([Configuration](configuration.md)). A bad value
  is refused and the core keeps its last good config. To turn it off again, remove the key or set the off value.
* **Checked.** CTest `manual_switches` (`osa_prod/cpp/tests/test_manual_switches.cpp`) checks that every switch is off in the
  build's defaults: the trade settings, the AI settings and the repo's `etc/news_hot.json`. Each switch has its own
  test (below). A new manual switch is added to that test and to this page.

## The switches

| Switch | What it does | Off (default) | Turn it on (core.json `"settings"`) | Test |
|---|---|---|---|---|
| `entry_types_off` | A new entry from a named entry rule is refused; a working entry is kept. | `[]` | `"entry_types_off": ["confirm_break"]` | test_executor `entry_types_off_refuses_the_named_entry_rule` |
| `momentum_fade_block` | A long entry waits while the last hour moved 15% or more and the 5 minute MACD is fading. | `false` | `"momentum_fade_block": true` (with `"momentum_fade_move_pct"`, default 15, and `"momentum_fade_decline_bars"`, default 3) | test_tech_checks `momentum_fade_block_off_and_on`, `momentum_fade_block_holds_the_buy` |
| `max_target_r` | A target farther than N R from the entry is pulled in to N R. | `0` | `"max_target_r": 3` | test_executor `max_target_r_pulls_the_targets_in` |
| `max_loss_r` | A held position whose open loss reaches N times its planned risk is closed at the market. | `0` | `"max_loss_r": 1` | test_executor `max_loss_r_closes_the_position_at_n_r` |
| `max_order_pct_adv` | An entry of more shares than N % of the stock's 20-day average daily volume is refused. | `0` | `"max_order_pct_adv": 1` | test_switches |
| `cancel_entries_at_cutoff_live` | The entry cutoff below also cancels a live core's working entries at its last entry time. | `false` | `"cancel_entries_at_cutoff_live": true` | test_executor `entry_cutoff_cancels_a_working_entry` |
| `ai.own_short_levels` | An AI short in virtual needs only its sale price (an AI setting, in the `"ai"` block, not `"settings"`). | `false` | `"ai": {"own_short_levels": true}` | test_ai_cores |
| `recheck` (etc/news_hot.json) | The news hot list checks a reaction watch again on the 1 minute bars. A data root setting, not a core one. | `false` | `"recheck": true` in `$OSA_PROD_DATA/etc/news_hot.json` | test_news_hot |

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

On, a long row waits (it is offered again each minute, as the technical entry checks do,
[Technical entry checks](tech_checks.md)) while both hold, on the
finished 5 minute bars (the stock's history before the day, when the tech-bars file has it, then the day's own bars):

* over the last 12 bars (the hour), the high is `momentum_fade_move_pct` % (15) or more over the lowest low before it;
* the 5 minute MACD (12, 26, 9) fades: its histogram fell `momentum_fade_decline_bars` (3) bars in a row, or the MACD
  is under its signal now after being over it within the hour.

Fewer than 30 finished 5 minute bars: no check (a missing input never refuses an entry). The decision says
"momentum_fade_block: up N% in the hour, ...". There is no `hod_break_volume` switch: the engine has no
high-of-day-break entry for it to filter (the closest, `tech_entry_choice` 5, already needs its break bar's volume to
be `tech_vol_mult` times the hour's mean).

### `max_target_r`

R is the stop distance as placed (after `min_stop_pct`). The targets are pulled in before reward / risk is checked,
so `max_target_r` may not be under `min_entry_reward_risk` (refused on load). Shorts are mirrored. A simple_rules
core sets its own cap in its `simple` block (`simple.max_target_r`), not here.

### `max_loss_r`

Checked at each finished 1 minute bar of a held position: when the bar closes N R or more against the average cost
(a stop gapped through, or one that does not work outside the regular session), the position's stop and targets are
cancelled and it is closed at the market on the executor's usual exit path (decision `exit`, "max_loss_r: ..."). The
order goes in after that bar, so it fills on the next one. Shorts are mirrored. Virtual, paper and live alike, only
when set.

## Dated items already in

These are not switches: each takes effect from its date, so the days before it replay as they ran.

| Item | From | Where | What |
|---|---|---|---|
| Virtual fill delay | 2026-12-25 04:00 | etc/virtual_fills.json `"order_delay_sec": 75` | a virtual order is filled only by a bar that starts 75 seconds or more after the order was dated (no fill on a price from before the order was written); [Virtual fills](virtual_fills.md) |
| Borrow check of a short sale | 2026-12-25 04:00 | `settings` `"shortable_check_since"` | a rules core's short is refused when the broker's asset list of the day says the stock cannot be sold short; a missing or old list refuses nothing and warns; [Brokers and the live path](brokers_live_path.md) "The borrow check" |
| Entry cutoff | 2026-12-28 04:00 | `settings` `"cancel_entries_at_cutoff_since"` | a rules day core's working entries are cancelled at its last entry time; virtual and paper cores only |
| Entry cutoff on live cores | off | `settings` `"cancel_entries_at_cutoff_live"` | the cutoff on a live core too (the table above) |

## Not a switch: kept on

A core's own standing floor, such as a 20-day dollar-volume floor (`min_avg_dollar_volume_20d`) set in its
core.json, is that core's rule, not a manual switch, and stays on. It is not a rule on the stock price, and the
`manual_switches` test does not check it.
