# SIP trader process manager

`automate/osa_trader_manager.sh` runs the SIP trader (Webull is its broker API) instead of the cron
cycle and flatten lines, one manager per account: `--mode paper` and, once live is switched on,
`--mode live`. It is built like the SIP process manager (`osa_sip_manager.sh`): a background process
as you (no root, no systemd), standard library Python on RHEL 8, 9 or 10, a supervisor that restarts
it, and a cron `ensure` line every minute as the backstop.

Code: `python/osa_sip/osa_sip/trader_manager.py`. Tests: `python/osa_sip/tests/test_trader_manager.py`.

## Why

Cron started a trader cycle every 5 minutes and nothing in between. It never missed a cycle (0 skipped
10/27-10/29, the longest run 39 s), but:

- a buy that filled just after a cycle had no exits for up to 5 minutes;
- in pre-market and after hours Webull takes no stop orders, so the trader watches the stop itself,
  and it looked only every 5 minutes (IOVA fell 16.40 to 14.81 inside one bar on 10/29);
- a new SIP list waited for the next cycle.

## What it runs

Each command is a short child process, exactly the `osa_trader.sh` command the cron lines ran, so
the settings, the trader lock, the ledger, the deterministic order ids and the kill switch are all
unchanged. One child runs at a time: flatten first, then cycle or night, then fast.

