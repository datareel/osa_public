# Hold plans (TAM and FAM)

The TAM swing trade model and the FAM long hold model write the plan books that the hold trader follows, the pages
the website shows and the CSV files other programs read. One command, `osa_services hold`, runs either model.

Python twin: [Hold plans](../hold_plans.md)

The hold trader itself (`cpp/src/hold`) is not part of this service: it reads the books written here
([Cores](cores.md)).

## Command

    osa_services hold tam|fam run|follow|watchlists [--core NAME] [--now ISO] [--bars FILE] [--hot FILE|none]
              [--params FILE] [--osa-data DIR] [--core-in DIR] [--out DIR] [--user NAME] [--no-watchlists]
              [--log FILE] [TICKER ...]

| Mode | What it does |
|---|---|
| `run` | the full run: the stock pool is scored, the top 10 plans are issued and followed, every watch list gets its plans, and every page and file is written. Extra tickers on the command line join the pool |
| `follow` | each open plan is moved on the hourly bars since its last check, and every page is written again; the scores and top 10 stay those of the last full run |
| `watchlists` | the watch lists' plans and pages only |

One run, then exit. `$OSA_PROD_DATA` must be set.

| Exit | Meaning |
|---|---|
| 0 | done |
| 2 | done, but some stocks could not be analyzed |
| 1 | failed (a refused params file, for one) |
| 3 | another run of the same model holds the core's lock |
| 64 | usage |

| Option | Default |
|---|---|
| `--core` | `main`; a dev core reads and writes `cores/hold/<model>/<core>/` |
| `--osa-data` | `$OSA_DATA`: the older program's data root, read only |
| `--core-in` | the core's folder under that root: its watch lists, previous books and rows |
| `--out` | the output root (a dev core: `.../cores/hold/<model>/<core>`); a folder inside the older program's data root is refused |
| `--bars` | `var/osa_hold/<model>/bars_latest.json` |
| `--hot` | `news/hot/hot_list.json` (`none`: no news events) |
| `--params` | `$OSA_PROD_DATA/etc/hold/<model>/<core>/params.json`, else the built-in values |
| `--now` | the clock (tests and replays) |
| `--log` | `$OSA_PROD_DATA/logs/hold_<model>_<core>_<day>.log` |

A core's state is read from the output root when it has one, else from the core's folder in the older program's
data root, so the first run starts from the existing books.

## Inputs (files only)

No market-data or fundamentals call is made here.

