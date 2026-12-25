---
name: beaverlife
description: Ingest and search personal life data (messages, documents, media, entities) via the beaverlife CLI, and propose self-evolution issues on errors or user complaints.
---

# beaverlife

Use the `beaverlife` CLI to drive historical data ingestion and retrieve personal context. Respect `BEAVERLIFE_HOME` when set.

## Consumption (Two-Step Retrieval)

1. Search first to locate candidate items and snippets:
   ```bash
   beaverlife search "<query>" [--type Message|Document|Media|Entity] [--source <src>] [--entity <name>] [--since <iso>] [--until <iso>]
   ```
2. Fetch full details, conversation thread context, or materialized binary file paths (`blob_path`) for relevant IDs:
   ```bash
   beaverlife get "<id>" [--context 3]
   ```
   When `get` returns `blob_path` (e.g. for photos or PDFs), open `blob_path` directly with your file reader tool.

## Ingestion (Agent-Driven State Machine)

1. Check registered sources and current state:
   ```bash
   beaverlife list
   beaverlife status <source>
   ```
2. Read `category` (`idle`, `waiting`, `running`, `failed`), `hint`, and `actions`:
   - When `waiting`, guide the user in natural language using `hint`.
   - Never ask the user to paste passwords or API keys into chat. Instruct them to run `beaverlife auth set <source> <key>` in their own terminal.
   - Advance the state machine only with actions listed in `actions`:
     ```bash
     beaverlife act <source> <action> -p key=value
     ```
3. When `failed`:
   - Run `beaverlife inspect <source>` to view the failing extension, version, reason, and sanitized sample.
   - After resolving the issue, recover without losing step progress via:
     ```bash
     beaverlife act <source> resume
     # or if L0 already succeeded and only L1/View failed:
     beaverlife act <source> retry_downstream
     ```

## Self-Evolution (ADR-0007)

Whenever you encounter any ingestion failure, data defect, unknown format, slow query, missing source/view capability, or user complaint (quote the user's exact words), do **not** modify `beaverlife` source code directly:

1. Proactively ask the user whether to file a GitHub issue.
2. Once the user agrees, search existing issues in the user's `beaverlife` repository first; append a comment if the same problem already exists, otherwise create a new issue containing:
   - **Type**: Data problem | Extension failure | Format change | Performance defect | Missing capability | User complaint
   - **Symptom**: What happened vs what was expected (include original user quote for complaints)
   - **Sample**: Sanitized sample from `beaverlife inspect <source>` (never include raw private chat text, credentials, phone numbers, serials, or UDIDs)
   - **Scope**: Extension name, version, and affected source
