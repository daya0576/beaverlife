# ADR-0002: Data Layers

Proposed, 2026-12-25

## Context

Parsing, transcription and recognition improve every year; today's results may be obsolete next year. Different questions also need data organized in different ways, which is hard to fix in advance.

## Decision

Raw data is kept forever, normalized data can be rebuilt, and views are generated flexibly on demand.

| Layer | Contents | Mutability |
|---|---|---|
| L0 Raw | the file as received (e.g. a WeChat export zip) or an external reference; only source and captured time are recorded | append-only |
| L1 Normalized | the 4 primitives and parsed text, each pointing to L0 | rebuildable |
| View | search index, entity merging, timelines, health metrics, etc. | added or dropped on demand |

Views are not a fixed layer but any number of derived views. Each view is generated from L1, declares its name, input and output structure, and can be created, rebuilt and dropped independently. `search` is backed by one of these views.

## Examples

### WeChat

The exported zip would be lost if not kept, so the zip itself goes into L0.

| Layer | What is stored |
|---|---|
| L0 Raw | the exported zip, as-is |
| L1 Normalized | Message, Media, Entity |
| View | search index |

### Immich

Originals already live in Immich, so no layer copies images; they are read from Immich when needed.

| Layer | What is stored |
|---|---|
| L0 Raw | reference, fingerprint, metadata snapshot |
| L1 Normalized | Media, with people mapped to Entity |
| View | search index |
