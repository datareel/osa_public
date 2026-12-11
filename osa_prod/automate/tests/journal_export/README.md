# journal_export: the fixture of run_osa_journal_export_tests.sh

cpp/bin/osa_journal export / packet (cpp/osa_ops/journal_export.h) against osa_public's journal_export.py on the same
made-up day (2026-11-18; tickers AAA..EEE, no real trades): the main paper ledger (a win, a loss with a review, an
open trade, a depth line, a shadow with book fields), the night ledger (a win) and the alpha core's virtual ledger (a
loss without a review; managers.off), two loss review lines of one id, the notes, the trade settings.

## Files

| File | What it is for |
|---|---|
| bars.json | the packets' minute bars per ticker (OSA_JOURNAL_BARS_FILE; the Python side used the same through a stand-in fetch) |
| README.md | this file |

## Directories

| Directory | What it is for |
|---|---|
| data/ | the data root (trading/, cores/alpha/, journal/losses, journal/notes); copied for each case, never written |
| expected/ | journal_export.py's answers per case: CASE.txt (stdout + rc) and the written files (a .docx unpacked into .docx.d/, the constant parts kept once under export_all) |
