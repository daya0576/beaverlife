"""Microkernel registry, DAG orchestrator, state machine runtime, and tool router."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from beaverlife.core.credentials import CredentialStore
from beaverlife.core.extension import (
    ActionSpec,
    BaseExtension,
    IngestionError,
    LiveQuery,
    SourceContext,
    SourceExtension,
    StateView,
    TransformContext,
    TransformExtension,
    ViewContext,
    ViewExtension,
    project_connections,
    project_source_steps,
)
from beaverlife.core.models import (
    L0Record,
    PrimitiveType,
    SOURCE_RE,
    VALID_PRIMITIVE_TYPES,
    ValidationError,
)
from beaverlife.core.store import PipelineRow, Store

RESERVED_INGESTION_TOOLS = frozenset({"list", "status", "act", "inspect"})


@dataclass(slots=True)
class HomeResolution:
    """Resolved storage directory and first-run initialization state."""

    home: Path
    initialized: bool
    origin: str
    config_path: Path


def default_config_path(config_path: Path | str | None = None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().resolve()
    env_cfg = os.environ.get("BEAVERLIFE_CONFIG")
    if env_cfg:
        return Path(env_cfg).expanduser().resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path("~/.config").expanduser()
    return (base / "beaverlife" / "config.json").resolve()


def resolve_home(
    home: Path | str | None = None,
    *,
    config_path: Path | str | None = None,
) -> HomeResolution:
    cfg = default_config_path(config_path)
    if home is not None:
        return HomeResolution(
            home=Path(home).expanduser().resolve(),
            initialized=True,
            origin="flag",
            config_path=cfg,
        )
    env_home = os.environ.get("BEAVERLIFE_HOME")
    if env_home:
        return HomeResolution(
            home=Path(env_home).expanduser().resolve(),
            initialized=True,
            origin="env",
            config_path=cfg,
        )
    if cfg.is_file():
        try:
            payload = json.loads(cfg.read_text("utf-8"))
        except json.JSONDecodeError:
            payload = {}
        configured = payload.get("home") if isinstance(payload, dict) else None
        if isinstance(configured, str) and configured.strip():
            return HomeResolution(
                home=Path(configured).expanduser().resolve(),
                initialized=True,
                origin="config",
                config_path=cfg,
            )

    fallback = Path("~/.beaverlife").expanduser().resolve()
    if (fallback / "core.db").is_file():
        return HomeResolution(
            home=fallback,
            initialized=True,
            origin="default",
            config_path=cfg,
        )
    return HomeResolution(
        home=fallback,
        initialized=False,
        origin="uninitialized",
        config_path=cfg,
    )


def init_home(
    home: Path | str,
    *,
    config_path: Path | str | None = None,
) -> HomeResolution:
    """Initialize storage directories at `home` and persist `config.json` (`0600`)."""
    cfg = default_config_path(config_path)
    target = Path(home).expanduser().resolve()
    kernel = Kernel(home=target)
    kernel.close()

    cfg.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg.with_suffix(".tmp")
    body = json.dumps({"home": str(target)}, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, cfg)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    return HomeResolution(
        home=target,
        initialized=True,
        origin="config",
        config_path=cfg,
    )


def default_home() -> Path:
    return resolve_home().home


class Kernel:
    """Core microkernel implementing ADR-0003, ADR-0004, ADR-0005, and ADR-0006."""

    def __init__(self, home: Path | str | None = None, *, read_only: bool = False) -> None:
        self.home = Path(home).expanduser().resolve() if home is not None else default_home().resolve()
        self.store = Store(self.home, read_only=read_only)
        self.credentials = CredentialStore(self.home / "credentials.json")

        self._extensions: dict[str, BaseExtension] = {}
        self._sources: dict[str, SourceExtension] = {}
        self._transforms_by_source: dict[str, list[TransformExtension]] = {}
        self._views: dict[str, ViewExtension] = {}
        self._tools: dict[str, tuple[str, Callable[..., Any]]] = {}

    def close(self) -> None:
        self.store.close()

    # --- Extension Registration & Graph Validation ---

    def register(self, ext: BaseExtension) -> None:
        if not ext.name or not ext.inputs or not ext.output or not ext.version:
            raise ValidationError(
                f"Extension {ext!r} must declare non-empty name, input, output, and version"
            )
        if ext.name in self._extensions:
            raise ValidationError(f"Duplicate extension name: {ext.name!r}")

        if isinstance(ext, SourceExtension):
            self._register_source(ext)
        elif isinstance(ext, TransformExtension):
            self._register_transform(ext)
        elif isinstance(ext, ViewExtension):
            self._register_view(ext)
        else:
            raise ValidationError(f"Unsupported extension class: {type(ext)!r}")

        self._extensions[ext.name] = ext

    def _register_source(self, ext: SourceExtension) -> None:
        if len(ext.inputs) != 1 or not ext.inputs[0].startswith("source:"):
            raise ValidationError(f"SourceExtension {ext.name!r} input must be 'source:<name>'")
        src = ext.inputs[0].removeprefix("source:")
        if not SOURCE_RE.match(src):
            raise ValidationError(f"Invalid source name {src!r} in {ext.name!r}")
        if ext.output != f"L0:{src}":
            raise ValidationError(
                f"SourceExtension {ext.name!r} output must be 'L0:{src}', got {ext.output!r}"
            )
        if ext.group not in VALID_PRIMITIVE_TYPES:
            raise ValidationError(
                f"SourceExtension {ext.name!r} group must be one of {VALID_PRIMITIVE_TYPES}, got {ext.group!r}"
            )
        if src in self._sources:
            raise ValidationError(f"Source {src!r} already registered by {self._sources[src].name!r}")
        self._sources[src] = ext

    def _register_transform(self, ext: TransformExtension) -> None:
        if len(ext.inputs) != 1 or not ext.inputs[0].startswith("L0:"):
            raise ValidationError(f"TransformExtension {ext.name!r} input must be 'L0:<source>'")
        src = ext.inputs[0].removeprefix("L0:")
        if not SOURCE_RE.match(src):
            raise ValidationError(f"Invalid L0 source {src!r} in {ext.name!r}")
        if ext.output != "L1":
            raise ValidationError(f"TransformExtension {ext.name!r} output must be 'L1'")
        self._transforms_by_source.setdefault(src, []).append(ext)

    def _register_view(self, ext: ViewExtension) -> None:
        if not ext.output.startswith("View:"):
            raise ValidationError(f"ViewExtension {ext.name!r} output must be 'View:<name>'")
        view_name = ext.output.removeprefix("View:")
        if not SOURCE_RE.match(view_name):
            raise ValidationError(f"Invalid view name {view_name!r} in {ext.name!r}")
        if view_name in self._views:
            raise ValidationError(f"View {view_name!r} already registered")

        for inp in ext.inputs:
            if inp == "L1":
                continue
            if inp.startswith("L1:"):
                ptype = inp.removeprefix("L1:")
                if ptype not in VALID_PRIMITIVE_TYPES:
                    raise ValidationError(f"Unknown primitive filter {inp!r} in {ext.name!r}")
                continue
            if inp.startswith("View:"):
                dep = inp.removeprefix("View:")
                if dep == view_name or not SOURCE_RE.match(dep):
                    raise ValidationError(f"Invalid upstream view dependency {inp!r} in {ext.name!r}")
                continue
            raise ValidationError(f"Unsupported ViewExtension input {inp!r} in {ext.name!r}")

        # Verify acyclicity before committing registration
        candidate_views = dict(self._views)
        candidate_views[view_name] = ext
        self._sort_views(candidate_views)

        declared = ext.declared_tools()
        for tool_name in declared:
            if tool_name in RESERVED_INGESTION_TOOLS:
                raise ValidationError(f"View tool {tool_name!r} collides with standard ingestion tool")
            if tool_name in self._tools:
                owner, _ = self._tools[tool_name]
                raise ValidationError(f"Tool {tool_name!r} already registered by View:{owner}")

        self._views[view_name] = ext
        for tool_name, fn in declared.items():
            self._tools[tool_name] = (view_name, fn)

    @staticmethod
    def _sort_views(views: Mapping[str, ViewExtension]) -> list[tuple[str, ViewExtension]]:
        """Topologically sort ViewExtensions by View:* dependencies."""
        visiting: set[str] = set()
        visited: set[str] = set()
        ordered: list[tuple[str, ViewExtension]] = []

        def dfs(name: str) -> None:
            if name in visited:
                return
            if name in visiting:
                raise ValidationError(f"Cycle detected in View dependencies involving View:{name}")
            visiting.add(name)
            ext = views[name]
            for inp in ext.inputs:
                if inp.startswith("View:"):
                    dep = inp.removeprefix("View:")
                    if dep in views:
                        dfs(dep)
            visiting.remove(name)
            visited.add(name)
            ordered.append((name, ext))

        for vname in sorted(views.keys()):
            dfs(vname)
        return ordered

    # --- Scoped Context Factories ---

    def _make_source_ctx(
        self,
        source: str,
        data: dict[str, Any],
        on_transition: Callable[[str], None] | None = None,
        pipeline_refs: Iterable[str] = (),
    ) -> SourceContext:
        return SourceContext(
            source=source,
            store=self.store,
            credentials=self.credentials.get_for_source(source),
            data=data,
            on_transition=on_transition,
            pipeline_refs=pipeline_refs,
        )

    def _make_transform_ctx(
        self, source: str, ext: TransformExtension, active_refs: Iterable[str] | None = None,
    ) -> TransformContext:
        return TransformContext(
            source=source,
            extension_name=ext.name,
            extension_version=ext.version,
            store=self.store,
            active_refs=active_refs,
            reference_reader=lambda record, query: self._sources[source].open_reference(
                self._make_source_ctx(source, data={}), record, query,
            ),
        )

    def _make_view_ctx(self, view_name: str, ext: ViewExtension, *, reset: bool = False) -> ViewContext:
        upstream_dirs: dict[str, Path] = {}
        allowed_types: set[PrimitiveType] | None = set()
        reads_all_l1 = False

        for inp in ext.inputs:
            if inp == "L1":
                reads_all_l1 = True
            elif inp.startswith("L1:"):
                allowed_types.add(inp.removeprefix("L1:"))  # type: ignore[arg-type]
            elif inp.startswith("View:"):
                dep = inp.removeprefix("View:")
                if dep not in self._views:
                    raise ValidationError(
                        f"View:{view_name} requires upstream View:{dep}, which is not registered"
                    )
                upstream_dirs[dep] = self.store.view_dir(dep, reset=False)

        if reads_all_l1:
            allowed_types = None
        elif not allowed_types:
            allowed_types = set()

        return ViewContext(
            view_name=view_name,
            view_dir=self.store.view_dir(view_name, reset=reset),
            upstream_view_dirs=upstream_dirs,
            allowed_primitive_types=allowed_types,
            store=self.store,
            blob_resolver=self.resolve_blob,
            live_reader=self._read_live,
        )

    def _read_live(self, source: str, query: LiveQuery):
        # Never accept a path from the query, or fall back to an unapproved default library.
        self._require_source(source)
        refs = {ref for row in self.store.list_pipelines(source=source)
                if row.state == "done" and row.category == "idle" for ref in row.l0_refs}
        found = False
        for transform in self._transforms_by_source.get(source, []):
            if type(transform).read_live is TransformExtension.read_live:
                continue
            ctx = self._make_transform_ctx(source, transform)
            for record in ctx.l0_records():
                if (record.ref in refs and record.external_uri
                        and self.store.is_l0_processed(transform.name, record.ref, transform.version)):
                    found = True
                    yield from transform.read_live(record, query, ctx)
        if not found:
            raise ValidationError("Live access needs a successfully synced reference for this source")

    # --- Blob Delegation ---

    def resolve_blob(self, ref: str) -> tuple[bytes, str]:
        """Resolve an L0 reference (with optional #inner_path) to (bytes, mime_type)."""
        base_ref, _, inner = ref.partition("#")
        inner_path = inner or None
        record = self.store.get_l0(base_ref)
        if record is None:
            raise ValidationError(f"Unknown L0 reference: {base_ref!r}")
        source_ext = self._sources.get(record.source)
        if source_ext is None:
            blob_path = self.store.l0_blob_path(record)
            if blob_path is not None and inner_path is None:
                return blob_path.read_bytes(), record.mime_type or "application/octet-stream"
            raise ValidationError(f"No SourceExtension registered for {record.source!r} to read {ref!r}")

        ctx = self._make_source_ctx(record.source, data={})
        return source_ext.read_blob(ctx, record, inner_path)

    # --- Persisted State Machine & Ingestion Tools (ADR-0004) ---

    def _require_source(self, source: str) -> SourceExtension:
        ext = self._sources.get(source)
        if ext is None:
            raise ValidationError(f"Unknown ingestion source: {source!r}")
        return ext

    def _source_flow(self, source: str) -> list[dict[str, str]]:
        ext = self._sources[source]
        ordered_views = [v_ext for _, v_ext in self._sort_views(self._views)]
        transforms = self._transforms_by_source.get(source, [])
        return [
            {"name": ext.name, "input": ext.inputs[0], "output": ext.output, "version": ext.version},
            *[
                {"name": t.name, "input": t.inputs[0], "output": t.output, "version": t.version}
                for t in transforms
            ],
            *(
                [
                    {
                        "name": v.name,
                        "input": ", ".join(v.inputs),
                        "output": v.output,
                        "version": v.version,
                    }
                    for v in ordered_views
                ]
                if transforms
                else []
            ),
        ]

    def _create_pipeline_row(
        self,
        source: str,
        ext: SourceExtension,
        params: Mapping[str, Any] | None = None,
    ) -> PipelineRow:
        init_state, init_data = ext.new_pipeline(dict(params or {}))
        ctx = self._make_source_ctx(source, init_data)
        view = ext.describe_state(init_state, init_data, ctx)
        row = PipelineRow(
            pipeline_id=self.store.next_pipeline_id(source),
            source=source,
            title=ext.pipeline_title(init_state, init_data),
            extension_name=ext.name,
            extension_version=ext.version,
            state=init_state,
            category=view.category,
            data=init_data,
            l0_refs=[],
        )
        self.store.save_pipeline(row)
        return row

    def _resolve_target(
        self,
        target: str,
        *,
        create_if_missing: bool,
        init_params: Mapping[str, Any] | None = None,
    ) -> tuple[str, SourceExtension, PipelineRow | None]:
        existing = self.store.get_pipeline(target)
        if existing is not None:
            ext = self._require_source(existing.source)
            return existing.source, ext, existing

        ext = self._require_source(target)
        runs = self.store.list_pipelines(source=target)
        if runs:
            active = next((r for r in runs if r.category != "idle"), None)
            return target, ext, (active or runs[0])

        if create_if_missing:
            return target, ext, self._create_pipeline_row(target, ext, init_params)
        return target, ext, None

    def _failure_actions(self, ext: SourceExtension, row: PipelineRow) -> list[ActionSpec]:
        actions: list[ActionSpec] = []
        if row.error_stage and row.error_stage != ext.name and self.store.count_l0(row.source) > 0:
            actions.append(
                ActionSpec(
                    name="retry_downstream",
                    description="Rerun L0 -> L1 and View transforms without re-importing L0",
                )
            )
        actions.append(
            ActionSpec(
                name="resume",
                description=f"Return to step {row.failed_from_state or ext.initial_state!r} preserving saved progress",
            )
        )
        actions.append(
            ActionSpec(
                name="reset",
                description=f"Clear step progress and restart from {ext.initial_state!r}",
            )
        )
        return actions

    def _project_pipeline(self, ext: SourceExtension, row: PipelineRow) -> dict[str, Any]:
        archives: dict[str, dict[str, int]] = {}
        transforms = self._transforms_by_source.get(row.source, [])
        for ref in row.l0_refs:
            rec = self.store.get_l0(ref)
            if rec is None:
                continue
            kind = str(rec.metadata.get("archive_kind") or "")
            group = archives.setdefault(kind, {"count": 0, "bytes": 0, "processed": 0})
            if transforms and all(self.store.is_l0_processed(t.name, ref, t.version) for t in transforms):
                group["processed"] += 1
            group["count"] += 1
            group["bytes"] += rec.size_bytes or 0
        l0_bytes = sum(group["bytes"] for group in archives.values())
        has_data = len(row.l0_refs) > 0

        if row.category == "failed":
            actions = self._failure_actions(ext, row)
            return {
                "pipeline_id": row.pipeline_id,
                "source": row.source,
                "title": row.title or ext.pipeline_title(row.state, row.data),
                "icon": ext.icon or row.source,
                "state": "failed",
                "category": "failed",
                "progress": "failed",
                "failed_from_state": row.failed_from_state,
                "error_stage": row.error_stage,
                "error_version": row.error_version,
                "error_reason": row.error_reason,
                "hint": (
                    f"Failed at {row.error_stage}@{row.error_version}: {row.error_reason}. "
                    "Call inspect for sanitized samples, or call act with resume / retry_downstream / reset."
                ),
                "data": row.data,
                "actions": [a.to_dict() for a in actions],
                "steps": project_source_steps(
                    ext,
                    state=row.state,
                    category="failed",
                    data=row.data,
                    failed_from_state=row.failed_from_state,
                    has_data=has_data,
                ),
                "l0_refs": list(row.l0_refs),
                "l0_count": len(row.l0_refs),
                "l0_bytes": l0_bytes,
                "archives": archives,
                "pipeline": self._source_flow(row.source),
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }

        ctx = self._make_source_ctx(row.source, dict(row.data))
        view = ext.describe_state(row.state, row.data, ctx)
        new_title = ext.pipeline_title(row.state, row.data)
        if view.category != row.category or new_title != row.title:
            row.category = view.category
            row.title = new_title
            if not self.store.read_only:
                self.store.save_pipeline(row)
        return {
            "pipeline_id": row.pipeline_id,
            "source": row.source,
            "title": row.title,
            "icon": ext.icon or row.source,
            "state": row.state,
            "category": view.category,
            "progress": view.progress,
            "hint": view.hint,
            "data": row.data,
            "actions": [a.to_dict() for a in view.actions],
            "steps": project_source_steps(
                ext,
                state=row.state,
                category=view.category,
                data=row.data,
                has_data=has_data,
            ),
            "l0_refs": list(row.l0_refs),
            "l0_count": len(row.l0_refs),
            "l0_bytes": l0_bytes,
            "archives": archives,
            "pipeline": self._source_flow(row.source),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
        }

    def start_pipeline(self, source: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Spawn a brand-new independent ingestion pipeline run for `source`."""
        ext = self._require_source(source)
        row = self._create_pipeline_row(source, ext, params)
        return self._project_pipeline(ext, row)

    def list_pipelines(
        self, source: str | None = None, *, include_connections: bool = False
    ) -> list[dict[str, Any]]:
        if source is not None:
            self._require_source(source)
        out: list[dict[str, Any]] = []
        for row in self.store.list_pipelines(source=source):
            ext = self._sources.get(row.source)
            if ext is None:
                continue
            pipe = self._project_pipeline(ext, row)
            if include_connections:
                pipe["connections"] = project_connections(ext, pipe)
            out.append(pipe)
        if include_connections:
            for name in {pipe["source"] for pipe in out}:
                self._attach_flows(name, [pipe for pipe in out if pipe["source"] == name])
        return out

    @staticmethod
    def _connection_refs(pipe, card, archives) -> set[str]:
        kinds = card["archive_kinds"]
        return {
            ref for ref in pipe["l0_refs"] if ref in archives
            and (not kinds or archives[ref]["kind"] in kinds)
        }

    def connection_scope(self, pipeline_id: str, platform: str) -> tuple[str, frozenset[str]]:
        """Resolve the same archive ownership as the daily connection table."""
        row = self.store.get_pipeline(pipeline_id)
        if row and (ext := self._sources.get(row.source)):
            pipe = self._project_pipeline(ext, row)
            for card in project_connections(ext, pipe):
                if card["platform"] == platform:
                    archives = self.store.processed_archives(row.source)
                    return row.source, frozenset(self._connection_refs(pipe, card, archives))
        raise ValidationError("Unknown connection")

    def reference_location(self, record: L0Record) -> tuple[str, str] | None:
        ext = self._require_source(record.source)
        return ext.reference_location(self._make_source_ctx(record.source, {}), record)

    def connection_activity(self, day: str) -> list[dict[str, Any]]:
        """Return counts only, using the same archive ownership as Data Flow."""
        result = []
        for name, ext in self._sources.items():
            pipes = self.list_pipelines(name)
            if not pipes:
                continue
            archives = self.store.processed_archives(name)
            rows = []
            groups = []
            for pipe in pipes:
                for card in project_connections(ext, pipe):
                    groups.append(self._connection_refs(pipe, card, archives))
                    rows.append({
                        "source": name, "pipeline_id": pipe["pipeline_id"],
                        # Pipeline titles can contain feed addresses. Statistics only needs the source label.
                        "title": ext.title or name, "platform": card["platform"],
                    })
            for row, counts in zip(rows, self.store.connection_counts(name, groups, day=day), strict=True):
                result.append({**row, "counts": counts})
        return result

    def _attach_flows(self, source: str, pipelines: list[dict[str, Any]]) -> None:
        archives = self.store.processed_archives(source)
        groups: list[set[str]] = []
        flows: list[dict[str, Any]] = []
        for pipe in pipelines:
            for card in pipe["connections"]:
                refs = self._connection_refs(pipe, card, archives)
                card.pop("archive_kinds")
                if not refs:
                    continue
                flow: dict[str, Any] = {
                    "count": len(refs),
                    "references": sum(archives[r]["is_reference"] for r in refs),
                    "bytes": sum(archives[r]["size_bytes"] or 0 for r in refs),
                    "latest": max(archives[r]["captured_at"] for r in refs),
                }
                if flow["references"] and len(refs) == 1:
                    record = self.store.get_l0(next(iter(refs)))
                    flow["target"] = self._sources[source].reference_label(record)
                card["flow"] = flow
                # Otherwise the source totals already describe this connection exactly.
                if len(refs) != len(archives):
                    groups.append(refs)
                    flows.append(flow)
        if groups:
            for flow, counts in zip(flows, self.store.connection_counts(source, groups)):
                flow["l1_by_type"] = counts

    def list_sources(self, *, l1_counts: dict[str, dict[str, int]] | None = None) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for source in sorted(self._sources.keys()):
            ext = self._sources[source]
            st = self.status(source)
            counts = self.store.count_l1_by_type(source) if l1_counts is None else l1_counts.get(source, {})
            result.append(
                {
                    "source": source,
                    "title": ext.title or source,
                    "description": ext.description,
                    "icon": ext.icon or source,
                    "group": ext.group,
                    "state": st["state"],
                    "category": st["category"],
                    "progress": st["progress"],
                    "hint": st["hint"],
                    "actions": st["actions"],
                    "steps": st["steps"],
                    "pipeline_count": self.store.count_pipelines(source),
                    "l0_count": self.store.count_l0(source),
                    "l0_bytes": self.store.sum_l0_bytes(source),
                    "l1_count": sum(counts.values()),
                    "l1_by_type": counts.copy(),
                    "pipeline": self._source_flow(source),
                }
            )
        return result

    def status(self, target: str) -> dict[str, Any]:
        source, ext, row = self._resolve_target(target, create_if_missing=False)
        if row is not None:
            return self._project_pipeline(ext, row)

        init_data: dict[str, Any] = {}
        ctx = self._make_source_ctx(source, init_data)
        view = ext.describe_state(ext.initial_state, init_data, ctx)
        return {
            "pipeline_id": None,
            "source": source,
            "title": ext.pipeline_title(ext.initial_state, init_data),
            "icon": ext.icon or source,
            "state": ext.initial_state,
            "category": view.category,
            "progress": view.progress,
            "hint": view.hint,
            "data": init_data,
            "actions": [a.to_dict() for a in view.actions],
            "steps": project_source_steps(
                ext,
                state=ext.initial_state,
                category=view.category,
                data=init_data,
                has_data=False,
            ),
        }

    def act(self, target: str, action: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        clean_params = dict(params or {})
        source, ext, row = self._resolve_target(
            target,
            create_if_missing=True,
            init_params=clean_params,
        )
        assert row is not None

        if row.category == "failed":
            allowed = {a.name for a in self._failure_actions(ext, row)}
            if action not in allowed:
                raise ValidationError(
                    f"Pipeline {row.pipeline_id!r} is in 'failed' category; allowed recovery actions: {sorted(allowed)}"
                )
            if action == "reset":
                init_state, init_data = ext.new_pipeline({k: v for k, v in row.data.items() if k != "_failed_step"})
                row.state = init_state
                row.data = init_data
                ctx = self._make_source_ctx(source, row.data)
                row.category = ext.describe_state(row.state, row.data, ctx).category
                row.title = ext.pipeline_title(row.state, row.data)
                self._clear_failure(row)
                self.store.save_pipeline(row)
                return self._project_pipeline(ext, row)

            if action == "resume":
                resume_state = row.failed_from_state or ext.initial_state
                ctx = self._make_source_ctx(source, dict(row.data))
                view = ext.describe_state(resume_state, row.data, ctx)
                row.state = resume_state
                row.category = view.category
                self._clear_failure(row)
                self.store.save_pipeline(row)
                return self._project_pipeline(ext, row)

            if action == "retry_downstream":
                resume_state = row.failed_from_state or row.state
                ctx = self._make_source_ctx(source, dict(row.data))
                view = ext.describe_state(resume_state, row.data, ctx)
                row.state = resume_state
                row.category = view.category
                self._clear_failure(row)
                self.store.save_pipeline(row)
                return self._cascade_from_source(source, ext, row)

        pre_state = row.state
        work_data = dict(row.data)

        def persist_intermediate(intermediate_state: str) -> None:
            tmp_ctx = self._make_source_ctx(source, work_data)
            inter_view = ext.describe_state(intermediate_state, work_data, tmp_ctx)
            row.state = intermediate_state
            row.category = inter_view.category
            row.data = dict(work_data)
            row.title = ext.pipeline_title(intermediate_state, work_data)
            self.store.save_pipeline(row)

        ctx = self._make_source_ctx(
            source, work_data, on_transition=persist_intermediate, pipeline_refs=row.l0_refs,
        )
        current_view = ext.describe_state(pre_state, work_data, ctx)
        allowed_actions = {a.name for a in current_view.actions}
        if action not in allowed_actions:
            raise ValidationError(
                f"Action {action!r} is not allowed in state {pre_state!r}; allowed: {sorted(allowed_actions)}"
            )

        try:
            next_state = ext.act(ctx, pre_state, action, clean_params)
            next_view = ext.describe_state(next_state, ctx.data, ctx)
        except Exception as exc:
            for ref in ctx.written_l0_refs:
                if ref not in row.l0_refs:
                    row.l0_refs.append(ref)
            # Resume from the safe action boundary, but show the checkpoint that failed.
            if row.state != pre_state:
                work_data["_failed_step"] = row.state
            self._record_failure(
                row,
                failed_from_state=pre_state,
                data=ctx.data,
                stage_ext=ext,
                exc=exc,
            )
            return self._project_pipeline(ext, row)

        for ref in ctx.written_l0_refs:
            if ref not in row.l0_refs:
                row.l0_refs.append(ref)
        row.state = next_state
        row.category = next_view.category
        row.data = dict(ctx.data)
        row.title = ext.pipeline_title(next_state, ctx.data)
        row.extension_name = ext.name
        row.extension_version = ext.version
        self._clear_failure(row)
        self.store.save_pipeline(row)
        self.store.record_extension_run(ext.name, ext.version)

        if ctx.wrote_l0:
            return self._cascade_from_source(source, ext, row)
        return self._project_pipeline(ext, row)

    def _cascade_from_source(
        self,
        source: str,
        source_ext: SourceExtension,
        row: PipelineRow,
    ) -> dict[str, Any]:
        transforms = self._transforms_by_source.get(source, [])
        for t_ext in transforms:
            try:
                with self.store.transaction():
                    prev_ver = self.store.get_extension_version(t_ext.name)
                    if prev_ver is not None and prev_ver != t_ext.version:
                        self.store.reset_transform(t_ext.name, source)
                    t_ctx = self._make_transform_ctx(source, t_ext, row.l0_refs if prev_ver == t_ext.version else None)
                    t_ext.run(t_ctx)
                if t_ctx.stats:
                    row.data["stats"] = t_ctx.stats
                    self.store.save_pipeline(row)
                self.store.record_extension_run(t_ext.name, t_ext.version)
            except Exception as exc:
                self._record_failure(
                    row,
                    failed_from_state=row.state,
                    data=row.data,
                    stage_ext=t_ext,
                    exc=exc,
                )
                return self._project_pipeline(source_ext, row)

        for view_name, v_ext in self._sort_views(self._views):
            try:
                v_ctx = self._make_view_ctx(view_name, v_ext, reset=True)
                v_ext.run(v_ctx)
                self.store.record_extension_run(v_ext.name, v_ext.version)
            except Exception as exc:
                self._record_failure(
                    row,
                    failed_from_state=row.state,
                    data=row.data,
                    stage_ext=v_ext,
                    exc=exc,
                )
                return self._project_pipeline(source_ext, row)

        return self._project_pipeline(source_ext, row)

    def _record_failure(
        self,
        row: PipelineRow,
        *,
        failed_from_state: str,
        data: dict[str, Any],
        stage_ext: BaseExtension,
        exc: Exception,
    ) -> None:
        row.category = "failed"
        row.state = "failed"
        row.failed_from_state = failed_from_state
        row.data = dict(data)
        row.error_stage = stage_ext.name
        row.error_version = stage_ext.version
        if isinstance(exc, IngestionError):
            row.error_reason = exc.reason
            row.error_sample = exc.sample
        else:
            row.error_reason = f"{type(exc).__name__}: {exc}"
            row.error_sample = None
        self.store.save_pipeline(row)

    @staticmethod
    def _clear_failure(row: PipelineRow) -> None:
        row.data.pop("_failed_step", None)
        row.failed_from_state = None
        row.error_stage = None
        row.error_version = None
        row.error_reason = None
        row.error_sample = None

    def inspect(self, target: str) -> dict[str, Any]:
        source, ext, row = self._resolve_target(target, create_if_missing=False)
        recent_l0 = [
            {
                "ref": r.ref,
                "captured_at": r.captured_at,
                "filename": r.filename,
                "mime_type": r.mime_type,
                "size_bytes": r.size_bytes,
            }
            for r in self.store.list_l0(source)[-3:]
        ]
        if row is None:
            return {
                "pipeline_id": None,
                "source": source,
                "state": ext.initial_state,
                "category": "waiting",
                "failed_from_state": None,
                "failure": None,
                "l0_recent": recent_l0,
                "l1_counts": self.store.count_l1_by_type(source),
            }
        return {
            "pipeline_id": row.pipeline_id,
            "source": source,
            "state": row.state,
            "category": row.category,
            "failed_from_state": row.failed_from_state,
            "failure": (
                {
                    "extension": row.error_stage,
                    "version": row.error_version,
                    "reason": row.error_reason,
                    "sample": row.error_sample,
                }
                if row.error_reason
                else None
            ),
            "l0_recent": recent_l0,
            "l1_counts": self.store.count_l1_by_type(source),
        }

    # --- Selective Recomputation (ADR-0003, ADR-0006) ---

    def recompute(self, *, force: bool = False) -> dict[str, list[str]]:
        """Re-execute transforms and views whose version changed (or all when force=True)."""
        reran_transforms: list[str] = []
        reran_views: list[str] = []

        for source, transforms in sorted(self._transforms_by_source.items()):
            if self.store.count_l0(source) == 0:
                continue
            for t_ext in transforms:
                recorded = self.store.get_extension_version(t_ext.name)
                if force or recorded != t_ext.version:
                    with self.store.transaction():
                        self.store.reset_transform(t_ext.name, source)
                        t_ext.run(self._make_transform_ctx(source, t_ext))
                    self.store.record_extension_run(t_ext.name, t_ext.version)
                    reran_transforms.append(f"{t_ext.name}@{t_ext.version}")

        rebuilt_view_names: set[str] = set()
        for view_name, v_ext in self._sort_views(self._views):
            recorded = self.store.get_extension_version(v_ext.name)
            reads_l1 = any(i == "L1" or i.startswith("L1:") for i in v_ext.inputs)
            upstream_rebuilt = any(
                i.startswith("View:") and i.removeprefix("View:") in rebuilt_view_names
                for i in v_ext.inputs
            )
            needs_rebuild = (
                force
                or recorded != v_ext.version
                or (bool(reran_transforms) and reads_l1)
                or upstream_rebuilt
            )
            if needs_rebuild:
                v_ctx = self._make_view_ctx(view_name, v_ext, reset=True)
                v_ext.run(v_ctx)
                self.store.record_extension_run(v_ext.name, v_ext.version)
                rebuilt_view_names.add(view_name)
                reran_views.append(f"{v_ext.name}@{v_ext.version}")

        return {
            "transforms": reran_transforms,
            "views": reran_views,
        }

    # --- Consumption Tool Routing (ADR-0005, ADR-0006) ---

    def list_tools(self) -> list[dict[str, str]]:
        return [
            {"tool": name, "view": f"View:{view_name}"}
            for name, (view_name, _) in sorted(self._tools.items())
        ]

    def call_tool(self, tool_name: str, **kwargs: Any) -> Any:
        if tool_name not in self._tools:
            raise ValidationError(f"Unknown consumption tool: {tool_name!r}")
        # A live read (including get on a not-yet-ingested ID) must never rebuild the index.
        live = kwargs.get("live") is True
        if tool_name == "get" and not live and isinstance(kwargs.get("id"), str):
            source = kwargs["id"].partition(":")[0]
            if any(type(t).read_live is not TransformExtension.read_live
                   for t in self._transforms_by_source.get(source, [])):
                live = self.store.get_l1(kwargs["id"]) is None
        if not live:
            self.recompute(force=False)
        view_name, fn = self._tools[tool_name]
        v_ext = self._views[view_name]
        v_ctx = self._make_view_ctx(view_name, v_ext, reset=False)
        return fn(v_ctx, **kwargs)
