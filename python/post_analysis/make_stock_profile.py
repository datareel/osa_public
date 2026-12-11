#!/usr/bin/python3
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team 
# File Creation Date: 10/31/2021  
# Date Last Modified: 02/21/2022 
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

# Python program used to gather data and build a stock profile

# This program requires the yfinance Python API.
# To install yfinance using pip:

# pip3 install yfinance --upgrade --no-cache-dir
# pip3 install pandas_datareader

# pip2 install yfinance --upgrade --no-cache-dir
# pip2 install pandas_datareader 

# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse

import yfinance as yf

program_name = "Open Stock Make Stock Profile"
version = 121
program_acronym = "osmsp_version_" + str(version)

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

quick_summary_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_quick_summary_" + file_timestamp + ".txt"
options_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_options_chain_" + file_timestamp + ".txt"
detailed_summary_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_detailed_summary_" + file_timestamp + ".txt"
swing_trade_analysis = output_path + "/" + SYMBOL + "_" + program_acronym + "_swing_trade_analysis_" + file_timestamp + ".txt"

##news_file = output_path + "/" + SYMBOL + "_" + program_acronym + "_news_" + file_timestamp + ".txt"

print("Output Path = " + output_path)
print("Quick Summary File = " + quick_summary_file)
print("Options File = " + options_file)
print("Detailed Summary File = " + detailed_summary_file)
print("Swing Trade Analysis = " + swing_trade_analysis)

##print("News File = " + news_file)

# Get the stock data
stock = yf.Ticker(SYMBOL)

# Process the stock output data
if 'exchange' in stock.info.keys():
   exchange = stock.info['exchange']
   if exchange is None:
      exchange = ""
else:
   exchange = ""

if 'longName' in stock.info.keys():
   longName = stock.info['longName']
   if longName is None:
      longName = ""
else:
   longName = ""

if 'industry' in stock.info.keys():
   industry = stock.info['industry']
   if industry is None:
      industry = ""
else:
   industry = ""

if 'city' in stock.info.keys():
   city = stock.info['city']
   if city is None:
      city = ""
else:
   city = ""

if 'state' in stock.info.keys():
   state = stock.info['state']
   if state is None:
      state = ""
else:
   state = ""

if 'website' in stock.info.keys():
   website = stock.info['website']
   if website is None:
      website = ""
else:
   website = ""

if 'sharesShort' in stock.info.keys():
   sharesShort = stock.info['sharesShort']
   if sharesShort is None:
      sharesShort = 0
else:
   sharesShort = 0

if 'floatShares' in stock.info.keys():
   floatShares = stock.info['floatShares']
   if floatShares is None:
      floatShares = 0
else:
   floatShares = 0

if 'totalRevenue' in stock.info.keys():
   totalRevenue = stock.info['totalRevenue']
   if totalRevenue is None:
      totalRevenue = 0
else:
   totalRevenue = 0

if 'marketCap' in stock.info.keys():
   marketCap = stock.info['marketCap']
   if marketCap is None:
      marketCap = 0
else:
   marketCap = 0

if 'forwardEps' in stock.info.keys():
   forwardEps = stock.info['forwardEps']
   if forwardEps is None:
      forwardEps = 0
else:
   forwardEps = 0

if 'trailingEps' in stock.info.keys():
   trailingEps = stock.info['trailingEps']
   if trailingEps is None:
      trailingEps = 0
else:
   trailingEps = 0

if 'forwardPE' in stock.info.keys():
   forwardPE = stock.info['forwardPE']
   if forwardPE is None:
      forwardPE = 0
else:
   forwardPE = 0

if 'trailingPE' in stock.info.keys():
   trailingPE = stock.info['trailingPE']
   if trailingPE is None:
      trailingPE = "0"
else:
   trailingPE = 0

if 'debtToEquity' in stock.info.keys():
   debtToEquity = stock.info['debtToEquity']
   if debtToEquity is None:
      debtToEquity = 0
