"""L0:wechat -> L1 normalizer converting WeChat JSON or native iOS SQLite archives into primitives."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import mimetypes
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tempfile
from typing import Any
import zipfile

try:
    from compression import zstd as _stdlib_zstd  # type: ignore[import-not-found]
except ImportError:
    _stdlib_zstd = None  # type: ignore[assignment]

from beaverlife.core.extension import IngestionError, TransformContext, TransformExtension
from beaverlife.core.models import Document, Entity, L0Record, Media, Message
from beaverlife.extensions.wechat.to_l0 import (
    IOS_WECHAT_MANIFEST,
    JSON_MANIFESTS,
    find_zip_member,
)

ZSTD_FRAME_MAGIC = b"\x28\xb5\x2f\xfd"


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


class WechatToL1(TransformExtension):
    """Parse L0:wechat archives into deterministic Entity, Message, Media, and Document items."""

    name = "L0:wechat -> L1"
    input = "L0:wechat"
    output = "L1"
    version = "0.1.0"

    def run(self, ctx: TransformContext) -> None:
        for l0 in ctx.l0_records():
            blob_path = ctx.l0_blob_path(l0)
            if blob_path is None or not blob_path.is_file():
                raise IngestionError(f"Missing L0 archive file for {l0.ref}")

            with zipfile.ZipFile(blob_path, "r") as zf:
                ios_member, ios_prefix = find_zip_member(zf, (IOS_WECHAT_MANIFEST,))
                if ios_member is not None:
                    self._parse_ios_backup_archive(ctx, l0, zf, ios_prefix)
                else:
                    self._parse_json_archive(ctx, l0, zf)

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
            for member in zf.namelist():
                if member.endswith("/") or member.startswith("__MACOSX/"):
                    continue
                rel = member.removeprefix(prefix) if prefix and member.startswith(prefix) else member
                parts = PurePosixPath(rel).parts
                if len(parts) >= 4 and parts[0] == "Documents" and parts[2] == "DB":
                    if ".." in parts:
                        continue
                    dest = work_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src_f, dest.open("wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    db_members.append((parts[1], rel))

            accounts = sorted({acct for acct, _ in db_members})
            seen_entities: set[str] = set()

            for acct_hash in accounts:
                self_acct = f"self_{acct_hash[:12]}"
                self_ent_id = f"wechat:entity:{self_acct}"
                if self_acct not in seen_entities:
                    ctx.put_l1(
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
                    self._load_ios_contacts(ctx, l0, contact_db, seen_entities, md5_to_wxid)

                sqlite_files = sorted(
                    p
                    for p in db_dir.glob("*.sqlite")
                    if p.name == "MM.sqlite" or p.name.startswith("message_")
                )
                for db_file in sqlite_files:
                    self._load_ios_message_db(
                        ctx,
                        l0,
                        db_file,
                        acct_hash=acct_hash,
                        self_ent_id=self_ent_id,
                        seen_entities=seen_entities,
                        md5_to_wxid=md5_to_wxid,
                    )
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def _load_ios_contacts(
        self,
        ctx: TransformContext,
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
            if "Friend" not in tables:
                return
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(Friend)").fetchall()}
            if "userName" not in cols:
                return
            has_remark = "dbContactRemark" in cols
            has_type = "type" in cols
            select_cols = ["userName"]
            if has_remark:
                select_cols.append("dbContactRemark")
            if has_type:
                select_cols.append("type")

            for row in conn.execute(f"SELECT {', '.join(select_cols)} FROM Friend"):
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

                kind = "group" if wxid.endswith("@chatroom") else "person"
                ent_id = f"wechat:entity:{wxid}"
                ctx.put_l1(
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
        ctx: TransformContext,
        l0: L0Record,
        db_file: Path,
        *,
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
                if peer_acct not in seen_entities:
                    ctx.put_l1(
                        Entity(
                            id=peer_ent_id,
                            source="wechat",
                            name=peer_acct,
                            account=peer_acct,
                            kind="group" if peer_acct.endswith("@chatroom") else "person",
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
                rows = conn.execute(f"SELECT {', '.join(wanted)} FROM {quoted_table}").fetchall()
                is_group = peer_acct.endswith("@chatroom")

                for idx, row in enumerate(rows):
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
                    if is_group and des == 1 and ":\n" in body:
                        maybe_sender, rest = body.split(":\n", 1)
                        maybe_sender = maybe_sender.strip()
                        if maybe_sender and " " not in maybe_sender and len(maybe_sender) <= 64:
                            if maybe_sender not in seen_entities:
                                ctx.put_l1(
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
                    }
                    ctx.put_l1(
                        Message(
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
                    )
        finally:
            conn.close()

    def _parse_json_archive(
        self,
        ctx: TransformContext,
        l0: L0Record,
        zf: zipfile.ZipFile,
    ) -> None:
        seen_entities: set[str] = set()
        contacts_member, _ = find_zip_member(zf, ("contacts.json", "entities.json"))
        if contacts_member is not None:
            raw_contacts = json.loads(zf.read(contacts_member).decode("utf-8"))
            if isinstance(raw_contacts, list):
                for entry in raw_contacts:
                    if not isinstance(entry, dict):
                        continue
                    acct = str(entry.get("account") or entry.get("wxid") or entry.get("id") or "").strip()
                    name = str(entry.get("name") or entry.get("nickname") or acct).strip()
                    if not acct:
                        continue
                    ent_id = f"wechat:entity:{acct}"
                    aliases = [str(a) for a in entry.get("aliases", []) if a]
                    remark = entry.get("remark")
                    if isinstance(remark, str) and remark.strip() and remark.strip() not in aliases:
                        aliases.append(remark.strip())
                    ctx.put_l1(
                        Entity(
                            id=ent_id,
                            source="wechat",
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
                    seen_entities.add(acct)

        msg_member, _ = find_zip_member(zf, JSON_MANIFESTS)
        if msg_member is None:
            raise IngestionError(
                f"Archive {l0.ref} has no messages.json or messages.jsonl",
                sample={"l0_ref": l0.ref},
            )
        records = _iter_manifest_records(zf, msg_member)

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
            sender_ent_id = f"wechat:entity:{sender_acct}"
            if sender_acct not in seen_entities:
                ctx.put_l1(
                    Entity(
                        id=sender_ent_id,
                        source="wechat",
                        name=sender_name,
                        account=sender_acct,
                        provenance_refs=[l0.ref],
                        metadata={},
                    )
                )
                seen_entities.add(sender_acct)

            raw_recipients = raw.get("recipients") or []
            if isinstance(raw_recipients, str):
                raw_recipients = [raw_recipients]
            recipient_ids: list[str] = []
            for rec in raw_recipients:
                rec_acct = str(rec).strip()
                if not rec_acct:
                    continue
                rec_ent_id = rec_acct if rec_acct.startswith("wechat:entity:") else f"wechat:entity:{rec_acct}"
                raw_acct = rec_ent_id.removeprefix("wechat:entity:")
                if raw_acct not in seen_entities:
                    ctx.put_l1(
                        Entity(
                            id=rec_ent_id,
                            source="wechat",
                            name=raw_acct,
                            account=raw_acct,
                            provenance_refs=[l0.ref],
                        )
                    )
                    seen_entities.add(raw_acct)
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
                    doc_id = f"wechat:doc:{msg_id}"
                    ctx.put_l1(
                        Document(
                            id=doc_id,
                            source="wechat",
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
                    media_id = f"wechat:media:{msg_id}"
                    ctx.put_l1(
                        Media(
                            id=media_id,
                            source="wechat",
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
                doc_id = f"wechat:doc:{msg_id}"
                ctx.put_l1(
                    Document(
                        id=doc_id,
                        source="wechat",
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

            ctx.put_l1(
                Message(
                    id=f"wechat:msg:{msg_id}",
                    source="wechat",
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
