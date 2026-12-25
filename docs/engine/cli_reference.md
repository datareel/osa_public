# Command reference

Every command of the engine's programs: `osa` (cores, manager, checks, reports, memory, audit), `osa_services` (the
data services), `osa_market` (the feed reader), the windows and the scripts in `automate/`. Each program prints its
own list with `help`.

Python twin: [Getting started](../getting_started.md)

Every program needs `$OSA_PROD_DATA` (the data root); none guesses it. A command marked *writes nothing* only reads.
`--live` means "make real requests"; without it a data command refuses to fetch. `--now T` sets the clock for tests
and replays.

## osa

### Cores and checks

| Command | What it does |
|---|---|
| `osa check CORE_JSON` | validate a core file: exit 0 good, 1 refused, with the reasons |
| `osa check --contracts [ROOT]` | the files the trading tools and the options engine read from OSA that are missing or too old |
| `osa status [--core NAME] [--brief]` | every core on one page: manager, HALT, readiness, positions, P&L ([Operator commands](core_admin.md)) |
| `osa cores ROOT` | every core under `ROOT/cores` and its state (writes nothing) |
| `osa replay --core CORE_JSON --fixture DIR --day D [--out DIR] [--prompts DIR] [--recorded]` | one recorded day on the virtual broker; prints the summary. `--recorded` replays an AI Trader core on its recorded replies |
| `osa core gate NAME` | what the core would run on now, and why (writes nothing) |
| `osa core promote NAME [--override REASON]` | the PROD checks and, when all pass, the promotion record ([Brokers and the live path](brokers_live_path.md)) |
| `osa core clear-pause NAME` | clear the production core's held auto pause (audited) |
| `osa core create NAME --from CORE [--description TEXT]` | a new core from another one, disabled and virtual ([Operator commands](core_admin.md)) |
| `osa core preset NAME --preset PRESET [--apply]` | a saved set of settings laid over a core; without `--apply` what would change |
| `osa core preset-save PRESET --from CORE [--description TEXT]` | a core's settings saved as a preset |
| `osa order buy\|sell\|cancel\|flatten\|flatten-all\|list ...` | manual orders, and one step to sell every position of every core ([Operator commands](core_admin.md)) |
| `osa journal export --day D [--core NAME] [--packets] [--out DIR]` | a day's trades as a Word file, or one packet per trade |
| `osa journal losses [--day D] [--write]` | why each losing trade of a day lost: plan, fills, chart, news, likely cause |
| `osa level2 label --day D` | each Level 2 book read of the day with the price then and 30 / 60 minutes later ([Level 2](level2.md)) |
| `osa regime D [--keep]` | the market regime for a day (`--keep`: write `regime/<day>.json`) |
| `osa daily D [SYMBOL...]` | the daily statistics before a day: ATR(14), prior high, low and close |
| `osa calendar is-trading-day D` | exit 0 on a trading day, 1 when not |

### Manager ([Manager jobs](manager_jobs.md))

| Command | What it does |
|---|---|
| `osa manager run [--group all\|rules\|ai]` | the manager in the foreground (default `all`: every core) |
| `osa manager ensure [--group all\|rules\|ai]` | start the manager in the background unless it runs (the crontab line) |
| `osa manager stop [--group all\|rules\|ai] [--wait SEC]` | stop the running manager (no `--group`: both groups) |
| `osa manager status [--group all\|rules\|ai]` | running or not, and the last status file (no `--group`: both groups) |
| `osa manager help` | the manager's commands |

### Readiness, reports and site

| Command | What it does |
|---|---|
| `osa ready [--now T] [--print] [--json] [--sip] [--only IDS] [--quota-probes] [--site \| --site-at HH:MM]` | the readiness check ([Readiness](readiness.md)) |
| `osa ready release --why REASON [--waive CHECK_ID ...] [--now T]` | an acknowledgement only: nothing is held, so nothing is released; it logs one line and an audit event ([Readiness](readiness.md)) |
| `osa ready write` | a `ready/1` run on standard input written as `osa ready` writes its own (the rules script uses it) |
| `osa report daily [--day D] [--json] [--out DIR \| --apply]` | the daily report ([Reports](reports.md)) |
| `osa report gate CORE` | the core's gate status and what promote would say |
| `osa report memory` | what the memory's enforce mode would have changed over the stored days |
| `osa report trader [--mode paper\|dry_run] [--core NAME] [--out ROOT] [--now T]` | every SIP trader page file: the page, the public copy, the stand-alone page, the CSV files and the headline |
| `osa report trades [--send] [--force] [--why] [--now T]` | the trade report to the operator |
| `osa export site [--now T] [--print]` | the website's `/stocks` file ([Site export](site_export.md)) |

### Broker and kill switch ([Brokers and the live path](brokers_live_path.md))

