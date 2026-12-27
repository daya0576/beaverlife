# ADR-0002: Data Layers

2026-12-25

## Context

Parsing, transcription and recognition improve every year; today's results may be obsolete next year. Different questions also need data organized in different ways, which is hard to fix in advance.

## Decision

Archives are permanent. A [source reference](0010-l0-references-and-live-queries.md) can be read without copying the original, but cannot restore a version the source no longer retains.

| Layer | Contents | Mutability |
|---|---|---|
| L0 Raw | the file as received or an external reference with fingerprint and metadata snapshot; records source, captured time and lightweight metadata (e.g. covered time range) | append-only |
| L1 Normalized | the 4 primitives ([ADR-0001](0001-minimal-canonical-primitives.md)), deduplicated by deterministic ID while accumulating L0 provenance refs | rebuildable |
| View | search index, entity merging, timelines, health metrics, etc. | added, rebuilt or dropped on demand |

Archive-based ingestion appends incremental entries to L0. Full history packages and daily incremental packages share the same shape and record their covered time range in metadata so the next sync knows where to continue. Adjacent ranges may overlap roughly; routine syncs parse only new L0 entries and rely on deterministic ID deduplication in L1.

Views are not a single fixed layer: any number of derived views may be generated from L1 or from other views, each declaring its own output structure and lifecycle.

### Overlapping records and replay

- For the same ID, keep the first `Message` and accumulate distinct provenance references. Never overwrite its content or backfill a missing name from a later batch.
- For `Document`, `Media` and `Entity`, keep the latest known state and accumulate provenance. Compare source update times, falling back to original snapshot times, not import order. Missing fields do not erase known values.
- Rebuild L1 by replaying L0 in persisted append order. With the same inputs and parser versions, replay must reproduce the same normalized facts and provenance as incremental ingestion.

## Examples

### WeChat

The exported archive would be lost if not stored, so the archive itself goes into L0. Import a full history package once, then append daily incremental packages and continue from the covered time range in metadata.

| Layer | What is stored |
|---|---|
| L0 Raw | full history package and daily incremental packages, kept as-is, with covered time range in metadata |
| L1 Normalized | `Message`, `Media`, `Entity` |
| View | search index |

### Immich

Originals already live in Immich, so no layer copies images; binary content is resolved on demand ([ADR-0005](0005-minimal-agentic-consumption-search.md), [ADR-0006](0006-core-extension-boundary.md)).

| Layer | What is stored |
|---|---|
| L0 Raw | reference, fingerprint, metadata snapshot |
| L1 Normalized | `Media`, with people mapped to `Entity` |
| View | search index |
