"""Tests for canonical primitives, L0 contracts, and credential custody."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import tempfile
import unittest

from beaverlife.core.credentials import CredentialStore
from beaverlife.core.models import (
    Document,
    Entity,
    L0Record,
    Media,
    Message,
    ValidationError,
    primitive_to_dict,
)


class ModelsAndCredentialsTest(unittest.TestCase):
    def test_primitives_validation(self) -> None:
        msg = Message(
            id="wechat:msg:1",
            source="wechat",
            time="2026-12-20T10:00:00Z",
            thread="chat_1",
            sender="wechat:entity:alice",
            recipients=["wechat:entity:bob"],
            body="Hello there",
            provenance_refs=["l0:wechat:1234567890abcdef"],
        )
        self.assertEqual(msg.type, "Message")
        self.assertEqual(primitive_to_dict(msg)["thread"], "chat_1")

        # Entity allows optional time=None and enforces single-source account
        ent = Entity(
            id="wechat:entity:alice",
            source="wechat",
            name="Alice",
            account="wxid_alice",
            aliases=["Ali"],
            provenance_refs=["l0:wechat:1234567890abcdef"],
        )
        self.assertIsNone(ent.time)
        self.assertEqual(ent.type, "Entity")

        doc = Document(
            id="wechat:doc:lab1",
            source="wechat",
            time="2026-12-20T10:00:00Z",
            title="Annual Checkup",
            text="Hemoglobin normal",
            structure={"hemoglobin": 145},
            provenance_refs=["l0:wechat:1234567890abcdef"],
        )
        self.assertEqual(doc.structure["hemoglobin"], 145)

        media = Media(
            id="immich:media:asset99",
            source="immich",
            time="2026-12-21T08:30:00Z",
            external_ref="l0:immich:abcdef1234567890",
            caption="Mountain trail",
            place="Hangzhou",
            provenance_refs=["l0:immich:abcdef1234567890"],
        )
        self.assertEqual(media.place, "Hangzhou")

    def test_rejects_mismatched_source_prefix_and_missing_provenance(self) -> None:
        with self.assertRaises(ValidationError):
            Message(
                id="immich:msg:1",
                source="wechat",
                time="2026-12-20T10:00:00Z",
                thread="t1",
                sender="alice",
                provenance_refs=["l0:wechat:1234567890abcdef"],
            )

        with self.assertRaises(ValidationError):
            Entity(
                id="wechat:entity:1",
                source="wechat",
                name="Alice",
                account="wxid_1",
                provenance_refs=[],
            )

        with self.assertRaises(ValidationError):
            L0Record(
                ref="l0:wechat:12345678",
                source="wechat",
                captured_at="2026-12-20T00:00:00Z",
                fingerprint="1234567890abcdef",
            )

    def test_credential_store_isolation_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cred_path = Path(tmp) / "credentials.json"
            creds = CredentialStore(cred_path)
            creds.set("immich", "api_key", "secret_immich_token")
            creds.set("gmail", "refresh_token", "secret_gmail_token")

            mode = stat.S_IMODE(os.stat(cred_path).st_mode)
            self.assertEqual(mode, 0o600)

            immich_view = creds.get_for_source("immich")
            self.assertEqual(dict(immich_view), {"api_key": "secret_immich_token"})
            self.assertEqual(creds.list_keys("immich"), ["api_key"])
            self.assertEqual(dict(creds.get_for_source("wechat")), {})

            with self.assertRaises(TypeError):
                immich_view["api_key"] = "mutated"  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
