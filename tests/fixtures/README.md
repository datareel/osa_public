# Test fixtures

Every fixture here is synthetic and publishable as it is: the `fixtures_private` guard test scans each file (and each
member of an archive) for real e-mail addresses, reader tokens and private names. Use reserved example domains
(example.com, example.org, example.net, *.example, *.invalid) for any address a fixture needs.

No fixture holds real market data or real headlines.

## hold_synth

The inputs and expected outputs of the TAM / FAM plan run parity tests (`python/tests/test_hold_data_parity.py`).

- `osa/`: the inputs, written by `make_inputs.py`. They are shaped like the stock engine's files: the screener tables,
  the daily and hourly bars, the earnings summary, the fundamentals cache, the hot list, a FAM dev core's params and
  the watch lists. Everything in them is invented:
  - the tickers are `QZ..` names with a digit, not listings;
  - the companies are invented, and their web sites are on example.com;
  - the bars are seeded random walks;
  - the hot list has ids and ratings only, no headlines.

  `SPY` is the benchmark symbol the models read by name. Its bars are invented too.
- `expected/`: what the reference engine writes for the same three runs (TAM full, TAM follow, FAM dev core full).
  `make_goldens.sh` remakes it by running the reference engine's already-built data program read-only (named by
  `HOLD_ENGINE`), with every data and output root in a fresh temporary folder. The tests require every file to be
  byte-equal, with none missing and none extra.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## market_synth

The inputs and expected outputs of the market data replay parity test (`python/tests/test_market_parity.py`). The runs are
listed in `runs.json`: two feed polls 90 seconds apart, a TAM bar history and the whole-market table.

- `in/`: the input root, the SIP report lists. `prod_root/etc/market.json`: the market config, with an invented index symbol.
- `recorded/`: saved provider answers and `index.tsv`. Each line pairs a file with the twin's request name, which is
  `<provider tag>:<path>?<query>` and holds no host. `make_inputs.py` writes everything here by running the twin's own
  replays against a synthesizer. Everything in them is invented:
  - the tickers are `QZ..` names with a digit, not listings;
  - the bars are seeded and deterministic, with a sparse tape and some whole-number prices;
  - the table rows name invented companies.

  The answers include a two-page backfill and a symbol with no bars. The lists hold a ticker that the ticker guard
  refuses.
- `expected/`: what the reference engine writes and prints for the same runs. `out/` holds every file except
  `market/feed/writer.json`, which carries the process id. `stdout/` holds each run's report (the output root shown as
  `{out}`) and its exit status.

  `make_goldens.sh` remakes it. It runs the reference engine's already-built data program read-only, named by
  `MARKET_ENGINE`, with every data and output root in a fresh temporary folder. The engine names saved answers by full
  URL. So the script builds a temporary index, taking each tag's URL prefix from the URL literals in the engine program
  itself, and no host is ever stored in the tree. The tests require every file to be byte-equal, with none missing and
  none extra.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## market_chain_synth

The inputs and expected outputs of the market chain replay parity test (`python/tests/test_market_parity.py`, class
`ChainParity`). The runs are listed in `runs.json`:

- the paid chains (`prod_root/`): quotes, snapshots (sip and the boats feed outside its session), gainers, the screener
  (twice, the second with fresh tables), fundamentals;
- the same services with only the free Yahoo readers (`prod_root_yahoo/`, output root `out_yahoo`);
- the FAM company fundamentals (output roots `out_fam` and `out_fam_yahoo`): the paid path (four export tables per
  exchange, each company's row, EDGAR companyfacts, paged corporate actions, the Nasdaq split calendar, the quoteSummary
  key fill and whole-profile fallback, a fund, an unknown ticker), every entry fresh again, the pool from a saved
  screener table with `--max-age-h`, and the free path.

