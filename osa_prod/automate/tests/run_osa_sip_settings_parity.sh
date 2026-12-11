#!/bin/bash
#
# run_osa_sip_settings_parity.sh - OPT-IN check (needs the development checkout): the generated
# cpp/osa_sip_driver/sip_settings_defaults.h against the development Python it was generated from:
#   SETTINGS_DEFAULTS_JSON  == dataclasses.asdict(osa_sip.config.Settings())   (every key, every default)
#   SETTINGS_FLAGS_JSON     == osa_sip.cli.build_parser()'s settings options    (option, field, takes a value, type,
#                              choices); the development-only options are a fixed list below, and the run modes
#                              both parsers have that set no setting (--print-settings) another one, checked in
#                              osa_sip_driver.cpp
#   MODEL_DEFAULTS_JSON     == osa_sip.model_params.DEFAULTS (with its sip block)
#   MODEL_TABLES_JSON       == model_params STEPS, RANGES, SIP_TICKER_LISTS, SIP_WHOLE, SIP_COUNTS, SIP_BOOLS,
#                              SIP_CHOICES, SIP_STEPS, SETTINGS_KEYS, META_KEYS
# Differences on purpose (not errors): fetch_source ("cpp" in production, "python" in development) and finviz_auth
# (development only; production reads FINVIZ_AUTH_TOKEN from the environment).
#
#   OSA_PARITY_DEV=~/git/osa_public automate/tests/run_osa_sip_settings_parity.sh
#
# Reads only: nothing is written outside a scratch folder (mktemp). Exit 0 same, 1 a difference, 2 no development
# checkout (the check did not run).

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

set -u
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
DEV=${OSA_PARITY_DEV:-}
if [ -z "${DEV}" ] || [ ! -f "${DEV}/python/osa_sip/osa_sip/config.py" ]; then
    echo "run_osa_sip_settings_parity: needs the development checkout: OSA_PARITY_DEV=<osa_public> (not run)" >&2
    exit 2
fi
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true OSA_ALERT_DISABLE=1   # a test never alerts the owner
HDR=${REPO}/cpp/osa_sip_driver/sip_settings_defaults.h
SCR=$(mktemp -d)
trap 'rm -rf "${SCR}"' EXIT
cd "${SCR}" || exit 1
PYTHONPATH="${DEV}/python/osa_sip" OSAdata="${SCR}" OSA_DATA="${SCR}" python3 - "${DEV}/python/osa_sip" "${HDR}" "$(cd "${DEV}" && pwd)" <<'PY'
import argparse, dataclasses, json, re, sys
sys.path.insert(0, sys.argv[1])
from osa_sip import cli, config, model_params as mp

src = open(sys.argv[2]).read()
def grab(name):
    m = re.search(r'\b' + name + r' =\s*(.*?);', src, re.S)
    if not m:
        raise SystemExit(f'{name} not in {sys.argv[2]}')
    return json.loads(''.join(re.findall(r'R"OSAJ\((.*?)\)OSAJ"', m.group(1), re.S)))
def norm(x):
    return json.loads(json.dumps(x, default=list))

bad = []
ON_PURPOSE = {'fetch_source': ('python', 'cpp'), 'finviz_auth': ('', '<missing>')}
dev = norm(dataclasses.asdict(config.Settings()))
for k, v in dev.items():                     # the script paths: the repo root is {REPO} in the generated header
    if isinstance(v, str) and v.startswith(sys.argv[3] + '/'):
        dev[k] = '{REPO}' + v[len(sys.argv[3]):]
prod = grab('SETTINGS_DEFAULTS_JSON')
for k in sorted(set(dev) | set(prod)):
    a, b = dev.get(k, '<missing>'), prod.get(k, '<missing>')
    if k in ON_PURPOSE and (a, b) == ON_PURPOSE[k]:
        continue
    if a != b:
        bad.append(f'setting {k}: DEV {json.dumps(a)[:120]} PROD {json.dumps(b)[:120]}')

DEV_ONLY = {'--confidence', '--confidence-lookback', '--core', '--data-dir', '--finviz-auth', '--help', '--inputs',
            '--log-level', '--now-for-tests', '--record', '--replay-from', '--session-scores', '--shares', '--snapshot',
            '--tickers-file', '--trader-replay', '--validate', '--version', '-f', '-h'}
