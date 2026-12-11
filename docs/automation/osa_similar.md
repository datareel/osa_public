# Similar setups (osa_similar.sh, python/osa_sip/osa_sip/similar.py)

design rule 11/12: "The learning database should be where we go to find similar setups." This is the dev (Python) version
of that search. It is read only and nothing in the trader calls it unless `similar_setups` is set to `log`
(default `off`).

## What it reads

| Source | Used for |
|---|---|
| `$OSAdata/db/learning/export/YYYY/MM/DD[.vN].txt` (the nightly learning export, the last version of a day) | Decision (taken / refused / missed), its SetupSnapshot, Trade, LossReview, the day's TradingDay |
| `$OSAdata/journal/losses/annotations.jsonl` (the last record of each id; `learn: false`: neither labels, lessons nor facts) | labels, lessons, facts (market cap, float % of outstanding, toxicity) |
| `$OSAdata/screeners/sip/reports/archive/history/` (the day's top10 / candidates lists and its last universe file) | market cap, float and outstanding shares |

The export lines are read with `cpp/osa_learn_db/osa_learn_db_reader.py`; ListPick lines are skipped (most of a
day). A day without an export (today before 20:00) is simply not in the window.

## The query

- `--ticker T --day D --time HH:MM`: the ticker's last decision at or before that minute in the learning DB (a taken
  decision wins within its minute), with its snapshot's features.
- or the features as flags (they also override a DB query): `--session --price --vs_vwap_pct --rsi --from_high_pct
  --day_change_pct --toxicity --market_cap (36M, 1.2B) --float_pct --news_rating --news_age_min --spy_vs_vwap_pct
  --spy_day_pct`.
- `--label NAME`: only setups with that label (an annotation label, or a loss review's likely cause such as
  `chased_extended`). With no features, the labelled setups newest first.

The window is `--days N` calendar days before the query day (default 5), plus the query day before the query minute
(no look-ahead) only with `--same-day`; by default only the past days are read. The query's own ticker on its own day is the same event and is
left out. One setup per day + ticker (its taken decision if it has one, else its nearest decision): a refusal that
repeats every cycle counts once (`--all-decisions` keeps every decision).

## The distance (fixed by hand, nothing learned)

A query with a session compares only setups of the same session (a fixed rule). Each feature the query has gives a
term |query - candidate| / scale, capped at 3; a feature the candidate lacks counts 3 (the cap: data-poor setups do
not rank near). The distance is the weighted root mean square of the terms. Values the source did not
give (NaN, the object's `missing` list, a snapshot with no bars) are not used as zeros.

| Feature | From | Scale = 1 | Weight |
|---|---|---|---|
| session | the decision's session | must match (filter) | - |
| price band | snapshot price | one doubling (log) | 1 |
| % vs VWAP | snapshot | 5 points | 1 |
| RSI 14 | snapshot | 15 points | 1 |
| % from the high | snapshot | 10 points | 1 |
| % on the day | snapshot (vs the prior close) | 20 points | 1 |
| toxicity | decision (else the annotation) | 25 points | 1 |
| market cap | annotation facts, else the SIP lists / universe | 4x (log) | 0.5 |
| float % of outstanding | annotation facts, else universe Float / Outstanding | 25 points | 0.5 |
| news rating | snapshot (dumped -3 ... explode +3) | 2 steps | 1 |
| news age | snapshot (minutes) | 4x (log of 1 + minutes); news vs none = 1 | 0.5 |
| SPY vs VWAP at the minute | snapshot (regime) | 0.5 points | 0.5 |
| SPY day change | TradingDay (regime) | 1 point | 0.5 |

**Not available:** the sector ETF trend. Neither the learning DB nor the run inputs read here store sector ETF bars
(only SPY / QQQ / SOXX day changes on TradingDay), so it is skipped and the output says so.

## The result

The k nearest (default 8), each with its distance, the features shared, the outcome and its labels / lessons, and
ONE summary line:

```
8 similar (post, 120 past setups searched): taken 1: win rate 0/1 (0%), avg -5.7% P&L; refused/missed 7: win rate 1/6 (17%), avg -9.0% afterwards; top labels: ...
```

- **Result:** taken = the trade's P&L %; refused = how the stock ended after the refusal (`after_last_pct`); missed =
  the list's own result. The line reports taken trades and refused / missed setups apart. A win is a result over 0. A taken decision that never filled has no result.
- There is no "not enough data": an empty window is `0 similar (..., 0 past setups searched): taken 0: ...`.

## The trader hook (off)

Settings (trade_settings_*.json): `similar_setups` `off` (default) | `log`, `similar_days` (default 5).
With `log`, an entry decision that reaches the last checks (entered or refused) gets a ledger line
`{"event": "similar", "ticker", "decision": "entry"|"refused", "key", "reason": <the summary line>}`; the cockpit's
feed shows the `reason`. A new line is written only when its `key` changes (n, the win counts, the top labels), not
when only a price or a news age moves. It never changes a decision and never raises.

- **Loading:** the trader's cycle start (`prime`) starts a background thread that loads the past days (the setup cache
  `$OSAvar/osa_similar/setups/YYYY-MM-DD.json`, keyed by the export's name, size and mtime and the annotations file;
  else the export, then cached). Until it is done the hook returns nothing; the decision path only reads memory, except one wait per
  process of at most 1.5 s when every day of the window was already cached (never when cold). Each day's load fills
  its own event and library: an old thread at a day rollover cannot mark the new day ready.
  Cache files of days before the window are pruned; the cache is temporary and rebuilt when missing.
- **Query features** from the list row: price, Change, Session_High, Market_Cap, Toxicity, News_Rating,
  News_Hot_Time. Left out: % vs VWAP and SPY vs VWAP (not on the row) and RSI (the row's RSI_14 is daily, the
  snapshot's intraday: not the same source).

## Tests

`python3 -m unittest tests.test_similar` (from python/osa_sip): synthetic exports only.
