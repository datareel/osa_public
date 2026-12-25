// SPDX-License-Identifier: GPL-3.0-or-later
// sip_conf_cli.h: the confidence and session score commands of `osa_services sip` (docs/sip_confidence.md)
#ifndef OSA_SIP_CONF_CLI_H
#define OSA_SIP_CONF_CLI_H

#include <map>
#include <string>

namespace osa::sipconf {
bool is_conf_command(const std::string &cmd);
int conf_main(const std::string &cmd, std::map<std::string, std::string> &opt);
}  // namespace osa::sipconf

#endif
