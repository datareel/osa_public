# Machine learning files: how each one is built

The learned files the OSA models read (priors, regressions, confidence, forecast cones, pattern edges, learning
databases): where each comes from, the program and schedule that build it, how to rebuild it from scratch, and how
it is checked. The production programs and scripts below are in `osa_prod/` (paths relative to it); the Python
development twins are listed at the end.

Every time below is US Eastern (the crontab sets `CRON_TZ=America/New_York`). "cron" means a line of
`automate/osa_models_prod.crontab` (each one runs through the node gate); "manager" means a job table in
`cpp/osa_managers/`. Paths are under the data root `$OSAdata` (`~/osa_data`). Nothing here needs a GPU: the fits are
ridge / logistic / quantile regressions, counts and nearest-neighbour searches in C++ (two Python fits, noted).

## Overview

| File (under `$OSAdata`) | Built by | When | Learned from |
|---|---|---|---|
| `learn/priors/priors.json`, `learn/trends.json`, `learn/phrases/*` | `automate/osa_news_learn.sh` (`cpp/bin/osa_news_learn`) | cron 04:30 Tue-Sat | the news store, the hot list events, minute bars |
| `var/osa_learn/learn.gxd` (+ `.btx`) -> `db/news_learn_ingest` | `cpp/bin/osa_learn_ingest --once` (after the learn job) | with the learn job | the learn records |
| `var/osa_news_db/learn` -> `db/news_learn/` | `cpp/bin/osa_news_learn_db --nightly` | cron 05:30 Tue-Sat | the learn records and phrase deltas |
| `news/calibration/calibration.json` | `automate/osa_news.sh calibrate` | cron 03:10 daily | rated news items of the last 90 days, daily bars |
| `screeners/sip/validation/learning.jsonl`, `sip_confidence.json` | `automate/osa_sip_validate.sh` | cron 05:32 (previous day), 16:35 (13:35 on an early close) | archived SIP lists, 5-minute bars, trader ledgers |
| `screeners/sip/validation/sip_session_scores.*` | `automate/osa_sip_session_scores.sh` | cron :12, 05-20 | the same |
| `var/osa_regression/<sip\|sip_trader>/corrections.json` | the regression manager (`osa_sip_regression_manager.sh ensure`, `cpp/bin/osa_regression_fit`) | when its inputs change, every 6 h, nightly 02:30 | `learning.jsonl`, session scores, trader ledgers (30 days) |
| `var/osa_forecast/forecast_model.json`, `calibration.json` | `automate/osa_forecast_fit.sh` (`cpp/bin/osa_forecast_fit`) | cron 20:35 Mon-Fri | archived SIP lists and bars |
| `proc/osa_forecast/<day>/scores.jsonl`, band factors in `calibration.json` | `osa_forecast_score` | cron every 5 min, 04-20 | that day's cones against the bars |
| `var/osa_forecast/spike_model.json` | `automate/osa_class_cone.sh sip-fit` (Python `python/osa_forecast_classes/spike_fit.py`) | SIP manager 20:20 | forecast inputs, 5-minute bars, list archives |
| `var/osa_forecast/{tam,fam}_model.json` | `automate/osa_class_cone.sh tam\|fam` (Python `hold_cone.py`) | hold manager, after each good main run (refit once a day) | the hold models' daily bars and top 10 |
| `var/osa_learn_db/oodb/<day>/`, `db/learning/export/` | `automate/osa_learn_db_review.sh` (`cpp/bin/osa_learn_db`) | cron 20:00 Mon-Fri | ledgers, journal, SIP lists, bars, news ids |
| `patterns/{detections,outcomes,candles}` | `automate/osa_patterns.sh` (`osa_patterns_collect`) | cron 20:25 Mon-Fri | bars |
| `var/osa_patterns/patterns.gxd` -> `db/patterns` | `automate/osa_pattern_ingest.sh` | cron 20:40 Mon-Fri | the pattern files |
| `patterns/edges.json`, `edge_patterns.json` | `automate/osa_patterns.sh study ...` (`osa_pattern_study`) | cron 20:55 Mon-Fri | the pattern outcomes (fit / test windows) |
| `screeners/sip/labels/<day>.jsonl` | `automate/osa_outcome_labels.sh` | cron 20:12 Mon-Fri | the gainers / losers history |
| `var/osa_core_scoreboard/*` | `automate/osa_core_scoreboard.sh` | SIP manager 20:35 | every core's ledger, the regime |
| `screeners/sip/validation/nextday/odds.json` | `automate/osa_sip_nextday_scan.sh replay --start D --end D --write-odds` | by hand | next-day scan replays |
| `var/osa_analogs/corpus/`, `study_<stamp>/` | `automate/osa_analogs.sh build\|study` | by hand | `patterns/candles` |