else:
   debtToEquity = 0

if 'returnOnEquity' in stock.info.keys():
   returnOnEquity = stock.info['returnOnEquity']
   if returnOnEquity is None:
      returnOnEquity = 0
else:
   returnOnEquity = 0

if floatShares == 0:
   shortInterest = 0
else:
   shortInterest = (sharesShort / floatShares) * 100

if 'shortRatio' in stock.info.keys():
   shortRatio = stock.info['shortRatio']
   if shortRatio is None:
      shortRatio = 0
else:
   shortRatio = 0

if 'fullTimeEmployees' in stock.info.keys():
   fullTimeEmployees = stock.info['fullTimeEmployees']
   if fullTimeEmployees is None:
      fullTimeEmployees = 0
else:
   fullTimeEmployees = 0

if 'totalRevenue' in stock.info.keys():
   totalRevenue = stock.info['totalRevenue']
   if totalRevenue is None:
      totalRevenue = 0
else:
   totalRevenue = 0
      
if 'totalCash' in stock.info.keys():
   totalCash = stock.info['totalCash']
   if totalCash is None:
      totalCash = 0
else:
   totalCash = 0
      
if 'totalDebt' in stock.info.keys():
   totalDebt = stock.info['totalDebt']
   if totalDebt is None:
      totalDebt = 0
else:
   totalDebt = 0
      
if 'dayLow' in stock.info.keys():
   dayLow = stock.info['dayLow']
   if dayLow is None:
      dayLow = 0
else:
   dayLow = 0
      
if 'dayHigh' in stock.info.keys():
   dayHigh = stock.info['dayHigh']
   if dayHigh is None:
      dayHigh = 0
else:
   dayHigh = 0
      
if 'targetHighPrice' in stock.info.keys():
   targetHighPrice = stock.info['targetHighPrice']
   if targetHighPrice is None:
      targetHighPrice = 0
else:
   targetHighPrice = 0
      
if 'averageVolume10days' in stock.info.keys():
   averageVolume10days = stock.info['averageVolume10days']
   if averageVolume10days is None:
      averageVolume10days = 0
else:
   averageVolume10days = 0
      
if 'averageVolume' in stock.info.keys():
   averageVolume = stock.info['averageVolume']
   if averageVolume is None:
      averageVolume = 0
else:
   averageVolume = 0
      
if 'fiftyTwoWeekHigh' in stock.info.keys():
   fiftyTwoWeekHigh = stock.info['fiftyTwoWeekHigh']
   if fiftyTwoWeekHigh is None:
      fiftyTwoWeekHigh = 0
else:
   fiftyTwoWeekHigh = 0
      
if 'fiftyTwoWeekLow' in stock.info.keys():
   fiftyTwoWeekLow = stock.info['fiftyTwoWeekLow']
   if fiftyTwoWeekLow is None:
      fiftyTwoWeekLow = 0
else:
   fiftyTwoWeekLow = 0
      
if 'bookValue' in stock.info.keys():
   bookValue = stock.info['bookValue']
   if bookValue is None:
      bookValue = 0
else:
   bookValue = 0
      
if 'heldPercentInstitutions' in stock.info.keys():
   heldPercentInstitutions = stock.info['heldPercentInstitutions']
   if heldPercentInstitutions is None:
      heldPercentInstitutions = 0
else:
   heldPercentInstitutions = 0
      
if 'targetHighPrice' in stock.info.keys():
   targetHighPrice = stock.info['targetHighPrice']
   if targetHighPrice is None:
      targetHighPrice = 0
else:
   targetHighPrice = 0
      
if 'freeCashflow' in stock.info.keys():
   freeCashflow = stock.info['freeCashflow']
   if freeCashflow is None:
      freeCashflow = 0
else:
   freeCashflow = 0
      
if 'grossProfits' in stock.info.keys():
   grossProfits = stock.info['grossProfits']
   if grossProfits is None:
      grossProfits = 0
