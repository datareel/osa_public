# OSA SIP trader: design

Revision 4 (2026-10-29): renamed from the Webull broker module design. The trader is broker neutral; Webull
is the first broker API in its stack (`osa_sip/broker/apis/webull.py`, see docs/sip_trader/README.md).

Status: **implemented for `off`, `dry_run` and `paper` in PR #27** (`osa_sip/broker/`, `osa_sip_trader.py`).
Live mode is designed below but off by default (the per-broker live switch, docs/safeguards.md). API facts are in
`webull_openapi_notes.md`.
Revision 3 (2026-10-25): the live path is built behind the gate (see "Live, as built" at the end).
Revision 2 (2026-10-21): updated with the owner's answers (cash account, trend-driven exits and entries,
2FA on, RHEL 10 workstation now and AWS later; since 12/2026 the cloud node is the backup node, not AWS).

## Goal

Turn the SIP **day trade top 10** (`~/osa_data/screeners/sip/reports/sip_daytrade_top10.csv`: buy start,
add, stop, targets 1 to 4, entry style, intraday trend cycle) into Webull orders, **paper (sandbox) first**,
with hard safety limits and a kill switch, and a deliberate, separate step to go live.

Non-goals for v1: shorts (a cash account can't short anyway), options, extended-hours entries, trading
anything that isn't on the current day trade list.

## Shape

The trader is a **separate process**, like `osa_sip_quote_poller.py`. The analyzer never places orders, and
a broken broker module can't break the screener or the website.

```
python/osa_sip/
  osa_sip_trader.py            # entry script (cron + manual commands)
  osa_sip/broker/
    __init__.py
    settings.py                # TradeSettings dataclass + env loading
    webull_client.py           # thin wrapper over the Webull SDK (the only file that imports webull.*)
    strategy.py                # trend reads -> entry mode and exit mode (pure, no I/O)
    planner.py                 # day trade rows + strategy -> order intents (pure, no I/O)
    risk.py                    # limits, settled cash, kill switch checks (pure, no I/O)
    ledger.py                  # append-only JSONL journal and state of our orders (state() cached until the
                               # next record; a torn last line gets a newline before the next append)
    trader.py                  # the cycle: read plan, refresh trend, check risk, preview, place, manage, flatten
  tests/test_broker.py         # fake client, no network
```

`webull-openapi-python-sdk` is an **optional** dependency (`requirements-trading.txt`), imported lazily in
`webull_client.py`, so the analyzer keeps working without it.

## Modes

| Mode | What happens | Host |
|---|---|---|
| `off` (default) | Nothing. The script exits | none |
| `dry_run` | Builds intents, runs every risk check, writes the ledger, **no API calls** | none |
| `paper` | Real calls to the sandbox paper account | `api.sandbox.webull.com` |
| `live` | Real money | `api.webull.com` |

`live` needs **all three**: `--mode live` on the command line, the broker's live switch `on`
(`automate/osa_trader.sh switch webull --mode live --on --confirm "LIVE WEBULL"`), and live credentials (below). Missing any one means the script refuses to run, never a weaker check.
The host is picked from the mode in code, never from config, so paper keys can't reach the live host or
the other way round.

## Credentials (environment only)

| Variable | Use |
|---|---|
| `WEBULL_PAPER_APP_KEY`, `WEBULL_PAPER_APP_SECRET` | sandbox keys (paper mode) |
| `WEBULL_LIVE_APP_KEY`, `WEBULL_LIVE_APP_SECRET` | production keys (live mode only) |
| `WEBULL_PAPER_ACCOUNT_ID`, `WEBULL_LIVE_ACCOUNT_ID` | optional; else the first account from the account list, logged |
| `WEBULL_OPENAPI_TOKEN_DIR` | 2FA token file dir; default `$OSA_DATA/trading/webull/<mode>/token`, created `0700` |
| `trading/live_switches.json` | the live switch (off / view / on; 12/10/2026, replaced `OSA_WEBULL_LIVE`) |
| `OSA_TRADING_DISABLED=1` | global off switch (same effect as the kill file) |

Rules:
- No command-line flags or config-file fields for keys or secrets, so they never show in `ps`, shell
  history, logs or the repo. Same pattern as `FINVIZ_AUTH_TOKEN`.
- On the workstation they live in `~/.config/osa/webull.env` (mode `0600`, outside git), sourced by the cron
  wrapper. On the backup node the same variable names come from the encrypted secrets store
  (`automate/drsecrets.sh`, standby store without live keys) at start; the module itself only ever reads the environment, so nothing changes in code.
- The token dir is always set explicitly. The SDK default is `./conf/token.txt` relative to the working
  directory, which would land inside the repo. `.gitignore` also gets `conf/token.txt` as a backstop.
- A log filter redacts the key/secret values and the `x-access-token`/`x-signature` headers; the SDK file
  logger stays off.

### 2FA

The docs say a token is needed only when 2FA is enabled **for the API application**, which is a separate
setting from the 2FA on your Webull login. Since you didn't tick it when applying, the key will most likely
work without a token, but the code handles both cases the same way:

1. Run `osa_sip_trader.py check --mode paper` (then `--mode live`) by hand at the workstation.
2. If Webull wants a token, it texts a code and the Webull App shows a prompt (or Menu > Messages >
   OpenAPI Notifications > Check Now). Approve within 5 minutes; the SDK waits and saves the token.
3. Cron then reuses the stored token. A token unused for 15 days in a row goes `INVALID`; the daily
   `check` in cron keeps it alive and the trader trips the kill switch (no orders) if it is ever asked to
   re-verify unattended.

Sandbox tokens are valid by default, so paper mode never needs the phone.

## Cash account rules

No PDT limit applies to a cash account, but every buy must be paid with **settled** cash (US stocks settle
T+1). Buying with unsettled sale proceeds and selling before they settle is a good faith violation; a few of
those in 12 months gets the account restricted. So:

- Before each buy, `risk.py` reads settled cash from `get_account_balance` and the order cost (plus the
  remaining scale-in chunks) must fit in it. The exact balance field for settled / available-without-GFV
  cash is checked on the paper account first and pinned in the notes.
- Proceeds from today's sales are **not** reused today. The ledger tracks each day's buys and sells, so the
  trader also refuses a buy that would only fit by counting today's proceeds, even if the balance call lags.
- `max_total_exposure` is capped at settled cash at the start of the day.
- Every cycle tracks the cash as it trades: the broker's settled cash, unsettled cash and cash balance, and
  the ledger's own start-of-day settled cash, today's buys, working buys, today's sale proceeds (unsettled
  until T+1) and what a new buy may still spend. A `cash` line goes into the day's ledger whenever one of
  them changes; the cycle summary ends with `cash settled ..., unsettled ..., spendable ...` and `status`
  shows the whole view.

