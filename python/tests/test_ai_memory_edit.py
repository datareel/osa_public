# Copyright (c) 2026 DataReel Software Development
# SPDX-License-Identifier: GPL-3.0-or-later
# Licensed under the GNU GPL v3 or later with the additional terms in
# NOTICE. Not financial advice: for data analysis only.
"""A286: the owner's edit of an AI core's notes, saved at once or queued for the manager that holds the memory's
writer claim (synthetic notes only)."""
import os
import unittest

from osa.cores.ai_memory import ai_memory_db_path, open_ai_memory
from osa.cores.ai_memory_edit import (apply_owner_edits, check_owner_notes, owner_edits_dir, queue_owner_notes,
                                      save_owner_notes, valid_utf8)
from osa.store.record_store import WriterClaim

from .scen import scratch
from .test_ai import K, at, caps_kb, store_json


class OwnerEdit(unittest.TestCase):
    def test_checks(self):
        caps = caps_kb()
        self.assertEqual(check_owner_notes("# lessons\n- ok\n", caps), "")
        self.assertEqual(check_owner_notes("  \n", caps), "the notes file is empty")
        self.assertEqual(check_owner_notes(b"bad \xc3\x28 byte\n", caps), "the notes file is not UTF-8 text")
        self.assertEqual(check_owner_notes(b"nul\x00x", caps), "the notes file is not UTF-8 text")
        big = "a" * (caps.max_notes_bytes + 1)
        self.assertEqual(check_owner_notes(big, caps), "the notes are %d bytes, over the core's cap of %d"
                         % (len(big), caps.max_notes_bytes))
        self.assertTrue(valid_utf8(b"caf\xc3\xa9 \xe2\x82\xac \xf0\x9f\x93\x88"))
        self.assertFalse(valid_utf8(b"\xc0\xaf"))          # overlong
        self.assertFalse(valid_utf8(b"\xed\xa0\x80"))      # a surrogate
        self.assertFalse(valid_utf8(b"\xf4\x90\x80\x80"))  # over U+10FFFF

    def test_queued_while_the_manager_holds_the_memory_then_saved(self):
        prod_root = scratch("aio_owner_edit")
        store_json(prod_root, '{"backend": "oodb"}')
        caps = caps_kb()
        now = at(2026, 12, 23, 9, 30)
        first = open_ai_memory(prod_root, K, caps)
        ok, old_id, _ = first.write_notes_version("2026-12-22", "# lessons\n- keep 2 positions\n", "", "review", now)
        self.assertTrue(ok)
        first = None
        edited = "# lessons\n- Owner: no limit of my own on open positions.\n"
        manager = WriterClaim()
        self.assertTrue(manager.claim(ai_memory_db_path(prod_root, K))[0])
        cli = open_ai_memory(prod_root, K, caps)
        self.assertFalse(cli.writer())
        self.assertFalse(save_owner_notes(cli, edited, now)[0])
        self.assertTrue(queue_owner_notes(prod_root, K, edited, now)[0])
        self.assertEqual(cli.current_version(), old_id)
        manager.release()
        w = open_ai_memory(prod_root, K, caps)
        self.assertTrue(w.writer())
        notes = apply_owner_edits(w, prod_root, K, now + 5)
        self.assertEqual(len(notes), 1)
        self.assertIn("saved as version", notes[0])
        self.assertEqual(w.notes(), edited)
        self.assertNotEqual(w.current_version(), old_id)
        self.assertEqual(w.versions()[-1].source, "owner")
        self.assertEqual(apply_owner_edits(w, prod_root, K, now + 10), [])
        self.assertTrue(os.path.isdir(os.path.join(owner_edits_dir(prod_root, K), "done")))
        self.assertTrue(save_owner_notes(w, "short owner notes\n", now + 20)[0])
        self.assertTrue(queue_owner_notes(prod_root, K, "", now + 30)[0])
        notes = apply_owner_edits(w, prod_root, K, now + 35)
        self.assertTrue(len(notes) == 1 and "refused: the notes file is empty" in notes[0])
        self.assertEqual(w.notes(), "short owner notes\n")


if __name__ == "__main__":
    unittest.main()
