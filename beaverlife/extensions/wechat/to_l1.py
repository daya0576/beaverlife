"""L0:wechat -> L1 normalizer converting WeChat JSON or native iOS SQLite archives into primitives."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import tempfile
from typing import Any
from urllib.parse import quote
import zipfile

try:
    from compression import zstd as _stdlib_zstd  # type: ignore[import-not-found]
except ImportError:
    _stdlib_zstd = None  # type: ignore[assignment]

from beaverlife.core.extension import IngestionError, TransformContext, TransformExtension
from beaverlife.core.models import Document, Entity, L0Record, Media, Message, Primitive
from beaverlife.extensions.wechat.to_l0 import (
    IOS_BACKUP_MANIFEST_DB,
    IOS_WECHAT_MANIFEST,
    JSON_MANIFESTS,
    find_zip_member,
)

ZSTD_FRAME_MAGIC = b"\x28\xb5\x2f\xfd"
_XML_TAG_CACHE: dict[str, re.Pattern[str]] = {}
_ATTR_POI_RE = re.compile(r'\bpoiname="([^"]*)"')
_ATTR_LABEL_RE = re.compile(r'\blabel="([^"]*)"')
_REFER_BLOCK_RE = re.compile(r"<refermsg>(.*?)</refermsg>", re.S)
_SYS_TAG_RE = re.compile(r"<[^>]+>")


def _xml_tag(xml_text: str, tag: str) -> str:
    rx = _XML_TAG_CACHE.get(tag)
    if rx is None:
        rx = re.compile(rf"<{tag}>(?:<!\[CDATA\[(.*?)\]\]>|(.*?))</{tag}>", re.S)
        _XML_TAG_CACHE[tag] = rx
    match = rx.search(xml_text)
    if match is None:
        return ""
    raw = match.group(1) if match.group(1) is not None else (match.group(2) or "")
    return html.unescape(raw).strip()


def _format_ios_structured_body(msg_type: int, body: str) -> tuple[str, dict[str, Any]]:
    """Extract searchable plain text and structured metadata from rich iOS WeChat XML payloads."""
    if not body:
        return "", {}
    if msg_type == 1:
        return body, {}
    if msg_type == 49 and "<" in body:
        rm = _REFER_BLOCK_RE.search(body)
        outer_xml = _REFER_BLOCK_RE.sub("", body) if rm is not None else body
        sub_str = _xml_tag(outer_xml, "type")
        extra: dict[str, Any] = {}
        if sub_str.isdigit():
            extra["appmsg_type"] = int(sub_str)
        title = _xml_tag(outer_xml, "title")
        des = _xml_tag(outer_xml, "des")
        url = _xml_tag(outer_xml, "url")
        src_name = _xml_tag(outer_xml, "sourcedisplayname")
        if url:
            extra["url"] = url
        if extra.get("appmsg_type") == 57 and rm is not None:
            rxml = rm.group(1)
            rname = _xml_tag(rxml, "displayname")
            rcontent = _xml_tag(rxml, "content")
            if rcontent.startswith("<") and "<title>" in rcontent:
                rcontent = _xml_tag(rcontent, "title") or rcontent
            quote_str = f"{rname}: {rcontent}".strip(": ")
            if quote_str:
                extra["quote"] = quote_str
                combined = f"{title}\n> {quote_str}" if title else f"> {quote_str}"
                return combined, extra
        parts = [p for p in (title, des, src_name) if p]
        if parts:
            dedup_parts = list(dict.fromkeys(parts))
            return " | ".join(dedup_parts), extra
        return body, extra
    if msg_type == 48 and "<" in body:
        poi_m = _ATTR_POI_RE.search(body)
        lbl_m = _ATTR_LABEL_RE.search(body)
        poi = html.unescape(poi_m.group(1)).strip() if poi_m else ""
        lbl = html.unescape(lbl_m.group(1)).strip() if lbl_m else ""
        loc = " ".join(x for x in (poi, lbl) if x)
        return (f"[Location] {loc}".strip() if loc else "[Location]"), {}
    if msg_type in (10000, 10002) and "<" in body:
        cleaned = html.unescape(_SYS_TAG_RE.sub("", body)).strip()
        return cleaned, {}
    return body, {}


def _parse_proto_strings(blob: bytes) -> dict[int, str]:
    """Decode UTF-8 string fields from WCDB_Contact.sqlite dbContactRemark protobuf bytes."""
    out: dict[int, str] = {}
    i, n = 0, len(blob)

    def read_varint(pos: int) -> tuple[int, int]:
        val, shift = 0, 0
        while pos < n:
            b = blob[pos]
            pos += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val, pos
            shift += 7
            if shift > 63:
                raise ValueError("varint overflow")
        raise ValueError("unexpected eof")

    try:
        while i < n:
            tag, i = read_varint(i)
            field_no, wire = tag >> 3, tag & 0x7
            if wire == 0:
                _, i = read_varint(i)
            elif wire == 1:
                i += 8
            elif wire == 2:
                ln, i = read_varint(i)
                if ln < 0 or i + ln > n:
                    break
                chunk = blob[i : i + ln]
                i += ln
                try:
                    decoded = chunk.decode("utf-8").strip()
                    if decoded and field_no not in out:
                        out[field_no] = decoded
                except UnicodeDecodeError:
                    pass
            elif wire == 5:
                i += 4
            else:
                break
    except ValueError:
        pass
    return out


def _decode_ios_message_cell(raw_val: Any) -> tuple[str, dict[str, Any]]:
    """Decode iOS WeChat Message column (plain UTF-8 text or zstd/WCDB compressed blob)."""
    if raw_val is None:
        return "", {}
    if isinstance(raw_val, str):
        return raw_val, {}
    if isinstance(raw_val, (bytes, bytearray, memoryview)):
        data = bytes(raw_val)
        if not data:
            return "", {}
        if data.startswith(ZSTD_FRAME_MAGIC):
            if _stdlib_zstd is not None:
                try:
                    decompressed = _stdlib_zstd.decompress(data)
                    return decompressed.decode("utf-8", errors="replace"), {"compression": "zstd"}
                except Exception:
                    return "", {"compression": "wcdb_zstd_dict", "unread_blob": True, "blob_bytes": len(data)}
            return "", {"compression": "zstd_unavailable", "unread_blob": True, "blob_bytes": len(data)}
        try:
            return data.decode("utf-8"), {}
        except UnicodeDecodeError:
            return "", {"binary_message_blob": True, "blob_bytes": len(data)}
    return str(raw_val), {}


def _iter_manifest_records(zf: zipfile.ZipFile, member: str) -> list[dict[str, Any]]:
    text = zf.read(member).decode("utf-8")
    if member.endswith(".jsonl"):
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        parsed = json.loads(text)
        items = parsed["messages"] if isinstance(parsed, dict) and "messages" in parsed else parsed
    if not isinstance(items, list):
        raise IngestionError(
            "WeChat manifest did not decode to a list of records",
            sample={"decoded_type": type(items).__name__},
        )
    return items


# Prefer full assets to previews. One chat message contributes at most one Media.
_IOS_MEDIA = {
    3: ("Image", "Img", (".pic_hd", ".pic_mid", ".pic", ".pic_thum")),
    34: ("Voice", "Audio", (".aud",)),
    43: ("Video", "Video", (".mp4", "_raw.mp4", ".video_thum")),
}


def _ios_media_mime(header: bytes) -> str:
    # iOS picture extensions describe a rendition, not the file encoding.
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"wxgf"):
        return "image/x-wxgf"
    if header.startswith(b"GIF8"):
        return "image/gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    if header[4:8] == b"ftyp":
        return "image/heic" if header[8:12] in (b"heic", b"heix", b"mif1") else "video/mp4"
    if header.startswith((b"\x02#!SILK", b"#!SILK")):
        return "audio/silk"
    if header.startswith(b"#!OPUS"):
        return "audio/x-wechat-opus"
    if header.startswith(b"#!AMR"):
        return "audio/amr"
    return "application/octet-stream"


class _IOSMedia:
    def __init__(self, zf: zipfile.ZipFile) -> None:
        self.zf = zf
        self.members: dict[str, str] = {}

    def add(self, relative_path: str, member: str) -> None:
        if self.zf.getinfo(member).file_size:
            self.members[relative_path] = member

    def attachment(
        self, msg_type: int, account: str, chat: str, local_id: int, message: Message,
    ) -> Media | None:
        label, folder, suffixes = _IOS_MEDIA[msg_type]
        for suffix in suffixes:
            member = self.members.get(f"Documents/{account}/{folder}/{chat}/{local_id}{suffix}")
            if not member:
                continue
            with self.zf.open(member) as stream:
                mime = _ios_media_mime(stream.read(16))
            preview = suffix.endswith("_thum")
            return Media(
                id=message.id.replace("wechat:msg:", "wechat:media:", 1),
                source=message.source,
                time=message.time,
                # Address the ZIP member directly; avoid unpacking Manifest.db on every get.
                external_ref=f"{message.provenance_refs[0]}#{member}",
                caption=f"{label} thumbnail" if preview else label,
                mime_type=mime,
                provenance_refs=message.provenance_refs,
                metadata={
                    "message_id": message.id,
                    "thread": message.thread,
                    "entities": [message.sender, *message.recipients],
                    "kind": label.lower(),
                    "thumbnail_only": preview,
                    "variant": suffix.lstrip("._"),
                },
            )
        return None


class WechatToL1(TransformExtension):
    """Parse L0:wechat archives into deterministic Entity, Message, Media, and Document items."""

    name = "L0:wechat -> L1"
    input = "L0:wechat"
    output = "L1"
    version = "0.3.0"

    def run(self, ctx: TransformContext) -> None:
        for l0 in ctx.unprocessed_l0_records():
            blob_path = ctx.l0_blob_path(l0)
            if blob_path is None or not blob_path.is_file():
                raise IngestionError(f"Missing L0 archive file for {l0.ref}")

            if not zipfile.is_zipfile(blob_path):
                text = blob_path.read_text("utf-8")
                raw_contacts: list[Any] = []
                if (l0.filename or "").lower().endswith(".jsonl") or l0.metadata.get("sync_format") == "jsonl":
                    records = [json.loads(line) for line in text.splitlines() if line.strip()]
                else:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        records = parsed.get("messages", [])
                        if isinstance(parsed.get("contacts"), list):
                            raw_contacts = parsed["contacts"]
                    else:
                        records = parsed
                if not isinstance(records, list):
                    raise IngestionError(f"Sync package {l0.ref} did not decode to a message list")
                parse_wechat_json_records(ctx, l0, records, raw_contacts=raw_contacts, source="wechat")
                ctx.mark_l0_processed(l0.ref)
                continue

            with zipfile.ZipFile(blob_path, "r") as zf:
                ios_member, ios_prefix = find_zip_member(zf, (IOS_WECHAT_MANIFEST,))
                if ios_member is not None:
                    self._parse_ios_backup_archive(ctx, l0, zf, ios_prefix)
                    ctx.mark_l0_processed(l0.ref)
                    continue

                man_db_member, man_db_prefix = find_zip_member(zf, (IOS_BACKUP_MANIFEST_DB,))
                if man_db_member is not None:
                    self._parse_ios_manifest_zip(ctx, l0, zf, man_db_member, man_db_prefix)
                    ctx.mark_l0_processed(l0.ref)
                    continue

                parse_wechat_json_zip(ctx, l0, zf, source="wechat")
                ctx.mark_l0_processed(l0.ref)

    def _parse_ios_manifest_zip(
        self,
        ctx: TransformContext,
        l0: L0Record,
        zf: zipfile.ZipFile,
        manifest_member: str,
        prefix: str,
    ) -> None:
        work_dir = Path(tempfile.mkdtemp(dir=ctx.staging_dir, prefix="ios_man_l1_"))
        try:
            man_path = work_dir / "Manifest.db"
            with zf.open(manifest_member) as src_f, man_path.open("wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f)

            conn = sqlite3.connect(f"file:{quote(str(man_path))}?mode=ro", uri=True)
            try:
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(Files)").fetchall()}
                flag_clause = " AND flags = 1" if "flags" in cols else ""
                rows = conn.execute(
                    f"SELECT fileID, relativePath FROM Files WHERE domain = 'AppDomain-com.tencent.xin'{flag_clause} "
                    "AND (relativePath LIKE 'Documents/%/DB/%' OR relativePath LIKE 'Documents/%/Img/%' "
                    "OR relativePath LIKE 'Documents/%/Audio/%' OR relativePath LIKE 'Documents/%/Video/%')"
                ).fetchall()
            finally:
                conn.close()

            names = set(zf.namelist())
            media = _IOSMedia(zf)
            db_members: list[tuple[str, str]] = []
            for raw_fid, raw_rel in rows:
                fid = str(raw_fid or "").strip()
                rel = str(raw_rel or "").strip()
                if len(fid) < 3 or not rel:
                    continue
                parts = PurePosixPath(rel).parts
                if len(parts) < 4 or parts[0] != "Documents" or ".." in parts:
                    continue
                zmember = f"{prefix}{fid[:2]}/{fid}"
                if zmember not in names or "/" in fid:
                    continue
                if parts[2] != "DB":
                    media.add(rel, zmember)
                    continue
                fname = parts[-1]
                if not (
                    fname.startswith("WCDB_Contact.sqlite")
                    or fname.startswith("MM.sqlite")
                    or fname.startswith("message_")
                ):
                    continue
                dest = work_dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(zmember) as src_f, dest.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                db_members.append((parts[1], rel))

            self._ingest_extracted_ios_dbs(ctx, l0, work_dir, db_members, media)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _parse_ios_backup_archive(
        self,
        ctx: TransformContext,
        l0: L0Record,
        zf: zipfile.ZipFile,
        prefix: str,
    ) -> None:
        work_dir = Path(tempfile.mkdtemp(dir=ctx.staging_dir, prefix="ios_l1_"))
        try:
            db_members: list[tuple[str, str]] = []
            media = _IOSMedia(zf)
            for member in zf.namelist():
                if member.endswith("/") or member.startswith("__MACOSX/") or not member.startswith(prefix):
                    continue
                rel = member.removeprefix(prefix)
                parts = PurePosixPath(rel).parts
                if len(parts) < 4 or parts[0] != "Documents" or ".." in parts:
                    continue
                if parts[2] in {"Img", "Audio", "Video"}:
                    media.add(rel, member)
                elif parts[2] == "DB":
                    dest = work_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src_f, dest.open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    db_members.append((parts[1], rel))

            self._ingest_extracted_ios_dbs(ctx, l0, work_dir, db_members, media)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _ingest_extracted_ios_dbs(
        self,
        ctx: TransformContext,
        l0: L0Record,
        work_dir: Path,
        db_members: list[tuple[str, str]],
        media: _IOSMedia,
    ) -> None:
        accounts = sorted({acct for acct, _ in db_members})
        seen_entities: set[str] = set()
        batch: list[Primitive] = []

        def emit(item: Primitive) -> None:
            batch.append(item)
            if len(batch) >= 4000:
                ctx.put_l1_batch(batch)
                batch.clear()

        for acct_hash in accounts:
            self_acct = f"self_{acct_hash[:12]}"
            self_ent_id = f"wechat:entity:{self_acct}"
            if self_acct not in seen_entities:
                emit(
                    Entity(
                        id=self_ent_id,
                        source="wechat",
                        name="Me",
                        account=self_acct,
                        provenance_refs=[l0.ref],
                        metadata={"account_dir": acct_hash},
                    )
                )
                seen_entities.add(self_acct)

            db_dir = work_dir / "Documents" / acct_hash / "DB"
            md5_to_wxid: dict[str, str] = {}

            contact_db = db_dir / "WCDB_Contact.sqlite"
            if contact_db.is_file():
                self._load_ios_contacts(emit, l0, contact_db, seen_entities, md5_to_wxid)

            sqlite_files = sorted(
                p
                for p in db_dir.glob("*.sqlite")
                if p.name == "MM.sqlite" or p.name.startswith("message_")
            )
            for db_file in sqlite_files:
                self._load_ios_message_db(
                    emit,
                    l0,
                    db_file,
                    media=media,
                    acct_hash=acct_hash,
                    self_ent_id=self_ent_id,
                    seen_entities=seen_entities,
                    md5_to_wxid=md5_to_wxid,
                )

        if batch:
            ctx.put_l1_batch(batch)
            batch.clear()

    def _load_ios_contacts(
        self,
        emit: Any,
        l0: L0Record,
        contact_db: Path,
        seen_entities: set[str],
        md5_to_wxid: dict[str, str],
    ) -> None:
        conn = sqlite3.connect(contact_db)
        try:
            tables = {
                str(r[0])
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            for table_name in ("Friend", "OpenIMContact"):
                if table_name not in tables:
                    continue
                cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
                if "userName" not in cols:
                    continue
                has_remark = "dbContactRemark" in cols
                has_type = "type" in cols
                select_cols = ["userName"]
                if has_remark:
                    select_cols.append("dbContactRemark")
                if has_type:
                    select_cols.append("type")

                for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM {table_name}"):
                    wxid = str(row[0] or "").strip()
                    if not wxid:
                        continue
                    remark_blob = row[1] if has_remark else None
                    parsed_fields = (
                        _parse_proto_strings(bytes(remark_blob))
                        if isinstance(remark_blob, (bytes, bytearray, memoryview))
                        else {}
                    )
                    nickname = parsed_fields.get(1) or wxid
                    custom_alias = parsed_fields.get(2)
                    remark_name = parsed_fields.get(3)

                    display_name = remark_name or nickname or wxid
                    aliases: list[str] = []
                    for candidate in (nickname, remark_name, custom_alias):
                        if candidate and candidate != display_name and candidate not in aliases:
                            aliases.append(candidate)

                    is_room = wxid.endswith("@chatroom") or wxid.endswith("@im.chatroom")
                    kind = "group" if is_room else "person"
                    ent_id = f"wechat:entity:{wxid}"
                    emit(
                        Entity(
                            id=ent_id,
                            source="wechat",
                            name=display_name,
                            account=wxid,
                            aliases=aliases,
                            kind=kind,
                            provenance_refs=[l0.ref],
                        )
                    )
                    seen_entities.add(wxid)
                    chat_hash = hashlib.md5(wxid.encode("utf-8")).hexdigest().lower()
                    md5_to_wxid[chat_hash] = wxid
        finally:
            conn.close()

    def _load_ios_message_db(
        self,
        emit: Any,
        l0: L0Record,
        db_file: Path,
        *,
        media: _IOSMedia,
        acct_hash: str,
        self_ent_id: str,
        seen_entities: set[str],
        md5_to_wxid: dict[str, str],
    ) -> None:
        conn = sqlite3.connect(db_file)
        conn.row_factory = sqlite3.Row
        try:
            chat_tables = [
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Chat_%'"
                ).fetchall()
            ]
            for table_name in sorted(chat_tables):
                chat_md5 = table_name.removeprefix("Chat_").lower()
                peer_acct = md5_to_wxid.get(chat_md5, f"chat_{chat_md5}")
                peer_ent_id = f"wechat:entity:{peer_acct}"
                is_group = peer_acct.endswith("@chatroom") or peer_acct.endswith("@im.chatroom")
                if peer_acct not in seen_entities:
                    emit(
                        Entity(
                            id=peer_ent_id,
                            source="wechat",
                            name=peer_acct,
                            account=peer_acct,
                            kind="group" if is_group else "person",
                            provenance_refs=[l0.ref],
                        )
                    )
                    seen_entities.add(peer_acct)

                quoted_table = '"' + table_name.replace('"', '""') + '"'
                cols = {
                    str(r[1])
                    for r in conn.execute(f"PRAGMA table_info({quoted_table})").fetchall()
                }
                if not {"CreateTime", "Message"}.issubset(cols):
                    continue

                wanted = [
                    c
                    for c in ("MesLocalID", "MesSvrID", "CreateTime", "Message", "Type", "Des")
                    if c in cols
                ]
                cursor = conn.execute(f"SELECT {', '.join(wanted)} FROM {quoted_table}")

                for idx, row in enumerate(cursor):
                    keys = row.keys()
                    local_id = row["MesLocalID"] if "MesLocalID" in keys else idx
                    svr_id = row["MesSvrID"] if "MesSvrID" in keys else 0
                    ts = int(row["CreateTime"] or 0)
                    iso_time = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")
                    msg_type = int(row["Type"]) if "Type" in keys and row["Type"] is not None else 1
                    des = int(row["Des"]) if "Des" in keys and row["Des"] is not None else 1

                    body, decode_meta = _decode_ios_message_cell(row["Message"])
                    sender_id = self_ent_id if des == 0 else peer_ent_id
                    recipients = [peer_ent_id] if des == 0 else [self_ent_id]

                    # Group incoming messages often start with "<member_wxid>:\n<body>"
                    if is_group and des == 1 and msg_type not in (10000, 10002) and ":\n" in body:
                        maybe_sender, rest = body.split(":\n", 1)
                        maybe_sender = maybe_sender.strip()
                        if maybe_sender and " " not in maybe_sender and len(maybe_sender) <= 64:
                            if maybe_sender not in seen_entities:
                                emit(
                                    Entity(
                                        id=f"wechat:entity:{maybe_sender}",
                                        source="wechat",
                                        name=maybe_sender,
                                        account=maybe_sender,
                                        provenance_refs=[l0.ref],
                                    )
                                )
                                seen_entities.add(maybe_sender)
                            sender_id = f"wechat:entity:{maybe_sender}"
                            recipients = [peer_ent_id]
                            body = rest

                    body, struct_meta = _format_ios_structured_body(msg_type, body)
                    unique_key = (
                        f"svr_{svr_id}"
                        if svr_id and int(svr_id) != 0
                        else f"{acct_hash[:8]}_{chat_md5[:12]}_{local_id}"
                    )
                    meta: dict[str, Any] = {
                        "msg_type": msg_type,
                        "direction": "outgoing" if des == 0 else "incoming",
                        "db_file": db_file.name,
                        **decode_meta,
                        **struct_meta,
                    }
                    message = Message(
                        id=f"wechat:msg:{unique_key}",
                        source="wechat",
                        time=iso_time,
                        thread=peer_acct,
                        sender=sender_id,
                        recipients=recipients,
                        body=body,
                        provenance_refs=[l0.ref],
                        metadata=meta,
                    )
                    if msg_type in _IOS_MEDIA and "MesLocalID" in keys and isinstance(local_id, int):
                        attachment = media.attachment(msg_type, acct_hash, chat_md5, local_id, message)
                        if attachment:
                            emit(attachment)
                            message.attachment_refs.append(attachment.id)
                    emit(message)
        finally:
            conn.close()


def parse_wechat_json_zip(
    ctx: TransformContext,
    l0: L0Record,
    zf: zipfile.ZipFile,
    *,
    source: str = "wechat",
) -> None:
    seen_entities: set[str] = set()
    contacts_member, _ = find_zip_member(zf, ("contacts.json", "entities.json"))
    raw_contacts: list[Any] = []
    if contacts_member is not None:
        loaded_contacts = json.loads(zf.read(contacts_member).decode("utf-8"))
        if isinstance(loaded_contacts, list):
            raw_contacts = loaded_contacts

    msg_member, _ = find_zip_member(zf, JSON_MANIFESTS)
    if msg_member is None:
        raise IngestionError(
            f"Archive {l0.ref} has no messages.json or messages.jsonl",
            sample={"l0_ref": l0.ref},
        )
    records = _iter_manifest_records(zf, msg_member)
    parse_wechat_json_records(ctx, l0, records, raw_contacts=raw_contacts, source=source, seen_entities=seen_entities)


def parse_wechat_json_records(
    ctx: TransformContext,
    l0: L0Record,
    records: list[dict[str, Any]],
    *,
    raw_contacts: list[Any] | None = None,
    source: str = "wechat",
    seen_entities: set[str] | None = None,
) -> None:
    seen = seen_entities if seen_entities is not None else set()
    batch: list[Primitive] = []

    def emit(item: Primitive) -> None:
        batch.append(item)
        if len(batch) >= 2000:
            ctx.put_l1_batch(batch)
            batch.clear()

    for entry in raw_contacts or []:
        if not isinstance(entry, dict):
            continue
        acct = str(entry.get("account") or entry.get("wxid") or entry.get("id") or "").strip()
        name = str(entry.get("name") or entry.get("nickname") or acct).strip()
        if not acct:
            continue
        ent_id = f"{source}:entity:{acct}"
        aliases = [str(a) for a in entry.get("aliases", []) if a]
        remark = entry.get("remark")
        if isinstance(remark, str) and remark.strip() and remark.strip() not in aliases:
            aliases.append(remark.strip())
        emit(
            Entity(
                id=ent_id,
                source=source,
                name=name,
                account=acct,
                aliases=aliases,
                kind=str(entry.get("kind") or "person"),
                provenance_refs=[l0.ref],
                metadata={
                    k: v
                    for k, v in entry.items()
                    if k not in {"account", "wxid", "id", "name", "nickname", "aliases", "kind"}
                },
            )
        )
        seen.add(acct)

    for idx, raw in enumerate(records):
        if not isinstance(raw, dict):
            raise IngestionError(
                f"Invalid message object at index {idx}",
                sample={"index": idx, "type": type(raw).__name__},
            )
        msg_id = str(raw.get("id") or raw.get("msg_id") or "").strip()
        msg_time = str(raw.get("time") or raw.get("timestamp") or "").strip()
        if not msg_id or not msg_time:
            raise IngestionError(
                f"Message at index {idx} missing id or time",
                sample={"index": idx, "keys": sorted(str(k) for k in raw.keys())[:12]},
            )

        sender_acct = str(raw.get("sender") or raw.get("sender_wxid") or "unknown").strip()
        sender_name = str(raw.get("sender_name") or sender_acct).strip()
        sender_ent_id = f"{source}:entity:{sender_acct}"
        if sender_acct not in seen:
            emit(
                Entity(
                    id=sender_ent_id,
                    source=source,
                    name=sender_name,
                    account=sender_acct,
                    provenance_refs=[l0.ref],
                    metadata={},
                )
            )
            seen.add(sender_acct)

        raw_recipients = raw.get("recipients") or []
        if isinstance(raw_recipients, str):
            raw_recipients = [raw_recipients]
        recipient_ids: list[str] = []
        ent_prefix = f"{source}:entity:"
        for rec in raw_recipients:
            rec_acct = str(rec).strip()
            if not rec_acct:
                continue
            if rec_acct.startswith(ent_prefix):
                rec_ent_id = rec_acct
                raw_acct = rec_acct.removeprefix(ent_prefix)
            elif ":entity:" in rec_acct:
                raw_acct = rec_acct.split(":entity:", 1)[1]
                rec_ent_id = f"{ent_prefix}{raw_acct}"
            else:
                raw_acct = rec_acct
                rec_ent_id = f"{ent_prefix}{raw_acct}"
            if raw_acct not in seen:
                emit(
                    Entity(
                        id=rec_ent_id,
                        source=source,
                        name=raw_acct,
                        account=raw_acct,
                        provenance_refs=[l0.ref],
                    )
                )
                seen.add(raw_acct)
            recipient_ids.append(rec_ent_id)

        thread = str(raw.get("thread") or raw.get("chat_id") or sender_acct).strip()
        body = str(raw.get("body") or raw.get("text") or raw.get("content") or "")
        kind = str(raw.get("kind") or raw.get("msg_type") or "text").lower()
        media_path = raw.get("media_path") or raw.get("attachment_path")
        attachment_refs: list[str] = []

        if isinstance(media_path, str) and media_path.strip():
            clean_media = media_path.strip().lstrip("/")
            l0_asset_ref = f"{l0.ref}#{clean_media}"
            mime = str(raw.get("mime_type") or mimetypes.guess_type(clean_media)[0] or "application/octet-stream")

            if kind == "document" or isinstance(raw.get("document"), dict):
                doc_info = raw.get("document") if isinstance(raw.get("document"), dict) else {}
                doc_id = f"{source}:doc:{msg_id}"
                emit(
                    Document(
                        id=doc_id,
                        source=source,
                        time=msg_time,
                        title=str(doc_info.get("title") or raw.get("title") or clean_media),
                        text=str(doc_info.get("text") or raw.get("ocr_text") or body),
                        structure=dict(doc_info.get("structure") or {}),
                        provenance_refs=[l0.ref],
                        metadata={"asset_ref": l0_asset_ref, "mime_type": mime},
                    )
                )
                attachment_refs.append(doc_id)
            else:
                media_id = f"{source}:media:{msg_id}"
                emit(
                    Media(
                        id=media_id,
                        source=source,
                        time=msg_time,
                        external_ref=l0_asset_ref,
                        caption=str(raw.get("caption") or raw.get("ocr_text") or body),
                        place=str(raw["place"]) if raw.get("place") else None,
                        mime_type=mime,
                        provenance_refs=[l0.ref],
                        metadata={"entities": [sender_ent_id, *recipient_ids], "thread": thread},
                    )
                )
                attachment_refs.append(media_id)

        elif kind == "document" or isinstance(raw.get("document"), dict):
            doc_info = raw.get("document") if isinstance(raw.get("document"), dict) else {}
            doc_id = f"{source}:doc:{msg_id}"
            emit(
                Document(
                    id=doc_id,
                    source=source,
                    time=msg_time,
                    title=str(doc_info.get("title") or raw.get("title") or f"Document {msg_id}"),
                    text=str(doc_info.get("text") or body),
                    structure=dict(doc_info.get("structure") or {}),
                    provenance_refs=[l0.ref],
                )
            )
            attachment_refs.append(doc_id)

        extra_meta = {
            k: v
            for k, v in raw.items()
            if k
            not in {
                "id",
                "msg_id",
                "time",
                "timestamp",
                "thread",
                "chat_id",
                "sender",
                "sender_wxid",
                "sender_name",
                "recipients",
                "body",
                "text",
                "content",
            }
        }

        emit(
            Message(
                id=f"{source}:msg:{msg_id}",
                source=source,
                time=msg_time,
                thread=thread,
                sender=sender_ent_id,
                recipients=recipient_ids,
                body=body,
                attachment_refs=attachment_refs,
                provenance_refs=[l0.ref],
                metadata=extra_meta,
            )
        )

    if batch:
        ctx.put_l1_batch(batch)
        batch.clear()
