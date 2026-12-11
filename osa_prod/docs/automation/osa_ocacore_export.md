# The ocacore.com site export (osa_cores.json)

personal 12/04/2026 approved the ocacore.com live cores ("lets proceed with all recommendations"): the home page's
**Live AI trader cores** strip and the **OSA trader model cores** panel at the top of https://ocacore.com/stocks/ draw
OSA's cores from one small JSON file that OSA writes and uploads. The format is the shared contract
`ocacore-site/1` in the websites repo, `tools/ocacore/SITE_EXPORT_CONTRACT.md` (OCA writes the same shape).

| | |
|---|---|
| Status | built 12/04/2026 (branch ocacore-site-export-20261204); the manager jobs start when the SIP manager is restarted on the new build |
| Tool | automate/osa_ocacore_export.sh -> cpp/bin/osa_ocacore_export (cpp/osa_ops/osa_ocacore_export.cpp) |
| Writes | `$OSAdata/ocacore/osa_cores.json` (atomic: `.tmp` then rename); `$OSAvar/osa_ocacore_export/` (run lock, remote_dir_ok) |
| Uploads | just that file to the server's `/home/webuser/osa_data/ocacore/` (automate/osa_upload.sh, never `--delete`; never `osa_data/site/`, where the website writes `osa_site_settings.json`) |
| Run by | the production SIP manager's daily jobs: `ocacore_export` every 10 minutes on market days (the script works 04:00-20:15 ET, else exits at once) and `ocacore_export_close` at 20:40 with `--force` (after the flatten and the 20:35 scoreboard). The manager's node gate: the active node only |
| Off switch | `OSA_OCACORE_UPLOAD=off` in `~/.config/osa/alerts.env` (the file is still written); `$OSAvar/osa_upload.off` pauses every OSA upload |
| Config | `$OSAdata/etc/ocacore_site.json`: code names, the AI trader core and the AI switch (below) |
| Tests | automate/tests/run_osa_ocacore_export_tests.sh (scratch root; fail closed, code names, the prod core switch, the AI switch, the leak check; runs the website's own reader and panel when php and a websites checkout are there, `OSA_WEBSITES_REPO=` picks one) |

## The cores

personal 12/10/2026: OSA is research that shows **rule based trading side by side with AI trading**, with the same layout
as OCA (/crypto/) and OOA (/options/). The public file (no `--cores`) has two traders, each published **only under its
code name**; the real core names stay private.

| key | site label | source | starting cash |
|---|---|---|---|
| `sip_rules` | SIP Rule Based Trader: *code* | the registry's production core (`cores/registry.json` `"production"`); its book is the main root, `trading/webull/paper` | `goal_base_capital` from `goal_start` (trade_settings_paper.json, the AGBRF capital) |
| `tam_rules`, `fam_rules` | TAM / FAM Rule Based Trader: *code* | the production core's hold books (personal 12/10/2026): hold manager core `main`, published only when `etc/osa_hold_manager/<model>.json` has `"trader_main": true` (virtual only); `trading/webull/virtual_<model>/account.json` + `trading/webull/virtual/hold_<model>/book.json` | the account's `start_cash` (`trading/hold_settings_<model>.json` `virtual_cash`: TAM 50K, FAM 100K, as the AI cores) |
| `sip_ai` | SIP AI Trader: *code* | the site config's `ai_core` (`cores/<ai_core>/trading/webull/<run_mode>`) | the core's `account.json` `start_cash` |

| `tam_ai`, `fam_ai` | TAM / FAM AI Trader: *code* | the same AI core's hold books (`cores/hold/<model>/<ai_core>`), the same code name | `account.json` `start_cash` |

Order: the rule based traders (SIP, TAM, FAM), then the AI traders, as on /crypto/. A model with no data yet (for
example the production hold trader before its first pass) is left out until it has an account.

Internal keys (`--cores` only, for tests and private checks; never in the public file): `sip_claude_code_ai`,
`sip_gemini_ai`, `tam_claude_code_ai`, `fam_claude_code_ai`, `tam_gemini_ai`, `fam_gemini_ai`.

## The site config: code names, the production core and the AI switch

`$OSAdata/etc/ocacore_site.json` (`--config FILE` overrides) is the **single source** of the code names and the AI
switch. It is in `osa_data/etc`, so the DRCM rsync copies it to the backup node.

```json
{
  "show_ai": true,
  "ai_core": "ai_core_a",
  "code_names": {"public": "phobos", "personal": "tshark", "ai_core_a": "deimos"}
}
```

- **code_names** (personal 12/10/2026): `public` (the production rule core) = **phobos**, `ai_core_a` (the AI
  core) = **deimos**, `personal` = **tshark** (the same code name as on OOA). OSA's AI core is deimos on /stocks/; mako
  stays OOA's. Real core name -> public code name. 1-24 letters, digits, spaces, `_` or `-`, starting with a
  letter or digit; never a real core name and never an AI model or vendor name. Give every core that may become
  production a code name.
- **Switching the production rule core** (`osa_core promote NAME`) switches the published code name on the next export:
  no code change, no site change. Example: promoting `personal` publishes "SIP Rule Based Trader: tshark".
- **Fail closed**: a core with no valid code name is **not published at all** (the run's log says
  `not published: sip_rules (no code name)`), never under its real name. No config file = nothing published. An AI
  production core (its core.json `agent.enabled`) is never published as the rule based trader, and `ai_core` can be
  neither the production core nor the author's.
- **show_ai**: `false` turns the AI trader display off: `sip_ai` is not exported (`--list-public` drops it too), the
  next upload replaces the old file so no AI data stays on the site, and the file says `"show_ai": false` so the site
  drops any AI row and its AI text even from an older file. The AI core keeps trading; only the site hides it. The site
  has a second switch of its own, `OCACORE_OSA_SHOW_AI` in websites `php/ocacore_public_names.php`.
- Gemini trading is off (12/08-12/09); the Gemini keys are internal only and never published.

The file carries `"code_name"` per core, `"public_names": true` and `"show_ai"` at the top level.

**Private text guard:** a trade reason (an AI plan's own words, or the rules' entry read) that names a real core
or an AI model, quotes 8 words in a row of the private AI prompts (`cpp/osa_trader/prompts/`) or the core presets
(`cpp/osa_cores/core_presets.json`), or names a preset setting is replaced by "AI trade plan" / "Rule based entry".
`--repo DIR` is the repo with those files (default `$OSA_REPO`, which the wrapper sets).

**the author's own cores are never exported** (SIP and hold) except as the production rule core under its code name: his
trades and watch lists are shown only behind his User Login. A core with no data (no ledger folder or account) is
left out and named in the run's log line.

## How the numbers are made

- **Round trips (SIP):** every ledger from the start in time order (the day book, the `_short` book, the night
  session `night/<evening>.jsonl`), fills paired per side and ticker until the shares are back to zero, so a night
  entry sold the next morning is one trade. `exit_reason` from the closing orders: `stop`, `target 1` / `target 2`,
  `flatten`, `exit`, joined with ", then " (`target 1, then stop`).
- **Entry reason:** an AI core: the `reason` of the last `agent/<day>/trade_plan_*.json` before the entry that named
  the ticker. Otherwise the rules' entry read (`entry_mode` / `entry_levels`: entry state, size, reward/risk, news book).
  At most 300 characters.
- **Open positions:** SIP: the trips still open in the last ledger, marked at the trader's 1-minute bar cache, else
  the SIP quote ticks; the working stop and target orders, else the entry read's stop and targets. Hold: the account's
  positions at its last prices; the stop from the book, the targets from the AI plan.
- **Days:** one point per trading day from the start, today left out (the site adds the live `score.equity`). SIP:
  start + the realized P&L to that day (the SIP traders flatten at the end of the day). Hold: rebuilt from the
  plans' fills by day: start + realized + the shares held marked at that day's close
  (`all_stocks/<T>/<T>_bars_*.csv`, the newest file; at cost when there is none).
- **AI cost:** `agent/<day>/costs.jsonl` (`hold_<model>/<day>` for the hold cores) from the start day, the same files
  the 20:35 scoreboard sums; `net_after_ai` = P&L - AI cost (the author's promotion measure).
- **Running / status:** the core's manager state (pid alive, clock moved in the last 10 minutes); an AI core with
  `agent/KILL` or the agent disabled is `stopped`; a hold core not in `etc/osa_hold_manager/<model>.json` is `stopped`.
- **Public data only:** no account or order ids, file paths, host names, prompts or playbooks.

## Checking a file

    automate/osa_ocacore_export.sh --print | python3 -m json.tool > /dev/null && echo valid JSON
    automate/osa_ocacore_export.sh --force          # write $OSAdata/ocacore/osa_cores.json now (no upload)
    cd ~/git/websites && OSA_DATA=$HOME/osa_data php -r '$_SERVER["SCRIPT_FILENAME"]="x";
        require "datareel/ocacore/php/ocacore_cores.php"; print_r(ocacore_project("osa"));'

`ocacore_project('osa')` returns `state` `ok` (or `stale` after 45 minutes; expected outside the hours). The local
review copy of the site (http://ocacore.localhost.com/, `/var/www/datareel/ocacore`) reads `~/osa_data`, so a
written file shows there before anything is uploaded.
