# Window models

The engine has a few windows: the cockpit, the SIP window, the news window, the manual trade window and a launcher.
The twin has their models only: data in, rows and text out, with no toolkit code. A window built on them only draws
the rows. The tests run them with no display.

Production engine: [Windows](engine/windows.md)

Code: `python/osa/gui/model.py`, `python/osa/gui/pages.py`. Tests: `python/tests/test_gui_models.py`, `python/tests/test_gui_pages.py`.

## The rules every reader keeps

- **Read only.** A reader never writes. The few writes are named below.
- **Fail safe.** A missing file is a note ("no data"), never an error. JSON lines are read with the torn last line
  skipped.
- **One owner per file.** Each reader goes through the module that owns the file (the plan book through the hold
  source, the picks through the lists package, the AI memory through its store opened read only).

## The cockpit (model.py)

| Part | Reads |
|---|---|
| core cards | `cores/registry.json`, each `cores/<c>/core.json`, `cores/<c>/var/status.json` |
| manager line | `var/manager_status.json`, `var/manager.pid` |
| readiness line | `var/ready/latest.json` |
| alerts | `var/alerts.jsonl` |
| a day's trades and journal | `cores/<c>/<day>/journal.jsonl`, `decisions.jsonl`, `inputs.jsonl`, `summary.json` |
| config journal | `cores/<c>/var/config_journal.jsonl` |
| SIP plan rows and report CSVs | the stock project's SIP report and validation files, read only |
| manual tickets | `cores/<c>/manual/requests/` and `manual/done/` |

## The pages (pages.py)

Most pages are an `InfoTable`: the columns, the rows, a detail text per row and a note line.

| Page | Reads |
|---|---|
| Hold | `cores/<c>/hold/book.json` and `status.json`, and the plan book |
| Picks | `<output root>/picks/requests.jsonl` and `active.json` |
| Confidence | `screeners/sip/validation/sip_confidence.json` and `sip_session_scores.json` |
| Report | `reports/report_<day>.json` and `.txt` |
| System | `var/ready/latest.json`, `services/<s>/status.json`, `var/alerts.jsonl`, `audit/<day>.jsonl` and the chain check |
| Memory | `cores/<c>/memory`, through the AI memory store opened read only |
| News | the twin's news store or the stock project's news store, read as it grows; the hot list; the news status files |

## The only writes

- **The settings form.** `save_core_text` and `set_core_enabled` check the text with the same loader and rules the
  manager uses (the folder name, virtual only) and write it atomically. A refused text leaves the file as it was. The
  manager picks the change up on its next cycle; nothing restarts.
- **A manual order.** `write_manual_request` writes one `manual_order/1` request file atomically to
  `cores/<core>/manual/requests/<id>.json`. The manager runs it through the core's risk gate on its next cycle and
  moves it to `manual/done/<id>.json` with the result. The window never talks to a broker.
- **The Picks page.** Add and remove append one request line, exactly as `osa_services lists picks add|remove` does.

The AI memory is read only here. A rollback is the command `osa ai memory rollback CORE VERSION`, which the page
shows and does not run.

## Manual orders

A request (schema `manual_order/1`) is taken in id order at the start of the next minute the core trades. Actions:

| Action | What |
|---|---|
| `buy` | shares or dollars, a limit (none: the last price), a stop (required), a target (optional) |
| `short` | a short sale on a core with `trade.allow_short`: as a buy, its stop over the price and its target under it (A481) |
| `sell` | all or part of a position the core holds, long or short, at a limit or the market |
| `cancel` | the ticker's working entry orders |
| `flatten` | every position and working entry of the core |
| `levels` | a held position's new stop, new target or both (A485) |
| `pause`, `resume` | no new entries for the whole core, in all sessions or one (`pre`, `regular`, `post`; a TAM or FAM core: all) |
| `block`, `unblock` | no new entries in one stock |
| `size` | new entries at a percent of the usual size, for the core or one stock (100 = full again) |

The request builder (`build_manual_request` in `python/osa/gui/model.py`) refuses what cannot be a request, with the
engine's texts, before anything is written; a day core's ticket only from 04:00 to 20:00 ET on a trading day (A450). A
buy or short with no limit is checked against the live price from the saved files (`python/osa/gui/manual_check.py`:
the price feed's bars, the quotes or the core's own last bar, whichever is newest). `osa order` writes the same
requests from a command line. After a manual sell or cancel the model does not enter that ticker again that day. See
`python/osa/cores/manual_orders.py` and `python/osa/trading/owner_controls.py`.

## Not in the twin

The windows themselves, their icons and the launcher.
