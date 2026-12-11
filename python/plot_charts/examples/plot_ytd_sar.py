#!/usr/bin/python3 
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team 
# File Creation Date: 06/03/2022  
# Date Last Modified: 06/03/2022 
# Copyright (c) 2021 DataReel Software Development
# -----------------------------------------------------------
# ------------- Program Description and Details -------------
# -----------------------------------------------------------
#
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# NOTICE: Any program included in this distribution is only for data
# analysis. Output data should never be interpreted as any kind of
# financial advice. By using this software you are assuming the entire
# risk of interpreting the output data and agree that any financial loss
# or gain you incur is exclusively based on your interpretation and
# implementation. You agree the authors of this open source code cannot
# be held accountable for your financial loss or be given credit for
# your financial gain. Before making any financial decisions please
# consult a professional financial advisor, broker, or other licensed
# financial professional.

# Python program used to plot SAR data

# This program requires the yfinance Python API.
# To install yfinance using pip:

# pip3 install yfinance --upgrade --no-cache-dir
# pip3 install pandas_datareader
# pip3 install pandas_ta
# pip3 install dataclasses
# pip3 install plotly
# pip3 install collections
# pip install matplotlib
# pip3 install kaleido

# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse

import yfinance as yf
import pandas as pd
from collections import deque
import matplotlib.pyplot as plt 

program_name = "Plot SAR"
version = 101
program_acronym = "ossnh_version_" + str(version)

HOME = os.environ['HOME']

print(program_name + " version: " + str(version))
print("Produced by: DataReel Software Development Team")

parser = argparse.ArgumentParser()
parser.add_argument('SYMBOL', type=str, help='Stock ticker symbol')
parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')
parser.add_argument('-i', action="store_true", default=False, required=False, help='Display interactive plot')

args = parser.parse_args()

interactive = args.i

SYMBOL = args.SYMBOL

output_path = args.path
if not output_path:
   output_path = HOME + "/open_stock_data/" + "all_stocks" + "/" + SYMBOL + "/charts"
else:
   output_path = output_path + "/" + "all_stocks" + "/"+ SYMBOL + "/charts"

if not os.path.exists(output_path):
    os.makedirs(output_path)

if not os.path.exists(output_path):
   print("ERROR - Could not create output directory: " + output_path) 
   sys.exit()

now = datetime.datetime.now()
etime = int(round(time.time(), 0))
long_datetime = now.strftime("%A %B %d, %Y %H:%M:%S %p")
csv_date = now.strftime("%m/%d/%Y")
file_timestamp = now.strftime("%Y%m%d_%H%M%S")
file_timestamp = file_timestamp + "_" + str(etime)
   
os.chdir(output_path)

class PSAR:

  def __init__(self, init_af=0.02, max_af=0.2, af_step=0.02):
    self.max_af = max_af
    self.init_af = init_af
    self.af = init_af
    self.af_step = af_step
    self.extreme_point = None
    self.high_price_trend = []
    self.low_price_trend = []
    self.high_price_window = deque(maxlen=2)
    self.low_price_window = deque(maxlen=2)

    # Lists to track results
    self.psar_list = []
    self.af_list = []
    self.ep_list = []
    self.high_list = []
    self.low_list = []
    self.trend_list = []
    self._num_days = 0

  def calcPSAR(self, high, low):
    if self._num_days >= 3:
      psar = self._calcPSAR()
    else:
      psar = self._initPSARVals(high, low)

    psar = self._updateCurrentVals(psar, high, low)
    self._num_days += 1

    return psar

  def _initPSARVals(self, high, low):
    if len(self.low_price_window) <= 1:
      self.trend = None
      self.extreme_point = high
      return None

    if self.high_price_window[0] < self.high_price_window[1]:
      self.trend = 1
      psar = min(self.low_price_window)
      self.extreme_point = max(self.high_price_window)
    else: 
      self.trend = 0
      psar = max(self.high_price_window)
      self.extreme_point = min(self.low_price_window)

    return psar

  def _calcPSAR(self):
    prev_psar = self.psar_list[-1]
    if self.trend == 1: # Up
      psar = prev_psar + self.af * (self.extreme_point - prev_psar)
      psar = min(psar, min(self.low_price_window))
    else:
      psar = prev_psar - self.af * (prev_psar - self.extreme_point)
      psar = max(psar, max(self.high_price_window))

    return psar

  def _updateCurrentVals(self, psar, high, low):
    if self.trend == 1:
      self.high_price_trend.append(high)
    elif self.trend == 0:
      self.low_price_trend.append(low)

    psar = self._trendReversal(psar, high, low)

    self.psar_list.append(psar)
    self.af_list.append(self.af)
    self.ep_list.append(self.extreme_point)
    self.high_list.append(high)
    self.low_list.append(low)
    self.high_price_window.append(high)
    self.low_price_window.append(low)
    self.trend_list.append(self.trend)

    return psar

  def _trendReversal(self, psar, high, low):
    # Checks for reversals
    reversal = False
    if self.trend == 1 and psar > low:
      self.trend = 0
      psar = max(self.high_price_trend)
      self.extreme_point = low
      reversal = True
    elif self.trend == 0 and psar < high:
      self.trend = 1
      psar = min(self.low_price_trend)
      self.extreme_point = high
      reversal = True

    if reversal:
      self.af = self.init_af
#     self.high_price_trend = []
#     self.low_price_trend = []
      self.high_price_trend.clear()
      self.low_price_trend.clear()
    else:
        if high > self.extreme_point and self.trend == 1:
          self.af = min(self.af + self.af_step, self.max_af)
          self.extreme_point = high
        elif low < self.extreme_point and self.trend == 0:
          self.af = min(self.af + self.af_step, self.max_af)
          self.extreme_point = low

    return psar

yfObj = yf.Ticker(SYMBOL)
data = yfObj.history(period='1y')
##data = yfObj.history(start='2021-06-03', end='2022-06-03')
indic = PSAR()

data['PSAR'] = data.apply(
    lambda x: indic.calcPSAR(x['High'], x['Low']), axis=1)
# Add supporting data
data['EP'] = indic.ep_list
data['Trend'] = indic.trend_list
data['AF'] = indic.af_list
data.head()

colors = plt.rcParams['axes.prop_cycle'].by_key()['color']

psar_bull = data.loc[data['Trend']==1]['PSAR']
psar_bear = data.loc[data['Trend']==0]['PSAR']

buy_sigs = data.loc[data['Trend'].diff()==1]['Close']
short_sigs = data.loc[data['Trend'].diff()==-1]['Close']

fig = plt.figure(figsize=(18, 12))
plt.plot(data['Close'], label='Close', linewidth=1, zorder=0)
plt.scatter(buy_sigs.index, buy_sigs, color=colors[2], 
            label='Buy', marker='^', s=100)
plt.scatter(short_sigs.index, short_sigs, color=colors[4], 
            label='Short', marker='v', s=100)
plt.scatter(psar_bull.index, psar_bull, color=colors[1], label='Up Trend')
plt.scatter(psar_bear.index, psar_bear, color=colors[3], label='Down Trend')
plt.xlabel('Date')
plt.ylabel('Price ($)')
plt.title(f'{SYMBOL} Price and Parabolic SAR')
plt.legend()

if interactive:
   plt.show()
else:
   ##plt.close(fig)
   imagefile = output_path + "/" + SYMBOL + "_" + program_acronym + "_SAR_plot_" + file_timestamp + ".png"
   plt.savefig(imagefile)
   print("Plot viewable at:")
   print("file:///" + imagefile)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
