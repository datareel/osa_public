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

// alert_pipe_test.cpp: osa_alert_pipe_test REPO MODE BYTES - sends one default alert (alert_pipe.h) of BYTES text
// through REPO/automate/osa_alert_push.sh and osa_alert_mail.sh, then prints "alive" (a SIGPIPE would end it before).
// For automate/tests/run_osa_trader_alert_tests.sh.
#include <cstdio>
#include <cstdlib>
#include <string>

#include "alert_pipe.h"

int main(int argc, char **argv) {
    if(argc < 4) { std::fprintf(stderr, "usage: osa_alert_pipe_test REPO MODE BYTES\n"); return 64; }
    std::string text(std::strtoul(argv[3], nullptr, 10), 'x');
    otr::alert_pipe::default_alert(argv[1], argv[2], "test alert", text);
    std::printf("alive\n");
    return 0;
}
