# osa_learn_db

The learning object database: TradingDay > Session > Run > Decision > Order / Trade / reviews, on the news database's
object layer (osa_news_db/news_store.h), minute bars from osa_market. The C++ program is the production version; the
Python reader and the tests came with it (11/19).

| | |
|---|---|
| Status | built here (moved from osa_public); its 20:00 review cron line is part of the learning job's port (N3) |
| Language | C++17 |
| Builds | `osa_learn_db` -> cpp/bin/osa_learn_db |
| Development version | osa_public cpp/osa_learn_db |

## Files

| File | What it is for |
|---|---|
| FORMAT.md | the database's classes, files and narrative format |
| learn_groups.json | the review groups the 20:00 review reports on |
| learn_narrative.h | each object's plain-words narrative |
| learn_objects.h | the typed objects (TradingDay, Session, Run, Decision, Order, Trade, reviews) |
| learn_store.h | the store: days, B-tree indexes, the object layer |
| osa_learn_db.cpp | osa_learn_db: build / show / check / review / export / import, and the replication root (--repl-send / --repl-copy / --repl-check, cpp/osa_oodb/osa_dayrepl.h: one object a day, the day's export) |
| osa_learn_db_reader.py | the Python reader the tests use |
| test_osa_learn_db.py | the suite (17 tests) |
| testdata/ | a version 1 export the import test reads |
| README.md | this file |

## Build and test

    cmake --build cpp/build --target osa_learn_db -j4        # at nice 10 on the workstation
    python3 cpp/osa_learn_db/test_osa_learn_db.py
    python3 cpp/osa_oodb/test_osa_dayrepl.py           # the replication root (forecast + learning)

## Notes

Built against DataReel 7.5.2 (cpp/3plibs/datareel, see its VENDORED.txt).
