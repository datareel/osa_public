# Safeguards: live keys, the live switch, throttles, the kill switch

OSA is free source code (GPL-3.0-or-later, with the additional terms in [NOTICE](../NOTICE)) for data analysis and
research. **It is not investment advice.** It runs on your own computer, with your own broker account and your own
keys, and trades for no one else. **You bear sole responsibility** for any live capital you put at risk, for your
broker's rules and for the security of your keys. The program comes with no warranty (GPL sections 15-17).

As shipped, OSA trades **virtual** accounts and broker **paper** accounts. Live trading is built in but **off**, behind
the safeguards on this page. Every core, the AI (agent) cores included, goes live only behind them (see "AI cores" below).

This repository holds the Python programs (`python/osa_sip/`) and, in `osa_prod/`, the C++ programs; both carry the
same switch, throttles and kill switch with the same files and numbers (Python
`python/osa_sip/osa_sip/broker/live_switch.py`, C++ `osa_prod/cpp/osa_trader/live_switch.h`).

## The live switch

One switch per broker (webull, alpaca, schwab, tradestation) and mode, in the data folder:
`$OSA_DATA/trading/live_switches.json` (written only by the commands below; every change is a line in
`trading/live_switch_log.jsonl`).

| Mode | Levels | Default |
|---|---|---|
| live | `off`: nothing is sent to the live host, not even a read, and the broker's live keys are not even loaded; `view`: read-only calls (account, positions, quotes, the Level 2 book), never a new order; `on`: orders. At every level the trader's kill (`osa_trader.sh kill --mode live`) can still cancel the working orders OSA placed while the switch was on | **off** |
| paper | `on`: orders; `off` (halted): no new order or replace, a cancel still goes | on |

    automate/osa_trader.sh switch status [--json]                                      # every switch and the throttles
    automate/osa_trader.sh switch webull --mode live --view --confirm "LIVE WEBULL"     # reads only
    automate/osa_trader.sh switch webull --mode live --on --confirm "LIVE WEBULL"       # live orders: real money
    automate/osa_trader.sh switch webull --mode live --off                              # never needs a confirm
    automate/osa_trader.sh switch webull --mode paper --on --confirm "PAPER WEBULL"     # paper again after a halt

Turning a switch **up** (off -> view -> on) needs the typed confirm `"LIVE <BROKER>"` (paper: `"PAPER <BROKER>"`);
turning it **down** never does. No test, example or installer turns live on. There is no other live flag: the old
compile-time `LIVE_ENABLED` and the `OSA_WEBULL_LIVE=yes` variable are gone.

Where it is checked (Python): `automate/osa_keys.sh` (a live key loads only while its broker's switch is view or on;
the one exception is the trader's kill, which gets the Webull live keys at every level so it can cancel),
`python/osa_sip/osa_sip/broker/settings.py` `check_mode` (a live order command needs `on`),
`python/osa_sip/osa_sip/broker/cli.py` `make_broker` (the broker is never made while live is `off`, except for the
kill: its broker is made at every level and only its cancels can go; every paper and live broker is wrapped in
`live_switch.GatedBroker`: the switch again, then the throttles, on every order),
`python/osa_sip/osa_sip/broker/apis/webull.py` (read-only unless `on`; the kill's cancels excepted,
`allow_kill_cancels`). The C++ twin in `osa_prod/` does the same in
`cpp/osa_trader/osa_trader.cpp`, `live_switch.h` and `broker_webull.h`. The health checks, the pre-market check 6 and
the preflight step FAIL when a live switch is `on`, as they did for `LIVE_ENABLED = true`. Alpaca, Schwab and
TradeStation live are read-only in code as well (their live order path is not written).

## Throttles

On by default, in `broker/live_switch.py` (and `live_switch.h`), for every real broker (paper and live), on top of the trader's own
limits (`order_cap_per_min`, `max_orders_per_day`, `max_open_positions`, the stop on every entry, the daily loss
limit, ... in the trade settings):

| | per minute, **every** order (places, replaces, cancels; closes too) | per day, **opening** orders |
|---|---|---|
| paper | 30 | 150 |
| live | 5 | 20 |

Risk-reducing orders are counted but never refused by a throttle (review 12/10): a cancel, a stop replace (a stop
raised), a replace of an order placed as a closing one, and a place with no opening order (a protective stop, a target,
a closing sell). When the gate cannot lock or write its log it fails closed for every other order.

A refused order is answered `OSA_GATE_REFUSED` (a reject: the trader logs it and does not resend it at once). You may
set your own numbers in your own copy (`limits.<mode>.max_orders_minute` / `max_opening_orders_day` in
`live_switches.json`); `switch status` flags a limit looser than the default. **Warning:** looser limits let bigger
orders, more orders and bigger losses through before the program stops them.

## The kill switch

    automate/osa_trader.sh halt [BROKER|all] [--mode live|paper|all] [--reason TEXT]

Turns every matching switch off at once (default: every live switch of every broker; `--mode all` also every paper
switch), in the main root and in each core root under `$OSA_DATA/cores/`, with **no confirm**, one log line a root.
The switch step needs no key and makes no broker call: it works with the network or the keys down. On a node the DRCM
node gate says is not the active one it still turns this node's switches off, prints `NOT ACTIVE` and exits 4 (halt
the active node too; the C++ `osa_prod/` scripts, where a node gate is installed).

