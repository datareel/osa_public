#!/bin/bash
#
# OSA desktop files - GNOME menu entries and task bar icons for the OSA windows.
#
#   osa_desktop_files.sh             dry run: print the files it would write
#   osa_desktop_files.sh --install   write them for this user
#   osa_desktop_files.sh --remove    remove them
#
# GNOME shows a window's icon in the task bar and the Activities overview only when a .desktop
# file matches the window: on Wayland by the application id (the program name of the C++ GUIs),
# on X11 by WM_CLASS (StartupWMClass). The C++ windows' entries are written by osa_prod's osa_desktop_files.sh
# (osa_prod is their only home since 11/23/2026). This writes, for the current user:
#   ~/.local/share/applications/osa_<window>.desktop     one per window below
#   ~/.local/share/icons/hicolor/<size>/apps/osa.png      the OSA icon (ocacore.com site style tile), 32 to 128 pixels
#
#   osa_cockpit_tk         Tk   OSA Cockpit                   automate/osa_cockpit_gui.sh
#   osa_trader_flow_tk     Tk   OSA SIP Trader Flow           automate/osa_trader_flow_gui.sh
#   osa_trades_tk          Tk   OSA SIP Trader Trades         automate/osa_trades_gui.sh
#   osa_regression_tk      Tk   OSA Regression Models         automate/osa_regression_gui.sh
#   osa_confidence_tk      Tk   OSA SIP Confidence Model      automate/osa_confidence_gui.sh
#   osa_validation_tk      Tk   OSA SIP Day Trade Validation  automate/osa_validation_gui.sh
#   osa_sip_tk             Tk   OSA Stocks in Play            automate/osa_sip_gui.sh
#   osa_sip_cone_tk        Tk   OSA Forecast Cone             automate/osa_sip_gui.sh --chart=cone
#   osa_news_tk            Tk   OSA News                      automate/osa_news_gui.sh
#   osa_learn_tk           Tk   OSA News Learning             automate/osa_learn_gui.sh
#   osa_settings_sip      Tk   SIP Settings (process manager)  automate/osa_settings_gui.sh gui --window sip
#   osa_settings_trader   Tk   SIP Trader Settings           automate/osa_settings_gui.sh gui --window trader
#   osa_settings_api      Tk   SIP Trader API Settings       automate/osa_settings_gui.sh gui --window api
#   osa_settings_news     Tk   News Queue and Hot List       automate/osa_settings_gui.sh gui --window news
#   osa_manual_trade_tk   Tk   manual trades (Python)        automate/osa_manual_trade_gui.sh
#   osa_hold_manual_tk    Tk   TAM / FAM manual trades       automate/osa_hold_manual_gui.sh
#   osa_picks_tk          Tk   picks: technical and news     automate/osa_picks_gui.sh
#   osa_journal_tk        Tk   the trading journal           automate/osa_journal_gui.sh
#   osa_launcher          Tk   the OSA apps launcher         automate/osa_launcher.sh  (no category: GNOME's Other)
#
# The Tk windows set their WM_CLASS to these names (settings_gui.WINDOWS, manual_gui.WM_CLASS, hold_manual_gui.WM_CLASS,
# picks_gui.WM_CLASS, journal_app.WM_CLASS, launcher.WM_CLASS).
# --install also removes osa_settings.desktop (the single settings window, split up on 2026-10-29).
# Run again after moving the repo; the entries point at OSA_PUBLIC_REPO (default ~/git/osa_public).
#
# NOTICE: Rules based automation from public market data. It is not financial advice.

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

if [ -z "${OSA_PUBLIC_REPO}" ]; then
    export OSA_PUBLIC_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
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
ICON_SRC=${OSA_PUBLIC_REPO}/python/osa_sip/osa_sip/static   # the Tk windows' icons (the C++ windows' are in osa_prod)
SIZES="32 64 128"

