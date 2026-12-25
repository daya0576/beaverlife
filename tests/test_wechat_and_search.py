"""End-to-end tests for WeChat iPhone backup state machine, overlapping zip imports, FTS5 search, and CLI."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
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

from beaverlife.core.activity import ActivityCache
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
                self.assertEqual(st_ready["progress"], "2/5")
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

            # Subprocess CLI verification (welcome, list, search, get --raw, auth)
            env = dict(os.environ, BEAVERLIFE_HOME=str(home))
            proc_welcome = subprocess.run(
                [sys.executable, "-m", "beaverlife"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            self.assertIn("Agent Rules:", proc_welcome.stdout)
            self.assertIn("Self-Evolution (ADR-0007)", proc_welcome.stdout)

            proc_welcome_json = subprocess.run(
                [sys.executable, "-m", "beaverlife", "welcome", "--json"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            welcome_data = json.loads(proc_welcome_json.stdout)
            self.assertEqual(welcome_data["totals"]["l0_archives"], 2)
            self.assertEqual(len(welcome_data["agent_rules"]), 3)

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

    def test_direct_ios_backup_export_and_sqlite_parse(self) -> None:
        try:
            from compression import zstd as std_zstd  # type: ignore[import-not-found]
        except ImportError:
            std_zstd = None  # type: ignore[assignment]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            backup_parent = root / "MobileSync" / "Backup"

            # Create one finalized backup AND one newer stale 'uploading' snapshot
            valid_dir = _create_fake_ios_backup(backup_parent, encrypted=False, finished=True, with_wechat=False)
            stale_dir = backup_parent / "00008020-staleuploading"
            stale_dir.mkdir(parents=True)
            with (stale_dir / "Status.plist").open("wb") as f:
                plistlib.dump({"SnapshotState": "uploading"}, f)

            acct_hash = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4"
            bob_wxid = "wxid_bob123"
            bob_md5 = hashlib.md5(bob_wxid.encode("utf-8")).hexdigest()

            # Build real WCDB_Contact.sqlite and message_1.sqlite inside <valid_dir>/<fid[:2]>/<fid>
            fid_contact = "c0" + "1" * 38
            fid_msg = "d0" + "2" * 38
            contact_file = valid_dir / fid_contact[:2] / fid_contact
            msg_file = valid_dir / fid_msg[:2] / fid_msg
            contact_file.parent.mkdir(parents=True, exist_ok=True)
            msg_file.parent.mkdir(parents=True, exist_ok=True)

            c_conn = sqlite3.connect(contact_file)
            try:
                with c_conn:
                    c_conn.execute("CREATE TABLE Friend (userName TEXT, dbContactRemark BLOB, type INTEGER)")
                    # Protobuf: field 1 = "Bob", field 3 = "Doctor Bob"
                    proto = b"\x0a\x03Bob\x1a\x0aDoctor Bob"
                    c_conn.execute("INSERT INTO Friend VALUES (?, ?, 1)", (bob_wxid, proto))
            finally:
                c_conn.close()

            m_conn = sqlite3.connect(msg_file)
            try:
                with m_conn:
                    m_conn.execute(
                        f"CREATE TABLE Chat_{bob_md5} ("
                        "MesLocalID INTEGER PRIMARY KEY, MesSvrID INTEGER, "
                        "CreateTime INTEGER, Message BLOB, Type INTEGER, Des INTEGER)"
                    )
                    m_conn.execute(
                        f"INSERT INTO Chat_{bob_md5} VALUES (?, ?, ?, ?, ?, ?)",
                        (1, 90001, 1766000000, "Plain text cholesterol report ready", 1, 1),
                    )
                    compressed_payload: bytes | str = (
                        std_zstd.compress(b"Zstd compressed MRI scan clear")
                        if std_zstd is not None
                        else "Fallback MRI scan clear"
                    )
                    m_conn.execute(
                        f"INSERT INTO Chat_{bob_md5} VALUES (?, ?, ?, ?, ?, ?)",
                        (2, 90002, 1766000600, compressed_payload, 1, 0),
                    )
                    m_conn.execute(
                        f"INSERT INTO Chat_{bob_md5} VALUES (?, ?, ?, ?, ?, ?)",
                        (3, 90003, 1766000700, "", 34, 1),
                    )
            finally:
                m_conn.close()

            man_conn = sqlite3.connect(valid_dir / "Manifest.db")
            try:
                with man_conn:
                    man_conn.execute("DROP TABLE IF EXISTS Files")
                    man_conn.execute("CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER)")
                    man_conn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_contact, f"Documents/{acct_hash}/DB/WCDB_Contact.sqlite"),
                    )
                    man_conn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_msg, f"Documents/{acct_hash}/DB/message_1.sqlite"),
                    )
                    fid_audio = "e0" + "3" * 38
                    audio_file = valid_dir / fid_audio[:2] / fid_audio
                    audio_file.parent.mkdir()
                    audio_file.write_bytes(b"\x02#!SILK_V3 sample")
                    man_conn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_audio, f"Documents/{acct_hash}/Audio/{bob_md5}/3.aud"),
                    )
            finally:
                man_conn.close()

            kernel = Kernel(home)
            try:
                register_builtin_extensions(kernel)
                # Step 1: check_backup skips stale uploading dir and picks finalized backup
                st1 = kernel.act("wechat", "check_backup", {"backup_dir": str(backup_parent)})
                self.assertEqual(st1["state"], "await_zip_export")
                self.assertEqual(st1["data"]["message_dbs"], 1)

                # Step 2: export_backup_zip packs SQLite DBs -> L0 -> L1 -> View:search
                st2 = kernel.act("wechat", "export_backup_zip", {"include_media": "true"})
                self.assertEqual(st2["category"], "idle")
                self.assertEqual(st2["state"], "done")

                voice = kernel.call_tool("get", id="wechat:msg:svr_90003")
                audio = kernel.call_tool("get", id=voice["attachment_refs"][0], include_binary=True)
                self.assertEqual(audio["mime_type"], "audio/silk")
                self.assertEqual(audio["binary"], audio_file.read_bytes())

                # Search by remark ("Doctor Bob") and zstd-decompressed text ("MRI")
                hits = kernel.call_tool("search", query="cholesterol", entity="Doctor Bob")
                self.assertEqual([h["id"] for h in hits], ["wechat:msg:svr_90001"])

                hits_zstd = kernel.call_tool("search", query="MRI")
                self.assertEqual([h["id"] for h in hits_zstd], ["wechat:msg:svr_90002"])
            finally:
                kernel.close()

    def test_skip_to_import_manifest_zip_and_wechat_live_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"

            # Build an ios_manifest_zip (Manifest.db + <fid[:2]>/<fid> + summary.json)
            acct_hash = "bb3ca14782fecd78215ce06534d53287"
            carol_wxid = "25984981111111111@openim"
            carol_md5 = hashlib.md5(carol_wxid.encode("utf-8")).hexdigest()
            fid_contact = "aa" + "1" * 38
            fid_msg = "bb" + "2" * 38
            fid_img = "cc" + "3" * 38
            jpeg = b"\xff\xd8\xff\xe0preview"
            assets = [
                (f"Img/{carol_md5}/2.pic_thum", jpeg),
                (f"Img/{carol_md5}/2.pic", b"wxgfimage"),
                (f"Video/{carol_md5}/3.video_thum", jpeg),
                (f"Video/{carol_md5}/3.mp4", b""),
                (f"Video/{carol_md5}/4.mp4", b"\0\0\0\x1cftypisom"),
                (f"Img/{carol_md5}/5.pic_hd", None),
                (f"Img/{'0' * 32}/5.pic", jpeg),
                (f"Img/{carol_md5}/1.pic", jpeg),
            ]

            man_db = root / "Manifest.db"
            mconn = sqlite3.connect(man_db)
            try:
                with mconn:
                    mconn.execute("CREATE TABLE Files (fileID TEXT, domain TEXT, relativePath TEXT, flags INTEGER)")
                    mconn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_contact, f"Documents/{acct_hash}/DB/WCDB_Contact.sqlite"),
                    )
                    mconn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_msg, f"Documents/{acct_hash}/DB/MM.sqlite"),
                    )
                    mconn.execute(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        (fid_img, f"Documents/{acct_hash}/Img/scan.png"),
                    )
                    mconn.executemany(
                        "INSERT INTO Files VALUES (?, 'AppDomain-com.tencent.xin', ?, 1)",
                        [(f"{i:040x}", f"Documents/{acct_hash}/{path}") for i, (path, _) in enumerate(assets)],
                    )
            finally:
                mconn.close()

            contact_db = root / "WCDB_Contact.sqlite"
            cconn = sqlite3.connect(contact_db)
            try:
                with cconn:
                    cconn.execute("CREATE TABLE OpenIMContact (userName TEXT, dbContactRemark BLOB)")
                    cconn.execute(
                        "INSERT INTO OpenIMContact VALUES (?, ?)",
                        (carol_wxid, b"\x0a\x05Carol\x1a\x0aCarol Work"),
                    )
            finally:
                cconn.close()

            mm_db = root / "MM.sqlite"
            sconn = sqlite3.connect(mm_db)
            try:
                with sconn:
                    sconn.execute(
                        f"CREATE TABLE Chat_{carol_md5} ("
                        "MesLocalID INTEGER PRIMARY KEY, MesSvrID INTEGER, "
                        "CreateTime INTEGER, Message BLOB, Type INTEGER, Des INTEGER)"
                    )
                    app_xml = (
                        "<msg><appmsg><type>57</type><title>Approved architecture doc</title>"
                        "<refermsg><displayname>Carol</displayname><content>ADR-0004 review</content></refermsg>"
                        "</appmsg></msg>"
                    )
                    sconn.execute(
                        f"INSERT INTO Chat_{carol_md5} VALUES (?, ?, ?, ?, ?, ?)",
                        (1, 77001, 1766500000, app_xml, 49, 0),
                    )
                    sconn.executemany(
                        f"INSERT INTO Chat_{carol_md5} VALUES (?, ?, 1766500001, '', ?, 1)",
                        [(2, 77002, 3), (3, 77003, 43), (4, 77004, 43), (5, 77005, 3)],
                    )
            finally:
                sconn.close()

            manifest_zip = root / "WeChat.zip"
            png_bytes = b"\x89PNG\r\n\x1a\nSCAN_PNG"
            with zipfile.ZipFile(manifest_zip, "w") as zf:
                zf.write(man_db, arcname="Manifest.db")
                zf.writestr(
                    "summary.json",
                    json.dumps({"rows": 1, "range": ["2025-12-23T00:00:00+08:00", "2025-12-24T00:00:00+08:00"]}),
                )
                zf.write(contact_db, arcname=f"{fid_contact[:2]}/{fid_contact}")
                zf.write(mm_db, arcname=f"{fid_msg[:2]}/{fid_msg}")
                zf.writestr(f"{fid_img[:2]}/{fid_img}", png_bytes)
                for i, (_, content) in enumerate(assets):
                    if content is not None:
                        zf.writestr(f"00/{i:040x}", content)

            # Build fake desktop xwechat_files for wechat-live
            xwechat = root / "xwechat_files" / "acct_01" / "db_storage" / "message"
            xwechat.mkdir(parents=True)
            (xwechat / "message_0.db").write_bytes(b"\x3a\x5d\x65\x69ENCRYPTED_HEADER_BYTES_123456")

            live_jsonl = root / "live_inc.jsonl"
            live_jsonl.write_text(
                json.dumps(
                    {
                        "id": "live_1",
                        "time": "2026-12-25T12:00:00Z",
                        "thread": "wxid_dave",
                        "sender": "wxid_dave",
                        "sender_name": "Dave",
                        "body": "Incremental live desktop sync working",
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            kernel = Kernel(home)
            try:
                register_builtin_extensions(kernel)

                # Unified WeChat pipeline (wechat-1): History Archive (steps 1-3) -> Live Sync (steps 4-5)
                p_wx = kernel.start_pipeline("wechat")
                self.assertEqual(p_wx["pipeline_id"], "wechat-1")
                self.assertEqual(p_wx["title"], "WeChat")

                jumped = kernel.act("wechat-1", "skip_to_import", {"zip_path": str(manifest_zip)})
                self.assertEqual(jumped["state"], "await_import")
                self.assertEqual(jumped["progress"], "3/5")
                self.assertEqual(
                    [s["status"] for s in jumped["steps"]],
                    ["done", "done", "waiting", "pending", "pending"],
                )

                done_hist = kernel.act("wechat-1", "import_zip")
                self.assertEqual(done_hist["state"], "done")
                self.assertEqual(
                    [s["status"] for s in done_hist["steps"]],
                    ["done", "done", "done", "pending", "pending"],
                )

                # Search OpenIM contact + quoted XML message
                hits = kernel.call_tool("search", query="ADR-0004", entity="Carol Work")
                self.assertEqual([h["id"] for h in hits], ["wechat:msg:svr_77001"])

                hits = kernel.call_tool("search", source="wechat", type="Media", entity="Carol Work")
                self.assertEqual(len(hits), 3)
                for num, mime, content, preview in [
                    (2, "image/x-wxgf", b"wxgfimage", False),
                    (3, "image/jpeg", jpeg, True),
                    (4, "video/mp4", b"\0\0\0\x1cftypisom", False),
                ]:
                    msg = kernel.call_tool("get", id=f"wechat:msg:svr_7700{num}")
                    self.assertEqual(msg["attachment_refs"], [f"wechat:media:svr_7700{num}"])
                    media = kernel.call_tool("get", id=msg["attachment_refs"][0], include_binary=True)
                    self.assertEqual(media["mime_type"], mime)
                    self.assertEqual(media["binary"], content)
                    self.assertEqual(media["metadata"]["thumbnail_only"], preview)
                    self.assertEqual(media["metadata"]["message_id"], msg["id"])
                for num in (1, 5):
                    msg = kernel.call_tool("get", id=f"wechat:msg:svr_7700{num}")
                    self.assertEqual(msg["attachment_refs"], [])

                # Resolve binary inside ios_manifest_zip by logical relativePath
                l0_ref = kernel.store.list_l0("wechat")[0].ref
                raw_img, img_mime = kernel.resolve_blob(f"{l0_ref}#Documents/{acct_hash}/Img/scan.png")
                self.assertEqual(raw_img, png_bytes)
                self.assertEqual(img_mime, "image/png")

                # Continue same wechat-1 pipeline into step 4 (Database Key) -> step 5 (Live Sync)
                live_s1 = kernel.act("wechat-1", "check_client", {"wechat_dir": str(root / "xwechat_files")})
                self.assertEqual(live_s1["state"], "await_db_key")
                self.assertEqual(live_s1["progress"], "4/5")
                history, live = kernel.list_pipelines("wechat", include_connections=True)[0]["connections"]
                self.assertEqual([s["status"] for s in history["steps"]], ["done", "done"])
                self.assertEqual([s["label"] for s in live["steps"] if s["status"] == "waiting"], ["Database key"])
                self.assertEqual(live["l0_count"], 0)
                self.assertNotIn("flow", live)
                self.assertEqual(history["flow"]["count"], 1)
                self.assertEqual(live_s1["archives"], {
                    "ios_manifest_zip": {"count": 1, "bytes": manifest_zip.stat().st_size, "processed": 1},
                })
                self.assertEqual(
                    [s["status"] for s in live_s1["steps"]],
                    ["done", "done", "done", "waiting", "pending"],
                )

                kernel.credentials.set("wechat", "db_key", "a" * 64)
                live_s2 = kernel.act("wechat-1", "verify_key")
                self.assertEqual(live_s2["state"], "await_sync")
                self.assertEqual(live_s2["progress"], "5/5")

                live_done = kernel.act("wechat-1", "import_sync", {"sync_path": str(live_jsonl)})
                self.assertEqual(live_done["state"], "live_done")
                self.assertEqual(live_done["category"], "idle")
                self.assertEqual(
                    [s["status"] for s in live_done["steps"]],
                    ["done", "done", "done", "done", "done"],
                )
                self.assertEqual(len(live_done["l0_refs"]), 2)
                self.assertEqual(live_done["archives"], {
                    **live_s1["archives"],
                    "json_sync": {"count": 1, "bytes": live_jsonl.stat().st_size, "processed": 1},
                })

                history, live = kernel.list_pipelines("wechat", include_connections=True)[0]["connections"]
                self.assertIn("Media", history["flow"]["l1_by_type"])
                self.assertNotIn("Media", live["flow"]["l1_by_type"])
                self.assertIn("Message", live["flow"]["l1_by_type"])

                live_day = datetime.fromisoformat("2026-12-25T12:00:00Z").astimezone().date().isoformat()
                daily = kernel.connection_activity(live_day)
                self.assertEqual([(r["platform"], r["counts"]) for r in daily], [
                    ("iOS", {}), ("macOS", {"Message": 1}),
                ])
                backup_day = datetime.fromtimestamp(1766500000).date().isoformat()
                ios, desktop = kernel.connection_activity(backup_day)
                self.assertIn("Message", ios["counts"])
                self.assertEqual(desktop["counts"], {})

                cache = ActivityCache()
                for platform, card in (("iOS", history), ("macOS", live)):
                    scope = kernel.connection_scope("wechat-1", platform)
                    stats = cache.statistics(kernel.home, scope=scope)
                    self.assertEqual(stats.totals["wechat"], card["flow"]["l1_by_type"])
                    self.assertEqual(stats.daily["wechat"]["Message"].get(live_day, 0), int(platform == "macOS"))

                # A second account can still open an independent wechat-2 pipeline (1:N)
                p_wx2 = kernel.start_pipeline("wechat", {"label": "WeChat · Account 2"})
                self.assertEqual(p_wx2["pipeline_id"], "wechat-2")
                self.assertEqual(p_wx2["title"], "WeChat · Account 2")

                # Both historical and live messages live under unified 'wechat' source
                live_hits = kernel.call_tool("search", query="Incremental live desktop", source="wechat")
                self.assertEqual([h["id"] for h in live_hits], ["wechat:msg:live_1"])
                hist_still_there = kernel.call_tool("search", query="ADR-0004", source="wechat")
                self.assertEqual([h["id"] for h in hist_still_there], ["wechat:msg:svr_77001"])
            finally:
                kernel.close()


if __name__ == "__main__":
    unittest.main()
