# OSA SIP

OSA SIP (Open Stock Analysis Stocks In Play Model) by Datareel Software Development.

It finds the stocks traders are watching today and writes a **day trade top 10** with buy, stop and sell
levels, plus a **top 10 long** and a **top 10 short** list. It
replaces the 2022 top 10 screener (`automate/top10_screener.sh` with `cpp/read_finviz_stocks_list`), which only
read the Finviz overview table and ranked by price change.

1. **Candidate list.** The Finviz screener tables are joined by ticker, for US stocks with an average volume over
   2M:
   - **overview:** company, sector, industry, price, change, volume
   - **technical:** gap, ATR, RSI, distance from SMA 20 / 50 / 200 and the 52 week high / low
   - **performance:** relative volume, average volume
   - **ownership:** float, short float, short ratio

   **Movers screen (on by default).** A stock that only runs *today* (a pre-market gapper or news
   runner) often has a 20-day average volume under the 2M floor, so it would never reach the list. A
   second Finviz pass with a lower average-volume floor (`--movers-avg-volume`, default `Over 300K`)
   plus a relative-volume bar (`--movers-min-rel-volume`, default 1.5x) pulls today's active names and
   unions them into the universe; those movers are exempt from the main average-volume floor in the
   pre-screen but still obey a price floor (`--movers-min-price`, default $1 — lower it to reach sub-$1
   runners). Turn it off with `--no-movers`.

   A mover that reaches the universe still has to earn its place on the curated **day trade top 10**.
   That list measures each candidate's intraday move from 5 minute bars, but those bars are fetched
   only for the best stocks by a *first score* computed **before** the bars — which cannot see a
   pre-market or after-hours move, so a fresh gapper used to be cut before its move was ever measured.
   The model now also fetches bars for the most active movers by relative volume
   (`--daytrade-mover-bars`, default 10), so a strong mover competes in the scored top 10 ("blended"
   view). Before the open a pre-market runner has almost no volume yet, so relative volume cannot find
   it: the run therefore also analyzes the biggest gainers from the gainers screen below
   (`--daytrade-gainers`, default 20; 10 until 2026-11-05) and gives them bars, and in the extended hours (before 9:30 and
   after 4:00 PM ET) it holds up to `--daytrade-gainer-slots` (default 5, 0 = off) spots on the list
   for the session's BIGGEST pre-market / after-hours gainers, ranked by that move (so yesterday's
   names ticking up 2-3% do not use them up), and shows them with a "Top pre-market gainer" badge.
   The Pre-market / After-hours tabs (the session lists) hold the same kind of spots for the session's
   biggest gainers (`--session-gainer-slots`, default -1 = the same as `--daytrade-gainer-slots`): gainers
   screen stocks (their volume floors passed) up at least `--session-gainer-min-move` (20%) in the session,
   with the list's rules (a plan, the price floors, the 3x ETF rule, no fresh down news, the technical gate).
   Regular hours stay purely score-ranked. Separately, the biggest **gainers** are written to a
   **dedicated list** per session phase,
   ranked by percent change (`--movers-top`, default 25; `--movers-min-change`, default 2%). During
   the extended hours the data provider's change is the live-session move, so the pre-market list
   shows this morning's gap-ups and the after-hours list shows the post-close runners; see the output
   files below.

   **Gainers screen (on by default).** The gainers lists come from a dedicated Finviz Elite pass that
   screens the *whole market* for the session's gainers — up at least `--movers-min-change` (2%), above
   a low average-volume floor (`--gainers-avg-volume`, default `Over 100K`) and a price floor
   (`--gainers-min-price`, default $1), sorted by change (biggest first). Screening the market directly
   (rather than ranking the main universe) means an extended-hours runner that never passed the
   regular-session volume screens still appears. Turn it off with `--no-gainers`, and the lists fall
   back to ranking the pre-screened universe by change.

   Finviz blocks large downloads, so the tables come from
   `python/get_market_data/finvizfinance/get_finvizfinance_stock_table.py`. SIP runs it once for every table without
   a fresh download (`--tables overview,technical,performance,ownership`). The script:
   - asks for one exchange at a time (NASDAQ, NYSE, AMEX), with a pause between requests
   - retries a blocked request after a longer wait each time (60s, 120s, 240s by default)
   - only writes a table when every exchange downloaded

   A table downloaded in the last 4 hours is reused, including tables written for
   `automate/download_finvizfinance_table.sh` (same file names, in `~/osa_data/proc/stock_market_data`). A table that
   could not be downloaded is left out, and SIP uses the others.

   **Finviz now puts its screener behind a Cloudflare bot wall**, so scraping it can fail even from a normal
   workstation IP (the symptom is "no table returned" for every table). Pick a candidate source with `--source`:

   | `--source` | What it uses |
   |---|---|
   | `auto` (default) | Finviz, then Nasdaq, then Yahoo — the first that works |
   | `finviz` | Finviz only. With a **Finviz Elite** token it uses the authenticated CSV export (see below), which gets past Cloudflare; without one it scrapes |
   | `nasdaq` | The **free Nasdaq stock screener** API: price, change, volume and market cap for every US stock. No subscription |
   | `yahoo` | Yahoo's most active, day gainers, day losers and small cap gainers lists |
   | `seed` | A fixed **watch-list file** (`--seed-file`, default `watchlists/sip_seed.txt`); every ticker is analyzed, no screener |
   | `none` | Only the tickers given on the command line |

   **Finviz Elite:** with a subscription, set `FINVIZ_AUTH_TOKEN` (environment only: `. automate/osa_keys.sh finviz`) and the four tables
   are downloaded from the authenticated Elite CSV export
   (`python/get_market_data/finvizelite/`) instead of being scraped, which gets past the Cloudflare bot wall. The
   Elite export uses the full column names and scaled magnitudes; SIP maps them to the same fields, so the scoring
   is unchanged. This is the most robust source. The token is passed to the downloader through the environment, not
   the command line.

   **Nasdaq** and **seed** don't carry the Finviz-only columns (gap, ATR, RSI, float, short interest) at the candidate
   stage, but the full per-stock analysis works those out from each stock's price history anyway, so the final day
   trade scoring is the same; only the coarse pre-screen ranking is simpler.

   Options: `--finviz-script`, `--finviz-sleep`, `--finviz-retries`, `--finviz-retry-wait`, `--finviz-timeout`,
   `--seed-file`.
