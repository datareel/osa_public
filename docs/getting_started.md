# Getting started

Install the twin, point it at a data folder, run its two programs and run the tests. Everything here runs on one
machine with Python and nothing else.

Production engine: [Install and build](engine/install_build.md)

Developers use the Python code; production environments on cloud servers use the C++ code. This page is for the Python code base (osa_public); to run the
C++ code base (in `osa_prod/`) on a server, see [Deployment](engine/deployment.md). [The overview](overview.md) explains
which to use when.

## What you need

- Python 3.10 or later. The twin uses the standard library only.
- pandas and numpy are optional. When they are installed, one test cross-checks the CSV writer against pandas.
- A POSIX system (Linux, or another Unix). The file locks use `fcntl`.

## Run from the source tree

No install step is needed. From the top of the tree:

```sh
export OSA_PUBLIC_DATA=/path/to/a/new/folder
PYTHONPATH=python python3 -m osa.cli.osa_cli help
PYTHONPATH=python python3 -m osa.cli.osa_services help
```

## Install with pip

```sh
python3 -m pip install ./python
osa help
osa_services help
```

The package is `osa` (source in `python/osa/`, tests in `python/tests/`, `pyproject.toml` in `python/`). It installs two
programs, `osa` and `osa_services`. The program names stay `osa` and `osa_services`, the same as the C++ programs, so every command, job and doc reads the same on both code bases. `pip install "./python[crosscheck]"` also installs
pandas and numpy for the cross-check test.

## The data folders

The twin never guesses a folder. Three environment variables name them:

| Variable | What it is | Access |
|---|---|---|
| `OSA_PUBLIC_DATA` | the twin's own data folder: every file it writes goes here | read and write |
| `OSA_PUBLIC_OSA_DATA` | the stock project's data folder, when you have one | read only |
| `OSA_PUBLIC_OOA_DATA` | the options project's shared files, when you have them | read only |

`OSA_PUBLIC_DATA` is required by every command that writes. The other two may be unset or empty: the readers
that need them then answer "no data". Any write outside `OSA_PUBLIC_DATA` (or the temporary folder, for tests)
is refused by the one file writer, so a wrong path can never touch the folders the twin reads.

The manager has two more, and `osa_services sip gather` one:

| Variable | What it is |
|---|---|
| `OSA_PUBLIC_PROMPTS` | a folder of AI Trader prompt files (none are shipped) |
| `OSA_PUBLIC_LAG_SEC` | how many seconds after a minute ends `osa manager run` trades it (default 75) |
| `OSA_PUBLIC_ARCHIVE` | the replay archive base (`osa_services archive`; `sip gather` prunes only archived runs while it exists); unset, the run folder keeps its newest 20 runs |

## The programs

`osa` runs the cores, the manager, the checks and the reports. `osa_services` runs the data services. Every command
runs once and exits, except `osa manager run`, which loops in the foreground until it is stopped.

```sh
osa check cores/public/core.json          # is this core file valid?
osa cores .                               # every core in this tree and its state
osa ready --print                         # the daily readiness check
osa broker status                         # the kill switch
osa_services providers show                   # each data type's provider chain
osa_services sip run --inputs DIR             # one SIP plan run from a saved inputs folder
```

`osa help` and `osa_services help` list every command. A group with no command (`osa_services market`) prints its own
usage.

## Your own data feed (optional)

By default the twin fetches nothing: every service reads saved answers. To fetch fresh market data, news and the
calendar on your own machine, with your own keys, into `OSA_PUBLIC_DATA` only, set the twin as the feeds owner and
pass `--live`:

```sh
mkdir -p "$OSA_PUBLIC_DATA/etc"
echo '{"schema": "feeds_owner/1", "owner": "osa_public"}' > "$OSA_PUBLIC_DATA/etc/feeds_owner.json"
export OSA_PUBLIC_KEYS_FILE=/path/outside/the/tree/osa_keys.json   # mode 600; or OSA_PUBLIC_KEY_* variables
osa_services market quotes --live
osa_services news poll --source google --live
```

Four gates guard it, and a refusal names the gate that is closed. On a machine where the production engine owns the
feeds, do not do this: one poller per provider. See [Running your own data feed](own_data_feed.md).

## A first replay

`osa replay` trades one recorded day on the virtual broker and prints the summary:

```sh
osa replay --core cores/public/core.json --fixture DIR --day 2026-12-14 --out /tmp/replay
```

The fixture folder holds the day's plan rows (`plan.jsonl`), the bars (`bars/<SYMBOL>.json`) and, for an AI core,
the recorded decisions (`decisions.jsonl`). See [Testing](testing.md) for the fixture layout.

## Run the tests

```sh
python3 -m unittest discover -s python/tests -t python           # everything, the guards included
python3 -m unittest discover -s python/tests/guards -t python    # only the guard tests
```

The suite takes a few minutes. One test is skipped on a fresh tree: the real-data parity check, which runs only
where a maintainer keeps local data under `tests/local_fixtures/` (git-ignored).

### The private names list

One guard check looks for private host, node, person and core names. That list is never part of the tree. A
maintainer keeps it in `python/tests/guards/private_terms.local` (git-ignored), or in the file named by
`OSA_PRIVATE_TERMS_FILE`. One term per line, then optionally `word` or `sub`. Without the file, only that one check
is skipped, and the test run says so.

## Make goldens from a reference build

The parity tests compare the twin's output byte for byte with what the engine writes for the same synthetic inputs.
The expected files are checked in. To make them again you need a built copy of the engine. Each fixture has two
scripts:

- `make_inputs.py` writes the synthetic inputs (the news fixtures have none: their inputs are checked-in files).
- `make_goldens.sh` runs the engine's built program read-only, with every data and output folder in a fresh
  temporary folder, and copies its output into `expected/`. It keeps the engine's own exit code.

The engine program is named by an environment variable:

| Fixture | Variable |
|---|---|
| `hold_synth` | `HOLD_ENGINE` |
| `lists_synth` | `LISTS_ENGINE` |
| `market_synth`, `market_chain_synth`, `tam_report_synth` | `MARKET_ENGINE` (and `MARKET_SRC`, the engine's request builder sources, for the last two) |
| `market_store_synth` | `STORE_ENGINE` |
| `sip_synth`, `sip_conf_synth`, `sip_pages_synth` | `SIP_ENGINE` |
| `sip_gather_synth` | `GATHER_ENGINE` (and `MARKET_SRC`) |
| `replay_archive_synth` | `REPLAY_ENGINE`: the engine's replay archive script, run with `--dry-run` only |
| `news/feed`, `news/hot`, `news/replay_2026-12-11`, `news_calendar_2026-11` | `NEWS_ENGINE` |
| `news/email`, `news/contract` | `NEWS_ENGINE_CPP`: the engine's built C++ folder; the script compiles a harness against its news library in a temporary folder |

For example:

```sh
HOLD_ENGINE=/path/to/osa_services sh tests/fixtures/hold_synth/make_goldens.sh
```

`tests/fixtures/README.md` describes each fixture.

## Build the HTML manual

The pages in `docs/` are Markdown. The HTML manual in `docs/html/` is made from them:

```sh
python3 tools/docs/build_docs.py           # write docs/html/
python3 tools/docs/build_docs.py --check   # is docs/html/ up to date? (a guard test runs this)
```

Open `docs/html/index.html` in a browser. It needs no server and loads nothing from the network.