Rule based, not learned (no training step): the news rating rules (the learn job only suggests edits in
`learn/phrases/suggested_rater_changes.md`), the news vectors (a frozen spec), similar setups (a nearest-neighbour
search over `db/learning/export`, nothing fitted), the market regime (`var/market_regime/regime.json`, a fixed
SPY drawdown / SMA rule, cron 20:25), the macro surprise scale (fixed constants), the hold `params.json` (set by hand
or promoted with `automate/osa_hold_core.sh promote`), the news gate table.

## News learn

- Command: `automate/osa_news_learn.sh` (default `--last`, the last trading day). It runs `cpp/bin/osa_news_learn`,
  then `cpp/bin/osa_learn_ingest --once`. `--dry-run` shows what it would do.
- Output: `learn/runners/<day>.jsonl` and `learn/phrases/items/<day>.jsonl` (append-only by key), the rollups
  `learn/priors/priors.json`, `learn/trends.json`, `learn/phrases/phrase_stats.json`, `ranked.json`,
  `phrase_delta_<day>.json`, and `learn/priors/queue_<day>.json`. Bar cache: `learn/cache/bars`.
- Used by: the news hot list's run probability (priors), `osa_news_learn_db` (phrase deltas).
- Backfill: `--day D` or `--from D --to D`; `--rollup-only` rebuilds the priors, trends and phrase rollups from the
  records alone; `--offline` uses only cached bars. Records are append-only, so a rerun adds only new keys: to
  rebuild from scratch move `learn/` aside and run `--from <first news day> --to <yesterday>`.
- Object databases: `cpp/bin/osa_learn_ingest --rebuild` (also reads `learn/archive/`), `--stats`;
  `cpp/bin/osa_news_learn_db --backfill FROM [TO]`, `--check DAY`, `--roundtrip DAY`, `--parity DAY`.

## News calibration

- Command: `automate/osa_news.sh calibrate [--days 90] [--min-n 20] [--json]` (`cpp/bin/osa_news_hot`); the facts
  cache it reads is refreshed by `osa_news.sh facts` (cron 02:40).
- Model: per rating rule, `conf_cal = (hits + prior*10) / (n + 10)`, only for rules with at least `min_n` items.
- Output: `news/calibration/calibration.json`, `report.txt`. The hot list uses it when its setting
  `calibrated_conf` is on (gates `min_conf`, `moving_min_conf`).
- Rebuild: every run recomputes the whole window.

## SIP validation and confidence

- Command: `automate/osa_sip_validate.sh` (`cpp/bin/osa_sip_validate`): `--validate DAY` scores one past day's
  lists against the bars (stop checked first) and rewrites `learning.jsonl` / `learning_short.jsonl`;
  `--confidence` rebuilds `sip_confidence.json` from `learning.jsonl` only (no network).
- Rebuild: run `--validate D` for each past day (oldest first), then `--confidence`.

## SIP regressions

- Command: `automate/osa_sip_regression.sh fit|show --model sip|sip_trader` (`cpp/bin/osa_regression_fit --live`).
  `sip` fits, per session, a score bias, a ridge on the feature errors and buy / target / stop factors, shrunk by
  n/(n+20); `sip_trader` adds the trader ledgers of the last 30 days.
- Schedule: the regression manager (`osa_sip_regression_manager.sh --model M ensure`, cron every minute) fits when
  asked, when the inputs change, when there is no corrections file, every `refit_hours` (6) and at `nightly` (02:30);
  config `etc/osa_regression/config.json`.
- A failed fit writes nothing (the old corrections stay, 36 h maximum age). Each fit is logged in
  `var/osa_regression_cpp/fit_gate.jsonl`. Used by the SIP run and the trader.

## Forecast cone

- Fit: `automate/osa_forecast_fit.sh [--dry-run] [--fit-date D] [--threads N]` (`cpp/bin/osa_forecast_fit`): ridge
  quantile heads, logistic plan odds and a dip head; a holdout calibration and a walk-forward backtest keep only the
  heads that beat the baseline. `--reset-calibration` starts the band calibration again.
- Score: `osa_forecast_score` (every 5 minutes) scores the day's cones and adapts the band factors.
- Cone runs: `cpp/bin/osa_sip_cone`, started by the SIP run when `var/osa_sip_run_cpp/cone.on` exists; its object
  database `var/osa_forecast/oodb/` (`osa_forecast_db --once | --rebuild | --check | --roundtrip`).
- Spike model and class cones are Python in production too: `osa_class_cone.sh sip-fit` (last 5 days held out) and
  `osa_class_cone.sh tam|fam` (`hold_cone.py --refit` forces a refit).
