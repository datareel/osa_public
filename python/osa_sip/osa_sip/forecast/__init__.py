# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
OSA forecast cone: a calibrated price cone for each SIP pick (docs/automation/osa_sip_cone.md).

  spec.py     constants, input readers, the features and the evaluator (osa_prod's cpp/osa_sip_cone matches it)
  fit.py      samples from archived lists + 5 minute bars, the fit of forecast_model.json, the walk-forward backtest
  score.py    scores forecasts.jsonl against the bars, the Calibration Score, the calibration factors (calibration.json)
  cone.py     a run's cones: the JSON, the JSONL, the database pass (cpp/bin/osa_forecast_db) and the charts
  chart.py    the cone charts (matplotlib; the port of osa_prod's cairo cone_chart.h + osachart base map)
  cli.py      osa_forecast.py fit | backtest | score | cone | eval | bars | show

All Python in osa_public (the production twin is osa_prod's cpp/bin/osa_sip_cone). A cone never changes a list.
"""
