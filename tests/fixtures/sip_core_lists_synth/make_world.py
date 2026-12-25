# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""make_world.py ROOT: the world `osa_services sip cores --latest` runs in (synthetic only).

  ROOT/prod_root                        the data root: cores/ (private_rules and private_rules_simple from the public core's
                                 file with osa_core private_rules; short_bias; tam_private; open_momentum disabled),
                                 etc/sip_core_lists.json (private_rules lists 3 names), etc/sip_gather.json (the repo's)
  ROOT/prod_root/staging/osa_data/var/osa_sip_run_cpp/driver/20261214_200001
                                 the production run: the synthetic SIP fixture's after-hours inputs (sip_synth/
                                 make_inputs.py post) with short_top 0, and gather.json
  ROOT/osa_data, ROOT/home       the stock project's data root and a home folder (both empty)
Prints ROOT/prod_root."""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
STAMP = "20261214_200001"
NOW = 1797296400   # 2026-12-15T01:00:00Z: the write time of every run


def build(root):
    prod_root = os.path.join(root, "prod_root")
    for d in ("osa_data", "home", "prod_root/etc"):
        os.makedirs(os.path.join(root, d), exist_ok=True)
    for name in ("private_rules", "private_rules_simple", "short_bias", "tam_private", "open_momentum"):
        src = {"private_rules": "public", "private_rules_simple": "public_simple"}.get(name, name)
        with open(os.path.join(REPO, "cores", src, "core.json"), encoding="utf-8") as f:
            j = json.load(f)
        if src != name:
            j["name"], j["osa_core"] = name, "private_rules"
        if name == "open_momentum":
            j["enabled"] = False
        os.makedirs(os.path.join(prod_root, "cores", name), exist_ok=True)
        with open(os.path.join(prod_root, "cores", name, "core.json"), "w", encoding="utf-8") as f:
            f.write(json.dumps(j, indent=1) + "\n")
    with open(os.path.join(prod_root, "etc/sip_core_lists.json"), "w", encoding="utf-8") as f:
        f.write('{"schema": "sip_core_lists/1", "cores": {"private_rules": {"daytrade_top": 3}}}\n')
    shutil.copyfile(os.path.join(REPO, "etc/sip_gather.json"), os.path.join(prod_root, "etc/sip_gather.json"))
    run = os.path.join(prod_root, "staging/osa_data/var/osa_sip_run_cpp/driver", STAMP)
    subprocess.run([sys.executable, os.path.join(REPO, "tests/fixtures/sip_synth/make_inputs.py"),
                    os.path.join(run, "inputs"), "post"], check=True, stdout=subprocess.DEVNULL)
    mp = os.path.join(run, "inputs/meta.json")
    with open(mp, encoding="utf-8") as f:
        m = json.load(f)
    m["settings"]["short_top"] = 0
    with open(mp, "w", encoding="utf-8") as f:
        f.write(json.dumps(m, indent=1) + "\n")
    with open(os.path.join(run, "gather.json"), "w", encoding="utf-8") as f:
        f.write('{"symbols": 1}\n')
    return prod_root


if __name__ == "__main__":
    print(build(sys.argv[1]))
