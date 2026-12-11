#!/usr/bin/python3 
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team 
# File Creation Date: 01/16/2022  
# Date Last Modified: 02/22/2022 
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

# Python program used to display key fundamental stock data

# This program requires the finviz Python API.
# To install finviz using pip:

# pip3 install finviz --upgrade --no-cache-dir

# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse

import finviz

program_name = "Stock New Headlines"
version = 121
program_acronym = "ossnh_version_" + str(version)

HOME = os.environ['HOME']

print(program_name + " version: " + str(version))
print("Produced by: DataReel Software Development Team")

parser = argparse.ArgumentParser()
parser.add_argument('SYMBOL', type=str, help='Stock ticker symbol')
parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')
parser.add_argument('--watchlist', required=False, type=str, help='Set the watchlist name for this stock')

args = parser.parse_args()

SYMBOL = args.SYMBOL

news = finviz.get_news(SYMBOL)
news.reverse()

for i in news:
    print(i[0] + " " + i[1])

print("")

watchlist_name = args.watchlist
if not watchlist_name:
   watchlist_name = "default_watchlist"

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
   
watchlist_output_path = args.path
if not watchlist_output_path:
   watchlist_output_path = HOME + "/open_stock_data/watchlists/" + watchlist_name
else:
   watchlist_output_path = args.path + "/watchlists/" + watchlist_name

if not os.path.exists(watchlist_output_path):
    os.makedirs(watchlist_output_path)
   
if not os.path.exists(watchlist_output_path):
   print("ERROR - Could not create watchlist output directory: " + watchlist_output_path) 
   sys.exit()

watchlist_output_symlink = watchlist_output_path + "/" + SYMBOL 

if not os.path.exists(watchlist_output_symlink):
    os.symlink(output_path, watchlist_output_symlink)

now = datetime.datetime.now()
etime = int(round(time.time(), 0))   
long_datetime = now.strftime("%A %B %d, %Y %H:%M:%S %p")   
csv_date = now.strftime("%m/%d/%Y")
file_timestamp = now.strftime("%Y%m%d_%H%M%S")   
file_timestamp = file_timestamp + "_" + str(etime)

# TODO: add verbose and debug args and conditions
#print("Output Path = " + output_path)
#print("Stock news text file = " + stock_news_text_file)
#print("Stock news HTML file = " + stock_news_html_file)

news.reverse()

stock_news_text_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_stock_news_file_" + file_timestamp + ".txt"
f = open(stock_news_text_file, 'w')
f.write(SYMBOL + ' HeadLine News as of ' + long_datetime + '\n')
f.write("\n")
for i in news:
    f.write(i[0] + " " + i[1] + "\n")
f.write("\n")
f.close()

stock_news_html_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_stock_news_file_" + file_timestamp + ".html"
f = open(stock_news_html_file, 'w')
f.write('<!doctype html>\n')
f.write('<html>\n')
f.write('<head>')
f.write('    <title>' + SYMBOL + 'News Headlines' +'</title>\n')
f.write('    <meta name="description" content="Stock News Headlines">\n')
f.write('    <meta name="keywords" content="stock news headlines">\n')
f.write('</head>\n')
f.write('\n')
f.write('<body>\n')

f.write('<p><b>' + SYMBOL + ' Headline News</b><br />\n')
f.write('<p><table border cellspacing=1 bordercolor="#000000" cellpadding="1" width="100%">\n')
f.write('<tr>\n')
f.write('<td bgcolor="A0CCFF"><font face="Arial,Helvetica,Sans-serif"><b>&nbsp;Latest ' + SYMBOL + ' HeadLine News as of ' + long_datetime + '</b></font></td>\n')
f.write('</tr>\n')
f.write('<table border cellspacing=1 bordercolor="#000000" cellpadding="1" width="100%">\n')
f.write('<tr>\n')
f.write('<th valign="middle">\n')
f.write('<p align="left">Date and Time of Publication</th>\n')
f.write('<th valign="middle">\n')
f.write('<p align="left">Headline</th>\n')
f.write('</tr>\n')

for i in news:
    f.write('<tr>\n')
    f.write('<td bgcolor="FFFFFF" valign="middle">\n')
    f.write('<p align="left">' + i[0] + '</td>\n')
    f.write('<td bgcolor="FFFFFF" valign="middle">\n')
    f.write('<p align="left"><a href="' +i[2] + '">' + i[1] + '</a></td>\n')
    f.write('</tr>\n')

f.write('</table>\n')
f.write('</table></p>\n')

f.write('</body>\n')
f.write('</html>\n')
f.close()

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
