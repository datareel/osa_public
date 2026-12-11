# new_readers: news reader examples

Small standalone programs, one per news API of the OSA news stack (`python/osa_news`), plus two for the whole
stack and the news database. Each goes through the same API code the news manager, SIP, TAM and FAM use, so it
shows exactly what OSA reads. `get_stock_news_headlines.py` is the original 2022 Finviz headline reader.

Every example takes `--symbols A,B` (market-wide feeds: a filter), `--since HOURS` (default 72), `--limit N`
(headlines per symbol) and `--json`, and prints each headline with its time (US Eastern), rating, publisher and
link. Keys are loaded like the OSA news stack loads them: the encrypted secrets database (`drsecrets.sh`, group
`news`), else the environment; a plaintext key file is refused. A key is never printed.
A source without its key says so and exits 2.

Run the keyed examples with `OSA_DATA` pointing at a scratch folder when testing, so their daily request
budgets (`$OSA_DATA/news/<api>/budget.json`) and `--store` never touch the production data.

| Example | Source | Key | Free tier / limits |
|---|---|---|---|
| `news_example_finviz.py` | Finviz Elite news export (batches of 10) | `FINVIZ_AUTH_TOKEN` (Finviz Elite) | newest 100 headlines a request |
| (yahoo) | Yahoo Finance news was removed 11/20/2026 (no yfinance news); `news_example_yahoo.py` is gone | - | - |
| `news_example_nasdaq.py` | Nasdaq.com news by symbol | none | ~4 s a request |
| `news_example_sec.py` | SEC EDGAR latest filings (8-K, 6-K, S-1, S-3, 424B, SC 13D/G), market wide | `OSA_SEC_USER_AGENT` ("Name you@example.com") | 10 requests a second |
| `news_example_sec_filings.py` | SEC EDGAR filings of each company | `OSA_SEC_USER_AGENT` | 10 requests a second |
| `news_example_wires.py` | PR Newswire, Business Wire, GlobeNewswire, Accesswire RSS, market wide | none | GlobeNewswire 403 from some networks |
| `news_example_halts.py` | Nasdaq Trader trading halts, market wide | none | - |
| `news_example_google.py` | Google News RSS (headline must name the ticker) | none | keep it slow |
| `news_example_alpaca.py` | Alpaca news (Benzinga sourced) | `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` | free data plan |
| `news_example_finnhub.py` | Finnhub company news | `FINNHUB_API_KEY` | 60 a minute |
| `news_example_massive.py` | Massive ticker news (Benzinga with the add-on) | `MASSIVE_API_KEY` | 5 a minute free |
| `news_example_alphavantage.py` | Alpha Vantage news and sentiment (one symbol a request) | `ALPHAVANTAGE_API_KEY` | 25 a day; news may need a premium plan |
| `news_example_marketaux.py` | Marketaux news | `MARKETAUX_API_TOKEN` | 100 a day, 3 articles each |
| `news_example_benzinga.py` | Benzinga news API (direct) | `BENZINGA_API_KEY` | paid |
| `news_example_polygon.py`, `_tiingo.py`, `_webull.py`, `_stocktwits.py` | frameworks only: print what is in place and what is needed | - | - |
| `news_example_all.py` | every usable API at once: merge / dedupe across APIs, ratings (`--apis`, `--store`) | as above | as above |
| `news_example_db.py` | the news database the models read: `news_for`, `summarize`, coverage; `--hot` the hot list | none | read only |

```
./news_example_finnhub.py --symbols XRX,RDDT --limit 5
./news_example_halts.py
./news_example_all.py --symbols XRX --apis finviz,nasdaq,alpaca,finnhub
./news_example_db.py --symbols XRX --since 24
./news_example_db.py --hot
```

`news_example_common.py` is their shared code (paths, arguments, keys, output). Setup and the key sources:
`docs/automation/osa_news_manager.md` and `claude_code_docs/OSA_NEWS.md`.

NOTICE: these programs only read and show news. Nothing here is financial advice.
