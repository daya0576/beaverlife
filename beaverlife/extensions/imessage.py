"""Read Messages from the live database (including WAL) or a legacy snapshot."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import L0Record, Message
from beaverlife.extensions.reference import ReferenceSource, ReferenceTransform

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def _date(value):
    # Recent macOS uses nanoseconds; older databases used seconds.
    seconds = value / 1_000_000_000 if abs(value) >= 10**12 else value
    return (APPLE_EPOCH + timedelta(seconds=seconds)).isoformat()


def _attributed_text(blob: bytes | None) -> str:
    """Read the UTF-8 NSString field without deserializing archived objects."""
    if not blob:
        return ""
    _, _, tail = blob.partition(b"NSString")
    _, _, field = tail.partition(b"+")
    if not field:
        return ""
    length = field[0]
    width = {0x81: 2, 0x82: 4}.get(length, 0)
    if width:
        length = int.from_bytes(field[1:1 + width], "little")
    start = 1 + width
    if start + length > len(field):
        return ""
    return field[start:start + length].decode("utf-8", errors="replace")


def _open(path: Path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))


class IMessageToL0(ReferenceSource):
    name = "imessage -> L0"
    input = "source:imessage"
    output = "L0:imessage"
    title = "iMessage"
    platform = "macOS"
    default_path = "~/Library/Messages/chat.db"
    custom_label = "Messages database"
    steps = (
        StepSpec("ready", "Messages access"),
        StepSpec("check_source", "Check database"),
        StepSpec("capture", "Reference database (L0)", ("done",)),
    )
    records_label = "Read messages (L1)"
    next_step = "Confirm access to Messages on this Mac."
    description = "Reference local Messages, including SMS and attachment metadata."
    options = {"path": "Optional path to chat.db (default: ~/Library/Messages/chat.db)"}
    hint = "Confirm access to Messages, then run import. Use -p path=... for a separate chat.db."

    def check(self, path, ctx):
        try:
            with _open(path) as db:
                db.execute("SELECT guid, date, text, is_from_me, handle_id FROM message LIMIT 0")
                db.execute("SELECT id FROM handle LIMIT 0")
        except sqlite3.Error:
            raise IngestionError("Cannot read chat.db. Check the path and Full Disk Access.") from None


def _selection(db, query, state, tables):
    if query is None:
        if state is None:
            return "1", []
        last = state.get("rowid", 0)
        if last and not db.execute("SELECT 1 FROM message WHERE rowid=? AND guid=?",
                                   (last, state["guid"])).fetchone():
            last = 0  # Database replaced, compacted, or the anchor was deleted.
        tip = db.execute("SELECT rowid, guid FROM message ORDER BY rowid DESC LIMIT 1").fetchone()
        if tip:
            state.update(rowid=tip[0], guid=tip[1])
        return "m.rowid > ?", [last]

    if query.id:
        guid = query.id.removeprefix("imessage:")
        if query.context and "chat_message_join" in tables:
            return """m.guid=? OR m.rowid IN (
                SELECT j.message_id FROM chat_message_join j JOIN chat_message_join anchor
                ON j.chat_id=anchor.chat_id JOIN message target ON anchor.message_id=target.rowid
                WHERE target.guid=?)""", [guid, guid]
        return "m.guid=?", [guid]

    # Messages databases can contain dates stored in both seconds and nanoseconds.
    ranges, args = [], []
    for scale, low, high in ((1, -10**12 + 1, 10**12 - 1), (10**9, -2**63, 2**63 - 1)):
        if query.since:
            low = max(low, int((query.since - APPLE_EPOCH).total_seconds() * scale) - scale)
        if query.until:
            high = min(high, int((query.until - APPLE_EPOCH).total_seconds() * scale) + scale)
        if low <= high:
            ranges.append("m.date BETWEEN ? AND ?")
            args.extend((low, high))
    return " OR ".join(ranges) or "0", args


class IMessageToL1(ReferenceTransform):
    name = "L0:imessage -> L1"
    input = "L0:imessage"

    def items(self, path: Path, record: L0Record):
        yield from self.read(path, record)

    def read(self, path, record, *, state=None, query=None, ctx=None):
        with _open(path) as db:
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = {r[1] for r in db.execute("PRAGMA table_info(message)")}
            where, args = _selection(db, query, state, tables)
            attributed = "m.attributedBody" if "attributedBody" in columns else "NULL"
            service = "m.service" if "service" in columns else "NULL"
            rows = db.execute(f"""
                SELECT m.rowid, m.guid, m.date, m.text, m.is_from_me, h.id, {attributed}, {service}
                FROM message m LEFT JOIN handle h ON h.rowid = m.handle_id
                WHERE {where} ORDER BY m.rowid
            """, args)
            while batch := rows.fetchmany(500):
                yield from self._messages(db, tables, batch, record.ref)

    @staticmethod
    def _messages(db, tables, batch, ref):
        ids = [row[0] for row in batch]
        keys = ",".join("?" for _ in ids)
        chats, members, files = {}, {}, {}
        if {"chat", "chat_message_join"} <= tables:
            for mid, cid, guid in db.execute(f"""
                SELECT j.message_id, c.rowid, c.guid FROM chat_message_join j
                JOIN chat c ON j.chat_id = c.rowid WHERE j.message_id IN ({keys}) ORDER BY c.rowid
            """, ids):
                chats[mid] = (cid, guid)
        if chats and "chat_handle_join" in tables:
            cids = sorted({cid for cid, _ in chats.values()})
            for cid, handle in db.execute(f"""
                SELECT j.chat_id, h.id FROM chat_handle_join j JOIN handle h ON h.rowid = j.handle_id
                WHERE j.chat_id IN ({','.join('?' for _ in cids)})
            """, cids):
                if handle:
                    members.setdefault(cid, []).append(handle)
        if {"attachment", "message_attachment_join"} <= tables:
            for mid, filename, mime in db.execute(f"""
                SELECT j.message_id, a.filename, a.mime_type FROM message_attachment_join j
                JOIN attachment a ON j.attachment_id = a.rowid WHERE j.message_id IN ({keys})
            """, ids):
                files.setdefault(mid, []).append({"name": Path(filename or "").name, "mime_type": mime})

        for mid, guid, date, text, mine, handle, blob, service in batch:
            if not guid or not date:
                continue
            cid, thread = chats.get(mid, (None, None))
            sender = "me" if mine else handle or "unknown"
            peers = members.get(cid, [handle] if handle else [])
            yield Message(
                id=f"imessage:{guid}", source="imessage", time=_date(date),
                thread=thread or handle or guid, sender=sender,
                recipients=peers if mine else ["me", *(p for p in peers if p != sender)],
                body=(text or _attributed_text(blob)).replace("\ufffc", "").strip(),
                metadata={"service": service, "attachments": files.get(mid, [])},
                provenance_refs=[ref],
            )
