#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

output_data="${HOME}/open_stock_data/social_media_feeds"
if [ ! -d ${output_data} ]; then mkdir -pv ${output_data}; fi
echo "Downloading 15 minute data from https://dashboard.nbshare.io/api/v1/apps/reddit"
DATEEXT="$(date +%Y%m%d_%H%M%S)"
curl -XGET 'https://dashboard.nbshare.io/api/v1/apps/reddit' > ${output_data}/wallstreetbets_${DATEEXT}.json
echo "Output file: ${output_data}/wallstreetbets_${DATEEXT}.json"
echo ""
