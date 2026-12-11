# read_finviz_stocks_list

Reads Finviz screener tables and prints them as a listing, a CSV table or an HTML table, sorted,
filtered or as top / bottom lists. Version 3 reads every Finviz table, not just Overview:

| Table | Columns (keys) |
|---|---|
| overview | company, sector, industry, country, market_cap, pe, price, change, volume |
| valuation | market_cap, pe, fwd_pe, peg, ps, pb, pc, pfcf, eps_this_y, eps_next_y, eps_past_5y, eps_next_5y, sales_past_5y, price, change, volume |
| financial | market_cap, dividend, roa, roe, roi, curr_r, quick_r, lt_debt_eq, debt_eq, gross_m, oper_m, profit_m, earnings, price, change, volume |
| ownership | market_cap, outstanding, float, insider_own, insider_trans, inst_own, inst_trans, short_float, short_ratio, avg_volume, price, change, volume |
| performance | perf_week, perf_month, perf_quart, perf_half, perf_year, perf_ytd, volatility_w, volatility_m, recom, avg_volume, rel_volume, price, change, volume |
| technical | beta, atr, sma20, sma50, sma200, high_52w, low_52w, rsi, price, change, change_open, gap, volume |

## Input formats

The parser goes by the header row. Each column is matched by its Finviz screener name
(`Perf Week`, `Insider Own`) or its Elite export name (`Performance (Week)`, `Insider Ownership`),
so the column order does not matter and unknown columns are kept as they are.

| `--source` | Written by | Units |
|---|---|---|
| `finvizfinance` | `python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py` | pandas index column first, base units, percents as fractions (`-0.0162` = -1.62%) |
| `elite` | `python/get_market_data/finvizelite/get_finvizelite_stock_table.py` | `Ticker` column first, base units, `5.88%` |
| `elite_export` | a raw `https://elite.finviz.com/export.ashx` download | `No.` column first, Market Cap and share counts in millions, Average Volume in thousands |
| `finviz` | the old free Finviz CSV | `9.18B`, `"7,373,563"` |

`--source=auto` (the default) picks the format from the header and the file name. A value with a
`%` or a `K/M/B/T` suffix is always read as written. The table type is detected from its columns;
`--table` names the type you expect and warns about missing columns.

## Examples

```bash
# Latest technical table (newest finvizelite_ or finvizfinance_ file in $OSAproc/stock_market_data)
read_finviz_stocks_list --table=technical --latest --sortby=rsi --descending

# Overview, technical and ownership joined by ticker, as CSV in base units
read_finviz_stocks_list --table=overview,technical,ownership --latest --csv \
    --columns=company,price,change,rsi,short_float,float

# Every table, oversold names with a high short float
read_finviz_stocks_list --table=all --latest --max=rsi:30 --min=short_float:15% \
    --columns=company,price,rsi,short_float,perf_month

# Top 10 gainers and losers (the old screener reports), HTML with quote links
read_finviz_stocks_list --top10 --html --html_title="OSA" --quote_link finvizelite_overview_stock_table_*.csv

# Top 20 highest and lowest relative volume
read_finviz_stocks_list --table=performance --latest --top=20 --top_by=rel_volume

# What was read
read_finviz_stocks_list --list_columns some_table.csv
```

`--sortby`, `--top_by`, `--columns`, `--min` and `--max` take column keys (above; `cap` still works
for market_cap). Limits take `15`, `10%`, `5M` or `2.5B`. Missing values print as `-`, sort last,
and fail a `--min` / `--max` filter. `--help` lists every switch.

Changes from version 2: missing Market Cap and P/E print `-` instead of `0` / `0.00`; `--top10`
applies `--lower_price`, `--upper_volume` and `--change` (they were ignored); `--change=0` lists
the unchanged stocks (it listed the falling ones); HTML text is escaped and the Country header is
spelled right; short numbers no longer drop zeros (10M printed as `1M`, a 10B market cap as `1B`);
any number of columns per line (the old reader cut lines at 8 KB and needed exactly 11 fields).

## Build and test

```bash
cd cpp
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j                     # writes cpp/bin/read_finviz_stocks_list
read_finviz_stocks_list/examples/run_tests.sh   # every table from every source must read the same values
```
