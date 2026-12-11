# osa_ticker_reader

The per-ticker reads of the OSA TAM detailed reports (`cpp/bin/osa_tam_report analyze`) and of the OSA FAM company
fundamentals (`cpp/bin/osa_fam_hold`), from Alpaca, Finviz Elite and SEC EDGAR, in C++. It speaks the JSON-lines
protocol of `python/osa_yahoo/ticker_serve.py` (yfinance), so `cpp/osa_hold/yahoo_serve.h` starts either one.

The owner, 2026-11-20: "replace yfinance with Alpaca and Finviz"; "yfinance is the backup"; "we need the option to
switch between paid data feed and free ones".

## Which reader answers

One switch, `$OSA_DATA/flags/data_feeds` (the first word that is not a comment: `paid` or `free`; a missing file is
`paid`), `OSA_DATA_FEEDS=paid|free` overrides it (`cpp/osa_fetch/data_feeds.h`). `yahoo_serve.h` reads the mode
again when the flag file changes (a `--follow` process runs for hours).

| feeds | first | backup |
|---|---|---|
| paid | `osa_ticker_reader` (Alpaca SIP + OPRA, Finviz Elite, SEC EDGAR) | `ticker_serve` (yfinance), every op |
| free | `ticker_serve` (yfinance) | `osa_ticker_reader --feed free`: balance / income (SEC EDGAR) only (no IEX bars: their volumes would move the TAM scores) |

`yahoo_serve.h` asks the backup (started only when first needed) when the first reader answers an error, does not
answer (hung, died: restarted once, given up after 3 requests in a row) or answers empty (no upgrades, no statement, a chain without one IV,
no news, no expirations, no chain rows, no upcoming earnings date, an empty profile / info). Each answer's reader is
named on stderr (`[ticker_reader] SYM op: <reader> (backup after ...)`; no keys). `OSA_YAHOO_SOURCE=cpp|python`
forces one reader (no backup); `OSA_TICKER_READER=PATH` is the binary (default: next to the running program);
`OSA_YAHOO_SERVE_QUIET=1` drops the source lines.

Info and profile on the paid feeds: the keys a score reads (`tam_data.h`'s short squeeze check; the `fam_fund.h`
values that `fam_score` / `assess` / `is_fund` use) that the C++ answer lacks come from one backup request for that
op; only those keys are filled, the Finviz / Alpaca / EDGAR values stay, and the filled key names are logged
(`SYM profile: keys from ticker_serve (yfinance): ...`). Display-only keys (city, website, target high / low, analyst
count, ...) are never asked for, so most tickers make no yfinance call. The short interest (sharesShort,
sharesShortPriorMonth, dateShortInterest) comes from one source: when the C++ answer lacks the prior month pair, all
three are taken from yfinance (when it has all three), else none.

The backup and a key fill get a short timeout (`OSA_YAHOO_BACKUP_TIMEOUT`, default 60 s) and one try; after the
backup failed once (no answer or an error) it is not asked again in the run while the first reader works. A backup
started counts in `restarts`.

## The ops (paid feeds)

