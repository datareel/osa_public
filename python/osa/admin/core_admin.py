# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""osa core create / preset / preset-save (A421, twin of cpp/src/admin/core_admin.cpp): a new core from an existing
one; a saved set of settings laid over a core. Always checked by the manager's own loader before anything is written.
No GUI, no broker, no network.

A preset: $OSA_PUBLIC_DATA/etc/core_presets/<preset>.json, {"schema": "core_preset/1", "model": "...",
"description": "...", "set": {"settings": {...}, ...}}: the owner's own files, never in the repo and never
published."""
import json
import os
import re
import shutil

from osa.calendar import market as cal
from osa.core import json_io
from osa.gui.model import check_core_text, core_file, production_core, save_core_text

_NAME = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
BLOCKS = ("settings", "hold", "ai", "memory")


def good_name(n):
    return bool(_NAME.match(n or ""))


def _dump2(j):   # the engine's dump(2): keys in order, UTF-8 as is
    return json.dumps(j, indent=2, sort_keys=True, ensure_ascii=False)


def _dump(j):
    return json.dumps(j, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def _diff(a, b, at, out):
    """every changed leaf, "settings.max_shares: 10 -> 20" """
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(b):
            _diff(a.get(k), b[k], k if not at else at + "." + k, out)
        return
    if a != b:
        out.append("%s: %s -> %s" % (at, "(default)" if a is None else _dump(a), _dump(b)))


def preset_path(data, p):
    return os.path.join(data, "etc", "core_presets", p + ".json")


def _refuse(out, why):
    out.write("refused: %s\n" % why)
    return 1


def create(data, repo, name, frm, description, now, out):
    """A new folder cores/<name>/core.json: the template's file with this name, enabled false and run_mode virtual
    (and no broker), so it trades nothing until the owner enables it. A name in use, a bad name or a refused file:
    nothing written."""
    if not good_name(name):
        return _refuse(out, "a core's name is 2 to 40 of a-z 0-9 _, a letter first")
    d = os.path.join(data, "cores", name)
    if os.path.exists(d):
        return _refuse(out, d + " is there already")
    if not os.path.isdir(os.path.join(data, "cores")):
        return _refuse(out, "no " + os.path.join(data, "cores"))
    src = ""
    for p in (os.path.join(data, "cores", frm, "core.json"), os.path.join(repo, "cores", frm, "core.json")):
        if not src and good_name(frm) and os.path.exists(p):
            src = p
    if not src:
        return _refuse(out, "no core " + frm + " to start from")
    j, why = json_io.read_json(src)
    if not isinstance(j, dict):
        return _refuse(out, src + ": " + (why or "not an object"))
    j["name"] = name
    j["description"] = description or "Started from %s on %s." % (frm, cal.iso(cal.to_et(now).date))
    j["enabled"] = False
    j["run_mode"] = "virtual"
    j.pop("broker", None)
    text = _dump2(j) + "\n"
    c = check_core_text(name, text)
    if not c.ok:
        return _refuse(out, "; ".join(c.errors))
    # the folder appears with its file in it: the manager must never see a core without one
    tmp = os.path.join(data, "var", "core_new_" + name)
    if not json_io.write_allowed(tmp + "/core.json"):
        return _refuse(out, "cannot write " + tmp + " outside the twin's data folder")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        os.makedirs(tmp)
    except OSError as e:
        return _refuse(out, "cannot write %s %s" % (tmp, e))
    ok, why = json_io.atomic_write(tmp + "/core.json", text)
    if not ok:
        return _refuse(out, "cannot write %s %s" % (tmp, why))
    try:
        os.rename(tmp, d)
    except OSError as e:
        return _refuse(out, "cannot make %s: %s" % (d, e))
    out.write("core %s made from %s\n  %s/core.json: %s, virtual, enabled false (it trades nothing yet)\n  next: edit it "
              "(the cockpit's Settings page, or a preset: osa core preset %s --preset P), then enable it there. The "
              "manager picks it up by itself.\n" % (name, src, d, c.cfg.model, name))
    return 0


def preset_save(data, core, preset, description, out):
    if not good_name(preset):
        return _refuse(out, "a preset's name is 2 to 40 of a-z 0-9 _, a letter first")
    cp = core_file(data, core)
    j, why = json_io.read_json(cp)
    if not isinstance(j, dict):
        return _refuse(out, cp + ": " + (why or "not an object"))
    p = preset_path(data, preset)
    if os.path.exists(p):
        return _refuse(out, p + " is there already")
    st = {k: j[k] for k in BLOCKS if k in j}
    model = j.get("model", "") if isinstance(j.get("model"), str) else ""
    ok, why = json_io.atomic_write(p, _dump2({"schema": "core_preset/1", "model": model, "description": description,
                                              "set": st}) + "\n")
    if not ok:
        return _refuse(out, why)
    out.write("preset %s saved from %s: %s\n" % (preset, core, p))
    return 0


def preset(data, core, preset_name, apply, now, out):
    if not good_name(preset_name):
        return _refuse(out, "not a preset name: " + preset_name)
    pp, cp = preset_path(data, preset_name), core_file(data, core)
    p, why = json_io.read_json(pp)
    if p is None:
        try:
            known = sorted(f[:-5] for f in os.listdir(os.path.join(data, "etc", "core_presets")) if f.endswith(".json"))
        except OSError:
            known = []
        return _refuse(out, "no preset %s (%s)" % (preset_name, "known: " + ", ".join(known) if known else
                                                   "none saved yet"))
    if not isinstance(p, dict) or p.get("schema") != "core_preset/1" or not isinstance(p.get("set"), dict):
        return _refuse(out, pp + ": not a core_preset/1 file")
    text = json_io.read_text(cp)
    if text is None:
        return _refuse(out, "no core " + core)
    try:
        j = json.loads(text)
    except ValueError:
        j = None
    if not isinstance(j, dict):
        return _refuse(out, cp + " is not valid JSON")
    if production_core(data) == core:
        return _refuse(out, core + " is the production core: a preset only goes on a development core")
    if j.get("run_mode", "") != "virtual":
        return _refuse(out, core + " is not virtual")
    if p.get("model", "") != j.get("model", ""):
        return _refuse(out, "the preset is for %s, %s is %s" % (p.get("model", ""), core, j.get("model", "")))
    nxt = json.loads(text)
    for k in sorted(p["set"]):
        v = p["set"][k]
        if k not in BLOCKS or not isinstance(v, dict):
            return _refuse(out, pp + ": set." + k + ": only settings, hold, ai and memory")
        if not isinstance(nxt.get(k), dict):
            nxt[k] = {}
        nxt[k].update(v)
    changes = []
    _diff(j, nxt, "", changes)
    body = _dump2(nxt) + "\n"
    c = check_core_text(core, body)
    if not c.ok:
        return _refuse(out, "the loader refuses the result: " + "; ".join(c.errors))
    for line in changes:
        out.write("  %s%s\n" % ("set " if apply else "would set ", line))
    if not changes or not apply:
        out.write("%s: %d change(s)%s\n" % (cp, len(changes), "" if not changes else " (nothing written: add --apply)"))
        return 0
    stamp = "".join(ch for ch in cal.et_iso(now) if ch.isdigit())
    bak = os.path.join(data, "cores", core, "var", "core.json.before_preset_" + stamp)
    ok, why = json_io.atomic_write(bak, text)
    if not ok:
        return _refuse(out, "cannot keep a copy of core.json: " + why)
    s = save_core_text(data, core, body, text)
    if not s.ok:
        return _refuse(out, "; ".join(s.errors))
    out.write("%s: %d change(s) written, used from the manager's next cycle\n  the file before: %s\n" % (cp, len(changes), bak))
    return 0


def main_core(args, data, repo, now, out, err):
    """osa core create|preset|preset-save ...: 64 on bad options"""
    sub = args[0] if args else ""

    def opts(rest, with_value, bare):
        opt, pos = {}, []
        i = 0
        while i < len(rest):
            a = rest[i]
            if a in with_value:
                if i + 1 >= len(rest):
                    return None, None
                opt[a] = rest[i + 1]
                i += 2
                continue
            if a in bare:
                opt[a] = "1"
            elif a.startswith("--"):
                return None, None
            else:
                pos.append(a)
            i += 1
        return opt, pos

    def usage(text):
        err.write("usage: %s\n" % text)
        return 64
    if sub == "create":
        opt, pos = opts(args[1:], ("--from", "--description"), ())
        if opt is None or len(pos) != 1 or not opt.get("--from"):
            return usage("osa core create NAME --from CORE [--description TEXT]")
        return create(data, repo, pos[0], opt["--from"], opt.get("--description", ""), now, out)
    if sub == "preset":
        opt, pos = opts(args[1:], ("--preset",), ("--apply",))
        if opt is None or len(pos) != 1 or not opt.get("--preset"):
            return usage("osa core preset NAME --preset PRESET [--apply]")
        return preset(data, pos[0], opt["--preset"], "--apply" in opt, now, out)
    opt, pos = opts(args[1:], ("--from", "--description"), ())
    if opt is None or len(pos) != 1 or not opt.get("--from"):
        return usage("osa core preset-save PRESET --from CORE [--description TEXT]")
    return preset_save(data, opt["--from"], pos[0], opt.get("--description", ""), out)
