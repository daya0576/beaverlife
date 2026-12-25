"""Tests for DAG orchestration, persisted state machines, View->View deps, and recomputation."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest

from beaverlife.core.extension import (
    ActionSpec,
    IngestionError,
    SourceContext,
    SourceExtension,
    StateView,
    TransformContext,
    TransformExtension,
    ViewContext,
    ViewExtension,
    tool,
)
from beaverlife.core.kernel import Kernel
from beaverlife.core.models import Entity, L0Record, Media, ValidationError


class FakeImmichToL0(SourceExtension):
    name = "immich -> L0"
    input = "source:immich"
    output = "L0:immich"
    version = "0.1.0"
    initial_state = "check_auth"

    def describe_state(self, state: str, data: Mapping[str, Any], ctx: SourceContext) -> StateView:
        if state == "check_auth":
            if "api_key" not in ctx.credentials:
                return StateView(
                    category="waiting",
                    progress="1/2",
                    hint="Run beaverlife auth set immich api_key first",
                    actions=[ActionSpec("verify_auth")],
                )
            return StateView(
                category="waiting",
                progress="1/2",
                hint="Credentials ready; run sync_catalog",
                actions=[ActionSpec("sync_catalog", params={"album": "optional"})],
            )
        return StateView(
            category="idle",
            progress="2/2",
            hint="Synced",
            actions=[ActionSpec("sync_catalog")],
        )

    def act(self, ctx: SourceContext, state: str, action: str, params: Mapping[str, Any]) -> str:
        if action == "verify_auth":
            if "api_key" not in ctx.credentials:
                raise IngestionError("Missing api_key credential", sample={"has_api_key": False})
            ctx.data["verified"] = True
            return "check_auth"
        if action == "sync_catalog":
            if "api_key" not in ctx.credentials:
                raise IngestionError("Missing api_key")
            ctx.data["album"] = params.get("album", "all")
            ctx.put_l0_external(
                "immich://asset/photo-1",
                fingerprint="immich_asset_photo_1_sha256",
                mime_type="image/png",
                metadata={"caption": "Sunset at West Lake", "person": "Alice"},
            )
            return "done"
        raise IngestionError("Unknown action")

    def read_blob(
        self,
        ctx: SourceContext,
        record: L0Record,
        inner_path: str | None = None,
    ) -> tuple[bytes, str]:
        token = ctx.credentials.get("api_key", "")
        if token != "top_secret_key":
            raise IngestionError("Unauthorized external asset read")
        return b"\x89PNG\r\n\x1a\nFAKE_IMMICH_BYTES", record.mime_type or "image/png"


class FakeImmichToL1(TransformExtension):
    name = "L0:immich -> L1"
    input = "L0:immich"
    output = "L1"

    def __init__(self, version: str = "0.1.0", *, fail: bool = False, suffix: str = "") -> None:
        self.version = version
        self.fail = fail
        self.suffix = suffix

    def run(self, ctx: TransformContext) -> None:
        if self.fail:
            raise IngestionError("Simulated parser crash", sample={"stage": "l1_parse"})
        for rec in ctx.l0_records():
            person = str(rec.metadata.get("person", "Unknown"))
            ent_id = f"immich:entity:{person.lower()}"
            ctx.put_l1(
                Entity(
                    id=ent_id,
                    source="immich",
                    name=person,
                    account=person.lower(),
                    provenance_refs=[rec.ref],
                )
            )
            ctx.put_l1(
                Media(
                    id="immich:media:photo-1",
                    source="immich",
                    time="2026-10-01T17:45:00Z",
                    external_ref=rec.ref,
                    caption=str(rec.metadata.get("caption", "")) + self.suffix,
                    provenance_refs=[rec.ref],
                    metadata={"entities": [ent_id]},
                )
            )


class EntityMergeView(ViewExtension):
    name = "L1:Entity -> View:entity"
    input = "L1:Entity"
    output = "View:entity"
    version = "0.1.0"

    def run(self, ctx: ViewContext) -> None:
        names = sorted({e.name for e in ctx.iter_l1(type_filter="Entity") if isinstance(e, Entity)})
        (ctx.view_dir / "merged.json").write_text(json.dumps(names), "utf-8")


class DependentSummaryView(ViewExtension):
    name = "L1+Entity -> View:summary"
    input = ("L1", "View:entity")
    output = "View:summary"
    version = "0.1.0"

    def run(self, ctx: ViewContext) -> None:
        ent_dir = ctx.upstream_view_dir("entity")
        merged = json.loads((ent_dir / "merged.json").read_text("utf-8"))
        media_captions = [m.caption for m in ctx.iter_l1(type_filter="Media") if isinstance(m, Media)]
        (ctx.view_dir / "summary.json").write_text(
            json.dumps({"people": merged, "captions": media_captions}),
            "utf-8",
        )

    @tool
    def summary_report(self, ctx: ViewContext) -> dict[str, Any]:
        return json.loads((ctx.view_dir / "summary.json").read_text("utf-8"))


class KernelTest(unittest.TestCase):
    def test_state_persistence_downstream_failure_recovery_and_recompute(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)

            # Session 1: missing credentials -> failed -> resume preserves progress
            k1 = Kernel(home)
            try:
                k1.register(FakeImmichToL0())
                k1.register(FakeImmichToL1(version="0.1.0", fail=True))
                k1.register(EntityMergeView())
                k1.register(DependentSummaryView())

                st0 = k1.status("immich")
                self.assertEqual(st0["category"], "waiting")
                with self.assertRaises(ValidationError):
                    k1.act("immich", "sync_catalog")  # Not allowed until api_key exists

                failed_st = k1.act("immich", "verify_auth")
                self.assertEqual(failed_st["category"], "failed")
                insp = k1.inspect("immich")
                self.assertEqual(insp["failure"]["extension"], "immich -> L0")
                self.assertEqual(insp["failure"]["sample"], {"has_api_key": False})

                k1.credentials.set("immich", "api_key", "top_secret_key")
                resumed = k1.act("immich", "resume")
                self.assertEqual(resumed["state"], "check_auth")
                self.assertEqual(resumed["category"], "waiting")

                # Sync succeeds in L0, then fails in L0:immich -> L1
                st_l1_fail = k1.act("immich", "sync_catalog", {"album": "favorites"})
                self.assertEqual(st_l1_fail["category"], "failed")
                self.assertEqual(st_l1_fail["error_stage"], "L0:immich -> L1")
                self.assertEqual(st_l1_fail["l0_count"], 1)
                self.assertEqual(sum(a["processed"] for a in st_l1_fail["archives"].values()), 0)
                self.assertEqual(st_l1_fail["data"]["album"], "favorites")
            finally:
                k1.close()

            # Session 2: fix parser bug and retry_downstream without re-importing L0
            k2 = Kernel(home)
            try:
                k2.register(FakeImmichToL0())
                k2.register(FakeImmichToL1(version="0.1.0", fail=False))
                k2.register(EntityMergeView())
                k2.register(DependentSummaryView())

                recovered = k2.act("immich", "retry_downstream")
                self.assertEqual(recovered["category"], "idle")
                self.assertEqual(recovered["state"], "done")
                self.assertEqual(recovered["data"]["album"], "favorites")

                rep = k2.call_tool("summary_report")
                self.assertEqual(rep, {"people": ["Alice"], "captions": ["Sunset at West Lake"]})

                # Delegate external binary fetch with isolated credentials
                l0_ref = k2.store.list_l0("immich")[0].ref
                raw_bytes, mime = k2.resolve_blob(l0_ref)
                self.assertEqual(mime, "image/png")
                self.assertTrue(raw_bytes.startswith(b"\x89PNG"))
            finally:
                k2.close()

            # Session 3: bump L0:immich -> L1 version -> selective recomputation updates downstream views
            k3 = Kernel(home)
            try:
                k3.register(FakeImmichToL0())
                k3.register(FakeImmichToL1(version="0.2.0", fail=False, suffix=" [v2]"))
                k3.register(EntityMergeView())
                k3.register(DependentSummaryView())

                rep_v2 = k3.call_tool("summary_report")
                self.assertEqual(rep_v2["captions"], ["Sunset at West Lake [v2]"])
            finally:
                k3.close()

    def test_detects_view_dependency_cycle(self) -> None:
        class ViewA(ViewExtension):
            name = "A"
            input = "View:b"
            output = "View:a"
            version = "0.1.0"

            def run(self, ctx: ViewContext) -> None:
                pass

        class ViewB(ViewExtension):
            name = "B"
            input = "View:a"
            output = "View:b"
            version = "0.1.0"

            def run(self, ctx: ViewContext) -> None:
                pass

        with tempfile.TemporaryDirectory() as tmp:
            kernel = Kernel(Path(tmp))
            try:
                kernel.register(ViewA())
                with self.assertRaises(ValidationError):
                    kernel.register(ViewB())
            finally:
                kernel.close()


if __name__ == "__main__":
    unittest.main()
