# What only the engine does

A few parts of the engine (the C++ code base in `osa_prod/`) are left out of the Python twin on purpose. Each one needs something the twin
never has: a broker account, a second computer, a web host, a live data run, or a private core. This page names each
one, says what a user of the public tree misses, and what to use instead.

The jobs among them are marked `not_in_build` in `etc/jobs.json`. Such a job cannot be enabled in the twin: the file
is refused, naming the job ([Manager and jobs](manager_jobs.md)).

## The edge cores and the runners list

**What it is.** Production runs two private edge cores, `tqqq_trend` and `runner_shorts`, and the job
`market_runners` (`osa_services market runners --live`) that writes the second one's list of the day before the open.

**What you miss.** Their rules are private. In this tree both code bases ship model `edge_rules` and the list's
selection as private core stubs: the cores are disabled placeholders, the model places no order, and the list has
no stock in it ([Edge cores](engine/edge_cores.md)). The list's borrow quotes are a broker call besides, so the twin
does not run the job at all.

**Instead.** Use the public day cores (`public`, `open_momentum`, `short_bias` and their simple twins) to study a
setup, or write a model of your own beside them ([Cores](cores.md)).

## The learning database

**What it is.** The job `learning_update` (`osa_learn update`) puts the day's picks, decisions, rules, outcomes and
closed trades of every core into one record database, then writes the tables an AI core may read
([The learning database](engine/learning_db.md)).

**What you miss.** The twin has no `osa_learn` and keeps no record database, so it builds no tables.

