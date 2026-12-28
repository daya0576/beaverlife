"""Minimal Web UI (Life Tracker) and dynamic Agent onboarding Markdown server."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import date, datetime
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shlex
import shutil
import sys
from threading import Lock
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlparse

from beaverlife import __version__
from beaverlife.core.activity import ActivityCache, Statistics, database_revision, day_filter, latest_l1, sample_l1
from beaverlife.core.extension import (
    BaseExtension,
    SourceExtension,
    TransformExtension,
    ViewExtension,
    project_source_steps,
)
from beaverlife.core.kernel import Kernel, resolve_home
from beaverlife.core.models import ValidationError
from beaverlife.core.store import Store
from beaverlife.demo import demo_page
from beaverlife.extensions import register_builtin_extensions
from beaverlife.live import attach_live_days

REPO_URL = "https://github.com/daya0576/beaverlife"
_WELCOME_SOURCE_RE = re.compile(r"^/welcome/([a-z0-9][a-z0-9_-]*)\.md$")

_STATIC = Path(__file__).with_name("static")
_ASSETS = {
    **{path: ("index.html", "text/html") for path in ("/", "/index.html", "/statistics", "/connections", "/flow")},
    "/static/style.css": ("style.css", "text/css"),
    **{f"/static/{name}.js": (f"{name}.js", "text/javascript") for name in ("app", "format", "heatmap", "samples", "flow", "demo")},
}


_SLOW_REQUEST_SECONDS = 0.4
_LOG_ROUTES = {
    *_ASSETS, "/demo", "/demo/", "/welcome.md", "/api/sources", "/api/flow",
    "/api/activity", "/api/statistics", "/api/statistics/connections", "/api/samples",
}


class _SourceCountsCache:
    """Share only aggregate counts, never live pipeline state or credentials."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._key = None
        self._counts: dict[str, dict[str, int]] = {}

    def get(self, store: Store) -> dict[str, dict[str, int]]:
        with self._lock:
            key = database_revision(store.db_path)
            if key != self._key:
                self._counts = store.count_l1_by_source()
                self._key = key
            return self._counts


class _CatalogCollector:
    """In-memory extension collector for first-run preview without touching disk."""

    def __init__(self) -> None:
        self.sources: dict[str, SourceExtension] = {}
        self.transforms_by_source: dict[str, list[TransformExtension]] = {}
        self.views: list[ViewExtension] = []

    def register(self, ext: BaseExtension) -> None:
        if isinstance(ext, SourceExtension):
            source_name = ext.inputs[0].split(":", 1)[1]
            self.sources[source_name] = ext
        elif isinstance(ext, TransformExtension):
            for item in ext.inputs:
                if item.startswith("L0:"):
                    src = item.split(":", 1)[1]
                    self.transforms_by_source.setdefault(src, []).append(ext)
        elif isinstance(ext, ViewExtension):
            self.views.append(ext)


