#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# The windows' headless check: each window opens on a hand-made scratch data dir and writes a PNG of itself
# (--snapshot), under a PRIVATE headless display (mutter --headless with its own Wayland display and its own D-Bus
# session). It never uses the desktop's display: DISPLAY, WAYLAND_DISPLAY and DBUS_SESSION_BUS_ADDRESS are unset
# first. When no private display can be started the test is skipped (exit 0, SKIP).
#   test_gui_snapshot.sh REPO BIN_DIR          the PNGs go to $OSA_SNAPSHOT_DIR (default a new temp folder)
set -u
repo="${1:?repo}"
bin="${2:?bin dir}"
for p in osa_cockpit osa_sip osa_news osa_manual_trade osa_launcher; do
  [ -x "$bin/$p" ] || { echo "FAIL: $bin/$p not built"; exit 1; }
done
if ! command -v mutter >/dev/null || ! command -v dbus-run-session >/dev/null; then
  echo "SKIP: no mutter / dbus-run-session for a private headless display"
  exit 0
fi
keep=1
[ -n "${OSA_SNAPSHOT_DIR:-}" ] || keep=0
out="${OSA_SNAPSHOT_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/osa_gui_snap.XXXXXX")}"
mkdir -p "$out"
data="$out/data"; osa="$out/osa_data"
rm -rf "$data" "$osa"
day=2026-12-11

# ---- the scratch osa_prod data dir ----
mkdir -p "$data/cores/alpha/$day" "$data/cores/alpha/var" "$data/cores/tamx/hold" "$data/var"
sed 's/"name": "public"/"name": "alpha"/' "$repo/cores/public/core.json" > "$data/cores/alpha/core.json"
sed 's/"name": "tam_public"/"name": "tamx"/' "$repo/cores/tam_public/core.json" > "$data/cores/tamx/core.json"
echo '{"production": "alpha"}' > "$data/cores/registry.json"
t0=1797001200   # 2026-12-11 10:00 ET
cat > "$data/cores/alpha/$day/journal.jsonl" <<EOF
{"type":"order","id":1,"symbol":"ABC","side":"BUY","otype":"LIMIT","qty":100,"limit":100000,"stop":0,"purpose":"entry","tag":"","risk_stop":95000,"placed":$t0,"time":"${day}T10:00:00"}
{"type":"fill","id":1,"symbol":"ABC","side":"BUY","qty":100,"price":100000,"t":$((t0 + 60)),"purpose":"entry","tag":"","time":"${day}T10:01:00"}
{"type":"order","id":2,"symbol":"ABC","side":"SELL","otype":"STOP","qty":100,"limit":0,"stop":95000,"purpose":"stop","tag":"","risk_stop":0,"placed":$((t0 + 60)),"time":"${day}T10:01:00"}
{"type":"refused","symbol":"DEF","side":"BUY","purpose":"entry","qty":10,"reason":"max_open_positions reached","time":"${day}T10:05:00"}
EOF
cat > "$data/cores/alpha/$day/decisions.jsonl" <<EOF
{"time":"${day}T10:00:00","symbol":"ABC","model":"sip_rules","result":"placed","why":""}
{"time":"${day}T10:05:00","symbol":"DEF","model":"sip_rules","result":"refused","why":"max_open_positions reached"}
EOF
cat > "$data/cores/alpha/$day/inputs.jsonl" <<EOF
{"type":"minute","m":600,"bars":[["ABC",$t0,99000,101000,98000,100500,1000]],"rows":[{"time":$((t0 + 30)),"ticker":"ABC","buy":100000,"add":0,"stop":95000,"t1":105000,"t2":110000,"rr":2.0,"score":80.5,"direction":"Bullish","entry_style":"Breakout"},{"time":$((t0 + 30)),"ticker":"DEF","buy":20000,"add":0,"stop":19000,"t1":22000,"t2":23000,"rr":1.5,"score":70,"direction":"Bullish","entry_style":"Pullback"}]}
EOF
echo '{"cash":24000.0,"equity":25100.0,"realized":0.0,"unrealized":100.0,"positions_open":1,"positions_waiting":0,"last_open":"2026-12-11","last_close":"2026-12-10","steps":3}' > "$data/cores/tamx/hold/status.json"
echo "{\"time\":\"${day}T10:06:00\",\"cores\":{},\"jobs_error\":\"\",\"health\":{\"flags\":[]}}" > "$data/var/manager_status.json"
echo "{\"time\":\"${day}T09:00:00\",\"day\":\"$day\",\"key\":\"demo\",\"level\":\"warn\",\"text\":\"a scratch alert\",\"source\":\"test\"}" > "$data/var/alerts.jsonl"
mkdir -p "$data/cores/alpha/manual/done"
echo '{"schema":"manual_order/1","id":"20261211T095000-0001","core":"alpha","created":"2026-12-11T09:50:00","action":"buy","symbol":"ABC","shares":100,"limit":10.0,"stop":9.5,"target":null,"note":"","result":{"status":"placed","reason":"","at":"2026-12-11T09:51:00"}}' \
  > "$data/cores/alpha/manual/done/20261211T095000-0001.json"

