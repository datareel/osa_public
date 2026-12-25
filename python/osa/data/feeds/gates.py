# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""gates: the four gates every live request of the twin's own feed passes. All four are required; the first that is
closed refuses the run, and the refusal names it.

  1 feeds owner   $OSA_PUBLIC_DATA/etc/feeds_owner.json says {"schema": "feeds_owner/1", "owner": "osa_public"}.
                  Missing, bad, "old_osa" or "osa" (the production engine) keep it closed.
  2 --live        the command was given --live.
  3 keys          keys only from the developer's environment variables or the key file named by
                  OSA_PUBLIC_KEYS_FILE (mode 600, outside the source tree and the data folder); a bad one closes it.
                  No key at all is allowed: then only the free sources answer, a paid one gets "no key".
  4 data folder   OSA_PUBLIC_DATA is set, is not the reference project's data or the source tree, and every file
                  the command will write is inside it (the json_io rule, without the temporary-folder exception).
"""
import os

from osa.core import json_io
from osa.data import provider_chain as pc

from . import keys as K
from .transport import Live

TWIN_OWNER = "osa_public"
NAMES = {1: "feeds owner", 2: "--live", 3: "keys", 4: "data folder"}
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))


class Check:
    def __init__(self, ok=False, gate=0, why="", keys=None):
        self.ok, self.gate, self.why, self.keys = ok, gate, why, keys

    def message(self):
        if self.ok:
            return "every gate open"
        return "live feed refused by gate %d (%s): %s" % (self.gate, NAMES[self.gate], self.why)


def _protected(environ):
    out = []
    for k in ("OSA_PUBLIC_OSA_DATA", "OSA_PUBLIC_OOA_DATA"):
        if environ.get(k):
            out.append(environ[k])
    home = environ.get("HOME", "")
    if home:
        out += [home + "/osa_data", home + "/ooa_data"]
    return out


def check(prod_data, live, outputs=(), environ=None, repo=REPO):
    environ = os.environ if environ is None else environ
    o = pc.read_feeds_owner(prod_data) if prod_data else pc.FeedsOwner()
    if not o.twin():
        if o.error:
            why = o.error
        elif not o.from_file:
            why = "no etc/feeds_owner.json in the twin's data folder (taken as old_osa)"
        else:
            why = "etc/feeds_owner.json names %s, not %s" % (o.owner, TWIN_OWNER)
        return Check(False, 1, why + ': the twin takes the feeds only with {"schema": "feeds_owner/1", "owner": "'
                     + TWIN_OWNER + '"}')
    if not live:
        return Check(False, 2, "the command was not given --live")
    keys, why = K.load(environ, repo, prod_data)
    if keys is None:
        return Check(False, 3, why)
    if not prod_data:
        return Check(False, 4, "$OSA_PUBLIC_DATA is not set")
    for p in _protected(environ):
        if json_io.inside(prod_data, p) or json_io.inside(p, prod_data):
            return Check(False, 4, "the data folder is the reference project's data (or holds it)")
    if json_io.inside(prod_data, repo) or json_io.inside(repo, prod_data):
        return Check(False, 4, "the data folder is the source tree (or holds it)")
    for out in outputs:
        if out and not json_io.inside(out, prod_data):
            return Check(False, 4, "%s is outside the twin's data folder ($OSA_PUBLIC_DATA)" % out)
    return Check(True, 0, "", keys)


def open_live(prod_data, live, outputs=(), environ=None, repo=REPO, log=None):
    """(Live, "") when every gate is open, else (None, the refusal naming the gate)"""
    c = check(prod_data, live, outputs, environ, repo)
    if not c.ok:
        return None, c.message()
    return Live(c.keys, prod_data, repo, log), ""
