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
# Date Last Modified: 10/05/2026 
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

# Python program used to plot daily chart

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

program_name = "Get Daily Stock Chart"
version = 201
program_acronym = "ossnh_version_" + str(version)

HOME = os.environ['HOME']

print(program_name + " version: " + str(version))
print("Produced by: DataReel Software Development Team")

parser = argparse.ArgumentParser()
parser.add_argument('SYMBOL', type=str, help='Stock ticker symbol')
parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')

args = parser.parse_args()

SYMBOL = args.SYMBOL

output_path = args.path
if not output_path:
   output_path = HOME + "/open_stock_data/" + "all_stocks" + "/" + SYMBOL
else:
   output_path = output_path + "/" + "all_stocks" + "/"+ SYMBOL

if not os.path.exists(output_path):
    os.makedirs(output_path)

if not os.path.exists(output_path):
   print("ERROR - Could not create output directory: " + output_path) 
   sys.exit()

os.chdir(output_path)

stock_list = Screener(tickers=[SYMBOL])
stock_list.get_charts(period='d', chart_type='c', size='l', ta='1')
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
