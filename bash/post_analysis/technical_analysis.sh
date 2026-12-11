#!/bin/bash
# -----------------------------------------------------------
# BASH Script
# Operating System(s): RHEL/CENTOS
# Run Level(s): 3, 5
# Shell: BASH shell
# Original Author(s): DataReel Software Development
# File Creation Date: 06/05/2022
# Date Last Modified: 10/08/2026
# Copyright (c) 2022-2026 DataReel Software Development
# -----------------------------------------------------------
# ------------- Program Description and Details -------------
# -----------------------------------------------------------
#
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
#
# BASH script used to automate the Python make_stock_profile.py
# program used to gather data and build a stock profiles.
#
# -----------------------------------------------------------

# Set the location to the open stock code repo 
if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
fi

if [ ! -f ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh ]; then
    echo "ERROR - Missing ENV cfg file: ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh"
    exit 1
fi

source ${OSA_PUBLIC_REPO}/bash/env/set_vars.sh

VERSION=2.02

function usage {
    echo "$0 [ options ]"
    echo "   -w Watchlist directories with many *.txt lists"
    echo "   -W Use this watch only"
    echo "   -S Use single stock only -S EVTL"
    echo "   -s Number of seconds to sleep between scrapes"
    echo "   -o Output data directory"
    echo "   -l Log directory"
    echo "   -e Use this exclude list file"
    echo "   -t Exclude today if files already downloaded"
    echo "   -h help"
}

ERROR_LEVEL=0

source ${OSA_PUBLIC_REPO}/bash/utils/calc_runtime.sh

VARdir="${OSAvar}/tmp/$(whoami)/technical_analysis/var"

watchlist_dir="${OSAscreeners}/${OSAdefault_screener}/watchlists"
log_dir="${OSAlogs}"
output_data="${OASdata}/open_stock_data"
exclude_list=""
single_watchlist=""
single_stock_name=""

MYPWD=$(pwd)

sleep_seconds=10

exclude_today=0

while getopts "hte::l::S::s::o::W::w::" arg; do
  case $arg in
    e) 
	exclude_list=${OPTARG}
	;;
    t) 
	exclude_today=1
	;;
    W) 
	single_watchlist=${OPTARG}
	;;
    w) 
	watchlist_dir=${OPTARG}
	;;
    s) 
	sleep_seconds=${OPTARG}
	;;
    S) 
	single_stock_name=${OPTARG}
	;;
    o)
	output_data=${OPTARG}
	;;
    l)
	log_dir=${OPTARG}
	;;
    h | *)
      usage
      exit 0
      ;;
  esac
done

if [ $get_profile -eq 0 ] && [ $get_data -eq 0 ] && [ $get_news -eq 0 ] && [ $get_quick_screen -eq 0 ] && [ $get_chart -eq 0 ]; then
    echo "ERROR - You must specify an operation using -c and/or -p and/or -d and/or -n and/or -q" 
    echo ""
    usage
    exit 1
fi

echo "Technical analysis data collection version ${VERSION}"

if [ "${single_stock_name}" != "" ]; then
    if [[ "${single_stock_name}" =~ ^[[:alnum:]]{1,5}$ ]]; then
	echo "Getting technical analysis for a single stock ${single_stock_name}"
    else
	echo "Invalid: Ticker Symbol fails validation (too long, or contains special characters/spaces)."
	exit 1
    fi
elif [ "${single_watchlist}" != "" ]; then
    echo "Getting technical analysis for a single watchlist"
    echo "Watchlist file: ${single_watchlist}"
else
    echo "Getting technical analysis for all watchlists"
    echo "Watchlist list directory: ${watchlist_dir}"
fi

echo ""
echo "Output data directory: ${output_data}"
echo "Chart program: ${chart_program}"
echo "Profile program: ${profile_program}"
echo "News program: ${news_program}"
echo "Data program: ${data_program}"
echo "Quick screen program: ${qucik_screen_program}"
echo "Log directory: ${log_dir}"
echo "Scrape sleep time: ${sleep_seconds}"
if [ "${exclude_list}" != "" ]; then
    echo "Exclude list file: ${exclude_list}"
    if [ ! -f ${exclude_list} ]; then
	echo "ERROR - Exclude list file does not exist missing: ${exclude_list}"
	echo ""
	exit 1
    fi
fi
echo ""

START=$(date +%s)

mkdir -pv ${VARdir}

if [ ! -d ${watchlist_dir} ]; then mkdir -pv ${watchlist_dir}; fi
if [ ! -d ${output_data} ]; then mkdir -pv ${output_data}; fi
if [ ! -d ${log_dir} ]; then mkdir -pv ${log_dir}; fi

if [ ! -f ${profile_program} ]; then
    echo "ERROR - Missing profile_program: ${profile_program}"
    exit 1
fi

