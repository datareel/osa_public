# Lists

The list builders, `osa_services lists`: the ETF, premium and asset name lists, the overnight list and the hand picks.
One program, one job per list, every file in the older program's format.

Python twin: [Lists](../lists.md)

## The lists

| List | File (under the data root) | Read by |
|---|---|---|
| `etf` | `var/osa_sip_run_cpp/etf_effective.json` | the SIP plan, the trader (only fast 3x ETFs are day traded) |
| `premium` | `var/osa_sip_run_cpp/premium_effective.json` | the SIP plan, the trader's price tier |
| `asset_names` | `var/osa_sip_run_cpp/asset_names.json` | the trader's ETF guard |

The ETF list scores each fund of the 3x pool by its speed (ATR % and intraday range against its norm), with
corrections from `etc/lists/etf_leverage_overrides.json`.

Each list's state is `lists/status/<list>.json`: the last try, the last success, the exit code, failures in a row,
the last message and source; `last_error` only while the list is failing (a success removes it and resets the
count).

## Commands

    osa_services lists build etf|premium|asset_names [--bars FILE] [--answers DIR] [--live] ...
    osa_services lists show LIST
    osa_services lists status
    osa_services lists night build|show [--recorded FULL_CSV] [--hot FILE] [--force] ...
    osa_services lists picks add|remove|list|expire TICKER [--reason TEXT] [--expires ...] [--size-factor F] ...

## The overnight list

`lists night build` (job `lists_night`, every 30 minutes) builds the overnight top 10 between 20:00 and 04:00
before a trading day, writes its site fragment `sip_daytrade_night.inc.html` and its chart
([SIP charts](sip_charts.md)). Outside the night it does nothing unless `--force`. Prices have no floor by default
(`night_news_min_price` 0, `night_min_price` 0: none).

The live planner (`night_provider.h`) reads only files the engine already writes and sends no request of its own:

* **overnight view:** the overnight venue's snapshots (`market/snapshots/boats/`, job `market_snapshots_boats`), the
  newest at or before the run and at most 15 minutes old; a stock in them trades overnight, its last trade since
  20:00 ET is tonight's quote;
* **after hours:** the market feed's 1-minute cache (`var/osa_sip/cache/mtf/<day>/`);
* **daily reads:** the SIP model's analysis of the daily cache (RSI_14, ADR_Pct, Direction, the Dip_P40 / Runup_P50
  profile);
* **levels:** the SIP lists' own after-hours plan (Session_Levels `daily`).

The news candidates are the engine's hot list built at the run ([News](news.md); a neutral item is never a
candidate). The overnight scan's movers (`news/hot/ah_watch/overnight_<evening>.json`, job `news_hot_boats`) join the
after-hours lists as "overnight mover". `--recorded` still replays the older program's own night run for parity. The
feeds-owner guard comes first.

## Hand picks

A hot pick is a ticker a person (or a feed) asks the SIP plan to look at. Each request is one line of
`picks/requests.jsonl` (append only, under a lock); `picks/active.json` is their fold: one pick per ticker, a
manual pick wins over a feed pick, and a manual remove keeps the feeds out of that ticker until its expiry.

### The pick feeds

Four writers add picks, each into `picks/` of the output root, through the same library (one append under the
lock, `active.json` refolded):

| Source | Written by | Pick |
|---|---|---|
| `finviz:premarket_gainers`, `finviz:gainers`, `finviz:afterhours_gainers` | `osa_services sip gather --live --run` (job `sip_gather`), after each published run of the production core, while `var/osa_sip_run_cpp/finviz_picks.on` exists in the output root (`finviz_picks.off` wins; neither: off) | the session's top `finviz_picks_max` (5) tradable gainers of the run's own gainers screen, priority 1; the feed's picks that left the top are removed |
| `manual:pm_trigger` | `osa_services news hot minute --live` (job `news_hot_minute`), premarket passes | the best `pm_max_fires_per_pass` (5) 1-minute trigger fires of a pass by dollars traded, at most `pm_max_picks_per_hour` (30) in any hour (counted from the picks folder) |
| `manual:gap_plan` | the same job, the 04:01 pass | every stock of the gap plan |
| `manual:news_hot` | `osa_services news hot list --live` (job `news_hot_list`, every minute) | an explode / up_lot entry of the hot list, 04:00 to 20:00 on a trading day, published at most 45 minutes before, not seen only from the enrich source, once a day per symbol and rule unless its score rose (`news/hot/wake_dedupe.json`) |

