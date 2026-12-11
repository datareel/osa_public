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

// osa_market_reader_test: runs otr::yahoo_child::run (cpp/osa_trader/yahoo_child.h) once, for the source order tests of
// automate/tests/run_osa_market_reader_tests.sh (fake children: OSA_MARKET_READER and OSA_PYTHON point at scripts).
//
//   osa_market_reader_test LIMIT MODE ARGS...   -> stdout: the answer's JSON, or "ChildError <Type>: <message>" (exit 1)

#include <iostream>

#include "entry_discipline.h"
#include "yahoo_child.h"

int main(int argc, char **argv) {
    if(argc < 3) { std::cerr << "usage: osa_market_reader_test LIMIT MODE ARGS...\n"; return 2; }
    std::vector<std::string> args(argv + 2, argv + argc);
    try {
        otr::J doc = otr::yahoo_child::run(args, std::atof(argv[1]));
        std::cout << doc.dump() << "\n";
        return 0;
    } catch(const otr::yahoo_child::ChildError &e) {
        std::cout << "ChildError " << e.type << ": " << e.what() << "\n";
        return 1;
    }
}
