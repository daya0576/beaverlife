"""Read Apple Mail files without opening Mail or modifying its Envelope Index."""

from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from contextlib import closing
from zipfile import ZipFile

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import L0Record, Media, Message
from beaverlife.extensions.reference import ReferenceSource, ReferenceTransform, reference_path
from beaverlife.extensions.snapshot import html_text, timestamp


def _files(path: Path):
    if path.is_file():
        if path.suffix.lower() in (".emlx", ".eml"):
            yield path
        return

    def fail(error):
        raise error

    for root, _, names in os.walk(path, onerror=fail):
        for name in sorted(names):
            if name.startswith("._"):
                continue
            if name.lower().endswith((".emlx", ".eml")):
                file = Path(root) / name
                if not file.is_symlink():
                    yield file


def _mime_bytes(raw: bytes, name: str) -> bytes:
    if name.endswith(".emlx"):
        # EMLX counts bytes, not characters. The trailing plist is not MIME.
        size, separator, data = raw.partition(b"\n")
        if not separator or len(size) > 24 or not size.strip().isdigit() or int(size) > len(data):
            raise IngestionError("Invalid EMLX byte count.")
        raw = data[:int(size)]
    return raw


def _parse(raw: bytes, name: str):
    return BytesParser(policy=policy.default).parsebytes(_mime_bytes(raw, name))


def _body(mail):
    part = mail.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        text = part.get_content()
    except (LookupError, UnicodeError):
        text = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return html_text(text) if part.get_content_subtype() == "html" else text.strip()


def _digest(value):
    return sha256(value.encode()).hexdigest()


def _identity(mail, name):
    message_id = str(mail.get("Message-ID", "")).strip() or name
    refs = str(mail.get("References") or mail.get("In-Reply-To") or message_id).split()
    return message_id, f"apple-mail:{_digest(message_id)}", refs[0] if refs else message_id


def _name(file, raw):
    suffix = ".partial.emlx" if file.name.endswith(".partial.emlx") else file.suffix.lower()
    return sha256(raw).hexdigest() + suffix


def _locator(root, file):
    # The public attachment reference contains neither a path nor an address.
    return sha256(os.fsencode(file.relative_to(root))).hexdigest()


def _mail_index(root, query):
    # Only use an index inside the selected library. Never expand a custom scope.
    indexes = list(root.glob("V*/MailData/Envelope Index")) if root.is_dir() else []
    if len(indexes) != 1 or not indexes[0].resolve().is_relative_to(root):
        return None
    index = indexes[0]
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(messages)")}
        if not {"date_sent", "date_received", "deleted"} <= columns:
            return None
        # The full body isn't indexed here. Apply text filters only after MIME decoding.
        lower = query.since.timestamp()
        upper = query.until.timestamp() if query.until else float("inf")
        rows = db.execute("""
            SELECT rowid FROM messages WHERE deleted=0 AND
            (date_sent BETWEEN ? AND ? OR date_received BETWEEN ? AND ?)
        """, (lower, upper, lower, upper))
        return index.parents[1], {str(row[0]) for row in rows}


class AppleMailToL0(ReferenceSource):
    default_path = "~/Library/Mail"
    name = "apple-mail -> L0"
    input = "source:apple-mail"
    output = "L0:apple-mail"
    title = "Apple Mail"
    platform = "macOS"
    steps = (
        StepSpec("ready", "Choose mailbox"),
        StepSpec("check_source", "Check mailbox"),
        StepSpec("capture", "Reference mailbox (L0)", ("done",)),
    )
    records_label = "Read mail & attachments (L1)"
    next_step = "Choose a mailbox or use the local Mail library."
    description = "Reference local EMLX or EML messages and embedded MIME attachments."
    options = {
        "path": "Local account directory, mailbox or message file (default: ~/Library/Mail)",
        "account": "Display label for one account; requires its local directory in path",
    }
    hint = "Confirm access and scope before importing the local Mail library."

    def _options(self, params):
        data = super()._options(params)
        if "account" in data:
            if "path" not in data or Path(data["path"]) == Path("~/Library/Mail").expanduser():
                raise IngestionError("Supply the local directory for this account with -p path=...")
            data["account"] = data["account"].strip()
        return data

    def pipeline_title(self, state, data):
        if data.get("account"):
            return data["account"]
        if data.get("path"):
            path = Path(data["path"])
            if path != Path("~/Library/Mail").expanduser():
                return path.name
        return self.title

    def check(self, path: Path, ctx: SourceContext) -> None:
        if ctx.data.get("account") and (
            not path.is_dir() or path == Path(self.default_path).expanduser().resolve()
        ):
            raise IngestionError("Choose the local directory for one Mail account.")
        if not path.exists() or next(_files(path), None) is None:
            raise IngestionError("No EMLX or EML files found. Check the Mail path and Full Disk Access.")

    def read_blob(self, ctx, record, inner_path=None):
        if not inner_path:
            return super().read_blob(ctx, record)
        name, _, index = inner_path.rpartition("/")
        if record.external_uri:
            root = reference_path(record)
            token, _, name = name.partition("/")
            file = next((f for f in _files(root) if _locator(root, f) == token), None)
            if file is None or _name(file, raw := file.read_bytes()) != name:
                raise IngestionError("The referenced attachment moved or changed.")
        else:
            with ZipFile(ctx.l0_blob_path(record)) as archive:
                raw = archive.read(name)
        for i, part in enumerate(_parse(raw, name).walk()):
            if str(i) == index and not part.is_multipart():
                return part.get_payload(decode=True) or b"", part.get_content_type()
        raise IngestionError("Unknown MIME part.")