**Instead.** The AI Trader's context reads the tables when they are there: put a `learning/` folder with `brief.md`
and its CSV files under `$OSA_PUBLIC_DATA` (`python/osa/cores/ai_learning.py`). Every input the database is built
from (the cores' journals, plans and trade files) the twin writes in the engine's format, so you can read those
directly.

## The loss review (`osa journal losses`)

**What it is.** The job `loss_review` writes why each losing trade of the day lost: `reports/losses/<day>.md` and
`.jsonl`, from the cores' own records and the news store ([Core administration](engine/core_admin.md)). It is
internal: never exported or uploaded.

**What you miss.** The twin has no `journal losses` command.

**Instead.** `osa journal export` writes the day's trades as a document, with a packet per trade (`--packets`), from
the same journals. The trade report (`python/osa/report/trade_report.py`, [Reports](reports.md)) lists every close
with its realized P/L.

## The standby computer

**What it is.** `automate/osa_standby.sh` keeps a second computer ready to take the engine over: the job
`standby_settings` sends it the settings and the small state files, and `standby_check` asks whether it could take
over now ([The standby computer](engine/standby.md)). Memory replication (`memory_repl_send`) and the nightly
memory backup (`memory_backup`) go with it.

**What you miss.** The twin runs on one computer and keeps no record database, so there is nothing to send or check.
The script is not in the public copy.

**Instead.** Nothing is needed for development. Back up `$OSA_PUBLIC_DATA` the way you back up any folder. The
pages [Memory replication](memory_replication.md) and [Takeover](takeover.md) explain what production does.

## The Level 2 book reads

**What it is.** The job `webull_depth_shadow` (`osa broker depth-shadow`) reads a broker's order book each minute
for the stocks the day cores hold and work, then the AI candidates and the day list, inside the broker's rate window,
and writes derived numbers only ([Level 2](engine/level2.md)). Each call carries its
own time and a run waits out a full window up to its deadline; with `wanted_list` on in `etc/webull_depth.json`
(off), it reads the stocks the cores asked for right after the held ones, and it sets or removes the flag file
`var/level2/wanted_list.on` from that setting.

**What you miss.** The twin has no broker account and no depth reader, so nothing reads a book and nothing paces such
reads. Its cores read a Level 2 file only when one is there (`level2_mode`, `python/osa/trading/level2_book.py`);
none is written, so a core with a mode that needs a book treats every book as missing.

The cores' side of the wanted list is in the twin: an entry refused for "no fresh book" puts its symbol in
`$OSA_PUBLIC_DATA/var/level2/wanted_<day>.json` (schema `level2_wanted/1`, each symbol with the time it was last
wanted, kept 15 minutes), at most once a minute a symbol, and only while `var/level2/wanted_list.on` is there. The
twin has no depth job to set that flag, so the file is written only when you make the flag yourself
(`python/tests/test_level2.py`, `test_wanted_list_only_while_the_flag_is_there`).

**Instead.** Keep `level2_mode` at `shadow` or `off`, or put a day file of derived readings in the engine's format
under `$OSA_PUBLIC_DATA/var/level2/` for a test.

## The broker's asset list for the borrow check

**What it is.** From `shortable_check_since` (2026-12-25 04:00) a rules core sells short only a stock the broker's
asset list of the day does not mark not shortable: such a short is refused "not shortable at the broker"; when that
day's list is missing the status is "unknown" and the short is not refused for it ([Brokers and the live path](engine/brokers_live_path.md) "The
borrow check"). The list itself comes from a broker call, made on the stock project's side.

**What you miss.** Only the broker call. The check is in the twin (`python/osa/trading/borrow.py`, [Core
settings](core_settings.md) "Short selling"): its manager reads the stock project's copy of the list
(`var/osa_sip/cache/alpaca_assets.json` in `OSA_PUBLIC_OSA_DATA`, read only), keeps each reading in the core's day
inputs and warns once (`borrow_list:<day>`) when the day's list is still missing after `borrow_list_warn_after`.
Without that folder every status is "unknown": no short is refused for borrow (the warning still comes once a day).

**Instead.** Point `OSA_PUBLIC_OSA_DATA` at a stock project folder that has the day's list, or set
`shortable_check_since` to "" in a test core to study shorts without it. The `hard_to_borrow` list in a core's
settings still keeps the stocks you name out of its shorts.

## Small parts of the engine

These are in the engine and not in the twin, because the twin has no such program or call:

- the feed probe's Level 2 read takes its key script from `OSA_KEYS_SCRIPT`, else from the depth job's own
  command ([Data providers](engine/data_providers.md)); the twin's probe reads no key and judges that row from its
  saved answer;
- the depth reader's own times and pacing in the rate window (above);
- the learning database writer's changes: an update of a day before the clean start says "nothing to do", and
  `osa_learn` exits 0 for it ([The learning database](engine/learning_db.md));
- the TAM report's help text, which says it writes pages and charts;
- the every-5-minute replay archive pass in the engine's shell script skips quietly (one line, exit 0) when another
  archive run holds the lock ([Manager and jobs](engine/manager_jobs.md)).

## The uploads

**What it is.** The engine's `osa_prod/automate/osa_upload.sh` (job `site_upload`) sends the website's stocks
files, the trader page files and the chart folder to the web host ([File contracts](engine/file_contracts.md), "The
upload"). With no option (`--dry-run`) it only lists what each set would send. With `--run` it makes the local copy
and uploads, once it is configured: the host, port and folder in `$OSA_PROD_DATA/etc/upload.env` (format
`osa_upload.example.env`). Without them it exits 3, not configured.

**What you miss.** The twin has no upload code and sends nothing anywhere. It never runs the script.

**Instead.** The files are written in full: `osa export site` writes
`$OSA_PUBLIC_DATA/website/staging/ocacore/osa_cores.json`, and the other site files go under the same staging
folder ([Outputs](osa_outputs.md)). Open them locally, or copy them to a test web folder of your own.

## The private hold core's four jobs

**What it is.** Production runs a second, private TAM / FAM hold core beside the public ones (A103). It has four
jobs: the TAM full run and follow run, and the FAM full run and follow run, each the hold command with
`--core NAME` after the main core's run of the slot.

**What you miss.** The private core's rules are not published. In this tree it is the stub `tam_private` /
`fam_private`, and its four jobs are not in the job list.

**Instead.** Make a hold core of your own and give it the same four jobs: copy `hold_tam_full`,
`hold_tam_follow`, `hold_fam_full` and `hold_fam_follow` in `etc/jobs.json` and add `--core <your core>` to each
command ([Hold plans](hold_plans.md)). It reads the same bars file as the main core.

## The two SIP hooks after a live gather

**What it is.** After a live `osa_services sip gather --run` of the main SIP core, the engine runs two more steps:

- the hot picks feed (A196): the session's top tradable gainers of this run's screen become picks for the next run;
- the top movers check (A429): what this run did with the session's top gainers, with a warning when one of the top
  ten is missing.

Neither one runs in an offline replay, in the engine either.

**What you miss.** The twin's gather only replays saved days (`--recorded DIR`), so it never runs them. Its gather
report has no `picks_feed` or `movers_check` part.

**Instead.** Replay a saved day: the gather, the plan and the lists are the engine's, byte for byte. To see what the
two steps found on a live day, read the engine's gather report for that day (its `picks_feed` and `movers_check`
parts).

> **Note:** This is not financial advice. The twin is software for data analysis and education.
