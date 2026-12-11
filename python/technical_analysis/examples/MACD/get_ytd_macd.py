#!/usr/bin/python3 
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team 
# File Creation Date: 06/04/2022  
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

# Python program used to display year to date MACD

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
import humanize

import pandas as pd
import pandas_ta as ta
import yfinance as yf
from collections import deque
import numpy as np

program_name = "Get MACD Data"
version = 203
program_acronym = "osqss_version_" + str(version)

HOME = os.environ['HOME']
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

stock_data_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_stock_MACD_data_file_" + file_timestamp + ".txt"

df = yf.Ticker(SYMBOL).history(period='ytd')[map(str.title, ['open', 'close', 'low', 'high', 'volume'])]
# calculate MACD values
df.ta.macd(close='close', fast=12, slow=26, append=True)

# Force lowercase (optional)
df.columns = [x.lower() for x in df.columns]

today_Year = now.strftime("%Y")
today_Month = now.strftime("%m")
today_Day = now.strftime("%d")
today = today_Month + "/" + today_Day + "/" + today_Year

writer = PrintAndWrite(sys.stdout, stock_data_file)
sys.stdout = writer
print("MACD data for " + SYMBOL)
print("Report date: " + today)
print("")

print(df)

print("")

lastrow = len(df['macdh_12_26_9']) - 1
last_macd = round(df['macd_12_26_9'].iloc[-1], 3)
last_macdh = round(df['macdh_12_26_9'].iloc[-1], 3)
last_macds = round(df['macds_12_26_9'].iloc[-1], 3)

lastrow = len(df['volume']) - 1
last_volume_human = humanize.intword(df['volume'].iloc[-1])
last_volume = df['volume'].iloc[-1]

lastrow = len(df['open']) - 1
last_open = round(df['open'].iloc[-1], 3)

lastrow = len(df['close']) - 1
last_close = round(df['close'].iloc[-1], 3)

lastrow = len(df['low']) - 1
last_low = round(df['low'].iloc[-1], 3)

lastrow = len(df['high']) - 1
last_high = round(df['high'].iloc[-1], 3)

print(SYMBOL + " last MACD = " + str(last_macd))
print(SYMBOL + " last Histogram = " + str(last_macdh))
print(SYMBOL + " last Signal = " + str(last_macds))
print(SYMBOL + " last Volume = " + str(last_volume))
print(SYMBOL + " last Volume Human = " + last_volume_human)
print(SYMBOL + " last Open = " + str(round(last_open, 3)))
print(SYMBOL + " last Close = " + str(round(last_close, 3)))
print(SYMBOL + " last Low = " + str(round(last_low, 3)))
print(SYMBOL + " last High = " + str(round(last_high, 3)))

print("")

if last_macd > last_macds:
   if last_macd > last_macdh:
    print(SYMBOL + " last MACD has crossed above the signal line and histogram by " +
          str(round(last_macd - last_macds, 3)) + " and " +
          str(round(last_macd - last_macdh, 3)))
   else:
      print(SYMBOL + " last MACD has crossed above signal line by " + str(round(last_macd - last_macds, 3)))

if last_macd == last_macds:
    print(SYMBOL + " last MACD and signal line are equal")

if last_macds > last_macd:
    print(SYMBOL + " last MACD is below signal line by " + str(round(last_macds - last_macd, 3)))

if last_macd > last_macdh:
    print(SYMBOL + " last MACD is above histogram by " + str(round(last_macd - last_macdh, 3)))

if last_macd == last_macdh:
    print(SYMBOL + " last MACD is equal to the histogram")

if last_macdh >	last_macd:
    print(SYMBOL + " last MACD is below the histogram by " + str(round(last_macdh - last_macd, 3)))

print("")

print("macd_csv1:" + SYMBOL + "," + today + "," + str(last_macd) + "," + str(last_macdh) + "," + str(last_macds) + "," + str(last_volume) + "," + str(round(last_open, 3)) + "," + str(round(last_close, 3)) + "," + str(round(last_low, 3)) + "," + str(round(last_high, 3)))

print("")

sys.stdout = original

print("")

sys.exit(0)
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
