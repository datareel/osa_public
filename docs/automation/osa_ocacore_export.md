# The ocacore.com site export (osa_cores.json)

**osa_public is the DEV twin.** Production (osa_prod) writes and uploads the file from its SIP manager. This
repo's `automate/osa_ocacore_export.sh` runs the Python twin, which reads the same files, prints the same JSON byte
for byte on the same folder, and writes only `$OSA_DEV_DATA/ocacore/osa_cores.json` (`~/osa_public_data`): it never
uploads (`--upload` exits 64) and no manager runs it. Without `--data` the SIP paper core is the main root's (read
only) and the other cores are DEV's (`$OSA_DEV_DATA/cores`, `$OSA_DEV_DATA/etc/osa_hold_manager`). The rest of this
page describes production's export, which the twin matches.

The owner approved (12/04/2026) the ocacore.com live cores ("lets proceed with all recommendations"): the home page's
**Live AI trader cores** strip and the **AI trader cores** panel at the top of https://ocacore.com/stocks/ draw
OSA's cores from one small JSON file that OSA writes and uploads. The format is the shared contract
`ocacore-site/1` in the websites repo, `tools/ocacore/SITE_EXPORT_CONTRACT.md` (OCA writes the same shape).

| | |
|---|---|
| Status | built 12/04/2026 (branch ocacore-site-export-20261204); the manager jobs start when the SIP manager is restarted on the new build |
| Tool | automate/osa_ocacore_export.sh -> python/osa_sip/osa_sip/ocacore_export.py (DEV twin of osa_prod cpp/osa_ops/osa_ocacore_export.cpp) |
| Writes | `$OSAdata/ocacore/osa_cores.json` (atomic: `.tmp` then rename); `$OSAvar/osa_ocacore_export/` (run lock, remote_dir_ok) |
| Uploads | just that file to the server's `/home/webuser/osa_data/ocacore/` (automate/osa_upload.sh, never `--delete`; never `osa_data/site/`, where the website writes `osa_site_settings.json`) |
| Run by | the production SIP manager's daily jobs: `ocacore_export` every 10 minutes on market days (the script works 04:00-20:15 ET, else exits at once) and `ocacore_export_close` at 20:40 with `--force` (after the flatten and the 20:35 scoreboard). The manager's node gate: the active node only |
| Off switch | `OSA_OCACORE_UPLOAD=off` in `~/.config/osa/alerts.env` (the file is still written); `$OSAvar/osa_upload.off` pauses every OSA upload |
| Tests | automate/tests/run_osa_ocacore_export_tests.sh (scratch root; runs the website's own reader when php and ~/git/websites are there) |

## The cores

The public file (no `--cores`; 12/10/2026, the same as the C++): the rule based trader and ONE AI trader, each only
under its code name from the site config `etc/ocacore_site.json` (`--config`; e.g. `{"show_ai": true, "ai_core":
"ai_core_a", "code_names": {"public": "phobos", "ai_core_a": "deimos"}}`): `sip_rules`, `tam_rules`, `fam_rules` (the
registry's production core: the main root's books; the hold books only when the hold manager's `trader_main` is true)
and `sip_ai`, `tam_ai`, `fam_ai` (the config's `ai_core`; left out with `"show_ai": false`). Fail closed: a core
without a valid code name (never a real core name or an AI model name) is not published, and no config publishes
nothing. Labels are generic ("SIP AI Trader"); a trade reason that names a real core or an AI model, quotes the AI
prompts or core presets, or names a preset setting becomes "AI trade plan" / "Rule based entry".
`--list-public` prints the public keys the config publishes.

The internal keys (`osa_ocacore_export --list`; `--cores KEY,KEY` picks and orders a subset; tests and private checks,
never the public file):

| key | source | starting cash |
|---|---|---|
| `sip_rules` | the production SIP trader, `trading/webull/paper` | `goal_base_capital` from `goal_start` (trade_settings_paper.json, the AGBRF capital) |
| `sip_claude_code_ai`, `sip_gemini_ai` | `cores/<core>/trading/webull/<run_mode>` | the core's `account.json` `start_cash` |
| `tam_claude_code_ai`, `fam_claude_code_ai`, `tam_gemini_ai`, `fam_gemini_ai` | `cores/hold/<model>/<core>/trading/webull/<trader_mode>` | `account.json` `start_cash` (TAM 50K, FAM 100K since 11/30, capital_raised included) |

**The owner's own cores are never exported** (SIP and hold): his trades and watch lists are shown only behind his User
Login. Adding one needs the owner's OK and a code change (`private_core()` / `PRIVATE_CORES`), not a setting. A core with no data
(no ledger folder or account) is left out and named in the run's log line.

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
  the 20:35 scoreboard sums; `net_after_ai` = P&L - AI cost (the promotion measure).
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
