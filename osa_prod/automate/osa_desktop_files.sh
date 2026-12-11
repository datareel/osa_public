#!/bin/bash
#
# OSA desktop files (osa_prod) - GNOME menu entries and task bar icons for the C++ OSA windows and the prod launcher.
#
#   osa_desktop_files.sh             dry run: print the files it would write
#   osa_desktop_files.sh --install   write them for this user
#   osa_desktop_files.sh --remove    remove them
#
# GNOME shows a window's icon in the task bar and the Activities overview only when a .desktop
# file matches the window: on Wayland by the application id (the program name of the C++ GUIs),
# on X11 by WM_CLASS (StartupWMClass). This writes, for the current user:
#   ~/.local/share/applications/osa_<window>.desktop     one per window below
#   ~/.local/share/icons/hicolor/<size>/apps/osa.png      the OSA icon, 16 to 256 pixels
#   ~/.local/share/icons/hicolor/scalable/apps/osa.svg    the OSA icon as SVG
# The icon is the ocacore.com site style OSA tile (cpp/osamon/icons, copied from claude_code_docs
# ocacore/site_style_icons/osa_icon; personal 12/08/2026).
#
#   osa_cockpit           C++  every account and trader      cpp/bin/osa_cockpit
#   osa_trades            C++  SIP trader trades            cpp/bin/osa_trades
#   osa_trader_flow       C++  SIP trader flow              cpp/bin/osa_trader_flow
#   osa_manual_trade      C++  manual trades                cpp/bin/osa_manual_trade
#   osa_regression        C++  regression models            cpp/bin/osa_regression
#   osa_confidence        C++  SIP confidence model (live)   cpp/bin/osa_confidence
#   osa_validation        C++  SIP day trade validation      cpp/bin/osa_validation
#   osa_sip               C++  stocks in play (the SIP page)  cpp/bin/osa_sip
#   osa_sip_cone          C++  the SIP page on the forecast cone  cpp/bin/osa_sip --chart=cone
#   osa_news              C++  news, hot list and queue      cpp/bin/osa_news
#   osa_learn             C++  news learning database        cpp/bin/osa_learn
#   osa_prod_journal      C++  the trading journal           cpp/bin/osa_journal_app
#   osa_prod_picks        C++  picks: technical and news     cpp/bin/osa_picks_app
#   osa_prod_settings_*   C++  the settings windows (sip, trader, api, news)  cpp/bin/osa_settings --window=W
#   osa_prod_launcher     C++  the OSA prod apps launcher    automate/osa_launcher.sh  (no category: GNOME's Other)
#
# osa_prod is the only home of the C++ windows (personal 11/23/2026); osa_public's osa_desktop_files.sh writes the
# entries of its Python Tk windows and its Python launcher. The same window ids as before, so an entry that pointed
# at osa_public's old cpp/bin is rewritten to osa_prod's by --install.
# Run again after moving the repo; the entries point at OSA_REPO (default this checkout).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_REPO}" ]; then
    export OSA_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
fi

ACTION=dry_run
case "$1" in
    "") ;;
    --install) ACTION=install ;;
    --remove) ACTION=remove ;;
    -h|--help) sed -n '2,/^# NOTICE/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "ERROR - Unknown argument $1 (use --install, --remove or no argument for a dry run)"; exit 1 ;;
esac

APPS_DIR=${XDG_DATA_HOME:-${HOME}/.local/share}/applications
ICONS_DIR=${XDG_DATA_HOME:-${HOME}/.local/share}/icons/hicolor
ICON_SRC=${OSA_REPO}/cpp/osamon/icons
SIZES="16 24 32 48 64 128 256"

# id|name|comment|command|categories ("-": none, so GNOME lists it under Other; default Office;Finance;)
WINDOWS="osa_cockpit|OSA Cockpit|Every account and trader in real time: P&L, positions, what each trader is doing, misses and the rule scorecard|${OSA_REPO}/cpp/bin/osa_cockpit
osa_trades|OSA SIP Trader Trades|Open positions, round trips and the equity curve of the SIP trader|${OSA_REPO}/cpp/bin/osa_trades
osa_trader_flow|OSA SIP Trader Flow|What the SIP trader is doing, ticker by ticker|${OSA_REPO}/cpp/bin/osa_trader_flow
osa_manual_trade|OSA Manual Trades|Hand a trade to the SIP trader|${OSA_REPO}/cpp/bin/osa_manual_trade
osa_regression|OSA Regression Models|The SIP and SIP trader regression models and your overrides|${OSA_REPO}/cpp/bin/osa_regression
osa_confidence|OSA SIP Confidence Model|The SIP confidence model and today's session scores, live|${OSA_REPO}/cpp/bin/osa_confidence
osa_validation|OSA SIP Day Trade Validation|Today's picks scored live and every validated day, model against trader|${OSA_REPO}/cpp/bin/osa_validation
osa_sip|OSA Stocks in Play|The SIP page: each session's top 10, blended and gainers, with the site's charts|${OSA_REPO}/cpp/bin/osa_sip
osa_sip_cone|OSA Forecast Cone|The SIP page opened on the forecast cone: each pick's cone chart, and the cone in words|${OSA_REPO}/cpp/bin/osa_sip --chart=cone
osa_news|OSA News|The news, the hot list and the queue, with the instant checks|${OSA_REPO}/cpp/bin/osa_news
osa_learn|OSA News Learning|What ran, what the news stack caught and missed, and why|${OSA_REPO}/cpp/bin/osa_learn
osa_prod_journal|OSA Journal (prod)|Every trade by date and time with its plan, technicals, patterns and loss review|${OSA_REPO}/cpp/bin/osa_journal_app
osa_prod_picks|OSA Picks (prod)|Each SIP pick's technical checks and gate verdict next to its headlines|${OSA_REPO}/cpp/bin/osa_picks_app
osa_prod_settings_sip|OSA SIP Settings (prod)|The SIP process manager: when and how the SIP runs start|${OSA_REPO}/cpp/bin/osa_settings --window=sip
osa_prod_settings_trader|OSA SIP Trader Settings (prod)|The SIP trader, paper and live accounts, every broker|${OSA_REPO}/cpp/bin/osa_settings --window=trader
osa_prod_settings_api|OSA SIP Trader API Settings (prod)|The SIP trader's API stack, one tab per broker API|${OSA_REPO}/cpp/bin/osa_settings --window=api
osa_prod_settings_news|OSA News Queue and Hot List Settings (prod)|The news queue passes, the hot list ratings and the instant checks|${OSA_REPO}/cpp/bin/osa_settings --window=news
osa_prod_launcher|OSA Prod Apps|Pick and start the OSA C++ windows (osa_prod)|${OSA_REPO}/automate/osa_launcher.sh|-"

