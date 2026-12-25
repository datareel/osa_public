# SIP confidence

The confidence page shows two things: the **session scores** (how each session's day trade list is doing) and the
**day trade confidence** (one 0-100 level for the SIP day trade model, and one per pick). Both come from one store of
plan outcomes.

Production engine: [SIP confidence](engine/sip_confidence.md)

Code: `python/osa/data/sip/outcomes.py`, `python/osa/data/sip/confidence.py`. Tests: `python/tests/test_sip_confidence.py` (byte-equal
to the engine on the `sip_conf_synth` fixture).

## The plan outcome store

Each session's published list is scored against what the prices did next, with the validation rules unchanged:
1000 shares a pick, half at the start price and half at the add, a quarter sold at each target, the stop moved to the
average entry after Target 2, a bar that touches the stop and a target counts as the stop, and the rest closed at the
session's last bar. (The two entry legs are the measurement rule, kept so older records mean the same thing; the
rules cores still take one entry per position.)

| Session | List scored | Bars |
|---|---|---|
| regular | the last day list stamped at or before 09:30 | 09:30 to the close |
| pre, post | the first session list made inside the session | from the list's time to the session end |
| night | the first night list from 20:00 the evening before | the pre-market |

One record per pick and session: day, session, symbol, rank, setup, score and score band (`0-40`, `40-55`, `55-70`,
`70+`), the result (`target`, `stop`, `flat` or `no_entry`), net %, the R multiple and the source. A running session
is scored on its closed bars ("live"); five minutes after it ends it is "final" and never scored again.

| File | What |
|---|---|
| `var/sip/outcomes/days/<day>.json` | the twin's own records |
| `var/sip/outcomes/seed/<day>.json` | the seed from the stock project's recorded results |

**Not a trade replay.** The list is the one that was published before the session, and the bars are the ones that
came after it. No trader's results are run again.

## The confidence level

From the regular-session records, over the newest `--lookback` days (0: all):

```text
win_part   = 55 x min(win rate / 60%, 1)              (a win: net over +0.2%)
exp_part   = 30 x clamp(average result / +1.5%, 0, 1)
calib_part = 15 when the 70+ band wins more often than the lowest band, else 5 (0 with fewer than 2 bands)
score      = win_part + exp_part + calib_part, scaled by trades / 20 under 20 trades ("provisional")
label      = High (70+), Moderate (45+), Low (20+), Very low
```

## The confidence of a pick

Each pick of the current plan gets a 0-100 confidence from the results of its bucket: the narrowest of setup x score
band, score band, or setup with at least `--min-samples` (default 20) taken trades, else all results. Under the
minimum the score is scaled down and the pick is marked provisional. The picks and every bucket's stats are written
to `sip_confidence.json`; the plan CSV files are not changed.

## Seed, then own

`osa_services sip seed-outcomes` reads the stock project's recorded validation results, read only. The twin's own record
of the same day, session and symbol replaces the seed's. Until the twin has `--own-min` (default 100) regular-session
records of its own, the seed fills in.

## The session scores

How each session's top 10 did: overnight, pre-market, day, after hours and the combined day, today and on the last
days.

## Commands and files

```sh
osa_services sip outcomes [--day D] [--now UTC] [--data DIR] [--bars DIR] [--outcomes DIR]
osa_services sip seed-outcomes [--osa-data DIR] [--out DIR]
osa_services sip confidence [--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now UTC]
osa_services sip validate [--close] [--day D] ...        # the day's outcomes, then the confidence files
osa_services sip session_scores [--day D] ...            # today's outcomes (and the 3 trading days before), then the scores
```

| File (under `screeners/sip/validation/`) | What |
|---|---|
| `sip_confidence.json`, `.inc.html`, `.html` | the confidence level, the picks and the buckets |
| `sip_session_scores.json`, `.inc.html`, `_public.inc.html`, `.html` | the session scores |

The jobs `sip_validate` (05:32), `sip_validate_close` (35 minutes after the close) and `sip_session_scores` (hourly)
are in `etc/jobs.json`, off.
