// SPDX-License-Identifier: GPL-3.0-or-later
// osa_market: the old OSA's osa_market program name and read options (--export, --dump) for OTT, served from the market
// feed files; the old OSA's bar store and its writer modes are gone (cpp/src/data/market/market_store.h,
// docs/market_data.md "OTT contracts").
#include <iostream>

#include "market_store.h"

int main(int argc, char **argv) { return osa::market::osa_market_main(argc, argv, std::cout, std::cerr); }