- `in/`: the input root: the SIP report lists, the day trade picks and a saved screener table for the FAM pool.
- `prod_root/`, `prod_root_yahoo/`: data roots whose feeds owner is `osa`. `prod_root_yahoo/etc/providers.json` keeps only the free providers
  in the quotes, screener and fundamentals chains, because a paid provider never follows a free one.
- `recorded/`: saved answers and `index.tsv`, as in `market_synth`, written by `make_inputs.py` from a seeded
  synthesizer. The tickers are letter-only `QZ..` names (the asset list takes letters only), not listings; every table
  row, snapshot, bar, quote, filing fact, split and company name is invented.
- `expected/`: each output root and `stdout/` (each run's report and exit status), from the reference engine.

  `make_goldens.sh` remakes it with `MARKET_ENGINE` (the engine's built data program, run read-only) and `MARKET_SRC`
  (the engine's market request builders folder, read only). Many URL literals are not in the program's strings, so the
  script also reads them from the builders' source. A printf literal such as `.../CIK%010lld.json` stands for every
  path that starts with its text before the `%`.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## market_store_synth

The inputs and expected outputs of the `osa_market` reader parity test (`python/tests/test_market_store.py`). `runs.json`
lists the reader's command lines: export, dump, minute dump, the error cases and the usage. The data folder is
written there as `{data}` and the fixture folder as `{here}`.

- `data/market/feed/<day>/bars.jsonl`: invented daily and 5 minute bars of `QZ..` tickers in both JSON spacings, with
  final and provisional bars, lines that are not bars and a last line still being written. There is also a folder that
  is not a day and a day without a feed file. `data/market/feed/writer.json` holds the feed's beat.
- `tickers.txt`: a `--tickers-file`.
- `expected/NN.out`, `NN.err`, `NN.rc`: what the reference engine's `osa_market` prints for each run.

  `make_goldens.sh` remakes it with `STORE_ENGINE` (the engine's built `osa_market`, run read-only) on a copy of
  `data/` in a fresh temporary folder.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## tam_report_synth

The inputs and expected outputs of the TAM report replay parity test (`python/tests/test_tam_report.py`, class
`TamParity`). `runs.json` lists three runs:

- `--symbols`: the paid profile table is asked and saved, the bars come in two pages, one ticker has too few bars, an
  option chain is refused, and one word is not a ticker;
- the watch lists with `--extra`, half an hour later: the saved profile table is read and the summary is merged;
- the free quoteSummary reader (`prod_root_yfund/`), with an unknown ticker.

- `in/`: watch lists under `profiles/*/watchlists` (one skipped with `# PROC:NO`) and a top 10 CSV.
- `prod_root/`, `prod_root_yfund/`: data roots whose feeds owner is `osa`, each with invented news store items (`news/items`).
- `recorded/`: saved answers and `index.tsv`, written by `make_inputs.py` from a seeded synthesizer. It holds daily
  bars (random walks with up, down and sideways runs), option chains, the profile table and quoteSummary answers. All of
  it is invented.
- `expected/`: the output roots (`out`, `out_yfund`) and `stdout/`, from the reference engine. The output root is shown
  as `{out}` and the input root as `{in}`.

  `make_goldens.sh` remakes it as `market_chain_synth`'s does, with `MARKET_ENGINE` and `MARKET_SRC`. The OOA data
  root is unset, so the OOA options provider says so and the chain moves on to the free backup.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## Real-data parity (local only)

The hold runs can also be checked against the reference engine's own outputs on real market data. That fixture is not
in the public tree. Copy it from the reference engine's `cpp/tests/fixtures/hold_2026-12-14` to the git-ignored
`tests/local_fixtures/hold_2026-12-14` and `RealDataParity` runs. Without it, that test is skipped.

## lists_synth

The inputs and expected outputs of the lists parity tests (`python/tests/test_lists.py`, `python/tests/test_lists_night.py`,
`python/tests/test_lists_picks.py`).

- `in/`: the inputs, written by `make_inputs.py`. Everything in them is invented:
  - the tickers are `QZ..` names with a digit, not listings; the fund and company names are invented;
  - the daily bars are seeded random walks (saved feed lines, and the same bars as saved provider answers in
    `answers/`, two pages and one invalid symbol);
  - `etc/lists.json` is a synthetic settings file (a QZ ETF pool and a QZ premium seed);
  - the screener profile table, the SIP run universe, the asset names answer and day cache are invented;
  - the hot list has ids, ratings and one-word titles only, no headlines; the after-hours lists and the recorded
    overnight full CSV are invented rows;
  - `picks/requests.jsonl` is a synthetic hot picks folder (feed and manual adds, removes, a block).
- `expected/`: what the reference engine writes and prints for the same runs (ETF list from bars and from saved
  answers, premium list, asset names from an answer and from the day cache, two overnight runs and a one-entry run, the
  picks command line and the picks folder folded at four times). `make_goldens.sh` remakes it by running the reference
  engine's already-built data program read-only (named by `LISTS_ENGINE`), with every data and output root in a fresh
  temporary folder, written as `@TMP@` in the logs and status files. The reference engine draws a night chart; the
  twin does not, so the tests compare the overnight fragment without the chart's `<figure>`.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## sip_pages_synth

The expected SIP site pages (`python/tests/test_sip_pages.py`), on the invented inputs of `../sip_synth` (no new inputs).

- `from/`: a published-lists tree, written by `make_inputs.py` from the reference engine's two runs (the lists'
  CSV files and archive copies), plus invented extras: a Day list (the pre-market list under the regular name), the
  overnight list of `../lists_synth`, a bear market regime file and one technical report page (`QYG9`).
- `expected/run_legacy`, `run_one`: the pages of a pre-market run and then an after-hours run into one data root (the
  report, its stand-alone and archive pages, the session and gainers fragments, the stylesheet, the watch list and the
  first run's archived watch list), in the scale-in form and the one-entry form.
- `expected/pages_legacy`, `pages_one`: `sip pages --from from --no-charts` (and `--one-entry`).
- `expected/*.json`, `*.rc`: each command's printed output (the temporary folder written `@TMP@`) and exit code,
  including a list with no archived run (exit 1) and an `--out` inside `--from` (refused, exit 2).

`make_goldens.sh` remakes `from/` and `expected/` by running the reference engine's already-built data program
read-only (named by `SIP_ENGINE`), with every input, data root and home folder in a fresh temporary folder. The
reference engine draws the summary timelines as PNG and the twin as SVG, so no bytes can match: the golden runs pass
`--no-charts` and the run pages name no chart. The drawn timelines are checked by their geometry
(`python/tests/test_sip_charts_svg.py`).

## sip_gather_synth

The SIP run inputs (`osa_services sip gather`, `python/tests/test_sip_gather_parity.py`) on invented inputs: QG.. tickers
(letters only), seeded export tables, quotes, daily and five-minute bars, and made-up company names and headlines.

- `in/`: the input root (read only): the four saved screener tables and the profile table (plus an older table and a
  file that is not a table), the effective ETF and premium lists, a news hot list (fresh, stale, future and unreadable
  entries), the hot picks and one TAM report page.
- `prod_root/`, `prod_root_backup/`: data roots whose feeds owner is `osa`, each with the plan layout (`etc/sip_plan.json`) and a
  news store (about, mention-only and
  no-subject items, a halt notice, a tie, an item first seen after a run's time); `prod_root_backup` has only the free
  provider in the quotes chain.
- `seed/`: each run's output root before it runs: the gainers scan, the screener chain's universe file and an empty
  table folder (so the saved tables of `in/` are not seen).
- `settings*.json`: the repository's `etc/sip_gather.json` with a few values changed (smaller lists, a two month
  history, invented index symbols).
- `recorded/`: the saved answers and `index.tsv` (`<file>\t<the twin's request name>`, no host), made by
  `make_inputs.py`, which runs the twin's gather against a synthesizer that invents each answer.
- `expected/`: the output roots after the five runs of `runs.json` (a regular session with the shared export and the
  pool; the paid export not answering, the free day_gainers screen and the free bars; after hours; pre-market with
  separate exports and `--no-pool`; the first run again with `--run`: the plan's lists, archive copies, site pages,
  watch list and update stamp, without `--charts`, so the reference engine draws no chart), and each run's printed
  report and exit code. `make_goldens.sh` remakes it by
  running the reference engine's already-built data program read-only (named by `GATHER_ENGINE`; `MARKET_SRC` names
  its request builders' source, read only, for the URL of each saved answer), with every input, data, output and home
  folder in a fresh temporary folder, written as `@TMP@`.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## news/feed

The input of `python/tests/test_news_feed.py`: `items/`, a synthetic news store of 2026-12-11..13 (invented companies,
tickers and headlines, links on `news.example.com`, multi-line ids included). `expected/` is the reference engine's
`news feed` output for each case of the test (stdout, stderr, exit code; the cursor file without its inode numbers),
the clock fixed at 2026-12-13 23:00Z. `NEWS_ENGINE=/path/to/osa_services sh make_goldens.sh` writes it again.

## news/hot

The input of `python/tests/test_news_hot.py`, in the layout `news hot --recorded DIR` reads: `bars/` (1-minute bars of 12/11
15:30-20:00 and 12/14), `snapshots/` (`sip/`, `boats/`), `assets.json`, `items/` (store lines) and `facts.json`, every
ticker, name and headline invented and every price and volume scaled per symbol. `passes.json` lists the passes in
order. `expected/` is what the reference engine's `news hot ... --recorded` wrote for those passes on one output
folder, with each pass's exit code and output line in `passes.txt`; `recorded/` holds two watch files (inputs) and
the gap plan the engine made from them alone. Folder paths in the gap plans are written as `/data/osa_data`.
`NEWS_ENGINE=/path/to/osa_services sh make_goldens.sh` writes both again.

## news/replay_2026-12-11

The recorded answers of one news day for `python/tests/test_news.py`, `test_news_providers.py` and `test_news_backcheck.py`:
`index.jsonl` (time, source, symbols, status, body file) and `bodies/`, every ticker and headline invented, plus two
403 answers of the halts feed, and `company_tickers.json`. `expected/` holds the store day files the reference
engine's `news replay --recorded DIR --enable all` wrote from them. `NEWS_ENGINE=/path/to/osa_services sh
make_goldens.sh` writes it again.

## news/email

17 synthetic e-mail messages for `python/tests/test_news_email.py` (10 watch list alerts with an item, 3 alerts that name no
ticker, 4 newsletter letters), every ticker, name, headline, link and reader detail invented (`example.com`,
`*.invalid`), and `api_settings.json`. `cases.json` gives each message's mailbox and the poll's clock. `expected.json`
is the seen.json entry the reference engine's e-mail source wrote for each message polled alone. The engine has no
command that polls a recorded mailbox at a fixed clock, so `NEWS_ENGINE_CPP=/path/to/engine/cpp sh make_goldens.sh`
compiles `make_goldens_harness.cpp` against the engine's built news library in a temporary folder and runs it there.

## news/contract

The news files the options and trading-tool projects read, for `python/tests/test_news_contract.py`: a store day file
(`store_lines.jsonl`), bus lines, the wake file, the halts alert file and `watch.json`, all invented. Their bytes, and
each store line's id, rating and tags, are the reference engine's: `NEWS_ENGINE_CPP=/path/to/engine/cpp sh
make_goldens.sh` writes every file again through the engine's own functions (a harness compiled against its news
library in a temporary folder) and names any file that changed.

## news_calendar_2026-11

The calendar job's 18 steps for `python/tests/test_news_calendar.py`: `answers/` (recorded answers named by request path
and parameters only: the public central bank, statistics and census schedule pages, synthetic calendar API and
FRED answers with invented tickers), `inputs/` (a synthetic statistics schedule, a CPI page and notes). `expected/` is
the reference engine's `news calendar` output for the steps: every step's stdout and exit code (`steps.txt`), the
request log (`out.requests`) and the output tree. The engine names an answer with its host in front, so
`NEWS_ENGINE=/path/to/osa_services bash make_goldens.sh` copies the answers to a temporary folder under the engine's
names (the hosts taken from the engine program's own strings, none stored here) and takes the hosts back off the
request log.

## replay_archive_synth

The replay archive tests (`python/tests/test_replay_archive.py`). `make_inputs.py ROOT [zst|gz]` writes an invented scene
at test time (nothing but the scripts and `expected/` is checked in): a stock project data root with production and
core run-input sets (`short_bias` ported, `qzrogue` not, `qzextra` ported through `retention.json`), archived lists,
ledger lines and an AI plan file; the twin's own sets; and an archive with unpacked days at each tier, an open day,
two trimmed days (one whose sums no longer match) and packed days for `cap`. Every file time is fixed except one set
written "now". `expected/<case>.out` and `.rc` are the reference engine script's own dry runs on that scene
(`REPLAY_ENGINE=/path/to/osa_replay_archive.sh sh make_goldens.sh`: `--dry-run` only, every root, the home
folder and the temporary folder in a fresh temporary folder, `LC_ALL=C`), with the temporary folder written `@TMP@`
and the engine's pack name `.tar.zst` written as the twin's `.tar.gz`.

## replay_synth

The day replay tests (`python/tests/test_replay_synth.py`, and the engine's `golden_replay_synth`). They replace the
frozen real days of the reference engine's own replay test, which this tree does not ship.

- `days/<core>/`: one replay folder per core, written by `make_inputs.py` in the layout `osa replay --fixture` reads:
  `plan.jsonl` (plan rows; short rows for `short_bias`), `bars/<SYMBOL>.json` (1-minute bars, every third minute
  before 09:30 ET) and, for `ai_trader`, `decisions.jsonl` (recorded `trade_plan/1` plans, replayed with
  `--recorded`). The day is 2026-12-16. Everything is invented: `QZ..` tickers, waypoint price paths with a seeded
  wobble, seeded volumes. The paths cover a long winner through T1 and T2, a fill then a stop, a buy that never fills,
  a sub-dollar gap through the stop, prints that stop after the entry and resume, a hold to the flatten, a short
  winner, a short squeeze, and a short row under the score floor.
- `expected/<core>/`: the reference engine's replay of the same day (`OSA_ENGINE=/path/to/osa sh make_goldens.sh`,
  every output root in a fresh temporary folder): `summary.json` (what `osa replay` prints), `journal.jsonl` and
  `decisions.jsonl`. The tests require them byte-equal; the twin's test skips until they are made.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.

## site_synth

The site export and trade report tests (`python/tests/test_site_synth.py`, and the engine's `golden_site_synth`).
They replace the reference engine's real-data cases on carried days, hold rows and cash flows, which this tree does
not ship.

- `prod_root/`: an invented engine data folder written by `make_inputs.py` (the core.json files are copied from `cores/`
  at run time). It has a replayed day that must never be published, a short, two longs carried out and back in, an
  AI Trader with decisions and cost lines, a code-named core that is not the production core, TAM and FAM hold books
  (open, waiting, closed and retired plans) and a deposit in `cash_flows.json`. Tickers are `QZ..` names.
- `expected/`: the reference engine's `osa export site --print` (`site.json`, stderr in `site_notes.txt`) and
  `osa report trades --why` (`trades_why.txt`) at 2026-12-16 16:30 ET, from
  `OSA_ENGINE=/path/to/osa sh make_goldens.sh`. The twin's test skips until they are made.

To change the inputs, edit `make_inputs.py`, run it, then run `make_goldens.sh`.
