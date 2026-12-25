#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# `osa audit anchor` / `anchor-verify` (docs/audit.md "Anchoring") on a scratch data root, no network: off by
# default (nothing written), then the site and git methods on a scratch repo (no remote, no push); verify and
# anchor-verify say OK; a chain rewritten from a record on (hashes recomputed) passes the chain check alone but
# `osa audit verify` and `anchor-verify` find the changed seal.
osa_bin="${1:?usage: test_audit_anchor_cli.sh OSA_BINARY}"
fail() { echo "FAIL: $*"; exit 1; }
root=$(mktemp -d "${TMPDIR:-/tmp}/osa_anchor_cli.XXXXXX")
trap 'rm -rf "$root"' EXIT
export OSA_PROD_DATA="$root"
"$osa_bin" audit emit takeover_step '{"step":"a"}' >/dev/null || fail "emit"
day=$(basename "$(ls "$root"/audit/*.jsonl)" .jsonl)
# a day before today with records: move today's file back one day (re-dated so the chain still verifies)
prev=$(date -d "$day -1 day" +%F)
python3 -I - "$root/audit/$day.jsonl" "$root/audit/$prev.jsonl" "$day" "$prev" <<'PY' || fail "re-date"
import hashlib, json, sys
src, dst, day, prev = sys.argv[1:]
out = []
for l in open(src):
    j = json.loads(l); j.pop("hash"); j["day"] = prev
    c = json.dumps(j, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    out.append(c[:-1] + ',"hash":"' + hashlib.sha256(c.encode()).hexdigest() + '"}\n')
open(dst, "w").write("".join(out))
PY
rm "$root/audit/$day.jsonl"
"$osa_bin" audit verify >/dev/null || fail "the re-dated day verifies"
# off: nothing
out=$("$osa_bin" audit anchor) || fail "anchor while off"
echo "$out" | grep -q "anchoring is off" || fail "says off"
[ -e "$root/audit/anchor" ] && fail "off wrote an anchor"
tail -1 "$root/audit/$prev.jsonl" | grep -q day_seal && fail "off sealed a day"
# on: site + git on a scratch repo
repo="$root/anchors"
git init -q "$repo" || fail "git init"
mkdir -p "$root/etc"
cat > "$root/etc/audit_anchor.json" <<JSON
{"schema": "audit_anchor/1", "enabled": true,
 "methods": {"site": {}, "git": {"repo": "$repo", "author_name": "anchor test", "author_email": "anchor@example.invalid"}}}
JSON
out=$("$osa_bin" audit anchor) || fail "anchor: $out"
echo "$out"
echo "$out" | grep -q "^anchored $prev " || fail "anchored $prev"
grep -q "^$prev [0-9a-f]\{64\} 1 [0-9a-f]\{64\}$" "$repo/audit_seals.txt" || fail "the git line"
[ "$(git -C "$repo" rev-list --count HEAD)" = 1 ] || fail "one commit"
grep -q '"type":"audit_anchor"' "$root"/audit/$day.jsonl || fail "the audit_anchor event in today's file"
"$osa_bin" audit verify | grep -q "^OK" || fail "verify OK"
"$osa_bin" audit anchor-verify --day "$prev" | grep -q "^OK: $prev" || fail "anchor-verify OK"
# rewrite the chain from the first record on (every hash recomputed): only the anchor can tell
python3 -I - "$root/audit/$prev.jsonl" "$root/audit/$day.jsonl" <<'PY' || fail "rewrite"
import hashlib, json, sys
prevh = "0" * 64
for f in sys.argv[1:]:
    out = []
    for l in open(f):
        j = json.loads(l); j.pop("hash"); j["prev"] = prevh
        if j["type"] == "takeover_step": j["payload"]["detail"]["step"] = "b"
        if j["type"] == "day_seal": j["payload"]["last_hash"] = prevh
        c = json.dumps(j, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        prevh = hashlib.sha256(c.encode()).hexdigest()
        out.append(c[:-1] + ',"hash":"' + prevh + '"}\n')
    open(f, "w").write("".join(out))
PY
out=$("$osa_bin" audit verify)
rc=$?
echo "$out"
[ $rc -eq 1 ] || fail "verify finds the changed seal (rc $rc)"
echo "$out" | grep -q "^BROKEN anchor $prev: " || fail "names the anchored day"
out=$("$osa_bin" audit anchor-verify --day "$prev")
[ $? -eq 1 ] || fail "anchor-verify rc"
echo "$out" | grep -q "^CHANGED $prev" || fail "anchor-verify says CHANGED"
echo "audit anchor cli: off by default, anchored, verified, rewrite found"
