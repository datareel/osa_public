# OSA market data

Every market-data source OSA uses, one subpackage per underlying API, so it is clear at a glance
which need a paid subscription and which are free (and which free ones are unreliable and should be
treated as a last resort).

| Folder | API / package | Access | Reliability | Used by |
|---|---|---|---|---|
| **`finvizelite/`** | Finviz Elite CSV export (`export.ashx`, auth token) | **Subscription** | Good — authenticated, not rate limited, not behind the Cloudflare bot wall | OSA SIP candidate list, OSA FAM fundamentals |
| **`yfinance/`** | Yahoo Finance via the `yfinance` package | Free | Unreliable — unofficial scraper, rate limited, can be IP blocked, no notice on changes | OSA TAM, OSA FAM, OSA SIP (price history, options, profile) |
| `finvizfinance/` | Finviz via the `finvizfinance` package | Free | **Quarantine** — scrapes the screener page, which Finviz now serves behind a Cloudflare bot wall; often returns no data | OSA SIP fallback only |
| `finviz/` | Finviz via the old `finviz` package | Free | **Quarantine / deprecated** — the package is unmaintained | legacy top-10 lists |
| `alphavantage/` | Alpha Vantage REST API | Free tier + subscription | Scaffold — not wired in yet | (future) |

Reference data that is not an API lives alongside: `filters/` (saved Finviz filter definitions) and
`tables/` (the column lists of each Finviz view).

## Which to use

- **Fundamentals and the stock universe:** prefer **`finvizelite`** (subscription). It is the
  reliable path and the one SIP and FAM use when a token is set.
- **Price history, options and the company profile:** **`yfinance`** is the only source wired in.
  It is free but unreliable; everything downstream tolerates a failed or thin response, and FAM
  falls back to Finviz Elite for fundamentals when Yahoo is thin.
- The two **quarantined** Finviz packages (`finvizfinance`, `finviz`) are kept only as free
  fallbacks and for the legacy scripts. Do not build new features on them.

## Paid / free data feeds and the market reader (as osa_prod, 11/20)

`market_reader.py` is the Python twin of osa_prod's `cpp/osa_fetch/data_feeds.h` and
`cpp/osa_trader/yahoo_child.h`. The switch is the first word of `$OSA_DATA/flags/data_feeds`
(`paid` or `free`; missing or another word: paid; `OSA_DATA_FEEDS=paid|free` overrides it):

| Mode | Bars (`alpaca/provider.py` make_provider) | Backup chain |
|---|---|---|
| paid | Alpaca SIP | the market reader (`alpaca_reader.py`: Alpaca + Finviz Elite), then yfinance |
| free | yfinance | the market reader on Alpaca's free IEX feed, then Alpaca IEX in this process |

The market reader is Python (`alpaca_reader.py`, run in this process by `market_reader.run_reader`):
the twin of osa_prod's C++ `osa_market_reader`, with the same modes and answers. It is checked
against osa_prod's recorded answers and, when osa_prod is built, its binary
(`python/osa_sip/tests/test_market_reader_py.py`). `OSA_MARKET_READER=off` turns the reader off
(every call goes to yfinance). The reader gets 40 % of the
time when yfinance follows; a reader time-out puts yfinance first for 5 minutes
(`<var>/osa_market_reader/reader_failing`). The SIP level map asks `news_options` the same way, and
the validation's day bars refuse non-ticker symbols, skip null / NaN bars and give each symbol one
60 s budget. `OSA_YAHOO_CHILD_SOURCE=reader|yfinance` forces one source (tests).

## The ticker reader (TAM / FAM per-ticker reads, as osa_prod, 11/23)

`osa_ticker_reader.py` is the Python port of osa_prod's C++ `cpp/osa_ticker_reader`: the TAM detailed
report's and the FAM fundamentals' per-ticker reads (history, options, chain, news, upgrades, calendar,
info, profile, splits, balance, income) from Alpaca (SIP bars, option contracts + OPRA snapshots, news,
corporate actions), Finviz Elite (one export row) and SEC EDGAR (companyfacts), with the same requests
and the same answers (osa_prod's `cpp/osa_ticker_reader/README.md` has the op table). `ticker_reader.py`
(the twin of osa_prod's `cpp/osa_hold/yahoo_serve.h`) runs it in process in the C++ reader's place,
ordered by the same data feeds switch:

| Mode | First | Backup |
|---|---|---|
| paid | `osa_ticker_reader.py` (Alpaca / Finviz Elite / SEC EDGAR) | yfinance, every op (and the score keys the first answer lacks) |
| free | yfinance | `osa_ticker_reader.py` free: balance / income (SEC EDGAR) only |

**Opt-in:** only with `OSA_TICKER_READER=on` (as `OSA_MARKET_READER=on`); by default TAM and FAM stay on
yfinance only, so a development process never starts paid downloads (osa_prod is the primary download).
Any other value of `OSA_TICKER_READER` is still osa_prod's binary path for a parity run
(`OSA_YAHOO_SOURCE=cpp`). Keys from the environment only (`APCA_API_KEY_ID` / `APCA_API_SECRET_KEY`,
`FINVIZ_AUTH_TOKEN`, `OSA_SEC_USER_AGENT`). Checked against osa_prod's recorded HTTP bodies
(`automate/tests/ticker_reader`, replayed with `OSA_TICKER_READER_HTTP_REPLAY`) and synthetic ones, and
line for line against osa_prod's built binary on the same replays
(`python/osa_sip/tests/test_ticker_reader_py.py`; no network). `python3 -m get_market_data.osa_ticker_reader
[--feed paid|free]` speaks the binary's JSON-lines protocol on stdio.

## The Finviz Elite token

The Elite token is a credential. Set it in the environment, never in source control:

```bash
umask 077; echo "export FINVIZ_AUTH_TOKEN='your_token'" > ~/.finviz_auth; chmod 600 ~/.finviz_auth
source ~/.finviz_auth
```

- `finvizelite/get_finvizelite_stock_table.py` and the OSA scripts read `FINVIZ_AUTH_TOKEN`.
- OSA SIP: `osa_sip_analyzer.py --source finviz` (or `auto`) uses the Elite export when the token is set.
- OSA FAM: `osa_fam_analyzer.py` and `osa_fam_long_holds.py` make Finviz Elite the primary fundamentals source
  when `FINVIZ_AUTH_TOKEN` is set (there is no token option: keys come from the environment only).

The token is always passed through the environment, not the command line, so it does not show up in
`ps` or in logs.

> NOTICE: Output is a rules based estimate from public and subscription market data. It is not
> financial advice.
