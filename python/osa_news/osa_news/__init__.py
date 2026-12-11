# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA news reader and news database, Datareel Software Development.

One news stack for OSA SIP, TAM and FAM: many news APIs read on their own cadences by one background
process (the news manager), every headline, filing, press release and trading halt kept once in a news
database, and a small reader the models ask for a stock's news.

  apis/         the news API stack: one module per source (NEWS_API_NAMES, get(name)); each reads its own
                settings ($OSA_DATA/news/<api>/api_settings.json) and returns items in one format
  items.py      the item format, its id (the same headline from several APIs is one item) and its tags
  httpget.py    HTTP GET with time limits, rate limits and secrets redacted from every error
  secrets.py    API keys from the environment only (a plaintext key file is refused), never from argv
  store.py      the database: $OSA_DATA/db/news/store/YYYY-MM-DD/news.jsonl (append only) and the per-symbol
                index $OSA_DATA/db/news/by_symbol/<SYM>.json (news/ before the 2026-11-02n migration)
  reader.py     news_for(symbol, since, kinds) and summarize(items): what SIP, TAM and FAM read
  fetch.py      one fetch of some symbols through the stack (the CLI, and SIP when the manager is stale)
  watch.py      the symbols the manager watches (SIP lists, trader tickers, TAM/FAM top 10s and watch lists)
  manager.py    the news process manager (automate/osa_news_manager.sh)
  cli.py        automate/osa_news.sh: fetch, show, status, apis, rebuild, archive

Standard library only, except the Yahoo reader (yfinance, imported when it runs), so the manager runs on
the system python3 like the other OSA managers.
"""

__version__ = '1.0.0'