| Input | Where |
|---|---|
| Daily and hourly bars | the bars file: `{"1d": {SYM: [[day, o, h, l, c, v], ...]}, "60m": {SYM: [[UTC seconds, o, h, l, c, v], ...]}}` |
| Stock pool | the newest screener overview and ownership tables (at most 96 hours old at the run's time), else the seed list `cpp/src/data/hold/seed_pool.txt` |
| TAM earnings dates | `all_stocks/summary_reports/all_stocks_summary.csv` |
| FAM fundamentals | the cache `var/osa_fam/fundamentals/<T>.json`, used when fresh ([Market data](market_data.md)) |
| News events | the hot list: strong up names join the full run's pool; strong down items after a plan was issued give it a TRIM or SELL warning |
| Watch lists | `profiles/<user>/watchlists/*.txt` of the core |
| Params | the model's parameter table (below) |

A stock with no bars or no fresh fundamentals is listed as not analyzed.

## Outputs

Relative to the output root; `<m>` is `tam` or `fam`:

| File | Read by |
|---|---|
| `screeners/<m>/reports/<m>_plans.json` | the hold trader, the website, the trading tools: `{"active": {...}, "closed": [...], "cooldown": {...}}` |
| `screeners/<m>/reports/<m>_top10.csv` | the trading tools (at most 26 hours old) |
| `screeners/<m>/reports/<m>_top10*.inc.html`, `<m>_top10.html`, `<m>_summary.json`, `<m>_candidates.csv` | the website, the follow run |
| `screeners/<m>/reports/archive/...` | history (the newest 60 run stamps) |
| `profiles/<user>/reports/<m>/...` | the watch list pages, CSV files and plan books |
| `fam/<T>/...`, `fam/summary_reports/...` | the FAM company reports and the fundamentals summary |
| FAM only: `..._derived.inc.html`, `fam_candidates_public.csv`, `<T>_public.inc.html`, `fam_summary_public.{csv,inc.html}` | the web host, under the full files' names: derived-only copies without the vendor's values as received (A224; [File contracts](file_contracts.md)) |
| `all_stocks/osa_fam_last_update.txt`, `osa_tam_last_update.txt` | the website (epoch seconds; the FAM one at the end of the main core's full run, the TAM one by `market tam-report`) |
| `var/internal/...` | the internal twins (every column) and `<m>_rows.json`, read by the follow run |

Every file is written atomically, and one run writes all of its files together.

## Parameters

Each model's rule numbers are a typed table: a name, a built-in value, a range, and whole or not. A params file
(`{"params": {name: number}}`; keys starting with `_` are comments) may set any of them. An unknown name, a value that
is not a number, out of its range, or not whole where it must be refuses the file, and the run does not start.

## A test core against the main one

    osa_services hold tam|fam compare CORE
    osa_services hold tam|fam promote CORE [--apply] [--force]

`compare` prints, for the main core and a test core of the model, the last run and its top 10, the active and closed
plans with the closed plans' results, what the trading cores that follow each plan book made of it, and every
parameter that differs. It writes nothing.

`promote` makes the test core's parameters the main core's from its next run. Alone it prints what would change; with
`--apply` it writes `$OSA_PROD_DATA/etc/hold/<model>/main/params.json` and keeps the old file beside it as
`params.json.prev_<stamp>` (the undo). It refuses between 04:00 and 20:00 of a trading day unless `--force`, a core
with no parameter file, and a file the run itself would refuse. It changes the plan model only; the trading settings
(`hold` in core.json) are changed as in [Configuration](configuration.md).

## Jobs

| Job | Command | When (trading days) |
|---|---|---|
| `hold_tam_full` | `osa_services hold tam run` | 03:00 and 20:30 |
| `hold_tam_follow` | `osa_services hold tam follow` | hourly from 10:35 to the close, and the close + 10 |
| `hold_fam_full` | `osa_services hold fam run` | 21:30 |
| `hold_fam_follow` | `osa_services hold fam follow` | hourly from 10:50 to the close, and the close + 20 |

All ship disabled. A dev core is one more job of the same command with `--core NAME`, after the main core's run of
the slot (it reads the same bars file). Production runs a second, private hold core this way (A103); in this tree it
is the stub `tam_private` / `fam_private` and has no jobs.

**The bars file first (A101, A102).** `market_history_tam` runs at 02:25 and 19:55, `market_history_fam` at 20:55
(each with a 30 minute limit, so it is done before the slot's plan runs), and `market_history_*_follow` 5 minutes
before each follow run. Each full or follow run on the default roots writes `$OSA_PROD_DATA/market/hold_symbols_<m>.txt`
at its end (SPY, every core's pool with that core's params, the active plans of every plan book and watch list book,
every watch list ticker, the hot list's up names); `market history` works the same set out itself, so its first run
needs no file.

**Public pages (A243).** No news wording goes to a public page or a public CSV file: a public CSV loses every column
named for news, headlines or articles, its news catalyst rows and every `; ` part of a cell with a banned word, and
each public text file is checked (a banned word left in it is logged). The banned words (news, headline(s),
article(s), the news rating codes, explode(s/d), surge(s/d), "source(s):") match as whole words in any case, so
"Surgery" or "Resurgence" are not news wording. One rule for the TAM / FAM pages and the SIP and TAM report CSV files
(`pandas::public_banned_re`, `cpp/src/core/pandas_csv.h`).

**The hot list freeze (A240 FAM, A245 TAM).** The news hot list changes all evening, so a stock that turned hot
between the nightly data jobs and the plan run was in the pool with no bars or fundamentals and failed. Now the
first data job of the night freezes the day's hot up names: `market fam-fundamentals` writes
`$OSA_PROD_DATA/market/hold_hot_fam.json`, `market history --model tam` writes `hold_hot_tam.json` (`hold_hot_freeze/1`:
`day`, `frozen_at`, `symbols`, `carried`, `late`; TAM also has a `slot`, `am` before 09:30 or `pm` from 17:00). The
first freeze of a day (or slot) holds; the bars job and the full runs take their hot names from it. A name that turns
hot after the freeze is logged "joined later, analyzed next night", added to `late`, and carried into the next freeze
once (when the last one is at most 4 days old), never failed. With no freeze for the day the run reads the live hot
list. Not frozen: the event warnings, the follow runs (no hot candidates) and runs with `--out`, `--core-in`, `--bars`
or `--hot`; `--hot-freeze FILE|none` names another file or none. The plan run stays a files-only program, so a run
can be replayed from its files.

**Exit code (A244).** `osa_services hold` exits 0 when every stock was analyzed, and also when the only stocks not
analyzed have too short a daily history (a recent listing): the run logs a WARNING naming them and its summary counts
them ("N failed (M too-short history)"). A few other stocks not analyzed (no bars, no fresh fundamentals, an error) are
a WARN naming them, exit 0. It is exit 2 when more than max(2, 2% of those analyzed) are missing in one run, or one
stock is missing 3 full runs in a row ([Health and alerts](health_alerts.md)).

## Manual buy tickets

The hold trader also takes manual buy tickets from the manual trade window ([Windows](windows.md)), as a
`manual_order/1` request with `"action": "buy"`. Only a rules hold core in virtual whose core.json has
`hold.manual_buys: true` accepts one. A ticket is a plan with its own shares, a limit, an optional stop and targets,
and a buy-by day (default 5 trading days). The next trading pass (at once while the market is open) adopts it, even
when the plan book cannot be read, places a DAY limit buy through the money gate, and retires it if it is not filled
by its buy-by day. One plan per ticker: a second ticket for a ticker the core holds or waits to buy is refused.
`sell` sells every share at the next 5-minute bar while the market is open (else at the next open), or with a `limit`
offers them at it each day until they sell, the stop still working (A436); `cancel` drops a ticket or a waiting
manual position; `flatten` both. Every step is in `hold/steps.jsonl`.

## Slots and ended plans (A434)

* **A full core.** A plan that finds `max_open_plans` taken waits (journal type `wait`) and is offered the next free
  slot, oldest issue first, until its `entry_by`. A plan whose stock is at or under its stop takes no slot. An AI plan
  is for its own day and is still skipped.
* **A plan the model closed.** It buys no more average-down shares from the next trading pass. SOLD or CLOSED sells
  the position at that pass. STOPPED sells it only when the core's `stop_rule` is the plan's stop; on the wider or
  disaster stop the position keeps that stop, its targets and its time limits.
* Each step record carries `"rules"`: 2 since A434, 3 since the day is made in steps (A467, [Cores](cores.md) "Hold
  cores"). A record is always replayed under its own rules.

## Stock splits (A433)

On a split's ex date (`market/splits.json`, [Market data](market_data.md)): a held position's shares are multiplied by
new / old at the 09:30 start step, its stop, targets and add levels divided by the same ratio, the cost unchanged, a
part of a share paid in cash; the split goes into the step record and the journal (`split`) and is applied once. A
waiting plan or manual ticket issued before the ex date is put at the new scale the same way. A plan run puts an
active plan at the new scale (the plan's `splits`, a `split` event), issues no plan on the ex date before the first
trade, and scales bars the provider has not adjusted yet. A plan or position no split touched has no `splits` key.

## Trade memory (shadow)

The hold trader keeps a trade memory record of each closed hold of a rules hold core that has a `memory` block. Before
a hold opens, the plan is looked up in the shared store (earlier days only); the verdict is logged and counted, and
never changes an order ([Memory and replication](memory_replication.md)).

## Not ported

The class forecast cones, the macro hooks, and the news columns of the internal files. The TAM technical report
pages are written by `market tam-report` ([Market data](market_data.md)).

## Tests

`test_hold_data` (the pieces) and `test_hold_data_parity` (the older program's own files of a recorded day: plan
books, top 10 files, watch list pages and FAM reports byte-equal).
