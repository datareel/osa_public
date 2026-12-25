# sip_conf_synth: the SIP outcome, confidence and session score parity fixture

Synthetic and publishable: the tickers (QW.. names with a digit), the day trade lists, the bars and the stock
project's validation files the seed reads are invented.

- `make_scenario.py OUT_DIR` writes the scenario: `OUT_DIR/osa` (the seed's read-only files), `OUT_DIR/prod_root` (the
  data root, with four days of archived pre-market, day and after-hours lists and the current list) and
  `OUT_DIR/fx/bars` (the bars). `make_scenario.STEPS` are the commands run on it (seed-outcomes, a live replay, the
  session scores, validate for four days, the session scores of the last four trading days, two confidence runs);
  `make_scenario.run_steps` runs them with an engine command.
- `expected/steps.json`: each step's exit code and report; `expected/prod_root/...`: the outcome store, the confidence and
  session score files and the status stamps after the last step. `make_goldens.sh` remakes them with the reference
  engine's already-built data program, read-only (`SIP_ENGINE=/path/to/osa_services sh make_goldens.sh`), every root in a
  fresh temporary folder.

`python/tests/test_sip_confidence.py` requires every report and file byte-equal.