| op | source | columns / keys given | left empty (null) |
|---|---|---|---|
| history | Alpaca bars `v2/stocks/bars` (`osa_fetch/alpaca_bars.h`, adjustment=all, feed sip; paid feeds only) | tz (null for daily, America/New_York intraday), index, o h l c v, v_dtype int64 | none |
| options | Alpaca `v2/options/contracts` (active, expiring within 120 days: `OSA_TICKER_READER_OPTION_DAYS`) | expirations | the longer LEAPS yfinance lists |
| chain | contracts (open_interest) + `v1beta1/options/snapshots` (opra, else indicative) + the latest stock trade | contractSymbol, lastTradeDate, strike, lastPrice, bid, ask, change, percentChange, volume (the session's daily bar), openInterest (the contract's last OI date), impliedVolatility (Alpaca's only, never solved: an expiration with no IV at all, e.g. the same-day one, is answered by the yfinance backup), inTheMoney, contractSize, currency | volume when the contract has no bar on the latest session day; IV where Alpaca has none |
| news | Alpaca `v1beta1/news`: the newest 10 items, as yfinance gives (the upgrades read the whole 30 days) | content.title, pubDate, summary, provider.displayName, canonicalUrl.url, id | none |
| upgrades | the analyst headlines among the Alpaca news (Upgrades / Downgrades / Maintains / Reiterates / Initiates Coverage / price target Raises / Lowers / Adjusts) | GradeDate (UTC), Firm, ToGrade, FromGrade (`from X`; = ToGrade for main / reit), Action (up / down / main / init / reit), priceTargetAction, currentPriceTarget, priorPriceTarget | ToGrade / FromGrade on a price-target-only headline; the target when the headline gives no `$` figure |
| calendar | Finviz Elite export (Earnings Date, Dividend Ex Date) | Earnings Date (only an upcoming one), Ex-Dividend Date | the earnings estimates; a past earnings date (Finviz keeps the last one: the backup is asked) |
| info | Finviz Elite (Short Interest, Shares Float, Average Volume, Short Float, Short Ratio) | sharesShort, floatShares, averageVolume, shortPercentOfFloat, shortRatio | sharesShortPriorMonth, dateShortInterest |
| profile | Finviz Elite, Alpaca corporate actions, SEC EDGAR (trailing 12 months) | see the next table | see the next table |
| splits | Alpaca `v1/corporate-actions` (forward_split, reverse_split; ex date, new / old rate) | [date, ratio] done ones | splits before Alpaca's history (about 2018) |
| balance | SEC EDGAR companyfacts (10-Q / 10-K / 20-F / 40-F instant facts, newest 5 period ends) | Total Assets, Current Assets, Current Liabilities, Total Liabilities Net Minority Interest (Liabilities, else liabilities and equity less equity), Stockholders Equity, Total Equity Gross Minority Interest, Retained Earnings, Cash And Cash Equivalents, Working Capital | every other yfinance row |
| income | SEC EDGAR companyfacts (annual 350-380 day facts, newest 4 years) | Total Revenue, Gross Profit, Operating Income, Pretax Income, Interest Expense, Net Income, EBIT (pretax + interest expense, else operating income) | every other yfinance row |

The profile's yfinance `.info` keys (a key with no source is left out, as yfinance leaves out what Yahoo lacks):

| key | from |
|---|---|
| longName, shortName, sector, industry | Finviz Company, Sector, Industry |
| country | Finviz Country (USA -> United States) |
| exchange | Finviz Exchange (NASD -> NMS, NYSE -> NYQ, AMEX -> ASE, ARCA -> PCX, CBOE -> BTS) |
| quoteType | Finviz Security Type / Industry (EQUITY, ETF) |
| currency | USD |
| currentPrice, regularMarketPrice, previousClose | Finviz Price, Prev Close |
| trailingEps, trailingPE, forwardPE, trailingPegRatio | Finviz EPS (ttm), P/E, Forward P/E, PEG |
| forwardEps | Price / Forward P/E |
| priceToBook, bookValue, priceToSalesTrailing12Months | Finviz P/B, Book/sh, P/S |
| enterpriseValue, enterpriseToEbitda, enterpriseToRevenue | Finviz Enterprise Value, EV/EBITDA, EV/Sales |
| ebitda | Enterprise Value / EV/EBITDA; else EDGAR operating income + D&A (TTM) |
| returnOnEquity, returnOnAssets, profitMargins, operatingMargins, grossMargins | Finviz (fractions) |
| revenueGrowth, earningsGrowth | Finviz Sales / EPS Growth Quarter Over Quarter |
| freeCashflow | Market Cap / P/FCF; else EDGAR operating cash flow less capital spending (TTM) |
| operatingCashflow | EDGAR NetCashProvidedByUsedInOperatingActivities (TTM) |
| currentRatio, quickRatio, debtToEquity | Finviz (Total Debt/Equity x 100) |
| totalCash | Cash/sh x Shares Outstanding |
| totalDebt | Total Debt/Equity x Book/sh x shares; else EDGAR long term + short term debt |
| totalRevenue, netIncomeToCommon, marketCap, sharesOutstanding | Finviz Sales, Income, Market Cap, Shares Outstanding |
| trailingAnnualDividendRate, trailingAnnualDividendYield, payoutRatio | Finviz Dividend TTM (/ Price), Payout Ratio |
| targetMeanPrice, recommendationMean | Finviz Target Price, Analyst Recom |
| fiftyTwoWeekLow, fiftyTwoWeekHigh | Finviz 52-Week Range |
| beta, fullTimeEmployees | Finviz Beta, Employees |
| floatShares, sharesShort, shortPercentOfFloat, shortRatio, averageVolume | Finviz Shares Float, Short Interest, Short Float, Short Ratio, Average Volume |
| heldPercentInsiders, heldPercentInstitutions | Finviz Insider / Institutional Ownership |
| lastSplitFactor, lastSplitDate | the last Alpaca split ('4:1', '1:10'; epoch seconds) |
| no source (left out) | targetHighPrice, targetLowPrice, numberOfAnalystOpinions, recommendationKey, averageVolume10days, city, state, website, the business summary and officers; forwardEps / forwardPE / ratios Finviz does not show when negative |

SEC EDGAR (profile and statements): of several tags for one value the one with the newest period wins (a company
that changed tags); a value whose period ended over 15 months ago is left out (the key stays missing, the yfinance
fill supplies it; a statement whose newest period is that old is no statement, so the backup is asked); a sum or a
difference (free cash flow, EBITDA, total debt) only of values of one period; the profile reads USD facts only.

On the free feeds the reader serves balance and income (SEC EDGAR) and answers every other op
`{"error": "op X is not served on the free data feeds", "type": "Unavailable"}`.

## Keys, limits, caches

Keys from the environment only (`. automate/osa_keys.sh finviz news`): APCA_API_KEY_ID / APCA_API_SECRET_KEY (as
headers), FINVIZ_AUTH_TOKEN (the export URL's auth), OSA_SEC_USER_AGENT (the contact of the EDGAR User-Agent
`osa_prod research reader <contact>`). Never in argv, a file or a log line; error texts redact them. One throttle
for the run (`request_delay` between two requests), SEC EDGAR at most 4 requests a second, retries with a doubling
wait (no retry on a 4xx but 429). `company_tickers.json` is cached a day in `$OSA_TICKER_READER_CACHE`, else
`$OSAvar/osa_ticker_reader`, else `$OSA_DATA/var/osa_ticker_reader`.

## Tests

`automate/tests/run_osa_ticker_reader_tests.sh` (offline, the recorded bodies in `automate/tests/ticker_reader/http`;
`OSA_TICKER_READER_HTTP_RECORD=DIR` records new ones, `OSA_TICKER_READER_HTTP_REPLAY=DIR` answers from them,
`OSA_TICKER_READER_NOW=EPOCH` fixes the clock); `--live [SYM ...]` adds the comparison with `ticker_serve` for 3
symbols. `automate/tests/run_yahoo_serve_tests.sh` covers the two-reader client (both feeds) with fake children.

NOTICE: Rules based estimate from public market data. It is not financial advice.
