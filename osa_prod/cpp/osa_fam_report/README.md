# osa_fam_report

The OSA FAM company reports in C++: each company's page and CSV files, and the fundamentals summary. They are built
from the fundamentals cache (var/osa_fam/fundamentals/<TICKER>.json). `cpp/bin/osa_fam_hold` writes them at the end of
a full run. There is no Python rollback (removed 11/19: no Python fallback in osa_prod).
osa_public's python/osa_fam stays the development version and the reference.

## Files

| File | What it holds |
|---|---|
| fam_report.h | after_run, write_company, write_summary, merge_summary, the company and summary pages, and FAM's sortable table. |
| fam_text.h | The table script, stylesheet, icon, texts and badge classes, generated from the Python by gen_fam_text.py. Do not edit. |
| gen_fam_text.py | Writes fam_text.h from osa_public's python/osa_fam. |
| fam_analyze.h | `osa_fam_report analyze`: the standalone analyzer (osa_public's osa_fam_analyzer.py: the same options, defaults, logs, files and exit codes). Each company given is fetched (fam_fund.h's Reader, not the cache) and reported, ETFs and funds skipped and retired, then the summary merged with earlier runs (or `--replace-summary`). |
| osa_fam_report.cpp | `osa_fam_report reports ROOT NOW GENERATED PICKS ACTIVE TICKER ...`: the reports alone, for a rebuild by hand and the parity tests; `osa_fam_report analyze [TICKER ...] [-f FILE] [--watchlists] [options]`. |

The analyzer: automate/tests/run_osa_fam_analyze_tests.sh (recorded answers of osa_fam_analyzer.py on the recorded FAM
reads; OSA_FAM_ANALYZE_PY_DIR runs the Python too). Usage:

    osa_fam_report analyze AAPL MSFT NVDA
    osa_fam_report analyze --watchlists          every ticker of <data>/profiles/*/watchlists
    osa_fam_report analyze -f my_list.txt

Report parity: claude_code_docs osa_prod_parity_20261118/tam_reports/fam_rep_cmp.sh. On 11/19 it matched the Python
byte for byte on all 1,691 files, for the 281 companies in the live cache.

NOTICE: Rules based estimate from public company data. It is not financial advice.
