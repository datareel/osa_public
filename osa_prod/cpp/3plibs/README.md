# 3plibs

Vendored third party libraries. They are copied in at a release, never pulled from a branch, so a library change
never reaches osa_prod by accident.

| | |
|---|---|
| Status | production |

## Directories

| Directory | What it is for |
|---|---|
| datareel/ | DataReel 7.5.2, a release (tag 7.5.2; LGPL v3 or later, its LICENSE); see its VENDORED.txt for what was copied |
| third_party/ | header-only libraries |
| sqlite/ | SQLite amalgamation (see its VENDORED.txt), copied from osa_public 11/23/2026 for the C++ windows (osa_news, osa_learn, osa_cockpit read the news database's SQLite backend through osa_ingest/osa_db_reader.h) |
