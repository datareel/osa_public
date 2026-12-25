#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The broker HTTPS transport (cpp/src/brokerapi/api_https.*) is linked only into the broker adapters' side (the PROD
# venue and what runs it), never into data code: osa_prod makes no market-data call (CTest no_market_data_feeds).
#   test_https_isolation.sh REPO OSA_SERVICES_BIN OSA_MARKET_BIN OSA_BIN
# 1. CMake: only osa_lib_live links osa_lib_broker_https; no data library does.
# 2. Sources: no file under cpp/src/data, cpp/src/api/osa_services.cpp or osa_market.cpp includes api_https.h,
#    prod_venue.h or sip_manager.h (the headers that bring it in).
# 3. Binaries: the data programs carry none of the transport's symbols; the osa program does (a positive control,
#    so the check can't pass by looking at nothing).
set -u
repo="${1:?repo}"; data_bin="${2:?osa_services}"; market_bin="${3:?osa_market}"; osa_bin="${4:?osa}"
bad=0
users=$(grep -nE 'target_link_libraries\([a-z0-9_]+ [^)]*osa_lib_broker_https' "$repo/osa_prod/cpp/CMakeLists.txt" | grep -vE 'target_link_libraries\(osa_lib_live ')
if [ -n "$users" ]; then echo "FAIL osa_lib_broker_https linked by more than osa_lib_live:"; echo "$users"; bad=1; fi
inc=$(grep -rnE '#include "(api_https|prod_venue|sip_manager)\.h"' "$repo/osa_prod/cpp/src/data" "$repo/osa_prod/cpp/src/api/osa_services.cpp" "$repo/osa_prod/cpp/src/api/osa_market.cpp" 2>/dev/null)
if [ -n "$inc" ]; then echo "FAIL data code includes the transport:"; echo "$inc"; bad=1; fi
syms='osa::brokerapi::(https_transport|net_gate_check|load_broker_network|broker_hosts)'
for b in "$data_bin" "$market_bin"; do
  if nm -C "$b" 2>/dev/null | grep -qE "$syms"; then echo "FAIL $(basename "$b") carries the broker HTTPS transport"; bad=1; fi
done
if ! nm -C "$osa_bin" 2>/dev/null | grep -qE "$syms"; then echo "FAIL positive control: osa has no transport symbol (nm?)"; bad=1; fi
[ $bad -eq 0 ] && echo "broker HTTPS transport only in the broker side (data programs clean)"
exit $bad
