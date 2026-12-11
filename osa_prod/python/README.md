# python

The Yahoo readers: Python only where the vendor library exists only in Python (yfinance). The C++ programs start
them as child processes and speaks JSON lines to them; nothing here runs on its own schedule.

| | |
|---|---|
| Status | production code |
| Language | Python (yfinance only: Yahoo refuses plain HTTP clients; Webull and every broker are C++) |
| Runs from | cpp/bin/osa_trader (PYTHONPATH=python) |

## Directories

| Directory | What it is for |
|---|---|
| osa_yahoo/ | the Yahoo reads through yfinance: quote summary, bars backup, news slot volumes, the TAM reports' and FAM fundamentals' raw reads (ticker_serve.py) (it has its own README.md) |