class _ReadOnlySourceContextStub:
    """No-op context passed to describe_state during uninitialized first-run preview."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.credentials: dict[str, str] = {}
        self.data: dict[str, Any] = {}
        self.wrote_l0 = False


def detect_cli_command(home_override: Path | str | None = None) -> str:
    binary = shutil.which("beaverlife")
    base = "beaverlife" if binary else f"{shlex.quote(sys.executable)} -m beaverlife"
    if home_override is not None:
        resolved = Path(home_override).expanduser().resolve()
        return f"{base} --home {shlex.quote(str(resolved))}"
    return base


def build_snapshot(
    home: Path | str | None = None,
    *,
    config_path: Path | str | None = None,
    read_only: bool = False,
    counts_cache: _SourceCountsCache | None = None,
) -> dict[str, Any]:
    """Build a live catalog and state snapshot without creating files on first run."""
    res = resolve_home(home, config_path=config_path)
    if not res.initialized or (read_only and not (res.home / "core.db").is_file()):
        collector = _CatalogCollector()
        register_builtin_extensions(collector)  # type: ignore[arg-type]
        sources: list[dict[str, Any]] = []
        for source_name in sorted(collector.sources.keys()):
            ext = collector.sources[source_name]
            view = ext.describe_state(
                ext.initial_state,
                {},
                _ReadOnlySourceContextStub(source_name),  # type: ignore[arg-type]
            )
            transforms = collector.transforms_by_source.get(source_name, [])
            pipeline = [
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
                        for v in collector.views
                    ]
                    if transforms
                    else []
                ),
            ]
            sources.append(
                {
                    "source": source_name,
                    "title": ext.title or source_name,
                    "description": ext.description,
                    "icon": ext.icon or source_name,
                    "group": ext.group,
                    "state": ext.initial_state,
                    "category": view.category,
                    "progress": view.progress,
                    "hint": view.hint,
                    "actions": [a.to_dict() for a in view.actions],
                    "steps": project_source_steps(
                        ext,
                        state=ext.initial_state,
                        category=view.category,
                        has_data=False,
                    ),
                    "archives": [],
                    "l0_count": 0,
                    "l0_bytes": 0,
                    "l1_count": 0,
                    "l1_by_type": {},
                    "pipeline": pipeline,
                }
            )
        return {
            "app_name": "Life Tracker",
            "repo_url": REPO_URL,
            "version": __version__,
            "initialized": False,
            "origin": res.origin,
            "home": str(res.home),
            "config_path": str(res.config_path),
            "totals": {
                "l0_archives": 0,
                "l0_references": 0,
                "l0_bytes": 0,
                "l1_records": 0,
                "l1_by_type": {},
            },
            "sources": sources,
            "pipelines": [],
        }

    kernel = Kernel(home=res.home, read_only=read_only)
    try:
        register_builtin_extensions(kernel)
        references = kernel.store.count_references()
        counts = counts_cache.get(kernel.store) if counts_cache else kernel.store.count_l1_by_source()
        totals: Counter[str] = Counter()
        for by_type in counts.values():
            totals.update(by_type)
        sources = kernel.list_sources(l1_counts=counts)
        for source in sources:
            source["archives"] = kernel.store.archive_summary(source["source"])
        return {
            "app_name": "Life Tracker",
            "repo_url": REPO_URL,
            "version": __version__,
            "initialized": True,
            "origin": res.origin,
            "home": str(kernel.home),
            "config_path": str(res.config_path),
            "totals": {
                "l0_archives": kernel.store.count_l0() - references,
                "l0_references": references,
                "l0_bytes": kernel.store.sum_l0_bytes(),
                "l1_records": totals.total(),
                "l1_by_type": dict(totals),
            },
            "sources": sources,
            "pipelines": kernel.list_pipelines(include_connections=read_only),
        }
    finally:
        kernel.close()


def render_welcome_markdown(
    snapshot: dict[str, Any],
    *,
    source: str | None = None,
    cli_cmd: str = "beaverlife",
) -> str:
    """Render task-oriented Agent onboarding Markdown for first-run and live ingestion."""
    target_src: dict[str, Any] | None = None
    if source is not None:
        for item in snapshot["sources"]:
            if item["source"] == source:
                target_src = item
                break
        if target_src is None:
            raise ValidationError(f"Unknown ingestion source: {source!r}")

    initialized = bool(snapshot["initialized"])
    title = target_src["title"] if target_src else "personal data"
    src_id = target_src["source"] if target_src else "<source>"

    lines = [
        f"# Life Tracker — {title} Ingestion Guide" if target_src else "# Life Tracker — Agent Onboarding Guide",
        "",
        "> For AI agents (Claude Code, Pi, Codex, Cursor): read this file end-to-end before running commands. "
        "Communicate with the user concisely in their language, pause whenever human action or confirmation is needed, "
        "and never ask for passwords or API keys in chat.",
        "",
        "## Step 1 — Environment & First-Run Storage Check",
        "",
    ]

    if not initialized:
        lines.extend(
            [
                "**Status:** First run — storage directory has NOT been initialized yet.",
                "",
                f"1. Check `{cli_cmd}` (`command -v beaverlife`). If `beaverlife` is not installed on this machine yet, install it first (`uv tool install git+{REPO_URL}.git`, using Python 3.14+ when available for native zstd support).",
                "2. Inspect free disk space and mounted external drives (`df -h`; check `/Volumes` on macOS or `/mnt` on Linux).",
                "3. Ask the user where to store `beaverlife` data. Explain briefly that raw `L0` archives (especially WeChat backups) are kept permanently and can reach tens of GBs, so an external SSD is recommended when available.",
                "4. Once the user confirms `<data_dir>`, initialize and persist the storage path:",
                "",
                "```bash",
                f'{cli_cmd} init "<data_dir>"',
                "```",
            ]
        )
    else:
        totals = snapshot["totals"]
        lines.extend(
            [
                f"**Status:** Storage is initialized at `{snapshot['home']}` "
                f"({totals['l0_archives']} L0 archives, {totals['l0_references']} references, "
                f"{totals['l1_records']} L1 records). "
                f"Verify `{cli_cmd} welcome --json` on your local machine; if `initialized` is `false` locally, inspect disk space (`df -h`), ask the user to choose `<data_dir>`, and run `{cli_cmd} init \"<data_dir>\"` first.",
            ]
        )

    lines.extend(
        [
            "",
            f"## Step 2 — Drive `{src_id}` Ingestion State Machine",
            "",
        ]
    )

    if target_src is not None:
        step_chain = " -> ".join(
            f"{s['label']} ({s['status']})" for s in target_src.get("steps", [])
        )
        flow_chain = " -> ".join(
            f"{p['name']}@{p['version']}" for p in target_src.get("pipeline", [])
        )
        lines.extend(
            [
                f"- **Source:** `{src_id}` ({target_src['description']})",
                *([f"- **Pipeline:** `{flow_chain}`"] if flow_chain else []),
                *([f"- **State machine:** {step_chain}"] if step_chain else []),
                f"- **Current state:** `{target_src['state']}` (`{target_src['category']}`, progress `{target_src['progress']}`)",
                f"- **Current hint:** {target_src['hint']}",
                "",
            ]
        )

    if src_id in ("apple-mail", "imessage"):
        lines.extend([
            "Confirm local access, source scope and UI visibility first. Import and sync reference the original "
            "library instead of copying it. Normalized records persist, but deleted originals cannot be replayed. "
            "To query current local data without syncing, use "
            f"`{cli_cmd} search --source {src_id} --live` (default: last 24 hours).",
            "",
        ])

    if src_id == "pi":
        lines.extend([
            "Confirm private scope first. Use one pipeline per device under the Pi connection. The default is ~/.pi/agent/sessions "
            "on the service host. Choose a non-sensitive public label. Only user text and completed assistant "
            "replies are indexed. They can include secrets. The UI omits conversation samples; CLI search and "
            "get can read them. Treat assistant replies as generated text, not evidence of user statements.",
            "For a different machine, run `python -m beaverlife.pi_export <new-private-directory>` there. "
            "Transfer only that directory over a trusted private channel to a dedicated directory on the "
            "service host. Set path to the directory containing portable/. Refresh the export before syncing. "
            "Originals stay on the source device. Removing a session does not erase indexed messages.",
            "",
        ])

    if src_id == "web":
        lines.extend([
            "Check existing pages first. Use one connection per final HTTPS URL without secrets or fragments. "
            "Public mode stores the original HTML; it does not follow redirects or run scripts.",
            "For a rendered page use `-p mode=browser`. Confirm the scope and UI access before importing private "
            "content. Have the user log in locally if needed. Verify the final URL and main content, then pipe "
            "only a UTF-8 JSON object with string fields `url`, `title`, `text` to import or sync on stdin. "
            "Never send cookies, credentials, private HTML or login screens. Snapshots are permanent.",
            "",
        ])

    if src_id == "immich":
        lines.extend([
            "Confirm the timeline library scope and UI access before importing. The reference points to the Immich timeline; "
            "anyone who can reach the UI can inspect record samples. Use a trusted server (prefer HTTPS) and a read-only "
            "key for asset reads. Downloads are required only to retrieve originals.",
            f"Enter the server URL with `{cli_cmd} auth set immich url` and the key with "
            f"`{cli_cmd} auth set immich api_key` locally. Never paste credentials into prompts or parameters.",
            "Use import, then sync by pipeline ID. Both read timeline metadata without archiving it. Use search --live --source immich for recent media.",
            "",
        ])

    lines.extend(
        [
            "Each ingestion run is an independent persisted pipeline instance. Start a new pipeline run (or inspect existing ones) strictly through the CLI:",
            "",
            "```bash",
            f"{cli_cmd} pipelines --source {src_id}",
            f"{cli_cmd} start {src_id}" + {
                "wechat": " [-p mode=history|live]",
                "rss": " -p url=<public-https-feed>",
                "pi": " [-p path=<sessions-directory>] [-p label=<device>]",
                "web": " -p url=<https-page> [-p mode=browser]",
            }.get(src_id, ""),
            f"{cli_cmd} status <pipeline_id>",
            f"{cli_cmd} act <pipeline_id> <action> [-p key=value]",
            f"{cli_cmd} inspect <pipeline_id>",
            "```",
            "",
            "1. Run `status` and translate `hint` into clear, friendly instructions for the user.",
            "2. Wait for the user's confirmation whenever physical or local action is needed (for example, connecting an iPhone and finishing an **unencrypted** Finder backup, or running `"
            + f"{cli_cmd} auth set {src_id} <key>"
            + "` locally in their own terminal).",
            "3. Invoke only actions listed in `actions` until `category` reaches `idle`.",
            "4. If `category` becomes `failed`, run `inspect` for diagnostics and sanitized samples, and prefer `resume` or `retry_downstream` over `reset` so completed steps are preserved.",
            "",
            "## Step 3 — Verify & Optional Discovery Pointer",
            "",
            (f"1. Once `{src_id}` reaches `idle`, verify with search only. "
             "Do not fetch originals with get unless explicitly requested."
             if src_id == "immich" else
             f"1. Once `{src_id}` reaches `idle`, run a quick verification search and fetch one record:"),
            "",
            "```bash",
            f'{cli_cmd} search "" --source {src_id} --limit 5',
            *([] if src_id == "immich" else [f'{cli_cmd} get "<id>" --context 3']),
            "```",
            "",
            "2. Report the imported record counts to the user.",
            "3. If this is the user's first imported source, ask once whether they want a 1-line pointer added to their agent instruction file (`AGENTS.md` or `CLAUDE.md`) so future chats automatically search `beaverlife`:",
            "",
            "```markdown",
            f"- When asked about personal history (chats, contacts, photos, reports) or importing personal data, run `{cli_cmd}` first.",
            "```",
            "",
            "## Agent Rules",
            "",
            "1. **Two-Step Consumption:** Always run `search` for candidate IDs and snippets first, then `get <id>` for full content, thread context, or materialized binary `blob_path`.",
            "2. **Credential Boundary:** Never accept or pass passwords, tokens, or API keys in chat; always ask the user to run `auth set` locally.",
            "3. **Self-Evolution (ADR-0007):** On any failure, data defect, unknown format, slow query, missing capability, or user complaint (quote exact user words), do **not** modify `beaverlife` code directly. Propose creating a GitHub issue; once the user agrees, deduplicate against existing issues and include Type, Symptom, sanitized Sample from `inspect`, and Scope (extension name + version).",
            "",
        ]
    )
    return "\n".join(lines)


def _connection_previews() -> dict[str, list[dict[str, Any]]]:
    """Show fresh import paths, independent of any existing pipeline's progress."""
    collector = _CatalogCollector()
    register_builtin_extensions(collector)  # type: ignore[arg-type]
    previews = {}
    for name, ext in collector.sources.items():
        paths = []
        for spec in ext.connections_for(ext.initial_state, {}):
            steps = [{"label": step.label} for step in spec.steps]
            if spec.records_label:
                steps.append({"label": spec.records_label})
            paths.append({"platform": spec.platform, "steps": steps})
        previews[name] = paths
    return previews