OBSOLETE=""

desktop_file() {   # id name comment command categories
    cat <<EOF
[Desktop Entry]
Type=Application
Name=$2
Comment=$3
Exec=$4
Icon=osa
Terminal=false
EOF
    [ "$5" != "-" ] && echo "Categories=${5:-Office;Finance;}"
    echo "StartupWMClass=$1"
}

# Writes a file only when it is new or different, through a temp file renamed into place: GNOME Shell
# watches these folders and crashed (gnome-shell 49.4 SEGV in libgio, 2026-10-29) when every desktop
# file was truncated and rewritten at once. put SRC DEST: 0 when DEST changed, 1 when it was already so.
changed=0
put() {
    if [ -f "$2" ] && cmp -s "$1" "$2"; then return 1; fi
    mkdir -p "$(dirname "$2")"
    cp -f "$1" "$2.tmp.$$" && mv -f "$2.tmp.$$" "$2" && changed=1
}
TMP=$(mktemp) || exit 1
trap 'rm -f "${TMP}"' EXIT

if [ ! -f "${ICON_SRC}/osa_icon_64.png" ]; then
    echo "ERROR - Missing the OSA icons in ${ICON_SRC}"
    exit 1
fi

while IFS='|' read -r id name comment command categories; do
    file=${APPS_DIR}/${id}.desktop
    case ${ACTION} in
        dry_run)
            echo "Would write ${file}:"
            desktop_file "${id}" "${name}" "${comment}" "${command}" "${categories}" | sed 's/^/    /'
            ;;
        install)
            desktop_file "${id}" "${name}" "${comment}" "${command}" "${categories}" > "${TMP}"
            if put "${TMP}" "${file}"; then echo "Wrote ${file}"; else echo "Unchanged ${file}"; fi
            ;;
        remove)
            if [ -f "${file}" ]; then rm -f "${file}" && changed=1 && echo "Removed ${file}"; fi
            ;;
    esac
done <<< "${WINDOWS}"

# Entries of windows that no longer exist
for id in ${OBSOLETE}; do
    file=${APPS_DIR}/${id}.desktop
    [ -f "${file}" ] || continue
    case ${ACTION} in
        dry_run) echo "Would remove ${file} (no longer used)" ;;
        install|remove) rm -f "${file}" && changed=1 && echo "Removed ${file} (no longer used)" ;;
    esac
done

for size in ${SIZES}; do
    icon=${ICONS_DIR}/${size}x${size}/apps/osa.png
    case ${ACTION} in
        dry_run) echo "Would copy ${ICON_SRC}/osa_icon_${size}.png to ${icon}" ;;
        install) if put "${ICON_SRC}/osa_icon_${size}.png" "${icon}"; then echo "Wrote ${icon}"; else echo "Unchanged ${icon}"; fi ;;
        remove) if [ -f "${icon}" ]; then rm -f "${icon}" && changed=1 && echo "Removed ${icon}"; fi ;;
    esac
done

icon=${ICONS_DIR}/scalable/apps/osa.svg
case ${ACTION} in
    dry_run) echo "Would copy ${ICON_SRC}/osa_icon.svg to ${icon}" ;;
    install) if put "${ICON_SRC}/osa_icon.svg" "${icon}"; then echo "Wrote ${icon}"; else echo "Unchanged ${icon}"; fi ;;
    remove) if [ -f "${icon}" ]; then rm -f "${icon}" && changed=1 && echo "Removed ${icon}"; fi ;;
esac

if [ ${ACTION} != dry_run ] && [ ${changed} = 0 ]; then
    echo "Done. Nothing changed."
elif [ ${ACTION} != dry_run ]; then
    command -v update-desktop-database > /dev/null && update-desktop-database "${APPS_DIR}" 2> /dev/null
    command -v gtk-update-icon-cache > /dev/null && gtk-update-icon-cache -q -t "${ICONS_DIR}" 2> /dev/null
    echo "Done. Open the windows again; GNOME picks up new desktop files within a few seconds."
else
    echo "Dry run: nothing written. Run with --install to write these files."
fi
exit 0