| Command | When | Time limit |
|---|---|---|
| `cycle` | every 5 minutes on the clock (+2 s), 4:00-19:45, not 15:55; and right after the SIP manager writes a new day trade list, unless a cycle started in the last 45 s or the next one is within 45 s | 280 s |
| `fast` | every 30 s between cycles while the day's ledger shows shares held or orders working (nothing starts otherwise), never within 10 s of a cycle, until 19:50 | 120 s |
| `flatten --scheduled` | 15:55:00 and 19:50:00 (19:55 until 11/13) (each a no-op unless it is the day's own flatten time) | 280 s |
| `night` | overnight news trading (paper with `news_overnight`, `night_cycles` auto): every `night_min` (5) minutes 20:00-04:00 on Sunday-Thursday nights, every `night_fast_sec` (60) while the night ledger holds or works something, in the morning too until it is sold (`broker/night.py`, docs/automation/osa_news_manager.md) | 200 s |

On an early close day (13:00 close, `osa_sip/market_calendar.py`, the SIP manager's `early_closes`) the flattens are at
12:55:00 and 16:55:00, the last cycle at 16:50, the fast passes end at 16:55, and the trader's own HH:MM settings move
the same way (entry_end 12:30, manage_end 12:50, flatten_at 12:55, post_entry 13:05-16:00, ext_flatten_at 16:55;
sessions: regular to 13:00, post to 17:00).

A grid cycle found late (a long child before it) still runs within 240 s of its slot; after that the
next slot takes over.

### The fast pass (`osa_trader.sh fast --mode M`)

For what is held or working only: fresh prices, order status and fills, exits for new fills (OCO pairs
in the regular session, limit targets in extended hours), the watched stop, and the broken-setup cancel
(working buys cancelled once the price reaches the stop). No new entries and no trend refresh: the
cycle does those. When nothing is held or working it exits at once without connecting to Webull.

Prices come from Webull's quote snapshot where the account has it (the paper sandbox does; the live
account returns `MARKET_DATA_NOT_SUBSCRIBED` until the OpenAPI stock quotes subscription is bought),
else from the same Yahoo 5-minute bars as the cycle.

A fast pass's broker errors are recorded in the ledger (`counts: false`) but never count toward the kill
switch's error streak, which would otherwise run 10 times faster. An authentication failure still trips
the kill switch at once.

Its log is one file a day: `$OSAlogs/osa_sip_run_trader_fast_<mode>_<YYYYmmdd>.log`.

### The persistent fast pass worker (`fast_worker`)

Starting `osa_trader.sh fast` every 30 s costs a new Python process each time (1.4 s of CPU before the
pass does anything, plus the Webull SDK client's start, which contacts the host). With `fast_worker` on (the
default `auto` = on for paper, off for live and the other modes; `true` / `false` to choose), the manager
starts one `osa_trader.sh fast-worker --mode M` per mode (`python/osa_sip/osa_sip/broker/fast_worker.py`)
and sends it each pass over a pipe (one JSON line each way). Each pass is exactly the `fast` command: the
trading profile, kill switch, trader lock and ledger are read again from disk every pass (cycles and flattens
still run as their own processes and append to the same ledger), the broker object is new each pass (only the
SDK client is kept), and the node gate is asked by the manager before every pass as before.

- Same per-pass time limit (`timeouts.fast`, 120 s): an overrun stops the worker (SIGTERM, SIGKILL 15 s
  later), the pass is recorded as `timeout`, and the next pass starts a new worker.
- The worker is restarted each new day, when the repository's HEAD changes (a `git pull`), and after any pass
  that did not exit 0 (or when it died); it is stopped while the manager is paused, draining or stopping, and
  it ends by itself when the manager goes away (its input closes). `osa_update.sh` never waits for it.
- History lines of worker passes carry `worker` (its pid) and `cpu` (seconds of CPU of the pass); the state
  file shows `fast_worker` (pid, day, passes). The manager log marks them `[worker]`.
- Measured 2026-10-31 (dry run, a copied paper ledger with 2 held and 12 working): 1,382 ms CPU and 857 ms
  wall a pass as a process, 4 ms in the worker (its first pass ~1 s, the start-up).

## One manager per broker and mode

Brokers trade in parallel: `osa_trader_manager.sh --mode paper --api alpaca start` runs Alpaca's paper
trader with its own state folder (`$OSAvar/osa_sip_trader_manager/alpaca_paper`), logs
(`osa_sip_trader_manager_alpaca_paper.log`) and node gate name; its commands carry `--api alpaca`. Without
`--api` it is WeBull, with the same folders, logs and commands as before. A framework broker (not built
yet) gets no manager: `start` / `ensure` refuse it.

## Commands

```
osa_trader_manager.sh --mode paper start [--foreground]
osa_trader_manager.sh --mode paper ensure                 # cron: start it, or restart it if hung
osa_trader_manager.sh --mode paper stop [--wait SEC]      # the running command finishes first
osa_trader_manager.sh --mode paper status [--json]        # what it is running, the next cycle, the last result
osa_trader_manager.sh --mode paper history [-n N]
osa_trader_manager.sh --mode paper run cycle|fast|flatten # now, when the current command is done
osa_trader_manager.sh --mode paper pause | resume | drain | reload | config
```

`status --json` is the read interface for other tools (the regression models' managers, locally or over
ssh). State: `$OSAvar/osa_sip_trader_manager/<mode>/` (state.json, history.jsonl, heartbeat, control/).
Settings: `config.json` there overrides the defaults in `trader_manager.DEFAULT_CONFIG` (`fast_sec`,
`cycle_min`, `new_list_gap_sec`, `timeouts`, `hang_sec` ...); `reload` re-reads it.

Logs: `$OSAlogs/osa_sip_trader_manager_<mode>.log` (the manager and its supervisor) and
`$OSAlogs/osa_sip_trader_mgr_<mode>_<YYYYmmdd>.log` (every command's output, one line `--- HH:MM:SS kind`
before each).

## Cron and the fallback

```
@reboot    .../automate/osa_trader_manager.sh --mode paper ensure &> .../osa_sip_trader_manager_paper_cron.log
* * * * *  .../automate/osa_trader_manager.sh --mode paper ensure &> .../osa_sip_trader_manager_paper_cron.log
```

The old trader cycle and flatten lines stay in `automate/osa_models_prod2.crontab`, commented, as the
emergency fallback (personal, 2026-10-29), like the old SIP run lines under the SIP manager. To go back:
`osa_trader_manager.sh --mode paper stop`, comment out the two manager lines, un-comment the old ones.
Running both for a while is safe (the trader lock lets one command run at a time) but the cycles bunch up.
The `check` (07:58) and `report` (every 15 minutes) lines stay on cron.

Live: the crontab has commented live manager lines; going live un-comments them (and the live check),
after the broker's live switch is turned on with its typed confirm (docs/safeguards.md).

## One node trades an account (the node gate)

Before each command (cycle, fast pass, flatten, or one asked for by hand) the manager asks the DRCM node
gate, `automate/drtrade_node_gate.sh osa_sip_trader_manager_<mode>`, the same check every OSA crontab
line starts with. Cron asks it only when `ensure` starts the manager, so without this a manager already
running would keep trading on the backup standby after the workstation came back, or on the workstation
while the standby's failback copy is still pending.

- Allowed: the command runs as usual. Refused (exit not 0, or no answer in `gate_timeout_sec`, 25 s;
  the gate's own ssh gives up at 20 s): it does not start, the slot passes as if the manager were paused, and `status` shows
  `Gate: NOT TRADING ON THIS NODE`. The reason is in the gate log (`/var/log/drcm/drtrade_node_gate.log`).
- One answer is used for `gate_check_sec` (60 s): the standby's gate tries ssh to the workstation, so it
  is not asked every second. It is asked only when a command is due, and while idle in the 90 s before a
  flatten (`gate_flatten_ahead_sec`), so a slow standby answer never delays the 15:55 / 19:50 flatten.
- Settings: `gate` = `auto` (default: `<repo>/automate/drtrade_node_gate.sh` when that file exists, else
  no gate), a command path, or `""` for none. Off the DRCM cluster the gate always allows, and
  `DRTRADE_NODE_GATE=off` in the manager's environment skips it.

## Updates and checks

`osa_update.sh` drains each running trader manager with the SIP manager (no new commands; the running
one is waited for), stops them, installs, and starts them again. Its 15:55 / 19:50 flatten guard applies
as before.

The SIP process check (`osa_sip_process_check.sh`) adds rows for each manager that has an `ensure` line:
the process and heartbeat, the 15:55 and 19:50 flatten from its history, and the day's commands.

## Broker request rate (HTTP 429)

On 2026-10-29 Webull answered HTTP 429 (too many requests) from 09:16: every fast pass asked one order
detail per working order (21 orders = 21 calls every 30 s). Since then:

- **One list call a pass** (660c4cb). The trader reads Webull's paged open-orders list once and asks an
  order's detail only for orders missing from it (filled, cancelled or just placed). With 21 working
  orders a fast pass went from 21 calls to 1.
- **Shared rate budget.** One token bucket per account (`trading/webull/<mode>/rate_budget.json`,
  file locked, shared by the cycle, fast passes, flatten and manual runs): 6 tokens, 0.5 a second back
  (30 calls a minute sustained). A fast pass takes a token only while more than 3 are left, else it ends
  ("gave way to the cycle"); the cycle and the flatten wait for a token (at most 20 s). A 429 empties
  the bucket, so every process slows down together.
- **Backoff.** A 429 on a read (order detail, open orders, balance, positions, quotes, account list) is
  retried: first after 2.5 s, then 5, 10, 20 s x 0.5-1.5 jitter (at most 30 s), or the server's
  Retry-After; flatten 4 retries, cycle 3, manual 2, fast pass 1. A place, replace or cancel is never
  retried.
- **Not the kill switch.** A 429 has its own error class `rate`: recorded in the ledger (`counts`
  false), never in the kill switch streak, never blocking `cycle_ok`. 5 or more within 15 minutes log
  one `rate_warning` (ledger + WARNING in the trader log).

## Not yet

- Webull's order event stream (gRPC) instead of the 30 s status poll.
- Handing a day's open positions over between nodes during a fail over or fail back: the node that is
  refused stops managing them at once, and the other node picks them up from the synced ledger when its
  gate allows (after the failback copy on the workstation).
