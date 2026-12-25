# Rules for AI agents

These rules are for any AI agent that works in this tree. People should follow them too.

## What this tree is

- A **dev twin** of the stock engine. It is for study and test only. Nothing here runs a market day for real.
- It trades **virtual only**. `run_mode` other than `virtual` is refused. There is no broker account and no order
  venue.
- It calls **no network** by default. Every data provider reads a saved answer. The one exception is the opt-in own
  data feed in `python/osa/data/feeds/` (docs/own_data_feed.md): `--live` works only when all four of its gates are open.
  Never open them on a machine where the production engine owns the feeds, and never make a live call from a test.
- `osa_prod/` is the cleaned copy of the production C++ engine (`osa_prod/cpp/`, `osa_prod/automate/`; the commit it
  came from is in `osa_prod/COPY_REVISION`). It is refreshed from the production source with `tools/sync/prod_diff.py`,
  not edited by hand. Build and test it from inside `osa_prod/`: `cmake -S cpp -B cpp/build`, then
  `ctest --test-dir cpp/build`. `etc/`, `cores/`, `docs/` and `tests/fixtures/` at the root are shared by both code bases.

## Keys and network

- Never add a key, token, password or account number. Not in code, config, tests or docs.
- Never read a key store or a secrets file. The own data feed reads only the keys a developer gives it in their
  environment or a key file they name; agents never read those keys.
- Never import a network or socket module, and never name a market-data host, outside `python/osa/data/feeds/`. There a
  host goes only in the endpoint table, on a line marked `public-endpoint: <vendor>`, and never a broker's host. The
  guard `python/tests/guards/test_no_market_data_feeds.py` fails if you break this.
- Never call an AI model. The AI Trader runs on recorded or stub answers.
- Whether a provider is in use is the feeds registry's (`etc/feeds.json`, `osa feeds`): a new provider gets its entry
  there, and a new reader of a provider asks it (a disabled provider is skipped, never probed, gets no key). A
  provider's requests go through the shared rate limiter (`etc/rate_limits.json`).
- The C++ engine's `api` AI backend ships with no vendor transport; do not add one, or a vendor's host, to the public
  tree.

## Private details

- No owner names, host names, IP addresses, home paths, e-mail addresses or account numbers.
- No profit or loss results and no dollar amounts from real trading.
- No AI model or product names. The AI core is "the AI Trader". Cores are named by their code names.
- The private names list is `python/tests/guards/private_terms.local`. It is never committed. Do not copy its words
  anywhere.
- The owner's private rule cores stay **placeholder stubs** (`cores/private_rules*`, `cores/tam_private`,
  `cores/fam_private`): off, with no rules or settings. Never fill them in.

## Where you may write

- Write only under `OSA_PUBLIC_DATA` or the temporary folder. The one writer (`python/osa/core/json_io.py`) refuses any
  other path. Do not work around it.
- Never edit the reference engine or its data. Read them only.
- Fixtures are synthetic: invented tickers, bars and headlines. To make a golden, run the reference build read only
  with its output in a temporary folder, then copy the result into `tests/fixtures/`.

## Before a commit

1. Run the guards: `python3 -m unittest discover -s python/tests/guards -t python`
2. Run the full suite: `python3 -m unittest discover -s python/tests -t python`
3. After any edit under `docs/`, rebuild the manual: `python3 tools/docs/build_docs.py`.
4. Commit locally only, as `OSA Project <datareel@datareel.com>`. Do not push. A person decides what is published.

## License

GPL-3.0-or-later, with the additional terms in NOTICE. Source only: no binary releases. Nothing is trademarked.
Keep the license header at the top of each new source file.
