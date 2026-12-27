# Install beaverlife with your coding agent

This guide helps an agent install beaverlife locally and make a first archive searchable. No checkout is required.

For agents: read the full guide before running commands. If the user sent only this link, ask whether they want to install beaverlife on this machine and set up their first archive. Use their language, pause for required confirmations, and never ask for passwords or API keys in chat.

## Step 1 — Install & First-Run Storage Initialization

1. Check `command -v beaverlife`. Reuse an existing installation. Otherwise, check for [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git. If either is missing, help the user install it with their approval. Install beaverlife from any directory:

   ```bash
   uv tool install git+https://github.com/daya0576/beaverlife.git
   ```

2. Verify the installation with `beaverlife welcome --json` and inspect `"initialized"`. If the executable is not on PATH, use `"$(uv tool dir --bin)/beaverlife"` for this and subsequent commands. If the user only requested installation, report success and stop here.
3. **If `"initialized": false` (first run):**
   - Check available disk space and mounted external drives (`df -h`; check `/Volumes` on macOS or `/mnt` on Linux).
   - Explain briefly to the user that raw `L0` archives (especially WeChat backups) are preserved permanently and can reach tens of GBs, show free space on internal disk vs any mounted external SSD, and ask them to confirm a storage folder `<data_dir>`.
   - Initialize and persist the chosen directory:

```bash
beaverlife init "<data_dir>"
```

## Step 2 — Drive Ingestion State Machine

Ask which source the user wants to import and confirm the scope before reading private data. For the chosen source (for example `wechat`):

```bash
beaverlife status <source>
beaverlife act <source> <action> [-p key=value]
beaverlife inspect <source>
```

1. Run `beaverlife status <source>` and translate `hint` into clear instructions for the user.
2. Pause and wait for confirmation whenever physical or local action is needed (for example, connecting an iPhone and completing an **unencrypted** Finder backup, or running `beaverlife auth set <source> <key>` locally in their own terminal).
3. Invoke only actions listed in `actions` until `category` reaches `idle`.
4. If `category` becomes `failed`, run `beaverlife inspect <source>` and prefer `resume` or `retry_downstream` over `reset` so earlier step progress is preserved.

### Snapshot imports

Confirm scope before importing private messages. The local archive is permanent, and
the web UI can show samples to anyone with access to it. On macOS the importing
terminal may need Full Disk Access. Do not change permissions automatically.

| Source | Default input | Optional parameter |
|---|---|---|
| `imessage` | `~/Library/Messages/chat.db`, including SMS | `-p path=/path/to/chat.db` |
| `apple-mail` | `~/Library/Mail` | `-p path=/path/to/mailbox` or one EMLX/EML file |
| `immich` | Visible timeline photos and videos, including places and people | Set `auth set immich url` and `auth set immich api_key` locally first |
| `web` | One final HTTPS page per connection | `-p url=https://example.org/page`, optionally `-p mode=browser` |
| `rss` | No default; one connection per RSS or Atom feed | `-p url=https://example.org/feed.xml` (required on start or first import) |

For Immich, confirm library scope and UI access first. Anyone who can reach the
UI can inspect record samples in Data flow. Use one trusted server (prefer HTTPS;
a plain HTTP connection exposes the key on the network). Enter the server root
or API URL and a read-only API key in separate local prompts. Allow asset reads;
original downloads are only needed for binary retrieval.
Import and sync reference the visible timeline and normalize changed metadata without archiving it.
Statistics uses daily counts only. Verify with search unless the user explicitly
requests an original: `get` materializes it in the local cache. Deleting or hiding
an asset does not erase previously normalized records.

For separate Apple Mail accounts, check `beaverlife pipelines --source apple-mail`
first. Confirm each local account directory and a short display label with the user.
Run `beaverlife start apple-mail -p path=/path/to/account -p account=Work` once
per new account, then import and sync by pipeline ID. The label does not filter
mail. A whole-library import overlaps these directories and cannot be split retroactively.

For web pages, check `beaverlife pipelines --source web` before starting a new
connection. Use a final URL without secrets or fragments. Public mode archives
HTML directly without following redirects or running scripts. For a rendered page,
use `-p mode=browser` and pipe a UTF-8 JSON object containing only the exact
`url`, `title` and visible main `text` strings to each import or sync. Verify
the page, not a login screen. Confirm private content scope and UI access first;
never pass credentials, cookies or authenticated HTML. Changed snapshots are
permanent and update one searchable document per URL.

For multiple feeds, check `beaverlife pipelines --source rss` first. Run
`beaverlife start rss -p url=<public-https-feed>` for each new URL, then use
the returned pipeline ID for `import` and later `sync`. Do not reuse one
pipeline for different feeds.

Start a pipeline with `beaverlife start <source>`, run `beaverlife act <pipeline-id> import`,
and later `beaverlife act <pipeline-id> sync` on demand. These are not background
subscriptions. Messages and Apple Mail use one local reference per library or mailbox.
A connection uses either archives or a reference, never both. For legacy Messages,
Mail or Immich archives, stop writers and back up the store first. Run
`python -m beaverlife.migrate_references --home <data_dir>` to check the conversion.
Only with explicit approval, repeat with `--apply` to relink stored records and
delete the obsolete archives. Do not remove files manually.
Messages reads new rows and attachment metadata; Mail reads new or changed local
files, including embedded MIME attachments. Normalized records persist, but a
reference cannot restore an original after it changes or disappears.

For recent messages on this Mac, use `beaverlife search --live --source imessage`
or `--source apple-mail`. For recent timeline media use `--source immich --live`.
The default window is 24 hours; use ISO timestamps with
`--since` and `--until` to narrow it. Search sees only locally available content,
not remote or undownloaded bodies. It does not sync or update the index.
`get <id>` looks up a missing record live; use `get <id> --live` to bypass an older
stored version. Use `--raw` only when the user requests attachment bytes.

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
