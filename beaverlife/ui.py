"""Minimal Web UI (Life Tracker) and dynamic Agent onboarding Markdown server."""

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

REPO_URL = "https://github.com/daya0576/beaverlife"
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
                    "l0_bytes": 0,
                    "l1_count": 0,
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
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Life Tracker</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%2345c89e'/%3E%3Cpath d='M9 23.5A2.5 2.5 0 0 1 11.5 21H23M11.5 7H23v18H11.5A2.5 2.5 0 0 1 9 22.5v-13A2.5 2.5 0 0 1 11.5 7z' fill='none' stroke='%23062018' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{
  --bg:#0d1117;
  --sidebar:#0a0e13;
  --card:#11171f;
  --inset:#0b1016;
  --border:#1f2833;
  --border-soft:#19202a;
  --fg:#edf2f7;
  --fg-muted:#8a95a5;
  --fg-dim:#667282;
  --nav-active:rgba(255,255,255,.07);
  --nav-hover:rgba(255,255,255,.04);
  --accent:#45c89e;
  --accent-bar:#427a72;
  --accent-bright:#68dec0;
  --danger:#e06c65;
}
html[data-theme="light"]{
  --bg:#f6f8fa;
  --sidebar:#ffffff;
  --card:#ffffff;
  --inset:#f3f5f8;
  --border:#dfe5ec;
  --border-soft:#eaeef3;
  --fg:#111820;
  --fg-muted:#576272;
  --fg-dim:#788394;
  --nav-active:#eef2f6;
  --nav-hover:#f5f7fa;
  --accent:#1b9e77;
  --accent-bar:#5fa89b;
  --accent-bright:#22b58b;
  --danger:#c93b32;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--fg)}
body{font:14.5px/1.6 -apple-system,BlinkMacSystemFont,"Inter","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration:none}
code{font:12.5px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace}

.app{display:grid;grid-template-columns:232px minmax(0,1fr);min-height:100vh}
.sidebar{background:var(--sidebar);border-right:1px solid var(--border);padding:22px 14px 16px;display:flex;flex-direction:column;justify-content:space-between;position:sticky;top:0;height:100vh}
.brand{display:flex;align-items:center;gap:11px;padding:4px 10px 22px}
.brand-mark{width:26px;height:26px;border-radius:7px;background:var(--accent);color:#062018;display:grid;place-items:center;flex-shrink:0}
.brand-name{font-size:15.5px;font-weight:600;letter-spacing:-.01em}

.nav{display:flex;flex-direction:column;gap:4px}
.nav-btn{display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;border:0;background:transparent;color:var(--fg-muted);font:14px/1.35 inherit;padding:9px 11px;border-radius:8px;cursor:pointer;text-align:left;transition:background .12s,color .12s}
.nav-btn:hover{background:var(--nav-hover);color:var(--fg)}
.nav-btn.active{background:var(--nav-active);color:var(--fg);font-weight:500}
.nav-left{display:flex;align-items:center;gap:11px}
.nav-count{font-size:11.5px;color:var(--fg-dim);font-variant-numeric:tabular-nums}

.side-foot{border-top:1px solid var(--border-soft);padding:13px 10px 2px;display:flex;align-items:center;justify-content:space-between;gap:8px;color:var(--fg-dim);font-size:12px}
.inst-pill{display:flex;align-items:center;gap:7px;min-width:0}
.dot{width:7px;height:7px;border-radius:50%;background:var(--fg-dim);flex-shrink:0}
.dot.ok{background:var(--accent)}
.theme-btn{border:0;background:transparent;color:var(--fg-muted);cursor:pointer;padding:5px;border-radius:6px;display:grid;place-items:center}
.theme-btn:hover{background:var(--nav-hover);color:var(--fg)}

.content{padding:30px 44px 72px;max-width:1120px;width:100%}
.eyebrow{font-size:13px;color:var(--fg-muted);margin:0 0 4px}
.page-title{font:400 31px/1.22 Georgia,"Iowan Old Style","New York",ui-serif,serif;margin:0 0 24px;letter-spacing:-.01em}

.card{background:var(--card);border:1px solid var(--border);border-radius:13px;padding:22px 24px}
.card + .card{margin-top:16px}
.section-head{display:flex;align-items:center;justify-content:space-between;margin:24px 0 10px}
.section-label{font-size:11.5px;font-weight:500;letter-spacing:.08em;text-transform:uppercase;color:var(--fg-muted)}
.jump-link{border:0;background:none;padding:0;color:var(--fg-muted);font:13px/1.4 inherit;cursor:pointer}
.jump-link:hover{color:var(--fg)}

.meta-grid{display:grid;grid-template-columns:110px minmax(0,1fr);row-gap:12px;column-gap:16px;align-items:baseline;font-size:14px}
.meta-key{font-size:11.5px;letter-spacing:.07em;text-transform:uppercase;color:var(--fg-muted)}
.meta-val{min-width:0;overflow-wrap:anywhere}
.repo-link{color:var(--fg);border-bottom:1px solid var(--border);padding-bottom:1px}
.repo-link:hover{border-color:var(--accent);color:var(--accent)}
.path-code{background:var(--inset);border:1px solid var(--border-soft);padding:3px 8px;border-radius:5px;color:var(--fg)}
.uninit-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px}
.muted{color:var(--fg-muted)}

.stats-grid{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(0,1fr);gap:16px;margin-top:18px}
.stat-top{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;flex-wrap:wrap}
.stat-heading{font-size:14.5px;font-weight:600;margin:0 0 6px}
.big-num{font-size:32px;line-height:1.1;font-weight:700;letter-spacing:-.02em;font-variant-numeric:tabular-nums;margin:0}
.stat-sub{font-size:12.5px;color:var(--accent);margin:6px 0 0;font-variant-numeric:tabular-nums}
.stat-sub.dim{color:var(--fg-muted)}
.kpis{display:flex;gap:22px;font-variant-numeric:tabular-nums}
.kpi-label{font-size:12px;color:var(--fg-muted);margin-bottom:3px}
.kpi-val{font-size:15px;font-weight:600}

.bars{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px;align-items:end;height:168px;padding:28px 6px 0;margin-top:14px;border-bottom:1px solid var(--border-soft)}
.bar-col{display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%}
.bar-count{font-size:12px;color:var(--fg-muted);margin-bottom:7px;font-variant-numeric:tabular-nums}
.bar-fill{width:100%;max-width:56px;border-radius:5px 5px 0 0;background:var(--accent-bar);min-height:4px;transition:height .25s}
.bar-fill.peak{background:var(--accent-bright)}
.bar-fill.zero{background:var(--border);min-height:3px}
.bar-labels{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:20px;padding:10px 6px 0;text-align:center;font-size:12px;color:var(--fg-muted)}

.src-mini-head{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:14px}
.src-mini-list{display:flex;flex-direction:column}
.src-mini-row{display:flex;justify-content:space-between;align-items:baseline;gap:14px;padding:12px 0;border-top:1px solid var(--border-soft)}
.src-mini-title{font-weight:600;font-size:14px}
.src-mini-sub{font-size:12.5px;color:var(--fg-muted);margin-top:2px}
.badge{font-size:12.5px;color:var(--fg-muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.badge.ok{color:var(--accent)}
.badge.active{color:var(--fg);font-weight:500}
.badge.err{color:var(--danger)}

.notice{background:var(--card);border:1px solid var(--border);border-left:3px solid var(--accent);border-radius:10px;padding:13px 16px;margin-bottom:16px;font-size:13.5px;color:var(--fg-muted)}
.src-top{display:flex;justify-content:space-between;align-items:baseline;gap:16px;margin-bottom:6px}
.src-name{display:flex;align-items:baseline;gap:9px}
.src-title{font-size:17px;font-weight:600}
.src-id{font-size:12px;color:var(--fg-dim)}
.src-desc{margin:0 0 16px;color:var(--fg-muted);font-size:14px}
.prompt-box{display:flex;align-items:center;gap:12px;background:var(--inset);border:1px solid var(--border);padding:9px 10px 9px 14px;border-radius:8px}
.prompt{flex:1;min-width:0;overflow-x:auto;white-space:nowrap;color:var(--fg);user-select:all}
.copy-btn{flex-shrink:0;border:1px solid var(--border);background:var(--card);color:var(--fg);font:500 12.5px/1 inherit;padding:8px 14px;border-radius:6px;cursor:pointer;transition:border-color .12s,background .12s,color .12s}
.copy-btn:hover{border-color:var(--accent);color:var(--accent)}
.copy-btn.copied{border-color:var(--accent);background:rgba(69,200,158,.12);color:var(--accent)}

[hidden]{display:none !important}
@media (max-width:860px){
  .app{grid-template-columns:1fr}
  .sidebar{position:static;height:auto;border-right:0;border-bottom:1px solid var(--border);padding:14px 16px}
  .brand{padding-bottom:12px}
  .nav{flex-direction:row}
  .nav-btn{width:auto}
  .side-foot{margin-top:12px}
  .content{padding:24px 18px 56px}
  .stats-grid{grid-template-columns:1fr}
  .meta-grid{grid-template-columns:1fr;row-gap:4px}
}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar">
    <div>
      <div class="brand">
        <span class="brand-mark" aria-hidden="true">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>
        </span>
        <span class="brand-name">Life Tracker</span>
      </div>
      <nav class="nav" aria-label="Primary">
        <button class="nav-btn active" type="button" data-tab="home">
          <span class="nav-left">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9.5"/></svg>
            <span>Home</span>
          </span>
        </button>
        <button class="nav-btn" type="button" data-tab="sources">
          <span class="nav-left">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/><path d="M4 11v6c0 1.66 3.58 3 8 3s8-1.34 8-3v-6"/></svg>
            <span>Data Sources</span>
          </span>
          <span class="nav-count" id="nav-src-count"></span>
        </button>
      </nav>
    </div>
    <div class="side-foot">
      <div class="inst-pill">
        <span class="dot" id="foot-dot"></span>
        <span id="foot-status"></span>
      </div>
      <button class="theme-btn" type="button" id="theme-toggle" title="Toggle theme" aria-label="Toggle theme">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>
      </button>
    </div>
  </aside>

  <main class="content">
    <section id="tab-home">
      <p class="eyebrow" id="today-label"></p>
      <h1 class="page-title">Home</h1>

      <div class="card" id="overview-card"></div>

      <div class="stats-grid">
        <div class="card" id="stats-card"></div>
        <div class="card" id="sources-summary-card"></div>
      </div>
    </section>

    <section id="tab-sources" hidden>
      <p class="eyebrow" id="sources-eyebrow">Ingestion</p>
      <h1 class="page-title">Data Sources</h1>
      <div id="first-run-notice" class="notice" hidden>
        First run: storage has not been initialized yet. Copy an instruction below into your local AI agent to select a storage directory and begin importing.
      </div>
      <div id="sources-list"></div>
    </section>
  </main>
</div>

<script>
let SNAPSHOT = /*__SNAPSHOT__*/{};
const PRIMITIVES = ["Message", "Document", "Media", "Entity"];
const THEME_KEY = "life-tracker-theme";

try {
  const saved = localStorage.getItem(THEME_KEY);
  if (saved === "light" || saved === "dark") {
    document.documentElement.setAttribute("data-theme", saved);
  }
} catch (_) {}

document.getElementById("theme-toggle").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", cur);
  try { localStorage.setItem(THEME_KEY, cur); } catch (_) {}
});

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function fmtNum(n) {
  return Number(n || 0).toLocaleString("en-US");
}

function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(b) / Math.log(1024)));
  const val = b / Math.pow(1024, i);
  return (i === 0 ? val.toFixed(0) : val.toFixed(val >= 10 ? 1 : 2)) + " " + units[i];
}

