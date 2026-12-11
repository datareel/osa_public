# The SIP screeners and the primary

personal 12/02/2026: "use different screeners with only 1 as the primary so we don't over tax the data feeds. And allow
the AI traders to run the primary screener on its own creating a new screener that can be used a primary. Also when
a non-AI primary is running allow the AI cores to suggest change with the option to change automatically." Then:
only one AI owns the primary (Claude to start), and the screener AI runs on its own time frames, its AI usage apart
from the SIP / TAM / FAM traders'.

| | |
|---|---|
| Status | DEV twin of osa_prod's multi-screener (prod e8bfd8f); production runs osa_prod's copy |
| Tool | automate/osa_screener.sh -> python/osa_screener/osa_screener.py |
| Files | `<data>/etc/osa_screeners/<name>.json` (one per screener), `<data>/etc/osa_screeners/primary.json` |
| Records | `<data>/var/osa_screeners/` history.jsonl, pending/, state.json, ai/<day>/ (the screener AI's contexts, decisions, runs.log, costs.jsonl) |
| Run by | the production SIP manager: its runs use the primary's args; the daily job `screener_ai` runs `osa_screener.sh ai-tick` every 5 minutes, every day |
| Tests | automate/tests/run_osa_screener_tests.sh (a fake claude, no AI or feed call); `cd python/osa_sip && python3 -m unittest tests.test_multi_screener` |

## DEV (osa_public): its own screener root

osa_public reads production's data and never competes with its download (docs/DEVELOPMENT_MODEL.md). The tool works
with two roots:

| Root | Default | What |
|---|---|---|
| `--data` (written) | `$OSA_DEV_DATA` (`~/osa_public_data`) | osa_public's own `etc/osa_screeners` and `var/osa_screeners`: its screeners, primary, history, pending suggestions and screener AI folder |
| `--main` (read only) | the main root (`$OSA_CORE_MAIN_DATA` / `$OSAdata`, `~/osa_data`) | the newest SIP run's downloaded rows (`preview`), the AI cores' screener suggestions and lessons, the AI core's playbook and `agent/KILL`; for `init`: production's screeners, the SIP manager config, the personal core |

`init` in the DEV root copies production's screeners and `primary.json` (production's files are only read), so DEV
starts as a twin and can try screeners, previews and the screener AI without changing production's screens.
The main root's `etc/osa_screeners` (which sets the screens of production's runs) is written by osa_public only when
`~/osa_data/flags/writers/osa_screeners` names `osa_public` (the owner's choice, for example when osa_public is made
the primary download). Unlike the other writers flags, a missing file means no. Without the flag the read-only
commands (`list`, `show`, `preview`, `validate`, `args`, `pending`) still work on `--data ~/osa_data`. `--data DIR`
alone sets both roots to DIR (one root, as in production). The osa_sip_driver option table comes from
`osa_sip.driver_settings`, the Python source of production's generated `sip_settings_defaults.h`.

The DEV SIP manager (python/osa_sip/osa_sip/manager.py) follows `<data>/etc/osa_screeners/primary.json` of its own
data root, as the C++ one does; it runs the production core only when `flags/primary_download` names osa_public.

## What a screener is

A screener is the list of osa_sip_driver options of the SIP screens (the price, volume and move filters, the
Alpaca gainers scan, the ETFs, the tech gate). Before 12/02 that list was the SIP manager config's `extra_args`;
`osa_screener.sh init` saved it as the screener `standard`, and the personal core's `sip_settings` as `personal`.

    {"name": "standard", "description": "...", "owner": "personal", "created": "...", "parent": null,
     "args": ["--no-tech-gate", "--alpaca-gainers", "--gainers-min-price", "0.01"]}

The files are plain text: edit `args` by hand if you like, then `osa_screener.sh validate`. A screener file that
cannot be read leaves the SIP runs on the last good primary (the manager logs it once).

## The primary