| Command | What it does |
|---|---|
| `osa broker halt [REASON]` | the kill switch on |
| `osa broker resume --confirm RESUME` | the kill switch off |
| `osa broker status` | the kill switch's state and the broker network switch |
| `osa broker check [--api A] [--mode paper\|live]` | the key names each broker account needs, present or missing (never a value) |
| `osa broker groups [--api A] [--mode paper\|live]` | the key store group of each broker account |
| `osa broker depth-shadow [--symbols A,B] [--dry-run]` | the Level 2 shadow read, recorded as buckets only (off unless its switches allow) |
| `osa broker watchlist [--core NAME] [--force] [--dry-run]` | a SIP core's picks to its broker watch list: watch list calls only, never an order ([Lists](lists.md)) |

### Feeds and alerts ([Data providers](data_providers.md), [Health and alerts](health_alerts.md))

| Command | What it does |
|---|---|
| `osa feeds list [--json]` | every provider of the market, news and broker stacks: enabled or DISABLED, why, since when; exit 1 when a chain has no paid provider left |
| `osa feeds disable PROVIDER --reason TEXT` | tell every stack the feed is no longer used (audited) |
| `osa feeds enable PROVIDER` | use it again |
| `osa alerts push [--print] [--now T]` | the FAIL alerts of `var/alerts.jsonl` to the phone sender |
| `osa jobs check [--day D] [--lists] [--print] [--now T]` | did the day's jobs run on schedule, and are the SIP lists fresh ([Health and alerts](health_alerts.md) "The job check") |

### Memory ([Memory and replication](memory_replication.md))

| Command | What it does |
|---|---|
| `osa memory seed [CORE...]` | trade memory from the older program's ledgers (read only) |
| `osa memory export [--out FILE]` | the store as JSON lines |
| `osa memory migrate [--from FILE] [--to DIR]` | JSONL to the object database (idempotent) |
| `osa memory use jsonl\|oodb` | the store's back end |
| `osa memory check [--db DIR]` | the database against its data file |
| `osa memory repair [--db DIR] [--dry-run] [--stamp S]` | rebuild the database from its records |
| `osa memory backup --out DIR [--db DIR]` | a consistent copy of the database |
| `osa memory backup --prune [--dir DIR] [--days N] [--today D] [--purge]` | the dated backups' retention |
| `osa memory status` | the back end and the store's counts (JSON) |
| `osa memory ai-migrate CORE --to oodb\|files [--stamp S]` | move an AI core's memory (manager stopped) |
| `osa memory repl status\|send\|check\|apply\|promote [--db NAME] [--config F \| --to-dir D \| --to-cmd CMD] [--max-lag N] [--apply]` | replication of the memory databases |
| `osa ai memory versions\|show CORE [--notes]` | an AI core's memory versions, or its current context (`--notes`: the notes text only) |
| `osa ai memory edit CORE --notes FILE` | replace the AI core's notes with FILE as a new version (the manager saves it on its next cycle) |
| `osa ai memory review CORE` | review the last day of a TAM or FAM AI core again (the manager runs it on its next cycle) |
| `osa ai memory rollback CORE VERSION` | make an older version current (as a copy) |
| `osa ai memory seed CORE [--from OSA_DATA] [--dry-run] [--again]` | a first version from the older program's notes |

### Audit ([Audit](audit.md))

| Command | What it does |
|---|---|
| `osa audit verify [--day D \| --all]` | check the hash chain |
| `osa audit seal` | seal the days before today |
| `osa audit emit TYPE [JSON]` | an event from a script |
| `osa audit anchor [--day D]` | anchor the sealed days' seal hashes (off by default) |
| `osa audit anchor-verify --day D [--ots]` | a day's seal against every stored anchor |

### Other

| Command | What it does |
|---|---|
| `osa repo-dir` | the checkout this program reads `cores/`, `etc/` and `automate/` from, and why (`env`, `program` or `build`; [Deployment](deployment.md)) |
| `osa help` | the command list |

## osa_services

### News ([News](news.md))