2. **Pre-screen.** ETFs, stocks under $1 and stocks averaging under 1M shares a day are dropped. The rest are
   ranked by relative volume, change, gap and ATR %, and the 50 most active get the full analysis. Tickers you give
   on the command line are always analyzed.
3. **Full analysis.** Each analyzed stock costs three data requests: one year of daily bars, its profile and its
   news. It is then scored as below.

### SIP score (0-100)

| Part | Points | Full points for |
|---|---|---|
| Relative volume | 25 | today's volume 4x its 20 day average or more |
| Move | 15 | change or opening gap of 10% or more |
| Range | 10 | ATR 14 of 6% of the price or more |
| Catalyst | 10 | tagged news (earnings, FDA, M&A...) in the last 3 days |
| Parabolic SAR | 10 | SAR on the right side, flipped in the last 5 days |
| MACD | 10 | MACD on the right side of its signal, crossed in the last 5 days |
| Trend strength | 8 | ADX 14 of 25 or more, with +DI / -DI agreeing |
| Breakout | 8 | close beyond the prior 20 day high (long) or low (short) |
| Squeeze | 4 | short interest 20% of float or more, or a float under 20M shares |

**Direction** comes from seven votes: SAR, MACD, EMA 9 vs 20, close vs VWAP, RSI vs 50, +DI vs -DI and today's
change. It is **Bullish** at +2 or more and **Bearish** at -2 or less.

**Actions:**
- A bullish stock scoring 50 or more is **LONG WATCH**. A bearish one is **SHORT WATCH**.
- Other stocks scoring 30 or more fill up the top lists after those.
- Entry is a break of today's high (long) or low (short).
- The stop is the Parabolic SAR when it is within 1.5 ATR, else 1.5 ATR.
- Targets are 1 and 2 times that risk.
- A stock with RSI over 80 (long) or under 20 (short) is flagged "extended, chasing risk".

> Not financial advice. Output is a rules based estimate from public market data.

### Day trade top 10

A second list for day trading, shown first on the report. It holds the stocks most likely to be the next session's
**pre-market**, **market hours** or **after hours** gainers, each with a plan to buy low and sell high the same day.
The plan is for today when SIP runs before 4 PM on a weekday, else for the next weekday. It doesn't know market
holidays.

**Where the levels come from:**
- **Reference price:** the latest pre-market price, else the latest after hours price, else the last close.
- **Behavior on busy days:** each stock's dips and run-ups from the open over its recent busy days (volume 1.5x
  its 20 day average or more; every day of the last 60 when there are too few).
- **Extended hours data:** the best 25 stocks get one extra download of 5 minute bars with pre-market and after
  hours, which gives their after hours and pre-market moves.

| Level | Price | Meaning |
|---|---|---|
| Start position | reference x (1 - 40th percentile dip) | the usual first dip after the open: where you buy |
| Add (cost remediation) | reference x (1 - 75th percentile dip) | a deeper dip to add a chunk into (see below) |
| Stop / exit | reference x (1 - 90th percentile dip), at least 0.25 ATR below the add price | get out, no exceptions |
| Target 1 to 3 | reference x (1 + 50th / 70th / 85th percentile run-up) | sell a quarter at each as the uptrend runs |
| Peak (Target 4) | reference x (1 + 95th percentile run-up) | where the run usually stops: sell the rest |

**After Target 2:** move the stop up to your blended cost.

**Entry style &ndash; not averaging down.** A day trader never averages down a full position on a high-risk play;
it ends in a much wider loss far more often than not. The model balances the two disciplined ways to work a dip and
picks one per stock:

- **Full size** &ndash; high-conviction bounce (clean setup, low collapse risk, not fighting the daily trend): take
  the whole planned size at the start price in one entry. If it loses the stop, exit in full and only re-enter lower
  on a *fresh* bounce. You forgo the cheapest shares but are all-in when the expected bounce comes.
- **Scale in** &ndash; uncertain bounce, or price still trending down: buy a small first piece, then add fixed chunks
  down to the add price, total capped, the stop on the whole position. Chunking a small size down lowers (remediates)
  your cost per share for a higher return if the bounce comes, and caps the loss if the trade falls apart.

The live trend cycle upgrades to Full size when a bounce is actually detected and holds off ("Hold off") when the
sell-off looks exhausted.

**Exit:** be out by 3:55 PM, or 7:55 PM for an after hours trade. If it opens far from the reference price, shift
every level by the same percentage.

**Day trade score (0-100), long trades only:**

| Part | Points | Full points for |
|---|---|---|
| Expected move | 25 | a 70th percentile run-up of 12% or more |
| Volume | 15 | relative volume 5x or more |
| Catalyst | 15 | tagged news; earnings in the next session adds 10 |
| Momentum | 15 | an after hours or pre-market move of 5% or more; else a close near the day high |
| Setup | 10 | the SIP long setup (SAR, MACD, trend, breakout) |
| Squeeze | 10 | float under 20M shares, short interest 15% of float or more |
| Price | 10 | $1 to $10 (bigger % moves, more shares) |

