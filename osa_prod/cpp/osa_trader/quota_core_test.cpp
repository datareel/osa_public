/*
Copyright (c) 2022-2026 DataReel Software Development

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version, with the additional terms in the
NOTICE file.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU
General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.

NOT FINANCIAL ADVICE: for data analysis only; see NOTICE.
*/
// SPDX-License-Identifier: GPL-3.0-or-later

// quota_core_test.cpp: osa_quota_core_test [MODE] - prints the core the personal quota acts in (personal_quota.h
// quota_core: OSA_QUOTA_CORE, else the data root's flags/quota_core, else "personal") and, with MODE, whether the quota is
// active for OSA_CORE in that mode with personal_quota on. For automate/tests/run_osa_china_timing_tests.sh.
#include <cstdio>
#include <string>

#include "personal_quota.h"

using namespace otr;

int main(int argc, char **argv) {
    std::string core = personal_quota::quota_core();
    if(argc < 2) { std::printf("%s\n", core.c_str()); return 0; }
    J s = J{{"personal_quota", true}};
    std::printf("%s %s\n", core.c_str(), personal_quota::active(s, argv[1]) ? "active" : "off");
    return 0;
}