else:
   grossProfits = 0
      
if 'targetLowPrice' in stock.info.keys():
   targetLowPrice = stock.info['targetLowPrice']
   if targetLowPrice is None:
      targetLowPrice = 0
else:
   targetLowPrice = 0
      
if 'ebitda' in stock.info.keys():
   ebitda = stock.info['ebitda']
   if ebitda is None:
      ebitda = 0
else:
   ebitda = 0
      
if 'currentPrice' in stock.info.keys():
   currentPrice = stock.info['currentPrice']
   if currentPrice is None:
      currentPrice = 0
else:
   currentPrice = 0
      
if 'priceToBook' in stock.info.keys():
   priceToBook = stock.info['priceToBook']
   if priceToBook is None:
      priceToBook = 0
else:
   priceToBook = 0
      
if 'heldPercentInsiders' in stock.info.keys():
   heldPercentInsiders = stock.info['heldPercentInsiders']
   if heldPercentInsiders is None:
      heldPercentInsiders = 0
else:
   heldPercentInsiders = 0
      
if 'enterpriseValue' in stock.info.keys():
   enterpriseValue = stock.info['enterpriseValue']
   if enterpriseValue is None:
      enterpriseValue = 0
else:
   enterpriseValue = 0
      
if 'lastSplitDate' in stock.info.keys():
   lastSplitDate = stock.info['lastSplitDate']
   if lastSplitDate is None:
      lastSplitDate = -1
else:
   lastSplitDate = -1
      
if 'lastSplitFactor' in stock.info.keys():
   lastSplitFactor = stock.info['lastSplitFactor']
   if lastSplitFactor is None:
      lastSplitFactor = 0
else:
   lastSplitFactor = 0

print("-- BEGIN QUICK SUMMARY --")   
writer = PrintAndWrite(sys.stdout, quick_summary_file)
sys.stdout = writer
print("Quick Summary")
print(long_datetime)
print("Epoch Time: " + str(etime))
print(SYMBOL + " [" + exchange + "]")
print(longName)
print(industry)
if not state:
   print(city)
else:
   print(city + ", " + state)
print("Number of Full Time Employees = " + format(fullTimeEmployees, ","))
print(website)
print("------")
print("")

print("Price Action:")
print("Day Low = " + str(dayLow))
print("Day High = " + str(dayHigh))
print("Current Price = " + str(currentPrice))
print("Average Volume = " + format(averageVolume, ","))
print("Average Volume 10 days = " + format(averageVolume10days, ","))
print("Fifty Two Week Low = " + str(fiftyTwoWeekLow))
print("Fifty Two Week High = " + str(fiftyTwoWeekHigh))
print("Target Low Price = " + str(targetLowPrice))
print("Target High Price = " + str(targetHighPrice))
print("")

print("Fundamental Analysis:")
print("Public Float Shares = " + format(floatShares, ","))
print("Market Cap = " + format(marketCap, ","))
print("Enterprise Value = " + format(enterpriseValue, ","))
print("Total Revenue = " + format(totalRevenue, ","))
print("Total Cash = " + format(totalCash, ","))
print("Total Debt = " + format(totalDebt, ","))
print("Free Cash Flow = " + format(freeCashflow, ","))
print("Gross Profits = " + format(grossProfits, ","))
print("EBITDA = " + format(ebitda, ","))
print("Book Value = " + str(bookValue))
print("Price To Book = " + str(priceToBook))
print("Percent Shares Held By Institutions = " + str(heldPercentInstitutions))
print("Percent Shares Held By Insiders = " + str(heldPercentInsiders))
if lastSplitDate != -1:
   print("Last Split Date = " + time.ctime(lastSplitDate))
   print("Last Split Factor = " + str(lastSplitFactor))
print("")