def _public_samples(rows):
    # This HTTP service has no authentication. Also filter cross-source requests.
    return [row for row in rows if row["source"] != "pi"]


def _reference_rows(kernel: Kernel, source: str, rows) -> list[dict[str, Any]]:
    # A device label describes the origin, not necessarily the host serving its files.
    devices = {}
    if source == "pi":
        for pipe in kernel.store.list_pipelines(source):
            for ref in pipe.l0_refs:
                devices[ref] = pipe.data.get("label")

    result = []
    for row in rows:
        record = kernel.store.get_l0(row["ref"])
        if not record or not record.external_uri:
            continue
        host, path = kernel.reference_location(record) or (None, None)
        item = {"ref": record.ref, "captured_at": record.captured_at, "host": host, "path": path}
        if devices.get(record.ref):
            item["device"] = devices[record.ref]
        result.append(item)
    return result


def _flow_rows(home: Path, query: dict[str, list[str]]) -> list[dict[str, Any]]:
    if "type" not in query or any(len(v) != 1 for k, v in query.items() if k != "kind"):
        raise ValidationError("Select one flow node")
    kind = query["type"][0]
    filters = set(query) - {"type"}
    source = ""
    refs = None
    with closing(Kernel(home, read_only=True)) as kernel:
        if kind == "Reference" or filters == {"pipeline", "platform"}:
            register_builtin_extensions(kernel)
        if filters == {"pipeline", "platform"}:
            source, refs = kernel.connection_scope(query["pipeline"][0], query["platform"][0])
        elif filters in ({"source"}, {"source", "kind"}) and query["source"][0]:
            source = query["source"][0]
            if "kind" in query:
                # Legacy imports may have an archive node but no pipeline.
                archives = kernel.store.processed_archives(source)
                refs = frozenset(ref for ref, row in archives.items() if row["kind"] in query["kind"])
        elif filters:
            raise ValidationError("Invalid flow filters")

        if kind in ("Archive", "Reference"):
            if refs is None:
                raise ValidationError("Select an input node")
            archives = kernel.store.processed_archives(source)
            # Never expose blob paths, external URIs or raw archive metadata.
            fields = ("ref", "kind", "captured_at", "size_bytes")
            rows = [
                row for ref, row in archives.items()
                if ref in refs and (kind == "Archive" or row["is_reference"])
            ]
            rows.sort(key=lambda row: row["captured_at"], reverse=True)
            if kind == "Reference":
                return _reference_rows(kernel, source, rows[:10])
            return [{key: row[key] for key in fields} for row in rows[:10]]
    return _public_samples(latest_l1(home, kind, source=source, refs=refs))