# run modes both have that set no setting: osa_sip_driver parses them itself (osa_sip_driver.cpp), so they are not in
# SETTINGS_FLAGS_JSON (--print-settings: print the settings record a run would use and exit, cli.print_settings)
DRIVER_MODES = {'--print-settings'}
parser = cli.build_parser()
by_opt = {o: a for a in parser._actions for o in a.option_strings}
flags = grab('SETTINGS_FLAGS_JSON')
seen = set()
for f in flags:
    o = f['opt']
    seen.add(o)
    a = by_opt.get(o)
    if a is None:
        bad.append(f'flag {o}: PROD only')
        continue
    takes = a.nargs != 0
    # a switch: store_false into the field, or store_true into no_<field> that the settings invert (cli.build_settings)
    inverted = not takes and a.dest == 'no_' + f['field'] and a.const is True and f.get('value') is False
    if a.dest != f['field'] and not inverted:
        bad.append(f'flag {o}: field DEV {a.dest} PROD {f["field"]}')
    const = (not o.startswith('--no-')) if isinstance(a, argparse.BooleanOptionalAction) else a.const
    if not takes and not inverted and 'value' in f and const != f['value']:
        bad.append(f'flag {o}: value DEV {const} PROD {f["value"]}')
    if takes != bool(f.get('takes')):
        bad.append(f'flag {o}: takes a value DEV {takes} PROD {f.get("takes")}')
    if takes and a.type is not None and getattr(a.type, '__name__', '') != f.get('type'):
        bad.append(f'flag {o}: type DEV {getattr(a.type, "__name__", a.type)} PROD {f.get("type")}')
    dc = list(a.choices) if a.choices else None
    if dc != f.get('choices'):
        bad.append(f'flag {o}: choices DEV {dc} PROD {f.get("choices")}')
extra = set(by_opt) - seen - DEV_ONLY - DRIVER_MODES
drv = open(sys.argv[2].replace('sip_settings_defaults.h', 'osa_sip_driver.cpp')).read()
for o in sorted(DRIVER_MODES):
    if o not in by_opt:
        bad.append(f'flag {o}: a driver mode the DEV parser no longer has')
    if f'"{o}"' not in drv:
        bad.append(f'flag {o}: a driver mode osa_sip_driver.cpp does not parse')
for o in sorted(extra):
    bad.append(f'flag {o}: DEV only (not in the PROD settings record, not a known development option)')

md = norm(mp.DEFAULTS)
pm = grab('MODEL_DEFAULTS_JSON')
for k in sorted(set(md) | set(pm)):
    if k == 'sip':
        continue
    if md.get(k) != pm.get(k):
        bad.append(f'model {k}: DEV {json.dumps(md.get(k))[:120]} PROD {json.dumps(pm.get(k))[:120]}')
ds, ps = md.get('sip', {}), pm.get('sip', {})
for k in sorted(set(ds) | set(ps)):
    if ds.get(k) != ps.get(k):
        bad.append(f'model sip.{k}: DEV {json.dumps(ds.get(k))[:120]} PROD {json.dumps(ps.get(k))[:120]}')

tables = {'steps': mp.STEPS, 'ranges': mp.RANGES, 'sip_ticker_lists': mp.SIP_TICKER_LISTS, 'sip_whole': mp.SIP_WHOLE,
          'sip_counts': mp.SIP_COUNTS, 'sip_bools': mp.SIP_BOOLS, 'sip_choices': mp.SIP_CHOICES, 'sip_steps': mp.SIP_STEPS,
          'settings_keys': mp.SETTINGS_KEYS, 'meta_keys': mp.META_KEYS}
pt = grab('MODEL_TABLES_JSON')
for k in sorted(set(tables) | set(pt)):
    a, b = norm(tables.get(k, '<missing>')), pt.get(k, '<missing>')
    if a != b:
        bad.append(f'table {k}: DEV {json.dumps(a)[:120]} PROD {json.dumps(b)[:120]}')

print(f'settings {len(prod)} keys, flags {len(flags)}, model {len(pm)} + sip {len(ps)} keys, tables {len(pt)}')
for b in bad:
    print('DIFF', b)
print('settings parity: ' + ('SAME' if not bad else f'{len(bad)} difference(s)'))
sys.exit(1 if bad else 0)
PY