print("Trailing EPS = " + str(trailingEps))
print("Forward EPS = " + str(forwardEps))
print("Forward PE = " + str(forwardPE))
print("Trailing PE = " + str(trailingPE))
print("Debt To Equity = " + str(debtToEquity) + " (mrq)")
print("Return On Equity = " + str(returnOnEquity))
print("Short Interest = " + str(round(shortInterest, 2)) + "%")
print("Shares Short = " + format(sharesShort, ","))
print("Short Ratio = " + str(shortRatio))

stock_calendar = stock.calendar
print(stock_calendar)
writer.closefile()
sys.stdout = original
print("-- END QUICK SUMMARY --")   
print("")

print("-- BEGIN DETAILED SUMMARY  --")
writer = PrintAndWrite(sys.stdout, detailed_summary_file)
sys.stdout = writer
print("Detailed Summary")
print("Epoch Time: " + str(etime))
print(long_datetime)
print(SYMBOL + " [" + exchange + "]")
print(longName)
print(industry)
if not state:
   print(city)
else:
   print(city + ", " + state)
print(website)
print("------")
print("")
stock_history = stock.history(period="max")
print("-- BEGIN STOCK HISTORY --")
print(stock_history.head())
print(stock_history.tail())
print("-- END STOCK HISTORY --")
print("")

print(" -- BEGIN STOCK SPLITS --")
stock_splits = stock.splits
print(stock_splits)
print(" -- END STOCK SPLITS --")
print("")

print(" -- BEGIN STOCK ACTIONS --")
stock_actions = stock.actions
print(stock_actions)
print(" -- END STOCK ACTIONS --")
print("")

print(" -- BEGIN STOCK CALENDAR --")
stock_calendar = stock.calendar
print(stock_calendar)
print(" -- END STOCK CALENDAR --")
print("")

print(" -- BEGIN STOCK DIVIDENDS --")
stock_dividends = stock.dividends
print(stock_dividends)
print(" -- END STOCK DIVIDENDS --")
print("")

print(" -- BEGIN STOCK FINANCIALS --")
stock_financials = stock.financials
print(stock_financials)
print(" -- END STOCK FINANCIALS --")
print("")

print(" -- BEGIN STOCK QUARTERLY FINANCIALS --")
stock_quarterly_financials = stock.quarterly_financials
print(stock_quarterly_financials)
print(" -- END STOCK QUARTERLY FINANCIALS --")
print("")

print(" -- BEGIN STOCK MAJOR_HOLDERS --")
stock_major_holders = stock.major_holders
print(stock_major_holders)
print(" -- END STOCK MAJOR_HOLDERS --")
print("")

print(" -- BEGIN STOCK INSTITUTIONAL HOLDERS --")
stock_institutional_holders = stock.institutional_holders
print(stock_institutional_holders)
print(" -- END STOCK INSTITUTIONAL HOLDERS --")
print("")

print(" -- BEGIN STOCK BALANCE SHEET --")
stock_balance_sheet = stock.balance_sheet
print(stock_balance_sheet)
print(" -- END STOCK BALANCE SHEET --")
print("")

print(" -- BEGIN STOCK QUARTERLY BALANCE SHEET --")
stock_quarterly_balance_sheet = stock.quarterly_balance_sheet
print(stock_quarterly_balance_sheet)
print(" -- END STOCK QUARTERLY BALANCE SHEET --")
print("")

print(" -- BEGIN STOCK CASHFLOW --")
stock_cashflow = stock.cashflow
print(stock_cashflow)
print(" -- END STOCK CASHFLOW --")
print("")

print(" -- BEGIN STOCK QUARTERLY_CASHFLOW --")
stock_quarterly_cashflow = stock.quarterly_cashflow
print(stock_quarterly_cashflow)
print(" -- END STOCK QUARTERLY_CASHFLOW --")
print("")

print(" -- BEGIN STOCK EARNINGS --")
stock_earnings = stock.earnings
print(stock_earnings)
print(" -- END STOCK EARNINGS --")
print("")

