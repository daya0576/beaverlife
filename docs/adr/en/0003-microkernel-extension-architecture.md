# ADR-0003: Extensions

2026-12-25

## Context

Data sources and processing methods change quickly, and hard-coding them into the kernel is hard to maintain. If extensions define arbitrary nodes or bypass data contracts, the system quickly gets out of control.

## Decision

Every data flow is an extension. Flows are free; nodes ([ADR-0002](0002-layered-data-architecture.md)) and primitives ([ADR-0001](0001-minimal-canonical-primitives.md)) are fixed.

## Flow Graph

| Extension | Input | Output |
|---|---|---|
| `wechat -> L0` | `source:wechat` | `L0:wechat` |
| `L0:wechat -> L1` | `L0:wechat` | `L1` |
| `L1 -> View:entity` | `L1` | `View:entity` |
| `L1 -> View:search` | `L1` (and optional `View:*`) | `View:search` |

Each extension declares four fields: `name`, `input`, `output`, `version`. Matching `output` to `input` forms a directed acyclic graph so downstream transforms and views run in topological order and recompute selectively when `version` changes.

History imports and ongoing incremental syncs share the same flow graph: new L0 entries trigger incremental parsing and view updates, while extension `version` changes recompute affected downstream nodes.
