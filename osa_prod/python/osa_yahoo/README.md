# osa_yahoo

The C++ trader's and news hot list's Yahoo reads through yfinance (Yahoo refuses plain HTTP clients: 429 without yfinance's browser TLS
and cookie / crumb): the quote summary for the toxicity check, the Yahoo backup of the 5 minute bars and of the news
slots' volumes, the Yahoo predefined screens of the SIP run's --source yahoo (cpp/osa_fetch free_screens.h). One call per child process, one JSON line out. Needs yfinance and pandas only.

| | |
|---|---|
| Status | production code |
| Language | Python: yfinance only |
| Runs from | cpp/bin/osa_trader and cpp/bin/osa_news_hot (`python3 -m osa_yahoo.yahoo_child ...`, PYTHONPATH=python) |
| Development version | osa_public python/osa_news/osa_news bars.yahoo_bars, options.yahoo_contracts, runners.yahoo_bars, facts.yahoo_info, calibrate.yahoo_daily (the news_* commands); osa_public python/osa_sip/osa_sip/yahoo_child.py, tox_flags.yahoo_fundamentals, get_market_data YahooProvider |

## Files

| File | What it is for |
|---|---|
| __init__.py | osa_yahoo: the C++ trader's Yahoo reads through yfinance (the one Python toolkit Yahoo leaves us). |
| ticker_serve.py | osa_yahoo.ticker_serve: the per-ticker raw Yahoo reads of cpp/bin/osa_tam_report (price history, option chains, news, analyst actions, earnings calendar, short interest fields) and cpp/bin/osa_fam_hold (the company profile, split history, balance sheet and income statement); one child for the run, one throttle, retries. |
| yahoo_child.py | osa_yahoo.yahoo_child: the C++ trader's Yahoo reads (cpp/osa_trader/yahoo_child.h), one call per child process ... |