print(" -- BEGIN STOCK QUARTERLY EARNINGS --")
stock_quarterly_earnings = stock.quarterly_earnings
print(stock_quarterly_earnings)
print(" -- END STOCK QUARTERLY EARNINGS --")
print("")

print(" -- BEGIN STOCK SUSTAINABILITY --")
stock_sustainability = stock.sustainability
print(stock_sustainability)
print(" -- END STOCK SUSTAINABILITY --")
print("")

print(" -- BEGIN STOCK RECOMMENDATIONS --")
stock_recommendations = stock.recommendations
print(stock_recommendations)
print(" -- END STOCK RECOMMENDATIONS --")
print("")
writer.closefile()
sys.stdout = original
print("-- END DETAILED SUMMARY  --")
print("")

print("-- BEGIN OPTIONS ANALYSIS --")
writer = PrintAndWrite(sys.stdout, options_file)
sys.stdout = writer
print("Options Analysis")
print("Epoch Time: " + str(etime))
print(long_datetime)
print(SYMBOL + " [" + exchange + "]")
print(longName)
print(industry)
if not state:
   print(city)
else:
   print(city + ", " + state)
print(website)
print("------")
print("")

stock_options = stock.options

if not stock_options:
   print(SYMBOL + " is not an optionable stock")

for x in range(len(stock_options)):
   print("Call Options: " + stock_options[x],)
   opt = stock.option_chain(stock_options[x])
   print(opt.calls)
   print("")
   print("Put Options: " + stock_options[x],)
   print(opt.puts)
   print("")

writer.closefile()
sys.stdout = original
print("-- END OPTIONS ANALYSIS --")
print("")

##print(" -- BEGIN STOCK NEWS --")
##writer = PrintAndWrite(sys.stdout, news_file)
##sys.stdout = writer
##stock_news = stock.news
##print("Stock News")
##print("Epoch Time: " + str(etime))
##print(long_datetime)
##print(SYMBOL + " [" + exchange + "]")
##print(longName)
##print(industry)
##if not state:
##   print(city)
##else:
##   print(city + ", " + state)
##print(website)
##print("------")
##print("")
##for x in range(len(stock_news)):
##   news_item = stock_news[x]
##   print(news_item)
##   print("")
##writer.closefile()
##sys.stdout = original
##print(" -- END STOCK NEWS --")
##print("")

print("-- BEGIN SWING TRADE ANALYSIS --")
writer = PrintAndWrite(sys.stdout, swing_trade_analysis)
sys.stdout = writer
print("Swing Trade Analysis")
print(long_datetime)
print("Epoch Time: " + str(etime))
print(SYMBOL + " [" + exchange + "]")
print(longName)
print(industry)
if not state:
   print(city)
else:
   print(city + ", " + state)
print(website)
print("")
print("Key swing trading indicators")
print("------")
print(" |")
print(" EPS - Earnings per share indicates company profits relative to its share price")
print(" Trailing EPS = " + str(trailingEps))
print(" Forward EPS = " + str(forwardEps))
print("------")
print("  |")
print("  P/E ratio - Price per share / EPS indicates if a company is overvalued or undervalued")
print("  Forward PE = " + str(forwardPE))
print("  Trailing PE = " + str(trailingPE))
print("------")
print("   |")
print("   Debt to Equity - Debt most recent quarter divided / Shareholder Equity")
print("   Debt To Equity = " + str(debtToEquity) + " (mrq)")
print("------")
print("    |")
print("    ROE - Return on equity to indicate how well a company is doing with money invested")
print("    Return On Equity = " + str(returnOnEquity))
print("-------")
print("     |")
print("     Short Interest Divide short by float to get short interest, under 5% minor, over 20% major")
print("     Short Interest = " + str(round(shortInterest, 2)) + "%")
print("     Shares Short = " + format(sharesShort, ","))
print("     Short Ratio = " + str(shortRatio))
print("------")
print("")

swing_trade_score = 0

if fullTimeEmployees == 0:
   print("* " + SYMBOL + " has 0 full time employees")

