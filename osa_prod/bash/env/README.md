# env

The OSA environment the scripts source: the data paths (OSAdata, OSAscreeners, ...) and the folders they need.

| | |
|---|---|
| Status | production code |
| Language | bash |
| Runs from | automate/osa_trader.sh (sourced) |
| Development version | osa_public bash/env (OSA_REPO in place of OSA_PUBLIC_REPO) |

## Files

| File | What it is for |
|---|---|
| make_osa_dirs.sh | data moved out of proc/ (install 2026-11-02n, "proc is for process states"): finished databases are in |
| set_vars.sh | set the timezone |
