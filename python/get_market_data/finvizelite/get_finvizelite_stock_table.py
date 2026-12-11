#!/usr/bin/env python3
# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
Download Finviz screener tables from the Finviz Elite CSV export (subscription only).

Same output as get_market_data/finvizfinance/get_finvizfinance_stock_table.py, so OSA SIP reads it
the same way, but the data comes from the authenticated Elite export instead of scraping the
screener page, so it is not served the Cloudflare bot wall. Needs a Finviz Elite subscription and
its auth token.

The token is read from FINVIZ_AUTH_TOKEN only (osa_keys.sh finviz), never from argv, where `ps` would show it.

Each table is written to
  <path>/finvizelite_<table>_stock_table_<YYYYmmdd_HHMMSS>_<epoch>.csv
under a temporary name first and renamed when complete, so a reader never sees a half-written file.
A table is only written when every exchange downloaded.

Exit codes: 0 every table written, 2 some tables failed, 1 no table written, 64 bad options/no token.

Examples:
  FINVIZ_AUTH_TOKEN=xxxx get_finvizelite_stock_table.py --tables overview,technical,performance,ownership
  get_finvizelite_stock_table.py --tables valuation,financial,ownership --avg-volume "Over 1M"

NOTICE: For your own use under your Finviz Elite subscription. Not financial advice.
"""

import argparse
import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # make get_market_data importable

from finvizelite.client import (  # noqa: E402
    AVG_VOLUME_CODES, DEFAULT_EXCHANGES, VIEW_CODES, FinvizEliteError, export_table,
)

program_name = "Get Finviz Elite Stock Table"
version = 100

EXIT_OK, EXIT_FAILED, EXIT_PARTIAL, EXIT_USAGE = 0, 1, 2, 64


def table_file_name(table, now):
    """Same shape the OSA scripts look for, with the finvizelite_ prefix."""
    return ("finvizelite_" + table + "_stock_table_" + now.strftime("%Y%m%d_%H%M%S") + "_"
            + str(int(round(now.timestamp(), 0))) + ".csv")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Download Finviz screener tables from the Elite CSV export")
    parser.add_argument('--path', type=str, help='Output directory for the table files')
    parser.add_argument('--table', type=str, help='A single table: ' + ', '.join(VIEW_CODES))
    parser.add_argument('--tables', type=str, help='Several tables separated by commas, e.g. overview,technical')
    parser.add_argument('--avg-volume', default='Over 2M',
                        help='Finviz Average Volume filter, e.g. "Over 1M", or Any for none (default: Over 2M)')
    parser.add_argument('--exchanges', default=','.join(DEFAULT_EXCHANGES),
                        help=f"Exchanges, one request each (default: {','.join(DEFAULT_EXCHANGES)})")
    parser.add_argument('--sleep', type=float, default=2.0, help='Seconds between requests (default: 2)')
    parser.add_argument('--geo', choices=('usa', 'all'), default='usa',
                        help="usa: US companies only (geo_usa, the default); all: every company on the exchanges")
    parser.add_argument('--retries', type=int, default=3, help='Retries of a failed request (default: 3)')
    parser.add_argument('--retry-wait', type=float, default=60.0,
                        help='Seconds before the first retry, doubled each time (default: 60)')
    parser.add_argument('--timeout', type=float, default=60.0, help='Seconds per request (default: 60)')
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
    unknown = [t for t in tables if t not in VIEW_CODES]
    exchanges = [e.strip().upper() for e in args.exchanges.split(',') if e.strip()]
    if unknown or not tables or not exchanges or args.retries < 0 or args.sleep < 0:
        print("ERROR - Unknown table: " + ', '.join(unknown) if unknown else
              "ERROR - Give at least one table and exchange, and no negative retries or times")
        return EXIT_USAGE
    # 'Any' = no average volume filter (the SIP's widened profile export; client.avg_volume_code). Refusing it made
    # every widened profile download fail (11/07: "Finviz profile: 0 tickers")
    if args.avg_volume != 'Any' and args.avg_volume not in AVG_VOLUME_CODES and not args.avg_volume.startswith('sh_avgvol_'):
        print(f"ERROR - Unknown --avg-volume {args.avg_volume!r}; use Any or one of {list(AVG_VOLUME_CODES)}")
        return EXIT_USAGE
    # the token from the environment only (osa_keys.sh finviz): an argv shows in ps and /proc/<pid>/cmdline
    auth = os.environ.get('FINVIZ_AUTH_TOKEN', '')
    if not auth:
        print("ERROR - No Finviz Elite auth token. Set FINVIZ_AUTH_TOKEN (osa_keys.sh finviz).")
        return EXIT_USAGE

    OSAdata = os.getenv("OSAdata") or (os.path.expanduser("~") + "/osa_data")
    OSAproc = os.getenv("OSAproc") or (OSAdata + "/proc")
    OSAvar = os.getenv("OSAvar") or (OSAdata + "/var")
    output_path = args.path or market_data_dir(OSAvar, OSAproc)
    os.makedirs(output_path, exist_ok=True)

    print("Source = Finviz Elite CSV export (subscription)")
    print("Table types = " + ', '.join(tables))
    print("Exchanges = " + ', '.join(exchanges) + ", average volume " + args.avg_volume + ", country " +
          ('USA' if args.geo == 'usa' else 'all'))
    print("Output directory = " + output_path, flush=True)

    written = []
    for table in tables:
        try:
            print(f"Requesting finviz {table} table from the Elite export", flush=True)
            df = export_table(table, auth, exchanges, args.avg_volume, args.retries,
                              args.retry_wait, args.timeout, args.sleep, geo=args.geo)
        except FinvizEliteError as error:
            print(f"ERROR - finviz {table} table not written: {error}", flush=True)
            continue
        now = datetime.datetime.now()
        path = os.path.join(output_path, table_file_name(table, now))
        tmp = os.path.join(output_path, "." + os.path.basename(path) + ".tmp")
        df.to_csv(tmp, index=False)            # clean single schema: no pandas index, no "No." column
        os.replace(tmp, path)
        print(f"Wrote {path} ({len(df)} stocks)", flush=True)
        written.append(table)

    print(f"Download complete: {len(written)} of {len(tables)} tables written", flush=True)
    if len(written) == len(tables):
        return EXIT_OK
    return EXIT_PARTIAL if written else EXIT_FAILED


if __name__ == '__main__':
    sys.exit(main())