- `osa_trader.sh halt` (live or all, Webull or every broker) then runs the live trader's kill, which **cancels its
  working orders** (a cancel passes every switch level, nothing new is sent) and **trips the live kill switch**
  (`$OSA_DATA/trading/KILL_live`). The switches go off first, so a slow broker never delays the halt.
  `OSA_HALT_NO_CANCEL=1` skips the kill; exit 5 means the switches are off but the cancel step failed.
- **Resuming live after a halt takes two steps**, both by the person: `osa_trader.sh unkill --mode live` (clears
  `KILL_live`), then the switch with its typed confirm:
  `osa_trader.sh switch BROKER --mode live --on --confirm "LIVE BROKER"`. While `KILL_live` is tripped the live
  trader sends nothing even with the switch on. A paper-only halt (`--mode paper`) needs only the paper switch confirm.
- `automate/kill_all_osa.sh` writes the live kill files, asks the live trader to cancel its working entries (at every
  switch level: an order placed while live was on stays working after a halt), then turns every live switch off.
  `--unkill` clears the kill files; the switches stay off until a person turns one on with its confirm.
- The manual trade window (the Tk window, `automate/osa_manual_trade_gui.sh`, and the C++ `osa_manual_trade` in
  `osa_prod/`) has a red **HALT** button: every live and paper switch off, no confirm, then the live trader's kill
  cancels its working orders and trips `KILL_live` (resume as above: unkill, then the switch confirm). A failed
  cancel step is shown as an error.
- The kill cancels working **entries** only; protective stops and targets of held positions stay at the broker (a
  stop keeps protecting a position). `--flatten` (sell what is held) sends sells only while the live switch is on.

## Keys

- Keys live only in the encrypted secrets database (EPDB, `automate/drsecrets.sh` in `osa_prod/`; unlocked by a password, key file,
  RSA key, smart card or a KMS / vault) and, for session tokens, OSA's encrypted key store (docs/keys.md). No plain
  text key file is shipped or read. Keys reach a program only through its environment, never an argument or a log.
- Live keys are accepted for your own account, only on the primary node and only while the
  broker's live switch is view or on (the trader's kill excepted: it gets the Webull live keys at every level, to cancel).
- Only the agent runs see an AI key (decided 12/11/2026). `automate/osa_ai_keys.sh` keeps `ANTHROPIC_API_KEY` /
  `GEMINI_API_KEY` in **non-exported** shell variables and hands them to the SIP, trader and hold managers over a
  private pipe (`osa_ai_keys_exec`); the manager takes them out of its environment before it starts anything
  (`python/osa_sip/osa_sip/ai_keys.py`). The SIP runs, the trader, uploads and every other child get no key. A job that
  needs one gets that one key only: an AI core's agent run (`osa_core_agent.sh`, `osa_hold_trader.sh agent`) whose
  agent uses an API key, and an AI dev core's own manager; a logged-in CLI agent (`agent.auth` `cli`) gets none.
- **Create trade-only keys:** give the API key the trading permission only, with **withdrawals and transfers turned
  off** wherever your broker lets you choose. OSA never needs to move money.

## No telemetry

OSA sends no crash reports, usage data or any other report anywhere. The gate log (`trading/gate/<day>.jsonl`) and the
switch log hold the order (what, how many, the symbols), the time and the gate's answer, never a key, an account
number or a balance; `python/osa_sip/tests/test_live_switch.py` checks it. (The trader's own day ledgers keep the
paper cash figures its risk checks use; they stay on your computer.)

## Retired: the owner's exception record and the source switch

