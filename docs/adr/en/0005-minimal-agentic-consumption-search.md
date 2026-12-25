# ADR-0005: Agentic Consumption

Proposed, 2026-12-25

## Context

Agents that use the data do not need to know the details of L0 and L1. The more tools exposed, the more likely an agent picks the wrong one, and the higher the maintenance cost.

## Decision

Agents use data only through views. Each view may declare the tools it exposes; v1 has exactly one: `View:search` exposes `search`.

| View | Exposed tool | Stage |
|---|---|---|
| `View:search` | `search` | v1 |
| `View:health` | e.g. `health_metrics` | later, on demand |
| `View:timeline` | e.g. `timeline` | later, on demand |

Adding a tool means adding a view, backed by a real usage need.

## search

| Item | Description |
|---|---|
| Input | a query; optional filters: primitive type, time range, entity, source |
| Output | stable ID, primitive type, time, source, snippet, references to L1 and L0 |
| Read-only | never modifies data |
