# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# The Python reference for run_osa_sip_shorts_tests.sh: osa_public shorts.build on a run folder's rows.jsonl
#   python3 py_shorts.py <osa_public>/python/osa_sip RUN_FOLDER PHASE OUT_CSV
import sys, json, datetime, types, io
sys.path.insert(0, sys.argv[1])
import pandas as pd
from osa_sip import shorts
from osa_sip import storage
run=sys.argv[2]
meta=json.load(open(run+'/inputs/meta.json'))
rows=[json.loads(l) for l in open(run+'/out/rows.jsonl')]
df=pd.DataFrame(rows)
st=meta['settings']
s=types.SimpleNamespace(short_top=st['short_top'], short_min_score=st.get('short_min_score',40.0), min_price=st.get('min_price',1.0))
ns=meta.get('now_ns')
import zoneinfo
now=datetime.datetime.fromtimestamp(ns/1e9, zoneinfo.ZoneInfo('America/New_York')).replace(tzinfo=None)
phase=json.load(open(run+'/out/lists.json')).get('phase') if False else sys.argv[3]
out=shorts.build(df.to_dict(orient='records'), s, now, phase)
fr=shorts.to_frame(out).round(4)
storage.atomic_write_csv(fr, __import__('pathlib').Path(sys.argv[4]))
print(len(out))
