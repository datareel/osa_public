# osa_news

OSA monitor view of the OSA news database (python/osa_news), live, as a native wxWidgets window (static wx
3.3.4, no Python). Read only.

Every second it reads the day from the news object database (cpp/bin/osa_ingest: `$OSAvar/osa_monitor/realtime/
<day>`, or `archive/YYYY/MM/DD` for an older day) up to its commit point (the commit block's sequence, never file
times): the items, the hot list (the day's last `KIND_HOT_STATE` snapshot of `news/hot/hot_list.json`; a day
written before the snapshots existed: its hot events), the news manager's state (`KIND_NEWS_STATUS`) and the
runners (`KIND_RUNNERS`). The day picker lists the database's days and the news store's. Only when a day has no
database, or today's writer is down (no beat for 10 s), does it read the day file (`news/store/YYYY-MM-DD/
news.jsonl`) and the JSON files; the status bar says which (`osa_news --dump` prints it on stderr).
`cpp/osa_news/test_osa_news_db.py`: the database and the JSON give the same dump, a day without snapshots uses its
hot events, and a reader dumping while the writer follows sees whole, growing data.

- **The list**: every item of the day, newest first: time (US Eastern), session (pre-market, day, after hours,
  overnight), tickers, rating, kind (news, filing, press release, analyst, halt), headline, publisher, the news
  APIs that had it. Coloured by the six ratings: explode (bright green), up_lot (green), up_little (plain),
  down_little (amber), down_lot (red), dumped (dark red). Hot list items are bold on a shaded row with their
  instant check ("HOT confirm -> up_lot").
- **Filters**: day, rating, source (news API), session, ticker (prefix), hot only.
- **Details** of the selected item: title, time, symbols, kind, tags, rating and its rule and confidence,
  publisher and sources, summary, link; for a hot item its liquidity, when it was seen, and its check
  (verdict, rating after the check, points and reasons, the quote and VWAP).
- **Status bar**: the news manager (host, polling or why not, items and hot items today) and the latest
  runners.

**The queue** (2026-11-01): the **Queued** box (`--queued`; `--queued --dump` prints it as CSV) shows the
weekend / holiday queue instead of the day's items: the hot list entries read while the market was closed
(overnight, the weekend, a holiday) in the last 7 days, **queued** with their recheck (the next trading day's
4:00), and those rechecked in the last day, **fresh** (from 4:00) or **dropped** (the check no longer rates
them hot). Columns: seen, ticker, rating -> rating after the check, state, headline, confidence, sources,
recheck. The status bar counts the entries waiting for 4:00. Holidays come from the SIP manager's config.
The news manager opens the queue at 03:58 (queue_open_at), with the items fresh from 4:00:00, so SIP's
4:00:00 run finds them; a second pass at 4:00 takes what came in between and asks SIP for a run.
`cpp/osa_news/test_osa_news_queue.py` checks the states.

**Orders from the news** (2026-10-31): double-click (or Enter on) an item to open the manual order
window for its ticker on Buy. The **Buy long** and **Sell short** buttons, and the right-click menu, do
the same for the selected item. The ticker is the one the item is about (its `subjects`), else its
symbol; an item about several asks which. The window is `osa_manual_trade` next to `osa_news` in
cpp/bin (`--ticker=SYM --side=long|short`, plus `--data` when osa_news has another data root), else the
Tk window (`automate/osa_manual_trade_gui.sh gui --ticker SYM --side long|short`). It starts as its own
process and only starts filled in: its checks, warnings, live refusal and confirmation are unchanged,
and osa_news never places an order. Sell short opens the window on its Sell short tab: a short ticket needs a
margin account (the short gate greys it with the reason on a cash account; see cpp/osa_manual_trade/README.md).
The row menu's `Chart trade` opens the window's chart only view (`--view=chart`). The status bar's third field shows what was started,
or why nothing was. The article opens from the right-click menu or from its link in the detail pane.
`--test-trade=ROW:long|short` runs the double-click / Sell short on that row and prints the command line
(cpp/osa_news/test_osa_news_trade.py, with a stub order window).

**The object database** (2026-10-31): when the day has an OSA realtime object database
(`$OSAvar/osa_monitor/realtime/<day>/`, written by `cpp/bin/osa_ingest`; `cpp/osa_ingest/osa_db_reader.h`) and its
writer is alive (or the day is past), the items come from it, checked every 250 ms through its commit block;
otherwise from the day file as before (also when osa_ingest stops: the view goes back to the day file by itself).
The status bar and `--dump` say which. Both give the same list (checked on 10/29, 10/30 and 10/31: identical
`--dump` output).

**No flashing** (2026-10-31): the list is virtual (`wxLC_VIRTUAL`, rows drawn from the window's own row list).
A poll that brings no new item and no hot list change touches no row: the news manager rewrites its state file
every second and osa_ingest beats its commit block, and those only change the status bar, and only when its text
changes. New items are inserted (the new count and the rows on screen redrawn once, inside Freeze/Thaw), a
changed hot entry redraws its own row, and the selected item stays selected and the top row stays on top unless
the list was at the top. GTK overlay scroll bars repaint a scrolled list many times a second, so the window
starts with `GTK_OVERLAY_SCROLLING=0` unless it is already set. Before this, every poll that saw the state file
change deleted and re-inserted every row (about 6,000 a second on 10/31).
`--count-for=SECS` prints what the list did over SECS seconds (from 3 s after the start, with row 300 selected
and row 200 on top). Checked 2026-10-31 on a copy of the day (6,015 items), headless, the state file rewritten
every second: 60 s with no news gives 0 table updates and 1 list repaint from the object database and from the
day file; 200 new items over 10 s give 41 updates, 200 rows inserted, 124 repaints, selection and top row kept.

```
osa_news                              # today, following the date
osa_news --day=2026-10-30 --rating=down_lot
osa_news --hot --ticker=XRX
osa_news --source=sec --session="After hours"
osa_news --dump                       # the filtered items as CSV, no window
osa_news --snapshot=news.png          # the list as a PNG, then exit
osa_news --count-for=60               # count table updates and repaints for 60 s, then exit
osa_news --data=DIR                   # another OSA data root
```

Built by `cpp/CMakeLists.txt` with the other monitor GUIs (`cmake -S cpp -B cpp/build && cmake --build
cpp/build -j`) into `cpp/bin/osa_news`. Checked 2026-10-31: RHEL 10 (GCC 14) and RHEL 9 (Rocky Linux 9
container `osa-build-r9`, GCC 11.5, CMake 3.31, the static wx 3.3.4 RHEL 9 build mounted at its prefix /wx):
both build with no warnings and `--dump` reads the same news. The committed binary is the RHEL 10 build.
