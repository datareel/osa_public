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
# Date Last Modified: 10/09/2026 
# Copyright (c) 2022-2026 DataReel Software Development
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

# Python program used to display year to date SAR buy and
# short signals

# This program requires the yfinance Python API.
# To install yfinance using pip:

# pip3 install yfinance --upgrade --no-cache-dir
# pip3 install pandas_datareader
# pip3 install pandas_ta
# pip3 install dataclasses
# pip3 install collections

# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse

import pandas as pd
import yfinance as yf
from collections import deque

program_name = "SAR Buy and Short Dates"
version = 203
program_acronym = "osqss_version_" + str(version)

HOME = os.environ['HOME']
OSAdata = os.getenv("OSAdata") or (os.environ["HOME"] + "/osa_data")
OSAall_stocks = os.getenv("OSAall_stocks") or (OSAdata + "/all_stocks")

class PrintAndWrite:
   def __init__(self, stdout, fname):
      self.stdout = stdout
      self.outfile = open(fname, 'a')
   def write(self, text):
      self.stdout.write(text)
      self.outfile.write(text)
   def closefile(self):
      self.outfile.close()
   def close(self):
      self.stdout.close()
      self.outfile.close()
   def flush(self):
       pass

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
    
original = sys.stdout
print(program_name + " version: " + str(version))
print("Produced by: DataReel Software Development Team")

parser = argparse.ArgumentParser()
parser.add_argument('SYMBOL', type=str, help='Stock ticker symbol')
parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')
parser.add_argument('--watchlist', required=False, type=str, help='Set the watchlist name for this stock')

args = parser.parse_args()

SYMBOL = args.SYMBOL

watchlist_name = args.watchlist
if not watchlist_name:
   watchlist_name = "default_watchlist"

output_path = args.path
if not output_path:
   output_path = OSAall_stocks + "/" + SYMBOL
else:
   output_path = output_path + "/"+ SYMBOL
   
if not os.path.exists(output_path):
    os.makedirs(output_path)

if not os.path.exists(output_path):
   print("ERROR - Could not create output directory: " + output_path) 
   sys.exit(1)
   
watchlist_output_path = args.path
if not watchlist_output_path:
   watchlist_output_path = HOME + "/open_stock_data/watchlists/" + watchlist_name
else:
   watchlist_output_path = args.path + "/watchlists/" + watchlist_name

if not os.path.exists(watchlist_output_path):
    os.makedirs(watchlist_output_path)
   
if not os.path.exists(watchlist_output_path):
   print("ERROR - Could not create watchlist output directory: " + watchlist_output_path) 
   sys.exit(1)

watchlist_output_symlink = watchlist_output_path + "/" + SYMBOL 

if not os.path.exists(watchlist_output_symlink):
    os.symlink(output_path, watchlist_output_symlink)
now = datetime.datetime.now()
etime = int(round(time.time(), 0))   
long_datetime = now.strftime("%A %B %d, %Y %H:%M:%S %p")   
csv_date = now.strftime("%m/%d/%Y")
file_timestamp = now.strftime("%Y%m%d_%H%M%S")   
file_timestamp = file_timestamp + "_" + str(etime)

stock_data_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_stock_SAR_file_" + file_timestamp + ".txt"

yfObj = yf.Ticker(SYMBOL)
#data = yfObj.history(period='1y')
data = yfObj.history(period='ytd')
indic = PSAR()
data['PSAR'] = data.apply(
    lambda x: indic.calcPSAR(x['High'], x['Low']), axis=1)
data['EP'] = indic.ep_list
data['Trend'] = indic.trend_list
data['AF'] = indic.af_list
data.head()
psar_bull = data.loc[data['Trend']==1]['PSAR']
psar_bear = data.loc[data['Trend']==0]['PSAR']
buy_sigs = data.loc[data['Trend'].diff()==1]['Close']
short_sigs = data.loc[data['Trend'].diff()==-1]['Close']

today_Year = now.strftime("%Y")
today_Month = now.strftime("%m")
today_Day = now.strftime("%d")
today = today_Month + "/" + today_Day + "/" + today_Year
date_format = "%m/%d/%Y"

writer = PrintAndWrite(sys.stdout, stock_data_file)
sys.stdout = writer
print("SAR (Stop And Reverse) parabolic buy and short signal dates for " + SYMBOL)
print("Report date: " + today)
print("")

