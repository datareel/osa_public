// SPDX-License-Identifier: GPL-3.0-or-later
// sip_cli.h: `osa_services sip ...` (one command, then exit; no loop; no network):
//   run --inputs DIR [--core NAME] [--data DIR] [--work DIR] [--corrections FILE] [--no-archive]
//       (--corrections: replay of a recorded the old OSA run only; osa_prod's own runs apply no corrections, D34)
//   run --latest [--core NAME] ...     the newest run inputs folder the old OSA recorded for that core (read only:
//                                      $OSA_DATA[/cores/NAME]/var/osa_sip_run_cpp/driver/<stamp>/inputs)
//       One SIP plan run (sip_run.h). Files go to --data, else the staging root
//       $OSA_PROD_DATA/staging/osa_data (the production core) or .../staging/osa_data/cores/NAME; never into
//       the old OSA's data root ($OSA_DATA is refused as a target).
//   compare --expected FILE --got FILE  a plan CSV against the old OSA's (byte for byte outside the Chart column)
// Exit: 0 ok, 1 failed, 4 no stock scored (nothing written), 64 usage.
#ifndef OSA_SIP_CLI_H
#define OSA_SIP_CLI_H

namespace osa::sip {
int sip_main(int argc, char **argv, const char *repo_dir);
}

#endif
