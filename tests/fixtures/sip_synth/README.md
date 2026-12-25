# sip_synth: the SIP plan parity fixture

Synthetic and publishable: every ticker (QY.. names with a digit, not listings), company, bar, quote, fundamental,
earnings date, market regime and headline here is invented. No recorded market data and no real headline.

- `make_inputs.py OUT_DIR [post|pre]` writes a run inputs folder shaped like the reference engine's recorded runs
  (meta.json, inputs.json, bars.jsonl, universe.csv, gainers.csv, news_hot.json, corrections.json, ...): an
  after-hours run at 20:00 ET on 2026-12-14 (`post`) or the same market seen at 08:30 ET (`pre`).
  `make_inputs.make_scan(PATH)` writes the recorded gainers scan the post run finds beside its inputs.
- `settings.json` is the run settings (the producer's settings with its symbol lists made synthetic and no paths).
- `expected/post`, `expected/pre`: the published and archived list CSVs of the two runs (the day list, the session
  list, the two short lists, the movers, the candidates, the universe); `expected/gainers`: the gainers files.
  `make_goldens.sh` remakes them by running the reference engine's already-built data program read-only
  (`SIP_ENGINE=/path/to/osa_services sh make_goldens.sh`), with the inputs and every data and output root in a fresh
  temporary folder.

`python/tests/test_sip_plan.py` requires every file byte-equal. The inputs are made at test time (deterministic: one seed),
so only the generator and the expected outputs are in the tree.

## Real-data parity (local only)

The reference engine's own fixture of the 12/14 20:00 run on real market data is not in the public tree. Copy its
`cpp/tests/fixtures/sip_plan_2026-12-14_short_bias` folder to the git-ignored
`tests/local_fixtures/sip_plan_2026-12-14_short_bias` and `RealDataParity` in `python/tests/test_sip_plan.py` runs;
without it that test is skipped.
