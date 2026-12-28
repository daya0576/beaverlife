"""Source references share a reader between daily ingestion and on-demand queries."""

from hashlib import sha256
from pathlib import Path
import socket
import sqlite3
from urllib.parse import unquote, urlsplit

from beaverlife.core.extension import IngestionError, LiveQuery, SourceContext, TransformContext
from beaverlife.core.models import L0Record, ValidationError
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform


def reference_path(record: L0Record) -> Path:
    uri = record.external_uri or ""
    path = Path(unquote(urlsplit(uri).path))
    if not path.is_absolute() or path.resolve().as_uri() != uri or not path.exists():
        raise IngestionError("Referenced source unavailable. Check the original path and access permissions.")
    return path


class ReferenceSource(SnapshotSource):
    version = "1.1.0"
    default_path: str

    def describe_state(self, state, data, ctx):
        view = super().describe_state(state, data, ctx)
        if state == "done":
            view.actions[0].params = {}
            view.actions[0].description = "Sync changes from the original source"
            view.hint = "Run sync to index changes, or search --live to read the source directly."
        return view

    def act(self, ctx, state, action, params):
        if any(r.blob_relpath for r in ctx.l0_records() if r.ref in ctx.pipeline_refs):
            raise IngestionError("Back up this library and run beaverlife.migrate_references before syncing.")
        scope = {key: ctx.data[key] for key in self.options if key in ctx.data}
        if state == "done" and params and self._options({**scope, **params}) != scope:
            raise IngestionError("Start a new connection to change the source path or account.")
        return super().act(ctx, state, action, params)

    def capture(self, ctx: SourceContext) -> None:
        path = Path(ctx.data.get("path", self.default_path)).expanduser().resolve()
        ctx.transition("check_source")
        self.check(path, ctx)
        uri = path.as_uri()
        if any(r.external_uri and r.external_uri != uri for r in ctx.l0_records() if r.ref in ctx.pipeline_refs):
            raise IngestionError("The source path changed. Check the original connection.")
        ctx.transition("capture")
        ctx.put_l0_external(uri, sha256(uri.encode()).hexdigest(), metadata={"archive_kind": "reference"})

    def open_reference(self, ctx, record, query):
        return reference_path(record)

    def reference_label(self, record):
        # Keep the overview generic. Only an opened reference requests a location.
        if record.external_uri == Path(self.default_path).expanduser().resolve().as_uri():
            return self.default_path
        return self.custom_label

    def reference_location(self, ctx, record):
        # Show only canonical home-relative paths. Do not probe the filesystem
        # or disclose usernames, arbitrary external paths or URI components.
        uri = record.external_uri or ""
        if not uri.startswith("file:///"):
            return None
        path = Path(unquote(urlsplit(uri).path))
        home = Path.home()
        if ".." in path.parts or not path.is_relative_to(home) or path.as_uri() != uri:
            return None
        return socket.gethostname(), str(Path("~") / path.relative_to(home))

    def check(self, path: Path, ctx: SourceContext) -> None:
        raise NotImplementedError


class ReferenceTransform(SnapshotTransform):
    def run(self, ctx: TransformContext) -> None:
        # Legacy archives remain immutable and replayable. The reference itself is
        # stable, so subsequent syncs must revisit it even after it was processed.
        pending = {r.ref for r in ctx.unprocessed_l0_records()}
        for record in ctx.l0_records():
            if record.external_uri:
                if ctx.active_refs is not None and record.ref not in ctx.active_refs:
                    continue
                try:
                    state = ctx.checkpoint(record)
                    items = self.read(ctx.open_reference(record), record, state=state, ctx=ctx)
                    ctx.put_l1_batch(items, keep_first_message=True)
                    ctx.save_checkpoint(record, state)
                except (OSError, sqlite3.Error):
                    raise IngestionError("Cannot read the referenced source. Check access and retry.") from None
            elif record.ref in pending:
                path = ctx.l0_blob_path(record)
                if not path or not path.is_file():
                    raise IngestionError("Archived snapshot is missing.")
                ctx.put_l1_batch(self.items(path, record), keep_first_message=True)
            else:
                continue
            ctx.mark_l0_processed(record.ref)

    def read_live(self, record: L0Record, query: LiveQuery, ctx: TransformContext):
        try:
            yield from self.read(ctx.open_reference(record, query), record, query=query, ctx=ctx)
        except (OSError, sqlite3.Error, IngestionError, ValueError, OverflowError):
            raise ValidationError("Cannot read the live source. Check availability and permissions.") from None

    def read(self, path, record, *, state=None, query=None, ctx=None):
        raise NotImplementedError