**Collapse warnings** are shown in red on the card. The technical ones lower the score; the toxicity one is a
note only:

| Warning | Kind | Points off |
|---|---|---|
| overbought (RSI 85 or more) | technical | 8 |
| a gap bigger than two average days (gap-and-fade risk) | technical | 8 |
| fading after hours after an up day | technical | 15 |
| a bearish daily trend | technical | 10 |
| offering or dilution news | toxicity | 0 (`DT_Tox_Penalty` shows the 15 it was) |

Two or more warnings, or 15 points (technical + toxicity), make the collapse risk **High**.

**Toxicity is a note, not a score (design rule 2026-11-05: "The toxic rule is for holding more than one day", "Not for
trading decisions", "Most all the runners are going to be toxic").** Toxicity flags never lower a day trade or
session score, change a rank or keep a stock off the day, pre-market or after-hours list: the offering / dilution
warning, `DT_Tox_Penalty`, `Collapse_Risk` and the `Toxicity` / `Toxicity_Reasons` columns stay on the rows and
cards as information. The overnight / holding rules (toxicity_day_only, the hard flags, China small cap, the
post-spike lock) belong to the SIP trader. Roll back without a code change in the core's params file
(`osa_core_engine.sh params main --set FILE`, read at the start of every SIP run, Python and C++ alike):

    {"sip": {"toxicity_scoring": "penalty"}}     # the old rule: dt_dilution_penalty (15) off the score
    {"sip": {"toxicity_scoring": "info"}}        # the default: notes only

**Session labels:**
- **Pre-market:** a 2% or bigger extended hours move, or earnings before the open or after yesterday's close.
- **After hours:** earnings after the close.
- **Market hours:** the rest, and strong long setups.

These are rules based estimates from each stock's past behavior, not predictions; not financial advice.

### Pre-market, day and after-hours lists

Each session trades differently, so each run also writes the list for the session it runs in
(`daytrade.session_list`), next to the blended list above:

| Session | Ranked by | Levels and times from |
|---|---|---|
| Pre-market (4:00-9:30) | Session score: half the day trade score + the pre-market move (up to 35, 20% or more full) + earnings before the open / after yesterday's close (10) | the stock's own pre-market bars: buy at its usual dip from the session's first trade, targets 0.5 / 1 / 1.5 / 2 times its usual swing from the low to the high after it, stop 0.6 swing (at least 1.5%) under the buy; its usual low (buy) and following high (sell) times |
| Day (9:30-16:00) | the day trade score (the blended list) | the regular session, as above |
| After hours (16:00-20:00) | half the day trade score + the after-hours move + earnings after the close | the stock's own after-hours bars, as for the pre-market |

**ETF spots (11/05 SOXS +36 % in a semis crash, never on the Day list):** the Day list and the session lists hold up to `sip.etf_spots` (2) spots for the run's allowed 3x ETFs (the nightly `etf_effective.json` list, plus the allowlist, minus the denylist) up at least `sip.etf_spot_min_change` (5 %: about half a day's range of the effective list, whose ATR is 9-15 % and intraday range 8-12 %) this session (the pre-market / after-hours move, the day's change in regular hours), biggest move first, long only (the leg that is up). They fill after the gainer, news and pick spots: an open spot, else the place of the lowest scored pick that holds no spot and moved less than the ETF. `Etf_Slot` (internal, not in the public files). `sip.etf_spots: 0` = the old lists.

**Premium list and premium spots (design rule 11/05: "if the runners are not making the chart look at premium stocks", "4 and 5 dollar swings"):** a nightly job (`automate/osa_sip_premium_list.sh`, cron 20:35 weekdays, `python -m osa_sip.premium_policy refresh`) checks the seed list (`sip.premium_seed`: PLTR ALAB NVDA AMD AVGO TSLA META MU SMCI ARM COIN MSTR) and every stock of the newest run's universe on its daily bars: close at least `sip.premium_min_price` ($20), the 14 day ATR at least `sip.premium_min_atr_usd` ($4), the 20 day average dollar volume at least `sip.premium_min_dollar_volume` ($500M: a $200k position is under 0.05 % of a day and under 1 % of a 5 minute bar, so it fills at the quote and a VWAP reclaim is real buying; 5x the 3x ETF floor), market cap at least `sip.premium_min_market_cap` ($2B); the passing seeds first, then the others by ATR %, up to `sip.premium_max` (20) -> `$OSA_DATA/var/osa_sip_run_cpp/premium_effective.json`. A run reads it (missing or older than `sip.premium_max_age_hours` = the seed list), adds the names to its tickers, and a row passing the same numbers on its own analysis is premium too (`sip.premium_from_universe`). The Day and session lists hold up to `sip.premium_spots` (3) of them after the gainer, news, pick and ETF spots, the ETF spots' rule (an open spot, or the lowest scored pick holding no spot that moved less), ranked by the list score + `sip.premium_range_points` (5) a dollar from entry to Target 1 (up to `sip.premium_range_cap_usd`, $5). Long only: a premium stock down this session needs `sip.premium_vwap_closes` (2) finished 5 minute closes above the session VWAP, rising lows over those bars and the reclaim bar on more volume than the bar before (11/05 11:25: SOXL, ALAB and PLTR tagged VWAP and were rejected). `Premium_Slot` is internal (not in the public files) **Reserved premium spots (design rule 11/06: AMD +12.7 %, MU +8.9 %, NVDA +6.3 % read as SHORT WATCH after the 11/05 crash and never listed):** the Day and Pre-market lists reserve up to `sip.premium_spots_reserved` (2) of the premium spots. Every premium row of the list with a plan and no fresh down news takes the premium long check (`daytrade.premium_long`) in place of the technical gate and its daily trend vote: up this session, the VWAP reclaim above (`sip.premium_vwap_closes` closes over VWAP, the reclaim bar on rising volume, higher lows over the last 3 bars) and at least `sip.premium_min_room_usd` ($4) from the entry to Target 1. Its plan: the day list's plan code on the last finished close (a session list keeps its session targets), the entry at the VWAP (the plan's dip entry when higher, never over the last close), the stop under the last higher low by `sip.premium_stop_atr` (0.5) x the 5 minute bars' average range or `sip.premium_stop_daily_atr` (0.25) x the daily ATR, the wider, and moved 7 cents under a whole or half dollar it would sit on. The reserved spots take an open spot or the lowest scored pick that holds no spot, whatever it moved; gainer, news, pick, ETF and premium spots are never displaced; past them (up to `sip.premium_spots` in all) the old rule. `sip.premium_spots_reserved` 0 is the old rule (the rollback); the after-hours list keeps the old rule.