last_buy_signal_days = -1
last_short_signal_days = -1
last_buy_signal_date = ""
last_short_signal_date = ""

buy_sigs_day_spans = []

for x in range(len(buy_sigs.index)):
   Year = str(buy_sigs.index[x])[0:4] 
   Month = str(buy_sigs.index[x])[5:7] 
   Day = str(buy_sigs.index[x])[8:10] 
   this_date = Month + "/" + Day + "/" + Year
   a = datetime.datetime.strptime(this_date, date_format)
   b = datetime.datetime.strptime(today, date_format)
   delta = b - a
   if (x +1) == len(buy_sigs.index):
      last_buy_signal_days = delta.days
      last_buy_signal_date = this_date

   # print(SYMBOL + " buy signal " + str(x+1) + " = " + str(buy_sigs.index[x]))
   print(SYMBOL + " buy signal " + str(x+1) + " = " + this_date + " or " + str(delta.days) + " day(s) ago")
   buy_sigs_day_spans.append(delta.days)
   
print("")

short_sigs_day_spans = []

for x in range(len(short_sigs.index)):
   Year = str(short_sigs.index[x])[0:4] 
   Month = str(short_sigs.index[x])[5:7] 
   Day = str(short_sigs.index[x])[8:10]
   this_date = Month + "/" + Day + "/" + Year
   this_date = Month + "/" + Day + "/" + Year
   a = datetime.datetime.strptime(this_date, date_format)
   b = datetime.datetime.strptime(today, date_format)
   delta = b - a
   if (x +1) == len(short_sigs.index):
      last_short_signal_days = delta.days
      last_short_signal_date = this_date

   # print(SYMBOL + " short signal " + str(x+1) + " = " + str(short_sigs.index[x]))
   print(SYMBOL + " short signal " + str(x+1) + " = " + this_date + " or " + str(delta.days) + " day(s) ago")
   short_sigs_day_spans.append(delta.days)

buy_sigs_day_diffs = []
for x in range(len(buy_sigs_day_spans)):
   if x == (len(buy_sigs_day_spans) -1):
      break
   buy_sigs_day_diffs.append(buy_sigs_day_spans[x] - buy_sigs_day_spans[x+1])

buy_sigs_day_total = 0
for x in range(len(buy_sigs_day_diffs)):
   buy_sigs_day_total += buy_sigs_day_diffs[x]

buy_sigs_day_average = buy_sigs_day_total / len(buy_sigs_day_diffs)

short_sigs_day_diffs = []
for x in range(len(short_sigs_day_spans)):
   if x == (len(short_sigs_day_spans) -1):
      break
   short_sigs_day_diffs.append(short_sigs_day_spans[x] - short_sigs_day_spans[x+1])

short_sigs_day_total = 0
for x in range(len(short_sigs_day_diffs)):
   short_sigs_day_total += short_sigs_day_diffs[x]

short_sigs_day_average = short_sigs_day_total / len(short_sigs_day_diffs)

print("")
print(SYMBOL + " last buy signal date = " + last_buy_signal_date)
print(SYMBOL + " last buy signal days = " + str(last_buy_signal_days))
print(SYMBOL + " buy signal average days = " + str(round(buy_sigs_day_average, 1)))
print(SYMBOL + " last short signal date = " + last_short_signal_date)
print(SYMBOL + " last short signal days = " + str(last_short_signal_days))
print(SYMBOL + " short signal average days = " + str(round(short_sigs_day_average, 1)))

print("")

if last_buy_signal_days < last_short_signal_days:
   print(SYMBOL + " last signal is a buy within the last " + str(last_buy_signal_days) + " day(s)")

if last_buy_signal_days > last_short_signal_days:
   print(SYMBOL + " last signal is a short sell within the last " + str(last_short_signal_days) + " day(s)")

if last_buy_signal_days == last_short_signal_days:
   print(SYMBOL + " last signal is neutral within the last " + str(last_buy_signal_days) + " day(s)")
   
print("")

print("sar_csv1:" + SYMBOL + "," + today + "," + last_buy_signal_date + "," + str(last_buy_signal_days) + "," + last_short_signal_date + "," + str(last_short_signal_days))
   
print("")
   
sys.stdout = original

print("")

sys.exit(0)
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
