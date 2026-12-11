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

# Python program used to get stock data from finviz.com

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

program_name = "Open Stock Get Stock Data"
version = 121
program_acronym = "osgsd_version_" + str(version)

HOME = os.environ['HOME']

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

stock_data_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_stock_data_file_" + file_timestamp + ".txt"

print("Output Path = " + output_path)
print("Stock Data File = " + stock_data_file)

stock = finviz.get_stock(SYMBOL)

Company = stock.get('Company')
if not Company:
   Company = "-"
Sector = stock.get('Sector')
if not Sector:
   Sector = "-"
Industry = stock.get('Industry')
if not Industry:
   Industry = "-"
Country = stock.get('Country')
if not Country:
   Country = "-"
Index = stock.get('Index')
if not Index:
   Index = "-"
PE = stock.get('P/E')
if not PE:
   PE = "-"
EPS_ttm = stock.get('EPS (ttm)')
if not EPS_ttm:
   EPS_ttm = "-"
Insider_Own = stock.get('Insider Own')
if not Insider_Own:
   Insider_Own = "-"
Shs_Outstand = stock.get('Shs Outstand')
if not Shs_Outstand:
   Shs_Outstand = "-"
Perf_Week = stock.get('Perf Week')
if not Perf_Week:
   Perf_Week = "-"
Market_Cap = stock.get('Market Cap')
if not Market_Cap:
   Market_Cap = "-"
Forward_PE = stock.get('Forward P/E')
if not Forward_PE:
   Forward_PE = "-"
EPS_next_Y = stock.get('EPS next Y')
if not EPS_next_Y:
   EPS_next_Y = "-"
Insider_Trans = stock.get('Insider Trans')
if not Insider_Trans:
   Insider_Trans = "-"
Shs_Float = stock.get('Shs Float')
if not Shs_Float:
   Shs_Float = "-"
Perf_Month = stock.get('Perf Month')
if not Perf_Month:
   Perf_Month = "-"
Income = stock.get('Income')
if not Income:
   Income = "-"
PEG = stock.get('PEG')
if not PEG:
   PEG = "-"
EPS_next_Q = stock.get('EPS next Q')
if not EPS_next_Q:
   EPS_next_Q = "-"
Inst_Own = stock.get('Inst Own')
if not Inst_Own:
   Inst_Own = "-"
Short_Float = stock.get('Short Float')
if not Short_Float:
   Short_Float = "-"
Perf_Quarter = stock.get('Perf Quarter')
if not Perf_Quarter:
   Perf_Quarter = "-"
Sales = stock.get('Sales')
if not Sales:
   Sales = "-"
PS = stock.get('P/S')
if not PS:
   PS = "-"
EPS_this_Y = stock.get('EPS this Y')
if not EPS_this_Y:
   EPS_this_Y = "-"
Inst_Trans = stock.get('Inst Trans')
if not Inst_Trans:
   Inst_Trans = "-"
Short_Ratio = stock.get('Short Ratio')
if not Short_Ratio:
   Short_Ratio = "-"
Perf_Half_Y = stock.get('Perf Half Y')
if not Perf_Half_Y:
   Perf_Half_Y = "-"
Book_sh = stock.get('Book/sh')
if not Book_sh:
   Book_sh = "-"
PB = stock.get('P/B')
if not PB:
   PB = "-"
ROA = stock.get('ROA')
if not ROA:
   ROA = "-"
Target_Price = stock.get('Target Price')
if not Target_Price:
   Target_Price = "-"
Perf_Year = stock.get('Perf Year')
if not Perf_Year:
   Perf_Year = "-"
Cash_sh = stock.get('Cash/sh')
if not Cash_sh:
   Cash_sh = "-"
PC = stock.get('P/C')
if not PC:
   PC = "-"
EPS_next_5Y = stock.get('EPS next 5Y')
if not EPS_next_5Y:
   EPS_next_5Y = "-"
