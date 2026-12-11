# OSA macro events (CPI, FOMC)

the owner 11/10: "FOMC and CPI needs to be accounted for volatility swings, especially at 8:30 on CPI days"; later the
same day: a surprise scale ("hot inflation", "a hawkish Fed") and the TAM / FAM swing side. First built on the retired
open_stock branches `macro-calendar` and `macro-tam` (kept in dr_dead_projects), ported here 11/23 (branch
`parity-macro`); the production C++ port is osa_prod's cpp/osa_macro, cpp/osa_trader/macro_gate.h and
cpp/osa_hold/hold_macro.h (automate/tests/run_osa_macro_tests.sh proves it byte-equal to this Python). Nothing is installed; every trader rule is off until a setting turns it
on, and shadow comes first.

The scales are measured, never forecast (the owner 11/05, patterns not predictions): a step from -2 to +2, + = hot
inflation / a hawkish Fed, from the data surprise when a consensus is recorded, else the market's own reaction.
Every rule built on them may only block, cancel, shrink, tighten or extend. None loosens a limit. Under the ML label
policy they stay shadow features until a replay supports them.

## Files

| File | What | Kept |
|---|---|---|
| `$OSA_DATA/etc/macro_calendar.json` | the calendar (input; `osa_macro.sh install` copies the repo's `python/osa_macro/osa_macro/data/macro_calendar.json`; until then the repo copy is read) | hand-kept |
| `$OSA_DATA/db/macro/readings.json` | consensus / prior / actual, manual steps, the reaction (`osa_macro.sh set` / `react`) | durable (db/) |
| `$OSA_DATA/proc/macro/events.json` | the published contract for other readers (TAM / FAM), rebuilt by `set`, `react`, `publish` | temporary (proc/) |
| `trading/<api>/<mode>/macro_shadow/<day>.jsonl` | the trader's shadow decisions (the ledger unchanged) | with the ledgers |

proc/ is not backed up and DRCM skips it, so the readings live in db/macro (durable) and events.json can always be
rebuilt from the calendar plus the readings (`osa_macro.sh publish`).

## Calendar

Types (enabled by default: CPI, FOMC, FOMC_PRESS): CPI 08:30 (BLS), FOMC decision 14:00 and press conference 14:30
(Federal Reserve), PPI 08:30, NFP (jobs report) 08:30, FOMC_MINUTES 14:00, PCE 08:30. Times are US Eastern wall
clock, compared with the trader's naive Eastern clock, so a DST change never moves an event. An event of an unknown
type is ignored (`check` warns).

Sources, fetched 2026-11-10: <https://www.bls.gov/schedule/news_release/cpi.htm>, `ppi.htm`, `empsit.htm` (each lists
Oct 2026 to Nov 2027 only), <https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm> (2025-2027 meetings,
minutes to Oct 2026; 2027 is tentative on the page: `confirmed: false`). Not filled (the owner to add if wanted): CPI /
PPI / jobs before Oct 2026, PCE (BEA, not fetched).

    automate/osa_macro.sh list [--days 45] [--types all]    # the coming events and any reading
    automate/osa_macro.sh next                              # the next CPI and FOMC
    automate/osa_macro.sh check                             # validate (exit 1 on errors)
    automate/osa_macro.sh install [--yes]                   # dry run unless --yes

## Readings

    automate/osa_macro.sh set 2026-12-10 CPI --consensus core_mom=0.3 --prior core_mom=0.2 --actual core_mom=0.4
    automate/osa_macro.sh set 2026-12-09 FOMC hawkish        # a manual step wins
    automate/osa_macro.sh react 2026-12-10 CPI [--dry-run]   # SPY / QQQ / TLT / UUP 1, 5, 15 min after (Alpaca)

- CPI (and PPI / PCE): core MoM actual - consensus, rounded to 0.01: +0.1 hot, +0.2 very hot (and the same down).
- FOMC: the decided change (bp) - the market-implied expected change (bp): 5 bp one step, 15 bp two; a statement /
  dots tone (-2..2) moves it one step toward it.
- Reaction: the mean over SPY, QQQ, TLT, UUP of sign x the 15 minute move / a typical move (0.30 / 0.40 / 0.25 /
  0.12 %); hot = SPY and QQQ down, TLT down, the dollar up. |score| 1 = one step, 2 = two. Confidence = the share of
  the four that agree.
- No API we hold keys for has an economic calendar with consensus in our code (`sources.py` lists the candidates);
  consensus is entered by hand or the reading runs on the reaction alone (`surprise_basis: reaction`).

## SIP trader (broker/macro_gate.py)

