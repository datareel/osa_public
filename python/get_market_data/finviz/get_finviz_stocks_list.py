#!/usr/bin/python3 
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team 
# File Creation Date: 02/21/2022  
# Date Last Modified: 10/07/2026 
# Copyright (c) 2021-2026 DataReel Software Development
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

# Python program used to get stock market data for all stocks

# This program requires the finviz Python API.
# To install finviz using pip:

# pip3 install finviz --upgrade --no-cache-dir

# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse

import finviz.screener
from finviz.screener import Screener

program_name = "Get Finviz Stocks List"
version = 202
program_acronym = "ossnh_version_" + str(version)

HOME = os.environ['HOME']
OSAdata = os.getenv("OSAdata") or (os.environ["HOME"] + "/OSAdata")
OSAproc = os.getenv("OSAproc") or (OSAdata + "/proc")

print(program_name + " version: " + str(version))
print("Produced by: DataReel Software Development Team")

parser = argparse.ArgumentParser()
parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')

args = parser.parse_args()

output_path = args.path
output_path = args.path
if not output_path:
   # var/stock_market_data; proc/stock_market_data until the 2026-11-02n migration copied it
   OSAvar = os.getenv("OSAvar") or (OSAdata + "/var")
   output_path = OSAvar + "/stock_market_data"
   if not os.path.isdir(output_path) and os.path.isdir(OSAproc + "/stock_market_data"):
      output_path = OSAproc + "/stock_market_data"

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

stock_market_data_file = output_path + "/finviz_overview_stock_table_" + file_timestamp + ".csv"
stock_list = Screener()
print(type(stock_list))
stock_list.to_csv(stock_market_data_file)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
