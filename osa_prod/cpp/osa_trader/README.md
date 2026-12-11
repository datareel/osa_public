# osa_trader

The SIP trader in C++: turns the SIP day trade lists into Webull orders and manages them (entries, exits, the watched
stop, flattens, the overnight news trader, manual tickets, the trader page and the fill check). The C++ production
version of osa_public's python/osa_sip/osa_sip/broker/ (the Python stays the development version and the reference;
every module was parity-tested there against it, field by field and file by file). Webull is C++ over its
OpenAPI (broker_webull.h, webull_sign.h: the SDK's signing, tested byte-equal); market data from Alpaca SIP in C++
(alpaca_data.h), with python/osa_yahoo (yfinance, yahoo_child.h) only the backup; everything else is C++.

| | |
|---|---|
| Status | production: run by cron and the C++ SIP trader manager (cpp/bin/osa_sip_trader_manager) through automate/osa_trader.sh, for the production core and the candidate cores |
| Language | C++17 (headers + one program) |
| Builds | `osa_trader` -> cpp/bin/osa_trader |
| Runs from | automate/osa_trader.sh (the SIP trader manager's commands) |
| Reads | screeners/sip/reports (the lists and their var/internal twins), trading/ (settings, ledgers, kill switches), var/ caches, news/ and db/news |
| Writes | trading/webull/<mode>/ (ledgers, night/, manual/), screeners/sip/trader (the page), var/osa_sip/cache |
| Development version | osa_public git-server branch trader-cpp: python/osa_sip/osa_sip/broker/ + the parity tests python/osa_sip/tests/test_trader_*_cpp.py |

## Files

| File | What it is for |
|---|---|
| agbrf.h | agbrf.h: AGBRF, the adjustable goal based risk factor (risk per trade from an earnings goal for a period). |
| alert_pipe.h | alert_pipe.h: the trader's default alert (osa_alert_push.sh / osa_alert_mail.sh on a pipe, paper and live only), SIGPIPE ignored around the write |
| alert_pipe_test.cpp | osa_alert_pipe_test: one default alert through stub scripts (automate/tests/run_osa_trader_alert_tests.sh) |
| agent.h | agent.h: the AI agent core's decisions (session_plan, pick_review, sizing, exits) read from <core root>/agent/<day>/, checked (schema, deadline, age, the trade-settings caps) and merged into the owner's controls; a dev core in virtual or dry_run only (tests automate/tests/run_osa_agent_core_tests.sh) |
| agent_test.cpp | osa_agent_test: agent.h on one case, for the parity with cores/agent.py |
| agent_context.h | the agent's context bundle (agent.py build_context / write_context: the lists as csv.DictReader reads them, the virtual ledger's day, the limits, the schema; mode 600 atomic writes) |
| agent_runner.h | the agent runner (agent_runner.py): the claude_code backend (fork / execvp, restricted tools, no MCP, time limit, runs.log) and the api backend (libcurl, the key from ANTHROPIC_API_KEY or the owner-only key file), the read-back with agent.h (tests automate/tests/run_osa_agent_runner_tests.sh) |
| gen_html_entities.py | writes html_entities.h from Python's html.entities.html5 (run once per Python version) |
| gen_model_params_defaults.py | writes model_params_defaults.h from osa_public's osa_sip/model_params.py (OSA_PUBLIC_REPO, default ~/git/osa_public); osa_public's tests/test_trader_etf_fast_cpp.py checks it is current |
| gen_patterns_catalog.py | writes patterns_catalog.h from osa_public's osa_sip/patterns (OSA_PUBLIC_REPO); --refs writes the parity references (never committed) |
| gen_settings_defaults.py | writes settings_defaults.h from osa_public's broker/settings.py (OSA_PUBLIC_REPO, default ~/git/osa_public); run it after a TradeSettings field changes there |
| osa_core_agent.cpp | osa_core_agent: the runner's command line (argparse's messages and exit codes; automate/osa_core_agent.sh) |
| osa_hold_agent.cpp | osa_hold_agent: a Claude_AI hold core's agent at one point (context, backend through agent_runner.h, the decision read and logged; automate/osa_hold_trader.sh agent) |
| osa_hold_trader.cpp | osa_hold_trader: the TAM / FAM hold trader's command line (cycle, stops, status, results, replay, kill, unkill; automate/osa_hold_trader.sh) and `script`, the parity driver |
| prompts/ | the agent's prompt per decision point (data; OSA's own prompt policies, PRIVATE: never published) |
| prompts.public/ | the generic example prompts the public copy gets in place of prompts/ |
| alpaca_data.h | alpaca_data.h: the trader's Alpaca SIP market data (never a broker call): bars of several symbols in one paged |
| bar_cache.h | bar_cache.h: the shared 1-minute bar cache ($OSA_DATA/var/osa_sip/cache/bars1m/<day>/<SYMBOL>.json, Alpaca SIP |
| bots.h | bots.h: the bot toolkit's shadow book (SHADOW ONLY: ledger lines, never an order): resting buys at the far end of |
| broker.h | broker.h: the SIP trader's broker API stack in C++: the error classes, the broker interface, the bridge to a Python |
| broker_alpaca.h | the Alpaca broker in C++ over its REST API (trade setting api "alpaca"): paper trades, live read-only until the owner's go; order translation, OCO exits, the replace chain order map, quotes; usable by any model's trader (SIP, TAM, FAM) |
| broker_webull.h | the Webull broker: OpenAPI over libcurl, the 2FA token in OSA's encrypted key store (session_tokens.h; a plain token.txt refused), the rate budget / endpoint window files, caches and answers of the Python SDK broker it replaced (11/20; tests automate/tests/run_osa_webull_tests.sh) |
| osa_trader_rules.cpp | cpp/bin/osa_trader_rules: one rule call per JSON line (strategy, planner, plan_rules, risk, agbrf, news, ...) for osa_public's tests/test_trader_*_cpp.py parity runs; the trader calls the headers directly |
| tox_sources_rules.cpp | cpp/bin/osa_tox_sources_rules: the toxicity pull sources on canned answers, for osa_public's tests/test_trader_tox_sources_cpp.py |
| webull_sign.h | the Webull request signing and request building (the SDK 3.0.4 wire format) |
| webull_test.cpp | osa_webull_test: the offline parity tests of broker_webull.h / webull_sign.h |
| live_switch_test.cpp | osa_live_switch_test: offline tests of live_switch.h on a scratch folder (run_osa_live_switch_tests.sh) |
| broker_apis.h | the registry of the broker APIs the trade setting `api` may name (built: webull, alpaca, schwab, tradestation; framework slots: ibkr, etrade, tradier, public); adding a broker = a C++ Broker class, its row marked built, its case in real_broker() |
| broker_http.h | the shared pieces of the REST brokers: one HTTPS call (libcurl, headers kept), the OAuth 2 tokens + refresh (in OSA's encrypted key store, record <api>/<mode>/oauth; a plain oauth.json refused), the order map of brokers without a client order id |
| session_tokens.h | the brokers' session tokens in OSA's encrypted key store (records <api>/<mode>/<kind>), a memory store for tests, the plain file refusal naming the migration, the /dev/shm memory folder |
| broker_schwab.h | the Schwab broker in C++ (Trader API, OAuth): live only (Schwab has no paper), read-only until the owner's go; order translation, OCO exits, PUT replace chain, quotes; weekly osa_broker_login |
| broker_tradestation.h | the TradeStation broker in C++ (API v3, OAuth): paper = the TradeStation simulator, live read-only; order translation, OCO order groups, quotes |
| broker_oauth_test.cpp | osa_broker_oauth_test: offline tests of the OAuth token store, the Schwab and TradeStation brokers (fake transport, 33 checks) |
| osa_broker_login.cpp | osa_broker_login: the browser login of the OAuth brokers (Schwab, TradeStation), run by the account owner (automate/osa_broker_login.sh); --status shows the token times |
| osa_similar.cpp | osa_similar: similar past setups from the learning database, read only (automate/osa_similar.sh; --hook-test for run_osa_similar_tests.sh) |
| broker_alpaca_test.cpp | osa_broker_alpaca_test: offline tests of broker_alpaca.h (fake transport, 25 checks); --paper-roundtrip DIR: a real far-off SPY limit order on the Alpaca paper account, replaced and cancelled |
| carry.h | carry.h: the overnight carry (what the day trader still holds or has working after its last flatten, and the next |
| china_timing.h | china_timing.h: the China small cap timing core (VIRTUAL money only: its own dev core; live and paper never run |
| cone_gate.h | cone_gate.h: the forecast cone's entry check. Before an entry the trader reads the pick's cone from the current |
| corrections.h | corrections.h: the SIP trader regression's corrections a trader cycle applies (the session's score floor raise, |
| depth.h | depth.h: the Webull book / tape collector behind the book narrative (book_narrative, default off, never live), depth.py's twin: NON-DISPLAY, memory only, buckets only leave it (the cap memory, the wall / spoof tracker, the spread trend, held samples) |
| depth_parity.cpp | depth_parity: depth.h on a script, for the parity with broker/depth.py (automate/tests/run_osa_depth_tests.sh) |
| csv_frame.h | csv_frame.h: pd.read_csv(path).to_dict(orient='records') for the trader's list files (sip_daytrade_*.csv). |
| personal_quota.h | personal_quota.h: the per-session trade quota of the personal core (VIRTUAL money only: it acts only as the personal core in |
| entry_discipline.h | entry_discipline.h: entry discipline (the owner 11/12, after NSPR): R1 ext_toxic in the extended sessions, R2 the VWAP |
| etf_fast.h | etf_fast.h: the fast 3x ETFs the trader may trade: the ETF policy's nightly effective list (var/osa_sip_run_cpp/ |
| evidence.h | evidence.h: the evidence-only fields of an entry line (never a gate): the employee count with tiny_staff / |
| explosive.h | explosive.h: explosive runner mode, the big gainer exit, and the price tier / list slot helpers. |
| facts.h | facts.h: the stock facts the news stack and the trader look up without a request (price, volumes, market cap, |
| fillcheck.h | fillcheck.h: the fill check in C++ (python/osa_sip/osa_sip/broker/fillcheck.py, which stays the development |
| gen_settings_defaults.py | writes settings_defaults.h from osa_public's broker/settings.py (OSA_PUBLIC_REPO, default ~/git/osa_public); run it after a TradeSettings field changes there |
| flatten_price.h | flatten_price.h: the limit flatten's price: a sane reference, a bid only inside a band, the floor, the extreme |
| htf.h | htf.h: the higher-timeframe context: the 4 hour bias (SAR, EMA20 / MA50, a big volume bar), the daily trend and |
| hold_agent.h | hold_agent.h: the Claude_AI hold cores (cores/hold_agent.py's twin): the five points' schemas, tighten-only validation, the fallback, the controls the hold trader applies, the context |
| hold_trader.h | hold_trader.h: the TAM / FAM hold trader (broker/hold.py and hold_replay.py's twin, byte-equal): the plan book to DAY orders on the hold core's own virtual account, the watched stop, the book and ledgers, the replay |
| html_entities.h | html_entities.h: Python's html.entities.html5 (generated by gen_html_entities.py: do not edit). |
| hot_reload.h | the hot reload of the trading profile (hot_reload.py note_trade_settings / trade_settings_fallback / changed_key_errors, cli.py load_profile): each load recorded in var/hot_reload (osa_param_check reads it), a broken edit or a changed key of the wrong kind runs on the last good copy (never live) |
| human.h | human.h: human bias and human error correction, what the owner tells the SIP trader while watching it trade. |
| kill.h | kill.h: the kill switch (a kill file $OSA_DATA/trading/KILL_<mode>: while it exists no new orders are placed) and |
| live_switch.h | the safeguards: the live / paper switch per broker (trading/live_switches.json; up needs a typed confirm), halt (every switch off), the order gate (the switch, then per-minute and per-day throttles, live tighter than paper) and its log (no key, account or balance), GatedBroker around every real broker |
| ledger.h | ledger.h: one trading day's journal folded into the numbers the trader and the risk checks need. |
| macro_gate.h | macro_gate.h: the macro event rule (broker/macro_gate.py and the trader's _macro_* methods): the blackout around CPI 08:30 / FOMC 14:00-14:30, the size factors after it, the rate-sensitive skip, the working-buy cancels, the stop tighten / flatten before a release; shadow records in trading/<api>/<mode>/macro_shadow/<day>.jsonl, ledger lines when on. macro_mode off by default |
| manual.h | manual.h: manual trades, the tickets the owner enters in the manual trade window that the trader places and manages |
| manual_view.h | manual_view.h: the manual trade window's read-only commands in C++ (python/osa_sip/osa_sip/broker/cli.py |
| model_params_defaults.h | model_params_defaults.h: model_params.DEFAULTS / SIP_DEFAULTS and the key groups (generated by |
| mtf.h | mtf.h: the owner's per-trade indicator checklist, 9 indicators on 4 timeframes (1m, 5m, 15m, 4h; the daily as a 5th |
| mtf_feed.h | mtf_feed.h: the bars the trader's grid and higher-timeframe reads are built from: the day's 1 minute bar cache, the |
| news.h | news.h: the news book (its own limits, P&L, kill switch and the account-wide emergency floor) and the news book's |
| news_gate.h | news_gate.h: the news gate. Before every entry, long and short, the trader looks at the stock's fresh news and |
| news_slots.h | news_slots.h: news slots (extra positions for a confirmed news pick or a volume surge the full book would refuse), |
| night.h | night.h: the overnight news trader in C++ (python/osa_sip/osa_sip/broker/night.py NightTrader, which stays the |
| order_guard.h | order_guard.h: broker-layer order safety (the order-rate cap and the position-count check before any BUY), and |
| osa_trader.cpp | osa_trader: the SIP trader in C++ (osa_prod). The C++ production version of python/osa_sip/osa_sip/broker/cli.py's |
| pandas_lite.h | pandas_lite.h: the pandas / numpy behavior the SIP trader's bar rules depend on, bit for bit |
| patterns.h | patterns.h: the candlestick, chart and day-trading setup detectors on one ticker's bars, and the trader's two |
| patterns_catalog.h | patterns_catalog.h: the pattern catalog and the book level rules without their references (generated by |
| pickle.h | pickle.h: a reader of the plain-data pickles OSA's Python side writes (protocol 2-5: dicts, lists, tuples, text, |
| plan_rules.h | plan_rules.h: the owner's Trading_Plan rules as trader options, and the position slots by market conditions. |
| planner.h | planner.h: day trade rows + strategy -> order intents (Webull stock order requests). Pure functions, no I/O. |
| pre_buy.h | pre_buy.h: the shared pre-buy checks of every buy (distribution spike, no-catalyst block, the weighted score per |
| pyjson.h | pyjson.h: Path(p).read_text() + json.loads(...) exactly as CPython 3.12 does them, errors included. |
| pyre.h | pyre.h: Python `re` (str patterns) through PCRE2: UTF + UCP, so \w, \b, \d and IGNORECASE are Unicode-aware as in |
| replay.h | replay.h: the trader replay in C++ (python/osa_sip/osa_sip/broker/replay.py, which stays the development version and the reference): one past day re-run cycle by cycle on the archived lists and the day's 5 minute bars, and the ReplayResult summary osa_sip_validate reads. The ETF guard reads etf_fast::trader_root() ($OSA_CORE_MAIN_DATA, else $OSA_DATA), as the Python replay's trader_exclusion does, never the replay's source data folder |
| regime.h | regime.h: the shared market regime the trader records (bull / correction / bear from the S&P 500's drawdown |
| report.h | report.h: the trader page in C++ (python/osa_sip/osa_sip/broker/report.py, which stays the development version and |
| risk.h | risk.h: safety limits, cash account rules and the kill switch. |
| runner.h | runner.h: runner mode (each session's biggest gainers with real volume: the first pullback after a spike, or a |
| settings.h | settings.h: the trade settings (defaults, the mode's own file or the shared one, live's fixed rules, every check |
| settings_defaults.h | settings_defaults.h: the TradeSettings defaults in field order (generated by gen_settings_defaults.py from |
| similar.h | similar.h: similar setups from the learning database (osa_sip/similar.py): the export reader, the hand-set feature distance, the plain-words line, the setup cache and the trader hook of similar_setups 'log' (a log line only) |
| setups.h | setups.h: two entry types of their own and the owner's per-ticker overrides: |
| short_trader.h | short_trader.h: the SIP trader's short side. Trades a core's short day trade list beside the long trader, with its |
| strategy.h | strategy.h: trend reads -> how to buy (entry mode) and how to sell (exit mode). Pure functions, no I/O. |
| techcheck.h | techcheck.h: the technical confirmation gate (vwap, hold, rvol, higher_lows, extension, rsi, trend: each pass, |
| tox_flags.h | tox_flags.h: the hard toxicity flags (late annual / quarterly report, share capital increase or reverse split, ATM, |
| tox_flags_base.h | tox_flags_base.h: the row enrichment (tox_flags.enrich) and the session's first spike (tox_flags.first_spike), the |
| tox_sources.h | tox_sources.h: the toxicity check's fresh pull in C++, the sources of tox_flags::Checker (Checker.default_sources |
| toxicity.h | toxicity.h: the toxicity score (0 clean to 100 toxic, from the list row's fields and its news text), the China |
| trader.h | trader.h: the SIP trader's cycle: read the day trade plan, refresh the trend reads, sync our orders, place exits for |
| trader_core.inc | trader_core.inc (inside class Trader, trader.h): the plan, the levels, the order sync and reconcile, the broker |
| trader_cycle.inc | trader_cycle.inc (inside class Trader, trader.h): the 5 minute cycle (Trader.cycle / _cycle), the fast pass |
| trader_enter.inc | trader_enter.inc (inside class Trader, trader.h): new entries (Trader._enter) and what it reads: the positions |
| trader_enter_main.inc | trader_enter_main.inc (inside class Trader, trader.h): Trader._enter, the entries of one cycle, row by row. |
| trader_exits.inc | trader_exits.inc (inside class Trader, trader.h): the exits of every held position (Trader._manage_exits / |
| trader_flatten.inc | trader_flatten.inc (inside class Trader, trader.h): the end of day flatten (cancel our orders, sell what we hold: a |
| trader_gates.inc | trader_gates.inc (inside class Trader, trader.h): the shared pre-buy checks every buy passes (broker/pre_buy.py and |
| trader_macro.inc | trader_macro.inc (inside class Trader, trader.h): the macro rule's trader methods (trader.py _macro_mode / _macro / _macro_pass): macro_gate::Rule with the trader's clock, ledger and order actions |
| trader_place.inc | trader_place.inc (inside class Trader, trader.h): placing orders (the screens every order passes on the way to the |
| trader_py.h | trader_py.h: the Python behavior the SIP trader's rules depend on (python/osa_sip/osa_sip/broker/) |
| virtual.h | the virtual broker: the simulated account of a candidate core (virtual.py's twin, byte-equal) |
| virtual_parity.cpp | virtual_parity: the virtual broker on a script, for the parity with broker/virtual.py (automate/tests/run_osa_virtual_tests.sh) |
| yahoo_child.h | yahoo_child.h: the C++ trader's Yahoo reads through the Python child python/osa_sip/osa_sip/yahoo_child.py |

## Build and test

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release
    nice -n 10 cmake --build cpp/build -j4 --target osa_trader
    OSA_UPLOAD=0 OSAdata=<scratch root> automate/osa_trader.sh status --mode dry_run
    cpp/bin/osa_broker_alpaca_test                    # the Alpaca broker, offline
    cpp/bin/osa_broker_oauth_test                     # the OAuth brokers (Schwab, TradeStation), offline
    nice -n 10 cmake --build cpp/build -j2 --target osa_core_agent osa_core && automate/tests/run_osa_agent_runner_tests.sh   # the agent runner: fake claude + fake API, offline
    OSA_ALPACA_PAPER_ACCOUNT=<account> OSAdata=<scratch root> automate/osa_trader.sh check --mode paper --api alpaca   # or attach: osa_broker_accounts.sh

The parity tests run in osa_public (they need the Python reference): `python3 -m unittest tests.test_trader_cycle_cpp`
and the other tests/test_trader_*_cpp.py (from python/osa_sip), with OSA_TRADER_RULES_BIN set to osa_public's runner.

## Notes

Commands: cycle, fast, flatten [--scheduled], night, manual, manual-cancel, status, check, goal, kill, unkill, report,
fillcheck [--since DAY], manual-status, manual-bars, overnight, replay --day DAY [--replay-from HH:MM] [--now ISO]
[--record DIR | --inputs DIR] [--out FILE] (the validation's trader replay; no broker, no lock). Every core: the production core, and a candidate
core (--core NAME / OSA_CORE) in --mode virtual (virtual.h) or on its own paper account; live is the production core only, and only while the broker's live switch is on (live_switch.h, off by default). settings_defaults.h, model_params_defaults.h,
patterns_catalog.h and html_entities.h are generated in osa_public (cpp/osa_trader/gen_*.py) from the Python
sources; the pattern book references are read at run time from $OSA_DATA/patterns/book_refs.json (gen_patterns_catalog.py
--refs), never compiled in.
