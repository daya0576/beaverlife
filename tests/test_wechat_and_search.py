"""End-to-end tests for WeChat iPhone backup state machine, overlapping zip imports, FTS5 search, and CLI."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile

from beaverlife.core.kernel import Kernel
from beaverlife.extensions import register_builtin_extensions


def _create_fake_ios_backup(
    backup_dir: Path,
    *,
    encrypted: bool = False,
    finished: bool = True,
    with_wechat: bool = True,
) -> Path:
    udid_dir = backup_dir / "00008110-0011223344556677"
    udid_dir.mkdir(parents=True, exist_ok=True)
    with (udid_dir / "Status.plist").open("wb") as f:
        plistlib.dump({"SnapshotState": "finished" if finished else "uploading"}, f)
    if not finished:
        return udid_dir
    with (udid_dir / "Info.plist").open("wb") as f:
        plistlib.dump(
            {
                "Device Name": "Test iPhone",
                "Product Version": "18.2",
                "Last Backup Date": datetime(2026, 12, 24, 20, 0, tzinfo=timezone.utc),
            },
            f,
        )
    with (udid_dir / "Manifest.plist").open("wb") as f:
        plistlib.dump({"IsEncrypted": encrypted}, f)

    conn = sqlite3.connect(udid_dir / "Manifest.db")
    try:
        with conn:
            conn.execute("CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT)")
            if with_wechat:
                conn.execute(
                    "INSERT INTO Files VALUES (?, ?, ?)",
                    ("f1", "AppDomain-com.tencent.xin", "Documents/abc/DB/message_1.sqlite"),
                )
                conn.execute(
                    "INSERT INTO Files VALUES (?, ?, ?)",
                    ("f2", "AppDomain-com.tencent.xin", "Documents/abc/Img/1.pic"),
                )
    finally:
        conn.close()
    return udid_dir


def _create_wechat_zip(zip_path: Path, messages: list[dict], media_files: dict[str, bytes] | None = None) -> None:
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "wx_export/contacts.json",
            json.dumps(
                [
                    {"wxid": "wxid_alice", "name": "Alice", "aliases": ["Ali"]},
                    {"wxid": "wxid_clinic", "name": "City Clinic", "kind": "organization"},
                ]
            ),
        )
        zf.writestr("wx_export/messages.json", json.dumps({"messages": messages}, ensure_ascii=False))
        for rel, content in (media_files or {}).items():
            zf.writestr(f"wx_export/{rel}", content)


class WechatAndSearchEndToEndTest(unittest.TestCase):
    def test_iphone_backup_state_machine_and_search_get_flow(self) -> None:
        cjk_report = "\u4f53\u68c0\u62a5\u544a"  # medical checkup report in CJK
        cjk_query = "\u4f53\u68c0"  # 2-char CJK query

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "beaver_home"
            inc_backup = root / "incomplete_backup"
            enc_backup = root / "encrypted_backup"
            ok_backup = root / "valid_backup"
            _create_fake_ios_backup(inc_backup, finished=False)
            _create_fake_ios_backup(enc_backup, encrypted=True)
            _create_fake_ios_backup(ok_backup, encrypted=False, finished=True, with_wechat=True)

            kernel = Kernel(home)
            try:
                register_builtin_extensions(kernel)

                # Step 1: incomplete backup -> failed -> resume back to 1/3
                st_inc = kernel.act("wechat", "check_backup", {"backup_dir": str(inc_backup)})
                self.assertEqual(st_inc["category"], "failed")
                self.assertIn("incomplete", st_inc["error_reason"])
                kernel.act("wechat", "resume")

                # Encrypted backup -> failed with sanitized sample -> resume
                st_enc = kernel.act("wechat", "check_backup", {"backup_dir": str(enc_backup)})
                self.assertEqual(st_enc["category"], "failed")
                self.assertEqual(kernel.inspect("wechat")["failure"]["sample"]["is_encrypted"], True)
                kernel.act("wechat", "resume")

                # Valid backup -> advances to 2/3 await_zip_export and persists backup info
                st_ready = kernel.act("wechat", "check_backup", {"backup_dir": str(ok_backup)})
                self.assertEqual(st_ready["state"], "await_zip_export")
                self.assertEqual(st_ready["progress"], "2/3")
                self.assertEqual(st_ready["data"]["device_name"], "Test iPhone")
                self.assertEqual(st_ready["data"]["message_dbs"], 1)

                # Bad zip at step 2/3 -> fails, resume keeps 2/3 and backup_path intact!
                bad_zip = root / "bad.zip"
                with zipfile.ZipFile(bad_zip, "w") as zf:
                    zf.writestr("random.txt", "oops")
                st_bad = kernel.act("wechat", "import_zip", {"zip_path": str(bad_zip)})
                self.assertEqual(st_bad["category"], "failed")
                st_resumed = kernel.act("wechat", "resume")
                self.assertEqual(st_resumed["state"], "await_zip_export")
                self.assertEqual(st_resumed["data"]["device_name"], "Test iPhone")

                # Valid zip #1 + overlapping zip #2
                jpeg_bytes = b"\xff\xd8\xff\xe0FAKE_CHECKUP_JPEG"
                zip1 = root / "export1.zip"
                _create_wechat_zip(
                    zip1,
                    messages=[
                        {
                            "id": "m1",
                            "time": "2026-11-10T09:00:00Z",
                            "thread": "chat_alice",
                            "sender": "wxid_alice",
                            "body": "Remember tomorrow morning fasting checkup",
                        },
                        {
                            "id": "m2",
                            "time": "2026-11-11T14:30:00Z",
                            "thread": "chat_alice",
                            "sender": "wxid_alice",
                            "body": f"Here is the {cjk_report} photo from blood panel",
                            "media_path": "media/checkup.jpg",
                            "ocr_text": f"Annual {cjk_report} hemoglobin 148 g/L",
                        },
                    ],
                    media_files={"media/checkup.jpg": jpeg_bytes},
                )
                st_done = kernel.act("wechat", "import_zip", {"zip_path": str(zip1)})
                self.assertEqual(st_done["category"], "idle")
                self.assertEqual(st_done["state"], "done")

                zip2 = root / "export2.zip"
                _create_wechat_zip(
                    zip2,
                    messages=[
                        {
                            "id": "m2",
                            "time": "2026-11-11T14:30:00Z",
                            "thread": "chat_alice",
                            "sender": "wxid_alice",
                            "body": f"Here is the {cjk_report} photo from blood panel",
                            "media_path": "media/checkup.jpg",
                            "ocr_text": f"Annual {cjk_report} hemoglobin 148 g/L",
                        },
                        {
                            "id": "m3",
                            "time": "2026-11-11T14:35:00Z",
                            "thread": "chat_alice",
                            "sender": "wxid_alice",
                            "body": "Doctor said all indicators look healthy",
                        },
                    ],
                    media_files={"media/checkup.jpg": jpeg_bytes},
                )
                kernel.act("wechat", "import_zip", {"zip_path": str(zip2)})

                # m2 deduplicated in L1 with 2 provenance refs!
                m2_item = kernel.store.get_l1("wechat:msg:m2")
                assert m2_item is not None
                self.assertEqual(len(m2_item.provenance_refs), 2)

                # 2-char CJK search works without false positives
                hits_cjk = kernel.call_tool("search", query=cjk_query)
                hit_ids = {h["id"] for h in hits_cjk}
                self.assertIn("wechat:msg:m2", hit_ids)
                self.assertIn("wechat:media:m2", hit_ids)
                self.assertNotIn("wechat:msg:m1", hit_ids)

                # Entity filter resolves Alice's wxid automatically
                hits_alice = kernel.call_tool("search", query="healthy", entity="Alice")
                self.assertEqual([h["id"] for h in hits_alice], ["wechat:msg:m3"])

                # Two-step get: thread context + extracted binary image from zip
                msg_detail = kernel.call_tool("get", id="wechat:msg:m2", context_messages=2)
                self.assertEqual([m["id"] for m in msg_detail["thread_context"]], ["wechat:msg:m1", "wechat:msg:m2", "wechat:msg:m3"])

                media_detail = kernel.call_tool("get", id="wechat:media:m2")
                blob_file = Path(media_detail["blob_path"])
                self.assertTrue(blob_file.is_file())
                self.assertEqual(blob_file.read_bytes(), jpeg_bytes)
            finally:
                kernel.close()

            # Subprocess CLI verification (list, search, get --raw, auth)
            env = dict(os.environ, BEAVERLIFE_HOME=str(home))
            proc_search = subprocess.run(
                [sys.executable, "-m", "beaverlife", "search", "hemoglobin", "--type", "Media"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            parsed_search = json.loads(proc_search.stdout)
            self.assertEqual(parsed_search["count"], 1)
            self.assertEqual(parsed_search["results"][0]["id"], "wechat:media:m2")

            proc_raw = subprocess.run(
                [sys.executable, "-m", "beaverlife", "get", "wechat:media:m2", "--raw"],
                capture_output=True,
                env=env,
                check=True,
            )
            self.assertEqual(proc_raw.stdout, jpeg_bytes)

            proc_auth = subprocess.run(
                [sys.executable, "-m", "beaverlife", "auth", "set", "immich", "api_key", "--stdin"],
                input=b"my_local_secret\n",
                capture_output=True,
                env=env,
                check=True,
            )
            self.assertTrue(json.loads(proc_auth.stdout.decode("utf-8"))["stored"])


if __name__ == "__main__":
    unittest.main()
