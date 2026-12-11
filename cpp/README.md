# osa_public cpp/

osa_public is the Python development version of OSA (osa_prod docs/DEVELOPMENT_MODEL.md). C++ is kept here only
where Python cannot do the job: the DataReel 7.5 object databases and the market bar store have no Python API, so
their writers and readers stay C++.

| Folder | Programs | What |
|---|---|---|
| 3plibs/datareel (+ sqlite, third_party) | | the vendored DataReel 7 library and what it needs |
| common, include | osa_common | the shared support library and headers |
| osa_ingest | osa_ingest, osa_learn_ingest, osa_pattern_ingest, osa_day_reader_probe (test tool) | the realtime, learning and pattern object databases |
| osa_learn_db | osa_learn_db | the learning object database |
| osa_news_db | osa_news_db, osa_news_learn_db | the news object databases |
| osa_market | osa_market | the market bar store writer and its reader |
| osa_forecast_db | osa_forecast_db | the forecast store (cones and scores as objects) |

Also here, handled outside this change: the three legacy readers (read_finviz_stocks_list, read_sar_macd_data,
read_trend_forecast; being replaced by Python). The C++ windows moved to osa_prod on 11/23/2026.

Every other C++ program (the managers and the ensure fast path, osa_fetch, the SIP run / driver / inputs, the core
engine evaluator, the cone, the quote poller, asset names, premium list, market regime, next-day scan, validation,
regression fit) is osa_prod's. osa_public runs their Python twins. The parity tools and tests that compare the two
run osa_prod's build from `$OSA_PROD_REPO/cpp/bin` (default `~/git/osa_prod/cpp/bin`,
python/osa_sip/osa_sip/prod_bin.py) and skip when it is not built. The Python generators of osa_prod headers from
the Python code are in python/cpp_headers.

Build:

    cmake -S cpp -B cpp/build -DCMAKE_BUILD_TYPE=Release && make -C cpp/build
