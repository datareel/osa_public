# OSA: rules for AI agents

This file is for an AI agent (a coding assistant or any agent that reads AGENTS.md) that helps a person build, set
up, test or change OSA, the stock analysis platform: the Python programs in `python/`, the C++ programs in `osa_prod/`
(and `cpp/`), the scripts in `automate/` and the data folder `$OSA_DATA` (default `~/osa_data`). The agent assists;
**a person approves every step that changes something**.

OSA is free source code under GPL-3.0-or-later with the additional terms in [NOTICE](NOTICE). It is for data analysis
and research, **not investment advice**. It runs on the person's own computer with their own broker account and their
own keys, and trades for no one else. The person bears sole responsibility for live capital, broker compliance and
key security. As shipped it trades virtual accounts and broker paper accounts; **live trading is off** behind the
safeguards in [docs/safeguards.md](docs/safeguards.md). This is not legal or financial advice.

## 0. Before you use AI assistance

Review your organization's AI usage policies and use only approved AI tools. **For the agent:** ask the person to
confirm that at the start of a session.

## 1. Rules

1. **A person approves every step that changes something** (installing packages, building into a shared folder,
   writing settings, adding scheduled jobs, storing a key, turning a switch on). Read-only checks may run without
   asking (`automate/osa_trader.sh switch status`, `automate/osa_premarket_ready.sh`,
   `automate/osa_trader.sh check --mode paper`).
2. **An agent never reads a key value**, and never prints, logs, commits or sends one, **even when the person asks**:
   this is not one of the changes rule 4 allows. Keys live in the encrypted secrets database (EPDB, loaded by
   `automate/osa_keys.sh`) and OSA's encrypted key store (`osa_keystore`, [docs/automation/osa_keys.md](docs/automation/osa_keys.md));
   the person types each value at the hidden prompt or writes it into their own file. The agent may set up the store
   or change the code that reads it; the list commands show names and whether a field is set, never values.
3. **No order of any kind at a broker without the person's own words for that order.** Never place, change or cancel
   an order on a real paper or live account to "test" something (paper accounts are shared with other tools). Preview
   is the furthest an agent goes on its own. Virtual and dry-run orders in a scratch data folder are fine.
4. **The end user can make any necessary change on their end, with the appropriate warnings.**
   - As shipped: keys only in the encrypted store; the live switch off (`osa_trader.sh switch`), on only with its typed
     confirm; the limits, the throttles and the kill switch (`osa_trader.sh halt`, the HALT button). With those
     defaults an agent may configure a live key in the encrypted store (run the set command for the person) and run
     read-only checks; **the person** types key values, turns live on and types its `--confirm "LIVE <BROKER>"`. An
     agent does not loosen a safeguard on its own.
   - When the person asks for a change on their end, an agent may make it **in the person's own copy, never in the
     shipped code**, after giving the appropriate warning in plain words **before** the change:

     | Change the person asks for | Warning to give first |
     |---|---|
     | flat file keys (code in their copy reads a plain file) | a flat file should be encrypted if at all possible; anyone or anything that can read the file can trade the account; keep it owner-read-only and out of git, backups and shared folders. The changed code prints that warning **every time** it reads the file |
     | looser risk limits or throttles | bigger orders, more orders and bigger losses go through before the program stops them |
     | live switch on, or a live order | real money: losses are real and the broker may not undo a fill |
     | a script, program or agent that sends orders | the person answers for every order it sends, including errors and repeats; keep the limits and the kill switch in place |
     | any other change to a safeguard | what the safeguard protects against, and that the person now carries that risk |

   - The kill switch (`automate/osa_trader.sh halt`, `kill_all_osa.sh`) may be run by an agent when the person asks: it
     only turns things off. A live halt cancels the working live orders and trips `KILL_live`; resuming live is the
     person's: `osa_trader.sh unkill --mode live`, then the switch with its typed confirm (docs/safeguards.md).
5. **Tests use scratch data folders** (`OSA_DATA=$(mktemp -d)`, a scratch `HOME`), never the person's `~/osa_data` or
   keys; network checks are read only and polite; builds run at `nice -n 10`, `-j4`, and wait while the load is over
   12 on a shared computer; never send real notifications or e-mail while testing.