# id|name|comment|command|categories ("-": none, so GNOME lists it under Other; default Office;Finance;)
WINDOWS="osa_cockpit_tk|OSA Cockpit|Every account and trader in one window: P&L, positions, what each trader is doing, misses, rule scorecard|${OSA_PUBLIC_REPO}/automate/osa_cockpit_gui.sh
osa_trader_flow_tk|OSA SIP Trader Flow|What the SIP trader is doing, ticker by ticker, with the trader controls|${OSA_PUBLIC_REPO}/automate/osa_trader_flow_gui.sh
osa_trades_tk|OSA SIP Trader Trades|Open positions, round trips, working orders and the P&L curve|${OSA_PUBLIC_REPO}/automate/osa_trades_gui.sh
osa_regression_tk|OSA Regression Models|The SIP and SIP trader regression models and your overrides|${OSA_PUBLIC_REPO}/automate/osa_regression_gui.sh
osa_confidence_tk|OSA SIP Confidence Model|The SIP confidence model and today's session scores, live|${OSA_PUBLIC_REPO}/automate/osa_confidence_gui.sh
osa_validation_tk|OSA SIP Day Trade Validation|Today's picks scored live and every validated day, model against trader|${OSA_PUBLIC_REPO}/automate/osa_validation_gui.sh
osa_sip_tk|OSA Stocks in Play|The SIP page: pre-market, day, after-hours and overnight top 10s, blended and gainers, with charts|${OSA_PUBLIC_REPO}/automate/osa_sip_gui.sh
osa_sip_cone_tk|OSA Forecast Cone|The SIP page opened on the forecast cone: each pick's cone chart, and the cone in words|${OSA_PUBLIC_REPO}/automate/osa_sip_gui.sh --chart=cone
osa_news_tk|OSA News|The news, the hot list and the queue, with the instant checks; double-click to trade|${OSA_PUBLIC_REPO}/automate/osa_news_gui.sh
osa_learn_tk|OSA News Learning|What ran, what the news stack caught and missed, and the phrases and sources behind it|${OSA_PUBLIC_REPO}/automate/osa_learn_gui.sh
osa_settings_sip|OSA SIP Settings|The SIP process manager: when and how the SIP runs start|${OSA_PUBLIC_REPO}/automate/osa_settings_gui.sh gui --window sip
osa_settings_trader|OSA SIP Trader Settings|The SIP trader, paper and live accounts|${OSA_PUBLIC_REPO}/automate/osa_settings_gui.sh gui --window trader
osa_settings_api|OSA SIP Trader API Settings|The SIP trader's API stack, one tab per broker API (Webull)|${OSA_PUBLIC_REPO}/automate/osa_settings_gui.sh gui --window api
osa_settings_news|OSA News Queue and Hot List Settings|The news queue passes, the hot list ratings and the instant checks|${OSA_PUBLIC_REPO}/automate/osa_settings_gui.sh gui --window news
osa_manual_trade_tk|OSA Manual Trades (Python)|Hand a trade to the SIP trader (Tk window)|${OSA_PUBLIC_REPO}/automate/osa_manual_trade_gui.sh gui
osa_hold_manual_tk|OSA TAM / FAM Manual Trades (Python)|Your own buys and sells in a dev TAM / FAM core's virtual account (Tk window)|${OSA_PUBLIC_REPO}/automate/osa_hold_manual_gui.sh
osa_picks_tk|OSA Picks (Python)|Each SIP pick's technical checks and gate verdict next to its headlines|${OSA_PUBLIC_REPO}/automate/osa_picks_gui.sh
osa_journal_tk|OSA Journal|Every trade by date and time with its plan, technicals, patterns and loss review|${OSA_PUBLIC_REPO}/automate/osa_journal_gui.sh
osa_launcher|OSA Apps|Pick and start the OSA apps|${OSA_PUBLIC_REPO}/automate/osa_launcher.sh|-"

OBSOLETE="osa_settings osa_settings_paper osa_settings_live osa_settings_manager osa_settings_history"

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