if fullTimeEmployees > 0 and fullTimeEmployees <= 49:
   print("** " + SYMBOL + " only has " + str(fullTimeEmployees) + " full time employees")
   swing_trade_score += 2

if fullTimeEmployees >= 50 and fullTimeEmployees <= 99:
   print("*** " + SYMBOL + " has " + str(fullTimeEmployees) + " full time employees")
   swing_trade_score += 3

if fullTimeEmployees >=	100:
   print("***** " + SYMBOL + " has " + str(fullTimeEmployees) + " full time employees")
   swing_trade_score += 5

if floatShares <= 20000000:
   print("***** " + SYMBOL + " is a low float stock at " + format(floatShares, ",") + " publicly traded shares")
   swing_trade_score += 5

if floatShares >= 20000000 and floatShares <= 100000000:
   print("**** " + SYMBOL + " is a medium float stock at " + format(floatShares, ",") + " publicly traded shares")
   swing_trade_score += 4
      
if floatShares >= 100000000 and floatShares <= 500000000:
   print("*** " + SYMBOL + " is a high float stock at " + format(floatShares, ",") + " publicly traded shares")
   swing_trade_score += 3

if floatShares >= 500000000 and floatShares <= 1000000000:
   print("** " + SYMBOL + " is a very high float stock at " + format(floatShares, ",") + " publicly traded shares")
   swing_trade_score += 2

if shortInterest == 0:
   print("* " + SYMBOL + " is not shortable")
   swing_trade_score += 1

if shortInterest < 5 and shortInterest > 0:
   print("* " + SYMBOL + " has a low short interest less than 5% at " + str(round(shortInterest,2)))
   swing_trade_score += 1

if shortInterest > 5 and shortInterest <= 20:
   print("*** " + SYMBOL + " has a high short interest greater than 5% and less than 20% at " + str(round(shortInterest,2)))
   swing_trade_score += 3

if shortInterest > 20:
   print("***** " + SYMBOL + " has an extremely high short interest greater than 20% at " + str(round(shortInterest,2)))
   swing_trade_score += 5

if floatShares >= 1000000000:
   print("* " + SYMBOL + " is an extremely high float stock at " + format(floatShares, ",") + " publicly traded shares")
   swing_trade_score += 1

if forwardPE == 0:
   print("* " + SYMBOL + " has no forward PE")

if forwardPE < 0:
   print("* " + SYMBOL + " has a negative forward PE of " + str(round(forwardPE, 2)))
   swing_trade_score -= 5

if forwardPE < 10 and forwardPE > 0:
   print("****** " + SYMBOL + " is undervalued with a forward PE of less than 10 at " + str(round(forwardPE, 2)))
   swing_trade_score += 5

if forwardPE >= 10:
   print("* " + SYMBOL + " is overvalued with a forward PE equal to to greater than 10 at " + str(round(forwardPE,2)))
   swing_trade_score += 1

if returnOnEquity == 0:
   print("* " + SYMBOL + " Return on equity is 0")

if returnOnEquity < 0:
   print("* " + SYMBOL + " has a negative return on equity at " + str(round(returnOnEquity, 2)))
   swing_trade_score -= 5

if returnOnEquity > 0:
   print("****** " + SYMBOL + " has a positive return on equity at " + str(round(returnOnEquity, 2)))
   swing_trade_score += 5

if ebitda == 0:
   print("* " + SYMBOL + " EBITDA is 0")
   
if ebitda < 0:
   print("* " + SYMBOL + " has a negative EBITDA at " + format(ebitda, ","))
   swing_trade_score -= 5
   
if ebitda > 0:
   print("****** " + SYMBOL + " has a positive EBITDA at " + format(ebitda, ","))
   swing_trade_score += 5
   
if enterpriseValue > marketCap:
   print("***** " + SYMBOL + " has an enterprise value greater than its market cap " + format(enterpriseValue, ",") + " > " + format(marketCap, ","))
   swing_trade_score += 5
   
