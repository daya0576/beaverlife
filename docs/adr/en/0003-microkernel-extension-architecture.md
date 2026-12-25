# ADR-0003: Extensions

Draft, 2026-12-25

## Context

Data sources and processing methods change quickly, and hard-coding them into the kernel is hard to maintain. But if extensions can define data structures freely, the system quickly gets out of control.

## Decision

Every data flow is an extension. The data model is defined by the kernel, and extensions cannot change it.

Flows are free; nodes are fixed.

## Extensions: One Flow Each

| Extension | Input | Output |
|---|---|---|
| `wechat -> L0` | WeChat | exported zip |
| `L0:wechat -> L1` | WeChat zip | Message, Media, Entity |
| `L1 -> View:search` | all primitives | search index |
| `L1:Document -> View:health` | medical reports | health metrics |

Each extension declares only four things: name, input, output, version.

## Data Model

Extensions read and write data only according to existing contracts: primitives in [ADR-0001](0001-minimal-canonical-primitives.md); L0, L1 and View in [ADR-0002](0002-layered-data-architecture.md).
