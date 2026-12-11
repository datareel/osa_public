# automate/tests/news_merge_batch

The session of run_osa_news_merge_batch_tests.sh and the answers and files osa_public's Python Store gave on it
(python/osa_news/tests/test_store_merge_batch.py record_case, 11/23/2026): the reference the C++ store is held to.
Also the opt-in replay tools that proved the merge batching on a real day (2026-11-22: 34.1 MB / 28,555 lines ->
3.4 MB / 3,344 lines, the same final items, osa_ingest and osa_news_db compared). They read a day file named on the
command line and write only the folders they are given (refused under ~/osa_data); no real day data is kept here.
For example, on a copy of a day file:

    replay.py day.jsonl W/py_0 py 0; replay.py day.jsonl W/py_300 py 300        (OSA_NEWS_PY=<osa_public>/python/osa_news)
    replay.py day.jsonl W/cpp_0 cpp 0 cpp/bin/osa_news_items_selftest; ... W/cpp_300 cpp 300 ...
    compare.py DAY day.jsonl W/py_0 W/py_300 W/cpp_0 W/cpp_300
    dbcompare.sh DAY W/py_0 W/py_300 <a folder with osa_ingest and osa_news_db>
    dblists.py day.jsonl OLD/newsdb_dump.txt NEW/newsdb_dump.txt     (osa_news_db --backfill then --dump, two builds)

| | |
|---|---|
| Status | test data |
| Language | JSON / JSONL; Python 3 and bash (the replay tools) |
| Runs from | automate/tests/run_osa_news_merge_batch_tests.sh; the replay tools by hand (opt-in) |
| Reads | the replay tools: a day file given on the command line |
| Writes | the data files: - (recorded again from the Python with record_case); the tools: the folders given to them |

## Files

| File | What it is for |
|---|---|
| requests.jsonl | the session: set_now, store_add (merge_batch_sec 300, then 0), store_flush, append_line (another writer's line) |
| answers.jsonl | the Python Store's answer to each request (new, merged, symbols, the ids of the items; written / held) |
| day.jsonl | the day file the session leaves (store/2026-11-20/news.jsonl), byte for byte |
| by_symbol.json | the items of each by_symbol file the session leaves |
| replay.py | replays a day file's appends through the Python Store or cpp/bin/osa_news_items_selftest, merge batching off or on, into a scratch data folder |
| compare.py | the replays side by side: sizes and lines, C++ = Python byte for byte, the final item per id off vs on, by_symbol, the day file's final items |
| dbcompare.sh | osa_ingest --rebuild and osa_news_db --backfill on two replays, then their contents off vs on |
| ingest_final.py | osa_ingest's newest version of every id of a replayed day (dbcompare.sh runs it) |
| dblists.py | osa_news_db --dump of a backfilled day against the day file: every NewsItem's symbols and subjects equal to its id's final line, the objects by class; with a second dump (another writer build), every other object compared (11/23/2026 proof of the overflow fix on 2026-11-22: old writer 222 items off the final line, new 0; everything else equal) |
