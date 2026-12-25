"""Minimal Web UI and dynamic Agent onboarding Markdown server for beaverlife."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Any
from urllib.parse import urlparse

from beaverlife import __version__
from beaverlife.core.extension import (
    BaseExtension,
    SourceExtension,
    TransformExtension,
)
from beaverlife.core.kernel import Kernel, resolve_home
from beaverlife.core.models import ValidationError
from beaverlife.extensions import register_builtin_extensions

_WELCOME_SOURCE_RE = re.compile(r"^/welcome/([a-z0-9][a-z0-9_-]*)\.md$")


class _CatalogCollector:
    """In-memory extension collector for first-run preview without touching disk."""

    def __init__(self) -> None:
        self.sources: dict[str, SourceExtension] = {}
        self.transforms_by_source: dict[str, list[TransformExtension]] = {}

    def register(self, ext: BaseExtension) -> None:
        if isinstance(ext, SourceExtension):
            source_name = ext.inputs[0].split(":", 1)[1]
            self.sources[source_name] = ext
        elif isinstance(ext, TransformExtension):
            for item in ext.inputs:
                if item.startswith("L0:"):
                    src = item.split(":", 1)[1]
                    self.transforms_by_source.setdefault(src, []).append(ext)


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
                {"name": ext.name, "version": ext.version},
                *[{"name": t.name, "version": t.version} for t in transforms],
            ]
            sources.append(
                {
                    "source": source_name,
                    "title": ext.title or source_name,
                    "description": ext.description,
                    "state": ext.initial_state,
                    "category": view.category,
                    "progress": view.progress,
                    "hint": view.hint,
                    "actions": [a.to_dict() for a in view.actions],
                    "l0_count": 0,
                    "l1_count": 0,
                    "pipeline": pipeline,
                }
            )
        return {
            "version": __version__,
            "initialized": False,
            "origin": res.origin,
            "home": str(res.home),
            "config_path": str(res.config_path),
            "totals": {"l0_archives": 0, "l1_records": 0, "l1_by_type": {}},
            "sources": sources,
        }

    kernel = Kernel(home=res.home)
    try:
        register_builtin_extensions(kernel)
        return {
            "version": __version__,
            "initialized": True,
            "origin": res.origin,
            "home": str(kernel.home),
            "config_path": str(res.config_path),
            "totals": {
                "l0_archives": kernel.store.count_l0(),
                "l1_records": kernel.store.count_l1(),
                "l1_by_type": kernel.store.count_l1_by_type(),
            },
            "sources": kernel.list_sources(),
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
        f"# beaverlife — {title} Ingestion Guide" if target_src else "# beaverlife — Agent Onboarding Guide",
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
                f"1. Check `{cli_cmd}` (`command -v beaverlife`). If `beaverlife` is not installed on this machine yet, install it first (`uv tool install git+https://github.com/daya0576/beaverlife.git`, using Python 3.14+ when available for native zstd support).",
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
        lines.extend(
            [
                f"- **Source:** `{src_id}` ({target_src['description']})",
                f"- **Current state:** `{target_src['state']}` (`{target_src['category']}`, progress `{target_src['progress']}`)",
                f"- **Current hint:** {target_src['hint']}",
                "",
            ]
        )

    lines.extend(
        [
            "Execute the ingestion state machine strictly through the CLI:",
            "",
            "```bash",
            f"{cli_cmd} status {src_id}",
            f"{cli_cmd} act {src_id} <action> [-p key=value]",
            f"{cli_cmd} inspect {src_id}",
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


_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>beaverlife</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;background:#fff;color:#000}
body{font:15px/1.7 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
main{max-width:740px;margin:0 auto;padding:56px 24px 96px}
header{margin-bottom:36px}
h1{font-size:24px;line-height:1.3;letter-spacing:-.01em;margin:0 0 8px;font-weight:600}
.sub{font-size:13.5px;color:#555;margin:0;font-variant-numeric:tabular-nums}
.sub code{font:12.5px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;background:#f3f3f3;padding:1px 5px;border-radius:3px;color:#111}
.list{border-top:2px solid #000;border-bottom:2px solid #000}
.row{padding:22px 0;border-bottom:1px solid #e6e6e6}
.row:last-child{border-bottom:0}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:16px;margin-bottom:4px}
.name{display:flex;align-items:baseline;gap:8px}
.title{font-size:16px;font-weight:600}
.id{font:12px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace;color:#777}
.state{font-size:13px;color:#777;font-variant-numeric:tabular-nums;white-space:nowrap}
.state.ok{color:#0f5323}
.state.active{color:#000;font-weight:500}
.state.err{color:#9a251d}
.desc{margin:0 0 14px;color:#444;font-size:14px}
.prompt-box{display:flex;align-items:center;gap:12px;background:#f7f7f7;padding:9px 10px 9px 14px;border-radius:4px}
.prompt{flex:1;min-width:0;overflow-x:auto;white-space:nowrap;font:12.5px/1.6 ui-monospace,SFMono-Regular,Menlo,monospace;color:#111;user-select:all}
.copy-btn{flex-shrink:0;border:1px solid #000;background:#fff;color:#000;font:12.5px/1 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;font-weight:500;padding:7px 13px;border-radius:3px;cursor:pointer;transition:background .12s,color .12s,border-color .12s}
.copy-btn:hover{background:#000;color:#fff}
.copy-btn.copied{border-color:#0f5323;color:#0f5323;background:#fff}
.empty{padding:28px 0;color:#666;font-size:14px}
</style>
</head>
<body>
<main>
  <header>
    <h1>beaverlife</h1>
    <p class="sub" id="subtitle"></p>
  </header>
  <section class="list" id="sources" aria-label="Data sources"></section>
</main>
<script>
let SNAPSHOT = /*__SNAPSHOT__*/{};
const FALLBACK_REPO_WELCOME = "https://raw.githubusercontent.com/daya0576/beaverlife/main/WELCOME.md";

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function buildPrompt(src) {
  const isHttp = location.protocol === "http:" || location.protocol === "https:";
  const url = isHttp
    ? location.origin + "/welcome/" + encodeURIComponent(src.source) + ".md"
    : FALLBACK_REPO_WELCOME;
  return "Read " + url + " and help me import my " + (src.title || src.source) + " data.";
}

function describeStatus(snap, src) {
  if (!snap.initialized) {
    return { text: "Not initialized", cls: "" };
  }
  if (src.category === "failed") {
    return { text: "Failed", cls: "err" };
  }
  if (src.category === "running") {
    return { text: "Importing · " + src.progress, cls: "active" };
  }
  if (src.category === "idle" && (src.l1_count > 0 || src.l0_count > 0)) {
    const n = Number(src.l1_count || 0).toLocaleString("en-US");
    return { text: "Imported · " + n + (src.l1_count === 1 ? " record" : " records"), cls: "ok" };
  }
  if (src.l0_count === 0 && /^1\\//.test(String(src.progress || ""))) {
    return { text: "Not imported", cls: "" };
  }
  return { text: "In progress · " + src.progress, cls: "active" };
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
  const sub = document.getElementById("subtitle");
  if (!snap.initialized) {
    sub.innerHTML = "First run &middot; Storage not initialized yet. Copy an instruction below into your local AI agent to set up storage and start.";
  } else {
    const rec = Number((snap.totals && snap.totals.l1_records) || 0).toLocaleString("en-US");
    const arch = Number((snap.totals && snap.totals.l0_archives) || 0).toLocaleString("en-US");
    const tail = snap.totals && snap.totals.l0_archives > 0
      ? arch + (snap.totals.l0_archives === 1 ? " archive" : " archives") + " &middot; " + rec + (snap.totals.l1_records === 1 ? " record" : " records")
      : "No data imported yet &middot; Copy an instruction below into your local AI agent.";
    sub.innerHTML = "<code>" + esc(snap.home) + "</code> &middot; " + tail;
  }

  const root = document.getElementById("sources");
  const list = Array.isArray(snap.sources) ? snap.sources : [];
  if (!list.length) {
    root.innerHTML = '<div class="empty">No data sources registered.</div>';
    return;
  }

  root.innerHTML = list.map((src, idx) => {
    const st = describeStatus(snap, src);
    const prompt = buildPrompt(src);
    return (
      '<div class="row">' +
        '<div class="top">' +
          '<div class="name">' +
            '<span class="title">' + esc(src.title || src.source) + '</span>' +
            '<span class="id">' + esc(src.source) + '</span>' +
          '</div>' +
          '<span class="state ' + st.cls + '">' + esc(st.text) + '</span>' +
        '</div>' +
        (src.description ? '<p class="desc">' + esc(src.description) + '</p>' : '') +
        '<div class="prompt-box">' +
          '<code class="prompt" id="p-' + idx + '">' + esc(prompt) + '</code>' +
          '<button class="copy-btn" type="button" data-idx="' + idx + '">Copy</button>' +
        '</div>' +
      '</div>'
    );
  }).join("");

  root.querySelectorAll(".copy-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const code = document.getElementById("p-" + btn.dataset.idx);
      if (!code) return;
      copyText(code.textContent || "").then(() => {
        btn.textContent = "Copied";
        btn.classList.add("copied");
        setTimeout(() => {
          btn.textContent = "Copy";
          btn.classList.remove("copied");
        }, 1500);
      });
    });
  });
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

render(SNAPSHOT);
setInterval(poll, 4000);
</script>
</body>
</html>
"""


def render_ui_html(snapshot: dict[str, Any]) -> str:
    payload = json.dumps(snapshot, ensure_ascii=False).replace("</", "<\\/")
    return _HTML_TEMPLATE.replace("/*__SNAPSHOT__*/{}", payload)


def create_ui_server(
    host: str = "127.0.0.1",
    port: int = 7780,
    *,
    home: Path | str | None = None,
    config_path: Path | str | None = None,
    cli_cmd: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer serving the minimal Web UI and live `/welcome/<source>.md`."""
    resolved_cli = cli_cmd or detect_cli_command(home)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
            self.send_response(int(status))
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                if path in ("/", "/index.html"):
                    snap = build_snapshot(home, config_path=config_path)
                    html = render_ui_html(snap).encode("utf-8")
                    self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", html)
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
