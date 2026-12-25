// SPDX-License-Identifier: GPL-3.0-or-later
// output_root: where osa_prod's data services write the files others read (OTT, OOA, the website; docs/osa_outputs.md).
// Before the takeover every service writes the staging root $OSA_PROD_DATA/staging/osa_data and refuses the old OSA's data
// root. The takeover (automate/osa_takeover.sh, step "outputs") backs up the files there and writes
// $OSA_PROD_DATA/etc/output_root.json {"schema": "output_root/1", "root": "/abs/path"}: from then on the services write
// that root, which is the folder the readers already read. --undo removes the file (and restores the backup).
#ifndef OSA_OUTPUT_ROOT_H
#define OSA_OUTPUT_ROOT_H

#include <string>

namespace osa {

struct OutputRoot {
  std::string root;        // where the services write (the staging root unless handed over)
  bool handed_over = false;   // etc/output_root.json names a root
  std::string error;       // why a file that is there was not taken (then: staging)
};

std::string staging_output_root(const std::string &prod_data);   // $OSA_PROD_DATA/staging/osa_data
OutputRoot read_output_root(const std::string &prod_data);
// true when `target` may be written: it is not inside `protected_root` (the old OSA's data), or the takeover handed
// over a root and `target` is inside that root
bool output_allowed(const std::string &prod_data, const std::string &target, const std::string &protected_root);

}  // namespace osa

#endif
