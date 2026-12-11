# OSA SIP next-day runner scan (branch sip-nextday-scan, NOT installed)

design rule 2026-11-06: "What clues do we have from yesterday that led to all bounces today? ... We need to be able to
find with a high degree of certainty who the next runners will be." Study: claude_code_docs `OSA_1106_CLUES.md`.

* Code: `python/osa_sip/osa_sip/nextday_scan.py`, CLI `python/osa_sip/osa_sip_nextday_scan.py`, wrapper
  `automate/osa_sip_nextday_scan.sh` (nice 19, Alpaca market data key from `osa_market_keys.sh`), tests
  `python/osa_sip/tests/test_nextday_scan.py` (offline).
* Cron (commented out in `osa_models_prod2.crontab` until the owner sees the hit rates): scan 16:05 (`--phase close`),
  scan 20:00 (`--phase after`), review 20:10.
* Universe: premium list (`var/osa_sip_run_cpp/premium_effective.json`), 3x / 2x long ETFs (`LEVERAGED`), the day's
  top 40 SIP candidates, the Finviz check's tradable gainers / losers, SPY / QQQ / SMH for reference.
* Signals: (a) options on the nearest weekly expiry from OPRA daily bars (OTM call volume vs its 10-day average,
  freshest OTM call strike = today's volume / all earlier volume of the contract, call $ vs put $, put/call vs the
  group median); (b) capitulation (close location, last-30-minute volume share, low in the last 30 minutes,
  synchronized group lows); (c) oversold (RSI2, StochRSI, 3-day move, under the 20-day average / VWAP, 200-day hold,
  strength vs the group); (d) the 16:00-20:00 move and the news tone since 09:30.
* Rules (measured odds shown in the list): R6 washout (3-day <= -15 %, <= -20 % under the 20-day, RSI2 < 10) in a
  crowded group crash (>= 40 % of the group down 1.5 sd); R8 capitulation (z <= -2, close in the bottom 10 %,
  2x volume) with the low in the last 30 minutes on >= 15 % of the day's volume; R5 washout alone; R1 capitulation
  alone. Without a rule a row is `watch` only (a daily top 5 without a rule replays as a coin flip). Bad news on
  the name never makes a setup.
* Output: `screeners/sip/nextday/nextday_watchlist.csv|json` (+ `archive/`), learning records
  `screeners/sip/validation/nextday/learning.jsonl` (`nextday_pick`, then `nextday_outcome` from the review),
  `summary.json` (hit rates per rule and signal), optional `odds.json` (`replay --write-odds`).
* Levels: entry_close (buy the close / after hours), entry_flush (min of the after-hours low and close - 0.5 ATR),
  entry_reclaim (above the after-hours high), stop (day low / flush - 0.25 ATR), target_1 (+0.75 ATR),
  target_2 (the crash day's open or +1.5 ATR).
* Replay: `osa_sip_nextday_scan.py replay --start D --end D [--options] [--symbols ...]` (daily bars only: the
  intraday, after-hours and news signals are not stored that far back and never fire in a replay).

NOTICE: rules based estimate from past bars; not financial advice. No trading on it.
