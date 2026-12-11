# Finviz Elite (subscription)

Finviz data via the authenticated Elite CSV export (`https://elite.finviz.com/export.ashx`). Needs a
Finviz Elite subscription and its auth token (`FINVIZ_AUTH_TOKEN`). Unlike scraping the screener page
(`../finvizfinance`), the export is sanctioned for subscribers and is not served the Cloudflare bot
wall, so it works from any IP.

- `client.py` — reusable client: `export_table(table, auth, ...)` returns a DataFrame; magnitude
  columns (market cap, share counts, average volume) are converted to base units; `parse_number`
  parses Finviz values.
- `get_finvizelite_stock_table.py` — CLI that writes `finvizelite_<table>_stock_table_*.csv`, the
  same shape OSA SIP reads (so SIP uses the Elite export when a token is set).

Views: overview, valuation, financial, ownership, performance, technical.

```bash
FINVIZ_AUTH_TOKEN=xxxx ./get_finvizelite_stock_table.py --tables overview,technical,performance,ownership
```

> The token is a credential: keep it out of source control, argv and logs.
