# sip_core_lists_synth: each core's own SIP lists, parity fixture

Synthetic and publishable: the production run is the `sip_synth` fixture's invented after-hours run (QY.. tickers,
invented headlines), and the cores are the public tree's own files.

- `make_world.py ROOT` builds the world `osa_services sip cores --latest` runs in: a data root whose cores are
  `private_rules` and `private_rules_simple` (the public core's file under that name, with `osa_core` `private_rules`),
  `short_bias`, `tam_private` (a hold core: no list) and `open_momentum` (disabled: no list); `etc/sip_core_lists.json`
  gives `private_rules` its own `daytrade_top` 3; one complete production run in the staging root's driver folder.
- `expected/report.json`: the reference engine's output, the world's folder written `@ROOT@`.
- `expected/cores/`: every list file it wrote (`*.csv`, `*.txt`; the HTML pages are checked by the SIP pages tests).
- `make_goldens.sh` remakes `expected/` with the reference engine's already-built data program
  (`SIP_ENGINE=/path/to/osa_services sh make_goldens.sh`), read only, in a fresh temporary folder.

`python/tests/test_sip_core_lists.py` requires the twin's output and every expected file byte-equal.
