# OSA market data: Alpaca SIP first, Yahoo as the backup

Since 2026-11-01 (personal: the SIP model's market data from Alpaca SIP, Yahoo as the automatic backup), every
SIP run, validation, session score, core replay and the SIP trader's bars come from
`python/get_market_data/alpaca/provider.py` (`make_provider()`, re-exported by `osa_sip/marketdata.py`).

| What | Before | Now |
|---|---|---|
| Daily bars (`1y 1d`, the bulk prefetch) | Yahoo | Alpaca SIP daily, Yahoo for what Alpaca lacks |
| 5 minute bars with extended hours (`5d 5m`) | Yahoo | Alpaca SIP, one request per 100 symbols |
| A day's bars (validation, session scores, short validation) | Yahoo `history_day` | Alpaca SIP for that day |
| SIP trader bars (live has no Webull quotes) | Yahoo, Finviz hot backup | Alpaca SIP, Yahoo, Finviz hot backup |
| News slot volume (news_slots.py) | already Alpaca SIP first | unchanged |
| Company info, news, calendars, options chains | Yahoo | Yahoo (Alpaca has no fundamentals) |
| Finviz screens (universe, gainers, after-hours) | Finviz | unchanged |

**Same shape as before.** Columns Open / High / Low / Close (float64) and Volume (int64), columns named
`Price`; intraday indexed by the bar start in America/New_York (`Datetime`), daily by the session date
without a timezone (`Date`); prices split and dividend adjusted (Yahoo's auto_adjust = Alpaca
`adjustment=all`); intraday regular hours unless extended hours were asked for, then 4:00-20:00 as Yahoo.
60 minute bars are built from 5 minute bars on Yahoo's grid (on the hour before 9:30 and from 16:00, on the
half hour in between). Periods count like yfinance: `5d` = the last 5 NYSE trading days, `6mo` / `1y` =
calendar time back. Intervals Alpaca has no match for (2m, 90m, weekly, monthly), `max`, and symbols it does
not list (indexes like ^GSPC, futures, FX, foreign listings) go to Yahoo.

**Backup.** A refusal (no keys, HTTP 4xx), a timeout or a network error pauses Alpaca for 300 seconds (the
same pause as the news checks, osa_news/bars.py) and Yahoo answers meanwhile; a symbol Alpaca has no bars for
is asked of Yahoo alone. Each frame carries `attrs['source']` (`alpaca_sip` or `yahoo`) and
`attrs['fallback']` (why Alpaca was passed over); the day trade list's `Bars_Source` column shows it, and every
SIP run logs a `market data:` line with the count per source and reason.

**Kill switch.** `OSA_MARKET_DATA=yahoo` in the environment (or the run's env file) makes `make_provider()`
return the Yahoo provider alone, exactly as before.

**Keys.** `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` from the environment (drsecrets `news`) or
the encrypted secrets database (`automate/osa_keys.sh`, docs/automation/osa_keys.md): sent as request headers, never in a URL, an argv or a log; error
texts are redacted. AlgoTrader Plus allows 10,000 requests a minute; the provider spaces its requests 50 ms
apart and asks for up to 100 symbols at a time.

**What changes in the data.** Alpaca's SIP feed carries the extended hours volume Yahoo does not: on
2026-10-30 Yahoo's bars for the 20 pre-market list stocks had 0 shares in every 4:00-9:30 bar, Alpaca 31.2
million (and 95 more pre-market bars). Daily bars and regular hours closes match Yahoo; Alpaca applies new
splits at once (NUWE's 1:9 reverse split of 10/27 was adjusted on Alpaca, not yet on Yahoo).
Replay: ~/golive_phase2/alpaca_replay (replay_1030.py, replay_1030_summary.txt, pre_1030_bars.csv).