def create_ui_server(
    host: str = "127.0.0.1",
    port: int = 7780,
    *,
    home: Path | str | None = None,
    config_path: Path | str | None = None,
    cli_cmd: str | None = None,
) -> ThreadingHTTPServer:
    """Serve packaged files and read-only, same-origin APIs."""
    resolved_cli = cli_cmd or detect_cli_command(home)
    activity = ActivityCache()
    counts_cache = _SourceCountsCache()
    previews = _connection_previews()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, mime: str, body: bytes, status: int = 200, *, static: bool = False) -> None:
            etag = None
            if static:
                etag = f'"{hashlib.sha256(body).hexdigest()}"'
                if self.headers.get("If-None-Match") == etag:
                    status = HTTPStatus.NOT_MODIFIED
            self._status = status
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-cache" if static else "no-store")
            if etag:
                self.send_header("ETag", etag)
            if mime == "text/html":
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
                )
            if status != HTTPStatus.NOT_MODIFIED:
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if status != HTTPStatus.NOT_MODIFIED:
                self.wfile.write(body)

        def _json(self, data: object, status: int = 200) -> None:
            self._send("application/json", json.dumps(data, ensure_ascii=False).encode(), status)

        def do_GET(self) -> None:  # noqa: N802
            start = monotonic()
            self._status = 500
            try:
                self._serve_get()
            finally:
                elapsed = monotonic() - start
                if elapsed >= _SLOW_REQUEST_SECONDS:
                    # Never log raw request targets, query values, or client addresses.
                    route = self.path.partition("?")[0]
                    if route not in _LOG_ROUTES:
                        route = "/welcome/:source.md" if _WELCOME_SOURCE_RE.fullmatch(route) else "other"
                    stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
                    print(f"{stamp} slow_request GET {route} status={self._status} elapsed_ms={elapsed * 1000:.0f}",
                          file=sys.stderr, flush=True)

        def _serve_get(self) -> None:
            try:
                parsed = urlparse(self.path)
                path = parsed.path
                if path in ("/demo", "/demo/"):
                    self._send("text/html", demo_page(previews), static=True)
                    return
                if path in _ASSETS:
                    name, mime = _ASSETS[path]
                    self._send(mime, (_STATIC / name).read_bytes(), static=True)
                    return

                if path.startswith("/api/") and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
                    self._json({"error": "Forbidden"}, HTTPStatus.FORBIDDEN)
                    return

                if path == "/api/flow":
                    res = resolve_home(home, config_path=config_path)
                    if not res.initialized or not (res.home / "core.db").is_file():
                        self._json([])
                    else:
                        self._json(_flow_rows(res.home, parse_qs(parsed.query, keep_blank_values=True)))
                    return

                if path == "/api/statistics/connections":
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    if set(query) != {"day"} or len(query["day"]) != 1:
                        raise ValidationError("Select one day")
                    day = query["day"][0]
                    day_filter(day)
                    res = resolve_home(home, config_path=config_path)
                    if not res.initialized or not (res.home / "core.db").is_file():
                        self._json([])
                        return
                    with closing(Kernel(res.home, read_only=True)) as kernel:
                        register_builtin_extensions(kernel)
                        self._json(kernel.connection_activity(day))
                    return
                if path in ("/api/activity", "/api/statistics", "/api/samples"):
                    res = resolve_home(home, config_path=config_path)
                    if path == "/api/statistics":
                        query = parse_qs(parsed.query, keep_blank_values=True)
                        if not res.initialized:
                            stats = Statistics()
                        elif not query:
                            stats = activity.statistics(res.home)
                        elif set(query) == {"pipeline", "platform"} and all(len(v) == 1 for v in query.values()):
                            with closing(Kernel(res.home, read_only=True)) as kernel:
                                register_builtin_extensions(kernel)
                                scope = kernel.connection_scope(query["pipeline"][0], query["platform"][0])
                            stats = activity.statistics(res.home, scope=scope)
                        else:
                            raise ValidationError("Select one connection")
                        self._json({"today": date.today().isoformat(), "daily": stats.daily, "totals": stats.totals})
                        return
                    if path == "/api/activity":
                        self._json(activity.get(res.home) if res.initialized else {})
                        return
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    if set(query) - {"day", "type", "source"} or any(len(v) != 1 for v in query.values()):
                        raise ValidationError("Invalid sample filters")
                    self._json(_public_samples(sample_l1(
                        res.home if res.initialized else None,
                        day=query.get("day", [""])[0],
                        kind=query.get("type", [""])[0],
                        source=query.get("source", [""])[0],
                    )))
                    return

                match = _WELCOME_SOURCE_RE.fullmatch(path)
                if path not in ("/api/sources", "/welcome.md") and not match:
                    self._json({"error": "NotFound"}, HTTPStatus.NOT_FOUND)
                    return
                snap = build_snapshot(home, config_path=config_path, read_only=True, counts_cache=counts_cache)
                if path == "/api/sources":
                    for source in snap["sources"]:
                        source["previews"] = previews[source["source"]]
                    if snap["initialized"]:
                        attach_live_days(Path(snap["home"]), snap["pipelines"], date.today())
                    for pipeline in snap["pipelines"]:
                        pipeline.pop("data", None)
                        pipeline.pop("l0_refs", None)
                    self._json(snap)
                    return
                try:
                    md = render_welcome_markdown(snap, source=match[1] if match else None, cli_cmd=resolved_cli)
                except ValidationError as exc:
                    self._json({"error": "NotFound", "message": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                self._send("text/markdown", md.encode())
            except ValidationError as exc:
                self._json({"error": "InvalidRequest", "message": str(exc)}, HTTPStatus.BAD_REQUEST)
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception as exc:  # Avoid disclosing local paths and record contents.
                self._json({"error": type(exc).__name__}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return ThreadingHTTPServer((host, port), Handler)
