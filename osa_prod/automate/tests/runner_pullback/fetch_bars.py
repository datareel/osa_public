# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
# Alpaca SIP 1-minute bars 04:00-11:00 ET (raw) of each case into BARS_DIR/<day>_<sym>.json (read only; keys from the env)
import json, os, sys, urllib.request, urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo
OUT = sys.argv[1]
CASES = [l.split() for l in open(sys.argv[2]) if l.strip()]
ET = ZoneInfo("America/New_York")
H = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
for c in CASES:
    day, sym = c[0], c[1]
    fn = os.path.join(OUT, f"{day}_{sym}.json")
    if os.path.exists(fn): continue
    start = datetime.fromisoformat(day + "T04:00:00").replace(tzinfo=ET).isoformat()
    end = datetime.fromisoformat(day + "T11:00:00").replace(tzinfo=ET).isoformat()
    bars, tok = [], None
    while True:
        q = {"symbols": sym, "timeframe": "1Min", "start": start, "end": end, "feed": "sip", "adjustment": "raw", "limit": "10000"}
        if tok: q["page_token"] = tok
        req = urllib.request.Request("https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(q), headers=H)
        d = json.load(urllib.request.urlopen(req, timeout=60))
        bars += (d.get("bars") or {}).get(sym, [])
        tok = d.get("next_page_token")
        if not tok: break
    out = []
    for b in bars:
        t = datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(ET).strftime("%Y-%m-%dT%H:%M:%S")
        out.append([t, b["o"], b["h"], b["l"], b["c"], b["v"]])
    json.dump(out, open(fn, "w"))
    print(day, sym, len(out))