12/10/2026 (the owner: "retire the owner exception record's code check like OCA and OOA"): there is no
`OWNER_EXCEPTION_TRADE_KEYS.md` record, no `owner-trade-key-exception-` tag check, and no `TRADE_KEYS_ACCEPTED` /
`_ok_trade_keys_accepted` source switch anywhere in the code. A live key is gated only by: the encrypted store (the
environment first, then the store; never a plain file), the primary node only (the backup holds none), and the
per-broker live switch with its typed confirm, the limits, the throttles and the kill switch.

## AI cores

Open question 8.1, **decided 12/10/2026** by the owner (the same key setup for OSA, OCA and OOA): **Option B**. Any
core, an AI (agent) core included, may go live on your own account, behind the same live switch, typed confirm,
limits, throttles and kill switch (`AI_CORES_MAY_TRADE_LIVE = true` in `broker/live_switch.py` (checked by `cores/registry.py` `live_refusal`) and `osa_prod/cpp/osa_trader/live_switch.h`). To flip back to
Option A (an AI core trades virtual / paper only and the live gate refuses it), set that one line false.

### The AI core's hard limits file (required for live entries)

In **live**, an AI core (`Model` `ai_trader`) trades its own plan only under **your** hard limits file,
`<data>/etc/live_safety_limits.json` (`<data>` = the core's data root: `$OSA_DATA` for the main core,
`$OSA_DATA/cores/<name>` for a candidate core). **With no file, or a file that is not a JSON object, every live entry
of that AI core is refused** (decided 12/11/2026; nothing is clamped or resized). The refusal is logged in the day's
live ledger as a `refused` line naming the core, the missing file and how to create it. Exits, stops, cancels and
closing orders are never refused by this rule. Virtual and paper trading are unchanged (no limit but the cash).
The rule is `risk.ai_live_entry_refusal` (`python/osa_sip/osa_sip/broker/risk.py`, called from the trader's entry
loop) and `risk::ai_live_entry_refusal` in `osa_prod/cpp/osa_trader/risk.h`, with the same text.

Create it (owner-only), with your own caps; a key left out means no limit of that kind:

    mkdir -p "$OSA_DATA/etc"
    cat > "$OSA_DATA/etc/live_safety_limits.json" <<'JSON'
    {"max_position_dollars": 1000, "max_total_exposure": 5000, "max_open_positions": 5,
     "max_orders_per_day": 20, "max_risk_per_trade": 50}
    JSON
    chmod 600 "$OSA_DATA/etc/live_safety_limits.json"

The C++ trader (`osa_prod/`) refuses an entry over any of those caps and alerts on the optional
`<data>/etc/live_soft_limits.json`. The Python dev twin checks only that the file is there and is a JSON object (the
caps themselves are not checked by it; its entries still pass the core's own trade settings limits). **Warning:**
looser numbers let bigger orders and bigger losses through.

## A manual statement

As shipped, the program does not place a live trade by itself: every live switch is off. Trading that you set up and
run on your own account (rule-based or an AI core) may go live once you turn that broker's switch on with its typed
confirm, behind the limits, throttles and kill switch.
**You can make any necessary change on your end, with the appropriate warnings:** an AI agent may make such a change
in your own copy when you ask, after warning you first (AGENTS.md lists the warnings); it never reads your key values,
even if you ask. Whatever you change, you answer for the orders your copy sends.

## Regulatory background (not legal advice)

- **Custody and order routing** (broker-dealer, money transmitter rules) come into play when someone hosts the
  execution for others, takes other people's API keys onto a server to trade for them, or pools funds. OSA does none of
  these: each user runs it on their own computer with their own account and keys. Never host it for others.
- **Investment adviser (SEC) / commodity trading advisor (CFTC):** general-purpose software and impersonal publications
  are typically excluded; OSA gives no tailored portfolio management, manages no client account and is not personal
  financial advice. FINRA and the NFA are the self-regulatory organizations under the SEC and the CFTC; state
  securities regulators also apply.
- **Market manipulation and exchange rules:** the account holder answers for what their algorithm does (spoofing,
  wash trading, runaway order loops). That is why the throttles and the kill switch are on by default.

## Tests

    cd python/osa_sip && python3 -m unittest tests.test_live_switch   # the switch, confirm, throttles, halt, the logs
    automate/tests/run_osa_keys_tests.sh            # osa_keys.sh: live keys only while the switch is view / on
    automate/tests/run_kill_all_osa_tests.sh        # the kill files, the switch-level kill
    automate/tests/run_osa_halt_tests.sh            # osa_trader.sh halt: switches off, then the live kill (KILL_live)
    automate/tests/run_osa_ai_keys_env_tests.sh     # AI keys: never in a manager's environment, an agent job's only
    osa_prod/automate/tests/run_osa_live_switch_tests.sh   # the C++ twin (needs the osa_prod build)