## Settings (`TradeSettings`, defaults sized for $10k of capital, see `agbrf_design.md`)

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `off` | see Modes |
| `max_position_dollars` | 3300 | cost of one full position (all chunks) at the planned prices |
| `max_risk_per_trade` | 200 | hard ceiling on the dollars lost if the stop hits with every chunk filled; AGBRF sets the actual risk under it |
| `max_total_exposure` | 10000 | open positions + working buys, never above start-of-day settled cash |
| `max_open_positions` | 3 | |
| `max_orders_per_day` | 150 | every place/replace counts (an entry takes about 4-5: 3 buy legs plus exits) |
| `max_daily_loss` | 500 | realized + unrealized today; trips the kill switch |
| `min_day_trade_score` | 55 | only the strongest picks |
| `min_price` / `max_price` | 1 / 200 | |
| `max_limit_drift_pct` | 3 | refuse if a buy limit is more than 3% above the last quote |
| `entry_window` | 09:35 to 15:30 ET | no new entries outside it (`entry_start` / `entry_end`) |
| `flatten_at` | 15:55 ET | exit everything the bot opened |
| `symbol_denylist` | empty | never trade these |
| `max_api_errors` | 5 | consecutive errors trip the kill switch |

Loaded from `$OSA_DATA/trading/trade_settings.json`. The loader rejects any key named like
`*key*`/`*secret*`/`*token*`. The safety limits can only be raised by editing the file, not by a flag in a
cron line.

