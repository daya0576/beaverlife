"""Extension contracts, 4 state categories, and scoped execution contexts (ADR-0003, ADR-0004)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from beaverlife.core.models import (
    L0Record,
    Message,
    Primitive,
    PrimitiveType,
    ValidationError,
)
from beaverlife.core.store import Store

StateCategory = Literal["idle", "running", "waiting", "failed"]
VALID_STATE_CATEGORIES: tuple[StateCategory, ...] = ("idle", "running", "waiting", "failed")


class IngestionError(RuntimeError):
    """Structured failure raised by extensions with an optional sanitized sample."""

    def __init__(self, reason: str, *, sample: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.sample = sample


@dataclass(slots=True)
class ActionSpec:
    """Action allowed in a given custom state."""

    name: str
    description: str = ""
    params: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.name,
            "description": self.description,
            "params": dict(self.params),
        }


@dataclass(slots=True)
class StepSpec:
    """Declared stage in a SourceExtension's persisted state machine pipeline."""

    id: str
    label: str
    states: tuple[str, ...] = ()

    def matches(self, state: str) -> bool:
        return state == self.id or state in self.states


@dataclass(slots=True)
class ConnectionSpec:
    """One import path, with its own checkpoints and optional record output."""

    platform: str
    steps: tuple[StepSpec, ...]
    records_label: str = ""
    archive_kinds: tuple[str, ...] = ()
    next_step: str = ""


@dataclass(slots=True)
class StateView:
    """Agent-facing projection of an extension's custom state."""

    category: StateCategory
    progress: str
    hint: str
    actions: list[ActionSpec] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.category not in VALID_STATE_CATEGORIES:
            raise ValidationError(f"Invalid state category: {self.category!r}")


def tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Mark a ViewExtension method as a read-only consumption tool (ADR-0005)."""
    setattr(fn, "_beaverlife_tool", True)
    return fn


class SourceContext:
    """Scoped context for source:<name> -> L0:<name> extensions."""

    def __init__(
        self,
        *,
        source: str,
        store: Store,
        credentials: Mapping[str, str],
        data: dict[str, Any],
        on_transition: Callable[[str], None] | None = None,
        pipeline_refs: Iterable[str] = (),
    ) -> None:
        self.source = source
        self.pipeline_refs = frozenset(pipeline_refs)
        self._store = store
        self.credentials = credentials
        self.data = data
        self._on_transition = on_transition
        self.wrote_l0 = False
        self.written_l0_refs: list[str] = []

    @property
    def staging_dir(self) -> Path:
        target = self._store.staging_dir / self.source
        target.mkdir(parents=True, exist_ok=True)
        return target

    def transition(self, intermediate_state: str) -> None:
        if self._on_transition is not None:
            self._on_transition(intermediate_state)

    def l0_records(self) -> list[L0Record]:
        return self._store.list_l0(self.source)

    def l0_blob_path(self, record: L0Record) -> Path | None:
        if record.source != self.source:
            raise ValidationError(f"Cross-source L0 access denied for {self.source!r}")
        return self._store.l0_blob_path(record)

    def put_l0_file(
        self,
        file_path: Path | str,
        *,
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> L0Record:
        record, _ = self._store.put_l0_file(
            self.source,
            file_path,
            mime_type=mime_type,
            metadata=metadata,
        )
        self.wrote_l0 = True
        if record.ref not in self.written_l0_refs:
            self.written_l0_refs.append(record.ref)
        return record

    def put_l0_bytes(
        self,
        data: bytes,
        *,
        identity_key: str | None = None,
        filename: str | None = None,
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> L0Record:
        record, _ = self._store.put_l0_bytes(
            self.source,
            data,
            identity_key=identity_key,
            filename=filename,
            mime_type=mime_type,
            metadata=metadata,
        )
        self.wrote_l0 = True
        if record.ref not in self.written_l0_refs:
            self.written_l0_refs.append(record.ref)
        return record

    def put_l0_external(
        self,
        external_uri: str,
        fingerprint: str,
        *,
        filename: str | None = None,
        mime_type: str | None = None,
        size_bytes: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> L0Record:
        record, _ = self._store.put_l0_external(
            self.source,
            external_uri,
            fingerprint,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            metadata=metadata,
        )
        self.wrote_l0 = True
        if record.ref not in self.written_l0_refs:
            self.written_l0_refs.append(record.ref)
        return record


@dataclass(frozen=True, slots=True)
class LiveQuery:
    """Read an interval or a single stable ID from an imported reference."""
    since: datetime | None = None
    until: datetime | None = None
    id: str | None = None
    context: int = 0


class TransformContext:
    """Scoped context for L0:<name> -> L1 extensions (no credential access)."""

    def __init__(
        self,
        *,
        source: str,
        extension_name: str,
        extension_version: str,
        store: Store,
        active_refs: Iterable[str] | None = None,
        reference_reader: Callable[[L0Record, LiveQuery | None], Any] | None = None,
    ) -> None:
        self._reference_reader = reference_reader
        self.active_refs = None if active_refs is None else frozenset(active_refs)
        self.stats: dict[str, int] = {}
        self.source = source
        self.extension_name = extension_name
        self.extension_version = extension_version
        self._store = store

    @property
    def staging_dir(self) -> Path:
        target = self._store.staging_dir / self.source
        target.mkdir(parents=True, exist_ok=True)
        return target

    def l0_records(self) -> list[L0Record]:
        return self._store.list_l0(self.source)

    def open_reference(self, record: L0Record, query: LiveQuery | None = None):
        if self._reference_reader is None or record.source != self.source or not record.external_uri:
            raise ValidationError("Reference not available for this source")
        return self._reference_reader(record, query)

    def checkpoint(self, record: L0Record) -> dict[str, Any]:
        if record.source != self.source:
            raise ValidationError("Cross-source checkpoint access denied")
        return self._store.reference_checkpoint(record.ref)

    def save_checkpoint(self, record: L0Record, state: dict[str, Any]) -> None:
        if record.source != self.source:
            raise ValidationError("Cross-source checkpoint access denied")
        self._store.save_reference_checkpoint(record.ref, state)

    def unprocessed_l0_records(self) -> list[L0Record]:
        return [
            r
            for r in self._store.list_l0(self.source)
            if not self._store.is_l0_processed(self.extension_name, r.ref, self.extension_version)
        ]

    def mark_l0_processed(self, ref: str) -> None:
        self._store.mark_l0_processed(self.extension_name, ref, self.extension_version)

    def l0_blob_path(self, record: L0Record) -> Path | None:
        if record.source != self.source:
            raise ValidationError(f"Cross-source L0 access denied for {self.source!r}")
        return self._store.l0_blob_path(record)

    def put_l1(self, item: Primitive) -> None:
        if item.source != self.source:
            raise ValidationError(
                f"Extension {self.extension_name!r} for source {self.source!r} "
                f"cannot write L1 item for source {item.source!r}"
            )
        self._store.put_l1(
            item,
            extension_name=self.extension_name,
            extension_version=self.extension_version,
        )

    def put_l1_batch(self, items: Iterable[Primitive], *, keep_first_message: bool = False) -> None:
        def checked() -> Iterator[Primitive]:
            for item in items:
                if item.source != self.source:
                    raise ValidationError(
                        f"Extension {self.extension_name!r} for source {self.source!r} "
                        f"cannot write L1 item for source {item.source!r}"
                    )
                yield item

        self._store.put_l1_batch(
            checked(),
            keep_first_message=keep_first_message,
            extension_name=self.extension_name,
            extension_version=self.extension_version,
        )


class ViewContext:
    """Scoped context for L1 / View:* -> View:<name> extensions (no credential access)."""

    def __init__(
        self,
        *,
        view_name: str,
        view_dir: Path,
        upstream_view_dirs: Mapping[str, Path],
        allowed_primitive_types: set[PrimitiveType] | None,
        store: Store,
        blob_resolver: Callable[[str], tuple[bytes, str]],
        live_reader: Callable[[str, LiveQuery], Iterable[Primitive]] | None = None,
    ) -> None:
        self.view_name = view_name
        self.view_dir = view_dir
        self._upstream_view_dirs = dict(upstream_view_dirs)
        self._allowed_types = allowed_primitive_types
        self._store = store
        self._blob_resolver = blob_resolver
        self._live_reader = live_reader

    def iter_live(self, source: str, query: LiveQuery) -> Iterator[Primitive]:
        if self._live_reader is None:
            raise ValidationError("Live access is unavailable")
        for item in self._live_reader(source, query):
            if item.source != source:
                raise ValidationError("Cross-source live read denied")
            if self._allowed_types is None or item.type in self._allowed_types:
                yield item

    def upstream_view_dir(self, view_name: str) -> Path:
        if view_name not in self._upstream_view_dirs:
            raise ValidationError(
                f"View {self.view_name!r} did not declare View:{view_name} in its inputs"
            )
        return self._upstream_view_dirs[view_name]

    def iter_l1(
        self,
        *,
        type_filter: PrimitiveType | None = None,
        source: str | None = None,
        ordered: bool = True,
    ) -> Iterator[Primitive]:
        if self._allowed_types is not None:
            if type_filter is not None and type_filter not in self._allowed_types:
                return
            for t in sorted(self._allowed_types):
                if type_filter is None or t == type_filter:
                    yield from self._store.iter_l1(type_filter=t, source=source, ordered=ordered)
            return
        yield from self._store.iter_l1(type_filter=type_filter, source=source, ordered=ordered)

    def get_l1(self, id: str) -> Primitive | None:
        item = self._store.get_l1(id)
        if item is not None and self._allowed_types is not None and item.type not in self._allowed_types:
            return None
        return item

    def list_thread_messages(self, source: str, thread: str) -> list[Message]:
        if self._allowed_types is not None and "Message" not in self._allowed_types:
            return []
        return self._store.list_thread_messages(source, thread)

    def resolve_blob(self, ref: str) -> tuple[bytes, str]:
        return self._blob_resolver(ref)

    def cache_blob(self, data: bytes, *, mime_type: str | None = None, hint_name: str | None = None) -> Path:
        return self._store.cache_blob(data, mime_type=mime_type, hint_name=hint_name)


class BaseExtension:
    """Every extension declares four things: name, input, output, version (ADR-0003)."""

    name: str = ""
    input: str | tuple[str, ...] = ""
    output: str = ""
    version: str = ""

    @property
    def inputs(self) -> tuple[str, ...]:
        if isinstance(self.input, str):
            return (self.input,) if self.input else ()
        return tuple(self.input)


class SourceExtension(BaseExtension):
    """External source:<name> -> L0:<name> extension owning a persisted custom state machine."""

    title: str = ""
    description: str = ""
    icon: str = ""
    group: PrimitiveType = "Message"
    initial_state: str = "idle"
    steps: tuple[StepSpec, ...] = ()

    def new_pipeline(self, params: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        """Initialize state and persisted data for a fresh independent pipeline run."""
        return self.initial_state, {}

    def steps_for(self, state: str, data: Mapping[str, Any]) -> tuple[StepSpec, ...]:
        """Return the ordered state machine step pipeline for this run."""
        return self.steps

    def connections_for(self, state: str, data: Mapping[str, Any]) -> tuple[ConnectionSpec, ...]:
        return (ConnectionSpec("", self.steps_for(state, data)),)

    def pipeline_title(self, state: str, data: Mapping[str, Any]) -> str:
        """Human-readable label for an individual pipeline run."""
        custom = data.get("pipeline_title")
        if isinstance(custom, str) and custom.strip():
            return custom.strip()
        return self.title or self.inputs[0].removeprefix("source:")

    def describe_state(self, state: str, data: Mapping[str, Any], ctx: SourceContext) -> StateView:
        raise NotImplementedError

    def act(self, ctx: SourceContext, state: str, action: str, params: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def open_reference(self, ctx: SourceContext, record: L0Record, query: LiveQuery | None):
        raise IngestionError("This source does not support references.")

    def reference_label(self, record: L0Record) -> str:
        return ""

    def reference_location(self, ctx: SourceContext, record: L0Record) -> tuple[str, str] | None:
        """Display host and path for an opened reference, without reading the target."""
        return None

    def read_blob(
        self,
        ctx: SourceContext,
        record: L0Record,
        inner_path: str | None = None,
    ) -> tuple[bytes, str]:
        blob_path = ctx.l0_blob_path(record)
        if blob_path is None or inner_path is not None:
            raise IngestionError(
                f"Extension {self.name!r} does not support reading {inner_path or record.external_uri!r}"
            )
        return blob_path.read_bytes(), record.mime_type or "application/octet-stream"


class TransformExtension(BaseExtension):
    """Pure L0:<name> -> L1 normalizer extension."""

    def read_live(self, record: L0Record, query: LiveQuery, ctx: TransformContext) -> Iterable[Primitive]:
        raise ValidationError("This source does not support live reads")

    def run(self, ctx: TransformContext) -> None:
        raise NotImplementedError


class ViewExtension(BaseExtension):
    """Derived L1 / View:* -> View:<name> extension that may expose consumption tools."""

    def run(self, ctx: ViewContext) -> None:
        raise NotImplementedError

    def declared_tools(self) -> dict[str, Callable[..., Any]]:
        tools: dict[str, Callable[..., Any]] = {}
        for attr_name in dir(self):
            attr = getattr(self, attr_name)
            if callable(attr) and getattr(attr, "_beaverlife_tool", False):
                tools[attr_name] = attr
        return tools


def project_connections(ext: SourceExtension, pipe: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project per-connection progress without changing the CLI's recovery state."""
    data = pipe["data"]
    state = data.get("_failed_step") or pipe.get("failed_from_state") or pipe["state"]
    rows = []
    for spec in ext.connections_for(state, data):
        active = not spec.steps or any(step.matches(state) for step in spec.steps)
        archives = [
            stats for kind, stats in pipe["archives"].items()
            if not spec.archive_kinds or kind in spec.archive_kinds
        ]
        if not active and not archives:
            continue
        count = sum(a["count"] for a in archives)
        category = pipe["category"] if active else "idle"
        failed_output = next((
            stage["output"] for stage in pipe["pipeline"]
            if category == "failed" and stage["name"] == pipe.get("error_stage")
        ), "")
        downstream_failed = failed_output == "L1" or failed_output.startswith("View:")
        captured = category == "idle" or downstream_failed
        steps = project_steps(
            spec.steps, state if active else spec.steps[-1].id,
            "idle" if captured else category, bool(count),
        )
        if spec.records_label:
            status = "pending"
            if failed_output == "L1":
                status = "failed"
            elif captured and count:
                status = "done" if all(a["processed"] == a["count"] for a in archives) else "waiting"
            steps.append({"label": spec.records_label, "status": status})
        if failed_output.startswith("View:"):
            steps.append({"label": "Update view", "status": "failed"})
        rows.append({
            "platform": spec.platform,
            "archive_kinds": spec.archive_kinds,
            "past": not active,
            "category": category,
            "steps": steps,
            "next_step": spec.next_step if category == "waiting" else "",
            "l0_count": count,
            "l0_bytes": sum(a["bytes"] for a in archives),
        })
    return rows


