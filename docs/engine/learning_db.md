# The learning database

One place that records what the program did and what came of it, so an AI core (or the operator) can look back. It is
information. It sets no rule, blocks no trade and gives no advice, and an AI core may read it or ignore it.

Python twin: engine only in this release.

Code: `cpp/src/learn/` (`learning_db.h`, the program `osa_learn`). Tests: `cpp/tests/test_learning_db.cpp`.

## What it holds

The store is `$OSA_PROD_DATA/memory/learning.oodb`, the same kind of database as the trade memory
(the memory store), so the nightly backup takes it.

| Record | What | How often |
|---|---|---|
| rules | a core's settings, or a screener's | when they differ from the ones before |
| pick | a stock on a screener's list, with its score and levels | the first of the day; again when the score moved by 10 points or the entry state changed |
| decision | what a core did with a stock (placed, refused, waiting, dropped, expired, manual) and why | the first of each kind of reason, per core, stock and day |
| outcome | what the stock did after a screener's first pick of it that day | once, after 20:00 |
| refused | what the stock did after a core refused to enter it | once per core, stock and kind of reason, after 20:00 |
| news | what the stock did after strong news about it (rated up_lot, explode or down_lot): the price after 5, 15, 30 and 60 minutes and at the end | the first story of a stock and direction, after 20:00 |
| trade | a closed trade | once |
| suggestion | a setting an AI core would change, and why | once |

Picks, decisions, outcomes and trades name the rules that were in force at that moment, when they are known.

An outcome is measured from the open of the first 1-minute bar at or after the pick: the move after 5, 15, 30 and 60 minutes
and at the end of the day's bars, the best and the worst, and whether the row's target or its stop came first. A bar
that touched both counts as the stop. Moves are in percent in the pick's favour. A stock with no stored bars has no
outcome; the run says how many.

An AI core's notes and set-ups are its own and are never read here. Its trades are.

## What an AI core gets

Once the tables exist, the context of each AI call names their folder ("learning": the folder, the files, when they were
written) and the AI may read the files. Nothing of them is put in the context, and nothing asks it to follow them.

An answer may carry `"suggest": [{"setting", "value", "why"}]`: settings the AI would change. They go to
`cores/<core>/suggestions.jsonl` and `suggestions.csv`. No program reads them to change a setting: the operator decides.

## The clean start

`$OSA_PROD_DATA/etc/learning.json` names the first day that counts:

    {"start": "2027-01-04"}

Nothing of osa_prod from before that day is stored. Without the file nothing is stored at all, and the job says so.

## Running it

The manager job `learning_update` runs `osa_learn update` at 20:50 on trading days. It reads files the cores already
write, makes no request, and no trading program waits for it. It can be run again at any time: what is stored is
not stored twice.

    osa_learn update [--day YYYY-MM-DD | --all]
    osa_learn tables
    osa_learn import-old --from DIR

`import-old` brings in the older program's closed trades from its data folder, which it only reads. They are marked `v1`, and the
tables never add them to osa_prod's.

## The tables

`$OSA_PROD_DATA/learning/`, written again at each run:

| File | What |
|---|---|
| `brief.md` | the counts and one line per core |
| `trades.csv` | every closed trade, with the rules its core had at the entry |
| `by_<what>.csv` | the trades summed by core, model, setup, side, time of day, price, gap, relative volume, news and regime |
| `picks.csv` | each screener's picks |
| `outcomes.csv`, `screeners.csv` | what each pick did, and the average by screener |
| `decisions.csv`, `decision_counts.csv` | what each core did with a stock, and how often each reason came |
| `refused.csv`, `refused_by_reason.csv` | what each refused stock did, and the average by core and reason |
| `news.csv`, `news_by_rating.csv` | what each stock did after its news, and the average by rating |
| `suggestions.csv` | the settings the AI cores would change; none is applied |
| `rules.csv` | when each core's or screener's rules changed |