**Price tiers (design rule 11/05: "price tiers all sessions"):** on every list a stock whose price (Reference_Price) is over `sip.price_tier_max` ($10; 0 = off) is listed only when premium, or through an exempt spot (design rule 11/05, option 1: `sip.price_tier_exempt` "gainer,news,etf,pick", narrow it to tier those spots too): the gainer, news, 3x ETF and hot pick spots still list a stock over $10, and in every session a gainers screen row (Gainer_Change), an up news hot pick or a hot pick passes the tier on the whole list (11/05 AEHL at $11.66 at 9:35, +51 % after); every other row over $10 must be premium; $10 and under keep the runner rules. `sip.price_tier_sessions`: `all` (default) or `pre` (the pre-market lists only).

**Provisional bar (11/05 LABT):** before the open, and at 9:30 while the daily bars still end yesterday, each stock of the day trade pool is scored again (`pipeline.reanalyze`: change, RVOL, RSI, direction, setup, levels) on today's bar so far, built from its 5 minute bars with extended hours (open = today's first bar, high / low / close / volume through the latest bar). LABT at 8:30 was scored on yesterday's bar (change -1.85 %, RVOL 0.18, RSI 17, score 36) while it was up 70 %. `sip.provisional_bar: false` turns it off.

The 9:30 run (no regular 5 minute bar complete yet) keeps the pre-market gainer spots on the Day list, ranked by the move to the open, so a pre-market runner never drops off at the open (11/05 LABT); the params file's `sip.open_gainer_carry: false` turns that off.

Only stocks that traded in the session today qualify. With fewer than 3 days of extended trading the levels fall back
to half the daily dip and run-up. `Day_Trade_Score` of a session row is its `Session_Score` (the daily score is in
`Day_Score`), and `Session_Day` is today, also after hours. `--no-session-lists` turns them off and
`--session-min-score` (30) sets the floor. The SIP trader trades the current session's list when extended hours
are on.

### Day trade only

SIP is now for **day trading** (with a possible hold of a day or two): get in and out fast and keep the account in
cash. The day trade top 10 is the list to trade. The old top-10 long and short swing lists are off by default;
`--show-swing-lists` brings them back.

### Validation and the confidence model

**Validate a past day** replays the pre-open day trade list for that day (the last run at or before 9:30 AM ET,
so intraday reruns never add hindsight) against the day's own 5 minute bars,
trading a fixed 1000 shares per pick to the plan: buy half at the start price and half at the cost-remediation add,
sell a quarter at each target, move the stop to break-even after Target 2, and close the rest at the bell. It is
pessimistic within a bar (a bar that touches both the stop and a target counts as the stop) and uses no fees or
slippage.

```bash
./osa_sip_analyzer.py --validate              # the most recent weekday
./osa_sip_analyzer.py --validate 2026-10-16   # a specific day
./osa_sip_analyzer.py --validate --shares 500
../../automate/osa_sip_validate.sh            # previous day + confidence + upload, for cron (morning)
```

Each pick's result (Win, Loss, Loss (stopped), Breakeven or No entry), its net % and net $, and **why** are written
to `validation/sip_validation_<day>.csv` and a report, and every pick is appended to the **learning database**
`validation/learning.jsonl` with the features the model used.

**The confidence model** (`--confidence`, and automatically after a validation) reads the learning database and
reports:
- the **confidence level** (0-100) from the win rate, the number of results and the expectancy (held back while
  there are fewer than 20 results);
- **score calibration** - whether a higher day trade score really won more often;
- **patterns learned** - win rate by collapse risk, by whether there was a warning, by session, and by earnings;
- **plans** - plain statements of what the win rates suggest changing to grow gains and cut losses.

It is rules based and explainable: every number comes from the recorded results. Nothing here is a prediction or
financial advice.

## Install and run

```bash
cd python/osa_sip
pip3 install -r requirements.txt

./osa_sip_analyzer.py                         # auto: Finviz, then Nasdaq, then Yahoo
./osa_sip_analyzer.py --source nasdaq         # free Nasdaq screener (no Finviz needed)
FINVIZ_AUTH_TOKEN=xxxx ./osa_sip_analyzer.py --source finviz   # Finviz Elite CSV export
./osa_sip_analyzer.py --source seed --seed-file my_watchlist.txt   # a fixed watch list
./osa_sip_analyzer.py --source yahoo          # Yahoo lists only
./osa_sip_analyzer.py --source none AMC GME   # only these tickers
./osa_sip_analyzer.py --candidates 80 --min-score 55 --finviz-avg-volume "Over 1M"
../../automate/osa_sip_screener.sh            # the worker: run, update time, upload
../../automate/run_osa_sip_model.sh           # cron entry; run several times a day for intraday picks
../../automate/osa_sip_manager.sh             # the SIP process manager: starts the runs (instead of cron)
```