## Strategy: trend-driven entries and exits

The trader refreshes each pick's intraday read every cycle with `osa_sip.intraday.analyze` on fresh 5 minute
bars (same `quotes.resolve_bars` source the analyzer uses), because the trend changes after the morning
report is written. Inputs: `Intraday_Trend`, `Peak_Broken`, `Selloff_Type`, `Entry_State`, plus the daily
`Direction`, `Day_Trade_Score`, `Collapse_Risk`, `Reward_Risk`.

### Entry mode (how to buy)

| Read | Entry mode | Orders |
|---|---|---|
| **Strong downtrend, likely to continue**: intraday `Bearish` and still making lower lows, or `Selloff_Type` `Exhausted` | **Buy the bottom** | Nothing is placed while it is falling. Once price reaches the add zone (`Add_Price`) **and** the trend cycle shows a bottom (a higher low or VWAP reclaim, `Selloff_Type` `Bounce likely`), buy the full size at that level in one order. If it breaks the stop first, skip the ticker for the day |
| **Downtrend bottoming out**: `Selloff_Type` `Bounce likely`, or `Holding` with a higher low | **Scale in** (v1 levels) | Three chunks of a third: `Buy_Start`, `Add_Price`, and a flush level halfway from `Add_Price` to `Stop_Exit` |
| **Not in a downtrend**, `Entry_Style` `Full size` | **Full size** | One buy at `Buy_Start` |
| **Not in a downtrend**, `Entry_Style` `Scale in` | **Scale in** | Same three chunks as above |

Size is set for the whole planned position: `shares = floor(min(max_risk_per_trade / (average planned
entry - Stop_Exit), max_position_dollars / average planned entry))`, split into the chunks. The stop always
covers everything filled so far.

### Exit mode (how to sell)

| Read | Exit mode | Orders |
|---|---|---|
| **More upside predicted**: daily `Direction` `Bullish`, intraday trend not `Bearish`, `Peak_Broken` false, sell-off not `Exhausted`, `Reward_Risk` at least 1.5 (decided when the first shares fill) | **Split** | Half at `Sell_Target_1`, half at `Sell_Target_2`. After Target 1 fills, the stop on the rest moves up to the average entry |
| **Weak uptrend**: anything else | **All at Target 1** | Whole position at `Sell_Target_1` |

The exit mode is re-checked every manage cycle. If a Split trade weakens before Target 2 (`Peak_Broken`
becomes true or `Selloff_Type` turns `Exhausted`), the Target 2 sell is replaced down to Target 1, or to the
last price if Target 1 is already behind it. A weak trade is never upgraded to Split after entry.

### How it maps to Webull orders

- Each buy chunk is a `NORMAL` `LIMIT` `DAY` `CORE` buy with its own `client_order_id`.
- Exits use Webull's stock **`OCO`** pairs: a `LIMIT` sell at the target and a `STOP_LOSS` sell at the stop
  for the same shares, where a fill on one cancels the other. That way the profit sell and the stop never
  commit the same shares twice.
  - All at Target 1: one OCO for the whole position (Target 1 / stop).
  - Split: two OCOs, half each (Target 1 / stop and Target 2 / stop). When the Target 1 half fills, the
    other OCO's stop leg is replaced up to the average entry; a downgrade replaces its limit leg down.
  - Scale in: each filled chunk gets its OCO(s) as it fills, so the stop always covers everything held.
- The plain `MASTER` bracket (buy + target + stop in one request) is kept as an option for the simple
  Full size / All at Target 1 case. Both forms are tried on the paper account before live.
