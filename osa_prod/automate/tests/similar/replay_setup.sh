#!/bin/bash
# The scratch replay day of run_osa_similar_tests.sh: $1/data (one archived regular list for 2026-11-12 with one
# ticker, SIMX) and $1/bars/bars_replay.jsonl (its recorded 5 minute bars and SPY's: a steady climb). Synthetic data only.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

R=$1
H=${R}/data/screeners/sip/reports/archive/history
mkdir -p "${H}" "${R}/data/trading/webull/dry_run" "${R}/bars"
L=${H}/sip_daytrade_top10_20261112_093000.csv
cat > "${L}" <<'CSV'
DT_Rank,Session_Day,Ticker,Company,Day_Trade_Score,Sessions,Collapse_Risk,Reference_Price,Reference_Source,Entry_Style,Buy_Start,Add_Price,Stop_Exit,Average_Entry,Sell_Target_1,Sell_Target_2,Sell_Target_3,Sell_Target_4,Reward_Risk,Warnings,Exit_Rules,News_Rating,Close,Change,RVOL,ATR_Pct,RSI_14,Float_Shares,Intraday_Last,Session_High,Session_Low,Bars_Source,Direction,ATR_14,Session_Phase,Tech_Pass,Market_Cap,Toxicity,Toxicity_Reasons
1,2026-11-12,SIMX,Similar Test Co,70.0,Market hours,Low,2.0,last close,Breakout,2.05,2.0,1.9,2.03,2.3,2.45,2.6,2.8,2.5,,,up_little,2.0,6.0,4.0,5.0,62.0,20000000.0,2.06,2.1,1.98,alpaca_sip,Bullish,0.1,regular,True,40000000.0,0,
CSV
touch -d '2026-11-12 09:30:00' "${L}"
# 5 minute bars 04:00-19:55 ET (UTC-5 on 11/12): a slow climb from 2.00 with a dip to 2.04 at 09:45
awk 'BEGIN {
  t0 = 1794474000;                # 2026-11-12 04:00 ET in UTC seconds
  for(s = 0; s < 2; s++) {
    sym = s ? "SPY" : "SIMX"; base = s ? 600.0 : 2.0; step = s ? 0.02 : 0.0025;
    for(i = 0; i < 192; i++) {
      o = base + i * step; c = o + step; h = c + step; l = o - step;
      if(!s && i == 69) { l = 2.04 }
      printf("{\"s\": \"%s\", \"ts\": %d, \"o\": %.4f, \"h\": %.4f, \"l\": %.4f, \"c\": %.4f, \"v\": %d}\n", sym, t0 + i * 300, o, h, l, c, s ? 900000 : 60000 + i * 100);
    }
  }
}' > "${R}/bars/bars_replay.jsonl"
