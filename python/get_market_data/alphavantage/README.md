# Alpha Vantage (scaffold)

Alpha Vantage REST API — free tier (rate limited) and paid plans. **Not implemented yet.**

Intended role: a reliable **historical OHLC price** source (daily/intraday bars) to reduce OSA's
dependence on the free, unreliable yfinance for price history. It would implement the same provider
interface as `get_market_data/yfinance/provider.py` (`history`, `history_day`, `ticker`).

- API key: `ALPHAVANTAGE_API_KEY` in the environment.
- Docs: https://www.alphavantage.co/documentation/
- Watch the rate limits (free keys are ~25 requests/day, 5/minute).
