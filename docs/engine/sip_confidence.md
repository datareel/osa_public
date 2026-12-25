# SIP confidence and session scores

The website's confidence page shows two things: the **session scores** (how each session's day trade list did today
and on the last days) and the **day trade confidence** (one 0 to 100 level for the SIP day trade model, and one per
pick). The engine builds both from one typed store of **plan outcomes**.

Python twin: [SIP confidence](../sip_confidence.md)

## Commands

    osa_services sip validate [--close] [--day D] [--data DIR]   replay a day (default: the previous trading day;
                                                               --close: today), then the confidence files
    osa_services sip session_scores [--day D] [--data DIR]       replay today and the 3 trading days before, then the scores
    osa_services sip outcomes [--day D] [--now UTC] [--data DIR] [--bars DIR] [--out DIR]
                                                               one day's outcome records only
    osa_services sip confidence [--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now UTC]
                                                               the confidence files from the store
    osa_services sip seed-outcomes [--osa-data DIR] [--out DIR]  seed the store from the older program's records (read only, once)
    osa_services sip confidence-compare [--osa-data DIR]          the older program's recorded scores next to the engine's (writes nothing)

## The plan outcome store

Each session's published list is scored against what the prices did next, with fixed rules: 1000 shares a pick, half
at the start price and half at the add, a quarter sold at each target, the stop moved to the average entry after
Target 2, a bar that touches the stop and a target counts as the stop, the rest closed at the session's last bar.
With the one-entry plans (`etc/sip_plan.json` `legacy_columns` false) all 1000 shares are bought at the start price
and there is no add, as the cores trade; the seed and the days before keep the two legs.

| Session | List scored | Bars |
|---|---|---|
| regular | the last day list stamped at or before 09:30 (no hindsight) | 09:30 to the close |
| pre / post | the first session list made inside the session | from the list's time to the session end |
| night | the first overnight list from 20:00 the evening before to 04:00 | the pre-market |

One record per pick and session: day, session, symbol, rank, setup, score and score band (`0-40`, `40-55`, `55-70`,
`70+`), collapse risk, warnings, the list time, the result (`target`, `stop`, `flat` or `no_entry`), net %, the R
multiple and the source. A running session is scored on its closed bars ("live"); five minutes after it ends it is
"final" and is never scored again.

    $OSA_PROD_DATA/var/sip/outcomes/days/<day>.json   the engine's own records
    $OSA_PROD_DATA/var/sip/outcomes/seed/<day>.json   the seed from the older program's recorded results

Bars come through the one market source, so no market-data call is made here.

**This is not a trade replay.** The list is the one that was published, the bars are the real bars that came after
it, and a final session is never scored again. No trader's results are re-run. Replay results, backtests and what-if
runs are never published; these scores are.

## The confidence level

From the regular-session records over the newest `--lookback` session days (0 = all):

    win_part   = 55 x min(win rate / 60%, 1)                 (a win: net over +0.2%)
    exp_part   = 30 x clamp(average result / +1.5%, 0, 1)
    calib_part = 15 when the 70+ band wins more often than the lowest band, else 5 (0 with fewer than 2 bands)
    score      = win_part + exp_part + calib_part, scaled by trades / 20 under 20 trades ("provisional")
    label      = High (70+), Moderate (45+), Low (20+), Very low

## The confidence of a pick

Each pick of the current day list gets a 0 to 100 confidence from the results of its bucket: the narrowest of setup x
score band, score band, or setup that has at least `--min-samples` (default 20) taken trades, else all results. With
too few results even then, the score is scaled down and the pick is flagged provisional. The picks and every
bucket's statistics are written to `sip_confidence.json` (`picks[]`, `buckets[]`). The trader's own closed trades
are kept next to them as `trader_check[]`: a check, not an input.

## Seed, then own

`sip seed-outcomes` reads the older program's recorded validation, read only, once at the takeover. The engine's own
record of the same day, session and symbol replaces the seed's. Until the engine has `--own-min` (default 100) taken
regular-session records of its own, the model reads seed and own records together (`source: "seed+osa"`); after that
its own records only (`source: "osa"`).

## The session scores

Per trading day (30 kept, 10 shown) and session (overnight, pre-market, day, after hours): picks, trades, wins, win
rate, average result and the score:

    score = 55 x min(win rate / 60%, 1) + 30 x clamp(average result / +1.5%, 0, 1) + 15 x min(Target 1 rate / 60%, 1)

The combined day pools the pre-market, day and after-hours trades.

## The day validation pages

`sip validate` also writes the day trade validation page once the day's regular session is over (5 minutes after the
close), from the list the store replays for the regular session (the last day list stamped at or before 09:30), with
the older program's rules (1000 shares a pick, the plan from the 9:30 bar to the close), Outcome and Why texts,
columns and number formats (`sip_validation.h`). Under `screeners/sip/validation/`:

| File | What |
|---|---|
| `sip_validation_<day>.csv` | the plan check table (the public frame; the whole table under `var/internal/`) |
| `sip_validation_latest.inc.html`, `sip_validation_<day>.inc.html` | the fragment: the stats, the sortable table with each pick's Why line, the picks with no bars |
| `sip_validation_latest_public.inc.html`, `sip_validation_<day>_public.inc.html` | the public copy: no dollar, share or average entry column and no net total |
| `sip_validation_latest.html` | the stand-alone page |

Nothing is written for a day with no list. On purpose there is no trader replay section (a re-run of the trader is
replay data, never published) and no fill check section; the bars are the 1-minute bars of the outcome store, so a
pick can differ from the older program's 5-minute result.

## Files and jobs

Under `screeners/sip/validation/` of the output root: the day validation pages, `sip_confidence.json`, `.inc.html`, `.html` and
`sip_session_scores.json`, `.inc.html`, `_public.inc.html`, `.html`; then the stamps
`all_stocks/osa_sip_validate_last_update.txt` and `osa_sip_session_scores_last_update.txt`.

| Job | Command | When |
|---|---|---|
| `sip_validate` | `osa_services sip validate` | 05:32, trading days |
| `sip_validate_close` | `osa_services sip validate --close` | the close + 35 minutes |
| `sip_session_scores` | `osa_services sip session_scores` | hourly 05:12-20:12 |

All ship disabled ([Manager jobs](manager_jobs.md)).

## Not ported

The day validation pages' trader replay and fill check sections, the short side's confidence, and position slots taken from the session scores (the rules
cores do not size by them).

## Tests

CTest `sip_confidence` (hand-computed bars, the level on recorded numbers, buckets, the minimum-sample flag, the
seed-then-own switch, a day scored live then final), `sip_confidence_cli` (the commands and refusals on a scratch
root, the validation pages too) and `sip_validation` (the older program's private and public fragments of a recorded
day byte for byte; the public copy has no dollar, share or entry column and no AI model name).
