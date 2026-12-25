// SPDX-License-Identifier: GPL-3.0-or-later
// lists_cli.h: `osa_services lists build|show|status` (docs/lists.md)
#ifndef OSA_LISTS_CLI_H
#define OSA_LISTS_CLI_H

namespace osa::lists {
int lists_main(int argc, char **argv, const char *repo_dir);
}

#endif
