# osa_settings

osa_prod's settings windows, native (wxWidgets, static wx 3.3.4 like the other C++ windows): every SIP process
manager, SIP trader (paper and live, every broker of the API stack), SIP trader API, news queue and news hot list
setting of the production core. The window is the 11/10 C++ settings window (osa-settings-cpp 055f5b3); personal
11/23/2026: the settings windows in PROD, with no Python: its settings service is C++ too (osa_settings_service).

| | |
|---|---|
| Status | production |
| Language | C++17 (the window: wxWidgets; the service: no GUI) |
| Builds | `osa_settings` (with a static wxWidgets), `osa_settings_service`, `osa_settings_model_test` -> cpp/bin |
| Runs from | osa_launcher (the Settings tiles), the GNOME menu (automate/osa_desktop_files.sh), by hand |
| Reads | the settings files (below), the change history, the trader ledgers and the SIP manager's run history (impact, read-only) |
| Writes | a settings file on Save / Restore only (backup first), the change history db/settings/changes.jsonl |

```
cpp/bin/osa_settings --window=sip        # SIP Settings (the SIP process manager)
cpp/bin/osa_settings --window=trader     # SIP Trader Settings (paper and live, every broker)
cpp/bin/osa_settings --window=api        # SIP Trader API Settings
cpp/bin/osa_settings --window=news       # the news queue (news manager) and the news hot list
cpp/bin/osa_settings                     # every tab
cpp/bin/osa_settings_service --check-defaults   # the catalog's defaults against osa_prod's own
```

## The files

| Tab | File | Read by |
|---|---|---|
| Paper / Live trader (each broker) | $OSA_DATA/trading[/<api>]/trade_settings_<mode>.json | the trader, every cycle |
| API | $OSA_DATA/trading/<api>/api_settings.json | the trader, when it connects |
| SIP process manager | $OSAetc/osa_sip_manager/config.json | the SIP manager (reload) |
| News queue | $OSAetc/osa_news_manager/config.json | the news manager (reload) |
| News hot list | $OSA_DATA/news/hot/settings.json | the news manager (reload) |

## The settings service (osa_settings_service)

The window reads the files and the history itself to show them; every check, save, restore and impact number comes
from the service, a child process speaking one JSON request / answer per line (the protocol of osa_public's
settings_service.py). A check is the catalog's ranges and the cross-setting rules (settings_store.py's, ported), and
a save also runs the program's own loader on the exact text it writes: the trader's `settings::load` (strict,
cpp/osa_trader/settings.h), the SIP manager's `sip::load_config` and day planner, the news manager's
`news::load_config`. A save is refused when the file changed on disk since it was loaded; it backs the file up to
db/settings/backups/<tab>/, writes it atomically (its mode kept) and appends a change record to
db/settings/changes.jsonl: the same store and record as osa_public's Python, so either side's history restores.

The catalog (labels, help, ranges, groups, the analyzer options) is settings_catalog_data.h, generated from
osa_public's Python by gen_settings_catalog.py (a development tool; osa_prod never runs Python). The trader's,
the SIP manager's and the news manager's defaults are checked against osa_prod's own (`--check-defaults`).

## Files

| File | What it is for |
|---|---|
| osa_settings.cpp | the window: tabs, groups, editors, impact panel, save dialog, change history and restore |
| settings_model.h/.cpp | no GUI: the description, the files as read, values as text, Python's JSON text, the history |
| service_client.h/.cpp | the service child process (JSON lines) |
| osa_settings_service.cpp | the settings service in C++ (checks, save, restore, impact) |
| settings_catalog_data.h | generated: every setting and group (gen_settings_catalog.py) |
| gen_settings_catalog.py | writes settings_catalog_data.h from osa_public (run by hand on a development checkout) |
| settings_model_test.cpp | the model's text and parsing cases |

Tests: cpp/osamon/test_gui_start.sh (versions, --check-defaults, describe and check, every window's snapshot). On
11/23/2026 the service's checks and file text matched osa_public's settings_store on copies of every production
settings file and on bad edits (errors and warnings word for word), and save / stale refusal / bad save refusal /
restore were run on the copies (the Python history reads the C++ records).
