# osa_regression

The monitor of the two regression models, the SIP model and the SIP trader,
as a native wxWidgets window (static wx 3.3.4, no Python). It re-reads its
files every 5 seconds:

- `~/osa_data/var/osa_regression/<model>/corrections.json`: the fit in force
- `~/osa_data/var/osa_regression/<model>/history/*.json`: every earlier fit
- `~/osa_data/var/osa_regression/<model>/human.json`: your override
- `~/osa_data/screeners/sip/validation/learning.jsonl`: the SIP picks and their results
- today's trader ledger: the corrections the trader applied last

What it shows:

- **Cards**: each model's fit age and host (amber after 30 minutes, red when
  older than 36 hours, because then nothing is applied), your overrides, and
  what the trader applied last.
- **SIP model**: the score correction, the buy distance and the target
  distance per session over time; the entered picks' predicted score against
  their result, with the mean per 10-point band; tables of each session's
  numbers, the findings, and the day features (largest effect first).
- **SIP trader**: the size factor, the score floor raise and the buy limit
  offset per session over time for the mode; the sessions of every mode and
  the findings.
- **Regressions panel** on the right: the overrides (apply, off per session,
  strength, freeze), each confirmed. It is the same panel as in osa_trader_flow.

```
osa_regression                 # paper
osa_regression --mode=live
osa_regression --snapshot=reg.png
```

SIP model cores (2026-10-30): the **Core** picker lists the cores of `~/osa_data/cores/registry.json`
(the production core first, then each dev core, with its role and run mode). A dev core shows its own
data root (`~/osa_data/cores/<name>/`) and opens on its run mode (virtual); controls and buttons run their
commands with `--core NAME`. `--core=NAME` picks one on the command line, `--data=DIR` is the main data root.
