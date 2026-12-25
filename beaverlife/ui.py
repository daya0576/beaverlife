"""Minimal Web UI (Life Tracker) and dynamic Agent onboarding Markdown server."""

from __future__ import annotations

from html import escape as html_escape
import hashlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Any
from urllib.parse import quote, urlparse

from beaverlife import __version__
from beaverlife.core.extension import (
    BaseExtension,
    SourceExtension,
    TransformExtension,
    ViewExtension,
    project_source_steps,
)
from beaverlife.core.kernel import Kernel, resolve_home
from beaverlife.core.models import VALID_PRIMITIVE_TYPES, ValidationError
from beaverlife.extensions import register_builtin_extensions

REPO_URL = "https://github.com/daya0576/beaverlife"
_WELCOME_SOURCE_RE = re.compile(r"^/welcome/([a-z0-9][a-z0-9_-]*)\.md$")

_PRIMITIVE_ICONS: dict[str, str] = {
    "Message": '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
    "Document": '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
    "Media": '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
    "Entity": '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
}

_SOURCE_ICONS: dict[str, str] = {
    "wechat": '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.2 4C5.22 4 2 6.69 2 10c0 1.89 1.05 3.57 2.7 4.67l-.68 2.05a.35.35 0 0 0 .5.42l2.36-1.36c.74.19 1.52.29 2.32.29.31 0 .62-.02.92-.05A5.46 5.46 0 0 1 9.8 14.2c0-3.22 3.13-5.82 7-5.82.19 0 .38.01.57.02C16.59 5.86 13.23 4 9.2 4Zm-2.4 3.9a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Zm4.8 0a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Z"/><path d="M16.8 9.6c-3.31 0-6 2.24-6 5s2.69 5 6 5c.66 0 1.3-.09 1.9-.25l1.94 1.12a.3.3 0 0 0 .43-.35l-.56-1.69C21.89 17.51 22.8 16.12 22.8 14.6c0-2.76-2.69-5-6-5Zm-2 2.95a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Zm4 0a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Z"/></svg>',
    "photo": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
    "document": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
    "default": '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"/></svg>',
}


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
) -> dict[str, Any]:
    """Build a live catalog and state snapshot without creating files on first run."""
    res = resolve_home(home, config_path=config_path)
    if not res.initialized:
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
                "l0_bytes": 0,
                "l1_records": 0,
                "l1_by_type": {},
            },
            "sources": sources,
            "pipelines": [],
        }

    kernel = Kernel(home=res.home)
    try:
        register_builtin_extensions(kernel)
        return {
            "app_name": "Life Tracker",
            "repo_url": REPO_URL,
            "version": __version__,
            "initialized": True,
            "origin": res.origin,
            "home": str(kernel.home),
            "config_path": str(res.config_path),
            "totals": {
                "l0_archives": kernel.store.count_l0(),
                "l0_bytes": kernel.store.sum_l0_bytes(),
                "l1_records": kernel.store.count_l1(),
                "l1_by_type": kernel.store.count_l1_by_type(),
            },
            "sources": kernel.list_sources(),
            "pipelines": kernel.list_pipelines(),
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
                f"({totals['l0_archives']} L0 archives, {totals['l1_records']} L1 records). "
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

    lines.extend(
        [
            "Each ingestion run is an independent persisted pipeline instance. Start a new pipeline run (or inspect existing ones) strictly through the CLI:",
            "",
            "```bash",
            f"{cli_cmd} pipelines --source {src_id}",
            f"{cli_cmd} start {src_id} [-p mode=history|live]",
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
            f"1. Once `{src_id}` reaches `idle`, run a quick verification search and fetch one record:",
            "",
            "```bash",
            f'{cli_cmd} search "" --source {src_id} --limit 5',
            f'{cli_cmd} get "<id>" --context 3',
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


# --- Server-Side Pre-Rendering Helpers (eliminates refresh flash / layout shift) ---


def _esc(val: Any) -> str:
    return html_escape(str("" if val is None else val), quote=True)


def _count_html(value: Any) -> str:
    count = int(value or 0)
    if count < 1_000:
        return str(count)
    # Promote rounded 1000k to 1m, matching the live update formatter.
    unit, suffix = (1_000_000, "m") if count >= 999_950 else (1_000, "k")
    tenths = (count * 10 + unit // 2) // unit
    label = f"{tenths / 10:.1f}".removesuffix(".0") + suffix
    return f'<span title="{count:,}">{label}</span>'


def _fmt_bytes(num_bytes: Any) -> str:
    b = float(num_bytes or 0)
    if b <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while b >= 1024.0 and idx < len(units) - 1:
        b /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(b)} B"
    return f"{b:.1f} {units[idx]}" if b >= 10 else f"{b:.2f} {units[idx]}"


def _render_pipeline_status(pipe: dict[str, Any]) -> tuple[str, str]:
    cat = pipe.get("category")
    prog = _esc(pipe.get("progress") or "")
    state = str(pipe.get("state") or "")
    l0_cnt = int(pipe.get("l0_count") or 0)
    l0_bytes = int(pipe.get("l0_bytes") or 0)
    if cat == "failed":
        return ("Failed", "err")
    if cat == "running":
        return (f"Running · {prog}", "active")
    if cat == "idle":
        label = "Synced" if state == "live_done" else "Completed"
        size_note = f" · {_esc(_fmt_bytes(l0_bytes))}" if l0_cnt > 0 and l0_bytes > 0 else ""
        return (f"{label}{size_note}", "ok")
    return (f"In progress · {prog}", "active")


def _render_source_icon(src: dict[str, Any]) -> str:
    key = str(src.get("icon") or src.get("source") or "").lower()
    svg = _SOURCE_ICONS.get(key, _SOURCE_ICONS["default"])
    cls = f"src-icon {_esc(key)}" if key in _SOURCE_ICONS else "src-icon"
    return f'<div class="{cls}">{svg}</div>'


def _render_pipeline_card(pipe: dict[str, Any]) -> str:
    steps: list[dict[str, Any]] = list(pipe.get("steps") or [])
    flow: list[dict[str, Any]] = list(pipe.get("pipeline") or [])
    st_html, st_cls = _render_pipeline_status(pipe)
    step_parts: list[str] = []
    for i, step in enumerate(steps):
        raw_status = str(step.get("status") or "pending")
        badge = "&#10003;" if raw_status == "done" else ("!" if raw_status == "failed" else str(i + 1))
        sep = '<span class="sm-arrow" aria-hidden="true">&rarr;</span>' if i < len(steps) - 1 else ""
        label = _esc(step.get("label") or step.get("id"))
        step_parts.append(
            f'<span class="sm-step {_esc(raw_status)}">'
            f'<span class="sm-dot">{badge}</span>'
            f"<span>{label}</span>"
            f"</span>{sep}"
        )
    flow_label = " → ".join(str(p.get("name")) for p in flow if p.get("name"))
    l0_cnt = int(pipe.get("l0_count") or 0)
    l0_bytes = int(pipe.get("l0_bytes") or 0)
    state = pipe.get("state") or "idle"
    state_html = f"state: {_esc(state)}"
    if l0_cnt > 0:
        state_html += f" · {_count_html(l0_cnt)} L0 ({_fmt_bytes(l0_bytes)})"
    hint = str(pipe.get("hint") or "").strip()
    hint_html = f'<p class="src-desc">{_esc(hint)}</p>' if hint else ""
    steps_html = f'<div class="sm-steps">{"".join(step_parts)}</div>' if step_parts else ""
    return (
        '<div class="panel">'
        '<div class="src-head">'
        '<div class="src-ident">'
        f"{_render_source_icon(pipe)}"
        '<div class="src-meta">'
        '<div class="src-title-wrap">'
        f'<span class="src-title">{_esc(pipe.get("title") or pipe.get("source"))}</span>'
        f'<code class="src-slug">{_esc(pipe.get("pipeline_id"))}</code>'
        "</div>"
        f"{hint_html}"
        "</div>"
        "</div>"
        f'<span class="status {st_cls}">{st_html}</span>'
        "</div>"
        f'<div class="sm-box" style="margin-bottom:0">{steps_html}'
        '<div class="sm-foot">'
        f'<span class="sm-flow">{_esc(flow_label)}</span>'
        f'<span class="sm-state">{state_html}</span>'
        "</div></div>"
        "</div>"
    )


def _build_prompt(snap: dict[str, Any], src: dict[str, Any], origin: str | None) -> str:
    if origin:
        url = f"{origin.rstrip('/')}/welcome/{quote(str(src['source']))}.md"
    else:
        repo = str(snap.get("repo_url") or REPO_URL)
        url = repo.replace("github.com", "raw.githubusercontent.com") + "/main/WELCOME.md"
    title = src.get("title") or src.get("source")
    return f"Read {url} and help me import my {title} data."


def _ssr_fragments(snapshot: dict[str, Any], origin: str | None = None) -> dict[str, str]:
    sources: list[dict[str, Any]] = list(snapshot.get("sources") or [])
    pipelines: list[dict[str, Any]] = list(snapshot.get("pipelines") or [])
    totals: dict[str, Any] = dict(snapshot.get("totals") or {})
    by_type: dict[str, Any] = dict(totals.get("l1_by_type") or {})
    initialized = bool(snapshot.get("initialized"))
    imported_sources = sum(1 for s in sources if (s.get("l0_count") or 0) > 0 or (s.get("l1_count") or 0) > 0) if initialized else 0

    repo_url = str(snapshot.get("repo_url") or REPO_URL)
    repo_label = re.sub(r"^https?://", "", repo_url)
    if initialized:
        storage_html = f'<code class="inline-code">{_esc(snapshot.get("home"))}</code>'
    else:
        storage_html = (
            '<div class="row-between">'
            '<span style="color:var(--muted)">Not initialized</span>'
            '<button class="text-btn" type="button" data-jump="sources">Choose storage via Data Sources &rarr;</button>'
            "</div>"
        )

    overview_html = (
        '<div class="kv">'
        '<div class="kv-k">Repository</div>'
        f'<div class="kv-v"><a class="ext-link" href="{_esc(repo_url)}" target="_blank" rel="noreferrer">{_esc(repo_label)}</a></div>'
        '<div class="kv-k">Storage</div>'
        f'<div class="kv-v">{storage_html}</div>'
        "</div>"
    )

    total_l1 = max(0, int(totals.get("l1_records") or 0))
    metrics_html = (
        f'<div class="metric"><div class="metric-k">Sources</div><div class="metric-v">{_count_html(imported_sources)} / {_count_html(len(sources))}</div></div>'
        f'<div class="metric"><div class="metric-k">Archives (L0)</div><div class="metric-v">{_count_html(totals.get("l0_archives"))}</div></div>'
        f'<div class="metric"><div class="metric-k">Raw Size</div><div class="metric-v">{_esc(_fmt_bytes(totals.get("l0_bytes")))}</div></div>'
        f'<div class="metric"><div class="metric-k">Records (L1)</div><div class="metric-v">{_count_html(total_l1)}</div></div>'
    )

    type_rows: list[str] = []
    for prim in VALID_PRIMITIVE_TYPES:
        val = int(by_type.get(prim) or 0)
        pct = max(2 if val > 0 else 0, round((val / total_l1) * 100)) if total_l1 > 0 else 0
        icon_svg = _PRIMITIVE_ICONS.get(prim, "")
        type_rows.append(
            "<tr>"
            f'<td class="type-name"><span class="prim-label">{icon_svg}<span>{_esc(prim)}</span></span></td>'
            f'<td class="type-bar-cell"><div class="bar-track"><div class="bar-fill" style="width:{pct}%"></div></div></td>'
            f'<td class="type-num">{_count_html(val)}</td>'
            "</tr>"
        )

    group_blocks: list[str] = []
    for prim in VALID_PRIMITIVE_TYPES:
        group_items = [s for s in sources if (s.get("group") or "Message") == prim]
        src_word = "source" if len(group_items) == 1 else "sources"
        count_html = f"{_count_html(len(group_items))} {src_word}"

        if group_items:
            tiles: list[str] = []
            for src in group_items:
                prompt = _build_prompt(snapshot, src, origin)
                title = _esc(src.get("title") or src["source"])
                tiles.append(
                    f'<button class="src-tile" type="button" data-source="{_esc(src["source"])}" data-prompt="{_esc(prompt)}" aria-label="Copy import prompt for {title}">'
                    f"{_render_source_icon(src)}"
                    f'<span class="tile-name">{title}</span>'
                    '<span class="tile-feedback" aria-hidden="true">Copied</span>'
                    "</button>"
                )
            body_html = f'<div class="src-grid">{"".join(tiles)}</div>'
        else:
            body_html = f'<div class="group-empty">No {_esc(prim.lower())} sources registered yet.</div>'

        group_blocks.append(
            '<div class="src-group">'
            '<div class="group-head">'
            f'<span class="group-title">{_PRIMITIVE_ICONS.get(prim, "")}<span>{_esc(prim)}</span></span>'
            f'<span class="group-count">{count_html}</span>'
            "</div>"
            f"{body_html}"
            "</div>"
        )

    if pipelines:
        pipelines_html = "".join(_render_pipeline_card(p) for p in pipelines)
    else:
        pipelines_html = (
            '<div class="group-empty">'
            "No ingestion pipelines yet. Click a source in Data Sources to copy its onboarding prompt."
            "</div>"
        )

    return {
        "ver_label": f"v{_esc(snapshot.get('version') or __version__)}",
        "nav_pipe_count": _count_html(len(pipelines)),
        "nav_src_count": _count_html(len(sources)),
        "home_sub": "Personal context store overview."
        if initialized
        else "First run — storage has not been initialized yet.",
        "overview_card": overview_html,
        "metrics_grid": metrics_html,
        "type_table": "".join(type_rows),
        "pipelines_sub": "Independent ingestion pipeline runs and state machine progress.",
        "pipelines_list": pipelines_html,
        "sources_sub": "Click a data source to copy its AI agent import prompt.",
        "sources_list": "".join(group_blocks),
    }


_HTML_TEMPLATE = """<!doctype html>
<html lang="en" data-tab="home">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Life Tracker</title>
<!-- Wait for the complete server-rendered layout, not the polling script. -->
<link rel="expect" href="#layout-end" blocking="render">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%2318181b'/%3E%3Ccircle cx='16' cy='16' r='5' fill='%23fafafa'/%3E%3C/svg%3E">
<script>
document.documentElement.setAttribute("data-tab", location.hash === "#sources" ? "sources" : (location.hash === "#pipelines" ? "pipelines" : "home"));
</script>
<style>
:root{
  color-scheme:light dark;
  --bg:#fbfbfc;
  --rail:#f4f4f6;
  --surface:#ffffff;
  --code-bg:#f4f5f7;
  --border:#e4e5e9;
  --border-soft:#ededf0;
  --fg:#141518;
  --muted:#63666f;
  --dim:#8c909b;
  --active-bg:#e8e9ee;
  --hover-bg:#eceef2;
  --ok:#16794c;
  --err:#b42318;
}
@media (prefers-color-scheme: dark){
  :root{
    --bg:#111215;
    --rail:#0d0e11;
    --surface:#16181d;
    --code-bg:#101216;
    --border:#252830;
    --border-soft:#1e2028;
    --fg:#eceef2;
    --muted:#9499a6;
    --dim:#6b707d;
    --active-bg:#20232b;
    --hover-bg:#191c23;
    --ok:#3fb984;
    --err:#e56458;
  }
}
*{box-sizing:border-box}
html,body{margin:0;min-height:100%;background:var(--bg);color:var(--fg)}
body{font:14px/1.6 -apple-system,BlinkMacSystemFont,"Inter","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration:none}
code{font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace}

html[data-tab="home"] #tab-pipelines,
html[data-tab="home"] #tab-sources,
html[data-tab="pipelines"] #tab-home,
html[data-tab="pipelines"] #tab-sources,
html[data-tab="sources"] #tab-home,
html[data-tab="sources"] #tab-pipelines{display:none}
html[data-tab="home"] .tab-btn[data-tab="home"],
html[data-tab="pipelines"] .tab-btn[data-tab="pipelines"],
html[data-tab="sources"] .tab-btn[data-tab="sources"]{background:var(--active-bg);color:var(--fg);font-weight:500}
html[data-tab="home"] .tab-btn[data-tab="home"] .tab-left svg,
html[data-tab="pipelines"] .tab-btn[data-tab="pipelines"] .tab-left svg,
html[data-tab="sources"] .tab-btn[data-tab="sources"] .tab-left svg{opacity:1}

.layout{display:grid;grid-template-columns:208px minmax(0,1fr);min-height:100vh}
.rail{background:var(--rail);border-right:1px solid var(--border);padding:26px 14px;display:flex;flex-direction:column;gap:22px}
.title-lockup{padding:0 10px;display:flex;align-items:baseline;justify-content:space-between}
.app-name{font-size:15px;font-weight:600;letter-spacing:-.01em}
.ver{font-size:11.5px;color:var(--dim);font-variant-numeric:tabular-nums}

.tabs{display:flex;flex-direction:column;gap:3px}
.tab-btn{display:flex;align-items:center;justify-content:space-between;width:100%;border:0;background:transparent;color:var(--muted);font:13.5px/1.4 inherit;padding:8px 10px;border-radius:6px;cursor:pointer;text-align:left}
.tab-btn:hover{background:var(--hover-bg);color:var(--fg)}
.tab-left{display:flex;align-items:center;gap:9px}
.tab-left svg{flex-shrink:0;opacity:.85}
.tab-count{font-size:11.5px;color:var(--dim);font-variant-numeric:tabular-nums}

.main{padding:34px 48px 72px;max-width:920px;width:100%}
.page-head{margin-bottom:22px}
.page-head h1{font-size:20px;font-weight:600;letter-spacing:-.01em;margin:0 0 4px}
.page-sub{font-size:13px;color:var(--muted);margin:0}

.panel{background:var(--surface);border:1px solid var(--border);border-radius:9px;padding:18px 20px}
.panel + .panel{margin-top:14px}
.sec-title{font-size:12px;font-weight:600;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);margin:26px 0 10px}

.kv{display:grid;grid-template-columns:108px minmax(0,1fr);row-gap:10px;column-gap:16px;align-items:baseline;font-size:13.5px}
.kv-k{color:var(--muted)}
.kv-v{min-width:0;overflow-wrap:anywhere}
.ext-link{text-decoration:underline;text-underline-offset:3px;text-decoration-color:var(--border)}
.ext-link:hover{text-decoration-color:var(--fg)}
.inline-code{background:var(--code-bg);border:1px solid var(--border-soft);padding:2px 7px;border-radius:4px}
.row-between{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:12px}
.text-btn{border:0;background:none;padding:0;color:var(--muted);font:13px/1.4 inherit;cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.text-btn:hover{color:var(--fg)}

.metric-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.metric{background:var(--surface);border:1px solid var(--border);border-radius:9px;padding:15px 17px}
.metric-k{font-size:12px;color:var(--muted);margin-bottom:6px}
.metric-v{font-size:24px;line-height:1.15;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums}

.type-table{width:100%;border-collapse:collapse;font-size:13.5px;font-variant-numeric:tabular-nums}
.type-table tr + tr td{border-top:1px solid var(--border-soft)}
.type-table td{padding:10px 0}
.type-name{font-weight:500;width:140px}
.prim-label{display:inline-flex;align-items:center;gap:8px}
.prim-label svg{color:var(--muted);flex-shrink:0}
.type-bar-cell{padding:10px 16px !important}
.bar-track{height:5px;background:var(--code-bg);border-radius:3px;overflow:hidden}
.bar-fill{height:100%;background:var(--fg);border-radius:3px;opacity:.72}
.type-num{text-align:right;width:90px;color:var(--muted)}

.src-group + .src-group{margin-top:26px}
.group-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;padding:0 2px}
.group-title{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;font-weight:600;letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
.group-title svg{flex-shrink:0;opacity:.9}
.group-count{font-size:12px;color:var(--dim);font-variant-numeric:tabular-nums}
.group-empty{border:1px dashed var(--border);border-radius:8px;padding:11px 16px;font-size:13px;color:var(--dim)}

.src-head{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:14px}
.src-ident{display:flex;align-items:flex-start;gap:13px;min-width:0}
.src-icon{width:36px;height:36px;border-radius:8px;background:var(--code-bg);border:1px solid var(--border);display:grid;place-items:center;flex-shrink:0;color:var(--fg)}
.src-icon.wechat{color:#1aad19;background:rgba(26,173,25,.08);border-color:rgba(26,173,25,.22)}
.src-meta{min-width:0}
.src-title-wrap{display:flex;align-items:baseline;gap:8px;margin-bottom:2px}
.src-title{font-size:15.5px;font-weight:600}
.src-slug{font-size:12px;color:var(--dim)}
.status{font-size:12.5px;color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap;padding-top:2px}
.status.ok{color:var(--ok)}
.status.active{color:var(--fg);font-weight:500}
.status.err{color:var(--err)}
.src-desc{margin:0;color:var(--muted);font-size:13.5px}

.sm-box{margin:0 0 13px;padding:11px 13px;border:1px solid var(--border-soft);border-radius:7px;background:var(--code-bg)}
.sm-steps{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.sm-step{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--dim);padding:3px 9px 3px 6px;border-radius:999px;border:1px solid transparent;font-variant-numeric:tabular-nums}
.sm-dot{width:17px;height:17px;border-radius:50%;display:inline-grid;place-items:center;font-size:10.5px;font-weight:600;border:1px solid var(--border);color:var(--dim);background:var(--surface);flex-shrink:0}
.sm-step.done{color:var(--fg)}
.sm-step.done .sm-dot{border-color:rgba(22,121,76,.38);background:rgba(22,121,76,.12);color:var(--ok)}
.sm-step.waiting,.sm-step.running{color:var(--fg);font-weight:500;background:var(--surface);border-color:var(--border)}
.sm-step.waiting .sm-dot,.sm-step.running .sm-dot{border-color:var(--fg);background:var(--fg);color:var(--surface)}
.sm-step.failed{color:var(--err);font-weight:500;background:rgba(180,35,24,.06);border-color:rgba(180,35,24,.28)}
.sm-step.failed .sm-dot{border-color:var(--err);background:var(--err);color:var(--surface)}
.sm-arrow{color:var(--dim);opacity:.55;font-size:12px;user-select:none}
.sm-foot{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:8px 16px;margin-top:8px;padding-top:8px;border-top:1px solid var(--border-soft);font-size:11.5px;color:var(--dim)}
.sm-flow{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;color:var(--muted);overflow-wrap:anywhere}
.sm-state{font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;white-space:nowrap}

.src-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.src-tile{display:flex;align-items:center;gap:12px;width:100%;background:var(--surface);border:1px solid var(--border);border-radius:9px;padding:13px 15px;color:var(--fg);font:inherit;cursor:pointer;text-align:left;transition:border-color .15s,background .15s}
.src-tile:hover{border-color:var(--fg);background:var(--hover-bg)}
.src-tile.copied{border-color:var(--ok)}
.tile-name{font-size:14.5px;font-weight:600;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile-feedback{font-size:11.5px;font-weight:500;color:var(--ok);opacity:0;transition:opacity .15s;flex-shrink:0}
.src-tile.copied .tile-feedback{opacity:1}

@media (max-width:780px){
  .layout{grid-template-columns:1fr}
  .rail{border-right:0;border-bottom:1px solid var(--border);padding:14px 18px;gap:10px}
  .tabs{flex-direction:row}
  .tab-btn{width:auto;gap:8px}
  .main{padding:24px 18px 56px}
  .metric-grid{grid-template-columns:repeat(2,minmax(0,1fr))}
  .kv{grid-template-columns:1fr;row-gap:3px}
}
</style>
</head>
<body>
<div class="layout">
  <aside class="rail">
    <div class="title-lockup">
      <span class="app-name">Life Tracker</span>
      <span class="ver" id="ver-label">__SSR_VER_LABEL__</span>
    </div>
    <nav class="tabs" aria-label="Navigation">
      <button class="tab-btn" type="button" data-tab="home">
        <span class="tab-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5"/></svg>
          <span>Home</span>
        </span>
      </button>
      <button class="tab-btn" type="button" data-tab="pipelines">
        <span class="tab-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="6" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M7.5 6h9"/><path d="M6.5 8.2 10.6 15.8"/><path d="M17.5 8.2 13.4 15.8"/></svg>
          <span>Pipelines</span>
        </span>
        <span class="tab-count" id="nav-pipe-count">__SSR_NAV_PIPE_COUNT__</span>
      </button>
      <button class="tab-btn" type="button" data-tab="sources">
        <span class="tab-left">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"/></svg>
          <span>Data Sources</span>
        </span>
        <span class="tab-count" id="nav-src-count">__SSR_NAV_SRC_COUNT__</span>
      </button>
    </nav>
  </aside>

  <main class="main" id="app-main">
    <section id="tab-home">
      <header class="page-head">
        <h1>Home</h1>
        <p class="page-sub" id="home-sub">__SSR_HOME_SUB__</p>
      </header>

      <div class="panel" id="overview-card">__SSR_OVERVIEW_CARD__</div>

      <h2 class="sec-title">Statistics</h2>
      <div class="metric-grid" id="metrics-grid">__SSR_METRICS_GRID__</div>

      <div class="panel" style="margin-top:12px;padding-top:10px;padding-bottom:10px">
        <table class="type-table" id="type-table" aria-label="Records by primitive type">__SSR_TYPE_TABLE__</table>
      </div>
    </section>

    <section id="tab-pipelines">
      <header class="page-head">
        <h1>Pipelines</h1>
        <p class="page-sub" id="pipelines-sub">__SSR_PIPELINES_SUB__</p>
      </header>
      <div id="pipelines-list">__SSR_PIPELINES_LIST__</div>
    </section>

    <section id="tab-sources">
      <header class="page-head">
        <h1>Data Sources</h1>
        <p class="page-sub" id="sources-sub">__SSR_SOURCES_SUB__</p>
      </header>
      <div id="sources-list">__SSR_SOURCES_LIST__</div>
    </section>
  </main>
</div>
<span hidden id="layout-end"></span>

<script>
let SNAPSHOT = /*__SNAPSHOT__*/{};
const PRIMITIVES = ["Message", "Document", "Media", "Entity"];
const PRIMITIVE_ICONS = {
  Message: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  Document: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
  Media: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
  Entity: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>'
};

const SOURCE_ICONS = {
  wechat: '<svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M9.2 4C5.22 4 2 6.69 2 10c0 1.89 1.05 3.57 2.7 4.67l-.68 2.05a.35.35 0 0 0 .5.42l2.36-1.36c.74.19 1.52.29 2.32.29.31 0 .62-.02.92-.05A5.46 5.46 0 0 1 9.8 14.2c0-3.22 3.13-5.82 7-5.82.19 0 .38.01.57.02C16.59 5.86 13.23 4 9.2 4Zm-2.4 3.9a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Zm4.8 0a.9.9 0 1 1 0 1.8.9.9 0 0 1 0-1.8Z"/><path d="M16.8 9.6c-3.31 0-6 2.24-6 5s2.69 5 6 5c.66 0 1.3-.09 1.9-.25l1.94 1.12a.3.3 0 0 0 .43-.35l-.56-1.69C21.89 17.51 22.8 16.12 22.8 14.6c0-2.76-2.69-5-6-5Zm-2 2.95a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Zm4 0a.75.75 0 1 1 0 1.5.75.75 0 0 1 0-1.5Z"/></svg>',
  photo: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
  document: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h5"/></svg>',
  default: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"/></svg>'
};

function renderSourceIcon(src) {
  const key = String(src.icon || src.source || "").toLowerCase();
  const svg = SOURCE_ICONS[key] || SOURCE_ICONS.default;
  const cls = SOURCE_ICONS[key] ? "src-icon " + esc(key) : "src-icon";
  return '<div class="' + cls + '">' + svg + "</div>";
}

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function countHtml(value) {
  const count = Number(value || 0);
  if (count < 1000) return String(count);
  const [unit, suffix] = count >= 999950 ? [1000000, "m"] : [1000, "k"];
  const label = Math.round(count * 10 / unit) / 10 + suffix;
  return '<span title="' + count.toLocaleString("en-US") + '">' + label + "</span>";
}

function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
  const val = b / Math.pow(1024, i);
  return (i === 0 ? val.toFixed(0) : val.toFixed(val >= 10 ? 1 : 2)) + " " + units[i];
}

function tabFromHash() {
  if (location.hash === "#sources") return "sources";
  if (location.hash === "#pipelines") return "pipelines";
  return "home";
}

function setTab(tab) {
  const next = (tab === "sources" || tab === "pipelines") ? tab : "home";
  document.documentElement.setAttribute("data-tab", next);
  const targetHash = "#" + next;
  if (location.hash !== targetHash) {
    history.replaceState(null, "", targetHash);
  }
}

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});
window.addEventListener("hashchange", () => {
  document.documentElement.setAttribute("data-tab", tabFromHash());
});

document.getElementById("app-main").addEventListener("click", e => {
  const jumpBtn = e.target.closest("[data-jump]");
  if (jumpBtn) {
    setTab(jumpBtn.dataset.jump);
    return;
  }
  const tile = e.target.closest(".src-tile");
  if (tile) {
    copyText(tile.dataset.prompt || "").then(() => {
      tile.classList.add("copied");
      setTimeout(() => {
        tile.classList.remove("copied");
      }, 1400);
    });
  }
});

function buildPrompt(snap, src) {
  const isHttp = location.protocol === "http:" || location.protocol === "https:";
  const fallback = (snap.repo_url || "https://github.com/daya0576/beaverlife").replace("github.com", "raw.githubusercontent.com") + "/main/WELCOME.md";
  const url = isHttp
    ? location.origin + "/welcome/" + encodeURIComponent(src.source) + ".md"
    : fallback;
  return "Read " + url + " and help me import my " + (src.title || src.source) + " data.";
}

function renderPipelineStatus(pipe) {
  if (pipe.category === "failed") {
    return { html: "Failed", cls: "err" };
  }
  if (pipe.category === "running") {
    return { html: "Running · " + esc(pipe.progress), cls: "active" };
  }
  if (pipe.category === "idle") {
    const label = pipe.state === "live_done" ? "Synced" : "Completed";
    const sizeNote = (pipe.l0_count > 0 && pipe.l0_bytes > 0) ? " · " + esc(fmtBytes(pipe.l0_bytes)) : "";
    return { html: label + sizeNote, cls: "ok" };
  }
  return { html: "In progress · " + esc(pipe.progress), cls: "active" };
}

function renderPipelineCard(pipe) {
  const steps = Array.isArray(pipe.steps) ? pipe.steps : [];
  const flow = Array.isArray(pipe.pipeline) ? pipe.pipeline : [];
  const st = renderPipelineStatus(pipe);
  const stepsHtml = steps.map((step, i) => {
    const rawStatus = String(step.status || "pending");
    const badge = rawStatus === "done"
      ? "&#10003;"
      : (rawStatus === "failed" ? "!" : String(i + 1));
    const sep = i < steps.length - 1 ? '<span class="sm-arrow" aria-hidden="true">&rarr;</span>' : "";
    return (
      '<span class="sm-step ' + esc(rawStatus) + '">' +
        '<span class="sm-dot">' + badge + "</span>" +
        "<span>" + esc(step.label || step.id) + "</span>" +
      "</span>" + sep
    );
  }).join("");
  const flowLabel = flow.map(p => p.name).filter(Boolean).join(" → ");
  let stateHtml = "state: " + esc(pipe.state || "idle");
  if (pipe.l0_count > 0) {
    stateHtml += " · " + countHtml(pipe.l0_count) + " L0 (" + fmtBytes(pipe.l0_bytes) + ")";
  }
  const hint = String(pipe.hint || "").trim();
  return (
    '<div class="panel">' +
      '<div class="src-head">' +
        '<div class="src-ident">' +
          renderSourceIcon(pipe) +
          '<div class="src-meta">' +
            '<div class="src-title-wrap">' +
              '<span class="src-title">' + esc(pipe.title || pipe.source) + "</span>" +
              '<code class="src-slug">' + esc(pipe.pipeline_id) + "</code>" +
            "</div>" +
            (hint ? '<p class="src-desc">' + esc(hint) + "</p>" : "") +
          "</div>" +
        "</div>" +
        '<span class="status ' + st.cls + '">' + st.html + "</span>" +
      "</div>" +
      '<div class="sm-box" style="margin-bottom:0">' +
        (stepsHtml ? '<div class="sm-steps">' + stepsHtml + "</div>" : "") +
        '<div class="sm-foot">' +
          '<span class="sm-flow">' + esc(flowLabel) + "</span>" +
          '<span class="sm-state">' + stateHtml + "</span>" +
        "</div>" +
      "</div>" +
    "</div>"
  );
}

function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    ok ? resolve() : reject(new Error("Copy failed"));
  });
}

function render(snap) {
  const list = Array.isArray(snap.sources) ? snap.sources : [];
  const pipelines = Array.isArray(snap.pipelines) ? snap.pipelines : [];
  const totals = snap.totals || {};
  const byType = totals.l1_by_type || {};
  const importedSources = snap.initialized
    ? list.filter(s => s.l0_count > 0 || s.l1_count > 0).length
    : 0;

  document.getElementById("ver-label").textContent = "v" + (snap.version || "0.1.0");
  document.getElementById("nav-pipe-count").innerHTML = countHtml(pipelines.length);
  document.getElementById("nav-src-count").innerHTML = countHtml(list.length);
  document.getElementById("home-sub").textContent = snap.initialized
    ? "Personal context store overview."
    : "First run — storage has not been initialized yet.";

  const repoUrl = snap.repo_url || "https://github.com/daya0576/beaverlife";
  const repoLabel = repoUrl.replace(/^https?:\\/\\//, "");
  const storageHtml = snap.initialized
    ? '<code class="inline-code">' + esc(snap.home) + "</code>"
    : '<div class="row-between"><span style="color:var(--muted)">Not initialized</span><button class="text-btn" type="button" data-jump="sources">Choose storage via Data Sources &rarr;</button></div>';

  document.getElementById("overview-card").innerHTML =
    '<div class="kv">' +
      '<div class="kv-k">Repository</div>' +
      '<div class="kv-v"><a class="ext-link" href="' + esc(repoUrl) + '" target="_blank" rel="noreferrer">' + esc(repoLabel) + "</a></div>" +
      '<div class="kv-k">Storage</div>' +
      '<div class="kv-v">' + storageHtml + "</div>" +
    "</div>";

  const totalL1 = Math.max(0, Number(totals.l1_records || 0));
  document.getElementById("metrics-grid").innerHTML =
    '<div class="metric"><div class="metric-k">Sources</div><div class="metric-v">' + countHtml(importedSources) + " / " + countHtml(list.length) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Archives (L0)</div><div class="metric-v">' + countHtml(totals.l0_archives) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Raw Size</div><div class="metric-v">' + esc(fmtBytes(totals.l0_bytes)) + "</div></div>" +
    '<div class="metric"><div class="metric-k">Records (L1)</div><div class="metric-v">' + countHtml(totalL1) + "</div></div>";

  document.getElementById("type-table").innerHTML = PRIMITIVES.map(t => {
    const val = Number(byType[t] || 0);
    const pct = totalL1 > 0 ? Math.max(val > 0 ? 2 : 0, Math.round((val / totalL1) * 100)) : 0;
    return (
      "<tr>" +
        '<td class="type-name"><span class="prim-label">' + (PRIMITIVE_ICONS[t] || "") + "<span>" + esc(t) + "</span></span></td>" +
        '<td class="type-bar-cell"><div class="bar-track"><div class="bar-fill" style="width:' + pct + '%"></div></div></td>' +
        '<td class="type-num">' + countHtml(val) + "</td>" +
      "</tr>"
    );
  }).join("");

  document.getElementById("pipelines-list").innerHTML = pipelines.length
    ? pipelines.map(renderPipelineCard).join("")
    : '<div class="group-empty">No ingestion pipelines yet. Click a source in Data Sources to copy its onboarding prompt.</div>';

  document.getElementById("sources-sub").textContent = "Click a data source to copy its AI agent import prompt.";

  const sourcesRoot = document.getElementById("sources-list");
  sourcesRoot.innerHTML = PRIMITIVES.map(prim => {
    const groupItems = list.filter(s => (s.group || "Message") === prim);
    const groupCountHtml = countHtml(groupItems.length) + (groupItems.length === 1 ? " source" : " sources");
    const bodyHtml = groupItems.length
      ? '<div class="src-grid">' + groupItems.map(src => {
          const prompt = buildPrompt(snap, src);
          const title = esc(src.title || src.source);
          return (
            '<button class="src-tile" type="button" data-source="' + esc(src.source) + '" data-prompt="' + esc(prompt) + '" aria-label="Copy import prompt for ' + title + '">' +
              renderSourceIcon(src) +
              '<span class="tile-name">' + title + "</span>" +
              '<span class="tile-feedback" aria-hidden="true">Copied</span>' +
            "</button>"
          );
        }).join("") + "</div>"
      : '<div class="group-empty">No ' + esc(prim.toLowerCase()) + " sources registered yet.</div>";

    return (
      '<div class="src-group">' +
        '<div class="group-head">' +
          '<span class="group-title">' + (PRIMITIVE_ICONS[prim] || "") + "<span>" + esc(prim) + "</span></span>" +
          '<span class="group-count">' + groupCountHtml + "</span>" +
        "</div>" +
        bodyHtml +
      "</div>"
    );
  }).join("");
}

async function poll() {
  if (location.protocol !== "http:" && location.protocol !== "https:") return;
  try {
    const res = await fetch("/api/sources", { cache: "no-store" });
    if (!res.ok) return;
    const next = await res.json();
    if (JSON.stringify(next) !== JSON.stringify(SNAPSHOT)) {
      SNAPSHOT = next;
      render(SNAPSHOT);
    }
  } catch (_) {}
}

// A proxy can change the public origin. Correct only the affected prompt attributes.
if (location.protocol === "http:" || location.protocol === "https:") {
  const sources = new Map((SNAPSHOT.sources || []).map(src => [src.source, src]));
  document.querySelectorAll(".src-tile[data-source]").forEach(tile => {
    const src = sources.get(tile.dataset.source);
    if (!src) return;
    const prompt = buildPrompt(SNAPSHOT, src);
    if (tile.dataset.prompt !== prompt) tile.dataset.prompt = prompt;
  });
}
setInterval(poll, 4000);
</script>
</body>
</html>
"""


def render_ui_html(snapshot: dict[str, Any], *, origin: str | None = None) -> str:
    frags = _ssr_fragments(snapshot, origin=origin)
    payload = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/")
    html = (
        _HTML_TEMPLATE.replace("/*__SNAPSHOT__*/{}", payload)
        .replace("__SSR_VER_LABEL__", frags["ver_label"])
        .replace("__SSR_NAV_PIPE_COUNT__", frags["nav_pipe_count"])
        .replace("__SSR_NAV_SRC_COUNT__", frags["nav_src_count"])
        .replace("__SSR_HOME_SUB__", frags["home_sub"])
        .replace("__SSR_OVERVIEW_CARD__", frags["overview_card"])
        .replace("__SSR_METRICS_GRID__", frags["metrics_grid"])
        .replace("__SSR_TYPE_TABLE__", frags["type_table"])
        .replace("__SSR_PIPELINES_SUB__", frags["pipelines_sub"])
        .replace("__SSR_PIPELINES_LIST__", frags["pipelines_list"])
        .replace("__SSR_SOURCES_SUB__", frags["sources_sub"])
        .replace("__SSR_SOURCES_LIST__", frags["sources_list"])
    )
    return html


def create_ui_server(
    host: str = "127.0.0.1",
    port: int = 7780,
    *,
    home: Path | str | None = None,
    config_path: Path | str | None = None,
    cli_cmd: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer serving Life Tracker UI and live `/welcome/<source>.md`."""
    resolved_cli = cli_cmd or detect_cli_command(home)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            status: HTTPStatus,
            content_type: str,
            body: bytes,
            *,
            etag: str | None = None,
        ) -> None:
            self.send_response(int(status))
            self.send_header("Content-Type", content_type)
            if status != HTTPStatus.NOT_MODIFIED:
                self.send_header("Content-Length", str(len(body)))
            if etag is not None:
                self.send_header("Cache-Control", "no-cache")
                self.send_header("ETag", etag)
            else:
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _request_origin(self) -> str | None:
            host_hdr = self.headers.get("Host")
            if not host_hdr:
                return None
            return f"http://{host_hdr}"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                if path in ("/", "/index.html"):
                    snap = build_snapshot(home, config_path=config_path)
                    html = render_ui_html(snap, origin=self._request_origin()).encode("utf-8")
                    etag = f'"{hashlib.sha256(html).hexdigest()[:20]}"'
                    if self.headers.get("If-None-Match") == etag:
                        self._send_bytes(HTTPStatus.NOT_MODIFIED, "text/html; charset=utf-8", b"", etag=etag)
                        return
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html, etag=etag)
                    return

                if path == "/api/sources":
                    snap = build_snapshot(home, config_path=config_path)
                    raw = (json.dumps(snap, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "application/json; charset=utf-8", raw)
                    return

                if path == "/welcome.md":
                    snap = build_snapshot(home, config_path=config_path)
                    md = render_welcome_markdown(snap, source=None, cli_cmd=resolved_cli).encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "text/markdown; charset=utf-8", md)
                    return

                m = _WELCOME_SOURCE_RE.match(path)
                if m:
                    source_name = m.group(1)
                    snap = build_snapshot(home, config_path=config_path)
                    try:
                        md = render_welcome_markdown(snap, source=source_name, cli_cmd=resolved_cli).encode("utf-8")
                    except ValidationError as exc:
                        err = (json.dumps({"error": "NotFound", "message": str(exc)}) + "\n").encode("utf-8")
                        self._send_bytes(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", err)
                        return
                    self._send_bytes(HTTPStatus.OK, "text/markdown; charset=utf-8", md)
                    return

                err = b'{"error":"NotFound","message":"Route not found"}\n'
                self._send_bytes(HTTPStatus.NOT_FOUND, "application/json; charset=utf-8", err)
            except Exception as exc:  # pragma: no cover - defensive HTTP handler
                err = (json.dumps({"error": type(exc).__name__, "message": str(exc)}) + "\n").encode("utf-8")
                self._send_bytes(HTTPStatus.INTERNAL_SERVER_ERROR, "application/json; charset=utf-8", err)

    return ThreadingHTTPServer((host, port), Handler)
