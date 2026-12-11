# utils

Node health checks: read-only PASS / WARN / FAIL / SKIP reports of a node, run by hand (never from cron). They never
start, stop, unlock or change anything, use no sudo and never print a secret value. Exit 0 all pass, 1 warnings,
2 failures. The same scripts are in osa_public bash/utils.

| | |
|---|---|
| Status | operations tools |
| Language | bash |
| Runs from | by hand on the node it checks |
| Tests | automate/tests/run_osa_health_check_tests.sh (scratch tree, stub commands, offline) |

## Files

| File | What it is for |
|---|---|
| ws_health_check.sh | the workstation (the DRCM primary): host, cluster, secrets, production OSA managers (C++ or Python), every core, live off, regression managers, OCA, cron, syncs and uploads, code, Finviz; `-q`, `--fetch`, `--upload` |
| backup_health_check.sh | the backup DRCM node: boot and patching, IAM role, secrets and the KMS test, services, sshd, ports, sysctl, the node's cluster role (backup / active), live off, the cluster and takeovers, the sync age, disk, code; `-q`, `--fetch`, `--upload` |
