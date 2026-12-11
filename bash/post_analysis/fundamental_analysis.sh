#!/bin/bash
# -----------------------------------------------------------
# BASH Script
# Operating System(s): RHEL/CENTOS
# Run Level(s): 3, 5
# Shell: BASH shell
# Original Author(s): DataReel Software Development
# File Creation Date: 10/31/2021
# Date Last Modified: 10/05/2026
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

# BASH script used to automate the Python make_stock_profile.py
# program used to gather data and build a stock profiles.
#
# -----------------------------------------------------------

VERSION=2.01

ERROR_LEVEL=0

function usage {
    echo "$0 [ options ]"
    echo "   -w Watchlist directories with many *.txt lists"
    echo "   -W Use this watch only"
    echo "   -S Use single stock only -S EVTL"
    echo "   -s Number of seconds to sleep between scrapes"
    echo "   -o Output data directory"
    echo "   -e Use this exclude list file"
    echo "   -t Exclude today if files already downloaded"
    echo "   -c Get chart"
    echo "   -p Get Yahoo finance profile"
    echo "   -d Get Finviz data"
    echo "   -n Get Finviz news"
    echo "   -q Get Finviz quick screen"
    echo "   -C Specify a custom chart program"
    echo "   -P Specify a custom profile program"
    echo "   -N Specify a custom new program"
    echo "   -D Specify a custom data program"
    echo "   -Q Specify a custom quick screen program"
    echo "   -h help"
}

source calc_runtime.sh

VARdir="/tmp/$(whoami)/make_stock_profiles/var"

watchlist_dir="../../watchlists"
log_dir="${HOME}/open_stock_data/logs"
output_data="${HOME}/open_stock_data"
exclude_list=""
single_watchlist=""
single_stock_name=""

MYPWD=$(pwd)

profile_program="../../python/post_analysis/make_stock_profile.py"
news_program="../../python/post_analysis/get_stock_news_headlines.py"
data_program="../../python/post_analysis/get_stock_data.py"
quick_screen_program="../../python/post_analysis/quick_screen_stock.py"
chart_program="../../python/get_charts/get_daily_stock_chart.py"

sleep_seconds=10

get_profile=0
get_data=0
get_news=0
get_quick_screen=0
get_chart=0
exclude_today=0

while getopts "hpqdncte::S::s::o::W::w::l::P::N::D::Q::C::" arg; do
  case $arg in
    p) 
	get_profile=1
	;;
    d) 
	get_data=1
	;;
    n) 
	get_news=1
	;;
    q) 
	get_quick_screen=1
	;;
    c) 
	get_chart=1
	;;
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
    C)
	chart_program=${OPTARG}
	;;
    N)
	news_program=${OPTARG}
	;;
    D)
	data_program=${OPTARG}
	;;
    P)
	profile_program=${OPTARG}
	;;
    Q)
	quick_screen_program=${OPTARG}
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

echo "Make stock profiles version ${VERSION}"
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
echo "Quick screen program: ${quick_screen_program}"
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

function RunFundamentalAnalysis() {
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
	if [ $get_chart -eq 1 ]; then 
	    RUNCMD="${chart_program} ${SYMBOL} --path=${output_data}"
	    echo "Execute: ${RUNCMD}"
	    ${RUNCMD} > ${log_dir}/${SYMBOL}_get_chart.txt
	    cd ${MYPWD}
	    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
	    sleep ${sleep_seconds}
	fi
	
	if [ $get_profile -eq 1 ]; then 
	    RUNCMD="${profile_program} ${SYMBOL} --path=${output_data} --watchlist=${watchlist_name}"
	    echo "Execute: ${RUNCMD}"
	    ${RUNCMD} > ${log_dir}/${SYMBOL}_get_profile.txt
	    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
	    sleep ${sleep_seconds}
	fi

	if [ $get_data -eq 1 ]; then
	    RUNCMD="${data_program} ${SYMBOL} --path=${output_data} --watchlist=${watchlist_name}"
	    echo "Execute: ${RUNCMD}"
	    ${RUNCMD} > ${log_dir}/${SYMBOL}_get_data.txt
	    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
	    sleep ${sleep_seconds}
	fi

	if [ $get_news -eq 1 ]; then
	    RUNCMD="${news_program} ${SYMBOL} --path=${output_data} --watchlist=${watchlist_name}"
	    echo "Execute: ${RUNCMD}"
	    ${RUNCMD} > ${log_dir}/${SYMBOL}_get_news.txt
	    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
	    sleep ${sleep_seconds}
	fi

	if [ $get_quick_screen -eq 1 ]; then 
	    RUNCMD="${quick_screen_program} ${SYMBOL} --path=${output_data} --watchlist=${watchlist_name}"
	    echo "Execute: ${RUNCMD}"
	    ${RUNCMD} > ${log_dir}/${SYMBOL}_get_quick_screen.txt
	    echo "Sleeping between site scrapes for ${sleep_seconds} seconds"
	    sleep ${sleep_seconds}
	fi
}

if [ "${single_stock_name}" != "" ]; then
    RunFundamentalAnalysis ${single_stock_name}
else
    error_count=0;

    for f in ${files}; do
	watchlist_name=$(basename $f | sed s/'.txt'/''/g)
	echo "Getting stock profiles for ${watchlist_name} watchlist"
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
	    
	    RunFundamentalAnalysis "${SYMBOL}"
	    let error_count=error_count+ERROR_LEVEL

	    if [ ${ERROR_LEVEL} -eq 0 ]; then
		echo ${SYMBOL} >> ${processed_file}
	    fi
	    
	done < $f
    done
fi

echo "Archiving the processed log to processed_$(date +%Y%m%d_%H%M%S).log"
cp -fpv ${processed_file} ${VARdir}/processed_$(date +%Y%m%d_%H%M%S).log

echo ""
echo "Data collection complete"

FINISH=$(date +%s)

calc_runtime $START $FINISH

exit ${ERROR_LEVEL}
# -----------------------------------------------------------
# *******************************
# ********* End of File *********
# *******************************
