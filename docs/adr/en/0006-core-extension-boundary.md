# ADR-0006: Core Boundary

Draft, 2026-12-25

## Context

ADR-0003 makes every data flow an extension, but does not say which capabilities belong to the Core. Without a clear boundary, the Core slowly grows fat, or every extension reimplements the same things.

## Decision

A capability goes into the Core only if all three hold: every extension needs it; there can be only one implementation; it is independent of any data source. Everything else is an extension.

| Core | Extension |
|---|---|
| Validation of primitives and layer data models | Fetching data from a source, e.g. `wechat -> L0` |
| L0 storage, references and fingerprints | Parsing raw data into primitives, e.g. `L0:wechat -> L1` |
| Extension registration, versions and recomputation | Generating a view, e.g. `L1 -> View:search` |
| State categories and standard tools (ADR-0004) | Its own states and steps |
| Credential custody | Using credentials, reading only its own |
| Tool registration and routing, plus ingestion tools `list`, `status`, `act`, `inspect` | Views declare the tools they expose, e.g. `View:search` exposes `search` (ADR-0005) |