ROE = stock.get('ROE')
if not ROE:
   ROE = "-"
FiftyTwoWeek_Range = stock.get('52W Range')
if not FiftyTwoWeek_Range:
   FiftyTwoWeek_Range = "-"
Perf_YTD = stock.get('Perf YTD')
if not Perf_YTD:
   Perf_YTD = "-"
Dividend = stock.get('Dividend')
if not Dividend:
   Dividend = "-"
P_FCF = stock.get('P/FCF')
if not P_FCF:
   P_FCF = "-"
EPS_past_5Y = stock.get('EPS past 5Y')
if not EPS_past_5Y:
   EPS_past_5Y = "-"
ROI = stock.get('ROI')
if not ROI:
   ROI = "-"
FiftyTwoWeek_High = stock.get('52W High')
if not FiftyTwoWeek_High:
   FiftyTwoWeek_High = "-"
Beta = stock.get('Beta')
if not Beta:
   Beta = "-"
Dividend_Percent = stock.get('Dividend %')
if not Dividend_Percent:
   Dividend_Percent = "-"
Quick_Ratio = stock.get('Quick Ratio')
if not Quick_Ratio:
   Quick_Ratio = "-"
Sales_past_5Y = stock.get('Sales past 5Y')
if not Sales_past_5Y:
   Sales_past_5Y = "-"
Gross_Margin = stock.get('Gross Margin')
if not Gross_Margin:
   Gross_Margin = "-"
FiftyTwoWeek_Low = stock.get('52W Low')
if not FiftyTwoWeek_Low:
   FiftyTwoWeek_Low = "-"
ATR = stock.get('ATR')
if not ATR:
   ATR = "-"
Employees = stock.get('Employees')
if not Employees:
   Employees = "-"
Current_Ratio = stock.get('Current Ratio')
if not Current_Ratio:
   Current_Ratio = "-"
Sales_QQ = stock.get('Sales Q/Q')
if not Sales_QQ:
   Sales_QQ = "-"
Oper_Margin = stock.get('Oper. Margin')
if not Oper_Margin:
   Oper_Margin = "-"
RSI_14 = stock.get('RSI (14)')
if not RSI_14:
   RSI_14 = "-"
Volatility = stock.get('Volatility')
if not Volatility:
   Volatility = "-"
Optionable = stock.get('Optionable')
if not Optionable:
   Optionable = "-"
Debt_Eq = stock.get('Debt/Eq')
if not Debt_Eq:
   Debt_Eq = "-"
EPS_QQ = stock.get('EPS Q/Q')
if not EPS_QQ:
   EPS_QQ = "-"
Profit_Margin = stock.get('Profit Margin')
if not Profit_Margin:
   Profit_Margin = "-"
Rel_Volume = stock.get('Rel Volume')
if not Rel_Volume:
   Rel_Volume = "-"
Prev_Close = stock.get('Prev Close')
if not Prev_Close:
   Prev_Close = "-"
Shortable = stock.get('Shortable')
if not Shortable:
   Shortable = "-"
LT_Debt_Eq = stock.get('LT Debt/Eq')
if not LT_Debt_Eq:
   LT_Debt_Eq = "-"
Earnings = stock.get('Earnings')
if not Earnings:
   Earnings = "-"
Payout = stock.get('Payout')
if not Payout:
   Payout = "-"
Avg_Volume = stock.get('Avg Volume')
if not Avg_Volume:
   Avg_Volume = "-"
Price = stock.get('Price')
if not Price:
   Price = "-"
Recom = stock.get('Recom')
if not Recom:
   Recom = "-"
SMA20 = stock.get('SMA20')
if not SMA20:
   SMA20 = "-"
SMA50 = stock.get('SMA50')
if not SMA50:
   SMA50 = "-"
SMA200 = stock.get('SMA200')
if not SMA200:
   SMA200 = "-"
Volume = stock.get('Volume')
if not Volume:
   Volume = "-"
