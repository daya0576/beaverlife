# beaverlife — Agent Onboarding Guide

> For AI agents (Claude Code, Pi, Codex, Cursor): read this file end-to-end before running commands. Guide the user concisely in their language, pause whenever human action or confirmation is needed, and never ask for passwords or API keys in chat.

## Step 1 — Install & First-Run Storage Initialization

1. Check whether `beaverlife` is installed (`command -v beaverlife`). If missing, install it from this repository (`uv tool install .` or `uv sync`).
2. Run `beaverlife welcome --json` and inspect `"initialized"`.
3. **If `"initialized": false` (first run):**
   - Check available disk space and mounted external drives (`df -h`; check `/Volumes` on macOS or `/mnt` on Linux).
   - Explain briefly to the user that raw `L0` archives (especially WeChat backups) are preserved permanently and can reach tens of GBs, show free space on internal disk vs any mounted external SSD, and ask them to confirm a storage folder `<data_dir>`.
   - Initialize and persist the chosen directory:

```bash
beaverlife init "<data_dir>"
```

## Step 2 — Drive Ingestion State Machine

For the data source the user wants to import (for example `wechat`):

```bash
beaverlife status <source>
beaverlife act <source> <action> [-p key=value]
beaverlife inspect <source>
```

1. Run `beaverlife status <source>` and translate `hint` into clear instructions for the user.
2. Pause and wait for confirmation whenever physical or local action is needed (for example, connecting an iPhone and completing an **unencrypted** Finder backup, or running `beaverlife auth set <source> <key>` locally in their own terminal).
3. Invoke only actions listed in `actions` until `category` reaches `idle`.
4. If `category` becomes `failed`, run `beaverlife inspect <source>` and prefer `resume` or `retry_downstream` over `reset` so earlier step progress is preserved.

## Step 3 — Verify & Optional Discovery Pointer

1. Once `category` reaches `idle`, verify retrieval with a sample query:

```bash
beaverlife search "" --source <source> --limit 5
beaverlife get "<id>" --context 3
```

2. Report imported counts to the user.
3. On the user's first imported source, ask once whether they want a 1-line pointer added to their agent instruction file (`AGENTS.md` or `CLAUDE.md`) so future chats automatically search `beaverlife`:

```markdown
- When asked about personal history (chats, contacts, photos, reports) or importing personal data, run `beaverlife` first.
```

## Agent Rules

1. **Two-Step Consumption:** Always run `beaverlife search` for candidate IDs and snippets first, then `beaverlife get <id>` for full content, thread context, or materialized binary `blob_path`.
2. **Credential Boundary:** Never accept or pass passwords, tokens, or API keys in chat; always ask the user to run `beaverlife auth set` locally.
3. **Self-Evolution (ADR-0007):** On any failure, data defect, unknown format, slow query, missing capability, or user complaint (quote exact user words), do **not** modify `beaverlife` code directly. Propose creating a GitHub issue; once the user agrees, deduplicate against existing issues and include Type, Symptom, sanitized Sample from `beaverlife inspect <source>`, and Scope (extension name + version).