| Command | What it does |
|---|---|
| `news poll --source NAME --live [--watch FILE] [--once \| --for SEC]`, `news poll --chain --live [--watch FILE]` | one poll of a source, or of the chain |
| `news check [--staging DIR] [--watch FILE]` | the news checks, the watch list and the 90 day item retention |
| `news watch` | build the news watch list now (`news/watch_input.json`) |
| `news sec-tickers --live [--max-age-hours H] [--force]` | refresh the SEC ticker table (`news/sec/company_tickers.json`) |
| `news stream --live` | the live news stream, a service of the manager |
| `news event --text "what happened" [--symbols A,B] [--kind K]` | put an event on the news bus: the AI day cores are asked at once |
| `news status` | each source's status and the chain |
| `news replay --recorded DIR [--enable all\|a,b] [--staging DIR]` | a recorded poll, no network |
| `news view SYMBOL [--hours H]` | a symbol's recent items |
| `news hot minute\|boats\|runners\|list [--live] [--now T]` | the hot-path files; `list`: the news hot list (`news/hot/hot_list.json`, no request) |
| `news backcheck --from T --to T [--live \| --recorded DIR] [--sources a,b] [--volume-vs DAY] [--json]` | ask every source again for a window |
| `news feed [--since T \| --hours H] [--symbols S,S] [--apis A,A] [--kinds K,K] [--cursor FILE] [--limit N]` | the news feed other programs read |
| `news calendar [fetch] [--days N] [--sources LIST] [--live] [--out DIR] [--no-macro]` | the economic and earnings calendar |
| `news calendar set NAME DAY (--moved-to DAY [HH:MM] \| --postponed \| --cancelled \| --actual X \| --clear) ...` | an operator's correction |
| `news calendar show DAY [--out DIR]` | one day of the calendar |
| `news facts [--live] [--symbols A,B] [--max N] [--out DIR] [--in DIR] ...` | the nightly facts cache (`--help` lists the limits) |

### Market data ([Market data](market_data.md))

| Command | What it does |
|---|---|
| `market feed --live [--once] [--symbols A,B]` | the market feed |
| `market quotes --live` | the SIP quote poller |
| `market history --live --model tam\|fam --start-1d DAY [--start-60m DAY] (--symbols A,B \| --symbols-file F) [--out FILE]` | the TAM / FAM bar history |
| `market info-table --live` | the info table refresh |
| `market screener --live` | the screener chain: the screener tables and the universe file |
| `market fundamentals --live [--symbols A,B]` | the fundamentals chain: the profile table and `inputs.json` |
| `market fam-fundamentals --live [--symbols A,B] [--no-pool] [--max-age-h H]` | the FAM company fundamentals cache |
| `market gainers --live` | the gainers scan |
| `market snapshots --live --feed sip\|boats [--symbols A,B]` | the live quote snapshots for the news hot path |
| `market tam-report --live [--symbols A,B] [--profiles DIR] [--extra FILE,FILE] [--ooa-data DIR]` | the TAM report: bars, options and summary CSV files, and its pages and PNG charts ([Market data](market_data.md) "The TAM report") |
| `market splits --live` | the splits and cash dividends of the hold models' stocks and the held ones |
| `market runners --live [--core NAME]` | the runners list of the day for an edge core ([Edge cores](edge_cores.md)) |
| `market hour-marks [--snapshots DIR]` | the whole market's day volume at each hour, from the live snapshots (no request) |
| `market hourly-bars --live [--days N] [--top N] [--snapshots DIR] [--assets FILE]` | the half hour bar store of the common stocks |
| `market hv-picks --live` | the hourly volume picks of the newest half hour |
| `market hv-picks-check --day DAY --at HHMM[,HHMM] --prior-close FILE [--assets FILE]` | the hourly volume picks of a stored day from the bar store alone (no request) |
| `market tech-bars --live [--symbols A,B] [--lists-root DIR] [--max N]` | the technical entry checks' bars before the day ([Technical checks](tech_checks.md)) |
| `market replay <service> --recorded DIR --now EPOCH [...]` | a recorded run of any of the above, no network |
| `market status` | the market services' status |
| `market keys` | the key store record names the sources need (never a value) |

### SIP ([SIP plan](sip_plan.md), [SIP pages](sip_pages.md), [SIP charts](sip_charts.md), [SIP confidence](sip_confidence.md))

| Command | What it does |
|---|---|
| `sip gather [--live] [--run] [--charts] [--no-pool] [--now T] [--core NAME] [--settings FILE] [--out DIR] [--recorded DIR]` | the run inputs; `--run`: then the plan |
| `sip run (--inputs DIR \| --latest) [--core NAME] [--data DIR] [--work DIR] [--corrections FILE] [--no-archive] [--charts]` | the plan producer |
| `sip cores (--inputs DIR \| --latest) [--data DIR] [--force] [--dry-run] [--now T]` | each core's own SIP lists from one production run, no fetch |
| `sip compare --expected FILE --got FILE` | two plan CSV files: the same, or the first difference |
| `sip one-entry --in FILE --out FILE` | a published list in the one-entry form |
| `sip pages --from DIR --out DIR [--one-entry] [--regime FILE]` | the site pages from lists already published |
| `sip charts prune [--core NAME] [--data DIR] [--days N] [--dry-run] [--now T]` | the chart retention rule |
| `sip validate [--close] [--day D] [--data DIR]` | the day's outcomes, then the confidence files |
| `sip session_scores [--day D] [--data DIR]` | today's outcomes (and 3 days back), then the session scores |
| `sip outcomes [--day D] [--now T] [--data DIR] [--bars DIR] [--out DIR]` | one day's outcome records |
| `sip confidence [--data DIR] [--outcomes DIR] [--lookback N] [--min-samples N] [--own-min N] [--now T]` | the confidence files from the store |
| `sip seed-outcomes [--osa-data DIR] [--out DIR]` | seed the outcome store (read only; once) |
| `sip confidence-compare [--osa-data DIR]` | the older program's recorded scores next to the engine's (writes nothing) |
| `sip fast-gainers [--driver DIR] [--out DIR] [--recorded SCAN] [--top N] [--min-move F] [--now T]` | the fast gainers pass |