def project_source_steps(
    ext: SourceExtension,
    *,
    state: str,
    category: str,
    data: Mapping[str, Any] | None = None,
    failed_from_state: str | None = None,
    has_data: bool = False,
) -> list[dict[str, str]]:
    """Project a SourceExtension's declared state machine pipeline into step statuses."""
    anchor = failed_from_state if (category == "failed" and failed_from_state) else state
    if category == "failed" and data:
        anchor = data.get("_failed_step", anchor)
    return project_steps(ext.steps_for(anchor, data or {}), anchor, category, has_data)


def project_steps(
    steps: tuple[StepSpec, ...], anchor: str, category: str, has_data: bool
) -> list[dict[str, str]]:
    if not steps:
        return []
    active_idx = 0
    for idx, step in enumerate(steps):
        if step.matches(anchor):
            active_idx = idx
            break

    projected: list[dict[str, str]] = []
    for idx, step in enumerate(steps):
        if idx < active_idx:
            status = "done"
        elif idx == active_idx:
            if category == "failed":
                status = "failed"
            elif category == "running":
                status = "running"
            elif category == "waiting":
                status = "waiting"
            elif category == "idle":
                status = "done" if (has_data or idx == len(steps) - 1) else "pending"
            else:
                status = "pending"
        else:
            status = "pending"
        projected.append({"id": step.id, "label": step.label, "status": status})
    return projected
