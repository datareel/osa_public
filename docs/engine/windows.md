# Windows

The engine has five desktop windows: the cockpit, the SIP window, the news window, the manual trade window and the
launcher. They are C++ programs built on a static wxWidgets 3.3, and they are optional: without wxWidgets the build
skips them and everything else, their model code and its tests included, still builds.

Python twin: [Windows](../gui.md)

## Rules

* All trading shown is virtual. No window talks to a broker or a data service, makes a network call, or starts or
  stops an engine process. The launcher starts the windows; that is its only process action.
* The windows re-read their files every 5 seconds. A missing file shows "no data", never an error. JSON lines files
  are read under a shared lock, and a torn last line (a write in progress) is skipped.
* The one window that writes is the manual trade window, and it writes only a request file that the manager checks
  through the core's own risk gate.

## Building

    cmake -S cpp -B cpp/build -DOSA_WX_CONFIG=/path/to/wx-config
    cmake --build cpp/build -j4

The programs go to `cpp/bin`: `osa_cockpit`, `osa_sip`, `osa_news`, `osa_manual_trade` and `osa_launcher`
([Install and build](install_build.md)).

## Common options

    --data=DIR        the engine's data root (default $OSA_PROD_DATA)
    --osa-data=DIR    the older program's data root, read only (default $OSA_DATA)
    --core=NAME       the core shown first (default: the registry's production core)
    --day=YYYY-MM-DD  the day shown first (default: the core's newest day)
    --tab=N           the page shown first
    --symbol=SYM      the ticker shown first
    --snapshot=FILE   write the window to a PNG once it has its data, then exit (the headless check)

## osa_cockpit

| Page | What it shows |
|---|---|
| Cores | one card per core: realized today, cash (and equity for a hold core), positions, working orders, fills, round trips, refusals, the manager's minute, the scorecard and the config status; every core's positions (side, the last price the core used, open P&L) and working orders; the alert log. **HALT** (asks first) is the same switch and audit record as `osa broker halt`; Resume lifts it. The manager line says stopped when its process is gone, and stale when `var/manager_status.json` is over 5 minutes old |
| Trades | one core's fills and round trips of a day, long and short; positions carried in from another day keep their cost, and a sale with nothing to match is listed as unmatched |
| Journal | one core's day by time: orders, fills, cancels, refusals, the model's decisions and config changes; a kind filter and a Symbol filter that follows one ticker through the day |
| Settings | the core's core.json as a form or raw JSON, with Check, Save, Reload, Disable core and Enable core |
| Hold | a TAM or FAM core's book: cash, equity, the last morning and evening steps, plans, positions and stops |
| Picks | the active hot picks and the manual removes |
| Report | the daily report: the production core, the regime, each core's scorecard and gate |
| System | readiness, the data services, alerts and the audit trail |
| Memory | an AI Trader core's memory versions and the selected version's notes (read only) |

**The settings rule.** Check and Save run the same loader the manager uses. A text the loader refuses is not
written: the reasons are shown and core.json stays as it was. An accepted text is written atomically and the manager
applies it on its next cycle; nothing is restarted. If core.json changed on disk after the page read it, Save refuses:
reload first.

## osa_sip

Read only; nothing in it fetches data. A plan is shown as one entry at its start price, one stop and its targets.

| Page | What it shows |
|---|---|
| Plan rows | the plan rows a core saw that day, the model's last decision about each ticker, whether it was entered, and its result |
| SIP lists | the day trade lists, with a Confidence column |
| Validation | the picks replayed on their bars (`sip_validation_<day>.csv`, written by `osa_services sip validate`) |
| Confidence | the SIP confidence model ([SIP confidence](sip_confidence.md)) |

## osa_news

Read only. The day's items come from the news store; only the bytes appended since the last read are parsed (every 2
seconds).

| Page | What it shows |
|---|---|
| Items | every item of the day, newest first, coloured by rating; items on the hot list in bold |
| Sources | the news status and each source's status: last success, last new item, failures in a row, next try |

Double-click on an item opens the manual trade window with its ticker. The news window writes nothing.

## osa_manual_trade

A ticket for any core: buy, short, sell, flatten, cancel, a new stop / target, or one of the owner's controls
(pause, resume, block, unblock, size). Buy, short and sell take shares or a dollar size, a limit (empty:
marketable), a stop (required for a day core's buy or short), a target and a note. Short is greyed out on a core
that sells nothing short (`allow_short` off) and on every hold core. For a hold core: sell (the whole position, at
the next 5-minute bar, or the next open when the market is closed), cancel, flatten, a new stop / target, the
controls, and a buy ticket on a core that allows manual buys ([Hold plans](hold_plans.md)). A position from a ticket
is marked "(manual)".

The window has no order logic. It checks the ticket (a known core with a valid, virtual core.json; a buy needs a
positive size and a stop under its limit, or under the live price when marketable) and writes one request,
atomically, to `cores/<core>/manual/requests/<id>.json`:

    {"schema": "manual_order/1", "id": "<stamp>-<tag>", "core": "<core>", "created": "<ISO time>",
     "action": "buy", "symbol": "ABC", "shares": 100, "limit": 10.0, "stop": 9.5, "target": null, "note": ""}

Check and Send also show notes on what is unusual about the ticket (`cpp/src/gui/manual_check.h`): HALT, a stopped
manager, an exchange halt, an old price, a limit far from the price, the session, the size and the cash. They refuse
nothing ([Operator commands](core_admin.md)). The price shown is the newest of the feed, the quote poller and the
core's last bar.

The manager runs it through the core's normal risk gate on its next cycle (the money limits, HALT and the one
position rule; the rules a plan row must pass, such as reward/risk or the widest stop, do not hold back the owner's
own order) and moves it to
`cores/<core>/manual/done/<id>.json` with a `result` (placed, refused, done or error, and the reason).

* **Day trading cores:** requests are taken in id order at the first minute the core trades after the request was
  written, and recorded in the day's `inputs.jsonl`, so a restart applies them again at the same minute. A request
  older than 30 minutes when the core reaches it is refused as stale. After a manual sell or cancel the core does not
  trade that ticker again that day.
  * `short`: the mirror of `buy` (the stop over the price, the target under it); only on a core with `allow_short`,
    and the risk gate also refuses a hard to borrow stock and one the core holds long.
  * `levels`: a new `stop` and / or `target` for a held position, long or short. The stop may be tightened or
    loosened (the decision says `"loosened": true`) but must stay on the losing side of the last price, a target on
    the winning side, else the request is refused ("sell instead"). A new target replaces both targets with one for
    the whole position; while the trailing stop runs only the stop can be set (decision `manual_levels`).
  * **The owner's controls** (`cpp/src/trading/owner_controls.h`), for new entries only: positions keep their exits,
    working entries stay and an order given by hand goes ahead. `pause` / `resume` (`session`: all, pre, regular or
    post), `block` / `unblock` (a `symbol`), `size` (`part`, over 0 to 1, for a `symbol` or every stock; the smaller
    counts; at least 1 share). They end with the day; a restart applies them again. An entry held back is placed when
    let go, as long as its plan still stands. The controls in force are in `manual/controls.json`, shown under the
    core's name in the window and by `osa order list`, and in the AI Traders' context (`owner_controls`).
* **Hold cores:** taken on the next manager cycle and recorded in `hold/steps.jsonl`. A part sale is refused.
  `levels` gives a held position a new stop and / or one new target for all of it (the orders follow at the next
  trading pass). The controls work as above, with no sessions (`all` only) and until they are lifted; a manual
  ticket is not held and keeps its own size.

Every manual action is journaled as a decision with `"source": "manual"`, and its fills are tagged `manual`.

## osa_launcher

One tile per app, from `osa_launcher.cfg` in the user's config folder (`osa/`), written from
`automate/osa_launcher.example.cfg` on the first run. A tile starts its program detached, with its output in the
launcher's log folder. `osa_launcher --list` and `--check` print the apps with no display.

## Files the windows read

Under the data root: `var/manager_status.json` (and `var/manager_ai_status.json` of the AI group's manager, when
split), `var/alerts.jsonl`, `cores/registry.json`, each core's `core.json`,
`var/status.json`, day folders (`journal.jsonl`, `decisions.jsonl`, `inputs.jsonl`), `hold/`, `manual/` and
`memory/`; `var/ready/latest.json`, `services/<service>/status.json`, `etc/feeds_owner.json`, `reports/` and
`audit/`. Under the output root: the picks, the SIP lists and the confidence files.

## Tests

`gui_models` checks the window models without a display. `gui_pages` and `gui_snapshots` draw the windows to PNG
files under a private headless display, only when the windows are built.
