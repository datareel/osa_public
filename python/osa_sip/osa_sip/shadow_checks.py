# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""
The Python checks that run beside the C++ SIP parts, each with an off switch (design rule 11/09: "all python shadows are
off"). Every one is ON by default (today's behaviour). Off stops only the Python re-run / compare beside a C++ part
that succeeded; every C++ error, timeout or missing binary still falls back to Python as before.

    name    what turns off                                              switch file (touch = off, rm = on)       env
    pool    the Python analyze_ticker + daytrade.build check of the     var/osa_sip_run_cpp/pool_check.off       OSA_SIP_POOL_CHECK
            C++ bar pool (pool.<core> = cpp; pool_parity.jsonl stops);
            the Finviz check is fed from the C++ published rows
    inputs  the diff of the C++ inputs gather with the Python export    var/osa_sip_run_cpp/inputs_diff.off      OSA_SIP_INPUTS_DIFF
            (inputs.<core> = cpp; inputs_parity.jsonl stops; the
            Python export still runs: it feeds the C++ gather)
    regime  the Python market regime beside the C++ one                 var/osa_sip_run_cpp/regime_check.off     OSA_REGIME_CHECK
            (regime.<core> = cpp; C++ is published without the compare)
    fit     the C++ shadow fit + Python fit compare before the C++      var/osa_regression_cpp/fit_check.off     OSA_REGRESSION_FIT_CHECK
            live write (fit.<model> = cpp; osa_sip_regression.sh)

The environment (off|on) wins over the file (tests, an emergency). A check whose C++ part is not switched to cpp is
not affected. Each run logs which mode ran (production.jsonl 'checks', fit_gate.jsonl 'check',
market_regime/parity.jsonl 'check'). Rollback of all four (the next run):

    rm -f $OSAvar/osa_sip_run_cpp/{pool_check,inputs_diff,regime_check}.off $OSAvar/osa_regression_cpp/fit_check.off

    python3 -m osa_sip.shadow_checks status [--data DIR]
"""
import os
from pathlib import Path

# name: (environment variable, folder under <data>/var, switch file)
SWITCHES = {
    'pool': ('OSA_SIP_POOL_CHECK', 'osa_sip_run_cpp', 'pool_check.off'),
    'inputs': ('OSA_SIP_INPUTS_DIFF', 'osa_sip_run_cpp', 'inputs_diff.off'),
    'regime': ('OSA_REGIME_CHECK', 'osa_sip_run_cpp', 'regime_check.off'),
    'fit': ('OSA_REGRESSION_FIT_CHECK', 'osa_regression_cpp', 'fit_check.off'),
}
WHAT = {
    'pool': 'pool check (Python analysis + daytrade.build beside the C++ bar pool)',
    'inputs': 'inputs diff (C++ inputs gather vs the Python export)',
    'regime': 'regime check (Python market regime beside the C++ one)',
    'fit': 'fit check (C++ shadow fit + Python fit compare before the C++ live write)',
}
OFF_WORDS = ('off', '0', 'no', 'false')
ON_WORDS = ('on', '1', 'yes', 'true')


def var_dir(data_root):
    """<data>/var: $OSAvar when no data root is given (as market_regime.var_root)."""
    if data_root is None and os.environ.get('OSAvar'):
        return Path(os.environ['OSAvar'])
    root = Path(data_root or os.environ.get('OSA_DATA') or os.environ.get('OSAdata') or '~/osa_data').expanduser()
    return root / 'var'


def switch_file(name, data_root=None):
    _, sub, fname = SWITCHES[name]
    return var_dir(data_root) / sub / fname


def check(name, data_root=None, env=None):
    """('on' | 'off', why) for one check. Never raises: an unreadable switch = on (today's behaviour)."""
    env = os.environ if env is None else env
    var, _, _ = SWITCHES[name]
    v = str(env.get(var, '')).strip().lower()
    if v in OFF_WORDS:
        return 'off', var
    if v in ON_WORDS:
        return 'on', var
    try:
        f = switch_file(name, data_root)
        if f.exists():
            return 'off', f"switch {f.name}"
    except Exception:           # noqa: BLE001
        pass
    return 'on', 'default'


def off(name, data_root=None, env=None):
    return check(name, data_root, env)[0] == 'off'


def status_rows(main):
    """[('INFO', name, detail)] for osa_ctl / proc_check: an off check is a switch, never a WARN or FAIL (its parity
    report stops on purpose)."""
    out = []
    for name in SWITCHES:
        state, why = check(name, main)
        out.append(('INFO', f"{WHAT[name]}: {'check off (' + why + ')' if state == 'off' else 'on'}",
                    f"the parity report stops; C++ errors still fall back to Python" if state == 'off' else ''))
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog='python3 -m osa_sip.shadow_checks', description=__doc__.split('\n\n')[0])
    ap.add_argument('command', choices=['status'])
    ap.add_argument('--data', type=Path, default=None)
    a = ap.parse_args(argv)
    for name in SWITCHES:
        state, why = check(name, a.data)
        print(f"{name:<7} {state:<4} ({why})  {switch_file(name, a.data)}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