| Setting | Default | |
|---|---|---|
| `macro_mode` | `off` | off / shadow / on; live runs shadow at most |
| `macro_events_on` | `true` | the calendar's enabled types, or `CPI,FOMC,PPI,NFP` ... |
| `macro_no_entry_before_min` / `_after_min` | 15 / 15 | the blackout around each group (CPI 08:15-08:45) |
| `macro_fomc_no_entry_after_min` | 30 | FOMC: 13:45 to 30 min after the 14:30 press conference (15:00) |
| `macro_cancel_working_buys` | true | unfilled buys are cancelled inside the blackout |
| `macro_size_factor` / `macro_size_scope` | 0.5 / session | after the blackout, the rest of the event's session |
| `macro_stop_mode` / `macro_stop_lead_min` | hold / 5 | tighten (to cost + pad, else halfway up) or flatten_before |
| `macro_step_extend_min` | 15 | more blackout on a +-2 reading |
| `macro_step_lift` / `macro_lift_after_min` | '' / 5 | e.g. `in_line,neutral`: the blackout ends 5 min after the release |
| `macro_step_size` | `very_hot:0.5,very_hawkish:0.5` | a size factor by reading, the rest of the day |
| `macro_rate_sensitive` (+ `_max_cap` 2e9, `_tickers`) | off | no long in a small cap on a hot / hawkish reading |

Ledger lines (on): `macro_pause`, `macro_skip`, `macro_cancel`, `macro_size`, `macro_stop`, `macro_surprise`, plus the
usual `refused` / `cancel_requested` / `stop_level`. Shadow: the same records in `macro_shadow/<day>.jsonl` with
`effect: none (shadow)`.

Scheduling: no extra trader cycle is needed. The trader manager's 5 minute cycles land on 08:15 / 08:45 / 13:45 /
15:00 (the blackout edges are multiples of 5 minutes), and its 30 s fast passes (while anything is held or working)
run the buy cancels and the stop rule. The C++ trader manager only schedules; osa_core_eval does not read the trade
settings. No extra SIP run either: on 11/10 the SIP manager already published pre-market lists at 08:31:52 and
08:34:20 (fast gainer wakes) and every few minutes after.

## SIP lists

`settings.macro_record` is made once per run by pipeline.run_records from the calendar at the run's time and recorded in
the snapshot / C++ run inputs, so osa_prod's cpp/bin/osa_sip_run writes the same strings (osa_prod automate/tests/macro/sip_lists.py):
`Macro_Event` ("CPI 08:30" on every row of an event day) and `Macro_Surprise` (the released readings, e.g.
"CPI hot (+1, reaction)"). Settings: `macro_tag` (true), `macro_list_events` ('true'), `macro_pre_score_factor` (1 =
off): the pre-market Session_Score x this while a pre-market release is still ahead.

## Evidence (2026-11-10)

1 minute Alpaca SIP bars, 21 CPI mornings (11/10 from the BLS page; 20 from memory, each confirmed by an 08:30
volume spike of 8x-107x the 10 minutes before, normal days 2x), 15 FOMC days (Fed page), 70 normal days.

| median range after the release | 15 min | 30 min | 0.5 % stop hit in 30 min |
|---|---|---|---|
| SPY 08:30 CPI / normal | 0.63 / 0.14 % | 0.64 / 0.18 % | 14 / 1 % |
| IWM 08:30 CPI / normal | 1.06 / 0.18 % | 1.06 / 0.23 % | 38 / 6 % |
| SPY 14:00 FOMC / normal | 0.34 / 0.13 % | 0.38 / 0.16 % | 13 / 4 % |
| IWM 14:00 FOMC / normal | 0.64 / 0.19 % | 0.91 / 0.25 % | 40 / 6 % |

The SIP pre-market list of 11/10 08:15 (10 names): median 15 minute range 8.2 % after 08:30 (0.3 % at the same time
on 11/09), half hit a 3 % stop and a fifth a 5 % stop within 30 min. The 10/28 FOMC list: 2.4 % in 30 min vs 1.4-1.7 %
the days around it, no 3 % stop hit.

Paper ledgers 10/26-11/10 (one FOMC day 10/28, one CPI day 11/10, NFP 11/06): no entry was placed or filled inside a
blackout, so the defaults change nothing (net -6645.03 either way); `macro_size_scope day` would have halved three
10/28 after-hours trips (+71.16).

## TAM / FAM hold side

`python/osa_macro/osa_macro/hold.py` (standard library) reads only the published `events.json` (production's:
OSA_CORE_MAIN_DATA, else OSA_DATA) and gives advice per the hold core's core.json block:

    "macro": {"enabled": false, "mode": "shadow", "kinds": ["cpi", "fomc"],
              "entry_timing": "wait_release", "entry_window_days": 1, "event_size_factor": 1.0,
              "reading_days": 3, "reading_size_factor": 1.0,
              "hold_through": "hold", "hold_window_days": 1,
              "watch_min_step": 1, "watch_groups": ["tech_growth"],
              "score_tilt": {}, "macro_drift": "off"}

| Call | Hold stage (hold-cores-r2 registry.HOLD_STAGES) | Advice |
|---|---|---|
| `entry_advice(cfg, buy_by, now, row)` | plan / trading | wait_release (a buy-by on, or a day before, an event: enter after the reading), smaller |
| `hold_advice(cfg, now, row)` | warnings / follow | tighten / reduce before an event (hold_through), WATCH after a hot / hawkish reading in watch_groups |
| `score_tilt(cfg, now, row)` | scoring | points <= 0 by sector group and reading |
| `macro_line(now)` | report (cards / CSV) | "Macro: FOMC 12/09 14:00 (in 2 days); CPI 12/10 08:30 (in 3 days)" |