class AppleMailToL1(ReferenceTransform):
    name = "L0:apple-mail -> L1"
    input = "L0:apple-mail"

    def items(self, path: Path, record: L0Record):
        with ZipFile(path) as archive:
            for name in archive.namelist():
                yield from self._message(archive.read(name), name, record)

    def read(self, path, record, *, state=None, query=None, ctx=None):
        index = _mail_index(path, query) if query and query.since else None
        target = query.id.partition(":part:")[0] if query and query.id else None
        manifest = ctx.checkpoint(record) if target else (state or {})
        # On the first sync of an old connection, identical bytes already have
        # durable provenance (including attachment locators) in its ZIP archives.
        archived = set()
        if state == {} and ctx.active_refs:
            for prior in ctx.l0_records():
                if prior.blob_relpath and prior.ref in ctx.active_refs:
                    with ZipFile(ctx.l0_blob_path(prior)) as archive:
                        archived.update(archive.namelist())

        seen = set()
        added = 0
        neighbors = {}
        thread = None
        for file in _files(path):
            if index and file.is_relative_to(index[0]) and file.suffix == ".emlx":
                if file.name.partition(".")[0] not in index[1]:
                    continue
            key = str(file.relative_to(path))
            stat = file.stat()
            stamp = [stat.st_mtime_ns, stat.st_size]
            known = manifest.get(key)
            if state is not None:
                seen.add(key)
            if known and known[:2] == stamp:
                if state is not None:
                    continue
                if known[2] != target:
                    if query.context:
                        neighbors[file] = known[3]
                    continue
            raw = file.read_bytes()
            name = _name(file, raw)
            if state is not None and name in archived:
                # Only the headers are needed to map a stable ID back to this file.
                header = _mime_bytes(raw, name).replace(b"\r\n", b"\n").partition(b"\n\n")[0]
                _, item_id, topic = _identity(BytesParser(policy=policy.default).parsebytes(header), name)
                state[key] = [*stamp, item_id, _digest(topic)]
                continue
            for item in self._local_message(path, file, raw, name, record, stat):
                if isinstance(item, Message):
                    if state is not None:
                        added += 1
                        state[key] = [*stamp, item.id, _digest(item.thread)]
                    elif target and query.context:
                        if item.id == query.id:
                            thread = item.thread
                        elif item.id != target:
                            neighbors[file] = _digest(item.thread)
                if not target or item.id == query.id:
                    yield item

        if thread:
            topic = _digest(thread)
            for file, digest in neighbors.items():
                if digest != topic:
                    continue
                raw = file.read_bytes()
                for item in self._local_message(path, file, raw, _name(file, raw), record, file.stat()):
                    if isinstance(item, Message) and item.thread == thread:
                        yield item
        if state is not None:
            ctx.stats = {"scanned": len(seen), "added": added}
            for key in state.keys() - seen:
                del state[key]

    def _local_message(self, path, file, raw, name, record, stat):
        fallback = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
        locator = f"{_locator(path, file)}/{name}"
        yield from self._message(raw, name, record, locator=locator, fallback=fallback)

    def _message(self, raw: bytes, name: str, record: L0Record, *, locator=None, fallback=None):
        mail = _parse(raw, name)
        message_id, key, thread = _identity(mail, name)
        date = timestamp(str(mail.get("Date", "")), fallback or record.captured_at)
        subject = str(mail.get("Subject", ""))
        # An encoded line break in a display name can make headerregistry reject
        # the whole address. Fall back only for that field, never discard the body.
        def addresses(header):
            try:
                return [str(value) for value in mail.get_all(header, [])]
            except ValueError:
                return [" ".join(value.splitlines()) for key, value in mail.raw_items()
                        if key.lower() == header.lower()]

        sender = ", ".join(addresses("From")).strip() or "unknown"
        recipients = getaddresses(addresses("To") + addresses("Cc"))
        attachments = []
        for i, part in enumerate(mail.walk()):
            if part.is_multipart() or not (part.is_attachment() or part.get_filename()):
                continue
            if not part.get_payload(decode=True):
                continue
            attachment_id = f"{key}:part:{i}"
            attachments.append(attachment_id)
            yield Media(
                id=attachment_id, source="apple-mail", time=date,
                external_ref=f"{record.ref}#{locator or name}/{i}", mime_type=part.get_content_type(),
                caption=part.get_filename() or subject, provenance_refs=[record.ref],
            )
        yield Message(
            id=key, source="apple-mail", time=date, thread=thread,
            sender=sender,
            recipients=[address for _, address in recipients if address],
            body="\n\n".join(filter(None, [subject, _body(mail)])),
            attachment_refs=attachments, provenance_refs=[record.ref],
            metadata={"subject": subject, "message_id": message_id, "partial": ".partial." in name},
        )
