# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""Daily anchoring of the audit seals, with the engine's test cases (test_audit_anchor, and the module side of
test_audit_cli / test_audit_anchor_cli): the config is strict; off does nothing and starts no process; the site method
writes its files; the git and OpenTimestamps methods run only through a runner, and here every runner is a fake one
(the twin starts no process: no git, no ots client, no network); without a runner they fail with that reason;
anchor-verify and verify's file check find a rewritten chain whose seal changed."""
import json
import os
import unittest

from osa.audit import anchor as an
from osa.audit import chain as ch
from osa.audit import events as ev
from osa.calendar import market as cal
from osa.core import json_io
from tests import scen

NOW = cal.from_et(cal.parse_date("2026-12-12"), 20)   # 00:20 ET, the job's time


class Recorder(ev.AuditSink):
    def __init__(self):
        self.ev = []

    def emit(self, e):
        self.ev.append(e)


def data_root(name):
    """12-10: two events (sealed by the first write of 12-11); 12-11: one event, not sealed yet."""
    prod_root = scen.scratch(name)
    clock = {"t": cal.from_et(cal.parse_date("2026-12-10"), 600)}
    s = ch.JsonlChainSink(ch.ChainOptions(prod_root + "/audit", clock=lambda: clock["t"]))
    s.emit(ev.AuditEvent(ev.HALT, actor=ev.OWNER_MANUAL, payload={"reason": "a"}))
    s.emit(ev.AuditEvent(ev.RESUME, actor=ev.OWNER_MANUAL, payload={"reason": "a"}))
    clock["t"] = cal.from_et(cal.parse_date("2026-12-11"), 600)
    s.emit(ev.AuditEvent(ev.HALT, actor=ev.OWNER_MANUAL, payload={"reason": "b"}))
    return prod_root


def put(p, text):
    json_io.atomic_write(p, text)


def config(prod_root, methods, enabled=True):
    put(prod_root + "/etc/audit_anchor.json", json_io.dump1({"schema": "audit_anchor/1", "enabled": enabled,
                                                      "methods": methods}))


def git_method(repo):
    return {"repo": repo, "author_name": "audit anchor test", "author_email": "anchor@example.invalid"}


def lines(p):
    t = json_io.read_text(p)
    return [] if t is None else t.split("\n")[:-1]