if marketCap > enterpriseValue:
   print("* " + SYMBOL + " has an enterprise value less than than its market cap " + format(enterpriseValue, ",") + " < " + format(marketCap, ","))
   swing_trade_score += 1
   
if averageVolume < 1000000:
   print("* " + SYMBOL + " average volume is under 1M at " + format(averageVolume, ","))
   swing_trade_score += 1
   
if averageVolume >= 1000000 and averageVolume <= 20000000:
   print("*** " + SYMBOL + " average volume is between 1M and 20M at " + format(averageVolume, ","))
   swing_trade_score += 3
   
if averageVolume >= 20000000:
   print("***** " + SYMBOL + " average volume is at or above 20M at " + format(averageVolume, ","))
   swing_trade_score += 5
   
if averageVolume > averageVolume10days:
   print("***** " + SYMBOL + " average volume is over the 10 day averageVolume " + format(averageVolume10days, ","))
   swing_trade_score += 5
   
if currentPrice >= targetHighPrice:
   print("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or above its target high price of " + str(round(targetHighPrice, 2)))
   swing_trade_score += 1

if currentPrice < targetHighPrice:
   print("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is below its target high price of " + str(round(targetHighPrice, 2)))
   swing_trade_score += 5
   
if currentPrice <= targetLowPrice:
   print("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or below its target low price of " + str(round(targetLowPrice, 2)))
   swing_trade_score += 1
   
if currentPrice > targetLowPrice:
   print("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is above its target low price of " + str(round(targetLowPrice, 2)))
   swing_trade_score += 5
   
if currentPrice >= fiftyTwoWeekHigh:
   print("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or above its 52 week high price of " + str(round(fiftyTwoWeekHigh, 2)))
   swing_trade_score += 1
   
if currentPrice < fiftyTwoWeekHigh:
   print("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is below its 52 high price of " + str(round(fiftyTwoWeekHigh, 2)))
   swing_trade_score += 5
   
if currentPrice <= fiftyTwoWeekLow:
   print("* " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is at or below its 52 week low price of " + str(round(fiftyTwoWeekLow, 2)))
   swing_trade_score += 1
   
if currentPrice > fiftyTwoWeekLow:
   print("***** " + SYMBOL + " current price of " + str(round(currentPrice, 2)) + " is above its 52 low price of " + str(round(fiftyTwoWeekLow, 2)))
   swing_trade_score += 5

# 11/07/2021: Swing trade analysis has 12 categories with high score of 5 for a total of 60 points
swing_trade_categories = 12
swing_trade_category_high_score = 5
swing_trade_high_score = swing_trade_categories * swing_trade_category_high_score

print("")
swing_trade_score_precent = (swing_trade_score / swing_trade_high_score) * 100
print("Swing trade score for " + SYMBOL + " = " + str(swing_trade_score) + " points out of " + str(swing_trade_high_score) + " possible or " + str(int(round(swing_trade_score_precent, 2))) + "%")
print("sts_csv1:" + SYMBOL + ", " + str(swing_trade_score) + ", " + str(swing_trade_high_score) + ", " + str(int(round(swing_trade_score_precent, 2))) + ", " + csv_date)
print("Swing trade score CSV2 values = Score, SYMBOL, Date, Price, Trailing EPS, Forward PE, Debt To Equity, ROE, Short Interest") 
print("sts_csv2:" + str(int(round(swing_trade_score_precent, 2))) + ", " + SYMBOL + ", " + csv_date + ", " + str(currentPrice) + ", " + str(trailingEps) + ", " + str(forwardPE) + ", " + str(debtToEquity) + ", " + str(returnOnEquity) + ", " + str(round(shortInterest, 2)))
print("")
writer.closefile()
sys.stdout = original
print("-- END SWING TRADE ANALYSIS --")
print("")

print("End of Stock Profile for " + SYMBOL)
print("Data file path:")
print("file://" + output_path)
print("")
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