files=$(ls -1 --color=none ${watchlist_dir}/*.txt) 

if [ "${single_watchlist}" != "" ]; then
    if [ ! -f ${single_watchlist} ]; then
	echo "ERROR - Missing specified single watch list file ${single_watchlist}"
	exit 0
    fi
    files=${single_watchlist}
fi

processed_file=${VARdir}/processed.log

# Clear the processed file before entering the main loop
cat /dev/null > ${processed_file}

function RunTechnicalAnalysis() {
   
    SYMBOL="${1}"

    if [[ "${SYMBOL}" =~ ^[[:alnum:]]{1,5}$ ]]; then
	echo "Running technical analysis programs for ${SYMBOL}"
	ERROR_LEVEL=0
    else
	echo "Invalid: Ticker Symbol ${SYMBOL} fails validation (too long, or contains special characters/spaces)."
	ERROR_LEVEL=1
	return
    fi

    # TODO: Check all program return values for errors
    ${OSA_PYTHON_HOME}/post_analysis/get_sar_signals.py ${SYMBOL}
    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
    sleep ${sleep_seconds}
    
    ${OSA_PYTHON_HOME}/post_analysis/get_macd_data.py ${SYMBOL}
    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
    sleep ${sleep_seconds}
    
    ${OSA_PYTHON_HOME}/get_charts/plot_sar.py ${SYMBOL}
    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
    sleep ${sleep_seconds}
    
    ${OSA_PYTHON_HOME}/get_charts/plot_macd.py ${SYMBOL}
    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
    sleep ${sleep_seconds}
    
    echo ${SYMBOL} >> ${processed_file}
}

if [ "${single_stock_name}" != "" ]; then
    RunTechnicalAnalysis ${single_stock_name}
else
    error_count=0;
    
    for f in ${files}; do
	watchlist_name=$(basename $f | sed s/'.txt'/''/g)
	process="YES"
	wname_from_file=$(grep -E 'NAME:' ${f} | awk -F: '{ print $2 }')
	proc_from_file=$(grep -E 'PROC:' ${f} | awk -F: '{ print $2 }' | sed s/' '//g)
	if [ ! -z ${wname_from_file} ]; then watchlist_name=${wname_from_file}; fi
	if [ ! -z ${proc_from_file} ]; then process=${proc_from_file}; fi
	echo "Getting stock profiles for watch list ${watchlist_name} "
	if [ "${process^^}" == "NO" ]; then
	    echo "INFO - Watchlist file has process set to no, skipping file ${f}"
	    continue
	fi

	while read SYMBOL; do
	    echo "${SYMBOL}" | grep "^#" &> /dev/null
	    if [ $? -eq 0 ]; then continue; fi
	    SYMBOL=$(echo "${SYMBOL}" | sed "s/[^[:alnum:]]//g")
	    echo "${SYMBOL}" | grep "^$" &> /dev/null
	    if [ $? -eq 0 ]; then continue; fi
	    SYMBOL=$(echo "${SYMBOL}" | tr [:lower:] [:upper:])
	    echo "Ticker symbol: ${SYMBOL}"
	    
	    if [ "${exclude_list}" != "" ]; then
		grep ${SYMBOL} ${exclude_list} &> /dev/null
		if [ $? -eq 0 ]; then
		    echo "INFO - ${SYMBOL} found in exclude list"
		    echo "INFO - Skipping excluded watchlist entry"
		    continue
		fi
	    fi
	    
	    grep ${SYMBOL} ${processed_file} &> /dev/null
	    if [ $? -eq 0 ]; then
		echo "INFO - Already processed ${SYMBOL} for watchlist ${watchlist_name}"
		echo "INFO - Skipping duplicate watchlist entry"
		# If skipping duplicate make sure the symbol in the watch list gets linked to the parent directory
		if [ ! -d ${output_data}/all_stocks/${SYMBOL} ]; then mkdir -pv ${output_data}/all_stocks/${SYMBOL}; fi
		if [ ! -d ${output_data}/watchlists/${watchlist_name} ]; then mkdir -pv ${output_data}/watchlists/${watchlist_name}; fi
		if [ ! -e ${output_data}/watchlists/${watchlist_name}/${SYMBOL} ]; then
		    ln -s ${output_data}/all_stocks/${SYMBOL} ${output_data}/watchlists/${watchlist_name}/${SYMBOL}
		fi
		continue
	    fi
	    
	    if [ $exclude_today -eq 1 ]; then
		ls --color=none -1rtat ${output_data}/all_stocks/${SYMBOL}/*_$(date +%Y%m%d)_* &> /dev/null
		if [ $? -eq 0 ]; then
		    echo "INFO - ${SYMBOL} files have been downloaded for today"
		    echo "INFO - Skipping duplicate downloads for today as specified with -t option"
		    continue
		fi
	    fi

	    RunTechnicalAnalysis ${SYMBOL}
	    let error_count=error_count+ERROR_LEVEL
	    
	    if [ ${ERROR_LEVEL} -eq 0 ]; then
		echo ${SYMBOL} >> ${processed_file}
	    fi
	    
	done < $f
    done

    ERROR_LEVEL=${error_count}
fi

echo "Archiving the processed log to processed_$(date +%Y%m%d_%H%M%S).log"
cp -fpv ${processed_file} ${VARdir}/processed_$(date +%Y%m%d_%H%M%S).log

echo ""
echo "Technical analysis data collection complete"

FINISH=$(date +%s)

calc_runtime $START $FINISH

exit ${ERROR_LEVEL}
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