# ---- the old OSA's files (scratch) ----
mkdir -p "$osa/screeners/sip/reports" "$osa/screeners/sip/validation"
printf 'DT_Rank,Session_Day,Ticker,Day_Trade_Score,Entry_Style,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Direction,Entry_State,Tech_Pass,Warnings\n1,%s,ABC,80.5,Breakout,10.00,,9.50,10.50,11.00,2.0,Bullish,Entry still ok,True,\n2,%s,DEF,70,Pullback,2.00,,1.90,2.20,2.30,1.5,Bullish,Chasing,False,"near resistance"\n' "$day" "$day" \
  > "$osa/screeners/sip/reports/sip_daytrade_top10.csv"
printf 'DT_Rank,Session_Day,Ticker,Day_Trade_Score,Outcome,Net_Pct,Trader_Result\n1,%s,ABC,80.5,Win,0.05,win\n' "$day" > "$osa/screeners/sip/validation/sip_validation_$day.csv"
printf 'Day,Ticker,Session,Result,Net,Shares\n%s,ABC,Day,Win,50.0,100\n' "$day" > "$osa/screeners/sip/validation/sip_validation_${day}_trader.csv"
# the cockpit's other pages and the news window
mkdir -p "$data/var/ready" "$data/reports" "$osa/db/news/store/$day" "$osa/news/hot" "$osa/screeners/tam/reports"
echo "{\"schema\":\"ready/1\",\"day\":\"$day\",\"run\":\"0900\",\"verdict\":\"PASS\",\"checks\":[{\"check\":1,\"id\":\"manager\",\"name\":\"manager\",\"status\":\"PASS\",\"reason\":\"running\",\"scope\":\"system\",\"blocks\":false}]}" > "$data/var/ready/latest.json"
echo "{\"day\":\"$day\",\"production\":\"alpha\",\"all\":{\"line\":\"all: +\$50.00 green\"},\"regime\":{\"current\":\"bull\"},\"alerts\":[],\"cores\":{\"alpha\":{\"line\":\"alpha: +\$50.00 green\",\"gate\":{\"status\":\"pass\"},\"regime\":{\"declared\":\"any\",\"match\":true},\"alerts\":[]}}}" > "$data/reports/report_$day.json"
echo "the scratch report" > "$data/reports/report_$day.txt"
echo '{"positions":{"tam-ABC-1":{"plan":{"product":"ABC","targets":[{"price":11.0,"part":0.5}]},"open":true,"shares":100,"cost":10000000,"stop":95000,"adopted":"2026-12-09","filled":["e"],"exiting":""}},"orders":[],"closed":[]}' > "$data/cores/tamx/hold/book.json"
echo '{"id":"aaaa000000000001","symbols":["ABC"],"time":"2026-12-11T13:00:00Z","title":"ABC wins a contract","summary":"a scratch item","url":"","publisher":"Wire","publishers":["Wire"],"api":"finviz","apis":["finviz"],"kind":"news","tags":[],"fetched":"2026-12-11T13:00:05Z","rating":"up_lot","rating_rule":"big deal","rating_conf":0.6,"subjects":[]}' > "$osa/db/news/store/$day/news.jsonl"
echo '{"id":"aaaa000000000002","symbols":["DEF"],"time":"2026-12-11T15:00:00Z","title":"DEF prices an offering","summary":"","url":"","publisher":"Wire","publishers":["Wire"],"api":"alpaca","apis":["alpaca"],"kind":"news","tags":[],"fetched":"2026-12-11T15:00:05Z","rating":"down_lot","rating_rule":"offering","rating_conf":0.6,"subjects":[]}' >> "$osa/db/news/store/$day/news.jsonl"
mkdir -p "$data/staging/osa_data/screeners/sip/validation"
echo '{"schema":"sip_confidence/2","overall":{"taken":120,"win_rate":0.55,"avg_r":0.31},"confidence":{"score":62.5,"label":"Moderate","sample":120,"provisional":false,"basis":"120 validated trades"},"calibration":[{"band":"55-70","taken":40,"win_rate":0.6,"avg_r":0.4,"min_sample":false}],"buckets":[{"bucket":"Breakout|55-70","kind":"setup_band","confidence":70.0,"taken":25,"win_rate":0.64,"avg_r":0.5,"min_sample":false}],"picks":[{"session":"regular","rank":1,"symbol":"ABC","setup":"Breakout","score":66.0,"confidence":70.0,"label":"Strong","bucket":"Breakout|55-70","sample":25,"min_sample":false,"win_rate":0.64,"avg_r":0.5}],"patterns":{"collapse_risk":[{"group":"High","taken":12,"win_rate":0.33,"avg_r":-0.2,"min_sample":true}],"setup":[{"group":"Breakout","taken":30,"win_rate":0.6,"avg_r":0.45,"min_sample":false}]},"trader_check":[{"setup":"Breakout","trades":8,"wins":5,"win_rate":0.625,"avg_r":0.3,"min_sample":true}],"plans":["Keep collecting results."],"days":10,"first_day":"2026-12-01","last_day":"2026-12-11","records":120,"source":"own","min_samples":20,"generated":"2026-12-11T16:40:00"}' > "$data/staging/osa_data/screeners/sip/validation/sip_confidence.json"
echo '{"days":{"2026-12-11":{"day":"2026-12-11","sessions":{"pre":{"phase":"pre","label":"Premarket","status":"final","score":48.5,"picks":5,"taken":2,"wins":1,"win_rate":0.5,"avg_result":0.0123,"net_dollars":41.5}},"combined":{"phase":"day","label":"Combined","status":"live","score":48.5}}},"updated":"2026-12-11 16:40","shares":100,"averages":{"pre":{"avg_score":48.5,"days":1,"taken":2}}}' > "$data/staging/osa_data/screeners/sip/validation/sip_session_scores.json"
echo '{"items":[{"id":"aaaa000000000001","symbol":"ABC","rating":"up_lot","check":{"verdict":"pass"}}]}' > "$osa/news/hot/hot_list.json"
before=$(cd "$data" && find . -type f -exec md5sum {} + | sort)

