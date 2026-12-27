"""Canonical primitives and L0 data contracts (ADR-0001, ADR-0002)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Any, Literal

PrimitiveType = Literal["Message", "Document", "Media", "Entity"]
VALID_PRIMITIVE_TYPES: tuple[PrimitiveType, ...] = ("Message", "Document", "Media", "Entity")
SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


class ValidationError(ValueError):
    """Raised when a primitive or layer record violates Core contracts."""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _validate_source(source: str) -> None:
    if not isinstance(source, str) or not SOURCE_RE.match(source):
        raise ValidationError(f"Invalid source identifier: {source!r}")


def _validate_json_dict(value: Any, field_name: str) -> None:
    if not isinstance(value, dict):
        raise ValidationError(f"{field_name} must be a dict")
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{field_name} must be JSON-serializable: {exc}") from exc


def _validate_str_list(value: Any, field_name: str) -> None:
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise ValidationError(f"{field_name} must be a list of non-empty strings")


@dataclass(slots=True)
class L0Record:
    """Append-only raw data entry or external snapshot reference (ADR-0002)."""

    ref: str
    source: str
    captured_at: str
    fingerprint: str
    blob_relpath: str | None = None
    external_uri: str | None = None
    filename: str | None = None
    mime_type: str | None = None
    size_bytes: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _validate_source(self.source)
        expected_prefix = f"l0:{self.source}:"
        if not isinstance(self.ref, str) or not self.ref.startswith(expected_prefix) or len(self.ref) <= len(expected_prefix):
            raise ValidationError(f"L0 ref must start with {expected_prefix!r}, got {self.ref!r}")
        if not isinstance(self.captured_at, str) or not self.captured_at.strip():
            raise ValidationError("L0 captured_at must be a non-empty ISO timestamp")
        if not isinstance(self.fingerprint, str) or len(self.fingerprint.strip()) < 8:
            raise ValidationError("L0 fingerprint must be a non-empty content hash or digest")
        if bool(self.blob_relpath) == bool(self.external_uri):
            raise ValidationError("L0Record requires exactly one of blob_relpath or external_uri")
        _validate_json_dict(self.metadata, "metadata")

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "source": self.source,
            "captured_at": self.captured_at,
            "fingerprint": self.fingerprint,
            "blob_relpath": self.blob_relpath,
            "external_uri": self.external_uri,
            "filename": self.filename,
            "mime_type": self.mime_type,
            "size_bytes": self.size_bytes,
            "metadata": self.metadata,
        }


def _validate_common_primitive(
    *,
    id: str,
    source: str,
    time: str | None,
    require_time: bool,
    provenance_refs: list[str],
    metadata: dict[str, Any],
) -> None:
    _validate_source(source)
    prefix = f"{source}:"
    if not isinstance(id, str) or not id.startswith(prefix) or len(id) <= len(prefix):
        raise ValidationError(f"Primitive id must be deterministic and start with {prefix!r}, got {id!r}")
    if require_time:
        if not isinstance(time, str) or not time.strip():
            raise ValidationError(f"Primitive {id!r} requires a non-empty time string")
    elif time is not None and (not isinstance(time, str) or not time.strip()):
        raise ValidationError(f"Primitive {id!r} optional time cannot be blank")
    _validate_str_list(provenance_refs, "provenance_refs")
    if not provenance_refs or not all(r.startswith("l0:") for r in provenance_refs):
        raise ValidationError(f"Primitive {id!r} must include at least one l0: provenance ref")
    _validate_json_dict(metadata, "metadata")


@dataclass(slots=True)
class Message:
    """Email, instant message, or SMS primitive (ADR-0001)."""

    id: str
    source: str
    time: str
    thread: str
    sender: str
    recipients: list[str] = field(default_factory=list)
    body: str = ""
    attachment_refs: list[str] = field(default_factory=list)
    provenance_refs: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    type: Literal["Message"] = field(init=False, default="Message")

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _validate_common_primitive(
            id=self.id,
            source=self.source,
            time=self.time,
            require_time=True,
            provenance_refs=self.provenance_refs,
            metadata=self.metadata,
        )
        if not isinstance(self.thread, str) or not self.thread.strip():
            raise ValidationError("Message.thread must be a non-empty string")
        if not isinstance(self.sender, str) or not self.sender.strip():
            raise ValidationError("Message.sender must be a non-empty string")
        if not isinstance(self.recipients, list) or not all(isinstance(r, str) and r for r in self.recipients):
            raise ValidationError("Message.recipients must be a list of non-empty strings")
        if not isinstance(self.body, str):
            raise ValidationError("Message.body must be a string")
        if not isinstance(self.attachment_refs, list) or not all(isinstance(a, str) and a for a in self.attachment_refs):
            raise ValidationError("Message.attachment_refs must be a list of non-empty strings")


@dataclass(slots=True)
class Document:
    """Medical report, scan, note, or web clip primitive (ADR-0001)."""

    id: str
    source: str
    time: str
    title: str
    text: str = ""
    structure: dict[str, Any] = field(default_factory=dict)
    provenance_refs: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    type: Literal["Document"] = field(init=False, default="Document")

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _validate_common_primitive(
            id=self.id,
            source=self.source,
            time=self.time,
            require_time=True,
            provenance_refs=self.provenance_refs,
            metadata=self.metadata,
        )
        if not isinstance(self.title, str):
            raise ValidationError("Document.title must be a string")
        if not isinstance(self.text, str):
            raise ValidationError("Document.text must be a string")
        _validate_json_dict(self.structure, "Document.structure")
        if not self.title.strip() and not self.text.strip() and not self.structure:
            raise ValidationError("Document must have non-empty title, text, or structure")


@dataclass(slots=True)
class Media:
    """Photo, audio, or video primitive (ADR-0001)."""

    id: str
    source: str
    time: str
    external_ref: str
    caption: str = ""
    place: str | None = None
    mime_type: str | None = None
    provenance_refs: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    type: Literal["Media"] = field(init=False, default="Media")

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _validate_common_primitive(
            id=self.id,
            source=self.source,
            time=self.time,
            require_time=True,
            provenance_refs=self.provenance_refs,
            metadata=self.metadata,
        )
        if not isinstance(self.external_ref, str) or not self.external_ref.strip():
            raise ValidationError("Media.external_ref must be a non-empty string")
        if not isinstance(self.caption, str):
            raise ValidationError("Media.caption must be a string")
        if self.place is not None and not isinstance(self.place, str):
            raise ValidationError("Media.place must be a string or None")


@dataclass(slots=True)
class Entity:
    """Single-source person, group, organization, or place primitive (ADR-0001)."""

    id: str
    source: str
    name: str
    account: str
    aliases: list[str] = field(default_factory=list)
    kind: str = "person"
    time: str | None = None
    provenance_refs: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    type: Literal["Entity"] = field(init=False, default="Entity")

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        _validate_common_primitive(
            id=self.id,
            source=self.source,
            time=self.time,
            require_time=False,
            provenance_refs=self.provenance_refs,
            metadata=self.metadata,
        )
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValidationError("Entity.name must be a non-empty string")
        if not isinstance(self.account, str) or not self.account.strip():
            raise ValidationError("Entity.account must be a non-empty single-source identifier")
        if not isinstance(self.aliases, list) or not all(isinstance(a, str) and a for a in self.aliases):
            raise ValidationError("Entity.aliases must be a list of non-empty strings")
        if not isinstance(self.kind, str) or not self.kind.strip():
            raise ValidationError("Entity.kind must be a non-empty string")


Primitive = Message | Document | Media | Entity


def primitive_payload(item: Primitive) -> dict[str, Any]:
    """Extract type-specific core attributes for storage."""
    if isinstance(item, Message):
        return {
            "thread": item.thread,
            "sender": item.sender,
            "recipients": item.recipients,
            "body": item.body,
            "attachment_refs": item.attachment_refs,
        }
    if isinstance(item, Document):
        return {
            "title": item.title,
            "text": item.text,
            "structure": item.structure,
        }
    if isinstance(item, Media):
        return {
            "external_ref": item.external_ref,
            "caption": item.caption,
            "place": item.place,
            "mime_type": item.mime_type,
        }
    if isinstance(item, Entity):
        return {
            "name": item.name,
            "account": item.account,
            "aliases": item.aliases,
            "kind": item.kind,
        }
    raise ValidationError(f"Unsupported primitive type: {type(item)!r}")


def primitive_to_dict(item: Primitive) -> dict[str, Any]:
    base = {
        "id": item.id,
        "type": item.type,
        "source": item.source,
        "time": item.time,
        "provenance_refs": list(item.provenance_refs),
        "metadata": dict(item.metadata),
    }
    base.update(primitive_payload(item))
    return base


def primitive_from_row(
    *,
    id: str,
    type_name: str,
    source: str,
    time: str | None,
    payload: dict[str, Any],
    provenance_refs: list[str],
    metadata: dict[str, Any],
    validate: bool = True,
) -> Primitive:
    if not validate:
        if type_name == "Message":
            obj = object.__new__(Message)
            obj.id = id
            obj.source = source
            obj.time = time or ""
            obj.thread = payload["thread"]
            obj.sender = payload["sender"]
            obj.recipients = list(payload.get("recipients", []))
            obj.body = payload.get("body", "")
            obj.attachment_refs = list(payload.get("attachment_refs", []))
            obj.provenance_refs = provenance_refs
            obj.metadata = metadata
            obj.type = "Message"
            return obj
        if type_name == "Document":
            obj_doc = object.__new__(Document)
            obj_doc.id = id
            obj_doc.source = source
            obj_doc.time = time or ""
            obj_doc.title = payload.get("title", "")
            obj_doc.text = payload.get("text", "")
            obj_doc.structure = dict(payload.get("structure", {}))
            obj_doc.provenance_refs = provenance_refs
            obj_doc.metadata = metadata
            obj_doc.type = "Document"
            return obj_doc
        if type_name == "Media":
            obj_med = object.__new__(Media)
            obj_med.id = id
            obj_med.source = source
            obj_med.time = time or ""
            obj_med.external_ref = payload["external_ref"]
            obj_med.caption = payload.get("caption", "")
            obj_med.place = payload.get("place")
            obj_med.mime_type = payload.get("mime_type")
            obj_med.provenance_refs = provenance_refs
            obj_med.metadata = metadata
            obj_med.type = "Media"
            return obj_med
        if type_name == "Entity":
            obj_ent = object.__new__(Entity)
            obj_ent.id = id
            obj_ent.source = source
            obj_ent.time = time
            obj_ent.name = payload["name"]
            obj_ent.account = payload["account"]
            obj_ent.aliases = list(payload.get("aliases", []))
            obj_ent.kind = payload.get("kind", "person")
            obj_ent.provenance_refs = provenance_refs
            obj_ent.metadata = metadata
            obj_ent.type = "Entity"
            return obj_ent

    if type_name == "Message":
        return Message(
            id=id,
            source=source,
            time=time or "",
            thread=payload["thread"],
            sender=payload["sender"],
            recipients=list(payload.get("recipients", [])),
            body=payload.get("body", ""),
            attachment_refs=list(payload.get("attachment_refs", [])),
            provenance_refs=provenance_refs,
            metadata=metadata,
        )
    if type_name == "Document":
        return Document(
            id=id,
            source=source,
            time=time or "",
            title=payload.get("title", ""),
            text=payload.get("text", ""),
            structure=dict(payload.get("structure", {})),
            provenance_refs=provenance_refs,
            metadata=metadata,
        )
    if type_name == "Media":
        return Media(
            id=id,
            source=source,
            time=time or "",
            external_ref=payload["external_ref"],
            caption=payload.get("caption", ""),
            place=payload.get("place"),
            mime_type=payload.get("mime_type"),
            provenance_refs=provenance_refs,
            metadata=metadata,
        )
    if type_name == "Entity":
        return Entity(
            id=id,
            source=source,
            time=time,
            name=payload["name"],
            account=payload["account"],
            aliases=list(payload.get("aliases", [])),
            kind=payload.get("kind", "person"),
            provenance_refs=provenance_refs,
            metadata=metadata,
        )
    raise ValidationError(f"Unknown primitive type in storage: {type_name!r}")
