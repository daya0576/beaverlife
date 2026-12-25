# ADR-0001: Primitives

2026-12-25

## Context

Personal data is spread across dozens of apps. Modeling per app makes schemas grow with every source and makes cross-source retrieval hard for agents; over-abstraction loses detail.

## Decision

Converge all normalized data into 4 primitives, modeled by the nature of the information. Source-specific fields are preserved in full in `metadata`.

| Primitive | Covers | Core attributes |
|---|---|---|
| `Message` | email, instant messaging, SMS | thread, sender, recipients, time, body, attachment refs |
| `Document` | medical reports, scans, notes, web clips | title, text, structure, time |
| `Media` | photos, audio, video | time, place, caption or transcript, external ref |
| `Entity` | people, groups, organizations, places | name, aliases, single-source account |

`Entity` records only single-source identity; cross-source entity merging belongs to derived views ([ADR-0002](0002-layered-data-architecture.md)).

Store each explicit entity reference (sender, recipients and an entity-backed thread) as an `{id, name}` snapshot in L1. The ID is stable within the source. The name is what that input batch provides, not necessarily the name at the event time. Use `null` when unknown. Keep opaque thread IDs for conversations without an entity. A view may resolve a current name separately.

Shared by all primitives: deterministic `id`, `type`, `source`, `time` (optional when no event time applies, such as `Entity`), `provenance_refs` (one or more raw references), and `metadata`.