### Intraday runs

With Finviz Elite (not rate limited), run `automate/run_osa_sip_model.sh` several times a day to
refresh the day trade top 10 for each market phase. The model is time-aware: it plans for **today**
when it runs before 4:00 PM ET (pre-market and regular-hours runs) and for the **next trading day**
after 4:00 PM (after-hours runs, i.e. tomorrow's picks), using the current quotes for the reference
price. Each run fetches a fresh Finviz snapshot and refreshes the website; the archive and the
learning database keep the history. See the crontab in `automate/run_osa_sip_model.sh` for a full
pre-market / regular-hours / after-hours schedule. Validation always replays the **pre-open** list
for a day (the last run at or before 9:30 AM ET), so the learning database never scores a list made
after the day was already under way.

In production the runs are started by the **SIP process manager** (`automate/osa_sip_manager.sh`)
instead of cron: one run at a time, a run starting exactly at the 9:30 open and the 16:00 close, a
pre-open run timed to finish at 9:29:30 (the list validation replays), and a full / fast / slim
profile per run chosen from the learned run times. See `docs/automation/osa_sip_manager.md`.
`automate/osa_sip_process_check.sh` checks a day's SIP processing against that schedule (anchor and
cadence runs, run logs against the profile options, validate, archiving, log rotation) and writes a
colored report, CSV and PNG to `~/osa_data/proc/admin/osa_process_checking/sip`. See
`docs/automation/osa_sip_process_check.md`.

**Data requests** (`osa_sip/datacache.py`). Yahoo requests are spaced `--request-delay` (2 s) apart, so a
run used to spend ~5 minutes waiting (3 requests per stock). Now the daily bars of every analyzed stock and
the 5 minute bars of the day trade pool come in bulk (40 symbols a request; a symbol the bulk answer misses
is fetched on its own, `--download-workers` 2 at a time, still spaced), ticker info is cached for the day
and news for 15 minutes in `$OSA_DATA/proc/osa_sip/cache` (`OSA_SIP_CACHE=off` turns it off). The run log
ends with `N data downloads, Xs spent waiting` and `data cache: ... info, ... news`. Lists are unchanged:
the input snapshot still records each stock's own bars, so `--snapshot` shadow runs replay byte-identical
(checked on the 10/30 15:00 and 20:00 snapshots). `--no-batch-downloads` = the old one by one downloads.
Measured 2026-10-31 (full profile, scratch data dir): 446 s before (189 downloads, 300 s waiting); 279 s
with a cold cache (105, 166-177 s), 154 s with the day's info cached (54, 79 s), 53 s within 15 minutes
of the last run (3, 1 s). Production full runs 10/26-10/30: median 472 s.

Exit codes: 0 done, 2 some tickers failed, 1 nothing analyzed, 3 another run is active, 64 bad options.

## Output (`~/osa_data/screeners/sip`)

| File | Contents |
|---|---|
| `reports/sip_report.html` | Top 10 long, top 10 short and every analyzed stock, with sortable columns and search. A ticker links to its OSA TAM report when there is one. |
| `reports/sip_report.inc.html` | The same page as an include fragment for PHP pages with their own header and menus |
| `reports/sip_candidates.csv` | Every measure and score of every analyzed stock |
| `reports/sip_top10.csv` | The two top lists |
| `reports/archive/` | The report, candidates, top lists and the pre-screened universe of each run (last 10 runs) |
| `watchlists/sip_top10.txt` | The top tickers as a watch list (`# NAME:`, `# PROC:YES`); the previous list moves to `watchlists/archive` with `# PROC:NO` |
| `reports/sip_daytrade_top10.csv` | The day trade list: levels, scores, warnings and exit rules |
| `reports/sip_daytrade_top10_{pre,regular,post}.csv` | Each session's own list (above); the trader trades the current one with extended hours on |
| `reports/sip_daytrade_{pre,regular,post}.inc.html` | That list's cards, with a run stamp, for the website's Pre-market / Day / After-hours tabs |
| `reports/charts/sip_daytrade_summary_{pre,regular,post}.png` | That list on its session's hours only, with its buy and sell windows |
| `watchlists/sip_daytrade_top10.txt` | The day trade tickers with their buy, stop and target prices (`# NAME:`, `# PROC:YES`) |
| `reports/sip_movers_{pre,regular,post}.inc.html` / `.csv` | The dedicated gainers list for each session phase (pre-market, intraday, after hours), ranked by percent change — biggest gainer first, no scoring. Each run overwrites only its own phase, so the morning's pre-market list stays on the site next to the live one. The website switches between the curated day trade list and these with a tab toggle. |
| `validation/sip_validation_<day>.csv` / `.html` | A past day's results: outcome, net % and $ at 1000 shares, and why, per pick |
| `validation/learning.jsonl` | The learning database: one line per past pick with its features and real result |
| `validation/sip_confidence.json` / `.html` | The confidence model: level, calibration, patterns and plans |
| `css/osa_sip.css` | Stylesheet |

`automate/osa_sip_screener.sh` also writes `~/osa_data/all_stocks/osa_sip_last_update.txt`, which the website's
update status page lists. It then uploads `${OSAscreeners}` and that file to the website. It uses the same server
and folder as `automate/run_osa_tam_model.sh`, and `OSA_UPLOAD=0` skips the upload.

