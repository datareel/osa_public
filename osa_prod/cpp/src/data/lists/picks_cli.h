// SPDX-License-Identifier: GPL-3.0-or-later
// picks_cli.h: `osa_services lists picks add|remove|list|expire` (docs/lists.md "Hot picks")
#ifndef OSA_LISTS_PICKS_CLI_H
#define OSA_LISTS_PICKS_CLI_H

#include <string>

namespace osa::lists {
// argv[0] is the picks command; staging: the default staging root (<staging>/picks holds the files)
int picks_main(int argc, char **argv, const std::string &staging);
}

#endif
