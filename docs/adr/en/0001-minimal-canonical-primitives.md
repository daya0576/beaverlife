# ADR-0001: Primitives

Proposed, 2026-12-25

## Context

Personal data is spread across dozens of apps. Modeling per app makes schemas grow with every source and makes cross-source retrieval hard for agents; over-abstraction loses detail.

## Decision

Converge all data into 4 primitives, modeled by the nature of the information. Source-specific fields are kept in full in metadata.

| Primitive | Covers | Core attributes |
|---|---|---|
| `Message` | email, instant messaging, SMS | thread, sender, recipients, time, body, attachment refs |
| `Document` | medical reports, scans, notes, web clips | title, text, structure, time |
| `Media` | photos, audio, video | time, place, caption or transcript, external ref |
| `Entity` | people, groups, organizations, places | name, aliases, cross-source accounts |

Shared by all primitives: ID, type, source, time, provenance ref, metadata.
