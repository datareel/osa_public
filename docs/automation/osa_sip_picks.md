# Hot picks, the Finviz hot picks feed and the standing Finviz check

design rule 2026-11-05: "Just like the manual hot picks entry we need a finziv hot picks init"; "Also for the manual host
picks is the interface build for manual inputs?" (there was none: this adds it); "We need to add a check to get the
top gainers and loser from finviz and bounce that against our lists and update out learning databases".

Code: `python/osa_sip/osa_sip/picks.py` (store, run side, CLI), `finviz_picks.py` (feed, check, status, replay),
`picks_entry_gui.py` (the Tk tab); C++: `cpp/osa_sip_run/sip_run_select.h` (run_picks, add_picks),
`sip_run_lists.h` (mark_pick), `sip_run_daytrade.h` (hold_pick_slots), `cpp/osa_sip_inputs/sip_inputs.h` (picks.json),
`cpp/osa_manual_trade` (Picks menu). Tests: `python/osa_sip/tests/test_picks.py`.

## 1. One input: the picks store

    $OSA_DATA/picks/requests.jsonl    append-only request lines
    $OSA_DATA/picks/active.json       the requests folded, written atomically after every request

A dev core keeps its own under `<core root>/picks` (`--core NAME`). The folder is internal: nothing uploads it.

A request line: `id, ticker, side (long; short is recorded, not traded yet), reason, source (manual:<user> |
finviz:<screen>), created (US Eastern), expires (an ISO time or the end of a session: pre 9:30 | regular 16:00 | post
20:00 | day 20:00; past it: the next weekday's), expires_at (resolved), size_factor (0.1-1; above 1 only up to the
trade setting pick_size_factor_max, applied by the trader), sessions (pre / regular / post), priority (0-9, higher
first; manual default 5, feed 1), action (add | remove)`.

The fold, in file order: an add enters the pick; a remove by `--id` drops that pick, a remove by ticker drops the
ticker's picks (a manual remove: every source's, a feed remove: its own source's only). A manual remove also keeps the
feeds out of that ticker until the remove's own expiry (default the end of the day); a later manual add brings it
back. One pick per ticker: **a manual pick always wins over a feed pick and a feed never overwrites it.** Expired
picks drop out.

