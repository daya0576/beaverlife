# ADR-0007: Self-Evolution

2026-12-25

## Context

Data sources change, formats shift, and edge cases appear first during real agent-driven ingestion and retrieval. Humans cannot keep up with diagnosing every failure manually.

## Decision

Self-evolution rules are injected into the external agent's context (via the CLI `welcome` entry point) rather than coupling Core ([ADR-0006](0006-core-extension-boundary.md)) to an issue tracker. Whenever the agent hits a problem or hears a user complaint, it suggests creating an issue; once the user agrees, the agent files or appends to it instead of modifying code directly.

| Problem type | Examples |
|---|---|
| Data problem | missing fields, parse errors, unexpected duplicates |
| Extension failure | an ingestion flow enters `failed` ([ADR-0004](0004-agentic-ingestion-state-machine.md)) |
| Format change | an unknown archive layout or message field |
| Performance defect | slow import, search timeout, excessive resource use |
| Missing capability | an unsupported data source or view |
| User complaint | user expresses frustration; quote the original words |

## Required Issue Fields

| Item | Description |
|---|---|
| Type | one of the categories above |
| Symptom | what happened vs what was expected |
| Sample | sanitized sample from `inspect` ([ADR-0004](0004-agentic-ingestion-state-machine.md)) |
| Scope | extension name, version, and affected source data |

Recurring problems append to the existing issue instead of creating duplicates. Issues default to the user's own repository.
