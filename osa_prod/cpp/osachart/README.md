# osachart

The reusable cairo base map the forecast cone charts draw on.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_chart` (library) |
| Runs from | osa_sip_cone |
| Development version | osa_public cpp/osachart |

## Files

| File | What it is for |
|---|---|
| chart_basemap.cpp | see chart_basemap.h |
| chart_basemap.h | the shared static layout of an OSA time chart, |

## Build and test

    cmake --build cpp/build -j4 --target osa_chart

Parity is tested in osa_public (the development side) before a change comes here.
