"""L0:wechat -> L1 normalizer converting WeChat zip exports into canonical primitives."""

from __future__ import annotations

import json
import mimetypes
from typing import Any
import zipfile

from beaverlife.core.extension import IngestionError, TransformContext, TransformExtension
from beaverlife.core.models import Document, Entity, Media, Message
from beaverlife.extensions.wechat.to_l0 import find_zip_member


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

            seen_entities: set[str] = set()
            with zipfile.ZipFile(blob_path, "r") as zf:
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

                msg_member, _ = find_zip_member(zf, ("messages.json", "messages.jsonl"))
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

                        if kind == "document" or (isinstance(raw.get("document"), dict)):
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