Only the primary runs and pulls from the data feeds. The production SIP manager reads `primary.json` every tick (no
restart) and runs the SIP screens with the primary's args in place of its config `extra_args`; with no
`primary.json` it uses `extra_args` as before. A change takes effect at the next SIP run. The other screeners are
idle: `osa_screener.sh preview NAME` shows what one would let through on the newest run's downloaded rows (counts
by price and market cap, the top gainers), with no feed call. The dev cores run in data_mode shadow on the primary's
data, so the primary is the only screener that loads the feeds.

primary.json:

| Key | Meaning |
|---|---|
| primary | the screener the SIP runs use |
| mode | `fixed`: a person picks the primary. `ai`: ai_core writes a new screener at its own times and it becomes the primary |
| ai_core | the one AI core that owns the AI screener (`ai_core_a`) |
| suggestions | `off`, `approve` or `auto` (used while mode is fixed) |
| ai | the screener AI's own schedule and cost, below |

`ai`:

| Key | Default | Meaning |
|---|---|---|
| enabled | true | false: no screener AI run |
| backend, model | claude_code, claude-sonnet-5-5 | the logged-in Claude Code CLI, headless, reading only its folder |
| days | all | `all` or `weekdays` |
| times | ["08:00", "20:00"] | each runs once a day, within its hour |
| windows | [] | `[["HH:MM", "HH:MM", every_min], ...]`; `[["00:00", "24:00", 60]]` = every hour, 24x7 |
| hold | [["09:30", "16:00"]] | on weekdays, no AI screener run and no automatic change inside these windows |
| max_cost_usd_per_day | 2.0 | the screener AI's own daily cap |
| timeout_sec | 600 | one run's limit |

The screener AI's usage is its own: its runs, decisions and costs.jsonl are in `var/osa_screeners/ai/<day>/`, never
in a core's `agent/` folder, so the trading agents' cost caps and the scoreboard's AI cost are untouched. The owning
core's `agent/KILL` stops the screener AI too.

## What the AI may change

Only the screen filters: min_price, max_price, min_avg_volume, include_etfs, movers_screen, movers_avg_volume,
movers_min_rel_volume, movers_min_price, movers_min_change, gainers_screen, gainers_avg_volume, gainers_min_price,
alpaca_gainers, alpaca_gainers_min_price, alpaca_gainers_min_dollar_volume, alpaca_gainers_max_spread_pct,
session_gainer_min_move, tech_gate, each within a range. The counts that set the feed load and the run time
(candidates, daytrade candidates / gainers / mover bars, top, source) stay the SIP manager's profiles'. These are
limits on the screener's feed use, not trading rules: what the AI trades stays its own.

## The AI-owned primary (mode ai)

At its times the AI reads its own playbook and lessons, the primary's settings, the newest run's preview and the AI
cores' screener suggestions, and answers `{"settings": {...}, "description": ..., "reason": ...}`. A change is saved
as a new screener `ai_ai_core_a_<YYYYMMDD_HHMM>` (parent: the old primary) and becomes the primary. `{"settings": {}}`
keeps the primary.

## Suggestions on a fixed primary

The AI trader cores keep writing free-text `screener_suggestions` in their trade plans
(`var/osa_agent_learning/screener_suggestions.jsonl`). At its times, when there are new ones, the screener AI turns
the ones its results support into filter changes of the primary. `approve`: the change waits in `pending`; `auto`:
it is saved as a new screener `<primary>_<YYYYMMDD_HHMM>` and becomes the primary (outside the hold window).

## Commands

    automate/osa_screener.sh list                       # * = the primary
    automate/osa_screener.sh show [NAME]
    automate/osa_screener.sh preview [NAME]
    automate/osa_screener.sh new NAME [--base NAME] [--description TEXT] -- --gainers-min-price 3 ...
    automate/osa_screener.sh set-primary NAME [--reason TEXT]
    automate/osa_screener.sh revert                     # back to the primary before this one
    automate/osa_screener.sh mode fixed|ai
    automate/osa_screener.sh suggestions off|approve|auto
    automate/osa_screener.sh pending [--all]
    automate/osa_screener.sh approve ID | reject ID
    automate/osa_screener.sh ai-tick --now              # one screener AI run by hand (the cost cap and hold apply)
    automate/osa_screener.sh validate [NAME]

Every primary change is in `var/osa_screeners/history.jsonl` (time, from, to, by, reason).
