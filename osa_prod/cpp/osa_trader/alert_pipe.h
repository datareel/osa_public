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

// alert_pipe.h: the trader's default alert (trader.default_alert): automate/osa_alert_push.sh and osa_alert_mail.sh
// SUBJECT, the text on a pipe to their stdin, paper and live only, fire and forget (OSA_TRADER_ALERTS=off: none).
// SIGPIPE is ignored around the write: an alert child that ends before it reads (a missing script, exec failed, a
// script that exits at once) gives the write EPIPE, never a SIGPIPE that ends the trader in the middle of a cycle or a
// flatten (review 11/20: only the Webull broker ignored SIGPIPE; the Alpaca, Schwab and TradeStation ones did not).
// Tests: cpp/bin/osa_alert_pipe_test (automate/tests/run_osa_trader_alert_tests.sh).

#ifndef OSA_TRADER_ALERT_PIPE_H
#define OSA_TRADER_ALERT_PIPE_H

#include <fcntl.h>
#include <signal.h>
#include <unistd.h>

#include <cstdlib>
#include <filesystem>
#include <string>

namespace otr {
namespace alert_pipe {

inline void default_alert(const std::string &repo, const std::string &mode, const std::string &subject, const std::string &text) {
    const char *off = std::getenv("OSA_TRADER_ALERTS");
    if((mode != "paper" && mode != "live") || (off && std::string(off) == "off")) return;
    for(int k = 0; k < 2; k++) {
        std::string script = (std::filesystem::path(repo) / "automate" / (k ? "osa_alert_mail.sh" : "osa_alert_push.sh")).string();
        int fd[2];
        if(pipe(fd)) continue;
        pid_t pid = fork();
        if(pid == 0) {
            setsid();
            dup2(fd[0], 0);
            close(fd[1]);
            int dn = open("/dev/null", O_RDWR);
            dup2(dn, 1); dup2(dn, 2);
            if(k) execl(script.c_str(), script.c_str(), subject.c_str(), (char *)nullptr);
            else execl(script.c_str(), script.c_str(), (char *)nullptr);
            _exit(127);
        }
        close(fd[0]);
        std::string msg = subject + ": " + text;
        struct sigaction ign{}, old{};
        ign.sa_handler = SIG_IGN;
        sigemptyset(&ign.sa_mask);
        sigaction(SIGPIPE, &ign, &old);
        if(pid > 0) { ssize_t w = write(fd[1], msg.data(), msg.size()); (void)w; }
        close(fd[1]);
        sigaction(SIGPIPE, &old, nullptr);
    }
}

}  // namespace alert_pipe
}  // namespace otr

#endif