# ---- the windows, under the private display ----
marker="$out/display_started"
rm -f "$marker" "$out"/*.png
inner="$out/run_windows.sh"
cat > "$inner" <<EOF
#!/bin/bash
touch "$marker"
export GDK_BACKEND=wayland NO_AT_BRIDGE=1 OSA_REPO="$repo" OSA_LAUNCHER_CONFIG="$out/launcher.cfg"
for p in osa_cockpit osa_sip osa_news osa_manual_trade; do
  timeout 60 "$bin/\$p" --data="$data" --osa-data="$osa" --core=alpha --day=$day --snapshot="$out/\$p.png" > "$out/\$p.log" 2>&1
  echo "\$p exit \$?" >> "$out/exits.txt"
done
for tab in 4 5 6 7 8; do
  timeout 60 "$bin/osa_cockpit" --data="$data" --osa-data="$osa" --core=tamx --day=$day --tab=\$tab --snapshot="$out/osa_cockpit_tab\$tab.png" > "$out/osa_cockpit_tab\$tab.log" 2>&1
  echo "osa_cockpit tab \$tab exit \$?" >> "$out/exits.txt"
done
timeout 60 "$bin/osa_sip" --data="$data" --osa-data="$osa" --core=alpha --day=$day --tab=3 --snapshot="$out/osa_sip_tab3.png" > "$out/osa_sip_tab3.log" 2>&1
echo "osa_sip tab 3 exit \$?" >> "$out/exits.txt"
timeout 60 "$bin/osa_launcher" --config="$out/launcher.cfg" --snapshot="$out/osa_launcher.png" > "$out/osa_launcher.log" 2>&1
echo "osa_launcher exit \$?" >> "$out/exits.txt"
EOF
chmod +x "$inner"
rm -f "$out/exits.txt"
env -u DISPLAY -u WAYLAND_DISPLAY -u DBUS_SESSION_BUS_ADDRESS -u XDG_SESSION_TYPE \
  timeout 230 dbus-run-session -- mutter --headless --wayland --virtual-monitor 1600x1000 \
  --wayland-display="osa-snap-$$" -- "$inner" > "$out/mutter.log" 2>&1
if [ ! -f "$marker" ]; then
  echo "SKIP: the private headless display did not start"
  tail -5 "$out/mutter.log" 2>/dev/null
  [ $keep = 1 ] || rm -rf "$out"
  exit 0
fi
fail=0
for p in osa_cockpit osa_sip osa_news osa_manual_trade osa_launcher osa_cockpit_tab4 osa_cockpit_tab5 osa_cockpit_tab6 \
         osa_cockpit_tab7 osa_cockpit_tab8 osa_sip_tab3; do
  if [ -s "$out/$p.png" ] && head -c 8 "$out/$p.png" | grep -q PNG; then echo "ok $p: $out/$p.png"
  else echo "FAIL $p: no PNG (log $out/$p.log)"; cat "$out/$p.log" 2>/dev/null | tail -5; fail=1; fi
done
cat "$out/exits.txt" 2>/dev/null
after=$(cd "$data" && find . -type f -exec md5sum {} + | sort)
if [ "$before" != "$after" ]; then echo "FAIL: a window changed the data dir by itself"; fail=1; fi
# a passing run in a temp folder is removed (set OSA_SNAPSHOT_DIR to keep the PNGs)
[ $fail = 0 ] && [ $keep = 0 ] && rm -rf "$out"
exit $fail