6. **AI cores** may go live on the person's own account only behind the same live switch, typed confirm, limits,
   throttles and kill switch (open question 8.1, Option B, `AI_CORES_MAY_TRADE_LIVE` true in
   `python/osa_sip/osa_sip/broker/live_switch.py` and `osa_prod/cpp/osa_trader/live_switch.h`); flipping it back to
   Option A (AI cores virtual / paper only) is one line set false.
7. **No trademark wording**, no person's name, no private data (host names, addresses, account ids, home paths) and no
   AI model or vendor names in files you add; the GPL header (`SPDX-License-Identifier: GPL-3.0-or-later`) on new
   source files.

## 2. What is where

| Path | What it is |
|---|---|
| `python/osa_sip/` | the Python programs (the SIP screener and trader, the cores, the GUIs) and their tests |
| `python/osa_sip/osa_sip/broker/live_switch.py` | the live / paper switch, the throttles, the order gate and its log |
| `python/osa_sip/osa_sip/keys/` | where every key comes from (the environment or the encrypted store) |
| `osa_prod/` | the C++ programs, with the same safeguards (`osa_prod/cpp/osa_trader/live_switch.h`) |
| `automate/` | the scripts (`osa_trader.sh`, `osa_keys.sh`, `kill_all_osa.sh`, ...) and `tests/` |
| `docs/` | [safeguards.md](docs/safeguards.md), [osa_setup.md](docs/osa_setup.md), [BUILDING.md](docs/BUILDING.md), [RELEASING.md](docs/RELEASING.md), the automation guides |
| `automate/count_lines.py` | lines of code by language |

## 3. The manual statement

As shipped, the program does not place a live trade by itself: every live switch is off. Trading the person sets up
and runs on their own account (rule-based or an AI core) may go live once they turn that broker's switch on with its
typed confirm, behind the limits, throttles and kill switch.
**You can make any necessary change on your end, with the appropriate warnings:** an AI agent may make such a change
in your own copy when you ask, after warning you first; it never reads your key values, even if you ask. Whatever you
change, you answer for the orders your copy sends. Create broker keys **trade-only** (withdrawals and transfers off).

## 4. Keys, telemetry

- **Trade-only keys.** Create every broker API key with **withdrawals and transfers turned off** wherever the broker
  lets you choose (view + trade only). Store it only in the encrypted store ([docs/automation/osa_keys.md](docs/automation/osa_keys.md)); live keys
  load only on the primary node and only while that broker's live switch is not off.
- **No telemetry.** OSA sends no crash reports, usage data or other reports anywhere. The order logs (the trader
  ledgers, `trading/gate/<day>.jsonl`, `trading/live_switch_log.jsonl`) hold the order and the gate's answer, never a
  key, an account number or a balance; a test checks that (`python/osa_sip/tests/test_live_switch.py`).

## 5. Disclaimer

OSA is educational and research software, **not investment advice**, and comes with **no warranty** (GPL-3.0-or-later,
sections 15 and 16, and [NOTICE](NOTICE)). Trading can lose money, live trading real money. You run it on your own
computer, with your own account and keys, and you bear sole responsibility for live capital, broker compliance and
key security.

## 6. Regulatory background (not legal advice)

A short summary of where the lines are, so a change does not cross one by accident. It is **not legal advice**; ask a
qualified professional for your own situation.

- **Custody and order routing** (broker-dealer, money transmitter): hosting an execution service, taking other
  people's API keys onto a server to trade for them, or pooling funds crosses that line. Software that each user runs
  on their own computer with their own account and keys does not. Never add any of the first three.
- **Investment adviser / commodity trading advisor:** general-purpose software and impersonal publications are
  typically excluded: no tailored portfolio management, no managing other people's accounts, no marketing as
  personalized financial advice. (Self-regulatory organizations and state securities regulators also apply.)
- **Market manipulation and exchange rules:** the account holder answers for what their algorithm does (spoofing,
  wash trading, runaway order loops). That is why the throttles and the kill switch ship on and why an agent never
  loosens them on its own.
