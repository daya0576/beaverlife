"""Consistent Messages snapshots, including transactions still in the WAL."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import L0Record, Message
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform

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


class IMessageToL0(SnapshotSource):
    name = "imessage -> L0"
    input = "source:imessage"
    output = "L0:imessage"
    title = "iMessage"
    platform = "macOS"
    steps = (
        StepSpec("ready", "Messages access"),
        StepSpec("check_database", "Check database"),
        StepSpec("snapshot_db", "Copy database"),
        StepSpec("capture", "Save snapshot (L0)", ("done",)),
    )
    records_label = "Read messages (L1)"
    next_step = "Confirm access to Messages on this Mac."
    description = "Archive Messages history, including SMS and attachment metadata."
    options = {"path": "Optional path to chat.db (default: ~/Library/Messages/chat.db)"}
    hint = "Confirm local Messages access, then run import. Use -p path=... for a separate chat.db."

    def capture(self, ctx: SourceContext) -> None:
        path = Path(ctx.data.get("path", "~/Library/Messages/chat.db")).expanduser()
        ctx.transition("check_database")
        if not path.is_file():
            raise IngestionError("chat.db not found. Check the path and Full Disk Access.")
        with TemporaryDirectory(dir=ctx.staging_dir) as tmp:
            snapshot = Path(tmp) / "chat.db"
            try:
                with _open(path) as db, closing(sqlite3.connect(snapshot)) as dest:
                    db.execute("SELECT guid, date, text, is_from_me, handle_id FROM message LIMIT 0")
                    db.execute("SELECT id FROM handle LIMIT 0")
                    ctx.transition("snapshot_db")
                    db.backup(dest, pages=1024)
            except sqlite3.Error:
                raise IngestionError("Cannot snapshot Messages. Check the database and Full Disk Access.") from None
            ctx.transition("capture")
            ctx.put_l0_file(snapshot, mime_type="application/vnd.sqlite3",
                            metadata={"archive_kind": "chat_db"})


class IMessageToL1(SnapshotTransform):
    name = "L0:imessage -> L1"
    input = "L0:imessage"

    def items(self, path: Path, record: L0Record):
        with _open(path) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            columns = {r[1] for r in db.execute("PRAGMA table_info(message)")}
            chats = {}
            members = {}
            files = {}
            if {"chat", "chat_message_join"} <= tables:
                for mid, cid, guid in db.execute('''
                    SELECT j.message_id, c.rowid, c.guid FROM chat_message_join j
                    JOIN chat c ON j.chat_id = c.rowid ORDER BY c.rowid
                '''):
                    chats[mid] = (cid, guid)
            if "chat_handle_join" in tables:
                for cid, handle in db.execute('''
                    SELECT j.chat_id, h.id FROM chat_handle_join j JOIN handle h ON h.rowid = j.handle_id
                '''):
                    if handle:
                        members.setdefault(cid, []).append(handle)
            if {"attachment", "message_attachment_join"} <= tables:
                for mid, filename, mime in db.execute('''
                    SELECT j.message_id, a.filename, a.mime_type FROM message_attachment_join j
                    JOIN attachment a ON j.attachment_id = a.rowid
                '''):
                    files.setdefault(mid, []).append({"name": Path(filename or "").name, "mime_type": mime})

            attributed = "m.attributedBody" if "attributedBody" in columns else "NULL"
            service = "m.service" if "service" in columns else "NULL"
            rows = db.execute(f'''
                SELECT m.rowid, m.guid, m.date, m.text, m.is_from_me, h.id, {attributed}, {service}
                FROM message m LEFT JOIN handle h ON h.rowid = m.handle_id ORDER BY m.rowid
            ''')
            for mid, guid, date, text, mine, handle, blob, service in rows:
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
                    provenance_refs=[record.ref],
                )