- `preview_order` before every `place_order`; any preview error means no place.

## Order flow (one cycle, every 5 minutes)

1. **Gate.** Mode not `off`; kill switch clear; weekday; the plan CSV is from today's session (its stamp),
   else stop. New buys only inside `entry_window`.
2. **Refresh.** Re-read the plan, fetch fresh 5 minute bars, recompute the trend reads above.
3. **Plan.** `planner.intents(rows, strategy, settings)` filters by score, price, denylist, daily
   `Direction != Bearish`, and produces buy chunks and exit orders.
4. **Idempotency.** `client_order_id = "osa" + yyyymmdd + ticker + leg` (hashed to at most 32 chars), so a
   re-run, or a second machine running by mistake, gets Webull's duplicate rejection instead of a second order.
   The ledger is checked first.
5. **Risk.** `risk.check(intent, account_state, ledger)`: settled cash, exposure, open positions, orders
   today, daily loss, limit drift vs last quote. Every refusal is logged with its reason.
6. **Place / manage.** Place new buys, refresh our orders with `get_order_detail` (within the 2 per 2 s query
   limit), record fills, resize the stop and profit sells, apply exit downgrades. A ticker that drops off a
   refreshed top 10 before any chunk fills has its buys cancelled.
7. **Flatten** at 15:55 ET: cancel every open order we own, then market-sell any position we opened today.
   Positions we didn't open (by ledger) are never touched.

Every step appends one JSON line to `$OSA_DATA/trading/webull/<mode>/<date>.jsonl`: intent with its entry and
exit mode and the trend reads behind them, risk result, preview, place response, status changes, fills,
refusals. That file is the audit trail and the source of "what we own".

## Goal based risk (AGBRF)

The risk per trade and when to stop entering come from an earnings goal: see `agbrf_design.md`.

## Kill switch

- **Per mode:** each mode has its own switch, `$OSA_DATA/trading/KILL_<mode>` (dry_run, paper, live): a mode's
  errors and losses trip only its own, so a paper error never stops live. `$OSA_DATA/trading/KILL` blocks
  every mode (`kill` without `--mode`). `unkill --mode X` clears KILL_X; `unkill` alone clears KILL.
- **Trip:** `osa_sip_trader.py kill --mode X [--flatten]` creates `KILL_X` (with reason and time),
  cancels all open orders we own, and with `--flatten` market-sells our positions. `OSA_TRADING_DISABLED=1`
  has the same blocking effect without the cancels.
- **Auto-trip:** daily loss over `max_daily_loss`, `max_api_errors` consecutive errors, a position mismatch
  (the broker shows fewer shares than the ledger says the trader holds, e.g. sold by hand), a 401/403, or
  a failed connect (which is what an unattended token re-verification turns into).
- **Effect:** checked at the start of every cycle and again right before each buy. No new buys while the
  file exists; protective exit orders for shares already held, cancels and flatten still run.
- **Clear:** only by hand, `osa_sip_trader.py unkill`, which prints the trip reason first. Never automatic.

## Order guard (broker/order_guard.py, 2026-11-11: the Knight Capital lesson)

Two hard guards at the submit chokepoints (Trader `_place` / `_replace` / `_cancel`, ShortTrader `_place` /
`_cancel`, ManualTrader `_place` / `_replace` / `_cancel`), whatever rule or loop asked for the order:

- **Order-rate cap.** Every place (each order in it), replace and cancel takes a slot in the mode's rolling counter,
  `$OSA_DATA/trading/<api>/<mode>/order_rate.json` (atomic write under `order_rate.json.lock`; each cycle and fast
  pass is its own process). Over `order_cap_per_min` in any 60 s or `order_cap_per_10min` in any 10 min the request
  is not sent, the ledger gets an `order_guard` line and `KILL_<mode>` trips with category `order_cap` (clear by
  hand on paper, live and virtual). Sells and cancels keep a reserve to twice the cap, so the kill switch's cancels
  and the protective sells still go out. Defaults: paper 30 / 90 (paper peak 10/27-11/10: 15 a minute, 32 in 10
  min), live never looser than `live_order_cap_per_min` 15 / `live_order_cap_per_10min` 40 (5 live ladders of 3 at the open), virtual 600 / 3000 in
  the trader's clock (a replay's own minutes). 0 = off.