function setTab(tab) {
  const next = tab === "sources" ? "sources" : "home";
  document.getElementById("tab-home").hidden = next !== "home";
  document.getElementById("tab-sources").hidden = next !== "sources";
  document.querySelectorAll(".nav-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.tab === next);
  });
  const targetHash = "#" + next;
  if (location.hash !== targetHash) {
    history.replaceState(null, "", targetHash);
  }
}

document.querySelectorAll(".nav-btn").forEach(btn => {
  btn.addEventListener("click", () => setTab(btn.dataset.tab));
});
window.addEventListener("hashchange", () => {
  setTab(location.hash === "#sources" ? "sources" : "home");
});

function buildPrompt(snap, src) {
  const isHttp = location.protocol === "http:" || location.protocol === "https:";
  const fallback = (snap.repo_url || "https://github.com/daya0576/beaverlife").replace("github.com", "raw.githubusercontent.com") + "/main/WELCOME.md";
  const url = isHttp
    ? location.origin + "/welcome/" + encodeURIComponent(src.source) + ".md"
    : fallback;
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
    return { text: "Imported · " + fmtNum(src.l1_count) + (src.l1_count === 1 ? " record" : " records"), cls: "ok" };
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
  const now = new Date();
  document.getElementById("today-label").textContent = now.toLocaleDateString("en-US", {
    weekday: "long",
    month: "long",
    day: "numeric",
  });

  const list = Array.isArray(snap.sources) ? snap.sources : [];
  const totals = snap.totals || {};
  const byType = totals.l1_by_type || {};
  const importedSources = snap.initialized
    ? list.filter(s => s.l0_count > 0 || s.l1_count > 0).length
    : 0;

  document.getElementById("nav-src-count").textContent = String(list.length);
  const footDot = document.getElementById("foot-dot");
  footDot.className = "dot" + (snap.initialized ? " ok" : "");
  document.getElementById("foot-status").textContent =
    (snap.initialized ? "Ready" : "First run") + " · v" + (snap.version || "0.1.0");

  const repoUrl = snap.repo_url || "https://github.com/daya0576/beaverlife";
  const repoLabel = repoUrl.replace(/^https?:\\/\\//, "");
  const storageHtml = snap.initialized
    ? '<code class="path-code">' + esc(snap.home) + "</code>"
    : '<div class="uninit-row"><span class="muted">Not initialized yet</span><button class="jump-link" type="button" data-jump="sources">Set up in Data Sources &rarr;</button></div>';

  document.getElementById("overview-card").innerHTML =
    '<div class="meta-grid">' +
      '<div class="meta-key">Repository</div>' +
      '<div class="meta-val"><a class="repo-link" href="' + esc(repoUrl) + '" target="_blank" rel="noreferrer">' + esc(repoLabel) + " &nearr;</a></div>" +
      '<div class="meta-key">Storage</div>' +
      '<div class="meta-val">' + storageHtml + "</div>" +
    "</div>";

  const counts = PRIMITIVES.map(t => Number(byType[t] || 0));
  const maxCount = Math.max(0, ...counts);
  const barsHtml = PRIMITIVES.map((t, i) => {
    const val = counts[i];
    const h = maxCount > 0 ? Math.max(6, Math.round((val / maxCount) * 116)) : 3;
    const cls = val === 0 ? "zero" : (val === maxCount ? "peak" : "");
    return (
      '<div class="bar-col">' +
        '<span class="bar-count">' + fmtNum(val) + "</span>" +
        '<div class="bar-fill ' + cls + '" style="height:' + h + 'px"></div>' +
      "</div>"
    );
  }).join("");

  const subCls = importedSources > 0 ? "stat-sub" : "stat-sub dim";
  const subText = snap.initialized
    ? importedSources + " of " + list.length + (list.length === 1 ? " source" : " sources") + " imported"
    : "First run · no data imported yet";

  document.getElementById("stats-card").innerHTML =
    '<div class="stat-top">' +
      "<div>" +
        '<p class="stat-heading">Normalized records</p>' +
        '<p class="big-num">' + fmtNum(totals.l1_records) + "</p>" +
        '<p class="' + subCls + '">' + esc(subText) + "</p>" +
      "</div>" +
      '<div class="kpis">' +
        '<div><div class="kpi-label">Sources</div><div class="kpi-val">' + importedSources + " / " + list.length + "</div></div>" +
        '<div><div class="kpi-label">Archives</div><div class="kpi-val">' + fmtNum(totals.l0_archives) + "</div></div>" +
        '<div><div class="kpi-label">L0 Size</div><div class="kpi-val">' + esc(fmtBytes(totals.l0_bytes)) + "</div></div>" +
      "</div>" +
    "</div>" +
    '<div class="bars">' + barsHtml + "</div>" +
    '<div class="bar-labels">' + PRIMITIVES.map(t => "<span>" + esc(t) + "</span>").join("") + "</div>";

  const miniRows = list.length
    ? list.map(src => {
        const st = describeStatus(snap, src);
        const detail = snap.initialized && src.l0_count > 0
          ? fmtNum(src.l0_count) + (src.l0_count === 1 ? " archive · " : " archives · ") + fmtBytes(src.l0_bytes)
          : (src.description || src.source);
        return (
          '<div class="src-mini-row">' +
            "<div>" +
              '<div class="src-mini-title">' + esc(src.title || src.source) + "</div>" +
              '<div class="src-mini-sub">' + esc(detail) + "</div>" +
            "</div>" +
            '<span class="badge ' + st.cls + '">' + esc(st.text) + "</span>" +
          "</div>"
        );
      }).join("")
    : '<p class="muted">No sources registered.</p>';

  document.getElementById("sources-summary-card").innerHTML =
    '<div class="src-mini-head">' +
      '<span class="stat-heading" style="margin:0">Sources</span>' +
      '<button class="jump-link" type="button" data-jump="sources">Data Sources &rarr;</button>' +
    "</div>" +
    '<div class="src-mini-list">' + miniRows + "</div>";

  document.getElementById("first-run-notice").hidden = Boolean(snap.initialized);
  document.getElementById("sources-eyebrow").textContent = snap.initialized ? "Ingestion" : "First run · Ingestion";

  const sourcesRoot = document.getElementById("sources-list");
  sourcesRoot.innerHTML = list.map((src, idx) => {
    const st = describeStatus(snap, src);
    const prompt = buildPrompt(snap, src);
    return (
      '<div class="card">' +
        '<div class="src-top">' +
          '<div class="src-name">' +
            '<span class="src-title">' + esc(src.title || src.source) + "</span>" +
            '<code class="src-id">' + esc(src.source) + "</code>" +
          "</div>" +
          '<span class="badge ' + st.cls + '">' + esc(st.text) + "</span>" +
        "</div>" +
        (src.description ? '<p class="src-desc">' + esc(src.description) + "</p>" : "") +
        '<div class="prompt-box">' +
          '<code class="prompt" id="p-' + idx + '">' + esc(prompt) + "</code>" +
          '<button class="copy-btn" type="button" data-idx="' + idx + '">Copy</button>' +
        "</div>" +
      "</div>"
    );
  }).join("");

  document.querySelectorAll("[data-jump]").forEach(btn => {
    btn.addEventListener("click", () => setTab(btn.dataset.jump));
  });

  sourcesRoot.querySelectorAll(".copy-btn").forEach(btn => {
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

setTab(location.hash === "#sources" ? "sources" : "home");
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
    """Create a ThreadingHTTPServer serving Life Tracker UI and live `/welcome/<source>.md`."""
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
