"""Daily activity aggregation, first-run safety, and live cache invalidation."""

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from beaverlife.core.activity import ActivityCache, latest_l1, sample_l1
from beaverlife.core.models import Document, Entity, Media, Message
from beaverlife.core.store import Store


class ActivityTest(unittest.TestCase):
    def test_latest_records_filter_before_limit_and_rank_instants(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = Store(home)
            try:
                a, b, c = [store.put_l0_bytes("demo", data)[0].ref for data in (b"a", b"b", b"c")]
                rows = [
                    Message(f"demo:{i}", "demo", f"2026-01-{i:02}T12:00:00Z", "chat", "sender",
                            provenance_refs=[a, b] if i <= 12 else [c])
                    for i in range(1, 25)
                ]
                rows.append(Message("demo:late", "demo", "2026-01-12T11:00:00-05:00", "chat", "sender",
                                    provenance_refs=[b]))
                store.put_l1_batch(rows, extension_name="demo", extension_version="1")
                self.assertEqual(latest_l1(home, "Message")[0]["id"], "demo:24")
                scoped = latest_l1(home, "Message", source="demo", refs=frozenset({a, b}))
                self.assertEqual([r["id"] for r in scoped], ["demo:late", *[f"demo:{i}" for i in range(12, 3, -1)]])
                self.assertEqual(latest_l1(home, "Message", source="demo", refs=frozenset()), [])
            finally:
                store.close()

    def test_local_days_and_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "calendar"
            cache = ActivityCache()
            self.assertEqual(cache.get(home), {})
            self.assertFalse(home.exists())
            store = Store(home)
            self.addCleanup(store.close)
            raw, _ = store.put_l0_bytes("demo", b"input", filename="demo.json")
            other, _ = store.put_l0_bytes("demo", b"update", filename="update.json")
            refs = [raw.ref]
            stamp = "2024-02-29T23:30:00-07:00"
            local_day = datetime.fromisoformat(stamp).astimezone().date().isoformat()
            rows = [
                Message("demo:1", "demo", stamp, "chat", "demo:a", provenance_refs=refs),
                Message("demo:2", "demo", stamp, "chat", "demo:b", provenance_refs=[raw.ref, other.ref]),
                Document("demo:3", "demo", "2024-02-29", "Note", provenance_refs=refs),
                Media("demo:4", "demo", "2025-01-01T23:59:59", "file:///photo", provenance_refs=refs),
                Entity("demo:5", "demo", "Alice", "a", time=stamp, provenance_refs=refs),
                Document("demo:6", "demo", "unknown", "Undated", provenance_refs=refs),
                Entity("demo:7", "demo", "Bob", "b", provenance_refs=refs),
            ]
            store.put_l1_batch(rows, extension_name="demo", extension_version="1")
            counts = cache.get(home)
            self.assertEqual(counts["demo"], {
                "Message": {local_day: 2},
                "Document": {"2024-02-29": 1},
                "Media": {"2025-01-01": 1},
            })
            self.assertIs(cache.get(home), counts)
            stats = cache.statistics(home)
            self.assertEqual(stats.totals["demo"], {"Message": 2, "Document": 2, "Media": 1, "Entity": 2})
            self.assertEqual(stats.daily["demo"], {**counts["demo"], "Entity": {local_day: 1}})
            both = ("demo", frozenset([raw.ref, other.ref]))
            self.assertEqual(cache.statistics(home, scope=both), stats)
            only_update = cache.statistics(home, scope=("demo", frozenset([other.ref])))
            self.assertEqual(only_update.daily, {"demo": {"Message": {local_day: 1}}})
            self.assertIs(cache.get(home), counts)
            store.put_l1(Document("demo:3", "demo", "2025-12-31", "Note", provenance_refs=refs),
                         extension_name="demo", extension_version="1")
            self.assertEqual(cache.get(home)["demo"]["Document"], {"2025-12-31": 1})
            self.assertEqual(cache.statistics(home, scope=both).daily["demo"]["Document"], {"2025-12-31": 1})

            self.assertEqual({r["id"] for r in sample_l1(home, kind="Entity")}, {"demo:5", "demo:7"})
            self.assertEqual(len(sample_l1(home, day=local_day, kind="Message")), 2)
            self.assertEqual(sample_l1(home, day=local_day, source="other"), [])
            self.assertEqual(sample_l1(home, day=local_day, kind="Entity"), [])
            store.put_l1_batch([
                Document(f"demo:doc:{i}", "demo", local_day, "Test", provenance_refs=refs)
                for i in range(15)
            ], extension_name="demo", extension_version="1")
            sample = sample_l1(home, day=local_day, source="demo")
            self.assertEqual(len(sample), 10)
            self.assertEqual(len({r["id"] for r in sample}), 10)
            for record in sample:
                expected = [raw.ref, other.ref] if record["id"] == "demo:2" else refs
                self.assertEqual(record["provenance_refs"], expected)
