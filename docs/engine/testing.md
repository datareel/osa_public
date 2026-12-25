# Testing

One CTest suite is the gate: it must pass before any commit that changes code and before any install. No test calls
a broker, a data provider or an AI model, and no test writes outside its own scratch folder.

Python twin: [Testing](../testing.md)

## Running it

    automate/osa_build.sh                                   # configure, build (nice -n 10, -j4), then ctest
    ctest --test-dir cpp/build --output-on-failure -j4         # the suite alone
    ctest --test-dir cpp/build -R '^(golden|replay)$' -V       # some tests, with their output

In production a pre-commit hook (`automate/install_hooks.sh`) runs the suite before a commit that changes code
([Install and build](install_build.md)); the hook and its installer are not in the public tree.

## Layout

| Path | What |
|---|---|
| `cpp/tests/test_<name>.cpp` | a C++ test program, one per module or subject; the CTest name is `<name>` |
| `cpp/tests/test_<name>.sh` | a shell check of a program or of the repo (the CLI, the scripts, the docs) |
| `cpp/tests/test_main.h` | the small test runner, no framework to install: `TEST(name) { CHECK(x); CHECK_EQ(a, b); }`, `TEST_MAIN()` |
| `cpp/tests/scenario.h` | hand-built days for the golden tests: an in-memory market source with bars and plan rows, and the repo's core files |
| `cpp/tests/broker_sim.h` and a mock broker bridge | recorded and mock broker accounts ([Brokers and the live path](brokers_live_path.md)) |
| `../tests/fixtures/` | the synthetic fixtures at the repository root, shared with the Python twin (`run_golden.sh` runs the engine against each) |

In the production tree a feature list of the older program (what each feature is in the engine: ported, changed,
partial, missing, dropped, and the tests that show it) is checked by a test that fails when a row names a test that
does not exist, or when a ported or changed feature has no test. The list and its test are not in the public tree.

The operator's replay script (not in the public tree) runs the engine's SIP plan on a folder of the older program's
recorded runs and compares every list with the one the older program wrote (about 4 seconds a run, no provider call).
It is run before an install that touches the lists; it is not in the suite, the recorded days are too big for the repo.

The tests are registered in `cpp/CMakeLists.txt`. A test program links only the libraries it needs, so a module's
tests build without the rest.

## Kinds of test

| Kind | What it pins | Examples |
|---|---|---|
| unit | one module's rules, on hand-made input | `calendar`, `settings`, `risk`, `broker`, `executor`, `scheduler`, `record_db` |
| golden | one hand-computed day per core model on the virtual broker, with the repo's core.json; every number is worked out in the test's comments | `golden`, `shorts`, `simple_rules`, `hold` |
| replay | a recorded day run through the same day runner the manager uses: run twice, the journals must be byte-identical, and the summary must equal the frozen `expected.json` | `replay` |
| parity | a data service against the older program's own files of a recorded day, byte for byte (or field for field where stated) | `news_contract`, `market_parity`, `sip_plan`, `hold_data_parity`, `lists` |
| behaviour | a subsystem end to end on a scratch data root, with a simulated clock | `manager`, `core_host`, `health`, `ready`, `report`, `live`, `prod_venue`, `audit`, `ai_cores`, `trade_memory` |
| CLI | a program run as an operator runs it | `memory_cli`, `memory_repl_cli`, `audit_cli`, `broker_check_cli`, `maint_script`, `upload_dry_run`, `upload_run`, `cli_help` |
| guard | the repo itself | `no_market_data_feeds`, `public_docs`, `public_docs_scan_self`, `fixtures_private`, `core_files_valid` |
| windows | the window models without a display; PNG snapshots under a private headless display | `gui_models`, `gui_pages`, `gui_snapshots` |

**A golden or replay result changes only on purpose.** A change that moves a golden result or a frozen
`expected.json` must say why in the commit and update the hand calculation in the test's comment. Never regenerate
`expected.json` just to make a test pass. To regenerate one on purpose:

    cpp/bin/osa replay --core ../cores/<core>/core.json --fixture <fixture folder> --day <day> > expected.json

(`--recorded` replays an AI Trader core on its recorded AI replies.)

## Fixtures

| Fixture | What it holds | Used by |
|---|---|---|
| `<core>_<YYYY-MM-DD>/` | one core's recorded day: 1-minute bars per symbol, each plan row with the time it was first seen, where it came from, and `expected.json` | `replay` |
| `hold_<day>/`, `hold_tam_<day>/` | plan books, bars and the older program's outputs of a TAM / FAM day | `hold`, `hold_data_parity` |
| `sip_plan_<day>_<core>/`, `sip_gainers_<day>/` | a recorded SIP run inputs folder and the files of that run | `sip_plan` |
| `market_<day>/`, `market_compat_<day>/`, `market_quotes_<day>/`, `market_sipcache_<day>/` | recorded provider answers and the expected files | `market`, `market_parity` |
| `news/`, `news/email/` | recorded news answers and contract lines; synthetic alert e-mails | `news`, `news_contract`, `news_email`, `news_backcheck` |
| `lists_<day>/`, `night_<day>/`, `picks_<day>/` | recorded bars, answers and list files | `lists`, `lists_night`, `lists_picks` |

A fixture holds no key, no account number and no reader or owner detail. A recorded e-mail is never committed as
received: it is rebuilt as a synthetic copy that keeps what the parser reads (MIME layout, headers, encodings,
subjects, tickers, links, times) and makes the rest fake (`example.com` links and fake message ids).

## The guard tests

| Test | What it fails on |
|---|---|
| `no_market_data_feeds` | any engine source outside the data services that names a market-data host or key name |
| `public_docs` | a home path, host or node name, IP address, private core name, e-mail address, key-like value or dollar result in the changelog or the docs |
| `public_docs_scan_self` | the scan above, on planted bad and clean files |
| `fixtures_private` | an e-mail address outside the reserved example domains, or an encoded link token that decodes to a real reader |
| `core_files_valid` | any `cores/*/core.json` that `osa check` refuses |

## Adding a test

1. Put it in the module's own test file, or a new `cpp/tests/test_<name>.cpp` ending in `TEST_MAIN()`; register a
   new file in `cpp/CMakeLists.txt` with the libraries it needs.
2. Build the input by hand (`scenario.h`, or a scratch folder), or cut a fixture from recorded files. Never read a
   live data root from a test.
3. For trading logic, write the expected numbers by hand in a comment first, then the test.
4. For a new setting: a range test and a refusal test in `test_settings.cpp`.
5. For a ported quirk of the older program: a test whose comment explains it.
6. Run the whole suite, not only the new test.