Change = stock.get('Change')
if not Change:
   Change = "-"

print("-- BEGIN STOCK DATA --")   
writer = PrintAndWrite(sys.stdout, stock_data_file)
sys.stdout = writer
print("Stock data for " + SYMBOL)
print(long_datetime)
print("Epoch Time: " + str(etime))
print('Company = ' + Company)
print('Sector = ' + Sector)
print('Industry = ' + Industry)
print('Country = ' + Country)
print('Index = ' + Index)
print('P/E = ' + PE)
print('EPS (ttm) = ' + EPS_ttm)
print('Insider Own = ' + Insider_Own)
print('Shs Outstand = ' + Shs_Outstand)
print('Perf Week = ' + Perf_Week)
print('Market Cap = ' + Market_Cap)
print('Forward P/E = ' + Forward_PE)
print('EPS next Y = ' + EPS_next_Y)
print('Insider Trans = ' + Insider_Trans)
print('Shs Float = ' + Shs_Float)
print('Perf Month = ' + Perf_Month)
print('Income = ' + Income)
print('PEG = ' + PEG)
print('EPS next Q = ' + EPS_next_Q)
print('Inst Own = ' + Inst_Own)
print('Short Float = ' + Short_Float)
print('Perf Quarter = ' + Perf_Quarter)
print('Sales = ' + Sales)
print('P/S = ' + PS)
print('EPS this Y = ' + EPS_this_Y)
print('Inst Trans = ' + Inst_Trans)
print('Short Ratio = ' + Short_Ratio)
print('Perf Half Y = ' + Perf_Half_Y)
print('Book/sh = ' + Book_sh)
print('P/B = ' + PB)
print('ROA = ' + ROA)
print('Target Price = ' + Target_Price)
print('Perf Year = ' + Perf_Year)
print('Cash/sh = ' + Cash_sh)
print('P/C = ' + PC)
print('EPS next 5Y = ' + EPS_next_5Y)
print('ROE = ' + ROE)
print('52W Range = ' + FiftyTwoWeek_Range)
print('Perf YTD = ' + Perf_YTD)
print('Dividend = ' + Dividend)
print('P/FCF = ' + P_FCF)
print('EPS past 5Y = ' + EPS_past_5Y)
print('ROI = ' + ROI)
print('52W High = ' + FiftyTwoWeek_High)
print('Beta = ' + Beta)
print('Dividend % = ' + Dividend_Percent)
print('Quick Ratio = ' + Quick_Ratio)
print('Sales past 5Y = ' + Sales_past_5Y)
print('Gross Margin = ' + Gross_Margin)
print('52W Low = ' + FiftyTwoWeek_Low)
print('ATR = ' + ATR)
print('Employees = ' + Employees)
print('Current Ratio = ' + Current_Ratio)
print('Sales Q/Q = ' + Sales_QQ)
print('Oper. Margin = ' + Oper_Margin)
print('RSI (14) = ' + RSI_14)
print('Volatility = ' + Volatility)
print('Optionable = ' + Optionable)
print('Debt/Eq = ' + Debt_Eq)
print('EPS Q/Q = ' + EPS_QQ)
print('Profit Margin = ' + Profit_Margin)
print('Rel Volume = ' + Rel_Volume)
print('Prev Close = ' + Prev_Close)
print('Shortable = ' + Shortable)
print('LT Debt/Eq = ' + LT_Debt_Eq)
print('Earnings = ' + Earnings)
print('Payout = ' + Payout)
print('Avg Volume = ' + Avg_Volume)
print('Price = ' + Price)
print('Recom = ' + Recom)
print('SMA20 = ' + SMA20)
print('SMA50 = ' + SMA50)
print('SMA200 = ' + SMA200)
print('Volume = ' + Volume)
print('Change = ' + Change)

sys.stdout = original
print("-- END STOCK DATA --")   

print("")

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
