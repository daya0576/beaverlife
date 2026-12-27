# ADR-0005: Agentic Consumption

2026-12-25

## Context

Agents consuming personal context should not couple to L0 or L1 storage internals ([ADR-0002](0002-layered-data-architecture.md)). Exposing too many overlapping tools hurts tool selection, while returning only snippets blocks high-fidelity inspection.

## Decision

Agents consume data only through views. In v1, `View:search` exposes two tools: `search` and `get`. Agents cannot edit records directly, but the `update` option on `search` can trigger an [incremental sync](0010-l0-references-and-incremental-sync.md).

| View | Exposed tools | Stage |
|---|---|---|
| `View:search` | `search`, `get` | v1 |
| `View:entity` | internal view or lookup | later, on demand |
| `View:health` | e.g. `health_metrics` | later, on demand |

## `search` and `get`

| Tool | Input | Output |
|---|---|---|
| `search` | query; optional filters: primitive type, time range, entity, source | stable ID ([ADR-0001](0001-minimal-canonical-primitives.md)), primitive type, time, source, snippet |
| `get` | stable ID; optional thread context size | full normalized record, surrounding thread context when applicable, and resolved binary stream or local cached file path ([ADR-0006](0006-core-extension-boundary.md)) |
