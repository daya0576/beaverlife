# ADR-0004: Agentic Ingestion

2026-12-25

## Context

Ingestion often requires multi-step human actions such as device backup, authorization or archive export, and fails midway easily. Hard-coding interactive wizards for every platform cannot keep up, while users already have capable agents.

## Decision

Each `source -> L0` extension ([ADR-0003](0003-microkernel-extension-architecture.md)) defines a persisted state machine enforcing hard checkpoints in code, while external agents handle human guidance via standard tools. Downstream `L0 -> L1` and `View` flows have no custom state machines and cascade automatically once L0 is written.

Externally, each `source:<name>` entry point is exposed as one cohesive ingestion unit (such as `wechat`).

## Standard Tools

| Tool | Purpose |
|---|---|
| `list` | List ingestion sources and their current states |
| `status` | Show current state, progress, hint for guidance, and allowed next actions |
| `act` | Execute an allowed action on the current state, or `resume` from failure |
| `inspect` | Show failure or degradation diagnostics (extension, version, reason, coverage stats, and sanitized samples) |

## Standard State Categories

Extensions define custom states freely, each mapped to one category:

| Category | Meaning |
|---|---|
| `idle` | Not started or finished |
| `running` | Executing in code, no intervention needed |
| `waiting` | Waiting for human or agent action |
| `failed` | Failed at a specific step; resumes at that step without losing prior progress |

## Example: `wechat`

| Custom state | Category | Code checkpoint vs agent role |
|---|---|---|
| `await_iphone_backup` | `waiting` | Agent guides local iPhone backup; `check_backup` verifies unencrypted `Manifest.db` with WeChat domain |
| `await_zip_export` | `waiting` | Persists verified backup path; agent guides zip export; `import_zip` validates archive structure |
| `storing` | `running` | Writes L0 and cascades `L0:wechat -> L1` and views ([ADR-0003](0003-microkernel-extension-architecture.md)) |
| `done` | `idle` | Ready for a future batch import |

Credentials enter locally out-of-band ([ADR-0006](0006-core-extension-boundary.md)) and bulk data writes directly to L0; neither passes through the agent.