The three `manual:` sources are picks for the day at priority 3, so they win over a feed pick. `pm_pick`,
`pm_max_fires_per_pass` and `pm_max_picks_per_hour` can be set in `$OSA_PROD_DATA/news/hot_settings.json`; the news
hot picks' own settings are `etc/news_hot.json` (`wake_pick`, `wake_max_age_min`, `wake_enrich_apis`, `fast_from`,
`fast_to`). A replay (`--recorded`, or a run without `--live`) writes no pick. The gainers feed's tradable rules are
the older program's: the change floor (`finviz_picks_min_change`, 10 %), the price floor, the dollar volume floor
(`finviz_picks_min_dollar_volume`, 1,000,000), only the fast 3x ETFs of the effective list, and no fresh down news.
A ticker with an active pick of another source, or kept out by a manual remove, is skipped; a manual pick is never
touched. Parity: CTest `lists_picks`, `news_hot`, `sip_gather`.

## The top movers check

After each published run of the production core, each of the session's top 20 gainers
(`model_params.sip.finviz_check_top`) is held against what the run did with it (`cpp/src/data/market/sip_movers_check.cpp`):

| Outcome | Meaning |
|---|---|
| `listed` | on the day's or the session's list |
| `analyzed-not-listed` | scored; the reason gives the score and the first refusal |
| `screened-not-analyzed` | in the run's screens, below the analysis cut |
| `missed` | the five minute scan found it in the last 15 minutes, the run's screens do not hold it |

Each row also says whether the stock was tradable and if not, why. Files:
`screeners/sip/validation/finviz_check/<yyyymmdd>.jsonl` under the output root, and
`var/osa_sip_run_cpp/finviz_check_state.json` with the last run's counts, `missing_top10` (tradable, in the top 10,
not listed) and `warn` (not listed for two runs in a row); the run's report has the same under `movers_check`. The
file `finviz_check.off` beside the state turns it off. It changes no list and makes no request.

## The broker watch list (`osa broker watchlist`)

Pushes a SIP core's current picks to a broker watch list, as the older program did. It writes a **watch list only and
never places an order**: the transport sends only the six watch-list calls (list, create, read, add, remove,
re-sort) and refuses any other call before the bridge starts; the trading bridge refuses the watch-list calls. Code:
`cpp/src/brokerapi/api_watchlist.h`. **The public tree does not ship that broker's bridge program.**

* **Config:** `<core root>/etc/webull_watchlist.json` (the output root for production, `main`, and
  `<output root>/cores/<osa_core>` for a core's own lists); no file, nothing done for that core.
  `{"list": "OSA SIP", "top": 10, "pull": {"Today": "etc/max_price_exempt.txt"}}`: `top` 1-50; `pull` optionally
  writes the symbols of named lists to files under the core root (read only). Bad keys, credential-like keys, a pull
  path that is not plain and relative, and a pull of the pushed list itself are refused (exit 2).
* **Picks:** the list the core trades at that time (`sip_daytrade_top10_pre.csv` before 09:30, `sip_daytrade_top10.csv`
  to 16:00, `_post.csv` after), in `DT_Rank` order, each symbol once, the first `top`. The list is made exactly those
  picks in that order; with no picks file or no picks it is left as it is.
* **Gate** (before any key is read; the first "no" ends the run): no HALT, the owner's live switch for that broker at
  `view` or `on` (`$OSA_PROD_DATA/etc/broker_switches.json`), the broker network switch on, and the broker not disabled
  in `etc/feeds.json`. The keys then come from the process environment by name; every error text is redacted.
* **When:** in production a manager job runs it every minute 04:00-20:15 on trading days; the public `etc/jobs.json`
  has no such job. A core is pushed once per new picks file (path, size, time); a failed push is tried again 15
  minutes later.

      osa broker watchlist [--core NAME] [--force] [--dry-run]

  `--dry-run` prints the gate, each core's list and its picks only: no key read, no call, nothing written. Exit 0
  (pushed, nothing due, or the gate said no), 1 (a push failed), 2 (bad config or option).
* **Files:** `<core root>/var/osa_webull_watchlist/last.json` (the last ok push) and `attempt.json` (the last failed
  one); `$OSA_PROD_DATA/brokers/webull/live/watchlist_calls.jsonl`, one redacted line per bridge call.
* **Tests:** CTest `webull_watchlist` (a stub transport, no call).

## Parity

Each list is byte-equal to the older program's own files of recorded days (CTest `lists`, `lists_night`,
`lists_picks`).
