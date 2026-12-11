# OSA SIP trader

The trader that turns the SIP day trade top 10 into orders: modes, the cycle, entry and exit
rules, risk limits, the goal based risk (AGBRF), the kill switch, the broker API stack and credentials.

The SIP trader is broker neutral. Its broker APIs live in `python/osa_sip/osa_sip/broker/apis/`, one
module each. Every broker that is on trades in parallel with the others (personal, 2026-10-30: "each broker
has one set of flaws with automated trading"), each with its own trading profiles (paper and live trade
settings, so each broker can trade its own SIP trading style), ledgers, kill switches, run lock, API
settings (on/off, rate limits, retries) and trader manager per mode. `--api NAME` picks the broker on
`osa_trader.sh`, `osa_trader_manager.sh` and `osa_sip_manual_trade.py`; without it, WeBull.

| API | Module | State | Profiles, kill switches, locks | Data |
| --- | --- | --- | --- | --- |
| WeBull | `broker/apis/webull.py` | built | `~/osa_data/trading/` (where they always were) | `~/osa_data/trading/webull/<mode>/` |
| Alpaca | `broker/apis/alpaca.py` | built, PAPER only (a dev core's own account; live refused) | `~/osa_data/trading/alpaca/` | `~/osa_data/trading/alpaca/<mode>/` |
| Interactive Brokers | `broker/apis/ibkr.py` | framework | `~/osa_data/trading/ibkr/` | `~/osa_data/trading/ibkr/<mode>/` |
| Schwab | `broker/apis/schwab.py` | built (port of PROD's C++), LIVE only and read-only (no paper account; orders refused) | `~/osa_data/trading/schwab/` | `~/osa_data/trading/schwab/live/` (token/oauth.json, order_map.json, order_specs.json) |
| TradeStation | `broker/apis/tradestation.py` | built (port of PROD's C++), paper = its simulator; live read-only | `~/osa_data/trading/tradestation/` | `~/osa_data/trading/tradestation/<mode>/` (token/oauth.json, order_map.json) |
| Tradier | `broker/apis/tradier.py` | framework | `~/osa_data/trading/tradier/` | `~/osa_data/trading/tradier/<mode>/` |

API settings: `~/osa_data/trading/<api>/api_settings.json` (SIP Trader API Settings window). A broker that
is off takes no new entries (its exits, the flatten and kill still run). A framework (`broker/apis/framework.py`)
is listed everywhere (settings windows, the Broker picker of Trader Flow, Trades, Manual Trades and Regression)
but can't be turned on and refuses to connect until its broker class is written. `trading/KILL` stops every
mode of every broker. The trader page (`report`): WeBull's in `screeners/sip/trader/` as before, each other
broker's in `screeners/sip/trader/<api>/`. WeBull's credentials: `~/.config/osa/webull.env`; the others will use the same pattern.

Schwab and TradeStation log in with OAuth (the same files and rules as osa_prod's C++ brokers): the account
owner runs `automate/osa_broker_login.sh --api schwab --mode live` (once a week: Schwab's refresh token lasts 7
days) or `--api tradestation --mode paper|live` (once), signs in in a browser and pastes back the address it lands
on; `--status` shows the token times. The app keys come only from the secrets database (`osa_keys.sh schwab` /
`tradestation`: SCHWAB_APP_KEY / _APP_SECRET / _ACCOUNT_NUMBER, TRADESTATION_CLIENT_ID / _CLIENT_SECRET /
_<MODE>_ACCOUNT_ID) into the environment; the tokens only to `token/oauth.json` (mode 600, folder 700). The trader
refreshes the access token itself; a missing or expired refresh token is an auth error naming the login.
Shared code: `broker/apis/oauth_http.py`; tests: `tests/test_broker_oauth.py` (a fake transport, byte-equal to
PROD's requests).

Shared broker code (errors, dry run, live rehearsal) is `broker/base.py`. The trader process manager is
`osa_sip/trader_manager.py` (`automate/osa_trader_manager.sh`).

Full documentation (open in a browser): ../html/sip_trader.html
Designs: python/osa_sip/docs/sip_trader_design.md, webull_openapi_notes.md (the Webull API), agbrf_design.md
