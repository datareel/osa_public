# The standby computer

A second computer can take the engine over when the first one is down. The operator's standby script keeps its copy
ready and says whether it is. It runs on the active computer (the one whose manager runs) and reaches the other one
over a remote shell. It never edits a crontab and prints names only, never contents. Only `start` starts a manager and
only `failback --run` stops one.

The standby script, like the takeover script, is the operator's and is not in the public tree; this page describes
what it does.

Python twin: none (the twin runs on one computer).

## One computer, or two

`$OSA_PROD_DATA/etc/standby.json` on each computer says who the standby is. Without the file, or with `enabled` false,
the engine runs on one computer: every command says so and ends without an error, so the jobs `standby_settings` and
`standby_check` can stay on.

| Key | What |
|---|---|
| `enabled` | true when there is a standby |
| `host` | the other computer's remote shell name |
| `repo`, `scripts_repo` | the engine's checkout, and the one with the node gate and the key script, the same on both computers |
| `failover_crontab`, `mirror_list`, `cluster_status` | the cluster software's crontab for a failover, its list of mirrored folders, and its status command |

Options on the command line go first. An unknown key is refused.

## What gets there, and how

| What | How it gets to the standby |
|---|---|
| source and programs | the script's `install`, after each install on the active computer |
| the cores' journals, books, reports, audit | the file mirror of the data folder (outside this tree) |
| settings, and the state in `var/` | the script's `settings` |
| memory databases | record by record ([Memory and replication](memory_replication.md)) |
| keys and logins | each computer has its own; never copied |

What the standby keeps of its own is in its `var/`, because the mirror deletes what the active computer does not
have. The mirror must leave out `var/` (each computer's own) and `memory/*.oodb` (a copy made during a write can be
torn).

## Commands

`check`, `install --from GATED_CHECKOUT`, `settings`, `replication on|off`, `failback`, `failback --undo DIR`,
`cron-lines` and `start`. All but `check`, `cron-lines` and `start` are dry runs without `--run`. `install`,
`settings` and `replication on` refuse while a manager runs on the standby.

* **install** takes a checkout that passed the release gate ([Deployment](deployment.md) "Installing a new
  version"). The old programs are kept in the standby's `var/backup/install_<time>`, and the last lines printed are
  its undo. All programs are checked there (sha256, libraries, `osa repo-dir`) before the first one is swapped.
* **settings** copies `etc/*.json`, the core presets, the core files and the registry, and from `var/` the readiness
  results and releases, the hold symbols, the done jobs and the SIP outcomes, so a takeover does not run finished jobs
  again. The files it replaces are kept in `var/backup/standby_<time>.tgz` (the last 100). The job `standby_settings`
  runs it every 5 minutes (it ships disabled). It leaves out `etc/standby.json` and `etc/replication.json`; a computer
  that finds itself named as the standby does nothing.
* **replication** switches the sending of the memory databases on or off.
* **start** is what the failover crontab runs: it makes the standby's copies of the memory databases writable (a copy
  is read only), then starts the manager. When a copy cannot be made writable, the engine starts all the same and says
  so.
* **check** says whether the standby can take over (exit 0) and names each row that fails.
* **cron-lines** prints the two lines the failover crontab must carry.

## The check

It changes nothing in use on the standby. Each run is kept on the active computer in `var/standby/check_<time>.log`.

| Row | What must be true |
|---|---|
| 1 to 6 | the same commit, programs, settings and state on both, and no second manager |
| 7, 8 | the data mirror is current, and the failover crontab starts the manager |
| 9, 10, 11 | the AI Trader's program with its login and the memory databases are there, and the mirror leaves the databases out |
| 12 | enough disk and memory, and the clocks agree |
| 13 | the cluster software has both computers up or on standby |
| 14 | the data keys load from a process without a login session; under 24 hours left is a WARN |
| 15 | no key or login in a plain file, and no key that can trade real money |
| 16 | `osa ready --print` there has no FAIL for cores, AI login, memory, disk, feeds owner or feeds (the rules script changes none of these) |
| 17 | `osa memory repl promote` works as a dry run; a WARN until the databases are replicated |

No answer from the standby is a FAIL in every row, never "none found". The job `standby_check` runs the check on
Saturdays and raises an alert on a FAIL. It ships disabled.

A third, emergency computer (the cluster's witness) can be given copies of the checkouts and their programs by a sync
script, which skips a checkout with local changes or not at the git server's version.

## On a takeover

The standby's crontab runs `start` once the node gate says it is the active computer (the running manager on the
first computer stops itself when the gate refuses it three times: [Health and alerts](health_alerts.md)). A position
held by a core comes back from the mirrored journals, so at most the mirror's last few minutes are missing.

## Back again

Run `failback` on the first computer, when it is well again and before the cluster software gives it the work back.

1. It stops the engine on the standby and holds it for 2 hours; after that the engine starts there again if the work
   is still there.
2. It fetches and checks the memory databases, and the settings and state files that are newer there. Nothing is
   swapped before all of it has arrived whole.
3. It swaps them in. This computer's old ones stay in `backup/failback_<time>`.
4. Then the work is given back with the cluster software, whose own file copy brings the journals.

It refuses when a manager runs on this computer, and when a memory database here has more records than the standby's.
If it stops half way before the swap, the engine on the standby goes on. `failback --undo` puts everything back on
both.
