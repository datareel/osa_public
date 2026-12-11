# automate/tests/news_hang

The fake of run_osa_news_hang_tests.sh (the news manager's heartbeat while its loop waits or works long).

| | |
|---|---|
| Status | test data |
| Language | Python (a test fake only, never production) |
| Runs from | automate/tests/run_osa_news_hang_tests.sh (OSA_NEWS_HOT_BIN) |
| Reads | stdin (the manager's JSON line requests) |
| Writes | stdout (one JSON line answer each) |

## Files

| File | What it is for |
|---|---|
| fake_hot_worker.py | a stand-in for cpp/bin/osa_news_hot worker: every op answers ok with nothing in it; FAKE_HOT_INIT_SLEEP=<sec> makes the init answer that late |