### Hold plans, lists and providers

| Command | What it does |
|---|---|
| `hold tam\|fam run\|follow\|watchlists [options] [TICKER ...]` | the TAM / FAM plan runs ([Hold plans](hold_plans.md)) |
| `hold tam\|fam compare\|promote CORE [--apply] [--force]` | a test core next to the main one, and its parameters made the main ones (shown only without `--apply`) |
| `lists build etf\|premium\|asset_names [--bars FILE] [--answers DIR] [--live] [--now EPOCH] [--staging DIR] [--osa-data DIR]` | a list builder ([Lists](lists.md)) |
| `lists show LIST [--staging DIR]` | a built list |
| `lists status` | the list builders' status |
| `lists picks add\|remove\|list\|expire TICKER [--reason TEXT] [--expires ...] [--size-factor F] [--sessions ...] [--priority N] [--side long\|short]` | the hand picks |
| `lists night build\|show [--recorded FULL_CSV] [--hot FILE] [--reports DIR] [--now EPOCH] [--force] [--staging DIR] [--osa-data DIR]` | the overnight list |
| `providers show` | each data type's chain and the feeds owner ([Data providers](data_providers.md)) |
| `providers check` | each service's status as PASS, WARN, FAIL, HELD, NONE or DISABLED; exit 1 on a FAIL |
| `providers check --probe [--symbol S]` | the live feed probe: one read-only call per feed ([Data providers](data_providers.md) "The feed probe") |
| `repo-dir` | the checkout this program reads `cores/` and `etc/` from, and why |

## osa_market

    osa_market --dump TICKER [--minute DAY] [--since YYYY-MM-DD] [--data DIR]
    osa_market --export [--tickers A,B | --tickers-file F] [--bars N] [--since YYYY-MM-DD] [--data DIR]

The reader of the market feed files, with the older program's program name and read options, for the trading tools.

## The windows ([Windows](windows.md))

    osa_cockpit | osa_sip | osa_news | osa_manual_trade
        [--data=DIR] [--osa-data=DIR] [--core=NAME] [--day=YYYY-MM-DD] [--tab=N] [--symbol=SYM] [--snapshot=FILE]
    osa_launcher [--config=FILE] [--list | --check]

## Scripts in automate/

| Script | What it does |
|---|---|
| `osa_build.sh` | configure, build and run the test suite ([Install and build](install_build.md)) |
| `osa_ready_policy.py [the options of osa ready]`, `--from-json FILE [--json]` | the readiness rules script the readiness jobs run: levels from `etc/ready_policy.json` over `osa ready`'s facts, written through `osa ready write`; exit 1 on a FAIL ([Readiness](readiness.md)) |
| `install_hooks.sh` | install the pre-commit hook that runs the suite; production only, not in the public tree |
| `osa_maint.sh rotate\|archive\|purge\|backup` | housekeeping ([Retention and the replay archive](retention_replay_archive.md)) |
| `osa_replay_archive.sh runs\|trim\|pack\|cap\|news\|bars\|ledgers\|nightly\|status [--dry-run]` | the replay archive |
| `osa_alert_push.sh [--validate]` | the phone alert sender `osa alerts push` runs: the text on standard input, the keys read from the key store at send time; exit 0 sent, 1 not sent, 2 not configured ([Health and alerts](health_alerts.md)) |
| `osa_takeover.sh [--run \| --undo [DIR] \| --feed-test ...]` | the hand-over from the older program, dry run by default; the operator's script, not in the public tree ([Takeover operations](takeover_operations.md)) |
| `osa_upload.sh` | the website upload: `--dry-run` (default) lists what each set would send, `--check-remote` asks the host what would change, `--local` makes only the local copy, `--run` uploads (job `site_upload`). Host and folder come from `$OSA_PROD_DATA/etc/upload.env`; unset, `--run` stops with exit 3 ([Site export](site_export.md)) |
| `osa_sip_index_preview.sh OUT_DIR` | the one-entry website preview of the published lists |
| `osa_news.sh feed ...` | the news feed command other programs run by name |
