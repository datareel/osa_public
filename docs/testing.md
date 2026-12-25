# Testing

One unittest suite is the gate: it must pass before any commit. It holds the unit tests, the byte-equal parity tests
against the engine's output and the guard tests that keep the tree publishable.

Production engine: [Testing](engine/testing.md)

## Running it

```sh
python3 -m unittest discover -s python/tests -t python           # the whole suite
python3 -m unittest discover -s python/tests/guards -t python    # the guard tests only
PYTHONPATH=python python3 -m unittest tests.test_manager               # one file
```

No test opens a network connection, starts a background process or writes outside the temporary folder. Scratch
folders go under the system's temporary folder (`python/tests/scen.py`).

## Layout

| Path | What |
|---|---|
| `python/tests/test_*.py` | one file per module or topic: `test_trading.py`, `test_manager.py`, `test_news.py`, ... |
| `python/tests/test_*_parity.py` | the parity tests: the twin's output against the engine's, byte for byte |
| `python/tests/scen.py` | hand-built test days: times on one fixed day, scratch folders |
| `tests/fixtures/` | synthetic inputs and the engine's expected outputs |
| `python/tests/guards/` | the guard tests and their scanners |
| `tests/local_fixtures/` | real-data parity inputs a maintainer keeps locally (git-ignored; the test skips without it) |

## Kinds of test

- **Unit tests** check one rule at a time: a fill rule of the virtual broker, a refusal of the settings loader, a
  restart that rebuilds the day, a kill switch that holds every new entry.
- **Parity tests** run the twin on a fixture and compare every output file with what the engine wrote for the same
  inputs: same bytes, no file missing, no file extra. The SIP plan, the hold plans, market data, the lists, the news
  service and the TAM report data have them.
- **Guard tests** scan the tree itself (below).

## Fixtures are synthetic

Every fixture is invented and publishable as it is:

- tickers are made-up names that are not listings;
- bars are seeded random walks;
- companies are invented, and any address is on a reserved example domain (`example.com`, `*.invalid`);
- headlines are invented, or left out.

Each data fixture has `make_goldens.sh`, which runs the engine's built program read-only on the inputs, with every
folder in a fresh temporary folder, and keeps its output as the expected files. Most also have `make_inputs.py`,
which writes the inputs; the news fixtures' inputs are checked-in synthetic files with no generator. For two news
fixtures (the e-mail messages and the contract files) the engine has no command that does the work, so their
`make_goldens.sh` compiles a small harness against the engine's own news library, in a temporary folder, and runs
that. [Getting started](getting_started.md) lists the variable that names the engine program for each fixture.
`tests/fixtures/README.md` describes every fixture.

A parity check on real data stays local: its inputs go under `tests/local_fixtures/`, which git ignores.

## The guard tests

| Test | What it keeps out |
|---|---|
| `public_docs` | home paths, IP addresses, e-mail addresses, key values, dollar results, AI model names and private names in the docs (README, AGENTS, ARCHITECTURE, CHANGELOG, NOTICE, everything in `docs/`, the HTML manual included); home paths, addresses, keys, AI model names and private names in every other text file |
| `public_docs_scan_self` | a scan that stopped catching something: one planted line per kind must be found |
| `fixtures_private` | real addresses, reader tokens and private names in the fixtures, archives included |
| `no_market_data_feeds` | a market-data host or key in the source, and any network module (`socket`, `ssl`, `http.client`, `urllib.request`, `requests`, ...) or a `curl` / `wget` call outside `python/osa/data/feeds/` (the twin's own data feed: there a host must be on a `public-endpoint:` line, and a broker host is never allowed) |
| `private_stubs` | real logic in a private core's stub (the edge cores' model and the runners list's selection, both code bases; `tools/sync/prod_diff.py` `STUB_ON_SYNC`), a stub core with rule settings, a rule threshold in their job or docs |
| `docs_html` | an HTML manual that is not what the Markdown pages make (`tools/docs/build_docs.py --check`) |

The private names (hosts, nodes, people, the private cores) are never written in the tree. A maintainer keeps them
in `python/tests/guards/private_terms.local` (git-ignored) or the file named by `OSA_PRIVATE_TERMS_FILE`. Without that
file only the private-names check is skipped, and the test run says so.

## Adding a test

- Put it in the `test_*.py` file of the module it tests, or a new one.
- Build its inputs in code, or add a synthetic fixture with its `make_inputs.py`.
- Write only under the temporary folder (`python/tests/scen.py`).
- Run the whole suite, the guards included, before a commit.