On the website, `https://ocacore.com/stocks/sip/` shows `reports/sip_report.inc.html` inside the site's
header and menus. The page is in the websites repository (`datareel/openstock/sip`), and a ticker links to its
OSA TAM page.

## SIP trader (dry run, paper, live off)

`osa_sip_trader.py` is a separate process that turns the day trade top 10 into orders through a broker API
(`osa_sip/broker/apis/`, picked by the trade setting `api`; Webull is the first and the default, and its
data stays in `~/osa_data/trading/webull/<mode>`). It is **off
unless you give it a mode**, and this version trades `dry_run` (no API calls, orders filled against the
latest prices) and `paper` (the Webull sandbox, the cron mode). `live` is built but off by default
(the per-broker live switch, docs/safeguards.md): at `view` only the read-only `check --mode live` and
`status --mode live` run, at `off` nothing reaches the live host. Live trades a cash
account only, $100 a position in every session, with the number of positions set by SPY's trend and the
recent session scores and capped by settled cash (`osa_sip/broker/conditions.py`). The design is in
[`docs/sip_trader_design.md`](docs/sip_trader_design.md) and the API notes in
[`docs/webull_openapi_notes.md`](docs/webull_openapi_notes.md).

```bash
pip install -r requirements-trading.txt            # paper mode only: the Webull SDK (use a venv)
./osa_sip_trader.py check   --mode paper           # account, settled cash, 2FA token; places nothing
./osa_sip_trader.py check   --mode live            # production keys, cash account, balance; read-only
./osa_sip_trader.py cycle   --mode dry_run         # one 5 minute cycle (cron: automate/osa_trader.sh)
./osa_sip_trader.py flatten --mode dry_run         # cancel our orders, sell what we hold
./osa_sip_trader.py flatten --scheduled --mode dry_run   # cron at 15:55 and 19:50: only at the day's flatten time
./osa_sip_trader.py status  --mode dry_run
./osa_sip_trader.py goal    --mode dry_run         # AGBRF goal state and risk per trade projection
./osa_sip_trader.py kill [--flatten] --mode paper  # no new buys until ./osa_sip_trader.py unkill
```

- **Credentials** only from the environment: `WEBULL_PAPER_APP_KEY` and `WEBULL_PAPER_APP_SECRET` (sandbox keys,
  from webull.com > Developer Tool > "Using OpenAPI service in Paper Trading"); live: `WEBULL_LIVE_APP_KEY`,
  `WEBULL_LIVE_APP_SECRET` and `WEBULL_LIVE_ACCOUNT_ID` (required). The 2FA token is kept in
  `~/osa_data/trading/webull/<mode>/token` (owner only), never in the working directory.
- **Entries:** a strong downtrend waits and buys the full size at the add price once it bottoms; a downtrend
  that is bottoming, or a `Scale in` pick, buys thirds at the start, add and flush prices; a `Full size` pick
  buys once at the start price.
- **Exits:** OCO pairs (target limit + stop). Half at Target 1 and half at Target 2 when more upside is
  predicted (the stop then moves to cost after Target 1), else everything at Target 1. Everything the trader
  opened is sold by 15:55 ET (19:50 with extended hours); positions it didn't open are never touched.
- **Extended hours** (`"extended_hours": true` in trade_settings.json, off by default): trades 4:00-20:00 ET,
  each session from its own list (`sip_daytrade_top10_pre / _regular / _post.csv`). Pre-market and after hours:
  buys only inside the stock's learned low window for that session, half size (`ext_size_factor`), LIMIT
  orders with `support_trading_session` ALL, limit sells at the targets and a stop watched by the trader (a
  limit sell 1% under the last price once it is hit). Positions carry across 9:30 and 16:00 with their exits
  re-placed in the new session's style; the flatten moves to 19:50 (limit sells).
