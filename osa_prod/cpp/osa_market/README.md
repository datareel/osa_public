# osa_market

The market bar store (osa_bar_store.h, which osa_sip_run includes) and its one writer, cpp/bin/osa_market (the core
engine's `market` process: --follow upserts the bar feed's lines).

| | |
|---|---|
| Status | production code: the header (the SIP run) and osa_market (built; the core engine's market process, sip_engine_mode off in PROD for now) |
| Language | C++ |
| Development version | osa_public cpp/osa_market |

## Files

| File | What it is for |
|---|---|
| osa_market.cpp | osa_market: the one writer of the market bar store (--follow upserts the feed's bars) and its reader |
| osa_bar_store.h | the OSA market bar store (DataReel 7 OODB). |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_driver

Parity is tested in osa_public (the development side) before a change comes here.
