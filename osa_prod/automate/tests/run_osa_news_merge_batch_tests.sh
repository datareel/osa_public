#!/bin/bash
# run_osa_news_merge_batch_tests.sh: the news store's merge batching (osan::Store::merge_batch_sec, the news
# manager's merge_batch_min, 11/23/2026) against the answers and files osa_public's Python Store gave on the same
# session (python/osa_news/tests/test_store_merge_batch.py record_case, news_merge_batch/): a merge that only adds
# symbols is held and written at most once per merge_batch_sec per id, anything else is written at once with the
# held symbols, another writer's newer line is merged in, a forced flush (the stop) writes the rest, 0 = at once.
# cpp/bin/osa_news_items_selftest store_add / store_flush / append_line / set_now; a scratch folder only.
#
# Then the manager side (cpp/bin/osa_news_manager on a scratch root with a fake wires feed): the setting, its hot
# reload (60, then 0: everything held written at once), the day rollover flush and the stop flush.
#
#   automate/tests/run_osa_news_merge_batch_tests.sh
#   OSA_NEWS_PY_DIR=~/git/osa_public/python/osa_news ...   also runs the Python suite against this build (live parity)

# Copyright (c) 2022-2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "${HERE}/../.." && pwd)
BIN=${OSA_NEWS_SELFTEST_BIN_DIR:-${REPO}/cpp/bin}/osa_news_items_selftest
F=${HERE}/news_merge_batch
[ -x "${BIN}" ] || { echo "FAIL no ${BIN} (cmake --build cpp/build --target osa_news_items_selftest)"; exit 1; }
W=$(mktemp -d "${TMPDIR:-/tmp}/osa_news_merge_batch.XXXXXX")
trap 'rm -rf "${W}"' EXIT
export OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true
pass=0; fail=0
ok()  { echo "ok   $1"; pass=$((pass+1)); }
bad() { echo "FAIL $1"; fail=$((fail+1)); }

D=${W}/data
mkdir -p "${D}/news" "${D}/db/news"
python3 -I - "${F}/requests.jsonl" "${D}" "${BIN}" "${W}" <<'EOF'
import glob, json, os, subprocess, sys
reqs, data, binary, w = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
root = os.path.join(data, 'news')
p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                     env=dict(os.environ, TZ='America/New_York'))
out = []
for line in open(reqs):
    r = json.loads(line)
    req = dict(r, news_root=root, keep_days=36500)
    if r['op'] == 'append_line':
        req = {'op': 'append_line', 'path': os.path.join(data, 'db', 'news', 'store', r['day'], 'news.jsonl'),
               'line': json.dumps(r['line'], separators=(',', ':'), ensure_ascii=False)}
    p.stdin.write(json.dumps(req) + '\n')
    p.stdin.flush()
    a = json.loads(p.stdout.readline())
    if r['op'] == 'store_add' and isinstance(a, dict) and 'new' in a:
        a = {'new': a['new'], 'merged': a['merged'], 'symbols': sorted(a['symbols']), 'ids': [i['id'] for i in a['items']]}
    elif r['op'] in ('set_now', 'append_line'):
        a = True
    out.append(a)
p.stdin.close()
p.wait()
with open(os.path.join(w, 'answers.jsonl'), 'w') as f:
    f.writelines(json.dumps(a, sort_keys=True) + '\n' for a in out)
idx = {}
for q in sorted(glob.glob(os.path.join(data, 'db', 'news', 'by_symbol', '*.json'))):
    with open(q, encoding='utf-8') as f:
        idx[os.path.basename(q)] = json.load(f)['items']
with open(os.path.join(w, 'by_symbol.json'), 'w', encoding='utf-8') as f:
    json.dump(idx, f, indent=1, sort_keys=True)
    f.write('\n')
EOF
n=$(wc -l < "${F}/answers.jsonl")
if cmp -s "${W}/answers.jsonl" "${F}/answers.jsonl"; then ok "answers: ${n} equal to the Python Store's"
else bad "answers differ"; diff "${F}/answers.jsonl" "${W}/answers.jsonl" | head -6; fi
DAYF=${D}/db/news/store/2026-11-20/news.jsonl
if cmp -s "${DAYF}" "${F}/day.jsonl"; then ok "day file: byte for byte the Python Store's ($(wc -l < "${DAYF}") lines)"
else bad "day file differs"; diff "${F}/day.jsonl" "${DAYF}" | head -6 | cut -c1-200; fi
if cmp -s "${W}/by_symbol.json" "${F}/by_symbol.json"; then ok "by_symbol: the same items in every file"
else bad "by_symbol differs"; diff "${F}/by_symbol.json" "${W}/by_symbol.json" | head -6; fi
# the held symbols reach the file: A's last line has all four, the other writer's publisher kept
last=$(grep '"id":"A"' "${DAYF}" | tail -1)
case "${last}" in *'"symbols":["XA","ZA","WA","TA"]'*'"publishers":["P2"]'*) ok "A: the held symbols merged onto the other writer's line";;
    *) bad "A's last line: ${last:0:200}";; esac