- **Limit flatten price, ladder and overnight carry** (`broker/flatten_price.py`, `broker/carry.py`; the 11/12 NTHI /
  MTRI carry): the limit flatten prices from the broker quote when its trade is at most
  `ext_flatten_quote_max_age_sec` (300) old, else bars that fresh; when nothing is fresh it uses the stale close, logs
  an ERROR and alerts. ONE anchor, max(last trade, prior close; at 19:50 today's 16:00 close from the bars, as Webull's
  pre_close is the previous day's), sets both the bid band (`ext_flatten_bid_band_pct`, 10 %) and the floor: no
  limit goes under it, a fresh trade under it is suspect (an alert), and a bid over the last / ask is capped. Every `ext_flatten_ladder_sec` (30) the unfilled sells step
  `ext_flatten_ladder_pct` (0/1/2/3 %) under the sane bid, then a final limit at the bid less max(3 %, 5 cents), in
  by 19:58:30. Anything still held after the last flatten is an `overnight_carry` ledger line, an alert and
  `trading/webull/<mode>/carry_<date>.json`; the next trading day's first cycle books it (`adopted_carry`, marked at
  the 19:5x sane reference), less the old orders' fills after the check and the night / manual books' shares,
  cancels the old day's own orders (never the night trader's osa<yymmdd> ones) and flattens it in the pre-market
  with the same ladder. Live never adopts (the alarm only). The 19:50 flatten runs its ladder to 19:58:30 and the
  carry check in the same run (`ext_flatten_wait_max` 600 s; the manager's `timeouts.flatten` is 660 s).
- **Limits** in `~/osa_data/trading/trade_settings.json` (defaults, for $10k of capital: $3300 a
  position, $200 risk, $10000 exposure, 3 positions, $500 daily loss). Each account can have its own file instead:
  `trade_settings_paper.json` (paper and dry run) and `trade_settings_live.json` (live), with plain
  setting names and no `live_*` settings; when an account's own file exists only that file counts
  (`osa_sip_settings.py split` makes both from the shared file, dry run by default). Live always trades
  full size in every session with positions by market conditions. A cash account spends settled cash only, never the day's sale proceeds.
- **Kill switch:** one per mode, `~/osa_data/trading/KILL_<mode>` (dry_run, paper, live), so a paper error never
  stops live; `~/osa_data/trading/KILL` or `OSA_TRADING_DISABLED=1` stops every mode. Each stops new buys
  (protective sells and flatten still run). A mode's switch trips itself on its daily loss limit
  (`daily_loss`), `max_api_errors` cycles in a row with a broker infrastructure error (`infra`: connection,
  timeout, 5xx, rate limit, no error code), an authentication failure (`auth`), a position mismatch
  (`position_mismatch`) or a reject storm (`reject_storm`: refused orders on 3 tickers within 30 min). The
  kill file holds `{reason, category, time, auto_reset_at}`: `infra` and `reject_storm` (and on paper / dry
  run `daily_loss`) clear on their own at the next pre-market start (4:00 ET on a weekday); the rest, live
  `daily_loss`, manual kills and older files without a category only by `unkill --mode <mode>` (`unkill`
  alone clears the every-mode KILL).
- **Refused orders** (e.g. Webull's `OPENAPI_ORDER_RISK_RULE_PRICE_AGGRESSIVE` "The order price is too
  deviated.") never count toward the error streak, and an error on one ticker never stops the cycle for
  the others. Before an order goes out, an exit target under the average cost, or a sell limit more than
  `limit_band_pct` (5%, `ext_limit_band_pct` 10% in extended hours) under the last price, is moved to a
  safe price; a buy that far over the last price is skipped. The same order (ticker, side, type, price) is
  never sent again after `reject_resend_max` (2) refusals; a refused exit is replaced once a session by a
  marketable limit sell near the last price; a refused entry skips the ticker for the session; 3 refusals
  of a ticker in a session lock it out until the next session (no entries, no new exit orders: its stop is
  watched and the day-end flatten sells it). The flatten syncs its sells afterwards so their fills land in
  the ledger.
- **Ledger:** every decision, order and fill is one JSON line in `~/osa_data/trading/webull/<mode>/<date>.jsonl`.
- **Goal based risk (AGBRF):** a weekly (or daily, monthly, yearly) earnings goal sets the risk per trade:
  less risk as the goal gets closer, more (up to 2% of capital) as it gets further, no new entries once the
  goal or today's share is made or after 3 entries a day, the excess carried into the next period, and the
  goal lowered while capital is under its base. `./osa_sip_trader.py goal --mode dry_run` prints the
  projection. Design: [`docs/agbrf_design.md`](docs/agbrf_design.md).

## Regression corrections (SIP regression and SIP trader regression)

Two regression models check what the SIP model and the SIP trader keep getting wrong and feed bounded
corrections back automatically (`osa_sip/regression/`): the SIP regression corrects the picks' score bias
per session, the features that keep missing and the buy, target and stop distances (applied in every SIP
run, shown in each pick's `Regression_Adj` / `Regression_Note`); the SIP trader regression corrects buy
limits that miss winners and trades a losing session smaller with a higher score floor (applied in every
trader cycle, per account mode and broker API). A process manager per model refits when the results
change, on the workstation by default or shed to the backup node. `OSA_REGRESSION=off` stops applying
them. See [`docs/automation/osa_sip_regression.md`](../../docs/automation/osa_sip_regression.md).

    automate/osa_sip_regression.sh show --model sip            # the corrections and what to do better
    automate/osa_sip_regression_manager.sh --model sip status

## Settings GUI (SIP manager and SIP trader)

`osa_sip_settings.py` (wrapper: `automate/osa_settings_gui.sh`) is a Tk window for every setting of the
SIP trader (`~/osa_data/trading/trade_settings.json`) and of the SIP process manager
(`~/osa_data/var/osa_sip_manager/config.json`) - the same files the programs read, no new format.

```bash
automate/osa_settings_gui.sh                       # the window (needs python3-tkinter)
automate/osa_settings_gui.sh show trader           # every setting, its value and where it comes from
automate/osa_settings_gui.sh check                 # what the programs would refuse, and the warnings
automate/osa_settings_gui.sh impact manager        # the simulated day of SIP runs at these settings
automate/osa_settings_gui.sh history               # recorded changes, newest first
automate/osa_settings_gui.sh restore <id> before -m "why"
automate/osa_settings_gui.sh split [--apply]       # one settings file per account (paper, live)
```

Once the accounts have their own files the window has a Paper trader and a Live trader (real money)
tab, each editing only its account's file, and the change history records which account changed.

- **Every setting explains itself**: what it is, what raising or lowering it changes, its range, its
  default, the value in the file, and the `live_*` setting that replaces it in live mode
  (`osa_sip/settings_catalog.py`; a test fails if a new setting has no entry).
- **Impact panel**: the edited settings next to the saved ones - position sizing and an example trade
  sized the way the trader sizes it, AGBRF's goal, risk per trade and whether the goal is reachable at
  the risk cap, the positions each market condition allows, and the trading day drawn as a timeline. For
  the manager it simulates the whole day of runs from the real run-time history, with the list freshness
  and the profile each anchor (9:30, 16:00, 20:00) would publish.
- **Checks before anything is written**: the ranges and the orders that must hold (entries before the
  flatten, pre-market inside 4:00-9:30), a goal with no edge, profiles naming options
  `osa_sip_analyzer.py` doesn't have, a schedule the planner can't run - plus warnings for what is legal
  but probably not meant. The file is then loaded exactly as the program loads it; if that would fail,
  nothing is written.
- **Every change is recorded and backed up**: the old file is copied to
  `~/osa_data/var/osa_settings/backups/<target>/`, and `changes.jsonl` there keeps who, when, the note
  (required), each value before and after and the whole settings before and after. Any earlier version
  can be put back from the Change history tab or `restore`, which is itself recorded.
- The trader picks the change up at its next 5 minute cycle; the manager keeps its settings until
  `osa_sip_manager.sh reload` (the window offers it after a save).

## Manual trades (your own trades, placed by the SIP trader)

`osa_sip_manual_trade.py` (wrapper: `automate/osa_manual_trade_gui.sh`, which also sources
`~/.config/osa/webull.env`) is a Tk window where you enter a trade with your own parameters and the SIP
trader places and manages it (`osa_sip/broker/manual.py`):

```bash
automate/osa_manual_trade_gui.sh                   # the window, paper account (--mode dry_run|paper|live)
automate/osa_manual_trade_gui.sh list --all        # the tickets and what they did
automate/osa_manual_trade_gui.sh show <id>         # one ticket and its manual ledger lines
automate/osa_manual_trade_gui.sh cancel <id>       # cancel (the next trader run cancels its orders)
automate/osa_trader.sh manual --mode paper     # work the tickets now (every cycle does it too)
```

- **Buy, scaling in**: a ladder of 1-9 limit buys from the first price, each a step (% or $) lower,
  shares even or more at the better prices; or one market buy (9:30-16:00). Size in shares or dollars.
  Optional exits for the shares that fill: a stop, and a ladder of sell targets (scaling out). In the
  regular session each target is an OCO pair with the stop; outside it the targets are limit sells and
  the stop is watched by the trader (a limit sell just under the last price once it is hit).
- **Sell, scaling out of shares already held**: anything in the account, bought by hand or by an earlier
  ticket, except the shares the SIP trader holds today and shares another ticket is selling. A ladder of
  limit sells, each a step higher, or one market sell, with an optional stop for the rest.
- **Outside the SIP trader's limits**: manual orders never count toward `max_orders_per_day`,
  positions, exposure, the AGBRF session caps or the capital floor, they are not part of its day P&L,
  goal or kill switch, and they are never flattened at the end of the day. They have their own ledger,
  `~/osa_data/trading/webull/<mode>/manual/manual.jsonl`, next to the ticket files in `tickets/`.
- **Warnings, not blocks**: before sending (and in the manual ledger when the buy is placed) a buy warns
  when the settled cash left would be under the capital reserve (`goal_min_capital_pct` of
  `goal_base_capital`), when it would spend unsettled cash (a good faith violation if sold before it
  settles), when it leaves the SIP trader less than one position, when there is no stop, and when a limit
  is far from the last price. The kill switch holds manual buys (sells and stops still work).
- **Sessions**: extended hours only when the ticket allows them (limit orders, session ALL). Every order
  is a DAY order: "today only" tickets end after their first trading day (shares bought stay in the
  account), "until cancelled" tickets place their unfilled orders again each trading day.
- **Needs**: no new pip package (the trader's own `requirements-trading.txt` covers it); the window
  needs Tk, the system RPM `python3-tkinter` (`sudo dnf install -y python3-tkinter`; on a headless
  server also `xorg-x11-xauth` and `ssh -X`). Without Tk, `list`, `show`, `cancel` and the trader's
  `manual` command still work. See claude_code_docs/PORTABLE_PYTHON_PACKAGES.md section 3.5.
- The window reads the account through `osa_sip_trader.py manual-status` (read-only JSON, no lock) and
  places a new ticket at once with `osa_sip_trader.py manual`; if a cycle holds the lock, that cycle or
  the next places it. Live stays view only until live trading is enabled in code.

## Tests

Run the suite on a built tree: the C++ tests (test_sip_run_cpp, test_runner, test_launcher and the other
`*_cpp` files) run the programs in `cpp/bin` and fail at once with one "cpp/bin not built" message when
they are missing (tests never skip). Build the clone's own `cpp/bin` first (nice 19, -j2; refuses the live
`~/git/osa_public`):

```bash
automate/tests/build_cpp_for_tests.sh     # from the repository root; review / install runs call it first
```

```bash
python3 -m unittest discover -s tests     # offline, no network
OSA_SETTINGS_GUI_TEST=1 python3 -m unittest tests.test_settings   # also the Tk window (needs a display)
OSA_MANUAL_GUI_TEST=1 python3 -m unittest tests.test_manual       # also the manual trade window
```

| Test file | What it checks |
|---|---|
| tests/test_trader_analogs_cpp.py | the C++ trader's setup analogs shadow (osa_prod analogs.h, trader_enter.inc analogs_shadow_at, run through cpp/bin/osa_trader_rules) against osa_sip/analogs and broker/trader.py _analogs_shadow on a scratch corpus: the shadow fields, analogs_for, the default_rng(11) row sample, the 60 day fallback, the trader hook on a scratch bar cache and on the real bar cache and corpus (read only) |

`marketdata` now re-exports the shared Yahoo provider in `python/get_market_data/yfinance/provider.py`
(the single home of the yfinance code, used by OSA TAM, FAM and SIP). The other shared modules
(`indicators`, `catalysts`, `logsetup`, `storage`, `htmlkit` and the stylesheet) are copies of the OSA
TAM modules. The package expects the repository layout (the `get_market_data` sibling).
