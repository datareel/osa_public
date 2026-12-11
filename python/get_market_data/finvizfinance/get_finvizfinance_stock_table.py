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
# Date Last Modified: 10/16/2026 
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

# Python program used to get stock market data

# This program requires the finvizfinance Python API.
# To install finvizfinance using pip:

# pip3 install finvizfinance --upgrade --no-cache-dir

# -----------------------------------------------------------
#
# Finviz blocks large downloads, so each table is requested one exchange at
# a time (NASDAQ, NYSE, AMEX) with a pause between requests, and finvizfinance
# waits between the result pages of each request. When Finviz still blocks a
# request it is retried after a longer wait. Several tables can be downloaded
# in one run (--tables); they share the same pacing.
#
# Finviz now puts the screener page behind a Cloudflare bot wall, so scraping it
# can fail even from a normal workstation IP ("no table returned"). With a Finviz
# Elite subscription, use get_market_data/finvizelite/get_finvizelite_stock_table.py
# instead: it downloads the same tables from the authenticated Elite CSV export,
# which is not served the bot wall.
#
# Each table is written to
#   <path>/finvizfinance_<table>_stock_table_<YYYYmmdd_HHMMSS>_<epoch>.csv
# under a temporary name first and renamed when complete, so a reader (for
# example the OSA SIP screener) never sees a half written table. A table is
# only written when every exchange downloaded.
#
# Exit codes: 0 every table written, 2 some tables failed, 1 no table written,
# 64 bad options.
#
# Examples:
#   get_finvizfinance_stock_table.py --table overview
#   get_finvizfinance_stock_table.py --tables overview,technical,performance,ownership
#   get_finvizfinance_stock_table.py --tables technical --avg-volume "Over 1M" --sleep 5
# -----------------------------------------------------------
import sys
import os
import time
import datetime
import argparse
import importlib

program_name = "Get Finviz Stock Table"
version = 207
program_acronym = "ossnh_version_" + str(version)

# finvizfinance screener views: table name -> (module, class)
TABLE_VIEWS = {
    "overview": ("finvizfinance.screener.overview", "Overview"),
    "valuation": ("finvizfinance.screener.valuation", "Valuation"),
    "financial": ("finvizfinance.screener.financial", "Financial"),
    "ownership": ("finvizfinance.screener.ownership", "Ownership"),
    "performance": ("finvizfinance.screener.performance", "Performance"),
    "technical": ("finvizfinance.screener.technical", "Technical"),
}
DEFAULT_EXCHANGES = "NASDAQ,NYSE,AMEX"

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_USAGE = 0, 1, 2, 64


def table_file_name(table, now):
    """Same name the OSA scripts look for: ..._<YYYYmmdd_HHMMSS>_<epoch>.csv"""
    return ("finvizfinance_" + table + "_stock_table_" + now.strftime("%Y%m%d_%H%M%S") + "_"
            + str(int(round(now.timestamp(), 0))) + ".csv")


def new_view(table):
    module, name = TABLE_VIEWS[table]
    return getattr(importlib.import_module(module), name)()


def download_exchange(table, exchange, args):
    """One table for one exchange, retried after a longer wait each time Finviz fails or blocks."""
    filters_dict = {
        'Exchange': exchange,
        'Average Volume': args.avg_volume,
        'Country': 'USA'
    }
    wait = args.retry_wait
    for attempt in range(1, args.retries + 2):
        try:
            view = new_view(table)
            view.set_filter(filters_dict=filters_dict)
            print(f"Requesting finviz {table} table for {exchange} (attempt {attempt})", flush=True)
            try:
                df = view.screener_view(verbose=args.verbose, sleep_sec=args.page_sleep)
            except TypeError:   # an older finvizfinance without sleep_sec
                df = view.screener_view(verbose=args.verbose)
            if df is None:
                raise RuntimeError("no table returned")
            print(f"Found {len(df)} matching stocks.", flush=True)
            return df
        except Exception as error:   # finvizfinance raises many kinds: blocked, HTTP, timeout, page changes
            print(f"WARNING - finviz {table} table for {exchange} failed: {type(error).__name__}: {error}",
                  flush=True)
            if attempt > args.retries:
                return None
            print(f"Retrying in {wait:g} seconds", flush=True)
            time.sleep(wait)
            wait *= 2
    return None