# ---- the manager side: the real cpp/bin/osa_news_manager under its supervisor on a scratch root, one fake wires
# feed (OSA_NEWS_FAKE_HTTP; every other request 404) polled every 2 s whose story gains a ticker (an RSS category)
# per step, a fake hot list worker (news_hang/fake_hot_worker.py), and the store day shifted (the test-only
# OSA_NEWS_STORE_DAY_SHIFT_SEC) so that its rollover falls inside the run: merge_batch_min 0.1 holds a
# symbol-only merge 6 s; a reload to 60 holds it; a reload to 0 writes it at once; the day rollover writes what
# is held; the stop writes what is held
MGR=${OSA_NEWS_SELFTEST_BIN_DIR:-${REPO}/cpp/bin}/osa_news_manager
if [ -x "${MGR}" ]; then
    M=${W}/m
    MD=${M}/data
    mkdir -p "${MD}/news/wires" "${MD}/db/news" "${MD}/logs" "${MD}/var" "${M}/mgr" "${M}/repo" "${M}/home"
    echo '{"poll_sec": 2, "slow_poll_sec": 2, "feeds": {"PR Newswire": "https://fake.example/wires.rss"}}' \
        > "${MD}/news/wires/api_settings.json"
    echo "{\"routes\": [[\"fake.example/wires.rss\", \"${M}/wires.rss\"]]}" > "${M}/http.json"
    PUB=$(date -u -d '-1 hour' '+%a, %d %b %Y %H:%M:%S GMT')
    feed() {        # feed TICKER...: the story with one category per ticker
        { echo '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>fake</title><item>'
          echo "<title>Example Holdings Announces a Test Agreement</title><pubDate>${PUB}</pubDate>"
          echo '<link>https://example.com/pr1</link><description>A fictional release for a test.</description>'
          for t in "$@"; do echo "<category>NASDAQ:${t}</category>"; done
          echo '</item></channel></rss>'; } > "${M}/wires.rss.tmp" && mv "${M}/wires.rss.tmp" "${M}/wires.rss"
    }
    conf() {        # conf MINUTES: the config with merge_batch_min MINUTES (the manager reloads it)
        echo "{\"gate\": \"\", \"hang_sec\": 60, \"apis\": [\"wires\"], \"stream_alpaca\": false, \"ingest\": false,
 \"news_db_enabled\": false, \"keep_days\": 36500, \"fast_days\": [0, 1, 2, 3, 4, 5, 6], \"fast_from\": \"00:00\",
 \"fast_to\": \"24:00\", \"check\": false, \"runner_detector\": false, \"wake_trader\": false, \"wake_sip\": false,
 \"merge_batch_min\": $1}" > "${M}/config.json.tmp" && mv "${M}/config.json.tmp" "${M}/config.json"
    }
    lines() { grep -c '"title":"Example Holdings Announces a Test Agreement"' "${MD}"/db/news/store/*/news.jsonl 2> /dev/null | awk -F: '{n += $NF} END {print n + 0}'; }
    lastsyms() { grep -h '"title":"Example Holdings Announces a Test Agreement"' "${MD}"/db/news/store/*/news.jsonl 2> /dev/null | tail -1 | grep -o '"symbols":\[[^]]*\]'; }
    waitlines() { for i in $(seq 1 $2); do [ "$(lines)" -ge "$1" ] && return 0; sleep 1; done; return 1; }
    # the manager's store day (US Eastern, its zone whatever TZ says) rolls over 46 s from now: a test-only shift
    SHIFT=$(python3 -I -c 'import time, datetime, zoneinfo
t = int(time.time()) + 46
et = datetime.datetime.fromtimestamp(t, zoneinfo.ZoneInfo("America/New_York"))
mid = (et + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
print(int(mid.timestamp()) - t)')
    T0=$(date +%s)
    feed AAAA
    conf 0.1
    setsid env -i PATH=/usr/bin:/bin HOME=${M}/home TZ=America/New_York OSA_NEWS_STORE_DAY_SHIFT_SEC=${SHIFT} LANG=C.UTF-8 OSA_DATA=${MD} OSAdata=${MD} OSAvar=${MD}/var \
        OSAlogs=${MD}/logs OSA_REPO=${M}/repo OSA_PUBLIC_REPO=${M}/repo OSA_NEWS_MANAGER_DIR=${M}/mgr \
        OSA_NEWS_HOT_BIN=${HERE}/news_hang/fake_hot_worker.py OSA_NEWS_FAKE_HTTP=${M}/http.json \
        OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true \
        "${MGR}" start --foreground --dir "${M}/mgr" --config "${M}/config.json" > "${M}/sup.out" 2>&1 &
    SUP=$!
    trap 'kill -9 -- -"${SUP}" 2> /dev/null; rm -rf "${W}"' EXIT
    at() { local w=$(( T0 + $1 - $(date +%s) )); [ ${w} -gt 0 ] && sleep ${w}; }
    waitlines 1 15 && ok "manager: the new story written at once" || bad "manager: no story stored: $(tail -3 "${MD}/logs/osa_news_manager.log")"
    at 6;  feed AAAA BBBB                                  # a symbol-only merge: held 6 s
    at 10; n=$(lines); [ "${n}" == "1" ] && ok "manager: merge_batch_min 0.1: the added ticker held (1 line)" || bad "manager: ${n} lines at 10 s (held expected)"
    waitlines 2 10 && case "$(lastsyms)" in *BBBB*) ok "manager: written when its 6 s were up";; *) bad "manager: line 2: $(lastsyms)";; esac \
        || bad "manager: the held merge was not written"
    at 20; conf 60; at 22; feed AAAA BBBB CCCC             # reload to 60 minutes: held
    at 30; n=$(lines); [ "${n}" == "2" ] && ok "manager: reloaded to 60: held (2 lines)" || bad "manager: ${n} lines at 30 s (held expected)"
    conf 0                                                 # reload to 0: everything held at once
    waitlines 3 6 && case "$(lastsyms)" in *CCCC*) ok "manager: reloaded to 0: the held ticker written at once";; *) bad "manager: line 3: $(lastsyms)";; esac \
        || bad "manager: the reload to 0 did not write the held merge"
    at 35; conf 60; at 37; feed AAAA BBBB CCCC DDDD        # held until the day rollover (local midnight at 46 s)
    at 43; n=$(lines); [ "${n}" == "3" ] && ok "manager: held before midnight (3 lines)" || bad "manager: ${n} lines at 43 s (held expected)"
    waitlines 4 8 && case "$(lastsyms)" in *DDDD*) ok "manager: the day rollover wrote the held ticker";; *) bad "manager: line 4: $(lastsyms)";; esac \
        || bad "manager: nothing written at the day rollover"
    at 52; feed AAAA BBBB CCCC DDDD EEEE                   # held, then the stop
    at 57; n=$(lines); [ "${n}" == "4" ] && ok "manager: held before the stop (4 lines)" || bad "manager: ${n} lines at 57 s (held expected)"
    env -i PATH=/usr/bin:/bin HOME=${M}/home OSA_DATA=${MD} OSAdata=${MD} OSAvar=${MD}/var OSAlogs=${MD}/logs \
        OSA_REPO=${M}/repo OSA_NEWS_MANAGER_DIR=${M}/mgr OSA_ALERT_MAIL_CMD=/bin/true OSA_ALERT_PUSH_CMD=/bin/true \
        timeout 90 "${MGR}" stop --dir "${M}/mgr" --config "${M}/config.json" --wait 60 > "${M}/stop.out" 2>&1
    for i in $(seq 1 30); do kill -0 "${SUP}" 2> /dev/null || break; sleep 1; done
    case "$(lines):$(lastsyms)" in 5:*EEEE*) ok "manager: the stop wrote the held ticker (5 lines)";; *) bad "manager: after the stop: $(lines) lines, $(lastsyms)";; esac
    grep -q "is hung" "${MD}/logs/osa_news_manager.log" && bad "manager: killed as hung" || true
else
    echo "skip manager: no ${MGR}"
fi

if [ -n "${OSA_NEWS_PY_DIR:-}" ]; then
    L=${W}/pub
    mkdir -p "${L}/python"
    cp -r "${OSA_NEWS_PY_DIR}" "${OSA_NEWS_PY_DIR}/../osa_sip" "${L}/python/"
    cp "${OSA_NEWS_PY_DIR}/../osa_devdb.py" "${L}/python/" 2> /dev/null
    ( cd "${L}/python/osa_news/tests" && OSA_NEWS_ITEMS_SELFTEST=${BIN} PYTHONDONTWRITEBYTECODE=1 timeout 600 \
        python3 -m unittest test_store_merge_batch ) > "${W}/py.log" 2>&1
    if grep -q '^OK' "${W}/py.log" && ! grep -q 'skipped=' "${W}/py.log"; then ok "live parity: osa_public's test_store_merge_batch ($(grep '^Ran ' "${W}/py.log"))"
    else bad "live parity: $(grep -E '^(FAIL|ERROR|OK|FAILED)' "${W}/py.log" | head -3 | tr '\n' ' ')"; fi
fi

echo "news merge batch tests: ${pass} passed, ${fail} failed"
[ ${fail} -eq 0 ]
