# docs

The OSA (Open Stock Analysis) documentation. Start with BUILDING.md and osa_setup.md. The production source in
`osa_prod/` has its own `osa_prod/docs/`.

## Files

| File | What it is for |
|---|---|
| BUILDING.md | building from source (source code only, no binaries): packages, DataReel 7.5.2, both C++ trees, Python packages, tests |
| osa_setup.md | setting up an install: data folders, secrets and keys, crontab, production and development data, day to day |
| ml_files.md | how every learned file (priors, regressions, confidence, forecast cones, pattern edges, learning databases) is built, scheduled, rebuilt and checked |
| safeguards.md | live keys, the per-broker live switch (off by default), the order throttles, the kill switch and HALT button, no telemetry, the disclaimer |
| RELEASING.md | how a tagged source release is made: checks, version and tag, the source archives and checksums |
| DEVELOPMENT_MODEL.md | the Python (development) / C++ (production) split, the dev data root, parity |

## Directories

| Directory | What it is for |
|---|---|
| agents/ | the AI trader cores (osa_ai_trader.md) |
| automation/ | one note per automate/ tool (its own README.md), including osa_keys.md |
| cpp/, python/ | pointers to the C++ and Python pages |
| design/ | design notes (news branches, news object database) |
| html/ | the browser documentation (index.html) and its generator |
| osa_data/, osa_sip/, osa_tam/, osa_fam/, sip_trader/ | the data layout and the model write-ups |
| quick_commands/ | command cheat sheets |
