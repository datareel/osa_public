# osa_news: the OSA news reader and news database

One news stack for OSA SIP, TAM and FAM: news APIs read on their own cadences by one background process
(the news manager) into one database, and a small reader the models ask for a stock's news. Full
documentation: `docs/automation/osa_news_manager.md`.

```
osa_news/
  apis/           the API stack: finviz, benzinga, alpaca, yahoo (removed 11/20: a disabled slot), nasdaq, sec, sec_filings, wires,
                  nasdaq_halts, google, email (implemented); polygon, finnhub, tiingo, marketaux, alphavantage,
                  webull, stocktwits (frameworks). framework.py = the interface, RSS / Atom parsing.
  mail.py         e-mail messages for the email API: header, MIME text, dates, rules, IMAP SEARCH, spool
                  (apis/email_imap.py is the IMAP session; docs/automation/osa_news_email.md)
  feed.py         `osa_news.sh feed`: the read-only JSON lines reader OCA and OOA use
  email_rules.py  `osa_news.sh email-rules`: the email rules from Thunderbird's message filters
  items.py        the item format, ids (one item per headline and day across APIs), tags, times
  httpget.py      HTTP GET (standard library): time limits, rate limits, gzip, secrets redacted
  secrets.py      keys from the environment only (a plaintext key file is refused)
  store.py        $OSA_DATA/news/store/YYYY-MM-DD/news.jsonl + by_symbol/<SYM>.json, rebuild, archive
  rating.py       the six-way rating (explode, up_lot, up_little, down_little, down_lot, dumped)
  hot.py          the news hot list (hot items of liquid stocks) and its timings log
  check.py        the instant technical + fundamental check of a hot item (lookups + one quote)
  runners.py      the news runner detector (every minute: news, volume surge, acceleration, low float, halts)
  facts.py        stock facts from the files OSA writes (price, volume, float, short float, ATR, RSI ...)
  reader.py       news_for(symbol, since, kinds, days), summarize(items), Coverage (what SIP asks)
  fetch.py        one fetch of symbols through the stack (the CLI, SIP's direct fetch)
  watch.py        the manager's watched symbols and their tiers
  manager.py      the news process manager (automate/osa_news_manager.sh)
  cli.py          automate/osa_news.sh
  vectors.py      the story vectors, frozen spec v1 (MarketStory / WorldEvent roots): the reference of osa_prod's
                  cpp/osa_news_db/news_vector_spec.h; tests/test_news_vectors.py checks the same float32 bits
osa_news_cli.py, osa_news_manager.py   entry points
tests/          offline tests with canned answers for every API (python3 -m unittest discover -s tests)
                tests/test_store_heartbeat.py: the manager's heartbeat while one store add works or waits for
                store/.lock (Store.progress, 11/23/2026: osa_prod's C++ news manager was killed as hung there)
                tests/test_store_merge_batch.py: the merge batching (Store.merge_batch_sec, the manager's
                merge_batch_min), and the C++ twin's answers and files on the same session (OSA_NEWS_ITEMS_SELFTEST)
```

Standard library only (Python 3.7+), except the Yahoo reader's search source (yfinance, imported when it
runs), so the manager runs on the system python3 like the other OSA managers.

Reading news from another model:

```python
import sys; sys.path.insert(0, '<repo>/python/osa_news')
from osa_news import reader
items = reader.news_for('XRX', days=7, kinds=['news', 'filing'])
info = reader.summarize(items)      # count, tags, apis, publishers, kinds, latest, age_min
```

Quick checks:

```
automate/osa_news.sh check --symbols AAPL,XRX    # each source once, nothing stored, keys never shown
automate/osa_news.sh fetch XRX                   # into the database
automate/osa_news.sh show XRX --days 3
automate/osa_news_manager.sh status
```

Adding an API: a module in `apis/` with a `NewsApi` subclass (`NAME`, `TITLE`, `KIND`, `KEYS`, `DEFAULTS`,
`fetch_symbol` / `fetch_batch` / `fetch_market` returning items built with `items.make_item`), a line in
`apis/__init__.py REGISTRY`, a canned answer in `tests/fixtures` and a test in `tests/test_apis.py`.
