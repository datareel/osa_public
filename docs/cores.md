# Cores

A core is one trading account with one model and one config file, `cores/<name>/core.json`. Every core in the twin
is virtual: it trades on its own simulated account, filled on recorded bars.

Production engine: [Cores](engine/cores.md)

## Models

| Model | What it trades | Code |
|---|---|---|
| `sip_rules` | the SIP day trade plan rows, as fixed rules (long, or the short list with `plan_side` short) | `python/osa/cores/sip_rules.py`, `short_rules.py` |
| `simple_rules` | the same plan rows with one small shared rule set | `python/osa/cores/simple_rules.py` |
| `ai_trader` | the AI Trader: entries decided from the SIP candidates | `python/osa/cores/ai_trader.py` |
| `tam_rules` | the TAM swing plan book, held over days | `python/osa/hold/model.py` |
| `fam_rules` | the FAM long hold plan book | `python/osa/hold/model.py` |
| `hold_ai` | the AI Trader's own hold plans | `python/osa/hold/model.py` |
| `edge_rules` | one fixed private setup; a stub in this tree that places no order ([Edge cores](engine/edge_cores.md)) | `python/osa/cores/edge_rules.py` |

Every day model hands its entries to the one shared executor (`python/osa/trading/executor.py`): the entry, a protective
stop, the targets, the break-even move and the exit trail. Every entry passes the session's risk gate. A model never
touches files, brokers or other cores; it acts only through its strategy context.

## The cores in this repo

| Core | Model | Regime | On | What |
|---|---|---|---|---|
| `public` | `sip_rules` | bull | yes | the production SIP core: plan rows all day and in the extended sessions, 4 positions, an exit trail |
| `public_simple` | `simple_rules` | bull | yes | the production plan traded by the simple rules |
| `open_momentum` | `sip_rules` | bull | yes | plan rows bought in the first two hours, one buy, a 3% minimum stop |
| `open_momentum_simple` | `simple_rules` | bull | yes | the same plan with the simple rules |
| `short_bias` | `sip_rules` | bear | yes | the short day trade list: a short sale limit, a cover stop, covered at the first target |
| `short_bias_simple` | `simple_rules` | bear | yes | the short list with the simple rules |
| `ai_trader` | `ai_trader` | any | yes | the AI Trader; in the twin it replays recorded decisions |
| `tam_public` | `tam_rules` | | yes | TAM swing holds from the main TAM plan book |
| `fam_public` | `fam_rules` | | yes | FAM long holds from the main FAM plan book |
| `ai_alt` | `ai_trader` | any | no | a second AI Trader core on the `api` backend, shipped as a stub ([AI cores](ai_cores.md)) |
| `tam_ai`, `fam_ai` | `hold_ai` | any | no | the AI Trader's hold plans on the TAM / FAM book; recorded plans only |
| `private_rules`, `private_rules_simple`, `tam_private`, `fam_private` | | | no | placeholders |
| `tqqq_trend`, `runner_shorts` | `edge_rules` | | no | placeholders for two private edge cores ([Edge cores](engine/edge_cores.md)) |

The placeholders stand for private rule cores of the engine whose rules and settings are not published. Each holds
only its name, `"enabled": false` and its model.

## The production core and dev cores

`cores/registry.json` names the production core: `{"production": "public"}`. Some rules apply to the production core
only:

- its regime guard (`prod_regime_filter`): when the day's regime does not match its `regime` it warns and trades
  (`shadow`, the default) or holds new entries (`enforce`) ([Reports](reports.md));
- its red days and weeks raise alerts, and auto pause can hold it ([Reports](reports.md));
- the site export publishes it, under its code name only.

Every other core is a dev core. For a dev core those guards are shadow records: the decision is written, the trade
goes ahead.

A readiness FAIL holds no core's entries, production or dev: it is an alert only ([Readiness](readiness.md)).

## Plan sides

A `sip_rules` or `simple_rules` core trades the long plan by default. With `settings.plan_side` set to `short` it
trades the short day trade list instead ([SIP plan](sip_plan.md)): a short sale limit at the plan's short entry, a
cover stop over it and cover targets under it. The short side mirrors the long side in the executor and the broker.

## Regimes

Each core declares the market it is built for: `"regime": "bull" | "bear" | "neutral" | "any"`. The day's regime
comes from one function (`python/osa/cores/regime.py`): SPY's daily closes before the day against their N-day average,
plus a drawdown rule. It is read from the stock project's feed files and fixed once a day in `regime/<day>.json`.

## One entry per position

A rules core makes one entry a position: no scale-in, no add. The SIP plan's file layout setting
(`etc/sip_plan.json`, `legacy_columns`) decides whether the plan files still carry the old add columns; the cores
ignore them either way.

## Run modes

`run_mode` may be `virtual`, `paper` or `live` in the engine. The twin accepts only `virtual`: a core file asking
for `paper` or `live` is refused by the core host, and the core does not run. See [Live path](live_path.md).

## What a core writes

Under `$OSA_PUBLIC_DATA/cores/<name>/`:

| File | What |
|---|---|
| `<day>/journal.jsonl` | every order, fill, cancel and refusal, and the day's end snapshot: the books are rebuilt from it |
| `<day>/decisions.jsonl` | what the model decided and why |
| `<day>/inputs.jsonl` | each minute's inputs (bars, plan rows, AI replies), written before the minute is traded |
| `<day>/summary.json` | the day's result, written at the day's end |
| `var/status.json` | the core's state: config in use, the last error |
| `var/config_journal.jsonl` | every config change applied or refused |
| `var/gate.json` | the go-live gate ([Reports](reports.md)) |
| `manual/requests/`, `manual/done/` | manual order requests and their results |
| `hold/` | a hold core's book, journal and steps ([Hold plans](hold_plans.md)) |
| `memory/` | an AI core's memory ([Memory](memory.md)) |

## Hold cores

`tam_rules`, `fam_rules` and `hold_ai` cores hold positions over days. Their trading day is made of steps (A467): the
start at 09:30 (splits, dividends, the old DAY orders expire), the open at `open_at` (the first trading pass), the
5-minute fills through the day with a trading pass every 15 minutes for TAM and every hour for FAM, and the close step
(the last bars, every position marked, the next open's exits decided). A `hold_ai` core also makes later AI calls in
the day, at times it may choose itself (A486-A488). Each step's inputs are written to `hold/steps.jsonl` before the
step is applied, so the book can always be rebuilt. One hold core's error never stops another's step (A183). See
[Hold plans](hold_plans.md).

## Adding, changing or removing a core

- **Add**: make `cores/<name>/core.json` in the data folder. The folder name must equal `name`. Check it with
  `osa check FILE`. The manager picks it up on its next cycle.
- **Change**: edit the file. The next cycle uses the new config if it is valid; a refused file leaves the last good
  config in use, and the reason is in `var/status.json` and `var/config_journal.jsonl`.
- **Turn off**: set `"enabled": false`. The core places no new entry and cancels its working entries; positions it
  holds keep their exits.
- **Remove**: delete the `core.json` file (or the folder). The next cycle drops the core.

No change needs a restart. See [Core settings](core_settings.md) for every key.