- **Position count before a buy.** The broker's positions plus its working buys (and the ledger's), as tickers. A
  buy of a new ticker at `max_broker_positions` (30; live at most `live_max_broker_positions` 25, the owner's own
  holdings count; never below the trader's own books) is refused; the broker showing more positions than the cap
  trips the kill switch. One open entry a ticker: `max_entry_buys_per_ticker` (4: a ladder is 3, an add 1) working
  entry buys at most. The broker's positions unreadable = no buy.

The C++ side places no orders: the C++ trader manager starts only `osa_trader.sh` commands, osamon's trader
control runs `osa_trader.sh kill / unkill / flatten`, osa_manual_trade runs `osa_sip_manual_trade.py` /
`osa_trader.sh manual`, so every order goes through the Python guard.

## Commands

```
osa_sip_trader.py check   --mode paper     # credentials, token, account list, balance; places nothing
osa_sip_trader.py cycle   --mode paper     # every 5 minutes, 09:35-15:50 ET
osa_sip_trader.py flatten --mode paper     # 15:55 ET
osa_sip_trader.py status  --mode paper     # our orders, positions, today's P&L, settled cash, kill state
osa_sip_trader.py kill [--flatten] / unkill
```

Options for running on another machine later: `--plan-file PATH` (default
`$OSA_DATA/screeners/sip/reports/sip_daytrade_top10.csv`) and `--data-dir`.

## Deployment

**Now: the RHEL 10 workstation, same cron as the analyzer.**
- A venv for the trading extra (`python3 -m venv ~/osa_venv_trading`; RHEL 10's Python 3.12 is inside the
  SDK's 3.8 to 3.14 range).
- `automate/osa_trader.sh` sources `~/.config/osa/webull.env`, activates the venv and runs one command,
  the same way the quote poller is run. A `flock` on `$OSA_DATA/trading/trader_<mode>.lock` stops overlapping cron
  runs of one mode (paper and live never wait on each other).
- The trader works out US Eastern time itself (`zoneinfo`), so the workstation's local time zone doesn't
  matter. Cron lines run a little wide and the trader's own clock gates do the rest.

**Later: the backup node (originally planned for AWS, now a standby node).**
- Same script and same variable names; secrets come from `automate/drsecrets.sh` instead of the env file,
  and `$OSA_DATA` points at the server's data directory.
- If the analyzer and the trader end up on different machines, `--plan-file` points at a copy of the plan
  (synced file). The stale-plan gate and the deterministic `client_order_id` protect against
  a late copy or both machines running at once.
- systemd timers can replace cron there; nothing in the module depends on cron.

## Tests

`tests/test_broker.py` with a `FakeTradeClient` in `tests/fakes.py` (no network, no SDK needed):
entry and exit mode for each trend read, Split downgrade, sizing across chunks, settled-cash check
including "today's proceeds don't count", each risk limit, entry window and stale plan gates, kill switch
trip/clear and its check right before place, idempotent re-run, flatten touching only our positions, live
mode refusing without each of the three arms, secrets redacted from logs, settings loader rejecting
secret-like keys.

## Rollout

1. **Dry run** a week: ledger only, compare intents with what the report said.
2. **Paper** two weeks or more on the sandbox; check fills, entry and exit mode choices, and P&L against the
   validation backtest. Confirm the settled-cash field and the stop/profit-sell quantity handling here.
3. **Live, tiny:** `max_position_dollars` 100, `max_open_positions` 1, `max_daily_loss` 25.
4. Raise limits by hand in the settings file once live matches paper.

## Decisions (from the owner, 2026-10-21)

1. Account: **cash**. No PDT counter; settled-cash and good faith rules instead.
2. Exit: **split half at Target 1, half at Target 2 when more upside is predicted; all at Target 1 when the
   uptrend looks weak.**
3. Entry: **buy the bottom when a downtrend looks strong and likely to continue; scale in at the v1 levels
   when it looks to be bottoming out.**
4. 2FA: on for the Webull login; the API application's 2FA box was not ticked, so a token is probably not
   needed. The first manual `check` run settles it.
5. Runs on the RHEL 10 workstation with the analyzer for now, built so it can move to a cloud server later (now the backup node).

> Not financial advice. Automated trading can lose money quickly; paper first.

## Live, as built (2026-10-25)

Owner's answers (2026-10-25): **cash account**; **$100 a position in pre-market, day and after hours**, with the
**number of positions varying by market conditions and remaining capital**; production keys exist.

- `WebullBroker` runs `paper` or `live`. Live needs `WEBULL_LIVE_ACCOUNT_ID` (no first-account guess) and keeps
  its own token dir (`trading/webull/live/token`; `WEBULL_OPENAPI_TOKEN_DIR` is paper only).
- While the live switch is not `on` the live broker is read-only (and while it is `off` it is not made at all): preview / place / replace / cancel raise
  `TradeConfigError` before any request. `check` and `status` (`cli.READ_ONLY`) skip the live gate.
- `check` prints the account record (type), the balance fields, positions, open orders, host and token dir.
  Pinned on the sandbox 2026-10-25: `account_type` `CASH` (`account_class` `INDIVIDUAL_CASH`), USD asset fields
  `settled_cash`, `unsettled_cash`, `cash_balance`, `buying_power`.
- Live `cycle` / `flatten` refuse unless the account shows as `CASH` (`cli.require_cash_account`), so the PDT
  rule never applies. Settled cash is the lower of `settled_cash` and `cash_balance - unsettled_cash`, and
  today's proceeds are never reused, so every buy is paid with settled funds and no good faith violation can
  come from the trader's own trades.
- `TradeSettings.live_settings()`: `live_position_dollars` 100 (also in extended hours: `ext_size_factor` 1),
  `live_max_positions` 5, `live_max_risk_per_trade` 25, `live_max_daily_loss` 25, `live_max_orders_per_day` 30,
  exposure at most 5 x $100. Other settings (entry windows, extended_hours, AGBRF) are shared with paper.
- Positions by conditions (`conditions.py`, `dynamic_positions`, on for live, off for paper by default): slots =
  round(5 x market factor x score factor), at most held + what the settled cash still pays for. Market factor
  from SPY's current session (above VWAP and not down: 1.0; under VWAP and down 0.5%+: 0.3; else 0.6). Score
  factor from the average of the last 5 final scores of this session (`sip_session_scores.json`), else the
  confidence level: 60+ 1.0, 40-60 0.6, under 40 0.3, none 0.6. Each change is a `positions` ledger line.
- Note: AGBRF's session caps (`goal_trades_pre` 5, `goal_trades_regular` 25, `goal_trades_post` 3) still cap
  new entries in every mode.
- Cron: live lines are in `osa_models_prod2.crontab`, commented out.

Live overnight (an option, off: `live_night` and the live switch `on` both required, broker/night.py, docs/automation/osa_news_manager.md). Before `live_night` is ever turned on, know two limits: (1) `live_night_exit: carry` is not a true overnight hold: selling starts at 03:59 in the overnight session and continues from 04:00 through the pre-market and into the regular session until it fills. (2) `max_daily_loss` does not count the night ledger: overnight, only `news_night_max_loss` (which trips the news kill switch and sells) and the regular kill switch apply.

Go-live (only after the owner says go): the live switch on with its typed confirm (docs/safeguards.md), the
live cron lines on, installed with `osa_update.sh update --remote server --crontab ...`.
