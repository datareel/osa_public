# Edge cores

Two private virtual day cores, `tqqq_trend` and `runner_shorts`, each trading one fixed setup. Their rules are
private and are not published: in this public tree both code bases ship model `edge_rules` as a **private core stub**,
and the two `core.json` files are disabled placeholders with no rule parameters, like the other private cores.

## What the stub does

- `osa_prod/cpp/src/cores/edge_rules.{h,cpp}` and `python/osa/cores/edge_rules.py`: `make_edge_strategy` builds a
  model that watches no stock, places no order and reports `{"setup": ..., "stub": "private core stub"}` in the core's
  status.
- `osa_services market runners` (job `market_runners`, off as shipped) writes the day's list file with no stock in it:
  which stocks make the list is part of the private rules.
- The guard test `python/tests/guards/test_private_stubs.py` fails if real logic comes back into these files, and the
  copy sync (`tools/sync/prod_diff.py`) keeps them as stubs.

## What stays public

- **Settings.** A `core.json` with model `edge_rules` runs virtual only (paper or live is refused) and has an `edge`
  block that names its setup only (`index_trend` or `runner_short`, nothing else).
- **No SIP list.** An edge core names the stocks it needs itself (`Strategy::watch`); it trades no SIP list.
- **What is recorded (A498).** The first time a rule uses its core's own file under `$OSA_PROD_DATA/var/edge/<core>/`,
  what was read is written to the day's `inputs.jsonl`, once: `{"type": "edge_input", "setup", "content", "why"}`
  (`content` null when there was none, with `why`). A restart, and a replay on a later day or another computer
  (`osa replay day`), uses that record and not the file. In the twin: `EdgeInput` in
  `python/osa/cores/edge_rules.py`, filled by the manager (`build_strategy`).
- Orders, the risk gate, fills, flattening and the journal are the same as every core's.
- **A pinned restart.** An edge core places its own stop and target, not through the executor, so
  when a restart keeps the journal it had ([Deployment](deployment.md)) the engine keeps that core's working
  protective stop and target as they were, instead of leaving the position without them.
- **Short sales.** An edge core's short goes through the same risk gate as every rules core's, with
  the borrow check ([Brokers and the live path](brokers_live_path.md) "The borrow check").

Tests: CTest `edge_rules` (the stub and the settings), `market` (`market runners`, the stub).
