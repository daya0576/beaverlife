# ADR-0006: Core Boundary

2026-12-25

## Context

[ADR-0003](0003-microkernel-extension-architecture.md) makes every data flow an extension, requiring a strict rule for what belongs in Core so Core stays lean without duplicating infrastructure across extensions.

## Decision

A capability belongs in Core only if every extension needs it, there can be only one implementation, and it is independent of any data source. Everything else is an extension.

| Core | Extension |
|---|---|
| Validation of primitives ([ADR-0001](0001-minimal-canonical-primitives.md)) and layer contracts ([ADR-0002](0002-layered-data-architecture.md)) | Fetching and validating source data into L0, plus optional `read_blob` extraction |
| L0 and L1 storage, fingerprints, deterministic upsert, isolated View directories, and binary resolution delegation | Parsing L0 into L1 primitives |
| Flow graph registration, version tracking, cascade execution, and selective recomputation ([ADR-0003](0003-microkernel-extension-architecture.md)) | Materializing a View from L1 or upstream Views |
| Persisted state machine runtime, action gating, failure resumption, and standard ingestion tools ([ADR-0004](0004-agentic-ingestion-state-machine.md)) | Custom source states, checkpoints, and guidance hints |
| Isolated credential custody and local out-of-band credential entry | Reading only its own source credentials |
| Tool registration and routing | View-declared consumption tools ([ADR-0005](0005-minimal-agentic-consumption-search.md)) |
