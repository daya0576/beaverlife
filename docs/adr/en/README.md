# beaverlife ADRs

## Vision

As AI grows more capable, a carefully engineered memory system is often worse than handing high-fidelity raw data directly to the AI. This system turns all of a person's data (photos, chats, emails, documents such as medical reports) into context for upper-layer agents. It does not perform lossy memory compression on the AI's behalf; it only collects faithfully, abstracts minimally, and exposes reliably.

## Index

| ID | Title |
|---|---|
| [ADR-0001](0001-minimal-canonical-primitives.md) | Primitives |
| [ADR-0002](0002-layered-data-architecture.md) | Data Layers |
| [ADR-0003](0003-microkernel-extension-architecture.md) | Extensions |
| [ADR-0004](0004-agentic-ingestion-state-machine.md) | Agentic Ingestion |
| [ADR-0005](0005-minimal-agentic-consumption-search.md) | Agentic Consumption |
| [ADR-0006](0006-core-extension-boundary.md) | Core Boundary |
| [ADR-0007](0007-self-evolution-agent-issue.md) | Self-Evolution |
| [ADR-0008](0008-static-web-ui.md) | Static Web UI |
| [ADR-0009](0009-static-demo.md) | Static Demo |
| [ADR-0010](0010-l0-references-and-incremental-sync.md) | L0 Refs & Delta Sync |
