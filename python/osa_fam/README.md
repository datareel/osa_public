# OSA FAM

OSA FAM (Open Stock Analysis Fundamental Analysis Model) by Datareel Software Development.

- **Long holds top 10** (`osa_fam_long_holds.py`, `python/osa_fam/osa_fam/longhold.py`): the best 10 stocks to buy
  and hold for months or years, each with a dated plan. This is the public FAM page.
- **Watch lists**: every stock of every profile's watch lists gets the same long hold analysis, under the profile.
  Watch list stocks never join the public top 10.
- **Fundamentals report** (`osa_fam_analyzer.py`): each company's fundamentals score from 0 to 100, every check, the
  key numbers and the toxic asset checks. The long hold cards link to it.
- **Original swing trade analysis** (`osa_fam_swing_trade.py`): command line only.

> Not financial advice. Output is a rules based estimate from public company data.

## Long holds top 10

The plan engine is shared with the OSA TAM swing trades: see `python/osa_hold/README.md`.

**Pool.** The 120 largest US stocks by market cap with a price of $5+, a market cap of $10B+, $10M+ of daily dollar
volume and 300 daily bars, no ETFs. Each is read on closed daily bars (16:00 ET) and weekly bars.

**Long hold score (0-100):**

| Part | Points | How |
|---|---|---|
| Fundamentals | 50 | half the FAM fundamentals score below |
| Value | 20 | under the 5 year high (10-35% best) and the price against its 200 day average (at or under it best) |
| Health | 30 | over the 200 day average, the 50 week average rising, weekly RSI 40-65, a year against SPY, a rising 3 year trend |

**Rating:** AVOID (a toxic asset, fundamentals under 40 or a score under 45), WATCH (limited data, overheated, a
downtrend under a falling 50 week average, or a score under 60), BUY (within 1.15x the 200 day average: accumulate
now), ACCUMULATE (a good company but stretched: the zone waits near the 200 day average). BUY and ACCUMULATE get a
plan.

**The plan** (trading days):
- Entry: half the full size, from 7% under the price up to the price (BUY, by the 10th daily close), or near the 200
  day average (ACCUMULATE, by the 40th).
- Average down: a quarter at 12% under the entry (or just over the 1 year low), a quarter at 24% under (or just over
  the 2 year low); only before Sell 1.
- Stop: 15% under the second add, on a **weekly close**.
- Sell 1 at the 52 week high or the mean analyst target (a quarter), Sell 2 (a third of the rest), Sell 3 (half of the
  rest), each with an expected date; the last quarter rides until a SELL warning or the 5 year max hold.
- A review date every quarter (63 trading days). After a stop or SELL, 14 days of cooldown.

**Warnings:** SELL (two weekly closes under the 50 week average after Sell 1, 1.8x the 200 day average, fundamentals
under 40, a toxic asset), TRIM (two weekly closes under the 50 week average before Sell 1, 1.45x the 200 day
average, a weekly RSI of 85+, fundamentals down 25 points since the plan), WATCH (a recent death cross,
fundamentals down 15 points, SPY under its 200 day average).

**Fundamentals cache.** The company fundamentals are kept in `~/osa_data/proc/osa_fam/fundamentals/<TICKER>.json`
for 72 hours (they change with the quarterly reports), so a daily run reads each company only every few days.

```bash
./osa_fam_long_holds.py                    # full run: pool, scores, top 10, plans, watch lists, reports
./osa_fam_long_holds.py --follow           # move the active plans on the latest hourly bars
./osa_fam_long_holds.py --user openstock   # only this profile's watch lists
./osa_fam_long_holds.py --help
../../automate/osa_fam_long_holds.sh [--follow]   # with logging and the uploads, for cron
```

