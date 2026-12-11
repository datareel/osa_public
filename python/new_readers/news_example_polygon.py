#!/usr/bin/env python3
# *******************************
# ******** Start of File ********
# *******************************
# -----------------------------------------------------------
# Python Script
# Operating System: RHEL/CENTOS
# Python version used: 3.x
# Produced By: DataReel Software Development Team
# File Creation Date: 10/31/2026
# Date Last Modified: 10/31/2026
# Copyright (c) 2026 DataReel Software Development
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

# Example stub: Polygon.io ticker news. In the OSA news API stack this is a framework only
# (apis/polygon.py: settings, key name and endpoint notes, no fetch yet).
# Key: POLYGON_API_KEY
# Needed before it reads news: the fetch for /v2/reference/news (Polygon is kept apart from Massive).
#
#   ./news_example_polygon.py        prints what is in place and what is missing

# -----------------------------------------------------------
import sys

from news_example_common import apis, load_store_keys

if __name__ == '__main__':
    load_store_keys()
    api = apis.get('polygon')
    d = api.describe()
    print(f"{d['title']}: framework only ({d['available']})")
    print(f"  kind {d['kind']}, keys {', '.join(d['keys']) or 'none'}, settings file {d['settings_file']}")
    print("  " + api.DOC)
    sys.exit(2)

# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
