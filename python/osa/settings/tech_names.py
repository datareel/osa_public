# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""The names of the technical entry checks (cores/tech_checks.py, docs/tech_checks.md), here so that the settings
loader can refuse a bad tech_checks name without the cores package, and the tech-bars file's path (written by the
market data job, read by the SIP manager). The twin of cpp/src/settings/tech_names.*."""
import os

TF_NAMES = ("1m", "5m", "15m", "4h", "1d")
READING_NAMES = ("sma50", "sma200", "ema9", "ema20", "macd", "rsi50", "sar")


def _is_tf(s):
    return s in TF_NAMES


def _len(s, hi):
    """A length 1..hi (at most four digits)."""
    if not s or len(s) > 4 or not (s.isascii() and s.isdigit()):
        return False
    return 1 <= int(s) <= hi


def _kind(s):
    return s in ("sma", "ema")


def valid_check_name(name):
    if not isinstance(name, str):
        return False
    if name.startswith("any:"):   # any:<check>|<check>...: one of them passes (no nested any)
        parts = name[4:].split("|")
        if len(parts) < 2:
            return False
        return all(not p.startswith("any:") and valid_check_name(p) for p in parts)
    if name == "chart_1m_setup":
        return True
    a = name.split(":")
    if len(a) == 2 and _is_tf(a[1]):
        return a[0] in READING_NAMES or a[0] in ("up", "rsi_range", "macd_breakout", "macd_breakout_ema",
                                                 "stochrsi_k_over_d")
    if len(a) == 3 and a[0] == "vwap_n_above":
        return _is_tf(a[1]) and _len(a[2], 1000)
    if len(a) == 4 and a[0] == "ma_above":
        return _kind(a[1]) and _is_tf(a[2]) and _len(a[3], 300)
    if len(a) == 5 and a[0] == "ma_cross":
        return _kind(a[1]) and _is_tf(a[2]) and _len(a[3], 300) and _len(a[4], 300)
    return False


def tech_bars_path(prod_data, day, symbol):
    """$OSA_PROD_DATA/market/tech_bars/<day>/<SYM>.json (schema tech_bars/1); day YYYY-MM-DD."""
    return os.path.join(prod_data, "market", "tech_bars", day, symbol + ".json")