def download_table(table, exchanges, args, output_path, first_request):
    """Downloads every exchange of one table and writes the CSV file. Returns the path or None."""
    frames = []
    for exchange in exchanges:
        if not (first_request[0]):
            print(f"Sleeping {args.sleep:g} seconds before next download request", flush=True)
            time.sleep(args.sleep)
        first_request[0] = False
        df = download_exchange(table, exchange, args)
        if df is None:
            print(f"ERROR - finviz {table} table not written: {exchange} could not be downloaded", flush=True)
            return None
        frames.append(df)

    now = datetime.datetime.now()
    path = os.path.join(output_path, table_file_name(table, now))
    tmp = os.path.join(output_path, "." + os.path.basename(path) + ".tmp")
    header_written = False
    for df in frames:
        if df.empty and header_written:
            continue
        df.to_csv(tmp, mode="a" if header_written else "w", header=not header_written)
        header_written = True
    os.replace(tmp, path)
    print(f"Wrote {path} ({sum(len(df) for df in frames)} stocks)", flush=True)
    return path


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Download finviz screener tables for US stocks, one exchange at a time")
    parser.add_argument('--path', required=False, type=str, help='Set a directory for output files')
    parser.add_argument('--table', required=False, type=str,
                        help='Set a table type: ' + ', '.join(TABLE_VIEWS) + ' (default: overview)')
    parser.add_argument('--tables', required=False, type=str,
                        help='Several table types separated by commas, for example overview,technical')
    parser.add_argument('--avg-volume', default='Over 2M', help='Finviz Average Volume filter (default: Over 2M)')
    parser.add_argument('--exchanges', default=DEFAULT_EXCHANGES,
                        help=f'Exchanges requested one at a time (default: {DEFAULT_EXCHANGES})')
    parser.add_argument('--sleep', type=float, default=2.0,
                        help='Seconds between download requests (default: 2)')
    parser.add_argument('--page-sleep', type=float, default=1.0,
                        help='Seconds finvizfinance waits between the result pages of a request (default: 1)')
    parser.add_argument('--retries', type=int, default=3,
                        help='Retries of a failed or blocked request (default: 3)')
    parser.add_argument('--retry-wait', type=float, default=60.0,
                        help='Seconds before the first retry, doubled each time (default: 60)')
    parser.add_argument('--verbose', type=int, default=1, help='finvizfinance progress output, 0 or 1 (default: 1)')
    return parser.parse_args(argv)


def market_data_dir(osa_var, osa_proc):
    """var/stock_market_data; proc/stock_market_data until the 2026-11-02n migration copied it."""
    new, old = osa_var + "/stock_market_data", osa_proc + "/stock_market_data"
    return new if os.path.isdir(new) or not os.path.isdir(old) else old


def main(argv=None):
    print(program_name + " version: " + str(version))
    print("Produced by: DataReel Software Development Team")
    try:
        args = parse_args(argv)
    except SystemExit as stop:
        return EXIT_USAGE if stop.code else EXIT_OK

    names = args.tables if args.tables else (args.table or "overview")
    tables = []
    for name in names.split(','):
        name = name.strip().lower()
        if name and name not in tables:
            tables.append(name)
    unknown = [t for t in tables if t not in TABLE_VIEWS]
    exchanges = [e.strip().upper() for e in args.exchanges.split(',') if e.strip()]
    if unknown or not tables or not exchanges or args.retries < 0 or args.sleep < 0 or args.page_sleep < 0:
        print("ERROR - Unknown table type: " + ', '.join(unknown) if unknown else
              "ERROR - Give at least one table and exchange, and no negative times or retries")
        return EXIT_USAGE

    OSAdata = os.getenv("OSAdata") or (os.path.expanduser("~") + "/osa_data")
    OSAproc = os.getenv("OSAproc") or (OSAdata + "/proc")
    OSAvar = os.getenv("OSAvar") or (OSAdata + "/var")
    output_path = args.path or market_data_dir(OSAvar, OSAproc)
    os.makedirs(output_path, exist_ok=True)
    if not os.path.isdir(output_path):
        print("ERROR - Could not create output directory: " + output_path)
        return EXIT_FAILED

    print("Table types = " + ', '.join(tables))
    print("Exchanges = " + ', '.join(exchanges) + ", average volume " + args.avg_volume + ", country USA")
    print("Output directory = " + output_path, flush=True)

    first_request = [True]
    written = []
    for table in tables:
        if download_table(table, exchanges, args, output_path, first_request):
            written.append(table)

    print(f"Download complete: {len(written)} of {len(tables)} tables written", flush=True)
    if len(written) == len(tables):
        return EXIT_OK
    return EXIT_PARTIAL if written else EXIT_FAILED


if __name__ == '__main__':
    sys.exit(main())
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
