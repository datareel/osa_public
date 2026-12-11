# osa_cockpit

One window that shows where every account stands and what every trader is doing to make money, in real time
(native wxWidgets, static wx 3.3.4, no Python). Read only: it never places, cancels or changes anything.
Internal only: none of this goes to the public website.

**One core at a time**: at the start the cockpit asks which SIP model core to monitor (production preselected:
Enter takes it; `--core=NAME` skips the question) and the Core picker under the cards switches. Production shows the
live account (always first, a red REAL MONEY card, its rows tinted red), paper and the night trader; a dev core its own
account. On top, **Are we making money?**: production's live P&L today / week / to date with the verdict (NOT TRADING
LIVE YET until the live ledger has trades), and the models making money on paper, best first.

**Accounts** (found from their ledgers): production paper and live (`trading/webull/<mode>/<day>.jsonl`), the night
trader (`trading/webull/paper/night/<evening>.jsonl`; before an evening starts it keeps the last night) and each dev
core's account (`cores/<name>/trading/webull/<run mode>/<day>.jsonl`). The names are osa_ingest's `by_source` keys:
`paper`, `live`, `paper-night`, `core:<name>`.

- **Clock bar** (beside the Core picker): the time (ET, seconds) and session, and when each source last changed:
  each ledger, the SIP quotes, runners.json, the news object database's heartbeat, the scorer and the window.
- **Lists stale banner**: a red line over everything while the stale-list alarm (osa_list_alarm.sh, every 5 minutes:
  $OSAvar/osa_monitor/list_alarm.json, 15 minutes fresh) warns: the SIP list or the gainers scan stale, or a SIP run crashed.
- **Export journal...** (Core bar): automate/osa_journal_export.sh --day DAY --core CORE (read only) writes the shown
  day's journal as a .docx (Google Docs: File > Open > Upload); the window shows the file and offers its folder.
- **Cards**: all accounts today (closed + open) and to date since 10/26, then one per account: today's P&L, to date,
  wins and losses, the day target and the week's goal, and the trader's pulse (seconds since its last cycle; STALE
  past 5 minutes in trading hours; KILLED with the reason). The live account has a red frame.
- **Positions now**: every account's open positions with live P&L (SIP quotes), stop, T1 and the working exits.
- **Working orders**: every account's working orders with their age.
- **Doing now**: each trader's tickers right now, holding first, then buys working, watching (the buy, stop and T1
  it waits for), refused (the rule and how many times), cancelled, closed.
- Tabs:
  - **Gainers now**: the Alpaca SIP gainers scan's latest top movers (screeners/sip/gainers/alpaca_gainers.json,
    kept in the object database as KIND_SCAN_GAINERS): move, price, $ volume, spread, whether it passed the $ volume
    floor, and what our trader did with it ("not on our list" when nothing).
  - **Hot news**: the news hot list now (KIND_HOT_STATE), each item's rating, check and what our trader did.
  - **Runners**: every runner the detector listed today (the realtime object database's runner snapshots, else
    `news/hot/runners.json`), whether an account is in it, and if not what each trader did with it.
  - **Buys & sells**: every buy and sell that filled since 10/26, newest first: shares, price, value, what it was
    (entry, target, stop, flatten), the P&L of a sell, the model.
  - **Round trips**: every round trip of every account since 10/26 with its model and its **cause** (target hit,
    stopped out, entry broke its stop, flattened, plus the entry mode and entry state).
  - **Entry types**: each account's entry types (entry_levels.entry_type: plan_limit, runner_hod, list_runner_hod,
    runner_pullback, list_runner_wide, news_play, news_slot, surge_slot, news_pick, night_news; older ledgers by the
    trader's fallback rule, broker/trader.py entry_types) side by side: trades, wins, win rate, today, to date, per
    trade, green days and the last days. Round trips and Buys & sells carry the type too.
  - **Models**: per account and per model (account + book + entry session, e.g. `paper · SIP list · Day`): trades,
    wins, losses, win rate, net to date, today, average win / loss, best, worst.
  - **Winners & losers**: the 25 best and 25 worst closed trades with their causes.
  - **Missed picks**: session list picks (`sip_session_scores.json`) no account entered, with the list's outcome and
    every reason a trader gave (red: a missed winner).
  - **Rule scorecard**: per trader rule, how the refused stocks did afterwards: saved (would have lost), cost
    (blocked a winner), flat, % right, the average best and last move after the refusal, today's count and the
    biggest misses. Capacity rules (positions, cash, size) are marked apart from the rules that judge the stock.
  - **Refusals today**: each refusal with the price then, the best / worst / last move after and the verdict.
  - **Days**: each account's days with the cumulative net.

The round trips use the trader model the other windows use (`osamon/trader_model`); on 2026-11-02 the paper account
to date (-$1,146.55, 11 won, 13 lost since 10/26) matched `osa_trades --dump` to the cent.

## The scorer (python, automate/osa_sip_journal.sh)

The scorecard, the refusal follow-ups and the missed picks come from `python/osa_sip/osa_sip/journal.py`
(`automate/osa_sip_journal.sh`, every 5 minutes from cron while the traders run). For each refusal (the first of an
account, ticker and rule in a day) it takes Alpaca SIP minute bars (the market data key) and asks: from the price at
the refusal, did a buy hit its target (the trader's Sell_Target_1, else +5 %) before its stop (Stop_Exit, else -3 %)?
Neither hit yet: judged by the last price (2 % either way, else flat). It writes `$OSAvar/osa_monitor/journal/`
(`refusals/<day>.json`, `missed/<day>.json`, `scorecard.json`, and the bar cache of finished days in `bars/`); a
finished day is scored once. From 10/26 to 11/02 the first run took 9 s.

## The object database

`osa_ingest` (cpp/osa_ingest) writes every trader ledger line into the realtime day databases as `KIND_TRADE_EVENT`
records (by_source keys: the account and `ev:<event>`) and the session list replay (`sip_session_scores.json`) as
`KIND_PICK_REPLAY` snapshots, so every trade event is in the DataReel OODB as it happens:
`osa_ingest --dump 2026-11-02 --source paper`, `--source ev:refused`, `--source snapshot:replay`. The cockpit
reads the runner snapshots from it; the ledgers stay the raw record it rebuilds from.

```
osa_cockpit                         # today, following the date
osa_cockpit --day=2026-10-30
osa_cockpit --dump                  # every section as text (no window)
osa_cockpit --tab=5                 # open on the rule scorecard
osa_cockpit --var=DIR               # another $OSAvar (the object database and the journal)
```

Build: `cmake --build cpp/build --target osa_cockpit` (a full build rewrites the committed GUI binaries). Tests:
`python3 -m unittest tests.test_journal` (from python/osa_sip; the cockpit dump case runs when cpp/bin/osa_cockpit
exists).
