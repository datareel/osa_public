# Site export

The website's `/stocks` page reads one file the engine writes, `osa_cores.json`, plus the SIP page fragments and
the trader page files. This page is the export and its safety rules.

Python twin: [OSA outputs](../osa_outputs.md)

## The command

    osa export site [--now T] [--print]

The job `site_export` runs it every 10 minutes from 04:00 to 20:10 and once at 20:40 on trading days. It writes
`$OSA_PROD_DATA/website/staging/ocacore/osa_cores.json` (schema `ocacore-site/1`): the production rules core and,
when shown, the AI Trader core, each only under its code name, with its trades, open positions and day results.
`--print` writes nothing. It also copies the accepted `etc/ocacore_site.json` into the output root, for the
programs that read the code names.

## Safety rules

* **Code names only.** A core with no valid code name in `etc/ocacore_site.json` is left out.
* **No private words.** A last check over every string refuses to write a file that holds an AI model name, a
  vendor name or any word in the private list.
* **Replay days are never published.** A core day whose journal or decisions hold a record marked as a replay is
  left out, with a note.
* **Fails closed.** A missing or bad config writes nothing.

## The upload

`automate/osa_upload.sh` sends the site's data files to the web host: the website staging folder
(`osa_cores.json`), the SIP, TAM and FAM report files, the trader page files, the profile pages and the SIP chart
folder (`*.png` only, with `--delete-after` in that folder, so charts the retention rule removed go from the server
too; dated copies are never uploaded). Page code and replay or review data are never sent. Its modes:

* `--dry-run` (the default) lists every file each set would send and connects to nothing.
* `--check-remote` asks the host what would change and changes nothing.
* `--local` makes only the local copy.
* `--run` makes the local copy, then uploads (the `site_upload` job runs this; it ships disabled).

The web host, port and folder are never in the repository: the script reads them at run time from
`$OSA_PROD_DATA/etc/upload.env` (format in `automate/osa_upload.example.env`, placeholders only) or the
environment. Until they are set, `--run` and `--check-remote` stop with exit 3, naming what is missing. Sets named in
`OSA_UPLOAD_HOLD` stay off the host until the owner approves them. The full rules are in
[File contracts](file_contracts.md) "The upload".

## The other site files

| Files | Writer | Page |
|---|---|---|
| the SIP fragments and stand-alone report | `osa_services sip run`, `sip gather --run`, `lists night build` | [SIP pages](sip_pages.md) |
| the SIP charts and timelines | the same, with `--charts` | [SIP charts](sip_charts.md) |
| the trader page files | `osa report trader` | [Reports](reports.md) |
| the confidence and session scores | `osa_services sip validate`, `session_scores` | [SIP confidence](sip_confidence.md) |
| the TAM / FAM pages | `osa_services hold` | [Hold plans](hold_plans.md) |

The readiness check's site rows check that the export files are fresh in the export's hours and, once a day, that
the live pages answer ([Readiness](readiness.md)).
