# SIP regression models and their process managers

Two regression models keep checking how SIP and the SIP trader are doing, and feed the corrections
back automatically:

| Model | Learns from | Corrects | Applied in |
|---|---|---|---|
| SIP regression (`sip`) | `validation/learning.jsonl` (the day list's picks and results), `sip_session_scores.json` (the pre-market and after-hours lists' final trades) | score bias per session, the features that keep missing (ridge regression, day list), the buy, target and stop distances | every SIP run: `daytrade.build` and `session_list`, after each pick's score and levels |
| SIP trader regression (`sip_trader`) | the trader ledgers `trading/<api>/<mode>/*.jsonl` and the same validation results | buy limits that miss winners, a smaller size and a higher score floor for a losing session, the broker's error codes (report) | every SIP trader cycle: `Trader._cycle` and `_enter` (the fast pass needs none) |

Code: `python/osa_sip/osa_sip/regression/` (`sip_model.py`, `trader_model.py`, `apply.py`, `store.py`,
`report.py`, `manager.py`). Tests: `python/osa_sip/tests/test_regression.py`. The C++ fits (`cpp/bin/osa_regression_fit`,
in shadow after every fit, a switch for the cut-over): `docs/automation/osa_sip_regression_cpp.md`.

## The corrections

`$OSA_DATA/var/osa_regression/<model>/corrections.json`, written whole by each fit, with every earlier
fit in `history/`. They are applied with no switch to flip, from the next SIP run or trader cycle:

- **Bounded.** Score: -10 to +5 points per session, features at most 4 points each and 8 in all, and
  -12 / +5 points in all. Levels: buy distance x0.70-1.15, targets x0.80-1.15, stop x0.90-1.20. Trader:
  buy limits at most +0.5% (never above the last price), size x0.5-1.0, score floor +0 to +10.
- **Shrunk by evidence.** Every measured error is multiplied by n / (n + 20) before it becomes a
  correction; feature corrections wait for 30 entered picks; a trader mode's corrections wait for 5
  closed trades. Live, until then, takes only the risk-reducing parts of the paper fit (size, floor).
- **One-sided where it matters.** Corrections never raise a position's size, the exposure, the daily
  loss or order limits, never lower a score floor and never loosen the kill switch.
- **Stale means none.** A file older than 36 hours, of another schema, or unreadable is ignored and SIP
  and the trader run uncorrected. Times carry their UTC offset (the workstation runs US Eastern; the backup node also sets CRON_TZ).
- **Visible.** Each pick carries `Regression_Adj` and `Regression_Note` in the list CSV, the SIP run log
  says which fit it applied, and the trader ledger has a `corrections` line whenever they change.
- **Emergency off.** `OSA_REGRESSION=off` in the environment of SIP / the trader applies nothing
  (the managers go on fitting and reporting).

The validation keeps learning from the uncorrected score: each pick's `Regression_Adj` goes into the
learning database and the SIP regression takes it back out, so a correction never feeds on itself.

## What we need to do better

Each fit writes `$OSA_DATA/proc/admin/osa_regression/<model>_regression.html` and `.json` (uploaded with
the admin pages, never public): the findings worst first, in plain words with their numbers, and the
corrections in effect. From the command line:

    automate/osa_sip_regression.sh show --model sip
    automate/osa_sip_regression.sh show --model sip_trader
    automate/osa_sip_regression.sh fit --model sip --dry-run      # fit and print, write nothing

## The process managers

`automate/osa_sip_regression_manager.sh --model sip|sip_trader`, built like the SIP and SIP trader
managers (supervisor, heartbeat, control files, cron `ensure` every minute). Every 5 minutes each one
decides whether this node fits, and refits when its inputs changed, when the corrections are over 6 hours
old, and every night at 02:30. A fit is a short child (`osa_sip_regression.sh fit`) with a 600 s limit,
run at low priority.

    osa_sip_regression_manager.sh --model sip status [--json]    what it does, the last fit, the peer
    osa_sip_regression_manager.sh --model sip run                fit now
    osa_sip_regression_manager.sh --model sip pause | resume | drain | reload | stop | history | config

`osa_update.sh` drains, stops and restarts them like the other managers.

## Placement: one node, or shed to the backup

`$OSAvar/osa_regression/config.json` (both models; `reload` after a change):

    {"placement": "primary"}      the default: the workstation fits everything, the freshest corrections
    {"placement": "backup"}       shed the fits to the backup node (to keep the cloud server small later,
                                  or to take load off the primary)

| | Both nodes up | Backup down | Workstation down |
|---|---|---|---|
| `primary` | the workstation fits; the backup stands by | the workstation fits | DRCM fails over: the backup runs SIP, the trader and the fits (`failover_marker` present, or the node gate allows the backup) |
| `backup` | the backup fits; the workstation asks its manager for status over ssh (`peer_ssh`, default `backup`) each check and copies its newer corrections | after `takeover_sec` (600 s) without a fresh answer the workstation fits itself | the backup fits, and runs SIP and the trader (DRCM) |

Fitting on both nodes at once is harmless (a fit reads results and writes corrections), so the takeover
needs no lease. Trading is different: one account trades on one node only, which DRCM and the trader
manager handle (the manager asks the DRCM node gate before each command).

The DRCM node gate (`automate/drtrade_node_gate.sh osa_sip_regression_manager_<model>`, `gate` = `auto`
by default, `""` = never asked) is asked at each check on a node that would fit: a refusal (this node in
DRCM standby, a failback copy pending, the backup while the primary still answers) fits nothing there. It is
not asked on the backup with placement `backup` (the fits were shed there on purpose). No gate script =
today's behavior.

Other settings: `primary_host` (primary-host), `peer_repo`, `peer_data`, `peer_timeout_sec`,
`failover_marker` (/etc/cron.d/osa_oca_failover), `check_sec`, `refit_hours`, `nightly`,
`takeover_sec`, `fit_timeout_sec`, `hang_sec`, `gate`, `gate_timeout_sec`.

### Install

Workstation: the two pairs of `ensure` lines are in the OSA block of `automate/osa_models_prod2.crontab`
(merged by `osa_update.sh update --crontab ...`).

Backup node: the same two `ensure` lines in the datareel user's crontab **outside** the failover-gated OSA block,
with the venv's python for the fits, so the managers run there all the time and decide for themselves:

    * * * * * OSA_PYTHON=$HOME/venvs/drtrade/bin/python $HOME/git/open_stock/automate/osa_sip_regression_manager.sh --model sip ensure &> /dev/null
    * * * * * OSA_PYTHON=$HOME/venvs/drtrade/bin/python $HOME/git/open_stock/automate/osa_sip_regression_manager.sh --model sip_trader ensure &> /dev/null

The DRCM file system sync from the workstation must leave out `/var/osa_regression/` and
`/var/osa_regression_manager/` (each node keeps its own corrections and manager state).
