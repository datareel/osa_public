# osa_public

Developers use the Python code; production environments on cloud servers use the C++ code. OSA ships two code
bases: the C++ code base (osa_prod), the production engine, and the Python code base (osa_public), described here.
The C++ source is in `osa_prod/` (production: `osa_prod/cpp/` and `osa_prod/automate/`, as the OCA and OOA public
trees keep theirs in `oca_prod/` and `ooa_prod/`); the Python source is the `python/osa/` package (developers). The
shared `etc/`, `cores/`, `docs/` and `tests/fixtures/` are at the root. See [the overview](docs/overview.md) and
[osa_prod/README.md](osa_prod/README.md).

The public Python twin of OSA, the Open Stock Analysis engine. It mirrors the engine module for module, with the
same file contracts and the same test fixtures, so the engine's rules can be read, run and tested in plain Python.

It is a development copy. It does not trade, it makes no network call unless you turn on its own data feed, and it
calls no AI model.

This release replaces the earlier osa_public. It is a different program, not an update of the old one:

- a new twin, of the new stock engine, module for module;
- a new data layout: one data folder named by `OSA_PUBLIC_DATA`, with the engine's own file contracts;
- no upgrade path: data folders of the earlier osa_public are not read or converted. Start with a new, empty folder.

## What is in it

| Package | What |
|---|---|
| `core` | prices in 1/10000 dollar, the one file reader and writer, the output root, the CSV writer |
| `calendar` | US Eastern time, market holidays and early closes, the sessions, the macro events calendar |
| `settings` | a core's typed `core.json` and its loader |
| `broker` | orders, fills and the virtual broker that fills them on recorded 1-minute bars |
| `store` | the market source (files other programs write, read only), the options lean, the record store |
| `trading` | a core's session, the risk gate, the shared executor, the per-ticker cap |
| `cores` | the models (SIP rules, simple rules, the AI Trader, a stub of the private edge model), manual orders, trade memory, the AI memory |
| `hold` | the TAM / FAM hold cores and their daily steps |
| `data` | the provider chains, news and the news calendar, market data, the SIP plan, the TAM / FAM plan runs, the lists |
| `charts` | the SIP charts and timelines, drawn as SVG files, and the chart retention rule |
| `manager` | the manager's cycle, the job scheduler, health, the one alert path, the file outbox |
| `report` | scorecards, the go-live gate, auto pause, the regime and readiness guards, the daily and trade reports |
| `ready` | the daily readiness check |
| `admin` | the operator's commands: `osa status`, `osa order`, `osa core create / preset`, `osa journal export` |
| `archive` | the replay archive (`osa_services archive`) |
| `audit` | the hash-chained audit trail and its anchoring |
| `export` | the site export (code names only, never a replay day) |
| `live` | the HALT kill switch |
| `gui` | the window models, with no toolkit |
| `cli` | the `osa` and `osa_services` programs |

The replay archive (`osa_services archive`, a dry run unless `--run`) is ported. Not ported: the takeover (a one-time step in production, now done; documented for reference). Held: the
duplicate hold CSV writers. The SIP charts are drawn as SVG files with the engine's layout (standard library only;
[SIP charts](docs/sip_charts.md)).

## Quick start

```sh
export OSA_PUBLIC_DATA=/path/to/a/new/folder
PYTHONPATH=python python3 -m osa.cli.osa_cli help
PYTHONPATH=python python3 -m osa.cli.osa_services help
python3 -m unittest discover -s python/tests -t python
```

The source is `python/osa/` (package `osa`), the tests are `python/tests/`. Installed with `pip install ./python`
(`pip install -e ./python` while you develop), the programs are `osa` and `osa_services`. The program names stay `osa` and `osa_services`, the same as the C++ programs, so every command, job and doc reads the same on both code bases. Python 3.10 or later; the standard library
only. See [docs/getting_started.md](docs/getting_started.md).

The folders come from the environment and are never guessed:

| Variable | What |
|---|---|
| `OSA_PUBLIC_DATA` | the twin's data folder: every write goes here |
| `OSA_PUBLIC_OSA_DATA` | the stock project's files, read only |
| `OSA_PUBLIC_OOA_DATA` | the options project's shared files, read only |

## What it is not

- It does not trade. It has no broker and no broker keys. A core asking for paper or live is refused.
- It makes no network call by default. Every data provider reads saved answers. The one exception is opt-in: its
  own data feed (`python/osa/data/feeds/`) can fetch market data, news and the calendar with your own keys into its own data
  folder, only behind four gates ([docs/own_data_feed.md](docs/own_data_feed.md)). On a machine where the production
  engine owns the feeds, leave it off. A guard test keeps network modules out of the rest of the source.
- It writes only inside `OSA_PUBLIC_DATA` or the system's temporary folder.
- It calls no AI model. An AI core replays recorded decisions, or a stub answers with no trades. No prompts are
  shipped.
- The private rule cores of the engine are not published: `private_rules`, `private_rules_simple`, `tam_private` and
  `fam_private` are disabled placeholders.
- It is source code only. No binaries are released.

## Documentation

- [docs/index.md](docs/index.md): the manual, one page per part. The HTML version is `docs/html/index.html`, built
  by `python3 tools/docs/build_docs.py`.
- [ARCHITECTURE.md](ARCHITECTURE.md): how the packages fit together.
- [AGENTS.md](AGENTS.md): the rules for anyone, person or AI agent, changing this tree.
- [CHANGELOG.md](CHANGELOG.md).

## Tests and guards

```sh
python3 -m unittest discover -s python/tests -t python
```

The suite holds unit tests, byte-equal parity tests against the engine on synthetic fixtures, and the guard tests
that keep the tree publishable: no home paths, addresses, keys, dollar results, AI model names or private names in
the docs or the source, no network module outside the own data feed, and an HTML manual that matches its pages. The private names list is
never part of the tree: a maintainer keeps it in `python/tests/guards/private_terms.local` (git-ignored) or the file named
by `OSA_PRIVATE_TERMS_FILE`. See [docs/testing.md](docs/testing.md).

## License

GNU General Public License version 3 or later, with the additional terms in NOTICE (not financial advice; names and
logos). See LICENSE and NOTICE. Source code only. Nothing in this project is trademarked.