The fundamentals options of osa_prod's `osa_fam_hold` (same names): `--no-fund-fetch` (the fundamentals cache only),
`--fund-max-age-hours H` (cached fundamentals this old are reused; default the params value, 72), `--no-reports` (no
company report pages) and `--fetch-funds-only TICKER ...` (those tickers' fundamentals into the cache, then
`{"failed": {...}}` on stdout, no plan run). Record / replay for a parity run: `OSA_FAM_RECORD=DIR` /
`OSA_FAM_REPLAY=DIR` (the per-ticker reads) and `OSA_FAM_SOURCES_RECORD=DIR` / `OSA_FAM_SOURCES_REPLAY=DIR` (the
screener export tables and the Nasdaq split calendar in `DIR/sources.json`, osa_prod's form).

Cron (OSA block of `automate/osa_models_prod2.crontab`): the full run at 21:30 on weekdays, follow runs at :50
from 10:50 to 15:50 and at 16:20. `automate/run_osa_fam_model.sh` runs `osa_fam_long_holds.sh`.

Exit codes: 0 done, 2 some stocks failed, 1 error, 3 another run holds the plan lock, 64 bad options.

## Fundamentals score

### FAM score (0-100, fundamentals only)

| Category | Points | Checks |
|---|---|---|
| Profitability | 25 | EPS (ttm) positive 5; forward EPS above trailing 5; ROE (15%+ full) 8; net margin (15%+ full) 7 |
| Valuation | 25 | forward P/E (15 or less full) 8; PEG (1 or less full) 7; price / book (3 or less full) 5; EV / EBITDA (10 or less full) 5 |
| Financial health | 25 | debt / equity (under 0.5 full) 10; current ratio (1.5+ full) 7; free cash flow positive 8 |
| Growth | 15 | revenue growth (15%+ full) 8; earnings growth (15%+ full) 7 |
| Analyst view | 10 | upside to the mean price target (20%+ full) 6; recommendation (2.0 or better full) 4 |

**Missing data:**
- A check with no data is left out, and the score is scaled to the points that had data. A missing number never
  counts as a bad one.
- If fewer than half the points had data, the rating is **Limited data**, and the company ranks after the rated
  ones.

**Ratings:** 70+ Strong, 50+ Fair, 30+ Weak, below 30 Poor.

**Debt to equity:** the profile gives it as a percentage (20.088 means 0.20). FAM uses the ratio. The original
swing trade analysis prints the raw value, as before.

### ETFs and funds

ETFs and funds are skipped: they hold other companies, so a company fundamentals score does not apply. A ticker is a
fund when its company profile's `quoteType` is ETF, MUTUALFUND or CLOSEDENDFUND, or the screener export lists its
industry as "Exchange Traded Fund" (with the screener subscription this is known before any profile request). A fund found in a watch list is logged and left out
of the output; if an earlier run wrote a report for it, that report is moved to the ticker's `archive` folder, so it
drops off the summary and the website. `--include-etfs` analyzes them anyway. A run where every ticker was a fund
exits 0.

### Toxic assets

Separate from the score: a toxic company keeps its FAM score, but its rating becomes **Toxic**, it ranks last and it
is listed in its own **Toxic assets** table at the top of the summary page, with the reasons. Its report opens with
the toxic asset checks; every company's report shows them, and `<TICKER>_toxic_<stamp>.csv` holds them.

| Group | Signal |
|---|---|
| Reverse split | a reverse split in the last 12 months; 2 or more in 3 years; an announced reverse split that has not taken effect yet |
| Severe distress | negative shareholders' equity; cash runway under 12 months (operating cash burn vs cash); Altman Z'' under 1.1 |
| Delisting | price under $1 (the Nasdaq / NYSE minimum bid); already trades over the counter |
| Warning sign | current ratio under 1; negative EBITDA and free cash flow; total debt above the market cap; market cap under $25M |

- **Toxic:** a reverse split signal plus one severe distress or delisting signal, or two severe distress / delisting
  signals.
- **At risk** (Risk column only, the rating is unchanged): one reverse split, severe distress or delisting signal, or
  two warning signs.

Altman Z'' is the non-manufacturing model, 6.56 X1 + 3.26 X2 + 6.72 X3 + 1.05 X4 (working capital, retained earnings
and EBIT over total assets; book equity over total liabilities), from the latest quarterly balance sheet and the
annual income statement. Reverse splits come from the company profile's `lastSplitFactor` / split history and the Nasdaq split
calendar (`api.nasdaq.com`, read once per run; `--no-split-calendar` skips it, and a failed read only logs a
warning). The split history and the statements are downloaded only for companies that already show a signal, so a
healthy company costs no extra requests.

### Original swing trade analysis (command line only)

The original OSA swing trade score (`python/post_analysis/make_stock_profile.py`, 60 points) is no longer on the FAM
web pages: the long holds and the fundamentals score replace it there. It stays as a command-line tool:

```bash
./osa_fam_swing_trade.py AAPL MSFT NVDA          # prints each ticker's analysis
./osa_fam_swing_trade.py -q AAPL MSFT            # only the score line
./osa_fam_swing_trade.py -o ~/tmp AAPL           # also writes AAPL_swing_trade_analysis_<stamp>.txt
```

Exit codes: 0 done, 2 some tickers failed, 1 all failed, 64 bad options.

The 12 categories of up to 5 points:
- employees, float and short interest
- forward P/E, ROE, EBITDA, enterprise value vs market cap
- average volume, and average volume vs its 10 day average
- price against the analyst high and low targets and the 52 week high and low

The code is generated from the original program without changes, so the score, the text and the
`sts_csv1` / `sts_csv2` lines are exactly as before. That includes its quirks, for example that a missing value
counts as 0. A test checks the ACB example from November 13, 2021: 20 of 60 points, 33%.

## Install and run

```bash
cd python/osa_fam
pip3 install -r requirements.txt

./osa_fam_analyzer.py AAPL MSFT NVDA          # fundamentals reports
./osa_fam_analyzer.py --watchlists            # every ticker in ~/osa_data/profiles/*/watchlists
./osa_fam_analyzer.py -f my_list.txt
../../automate/osa_fam_watchlists.sh          # optional: the long hold run already writes these reports
```

The long hold run writes the fundamentals report of every top 10 stock, every active plan and every watch list
stock, so `osa_fam_watchlists.sh` is no longer needed on cron.

### Fundamentals source

By default the fundamentals come from the free company profile, which can be thin or throttled. With the screener
subscription, set its token in the environment (`FINVIZ_AUTH_TOKEN`, from the secrets database by `automate/osa_keys.sh
finviz`; there is no command line option for it)
and its CSV export becomes the **primary** fundamentals source: the overview, valuation, financial and ownership
tables are downloaded once per run (a few requests, not one per ticker) and the profile fills only the fields the
export does not carry (EV/EBITDA, free and operating cash flow, analyst price targets and recommendation, 52-week
range, beta, employees). A thin or failed profile then no longer empties a company's score. See
`python/get_market_data/README.md`.

Watch lists follow the OSA TAM rules:
- `archive` folders are skipped.
- `#` starts a comment.
- A file containing `# PROC:NO` is skipped.
- Several tickers can share a line.

Each ticker costs one data request (plus up to three for a company that shows a toxic asset signal).

Exit codes: 0 done, 2 some tickers failed, 1 all failed, 3 another run is active, 64 bad options.

## Output

The long holds and the watch list plans: see `python/osa_hold/README.md` (`~/osa_data/screeners/fam` and
`~/osa_data/profiles/<user>/reports/fam`). The fundamentals reports are in `~/osa_data/fam`:

| File | Contents |
|---|---|
| `<TICKER>/<TICKER>.html` / `.inc.html` | Report: the FAM score, every check with its value and points, key numbers and the toxic asset checks |
| `<TICKER>/<TICKER>_fundamentals_<stamp>.csv`, `_checks_<stamp>.csv` | Every number and every check |
| `<TICKER>/<TICKER>_toxic_<stamp>.csv` | Every toxic asset signal with its value and whether it was found |
| `summary_reports/fam_summary.html` / `.inc.html` / `.csv` | Sortable summary of the top 10 and active plan stocks (watch list stocks are left out), strongest first, toxic assets last |
| `css/osa_fam.css` | Stylesheet |

`automate/osa_fam_long_holds.sh` uploads `~/osa_data/screeners/fam`, the profiles' reports and, after a full run,
`~/osa_data/fam`, then writes and uploads `~/osa_data/all_stocks/osa_fam_last_update.txt` for the website's update
status page. It uses the same server and folder as `automate/run_osa_tam_model.sh`; `OSA_UPLOAD=0` skips the uploads.

On the website (the websites repository, `datareel/openstock`):
- `/stocks/fam/` shows the long holds top 10.
- `/stocks/fam/ticker.php?t=<TICKER>` shows a company's fundamentals report.
- `/stocks/profiles/?p=<profile>&w=<list>&m=fam` shows a watch list's long hold plans.

## Tests

```bash
python3 -m unittest discover -s tests     # offline, no network
```

`marketdata` re-exports the shared market data provider in `python/get_market_data` (used by OSA TAM, FAM and
SIP). The other shared modules
(`logsetup`, `storage`, `htmlkit` and the stylesheet) are copies of the OSA TAM modules. The package
expects the repository layout (the `get_market_data` sibling) rather than being copied out on its own.
