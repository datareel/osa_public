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
# Date Last Modified: 06/05/2022 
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

# Python program used to plot MACD data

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
import pandas_ta as ta
from plotly.subplots import make_subplots
import plotly.graph_objects as go
import numpy as np

program_name = "Plot MACD"
version = 102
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

df = yf.Ticker(SYMBOL).history(period='1y')[map(str.title, ['open', 'close', 'low', 'high', 'volume'])]

# calculate MACD values
df.ta.macd(close='close', fast=12, slow=26, append=True)

# Force lowercase (optional)
df.columns = [x.lower() for x in df.columns]

# Construct a 2 x 1 Plotly figure
fig = make_subplots(rows=2, cols=1)

# price Line
fig.append_trace(
    go.Scatter(
        x=df.index,
        y=df['open'],
        line=dict(color='#ff9900', width=1),
        name='open',
        # showlegend=False,
        legendgroup='1',

    ), row=1, col=1
)

# Candlestick chart for pricing
fig.append_trace(
    go.Candlestick(
        x=df.index,
        open=df['open'],
        high=df['high'],
        low=df['low'],
        close=df['close'],
        increasing_line_color='#ff9900',
        decreasing_line_color='black',
        showlegend=False

    ), row=1, col=1
)

# Fast Signal (%k)
fig.append_trace(
    go.Scatter(
        x=df.index,
        y=df['macd_12_26_9'],
        line=dict(color='#ff9900', width=2),
        name='macd',
        # showlegend=False,
        legendgroup='2',

    ), row=2, col=1
)

# Slow signal (%d)
fig.append_trace(
    go.Scatter(
        x=df.index,
        y=df['macds_12_26_9'],
        line=dict(color='#000000', width=2),
        # showlegend=False,
        legendgroup='2',
        name='signal'
    ), row=2, col=1
)

# Colorize the histogram values
colors = np.where(df['macdh_12_26_9'] < 0, '#000', '#ff9900')

# Plot the histogram
fig.append_trace(
    go.Bar(
        x=df.index,
        y=df['macdh_12_26_9'],
        name='histogram',
        marker_color=colors,

    ), row=2, col=1
)

# Make it pretty
layout = go.Layout(
    plot_bgcolor='#efefef',
    # Font Families
    font_family='Monospace',
    font_color='#000000',
    font_size=20,
    xaxis=dict(
        rangeslider=dict(
            visible=False
        )
    )
)

plot_title = SYMBOL + " MACD Plot"
fig.update_layout(title_text=plot_title, title_x=0.5)

imagefile = output_path + "/" + SYMBOL + "_" + program_acronym + "_MACD_plot_" + file_timestamp + ".png"

fig.update_layout(layout)

if interactive:
   fig.show()
else:
   fig.write_image(imagefile)
   print("Plot viewable at:")
   print("file:///" + imagefile)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
