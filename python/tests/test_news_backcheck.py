# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""news backcheck, recorded answers only: a source asked again for a window finds every stored item (by item id or
source id) and names the ones it did not, with the latency; a source that does not answer is unchecked; the e-mail
source is re-read read only from its mailboxes and the processed mailbox; the volume check flags a source more than
50% below; --live is refused."""
import io
import json
import os
import shutil
import time
import unittest

from osa.core import json_io
from osa.data.news.backcheck import (BackcheckLimits, BackcheckReport, BackcheckSource, RecordedFetcher,
                                      backcheck_items, backcheck_json, backcheck_main, backcheck_source, volume_vs)
from osa.data.news.item import Item, from_line, to_line
from osa.data.news.service import apply_response
from osa.data.news.source import Fetcher, Response, load_status, save_status
from osa.data.news.sources import make_source
from osa.data.news.store import Store
from tests.scen import REPO, scratch

FX = REPO + "/tests/fixtures/news/replay_2026-12-11"
EMPTY_RSS = '<?xml version="1.0"?><rss version="2.0"><channel><title>x</title></channel></rss>'


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def body(f):
    return json_io.read_text(FX + "/bodies/" + f)


def wires_dir(name, pr):
    d = scratch(name)
    put(d + "/bodies/pr.xml", body(pr))
    put(d + "/bodies/empty.xml", EMPTY_RSS)
    put(d + "/index.jsonl",
        '{"t": 1, "source": "wires", "label": "PR Newswire", "status": 200, "body": "bodies/pr.xml"}\n'
        '{"t": 1, "source": "wires", "label": "Business Wire", "status": 200, "body": "bodies/empty.xml"}\n'
        '{"t": 1, "source": "wires", "label": "GlobeNewswire", "status": 200, "body": "bodies/empty.xml"}\n')
    return d


def stored(prod_root, f, t):
    src = make_source("wires")
    req = src.requests([], 0, t)[0]
    apply_response(src, req, Response(200, body(f), ""), Store(prod_root, 3650), prod_root, t)


def answered(f, t):
    src = make_source("wires")
    return src.parse(src.requests([], 0, t)[0], body(f), t).items


def span(items):
    return min(i.time for i in items), max(i.time for i in items)


def run(prod_root, opt):
    o, e = io.StringIO(), io.StringIO()
    rc = backcheck_main(prod_root, [], prod_root + "/none.json", opt, o, e)
    return rc, o.getvalue(), e.getvalue()


class Backcheck(unittest.TestCase):
    def test_finds_every_stored_item_and_the_latency(self):
        prod_root = scratch("bc_all")
        t = 1796969999
        stored(prod_root, "00014_wires.xml", t)
        items = answered("00014_wires.xml", t)
        self.assertTrue(items)
        frm, to = span(items)
        f = RecordedFetcher(wires_dir("bc_all_rec", "00014_wires.xml"))
        self.assertTrue(f.ok())
        s = backcheck_source(make_source("wires"), f, Store(prod_root, 3650), [], frm, to)
        self.assertTrue(s.checked)
        self.assertEqual(s.requests, 3)
        self.assertGreater(s.in_window, 0)
        self.assertEqual(s.missing, [])
        self.assertEqual(len(s.latency), s.in_window)
        for l in s.latency:
            self.assertTrue(0 <= l <= t - frm)
        self.assertEqual(s.oldest, frm)

    def test_names_the_missing_items_with_their_keys(self):
        prod_root = scratch("bc_missing")
        stored(prod_root, "00014_wires.xml", 1796969999)
        later = answered("00017_wires.xml", 1796981639)
        have = {i.id for i in answered("00014_wires.xml", 1796969999)}
        frm, to = span(later)
        want = {i.id for i in later if i.id not in have}
        self.assertTrue(want)
        f = RecordedFetcher(wires_dir("bc_missing_rec", "00017_wires.xml"))
        s = backcheck_source(make_source("wires"), f, Store(prod_root, 3650), [], frm, to)
        self.assertTrue(s.checked)
        for m in s.missing:
            self.assertEqual(m["api"], "wires")
            self.assertTrue(m["title"] and m["time"])
        self.assertEqual({m["id"] for m in s.missing}, want)
        self.assertEqual(s.in_window, len(s.missing) + len(s.latency))
        r = BackcheckReport()
        r.frm, r.to = frm, to
        r.sources.append(s)
        r.missing = len(s.missing)
        self.assertFalse(backcheck_json(r)["pass"])
        from osa.data.news.backcheck import backcheck_text
        self.assertIn("missing wires " + sorted(want)[0], backcheck_text(r))

    def test_finds_an_item_by_its_source_id(self):
        prod_root = scratch("bc_sid")
        store = Store(prod_root, 3650)
        a = Item()
        a.id = "aaaaaaaaaaaaaaaa"
        a.api = "sec"
        a.source_id = "0001234567-26-000001"
        a.title = "8-K filed"
        a.symbols = ["ABC"]
        a.time = 1796990000
        a.fetched = 1796990060
        a.kind = "filing"
        store.add([a], 1796990060)
        b = a.copy()
        b.id = "bbbbbbbbbbbbbbbb"
        b.title = "8-K filed (amended title)"
        s = BackcheckSource()
        backcheck_items(s, [b], store, a.time - 10, a.time + 10)
        self.assertEqual((s.in_window, len(s.missing), s.latency), (1, 0, [60]))
        o = BackcheckSource()
        backcheck_items(o, [b], store, a.time + 1, a.time + 10)
        self.assertEqual(o.in_window, 0)

    def test_a_source_that_does_not_answer_is_unchecked(self):
        prod_root = scratch("bc_unchecked")
        d = scratch("bc_unchecked_rec")
        put(d + "/index.jsonl", '{"t": 1, "source": "wires", "label": "PR Newswire", "status": 403, "body": ""}\n')
        s = backcheck_source(make_source("wires"), RecordedFetcher(d), Store(prod_root, 3650), [], 1796960000, 1796990000)
        self.assertFalse(s.checked)
        self.assertEqual(s.failed, 3)
        self.assertIn("HTTP 403", s.error)

    def test_volume_vs_flags_a_source_more_than_half_below(self):
        prod_root = scratch("bc_vol")
        osa = scratch("bc_vol_osa")
        stored(prod_root, "00014_wires.xml", 1796969999)
        store = Store(prod_root, 3650)
        items = store.day_items("2026-12-11")
        self.assertTrue(items)
        frm, to = span(items)
        lines = []
        for i in items:
            lines.append(to_line(i))
            c = i.copy()
            c.id = "c" + i.id[1:]
            c.title = "copy " + i.title
            lines.append(to_line(c))
            fv = i.copy()
            fv.id = "f" + i.id[1:]
            fv.api = "finviz"
            fv.apis = ["finviz"]
            lines.append(to_line(fv))
        put(osa + "/db/news/store/2026-12-11/news.jsonl", "\n".join(lines) + "\n")
        rows, why = volume_vs(store, osa, "2026-12-11", frm, to)
        self.assertEqual(why, "")
        self.assertEqual(len(rows), 2)
        for r in rows:
            if r.api == "wires":
                self.assertEqual(r.old_osa, 2 * r.osa)
                self.assertFalse(r.flagged)
            else:
                self.assertEqual((r.api, r.osa, r.flagged), ("finviz", 0, True))
        self.assertNotEqual(volume_vs(store, osa, "2026-12-04", frm, to)[1], "")

    def test_live_backcheck_is_refused(self):
        prod_root = scratch("bc_live")
        self.assertEqual(run(prod_root, {"--from": "1796960000", "--to": "1796990000", "--live": "1"})[0], 2)
        # the feeds owner osa_prod does not open it either: this twin makes no provider call
        json_io.atomic_write(prod_root + "/etc/feeds_owner.json", '{"schema": "feeds_owner/1", "owner": "osa"}\n')
        rc, _, e = run(prod_root, {"--from": "1796960000", "--to": "1796990000", "--live": "1"})
        self.assertEqual(rc, 2)
        self.assertIn("no provider call", e)
        self.assertEqual(run(prod_root, {"--from": "1796960000", "--to": "1796990000"})[0], 64)
        self.assertEqual(run(prod_root, {"--from": "1796990000", "--to": "1796960000", "--recorded": prod_root})[0], 64)

    def test_recorded_backcheck_exits_1_when_one_is_unchecked(self):
        prod_root = scratch("bc_cli")
        stored(prod_root, "00014_wires.xml", 1796969999)
        rec = wires_dir("bc_cli_rec", "00014_wires.xml")
        opt = {"--from": "2026-12-11T00:00", "--to": "2026-12-11T23:59", "--recorded": rec, "--sources": "wires"}
        self.assertEqual(run(prod_root, opt)[0], 0)
        del opt["--sources"]
        self.assertEqual(run(prod_root, opt)[0], 1)

    def test_email_backcheck_reads_the_processed_mailbox_read_only(self):
        efx = REPO + "/tests/fixtures/news/email"
        with open(efx + "/expected.json", encoding="utf-8") as fh:
            exp = json.load(fh)
        prod_root = scratch("bc_email")
        rec = scratch("bc_email_rec")
        put(prod_root + "/news/email/api_settings.json", json_io.read_text(efx + "/api_settings.json"))
        put(rec + "/index.jsonl", '{"t": 1, "source": "none", "label": "", "status": 200, "body": ""}\n')
        want = []
        os.makedirs(rec + "/email/OSA/processed_news", exist_ok=True)
        for n, c in enumerate(exp["cases"], 1):
            shutil.copyfile(efx + "/" + c["file"], rec + "/email/OSA/processed_news/%d.eml" % n)
            if isinstance(c["item"], dict):
                i = from_line(json_io.dumps(c["item"]))
                if i is not None:
                    want.append(i)
        for b in ("Benzinga_Alerts", "Wallstreet Bets", "INBOX"):
            os.makedirs(rec + "/email/" + b, exist_ok=True)
        self.assertEqual(len(want), 14)
        frm, to = span(want)
        dropped = want.pop()
        Store(prod_root, 3650).add(want, to + 60)
        rc, o, _ = run(prod_root, {"--from": str(frm), "--to": str(to), "--recorded": rec, "--sources": "email", "--json": "1"})
        out = json.loads(o)
        self.assertEqual(rc, 1)
        self.assertEqual(len(out["sources"]), 1)
        e = out["sources"][0]
        self.assertEqual(e["source"], "email")
        self.assertTrue(e["checked"])
        self.assertEqual((e["in_window"], e["missing_count"]), (14, 1))
        self.assertEqual(e["missing"][0]["id"], dropped.id)
        self.assertFalse(os.path.exists(prod_root + "/news/backcheck/email_spool"))
        self.assertEqual(sum(1 for n in os.listdir(rec + "/email/OSA/processed_news") if n.endswith(".eml")), 17)


class Sleeper(Fetcher):
    """a provider that answers nothing and takes sleep_s per request"""

    def __init__(self, sleep_s=0.4):
        self.sleep_s = sleep_s
        self.timeouts = []

    def get(self, r):
        self.timeouts.append(r.timeout_sec)
        time.sleep(self.sleep_s)
        return Response(0, "", "no answer")


class NeverHangs(unittest.TestCase):
    """the back-check never hangs (the engine's backcheck_source_timeout_and_deadline_cut_a_hanging_source and
    backcheck_skips_a_backup_only_source_that_did_not_run)"""

    def test_source_timeout_and_deadline_cut_a_hanging_source(self):
        prod_root = scratch("bc_hang")
        store = Store(prod_root, 3650)
        watch = ["S%d" % (100 + i) for i in range(40)]
        f = Sleeper()
        t0 = time.monotonic()
        b = backcheck_source(make_source("nasdaq"), f, store, watch, 1796960000, 1796990000,
                             BackcheckLimits(source_timeout_sec=1))   # 40 per-symbol requests
        self.assertLess(time.monotonic() - t0, 4)
        self.assertFalse(b.checked)
        self.assertTrue(b.error.startswith("source timeout 1 s reached after"), b.error)
        self.assertTrue(1 <= b.requests <= 4)
        for t in f.timeouts:   # each request's own limit: the source's 10 s, cut to the budget left
            self.assertTrue(1 <= t <= 10, t)
        g = Sleeper()   # the whole run's deadline: a second source after it has no time left at all
        c = backcheck_source(make_source("finnhub"), g, store, watch, 1796960000, 1796990000,
                             BackcheckLimits(deadline_sec=1, start=time.monotonic() - 2))
        self.assertEqual(g.timeouts, [])
        self.assertFalse(c.checked)
        self.assertTrue(c.error.startswith("back-check deadline 1 s reached after 0 of"), c.error)
        d = BackcheckLimits()   # 20 s a request, 120 s a source, 480 s in all (under the takeover's 600 s timeout)
        self.assertEqual((d.request_timeout_sec, d.source_timeout_sec, d.deadline_sec), (20, 120, 480))
        rc, _, e = run(prod_root, {"--from": "1796960000", "--to": "1796990000", "--recorded": prod_root, "--deadline": "0"})
        self.assertEqual(rc, 64)
        self.assertIn("--deadline is whole seconds, at least 1", e)

    def test_skips_a_backup_only_source_that_did_not_run(self):
        prod_root = scratch("bc_backup")
        rec = scratch("bc_backup_rec")
        put(rec + "/index.jsonl", '{"t": 1, "source": "none", "label": "", "status": 200, "body": ""}\n')
        put(prod_root + "/watch.json", '{"symbols": {"ABCD": {"tier": 1}}}')
        opt = {"--from": "1796960000", "--to": "1796990000", "--recorded": rec, "--sources": "nasdaq", "--json": ""}

        def go():
            o, e = io.StringIO(), io.StringIO()
            rc = backcheck_main(prod_root, [], prod_root + "/watch.json", opt, o, e, backup_only=["nasdaq"])
            return rc, json.loads(o.getvalue())

        rc, out = go()
        self.assertEqual(rc, 0)   # never tried: skipped, not a failure, and not asked
        self.assertEqual(len(out["sources"]), 1)
        self.assertEqual(out["sources"][0]["skipped"], "backup only, not used in the window")
        self.assertEqual(out["sources"][0]["requests"], 0)
        st = load_status(prod_root, "nasdaq")   # it ran in the window (the chain was on it): asked (no answer: unchecked)
        st.source = "nasdaq"
        st.last_try = 1796970000
        save_status(prod_root, st)
        rc, out = go()
        self.assertEqual(rc, 1)
        self.assertEqual(out["sources"][0]["skipped"], "")
        self.assertGreater(out["sources"][0]["requests"], 0)


if __name__ == "__main__":
    unittest.main()
