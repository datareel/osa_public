# Sourced (not run) by the SIP wrappers: the Alpaca market data key (APCA_API_KEY_ID / APCA_API_SECRET_KEY) for
# the SIP's bars and gainers scan (Alpaca SIP; the Finviz quote store, then Yahoo are the backups) and the news
# slots' volume test. Data only: no order ever goes to Alpaca. The key comes from the encrypted secrets database
# only (automate/osa_keys.sh group news; no plain-text file); only the APCA pair is added (the other news keys this
# job did not already have are left out), nothing is printed, and a database that can't be read leaves it unset
# (an ERROR line on stderr; the runs then use the backups).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${APCA_API_KEY_ID:-}" ]; then
    _omk_had=""
    for _omk_v in BENZINGA_API_KEY POLYGON_API_KEY FINNHUB_API_KEY TIINGO_API_KEY MARKETAUX_API_TOKEN ALPHAVANTAGE_API_KEY \
                  MASSIVE_API_KEY OSA_SEC_USER_AGENT; do
        [ -n "${!_omk_v:-}" ] && _omk_had="${_omk_had} ${_omk_v}"
    done
    source "${OSA_PUBLIC_REPO:-${HOME}/git/osa_public}/automate/osa_keys.sh" news
    for _omk_v in BENZINGA_API_KEY POLYGON_API_KEY FINNHUB_API_KEY TIINGO_API_KEY MARKETAUX_API_TOKEN ALPHAVANTAGE_API_KEY \
                  MASSIVE_API_KEY OSA_SEC_USER_AGENT; do
        case " ${_omk_had} " in *" ${_omk_v} "*) ;; *) unset ${_omk_v} ;; esac
    done
    unset _omk_had _omk_v
fi
