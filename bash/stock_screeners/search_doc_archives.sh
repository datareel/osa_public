#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Space serparated list of archive doc dirs
export document_dirs="${HOME}/Desktop ${HOME}/Documents"

SYMBOL="${1^^}"
VERBOSE=0
DISPLAY_SOURCE=1

if [ "${SYMBOL}" == "" ]; then
    echo "ERROR - You must provide a stock symbol"
    exit 0
fi

MYPWD=$(pwd)

for d in ${document_dirs}; do
    if [ ${VERBOSE} -eq 1 ]; then
	echo "Searching archive dir ${d} for symbol ${SYMBOL}"
    fi
    cd ${d}
    files=$(find -type f -print)
    for f in ${files}; do
	file ${f} | grep text &> /dev/null
	if [ $? -eq 0 ]; then
	    if [ ${VERBOSE} -eq 1 ]; then
		echo "${f}"
	    fi
	    # This is a text file
	    grep ${SYMBOL} ${f}
	    if [ $? -eq 0 ] && [ ${DISPLAY_SOURCE} -eq 1 ]; then
		echo "${d}/${f}"
		echo ""
	    fi	    
	fi
    done
done

cd ${MYPWD}

../../python/post_analysis/quick_screen_stock.py ${SYMBOL}
../../python/post_analysis/get_stock_news_headlines.py ${SYMBOL}

exit 0