- Tests: `automate/tests/run_osa_forecast_tests.sh` (C++ vs Python within 1e-5).

## Learning database, patterns, analogs

- `automate/osa_learn_db_review.sh [DAY]` (`cpp/bin/osa_learn_db --review DAY`); rebuild
  `cpp/bin/osa_learn_db --build FIRST [LAST] --rebuild`; check `--check`, `--roundtrip`.
- Patterns: collect (`osa_patterns.sh`, backfill `--from/--to`), ingest (`osa_pattern_ingest.sh`, rebuild
  `cpp/bin/osa_pattern_ingest --rebuild`), study (`osa_patterns.sh study --fit FROM:TO --test FROM:TO`: the edges
  the traders read).
- Analogs: `automate/osa_analogs.sh build | study | query` (walk-forward study; queries see only earlier days).
- Similar setups (`automate/osa_similar.sh`, trader setting `similar_setups`, default off) read the learning exports.

## Rebuilding everything from scratch

On a new install with history (news store, SIP list archives, ledgers, bars) in place, in this order:

1. `automate/osa_news_learn.sh --from <first day> --to <yesterday>`, `cpp/bin/osa_learn_ingest --rebuild`,
   `cpp/bin/osa_news_learn_db --backfill <first day>`.
2. `automate/osa_news.sh facts`, then `automate/osa_news.sh calibrate`.
3. `automate/osa_sip_validate.sh --validate D` for each past day, then `--confidence`; `osa_sip_session_scores.sh`.
4. `automate/osa_sip_regression.sh fit --model sip`, then `--model sip_trader`.
5. `automate/osa_patterns.sh --from D --to D`, `osa_pattern_ingest.sh` (`--rebuild`), `osa_patterns.sh study ...`.
6. `automate/osa_learn_db_review.sh DAY` per day (or `cpp/bin/osa_learn_db --build FIRST LAST --rebuild`), `cpp/bin/osa_outcome_labels --days N`.
7. `automate/osa_forecast_fit.sh`, `automate/osa_class_cone.sh sip-fit`, and the class cones with `python3 python/osa_forecast_classes/hold_cone.py --class tam|fam --data $OSAdata --refit`.

Without history, start the schedule and let the files build: the regression manager and the cone keep the code
defaults until their first fit.

## Validation

- Each fit has a built-in gate: the forecast holdout and walk-forward backtest, the regression shrinkage and failed-fit
  rule, the calibration `min_n`.
- C++ vs Python parity: `automate/tests/run_osa_forecast_tests.sh`; the development tree's
  `automate/osa_sip_regression_cpp.sh shadow` (regression), `python/osa_news/tests/test_learn.py`,
  `test_calibrate.py`, `python/osa_sip/tests/test_forecast.py`, `test_regression*.py`, `test_validate_cpp.py`.
- Object databases: `--check` / `--roundtrip` of `osa_learn_db`, `osa_news_learn_db`, `osa_forecast_db`.

## The development twins (this repository)

Each production builder has a Python twin here, used for development and the parity tests; none runs on a schedule
in production. Run them against a scratch or development data root, never the production one: the dev cores and
`osa_class_cone.sh` write under `$OSA_DEV_DATA` (`~/osa_public_data`); the other wrappers take the data root from
`OSAdata` / `--data`, so point it at a copy (docs/DEVELOPMENT_MODEL.md).

| Production | Python twin |
|---|---|
| osa_news_learn, osa_news_hot calibrate | `automate/osa_news.sh learn ...` / `calibrate` (`python/osa_news`, `osa_news.learn.cli`) |
| osa_sip_validate (validation, confidence, session scores) | `python osa_sip/osa_sip_analyzer.py --validate` / `--confidence` (`automate/osa_sip_validate.sh`) |
| osa_regression_fit | `automate/osa_sip_regression.sh fit --model M` (`python/osa_sip/osa_sip/regression/`); `automate/osa_sip_regression_cpp.sh shadow` compares with the C++ |
| osa_forecast_fit | `automate/osa_forecast.sh fit \| backtest --out DIR` (`python/osa_sip/osa_sip/forecast/`) |
| spike / class cones | `automate/osa_class_cone.sh sip-fit \| tam \| fam` (writes `$OSA_DEV_DATA`) |
| osa_patterns_collect / study | `python osa_sip/osa_patterns.py` |
| osa_analogs, osa_similar | `python osa_sip/osa_analogs.py`, `python -m osa_sip.similar` |
| osa_outcome_labels, osa_market_regime | `python3 -m osa_sip.outcome_labels`, `python -m osa_sip.market_regime refresh` |
| osa_learn_ingest, osa_learn_db, osa_news_learn_db | the C++ programs of this repository's `cpp/` (docs/BUILDING.md) |
