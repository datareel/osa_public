# AGBRF: adjustable goal based risk factor

Status: implemented in `osa_sip/broker/agbrf.py`, wired into the SIP trader (`trader.py`), on by default
in every mode (dry run first). Settings are the `goal_*` fields of `trade_settings.json`.

## Idea

Trading is driven by an earnings goal for a period, not left open ended. Over trading kills a day trader's
profits and under trading never gets anywhere, so the goal decides both how much each trade risks and when
to stop:

- **Closer to the goal, less risk. Further from it, more risk** (up to a cap).
- **Goal met: stop.** No new entries until the next period.
- **Excess carries over** into the next period, which then needs less, so it starts with less risk.
- **Losing capital lowers the goal** in proportion; winning it back restores the original goal.

The period is `daily`, `weekly` (default), `monthly` or `yearly`.

## The numbers

Notation: `G` the goal (`goal_amount`), `C0` the base capital (`goal_base_capital`), `C` the capital at
today's open (`C0` plus every day's P/L since `goal_start`), `w` the win rate, `R` the average win / loss.

| Quantity | Formula |
|---|---|
| Edge per $ risked | `E = w * R - (1 - w)` (defaults 0.5 and 1.5: E = 0.25). E <= 0 refuses to run |
| Goal after drawdown | `G' = G * min(1, C / C0)` |
| Period target | `T = G' - carry_in` |
| Left at today's open | `L = T - period P/L before today` |
| Today's target | `D = min(L / trading days left incl. today, goal_max_day_multiple * G' / trading days in period)` |
| Risk per trade | `r = (D - today's P/L) / (entries left today * E)` |
| Bounds | `goal_min_risk <= r <= min(max_risk_per_trade, goal_max_risk_pct% * current capital)` |
| Carry out | `clamp(period P/L - T, 0, goal_max_carryover_pct% * G)`; a shortfall is not carried |

Today's P/L includes the open positions at their last price. The trader sizes each entry with `r` in place
of `max_risk_per_trade` (shares = risk / (average entry - stop), still capped by `max_position_dollars`,
exposure and settled cash). Every other limit, the daily loss kill switch included, still applies.

The day multiple keeps a bad week from being chased: on Friday, 1000 behind on a 1000 week, today's target
is 400 (2 x 200), not 1000.

## When it stops new entries

Checked every cycle and before each entry, in this order. Exits of open positions always keep running, and
stops 1-3 also cancel working entry buys.

1. Capital under `goal_min_capital_pct`% of the base capital (default 50%).
2. Period goal met (P/L >= target): until the first trading day of the next period.
3. Today's share met (`goal_stop_on_day_target`, default on): until tomorrow.
4. The over trading guard, one cap per session since each session trades differently:
   `goal_trades_pre` (default 5) pre-market, `goal_trades_regular` (25) regular session and
   `goal_trades_post` (3) after hours. An entry counts in the session its buy was placed in, once it fills
   or while its buy works; a buy cancelled unfilled gives the slot back. Reaching a session's cap blocks
   new entries only: unlike stops 1-3 it does not cancel the working buys (cancelling them gave the slot
   back, so the next cycle placed a new entry and the cap churned through `max_orders_per_day`).

## Projections

`osa_sip_trader.py goal --mode dry_run` prints today's state and a grid: for each trading day of the
period (yearly: the first day of each month), the risk per trade at the open for a range of period P/L so
far, from minus the whole target to plus the whole target. It also says what the period is expected to
make if every trade risks the cap (`cap * E * trades a day * days`), whether that reaches the target, and
how many full-risk losses in a row reach the capital floor. It reads the ledgers only, so it needs no
credentials. `status` shows the one-line state too, and every change of risk or stop is a `goal` line in
the day's ledger.

Example with the defaults ($10k, $1000 a week, the 2% cap of 200 binds):

```
Risk per trade at the open, by week P/L so far:
                 -1000      -667      -333         0       333       667      1000
Mon 2026-10-26    180.00    186.67    193.33    200.00    177.78     88.89      stop
Wed 2026-10-28    180.00    186.67    193.33    200.00    206.67    148.15      stop
Fri 2026-10-30    180.00    186.67    193.33    200.00    206.67    213.33      stop
At the cap every trade, the week is expected to make 750.00: the target is NOT reachable at the risk cap.
```

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `goal_enabled` | true | false: the plain `max_risk_per_trade` sizing of v1 |
| `goal_period` | weekly | daily / weekly / monthly / yearly |
| `goal_amount` | 1000 | dollars per period (owner: $1000 a week on $10k) |
| `goal_base_capital` | 10000 | capital the goal is set for |
| `goal_start` | '' | YYYY-MM-DD the accounting starts ('' = the first ledger of the mode) |
| `goal_trades_per_day` | 3 | entries a day the risk is sized over (no longer a cap) |
| `goal_trades_pre` / `goal_trades_regular` / `goal_trades_post` | 5 / 25 / 3 | new entries allowed per session |
| `goal_win_rate` / `goal_reward_risk` | 0.5 / 1.5 | assumed; tune from the paper results |
| `goal_min_risk` | 10 | risk floor while trading is allowed |
| `goal_max_risk_pct` | 2 | risk cap, % of current capital (and never over `max_risk_per_trade`) |
| `goal_max_day_multiple` | 2 | today's target at most 2x the plain daily share |
| `goal_max_carryover_pct` | 50 | most of the goal an excess carries |
| `goal_stop_on_day_target` | true | also stop for the day once today's share is made |
| `goal_min_capital_pct` | 50 | capital floor, % of the base capital |

Each mode keeps its own history (its own ledger folder), so dry run P/L never counts toward paper or live.

## Limits of this version

- Trading days are weekdays; a market holiday counts as a day with no P/L.
- Win rate and reward:risk are fixed settings. A later version can estimate them from the ledgers.
- The trader defaults were raised with this version to fit $10k of capital (owner's choice, 2026-10-23):
  `max_risk_per_trade` 200 (= the 2% cap), `max_position_dollars` 3300, `max_total_exposure` 10000,
  `max_daily_loss` 500. A `trade_settings.json` on the machine still overrides them. Live trading (still
  off in code) should start with its own small limits, as the broker design's rollout says.
- At 50% wins and 1.5x win size, $1000 a week on $10k needs about 270 risk a trade; at the 200 cap the
  week is expected to make about 750, so the projection marks the goal not reachable on plan.

> Not financial advice. A goal does not make a strategy profitable; it limits how much it trades.
