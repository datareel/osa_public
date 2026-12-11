#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

# Include script used to calculate a process script's run time.

function calc_runtime() {
    # Caller must supply a start and finish time by adding the following
    # lines at the top and bottom of the script or function:
    #
    # START=$(date +%s)
    # ...
    # FINISH=$(date +%s)
    #
    # source calc_runtime.sh
    # calc_runtime $START $FINISH
    #

    START="$1"
    FINISH="$2"

    diff=$((FINISH - START))
    echo -n "Total Run Time: "
    HRS=`expr $diff / 3600`
    MIN=`expr $diff % 3600 / 60`
    SEC=`expr $diff % 3600 % 60`
    if [ $HRS -gt 0 ]
	then
	echo -n "$HRS hrs. "
    fi
    if [ $MIN -gt 0 ]
	then
	echo -n "$MIN mins. "
    fi
    if [ $SEC -gt 0 ]
	then
	if [ $MIN -gt 0 ]
	    then
	    echo "and $SEC secs."
	elif [ $HRS -gt 0 ]
	    then
	    echo "and $SEC secs."
	else
	    echo "$SEC secs."
	fi
    fi
}
