# legacy_screeners

The fixtures of run_osa_legacy_screeners_tests.sh (listed in .readme_skip; this file is for people).

- cases.txt: one reader case a line (name|program|argument|...), run in a fresh copy of inputs/
- inputs/: Finviz tables (finvizfinance, Elite export, the legacy listing, a ties / edge case table), the SAR / MACD
  report and trend folder, the squeeze trend forecast folders (copies of osa_public's reader test data)
- expected/<case>/: the Python twins' stdout, stderr, rc (and files/ for --outdir), recorded with
  OSA_LEGACY_RECORD=1 OSA_LEGACY_PY_DIR=<osa_public>/python/legacy_readers
- elite/bodies/: Finviz Elite export bodies by FNV-1a name of the URL (OSA_FETCH_HTTP_REPLAY; index.txt the URLs)
- elite/expected/: the files osa_public's get_finvizelite_stock_table.py wrote from those bodies
- elite/py_replay.py: runs that Python downloader on the bodies (no network), for the live parity
