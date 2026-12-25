"""Shared import lifecycle for repeatable, read-only snapshots."""

from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from beaverlife.core.extension import (
    ActionSpec, ConnectionSpec, IngestionError, SourceContext, SourceExtension, StateView,
    TransformContext, TransformExtension,
)
from beaverlife.core.models import L0Record, Primitive


class SnapshotSource(SourceExtension):
    version = "1.0.0"
    initial_state = "ready"
    platform: str
    records_label: str
    next_step: str
    options: dict[str, str] = {}
    hint = ""

    def _options(self, params):
        if set(params) - self.options.keys():
            raise IngestionError("Unknown import parameter. Check the action's options.")
        if any(not isinstance(v, str) or not v.strip() for v in params.values()):
            raise IngestionError("Import parameters must be non-empty strings.")
        data = dict(params)
        if "path" in data:
            data["path"] = str(Path(data["path"]).expanduser().absolute())
        return data

    def new_pipeline(self, params):
        # Reset receives the previous pipeline data, including capture statistics.
        options = {k: v for k, v in params.items() if k != "stats"}
        return self.initial_state, self._options(options)

    def connections_for(self, state, data):
        return (ConnectionSpec(self.platform, self.steps_for(state, data), self.records_label,
                               next_step=self.next_step),)

    def describe_state(self, state, data, ctx):
        for step in self.steps[1:]:
            if state == step.id:
                return StateView("running", step.label, "Wait for the snapshot to finish.")
        if state == "done":
            return StateView("idle", "Imported", "Run sync to check for changes.", [
                ActionSpec("sync", "Refresh this snapshot", self.options),
            ])
        return StateView("waiting", "Ready", self.hint, [ActionSpec("import", self.description, self.options)])

    def act(self, ctx: SourceContext, state: str, action: str, params: Mapping[str, Any]) -> str:
        ctx.data.update(self._options(params))
        try:
            self.capture(ctx)
        except PermissionError:
            raise IngestionError("Access denied. Check permissions and macOS Full Disk Access.") from None
        except OSError:
            raise IngestionError("Cannot read or save the snapshot. Check the input and free space.") from None
        return "done"

    def capture(self, ctx: SourceContext) -> None:
        raise NotImplementedError


class SnapshotTransform(TransformExtension):
    version = "1.0.0"
    output = "L1"

    def run(self, ctx: TransformContext) -> None:
        for record in ctx.unprocessed_l0_records():
            path = ctx.l0_blob_path(record)
            if path is None or not path.is_file():
                raise IngestionError("Archived snapshot is missing.")
            ctx.put_l1_batch(self.items(path, record))
            ctx.mark_l0_processed(record.ref)

    def items(self, path: Path, record: L0Record) -> Iterable[Primitive]:
        raise NotImplementedError


def timestamp(value: str, fallback: str) -> str:
    try:
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        return fallback


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.hidden = True
        elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "pre"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def html_text(value: str) -> str:
    parser = _Text()
    parser.feed(value)
    parser.close()
    return "\n".join(line.strip() for line in "".join(parser.parts).splitlines() if line.strip())
