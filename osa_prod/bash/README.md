# bash

Shell environment scripts for osa_prod (the data paths, the time zone), sourced by the automate/ scripts, and the node health checks (utils/).

| | |
|---|---|
| Status | production code |
| Language | bash |

## Directories

| Directory | What it is for |
|---|---|
| utils/ | the node health checks ws_health_check.sh and backup_health_check.sh (read only, by hand) |
| env/ | set_vars.sh (OSAdata, OSAscreeners, ... and OSA_REPO) and make_osa_dirs.sh (it has its own README.md) |