Groups (`groups_of`: Finviz Sector / Industry, Market_Cap): small_caps (< $2B), tech_growth (Technology,
Communication Services, software), financials, regional_banks, homebuilders, reits, utilities. `macro_drift` (buy
leaders after a cool / dovish surprise) is shadow only: the evidence below does not support it.

Wired into today's hold cores (parity-hold-macro): the block is the hold settings' `"macro"`
(`trading/hold_settings_<model>.json` under the core's root, read on every pass and run). With no block, or
`"enabled": false`, nothing changes; enabled with no events.json, or with no event in the line's 7 days, only the
summary gains its `"macro"` entry (an empty line) and the pages and CSV files stay today's
(python/osa_tam/tests/test_hold_cores.py checks the TAM / FAM files byte for byte).

| Stage | Where | shadow | on |
|---|---|---|---|
| scoring | python/osa_hold/osa_hold/run.py (analyze) | the tilts are recorded | the tilt is added to the Score (never under 0) |
| report | run.py write_top / write_watchlist | the summary's `"macro"`: {mode, line (macro_line), tilts}; the line on every card (top 10, still open, watch lists: `<p class="osa-small osa-hp-macro">` under the facts) and in a last `Macro` column of the levels CSV files (top 10, archive, watch lists, the internal twins; not the candidates CSV or the public copy) | same |
| plan / trading | broker/hold.py (the day's buys) | a `macro_advice` ledger line (stage entry), once a day | wait_release: no buy today; smaller: x factor |
| warnings / follow | broker/hold.py (each cycle, held plans) | a `macro_advice` ledger line (stage hold), once a day | tighten: the stop to the cost (+0.05 %) under the last price; reduce: sell half; watch: logged; once per event |

osa_prod's twins: cpp/osa_hold/hold_run.h (hold_report.h cards, hold_frames.h levels CSV) and
cpp/osa_trader/hold_trader.h on cpp/osa_hold/hold_macro.h, at parity (automate/tests/run_osa_hold_trader_tests.sh:
macro_run_* TAM, macro_run_fam_* FAM, no block / shadow / on, every file under screeners/ equal). Tests: `cd python/osa_sip && python3 -m unittest tests.test_hold_macro`.

### Multi-day evidence (2026-11-10)

Daily bars 2025-01 to 2026-11-10; readings from the market reaction (no consensus source): 21 CPI days (see above) and
15 FOMC days. Hot / hawkish (step >= 1): 5 days (CPI 2025-02-12, 2026-02-11, 2026-10-14, 2026-11-10; FOMC
2026-06-17). Cool / dovish: 6 (CPI 2025-01-15, 06-11, 08-12, 10-24, 2026-07-14; FOMC 2025-03-19). Neutral: 25.
Medians, percent; d0 = the event day vs the day before, dN = N trading days after the event day's close. TAM pool =
today's 148 TAM candidates, equal weight (chosen today: a look-ahead bias).

| | n | SPY d0 / d5 / d10 | IWM d0 / d5 | QQQ d0 / d5 | TAM pool d0 / d5 / d10 |
|---|---|---|---|---|---|
| hot / hawkish | 5 | -0.37 / -0.10 / -0.02 | -0.76 / +1.09 | -0.68 / -0.63 | -0.65 / +0.03 / +0.10 |
| neutral | 25 | -0.07 / +0.40 / +1.44 | -0.23 / +1.40 | +0.14 / +0.83 | +0.34 / +1.17 / +2.49 |
| cool / dovish | 6 | +0.94 / +0.06 / +0.11 | +1.39 / -0.32 | +1.19 / +0.12 | +1.54 / -0.01 / -0.52 |
| all days (baseline mean) | | / +0.26 / +0.55 | / +0.21 | / +0.31 | / +0.72 / +1.45 |

- The reading's sign is real on the day itself (hot: everything down, small caps most; cool: up). After that there
  is no continuation: cool / dovish readings drift below the baseline over 5-10 days, and the rate-sensitive groups
  (KRE, ITB, XLRE, XLU) rebound after hot readings (5 day +1.2 to +2.3 %). So no macro_drift, no rate-sensitive skip
  on the hold side.
- Tech / growth is the one group that stays weak after hot / hawkish (QQQ 5 day -0.63 % vs +0.31 % baseline; TAM pool
  Technology names -0.37 %), hence the default watch_groups.
- Neutral readings were followed by better than normal returns (TAM pool 5 day +1.17 % vs +0.72 %): waiting for the
  release before a buy costs nothing on average.
- The sample is small (5 / 6 / 25 events, one market regime): every rule stays shadow until a replay supports it.

Scripts: `python/osa_macro/studies/` (vol_study.py fetches 1 minute and daily Alpaca bars with the market keys in the
environment; analyze.py; replay_ledgers.py), output in $MACRO_STUDY_DIR.
