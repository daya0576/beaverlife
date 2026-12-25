"""Tests for L0 append-only storage, L1 deterministic upsert, and View dir isolation."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from beaverlife.core.models import Message
from beaverlife.core.store import Store


class StoreTest(unittest.TestCase):
    def test_l0_dedup_and_l1_provenance_accumulation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            try:
                r1, created1 = store.put_l0_bytes("wechat", b"archive-v1", filename="a.zip")
                r1_dup, created_dup = store.put_l0_bytes("wechat", b"archive-v1", filename="a_copy.zip")
                r2, created2 = store.put_l0_bytes("wechat", b"archive-v2", filename="b.zip")

                self.assertTrue(created1)
                self.assertFalse(created_dup)
                self.assertTrue(created2)
                self.assertEqual(r1.ref, r1_dup.ref)
                self.assertNotEqual(r1.ref, r2.ref)
                self.assertEqual(store.count_l0("wechat"), 2)

                msg_first = Message(
                    id="wechat:msg:42",
                    source="wechat",
                    time="2026-12-01T12:00:00Z",
                    thread="room_1",
                    sender="wechat:entity:u1",
                    body="Initial parse",
                    provenance_refs=[r1.ref],
                )
                store.put_l1(msg_first, extension_name="L0:wechat -> L1", extension_version="0.1.0")

                msg_second = Message(
                    id="wechat:msg:42",
                    source="wechat",
                    time="2026-12-01T12:00:00Z",
                    thread="room_1",
                    sender="wechat:entity:u1",
                    body="Updated parse from second overlapping export",
                    provenance_refs=[r2.ref],
                )
                store.put_l1(msg_second, extension_name="L0:wechat -> L1", extension_version="0.1.0")

                self.assertEqual(store.count_l1("wechat"), 1)
                loaded = store.get_l1("wechat:msg:42")
                assert isinstance(loaded, Message)
                self.assertEqual(loaded.body, "Updated parse from second overlapping export")
                self.assertEqual(loaded.provenance_refs, [r1.ref, r2.ref])

                vdir = store.view_dir("search")
                marker = vdir / "marker.txt"
                marker.write_text("cached", "utf-8")
                store.view_dir("search", reset=True)
                self.assertFalse(marker.exists())
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