class Rec:
    """Records every argv and answers without running anything (diff --cached: 1 = staged changes)."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        return (1 if "diff" in argv else 0), "0123456789abcdef\n", ""

    def count(self, w):
        return sum(c.count(w) for c in self.calls)


class FakeGit:
    """A git stand-in on a scratch folder: add stages the files' text, diff --cached says whether it differs from the
    last commit, commit keeps it, show HEAD:<file> gives the committed text. No process runs."""

    def __init__(self, repo):
        self.repo = repo
        os.makedirs(repo + "/.git", exist_ok=True)
        self.staged = {}
        self.committed = {}
        self.commits = 0
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        self.assertNoPush(argv)
        if "add" in argv:
            for f in argv[argv.index("--") + 1:]:
                self.staged[f] = json_io.read_text(os.path.join(self.repo, f))
            return 0, "", ""
        if "diff" in argv:
            return (0 if all(self.committed.get(k) == v for k, v in self.staged.items()) else 1), "", ""
        if "commit" in argv:
            self.committed.update(self.staged)
            self.commits += 1
            return 0, "", ""
        if "rev-parse" in argv:
            return 0, "%040d\n" % self.commits, ""
        if "show" in argv:
            f = argv[-1].split(":", 1)[1]
            return (0, self.committed[f], "") if f in self.committed else (128, "", "no such file")
        return 2, "", "unexpected"

    @staticmethod
    def assertNoPush(argv):
        assert "push" not in argv


class StubOts:
    """The OpenTimestamps client stand-in: stamp writes a proof header committing to the file's SHA-256, upgrade
    completes once complete is set, verify answers OK. Passed as the runner; the command is a scratch file."""

    def __init__(self, git=None):
        self.complete = False
        self.calls = []
        self.git = git

    def __call__(self, argv, timeout):
        if argv[0] == "git":
            return self.git(argv, timeout)
        self.calls.append(argv)
        if argv[1] == "stamp":
            with open(argv[2], "rb") as f:
                h = ch.sha256_hex(f.read())
            with open(argv[2] + ".ots", "wb") as f:
                f.write(an._OTS_MAGIC + b"\x01\x08" + bytes.fromhex(h) + b"mock-calendar-pending")
            return 0, "", ""
        if argv[1] == "upgrade":
            if self.complete:
                with open(argv[2], "ab") as f:
                    f.write(b"complete")
                return 0, "", ""
            return 1, "Pending confirmation\n", ""
        if argv[1] == "verify":
            return 0, "", ""
        return 2, "", ""


def fake_command(base, name="ots"):
    p = base + "/bin/" + name
    put(p, "# never run: the tests pass a runner\n")
    os.chmod(p, 0o755)
    return p


def opts(prod_root, runner=None, day=""):
    return an.AnchorOptions(prod_root, NOW, day, runner)


class Config(unittest.TestCase):
    def test_config_is_strict(self):
        good = {"schema": "audit_anchor/1", "enabled": True, "methods": {"site": {}}}
        c, e = an.load_anchor_config(good)
        self.assertTrue(c.on() and c.site and not c.git and not c.ots)

        def refused(edit):
            j = json.loads(json.dumps(good))
            edit(j)
            c, errs = an.load_anchor_config(j)
            return c is None and errs
        self.assertTrue(refused(lambda j: j.__setitem__("bogus", 1)))
        self.assertTrue(refused(lambda j: j.__setitem__("schema", "audit_anchor/2")))
        self.assertTrue(refused(lambda j: j.__setitem__("enabled", "yes")))
        for m in ({"blockchain": {}}, {}, {"site": {"file": "x"}},
                  {"opentimestamps": {"command": "ots", "timeout_sec": 0}}, {"git": {"repo": "relative/path"}},
                  {"git": {"repo": "/abs", "file": "../escape"}}, {"git": {"repo": "/abs", "push": True}},
                  {"git": {"repo": "/abs", "remotes": ["bad name"]}}, {"git": {"repo": "/abs", "sign": True}}):
            self.assertTrue(refused(lambda j: j.__setitem__("methods", m)), m)
        ex, _ = json_io.read_json(scen.REPO + "/etc/audit_anchor.example.json")
        c, e = an.load_anchor_config(ex)
        self.assertEqual(e, [])
        self.assertTrue(not c.enabled and not c.push and c.ots and c.site and c.git)
        self.assertEqual(len(c.remotes), 2)
        self.assertTrue(c.git_repo.startswith("/") and c.signing_key.startswith("/"))
        self.assertNotIn("~", c.signing_key)
        prod_root = scen.scratch("anchor_cfg")
        c, why = an.read_anchor_config(prod_root)
        self.assertTrue(why == "" and not c.present and not c.on())
        put(prod_root + "/etc/audit_anchor.json", '{"schema": "audit_anchor/1", "enabled": true, "extra": 1}')
        c, why = an.read_anchor_config(prod_root)
        self.assertIn("unknown key 'extra'", why)


class Anchor(unittest.TestCase):
    def tearDown(self):
        ev.install(None)

    def test_off_does_nothing_and_starts_no_process(self):
        for k in (0, 1):
            prod_root = data_root("anchor_off_false" if k else "anchor_off_absent")
            if k:
                config(prod_root, {"site": {}, "git": git_method(prod_root + "/repo"), "opentimestamps": {}}, False)
            before = json_io.read_text(prod_root + "/audit/2026-12-11.jsonl")
            rec, rs = Rec(), Recorder()
            ev.install(rs)
            r = an.run_anchor(opts(prod_root, rec))
            ev.install(None)
            self.assertTrue(r.off and r.ok)
            self.assertEqual(rec.calls, [])
            self.assertEqual(rs.ev, [])
            self.assertEqual(json_io.read_text(prod_root + "/audit/2026-12-11.jsonl"), before)
            for p in (prod_root + "/audit/anchor", an.anchor_status_path(prod_root), prod_root + "/website"):
                self.assertFalse(os.path.exists(p))

    def test_site_and_git_methods(self):
        prod_root = data_root("anchor_site_git")
        repo = prod_root + "/anchors"
        git = FakeGit(repo)
        config(prod_root, {"site": {}, "git": git_method(repo)})
        rs = Recorder()
        ev.install(rs)
        r = an.run_anchor(opts(prod_root, git))
        ev.install(None)
        self.assertTrue(r.ok and not r.off, r.lines)
        d10, d11 = an.read_day_seal(prod_root + "/audit", "2026-12-10"), an.read_day_seal(prod_root + "/audit", "2026-12-11")
        self.assertTrue(d10.ok and d11.ok)
        self.assertEqual(d10.records, 2)
        self.assertEqual(d10.prev_seal, ch.GENESIS)
        self.assertEqual(d11.prev_seal, d10.seal)
        self.assertEqual(lines(prod_root + "/audit/anchor/2026-12-10.seal")[0], d10.line())
        site, _ = json_io.read_json(prod_root + "/website/staging/ocacore/audit/seals.json")
        self.assertEqual(site["schema"], "audit_seals/1")
        self.assertEqual(len(site["seals"]), 2)
        self.assertEqual(site["seals"][0]["seal_sha256"], d10.seal)
        self.assertEqual(site["seals"][0]["ots_status"], "none")
        self.assertTrue(os.path.exists(prod_root + "/website/staging/ocacore/audit/2026-12-10.seal"))
        self.assertNotIn("halt", json.dumps(site))   # no trade data leaves
        gl = lines(repo + "/audit_seals.txt")
        self.assertEqual(gl, ["2026-12-10 " + d10.seal + " 2 " + ch.GENESIS, d11.line()])
        self.assertTrue(os.path.exists(repo + "/proofs/2026-12-11.seal"))
        self.assertEqual(git.commits, 2)
        s, _ = json_io.read_json(an.anchor_status_path(prod_root))
        self.assertEqual(s["days"]["2026-12-10"]["methods"]["git"]["status"], "committed")
        self.assertFalse(s["days"]["2026-12-10"]["methods"]["git"]["signed"])
        self.assertEqual(len(rs.ev), 2)
        self.assertEqual(rs.ev[0].type, ev.AUDIT_ANCHOR)
        self.assertEqual(rs.ev[0].payload["seal_sha256"], d10.seal)
        ev.install(rs)
        r = an.run_anchor(opts(prod_root, git))
        ev.install(None)
        self.assertTrue(r.ok)
        self.assertEqual(git.commits, 2)
        self.assertEqual(len(rs.ev), 2)
        v = an.verify_anchor(opts(prod_root, git, "2026-12-10"))
        self.assertTrue(v.ok, v.lines)
        self.assertEqual(an.check_anchor_files(prod_root, "2026-12-10"), "")
        self.assertFalse(an.verify_anchor(opts(prod_root, git, "2026-12-12")).ok)

    def test_without_a_runner_git_and_ots_fail_and_nothing_runs(self):
        prod_root = data_root("anchor_no_runner")
        os.makedirs(prod_root + "/anchors/.git")
        config(prod_root, {"site": {}, "git": git_method(prod_root + "/anchors"), "opentimestamps": {"command": "ots"}})
        r = an.run_anchor(opts(prod_root))
        self.assertFalse(r.ok)
        s, _ = json_io.read_json(an.anchor_status_path(prod_root))
        m = s["days"]["2026-12-10"]["methods"]
        self.assertEqual(m["git"]["error"], an.NO_PROCESS)
        self.assertEqual(m["opentimestamps"]["error"], an.NO_PROCESS)
        self.assertEqual(m["site"]["status"], "ok")   # the file writer still works
        self.assertFalse(os.path.exists(prod_root + "/anchors/audit_seals.txt"))

    def test_git_signing_and_push_are_argv_only(self):
        prod_root = data_root("anchor_sign")
        repo = prod_root + "/anchors"
        os.makedirs(repo + "/.git")
        g = git_method(repo)
        g["signing_key"] = prod_root + "/no_such_key"
        config(prod_root, {"git": g})
        rec = Rec()
        r = an.run_anchor(opts(prod_root, rec))
        self.assertFalse(r.ok)
        self.assertEqual(rec.calls, [])
        s, _ = json_io.read_json(an.anchor_status_path(prod_root))
        self.assertIn("signing key", s["days"]["2026-12-10"]["methods"]["git"]["error"])
        an.run_anchor(opts(prod_root, rec))
        al = json_io.read_jsonl(prod_root + "/var/alerts.jsonl")[0]
        self.assertEqual(sum(1 for a in al if a.get("key") == "audit_anchor:2026-12-10"), 1)
        put(prod_root + "/no_such_key", "placeholder\n")
        rec2 = Rec()
        self.assertTrue(an.run_anchor(opts(prod_root, rec2)).ok)
        signed = False
        for c in rec2.calls:
            if "commit" in c:
                signed = "gpg.format=ssh" in c and "user.signingkey=" + prod_root + "/no_such_key" in c and "-S" in c
        self.assertTrue(signed)
        self.assertEqual(rec2.count("push"), 0)
        v3 = data_root("anchor_push")
        os.makedirs(v3 + "/anchors/.git")
        g3 = git_method(v3 + "/anchors")
        g3["push"] = True
        g3["remotes"] = ["origin", "backup"]
        config(v3, {"git": g3})
        rec3 = Rec()
        self.assertTrue(an.run_anchor(opts(v3, rec3)).ok)
        self.assertEqual((rec3.count("push"), rec3.count("origin"), rec3.count("backup")), (4, 2, 2))
        c = an.AnchorConfig()
        c.git_repo = "/r"
        self.assertNotIn("-S", an.git_commit_argv(c, "m"))

    def test_opentimestamps_with_a_stub_client(self):
        prod_root = data_root("anchor_ots")
        cmd = fake_command(prod_root)
        repo = prod_root + "/anchors"
        git = FakeGit(repo)
        ots = StubOts(git)
        config(prod_root, {"opentimestamps": {"command": cmd}, "site": {}, "git": git_method(repo)})
        r = an.run_anchor(opts(prod_root, ots))
        self.assertTrue(r.ok, r.lines)
        seal = prod_root + "/audit/anchor/2026-12-10.seal"
        with open(seal, "rb") as f:
            self.assertEqual(an.ots_file_digest(seal + ".ots"), ch.sha256_hex(f.read()))
        st = lambda: json_io.read_json(an.anchor_status_path(prod_root))[0]["days"]["2026-12-10"]["methods"]
        self.assertEqual(st()["opentimestamps"]["status"], "pending")
        self.assertTrue(os.path.exists(repo + "/proofs/2026-12-10.seal.ots"))
        self.assertTrue(an.run_anchor(opts(prod_root, ots)).ok)
        self.assertEqual(st()["opentimestamps"]["status"], "pending")
        c0 = git.commits
        ots.complete = True
        self.assertTrue(an.run_anchor(opts(prod_root, ots)).ok)
        self.assertEqual(st()["opentimestamps"]["status"], "complete")
        self.assertEqual(git.commits, c0 + 2)
        site, _ = json_io.read_json(prod_root + "/website/staging/ocacore/audit/seals.json")
        self.assertEqual(site["seals"][0]["ots_status"], "complete")
        with open(seal + ".ots", "rb") as a, open(repo + "/proofs/2026-12-10.seal.ots", "rb") as b:
            self.assertEqual(a.read(), b.read())
        n = len(ots.calls)
        self.assertTrue(an.run_anchor(opts(prod_root, ots)).ok)
        self.assertEqual(len(ots.calls), n)
        vo = opts(prod_root, ots, "2026-12-10")
        vo.ots_verify = True
        self.assertTrue(an.verify_anchor(vo).ok)
        put(seal + ".ots", "not a proof")
        self.assertFalse(an.verify_anchor(vo).ok)

    def test_opentimestamps_client_missing_is_reported(self):
        prod_root = data_root("anchor_no_ots")
        config(prod_root, {"opentimestamps": {"command": "ots_not_installed_here"}})
        rec = Rec()
        r = an.run_anchor(opts(prod_root, rec))
        self.assertFalse(r.ok)
        self.assertEqual(rec.calls, [])
        s, _ = json_io.read_json(an.anchor_status_path(prod_root))
        err = s["days"]["2026-12-10"]["methods"]["opentimestamps"]["error"]
        self.assertIn("is not installed", err)
        self.assertIn("ots_not_installed_here", err)
        self.assertEqual(an.find_on_path("ots_not_installed_here"), "")
        self.assertNotEqual(an.find_on_path("sh"), "")

    def test_anchor_verify_finds_a_rewritten_chain(self):
        prod_root = data_root("anchor_rewrite")
        repo = prod_root + "/anchors"
        git = FakeGit(repo)
        config(prod_root, {"site": {}, "git": git_method(repo)})
        self.assertTrue(an.run_anchor(opts(prod_root, git)).ok)
        prev = ch.GENESIS
        for day in ("2026-12-10", "2026-12-11"):
            out = ""
            for l in lines(prod_root + "/audit/" + day + ".jsonl"):
                j = json.loads(l)
                j.pop("hash")
                if j["payload"].get("reason") == "a":
                    j["payload"]["reason"] = "edited"
                j["prev"] = prev
                if j["type"] == "day_seal":
                    j["payload"]["last_hash"] = prev
                line, prev = ch.chained_line(ch.canonical_line(j))
                out += line + "\n"
            put(prod_root + "/audit/" + day + ".jsonl", out)
        self.assertTrue(ch.verify_all(prod_root + "/audit").ok)   # the chain alone cannot tell
        v = an.verify_anchor(opts(prod_root, git, "2026-12-10"))
        self.assertFalse(v.ok)
        self.assertTrue(v.lines[0].startswith("CHANGED 2026-12-10"))
        self.assertNotEqual(an.check_anchor_files(prod_root, "2026-12-10"), "")
        self.assertFalse(an.run_anchor(opts(prod_root, git, "2026-12-10")).ok)
        self.assertEqual(len(lines(repo + "/audit_seals.txt")), 2)


if __name__ == "__main__":
    unittest.main()
