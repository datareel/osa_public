#!/bin/bash

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

starting_value=${1}
ending_value=${2}

if [ "${starting_value=}" == "" ]; then
    echo "You must enter the starting_value="
    exit 1
fi

if [ "${ending_value}" == "" ]; then
    echo "You must enter the ending value"
    exit 1
fi

diff_value=$(echo "${starting_value=} - ${ending_value}" | bc -l)

precent_change=$(echo "scale=2; ${ending_value} / ${starting_value=}" | bc -l)
precent_change=$(echo "scale=2; ${precent_change} * 100" | bc -l)

echo "Starting value = ${starting_value=}"
echo "Ending value = ${ending_value}"
echo "Percent changed = ${precent_change}"
echo ""
