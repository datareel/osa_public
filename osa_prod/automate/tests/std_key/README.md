# std_key

Helpers of the standard index key tests (cpp/osa_ingest/osa_std_key.h): the run_osa_std_key_*_tests.sh suites in
automate/tests.

| | |
|---|---|
| Status | production tests |
| Language | Python 3 (DataReel 7.5's `import datareel`), bash |
| Reads | the store folders the suites hand them (scratch copies); never the live data |

## Files

| File | What it is for |
|---|---|
| jsonl_store_test.sh | the pattern and runner-learning databases (osa_pattern_ingest, osa_learn_ingest) on the standard key, built from JSONL masters: rebuild, cross-language, old layout |
| news_btx.py | the news object database's index files through datareel.BTree: dump, rewrite by Python, mark a day as the old index layout (version 1) |
| std_key_btree.py | the cross-language half for a C++ day store: walk its .btx files, write .btx files for the C++ to read |
| std_key_xlang.py | the cross-language check of the osa_ingest stores (realtime, patterns, learn): Python's BTree against the C++ query path, both directions |
| make_realtime_fixture.py | run_osa_std_key_realtime_tests.sh's default fixture: closed realtime days from made-up news and hot list events (seeded by the day), ingested by osa_ingest and marked as the old index layout |
| make_newsdb_fixture.py | run_osa_std_key_newsdb_tests.sh's default fixture: made-up news, hot list and learning inputs (seeded by the day) built by osa_ingest, osa_news_db and osa_news_learn_db and exported (news_export, learn_export, store) |
| make_learn_fixture.py | run_osa_std_key_learn_tests.sh's default fixture: closed learning days from made-up ledgers, journal, SIP runs and news (seeded by the day, the ticker A and tickers that start with it), built and exported by osa_learn_db, each also kept as a copy marked as the old index layout (version 1) |
| make_forecast_fixture.py | run_osa_std_key_forecast_tests.sh's default fixture: closed forecast days from made-up cone and scorer lines (seeded by the day, the ticker A and tickers that start with it), rebuilt and exported by osa_forecast_db, each also kept as a copy marked as the old index layout (version 1) |
