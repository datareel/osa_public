# osa_sip_cone

The forecast cone osa_sip_run starts after a publish (switch var/osa_sip_run_cpp/cone.on) and its object database.

| | |
|---|---|
| Status | production |
| Language | C++ |
| Builds | `osa_sip_cone`, `osa_forecast_db` -> cpp/bin |
| Runs from | osa_sip_run (after the lists are published) |
| Reads | var/osa_forecast/forecast_model.json, the run's lists |
| Writes | var/internal/.../reports/forecast, proc/osa_forecast, var/osa_forecast/oodb |
| Development version | osa_public cpp/osa_sip_cone (the same files) |

## Files

| File | What it is for |
|---|---|
| cone_chart.h | one pick's cone chart on a copy of the run's base |
| cone_model.h | the forecast cone's inputs, features and the |
| forecast_db.h | the OSA forecast database - a DataReel 7 object |
| forecast_narrative.h | the plain-words narrative of each forecast |
| forecast_objects.h | the forecast object database's classes |
| forecast_store.h | one day of the forecast object database, |
| osa_forecast_db.cpp | osa_forecast_db: the OSA forecast database (forecast_db.h), a |
| osa_forecast_fit.cpp | osa_forecast_fit: the cone model fit with the walk-forward head selection (fit.py's twin, within 1e-5 of numpy) |
| osa_forecast_score.cpp | osa_forecast_score: the cone scores, calibration and Calibration Score (score.py's twin, byte-equal) |
| osa_sip_cone.cpp | osa_sip_cone: the forecast cone of every pick of a SIP run |

## Build and test

    cmake --build cpp/build -j4 --target osa_sip_cone

Parity is tested in osa_public (the development side) before a change comes here.

## osa_forecast_tool and automate/osa_forecast.sh

`automate/osa_forecast.sh` takes the command names of osa_public's `osa_forecast.sh`: `fit` (osa_forecast_fit), `score`
(osa_forecast_score), `eval` (`osa_sip_cone --print`, nothing written), `show` and `bars` (`cpp/bin/osa_forecast_tool`, the
twin of `osa_forecast.py show` / `bars`). There is no separate `backtest`: the fit runs it. Tests:
`automate/tests/run_osa_forecast_tool_tests.sh` (show byte-equal to the Python; `--dev`: eval of every phase within 1e-6
and a day of bars byte-equal, live against the Python on a scratch copy of the newest run).
