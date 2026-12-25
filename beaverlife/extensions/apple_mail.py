"""Read Apple Mail files without opening Mail or modifying its Envelope Index."""

from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import L0Record, Media, Message
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform, html_text, timestamp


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


class AppleMailToL0(SnapshotSource):
    name = "apple-mail -> L0"
    input = "source:apple-mail"
    output = "L0:apple-mail"
    title = "Apple Mail"
    platform = "macOS"
    steps = (
        StepSpec("ready", "Choose mailbox"),
        StepSpec("scan_mail", "Scan for new mail"),
        StepSpec("capture", "Save mail (L0)", ("done",)),
    )
    records_label = "Read mail & attachments (L1)"
    next_step = "Choose a mailbox or use the local Mail library."
    description = "Archive local EMLX or EML messages and embedded MIME attachments."
    options = {
        "path": "Local account directory, mailbox or message file (default: ~/Library/Mail)",
        "account": "Display label for one account; requires its local directory in path",
    }
    hint = "Confirm Mail access and scope. For separate accounts, start one pipeline per account directory."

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
        return "Local Mail library" if state == "done" else self.title

    def describe_state(self, state, data, ctx):
        view = super().describe_state(state, data, ctx)
        if state == "done":
            view.actions[0].params = {}
        return view

    def act(self, ctx, state, action, params):
        scope = {key: ctx.data[key] for key in self.options if key in ctx.data}
        inputs = {**scope, **params}
        if state == "done" and params and self._options(inputs) != scope:
            raise IngestionError("Start a new Apple Mail pipeline for a different account or path.")
        return super().act(ctx, state, action, inputs)

    def capture(self, ctx: SourceContext) -> None:
        root = Path(ctx.data.get("path", "~/Library/Mail")).expanduser()
        if ctx.data.get("account") and (
            not root.is_dir() or root.resolve() == Path("~/Library/Mail").expanduser().resolve()
        ):
            raise IngestionError("Choose the local directory for one Mail account.")
        ctx.transition("scan_mail")
        known = set()
        # A message already archived by another account still belongs to this one.
        for record in ctx.l0_records():
            if record.ref not in ctx.pipeline_refs:
                continue
            with ZipFile(ctx.l0_blob_path(record)) as archive:
                known.update(archive.namelist())
        scanned = added = 0
        with TemporaryDirectory(dir=ctx.staging_dir) as tmp:
            bundle = Path(tmp) / "mail.zip"
            with ZipFile(bundle, "w", ZIP_DEFLATED, compresslevel=1) as archive:
                for file in _files(root):
                    raw = file.read_bytes()
                    scanned += 1
                    suffix = ".partial.emlx" if file.name.endswith(".partial.emlx") else file.suffix.lower()
                    name = sha256(raw).hexdigest() + suffix
                    if name in known:
                        continue
                    _mime_bytes(raw, name)
                    archive.writestr(name, raw)
                    known.add(name)
                    added += 1
            if scanned == 0:
                raise IngestionError("No EMLX or EML files found. Check the Mail path and Full Disk Access.")
            if added:
                ctx.transition("capture")
                ctx.put_l0_file(bundle, mime_type="application/zip", metadata={"archive_kind": "mail"})
        ctx.data["stats"] = {"scanned": scanned, "added": added}

    def read_blob(self, ctx, record, inner_path=None):
        if not inner_path:
            return super().read_blob(ctx, record)
        name, _, index = inner_path.partition("/")
        with ZipFile(ctx.l0_blob_path(record)) as archive:
            mail = _parse(archive.read(name), name)
        for i, part in enumerate(mail.walk()):
            if str(i) == index and not part.is_multipart():
                return part.get_payload(decode=True) or b"", part.get_content_type()
        raise IngestionError("Unknown MIME part.")


class AppleMailToL1(SnapshotTransform):
    name = "L0:apple-mail -> L1"
    input = "L0:apple-mail"

    def items(self, path: Path, record: L0Record):
        with ZipFile(path) as archive:
            for name in archive.namelist():
                yield from self._message(archive.read(name), name, record)

    def _message(self, raw: bytes, name: str, record: L0Record):
        mail = _parse(raw, name)
        message_id = str(mail.get("Message-ID", "")).strip() or name
        digest = sha256(message_id.encode()).hexdigest()
        key = f"apple-mail:{digest}"
        refs = str(mail.get("References") or mail.get("In-Reply-To") or message_id).split()
        date = timestamp(str(mail.get("Date", "")), record.captured_at)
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
                external_ref=f"{record.ref}#{name}/{i}", mime_type=part.get_content_type(),
                caption=part.get_filename() or subject, provenance_refs=[record.ref],
            )
        yield Message(
            id=key, source="apple-mail", time=date, thread=refs[0] if refs else message_id,
            sender=sender,
            recipients=[address for _, address in recipients if address],
            body="\n\n".join(filter(None, [subject, _body(mail)])),
            attachment_refs=attachments, provenance_refs=[record.ref],
            metadata={"subject": subject, "message_id": message_id, "partial": ".partial." in name},
        )
