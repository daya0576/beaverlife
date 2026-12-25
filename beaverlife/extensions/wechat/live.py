"""Helpers for macOS Desktop WeChat 4.x inspection, WAL-safe WCDB4 decryption, and incremental sync."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
from typing import Any
import zipfile

try:
    from compression import zstd as _stdlib_zstd  # type: ignore[import-not-found]
except ImportError:
    _stdlib_zstd = None  # type: ignore[assignment]

from beaverlife.core.extension import IngestionError

SQLITE_PLAIN_HEADER = b"SQLite format 3\x00"
ZSTD_FRAME_MAGIC = b"\x28\xb5\x2f\xfd"
HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}([0-9a-fA-F]{32})?$")
RESERVED_XWECHAT_DIRS = frozenset({"all_users", "Backup", "old_backup", "WMPF"})

PAGE_SIZE = 4096
RESERVE = 80
IV_SIZE = 16
LOCK_BYTE_OFFSET = 0x40000000
LOCK_BYTE_PAGE = LOCK_BYTE_OFFSET // PAGE_SIZE + 1
ZERO_PAGE = bytes(PAGE_SIZE)

_CC_CRYPT: Any = None
if sys.platform == "darwin":
    try:
        _libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        _fn = _libc.CCCrypt
        _fn.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        _fn.restype = ctypes.c_int32
        _CC_CRYPT = _fn
    except Exception:
        _CC_CRYPT = None


def _aes256_cbc_decrypt(key: bytes, iv: bytes, ciphertext: bytes) -> bytes:
    if _CC_CRYPT is None:
        raise IngestionError("macOS CommonCrypto is unavailable for WCDB4 AES-256-CBC decryption")
    out = ctypes.create_string_buffer(len(ciphertext))
    moved = ctypes.c_size_t(0)
    # kCCDecrypt=1, kCCAlgorithmAES=0, options=0 (raw CBC without PKCS7 padding)
    rc = _CC_CRYPT(1, 0, 0, key, len(key), iv, ciphertext, len(ciphertext), out, len(ciphertext), ctypes.byref(moved))
    if rc != 0 or moved.value != len(ciphertext):
        raise IngestionError(f"CommonCrypto AES-256-CBC decrypt failed with status {rc}")
    return out.raw[: moved.value]


def _wal_checksum(data: bytes, byteorder: str, state: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    first, second = state
    for left, right in struct.iter_unpack(byteorder + "II", data):
        first = (first + left + second) & 0xFFFFFFFF
        second = (second + right + first) & 0xFFFFFFFF
    return first, second


def merge_wal_committed_pages(main: bytes, wal: bytes, page_size: int = PAGE_SIZE) -> bytes:
    """Overlay committed WAL frames onto encrypted main DB bytes before page decryption."""
    if not wal or len(wal) < 32 or len(main) < page_size or len(main) % page_size != 0:
        return main
    magic, version, size = struct.unpack(">III", wal[:12])
    if magic not in (0x377F0682, 0x377F0683) or version != 3007000 or size != page_size:
        return main
    byteorder = "<" if magic == 0x377F0682 else ">"
    state = _wal_checksum(wal[:24], byteorder)
    if state != struct.unpack(">II", wal[24:32]):
        return main

    generation = wal[16:24]
    pending: dict[int, bytes] = {}
    committed: dict[int, bytes] = {}
    committed_size: int | None = None
    main_pages = len(main) // page_size
    frame_size = page_size + 24

    for offset in range(32, len(wal) - frame_size + 1, frame_size):
        hdr = wal[offset : offset + 24]
        if hdr[8:16] != generation:
            break
        page_no, commit_sz = struct.unpack(">II", hdr[:8])
        if not (1 <= page_no <= 0xFFFFFFFE):
            break
        page = wal[offset + 24 : offset + frame_size]
        state = _wal_checksum(hdr[:8] + page, byteorder, state)
        if state != struct.unpack(">II", hdr[16:24]):
            break
        pending[page_no] = page
        if commit_sz:
            committed.update(pending)
            pending.clear()
            committed = {n: p for n, p in committed.items() if n <= commit_sz}
            committed_size = commit_sz
            main_pages = min(main_pages, commit_sz)

    if committed_size is None:
        return main

    out = bytearray()
    for num in range(1, committed_size + 1):
        page = committed.get(num)
        if page is None:
            if num > main_pages:
                if num == LOCK_BYTE_PAGE:
                    out.extend(ZERO_PAGE)
                    continue
                return main
            page = main[(num - 1) * page_size : num * page_size]
        out.extend(page)
    return bytes(out)


def try_decrypt_wcdb4_page1(page1: bytes, key_hex: str) -> bool:
    """Test whether a 64-hex AES-256 key decrypts page 1 of a WeChat 4.x SQLCipher DB."""
    if len(page1) < PAGE_SIZE or len(key_hex) < 64:
        return False
    try:
        key = bytes.fromhex(key_hex[:64])
        enc_start = 16
        enc_size = PAGE_SIZE - RESERVE - enc_start
        iv = page1[PAGE_SIZE - RESERVE : PAGE_SIZE - RESERVE + IV_SIZE]
        dec = _aes256_cbc_decrypt(key, iv, page1[enc_start : enc_start + enc_size])
        rebuilt = bytearray(PAGE_SIZE)
        rebuilt[:16] = SQLITE_PLAIN_HEADER
        rebuilt[16 : 16 + len(dec)] = dec
        page_sz = struct.unpack(">H", rebuilt[16:18])[0]
        return (
            page_sz in (PAGE_SIZE, 1)
            and rebuilt[18] in (1, 2)
            and rebuilt[19] in (1, 2)
            and rebuilt[20] == RESERVE
            and rebuilt[21] == 64
            and rebuilt[22] == 32
            and rebuilt[23] == 32
        )
    except Exception:
        return False


def decrypt_wcdb4_file(src_db: Path, key_hex: str, dst_db: Path) -> None:
    """Read encrypted main + committed WAL pages and decrypt into a standard SQLite file."""
    key = bytes.fromhex(key_hex[:64])
    main_bytes = src_db.read_bytes()
    wal_path = Path(f"{src_db}-wal")
    wal_bytes = wal_path.read_bytes() if wal_path.is_file() else b""
    merged = merge_wal_committed_pages(main_bytes, wal_bytes, PAGE_SIZE)

    total_pages = len(merged) // PAGE_SIZE
    if total_pages == 0:
        raise IngestionError(f"Encrypted database {src_db.name} has 0 full pages")

    result = bytearray(total_pages * PAGE_SIZE)
    for pn in range(total_pages):
        base = pn * PAGE_SIZE
        page = merged[base : base + PAGE_SIZE]
        if pn + 1 == LOCK_BYTE_PAGE and page == ZERO_PAGE:
            continue
        enc_start = 16 if pn == 0 else 0
        enc_size = PAGE_SIZE - RESERVE - enc_start
        iv = page[PAGE_SIZE - RESERVE : PAGE_SIZE - RESERVE + IV_SIZE]
        dec = _aes256_cbc_decrypt(key, iv, page[enc_start : enc_start + enc_size])
        if pn == 0:
            result[0:16] = SQLITE_PLAIN_HEADER
            result[16 : 16 + len(dec)] = dec
            result[16:18] = struct.pack(">H", PAGE_SIZE)
        else:
            result[base : base + len(dec)] = dec

    dst_db.parent.mkdir(parents=True, exist_ok=True)
    dst_db.write_bytes(result)


def parse_stored_db_keys(raw_cred: str) -> list[str]:
    """Parse either a single 64/96-char hex key or a JSON dict/list of hex keys."""
    text = (raw_cred or "").strip()
    if not text:
        raise IngestionError(
            "Missing db_key credential; store via 'beaverlife auth set wechat db_key' locally",
            sample={"has_db_key": False},
        )

    candidates: list[str] = []
    if text.startswith("{") or text.startswith("["):
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise IngestionError("db_key JSON could not be parsed", sample={"json_error": True}) from exc
        values = loaded.values() if isinstance(loaded, dict) else (loaded if isinstance(loaded, list) else [])
        for val in values:
            if isinstance(val, str):
                cleaned = val.strip().removeprefix("0x").removeprefix("0X")
                if HEX_KEY_RE.match(cleaned) and cleaned[:64].lower() not in candidates:
                    candidates.append(cleaned[:64].lower())
    else:
        cleaned = text.removeprefix("0x").removeprefix("0X")
        if HEX_KEY_RE.match(cleaned):
            candidates.append(cleaned[:64].lower())

    if not candidates:
        raise IngestionError(
            "db_key must be a 64/96-char hex string or a JSON map of database keys",
            sample={"has_db_key": True, "valid_key_count": 0},
        )
    return candidates


def default_macos_xwechat_root() -> Path:
    return (
        Path.home()
        / "Library"
        / "Containers"
        / "com.tencent.xinWeChat"
        / "Data"
        / "Documents"
        / "xwechat_files"
    )


def _is_wechat_process_running() -> bool:
    try:
        proc = subprocess.run(
            ["pgrep", "-x", "WeChat"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:
        return False


@dataclass(slots=True)
class DesktopClientInfo:
    wechat_root: str
    account_path: str
    message_dbs: int
    encrypted: bool
    latest_mtime: str
    process_running: bool


def inspect_desktop_wechat_client(wechat_dir: str | None = None) -> DesktopClientInfo:
    """Inspect macOS Desktop WeChat xwechat_files directory and message database shards."""
    root = Path(wechat_dir).expanduser().resolve() if wechat_dir else default_macos_xwechat_root()
    if not root.exists():
        raise IngestionError(
            f"Desktop WeChat data directory not found: {root}",
            sample={"root_exists": False},
        )

    candidates: list[tuple[float, Path, list[Path]]] = []
    if (root / "db_storage" / "message").is_dir():
        acct_dirs = [root]
    else:
        acct_dirs = [
            p
            for p in root.iterdir()
            if p.is_dir() and p.name not in RESERVED_XWECHAT_DIRS and not p.name.startswith(".")
        ]

    for acct in acct_dirs:
        msg_dir = acct / "db_storage" / "message"
        if not msg_dir.is_dir():
            continue
        dbs = sorted(
            p
            for p in msg_dir.glob("*.db")
            if p.name.startswith("message_") and not p.name.endswith(("_fts.db", "_resource.db"))
        )
        if not dbs:
            continue
        newest = max(
            max(
                p.stat().st_mtime,
                Path(f"{p}-wal").stat().st_mtime if Path(f"{p}-wal").is_file() else 0.0,
            )
            for p in dbs
        )
        candidates.append((newest, acct, dbs))

    if not candidates:
        raise IngestionError(
            f"No logged-in WeChat account with db_storage/message/message_*.db found under {root}",
            sample={"root_exists": True, "account_candidates": 0},
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    newest_ts, chosen_acct, chosen_dbs = candidates[0]
    primary_db = next((p for p in chosen_dbs if p.name == "message_0.db"), chosen_dbs[0])
    header = primary_db.read_bytes()[:16] if primary_db.stat().st_size >= 16 else b""
    encrypted = header != SQLITE_PLAIN_HEADER

    return DesktopClientInfo(
        wechat_root=str(root),
        account_path=str(chosen_acct),
        message_dbs=len(chosen_dbs),
        encrypted=encrypted,
        latest_mtime=datetime.fromtimestamp(newest_ts).isoformat(timespec="seconds"),
        process_running=_is_wechat_process_running(),
    )


def _decode_mac_cell(raw_val: Any) -> str:
    if raw_val is None:
        return ""
    if isinstance(raw_val, str):
        return raw_val
    data = bytes(raw_val)
    if not data:
        return ""
    if data.startswith(ZSTD_FRAME_MAGIC) and _stdlib_zstd is not None:
        try:
            data = _stdlib_zstd.decompress(data)
        except Exception:
            return ""
    return data.decode("utf-8", errors="replace")


def export_desktop_wechat_incremental_json(
    wechat_dir: str | None,
    candidate_keys: list[str],
    dest_json: Path,
    *,
    since_ts: int = 0,
) -> dict[str, Any]:
    """Decrypt or read local Desktop WeChat 4.x DBs + WAL and write incremental JSON package."""
    info = inspect_desktop_wechat_client(wechat_dir)
    db_storage = Path(info.account_path) / "db_storage"
    msg_dir = db_storage / "message"
    contact_src = db_storage / "contact" / "contact.db"

    msg_sources = sorted(
        p
        for p in msg_dir.glob("*.db")
        if (p.name.startswith("message_") or p.name.startswith("biz_message_"))
        and not p.name.endswith(("_fts.db", "_resource.db"))
    )

    with tempfile.TemporaryDirectory(dir=dest_json.parent, prefix=".wx_dec_") as tmp_str:
        tmp_dir = Path(tmp_str)
        os.chmod(tmp_dir, 0o700)

        def prepare_db(src_path: Path) -> Path | None:
            if not src_path.is_file() or src_path.stat().st_size < PAGE_SIZE:
                return None
            head = src_path.read_bytes()[: PAGE_SIZE]
            if head[:16] == SQLITE_PLAIN_HEADER:
                return src_path
            for k_hex in candidate_keys:
                if try_decrypt_wcdb4_page1(head, k_hex):
                    out_p = tmp_dir / src_path.name
                    decrypt_wcdb4_file(src_path, k_hex, out_p)
                    return out_p
            return None

        contacts_out: list[dict[str, Any]] = []
        md5_to_wxid: dict[str, str] = {}
        dec_contact = prepare_db(contact_src) if contact_src.is_file() else None
        if dec_contact is not None:
            cconn = sqlite3.connect(dec_contact)
            cconn.row_factory = sqlite3.Row
            try:
                tables = {str(r[0]) for r in cconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "contact" in tables:
                    cols = {str(r[1]) for r in cconn.execute("PRAGMA table_info(contact)")}
                    ucol = "username" if "username" in cols else ("userName" if "userName" in cols else None)
                    if ucol:
                        select_cols = [c for c in (ucol, "nick_name", "remark", "alias") if c in cols]
                        for r in cconn.execute(f"SELECT {', '.join(select_cols)} FROM contact"):
                            wxid = str(r[ucol] or "").strip()
                            if not wxid:
                                continue
                            nick = str(r["nick_name"] or "").strip() if "nick_name" in r.keys() else ""
                            rem = str(r["remark"] or "").strip() if "remark" in r.keys() else ""
                            ali = str(r["alias"] or "").strip() if "alias" in r.keys() else ""
                            disp = rem or nick or ali or wxid
                            aliases = [x for x in (nick, rem, ali) if x and x != disp]
                            kind = "group" if (wxid.endswith("@chatroom") or wxid.endswith("@im.chatroom")) else "person"
                            contacts_out.append(
                                {
                                    "wxid": wxid,
                                    "name": disp,
                                    "aliases": list(dict.fromkeys(aliases)),
                                    "kind": kind,
                                }
                            )
                            md5_to_wxid[hashlib.md5(wxid.encode("utf-8")).hexdigest().lower()] = wxid
            finally:
                cconn.close()

        decrypted_msg_dbs: list[Path] = []
        for msrc in msg_sources:
            dec = prepare_db(msrc)
            if dec is not None:
                decrypted_msg_dbs.append(dec)

        if not decrypted_msg_dbs:
            raise IngestionError(
                "None of the Desktop WeChat message_*.db shards matched the stored db_key",
                sample={"message_db_shards": len(msg_sources), "matched_shards": 0},
            )

        from beaverlife.extensions.wechat.to_l1 import _format_ios_structured_body

        messages_out: list[dict[str, Any]] = []
        acct_tag = hashlib.sha256(info.account_path.encode("utf-8")).hexdigest()[:8]

        for mdb in decrypted_msg_dbs:
            mconn = sqlite3.connect(mdb)
            mconn.text_factory = bytes
            mconn.row_factory = sqlite3.Row
            try:
                all_tables = {
                    (r[0].decode("utf-8", errors="replace") if isinstance(r[0], bytes) else str(r[0]))
                    for r in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                id_to_uname: dict[int, str] = {}
                if "Name2Id" in all_tables:
                    ncols = {
                        (r[1].decode("utf-8") if isinstance(r[1], bytes) else str(r[1]))
                        for r in mconn.execute("PRAGMA table_info(Name2Id)")
                    }
                    u_f = "user_name" if "user_name" in ncols else ("UsrName" if "UsrName" in ncols else None)
                    if u_f:
                        for rowid_val, uname_val in mconn.execute(f"SELECT rowid, {u_f} FROM Name2Id"):
                            u_str = uname_val.decode("utf-8", errors="replace") if isinstance(uname_val, bytes) else str(uname_val or "")
                            if u_str:
                                id_to_uname[int(rowid_val)] = u_str

                msg_tables = sorted(t for t in all_tables if t.startswith("Msg_"))
                for tbl in msg_tables:
                    chat_md5 = tbl.removeprefix("Msg_").lower()
                    peer_wxid = md5_to_wxid.get(chat_md5, f"chat_{chat_md5}")
                    is_group = peer_wxid.endswith("@chatroom") or peer_wxid.endswith("@im.chatroom")
                    qtbl = '"' + tbl.replace('"', '""') + '"'
                    tcols = {
                        (r[1].decode("utf-8") if isinstance(r[1], bytes) else str(r[1]))
                        for r in mconn.execute(f"PRAGMA table_info({qtbl})")
                    }
                    if "create_time" not in tcols:
                        continue
                    sel = [
                        c
                        for c in (
                            "local_id",
                            "server_id",
                            "local_type",
                            "create_time",
                            "real_sender_id",
                            "message_content",
                            "compress_content",
                        )
                        if c in tcols
                    ]
                    where = f" WHERE create_time >= {int(since_ts)}" if since_ts > 0 else ""
                    for row in mconn.execute(f"SELECT {', '.join(sel)} FROM {qtbl}{where}"):
                        rkeys = row.keys()
                        ct = int(row["create_time"] or 0)
                        if ct <= 0:
                            continue
                        iso_time = datetime.fromtimestamp(ct, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                        local_id = int(row["local_id"] or 0) if "local_id" in rkeys else 0
                        svr_id = int(row["server_id"] or 0) if "server_id" in rkeys else 0
                        raw_type = int(row["local_type"] or 1) if "local_type" in rkeys else 1
                        msg_type = raw_type & 0xFFFFFFFF

                        raw_body = row["compress_content"] if ("compress_content" in rkeys and row["compress_content"]) else (row["message_content"] if "message_content" in rkeys else b"")
                        body = _decode_mac_cell(raw_body)

                        sender_num = int(row["real_sender_id"] or 0) if "real_sender_id" in rkeys else 0
                        sender_wxid = id_to_uname.get(sender_num, "")
                        if is_group and msg_type not in (10000, 10002) and ":\n" in body:
                            maybe_s, rest = body.split(":\n", 1)
                            maybe_s = maybe_s.strip()
                            if maybe_s and " " not in maybe_s and len(maybe_s) <= 64:
                                if not sender_wxid:
                                    sender_wxid = maybe_s
                                body = rest

                        if not sender_wxid:
                            sender_wxid = peer_wxid

                        body, struct_meta = _format_ios_structured_body(msg_type, body)
                        msg_uid = (
                            f"svr_{svr_id}"
                            if svr_id != 0
                            else f"{acct_tag}_{chat_md5[:12]}_{local_id}"
                        )
                        messages_out.append(
                            {
                                "id": msg_uid,
                                "time": iso_time,
                                "thread": peer_wxid,
                                "sender": sender_wxid,
                                "recipients": [peer_wxid],
                                "body": body,
                                "msg_type": msg_type,
                                "db_file": mdb.name,
                                **struct_meta,
                            }
                        )
            finally:
                mconn.close()

    payload = {"contacts": contacts_out, "messages": messages_out}
    dest_json.parent.mkdir(parents=True, exist_ok=True)
    dest_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {
        "decrypted_dbs": len(decrypted_msg_dbs),
        "contacts": len(contacts_out),
        "messages": len(messages_out),
    }


def validate_live_sync_package(sync_path: str | Path) -> dict[str, Any]:
    """Validate an incremental WeChat live sync package (.zip, .json, or .jsonl)."""
    from beaverlife.extensions.wechat.to_l0 import validate_wechat_zip

    path = Path(sync_path).expanduser().resolve()
    if not path.is_file():
        raise IngestionError(
            f"Incremental sync file not found: {path}",
            sample={"file_exists": False},
        )

    if zipfile.is_zipfile(path):
        meta = validate_wechat_zip(path)
        meta["sync_format"] = "zip"
        return meta

    suffix = path.suffix.lower()
    if suffix not in {".json", ".jsonl"}:
        raise IngestionError(
            f"Unsupported live sync package format {path.suffix!r}; expected .zip, .json, or .jsonl",
            sample={"suffix": path.suffix},
        )

    try:
        text = path.read_text("utf-8")
    except UnicodeDecodeError as exc:
        raise IngestionError(
            f"{path.name} is not valid UTF-8",
            sample={"encoding_error": True},
        ) from exc

    records: list[Any] = []
    try:
        if suffix == ".jsonl":
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
        else:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("messages"), list):
                records = parsed["messages"]
            elif isinstance(parsed, list):
                records = parsed
            else:
                raise IngestionError(
                    "JSON sync package must be a list or an object with a 'messages' list",
                    sample={"top_level_type": type(parsed).__name__},
                )
    except json.JSONDecodeError as exc:
        raise IngestionError(
            f"Invalid JSON in {path.name}: line {exc.lineno}",
            sample={"line": exc.lineno},
        ) from exc

    times: list[str] = []
    for idx, rec in enumerate(records[:10]):
        if not isinstance(rec, dict):
            raise IngestionError(
                f"Message entry #{idx} must be a JSON object",
                sample={"entry_index": idx, "entry_type": type(rec).__name__},
            )
        has_id = bool(rec.get("id") or rec.get("msg_id"))
        msg_time = str(rec.get("time") or rec.get("timestamp") or "").strip()
        if not (has_id and msg_time):
            raise IngestionError(
                "Message entry is missing required 'id' (or 'msg_id') and 'time' (or 'timestamp') fields",
                sample={"entry_index": idx, "present_keys": sorted(str(k) for k in rec.keys())[:12]},
            )
    for rec in records:
        if isinstance(rec, dict):
            t = str(rec.get("time") or rec.get("timestamp") or "").strip()
            if t:
                times.append(t)

    meta_out: dict[str, Any] = {
        "archive_kind": "json_sync",
        "sync_format": suffix.lstrip("."),
        "entry_count": len(records),
    }
    if times:
        meta_out["covered_from"] = min(times)
        meta_out["covered_until"] = max(times)
    return meta_out