### The CLI (prints only, needs no key)

    automate/osa_sip_picks.sh add TICKER [--reason TEXT] [--expires day|pre|regular|post|2026-11-05T15:30]
                                         [--size-factor 0.5] [--sessions pre,regular] [--priority 7] [--user personal]
    automate/osa_sip_picks.sh remove TICKER        (or --id ID; --expires: how long the feeds stay out)
    automate/osa_sip_picks.sh list [--all] [--json]
    automate/osa_sip_picks.sh expire               (fold again; active.json drops the expired picks)
    automate/osa_sip_picks.sh --core NAME list     (a dev core's own picks)

### The windows

- Tk manual trade window (`automate/osa_manual_trade_gui.sh`): a **Hot picks** tab (add with reason / until /
  sessions / size factor / priority, remove the selected, every active pick manual and from the feeds, the tickers a
  manual remove keeps out) and an **Add hot pick** button on the New trade form (opens the tab with its ticker).
- wx `cpp/bin/osa_manual_trade`: menu **Picks > Add hot pick...** (Ctrl+H; ticker from the ticket, reason, until,
  size factor) and **Picks > List hot picks**; both run `automate/osa_sip_picks.sh` for the window's core.

## 2. The SIP run reads it

- The run records the picks active at its time: `pipeline.read_picks` (live: `picks.for_run`; a snapshot run: the
  recorded ones, plus a dev core's own when the run is a dev core's), the snapshot's `picks`, the run inputs folder's
  `picks.json` (Python `run_inputs.write`, C++ `osa_sip_inputs`: the same file, from the Python gather's picks
  (`picks_entries`) or from an `active.json` (`picks_file`, filtered at the run's time)). `OSA_SIP_PICKS=off` = none.
- `select_symbols` / C++ `select`: the picks of the run's session, side long, join the analysis after the news hot
  list (Source `Hot pick` when no screen found them).
- Each analyzed pick row: `Pick_Id, Pick_Source, Pick_Reason, Pick_Size_Factor, Pick_Priority` (`mark_pick`).
- Day trade lists (`daytrade.build`, `session_list`, C++ the same): picks always get their 5 minute bars, the
  technical gate sees them whatever their score, their price floor is a gainer's (`gainers_min_price`), and up to
  **sip.pick_slots (3, a live param)** picks that are not on the list on their own hold a spot (`Pick_Slot`),
  manual first, then priority, then score, if they have a plan, passed the gate, score at least
  **sip.pick_min_score (0)** and have no fresh down_lot / dumped news. The 3x ETF rule drops an ETF pick before.
  A pick already on the list uses no spot. The session lists hold their own spots (the day list's mark is dropped).
- CSVs: the `Pick_*` columns are in the internal twins (`var/internal/...`) and the archives; the public files drop
  every `Pick_` column (`storage.public_frame`, C++ `public_table`).
- Trader (`broker/planner.py`, `trader.py`): a pick's entry is sized by `pick_size_factor(row)` = its
  Pick_Size_Factor, at least 0.1, at most the trade setting **pick_size_factor_max (1.0)**, before the plan's position
  cap; its score floor is **pick_min_score (0)** instead of min_day_trade_score / ext_min_session_score (its list spot
  already passed the gate). The deny list, the 3x ETF guard, the human controls (block, size, pause), the news gate
  and every other entry rule still apply.

Python == C++: `tests/test_picks.py RunParity` (selection, day list and session list field by field, the C++ gather's
picks.json byte for byte) and the replay below.

## 3. The Finviz hot picks feed (default OFF)

Runs inside every **production** SIP run right after its publish (`cli.main -> finviz_picks.after_run`, still under the
run lock). Why there and not a cron line: it can never overlap the run's own Finviz screens, it follows the SIP
manager's tiered cadence (every run 4:00-20:00) with no cron line or lock of its own, it uses the run's own token
(the SIP wrapper's `osa_keys.sh finviz`, environment only) and the check compares against the lists that run just
published. Dev cores and snapshot runs never call it. It never fails the run (errors are logged).

Finviz requests: **2 a run** in pre-market and regular hours (the session's top gainers, then its top losers: the
overview export of every exchange in one request, sorted by change; before 9:30 the change is the pre-market move),
**1** after 16:00 (the after-hours view: After-Hours Change / Close / Volume give both sides). One after the other.
The token never reaches an argv, a file or a log (an error text is scrubbed).

The feed's picks are the session's top **sip.finviz_picks_max (5)** tradable gainers now: up at least
**sip.finviz_picks_min_change (10 %)**, priced at least **sip.finviz_picks_min_price** (-1 = the run's
gainers_min_price, 0.01 in production: LABT traded at $0.33 on 11/05), at least
**sip.finviz_picks_min_dollar_volume ($1M)** traded (price x the export's volume), the 3x ETF rule, no fresh
down_lot / dumped news (the run's hot list and rows), not held in today's trader ledgers (paper / live; the trader's
own skip_account_held covers the owner's positions). New ones are added as `finviz:<screen>` (premarket_gainers /
gainers / afterhours_gainers) with the reason (rank, change, volume, price), sessions = this session, expiry = the end
of this session; the feed's own picks that left that top are removed (a feed remove never touches a manual pick). A
ticker with a manual pick, or kept out by a manual remove, is skipped and does not count.

Switches: **on** = `OSA_FINVIZ_PICKS=on` or the file `$OSA_DATA/var/osa_sip_run_cpp/finviz_picks.on`; **off** (wins) =
`OSA_FINVIZ_PICKS=off` or `finviz_picks.off`. Default OFF: the owner turns it on.

## 4. The standing Finviz check (default ON)

The same step, every production run: the top **sip.finviz_check_top (20)** Finviz gainers AND losers of the session
against the run, each with an outcome: `listed` (on the day or this session's list), `analyzed-not-listed` (its SIP
score and technical refusal), `screened-not-analyzed` (in the universe or gainers screen, below the analysis cut),
`missed` (in neither), whether it is tradable (the feed's rules without the change floor) and why not.

    screeners/sip/validation/finviz_check/<YYYYmmdd>.jsonl     every row of every run
    screeners/sip/validation/finviz_check/learning.jsonl       labeled samples for the validators / regressions:
                                                               gainers long_candidate (tradable) / not_tradable,
                                                               losers long_avoid now (short candidates later)
    $OSA_DATA/var/osa_sip_run_cpp/finviz_check_state.json      the last run: counts, the tradable top-10 gainers not
                                                               listed, how many runs in a row each was not

The folder is never uploaded (`--exclude=finviz_check` on the screeners / validation uploads). `osa_ctl.sh check` and
the process checker show **INFO** rows (the feed switch, the counts) and **WARN** when a tradable Finviz top-10 gainer
was not on our lists for **2 runs in a row**. Off: `OSA_FINVIZ_CHECK=off` or the file `finviz_check.off`.

## By hand, status, replay

    automate/osa_sip_finviz_picks.sh status
    automate/osa_sip_finviz_picks.sh run [--feed on|off] [--check on|off]     the latest production run (between runs)
    automate/osa_sip_finviz_picks.sh replay --day 20261105 --from 0400 --to 0959 [--work DIR] [--json]

The replay is offline: each recorded production snapshot's market-wide gainers stand in for the Finviz table, the
feed writes picks into `<work>/picks_root`, the next snapshot runs with them (the Python lists and the C++ lists,
compared) and each pick's fate is printed (listed / the gate's refusal / no free spot / not recorded). A pick the
production run never analyzed has no recorded bars, so a replay cannot list it (a live run fetches them).

Replay of 11/05 04:00-09:55 (22 snapshots): ZNB, AEHL, ELPW picked from 04:30, LABT from 08:30, FLYE from 09:15 and
listed from the next run (AEHL held a pick spot on the pre-market list from 05:00, LABT from 08:45 - production listed
neither before 09:26), C++ lists == Python lists on every snapshot.
